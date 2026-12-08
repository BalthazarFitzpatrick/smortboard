"""session: one agent inside a vm, either interactive (tmux, reached through the relay) or headless
(stream-json, driven by the card script). both report the same states

states borrow herdr's model: working, waiting (needs you), done, failed, idle
"""

import json
import threading
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from smortboard.engine.relay import __file__ as RELAY_SOURCE
from smortboard.engine.vm import VmDriver
from smortboard.labs.base import LabAdapter, LabEvent, RunRequest

WORKING, WAITING, DONE, FAILED, IDLE = "working", "waiting", "done", "failed", "idle"

# where the relay lives inside the vm; installed once per vm by install_relay
RELAY_PATH = "/home/agent/.smortboard/relay.py"

# interactive launch per lab: the tui itself, no -p. the vm is the permission boundary, so the
# agent gets full control inside it
INTERACTIVE = {
    "anthropic": lambda model: ["claude", "--model", model, "--dangerously-skip-permissions"],
    "openai": lambda model: ["codex", "--model", model, "--yolo"],
}


@dataclass(frozen=True)
class SessionSpec:
    id: str
    vm: str
    lab: str
    model: str
    prompt: str = ""
    system_prompt: str = ""
    workdir: str | None = None


def install_relay(driver: VmDriver, vm: str) -> None:
    source = Path(RELAY_SOURCE).read_text(encoding="utf-8")
    script = f"mkdir -p {Path(RELAY_PATH).parent} && cat > {RELAY_PATH}"
    driver.exec(vm, ["sh", "-c", script], input=source, check=True)


class InteractiveSession:
    """the agent's own tui in a tmux session, which outlives any browser tab or host restart"""

    def __init__(self, driver: VmDriver, spec: SessionSpec) -> None:
        self.driver = driver
        self.spec = spec

    def _tmux(self, *args: str, check: bool = True) -> Any:
        return self.driver.exec(self.spec.vm, ["tmux", *args], check=check)

    def start(self, cols: int = 200, rows: int = 50) -> None:
        argv = INTERACTIVE[self.spec.lab](self.spec.model)
        if self.spec.prompt:
            argv.append(self.spec.prompt)
        opts = ["-c", self.spec.workdir] if self.spec.workdir else []
        size = ["-x", str(cols), "-y", str(rows)]
        self._tmux("new-session", "-d", "-s", self.spec.id, *size, *opts, *argv)

    def alive(self) -> bool:
        return self._tmux("has-session", "-t", self.spec.id, check=False).returncode == 0

    def attach(self) -> Any:
        """a framed byte pipe for one browser terminal; closing it detaches, the session stays"""
        argv = ["python3", RELAY_PATH, "--", "tmux", "attach-session", "-t", self.spec.id]
        return self.driver.open(self.spec.vm, argv)

    def send(self, text: str) -> None:
        """what mission control types into the session: literal text, then enter"""
        self._tmux("send-keys", "-t", self.spec.id, "-l", text)
        self._tmux("send-keys", "-t", self.spec.id, "Enter")

    def capture(self, lines: int = 200) -> str:
        return self._tmux("capture-pane", "-p", "-t", self.spec.id, "-S", f"-{lines}").stdout

    def stop(self) -> None:
        self._tmux("kill-session", "-t", self.spec.id, check=False)


@dataclass
class HeadlessOutcome:
    state: str
    reason: str | None
    result: dict[str, Any] | None
    exit_code: int


class HeadlessSession:
    """one -p run with stream-json out and, where the lab supports it, notes in mid-run"""

    def __init__(
        self,
        driver: VmDriver,
        spec: SessionSpec,
        adapter: LabAdapter,
        on_event: Callable[[LabEvent], None] = lambda event: None,
        role: str = "worker",
    ) -> None:
        self.driver = driver
        self.spec = spec
        self.adapter = adapter
        self.on_event = on_event
        self.role = role
        self.state = IDLE
        self._proc: Any = None
        self._lock = threading.Lock()

    def start(self) -> None:
        live = self.adapter.capabilities.live_steering
        req = RunRequest(
            prompt=self.spec.prompt,
            model=self.spec.model,
            system_prompt=self.spec.system_prompt,
            stream_input=live,
            role=self.role,
            budget_usd=None,
        )
        argv = self.adapter.build_command(req)
        self._proc = self.driver.open(self.spec.vm, argv, workdir=self.spec.workdir)
        if live:
            self._write(self.adapter.steering_line(self.spec.prompt))
        else:
            self._proc.stdin.close()
        self.state = WORKING

    def _write(self, line: str) -> None:
        with self._lock:
            self._proc.stdin.write(line.encode())
            self._proc.stdin.flush()

    def note(self, text: str) -> bool:
        """a note from you, delivered between the agent's turns; False when the lab cannot take one"""
        line = self.adapter.steering_line(text)
        if not line or self._proc is None or self._proc.stdin.closed:
            return False
        self._write(line)
        return True

    def wait(self) -> HeadlessOutcome:
        final: LabEvent | None = None
        for raw_line in self._proc.stdout:
            raw = _parse(raw_line)
            if raw is None:
                continue
            for event in self.adapter.normalize(raw):
                self.on_event(event)
                if event.kind == "result":
                    final = event
                    # the run is over once a result arrives; closing stdin lets the cli exit
                    with self._lock:
                        if not self._proc.stdin.closed:
                            self._proc.stdin.close()
        code = self._proc.wait()
        reason = self.adapter.classify(final) if final else "CRASH"
        if reason is None and code != 0:
            reason = "CRASH"
        self.state = FAILED if reason else DONE
        return HeadlessOutcome(self.state, reason, final.result if final else None, code)


def _parse(line: bytes | str) -> dict[str, Any] | None:
    text = line.decode(errors="replace") if isinstance(line, bytes) else line
    text = text.strip()
    if not text.startswith("{"):
        return None
    try:
        return json.loads(text)
    except json.JSONDecodeError:
        return None
