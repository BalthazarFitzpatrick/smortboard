"""one turn of one agent: build the prompt from smortboard's record, run the lab's tool, read the reply

the record is the source. a lab's own thread only saves tokens: when it is there, the prompt holds
what is new since the agent's last turn, and when it is gone the whole record goes in again
"""

import contextlib
import json
import re
import subprocess
import tempfile
import threading
from collections.abc import Callable
from dataclasses import replace
from typing import Any

from smortboard.crew import briefs, forms
from smortboard.engine.vm import VmDriver
from smortboard.labs.base import CRASH, Result, Turn
from smortboard.labs.registry import NAMES, get_adapter
from smortboard.store.api import Store

STOPPED, WRONG_FORM = "STOPPED", "WRONG_FORM"
_STEP = re.compile(r"\bstep (\d+) done\b")
# a turn that outlived a crash of the board must not work beside its successor. $$ stays the same
# through exec, so the file names the tool's own process
_LAUNCH = (
    'f="$HOME/.smortboard/$SMORTBOARD_AGENT.pid"; mkdir -p "$HOME/.smortboard"; '
    'old=$(cat "$f" 2>/dev/null); [ -n "$old" ] && '
    'grep -qaE "claude|codex" "/proc/$old/cmdline" 2>/dev/null && kill -TERM "$old"; '
    'echo $$ > "$f"; exec "$@"'
)
_KILL = (
    'p=$(cat "$HOME/.smortboard/$1.pid" 2>/dev/null) && pkill -TERM -P "$p"; kill -TERM "$p"; true'
)

Check = Callable[[dict[str, Any]], str | None]


class TurnFailed(RuntimeError):
    def __init__(self, agent: dict[str, Any], reason: str, text: str, resets_at=None) -> None:
        super().__init__(f"{agent['name']}: {reason}: {text}")
        self.agent, self.reason, self.text, self.resets_at = agent, reason, text, resets_at


def author_label(message: dict[str, Any]) -> str:
    who = message["author"]
    label = "the user, an order" if who == "you" else who
    if message["target"] != "everyone":
        label += " to " + ("the user" if message["target"] == "you" else message["target"])
    return label


def heard_by(message: dict[str, Any], name: str) -> bool:
    """what an agent gets to read: what was said to it or to everyone, never the tool lines"""
    if message["kind"] in ("tool", "sys"):
        return False
    return message["target"] in ("everyone", "you", name) or message["author"] == name


def record_text(messages: list[dict[str, Any]]) -> str:
    return "\n\n".join(
        f"[{author_label(m)}]\n{m['data'].get('prompt') or m['text']}" for m in messages
    )


class TurnRunner:
    def __init__(self, store: Store, driver: VmDriver) -> None:
        self.store = store
        self.driver = driver
        self._live: dict[str, subprocess.Popen] = {}
        self._stopped: set[str] = set()
        self._lock = threading.Lock()

    def run(
        self,
        session: dict[str, Any],
        agent: dict[str, Any],
        task: str,
        schema: dict[str, Any],
        workdir: str,
        env: dict[str, str],
        check: Check | None = None,
        on_step: Callable[[int], None] = lambda number: None,
        blind: bool = False,
    ) -> dict[str, Any]:
        """the filled in form, or TurnFailed. blind runs a fresh agent that sees no record"""
        crew = self.store.agents(session["id"])
        agent = self.store.agent(agent["id"])
        messages = [m for m in self.store.messages(session["id"]) if heard_by(m, agent["name"])]
        last = messages[-1]["id"] if messages else 0
        turn = Turn(
            system=briefs.system(agent, crew, NAMES),
            model=agent["model"],
            effort=agent["effort"],
            schema=schema,
            thread=None if blind else agent["thread"],
            before={} if blind else agent["totals"],
        )
        self.store.set_agent(agent["id"], busy=1)
        try:
            prompt = task if blind else self._prompt(agent, messages, task, turn.thread)
            result = self._attempt(session, agent, turn, prompt, workdir, env, on_step)
            if turn.thread and result.reason == CRASH and not result.tokens:
                # the lab lost its thread (a new vm, a cleared folder): start over from the record
                turn = replace(turn, thread=None, before={})
                prompt = self._prompt(agent, messages, task, None)
                result = self._attempt(session, agent, turn, prompt, workdir, env, on_step)
            wrong = self._wrong(agent, result, schema, check)
            if wrong:
                turn = replace(turn, thread=result.thread, before=result.totals)
                again = f"your reply does not fit: {wrong}. send the whole reply again, corrected."
                result = self._attempt(session, agent, turn, again, workdir, env, on_step)
                wrong = self._wrong(agent, result, schema, check)
                if wrong:
                    raise TurnFailed(agent, WRONG_FORM, wrong)
            if not blind:
                self.store.set_agent(
                    agent["id"],
                    thread=result.thread,
                    totals=result.totals,
                    seen=last,
                    context_pct=result.context_pct,
                )
            return result.reply
        finally:
            self.store.set_agent(agent["id"], busy=0)

    def _prompt(
        self, agent: dict[str, Any], messages: list[dict[str, Any]], task: str, thread: str | None
    ) -> str:
        if thread:
            fresh = [
                m for m in messages if m["id"] > agent["seen"] and m["author"] != agent["name"]
            ]
            head = "new since your last turn:"
        else:
            fresh, head = messages, "the conversation so far:"
        said = f"{head}\n\n{record_text(fresh)}\n\n---\n\n" if fresh else ""
        return f"{said}your turn, {agent['name']}.\n\n{task}"

    def _wrong(
        self, agent: dict[str, Any], result: Result, schema: dict[str, Any], check: Check | None
    ) -> str | None:
        if result.reason:
            raise TurnFailed(agent, result.reason, result.text, result.resets_at)
        if result.reply is None:
            return "it is not in the form"
        return forms.misfit(result.reply, schema) or (check(result.reply) if check else None)

    def _attempt(
        self,
        session: dict[str, Any],
        agent: dict[str, Any],
        turn: Turn,
        prompt: str,
        workdir: str,
        env: dict[str, str],
        on_step: Callable[[int], None],
    ) -> Result:
        vm = session["vm"]
        if agent["lab"] == "openai" and turn.schema:
            path = f"/tmp/form-{agent['id']}.json"
            put = ["sh", "-c", 'cat > "$1"', "sh", path]
            self.driver.exec(vm, put, input=json.dumps(turn.schema), check=True)
            turn = replace(turn, schema_path=path)
        adapter = get_adapter(agent["lab"])
        argv = ["sh", "-c", _LAUNCH, "sh", *adapter.command(turn)]
        env = {**env, "SMORTBOARD_AGENT": agent["id"]}
        # stderr goes to a file: a full pipe nobody reads would stop the tool for good
        with tempfile.TemporaryFile() as errors:
            proc = self.driver.open(vm, argv, stderr=errors, workdir=workdir, env=env)
            with self._lock:
                self._live[agent["id"]] = proc
            try:
                with contextlib.suppress(BrokenPipeError):
                    proc.stdin.write(prompt.encode())
                with contextlib.suppress(BrokenPipeError):
                    proc.stdin.close()
                self._listen(session, agent, adapter, proc, on_step)
                code = proc.wait()
            finally:
                with self._lock:
                    self._live.pop(agent["id"], None)
                    stopped = agent["id"] in self._stopped
                    self._stopped.discard(agent["id"])
                proc.stdout.close()
            errors.seek(0)
            result = adapter.result(code, errors.read().decode(errors="replace"))
        self._account(session, agent, adapter, result, env)
        if stopped:
            raise TurnFailed(agent, STOPPED, "stopped")
        return result

    def _listen(self, session, agent, adapter, proc, on_step) -> None:
        held: str | None = None
        for line in proc.stdout:
            try:
                raw = json.loads(line)
            except ValueError:
                continue
            if not isinstance(raw, dict):
                continue
            for event in adapter.read(raw):
                if held is not None and event.kind in ("text", "tool"):
                    # words between two steps are shown; the last ones are the reply itself
                    self._line(session, agent, held)
                    held = None
                if event.kind == "text":
                    held = event.text
                elif event.kind == "tool":
                    done = _STEP.findall(event.text)
                    # a call that only reports a step moves the count; it is not worth a line
                    if not done or not event.text.startswith("ran echo"):
                        self._line(session, agent, event.text)
                    for number in done:
                        on_step(int(number))
                elif event.kind == "limits":
                    self._windows(agent, event.data["windows"])
                elif event.kind == "bad_login":
                    # it would only retry the dead login for another minute and a half
                    self._kill(session["vm"], agent["id"], proc)

    def _line(self, session: dict[str, Any], agent: dict[str, Any], text: str) -> None:
        short = " ".join(text.split())
        # a reply in the form can come more than once; it is not a line for people
        if short and not short.startswith("{"):
            self.store.add_message(session["id"], "tool", agent["name"], short[:300])

    def _windows(self, agent: dict[str, Any], windows: list[Any]) -> None:
        if windows:
            rows = [window.as_dict() for window in windows]
            self.store.set_windows(agent["lab"], agent["profile"], rows)

    def _account(self, session, agent, adapter, result: Result, env: dict[str, str]) -> None:
        probe = adapter.probe()
        if probe:
            with contextlib.suppress(Exception):
                said = self.driver.exec(session["vm"], probe, env=env, timeout=30).stdout
                self._windows(agent, adapter.read_probe(said, result))
        self.store.spend(agent["id"], result.tokens, result.cost_usd or 0.0)

    def _kill(self, vm: str, agent_id: str, proc: subprocess.Popen) -> None:
        # ending the host's side alone would leave the agent working in the vm
        with contextlib.suppress(Exception):
            self.driver.exec(vm, ["sh", "-c", _KILL, "sh", agent_id], timeout=20)
        with contextlib.suppress(OSError):
            proc.terminate()

    def stop(self, vm: str, agent_id: str) -> bool:
        """ends the turn an agent is in; False when it is not in one"""
        with self._lock:
            proc = self._live.get(agent_id)
            if proc is None:
                return False
            self._stopped.add(agent_id)
        self._kill(vm, agent_id, proc)
        return True

    def stop_all(self) -> None:
        with self._lock:
            live = list(self._live)
        for agent_id in live:
            self.stop(self.store.session(self.store.agent(agent_id)["session_id"])["vm"], agent_id)
