"""from online repo: listing what gh can see, cloning a pick, and the board that ends up made"""

import json
import subprocess

import pytest

from smortboard import online_repos
from smortboard.online_repos import clone_online_repo, list_online_repos
from tests import test_server
from tests.test_server import _init_repo, _request

running_server = test_server.running_server


def _done(stdout="", returncode=0, stderr=""):
    return subprocess.CompletedProcess([], returncode, stdout=stdout, stderr=stderr)


@pytest.fixture(autouse=True)
def _gh_on_path(monkeypatch):
    monkeypatch.setattr(online_repos.shutil, "which", lambda name: "/usr/bin/gh")


def _runner(calls, *, logged_in=True, listing="[]", clone=None):
    def run(cmd, **kwargs):
        calls.append(cmd)
        if cmd[:3] == ["gh", "auth", "status"]:
            return _done(returncode=0 if logged_in else 1)
        if cmd[:3] == ["gh", "repo", "list"]:
            return _done(listing)
        if cmd[:3] == ["gh", "repo", "clone"]:
            return clone(cmd) if clone else _done()
        raise AssertionError(f"unexpected command: {cmd}")

    return run


def test_the_listing_is_reshaped_for_the_ui():
    rows = [
        {"nameWithOwner": "me/one", "isPrivate": True, "description": None},
        {"nameWithOwner": "me/two", "isPrivate": False, "description": "a thing"},
    ]
    repos = list_online_repos(_runner([], listing=json.dumps(rows)))
    assert repos == [
        {"name_with_owner": "me/one", "private": True, "description": ""},
        {"name_with_owner": "me/two", "private": False, "description": "a thing"},
    ]


def test_a_missing_gh_is_refused_with_the_fix(monkeypatch):
    monkeypatch.setattr(online_repos.shutil, "which", lambda name: None)
    with pytest.raises(ValueError, match="not installed.*gh auth login"):
        list_online_repos(_runner([]))


def test_a_logged_out_gh_is_refused_with_the_fix():
    with pytest.raises(ValueError, match="gh auth login"):
        list_online_repos(_runner([], logged_in=False))


def test_a_clone_lands_in_folder_slash_name(tmp_path):
    def clone(cmd):
        (tmp_path / "proj").mkdir()
        return _done()

    calls = []
    path = clone_online_repo("me/proj", str(tmp_path), _runner(calls, clone=clone))
    assert path == str(tmp_path.resolve() / "proj")
    assert ["gh", "repo", "clone", "me/proj", path] in calls


@pytest.mark.parametrize("bad", ["", "proj", "me/proj/extra", "me/..", "-x/proj", "me/pro j"])
def test_a_name_that_is_not_owner_slash_name_never_reaches_gh(tmp_path, bad):
    calls = []
    with pytest.raises(ValueError, match="not a github owner/name"):
        clone_online_repo(bad, str(tmp_path), _runner(calls))
    assert calls == []


def test_a_clone_never_lands_on_something_that_exists(tmp_path):
    (tmp_path / "proj").mkdir()
    calls = []
    with pytest.raises(ValueError, match="already exists"):
        clone_online_repo("me/proj", str(tmp_path), _runner(calls))
    assert calls == []


def test_a_folder_that_is_not_one_is_refused(tmp_path):
    with pytest.raises(ValueError, match="not a folder"):
        clone_online_repo("me/proj", str(tmp_path / "nope"), _runner([]))


def test_a_failed_clone_says_why(tmp_path):
    with pytest.raises(ValueError, match="the clone failed: repository not found"):
        clone_online_repo(
            "me/proj",
            str(tmp_path),
            _runner([], clone=lambda cmd: _done(returncode=1, stderr="repository not found")),
        )


# ---- through the server ------------------------------------------------------------------------


def test_the_route_lists_repos(running_server, monkeypatch):
    from smortboard.server import app

    monkeypatch.setattr(app, "list_online_repos", lambda: [{"name_with_owner": "me/x"}])
    status, body = _request(f"{running_server}/api/online-repos")
    assert status == 200 and body == [{"name_with_owner": "me/x"}]


def test_the_route_says_when_gh_is_missing(running_server, monkeypatch):
    from smortboard.server import app

    def _refuse():
        raise ValueError("gh is not installed. Install the GitHub CLI")

    monkeypatch.setattr(app, "list_online_repos", _refuse)
    status, body = _request(f"{running_server}/api/online-repos")
    assert status == 400 and "not installed" in body["error"]


def test_picking_a_repo_ends_with_a_board_a_clone_and_the_repo_row(
    running_server, tmp_path, monkeypatch
):
    from smortboard.server import app

    def fake_clone(repo, folder):
        _init_repo(tmp_path / "myrepo")
        return str(tmp_path / "myrepo")

    monkeypatch.setattr(app, "clone_online_repo", fake_clone)
    status, body = _request(
        f"{running_server}/api/boards/from-online-repo",
        "POST",
        {"repo": "me/myrepo", "folder": str(tmp_path)},
    )
    assert status == 201
    assert body["board"]["name"] == "myrepo"
    assert body["repo"]["default_branch"] == "main"
    _, repos = _request(f"{running_server}/api/boards/{body['board']['id']}/repos")
    assert [r["name"] for r in repos] == ["myrepo"]


def test_a_refused_clone_creates_no_board(running_server, tmp_path):
    status, body = _request(
        f"{running_server}/api/boards/from-online-repo",
        "POST",
        {"repo": "not-a-name", "folder": str(tmp_path)},
    )
    assert status == 400 and "owner/name" in body["error"]
    _, boards = _request(f"{running_server}/api/boards")
    assert boards == []
