"""a card end to end with scripted agents, real git, and a folder for a vm"""

import re

import pytest

from smortboard import profiles
from smortboard.crew import briefs
from smortboard.crew.card import FIXES, CardRun
from smortboard.crew.crew import Crew, Refused
from smortboard.crew.turns import TurnFailed
from smortboard.engine import git_bridge
from smortboard.engine.workspace import Workspace
from smortboard.store import Store
from tests.fakes import FolderDriver, Script, deliver, git, make_repo

pytestmark = pytest.mark.posix_only

EVIDENCE = {"kind": "file", "where": "money.py:1", "text": "round_money is there already"}


def planned(**over):
    base = {
        "approach": "the report uses round_money", "rejected": "a new helper",
        "done_when": ["totals add up"], "steps": ["add report.py", "test it"], "open_risk": "",
        "touches": [],
    }  # fmt: skip
    return {**base, **over}


class Agents:
    """good colleagues by default; a test replaces the answer of the step it is about"""

    def __init__(self, **over) -> None:
        self.over, self.count = over, {}

    def __call__(self, agent, task, workdir):
        kind = self.kind(task)
        n = self.count[(kind, agent["name"])] = self.count.get((kind, agent["name"]), 0) + 1
        made = self.over.get(kind)
        reply = made(agent, task, workdir, n) if made else None
        return reply if reply is not None else getattr(self, kind)(agent, task, workdir, n)

    @staticmethod
    def kind(task: str) -> str:
        marks = {
            "approach": "write your own approach", "plan": "then write the plan",
            "object": "look for bad design", "revise": "against your plan",
            "judge": "the builder answered your open", "answer": "the review objects:",
            "review": "in a fresh pair of eyes",
        }  # fmt: skip
        return next((name for name, mark in marks.items() if mark in task), "build")

    @staticmethod
    def numbers(task: str) -> list[int]:
        return [int(n) for n in re.findall(r"^(\d+)\. ", task, re.MULTILINE)]

    def approach(self, *_):
        return {"summary": "a helper next to the report", "files": ["report.py"], "rejected": "",
                "proof": "a test"}  # fmt: skip

    def plan(self, *_):
        return planned()

    def object(self, *_):
        claim = {"claim": "the code already has a rounding helper", "evidence": EVIDENCE}
        return {"checked": "all callers", "objections": [claim]}

    def revise(self, agent, task, *_):
        said = "i use round_money instead of a new helper"
        rows = [{"objection": n, "answer": "give in", "text": said} for n in self.numbers(task)]
        return {"answers": rows, "plan": planned()}

    def judge(self, agent, task, *_):
        return {"verdicts": self.verdicts(task), "objections": []}

    def verdicts(self, task, closed=True):
        why = "the code settles this now"
        return [{"objection": n, "closed": closed, "reason": why} for n in self.numbers(task)]

    def build(self, agent, task, workdir, n):
        commit(workdir, "report.py", f"import money\n# {n}\n")
        return {"summary": "built it", "left_the_plan": ""}

    def answer(self, agent, task, workdir, n):
        commit(workdir, "report.py", f"import money\n# fixed {n}\n")
        rows = [{"objection": o, "answer": "fixed", "text": "it does not leak any more"}
                for o in self.numbers(task)]  # fmt: skip
        return {"summary": "fixed it", "left_the_plan": "", "answers": rows}

    def review(self, agent, task, *_):
        return reviewed(verdicts=self.verdicts(task))


def reviewed(*findings, verdicts=(), tests=()):
    rows = [{"blocking": True, "file": file, "line": 1, "problem": said} for file, said in findings]
    return {"summary": "looked at it", "verdicts": list(verdicts), "findings": rows,
            "tests": list(tests)}  # fmt: skip


def argue_back(agent, task, *_):
    """answers the review without touching the code"""
    rows = [{"objection": n, "answer": "push back", "text": "that is how it was asked for"}
            for n in Agents.numbers(task)]  # fmt: skip
    return {"summary": "nothing to change", "left_the_plan": "", "answers": rows}


def commit(workdir, name, text):
    with open(f"{workdir}/{name}", "w") as handle:
        handle.write(text)
    git(workdir, "add", "-A")
    git(workdir, "commit", "-q", "-m", f"wrote {name}")


class Desk:
    def __init__(self, tmp_path, agents, test_command="true") -> None:
        self.repo = make_repo(tmp_path / "shop", {"money.py": "def round_money(x): ...\n"})
        self.store = Store(tmp_path / "board.db")
        self.driver, self.agents = FolderDriver(tmp_path / "vms"), Script(agents)
        project = self.store.add_project("shop", str(self.repo), "development", test_command)
        self.project = project["id"]
        self.crew = Crew(
            self.store, lambda: self.driver, deliver, self.agents, sleep=lambda seconds: None
        )
        self.card_id = self.store.add_card(self.project, "a report", "totals per day")["id"]
        self.sid = self.crew.open_card(self.card_id)["id"]

    def say(self, text, to="everyone"):
        self.crew.say(self.sid, text, to)
        self.crew.join()

    @property
    def card(self):
        return self.store.card(self.card_id)

    @property
    def session(self):
        return self.store.session(self.sid)

    def lines(self, *kinds):
        found = self.store.messages(self.sid)
        return [(m["kind"], m["author"], m["text"]) for m in found if m["kind"] in kinds]

    def tasks(self, kind):
        return [t for t in self.agents.turns if Agents.kind(t[1]) == kind]


def test_a_pair_plans_builds_tests_reviews_and_waits_for_a_yes(desk):
    board = desk()
    board.say("go")
    assert board.card["status"] == "checking", board.lines("ask", "sys")
    assert board.session["state"] == "done"
    assert git(board.repo, "rev-parse", board.card["branch"]) == board.card["sha"]
    [objection] = board.store.objections(board.sid)
    assert (objection["closed_by"], objection["outcome"]) == ("partner", "settled")
    assert all(step["state"] == 2 for step in board.session["steps"])
    # git was told who the user is, the vm has no identity of its own
    assert git(board.repo, "log", "-1", "--format=%s", board.card["branch"]) == "wrote report.py"


def test_solo_starts_at_once_and_reviews_itself_without_its_memory(desk):
    board = desk()
    board.crew.command(board.sid, "team", ["solo"])
    board.say("go")
    assert board.card["status"] == "checking", board.lines("ask")
    assert not board.tasks("plan")
    [(name, task, blind, _)] = board.tasks("review")
    assert (name, blind) == ("builder", True) and "real bugs only" in task


def test_a_trio_proposes_blind_and_everyone_reviews(desk):
    seen = []

    def look(agent, task, workdir, n):
        seen.append([m for m in board.store.messages(board.sid) if m["kind"] == "approach"])

    board = desk(Agents(approach=look))
    board.crew.command(board.sid, "team", ["trio"])
    board.say("go")
    assert board.card["status"] == "checking", board.lines("ask")
    assert seen == [[], [], []] and len(board.lines("approach")) == 3
    names = ["partner", "partner-2"]
    assert sorted(t[0] for t in board.tasks("object")) == names
    assert sorted(t[0] for t in board.tasks("review")) == names


def test_a_reviewer_sees_what_done_means_and_never_the_talk(desk):
    board = desk()
    board.say("go")
    [(_, task, blind, _)] = board.tasks("review")
    assert blind and "totals add up" in task
    assert "a new helper" not in task and "round_money instead" not in task


def test_what_the_user_says_meanwhile_reaches_the_reviewer(desk):
    def build(agent, task, workdir, n):
        if n == 1:
            board.crew.say(board.sid, "and never round twice")

    def review(agent, task, workdir, n):
        if "never round twice" not in task:
            return reviewed(("report.py", "rounds twice"))

    board = desk(Agents(build=build, review=review))
    board.say("go, and keep it small")
    assert board.card["status"] == "checking", board.lines("ask")
    assert "keep it small" in board.tasks("review")[0][1]
    assert "never round twice" in board.tasks("review")[-1][1]


def test_objection_with_a_made_up_file_is_only_a_note(desk):
    def bad(*_):
        proof = {"kind": "file", "where": "nothere.py:9", "text": "trust me"}
        return {"checked": "all callers", "objections": [{"claim": "bad", "evidence": proof}]}

    board = desk(Agents(object=bad))
    board.say("go")
    assert board.store.objections(board.sid) == []
    assert ("note", "partner", "bad") in board.lines("note")
    assert board.card["status"] == "checking"


def stubborn(agent, task, *_):
    why = "you only told me no"
    rows = [{"objection": n, "closed": False, "reason": why} for n in Agents.numbers(task)]
    return {"verdicts": rows, "objections": []}


def test_disagreement_that_is_easy_to_undo_goes_on_and_says_so(desk):
    board = desk(Agents(judge=stubborn))
    board.say("go")
    assert board.card["status"] == "checking"
    assert len(board.tasks("judge")) == 2
    assert board.store.objections(board.sid)[0]["outcome"] == "overruled"
    body = CardRun(board.crew.room(board.sid)).body()
    assert body.startswith("**the agents did not agree on the plan.**")


def risky(agent, task, *_):
    rows = [{"objection": n, "answer": "push back", "text": "it has to be stored that way"}
            for n in Agents.numbers(task)]  # fmt: skip
    return {"answers": rows, "plan": planned(touches=["stored data"])}


@pytest.mark.parametrize(("word", "plans"), [("use the helper that is there", 2), ("go", 1)])
def test_disagreement_about_stored_data_asks_the_user_and_the_answer_ends_it(desk, word, plans):
    board = desk(Agents(judge=stubborn, revise=risky))
    board.say("go")
    assert (board.card["status"], board.card["reason"]) == ("attention", "DISAGREEMENT")
    assert "stored data" in board.lines("ask")[-1][2]
    board.say(word)
    [objection] = board.store.objections(board.sid)
    assert (objection["closed_by"], objection["outcome"]) == ("you", "decided")
    assert board.card["status"] == "checking"
    # a word is planned in; a plain go takes the builder's plan
    assert len(board.tasks("plan")) == plans and len(board.tasks("object")) == 1


def test_red_tests_go_back_to_the_builder_and_then_to_the_user(desk):
    board = desk(test_command="false")
    board.say("go")
    assert (board.card["status"], board.card["reason"]) == ("attention", "TESTS_FAILED")
    assert len(board.tasks("build")) == 1 + FIXES
    assert not board.tasks("review")
    board.store.set_project(board.project, test_command="true")
    board.say("the command was wrong, try again")
    assert board.card["status"] == "checking"


def test_a_planted_bug_is_fixed_before_the_card_goes_on(desk):
    def review(agent, task, workdir, n):
        return reviewed(("report.py", "leaks a key")) if n == 1 else None

    board = desk(Agents(review=review))
    board.say("go")
    assert board.card["status"] == "checking"
    assert "leaks a key" in board.tasks("answer")[0][1]
    again = board.tasks("review")[1]
    assert again[2] and "it does not leak any more" in again[1]
    assert board.store.objections(board.sid)[-1]["closed_by"] == "partner"


def keeps_objecting(agent, task, *_):
    if Agents.numbers(task):
        return reviewed(verdicts=stubborn(agent, task)["verdicts"])
    return reviewed(("report.py", "leaks a key"))


def test_a_round_that_changes_nothing_asks_and_the_word_of_the_user_settles_it(desk):
    def review(agent, task, *_):
        return reviewed() if "leave the key" in task else keeps_objecting(agent, task)

    board = desk(Agents(review=review, answer=argue_back))
    board.say("go")
    assert board.card["reason"] == "REVIEW_REJECTED"
    assert "changed nothing" in board.lines("ask")[-1][2] and len(board.tasks("review")) == 2
    board.say("leave the key, it is a public one")
    assert board.card["status"] == "checking"
    assert board.store.objections(board.sid)[-1]["closed_by"] == "you"


def test_a_review_that_never_ends_asks_after_five_rounds(desk):
    board = desk(Agents(review=keeps_objecting))
    board.say("go")
    assert board.card["reason"] == "REVIEW_REJECTED"
    assert len(board.tasks("answer")) == FIXES


def test_a_good_answer_closes_a_review_objection_without_a_change(desk):
    def review(agent, task, workdir, n):
        return reviewed(("report.py", "leaks a key")) if n == 1 else None

    board = desk(Agents(review=review, answer=argue_back))
    board.say("go")
    assert board.card["status"] == "checking"
    # the same commit is not tested twice
    assert sum("fresh checkout" in text for _, _, text in board.lines("sys")) == 1


def test_a_test_that_breaks_it_counts_and_a_passing_one_has_the_last_word(desk):
    def review(agent, task, workdir, n):
        test = {
            "claim": "it is not marked as fixed",
            "path": "t.sh",
            "content": "grep fixed report.py",
        }
        rows = [{**test, "command": "sh t.sh"}, {**test, "command": "no-such-tool-here"},
                {**test, "command": "true"}]  # fmt: skip
        return reviewed(tests=rows) if n == 1 else None

    board = desk(Agents(review=review))
    board.crew.command(board.sid, "review", ["high"])
    board.say("go")
    assert board.card["status"] == "checking", board.lines("ask")
    assert "grep fixed report.py" in board.tasks("answer")[0][1]
    assert [o["closed_by"] for o in board.store.objections(board.sid)] == ["partner", "test"]


def test_builder_that_commits_nothing_ends_in_a_question(desk):
    idle = {"summary": "all good", "left_the_plan": ""}
    board = desk(Agents(build=lambda *_: idle))
    board.say("go")
    assert board.card["reason"] == "NOTHING_BUILT"
    assert briefs.UNCOMMITTED in board.tasks("build")[1][1]


def test_accept_without_a_remote_leaves_the_branch_and_removes_the_vm(desk):
    board = desk()
    board.say("go")
    board.crew.accept(board.card_id)
    board.crew.join()
    assert board.card["status"] == "accepted"
    assert board.driver.vms == {}
    assert board.session["ended"] == 1
    # the user's own branch is never written
    assert git(board.repo, "log", "-1", "--format=%s", "development") == "first"


def test_a_message_in_checking_starts_another_round(desk):
    board = desk()
    board.say("go")
    before = board.card["sha"]
    board.say("sort it by day as well")
    assert board.card["status"] == "checking"
    assert board.card["sha"] != before
    assert "sort it by day" in board.tasks("build")[-1][1]


def test_planning_low_builds_right_away(desk):
    board = desk()
    board.crew.command(board.sid, "planning", ["low"])
    board.say("go")
    assert not board.tasks("plan")
    assert board.card["status"] == "checking"


def test_base_that_moved_into_a_conflict_is_sent_to_the_builder(desk):
    def build(agent, task, workdir, n):
        if n == 1:
            git(board.repo, "checkout", "-q", "development")
            commit(board.repo, "report.py", "someone else's\n")
            return None
        assert "report.py" in task
        with pytest.raises(Exception, match="merge"):
            git(workdir, "merge", "refs/smortboard/base")
        commit(workdir, "report.py", "both\n")
        return {"summary": "merged", "left_the_plan": ""}

    board = desk(Agents(build=build))
    board.say("go")
    assert board.card["status"] == "checking", board.lines("ask")
    assert git(board.repo, "show", f"{board.card['branch']}:report.py") == "both"


def limited(agent, *_):
    raise TurnFailed(agent, "USAGE_LIMIT", "limit", None)


def test_limit_switches_the_account_when_the_setting_says_so(desk):
    profiles.add_profile("second", "s" * 40)
    seen = []

    def once(agent, task, workdir, n):
        seen.append(board.store.agent(agent["id"])["profile"])
        if len(seen) == 1:
            limited(agent)

    board = desk(Agents(plan=once))
    board.store.set_setting("limit", "switch")
    board.say("go")
    assert board.card["status"] == "checking", board.lines("ask")
    assert len(set(seen)) == 2


def test_limit_asks_and_switch_is_an_answer(desk):
    profiles.add_profile("second", "s" * 40)
    first = []

    def once(agent, *_):
        if agent["name"] == "builder" and not first:
            first.append(1)
            limited(agent)

    board = desk(Agents(revise=once))
    board.say("go")
    assert board.card["reason"] == "LIMIT"
    assert "switch" in board.lines("ask")[-1][2]
    before = {a["profile"] for a in board.store.agents(board.sid)}
    board.say("switch")
    assert board.card["status"] == "checking"
    assert {a["profile"] for a in board.store.agents(board.sid)} != before
    # the argument was over; it is not held again
    assert len(board.tasks("object")) == 1


def restart(board):
    board.crew = Crew(board.store, lambda: board.driver, deliver, board.agents, lambda s: None)
    board.crew.carry_on()
    board.crew.join()


def test_a_restart_goes_on_where_it_was(desk):
    board = desk()
    board.say("go")
    board.store.set_session(board.sid, state="working", phase="verify")
    board.store.set_card(board.card_id, status="doing")
    built = len(board.tasks("build"))
    restart(board)
    assert board.card["status"] == "checking"
    assert len(board.tasks("build")) == built


def test_going_down_in_the_middle_of_a_build_loses_nothing(desk):
    """smortboard stops, and somebody removes the container before it is started again"""

    def build(agent, task, workdir, n):
        if n == 1:
            commit(workdir, "half.py", "x\n")
            board.crew._leaving.set()
            raise TurnFailed(agent, "STOPPED", "stopped")

    board = desk(Agents(build=build))
    board.say("go")
    assert (board.session["state"], board.card["status"]) == ("working", "doing")
    board.driver.remove(board.session["vm"])
    restart(board)
    assert board.card["status"] == "checking", board.lines("ask")
    files = git(board.repo, "ls-tree", "--name-only", board.card["branch"]).split()
    assert {"half.py", "report.py"} <= set(files)


def test_what_waited_for_the_user_still_waits_after_a_restart(desk):
    board = desk(Agents(judge=stubborn, revise=risky))
    board.say("go")
    turns = len(board.agents.turns)
    restart(board)
    assert board.card["reason"] == "DISAGREEMENT" and len(board.agents.turns) == turns


def test_restarts_without_any_progress_end_in_a_question(desk):
    def build(agent, *_):
        board.crew._leaving.set()
        raise TurnFailed(agent, "STOPPED", "stopped")

    board = desk(Agents(build=build))
    board.say("go")
    for _ in range(3):
        assert board.session["state"] == "working"
        restart(board)
    assert board.card["reason"] == "RESTARTED" and len(board.tasks("build")) == 3


class GitHub:
    """gh as the bridge calls it, with one pull request"""

    def __init__(self, monkeypatch, base="development") -> None:
        self.calls, self.merged, self.base = [], None, base
        monkeypatch.setattr(git_bridge, "on_github", lambda repo: True)
        monkeypatch.setattr(git_bridge, "push", lambda repo, branch: self.calls.append("push"))
        monkeypatch.setattr(git_bridge, "open_pull", self.open)
        monkeypatch.setattr(git_bridge, "view_pull", self.view)
        monkeypatch.setattr(git_bridge, "merge_pull", self.merge)

    def open(self, repo, branch, base, title, body):
        self.calls.append("open")
        self.body = body
        return "https://github.com/x/y/pull/1"

    def view(self, repo, url):
        return git_bridge.Pull("merged" if self.merged else "open", self.base, "")

    def merge(self, repo, url, sha):
        self.merged = sha


def test_accept_merges_exactly_the_reviewed_commit(desk, monkeypatch):
    hub, board = GitHub(monkeypatch), desk()
    board.say("go")
    assert hub.merged is None and "the plan:" in hub.body
    sha = board.card["sha"]
    board.crew.accept(board.card_id)
    board.crew.join()
    assert (board.card["status"], hub.merged) == ("accepted", sha)


def test_accept_after_the_base_moved_tests_again_and_merges_that(desk, monkeypatch):
    hub, board = GitHub(monkeypatch), desk()
    board.say("go")
    before = board.card["sha"]
    commit(board.repo, "other.py", "x\n")
    board.crew.accept(board.card_id)
    board.crew.join()
    assert board.card["status"] == "accepted", board.lines("ask")
    assert hub.merged == board.card["sha"] != before


def test_free_merge_lands_by_itself_but_never_on_main(desk, monkeypatch):
    hub, board = GitHub(monkeypatch), desk()
    board.store.set_project(board.project, merge="free")
    board.say("go")
    assert board.card["status"] == "accepted" and hub.merged


def test_a_pull_request_to_main_is_left_to_the_user(desk, monkeypatch):
    hub, board = GitHub(monkeypatch, base="main"), desk()
    board.say("go")
    board.crew.accept(board.card_id)
    board.crew.join()
    assert (board.card["status"], board.card["reason"]) == ("checking", "YOURS_TO_MERGE")
    assert hub.merged is None


def test_reject_closes_the_session(desk):
    board = desk()
    board.say("go")
    board.crew.reject(board.card_id)
    assert board.card["status"] == "rejected"
    assert board.driver.vms == {}
    with pytest.raises(Refused):
        board.crew.accept(board.card_id)


def test_red_tests_are_told_even_while_an_objection_is_open(desk):
    def review(agent, task, workdir, n):
        return reviewed(("report.py", "leaks a key")) if n == 1 else None

    def answer(agent, task, workdir, n):
        if n == 1:
            commit(workdir, "broken", "x")
            return argue_back(agent, task)
        git(workdir, "rm", "-q", "broken")
        git(workdir, "commit", "-q", "-m", "mended")
        return argue_back(agent, task)

    board = desk(Agents(review=review, answer=answer), test_command="test ! -e broken")
    board.say("go")
    assert board.card["status"] == "checking", board.lines("ask")
    second = board.tasks("answer")[1][1]
    assert "fails on a fresh checkout" in second and "leaks a key" in second


def test_what_is_said_after_a_hold_in_the_tests_is_built(desk):
    board = desk()
    board.say("go")
    board.store.set_session(board.sid, state="working", phase="verify")
    board.store.set_card(board.card_id, status="doing")
    board.crew = Crew(board.store, lambda: board.driver, deliver, board.agents)
    board.say("also add a csv export")
    assert board.card["status"] == "checking", board.lines("ask")
    assert "csv export" in board.tasks("build")[-1][1]
    assert "csv export" in board.tasks("review")[-1][1]


def test_a_free_merge_waits_for_what_was_said_during_the_review(desk, monkeypatch):
    hub = GitHub(monkeypatch)

    def review(agent, task, workdir, n):
        if n == 1:
            board.crew.say(board.sid, "wait, use cents not euros")

    board = desk(Agents(review=review))
    board.store.set_project(board.project, merge="free")
    board.say("go")
    assert board.card["status"] == "accepted", board.lines("ask")
    assert "use cents" in board.tasks("build")[-1][1] and hub.merged == board.card["sha"]
    assert len(board.tasks("review")) == 2


def test_a_stop_during_the_tests_keeps_it_from_merging(desk, monkeypatch):
    hub, real = GitHub(monkeypatch), Workspace.test

    def slow(self, *args):
        if not board.lines("ask"):
            board.crew.command(board.sid, "stop", [])
        return real(self, *args)

    monkeypatch.setattr(Workspace, "test", slow)
    # nobody has a turn after the tests: the review is what would notice otherwise
    monkeypatch.setattr(CardRun, "_review", lambda self, sha: None)
    board = desk()
    board.store.set_project(board.project, merge="free")
    board.say("go")
    assert (board.card["reason"], hub.merged) == ("STOPPED", None)
    board.say("go")
    assert board.card["status"] == "accepted" and hub.merged


def test_a_message_from_before_the_question_is_no_answer_to_it(desk):
    said = []

    def review(agent, task, *_):
        if Agents.numbers(task) and not said:
            said.append(1)
            board.crew.say(board.sid, "nice progress so far", "partner")
        return keeps_objecting(agent, task)

    # the message makes one more round, and then the question stands until it is answered
    board = desk(Agents(review=review, answer=argue_back, build=lambda *_: None))
    board.say("go")
    assert board.card["reason"] == "REVIEW_REJECTED"
    assert not [o for o in board.store.objections(board.sid) if o["closed_by"] == "you"]


def test_a_word_during_the_last_judging_does_not_settle_stored_data(desk):
    def judge(agent, task, workdir, n):
        if n == 2:
            board.crew.say(board.sid, "please also check the callers", "partner")
        return stubborn(agent, task)

    board = desk(Agents(judge=judge, revise=risky))
    board.say("go")
    assert board.card["reason"] == "DISAGREEMENT", board.lines("ask")
    assert board.store.objections(board.sid)[0]["closed_by"] is None
    board.say("use the helper that is there")
    assert board.card["status"] == "checking"
    # and the reviewers get to read it all the same
    assert "check the callers" in board.tasks("review")[0][1]


def test_a_review_that_broke_off_does_not_object_twice(desk, monkeypatch):
    real, hit = Workspace.test, []

    def away(self, command, ref=None, extra=None):
        if extra and not hit:
            hit.append(1)
            raise OSError("sbx went away")
        return real(self, command, ref, extra)

    monkeypatch.setattr(Workspace, "test", away)
    test = {"claim": "it breaks", "path": "t.sh", "content": "true", "command": "sh t.sh"}
    board = desk(Agents(review=lambda a, t, w, n: reviewed(("report.py", "leaks"), tests=[test]) if n == 1 else None))  # fmt: skip
    board.crew.command(board.sid, "review", ["high"])
    board.say("go")
    assert board.card["reason"] == "CRASH"
    board.say("go")
    assert [o["claim"] for o in board.store.objections(board.sid)].count("leaks") == 1
    assert board.card["status"] == "checking"


def test_objections_of_an_agent_that_left_do_not_ask_the_user(desk):
    def revise(agent, task, workdir, n):
        if n == 1:
            board.crew.command(board.sid, "fire", ["partner"])
        return risky(agent, task)

    board = desk(Agents(revise=revise))
    board.say("go")
    assert board.card["status"] == "checking", board.lines("ask")
    assert board.store.objections(board.sid)[0]["outcome"] == "dropped"


def test_firing_an_agent_at_work_goes_on_with_the_others(desk):
    def review(agent, task, workdir, n):
        if agent["name"] == "partner-2":
            board.crew.command(board.sid, "fire", ["partner-2"])
            raise TurnFailed(agent, "STOPPED", "stopped")

    board = desk(Agents(review=review))
    board.crew.command(board.sid, "team", ["trio"])
    board.say("go")
    assert board.card["status"] == "checking", board.lines("ask")


def test_an_objection_handed_over_late_is_still_judged(desk):
    def review(agent, task, workdir, n):
        if agent["name"] == "partner-2":
            if n == 1:
                return reviewed(("report.py", "leaks a key"))
            raise TurnFailed(agent, "CRASH", "x")

    board = desk(Agents(review=review, answer=argue_back))
    board.crew.command(board.sid, "team", ["trio"])
    board.crew.command(board.sid, "review", ["medium"])
    board.say("go")
    assert board.card["reason"] == "CRASH"
    board.crew.command(board.sid, "fire", ["partner-2"])
    board.say("go")
    assert board.card["status"] == "checking", board.lines("ask")
    assert board.store.objections(board.sid)[-1]["closed_by"] == "partner"


def test_a_planned_step_may_be_called_like_one_of_ours(desk):
    def plan(*_):
        return planned(steps=["review", "run the tests", "write it"])

    def build(agent, task, workdir, n):
        run.mark(2, number=3)
        seen.append([s["state"] for s in board.session["steps"]])

    seen = []
    board = desk(Agents(plan=plan, revise=lambda a, t, *_: {**Agents().revise(a, t), "plan": plan()}, build=build))  # fmt: skip
    run = CardRun(board.crew.room(board.sid))
    board.say("go")
    assert seen == [[2, 0, 0, 2, 0, 0, 0]]
    assert all(s["state"] == 2 for s in board.session["steps"])


def test_only_the_first_review_writes_new_tests_until_the_user_wants_more(desk):
    board = desk(Agents(review=lambda a, t, w, n: reviewed(("report.py", "leaks")) if n == 1 else None))  # fmt: skip
    board.crew.command(board.sid, "review", ["high"])
    board.say("go")
    first, second = [task for _, task, _, _ in board.tasks("review")]
    assert "try to break it" in first and "try to break it" not in second
    assert "what changed since" in second
    board.say("sort it by day as well")
    assert "try to break it" in board.tasks("review")[-1][1]


def test_the_same_finding_counts_again_after_a_change(desk):
    def review(agent, task, workdir, n):
        return reviewed(("report.py", "leaks a key")) if n in (1, 3) else None

    board = desk(Agents(review=review))
    board.say("go")
    board.say("sort it by day as well")
    assert board.card["status"] == "checking"
    claims = [o["claim"] for o in board.store.objections(board.sid)]
    assert claims.count("leaks a key") == 2
