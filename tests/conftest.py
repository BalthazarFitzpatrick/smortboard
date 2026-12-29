"""every test runs against throwaway accounts, never the ones of the person running it"""

import os

import pytest

from smortboard import profiles, skills
from smortboard.crew.crew import Crew
from smortboard.labs import models
from smortboard.store import Store
from tests.fakes import FolderDriver, Script, deliver, make_repo


@pytest.fixture(autouse=True)
def _isolated_profiles_state(monkeypatch, tmp_path):
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path))
    monkeypatch.setenv("APPDATA", str(tmp_path))
    # nor the skills of that person, nor an index of every little test repo
    monkeypatch.setattr(skills, "HOME", tmp_path / "home")
    # nor the lab tools of that machine, which the fake container would find
    monkeypatch.setattr(models, "refresh_soon", lambda *given: None)
    (tmp_path / "smortboard").mkdir()
    (tmp_path / "smortboard" / "kit.toml").write_text("[mcp.codegraph]\noff = true\n")
    monkeypatch.setenv("SMORTBOARD_PROFILES_STATE_PATH", str(tmp_path / "profiles.json"))
    monkeypatch.setenv("SMORTBOARD_CARD_TOKEN_PATH", str(tmp_path / "card_token"))


@pytest.fixture(autouse=True)
def _card_token_on_disk(request, tmp_path):
    """a machine that already has its original card token, so a run has a credential to use.

    a fresh install has none and lists no profile; tests about that opt out with
    @pytest.mark.fresh_install.
    """
    if request.node.get_closest_marker("fresh_install"):
        return
    token = tmp_path / "card_token"
    token.write_text("t" * 108, encoding="utf-8")
    token.chmod(0o600)


@pytest.fixture
def desk(tmp_path):
    from tests.test_crew_card import Agents, Desk

    made = []

    def make(agents=None, **opts):
        made.append(Desk(tmp_path, agents or Agents(), **opts))
        return made[-1]

    yield make
    for one in made:
        one.crew.join()
        one.store.close()


@pytest.fixture
def table(tmp_path):
    profiles.add_profile("work", "{}", "openai", "api_key")
    made = []

    def make(answer):
        repo = make_repo(tmp_path / "shop")
        store = Store(tmp_path / "board.db")
        driver, script = FolderDriver(tmp_path / "vms"), Script(answer)
        crew = Crew(store, lambda: driver, deliver, script, sleep=lambda seconds: None)
        project = store.add_project("shop", str(repo), "development")
        session = crew.new_session(project["id"])
        crew.join()
        made.append((crew, store))
        return crew, store, session["id"], script, repo

    yield make
    for crew, store in made:
        crew.join()
        store.close()


# files that touch code with an os branch. the windows ci job runs only these; the rest does not
# depend on the os and linux already runs it
WINDOWS_SENSITIVE_FILES = {
    "test_api.py",
    "test_cli.py",
    "test_engine_credentials.py",
    "test_engine_vm.py",
    "test_profiles.py",
    "test_request_gate.py",
    "test_store.py",
}


def pytest_collection_modifyitems(config, items):
    for item in items:
        if item.path.name in WINDOWS_SENSITIVE_FILES:
            item.add_marker(pytest.mark.windows)
    # posix_only tests assert file modes, signals or shell paths windows does not have
    if os.name != "nt":
        return
    skip = pytest.mark.skip(reason="posix only")
    for item in items:
        if "posix_only" in item.keywords:
            item.add_marker(skip)
