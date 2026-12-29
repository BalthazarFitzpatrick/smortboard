"""sessions without a card, and the fixed list of commands"""

import sqlite3

import pytest

from smortboard.crew import teams
from smortboard.crew.crew import Refused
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
