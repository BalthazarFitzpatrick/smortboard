"""credentials into a vm: placeholders only in what smortboard hands sbx, real values from the
helper on the host"""

import base64
import json
import os
import sys
from pathlib import Path

import pytest

from smortboard import profiles
from smortboard.engine import cred_helper
from smortboard.engine.cred_helper import chatgpt_access, jwt_claims
from smortboard.engine.credentials import CredentialUnsupported, deliver

NOW = 1_800_000_000


def fake_jwt(claims: dict, sig: str) -> str:
    def b64(data: dict) -> str:
        return base64.urlsafe_b64encode(json.dumps(data).encode()).rstrip(b"=").decode()

    return f"{b64({'alg': 'RS256'})}.{b64(claims)}.{sig}"


AUTH = {"chatgpt_account_id": "acct-1", "chatgpt_plan_type": "pro"}


def chatgpt_login(exp: int) -> dict:
    access = fake_jwt(
        {"exp": exp, "https://api.openai.com/auth": AUTH,
         "https://api.openai.com/profile": {"email": "someone@example.test"}},
        "fake-access-signature",
    )  # fmt: skip
    return {
        "OPENAI_API_KEY": None,
        "auth_mode": "chatgpt",
        "tokens": {
            "id_token": fake_jwt({"email": "someone@example.test"}, "fake-id-signature"),
            "access_token": access,
            "refresh_token": "fake-refresh-value",
            "account_id": "acct-1",
        },
        "last_refresh": "2026-12-01T00:00:00Z",
    }


def test_claude_delivery_carries_a_placeholder_and_the_helper_resolves_the_token(capsys):
    profiles.add_profile("p1", "fake-setup-token-value", lab="anthropic", kind="oauth")
    delivery = deliver("anthropic", "p1")
    assert "fake-setup-token-value" not in repr(delivery)
    secret = delivery.secret
    assert secret.placeholder.startswith("sbx-cs-") and secret.hosts == ("api.anthropic.com",)
    assert delivery.env == {"CLAUDE_CODE_OAUTH_TOKEN": secret.placeholder}
    assert secret.command[1:4] == ("-I", "-m", "smortboard.engine.cred_helper")
    assert Path(secret.command[-1]).is_absolute()
    assert cred_helper.main(list(secret.command[-2:])) == 0
    assert capsys.readouterr().out == "fake-setup-token-value"


@pytest.mark.skipif(sys.platform == "win32", reason="posix mode bits")
def test_helper_refuses_a_group_readable_file_without_printing_it(tmp_path, capsys):
    path = tmp_path / "loose"
    path.write_text("fake-token-value")
    os.chmod(path, 0o644)
    assert cred_helper.main(["oauth", str(path)]) == 1
    out = capsys.readouterr()
    assert out.out == "" and "fake-token-value" not in out.err and "mode 600" in out.err


def test_chatgpt_delivery_holds_placeholders_with_only_the_account_claims():
    login = chatgpt_login(exp=NOW + 86400)
    profiles.add_profile("o1", json.dumps(login), lab="openai", kind="auth_json")
    delivery = deliver("openai", "o1", now=NOW)
    text = repr(delivery)
    for real in ("fake-access-signature", "fake-refresh-value", "fake-id-signature"):
        assert real not in text
    claims = jwt_claims(delivery.secret.placeholder)
    assert claims["https://api.openai.com/auth"] == AUTH
    assert "https://api.openai.com/profile" not in claims
    assert claims["exp"] > NOW + 365 * 86400
    auth = json.loads(delivery.setup_input)
    assert auth["tokens"]["access_token"] == delivery.secret.placeholder
    assert jwt_claims(auth["tokens"]["id_token"])["email"] == "someone@example.test"
    assert delivery.secret.hosts == ("chatgpt.com",) and delivery.secret.env is None


def test_chatgpt_access_refreshes_close_to_expiry_and_writes_the_profile_back():
    profiles.add_profile(
        "o2", json.dumps(chatgpt_login(exp=NOW + 60)), lab="openai", kind="auth_json"
    )
    path = profiles.profile_path("o2", "openai")
    fresh_access = fake_jwt({"exp": NOW + 10 * 86400}, "fake-new-signature")
    calls = []

    def post(refresh_token: str) -> dict:
        calls.append(refresh_token)
        return {"access_token": fresh_access, "refresh_token": "fake-new-refresh"}

    assert chatgpt_access(path, now=NOW, post=post) == fresh_access
    assert calls == ["fake-refresh-value"]
    stored = json.loads(path.read_text())
    assert stored["tokens"]["refresh_token"] == "fake-new-refresh"
    if os.name != "nt":
        assert path.stat().st_mode & 0o077 == 0
    # fresh now: a second resolve does not refresh again
    assert chatgpt_access(path, now=NOW, post=post) == fresh_access
    assert len(calls) == 1


def test_unsupported_kinds_are_refused():
    profiles.add_profile("k1", "fake-api-key-value", lab="openai", kind="api_key")
    with pytest.raises(CredentialUnsupported):
        deliver("openai", "k1")


def test_zai_gets_a_placeholder_for_its_own_host_only():
    profiles.add_login("z1", " fake-zai-key \n", "zai")
    delivery = deliver("zai", "z1")
    assert delivery.secret.hosts == ("api.z.ai",)
    assert delivery.env == {"SMORTBOARD_ZAI_KEY": delivery.secret.placeholder}
    assert "fake-zai-key" not in repr(delivery)
