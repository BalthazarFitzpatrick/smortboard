"""one turn against fake lab tools: real processes, real pipes, their real output formats"""

import json
import os
import threading
import time
from pathlib import Path

import pytest

from smortboard import kit
from smortboard.crew import forms, memory
from smortboard.crew import room as rooms
from smortboard.crew.room import Room
from smortboard.crew.turns import TurnFailed, TurnRunner
from smortboard.engine.vm import VmSpec
from smortboard.labs.base import TurnKit
from smortboard.store import Store
from tests.fakes import FolderDriver, deliver, make_repo

pytestmark = pytest.mark.posix_only

SCHEMA = forms.form(word=forms.TEXT)
# each run keeps its prompt and argv, then prints the next prepared answer
TOOL = """#!/bin/sh
n=$(ls "$HOME" | grep -c "^prompt-"); cat > "$HOME/prompt-$n"; printf '%s\\n' "$@" > "$HOME/argv-$n"
printf %s "$OPENCODE_CONFIG_CONTENT" > "$HOME/settings-$n"
. "$HOME/answer-$n"
"""


class Lab:
    def __init__(self, tmp_path) -> None:
        tools = tmp_path / "bin"
        tools.mkdir()
        for name in ("claude", "codex", "opencode"):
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
            self.session["id"], role, lab=lab, profile="a", model="m", effort="low", builds=1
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
            {"type": "tool_use", "name": tool, "input": {"command": command}}]}}
        for tool, command in [t if isinstance(t, tuple) else ("Bash", t) for t in tools]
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
    assert said == ["ran pytest -q"]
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
    assert json.loads(form.read_text()) == memory.with_handover(SCHEMA)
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


def test_a_handover_is_kept_and_everything_the_tool_said_is_logged(lab):
    agent = lab.agent()
    note = {"decided": "use round_money", "dropped": "", "next": "write the test"}
    lab.answers(claude({"word": "x", "handover": note}))
    assert lab.run(agent) == {"word": "x"}
    kept = lab.store.messages(lab.session["id"])[-1]
    assert (kept["kind"], kept["text"]) == (
        "handover",
        "decided: use round_money\nnext: write the test",
    )
    [log] = (lab.store.path.parent / "logs" / lab.session["id"]).iterdir()
    assert "round_money" in log.read_text()


def test_a_long_record_is_summed_up_once_and_goes_on_from_there(lab):
    agent = lab.agent()
    lab.say("you", "you", "keep the public api as it is")
    for number in range(36):
        lab.say("say", "partner", f"point {number}: " + "x" * 3000)
    lab.store.add_message(lab.session["id"], "handover", agent["name"], "next: the parser")
    lab.answers(claude({"summary": "they built the lexer"}), claude({"word": "x"}, thread="t1"),
                "exit 1\n", claude({"word": "y"}))  # fmt: skip
    lab.run(agent)
    assert memory.light_model("anthropic") in lab.argv(0) and "point 3:" in lab.prompt(0)
    for part in ("they built the lexer", "keep the public api", "next: the parser", "point 35:"):
        assert part in lab.prompt(1)
    assert "point 3:" not in lab.prompt(1) and len(lab.prompt(1)) < memory.WHOLE
    # its thread is gone, nothing new is old enough to sum up, so no model is asked again
    lab.run(agent)
    assert "they built the lexer" in lab.prompt(3) and "say a word" in lab.prompt(3)


def test_without_a_summary_the_end_of_the_record_goes_in(lab):
    agent = lab.agent()
    for number in range(40):
        lab.say("say", "partner", f"point {number}: " + "x" * 3000)
    lab.answers("exit 1\n", claude({"word": "x"}))
    lab.run(agent)
    assert "point 39:" in lab.prompt(1) and len(lab.prompt(1)) < memory.WHOLE


def test_a_full_context_starts_a_new_thread_from_the_record(lab):
    agent = lab.agent()
    lab.store.set_agent(agent["id"], thread="old", context_pct=85.0)
    lab.say("you", "you", "the task")
    lab.answers(claude({"word": "x"}))
    lab.run(lab.store.agent(agent["id"]))
    assert "--resume" not in lab.argv(0) and "the task" in lab.prompt(0)


def test_a_huge_message_keeps_its_start_in_a_new_and_in_a_running_thread(lab):
    agent = lab.agent()
    lab.answers(claude({"word": "x"}), claude({"word": "x"}))
    for number in range(2):
        lab.say("you", "you", f"fix parser {number}, here is the log:\n" + "l" * 61000 + " the end")
        lab.run(agent)
        assert f"fix parser {number}" in lab.prompt(number) and "the end" in lab.prompt(number)
        assert len(lab.prompt(number)) < memory.WHOLE


def test_no_message_is_missing_from_the_summaries():
    record = [{"id": i, "kind": "say", "text": f"<point {i}>" + "x" * 9000} for i in range(1, 60)]
    seen = []

    def write(messages):
        return "\n\n".join(m["text"] for m in messages)

    memory.recall(
        {"summary": {}}, record, [], write, lambda task: seen.append(task) or "s", lambda k: None
    )
    assert all(any(f"<point {i}>" in task for task in seen) for i in range(1, 58))


def test_a_handover_reaches_the_next_thread_of_a_short_record_too(lab):
    agent = lab.agent()
    lab.store.add_message(lab.session["id"], "handover", agent["name"], "dropped: regex, it hangs")
    lab.store.set_agent(agent["id"], thread="old", context_pct=90.0)
    lab.answers(claude({"word": "x"}))
    lab.run(agent)
    assert "regex, it hangs" in lab.prompt(0)


def test_a_missing_tool_is_asked_for_once_and_then_noted(lab):
    agent = lab.agent()

    def check_end(tools):
        return [] if "mcp__codegraph__explore" in tools else ["use codegraph"]

    lab.answers(
        claude({"word": "x"}),
        claude({"word": "y"}, tools=[("mcp__codegraph__explore", "")]),
        claude({"word": "a"}),
        claude({"word": "b"}),
    )
    assert lab.run(agent, start="keep it small", check_end=check_end) == {"word": "y"}
    assert "keep it small" in lab.prompt(0) and "use codegraph" in lab.prompt(1)
    assert lab.run(agent, check_end=check_end) == {"word": "b"}
    notes = [m["text"] for m in lab.store.messages(lab.session["id"]) if m["kind"] == "sys"]
    assert notes == ["builder was told once and went on without: use codegraph"]


def test_a_good_reply_survives_trouble_in_the_extra_round(lab):
    agent = lab.agent()
    lab.answers(claude({"word": "good"}), "echo boom >&2; exit 1\n")
    assert lab.run(agent, check_end=lambda tools: ["use x"]) == {"word": "good"}


@pytest.fixture
def room(lab):
    """the same lab behind a real room, so the kit's own steps run too"""
    session = lab.session["id"]
    lab.store.set_session(session, workdir=str(lab.home / "repo"))
    lab.driver.remove(lab.session["vm"])
    made = Room(lab.store, lab.driver, lab.runner, session, deliver, lambda seconds: None)
    made._deliveries = lambda: [deliver("anthropic", "a")]
    made.space()
    lab.home = lab.driver.vms[lab.session["vm"]]
    return made


def kit_file(text):
    kit.user_file().write_text("[mcp.codegraph]\noff = true\n" + text)


def test_the_end_of_a_turn_asks_only_for_what_there_is_and_never_waits_for_good(
    lab, room, monkeypatch
):
    monkeypatch.setattr(rooms, "HOOK_SECONDS", 0.5)
    kit_file('[[hook]]\nwhen = "turn end"\nneed = "mcp__codegraph__*"\n')
    lab.answers(claude({"word": "a"}), claude({"word": "b"}), claude({"word": "c"}))
    agent = lab.agent()
    assert room.turn(agent, "t", SCHEMA) == {"word": "a"}
    kit_file('[[hook]]\nwhen = "turn end"\nrun = "sleep 5 # long"\n')
    assert room.turn(agent, "t", SCHEMA) == {"word": "c"}
    assert "took longer" in lab.prompt(2)


def test_a_stop_while_the_kit_is_prepared_counts(lab, room, monkeypatch):
    agent, real = lab.agent(), room._extras

    def slow(*args):
        lab.store.set_agent(agent["id"], stopped=1)
        return real(*args)

    monkeypatch.setattr(room, "_extras", slow)
    with pytest.raises(rooms.Hold, match="stopped"):
        room.turn(agent, "t", SCHEMA)


# ---- z.ai, whose tool prints what opencode 2.7.0 printed (s17)


def zai(*parts, thread="ses_1", tokens=None):
    used = tokens or {"input": 60, "output": 20, "reasoning": 5, "cache": {"read": 40, "write": 0}}
    end = {"type": "step_finish", "part": {"reason": "stop", "tokens": used}}
    rows = [{**row, "sessionID": thread} for row in (*parts, end)]
    return "".join(f"cat <<'X'\n{json.dumps(row)}\nX\n" for row in rows)


def zai_text(text):
    return {"type": "text", "part": {"text": text}}


def zai_tool(tool, **given):
    return {"type": "tool_use", "part": {"tool": tool, "state": {"input": given}}}


def zai_error(kind, message="no"):
    return {"type": "error", "error": {"type": kind, "message": message}}


def test_zai_reply_tools_and_tokens(lab):
    agent = lab.agent("zai")
    tools = (zai_tool("shell", command="ls"), zai_tool("codegraph_codegraph_explore", query="x"))
    ready = TurnKit("/kit", ({"name": "codegraph", "command": ["codegraph"], "env": {}},), True)
    lab.answers(zai(zai_text("looking"), *tools, zai_text('```json\n{"word": "x"}\n```')))
    assert lab.run(agent, kit=ready) == {"word": "x"}
    said = [m["text"] for m in lab.store.messages(lab.session["id"])]
    assert said == ["looking", "ran ls", "used mcp__codegraph__codegraph_explore"]
    row = lab.store.agent(agent["id"])
    assert (row["tokens"], row["thread"]) == (85, "ses_1")
    assert lab.argv(0)[-1] == "zai-coding-plan/m#low"
    given = json.loads((lab.home / "settings-0").read_text())
    assert given["plugins"] == [{"package": "/kit/opencode", "options": {"servers": ["codegraph"]}}]
    assert {"action": "codegraph_*", "resource": "*", "effect": "allow"} in given["permissions"]
    assert '"word"' in given["agents"]["smortboard"]["system"]
    # opencode refuses a model it did not ship with, unless the settings name it
    assert given["providers"]["zai-coding-plan"]["models"] == {"m": {"name": "m"}}


def test_zai_continues_only_a_session_that_is_still_there(lab):
    agent = lab.agent("zai")
    base = lab.home / ".local/share/opencode"
    base.mkdir(parents=True)
    (base / "opencode.db-wal").write_bytes(b"\0ses_1\0")
    lab.answers(*[zai(zai_text('{"word": "x"}'))] * 3)
    lab.say("you", "you", "first order")
    lab.run(agent)
    lab.run(agent)
    assert lab.argv(1)[-2:] == ["--session", "ses_1"] and "first order" not in lab.prompt(1)
    (base / "opencode.db-wal").unlink()
    lab.run(agent)
    assert "--session" not in lab.argv(2) and "first order" in lab.prompt(2)


@pytest.mark.parametrize(
    ("kind", "reason"),
    [("provider.auth", "BAD_LOGIN"), ("provider.quota", "USAGE_LIMIT"), ("provider.x", "CRASH")],
)
def test_zai_errors_come_with_exit_code_0(lab, kind, reason):
    agent = lab.agent("zai")
    lab.answers(zai(zai_error(kind)), zai(zai_error(kind)))
    with pytest.raises(TurnFailed) as failed:
        lab.run(agent)
    assert failed.value.reason == reason


def test_zai_without_a_network_is_given_up(lab):
    agent = lab.agent("zai")
    wait = {"type": "retry", "attempt": 6, "error": {"type": "provider.transport", "message": "no"}}
    lab.answers(zai(wait) + "sleep 20\n")
    began = time.monotonic()
    with pytest.raises(TurnFailed) as failed:
        lab.run(agent)
    assert failed.value.reason == "API_UNREACHABLE" and time.monotonic() - began < 15


def test_a_field_that_can_only_mean_no_may_be_left_out(lab):
    agent = lab.agent("zai")
    asks = {"to": "codex", "text": "well?", "needs_answer": True}
    said = {"messages": [{"to": "user", "text": "hello"}, asks], "text": ""}
    lab.answers(zai(zai_text(json.dumps(said))))
    home = str(lab.home / "repo")
    form = forms.planning_form(["codex"])
    given = lab.runner.run(lab.session, agent, "talk", form, home, {})
    # nor is a misspelled one lost, as glm wrote it
    assert given["messages"] == [
        {"to": "user", "text": "hello", "needs_an_answer": False},
        {"to": "codex", "text": "well?", "needs_an_answer": True},
    ]
    assert (given["cards"], given["ready"]) == ([], False)
    # what a message says, or whether a finding blocks, is never guessed
    for form, half, missing in (
        (forms.talk_form([]), {"messages": [{"to": "user"}]}, "text"),
        (forms.REVIEW, {"summary": "", "verdicts": [], "findings": [{"file": "a"}]}, "blocking"),
    ):
        forms.fill_in(half, form)
        assert missing in forms.misfit(half, form)
