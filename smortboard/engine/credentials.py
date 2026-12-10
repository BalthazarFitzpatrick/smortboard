"""credentials into a vm: smortboard's profile files stay the source, sbx only delivers (s10)

each lab gets one custom secret per vm. the vm holds a placeholder; the proxy swaps in the real
value on that lab's hosts, resolved on the host by cred_helper from the profile file.
claude (setup token) is proven live; a chatgpt login is built the same way but not yet proven,
because no live codex login was at hand in s10
"""

import base64
import json
import secrets
import sys
import time
from collections.abc import Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from smortboard import profiles
from smortboard.engine.cred_helper import jwt_claims
from smortboard.engine.vm import SecretSpec

# far enough out that codex never refreshes on its own: the host does that instead
PLACEHOLDER_LIFE = 10 * 365 * 86400
CODEX_AUTH_PATH = "/home/agent/.codex/auth.json"


class CredentialUnsupported(ValueError):
    """this profile kind has no vm delivery yet"""


@dataclass(frozen=True)
class Delivery:
    """what one profile needs in one vm; nothing in it is a real credential"""

    lab: str
    profile: str
    secret: SecretSpec
    # run inside the vm after create, with setup_input on stdin
    setup: tuple[str, ...] = ()
    setup_input: str | None = None


def helper_command(kind: str, path: Path) -> tuple[str, ...]:
    """absolute paths only: sbx refuses relative helpers and runs them from its own daemon"""
    return (sys.executable, "-I", "-m", "smortboard.engine.cred_helper", kind, str(path.resolve()))


def _b64(data: bytes) -> str:
    return base64.urlsafe_b64encode(data).rstrip(b"=").decode()


def unsigned_jwt(claims: dict[str, Any], tag: str) -> str:
    """jwt-shaped so codex reads its claims, unsigned so it is no credential"""
    head = _b64(b'{"alg":"none","typ":"JWT"}')
    return f"{head}.{_b64(json.dumps(claims, separators=(',', ':')).encode())}.{tag}"


def deliver(lab: str, name: str, now: float | None = None) -> Delivery:
    path = profiles.profile_path(name, lab)
    kind = profiles.profile_kind(name, lab)
    if lab == "anthropic" and kind == "oauth":
        return _claude(name, path)
    if lab == "openai" and kind == "auth_json":
        return _chatgpt(name, path, time.time() if now is None else now)
    raise CredentialUnsupported(f"{lab} {kind} credentials cannot run in a vm yet")


def _claude(name: str, path: Path) -> Delivery:
    secret = SecretSpec(
        placeholder=f"sbx-cs-{secrets.token_hex(16)}",
        hosts=("api.anthropic.com",),
        command=helper_command("oauth", path),
        env="CLAUDE_CODE_OAUTH_TOKEN",
    )
    return Delivery(lab="anthropic", profile=name, secret=secret)


def _chatgpt(name: str, path: Path, now: float) -> Delivery:
    login = json.loads(profiles.read_profile_token("openai", name))
    tokens = login["tokens"]
    access = jwt_claims(tokens["access_token"])
    # only what codex needs to pick the account; the profile claims (email, name) stay out of
    # sbx secret ls, which prints placeholders
    claims = {
        "exp": int(now) + PLACEHOLDER_LIFE,
        "iat": int(now),
        "https://api.openai.com/auth": access.get("https://api.openai.com/auth", {}),
    }
    placeholder = unsigned_jwt(claims, f"sbxcs{secrets.token_hex(12)}")
    auth = {
        "OPENAI_API_KEY": None,
        "auth_mode": login.get("auth_mode"),
        "tokens": {
            "id_token": unsigned_jwt(jwt_claims(tokens["id_token"]), "sbx-unsigned"),
            "access_token": placeholder,
            "refresh_token": "sbx-refresh-held-on-host",
            "account_id": tokens.get("account_id"),
        },
        "last_refresh": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(now)),
    }
    secret = SecretSpec(
        placeholder=placeholder,
        hosts=("chatgpt.com",),
        command=helper_command("auth_json", path),
    )
    folder = str(Path(CODEX_AUTH_PATH).parent)
    setup = ("sh", "-c", f"mkdir -p {folder} && umask 077 && cat > {CODEX_AUTH_PATH}")
    return Delivery("openai", name, secret, setup=setup, setup_input=json.dumps(auth))


def secrets_for(deliveries: Sequence[Delivery]) -> list[SecretSpec]:
    return [delivery.secret for delivery in deliveries]
