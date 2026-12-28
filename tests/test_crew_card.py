"""a card end to end with scripted agents, real git, and a folder for a vm"""

import pytest

from smortboard import profiles
from smortboard.crew import briefs
from smortboard.crew.crew import Crew, Refused
from smortboard.crew.turns import TurnFailed
from smortboard.engine import git_bridge
from smortboard.store import Store
from tests.fakes import FolderDriver, Script, deliver, git, make_repo

pytestmark = pytest.mark.posix_only

EVIDENCE = {"kind": "file", "where": "money.py:1", "text": "round_money is there already"}


def approach(**over):
    base = {
        "summary": "add a helper next to the report", "files": ["report.py"], "rejected": "",
        "proof": "a test", "trivial": False, "touches": [],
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
            "approach": "write your own approach", "attack": "you have now seen both",
            "answer": "answer every open objection", "verdict": "the answers to your open",
            "settle": "still open after two rounds", "note": "write the design note",
            "sign": "here is the design note", "review": "in a fresh pair of eyes",
        }  # fmt: skip
        return next((name for name, mark in marks.items() if mark in task), "build")

    def approach(self, *_):
        return approach()

    def attack(self, agent, *_):
        if agent["name"] == "builder":
            return {"checked": "the reviewer's files and their callers", "objections": []}
        claim = {"claim": "the code already has a rounding helper", "evidence": EVIDENCE}
        return {"checked": "all callers", "objections": [claim]}

    def answer(self, agent, task, *_):
        said = "i use round_money instead of a new helper"
        return {"answers": [{"objection": 1, "answer": "give in", "text": said}]}

    def verdict(self, *_):
        row = {"objection": 1, "closed": True, "reason": "the helper is used now"}
        return {"verdicts": [row], "objections": []}

    def settle(self, *_):
        row = {"objection": 1, "possible": False, "path": "", "content": "", "command": ""}
        return {"tests": [row]}

    def note(self, *_):
        return {
            "approach": "the report uses round_money", "rejected": "a new helper",
            "steps": ["add report.py", "test it"], "tests": ["totals add up"], "open_risk": "",
        }  # fmt: skip

    def sign(self, *_):
        return {"signed": True, "missing": ""}

    def build(self, agent, task, workdir, n):
        commit(workdir, "report.py", f"import money\n# {n}\n")
        return {"summary": "built it", "left_the_note": ""}

    def review(self, *_):
        return {"summary": "fine", "findings": []}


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


@pytest.fixture
def desk(tmp_path):
    made = []

    def make(agents=None, **opts):
        made.append(Desk(tmp_path, agents or Agents(), **opts))
        return made[-1]

    yield make
    for one in made:
        one.crew.join()
        one.store.close()


def test_card_is_argued_built_tested_reviewed_and_waits_for_a_yes(desk):
    board = desk()
    board.say("go")
    assert board.card["status"] == "checking", board.lines("ask", "sys")
    assert board.session["state"] == "done"
    assert git(board.repo, "rev-parse", board.card["branch"]) == board.card["sha"]
    [objection] = board.store.objections(board.sid)
    assert (objection["closed_by"], objection["outcome"]) == ("reviewer", "settled")
    assert all(step["state"] == 2 for step in board.session["steps"])
    # git was told who the user is, the vm has no identity of its own
    assert git(board.repo, "log", "-1", "--format=%s", board.card["branch"]) == "wrote report.py"


def test_neither_approach_is_visible_before_both_are_in(desk):
    seen = []

    def look(agent, task, workdir, n):
        seen.append([m for m in board.store.messages(board.sid) if m["kind"] == "approach"])

    board = desk(Agents(approach=look))
    board.say("go")
    assert seen == [[], []]
    assert len(board.lines("approach")) == 2


def test_two_trivial_approaches_skip_the_argument(desk):
    board = desk(Agents(approach=lambda *_: approach(trivial=True)))
    board.say("go")
    assert board.card["status"] == "checking"
    assert not board.tasks("attack") and not board.tasks("note")


def test_objection_with_a_made_up_file_is_only_a_note(desk):
    def attack(agent, *_):
        proof = {"kind": "file", "where": "nothere.py:9", "text": "trust me"}
        return {"checked": "all callers", "objections": [{"claim": "bad", "evidence": proof}]}

    board = desk(Agents(attack=attack))
    board.say("go")
    assert board.store.objections(board.sid) == []
    assert ("note", "reviewer", "bad") in board.lines("note")
    assert board.card["status"] == "checking"


def stubborn(*_):
    row = {"objection": 1, "closed": False, "reason": "you only told me no"}
    return {"verdicts": [row], "objections": []}


def test_disagreement_that_is_easy_to_undo_goes_on_and_says_so(desk):
    board = desk(Agents(verdict=stubborn))
    board.say("go")
    assert board.card["status"] == "checking"
    assert len(board.tasks("verdict")) == 2
    assert board.store.objections(board.sid)[0]["outcome"] == "overruled"
    from smortboard.crew.card import CardRun

    body = CardRun(board.crew.room(board.sid)).body()
    assert body.startswith("**the agents did not agree on this.**")


def test_disagreement_about_stored_data_asks_the_user_and_the_answer_ends_it(desk):
    board = desk(Agents(verdict=stubborn, approach=lambda *_: approach(touches=["stored data"])))
    board.say("go")
    assert (board.card["status"], board.card["reason"]) == ("attention", "DISAGREEMENT")
    assert "stored data" in board.lines("ask")[-1][2]
    board.say("use the helper that is there")
    [objection] = board.store.objections(board.sid)
    assert (objection["closed_by"], objection["outcome"]) == ("you", "decided")
    assert board.card["status"] == "checking"
    assert len(board.tasks("attack")) == 2


@pytest.mark.parametrize(
    ("command", "outcome"), [("test -e proof.txt && exit 1", "upheld"), ("true", "wrong")]
)
def test_a_test_settles_what_talk_could_not(desk, command, outcome):
    def settle(*_):
        row = {"objection": 1, "possible": True, "path": "proof.txt", "content": "x"}
        return {"tests": [{**row, "command": command}]}

    board = desk(Agents(verdict=stubborn, settle=settle))
    board.say("go")
    [objection] = board.store.objections(board.sid)
    assert (objection["closed_by"], objection["outcome"]) == ("test", outcome)
    assert board.card["status"] == "checking"


def test_a_command_that_does_not_exist_proves_nothing(desk):
    def settle(*_):
        row = {"objection": 1, "possible": True, "path": "p.txt", "content": "x"}
        return {"tests": [{**row, "command": "no-such-tool-here"}]}

    board = desk(Agents(verdict=stubborn, settle=settle))
    board.say("go")
    assert board.store.objections(board.sid)[0]["closed_by"] == "smortboard"


def test_red_tests_go_back_to_the_builder_twice_and_then_to_the_user(desk):
    board = desk(test_command="false")
    board.say("go")
    assert (board.card["status"], board.card["reason"]) == ("attention", "TESTS_FAILED")
    assert len(board.tasks("build")) == 3
    assert not board.tasks("review")
    board.store.set_project(board.project, test_command="true")
    board.say("the command was wrong, try again")
    assert board.card["status"] == "checking"


def test_a_blocking_finding_is_fixed_before_the_card_goes_on(desk):
    def review(agent, task, workdir, n):
        found = {"blocking": True, "file": "report.py", "line": 1, "problem": "leaks a key"}
        return {"summary": "one problem", "findings": [found] if n == 1 else []}

    board = desk(Agents(review=review))
    board.say("go")
    assert board.card["status"] == "checking"
    assert "leaks a key" in board.tasks("build")[1][1]
    assert all(blind for _, _, blind, _ in board.tasks("review"))


def test_builder_that_commits_nothing_ends_in_a_question(desk):
    idle = {"summary": "all good", "left_the_note": ""}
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


def test_straight_builds_without_a_design_round(desk):
    board = desk()
    board.crew.command(board.sid, "design", ["straight"])
    board.say("go")
    assert not board.tasks("approach")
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
        return {"summary": "merged", "left_the_note": ""}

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

    board = desk(Agents(approach=once))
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

    board = desk(Agents(note=once))
    board.say("go")
    assert board.card["reason"] == "LIMIT"
    assert "switch" in board.lines("ask")[-1][2]
    before = {a["profile"] for a in board.store.agents(board.sid)}
    board.say("switch")
    assert board.card["status"] == "checking"
    assert {a["profile"] for a in board.store.agents(board.sid)} != before
    # the argument was over; it is not held again
    assert len(board.tasks("attack")) == 2


def test_spend_cap_stops_the_card_until_the_user_lifts_it(desk):
    def pricey(agent, *_):
        board.store.spend(agent["id"], 10, 3.0)

    board = desk(Agents(approach=pricey))
    board.store.set_setting("cap", "$5")
    board.say("go")
    assert board.card["reason"] == "SPEND_CAP"
    board.say("no")
    assert board.card["reason"] == "SPEND_CAP"
    board.say("go")
    assert board.card["status"] == "checking"


def test_restart_asks_and_goes_on_where_it_was(desk):
    board = desk()
    board.say("go")
    board.store.set_session(board.sid, state="working", phase="verify")
    board.store.set_card(board.card_id, status="doing")
    board.crew = Crew(board.store, lambda: board.driver, deliver, board.agents)
    assert board.card["reason"] == "RESTARTED"
    built = len(board.tasks("build"))
    board.say("go")
    assert board.card["status"] == "checking"
    assert len(board.tasks("build")) == built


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
    assert hub.merged is None and "design note" in hub.body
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
