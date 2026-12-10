"""session manager: start, status, restart, resume, close - against a vm driver with no vm"""

import time

import pytest

import smortboard.exec  # noqa: F401  # labs<->exec import cycle, see test_engine_session
from smortboard.engine.manager import STOPPED, SessionError, SessionManager
from smortboard.engine.session import FAILED, IDLE, RELAY_PATH
from smortboard.store.api import Store

from .fixtures.engine.fake_vm import FakeVmDriver, fake_deliver


@pytest.fixture
def db(tmp_path):
    path = tmp_path / "board.db"
    Store(path).close()
    return path


def make(db, driver):
    return SessionManager(db, driver=lambda: driver, deliver=fake_deliver)


def wait_for(manager, session_id, predicate, timeout=10.0):
    end = time.monotonic() + timeout
    while time.monotonic() < end:
        row = {r["id"]: r for r in manager.list()}.get(session_id)
        if predicate(row):
            return row
        time.sleep(0.02)
    raise AssertionError(f"timed out; last row {row}")


def test_a_started_session_gets_a_vm_relay_hooks_hold_and_tmux(db, tmp_path):
    driver = FakeVmDriver()
    manager = make(db, driver)
    row = manager.start(str(tmp_path), "anthropic", "claude-haiku-5-5", "me")
    assert row["state"] == "starting" and row["vm"] == f"sb-{row['id']}"
    manager.join()
    assert manager.get(row["id"])["state"] == IDLE
    verbs = [call[0] if call[0] != "exec" else call[2][0] for call in driver.calls]
    assert verbs[0] == "create" and driver.calls[0][2] == 1, "one secret, registered at create"
    opened = [call[2] for call in driver.calls if call[0] == "open"]
    assert opened[0][0] == "sh", "the hold is open before the agent starts"
    new = next(c[2] for c in driver.calls if c[0] == "exec" and c[2][:2] == ["tmux", "new-session"])
    assert new[new.index("-s") + 1] == row["id"] and new[new.index("-c") + 1] == "/work"
    with Store(db) as store:
        assert [r["state"] for r in store.list_sessions()] == [IDLE]
    manager.shutdown()


def test_hook_lines_set_state_and_status_lines_set_cost(db, tmp_path):
    lines = [{"event": "UserPromptSubmit"}, {"event": "status", "cost_usd": 0.12, "context_pct": 7}]
    manager = make(db, FakeVmDriver(hold_lines=lines))
    row = manager.start(str(tmp_path), "anthropic", "claude-haiku-5-5", "me")
    done = wait_for(manager, row["id"], lambda r: r["cost_usd"] == 0.12)
    assert done["state"] == "working" and done["context_pct"] == 7
    manager.shutdown()


def test_a_failed_create_is_shown_and_close_clears_it(db, tmp_path):
    driver = FakeVmDriver(fail_create="no space left")
    manager = make(db, driver)
    row = manager.start(str(tmp_path), "openai", "gpt-6-luna", "me")
    manager.join()
    failed = manager.get(row["id"])
    assert failed["state"] == FAILED and "no space left" in failed["note"]
    manager.close(row["id"])
    manager.join()
    assert manager.list() == []
    with Store(db) as store:
        assert store.list_sessions() == []


def test_a_restarted_board_lists_sessions_as_stopped_and_resume_continues(db, tmp_path):
    driver = FakeVmDriver()
    first = make(db, driver)
    row = first.start(str(tmp_path), "anthropic", "claude-haiku-5-5", "me")
    first.join()
    first.shutdown()
    driver.vms[row["vm"]].clear()  # the vm stopped meanwhile, and tmux with it

    second = make(db, driver)
    assert second.get(row["id"])["state"] == STOPPED
    with pytest.raises(SessionError, match="stopped"):
        second.attach(row["id"])
    second.resume(row["id"])
    second.join()
    assert second.get(row["id"])["state"] == IDLE
    news = [c[2] for c in driver.calls if c[0] == "exec" and c[2][:2] == ["tmux", "new-session"]]
    assert "--continue" not in news[0] and "--continue" in news[1]
    second.shutdown()


def test_resume_of_a_vm_still_running_keeps_its_tmux_session(db, tmp_path):
    driver = FakeVmDriver()
    first = make(db, driver)
    row = first.start(str(tmp_path), "anthropic", "claude-haiku-5-5", "me")
    first.join()
    first.shutdown()
    second = make(db, driver)
    second.resume(row["id"])
    second.join()
    news = [c for c in driver.calls if c[0] == "exec" and c[2][:2] == ["tmux", "new-session"]]
    assert len(news) == 1, "the live tmux session was reused, not started twice"
    second.shutdown()


def test_attach_opens_the_relay_on_the_sessions_tmux(db, tmp_path):
    driver = FakeVmDriver()
    manager = make(db, driver)
    row = manager.start(str(tmp_path), "anthropic", "claude-haiku-5-5", "me")
    manager.join()
    proc = manager.attach(row["id"])
    argv = driver.calls[-1][2]
    assert RELAY_PATH in argv and argv[-3:] == ["attach-session", "-t", row["id"]]
    proc.stdin.close()
    proc.wait(5)
    manager.shutdown()


def test_close_drops_the_hold_removes_the_vm_and_forgets_the_row(db, tmp_path):
    driver = FakeVmDriver()
    manager = make(db, driver)
    row = manager.start(str(tmp_path), "anthropic", "claude-haiku-5-5", "me")
    manager.join()
    hold = driver.procs[0]
    manager.close(row["id"])
    manager.join()
    assert hold.poll() is not None, "the hold ended, so the vm could stop"
    assert ("remove", row["vm"]) in driver.calls and row["vm"] not in driver.vms
    assert manager.list() == []


@pytest.mark.parametrize(
    "repo, lab, model, profile, message",
    [
        (None, "zai", "m", "p", "unknown lab"),
        ("/no/such/folder", "anthropic", "m", "p", "not a folder"),
        (None, "anthropic", "", "p", "model and a profile"),
    ],
)
def test_a_bad_start_is_refused_before_any_vm_work(
    db, tmp_path, repo, lab, model, profile, message
):
    driver = FakeVmDriver()
    manager = make(db, driver)
    with pytest.raises(SessionError, match=message):
        manager.start(repo or str(tmp_path), lab, model, profile)
    assert driver.calls == [] and manager.list() == []
