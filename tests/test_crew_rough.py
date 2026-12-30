"""what goes wrong around a card: stops, limits, restarts and ends at a bad moment"""

import threading
import time

import pytest

from smortboard.cli import _only_one
from smortboard.crew import crew as crew_module
from smortboard.crew.crew import Crew
from smortboard.crew.turns import TurnFailed
from tests.fakes import deliver, git
from tests.test_crew_card import Agents, GitHub, commit, restart, risky, stubborn
from tests.test_crew_talk import reply

pytestmark = pytest.mark.posix_only


def fails_once(reason, resets_at=None):
    def answer(agent, task, workdir, n):
        if n == 1:
            raise TurnFailed(agent, reason, "", resets_at)

    return answer


def test_a_commit_nobody_reviewed_is_not_merged_by_an_accept(desk, monkeypatch):
    hub, board = GitHub(monkeypatch), desk()
    board.say("go")
    where = board.session["workdir"]
    commit(where, "late.py", "x\n")
    board.crew.accept(board.card_id)
    board.crew.join()
    assert hub.merged is None and board.card["status"] == "checking"
    assert len(board.tasks("review")) == 2
    assert board.card["sha"] == git(where, "rev-parse", "HEAD")


def test_a_moved_base_is_reviewed_again_before_the_merge(desk, monkeypatch):
    hub, board = GitHub(monkeypatch), desk()
    board.say("go")
    commit(board.repo, "other.py", "x\n")
    board.crew.accept(board.card_id)
    board.crew.join()
    assert hub.merged and len(board.tasks("review")) == 2


def test_end_keeps_what_was_committed_and_the_card_can_go_on(desk):
    board = desk(Agents(review=fails_once("STOPPED")))
    board.say("go")
    sha = git(board.session["workdir"], "rev-parse", board.session["branch"])
    board.crew.end(board.sid)
    assert board.driver.vms == {}
    assert git(board.repo, "rev-parse", board.session["branch"]) == sha
    board.say("go")
    assert board.card["status"] == "checking"
    assert "report.py" in git(board.repo, "ls-tree", "--name-only", board.card["branch"])


def test_end_keeps_a_rewritten_branch_beside_the_delivered_one(desk):
    board = desk()
    board.say("go")
    git(board.session["workdir"], "commit", "-q", "--amend", "-m", "rewritten")
    board.crew.reject(board.card_id)
    kept = git(board.repo, "branch", "--list", f"{board.session['branch']}*").split()
    assert len(kept) == 2 and board.driver.vms == {}


def test_a_rejected_card_stays_rejected_when_its_limit_resets(desk, monkeypatch):
    real = threading.Timer
    monkeypatch.setattr(
        crew_module.threading, "Timer", lambda s, run, args=(): real(0.2, run, args=args)
    )
    board = desk(Agents(build=fails_once("USAGE_LIMIT", time.time() + 900)))
    board.store.set_setting("limit", "wait")
    board.say("go")
    board.crew.reject(board.card_id)
    time.sleep(0.4)
    board.crew = Crew(board.store, lambda: board.driver, deliver, board.agents)
    assert (board.card["status"], board.card["reason"]) == ("rejected", None)
    assert board.driver.vms == {}


def test_stop_holds_even_with_a_message_waiting(desk):
    def build(agent, task, workdir, n):
        if n == 1:
            board.crew.say(board.sid, "use tabs")
            board.crew.command(board.sid, "stop", [])
            raise TurnFailed(agent, "STOPPED", "stopped")

    board = desk(Agents(build=build))
    board.say("go")
    assert len(board.tasks("build")) == 1 and board.card["reason"] == "STOPPED"
    board.say("go")
    assert board.card["status"] == "checking"


def test_stop_between_two_turns_holds(desk):
    board = desk(Agents(judge=lambda *_: board.crew.command(board.sid, "stop", [])))
    board.say("go")
    assert not board.tasks("build") and board.card["reason"] == "STOPPED"


def test_a_build_that_broke_off_after_its_commit_counts(desk):
    def build(agent, task, workdir, n):
        if n == 1:
            commit(workdir, "report.py", "done\n")
            raise TurnFailed(agent, "CRASH", "x")
        return {"summary": "it is all committed", "left_the_plan": ""}

    board = desk(Agents(build=build))
    board.say("go")
    board.say("go")
    assert board.card["status"] == "checking"


def test_a_rewritten_branch_goes_back_to_the_builder(desk):
    def build(agent, task, workdir, n):
        if n == 2:
            git(workdir, "commit", "-q", "--amend", "-m", "amended")
            return {"summary": "amended", "left_the_plan": ""}
        if "was rewritten" in task:
            ref = f"refs/heads/{board.session['branch']}"
            git(workdir, "fetch", "-q", "origin", ref)
            git(workdir, "merge", "-q", "-s", "ours", "-m", "back", "FETCH_HEAD")
            return {"summary": "brought back", "left_the_plan": ""}

    board = desk(Agents(build=build))
    board.say("go")
    board.say("change it")
    assert board.card["status"] == "checking", board.lines("ask")


def test_go_after_a_broken_landing_lands(desk, monkeypatch):
    hub, board = GitHub(monkeypatch), desk()
    board.say("go")
    built, space = len(board.tasks("build")), board.crew.room(board.sid).space()
    monkeypatch.setattr(space, "sync", lambda: 1 / 0)
    board.crew.accept(board.card_id)
    board.crew.join()
    assert board.card["reason"] == "CRASH"
    monkeypatch.undo()
    hub = GitHub(monkeypatch)
    board.say("go")
    assert hub.merged and len(board.tasks("build")) == built


def test_a_file_that_is_not_utf8_does_not_stop_a_card(desk):
    def build(agent, task, workdir, n):
        with open(f"{workdir}/a.csv", "wb") as handle:
            handle.write("caf\xe9;1\n".encode("latin-1"))
        commit(workdir, "b.py", "x\n")
        return {"summary": "built", "left_the_plan": ""}

    board = desk(Agents(build=build))
    board.say("go")
    assert board.card["status"] == "checking"


def test_an_answer_to_one_agent_settles_a_disagreement(desk):
    board = desk(Agents(judge=stubborn, revise=risky))
    board.say("go")
    assert board.card["reason"] == "DISAGREEMENT"
    board.say("use the helper", "builder")
    assert board.card["status"] == "checking"


def test_talk_answers_after_the_limit_reset(table):
    turns = []

    def answer(agent, task, workdir):
        turns.append(agent["name"])
        if len(turns) == 1:
            raise TurnFailed(agent, "USAGE_LIMIT", "", time.time() + 900)
        return reply(("user", "here it is", False))

    crew, store, session, *_ = table(answer)
    store.set_setting("limit", "wait")
    crew.say(session, "do it")
    crew.join()
    assert store.session(session)["state"] == "waiting"
    crew._timed(session)
    crew.join()
    assert len(turns) == 2 and store.messages(session)[-1]["text"] == "here it is"


def test_a_second_smortboard_on_the_same_board_is_refused(tmp_path):
    db = tmp_path / "board.db"
    with _only_one(db), pytest.raises(SystemExit, match="already runs"), _only_one(db):
        pass
    with _only_one(db):
        pass


def test_resume_goes_on_with_the_build_that_was_stopped(desk):
    def build(agent, task, workdir, n):
        if n == 1:
            board.crew.command(board.sid, "stop", [])
            # before the stop is through, which is how fast a second press can be
            board.crew.command(board.sid, "resume", [])
            raise TurnFailed(agent, "STOPPED", "stopped")

    board = desk(Agents(build=build))
    board.say("go")
    assert board.card["status"] == "checking"


def test_the_board_stops_stays_stopped_over_a_restart_and_resumes(desk):
    def build(agent, task, workdir, n):
        if n == 1:
            assert board.crew.stop_board() == 1
            raise TurnFailed(agent, "STOPPED", "stopped")

    board = desk(Agents(build=build))
    project = board.store.projects()[0]["id"]
    # as an accepted plan leaves it: it starts by itself
    ready = board.store.add_card(project, "the next one", "")["id"]
    board.store.set_card(ready, starts=1)
    alone = board.crew.new_session(project)["id"]
    board.crew.join()
    board.crew.command(alone, "stop", [])
    board.say("go")
    assert board.card["reason"] == "STOPPED"
    # one the stop had not reached when it all went down
    board.store.set_session(board.sid, state="working")
    built = len(board.tasks("build"))
    restart(board)
    assert len(board.tasks("build")) == built
    assert board.store.card(ready)["status"] == "to do"
    assert board.crew.resume_board() == 1
    board.crew.join()
    assert board.card["status"] == "checking"
    assert board.store.card(ready)["status"] == "checking"
    assert board.store.agents(alone)[0]["stopped"]
