"""git bridge: a plain clone stands in for the vm's sandbox-<name> remote"""

import json
import subprocess
from pathlib import Path

import pytest

from smortboard.engine import git_bridge
from smortboard.engine.git_bridge import BridgeRefused, merge_pull, open_pull, pull_branch, push
from tests.fakes import make_repo


def git(repo: Path, *args: str) -> str:
    done = subprocess.run(
        ["git", "-C", str(repo), "-c", "user.name=t", "-c", "user.email=t@t", *args],
        capture_output=True,
        text=True,
        check=True,
    )
    return done.stdout.strip()


@pytest.fixture
def pair(tmp_path):
    host = tmp_path / "host"
    host.mkdir()
    git(host, "init", "-q", "-b", "main")
    git(host, "commit", "-q", "--allow-empty", "-m", "base")
    vm = tmp_path / "vm"
    subprocess.run(["git", "clone", "-q", str(host), str(vm)], check=True)
    git(host, "remote", "add", "sandbox-t1", str(vm))
    git(vm, "checkout", "-q", "-b", "card/7")
    (vm / "a.txt").write_text("a")
    git(vm, "add", "a.txt")
    git(vm, "commit", "-q", "-m", "work")
    return host, vm


def test_commit_made_in_vm_appears_on_host_branch(pair):
    host, vm = pair
    tip = git(vm, "rev-parse", "HEAD")
    pulled = pull_branch(host, "t1", "card/7", expect_sha=tip)
    assert pulled == tip
    assert git(host, "rev-parse", "card/7") == tip


def test_off_limit_branch_is_never_pulled(pair):
    host, _ = pair
    with pytest.raises(BridgeRefused, match="off limits"):
        pull_branch(host, "t1", "main")


def test_commit_after_the_gates_is_refused(pair):
    host, vm = pair
    reviewed = git(vm, "rev-parse", "HEAD")
    git(vm, "commit", "-q", "--allow-empty", "-m", "sneaked in after review")
    with pytest.raises(BridgeRefused, match="checks passed"):
        pull_branch(host, "t1", "card/7", expect_sha=reviewed)


def test_rewritten_history_does_not_overwrite_host_branch(pair):
    host, vm = pair
    first = pull_branch(host, "t1", "card/7")
    git(vm, "commit", "-q", "--amend", "-m", "rewritten")
    with pytest.raises(BridgeRefused, match="rewritten"):
        pull_branch(host, "t1", "card/7")
    assert git(host, "rev-parse", "card/7") == first


def test_main_is_never_pushed(pair):
    host, _ = pair
    with pytest.raises(BridgeRefused, match="off limits"):
        push(host, "main")


@pytest.fixture
def gh(monkeypatch):
    """records every gh call; answers maps a subcommand to (exit code, stdout)"""
    calls, answers = [], {}

    def run(argv, cwd):
        body = Path(argv[argv.index("--body-file") + 1]) if "--body-file" in argv else None
        calls.append((argv[1:3], argv, body and body.read_text()))
        code, out = answers.get(argv[2], (0, ""))
        return subprocess.CompletedProcess(argv, code, out, "it said no")

    monkeypatch.setattr(git_bridge, "_run", run)
    return calls, answers


@pytest.mark.parametrize("base", ["main", "master", "trunk"])
def test_a_pull_request_based_on_main_is_never_merged(gh, base):
    calls, answers = gh
    view = {"state": "OPEN", "baseRefName": base, "headRefOid": "a"}
    answers["view"] = (0, json.dumps(view))
    with pytest.raises(BridgeRefused, match="yours to merge"):
        merge_pull("/repo", "url", "a")
    assert [call[0] for call in calls] == [["pr", "view"]]


def test_a_merge_is_pinned_to_the_commit(gh):
    calls, answers = gh
    view = {"state": "OPEN", "baseRefName": "development", "headRefOid": "a"}
    answers["view"] = (0, json.dumps(view))
    merge_pull("/repo", "url", "abc")
    assert calls[-1][1][-2:] == ["--match-head-commit", "abc"]


def test_an_open_pull_request_is_reused(gh):
    calls, answers = gh
    answers["list"] = (0, json.dumps([{"url": "https://x/1", "baseRefName": "development"}]))
    assert open_pull("/repo", "card/7", "development", "t", "new text") == "https://x/1"
    assert [call[0][1] for call in calls] == ["list", "edit"]
    assert calls[-1][2] == "new text"


def test_a_new_pull_request_gets_its_body_from_a_file(gh):
    calls, answers = gh
    answers["list"], answers["create"] = (0, "[]"), (0, "https://x/2\n")
    assert open_pull("/repo", "card/7", "development", "t", "git push origin main") == "https://x/2"
    assert calls[-1][2] == "git push origin main"
    assert "git push origin main" not in calls[-1][1]


def test_a_push_takes_the_saved_copy_when_the_branch_is_not_delivered(tmp_path):
    repo, bare = make_repo(tmp_path / "repo"), tmp_path / "origin.git"
    bare.mkdir()
    git(bare, "init", "-q", "--bare")
    git(repo, "remote", "add", "origin", str(bare))
    with pytest.raises(BridgeRefused, match="nothing is committed"):
        git_bridge.push(repo, "card/one")
    git(repo, "update-ref", "refs/smortboard/card/one", "HEAD")
    git_bridge.push(repo, "card/one")
    assert git(bare, "rev-parse", "card/one") == git(repo, "rev-parse", "HEAD")
