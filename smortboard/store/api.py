"""every read and write of the board's own state, on one connection behind one lock

rows come back as plain dicts with their json columns read. on_change tells whoever listens which
session (or None for the board itself) just changed
"""

import json
import secrets
import sqlite3
import threading
from collections.abc import Callable
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from smortboard.store.schema import APPLICATION_ID, MIGRATIONS

SETTINGS = {
    # what a session does when an account runs into its limit
    "limit": ("ask me", ("wait", "ask me", "switch")),
    "many": ("4", ("2", "4", "8")),
    # the team a new card gets; None: any name, whoever sets it checks that there is one
    "team": ("pair", None),
    # what the page switched off in the kit, as a json list of keys
    "kit_off": ("[]", None),
    # the whole board stands still, also after a restart
    "stopped": ("no", ("no", "yes")),
}
_JSON = {"steps", "data", "totals", "test", "summary", "waits_for", "cards"}
_WRITABLE = {
    "projects": {"name", "base", "test_command", "merge", "position"},
    "cards": {"title", "body", "status", "reason", "branch", "sha", "pr_url", "position",
              "waits_for", "starts"},
    "sessions": {
        "name", "branch", "workdir", "state", "planning", "reviewing", "phase", "steps", "data", "mode",
        "ended",
    },
    "agents": {
        "lab", "profile", "model", "effort", "builds", "plans", "reviews", "stopped", "gone", "busy", "thread", "summary", "totals",
        "seen", "tokens", "cost_usd", "context_pct",
    },
}  # fmt: skip


class NotFound(KeyError):
    def __str__(self) -> str:
        return str(self.args[0])


class WrongDatabase(RuntimeError):
    pass


def now() -> str:
    return datetime.now(UTC).isoformat(timespec="seconds")


# the columns beside agents.name that hold an agent's name, all in tables with a session_id
_NAMED = (
    ("messages", "author"), ("messages", "target"), ("objections", "author"),
    ("objections", "closed_by"), ("plans", "author"),
)  # fmt: skip


def _renamed(data: dict[str, Any], old: str, new: str) -> dict[str, Any]:
    """what a session remembers by an agent's name, under the new one. `renamed` says who had which
    name before, since the agents' own threads still use it"""

    def keys(by_name: dict[str, Any]) -> dict[str, Any]:
        return {new if key == old else key: value for key, value in by_name.items()}

    data = dict(data)
    for part in ("waiting", "asking"):
        if part in data:
            data[part] = [new if one == old else one for one in data[part]]
    for part in ("plan_seen", "reviews"):
        if data.get(part):
            data[part] = keys(data[part])
    for part in ("talk", "review"):
        if (data.get(part) or {}).get("done"):
            data[part] = {**data[part], "done": keys(data[part]["done"])}
    before = {was: new if now == old else now for was, now in data.get("renamed", {}).items()}
    data["renamed"] = {was: now for was, now in {**before, old: new}.items() if was != now}
    return data


def new_id() -> str:
    return secrets.token_hex(4)


def _row(row: sqlite3.Row) -> dict[str, Any]:
    return {key: json.loads(row[key]) if key in _JSON else row[key] for key in tuple(row.keys())}


class Store:
    def __init__(self, path: str | Path) -> None:
        self.path = Path(path)
        self.on_change: Callable[[str | None], None] = lambda session_id: None
        self._lock = threading.RLock()
        self._db = sqlite3.connect(self.path, check_same_thread=False, isolation_level=None)
        self._db.row_factory = sqlite3.Row
        self._prepare()

    def _prepare(self) -> None:
        ours = self._db.execute("PRAGMA application_id").fetchone()[0] == APPLICATION_ID
        version = self._db.execute("PRAGMA user_version").fetchone()[0]
        filled = self._db.execute("SELECT count(*) FROM sqlite_master").fetchone()[0]
        if filled and not ours:
            self._db.close()
            raise WrongDatabase(
                f"{self.path} is not a database of this version. "
                "`smortboard import-v1` copies projects and open cards out of an old one"
            )
        if version > len(MIGRATIONS):
            self._db.close()
            raise WrongDatabase(f"{self.path} was written by a newer smortboard")
        self._db.execute("PRAGMA journal_mode = WAL")
        self._db.execute("PRAGMA foreign_keys = ON")
        for number, script in enumerate(MIGRATIONS[version:], start=version + 1):
            marks = f"PRAGMA user_version = {number}; PRAGMA application_id = {APPLICATION_ID};"
            self._db.executescript(f"BEGIN; {script} {marks} COMMIT;")

    def close(self) -> None:
        with self._lock:
            self._db.close()

    def __enter__(self) -> "Store":
        return self

    def __exit__(self, *_: object) -> None:
        self.close()

    def _all(self, sql: str, *args: Any) -> list[dict[str, Any]]:
        with self._lock:
            return [_row(row) for row in self._db.execute(sql, args).fetchall()]

    def _get(self, table: str, row_id: Any) -> dict[str, Any]:
        rows = self._all(f"SELECT * FROM {table} WHERE id = ?", row_id)
        if not rows:
            raise NotFound(f"no {table[:-1]} {row_id}")
        return rows[0]

    def _insert(self, table: str, values: dict[str, Any]) -> Any:
        packed = [json.dumps(v) if k in _JSON else v for k, v in values.items()]
        marks = ", ".join("?" * len(values))
        with self._lock:
            sql = f"INSERT INTO {table} ({', '.join(values)}) VALUES ({marks})"
            return self._db.execute(sql, packed).lastrowid

    def _update(self, table: str, row_id: str, values: dict[str, Any]) -> dict[str, Any]:
        unknown = set(values) - _WRITABLE[table]
        if unknown:
            raise ValueError(f"cannot set {', '.join(sorted(unknown))} on {table}")
        self._get(table, row_id)
        if values:
            packed = [json.dumps(v) if k in _JSON else v for k, v in values.items()]
            sets = ", ".join(f"{key} = ?" for key in values)
            with self._lock:
                self._db.execute(f"UPDATE {table} SET {sets} WHERE id = ?", (*packed, row_id))
        return self._get(table, row_id)

    def _next(self, table: str, column: str, where: str, value: Any) -> int:
        sql = f"SELECT coalesce(max({column}), 0) + 1 AS n FROM {table} WHERE {where} = ?"
        return self._all(sql, value)[0]["n"]

    # ---- projects

    def projects(self) -> list[dict[str, Any]]:
        return self._all("SELECT * FROM projects ORDER BY position, created_at")

    def project(self, project_id: str) -> dict[str, Any]:
        return self._get("projects", project_id)

    def add_project(
        self, name: str, path: str, base: str, test_command: str | None = None
    ) -> dict[str, Any]:
        if self._all("SELECT id FROM projects WHERE path = ?", path):
            raise ValueError(f"{path} is already a project")
        project_id = new_id()
        self._insert("projects", {
            "id": project_id, "name": name, "path": path, "base": base,
            "test_command": test_command or None, "position": len(self.projects()),
            "created_at": now(),
        })  # fmt: skip
        self.on_change(None)
        return self.project(project_id)

    def set_project(self, project_id: str, **values: Any) -> dict[str, Any]:
        row = self._update("projects", project_id, values)
        self.on_change(None)
        return row

    def remove_session(self, session_id: str) -> None:
        self.session(session_id)
        with self._lock:
            self._db.execute("DELETE FROM sessions WHERE id = ?", (session_id,))
        self.on_change(None)

    def remove_project(self, project_id: str) -> None:
        self.project(project_id)
        with self._lock:
            self._db.execute("DELETE FROM projects WHERE id = ?", (project_id,))
        self.on_change(None)

    # ---- cards

    def cards(self, project_id: str) -> list[dict[str, Any]]:
        return self._all(
            "SELECT * FROM cards WHERE project_id = ? ORDER BY position, created_at", project_id
        )

    def card(self, card_id: str) -> dict[str, Any]:
        return self._get("cards", card_id)

    def add_card(
        self,
        project_id: str,
        title: str,
        body: str = "",
        plan_key: str | None = None,
        planned_in: str | None = None,
    ) -> dict[str, Any]:
        self.project(project_id)
        card_id, at = new_id(), now()
        self._insert("cards", {
            "id": card_id, "project_id": project_id, "title": title, "body": body,
            "plan_key": plan_key, "planned_in": planned_in,
            "position": self._next("cards", "position", "project_id", project_id),
            "created_at": at, "updated_at": at,
        })  # fmt: skip
        self.on_change(None)
        return self.card(card_id)

    def set_card(self, card_id: str, **values: Any) -> dict[str, Any]:
        row = self._update("cards", card_id, values)
        with self._lock:
            self._db.execute("UPDATE cards SET updated_at = ? WHERE id = ?", (now(), card_id))
        self.on_change(None)
        return row

    def remove_card(self, card_id: str) -> None:
        project_id = self.card(card_id)["project_id"]
        with self._lock:
            self._db.execute("DELETE FROM cards WHERE id = ?", (card_id,))
        for other in self.cards(project_id):
            if card_id in other["waits_for"]:
                left = [one for one in other["waits_for"] if one != card_id]
                self._update("cards", other["id"], {"waits_for": left})
        self.on_change(None)

    # ---- the plan of a session, one row per version

    def plan(self, session_id: str, number: int | None = None) -> dict[str, Any] | None:
        """one version, or the newest that was not rejected"""
        one = "AND state != 'rejected'" if number is None else "AND number = ?"
        sql = f"SELECT * FROM plans WHERE session_id = ? {one} ORDER BY number DESC LIMIT 1"
        rows = self._all(sql, session_id, *([] if number is None else [number]))
        return rows[0] if rows else None

    def plans(self, session_id: str) -> list[dict[str, Any]]:
        """all versions, newest first, without what stands in them; the page asks this often"""
        return self._all(
            "SELECT number, author, at, what, state FROM plans WHERE session_id = ? "
            "ORDER BY number DESC",
            session_id,
        )

    def add_plan(self, session_id: str, **values: Any) -> dict[str, Any]:
        with self._lock:
            number = self._next("plans", "number", "session_id", session_id)
            self._insert(
                "plans", {"session_id": session_id, "number": number, "at": now(), **values}
            )
        self.on_change(session_id)
        return self.plan(session_id, number)

    def accept_plan(self, session_id: str, number: int) -> None:
        with self._lock:
            self._db.execute(
                "UPDATE plans SET state = 'accepted' WHERE session_id = ? AND number = ?",
                (session_id, number),
            )
        self.on_change(session_id)

    def reject_plan(self, session_id: str) -> int:
        """every version since the last accepted one; that one counts again. returns how many"""
        with self._lock:
            done = self._db.execute(
                "UPDATE plans SET state = 'rejected' WHERE session_id = ?1 AND state = 'draft' AND "
                "number > (SELECT coalesce(max(number), 0) FROM plans "
                "WHERE session_id = ?1 AND state = 'accepted')",
                (session_id,),
            )
        self.on_change(session_id)
        return done.rowcount

    # ---- sessions and their agents

    def sessions(self, project_id: str | None = None) -> list[dict[str, Any]]:
        if project_id is None:
            return self._all("SELECT * FROM sessions ORDER BY created_at, rowid")
        return self._all(
            "SELECT * FROM sessions WHERE project_id = ? ORDER BY created_at, rowid", project_id
        )

    def session(self, session_id: str) -> dict[str, Any]:
        return self._get("sessions", session_id)

    def session_of(self, card_id: str) -> dict[str, Any] | None:
        return next(iter(self._all("SELECT * FROM sessions WHERE card_id = ?", card_id)), None)

    def add_session(
        self,
        project_id: str,
        name: str,
        branch: str,
        card_id: str | None = None,
    ) -> dict[str, Any]:
        session_id = new_id()
        self._insert("sessions", {
            "id": session_id, "project_id": project_id, "card_id": card_id, "name": name,
            "vm": f"sb-{session_id}", "branch": branch, "created_at": now(),
        })  # fmt: skip
        self.on_change(session_id)
        return self.session(session_id)

    def set_session(self, session_id: str, **values: Any) -> dict[str, Any]:
        row = self._update("sessions", session_id, values)
        self.on_change(session_id)
        return row

    def agents(self, session_id: str, everyone: bool = False) -> list[dict[str, Any]]:
        gone = "" if everyone else "AND gone = 0"
        return self._all(
            f"SELECT * FROM agents WHERE session_id = ? {gone} ORDER BY position", session_id
        )

    def agent(self, agent_id: str) -> dict[str, Any]:
        return self._get("agents", agent_id)

    def add_agent(self, session_id: str, called: str, **values: Any) -> dict[str, Any]:
        """a second partner is partner-2; a name is never reused, the transcript keeps the old one"""
        taken = self.names_taken(session_id)
        name, number = called, 2
        while name in taken:
            name, number = f"{called}-{number}", number + 1
        agent_id = new_id()
        self._insert("agents", {
            "id": agent_id, "session_id": session_id, "name": name,
            "position": self._next("agents", "position", "session_id", session_id), **values,
        })  # fmt: skip
        self.on_change(session_id)
        return self.agent(agent_id)

    def names_taken(self, session_id: str) -> set[str]:
        """also of those who left, and what somebody here was called before"""
        before = self.session(session_id)["data"].get("renamed", {})
        return {agent["name"] for agent in self.agents(session_id, everyone=True)} | set(before)

    def rename_agent(self, agent_id: str, name: str) -> None:
        """everywhere at once, as the record, the objections and the plans know an agent by its name.
        nobody may be at work in the session"""
        with self._lock:
            row = self.agent(agent_id)
            old, session_id = row["name"], row["session_id"]
            data = _renamed(self.session(session_id)["data"], old, name)
            self._db.execute("BEGIN")
            try:
                self._db.execute("UPDATE agents SET name = ? WHERE id = ?", (name, agent_id))
                for table, column in _NAMED:
                    self._db.execute(
                        f"UPDATE {table} SET {column} = ? WHERE session_id = ? AND {column} = ?",
                        (name, session_id, old),
                    )
                self._db.execute(
                    "UPDATE sessions SET data = ? WHERE id = ?", (json.dumps(data), session_id)
                )
                self._db.execute("COMMIT")
            except sqlite3.Error:
                self._db.execute("ROLLBACK")
                raise
        self.on_change(session_id)

    def set_agent(self, agent_id: str, **values: Any) -> dict[str, Any]:
        row = self._update("agents", agent_id, values)
        self.on_change(row["session_id"])
        return row

    def drop_agent(self, agent_id: str) -> None:
        """for one that never said anything; everyone else only goes, so the transcript reads on"""
        row = self.agent(agent_id)
        with self._lock:
            self._db.execute("DELETE FROM agents WHERE id = ?", (agent_id,))
        self.on_change(row["session_id"])

    def spend(self, agent_id: str, tokens: int, cost_usd: float) -> None:
        """added in sql, since a hire and a turn can write the same row at once"""
        with self._lock:
            self._db.execute(
                "UPDATE agents SET tokens = tokens + ?, cost_usd = cost_usd + ? WHERE id = ?",
                (tokens, cost_usd, agent_id),
            )

    # ---- the record

    def messages(self, session_id: str, after: int = 0) -> list[dict[str, Any]]:
        return self._all(
            "SELECT * FROM messages WHERE session_id = ? AND id > ? ORDER BY id", session_id, after
        )

    def talk(self, session_id: str) -> tuple[int, dict[str, Any] | None]:
        """how many messages people and agents wrote, and the last one; the page asks this often"""
        said = "FROM messages WHERE session_id = ? AND kind NOT IN ('tool', 'sys', 'handover')"
        count = self._all(f"SELECT count(*) AS n {said}", session_id)[0]["n"]
        last = self._all(f"SELECT * {said} ORDER BY id DESC LIMIT 1", session_id)
        return count, last[0] if last else None

    def add_message(
        self,
        session_id: str,
        kind: str,
        author: str,
        text: str,
        target: str = "everyone",
        data: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        message_id = self._insert("messages", {
            "session_id": session_id, "at": now(), "kind": kind, "author": author,
            "target": target, "text": text, "data": data or {},
        })  # fmt: skip
        self.on_change(session_id)
        return self._get("messages", message_id)

    # ---- objections

    def objections(self, session_id: str) -> list[dict[str, Any]]:
        return self._all(
            "SELECT * FROM objections WHERE session_id = ? ORDER BY number", session_id
        )

    def add_objection(
        self,
        session_id: str,
        author: str,
        claim: str,
        evidence: str,
        round_: int,
        test: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        with self._lock:
            number = self._next("objections", "number", "session_id", session_id)
            row_id = self._insert("objections", {
                "session_id": session_id, "number": number, "author": author, "claim": claim,
                "evidence": evidence, "round": round_, "test": test or {},
            })  # fmt: skip
        self.on_change(session_id)
        return self._get("objections", row_id)

    def close_objection(self, row_id: int, closed_by: str, outcome: str, closing: str) -> None:
        with self._lock:
            self._db.execute(
                "UPDATE objections SET closed_by = ?, outcome = ?, closing = ? "
                "WHERE id = ? AND closed_by IS NULL",
                (closed_by, outcome, closing, row_id),
            )
        self.on_change(self._get("objections", row_id)["session_id"])

    def hand_objection(self, row_id: int, author: str) -> None:
        with self._lock:
            self._db.execute("UPDATE objections SET author = ? WHERE id = ?", (author, row_id))

    def clear_objections(self, session_id: str) -> None:
        with self._lock:
            self._db.execute("DELETE FROM objections WHERE session_id = ?", (session_id,))
        self.on_change(session_id)

    # ---- settings and limit windows

    def settings(self) -> dict[str, str]:
        saved = {row["key"]: row["value"] for row in self._all("SELECT * FROM settings")}
        return {key: saved.get(key, default) for key, (default, _) in SETTINGS.items()}

    def set_setting(self, key: str, value: str) -> None:
        choices = SETTINGS[key][1] if key in SETTINGS else ()
        if choices is not None and value not in choices:
            raise ValueError(f"no setting {key} = {value}")
        with self._lock:
            self._db.execute("INSERT OR REPLACE INTO settings VALUES (?, ?)", (key, value))
        self.on_change(None)

    def teams(self) -> dict[str, dict[str, Any]]:
        rows = self._all("SELECT * FROM teams ORDER BY name")
        return {row["name"]: json.loads(row["value"]) for row in rows}

    def save_team(self, name: str, value: dict[str, Any]) -> None:
        with self._lock:
            self._db.execute(
                "INSERT OR REPLACE INTO teams VALUES (?, ?)", (name, json.dumps(value))
            )
        self.on_change(None)

    def drop_team(self, name: str) -> None:
        with self._lock:
            self._db.execute("DELETE FROM teams WHERE name = ?", (name,))
        self.on_change(None)

    def windows(self) -> dict[tuple[str, str], list[dict[str, Any]]]:
        rows = self._all("SELECT * FROM windows")
        return {(row["lab"], row["profile"]): json.loads(row["value"]) for row in rows}

    def set_windows(self, lab: str, profile: str, windows: list[dict[str, Any]]) -> None:
        with self._lock:
            self._db.execute(
                "INSERT OR REPLACE INTO windows VALUES (?, ?, ?, ?)",
                (lab, profile, json.dumps(windows), now()),
            )
        self.on_change(None)

    def backup(self, target: str | Path) -> None:
        with self._lock:
            self._db.execute("VACUUM INTO ?", (str(target),))
