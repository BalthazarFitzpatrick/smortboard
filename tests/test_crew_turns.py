"""one turn against fake lab tools: real processes, real pipes, their real output formats"""

import json
import os
import threading
import time
from pathlib import Path

import pytest

from smortboard.crew import forms
from smortboard.crew.turns import TurnFailed, TurnRunner
from smortboard.engine.vm import VmSpec
from smortboard.store import Store
from tests.fakes import FolderDriver, make_repo

pytestmark = pytest.mark.posix_only

SCHEMA = forms.form(word=forms.TEXT)
# each run keeps its prompt and argv, then prints the next prepared answer
TOOL = """#!/bin/sh
n=$(ls "$HOME" | grep -c "^prompt-"); cat > "$HOME/prompt-$n"; printf '%s\\n' "$@" > "$HOME/argv-$n"
. "$HOME/answer-$n"
"""


class Lab:
    def __init__(self, tmp_path) -> None:
        tools = tmp_path / "bin"
        tools.mkdir()
        for name in ("claude", "codex"):
            (tools / name).write_text(TOOL)
            (tools / name).chmod(0o755)
        repo = make_repo(tmp_path / "repo")

        self.driver = FolderDriver(tmp_path / "vms", f"{tools}:{os.environ['PATH']}")
        self.store = Store(tmp_path / "board.db")
        project = self.store.add_project("p", str(repo), "development")
        self.session = self.store.add_session(project["id"], "s", "talk/s")

        self.driver.create(VmSpec(name=self.session["vm"], workspace=repo))
        self.home = self.driver.vms[self.session["vm"]]
        self.runner = TurnRunner(self.store, self.driver)

    def agent(self, lab="anthropic", role="builder"):
        return self.store.add_agent(
            self.session["id"], role, lab=lab, profile="a", model="m", effort="low", mode="edit"
        )

    def answers(self, *scripts):
        for number, script in enumerate(scripts):
            (self.home / f"answer-{number}").write_text(script)

    def prompt(self, number):
        return (self.home / f"prompt-{number}").read_text()

    def argv(self, number):
        return (self.home / f"argv-{number}").read_text().splitlines()

    def run(self, agent, task="say a word", **opts):
        home = str(self.home / "repo")
        return self.runner.run(self.session, agent, task, SCHEMA, home, {}, **opts)

    def say(self, kind, author, text, target="everyone"):
        self.store.add_message(self.session["id"], kind, author, text, target)


@pytest.fixture
def lab(tmp_path):
    made = Lab(tmp_path)
    yield made
    made.store.close()


def claude(reply, thread="t1", cost=0.5, tools=()):
    lines = [
        {"type": "assistant", "message": {"usage": {"input_tokens": 500}, "content": [
            {"type": "tool_use", "name": "Bash", "input": {"command": command}}]}}
        for command in tools
    ]  # fmt: skip
    lines.append({
        "type": "result", "is_error": False, "result": "ok", "session_id": thread,
        "structured_output": reply, "total_cost_usd": cost,
        "usage": {"input_tokens": 10, "output_tokens": 5},
        "modelUsage": {"m": {"contextWindow": 1000}},
    })  # fmt: skip
    return "".join(f"cat <<'X'\n{json.dumps(line)}\nX\n" for line in lines)


def test_second_turn_continues_the_thread_with_only_what_is_new(lab):
    agent = lab.agent()
    lab.answers(claude({"word": "one"}), claude({"word": "two"}, cost=0.75))
    lab.say("you", "you", "first order")
    assert lab.run(agent) == {"word": "one"}
    lab.say("say", "reviewer", "for you alone", "builder")
    lab.say("say", "reviewer", "not yours", "tester")
    assert lab.run(agent) == {"word": "two"}
    assert "first order" in lab.prompt(0) and "first order" not in lab.prompt(1)
    assert "for you alone" in lab.prompt(1) and "not yours" not in lab.prompt(1)
    assert "--resume" not in lab.argv(0) and "t1" in lab.argv(1)
    row = lab.store.agent(agent["id"])
    # the tool reports the whole thread's cost, so the second turn adds only its own part
    assert (row["tokens"], row["cost_usd"], row["busy"]) == (30, 0.75, 0)


def test_lost_thread_starts_again_from_the_whole_record(lab):
    agent = lab.agent()
    lab.answers(
        claude({"word": "one"}), "echo 'No conversation found' >&2; exit 1\n",
        claude({"word": "two"}, thread="t2"),
    )  # fmt: skip
    lab.say("you", "you", "first order")
    lab.run(agent)
    assert lab.run(agent) == {"word": "two"}
    assert "first order" in lab.prompt(2) and "--resume" not in lab.argv(2)
    assert lab.store.agent(agent["id"])["thread"] == "t2"


def test_steps_and_tool_calls_reach_the_transcript(lab):
    agent, steps = lab.agent(), []
    lab.answers(claude({"word": "x"}, tools=["pytest -q", 'echo "step 2 done"']))
    lab.run(agent, on_step=steps.append)
    said = [m["text"] for m in lab.store.messages(lab.session["id"])]
    assert said == ["ran pytest -q", 'ran echo "step 2 done"']
    assert steps == [2]
    assert lab.store.agent(agent["id"])["context_pct"] == 50.0


def test_reply_that_does_not_fit_is_sent_back_once(lab):
    agent = lab.agent()
    lab.answers(claude({"wort": "x"}), claude({"word": "x"}))
    assert lab.run(agent) == {"word": "x"}
    assert "has no word" in lab.prompt(1)


def test_reply_that_never_fits_fails_the_turn(lab):
    agent = lab.agent()
    lab.answers(claude({"word": "x"}), claude({"word": "x"}))
    with pytest.raises(TurnFailed) as failed:
        lab.run(agent, check=lambda reply: "agreed alone is no answer")
    assert failed.value.reason == "WRONG_FORM"


def test_blind_turn_sees_no_record_and_leaves_the_thread_alone(lab):
    agent = lab.agent()
    lab.answers(claude({"word": "x"}, thread="other"))
    lab.say("you", "you", "the whole story")
    lab.run(agent, blind=True)
    assert "the whole story" not in lab.prompt(0)
    assert lab.store.agent(agent["id"])["thread"] is None


def test_codex_reply_limits_and_context(lab):
    agent = lab.agent("openai")
    events = [
        {"type": "thread.started", "thread_id": "c1"},
        {"type": "item.completed", "item": {"type": "agent_message", "text": '{"word": "hi"}'}},
        {"type": "turn.completed", "usage": {"input_tokens": 100, "output_tokens": 20}},
    ]
    token_count = {"payload": {
        "type": "token_count",
        "info": {"model_context_window": 200, "last_token_usage": {"total_tokens": 50}},
        "rate_limits": {"primary": {"window_minutes": 300, "used_percent": 40, "resets_at": 9}},
    }}  # fmt: skip
    folder = lab.home / "codex-home" / "sessions"
    folder.mkdir(parents=True)
    (folder / "rollout-c1.jsonl").write_text(json.dumps(token_count) + "\n")
    lab.answers("".join(f"cat <<'X'\n{json.dumps(event)}\nX\n" for event in events))
    env = {"CODEX_HOME": str(folder.parent)}
    where = str(lab.home / "repo")
    assert lab.runner.run(lab.session, agent, "go", SCHEMA, where, env) == {"word": "hi"}
    row = lab.store.agent(agent["id"])
    assert (row["tokens"], row["context_pct"], row["thread"]) == (120, 25.0, "c1")
    [window] = lab.store.windows()[("openai", "a")]
    assert (window["name"], window["used"]) == ("5h", 0.4)
    form = Path(f"/tmp/form-{agent['id']}.json")
    assert json.loads(form.read_text()) == SCHEMA
    form.unlink()


def test_stop_ends_the_turn_and_its_children(lab):
    agent = lab.agent()
    lab.answers('sleep 60 & echo $! > "$HOME/child"; wait\n')
    caught = []

    def work():
        try:
            lab.run(agent)
        except TurnFailed as failed:
            caught.append(failed.reason)

    thread = threading.Thread(target=work)
    thread.start()
    end = time.monotonic() + 20
    while not (lab.home / "child").exists() and time.monotonic() < end:
        time.sleep(0.02)
    time.sleep(0.05)
    assert lab.runner.stop(lab.session["vm"], agent["id"])
    thread.join(20)
    assert caught == ["STOPPED"]
    assert not lab.runner.stop(lab.session["vm"], agent["id"])


def test_full_error_pipe_does_not_hang_the_turn(lab):
    agent = lab.agent()
    noise = "i=0; while [ $i -lt 3000 ]; do echo 'a long line of warnings on stderr' >&2; i=$((i+1)); done\n"
    lab.answers(noise + claude({"word": "x"}))
    assert lab.run(agent) == {"word": "x"}
