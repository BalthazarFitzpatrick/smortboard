"""credential profiles: names, files, who is active and who is at a limit"""

from __future__ import annotations

import json
import time

import pytest

from smortboard import profiles


@pytest.fixture(autouse=True)
def _isolated_profiles(monkeypatch, tmp_path):
    # XDG_CONFIG_HOME isolates profiles_dir() (named profiles' token files); the other two are
    # the same test seams backends.py already offers for the default profile and its own state
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path))
    monkeypatch.setenv("APPDATA", str(tmp_path))
    monkeypatch.setenv("SMORTBOARD_PROFILES_STATE_PATH", str(tmp_path / "profiles.json"))
    monkeypatch.setenv("SMORTBOARD_CARD_TOKEN_PATH", str(tmp_path / "card_token"))


def test_a_fresh_board_has_only_the_default_profile():
    rows = profiles.list_profiles()
    assert [r["name"] for r in rows] == ["default"]
    assert rows[0]["active"] is True


def test_the_default_profile_path_is_the_legacy_card_token_file(tmp_path, monkeypatch):
    from smortboard.paths import card_token_path

    assert profiles.profile_path("default") == card_token_path()


@pytest.mark.posix_only
def test_add_profile_registers_a_name_and_writes_a_600_token_file():
    path = profiles.add_profile("work", token="s3cret-token")
    assert path.is_file()
    assert path.stat().st_mode & 0o777 == 0o600
    names = [r["name"] for r in profiles.list_profiles()]
    assert names == ["default", "work"]


def test_add_profile_without_a_token_just_registers_the_name():
    profiles.add_profile("work")
    row = next(r for r in profiles.list_profiles() if r["name"] == "work")
    assert row["present"] is False


def test_add_profile_rejects_a_duplicate_name():
    profiles.add_profile("work")
    with pytest.raises(profiles.ProfileError):
        profiles.add_profile("work")


@pytest.mark.parametrize("bad", ["", "has/slash", "has space", "has.dot"])
def test_add_profile_rejects_an_invalid_name(bad):
    with pytest.raises(profiles.ProfileError):
        profiles.add_profile(bad)


def test_remove_profile_refuses_to_remove_the_last_remaining_profile():
    with pytest.raises(profiles.ProfileError):
        profiles.remove_profile("default")


def test_remove_profile_drops_a_registered_inactive_profile():
    profiles.add_profile("work")
    profiles.remove_profile("work")
    assert [r["name"] for r in profiles.list_profiles()] == ["default"]


def test_removing_the_active_profile_leaves_none_active():
    profiles.add_profile("work")
    profiles.add_profile("third", token="t")
    profiles.set_active("work")
    profiles.remove_profile("work")
    # nothing is picked in its place: the operator activates one
    assert profiles.active_profile() is None
    assert [r["name"] for r in profiles.list_profiles()] == ["default", "third"]
    assert not any(r["active"] for r in profiles.list_profiles())


def test_remove_default_is_now_allowed_and_unlinks_its_token_file():
    from smortboard.paths import card_token_path

    profiles.add_profile("work")
    path = card_token_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("legacy-token\n")
    profiles.remove_profile("default")
    assert [r["name"] for r in profiles.list_profiles()] == ["work"]
    assert not path.exists()


def test_removed_default_stays_removed_after_a_state_reload():
    profiles.add_profile("work")
    profiles.remove_profile("default")
    # _load_state must trust an on-disk state file as-is, not re-insert "default" into it
    assert "default" not in [r["name"] for r in profiles.list_profiles()]
    assert profiles.active_profile() is None


def test_a_board_with_no_state_file_still_auto_creates_default():
    # the removal-persists guard above must not break the untouched-file fallback
    assert not profiles.state_path().exists()
    assert [r["name"] for r in profiles.list_profiles()] == ["default"]


def test_set_active_refuses_an_unknown_profile():
    with pytest.raises(profiles.ProfileError):
        profiles.set_active("ghost")


def test_set_active_switches_the_active_profile():
    profiles.add_profile("work")
    profiles.set_active("work")
    assert profiles.active_profile() == "work"
    rows = {r["name"]: r for r in profiles.list_profiles()}
    assert rows["work"]["active"] is True
    assert rows["default"]["active"] is False


@pytest.mark.posix_only
def test_write_token_file_lands_at_600_even_with_a_permissive_umask(tmp_path):
    import os

    previous = os.umask(0o022)
    try:
        path = profiles.add_profile("work", token="s3cret")
    finally:
        os.umask(previous)
    assert path.stat().st_mode & 0o777 == 0o600


def test_a_token_value_never_appears_in_the_state_file(tmp_path):
    secret = "sk-do-not-leak-this-value"
    profiles.add_profile("work", token=secret)
    assert secret not in profiles.state_path().read_text()


def test_mark_limited_then_is_limited():
    future = time.time() + 3600
    profiles.mark_limited("default", future)
    assert profiles.is_limited("default")
    assert profiles.is_limited("default", now=future + 1) is False


def test_next_available_skips_a_limited_active_profile():
    profiles.add_profile("second", token="t")
    profiles.mark_limited("default", time.time() + 3600)
    assert profiles.next_available() == "second"


def test_next_available_is_none_once_every_profile_is_limited():
    profiles.add_profile("second", token="t")
    now = time.time()
    profiles.mark_limited("default", now + 3600)
    profiles.set_active("second")
    profiles.mark_limited("second", now + 1800)
    assert profiles.next_available() is None


def test_save_state_leaves_no_stray_tmp_file_behind():
    profiles.add_profile("second", token="t")
    leftovers = list(profiles.state_path().parent.glob(f"{profiles.state_path().name}.tmp-*"))
    assert leftovers == []


def test_save_state_replaces_the_file_rather_than_appending():
    profiles.add_profile("second", token="t")
    profiles.add_profile("third", token="t")
    # a rename-based write can only ever leave the last full write in place, never a partial one
    data = json.loads(profiles.state_path().read_text())
    assert data["version"] == 2
    assert data["labs"]["anthropic"]["profiles"] == ["default", "second", "third"]


def test_v1_read_does_not_rewrite_state_or_move_token(tmp_path):
    old_state = {"active": "work", "profiles": ["default", "work"], "limits": {}}
    text = json.dumps(old_state)
    profiles.state_path().write_text(text)
    old_token = tmp_path / "smortboard" / "tokens" / "work"
    profiles.write_token_file(old_token, "legacy-credential")
    assert profiles.active_profile() == "work"
    assert profiles.read_profile_token("anthropic", "work") == "legacy-credential"
    assert profiles.profile_path("work") == old_token
    assert profiles.state_path().read_text() == text
    assert not profiles.profiles_dir().exists()
    profiles.add_profile("work", "new-credential", lab="openai", kind="api_key")
    assert json.loads(profiles.state_path().read_text())["version"] == 2
    assert profiles.read_profile_token("anthropic", "work") == "legacy-credential"


@pytest.mark.posix_only
def test_openai_profile_has_independent_active_kind_and_private_path(tmp_path):
    path = profiles.add_profile("work", "credential", lab="openai", kind="api_key")
    assert path == tmp_path / "smortboard" / "tokens" / "openai" / "work"
    assert path.stat().st_mode & 0o777 == 0o600
    assert path.parent.stat().st_mode & 0o777 == 0o700
    # adding never activates: the lab has none active until the operator picks one
    assert profiles.active_profile("openai") is None
    profiles.set_active("work", lab="openai")
    assert profiles.active_profile("openai") == "work"
    assert profiles.active_profile() == "default"
    assert profiles.profile_kind("work", "openai") == "api_key"
    assert profiles.read_profile_token("openai", "work") == "credential"
    rows = profiles.list_all_profiles()
    assert {(row["lab"], row["name"]) for row in rows} == {
        ("anthropic", "default"),
        ("openai", "work"),
    }
    assert "credential" not in profiles.state_path().read_text()


def test_last_profile_removal_names_dependent_cards_and_keeps_token():
    path = profiles.add_profile("work", "credential", lab="openai")
    with pytest.raises(
        profiles.ProfileError, match="openai.*still referenced.*task title.*card-id"
    ):
        profiles.remove_profile(
            "work", lab="openai", referenced_cards=[{"id": "card-id", "title": "task title"}]
        )
    assert path.exists()
    profiles.remove_profile("work", lab="openai", referenced_cards=[])
    assert not path.exists()
    assert profiles.list_profiles(lab="openai") == []
    assert profiles.active_profile() == "default"


@pytest.mark.parametrize(
    "lab,kind", [("openai", "oauth"), ("anthropic", "api_key"), ("../bad", "api_key")]
)
def test_unknown_lab_or_credential_kind_writes_nothing(lab, kind):
    with pytest.raises(profiles.ProfileError):
        profiles.add_profile("work", "credential", lab=lab, kind=kind)
    assert not profiles.state_path().exists()


def test_openai_default_has_no_anthropic_file_fallback():
    profiles.write_token_file(profiles.profile_path("default"), "anthropic-credential")
    profiles.add_profile("default", lab="openai")
    with pytest.raises(profiles.ProfileError, match="cannot read openai"):
        profiles.read_profile_token("openai", "default")


def test_parallel_lab_writes_preserve_both_states():
    from concurrent.futures import ThreadPoolExecutor

    with ThreadPoolExecutor(max_workers=2) as pool:
        futures = [
            pool.submit(profiles.add_profile, "work", "credential", lab=lab)
            for lab in ("openai", "anthropic")
        ]
        for future in futures:
            future.result()
    assert profiles.profile_path("work", "openai") != profiles.profile_path("work", "anthropic")
    assert len(profiles.list_all_profiles()) == 3


def test_the_active_account_is_picked_until_it_is_at_its_limit():
    profiles.add_profile("a", "x" * 40)
    profiles.add_profile("b", "y" * 40)
    profiles.set_active("a")
    assert profiles.pick_available() == "a"
    profiles.mark_limited("a", time.time() + 60)
    assert profiles.pick_available() == "b"


def test_renewing_replaces_only_the_credential():
    path = profiles.add_profile("a", "old" * 10)
    profiles.renew_profile("a", "new" * 10)
    assert path.read_text().strip() == "new" * 10
    with pytest.raises(profiles.ProfileError):
        profiles.renew_profile("nobody", "x")


@pytest.mark.posix_only
def test_a_credential_others_can_read_is_refused():
    path = profiles.add_profile("a", "x" * 40)
    path.chmod(0o644)
    with pytest.raises(profiles.ProfileError, match="600"):
        profiles.read_profile_token("anthropic", "a")


def test_reading_never_writes_a_state_file():
    profiles.list_all_profiles()
    profiles.pick_available()
    assert not profiles.state_path().exists()
