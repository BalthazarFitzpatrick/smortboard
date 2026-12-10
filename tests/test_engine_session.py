"""session: headless runs through a local stand-in driver; interactive argv against a recorder"""

import io
import json
import subprocess
import sys
import threading
from pathlib import Path

# workaround: labs.claude_code and exec import each other; loading exec first breaks the cycle.
# the cycle goes when the board-mode port deletes exec (v2-u6-card-script)
import smortboard.exec  # noqa: F401
from smortboard.engine import status_hook
from smortboard.engine.session import (
    DONE,
    FAILED,
    HOOK_PATH,
    RELAY_PATH,
    WAITING,
    WORKING,
    HeadlessSession,
    InteractiveSession,
    SessionSpec,
    VmHold,
    claude_settings,
    hook_state,
)
from smortboard.labs.claude_code import ClaudeCodeAdapter

FAKE = Path(__file__).parent / "fixtures" / "engine" / "fake_claude.py"


class LocalDriver:
    """runs the vm's argv on the host, swapping the agent cli for a fake"""

    def __init__(self, extra: list[str] | None = None) -> None:
        self.extra = extra or []
        self.opened: list[list[str]] = []

    def open(self, name, argv, **opts):
        self.opened.append(list(argv))
        argv = [sys.executable, str(FAKE), *self.extra] if argv[0] == "claude" else list(argv)
        return subprocess.Popen(argv, stdin=subprocess.PIPE, stdout=subprocess.PIPE)


class Recorder:
    def __init__(self, code: int = 0, stdout: str = "") -> None:
        self.calls: list[list[str]] = []
        self.code, self.stdout = code, stdout

    def exec(self, name, argv, **opts):
        self.calls.append(list(argv))
        return subprocess.CompletedProcess(argv, self.code, self.stdout, "")

    def open(self, name, argv, **opts):
        self.calls.append(list(argv))
        return "pipe"


def spec(**kw) -> SessionSpec:
    return SessionSpec(id="s1", vm="t1", lab="anthropic", model="claude-sonnet-5-5", **kw)


def test_headless_run_delivers_a_live_note_and_ends_done():
    events = []
    session = HeadlessSession(LocalDriver(), spec(prompt="print ok"), ClaudeCodeAdapter(),
                              on_event=events.append)  # fmt: skip
    session.start()
    assert session.note("finish")
    outcome = session.wait()
    texts = [e.text for e in events if e.kind == "assistant_text"]
    assert texts == ["heard: print ok", "heard: finish"]
    assert (outcome.state, outcome.reason, outcome.exit_code) == (DONE, None, 0)
    assert outcome.result["cost_usd"] == 0.01
    assert outcome.result["session_id"] == "s-1"


def test_headless_error_result_fails_with_a_reason():
    session = HeadlessSession(LocalDriver(["--fail"]), spec(prompt="finish"), ClaudeCodeAdapter())
    session.start()
    outcome = session.wait()
    assert (outcome.state, outcome.reason) == (FAILED, "CRASH")


def test_interactive_runs_the_tui_in_tmux_and_attaches_through_the_relay():
    driver = Recorder()
    session = InteractiveSession(driver, spec(prompt="hello", workdir="/work"))
    session.start()
    # claude's trust prompt defaults to exit, so the workdir is trusted before launch
    assert driver.calls[0][:2] == ["python3", "-c"] and driver.calls[0][-1] == "/work"
    tmux = driver.calls[1]
    assert tmux[:6] == ["tmux", "new-session", "-d", "-s", "s1", "-x"]
    assert tmux[-4:] == [
        "--model", "claude-sonnet-5-5", "--dangerously-skip-permissions", "hello",
    ]  # fmt: skip
    assert tmux[9:13] == ["-e", "SMORTBOARD_SESSION=s1", "-c", "/work"]
    session.attach()
    assert driver.calls[-1] == ["python3", RELAY_PATH, "--", "tmux", "attach-session", "-t", "s1"]
    session.send("run the tests")
    assert driver.calls[-2] == ["tmux", "send-keys", "-t", "s1", "-l", "run the tests"]
    assert driver.calls[-1] == ["tmux", "send-keys", "-t", "s1", "Enter"]


def test_alive_reads_tmux_has_session():
    assert InteractiveSession(Recorder(code=0), spec()).alive()
    assert not InteractiveSession(Recorder(code=1), spec()).alive()


def test_resume_continues_the_last_conversation_without_the_first_prompt():
    driver = Recorder()
    InteractiveSession(driver, spec(prompt="hello")).start(resume=True)
    assert driver.calls[-1][-2:] == ["--dangerously-skip-permissions", "--continue"]


def test_a_401_retry_ends_the_headless_run_as_a_dead_credential():
    session = HeadlessSession(LocalDriver(["--auth401"]), spec(prompt="go"), ClaudeCodeAdapter())
    session.start()
    outcome = session.wait()
    assert outcome.state == FAILED and outcome.auth_failed


def test_claude_normalizes_only_a_401_retry_as_auth_refused():
    adapter = ClaudeCodeAdapter()
    kinds = lambda raw: [e.kind for e in adapter.normalize(raw)]  # noqa: E731
    assert kinds({"type": "system", "subtype": "api_retry", "error_status": 401}) == [
        "auth_refused"
    ]
    assert kinds({"type": "system", "subtype": "api_retry", "error_status": 529}) == []


def test_hooks_map_to_states_and_point_at_the_installed_script():
    assert hook_state({"event": "UserPromptSubmit"}) == WORKING
    assert hook_state({"event": "Stop"}) == WAITING
    assert hook_state({"event": "status", "cost_usd": 0.1}) is None
    settings = claude_settings()
    assert settings["hooks"]["Stop"][0]["hooks"][0]["command"] == f"python3 {HOOK_PATH}"
    assert settings["statusLine"]["command"].endswith("status")


def test_status_hook_appends_events_and_only_changed_status(tmp_path, monkeypatch):
    out = tmp_path / "status.jsonl"
    monkeypatch.setattr(status_hook, "STATUS", str(out))
    monkeypatch.setenv("SMORTBOARD_SESSION", "s9")

    def run(payload, *argv):
        monkeypatch.setattr("sys.stdin", io.StringIO(json.dumps(payload)))
        assert status_hook.main(list(argv)) == 0

    run({"hook_event_name": "Stop", "last_assistant_message": "pong"})
    tick = {"model": {"id": "m"}, "cost": {"total_cost_usd": 0.1}}
    run(tick, "status")
    run(tick, "status")
    lines = [json.loads(line) for line in out.read_text().splitlines()]
    assert [line["event"] for line in lines] == ["Stop", "status"]
    assert lines[0]["session"] == "s9" and lines[0]["text"] == "pong"


class HoldDriver:
    """stands in for the vm hold: prints two status lines, then waits for its stdin to close"""

    def open(self, name, argv, **opts):
        script = (
            "import sys,json;print(json.dumps({'event':'Stop'}),flush=True);"
            "print('not json',flush=True);print(json.dumps({'event':'status'}),flush=True);"
            "sys.stdin.read()"
        )
        return subprocess.Popen(
            [sys.executable, "-c", script], stdin=subprocess.PIPE, stdout=subprocess.PIPE
        )


def test_vm_hold_streams_status_lines_until_closed():
    seen, done = [], threading.Event()

    def on_status(event):
        seen.append(event["event"])
        if len(seen) == 2:
            done.set()

    hold = VmHold(HoldDriver(), "t1", on_status)
    assert done.wait(10)
    hold.close()
    assert seen == ["Stop", "status"]
