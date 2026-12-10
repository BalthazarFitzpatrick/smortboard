"""credential helper: sbx runs this on the host whenever it resolves a vm's secret (s10)

it prints one credential to stdout and nothing else. it takes the profile file's absolute path
because sbx's daemon runs it, not smortboard, so smortboard's own environment is not there.
a chatgpt login is refreshed here and written back, since the vm only holds placeholders and
cannot refresh it
"""

import base64
import json
import os
import sys
import time
import urllib.error
import urllib.request
from collections.abc import Callable
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

# codex's own oauth client and token endpoint, read from the codex 0.160.0 binary (s10)
CODEX_CLIENT = "app_EMoamEEZ73f0CkXaXp7hrann"
TOKEN_URL = "https://auth.openai.com/oauth/token"
# refresh well before expiry: sbx re-runs the helper only every refresh interval (30m)
REFRESH_AHEAD = 3600
LOCK_WAIT = 30
LOCK_STALE = 120


class HelperError(RuntimeError):
    """a message safe to print: it never holds a credential"""


def jwt_claims(token: str) -> dict[str, Any]:
    try:
        part = token.split(".")[1]
        return json.loads(base64.urlsafe_b64decode(part + "=" * (-len(part) % 4)))
    except (IndexError, ValueError) as exc:
        raise HelperError("token is not a jwt") from exc


def read_private(path: Path) -> str:
    if os.name != "nt" and (path.stat().st_mode & 0o077) != 0:
        raise HelperError(f"{path} is not mode 600 - refusing to read it")
    text = path.read_text(encoding="utf-8").strip()
    if not text:
        raise HelperError(f"{path} is empty")
    return text


def _post_refresh(refresh_token: str) -> dict[str, Any]:
    body = json.dumps(
        {
            "client_id": CODEX_CLIENT,
            "grant_type": "refresh_token",
            "refresh_token": refresh_token,
            "scope": "openid profile email",
        }
    ).encode()
    request = urllib.request.Request(
        TOKEN_URL, data=body, headers={"Content-Type": "application/json"}, method="POST"
    )
    try:
        with urllib.request.urlopen(request, timeout=30) as response:
            return json.load(response)
    except urllib.error.HTTPError as exc:
        raise HelperError(f"login refresh refused: http {exc.code}, sign in again") from exc
    except (urllib.error.URLError, TimeoutError) as exc:
        raise HelperError("login refresh failed: auth.openai.com unreachable") from exc


class _Lock:
    """one refresh at a time: every vm on this profile resolves through the same file"""

    def __init__(self, path: Path) -> None:
        self.path = path.parent / f".{path.name}.lock"

    def __enter__(self) -> "_Lock":
        deadline = time.monotonic() + LOCK_WAIT
        while True:
            try:
                os.close(os.open(self.path, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600))
                return self
            except FileExistsError:
                try:
                    if time.time() - self.path.stat().st_mtime > LOCK_STALE:
                        self.path.unlink(missing_ok=True)
                        continue
                except FileNotFoundError:
                    continue
                if time.monotonic() > deadline:
                    raise HelperError(f"{self.path} held too long") from None
                time.sleep(0.2)

    def __exit__(self, *exc: object) -> None:
        self.path.unlink(missing_ok=True)


def chatgpt_access(
    path: Path,
    now: float | None = None,
    post: Callable[[str], dict[str, Any]] = _post_refresh,
) -> str:
    """the login's access token, refreshed and written back when it is close to expiry"""
    from smortboard.profiles import write_token_file

    now = time.time() if now is None else now
    login = json.loads(read_private(path))
    if jwt_claims(login["tokens"]["access_token"]).get("exp", 0) > now + REFRESH_AHEAD:
        return login["tokens"]["access_token"]
    with _Lock(path):
        # another vm's helper may have refreshed while this one waited
        login = json.loads(read_private(path))
        tokens = login["tokens"]
        if jwt_claims(tokens["access_token"]).get("exp", 0) > now + REFRESH_AHEAD:
            return tokens["access_token"]
        fresh = post(tokens["refresh_token"])
        for key in ("id_token", "access_token", "refresh_token"):
            if fresh.get(key):
                tokens[key] = fresh[key]
        login["last_refresh"] = datetime.fromtimestamp(now, UTC).isoformat().replace("+00:00", "Z")
        write_token_file(path, json.dumps(login))
        return tokens["access_token"]


def resolve(kind: str, path: Path) -> str:
    if kind == "oauth":
        token = read_private(path)
        if any(char.isspace() for char in token):
            raise HelperError(f"no usable credential at {path}")
        return token
    if kind == "auth_json":
        return chatgpt_access(path)
    raise HelperError(f"credential kind {kind} is not delivered into vms")


def main(argv: list[str]) -> int:
    if len(argv) != 2:
        sys.stderr.write("usage: cred_helper <kind> <profile file>\n")
        return 2
    try:
        value = resolve(argv[0], Path(argv[1]))
    except (HelperError, OSError, KeyError, ValueError) as exc:
        # the message names the file or the failure, never the credential
        sys.stderr.write(
            f"{type(exc).__name__}: {exc}\n"
            if isinstance(exc, HelperError)
            else f"cannot read the credential at {argv[1]} ({type(exc).__name__})\n"
        )
        return 1
    sys.stdout.write(value)
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
