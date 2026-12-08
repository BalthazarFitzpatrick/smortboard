"""session: headless runs through a local stand-in driver; interactive argv against a recorder"""

import subprocess
import sys
from pathlib import Path

# workaround: labs.claude_code and exec import each other; loading exec first breaks the cycle.
# the cycle goes when the board-mode port deletes exec (v2-u6-card-script)
import smortboard.exec  # noqa: F401
from smortboard.engine.session import (
    DONE,
    FAILED,
    RELAY_PATH,
    HeadlessSession,
    InteractiveSession,
    SessionSpec,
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
    assert driver.calls[0][:6] == ["tmux", "new-session", "-d", "-s", "s1", "-x"]
    assert driver.calls[0][-4:] == [
        "--model", "claude-sonnet-5-5", "--dangerously-skip-permissions", "hello",
    ]  # fmt: skip
    assert driver.calls[0][9:11] == ["-c", "/work"]
    session.attach()
    assert driver.calls[-1] == ["python3", RELAY_PATH, "--", "tmux", "attach-session", "-t", "s1"]
    session.send("run the tests")
    assert driver.calls[-2] == ["tmux", "send-keys", "-t", "s1", "-l", "run the tests"]
    assert driver.calls[-1] == ["tmux", "send-keys", "-t", "s1", "Enter"]


def test_alive_reads_tmux_has_session():
    assert InteractiveSession(Recorder(code=0), spec()).alive()
    assert not InteractiveSession(Recorder(code=1), spec()).alive()
