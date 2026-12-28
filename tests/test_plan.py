"""the plan: two people writing at once, what an approval does, and cards that wait for others"""

import pytest

from smortboard.crew import crew as crews
from smortboard.crew import plan as plans
from smortboard.crew.crew import Refused
from smortboard.crew.plan import PlanError
from smortboard.store import Store
from tests.fakes import git
from tests.test_crew_card import Agents, Desk, commit, restart


def card(key, body="why", after=(), title=None):
    return {"key": key, "title": title or f"the {key}", "body": body, "after": list(after)}


@pytest.fixture
def store(tmp_path):
    with Store(tmp_path / "board.db") as store:
        store.home = store.add_project("shop", str(tmp_path), "development")["id"]
        yield store


def write(store, text="goal\n\nend", cards=(), author="you", base=None):
    base = (store.plan(store.home) or {"number": 0})["number"] if base is None else base
    return plans.save(store, store.home, author, base, text, list(cards))


def test_an_old_database_gets_the_plan_and_keeps_what_it_has(tmp_path, monkeypatch):
    from smortboard.store import api, schema

    monkeypatch.setattr(api, "MIGRATIONS", schema.MIGRATIONS[:1])
    monkeypatch.setattr(Store, "add_project", Store.add_project)
    with Store(tmp_path / "old.db") as old:
        project = old.add_project("shop", "/shop", "development")
    monkeypatch.undo()
    with Store(tmp_path / "old.db") as new:
        assert new.projects() == [project] and new.plan(project["id"]) is None


def test_two_changes_at_once_are_put_together(store):
    first, _ = write(store, "goal\n\nmiddle\n\nend", [card("a"), card("b", "one\n\ntwo\n\nthree")])
    write(store, "goal, by you\n\nmiddle\n\nend", [card("a"), card("b", "ONE\n\ntwo\n\nthree")])
    theirs = [card("a", title="a better a"), card("b", "one\n\ntwo\n\nTHREE"), card("c")]
    made, lost = write(store, "goal\n\nmiddle\n\nend, by it", theirs, "planner", first["number"])
    assert lost == [] and made["number"] == 3
    assert made["text"] == "goal, by you\n\nmiddle\n\nend, by it"
    rows = {row["key"]: row for row in made["cards"]}
    assert rows["a"]["title"] == "a better a" and "c" in rows
    assert rows["b"]["body"] == "ONE\n\ntwo\n\nTHREE"


@pytest.mark.parametrize("last", ["you", "planner"])
def test_on_the_same_line_yours_stays_and_the_other_is_handed_back(store, last):
    first, _ = write(store, "goal\n\nrust")
    other = "planner" if last == "you" else "you"
    said = {"you": "goal\n\ngo", "planner": "goal\n\nzig"}
    write(store, said[other], author=other, base=first["number"])
    made, lost = write(store, said[last], author=last, base=first["number"])
    assert (made["text"], lost) == ("goal\n\ngo", ["zig"])


def test_a_card_one_drops_while_the_other_works_on_it_stays(store):
    first, _ = write(store, cards=[card("a"), card("b"), card("c", after=["b"])])
    write(store, cards=[card("a"), card("b", "more")], author="you")
    made, _ = write(store, cards=[card("a", after=[])], author="planner", base=first["number"])
    assert [row["key"] for row in made["cards"]] == ["a", "b"]


def test_two_new_cards_with_one_key_are_both_kept(store):
    first, _ = write(store, cards=[card("a")])
    write(store, cards=[card("a"), card("b", "yours")])
    made, _ = write(store, cards=[card("a"), card("b", "its")], author="planner",
                    base=first["number"])  # fmt: skip
    assert {row["key"]: row["body"] for row in made["cards"]} == {
        "a": "why", "b": "yours", "b-2": "its",
    }  # fmt: skip


@pytest.mark.parametrize(
    ("cards", "said"),
    [
        ([card("a", after=["b"]), card("b", after=["a"])], "wait for each other"),
        ([card("a", after=["x"])], "no such card"),
        ([card("a"), card("a")], "two cards"),
        ([card("A b")], "small letters"),
        ([card("a", title=" ")], "needs a title"),
    ],
)
def test_a_plan_that_cannot_work_is_refused(store, cards, said):
    with pytest.raises(PlanError, match=said):
        write(store, cards=cards)
    assert store.plan(store.home) is None


# ---- approving it, with scripted agents


def reply(*said, text="", cards=()):
    rows = [{"drop": False, **row} for row in cards]
    messages = [{"to": "user", "text": line, "needs_an_answer": False} for line in said]
    return {"messages": messages, "text": text, "cards": rows}


class Planned(Desk):
    """a desk whose first planner turn writes a plan with these cards"""

    def __init__(self, tmp_path, *cards, talk=None) -> None:
        def planning(agent, task, workdir, n):
            answer = talk(agent, task, workdir, n) if talk else None
            return answer or reply("here it is", text="the goal", cards=cards if n == 1 else ())

        super().__init__(tmp_path, PlanAgents(talk=planning))
        self.store.remove_card(self.card_id)
        self.sid = self.crew.open_plan(self.project)["id"]
        if cards:
            self.say("plan it")

    @property
    def plan(self):
        return plans.current(self.store, self.project)

    @property
    def cards(self):
        return {c["plan_key"] or c["title"]: c for c in self.store.cards(self.project)}

    def approve(self, start=False):
        self.crew.approve(self.project, self.plan["number"], start)
        self.crew.join()

    def edit(self, **change):
        return plans.edit(self.store, self.project, self.plan["number"], change)

    def merge(self, key):
        """accepts a card of this repo without github, and merges its branch as the user would"""
        self.crew.accept(self.cards[key]["id"])
        self.crew.join()
        git(self.repo, "merge", "-q", "--no-edit", self.cards[key]["branch"])


class PlanAgents(Agents):
    @staticmethod
    def kind(task):
        return "talk" if "besides talking you write the plan" in task else Agents.kind(task)


pytestmark = pytest.mark.posix_only


def test_an_approval_makes_exactly_the_cards_that_were_shown(tmp_path):
    board = Planned(tmp_path, card("a"), card("b", after=["a"]))
    assert board.cards == {} and board.plan["text"] == "the goal"
    shown = [(r["what"], r["key"]) for r in plans.difference(board.store, board.project)]
    assert shown == [("new", "a"), ("new", "b")]
    number = board.plan["number"]
    board.edit(card={"key": "a", "title": "the a, with more"})
    with pytest.raises(Refused, match="changed meanwhile"):
        board.crew.approve(board.project, number, False)
    board.approve()
    assert board.cards["a"]["title"] == "the a, with more"
    assert board.cards["b"]["waits_for"] == [board.cards["a"]["id"]]
    assert plans.difference(board.store, board.project) == []
    # nothing was asked to start, and the plan's own container is gone
    assert {c["status"] for c in board.cards.values()} == {"to do"} and board.driver.vms == {}


def test_a_new_plan_changes_and_drops_only_what_has_not_started(tmp_path):
    board = Planned(tmp_path, card("a"), card("b"), card("c"))
    board.approve()
    board.store.set_card(board.cards["a"]["id"], status="doing")
    for change in ({"card": {"key": "a", "title": "other"}}, {"drop": "a"}):
        with pytest.raises(PlanError, match="has started"):
            board.edit(**change)
    board.edit(card={"key": "b", "title": "other b"})
    board.edit(drop="c")
    # b starts before the change is approved: it stays the way it started
    board.store.set_card(board.cards["b"]["id"], status="doing")
    assert [r["what"] for r in plans.difference(board.store, board.project)] == ["dropped"]
    board.approve()
    assert sorted(board.cards) == ["a", "b"] and board.cards["b"]["title"] == "the b"


def test_a_card_that_waits_starts_by_itself_only_once_the_other_is_merged(tmp_path, monkeypatch):
    monkeypatch.setattr(crews, "MERGE_LOOK_SECONDS", 0.05)
    board = Planned(tmp_path, card("a"), card("b", after=["a"]), card("c", after=["b"]))
    board.approve(start=True)
    assert board.cards["a"]["status"] == "checking"
    assert board.cards["b"]["status"] == "to do"
    board.crew.accept(board.cards["a"]["id"])
    board.crew.join()
    # accepted, but without github the branch is the user's to merge
    assert board.cards["b"]["status"] == "to do"
    git(board.repo, "merge", "-q", "--no-edit", board.cards["a"]["branch"])
    wait_for(lambda: board.cards["b"]["status"] == "checking")
    assert board.cards["c"]["status"] == "to do"
    session = board.store.session_of(board.cards["b"]["id"])
    assert "now that `the a` is merged" in str(board.store.messages(session["id"]))
    # it was built on top of what it waited for
    git(board.repo, "merge-base", "--is-ancestor", board.cards["a"]["sha"], board.cards["b"]["sha"])


def wait_for(ready):
    import time

    end = time.monotonic() + 20
    while not ready():
        assert time.monotonic() < end
        time.sleep(0.05)


def test_a_waiting_card_also_starts_after_a_restart_or_when_the_other_goes(tmp_path):
    board = Planned(tmp_path, card("a"), card("b", after=["a"]), card("c"), card("d", after=["c"]))
    board.approve()
    for key in ("b", "d"):
        board.store.set_card(board.cards[key]["id"], starts=1)
    commit(board.repo, "a.py", "x\n")
    sha = git(board.repo, "rev-parse", "HEAD")
    board.store.set_card(board.cards["a"]["id"], status="accepted", sha=sha)
    restart(board)
    assert board.cards["b"]["status"] == "checking" and board.cards["d"]["status"] == "to do"
    gone = board.cards["c"]
    board.store.remove_card(gone["id"])
    board.crew.start_ready(board.project)
    board.crew.join()
    assert board.cards["d"]["status"] == "checking"


def test_a_restart_right_after_a_card_was_to_start_starts_it(tmp_path, monkeypatch):
    board = Planned(tmp_path, card("a"))
    monkeypatch.setattr(board.crew, "_wake", lambda *_: None)
    board.approve(start=True)
    assert board.cards["a"]["status"] == "to do"
    restart(board)
    assert board.cards["a"]["status"] == "checking"


def test_your_edit_during_a_turn_and_its_edit_are_both_there(tmp_path):
    def talk(agent, task, workdir, n):
        if n == 2:
            board.edit(text="the goal\n\nand yours")
            return reply("one more card", cards=[card("b")])
        if n == 3:
            assert "+and yours" not in task and "and yours" in task

    board = Planned(tmp_path, card("a"), talk=talk)
    board.say("add b")
    assert board.plan["text"] == "the goal\n\nand yours"
    assert [row["key"] for row in board.plan["cards"]] == ["a", "b"]
    board.edit(text="the goal\n\nchanged again")
    board.say("and now?")
    task = board.tasks("talk")
    assert "changed again" in board.agents.turns[-1][1], task


def test_the_partner_reads_the_newest_base_and_what_became_of_the_cards(tmp_path):
    seen = []

    def talk(agent, task, workdir, n):
        seen.append((task, git(workdir, "ls-files"), git(workdir, "status", "--porcelain")))
        (commit(workdir, "mine.py", "x\n") if n == 1 else None)

    board = Planned(tmp_path, card("a"), talk=talk)
    board.approve(start=True)
    session = board.store.session_of(board.cards["a"]["id"])
    data = {**board.store.session(session["id"])["data"], "left_the_plan": ["no cache, too slow"]}
    board.store.set_session(session["id"], data=data)
    board.merge("a")
    board.say("what now?")
    task, files, dirty = seen[-1]
    assert "report.py" in files and "mine.py" not in files and not dirty
    assert "the a. accepted" in task and "left its plan: no cache, too slow" in task
    # what a partner commits never becomes a branch of the user
    assert "plan/" not in git(board.repo, "branch", "--list", "--all")


def test_nobody_builds_in_the_plan_and_two_partners_are_the_most(tmp_path):
    board = Planned(tmp_path, card("a"))
    [partner] = board.store.agents(board.sid)
    assert (partner["name"], partner["builds"]) == ("planner", 0)
    for words in (["job", "planner", "builds"], ["team", "trio"], ["save", "x"]):
        with pytest.raises(Refused):
            board.crew.command(board.sid, words[0], words[1:])
    board.crew.command(board.sid, "hire", ["claude", "claude-haiku-5-5", "", "both"])
    assert board.store.agents(board.sid)[1]["name"] == "planner-2"
    with pytest.raises(Refused, match="2 agents"):
        board.crew.command(board.sid, "hire", ["claude", "claude-haiku-5-5"])
    assert board.crew.open_plan(board.project)["id"] == board.sid
