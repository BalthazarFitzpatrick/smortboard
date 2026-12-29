"""sessions without a card, and the fixed list of commands"""

import sqlite3
import threading
import time

import pytest

from smortboard.crew import teams
from smortboard.crew.crew import Refused
from smortboard.crew.turns import TurnFailed
from tests.fakes import git, make_repo


def reply(*messages):
    rows = [{"to": to, "text": text, "needs_an_answer": ask} for to, text, ask in messages]
    return {"messages": rows}


@pytest.mark.posix_only
def test_agents_answer_each_other_until_it_is_quiet(table):
    def answer(agent, task, workdir):
        # both hear the user; only the partner has something to say, and only to the builder
        if agent["name"] == "partner":
            return reply(("builder", "can you check this?", False))
        return reply()

    crew, store, sid, script, _ = table(answer)
    crew.command(sid, "hire", ["codex", "gpt-6.2-sol"])
    crew.say(sid, "look at the readme")
    crew.join()
    assert [turn[0] for turn in script.turns] == ["builder", "partner", "builder"]
    assert store.session(sid)["state"] == "idle"


@pytest.mark.posix_only
def test_two_agents_that_never_stop_are_stopped(table):
    def answer(agent, task, workdir):
        other = "builder" if agent["name"] == "partner" else "partner"
        return reply((other, "and one more thing", False))

    crew, store, sid, script, _ = table(answer)
    crew.command(sid, "hire", ["codex", "gpt-6.2-sol"])
    crew.say(sid, "discuss")
    crew.join()
    assert len(script.turns) == 12
    assert "talked enough" in store.messages(sid)[-1]["text"]


@pytest.mark.posix_only
def test_question_waits_and_commits_come_home(table):
    def answer(agent, task, workdir):
        with open(f"{workdir}/new.txt", "w") as handle:
            handle.write("x")
        git(workdir, "add", "-A")
        git(workdir, "commit", "-q", "-m", "added new")
        return reply(("user", "is this the right file?", True))

    crew, store, sid, script, repo = table(answer)
    crew.say(sid, "add a file")
    crew.join()
    session = store.session(sid)
    assert session["state"] == "waiting"
    assert git(repo, "show", f"{session['branch']}:new.txt") == "x"


@pytest.mark.posix_only
def test_a_turn_that_blows_up_becomes_a_question_not_a_dead_session(table):
    def answer(agent, task, workdir):
        raise RuntimeError("boom")

    crew, store, sid, *_ = table(answer)
    crew.say(sid, "go")
    crew.join()
    assert store.session(sid)["state"] == "waiting"
    assert "boom" in store.messages(sid)[-1]["text"]


def test_hire_and_adjust(table):
    crew, store, sid, *_ = table(None)
    crew.command(sid, "hire", ["codex", "gpt-6.2-sol", "high", "reviews"])
    crew.command(sid, "hire", ["claude", "opus-5.6", "low"])
    crew.command(sid, "effort", ["reviewer", "low"])
    crew.command(sid, "model", ["partner", "haiku-5.5"])
    crew.command(sid, "job", ["partner", "builds"])
    crew.command(sid, "fire", ["builder"])
    rows = [(a["name"], a["model"], a["effort"], teams.job_of(a)) for a in store.agents(sid)]
    assert rows == [
        ("reviewer", "gpt-6.2-sol", "low", "reviews"),
        # haiku has no effort levels, so the old one does not travel along
        ("partner", "claude-haiku-5-5", None, "builds"),
    ]


def test_an_agent_moves_to_another_lab(table):
    crew, store, sid, *_ = table(None)
    crew.command(sid, "hire", ["codex", "gpt-6.2-sol", "high"])
    partner = store.agents(sid)[1]
    store.set_agent(partner["id"], thread="of-codex", totals={"in": 1}, context_pct=40)
    crew.command(sid, "model", ["partner", "opus-5.6", "claude", "low"])
    moved = store.agents(sid)[1]
    assert (moved["lab"], moved["model"], moved["effort"]) == (
        "anthropic",
        "claude-opus-5-6",
        "low",
    )
    # its old thread belongs to the other lab
    assert (moved["thread"], moved["totals"], moved["context_pct"]) == (None, {}, 0)
    assert moved["profile"] != "work" and moved["name"] == "partner"
    with pytest.raises(Refused, match="no zai account"):
        crew.command(sid, "model", ["partner", "glm-5.4", "zai"])
    with pytest.raises(Refused, match="codex has no model"):
        crew.command(sid, "model", ["partner", "opus-5.6", "codex"])
    crew._threads[sid] = False
    with pytest.raises(Refused, match="still at it"):
        crew.command(sid, "model", ["partner", "gpt-6.2-sol", "codex"])
    crew._threads.pop(sid)


def test_a_fifth_agent_is_refused(table):
    crew, store, sid, *_ = table(None)
    for _ in range(3):
        crew.command(sid, "hire", ["claude", "opus-5.6"])
    with pytest.raises(Refused, match="4 agents"):
        crew.command(sid, "hire", ["claude", "opus-5.6"])


def test_there_is_never_a_second_builder(table):
    crew, store, sid, *_ = table(None)
    with pytest.raises(Refused, match="job"):
        crew.command(sid, "hire", ["claude", "opus-5.6", "low", "builds"])
    values = {"lab": "openai", "profile": "a", "model": "m", "builds": 1}
    with pytest.raises(sqlite3.IntegrityError):
        store.add_agent(sid, "builder", **values)


def test_a_saved_team_is_there_for_every_project_and_can_be_the_usual_one(table, tmp_path):
    crew, store, sid, *_ = table(None)
    crew.command(sid, "team", ["trio"])
    crew.command(sid, "model", ["partner", "haiku-5.5"])
    crew.command(sid, "save", ["mine"])
    teams.make_default(store, "mine")
    other = store.add_project("other", str(make_repo(tmp_path / "other")), "development")
    made = crew.open_card(store.add_card(other["id"], "a card")["id"])
    assert (made["planning"], made["reviewing"]) == ("high", "high")
    assert [a["model"] for a in store.agents(made["id"])][1] == "claude-haiku-5-5"
    teams.forget(store, "mine")
    assert store.settings()["team"] == "pair"


def test_a_team_for_a_lab_without_an_account_uses_the_lab_there_is(table, monkeypatch):
    crew, store, sid, *_ = table(None)
    row = {"lab": "openai", "model": "gone-model", "effort": None, "job": "builds"}
    store.save_team("old", {"planning": "low", "reviewing": "low", "agents": [row]})
    monkeypatch.setattr(teams, "ready_labs", lambda: ["anthropic"])
    crew.command(sid, "team", ["old"])
    [agent] = store.agents(sid)
    assert (agent["lab"], agent["builds"]) == ("anthropic", 1)


@pytest.mark.parametrize(
    ("name", "words", "says"),
    [
        ("compact", [], "no command"),
        ("hire", ["gemini", "pro"], "no lab"),
        ("hire", ["claude", "gpt-6.2-sol"], "no model"),
        ("hire", ["claude"], "different words"),
        ("effort", ["builder", "extreme"], "sol"),
        ("fire", ["builder"], "last agent"),
        ("skill", ["builder", "../../etc"], "no skill"),
        ("team", ["nobody"], "no team"),
        ("job", ["builder", "both"], "has to build"),
        ("planning", ["high"], "before a card"),
    ],
)
def test_what_cannot_be_done_is_said_in_words(table, name, words, says):
    crew, _, sid, *_ = table(None)
    with pytest.raises(Refused, match=says):
        crew.command(sid, name, words)


def test_with_three_labs_codex_builds_and_the_others_look_at_it(monkeypatch):
    monkeypatch.setattr(teams, "ready_labs", lambda: ["anthropic", "openai", "zai"])
    labs = [agent["lab"] for agent in teams._premade()["trio"]["agents"]]
    assert labs == ["openai", "anthropic", "zai"]


def test_a_deleted_session_takes_its_talk_and_container_but_not_its_commits(table):
    crew, store, sid, *_ = table(None)
    project = store.session(sid)["project_id"]
    crew.room(sid).space()
    session = store.session(sid)
    git(session["workdir"], "commit", "-q", "--allow-empty", "-m", "kept")
    crew.delete(sid)
    assert store.sessions(project) == [] and session["vm"] not in crew.driver.vms
    path = store.project(project)["path"]
    assert git(path, "log", "-1", "--format=%s", session["branch"]) == "kept"
    # a new one does not get the name of one that is still there
    first, second = crew.new_session(project), crew.new_session(project)
    crew.delete(first["id"])
    assert (second["name"], crew.new_session(project)["name"]) == ("session-2", "session-3")


def test_the_session_of_a_card_goes_only_with_its_card(table):
    crew, store, sid, *_ = table(None)
    card = store.add_card(store.session(sid)["project_id"], "a card")
    with pytest.raises(Refused, match="reject the card"):
        crew.delete(crew.open_card(card["id"])["id"])


@pytest.mark.posix_only
def test_a_new_name_is_used_everywhere_and_costs_no_thread(table):
    def answer(agent, task, workdir):
        return reply(("everyone", f"i work in {workdir}", False))

    crew, store, sid, script, _ = table(answer)
    crew.command(sid, "hire", ["claude", "haiku-5.5"])
    crew.say(sid, "hello", "partner")
    crew.join()
    before = store.agents(sid)[1]
    store.add_objection(sid, "partner", "wrong", "a.py:1", 1)
    done = {"partner": 1, "builder": 2}
    data = {"waiting": ["partner"], "plan_seen": done, "review": {"done": done, "round": 1}}
    store.set_session(sid, data={**store.session(sid)["data"], **data})
    crew.command(sid, "rename", ["partner", "Scout"])
    after = store.agents(sid)[1]
    assert (after["name"], after["thread"]) == ("scout", before["thread"])
    assert "partner" not in {m[k] for m in store.messages(sid) for k in ("author", "target")}
    assert store.objections(sid)[0]["author"] == "scout"
    data = store.session(sid)["data"]
    assert data["waiting"] == ["scout"] and data["renamed"] == {"partner": "scout"}
    assert data["plan_seen"] == data["review"]["done"] == {"scout": 1, "builder": 2}
    # it goes on in the same copy of the code, or its lab would not find its thread again
    crew.say(sid, "and now?", "scout")
    crew.join()
    places = [
        m["text"] for m in store.messages(sid) if m["author"] == "scout" and m["kind"] == "say"
    ]
    assert len(places) == 2 and places[0] == places[1]
    # a new one never gets a name somebody here used to have, and one can go back to its own
    crew.command(sid, "hire", ["claude", "haiku-5.5"])
    assert store.agents(sid)[2]["name"] == "partner-2"
    with pytest.raises(Refused, match="somebody else"):
        crew.command(sid, "rename", ["builder", "partner"])
    crew.command(sid, "rename", ["scout", "partner"])
    assert store.session(sid)["data"]["renamed"] == {"scout": "partner"}


@pytest.mark.parametrize("name", ["you", "everyone", "two words", "", "x" * 25, "builder"])
def test_a_name_that_would_confuse_the_talk_is_refused(table, name):
    crew, store, sid, *_ = table(None)
    crew.command(sid, "hire", ["claude", "haiku-5.5"])
    with pytest.raises(Refused):
        crew.command(sid, "rename", ["partner", name])
    assert store.agents(sid)[1]["name"] == "partner"


def test_the_agents_are_told_who_got_a_new_name():
    from smortboard.crew import briefs

    agent = {"name": "scout", "lab": "anthropic", "builds": 1, "plans": 0, "reviews": 0}
    assert "partner is now scout" in briefs.system(agent, [agent], {}, False, {"partner": "scout"})


@pytest.mark.posix_only
def test_a_repo_no_container_can_copy_is_repaired_on_the_way(table):
    crew, store, sid, script, repo = table(lambda *_: reply())
    crew.end(sid)
    git(repo, "config", "core.bare", "true")
    crew.say(sid, "go")
    crew.join()
    assert store.session(sid)["data"]["hold"] == "REPAIR"
    assert "/repair" in store.messages(sid)[-1]["text"] and not script.turns
    crew.command(sid, "repair", [])
    crew.join()
    assert [turn[0] for turn in script.turns] == ["builder"]
    assert store.session(sid)["state"] == "idle"


def _open(crew, store, sid):
    return crew.new_session(store.session(sid)["project_id"])["id"]


@pytest.mark.posix_only
def test_a_session_has_its_container_before_the_first_message(table):
    crew, store, sid, script, repo = table(lambda *_: reply())
    assert store.session(sid)["vm"] in crew.driver.vms and not script.turns
    assert store.session(sid)["state"] == "idle"
    # the work still starts from what the base is when somebody writes
    git(repo, "commit", "-q", "--allow-empty", "-m", "later")
    crew.say(sid, "go")
    crew.join()
    copy = store.session(sid)["workdir"]
    assert git(copy, "log", "-1", "--format=%s") == "later"
    assert [m["text"] for m in store.messages(sid)].count("starting the container") == 1


@pytest.mark.posix_only
def test_what_is_wrong_with_a_repo_is_said_when_a_session_opens(table):
    crew, store, sid, script, repo = table(lambda *_: reply())
    git(repo, "config", "core.bare", "true")
    new = _open(crew, store, sid)
    crew.join()
    assert store.session(new)["state"] == "waiting"
    assert "/repair" in store.messages(new)[-1]["text"]
    crew.command(new, "repair", [])
    crew.join()
    assert store.session(new)["state"] == "idle" and store.session(new)["vm"] in crew.driver.vms
    assert store.session(new)["data"]["hold"] is None and not script.turns


@pytest.mark.posix_only
def test_a_session_deleted_while_its_container_is_made_leaves_none(table):
    crew, store, sid, *_ = table(lambda *_: reply())
    make, started = crew.driver.create, threading.Event()

    def slow(*args):
        started.set()
        time.sleep(0.3)
        make(*args)

    crew.driver.create = slow
    new = _open(crew, store, sid)
    vm = store.session(new)["vm"]
    assert started.wait(5)
    crew.delete(new)
    crew.join()
    assert vm not in crew.driver.vms
    assert new not in {s["id"] for s in store.sessions()}


@pytest.mark.posix_only
def test_a_message_during_the_start_waits_for_that_container(table):
    crew, store, sid, script, _ = table(lambda *_: reply())
    make = crew.driver.create
    crew.driver.create = lambda *args: (time.sleep(0.3), make(*args))
    new = _open(crew, store, sid)
    crew.say(new, "go")
    crew.join()
    assert len(script.turns) == 1 and store.session(new)["state"] == "idle"
    assert [m["text"] for m in store.messages(new)].count("starting the container") == 1


@pytest.mark.posix_only
def test_a_repo_on_a_server_needs_no_login_in_the_container(table, tmp_path):
    """in the vm `origin` is the server, which no vm has a login for"""
    crew, store, sid, script, repo = table(lambda *_: reply())
    git(tmp_path, "init", "-q", "--bare", "far.git")
    git(repo, "remote", "add", "origin", str(tmp_path / "far.git"))
    git(repo, "push", "-q", "origin", "development")
    new = _open(crew, store, sid)
    crew.join()
    crew.say(new, "go")
    crew.join()
    assert store.session(new)["state"] == "idle" and len(script.turns) == 1
    assert "needs-a-login" in git(store.session(new)["workdir"], "remote", "get-url", "origin")


@pytest.mark.posix_only
@pytest.mark.parametrize("mode", ["work", "plan"])
def test_turn_based_off_lets_all_answer_before_they_react(table, mode):
    together, rounds = threading.Barrier(3, timeout=10), {}

    def answer(agent, task, workdir):
        name = agent["name"]
        rounds[name] = rounds.get(name, 0) + 1
        if rounds[name] == 1:
            # breaks unless all three are at it at the same time
            together.wait()
            assert "at this very moment" in task and "read theirs right after" in task
            return reply(("user", f"{name} thinks so", name == "partner"))
        assert "at this very moment" not in task
        return reply() if mode == "work" else {**reply(), "text": "", "cards": [], "ready": False}

    crew, store, sid, script, _ = table(answer)
    crew.command(sid, "hire", ["codex", "gpt-6.2-sol"])
    crew.command(sid, "hire", ["codex", "gpt-6.2-sol"])
    if mode == "plan":
        crew.command(sid, "job", ["builder", "builds-plans"])
        crew.command(sid, "plan", [])
    crew.command(sid, "turns", ["off"])
    crew.say(sid, "what do you think?")
    crew.join()
    assert set(rounds.values()) == {2} and len(script.turns) == 6
    assert sorted(m["author"] for m in store.messages(sid) if m["kind"] == "say") == [
        "builder", "partner-2",
    ]  # fmt: skip
    # the partner asked something, and its second turn does not take that back
    assert store.session(sid)["state"] == "waiting"
    assert store.session(sid)["data"]["asking"] == ["partner"]
    with pytest.raises(Refused, match="on or off"):
        crew.command(sid, "turns", ["maybe"])


@pytest.mark.posix_only
def test_one_that_fails_does_not_cost_the_answers_of_the_others(table):
    down = [True]

    def answer(agent, task, workdir):
        if agent["name"] == "partner" and down[0]:
            raise TurnFailed(agent, "CRASH", "no")
        return reply(("user", "fine", False)) if "at this very moment" in task else reply()

    crew, store, sid, script, _ = table(answer)
    crew.command(sid, "hire", ["codex", "gpt-6.2-sol"])
    crew.command(sid, "turns", ["off"])
    crew.say(sid, "well?")
    crew.join()
    assert [m["author"] for m in store.messages(sid) if m["kind"] == "say"] == ["builder"]
    data = store.session(sid)["data"]
    assert (data["hold"], data["waiting"]) == ("CRASH", ["partner", "builder"])
    down[0] = False
    crew.command(sid, "turns", ["on"])
    crew.say(sid, "go", "partner")
    crew.join()
    assert [turn[0] for turn in script.turns[-2:]] == ["partner", "builder"]
    assert store.session(sid)["state"] == "idle"


@pytest.mark.posix_only
def test_push_sends_the_branch_to_origin(table, monkeypatch):
    pushed = []
    monkeypatch.setattr("smortboard.engine.git_bridge.has_remote", lambda repo: True)
    monkeypatch.setattr(
        "smortboard.engine.git_bridge.push", lambda repo, branch: pushed.append(branch)
    )
    crew, store, sid, *_ = table(None)
    crew.command(sid, "push", [])
    assert pushed == [store.session(sid)["branch"]]
    assert "pushed" in store.messages(sid)[-1]["text"]


def test_push_is_refused_without_an_origin(table, monkeypatch):
    monkeypatch.setattr("smortboard.engine.git_bridge.has_remote", lambda repo: False)
    crew, store, sid, *_ = table(None)
    with pytest.raises(Refused, match="no origin"):
        crew.command(sid, "push", [])


@pytest.mark.posix_only
def test_auto_push_sends_the_branch_after_a_turn(table):
    def answer(agent, task, workdir):
        with open(f"{workdir}/new.txt", "w") as handle:
            handle.write("x")
        git(workdir, "add", "-A")
        git(workdir, "commit", "-q", "-m", "added new")
        return reply()

    crew, store, sid, script, repo = table(answer)
    from pathlib import Path

    bare = Path(repo).parent / "origin.git"
    bare.mkdir()
    git(bare, "init", "-q", "--bare")
    git(repo, "remote", "add", "origin", str(bare))
    git(repo, "push", "-q", "origin", "development")
    branch = store.session(sid)["branch"]
    crew.command(sid, "push", ["on"])
    crew.say(sid, "add a file")
    crew.join()
    # the committed branch reached origin by itself
    assert git(bare, "rev-parse", branch) == git(repo, "rev-parse", branch)


def test_resume_clears_a_stop_and_is_refused_when_none(table):
    crew, store, sid, *_ = table(None)
    crew.command(sid, "stop", [])
    assert all(a["stopped"] for a in store.agents(sid))
    crew.command(sid, "resume", [])
    crew.join()
    assert not any(a["stopped"] for a in store.agents(sid))
    with pytest.raises(Refused, match="nothing here is stopped"):
        crew.command(sid, "resume", [])


def test_pause_all_and_resume_all_cover_the_board(table):
    crew, store, sid, *_ = table(None)
    assert crew.pause_all() == 1
    assert all(a["stopped"] for a in store.agents(sid))
    # a second pause finds nothing still running
    assert crew.pause_all() == 0
    assert crew.resume_all() == 1
    crew.join()
    assert not any(a["stopped"] for a in store.agents(sid))
    assert crew.resume_all() == 0
