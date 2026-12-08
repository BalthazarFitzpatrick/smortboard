"""git bridge: a plain clone stands in for the vm's sandbox-<name> remote"""

import subprocess
from pathlib import Path

import pytest

from smortboard.engine.git_bridge import BridgeRefused, land, pull_branch

OFF = frozenset({"main", "master", "trunk"})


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
    pulled = pull_branch(host, "t1", "card/7", OFF, expect_sha=tip)
    assert pulled.sha == tip
    assert git(host, "rev-parse", "card/7") == tip


def test_off_limit_branch_is_never_pulled(pair):
    host, _ = pair
    with pytest.raises(BridgeRefused, match="off limits"):
        pull_branch(host, "t1", "main", OFF)


def test_commit_after_the_gates_is_refused(pair):
    host, vm = pair
    reviewed = git(vm, "rev-parse", "HEAD")
    git(vm, "commit", "-q", "--allow-empty", "-m", "sneaked in after review")
    with pytest.raises(BridgeRefused, match="gates passed"):
        pull_branch(host, "t1", "card/7", OFF, expect_sha=reviewed)


def test_rewritten_history_does_not_overwrite_host_branch(pair):
    host, vm = pair
    first = pull_branch(host, "t1", "card/7", OFF).sha
    git(vm, "commit", "-q", "--amend", "-m", "rewritten")
    with pytest.raises(BridgeRefused, match="failed"):
        pull_branch(host, "t1", "card/7", OFF)
    assert git(host, "rev-parse", "card/7") == first


def test_landing_on_main_is_refused(pair):
    host, _ = pair
    result = land(host, "card/7", "main", "t", "https://example/pr/1", OFF)
    assert result.sha is None
    assert "off limits" in result.reason
