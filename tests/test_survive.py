"""a lost container, a restart at a bad moment, and going down: no work and no yes gets lost"""

import time

import pytest

from smortboard.crew.turns import TurnFailed
from smortboard.engine.workspace import Workspace
from tests.fakes import FolderDriver, git, make_repo
from tests.test_crew_card import Agents, GitHub, commit, restart, reviewed

pytestmark = pytest.mark.posix_only


def leaves(desk, at=1):
    """the board goes down in the middle of the build with this number, after a commit"""

    def build(agent, task, workdir, n):
        if n == at:
            commit(workdir, "precious.py", "x\n")
            board.crew._leaving.set()
            raise TurnFailed(agent, "STOPPED", "stopped")

    board = desk(Agents(build=build))
    return board


def holding(board, name):
    refs = git(board.repo, "for-each-ref", "--format=%(refname)").split()
    return [ref for ref in refs if name in git(board.repo, "ls-tree", "--name-only", ref)]


def test_a_container_that_is_gone_is_replaced_without_a_restart(desk):
    board = desk()
    board.say("go")
    board.driver.remove(board.session["vm"])
    board.say("also a csv")
    assert board.card["status"] == "checking", board.lines("ask")


def test_new_commits_win_over_the_old_branch_the_user_has_checked_out(desk):
    board = leaves(desk, at=2)
    board.say("go")
    git(board.repo, "checkout", "-q", board.card["branch"])
    board.say("add precious")
    board.driver.remove(board.session["vm"])
    restart(board)
    assert "precious.py" in git(board.session["workdir"], "ls-files")


def test_ending_after_a_container_that_never_got_ready_keeps_the_work(desk, monkeypatch):
    board = leaves(desk)
    board.say("go")
    board.driver.remove(board.session["vm"])

    def broken(*_):
        raise OSError("sbx hiccup")

    monkeypatch.setattr(Workspace, "prepare", broken)
    restart(board)
    board.crew.command(board.sid, "end", [])
    assert "refs/heads/" + board.session["branch"] in holding(board, "precious.py")


def test_ending_says_where_the_last_commits_went(desk):
    def build(agent, task, workdir, n):
        if n == 2:
            commit(workdir, "precious.py", "x\n")
            raise TurnFailed(agent, "CRASH", "x")

    board = desk(Agents(build=build))
    board.say("go")
    git(board.repo, "checkout", "-q", board.card["branch"])
    board.say("add precious")
    board.driver.remove(board.session["vm"])
    board.crew.command(board.sid, "end", [])
    [ref] = [ref for ref in holding(board, "precious.py") if ref.startswith("refs/heads/")]
    assert ref.removeprefix("refs/heads/") in board.lines("sys")[-2][2]


def test_a_yes_in_the_queue_survives_a_restart(desk, monkeypatch):
    hub, board = GitHub(monkeypatch), desk()
    board.say("go")
    old, old._working = board.crew, 99
    old.accept(board.card_id)
    end = time.monotonic() + 10
    while board.session["state"] != "queued" and time.monotonic() < end:
        time.sleep(0.01)
    old._leaving.set()
    restart(board)
    with old._places:
        old._working = 0
        old._places.notify_all()
    old.join()
    assert board.card["status"] == "accepted" and hub.merged


def test_an_old_yes_does_not_merge_new_work(desk, monkeypatch):
    hub = GitHub(monkeypatch)

    def review(agent, task, workdir, n):
        if n == 2:
            raise TurnFailed(agent, "CRASH", "x")
        if n == 3:
            return reviewed(("report.py", "leaks"))
        if n == 4:
            board.crew.say(board.sid, "ok")

    board = desk(Agents(review=review))
    board.say("go")
    commit(board.repo, "other.py", "x\n")
    board.crew.accept(board.card_id)
    board.crew.join()
    assert board.card["reason"] == "CRASH"
    board.say("go")
    assert (board.card["status"], hub.merged) == ("checking", None)


def test_nothing_new_starts_while_the_board_goes_down(desk, monkeypatch):
    real = Workspace.test

    def closing(self, *args):
        board.crew.close()
        return real(self, *args)

    board = desk()
    board.agents.stop_all = lambda: None
    monkeypatch.setattr(Workspace, "test", closing)
    board.say("go")
    assert not board.tasks("review") and board.session["state"] == "working"


def test_a_session_in_the_queue_stays_there_when_the_board_goes_down(desk):
    board = desk()
    board.agents.stop_all = lambda: None
    board.crew._working = 99
    board.crew.say(board.sid, "go")
    board.crew.close()
    with board.crew._places:
        board.crew._working = 0
        board.crew._places.notify_all()
    board.crew.join()
    assert not board.agents.turns
    restart(board)
    assert board.card["status"] == "checking"


def test_a_restart_while_the_container_goes_still_removes_it(desk, monkeypatch):
    GitHub(monkeypatch)
    board = desk()
    board.say("go")
    board.store.set_session(board.sid, phase="closed", state="working")
    board.store.set_card(board.card_id, status="accepted")
    restart(board)
    assert board.driver.vms == {} and board.session["ended"] == 1


def test_the_line_before_a_rewrite_is_kept_too(desk):
    def build(agent, task, workdir, n):
        if n == 1:
            commit(workdir, "precious.py", "x\n")
            raise TurnFailed(agent, "CRASH", "x")
        git(workdir, "reset", "-q", "--hard", "HEAD~1")

    board = desk(Agents(build=build))
    board.say("go")
    board.say("go")
    assert board.card["status"] == "checking", board.lines("ask")
    assert any("/older/" in ref for ref in holding(board, "precious.py"))


def test_a_copy_never_makes_the_files_of_a_branch_nobody_asked_for(tmp_path):
    repo = make_repo(tmp_path / "repo")
    git(repo, "branch", "good")
    # a link whose target is a whole text: git keeps it, but no system can make it
    text = tmp_path / "text"
    text.write_text("a line of a diary\n" * 1000)
    blob = git(repo, "hash-object", "-w", str(text))
    git(repo, "update-index", "--add", "--cacheinfo", f"120000,{blob},DIARY.md")
    git(repo, "commit", "-q", "-m", "broken")
    driver = FolderDriver(tmp_path / "vms")
    driver.vms["vm"] = tmp_path / "vm"
    driver.vms["vm"].mkdir()
    space = Workspace(driver, "vm", str(repo), "development", "good")
    copy = space.copy("reader", "refs/heads/good")
    assert git(copy, "ls-files") == "readme.md" and not git(copy, "status", "--porcelain")
    assert space.test("test -f readme.md", "refs/heads/good").passed
