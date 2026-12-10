"""the interactive sessions the browser shows: one vm each, state from the agent's hooks

the http thread only reads memory and queues work; creating, resuming and removing a vm take
seconds, so each runs on its own thread and writes the store through its own connection
"""

from __future__ import annotations

import re
import secrets
import subprocess
import threading
from collections.abc import Callable
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from smortboard import profiles
from smortboard.engine import credentials
from smortboard.engine.session import (
    FAILED,
    IDLE,
    InteractiveSession,
    SessionSpec,
    VmHold,
    hook_state,
    install_relay,
    install_status_hooks,
)
from smortboard.engine.vm import SbxDriver, VmDriver, VmError, VmSpec
from smortboard.store.api import Store

# the template built in s9: claude, codex, tmux and python3 on sbx's shell image
TEMPLATE = "smortboard-card:s9"
STARTING, STOPPED, CLOSING = "starting", "stopped", "closing"
# states with a live tmux session behind them, which a terminal may attach to
LIVE = frozenset({IDLE, "working", "waiting"})
LABS = ("anthropic", "openai")
_NAME = re.compile(r"[^a-z0-9-]+")
# what a failed start can raise: sbx refusing, sbx missing, a profile that cannot be delivered
_START_ERRORS = (
    VmError,
    credentials.CredentialUnsupported,
    profiles.ProfileError,
    OSError,
    subprocess.TimeoutExpired,
)


class SessionError(ValueError):
    """a request the manager refuses before any vm work: unknown id, bad lab, not attachable"""


def _now() -> str:
    return datetime.now(UTC).isoformat(timespec="seconds")


def _label(repo: str) -> str:
    return _NAME.sub("-", Path(repo).name.lower()).strip("-")[:24] or "session"


class SessionManager:
    def __init__(
        self,
        db_path: str | Path,
        driver: Callable[[], VmDriver] = SbxDriver,
        template: str | None = TEMPLATE,
        deliver: Callable[[str, str], credentials.Delivery] = credentials.deliver,
        cols: int = 120,
        rows: int = 40,
    ) -> None:
        self.db_path = Path(db_path)
        self._make_driver = driver
        self._driver: VmDriver | None = None
        self.template = template
        self.deliver = deliver
        self.size = (cols, rows)
        self._lock = threading.Lock()
        self._db_lock = threading.Lock()
        self._holds: dict[str, VmHold] = {}
        self._order: dict[str, threading.Lock] = {}
        self._threads: list[threading.Thread] = []
        with Store(self.db_path) as store:
            rows_ = store.list_sessions()
        # no hold survives a restart, so a live row from the last process is a stopped vm now
        self._rows = {}
        for row in rows_:
            if row["state"] != FAILED:
                row["state"] = STOPPED
            self._rows[row["id"]] = row

    # ---- reads, for the http thread

    def list(self) -> list[dict[str, Any]]:
        with self._lock:
            return [dict(row) for row in self._rows.values()]

    def get(self, session_id: str) -> dict[str, Any]:
        with self._lock:
            row = self._rows.get(session_id)
            if row is None:
                raise SessionError(f"no session {session_id}")
            return dict(row)

    # ---- actions: each returns the row at once, the vm work runs on a thread

    def start(self, repo: str, lab: str, model: str, profile: str) -> dict[str, Any]:
        if lab not in LABS:
            raise SessionError(f"unknown lab {lab}")
        if not Path(repo).is_dir():
            raise SessionError(f"not a folder: {repo}")
        if not model or not profile:
            raise SessionError("a session needs a model and a profile")
        session_id = f"s{secrets.token_hex(3)}"
        row = {
            "id": session_id,
            "name": f"{_label(repo)}-{session_id[1:]}",
            "repo": str(Path(repo).resolve()),
            "lab": lab,
            "model": model,
            "profile": profile,
            "vm": f"sb-{session_id}",
            "state": STARTING,
            "cost_usd": None,
            "context_pct": None,
            "note": None,
            "created_at": _now(),
        }
        self._update(row)
        snapshot = dict(row)
        self._spawn(self._create, session_id)
        return snapshot

    def resume(self, session_id: str) -> dict[str, Any]:
        row = self.get(session_id)
        if row["state"] != STOPPED:
            raise SessionError(f"session {session_id} is {row['state']}, not stopped")
        self._set(session_id, state=STARTING, note=None)
        row = self.get(session_id)
        # taken before the work starts: a fast thread may change or drop the row
        self._spawn(self._resume, session_id)
        return row

    def close(self, session_id: str) -> dict[str, Any]:
        self.get(session_id)
        self._set(session_id, state=CLOSING)
        row = self.get(session_id)
        self._spawn(self._remove, session_id)
        return row

    def attach(self, session_id: str) -> Any:
        """a framed byte pipe into the session's tmux; refused unless the session is live"""
        row = self.get(session_id)
        if row["state"] not in LIVE:
            raise SessionError(f"session {session_id} is {row['state']}")
        return self._session(row).attach()

    def shutdown(self) -> None:
        """the board is closing: drop every hold, so each vm stops half a minute later"""
        with self._lock:
            holds = list(self._holds.items())
            self._holds.clear()
        for session_id, hold in holds:
            hold.close()
            self._set(session_id, state=STOPPED)

    def join(self, timeout: float = 30.0) -> None:
        """waits for queued vm work; tests use it"""
        for thread in list(self._threads):
            thread.join(timeout)

    # ---- the vm work

    def driver(self) -> VmDriver:
        if self._driver is None:
            self._driver = self._make_driver()
        return self._driver

    def _session(self, row: dict[str, Any]) -> InteractiveSession:
        spec = SessionSpec(
            id=row["id"],
            vm=row["vm"],
            lab=row["lab"],
            model=row["model"],
            workdir=row.get("workdir"),
        )
        return InteractiveSession(self.driver(), spec)

    def _create(self, session_id: str) -> None:
        row = self.get(session_id)
        driver = self.driver()
        delivery = self.deliver(row["lab"], row["profile"])
        spec = VmSpec(name=row["vm"], workspace=Path(row["repo"]), template=self.template)
        driver.create(spec, [delivery.secret])
        if delivery.setup:
            driver.exec(row["vm"], list(delivery.setup), input=delivery.setup_input, check=True)
        install_relay(driver, row["vm"])
        if row["lab"] == "anthropic":
            install_status_hooks(driver, row["vm"])
        self._hold_and_start(session_id, resume=False)

    def _resume(self, session_id: str) -> None:
        self._hold_and_start(session_id, resume=True)

    def _hold_and_start(self, session_id: str, resume: bool) -> None:
        row = self.get(session_id)
        driver = self.driver()
        workdir = driver.exec(row["vm"], ["sh", "-c", 'echo "$WORKSPACE_DIR"'], check=True)
        row["workdir"] = workdir.stdout.strip() or None
        self._set(session_id, workdir=row["workdir"])
        hold = VmHold(driver, row["vm"], lambda event: self._on_status(session_id, event))
        with self._lock:
            self._holds[session_id] = hold
        session = self._session(row)
        # a vm still running from before keeps its tmux session; only a stopped one starts over
        if not (resume and session.alive()):
            cols, rows = self.size
            session.start(cols=cols, rows=rows, resume=resume)
        if self.get(session_id)["state"] == STARTING:
            self._set(session_id, state=IDLE)

    def _remove(self, session_id: str) -> None:
        with self._lock:
            hold = self._holds.pop(session_id, None)
        if hold is not None:
            hold.close()
        row = self.get(session_id)
        driver = self.driver()
        try:
            driver.remove(row["vm"])
        except _START_ERRORS as exc:
            # a vm that never got created has nothing to remove; one still listed stays visible
            if any(vm.name == row["vm"] for vm in driver.list()):
                self._set(session_id, state=FAILED, note=f"remove failed: {exc}"[:300])
                return
        with self._lock:
            self._rows.pop(session_id, None)
        with self._db_lock, Store(self.db_path) as store:
            store.delete_session(session_id)

    def _on_status(self, session_id: str, event: dict[str, Any]) -> None:
        if event.get("event") == "status":
            self._set(
                session_id,
                cost_usd=event.get("cost_usd"),
                context_pct=event.get("context_pct"),
            )
            return
        state = hook_state(event)
        if state is not None:
            self._set(session_id, state=state, note=event.get("text"))

    def _spawn(self, work: Callable[[str], None], session_id: str) -> None:
        # one session's vm work runs in order, so a close waits for the create it follows
        with self._lock:
            order = self._order.setdefault(session_id, threading.Lock())

        def run() -> None:
            try:
                with order:
                    work(session_id)
            except _START_ERRORS as exc:
                self._set(session_id, state=FAILED, note=str(exc)[:300])
            except SessionError:
                pass  # closed while the work ran

        thread = threading.Thread(target=run, name=f"session-{session_id}", daemon=True)
        self._threads = [t for t in self._threads if t.is_alive()] + [thread]
        thread.start()

    # ---- state

    def _set(self, session_id: str, **fields: Any) -> None:
        with self._lock:
            row = self._rows.get(session_id)
            if row is None:
                return
            row.update(fields)
            snapshot = dict(row)
        self._persist(snapshot)

    def _update(self, row: dict[str, Any]) -> None:
        with self._lock:
            self._rows[row["id"]] = row
        self._persist(dict(row))

    def _persist(self, row: dict[str, Any]) -> None:
        row["updated_at"] = _now()
        with self._db_lock, Store(self.db_path) as store:
            store.save_session(row)
