"""sessions without a card, and the fixed list of commands"""

import pytest

from smortboard import profiles
from smortboard.crew.crew import Crew, Refused
from smortboard.store import Store
from tests.fakes import FolderDriver, Script, deliver, git, make_repo


def reply(*messages):
    rows = [{"to": to, "text": text, "needs_an_answer": ask} for to, text, ask in messages]
    return {"messages": rows}


@pytest.fixture
def table(tmp_path):
    profiles.add_profile("work", "{}", "openai", "api_key")
    made = []

    def make(answer):
        repo = make_repo(tmp_path / "shop")
        store = Store(tmp_path / "board.db")
        driver, script = FolderDriver(tmp_path / "vms"), Script(answer)
        crew = Crew(store, lambda: driver, deliver, script, sleep=lambda seconds: None)
        project = store.add_project("shop", str(repo), "development")
        session = crew.new_session(project["id"])
        made.append((crew, store))
        return crew, store, session["id"], script, repo

    yield make
    for crew, store in made:
        crew.join()
        store.close()


@pytest.mark.posix_only
def test_agents_answer_each_other_until_it_is_quiet(table):
    def answer(agent, task, workdir):
        # both hear the user; only the builder has something to say, and only to the lead
        if agent["name"] == "builder":
            return reply(("lead", "can you check this?", False))
        return reply()

    crew, store, sid, script, _ = table(answer)
    crew.command(sid, "hire", ["codex", "gpt-6.2-sol"])
    crew.say(sid, "look at the readme")
    crew.join()
    assert [turn[0] for turn in script.turns] == ["lead", "builder", "lead"]
    assert store.session(sid)["state"] == "idle"


@pytest.mark.posix_only
def test_two_agents_that_never_stop_are_stopped(table):
    def answer(agent, task, workdir):
        other = "builder" if agent["name"] == "lead" else "lead"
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
    crew.command(sid, "hire", ["codex", "gpt-6.2-sol", "high", "review", "tester"])
    crew.command(sid, "hire", ["claude", "opus-5.6", "low", "edit", "tester"])
    crew.command(sid, "effort", ["tester", "low"])
    crew.command(sid, "mode", ["tester", "plan"])
    crew.command(sid, "model", ["tester-2", "haiku-5.5"])
    crew.command(sid, "fire", ["lead"])
    rows = [(a["name"], a["model"], a["effort"], a["mode"]) for a in store.agents(sid)]
    assert rows == [
        ("tester", "gpt-6.2-sol", "low", "plan"),
        # haiku has no effort levels, so the old one does not travel along
        ("tester-2", "claude-haiku-5-5", None, "edit"),
    ]


@pytest.mark.parametrize(
    ("name", "words", "says"),
    [
        ("compact", [], "no command"),
        ("hire", ["gemini", "pro"], "no lab"),
        ("hire", ["claude", "gpt-6.2-sol"], "no model"),
        ("hire", ["claude"], "different words"),
        ("effort", ["lead", "extreme"], "opus"),
        ("fire", ["lead"], "last agent"),
        ("skill", ["lead", "../../etc"], "no skill"),
        ("design", ["straight"], "before a card"),
    ],
)
def test_what_cannot_be_done_is_said_in_words(table, name, words, says):
    crew, _, sid, *_ = table(None)
    with pytest.raises(Refused, match=says):
        crew.command(sid, name, words)
