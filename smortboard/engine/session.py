"""session: one agent inside a vm, either interactive (tmux, reached through the relay) or headless
(stream-json, driven by the card script). both report the same states

states borrow herdr's model: working, waiting (needs you), done, failed, idle
"""

import json
import subprocess
import threading
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from smortboard.engine.relay import __file__ as RELAY_SOURCE
from smortboard.engine.status_hook import __file__ as HOOK_SOURCE
from smortboard.engine.vm import VmDriver
from smortboard.labs.base import LabAdapter, LabEvent, RunRequest

WORKING, WAITING, DONE, FAILED, IDLE = "working", "waiting", "done", "failed", "idle"

# where the relay lives inside the vm; installed once per vm by install_relay
RELAY_PATH = "/home/agent/.smortboard/relay.py"
# claude's hooks append here, the vm's hold tails it back to the host (s13)
HOOK_PATH = "/home/agent/.smortboard/status_hook.py"
STATUS_PATH = "/home/agent/.smortboard/status.jsonl"
CLAUDE_SETTINGS = "/home/agent/.claude/settings.json"
# claude asks "do you trust this folder?" for any path its config does not list, and its default
# answer exits; argv[1] is the workdir, empty for the vm's workspace (s11)
TRUST_SCRIPT = (
    "import json,os,sys;p=os.path.expanduser('~/.claude.json');"
    "d=json.load(open(p)) if os.path.exists(p) else {};"
    "w=sys.argv[1] or os.environ.get('WORKSPACE_DIR') or os.getcwd();"
    "d.setdefault('projects',{}).setdefault(w,{})['hasTrustDialogAccepted']=True;"
    "json.dump(d,open(p,'w'))"
)

# interactive launch per lab: the tui itself, no -p. the vm is the permission boundary, so the
# agent gets full control inside it
INTERACTIVE = {
    "anthropic": lambda model: ["claude", "--model", model, "--dangerously-skip-permissions"],
    "openai": lambda model: ["codex", "--model", model, "--yolo"],
}
# picks up the last conversation in the workdir after the vm was stopped (s11); codex unverified
RESUME = {"anthropic": ["--continue"]}

# what each hook event says about an interactive session (s13)
HOOK_STATES = {
    "SessionStart": IDLE,
    "UserPromptSubmit": WORKING,
    "Stop": WAITING,
    "StopFailure": FAILED,
    "Notification": WAITING,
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


def _install(driver: VmDriver, vm: str, path: str, content: str) -> None:
    script = f"mkdir -p {Path(path).parent} && cat > {path}"
    driver.exec(vm, ["sh", "-c", script], input=content, check=True)


def install_relay(driver: VmDriver, vm: str) -> None:
    _install(driver, vm, RELAY_PATH, Path(RELAY_SOURCE).read_text(encoding="utf-8"))


def claude_settings() -> dict[str, Any]:
    """user-scope settings for interactive claude; headless runs load project settings only"""
    hook = {"type": "command", "command": f"python3 {HOOK_PATH}", "timeout": 5, "async": True}
    return {
        "hooks": {event: [{"hooks": [hook]}] for event in HOOK_STATES},
        "statusLine": {"type": "command", "command": f"python3 {HOOK_PATH} status"},
        "permissions": {"defaultMode": "bypassPermissions"},
        "bypassPermissionsModeAccepted": True,
        "skipDangerousModePermissionPrompt": True,
    }


def install_status_hooks(driver: VmDriver, vm: str) -> None:
    """replaces the template's settings, whose hooks feed docker's desktop app instead"""
    _install(driver, vm, HOOK_PATH, Path(HOOK_SOURCE).read_text(encoding="utf-8"))
    _install(driver, vm, CLAUDE_SETTINGS, json.dumps(claude_settings(), indent=1))


def hook_state(event: dict[str, Any]) -> str | None:
    """the session state a status line implies; None for a meta line (model, cost)"""
    return HOOK_STATES.get(event.get("event") or "")


class VmHold:
    """keeps a vm up and carries its status lines to the host

    sbx stops a vm 30s after its last exec ends (s11), so a vm with an interactive session needs
    one exec held open. this one tails the status file; when smortboard dies its pipe closes,
    cat ends, and the vm stops half a minute later
    """

    def __init__(
        self, driver: VmDriver, vm: str, on_status: Callable[[dict[str, Any]], None]
    ) -> None:
        self.vm = vm
        self.on_status = on_status
        script = (
            f"mkdir -p {Path(STATUS_PATH).parent} && touch {STATUS_PATH} && "
            f"tail -n0 -s 0.2 -F {STATUS_PATH} & cat > /dev/null; kill $!"
        )
        self._proc = driver.open(vm, ["sh", "-c", script])
        self._reader = threading.Thread(target=self._read, daemon=True)
        self._reader.start()

    def _read(self) -> None:
        for raw_line in self._proc.stdout:
            event = _parse(raw_line)
            if event is not None:
                self.on_status(event)

    def close(self) -> None:
        if not self._proc.stdin.closed:
            self._proc.stdin.close()
        try:
            self._proc.wait(timeout=10)
        except subprocess.TimeoutExpired:
            self._proc.kill()


class InteractiveSession:
    """the agent's own tui in a tmux session, which outlives any browser tab or host restart"""

    def __init__(self, driver: VmDriver, spec: SessionSpec) -> None:
        self.driver = driver
        self.spec = spec

    def _tmux(self, *args: str, check: bool = True) -> Any:
        return self.driver.exec(self.spec.vm, ["tmux", *args], check=check)

    def start(self, cols: int = 200, rows: int = 50, resume: bool = False) -> None:
        """resume picks the last conversation back up, for a vm that was stopped meanwhile"""
        argv = INTERACTIVE[self.spec.lab](self.spec.model)
        if resume:
            argv += RESUME.get(self.spec.lab, [])
        if self.spec.prompt and not resume:
            argv.append(self.spec.prompt)
        if self.spec.lab == "anthropic":
            trust = ["python3", "-c", TRUST_SCRIPT, self.spec.workdir or ""]
            self.driver.exec(self.spec.vm, trust, check=True)
        opts = ["-c", self.spec.workdir] if self.spec.workdir else []
        size = ["-x", str(cols), "-y", str(rows)]
        # the hooks read this to say which session a status line is about
        env = ["-e", f"SMORTBOARD_SESSION={self.spec.id}"]
        self._tmux("new-session", "-d", "-s", self.spec.id, *size, *env, *opts, *argv)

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
    # the api refused the credential: renew the login, do not retry the work
    auth_failed: bool = False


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
        auth_failed = False
        for raw_line in self._proc.stdout:
            raw = _parse(raw_line)
            if raw is None:
                continue
            for event in self.adapter.normalize(raw):
                self.on_event(event)
                if event.kind == "auth_refused" and not auth_failed:
                    # claude retries a 401 ten times over about a minute and a half (s10); a dead
                    # credential will not come back within that, so end the run now
                    auth_failed = True
                    self._proc.terminate()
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
        auth_failed = auth_failed or bool(final and (final.result or {}).get("auth_failed"))
        self.state = FAILED if reason else DONE
        result = final.result if final else None
        return HeadlessOutcome(self.state, reason, result, code, auth_failed)


def _parse(line: bytes | str) -> dict[str, Any] | None:
    text = line.decode(errors="replace") if isinstance(line, bytes) else line
    text = text.strip()
    if not text.startswith("{"):
        return None
    try:
        return json.loads(text)
    except json.JSONDecodeError:
        return None
