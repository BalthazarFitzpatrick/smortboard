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
from datetime import UTC, datetime
from typing import IO, Any

from smortboard.crew import briefs, forms, memory
from smortboard.engine.vm import VmDriver
from smortboard.labs.base import CRASH, Result, Turn, TurnKit
from smortboard.labs.registry import NAMES, get_adapter
from smortboard.store.api import Store

STOPPED, WRONG_FORM = "STOPPED", "WRONG_FORM"
_STEP = re.compile(r"\bstep (\d+) done\b")
# a turn that outlived a crash of the board must not work beside its successor. $$ stays the same
# through exec, so the file names the tool's own process
_LAUNCH = (
    'f="$HOME/.smortboard/$SMORTBOARD_AGENT.pid"; mkdir -p "$HOME/.smortboard"; '
    'old=$(cat "$f" 2>/dev/null); [ -n "$old" ] && '
    'grep -qaE "claude|codex|opencode" "/proc/$old/cmdline" 2>/dev/null && kill -TERM "$old"; '
    'echo $$ > "$f"; exec "$@"'
)
# paused first, or it could start one more child between the two kills, and that one would live on
_KILL = (
    'p=$(cat "$HOME/.smortboard/$1.pid" 2>/dev/null) || exit 0; kill -STOP "$p"; '
    'pkill -TERM -P "$p"; kill -TERM "$p"; kill -CONT "$p"; true'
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
    if message["kind"] in ("tool", "sys", "handover"):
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
        # the tools each agent used in its turn
        self._tools: dict[str, set[str]] = {}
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
        kit: TurnKit | None = None,
        start: str = "",
        check_end: Callable[[set[str]], list[str]] = lambda tools: [],
    ) -> dict[str, Any]:
        """the filled in form, or TurnFailed. blind runs a fresh agent that sees no record. start
        goes in front of the task; check_end says what is missing, given the tools it used"""
        task = f"{start}\n\n{task}" if start else task
        self._tools[agent["id"]] = set()
        crew = self.store.agents(session["id"])
        agent = self.store.agent(agent["id"])
        # what is left to say later stands in the form, after everything the step itself needs
        form = schema if blind else memory.with_handover(schema)
        record = self.store.messages(session["id"])
        messages = [m for m in record if heard_by(m, agent["name"])]
        notes = [m for m in record if (m["kind"], m["author"]) == ("handover", agent["name"])]
        full = (agent["context_pct"] or 0) >= memory.FULL_PCT
        last = messages[-1]["id"] if messages else 0
        turn = Turn(
            system=briefs.system(
                agent, crew, NAMES, session["mode"] == "plan", session["data"].get("renamed")
            ),
            model=agent["model"],
            effort=agent["effort"],
            schema=form,
            thread=None if blind or full else agent["thread"],
            before={} if blind or full else agent["totals"],
            kit=kit,
        )
        self.store.set_agent(agent["id"], busy=1)

        def recall() -> str:
            return self._recall(session, agent, messages, notes, workdir, env)

        try:
            prompt = task if blind else self._prompt(agent, messages, task, turn.thread, recall)
            result = self._attempt(session, agent, turn, prompt, workdir, env, on_step)
            if turn.thread and result.reason == CRASH and not result.tokens:
                # the lab lost its thread (a new vm, a cleared folder): start over from the record
                turn = replace(turn, thread=None, before={})
                prompt = self._prompt(agent, messages, task, None, recall)
                result = self._attempt(session, agent, turn, prompt, workdir, env, on_step)
            wrong = self._wrong(agent, result, schema, check)
            if wrong:
                turn = replace(turn, thread=result.thread, before=result.totals)
                again = f"your reply does not fit: {wrong}. send the whole reply again, corrected."
                result = self._attempt(session, agent, turn, again, workdir, env, on_step)
                wrong = self._wrong(agent, result, schema, check)
                if wrong:
                    raise TurnFailed(agent, WRONG_FORM, wrong)
            missing = check_end(self._tools[agent["id"]])
            if missing:
                turn = replace(turn, thread=result.thread, before=result.totals)
                said = "before this turn ends:\n" + "\n".join(missing)
                said += "\n\ndo that, then send the whole reply again."
                second = self._attempt(session, agent, turn, said, workdir, env, on_step)
                # the first reply was good, so trouble in this extra round does not lose it
                if not second.reason and not self._wrong(agent, second, schema, check):
                    result = second
                for line in check_end(self._tools[agent["id"]]):
                    text = f"{agent['name']} was told once and went on without: {line}"
                    self.store.add_message(session["id"], "sys", "smortboard", text)
            if not blind:
                self.store.set_agent(
                    agent["id"],
                    thread=result.thread,
                    totals=result.totals,
                    seen=last,
                    context_pct=result.context_pct,
                )
                said = memory.handover_text(result.reply.pop("handover", None))
                if said:
                    self.store.add_message(session["id"], "handover", agent["name"], said)
            return result.reply
        finally:
            self.store.set_agent(agent["id"], busy=0)

    def _prompt(
        self,
        agent: dict[str, Any],
        messages: list[dict[str, Any]],
        task: str,
        thread: str | None,
        recall: Callable[[], str],
    ) -> str:
        if thread:
            fresh = [
                m for m in messages if m["id"] > agent["seen"] and m["author"] != agent["name"]
            ]
            head, text = "new since your last turn:", memory.fit(fresh, record_text, memory.WHOLE)
        else:
            head, text = "the conversation so far:", recall()
        said = f"{head}\n\n{text}\n\n---\n\n" if text else ""
        return f"{said}your turn, {agent['name']}.\n\n{task}"

    def _recall(self, session, agent, messages, notes, workdir, env) -> str:
        def summarise(task: str) -> str | None:
            turn = Turn(
                system="you write summaries. you use no tools.",
                model=memory.light_model(agent["lab"]),
                schema=memory.SUMMARY_FORM,
            )
            done = self._attempt(session, agent, turn, task, workdir, env, lambda number: None)
            fits = not done.reason and done.reply
            return done.reply["summary"] if fits and "summary" in done.reply else None

        def keep(summary: dict[str, Any]) -> None:
            self.store.set_agent(agent["id"], summary=summary)

        return memory.recall(agent, messages, notes, record_text, summarise, keep)

    def _wrong(
        self, agent: dict[str, Any], result: Result, schema: dict[str, Any], check: Check | None
    ) -> str | None:
        if result.reason:
            raise TurnFailed(agent, result.reason, result.text, result.resets_at)
        if result.reply is None:
            return "it is not in the form"
        forms.fill_in(result.reply, schema)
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
                with self._log(session, agent) as log:
                    self._listen(session, agent, adapter, proc, on_step, log)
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

    def _log(self, session: dict[str, Any], agent: dict[str, Any]) -> IO[bytes]:
        """everything the tool printed in this turn; the transcript shows only a line per step"""
        folder = self.store.path.parent / "logs" / session["id"]
        folder.mkdir(parents=True, exist_ok=True)
        stamp = datetime.now(UTC).strftime("%Y%m%d-%H%M%S-%f")
        return (folder / f"{stamp}-{agent['name']}.jsonl").open("wb")

    def _listen(self, session, agent, adapter, proc, on_step, log) -> None:
        held: str | None = None
        for line in proc.stdout:
            log.write(line)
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
                    self._tools.setdefault(agent["id"], set()).add(event.data.get("tool") or "")
                    done = _STEP.findall(event.text)
                    # a call that only reports a step moves the count; it is not worth a line
                    if not done or not event.text.startswith("ran echo"):
                        self._line(session, agent, event.text)
                    for number in done:
                        on_step(int(number))
                elif event.kind == "limits":
                    self._windows(agent, event.data["windows"])
                elif event.kind in ("bad_login", "give_up"):
                    # it would only go on trying, a dead login for another minute and a half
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
