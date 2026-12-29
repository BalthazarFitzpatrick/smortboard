"""plan mode: two people writing at once, what accepting and rejecting do, and cards that wait for others"""

import contextlib
import threading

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
        store.project_id = store.add_project("shop", str(tmp_path), "development")["id"]
        store.home = store.add_session(store.project_id, "talk", "talk/x")["id"]
        store.set_session(store.home, mode="plan")
        yield store


def write(store, text="goal\n\nend", cards=(), author="you", base=None):
    base = (store.plan(store.home) or {"number": 0})["number"] if base is None else base
    return plans.save(store, store.home, author, base, text, list(cards))


def test_an_old_database_keeps_its_plan_and_cards(tmp_path):
    import sqlite3

    from smortboard.store import schema

    old = sqlite3.connect(tmp_path / "old.db", isolation_level=None)
    old.execute(f"PRAGMA application_id = {schema.APPLICATION_ID}")
    old.executescript(schema.BASE + schema.PLANS)
    old.execute("PRAGMA user_version = 2")
    old.executescript("""
        INSERT INTO projects VALUES ('p', 'shop', '/shop', 'development', NULL, 'ask', 1, 'now');
        INSERT INTO sessions (id, project_id, name, vm, branch, phase, kind, created_at)
            VALUES ('s', 'p', 'plan', 'sb-s', 'plan/p', 'plan', 'plan', 'now');
        INSERT INTO cards (id, project_id, title, position, created_at, updated_at, plan_key)
            VALUES ('c', 'p', 'the a', 1, 'now', 'now', 'a'), ('d', 'p', 'by hand', 2, 'n', 'n', NULL);
        INSERT INTO plans VALUES ('p', 1, 'planner', 'now', 'goal',
            '[{"key": "a", "title": "the a", "body": "", "after": []}]', 1);
        INSERT INTO plans VALUES ('p', 2, 'planner', 'now', 'better goal', '[]', 0);
    """)
    # its talk was deleted, its plan was not
    old.executescript("""
        INSERT INTO projects VALUES ('q', 'docs', '/docs', 'development', NULL, 'ask', 2, 'now');
        INSERT INTO plans VALUES ('q', 1, 'planner', 'now', 'kept', '[]', 1);
    """)
    old.close()
    with Store(tmp_path / "old.db") as new:
        # the last version was still open
        assert (new.session("s")["mode"], new.session("s")["phase"]) == ("plan", "new")
        [kept] = new.sessions("q")
        assert (kept["mode"], new.plan(kept["id"])["text"]) == ("work", "kept")
        assert [(v["number"], v["state"]) for v in new.plans("s")] == [
            (2, "draft"),
            (1, "accepted"),
        ]
        assert new.plan("s")["text"] == "better goal"
        assert list(plans.on_board(new, "s")) == ["a"] and new.card("d")["planned_in"] is None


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


def test_a_card_you_drop_stays_gone_when_the_other_drops_what_it_waited_for(store):
    first, _ = write(store, cards=[card("b"), card("c", after=["b"])])
    write(store, cards=[card("c")], author="planner")
    made, lost = plans.edit(store, store.home, first["number"], {"drop": "c"})
    assert (made["cards"], lost) == ([], [])


def test_two_orders_that_only_clash_together_end_in_yours(store):
    first, _ = write(store, cards=[card("a"), card("b")])
    write(store, cards=[card("a", after=["b"]), card("b")])
    theirs = [card("a"), card("b", after=["a"])]
    made, lost = write(store, cards=theirs, author="planner", base=first["number"])
    assert [row["after"] for row in made["cards"]] == [["b"], []] and lost == ["b: after a"]


@pytest.mark.parametrize("last", ["you", "planner"])
def test_your_git_settings_do_not_get_into_the_plan(store, tmp_path, monkeypatch, last):
    (tmp_path / "gitconfig").write_text("[merge]\n\tconflictStyle = zdiff3\n")
    monkeypatch.setenv("GIT_CONFIG_GLOBAL", str(tmp_path / "gitconfig"))
    test_on_the_same_line_yours_stays_and_the_other_is_handed_back(store, last)


def test_a_project_can_be_planned_again_after_many_cards(store):
    write(store, cards=[card(f"c{n}") for n in range(plans.MOST_CARDS)])
    for n in range(plans.MOST_CARDS):
        made = store.add_card(store.project_id, f"the c{n}", "why", f"c{n}", store.home)
        store.set_card(made["id"], status="accepted")
    assert write(store, cards=[*plans.current(store, store.home)["cards"], card("new")])[0]
    with pytest.raises(PlanError, match="at most"):
        write(store, cards=[*plans.current(store, store.home)["cards"],
                            *(card(f"d{n}") for n in range(plans.MOST_CARDS))])  # fmt: skip


def test_an_edit_on_the_board_keeps_what_else_is_planned_for_the_card(store):
    write(store, cards=[card("a", "old")])
    before = store.add_card(store.project_id, "the a", "old", "a", store.home)
    write(store, cards=[card("a", "new")], author="planner")
    plans.follow_board(store, store.set_card(before["id"], title="the A"), before)
    assert plans.current(store, store.home)["cards"] == [card("a", "new", title="the A")]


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


def reply(*said, text="", cards=(), ready=True, to="user", ask=False):
    rows = [{"drop": False, **row} for row in cards]
    messages = [{"to": to, "text": line, "needs_an_answer": ask} for line in said]
    return {"messages": messages, "text": text, "cards": rows, "ready": ready and bool(rows)}


class Planned(Desk):
    """a desk whose first turn in plan mode writes a plan with these cards"""

    def __init__(self, tmp_path, *cards, talk=None) -> None:
        def planning(agent, task, workdir, n):
            answer = talk(agent, task, workdir, n) if talk else None
            return answer or reply("here it is", text="the goal", cards=cards if n == 1 else ())

        super().__init__(tmp_path, PlanAgents(talk=planning))
        self.store.remove_card(self.card_id)
        self.sid = self.crew.new_session(self.project)["id"]
        self.crew.command(self.sid, "plan", [])
        if cards:
            self.say("plan it")

    @property
    def plan(self):
        return plans.current(self.store, self.sid)

    @property
    def cards(self):
        return {c["plan_key"] or c["title"]: c for c in self.store.cards(self.project)}

    def accept(self, start=True):
        """without `start` the cards are left where an accepted plan put them"""
        real = self.crew.start_ready
        self.crew.start_ready = real if start else lambda project_id: None
        self.crew.command(self.sid, "accept", [str(self.plan["number"])])
        self.crew.start_ready = real
        if not start:
            for one in self.cards.values():
                self.store.set_card(one["id"], starts=0)
        self.crew.join()

    def replan(self):
        self.crew.command(self.sid, "plan", [])

    def edit(self, **change):
        return plans.edit(self.store, self.sid, self.plan["number"], change)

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


def test_an_accepted_plan_makes_exactly_the_cards_that_were_shown(tmp_path):
    board = Planned(tmp_path, card("a"), card("b", after=["a"]))
    assert board.cards == {} and board.plan["text"] == "the goal"
    shown = [(r["what"], r["key"]) for r in plans.difference(board.store, board.sid)]
    assert shown == [("new", "a"), ("new", "b")]
    number = board.plan["number"]
    board.edit(card={"key": "a", "title": "the a, with more"})
    with pytest.raises(Refused, match="changed meanwhile"):
        board.crew.command(board.sid, "accept", [str(number)])
    board.accept(start=False)
    assert board.cards["a"]["title"] == "the a, with more"
    assert board.cards["b"]["waits_for"] == [board.cards["a"]["id"]]
    assert plans.difference(board.store, board.sid) == []
    assert (
        board.session["mode"] == "work" and board.store.plans(board.sid)[0]["state"] == "accepted"
    )


def test_a_new_plan_changes_and_drops_only_what_has_not_started(tmp_path):
    board = Planned(tmp_path, card("a"), card("b"), card("c"))
    board.accept(start=False)
    board.store.set_card(board.cards["a"]["id"], status="doing")
    board.replan()
    for change in ({"card": {"key": "a", "title": "other"}}, {"drop": "a"}):
        with pytest.raises(PlanError, match="has started"):
            board.edit(**change)
    board.edit(card={"key": "b", "title": "other b"})
    board.edit(drop="c")
    # b starts before the change is accepted: it stays the way it started
    board.store.set_card(board.cards["b"]["id"], status="doing")
    assert [r["what"] for r in plans.difference(board.store, board.sid)] == ["dropped"]
    board.accept(start=False)
    assert sorted(board.cards) == ["a", "b"] and board.cards["b"]["title"] == "the b"


def test_a_card_that_waits_starts_by_itself_only_once_the_other_is_merged(tmp_path, monkeypatch):
    monkeypatch.setattr(crews, "MERGE_LOOK_SECONDS", 0.05)
    board = Planned(tmp_path, card("a"), card("b", after=["a"]), card("c", after=["b"]))
    board.accept()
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
    board.accept(start=False)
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
    board.accept()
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
    board.accept()
    board.replan()
    session = board.store.session_of(board.cards["a"]["id"])
    data = {**board.store.session(session["id"])["data"], "left_the_plan": ["no cache, too slow"]}
    board.store.set_session(session["id"], data=data)
    board.merge("a")
    board.say("what now?")
    task, files, dirty = seen[-1]
    assert "report.py" in files and "mine.py" not in files and not dirty
    assert "the a. accepted" in task and "left its plan: no cache, too slow" in task
    # what a partner commits never becomes a branch of the user
    assert "talk/" not in git(board.repo, "branch", "--list", "--all")


def test_plan_mode_needs_a_session_without_a_card_and_a_planner(tmp_path):
    board = Planned(tmp_path)
    do = board.crew.command
    with pytest.raises(Refused, match="someone has to plan"):
        do(board.sid, "job", ["builder", "builds"])
    do(board.sid, "reject", [])
    assert board.session["mode"] == "work" and board.store.plans(board.sid) == []
    do(board.sid, "job", ["builder", "builds"])
    with pytest.raises(Refused, match="nobody here plans"):
        do(board.sid, "plan", [])
    made = board.crew.open_card(board.store.add_card(board.project, "a card")["id"])
    with pytest.raises(Refused, match="one card"):
        do(made["id"], "plan", [])
    do(board.sid, "hire", ["claude", "haiku-5.5", "", "plans"])
    do(board.sid, "plan", [])
    with pytest.raises(Refused, match="someone has to plan"):
        do(board.sid, "fire", ["planner"])


def test_a_finished_plan_is_shown_once_every_planner_has_read_it(tmp_path):
    def talk(agent, task, workdir, n):
        if agent["name"] == "partner" and "card a:" in task and "card b:" not in task:
            return reply("b is missing", cards=[card("b")], to="builder")
        if n > 1:
            return {**reply(), "ready": True}

    board = Planned(tmp_path, talk=talk)
    board.crew.command(board.sid, "hire", ["claude", "haiku-5.5"])
    board.crew.command(board.sid, "hire", ["claude", "haiku-5.5", "", "reviews"])
    board.edit(card=card("a"))
    board.say("plan it")
    shown = [m for m in board.store.messages(board.sid) if m["kind"] == "plan"]
    assert [m["data"]["number"] for m in shown] == [board.plan["number"]]
    assert "card 2: the b" in shown[0]["text"] and board.session["state"] == "waiting"
    assert {turn[0] for turn in board.agents.turns} == {"builder", "partner"}


def test_a_question_comes_before_the_plan(tmp_path):
    def talk(agent, task, workdir, n):
        return reply("which one?", cards=[card("a")], ask=True) if n == 1 else None

    board = Planned(tmp_path, talk=talk)
    board.say("plan it")
    assert not [m for m in board.store.messages(board.sid) if m["kind"] == "plan"]
    assert board.session["state"] == "waiting"


def test_a_rejected_plan_builds_nothing_and_the_last_accepted_one_counts_again(tmp_path):
    board = Planned(tmp_path, card("a"))
    board.accept(start=False)
    board.replan()
    board.edit(card=card("b"))
    board.edit(card=card("c"))
    board.crew.command(board.sid, "reject", [])
    states = [(v["number"], v["state"], v["what"]) for v in board.store.plans(board.sid)]
    assert states == [
        (3, "rejected", "1 card new"), (2, "rejected", "1 card new"),
        (1, "accepted", "the text, 1 card new"),
    ]  # fmt: skip
    assert list(board.cards) == ["a"] and [r["key"] for r in board.plan["cards"]] == ["a"]
    board.replan()
    made, _ = board.edit(card=card("d"))
    assert (made["number"], [r["key"] for r in made["cards"]]) == (4, ["a", "d"])
    seen = plans.version(board.store, board.sid, 4)
    assert [(r["key"], r["what"]) for r in seen["cards"]] == [("a", ""), ("d", "new")]


def test_what_you_changed_on_the_board_survives_a_reject(tmp_path):
    board = Planned(tmp_path, card("a"), card("b"))
    board.accept(start=False)
    board.replan()
    board.edit(card=card("c"))
    before = board.cards["a"]
    plans.follow_board(board.store, board.store.set_card(before["id"], body="my edit"), before)
    gone = board.cards["b"]
    board.store.remove_card(gone["id"])
    plans.follow_board(board.store, gone)
    board.crew.command(board.sid, "reject", [])
    assert board.plan["cards"] == [card("a", "my edit")]
    assert plans.difference(board.store, board.sid) == []


def test_an_open_question_holds_the_plan_back_whoever_you_write_to(tmp_path):
    def talk(agent, task, workdir, n):
        if n == 1:
            return reply("which one?", cards=[card("a")], ask=True)

    board = Planned(tmp_path, talk=talk)
    board.crew.command(board.sid, "hire", ["claude", "haiku-5.5", "", "reviews"])
    board.crew.say(board.sid, "plan it", "builder")
    board.crew.join()
    board.crew.say(board.sid, "what do you think?", "reviewer")
    board.crew.join()
    assert offer(board) is None and board.session["state"] == "waiting"


def offer(board):
    return plans.offered(board.store, board.session)


def test_the_offer_stands_until_a_planner_takes_it_back(tmp_path):
    def talk(agent, task, workdir, n):
        if n == 2:
            return reply("no, wait")

    board = Planned(tmp_path, card("a"), talk=talk)
    assert offer(board) == 1
    # your own change is part of what you accept
    board.edit(card=card("a", "mine"))
    assert offer(board) == 2
    board.say("is that right?")
    assert offer(board) is None


def test_an_accepted_plan_is_not_offered_again(tmp_path):
    def talk(agent, task, workdir, n):
        if n == 2:
            return {**reply("it works like this"), "ready": True}

    board = Planned(tmp_path, card("a"), talk=talk)
    board.accept(start=False)
    board.replan()
    board.say("how does a work?")
    assert board.session["state"] == "idle" and offer(board) is None


def test_planners_who_never_agree_offer_nothing(tmp_path, monkeypatch):
    from smortboard.crew import talk as talks

    monkeypatch.setattr(talks, "LOOKS", 99)

    def talk(agent, task, workdir, n):
        # n counts per agent, so the name keeps the versions apart
        return reply(text=f"version {n} of {agent['name']}", cards=[card("a")])

    board = Planned(tmp_path, talk=talk)
    board.crew.command(board.sid, "hire", ["claude", "haiku-5.5"])
    board.say("plan it")
    assert offer(board) is None and "talked enough" in str(board.store.messages(board.sid))


def test_nothing_gets_built_in_plan_mode_and_the_talks_own_work_is_left_alone(tmp_path):
    seen = []

    def talk(agent, task, workdir, n):
        seen.append((workdir, git(workdir, "ls-files")))
        commit(workdir, "planned.py", "x\n")

    board = Planned(tmp_path, talk=talk)
    board.crew.command(board.sid, "reject", [])
    main = board.crew.room(board.sid).space().workdir
    commit(main, "mine.py", "x\n")
    board.replan()
    board.say("plan it")
    [(workdir, files)] = seen
    assert workdir != main and "mine.py" not in files
    assert "mine.py" in git(main, "ls-files") and "planned.py" not in git(main, "ls-files")


def test_the_cards_get_the_team_that_was_put_together_for_the_plan(tmp_path):
    board = Planned(tmp_path, card("a"))
    board.accept(start=False)
    alone = board.crew.open_card(board.cards["a"]["id"])
    assert len(board.store.agents(alone["id"])) == 2  # the usual pair
    board.replan()
    for job in ("both", "reviews"):
        board.crew.command(board.sid, "hire", ["claude", "haiku-5.5", "", job])
    board.edit(card=card("b"))
    board.accept(start=False)
    made = board.crew.open_card(board.cards["b"]["id"])
    assert [a["name"] for a in board.store.agents(made["id"])] == ["builder", "partner", "reviewer"]
    assert made["reviewing"] == "medium"


def test_cards_outlive_the_session_that_planned_them(tmp_path):
    board = Planned(tmp_path, card("a"))
    board.accept(start=False)
    board.crew.delete(board.sid)
    assert board.cards["a"]["planned_in"] is None
    assert board.crew.open_card(board.cards["a"]["id"])


def test_what_a_partner_loses_to_your_edit_is_in_the_talk(tmp_path):
    board = Planned(tmp_path, card("a"))
    base = board.plan["number"]
    plans.save(board.store, board.sid, "planner", base, "its goal", [card("a")])
    plans.edit(board.store, board.sid, base, {"text": "your goal"})
    assert "its goal" in board.store.messages(board.sid)[-1]["text"]


def test_a_card_that_starts_during_a_turn_does_not_spoil_the_turn(tmp_path):
    def talk(agent, task, workdir, n):
        if n == 2:
            board.store.set_card(board.cards["a"]["id"], status="doing")
            return reply("done", text="a better goal")

    board = Planned(tmp_path, card("a"), talk=talk)
    board.accept(start=False)
    board.replan()
    board.edit(card={"key": "a", "title": "not accepted yet"})
    board.say("improve the text")
    assert board.plan["text"] == "a better goal"
    assert board.plan["cards"][0]["title"] == "the a" and len(board.agents.turns) == 2


def test_a_waiting_card_started_by_hand_does_not_block_the_plan(tmp_path):
    board = Planned(tmp_path, card("a"), card("b", after=["a"]))
    board.accept(start=False)
    board.store.set_card(board.cards["b"]["id"], status="doing")
    board.replan()
    board.edit(drop="a")
    board.edit(text="only the text")
    board.accept(start=False)
    assert list(board.cards) == ["b"]


def test_a_partners_commits_never_reach_your_repo(tmp_path):
    def talk(agent, task, workdir, n):
        commit(workdir, "mine.py", "x\n")
        git(workdir, "push", "-q", "origin", f"HEAD:refs/heads/{board.session['branch']}")

    board = Planned(tmp_path, talk=talk)
    board.say("plan it")
    board.edit(card=card("a"))
    git(board.repo, "commit", "-q", "--amend", "-m", "amended")
    board.accept(start=False)
    assert git(board.repo, "branch", "--list", "talk/*") == ""


def test_a_card_does_not_start_past_a_plan_accepted_during_the_look(tmp_path, monkeypatch):
    board = Planned(tmp_path, card("a"), card("b", after=["a"]))
    board.accept(start=False)
    head = git(board.repo, "rev-parse", "HEAD")
    board.store.set_card(board.cards["a"]["id"], status="accepted", sha=head)
    board.store.set_card(board.cards["b"]["id"], starts=1)
    real, seen = crews.git_bridge.holds, []

    def holds(*args):
        if not seen:
            seen.append(1)
            board.replan()
            board.edit(card=card("c"))
            board.edit(card={"key": "b", "after": ["a", "c"]})
            with board.crew._lock, plans.writing:
                board.crew._put_on_board(board.sid, board.plan["number"])
        return real(*args)

    monkeypatch.setattr(crews.git_bridge, "holds", holds)
    board.crew.start_ready(board.project)
    board.crew.join()
    assert board.cards["b"]["status"] == "to do"


def test_a_squashed_branch_counts_as_merged(tmp_path):
    board = Planned(tmp_path, card("a"), card("b", after=["a"]))
    board.accept()
    board.crew.accept(board.cards["a"]["id"])
    board.crew.join()
    assert board.cards["b"]["status"] == "to do"
    git(board.repo, "merge", "-q", "--squash", board.cards["a"]["branch"])
    git(board.repo, "commit", "-q", "-m", "squashed")
    commit(board.repo, "later.py", "x\n")
    board.crew.start_ready(board.project)
    board.crew.join()
    assert board.cards["b"]["status"] == "checking"


def test_an_accept_and_edits_at_the_same_time_never_mix_versions(tmp_path):
    board, stop = Planned(tmp_path, card("a")), threading.Event()
    board.accept(start=False)
    board.crew.start_ready = lambda project_id: None

    def edits():
        while not stop.is_set():
            board.edit(card=card("k"))
            board.edit(drop="k")

    thread = threading.Thread(target=edits)
    thread.start()
    try:
        for _ in range(60):
            with contextlib.suppress(Refused):
                board.replan()
                board.crew.command(board.sid, "accept", [str(board.plan["number"])])
    finally:
        stop.set()
        thread.join()
