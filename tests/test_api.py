"""the json api and the live stream over real http"""

import json
import os
import subprocess
import threading
import urllib.error
import urllib.request

import pytest

from smortboard import profiles
from smortboard.crew.crew import Crew
from smortboard.server import access
from smortboard.server.app import build_server
from smortboard.store import Store
from tests.fakes import FolderDriver, Script, deliver, git, make_repo

KEY = "k" * 43


class Client:
    def __init__(self, tmp_path) -> None:
        self.repo = make_repo(
            tmp_path / "shop", {"pyproject.toml": "", "tests/test_a.py": "", "a.py": ""}
        )
        self.store = Store(tmp_path / "board.db")
        talk = {"messages": [{"to": "user", "text": "hello", "needs_an_answer": False}]}
        driver, self.script = FolderDriver(tmp_path / "vms"), Script(lambda *_: talk)
        self.crew = Crew(self.store, lambda: driver, deliver, self.script)
        self.server = build_server(self.store, self.crew, port=0, api_key=KEY)
        threading.Thread(target=self.server.serve_forever, daemon=True).start()
        self.base = f"http://127.0.0.1:{self.server.server_address[1]}"

    def open(self, verb, path, body=None):
        headers = {access.KEY_HEADER: KEY, "Content-Type": "application/json"}
        data = None if body is None else json.dumps(body).encode()
        request = urllib.request.Request(self.base + path, data, headers, method=verb)
        return urllib.request.urlopen(request, timeout=10)

    def __call__(self, verb, path, body=None):
        try:
            with self.open(verb, path, body) as reply:
                return reply.status, json.load(reply)
        except urllib.error.HTTPError as exc:
            return exc.code, json.load(exc)

    def close(self):
        self.server.shutdown()
        self.server.server_close()
        self.crew.join()
        self.store.close()


@pytest.fixture
def api(tmp_path):
    client = Client(tmp_path)
    yield client
    client.close()


@pytest.fixture
def project(api):
    status, row = api("POST", "/api/projects", {"path": str(api.repo)})
    assert status == 200
    return row


def test_a_project_is_proposed_from_its_repo(api, project):
    assert (project["name"], project["base"]) == ("shop", "development")
    assert project["test_command"] == "uv run pytest -q"
    assert api("POST", "/api/projects", {"path": str(api.repo)})[0] == 400
    assert api("POST", "/api/projects", {"path": str(api.repo.parent)})[0] == 400


def test_a_branch_that_is_not_there_is_refused_before_a_session_finds_out(api, tmp_path):
    git(tmp_path, "init", "-q", "--bare", "far.git")
    git(api.repo, "remote", "add", "origin", str(tmp_path / "far.git"))
    git(api.repo, "push", "-q", "origin", "development")
    status, said = api("POST", "/api/projects", {"path": str(api.repo), "base": "rust"})
    assert status == 409 and "no branch rust on origin" in said["error"]
    status, row = api("POST", "/api/projects", {"path": str(api.repo)})
    assert status == 200
    assert api("PATCH", f"/api/projects/{row['id']}", {"base": "rust"})[0] == 409
    git(api.repo, "push", "-q", "origin", "development:rust")
    assert api("PATCH", f"/api/projects/{row['id']}", {"base": "rust"})[1]["base"] == "rust"


@pytest.mark.parametrize("far", [True, False])
def test_a_missing_branch_is_created_and_pushed_when_you_say_so(api, tmp_path, far):
    before = git(api.repo, "rev-parse", "HEAD")
    if far:
        git(tmp_path, "init", "-q", "--bare", "far.git")
        git(api.repo, "remote", "add", "origin", str(tmp_path / "far.git"))
        git(api.repo, "push", "-q", "origin", "development")
        # a commit only this computer has stays here
        git(api.repo, "commit", "-q", "--allow-empty", "-m", "mine")
    add = {"path": str(api.repo), "base": "rust"}
    status, said = api("POST", "/api/projects", add)
    assert (status, said["missing"], said["start"], said["push"]) == (
        409,
        "rust",
        "development",
        far,
    )
    assert api("POST", "/api/projects", {**add, "base": "main", "create": True})[0] == 409
    assert api("POST", "/api/projects", {**add, "base": "a b", "create": True})[0] == 409
    assert api("POST", "/api/projects", {**add, "create": True})[1]["base"] == "rust"
    where = tmp_path / "far.git" if far else api.repo
    assert git(where, "rev-parse", "refs/heads/rust") == before
    assert git(api.repo, "branch", "--show-current") == "development"


def _lose_the_files(repo, tmp_path):
    """the real accident: a hook of a push from a worktree runs `git init` for a test"""
    git(repo, "worktree", "add", "-q", "-b", "side", str(tmp_path / "side"))
    leaked = {**os.environ, "GIT_DIR": str(repo / ".git" / "worktrees" / "side")}
    subprocess.run(["git", "init", "-q", str(tmp_path / "new")], env=leaked, check=True)
    assert git(repo, "config", "core.bare") == "true"


@pytest.mark.parametrize("moved", [False, True])
def test_a_repo_marked_as_without_files_is_repaired_when_you_say_so(api, tmp_path, moved):
    _lose_the_files(api.repo, tmp_path)
    if moved:
        # sparse checkouts turn on a config file per worktree, and git moves the mark in there
        git(tmp_path / "side", "sparse-checkout", "set", "src")
    add = {"path": str(api.repo)}
    status, said = api("POST", "/api/projects", add)
    assert (status, said["repair"]) == (409, True)
    assert api("POST", "/api/projects", {**add, "repair": True})[0] == 200
    assert git(api.repo, "status", "--short") == ""
    assert git(tmp_path / "side", "rev-parse", "--is-inside-work-tree") == "true"


def test_a_worktree_and_a_repo_without_files_are_refused(api, tmp_path):
    git(api.repo, "worktree", "add", "-q", "-b", "side", str(tmp_path / "side"))
    status, said = api("POST", "/api/projects", {"path": str(tmp_path / "side"), "repair": True})
    assert (status, said["repair"]) == (409, False)
    assert str(api.repo.resolve()) in said["error"]
    git(tmp_path, "clone", "-q", "--bare", str(api.repo), str(tmp_path / "bare" / ".git"))
    status, said = api("POST", "/api/projects", {"path": str(tmp_path / "bare"), "repair": True})
    assert (status, said["repair"]) == (409, False) and "normal clone" in said["error"]


def test_a_card_can_be_changed_until_it_starts(api, project):
    _, card = api("POST", f"/api/projects/{project['id']}/cards", {"title": " a  title "})
    assert card["title"] == "a title"
    path = f"/api/cards/{card['id']}"
    assert api("PATCH", path, {"title": "other", "body": "b"})[1]["title"] == "other"
    api.store.set_card(card["id"], status="doing")
    assert api("PATCH", path, {"title": "late"})[0] == 409
    assert api("DELETE", path)[0] == 409
    assert api("POST", f"{path}/accept")[0] == 409
    assert api("POST", f"/api/projects/{project['id']}/cards", {"title": " "})[0] == 400


@pytest.mark.posix_only
def test_saying_something_is_answered_and_streamed(api, project):
    _, session = api("POST", f"/api/projects/{project['id']}/sessions")
    stream = api.open("GET", "/api/stream")
    assert stream.readline() == b": hello\n"
    status, _ = api("POST", f"/api/sessions/{session['id']}/say", {"text": "hi"})
    assert status == 200
    line = b""
    while not line.startswith(b"data:"):
        line = stream.readline()
    assert session["id"] in json.loads(line[5:])["sessions"]
    stream.close()
    api.crew.join()
    _, rows = api("GET", f"/api/sessions/{session['id']}/messages")
    assert [m["text"] for m in rows if m["kind"] == "say"] == ["hello"]
    _, later = api("GET", f"/api/sessions/{session['id']}/messages?after={rows[-1]['id']}")
    assert later == []


def test_state_never_holds_a_credential(api, project):
    api("POST", f"/api/projects/{project['id']}/sessions")
    _, state = api("GET", "/api/state")
    [agent] = state["projects"][0]["sessions"][0]["agents"]
    assert (agent["lab"], agent["state"]) == ("claude", "idle")
    assert state["accounts"][0]["name"] == "default"
    assert "t" * 20 not in json.dumps(state)


def test_mistakes_get_an_answer(api, project):
    _, session = api("POST", f"/api/projects/{project['id']}/sessions")
    command = f"/api/sessions/{session['id']}/command"
    assert api("POST", command, {"name": "compact"})[0] == 409
    assert api("POST", command, {"words": []}) == (400, {"error": "name is missing"})
    assert api("GET", "/api/sessions/00000000/messages")[0] == 404
    assert api("GET", "/api/nothing")[0] == 404
    assert api("POST", "/api/settings", {"key": "many", "value": "1"})[0] == 400
    assert api("POST", "/api/settings", {"key": "team", "value": "nobody"})[0] == 400
    assert api("DELETE", "/api/teams/pair")[0] == 400
    assert api("PATCH", f"/api/projects/{project['id']}", {"merge": "always"})[0] == 400


def test_a_project_leaves_the_board_and_not_the_disk(api, project):
    api("POST", f"/api/projects/{project['id']}/sessions")
    status, said = api("DELETE", f"/api/projects/{project['id']}")
    assert status == 200, said
    assert api("GET", "/api/state")[1]["projects"] == []
    assert (api.repo / "a.py").exists()


def test_an_account_is_added_used_renewed_and_removed(api, project):
    login = {"lab": "claude", "name": "home", "token": "secret-token-value"}
    status, answer = api("POST", "/api/accounts", login)
    assert (status, answer) == (200, {"ok": True})
    assert profiles.read_profile_token("anthropic", "home") == "secret-token-value"
    _, session = api("POST", f"/api/projects/{project['id']}/sessions")
    assert api("POST", "/api/accounts/use", login)[0] == 200
    _, state = api("GET", "/api/state")
    assert [a["name"] for a in state["accounts"] if a["active"]] == ["home"]
    assert "secret-token" not in json.dumps(state)
    assert api("POST", "/api/accounts/renew", {**login, "token": "newer-token"})[0] == 200
    assert profiles.read_profile_token("anthropic", "home") == "newer-token"
    [agent] = api.store.agents(session["id"])
    api.store.set_agent(agent["id"], profile="home")
    # whoever ran on it goes on with another one, and the last one in use stays
    api.store.set_session(session["id"], ended=1)
    assert api("DELETE", "/api/accounts/claude/home")[0] == 200
    assert profiles.active_profile() == "default"
    profiles.mark_limited("home", 4e9)
    assert [row["name"] for row in profiles.list_profiles()] == ["default"]
    api.crew.say(session["id"], "hi")
    api.crew.join()
    assert api.store.agent(agent["id"])["profile"] == "default"
    status, answer = api("DELETE", "/api/accounts/claude/default")
    assert status == 409 and session["name"] in answer["error"]


def test_a_wrong_login_is_refused_without_repeating_it(api):
    for body in (
        {"lab": "claude", "name": "home", "token": "not a token"},
        {"lab": "codex", "name": "work", "token": '{"secret-part": 1}'},
        {"lab": "claude", "name": "../x", "token": "secret-part"},
        {"lab": "claude", "name": "Default", "token": "secret-part"},
        {"lab": "other", "name": "home", "token": "secret-part"},
        {"lab": "claude", "name": "home", "token": " "},
    ):
        status, answer = api("POST", "/api/accounts", body)
        assert status in (400, 409)
        assert "secret-part" not in answer["error"]
    assert [row["name"] for row in profiles.list_all_profiles()] == ["default"]
