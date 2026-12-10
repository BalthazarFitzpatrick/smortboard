"""the store's public surface — callers get dicts, never sql, a cursor or a connection"""

import json
import os
import re
import sqlite3
import uuid
from datetime import UTC, datetime, timedelta
from graphlib import CycleError, TopologicalSorter
from pathlib import Path
from typing import Any

from smortboard.labs.catalog import (
    ROLES,
    compatible_effort,
    load_catalog,
    parse_ref,
    resolve_ref,
    supported_efforts,
    validate_effort,
)
from smortboard.labs.routing import role_ref
from smortboard.store.errors import BlockedReasonInvalidError, NotFoundError, UnknownFieldError
from smortboard.store.schema import (
    BACKUP_RETENTION_DAYS,
    BLOCKED_REASON_CODES,
    DEFAULT_FINDINGS_ROUTE,
    DEFAULT_OFF_LIMITS,
    EFFORT_LEVELS,
    FINDINGS_ROUTES,
    STATUSES,
    USAGE_LIMIT_ROUTES,
    migrate,
)

CARD_WRITABLE_FIELDS = {
    "title",
    "workstream",
    "status",
    "blocked_reason_code",
    "description",
    "position",
    "review_flag",
    "repo_id",
    "findings_route",
    "model",
    "lab",
    "effort",
}


class ProposedCycleError(ValueError):
    """the proposed cards depend on each other in a loop"""


# board-wide values, one settings row per key. unset means no row.
# the three models are stored only when the operator set them - callers apply the defaults (opus for the
# orchestrator, sonnet for workers and the reviewer), so a changed default reaches unset boards.
# max_parallel is the scheduler's cap on cards run-all starts at once - unset means 2, see
# smortboard.scheduler.DEFAULT_MAX_PARALLEL
# resume_briefing gates lifecycle.py's resume briefing - "off" disables it, unset means on
# gate_timeout_seconds caps the test gate - unset means review.gates.GATE_TIMEOUT_SECONDS (600)
# usage_limit_route is what a USAGE_LIMIT does - unset waits for the reset, "attention" asks in
# the inbox, "switch" rotates credential profiles then walks the cross-lab fallback, see
# schema.USAGE_LIMIT_ROUTES
# allow_soft_leases and allow_free_merge gate the per-board soft lease and free merge modes - "on"
# allows them; unset refuses them, and clearing one resets every board back to the default mode
# mall_cam_interval_seconds is the workforce drawer's auto-cycle period (cf90bacc) - unset means
# chat.js's own default (10)
# enable_mouse turns on the pointer affordances that mirror the keyboard - hover focusing a card,
# right-click opening its menu. "on" enables them; unset (the default) is keyboard only. it never
# gates the clicks that always worked: a card, the overflow button, a menu row, a panel's buttons
_SETTING_KEYS = (
    "findings_route",
    "orchestrator_model",
    "worker_model",
    "reviewer_model",
    "fold_model",
    "worker_lab",
    "reviewer_lab",
    "orchestrator_lab",
    "fold_lab",
    "max_parallel",
    "resume_briefing",
    "gate_timeout_seconds",
    "usage_limit_route",
    "allow_soft_leases",
    "allow_free_merge",
    # allow_open_mode: "on" lets a board pick the open run mode (shift+o). unlike the two gates
    # above, turning it off keeps each board's stored choice - run_mode() just resolves it sealed
    "allow_open_mode",
    # reviewer_input: what the reviewer reads - unset or "diff" is the diff handed in, "code" is
    # the changed files as they stand in the checkout
    "reviewer_input",
    # off_limit_branches: unset keeps each board's off-limit list; "off" lets a board land on any
    # branch, main included
    "off_limit_branches",
    "mall_cam_interval_seconds",
    "enable_mouse",
    # repos_home: the folder new boards and clones start in (the folder pickers open there) - an
    # absolute existing folder after ~ expansion; unset means the home folder
    "repos_home",
    "worker_budget_usd",
    "reviewer_budget_usd",
    "orchestrator_budget_usd",
    "fold_budget_usd",
    "card_total_budget_usd",
    # per-role reasoning effort, see schema.EFFORT_LEVELS - unset passes no flag
    "worker_effort",
    "reviewer_effort",
    "orchestrator_effort",
    "fold_effort",
)

# per-run dollar caps an operator may set; unset falls back to each role's own default.
# card_total_budget_usd is not per-run - it caps one card's spend across every run and restart,
# see smortboard.budgets.spend_refusal - but it validates the same way, so it lives here too
SPEND_CAP_KEYS = (
    "worker_budget_usd",
    "reviewer_budget_usd",
    "orchestrator_budget_usd",
    "fold_budget_usd",
    "card_total_budget_usd",
)

# writable settings that are not plain strings. mission_control_read_paths is a json list of
# absolute host paths, parsed by mission_control_read_paths() - get_settings reports it through that
# tolerant reader as a list, and the settings panel (o) replaces it whole with a list of paths
_FALLBACK_KEYS = tuple(f"{role}_cross_lab_fallback" for role in ROLES)
_EXTRA_SETTING_KEYS = ("mission_control_read_paths", *_FALLBACK_KEYS)
_EFFORT_KEYS = tuple(f"{role}_effort" for role in ROLES)

# the token counts a board_spend row carries (migration 24), in column order
BOARD_SPEND_TOKENS = ("input_tokens", "output_tokens", "cached_tokens", "cache_creation_tokens")


def _check_findings_route(value: str | None) -> None:
    if value is not None and value not in FINDINGS_ROUTES:
        raise ValueError(f"findings_route must be one of {FINDINGS_ROUTES} or null, not {value!r}")


REVIEWER_INPUTS = ("diff", "code")


def _check_reviewer_input(value: str | None) -> None:
    if value is not None and value not in REVIEWER_INPUTS:
        raise ValueError(f"reviewer_input must be one of {REVIEWER_INPUTS} or null, not {value!r}")


def _check_usage_limit_route(value: str | None) -> None:
    if value is not None and value not in USAGE_LIMIT_ROUTES:
        raise ValueError(
            f"usage_limit_route must be one of {USAGE_LIMIT_ROUTES} or null, not {value!r}"
        )


# the global gate each per-board mode needs, with the error a board write gets while it is off
_BOARD_MODE_GATES = {
    "allow_soft_leases": (
        "lease_mode",
        "soft",
        "soft leases are off - turn them on in settings (o) first",
    ),
    "allow_free_merge": (
        "merge_mode",
        "free",
        "free merge is off - turn it on in settings (o) first",
    ),
}


RUN_MODES = ("sealed", "open")


def _check_gate(key: str, value: str | None) -> None:
    if value is not None and value != "on":
        raise ValueError(f"{key} must be on or null, not {value!r}")


# a branch name as git allows it, never an option: it reaches git and gh argv
_BRANCH_NAME = re.compile(r"^[A-Za-z0-9_][A-Za-z0-9._/-]{0,199}$")


def _check_branch_list(value: Any) -> list[str] | None:
    """a board's off-limit list, deduped in order. None keeps the default"""
    if value is None:
        return None
    if not isinstance(value, list):
        raise ValueError("off_limit_branches must be a list of branch names or null")
    names: list[str] = []
    for name in value:
        bad = not isinstance(name, str) or not _BRANCH_NAME.match(name)
        if bad or ".." in name or name.endswith((".", "/", ".lock")) or "//" in name:
            raise ValueError(f"not a branch name: {name!r}")
        if name not in names:
            names.append(name)
    return names


def _board_dict(row: sqlite3.Row) -> dict[str, Any]:
    board = dict(row)
    stored = board.get("off_limit_branches")
    board["off_limit_branches"] = json.loads(stored) if stored else list(DEFAULT_OFF_LIMITS)
    return board


# both reach docker or claude argv as their own item, so a leading "-" would read as a flag
_IMAGE_REF = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._/:@+-]{0,254}$")
_MODEL_NAME = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._:\[\]-]{0,99}$")


def _check_image(value: Any) -> None:
    if value is not None and not (isinstance(value, str) and _IMAGE_REF.match(value)):
        raise ValueError(f"image must be a docker image reference or null, not {value!r}")


def _check_model(value: Any) -> None:
    if value is not None and not (isinstance(value, str) and _MODEL_NAME.match(value)):
        raise ValueError(f"model must be a model name or null, not {value!r}")


def _check_effort(key: str, value: Any) -> None:
    # reaches claude or codex argv, so only the named levels pass
    if value is not None and value not in EFFORT_LEVELS:
        raise ValueError(f"{key} must be one of {EFFORT_LEVELS} or null, not {value!r}")


def _fallback_entry(item: Any) -> dict[str, Any]:
    """one fallback as {ref, effort}; a bare "lab/model" string is the shape stored before a
    fallback carried its own effort, and reads as the role's effort"""
    if isinstance(item, dict):
        return {"ref": item.get("ref"), "effort": item.get("effort")}
    return {"ref": item, "effort": None}


def _model_pair(lab: Any, model: Any) -> tuple[str | None, str | None]:
    """retain legacy bare model ids; explicit lab refs must exist in the catalog"""
    if model is not None and isinstance(model, str) and "/" in model:
        ref_lab, model = parse_ref(model)
        if lab is not None and lab != ref_lab:
            raise ValueError("lab does not match the model ref")
        lab = ref_lab
    _check_model(model)
    if lab is not None:
        catalog = load_catalog()
        if not isinstance(lab, str) or lab not in catalog:
            raise ValueError(f"unknown lab: {lab!r}")
        if model is not None and resolve_ref(f"{lab}/{model}", catalog) is None:
            raise ValueError(f"unknown model: {lab}/{model}")
    if model is None:
        lab = None
    return lab, model


def _read_model_efforts(raw: Any) -> dict[str, str]:
    """a card's remembered effort per "lab/model", tolerant of an empty or damaged column"""
    try:
        value = json.loads(raw) if isinstance(raw, str) and raw else {}
    except json.JSONDecodeError:
        return {}
    return value if isinstance(value, dict) else {}


def _sticky_effort(efforts: dict[str, str], lab: str, model: str) -> str | None:
    """the effort a card starts a model on: what it chose for that model before, else medium.
    a model with no effort levels takes none"""
    levels = supported_efforts(lab, model)
    if not levels:
        return None
    remembered = efforts.get(f"{lab}/{model}")
    if remembered in levels:
        return remembered
    return "medium" if "medium" in levels else levels[0]


def _card_dict(row: sqlite3.Row) -> dict[str, Any]:
    card = dict(row)
    card["model_efforts"] = _read_model_efforts(card.get("model_efforts"))
    if card["model"] is not None and card["lab"] is None:
        card["lab"] = "anthropic"
    return card


def _check_positive_int(name: str, value: Any) -> None:
    """unset (None) means no cap; anything else must be a positive whole number - zero, a
    negative number and anything that does not parse as one are all refused. a numeric string
    passes too (store.set_setting is called directly with one in a few places, same as the
    settings table always stored these as text before this check existed)."""
    if value is None:
        return
    if isinstance(value, bool):
        raise ValueError(f"{name} must be a positive integer or null, not {value!r}")
    if isinstance(value, str):
        if not value.strip().lstrip("-").isdigit():
            raise ValueError(f"{name} must be a positive integer or null, not {value!r}")
        value = int(value)
    elif not isinstance(value, int):
        raise ValueError(f"{name} must be a positive integer or null, not {value!r}")
    if value <= 0:
        raise ValueError(f"{name} must be a positive integer or null, not {value!r}")


def _check_positive_number(name: str, value: Any) -> None:
    """same contract as _check_positive_int, but for a dollar amount that need not be whole"""
    if value is None:
        return
    if isinstance(value, bool):
        raise ValueError(f"{name} must be a positive number or null, not {value!r}")
    if isinstance(value, str):
        try:
            value = float(value)
        except ValueError:
            raise ValueError(f"{name} must be a positive number or null, not {value!r}") from None
    elif not isinstance(value, int | float):
        raise ValueError(f"{name} must be a positive number or null, not {value!r}")
    if value <= 0:
        raise ValueError(f"{name} must be a positive number or null, not {value!r}")


def _check_read_paths(value: Any) -> list[str]:
    """each path absolute after ~ expansion, and an existing folder - the message names the one
    that failed, so the operator knows which row in the panel to fix"""
    if not isinstance(value, list):
        raise ValueError(f"mission_control_read_paths must be a list of paths, not {value!r}")
    resolved = []
    for raw in value:
        if not isinstance(raw, str) or not raw.strip():
            raise ValueError(f"a read path must be a non-empty string, not {raw!r}")
        path = Path(raw.strip()).expanduser()
        if not path.is_absolute():
            raise ValueError(f"{raw} must be an absolute path")
        if not path.is_dir():
            raise ValueError(f"{raw} does not exist or is not a folder")
        resolved.append(str(path))
    return resolved


def _check_repos_home(value: Any) -> str | None:
    """an existing folder, absolute after ~ expansion, or None to clear it"""
    if value is None or (isinstance(value, str) and not value.strip()):
        return None
    if not isinstance(value, str):
        raise ValueError(f"repos_home must be a folder path, not {value!r}")
    path = Path(value.strip()).expanduser()
    if not path.is_absolute():
        raise ValueError(f"{value} must be an absolute path")
    if not path.is_dir():
        raise ValueError(f"{value} does not exist or is not a folder")
    return str(path)


def _check_lease_glob(value: Any) -> str:
    """one lease glob, relative to the repo root - the guard matches paths made relative to it,
    so an absolute or climbing glob could never match anything it was meant to allow"""
    if not isinstance(value, str) or not value.strip():
        raise ValueError(f"a lease glob must be a non-empty string, not {value!r}")
    glob = value.strip()
    if glob.startswith("/") or ".." in glob.split("/"):
        raise ValueError(f"a lease glob is relative to the repo root, not {glob!r}")
    return glob


def _is_catch_all(glob: str) -> bool:
    """a glob with no literal segment, like ** or */**, matches the whole repo"""
    return all(set(segment) <= set("*?") for segment in glob.split("/"))


def _clean_leases(globs: list[Any]) -> list[str]:
    """valid, unique globs in first-seen order; a glob the store would refuse is dropped rather
    than rejecting the whole card - shared by consolidate and the orchestrator's proposed cards"""
    kept: list[str] = []
    for glob in globs:
        try:
            glob = _check_lease_glob(glob)
        except ValueError:
            continue
        if glob not in kept:
            kept.append(glob)
    return kept


# card_criteria has deliberately no entry here and no update_criteria method anywhere in this
# file. acceptance criteria are the contract a card is judged against; a card agent that could
# edit its own criteria could move its own goalposts. add_task/remove_task/set_task_done exist
# for tasks (progress checkboxes) but there is no equivalent for criteria, on purpose.


def _now() -> str:
    return datetime.now(UTC).isoformat()


def _new_id() -> str:
    return str(uuid.uuid4())


def _row_to_dict(row: sqlite3.Row) -> dict[str, Any]:
    return dict(row)


class Store:
    """owns one sqlite file: its schema, migrations, and every read/write of board state"""

    def __init__(self, path: str | Path) -> None:
        # kept because a card run happens on its own thread with its own connection, and it needs
        # to know which file to open - sqlite refuses a connection shared across threads
        self.path = Path(path)
        self._conn = sqlite3.connect(str(path))
        self._conn.row_factory = sqlite3.Row
        self._conn.execute("PRAGMA foreign_keys = ON")
        migrate(self._conn)
        self._purge_expired_backups()
        self._secure_db_files()

    def _secure_db_files(self) -> None:
        """0600 on the db file and its -wal/-shm sidecars - tightened on every open, not just on
        create, so a db that predates this check is not left readable by the rest of the group"""
        if str(self.path) == ":memory:":
            return
        for suffix in ("", "-wal", "-shm"):
            candidate = self.path.with_name(self.path.name + suffix)
            if candidate.exists():
                os.chmod(candidate, 0o600)

    def close(self) -> None:
        self._conn.close()

    # ---- interactive sessions (v2): the session manager writes, the api reads

    _SESSION_FIELDS = (
        "id", "name", "repo", "lab", "model", "profile", "vm", "state",
        "cost_usd", "context_pct", "note", "created_at", "updated_at",
    )  # fmt: skip

    def save_session(self, row: dict[str, Any]) -> None:
        values = [row.get(field) for field in self._SESSION_FIELDS]
        marks = ", ".join("?" for _ in self._SESSION_FIELDS)
        self._conn.execute(
            f"INSERT OR REPLACE INTO sessions ({', '.join(self._SESSION_FIELDS)}) VALUES ({marks})",
            values,
        )
        self._conn.commit()

    def list_sessions(self) -> list[dict[str, Any]]:
        rows = self._conn.execute("SELECT * FROM sessions ORDER BY created_at, id").fetchall()
        return [dict(row) for row in rows]

    def delete_session(self, session_id: str) -> None:
        self._conn.execute("DELETE FROM sessions WHERE id = ?", (session_id,))
        self._conn.commit()

    def __enter__(self) -> "Store":
        return self

    def __exit__(self, *exc_info: object) -> None:
        self.close()

    # -- boards ------------------------------------------------------------

    def create_board(self, name: str, position: int = 0) -> dict[str, Any]:
        board_id = _new_id()
        created_at = _now()
        self._conn.execute(
            "INSERT INTO boards (id, name, position, created_at) VALUES (?, ?, ?, ?)",
            (board_id, name, position, created_at),
        )
        self._conn.commit()
        return self.get_board(board_id)

    def get_board(self, board_id: str) -> dict[str, Any]:
        row = self._conn.execute("SELECT * FROM boards WHERE id = ?", (board_id,)).fetchone()
        if row is None:
            raise NotFoundError(f"no board {board_id}")
        return _board_dict(row)

    def list_boards(self) -> list[dict[str, Any]]:
        rows = self._conn.execute("SELECT * FROM boards ORDER BY position").fetchall()
        return [_board_dict(r) for r in rows]

    def set_board_off_limit_branches(
        self, board_id: str, value: list[str] | None
    ) -> dict[str, Any]:
        """the branches this board never lands on - None puts back main, master and trunk"""
        self.get_board(board_id)
        names = _check_branch_list(value)
        stored = None if names is None else json.dumps(names)
        self._conn.execute(
            "UPDATE boards SET off_limit_branches = ? WHERE id = ?", (stored, board_id)
        )
        self._conn.commit()
        return self.get_board(board_id)

    def off_limit_branches(self, board_id: str) -> frozenset[str]:
        """what this board may never land on: its own list, or nothing while the global
        off_limit_branches setting is off"""
        if self.get_settings()["off_limit_branches"] == "off":
            return frozenset()
        return frozenset(self.get_board(board_id)["off_limit_branches"])

    def set_board_max_parallel(self, board_id: str, value: int | None) -> dict[str, Any]:
        """this board's own cap, on top of the global one - None means no board-specific limit,
        just the global max_parallel setting, exactly as if this column never existed"""
        self.get_board(board_id)  # 404 for an unknown board rather than a silent no-op update
        _check_positive_int("max_parallel", value)
        self._conn.execute("UPDATE boards SET max_parallel = ? WHERE id = ?", (value, board_id))
        self._conn.commit()
        return self.get_board(board_id)

    def _check_merge_mode(self, value: str | None) -> None:
        if value not in (None, "review", "free"):
            raise ValueError("merge_mode must be review, free, or null")
        if value == "free":
            self._require_gate("allow_free_merge")

    def _check_lease_mode(self, value: str | None) -> None:
        if value not in (None, "strict", "soft"):
            raise ValueError("lease_mode must be strict, soft, or null")
        if value == "soft":
            self._require_gate("allow_soft_leases")

    def _check_run_mode(self, value: str | None) -> None:
        if value not in (None, *RUN_MODES):
            raise ValueError("run_mode must be sealed, open, or null")
        if value == "open" and self.get_settings()["allow_open_mode"] != "on":
            raise ValueError("open mode is off - turn it on in settings (o) first")

    def update_board(self, board_id: str, fields: dict[str, Any]) -> dict[str, Any]:
        """applies a board's settings together: every field is checked first (gates included), then
        written, so a refused field leaves the board exactly as it was"""
        self.get_board(board_id)
        if "merge_mode" in fields:
            self._check_merge_mode(fields["merge_mode"])
        if "lease_mode" in fields:
            self._check_lease_mode(fields["lease_mode"])
        if "run_mode" in fields:
            self._check_run_mode(fields["run_mode"])
        if "max_parallel" in fields:
            _check_positive_int("max_parallel", fields["max_parallel"])
        if "daily_budget_usd" in fields:
            _check_positive_number("daily_budget_usd", fields["daily_budget_usd"])
        if "off_limit_branches" in fields:
            _check_branch_list(fields["off_limit_branches"])
        if "merge_mode" in fields:
            self.set_board_merge_mode(board_id, fields["merge_mode"])
        if "lease_mode" in fields:
            self.set_board_lease_mode(board_id, fields["lease_mode"])
        if "run_mode" in fields:
            self.set_board_run_mode(board_id, fields["run_mode"])
        if "max_parallel" in fields:
            self.set_board_max_parallel(board_id, fields["max_parallel"])
        if "daily_budget_usd" in fields:
            self.set_board_daily_budget(board_id, fields["daily_budget_usd"])
        if "off_limit_branches" in fields:
            self.set_board_off_limit_branches(board_id, fields["off_limit_branches"])
        return self.get_board(board_id)

    def set_board_merge_mode(self, board_id: str, value: str | None) -> dict[str, Any]:
        self.get_board(board_id)
        self._check_merge_mode(value)
        self._conn.execute("UPDATE boards SET merge_mode = ? WHERE id = ?", (value, board_id))
        self._conn.commit()
        return self.get_board(board_id)

    def set_board_lease_mode(self, board_id: str, value: str | None) -> dict[str, Any]:
        """strict (or null) keeps a card inside its lease; soft lets it write any unprotected path
        no other active card on the repo holds - see exec/leases.lease_policy"""
        self.get_board(board_id)
        self._check_lease_mode(value)
        self._conn.execute("UPDATE boards SET lease_mode = ? WHERE id = ?", (value, board_id))
        self._conn.commit()
        return self.get_board(board_id)

    def set_board_run_mode(self, board_id: str, value: str | None) -> dict[str, Any]:
        """sealed (or null) runs cards in a container; open runs them on the host under leases and
        hooks. open needs the global allow_open_mode switch. nothing executes from this yet"""
        self.get_board(board_id)
        self._check_run_mode(value)
        self._conn.execute("UPDATE boards SET run_mode = ? WHERE id = ?", (value, board_id))
        self._conn.commit()
        return self.get_board(board_id)

    def run_mode(self, board_id: str) -> str:
        """the one reader of the raw setting: open only while the global switch is on and the
        board stores open, else sealed. a stored open survives the switch going off"""
        if self.get_settings()["allow_open_mode"] != "on":
            return "sealed"
        return "open" if self.get_board(board_id)["run_mode"] == "open" else "sealed"

    def _require_gate(self, key: str) -> None:
        if self.get_settings()[key] != "on":
            raise ValueError(_BOARD_MODE_GATES[key][2])

    def board_merges_freely(self, board_id: str) -> bool:
        """free only while the global gate is on and the board stores free - a stored free survives
        the gate going off and comes back with it, like run_mode"""
        if self.get_settings()["allow_free_merge"] != "on":
            return False
        return self.get_board(board_id)["merge_mode"] == "free"

    def set_board_daily_budget(self, board_id: str, value: float | None) -> dict[str, Any]:
        """this board's own daily usd spend cap - None means no cap, so the scheduler never
        checks spend at all. see scheduler._board_daily_budget and telemetry.board_spend_today"""
        self.get_board(board_id)  # 404 for an unknown board rather than a silent no-op update
        _check_positive_number("daily_budget_usd", value)
        self._conn.execute("UPDATE boards SET daily_budget_usd = ? WHERE id = ?", (value, board_id))
        self._conn.commit()
        return self.get_board(board_id)

    # -- repos ---------------------------------------------------------------

    def create_repo(
        self,
        board_id: str,
        name: str,
        path: str,
        default_branch: str,
        test_command: str | None = None,
        image: str | None = None,
        lint_command: str | None = None,
    ) -> dict:
        # no validation here on purpose - the http layer (app.py's repos POST route) validates a
        # person's input with validate_repo before this is ever called; the store itself stays the
        # thing every other test builds a repo row against without needing a real git checkout.
        # the image is the exception: a pure shape check, since it lands in docker argv
        _check_image(image)
        self.get_board(board_id)  # raises NotFoundError on a bad board id
        repo_id = _new_id()
        self._conn.execute(
            """
            INSERT INTO repos
                (id, board_id, name, path, default_branch, test_command, image, lint_command)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (repo_id, board_id, name, path, default_branch, test_command, image, lint_command),
        )
        self._conn.commit()
        return self.get_repo(repo_id)

    def set_repo_image(self, repo_id: str, image: str | None) -> dict[str, Any]:
        """sets (or clears, with None) the container image cards on this repo run in.

        one image per repo with the toolchain already installed, so a fresh container per card does
        not pay for `uv sync` or `npm install` on every run. cleared, cards fall back to the
        default image.
        """
        self.get_repo(repo_id)  # raises NotFoundError on a bad id
        _check_image(image)
        self._conn.execute("UPDATE repos SET image = ? WHERE id = ?", (image, repo_id))
        self._conn.commit()
        return self.get_repo(repo_id)

    def set_repo_default_branch(self, repo_id: str, default_branch: str) -> dict[str, Any]:
        """moves the branch cards on this repo base on and open their PRs into.

        unvalidated here like create_repo - the http layer checks the branch exists first. the case
        it exists for: a base branch that merged into main keeps collecting card PRs that never land
        """
        self.get_repo(repo_id)  # raises NotFoundError on a bad id
        self._conn.execute(
            "UPDATE repos SET default_branch = ? WHERE id = ?", (default_branch, repo_id)
        )
        self._conn.commit()
        return self.get_repo(repo_id)

    def set_repo_test_command(self, repo_id: str, test_command: str | None) -> dict[str, Any]:
        """sets (or clears, with None) the shell invocation the runner may add to a card's Bash
        allowlist for this repo - see allowed_tools_for_repo in smortboard.exec.runner"""
        self.get_repo(repo_id)  # raises NotFoundError on a bad id
        self._conn.execute(
            "UPDATE repos SET test_command = ? WHERE id = ?", (test_command, repo_id)
        )
        self._conn.commit()
        return self.get_repo(repo_id)

    def set_repo_lint_command(self, repo_id: str, lint_command: str | None) -> dict[str, Any]:
        """sets (or clears, with None) the lint command a card may run, the same way as tests"""
        self.get_repo(repo_id)  # raises NotFoundError on a bad id
        self._conn.execute(
            "UPDATE repos SET lint_command = ? WHERE id = ?", (lint_command, repo_id)
        )
        self._conn.commit()
        return self.get_repo(repo_id)

    def get_repo_row(self, repo_id: str) -> dict[str, Any]:
        """the repos row alone, with no remembered_leases query - get_repo's own building block,
        so remember_lease_paths/forget_lease_path don't pay for a list they throw away"""
        row = self._conn.execute("SELECT * FROM repos WHERE id = ?", (repo_id,)).fetchone()
        if row is None:
            raise NotFoundError(f"no repo {repo_id}")
        return _row_to_dict(row)

    def get_repo(self, repo_id: str) -> dict[str, Any]:
        repo = self.get_repo_row(repo_id)
        repo["remembered_leases"] = self.remembered_leases(repo_id)
        return repo

    def list_repos(self, board_id: str) -> list[dict[str, Any]]:
        rows = self._conn.execute(
            "SELECT * FROM repos WHERE board_id = ? ORDER BY name", (board_id,)
        ).fetchall()
        repos = [_row_to_dict(r) for r in rows]
        for repo in repos:
            repo["remembered_leases"] = self.remembered_leases(repo["id"])
        return repos

    def remembered_leases(self, repo_id: str) -> list[dict[str, Any]]:
        """the repo's remembered globs, oldest first - approved once from the inbox with
        "remember for this repo" ticked, permitted on every card on this repo since"""
        rows = self._conn.execute(
            "SELECT * FROM repo_remembered_leases WHERE repo_id = ? ORDER BY created_at, rowid",
            (repo_id,),
        ).fetchall()
        return [_row_to_dict(r) for r in rows]

    def remember_lease_paths(self, repo_id: str, globs: list[str]) -> list[dict[str, Any]]:
        """adds paths to the repo's remembered globs, skipping ones already there.

        Always an explicit operator choice - the "remember for this repo" tick on a lease
        approval is the only caller, never something a card or a run triggers on its own.
        """
        self.get_repo_row(repo_id)  # raises NotFoundError on a bad id
        cleaned = [_check_lease_glob(glob) for glob in globs]
        existing = {row["path_glob"] for row in self.remembered_leases(repo_id)}
        now = _now()
        for glob in cleaned:
            if glob in existing:
                continue
            self._conn.execute(
                "INSERT INTO repo_remembered_leases (id, repo_id, path_glob, created_at) "
                "VALUES (?, ?, ?, ?)",
                (_new_id(), repo_id, glob, now),
            )
            existing.add(glob)
        self._conn.commit()
        return self.remembered_leases(repo_id)

    def forget_lease_path(self, repo_id: str, lease_id: str) -> list[dict[str, Any]]:
        """removes one remembered glob - the boards panel's undo for remember_lease_paths"""
        self.get_repo_row(repo_id)  # raises NotFoundError on a bad id
        self._conn.execute(
            "DELETE FROM repo_remembered_leases WHERE id = ? AND repo_id = ?", (lease_id, repo_id)
        )
        self._conn.commit()
        return self.remembered_leases(repo_id)

    def delete_board(self, board_id: str) -> None:
        """removes a board, its repos, and every card on it.

        there was no way to delete a board at all, so a board created by mistake stayed on the bar
        for good. cards go through delete_card so their children go with them.
        """
        self.get_board(board_id)  # raises NotFoundError, so deleting twice is honest
        for card in self.list_cards(board_id):
            self.delete_card(card["id"])
        # remembered lease paths point at the repo with no cascade: left in place, the repo delete
        # below failed a foreign key after every card was already gone
        self._conn.execute(
            "DELETE FROM repo_remembered_leases WHERE repo_id IN (SELECT id FROM repos WHERE board_id = ?)",
            (board_id,),
        )
        self._conn.execute("DELETE FROM repos WHERE board_id = ?", (board_id,))
        self._conn.execute("DELETE FROM boards WHERE id = ?", (board_id,))
        self._conn.commit()

    # -- cards -----------------------------------------------------------------

    def _check_blocked_invariant(self, status: str, blocked_reason_code: str | None) -> None:
        if status not in STATUSES:
            raise BlockedReasonInvalidError(f"unknown status {status!r}")
        if blocked_reason_code is not None and blocked_reason_code not in BLOCKED_REASON_CODES:
            raise BlockedReasonInvalidError(f"unknown blocked_reason_code {blocked_reason_code!r}")
        # a reason code rides alongside ANY status - a queued card can block on
        # DEPENDENCY_REJECTED just as a working one can block on USAGE_LIMIT

    def create_card(
        self,
        board_id: str,
        repo_id: str | None,
        title: str,
        workstream: str | None = None,
        status: str = "todo",
        blocked_reason_code: str | None = None,
        description: str | None = None,
        position: int = 0,
        review_flag: bool = False,
        tasks: list[str] | None = None,
        criteria: list[str] | None = None,
        leases: list[str] | None = None,
        model: str | None = None,
        ledger_task: str | None = None,
        depends_on: list[str] | None = None,
        lab: str | None = None,
        effort: str | None = None,
    ) -> dict[str, Any]:
        with self._conn:
            return self._insert_card(
                board_id,
                repo_id,
                title,
                workstream,
                status,
                blocked_reason_code,
                description,
                position,
                review_flag,
                tasks,
                criteria,
                leases,
                model,
                ledger_task,
                depends_on,
                lab,
                effort,
            )

    def _insert_card(
        self,
        board_id: str,
        repo_id: str | None,
        title: str,
        workstream: str | None = None,
        status: str = "todo",
        blocked_reason_code: str | None = None,
        description: str | None = None,
        position: int = 0,
        review_flag: bool = False,
        tasks: list[str] | None = None,
        criteria: list[str] | None = None,
        leases: list[str] | None = None,
        model: str | None = None,
        ledger_task: str | None = None,
        depends_on: list[str] | None = None,
        lab: str | None = None,
        effort: str | None = None,
        *,
        card_id: str | None = None,
    ) -> dict[str, Any]:
        self._check_blocked_invariant(status, blocked_reason_code)
        lab, model = _model_pair(lab, model)
        _check_effort("effort", effort)
        validate_effort(
            *role_ref(self.get_settings(), "worker", {"lab": lab, "model": model}), effort
        )
        # validated before any insert - a brand new card can never be part of an existing
        # cycle or depend on itself (its id does not exist yet), so only existence matters
        cleaned_deps = list(dict.fromkeys(depends_on or []))
        self._check_dependency_ids_exist(cleaned_deps)
        self._check_dependencies_not_rejected(cleaned_deps)
        card_id = card_id or _new_id()
        now = _now()
        self._conn.execute(
            """
            INSERT INTO cards (id, board_id, repo_id, title, workstream, status,
                blocked_reason_code, description, position, review_flag, model, ledger_task,
                created_at, updated_at, lab, effort)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                card_id,
                board_id,
                repo_id,
                title,
                workstream,
                status,
                blocked_reason_code,
                description,
                position,
                int(review_flag),
                model,
                ledger_task,
                now,
                now,
                lab,
                effort,
            ),
        )
        for i, text in enumerate(tasks or []):
            self._conn.execute(
                "INSERT INTO card_tasks (id, card_id, position, text, done) VALUES (?, ?, ?, ?, 0)",
                (_new_id(), card_id, i, text),
            )
        for i, text in enumerate(criteria or []):
            self._conn.execute(
                "INSERT INTO card_criteria (id, card_id, position, text) VALUES (?, ?, ?, ?)",
                (_new_id(), card_id, i, text),
            )
        for glob in [_check_lease_glob(glob) for glob in leases or []]:
            self._conn.execute(
                "INSERT INTO card_leases (id, card_id, path_glob) VALUES (?, ?, ?)",
                (_new_id(), card_id, glob),
            )
        for dep_id in cleaned_deps:
            self._conn.execute(
                "INSERT INTO card_deps (card_id, depends_on_card_id) VALUES (?, ?)",
                (card_id, dep_id),
            )
        return self.get_card(card_id)

    def create_cards_with_dependencies(
        self,
        board_id: str,
        specs: list[dict[str, Any]],
        dropped: list[str] | None = None,
    ) -> list[dict[str, Any]]:
        """validate the complete proposed graph, then publish cards and edges together.

        with `dropped` given, a bad reference (missing, ambiguous, rejected) is skipped and
        described in that list instead of failing the batch."""
        with self._conn:
            self._conn.execute("BEGIN IMMEDIATE")
            self.get_board(board_id)
            existing = self.list_cards(board_id)
            existing_ids = {card["id"] for card in existing}
            proposed = [{**spec, "id": _new_id()} for spec in specs]
            candidates = existing + proposed
            status_by_id = {row["id"]: row["status"] for row in existing}
            # only edges among proposed cards can close a new cycle: stored cards never point
            # at them, so a cycle already stored elsewhere must not block this batch
            graph: dict[str, list[str]] = {}
            for card in proposed:
                dependencies = []
                for reference in card.get("depends_on") or []:
                    if not isinstance(reference, str) or not reference.strip():
                        raise ValueError("dependency reference must be a nonempty string")
                    reference = reference.strip()
                    exact = [row["id"] for row in existing if row["id"] == reference]
                    matches = exact or list(
                        {
                            row["id"]
                            for row in candidates
                            if row["title"] == reference
                            or (
                                row["id"] in existing_ids
                                and len(reference) >= 8
                                and row["id"].startswith(reference)
                            )
                        }
                    )
                    if len(matches) != 1:
                        reason = "ambiguous" if matches else "missing"
                        problem = f'{reason} dependency "{reference}" on "{card["title"]}"'
                    elif status_by_id.get(matches[0]) == "rejected":
                        problem = f'rejected dependency "{reference}" on "{card["title"]}"'
                    else:
                        dependencies.append(matches[0])
                        continue
                    if dropped is None:
                        raise ValueError(problem)
                    dropped.append(problem)
                card["depends_on"] = list(dict.fromkeys(dependencies))
                graph[card["id"]] = [d for d in card["depends_on"] if d not in existing_ids]
            try:
                ordered = list(TopologicalSorter(graph).static_order())
            except CycleError as exc:
                raise ProposedCycleError("dependency cycle in proposed cards") from exc
            proposed_by_id = {card["id"]: card for card in proposed}
            for card_id in ordered:
                if card_id not in proposed_by_id:
                    continue
                fields = dict(proposed_by_id[card_id])
                fields.pop("id")
                self._insert_card(board_id, card_id=card_id, **fields)
            return [self.get_card(card["id"]) for card in proposed]

    def ledger_links(self, repo_id: str) -> dict[str, str]:
        """which of this repo's ledger tasks already have a card: task id -> card id"""
        rows = self._conn.execute(
            "SELECT ledger_task, id FROM cards WHERE repo_id = ? AND ledger_task IS NOT NULL",
            (repo_id,),
        ).fetchall()
        return {row["ledger_task"]: row["id"] for row in rows}

    def replace_cards(
        self, board_id: str, card_ids: list[str], fields: dict[str, Any]
    ) -> dict[str, Any]:
        """contract a fold's dependency graph and replace its originals in one transaction"""
        with self._conn:
            self._conn.execute("BEGIN IMMEDIATE")
            ids = set(card_ids)
            if len(ids) < 2:
                raise ValueError("fewer than two distinct cards to fold")
            originals = [self.get_card(card_id) for card_id in ids]
            if any(
                card["board_id"] != board_id
                or card["status"] != "todo"
                or card["repo_id"] != fields.get("repo_id")
                for card in originals
            ):
                raise ValueError("fold members must still be todo cards on the same board and repo")
            merged_id = _new_id()
            graph: dict[str, set[str]] = {merged_id: set()}
            for edge in self._conn.execute("SELECT card_id, depends_on_card_id FROM card_deps"):
                source, target = edge["card_id"], edge["depends_on_card_id"]
                if source in ids and target in ids:
                    continue
                source = merged_id if source in ids else source
                target = merged_id if target in ids else target
                graph.setdefault(source, set()).add(target)
            # a fold can only close a cycle through the merged card, so walk from it and ignore
            # any cycle stored elsewhere
            stack = list(graph[merged_id])
            seen: set[str] = set()
            while stack:
                node = stack.pop()
                if node == merged_id:
                    raise ValueError("fold would create a dependency cycle")
                if node not in seen:
                    seen.add(node)
                    stack.extend(graph.get(node, ()))
            # snapshot all edges before removing any member, so each backup remains complete
            for card in originals:
                self._backup_card(card)
            for card in originals:
                self._delete_card_rows(card["id"])
            self._insert_card(
                board_id, **{**fields, "depends_on": sorted(graph[merged_id])}, card_id=merged_id
            )
            for source, dependencies in graph.items():
                if source != merged_id and merged_id in dependencies:
                    self._conn.execute(
                        "INSERT INTO card_deps (card_id, depends_on_card_id) VALUES (?, ?)",
                        (source, merged_id),
                    )
                    self._conn.execute(
                        "UPDATE cards SET updated_at = ? WHERE id = ?", (_now(), source)
                    )
            return self.get_card(merged_id)

    def _card_row(self, card_id: str) -> sqlite3.Row:
        row = self._conn.execute("SELECT * FROM cards WHERE id = ?", (card_id,)).fetchone()
        if row is None:
            raise NotFoundError(f"no card {card_id}")
        return row

    def get_card(self, card_id: str) -> dict[str, Any]:
        card = _card_dict(self._card_row(card_id))
        card["tasks"] = [
            _row_to_dict(r)
            for r in self._conn.execute(
                "SELECT * FROM card_tasks WHERE card_id = ? ORDER BY position", (card_id,)
            ).fetchall()
        ]
        card["criteria"] = [
            _row_to_dict(r)
            for r in self._conn.execute(
                "SELECT * FROM card_criteria WHERE card_id = ? ORDER BY position", (card_id,)
            ).fetchall()
        ]
        card["leases"] = [
            _row_to_dict(r)
            for r in self._conn.execute(
                "SELECT * FROM card_leases WHERE card_id = ?", (card_id,)
            ).fetchall()
        ]
        card["depends_on"] = self.get_dependencies(card_id)
        card["depended_on_by"] = self.get_dependents(card_id)
        # the panel lists these; without the key its attachments section always said "none", even
        # over a rejected card's attempt diff
        card["attachments"] = self.list_attachments(card_id)
        card["comments"] = self.list_comments(card_id)
        return card

    def list_cards(self, board_id: str) -> list[dict[str, Any]]:
        """every card on the board, each exactly as get_card shapes it - but one query per child
        table for the whole board instead of eight per card, since the inbox polls this"""
        cards = [
            _card_dict(r)
            for r in self._conn.execute(
                "SELECT * FROM cards WHERE board_id = ? ORDER BY position", (board_id,)
            ).fetchall()
        ]
        on_board = "SELECT id FROM cards WHERE board_id = ?"

        def grouped(sql: str, key: str = "card_id", value: str | None = None) -> dict[str, list]:
            by_card: dict[str, list] = {card["id"]: [] for card in cards}
            for row in self._conn.execute(sql, (board_id,)).fetchall():
                by_card[row[key]].append(row[value] if value else _row_to_dict(row))
            return by_card

        # the same ORDER BY as each get_card query, so every list comes back in the same order
        tasks = grouped(
            f"SELECT * FROM card_tasks WHERE card_id IN ({on_board}) ORDER BY card_id, position"
        )
        criteria = grouped(
            f"SELECT * FROM card_criteria WHERE card_id IN ({on_board}) ORDER BY card_id, position"
        )
        leases = grouped(
            f"SELECT * FROM card_leases WHERE card_id IN ({on_board}) ORDER BY card_id, rowid"
        )
        depends_on = grouped(
            f"SELECT card_id, depends_on_card_id FROM card_deps WHERE card_id IN ({on_board}) "
            "ORDER BY card_id, depends_on_card_id",
            value="depends_on_card_id",
        )
        depended_on_by = grouped(
            f"SELECT card_id, depends_on_card_id FROM card_deps "
            f"WHERE depends_on_card_id IN ({on_board}) ORDER BY rowid",
            key="depends_on_card_id",
            value="card_id",
        )
        attachments = grouped(
            "SELECT id, card_id, filename, media_type, size_bytes, created_at FROM attachments "
            f"WHERE card_id IN ({on_board}) ORDER BY created_at"
        )
        comments = grouped(
            f"SELECT * FROM comments WHERE card_id IN ({on_board}) ORDER BY created_at"
        )
        for card in cards:
            card_id = card["id"]
            card["tasks"] = tasks[card_id]
            card["criteria"] = criteria[card_id]
            card["leases"] = leases[card_id]
            card["depends_on"] = depends_on[card_id]
            card["depended_on_by"] = depended_on_by[card_id]
            card["attachments"] = attachments[card_id]
            card["comments"] = comments[card_id]
        return cards

    def update_card(self, card_id: str, **fields: Any) -> dict[str, Any]:
        unknown = set(fields) - CARD_WRITABLE_FIELDS
        if unknown:
            raise UnknownFieldError(f"not writable: {sorted(unknown)}")
        current = self._card_row(card_id)
        next_status = fields.get("status", current["status"])
        next_reason = fields.get("blocked_reason_code", current["blocked_reason_code"])
        self._check_blocked_invariant(next_status, next_reason)
        if "findings_route" in fields:
            _check_findings_route(fields["findings_route"])
        if "model" in fields or "lab" in fields:
            lab, model = _model_pair(
                fields.get("lab", current["lab"]), fields.get("model", current["model"])
            )
            fields.update(lab=lab, model=model)
        if "effort" in fields:
            _check_effort("effort", fields["effort"])
        elif {"lab", "model"} & fields.keys():
            selection = {**dict(current), **fields}
            settings = self.get_settings()
            ref = role_ref(settings, "worker", selection)
            if ref == role_ref(settings, "worker", dict(current)):
                # the same model again: a stored effort it cannot take is dropped, not refused
                if selection.get("effort") is not None:
                    fields["effort"] = compatible_effort(*ref, selection["effort"])
            else:
                # another model starts on what this card chose for it, never on the old model's
                fields["effort"] = _sticky_effort(
                    _read_model_efforts(current["model_efforts"]), *ref
                )
        if {"lab", "model", "effort"} & fields.keys():
            selection = {**dict(current), **fields}
            ref = role_ref(self.get_settings(), "worker", selection)
            validate_effort(*ref, selection.get("effort"))
            if selection.get("effort") is not None:
                efforts = _read_model_efforts(current["model_efforts"])
                efforts[f"{ref[0]}/{ref[1]}"] = selection["effort"]
                fields["model_efforts"] = json.dumps(efforts)

        merged = {**fields, "status": next_status, "blocked_reason_code": next_reason}
        assignments = ", ".join(f"{key} = ?" for key in merged)
        values = [*merged.values(), _now(), card_id]
        self._conn.execute(
            f"UPDATE cards SET {assignments}, updated_at = ? WHERE id = ?",
            values,
        )
        self._conn.commit()
        return self.get_card(card_id)

    def set_leases(self, card_id: str, globs: list[str]) -> dict[str, Any]:
        """replaces a card's whole lease. the lease guard compiles it for the card's next run, so
        this is how a lease is widened - a note to the agent cannot change what the hook allows"""
        self._card_row(card_id)
        cleaned = [_check_lease_glob(glob) for glob in globs]
        self._conn.execute("DELETE FROM card_leases WHERE card_id = ?", (card_id,))
        for glob in cleaned:
            self._conn.execute(
                "INSERT INTO card_leases (id, card_id, path_glob) VALUES (?, ?, ?)",
                (_new_id(), card_id, glob),
            )
        self._conn.execute("UPDATE cards SET updated_at = ? WHERE id = ?", (_now(), card_id))
        self._conn.commit()
        return self.get_card(card_id)

    # -- settings -------------------------------------------------------------

    def get_settings(self) -> dict[str, Any]:
        rows = self._conn.execute("SELECT key, value FROM settings").fetchall()
        stored = {r["key"]: r["value"] for r in rows}
        settings = {key: stored.get(key) for key in _SETTING_KEYS}
        settings["mission_control_read_paths"] = self.mission_control_read_paths()
        for key in _FALLBACK_KEYS:
            try:
                value = json.loads(stored.get(key) or "[]")
            except (json.JSONDecodeError, TypeError):
                value = []
            settings[key] = (
                [_fallback_entry(item) for item in value] if isinstance(value, list) else []
            )
        return settings

    def spend_cap(self, key: str, default: float) -> float:
        """a per-run dollar cap from settings, or the role's default when unset"""
        raw = self.get_settings().get(key)
        return float(raw) if raw is not None else default

    def set_setting(self, key: str, value: Any) -> dict[str, Any]:
        """sets a board-wide value, or clears it with None (or an empty list, for the read paths)"""
        return self.set_settings({key: value})

    def set_settings(self, fields: dict[str, Any]) -> dict[str, Any]:
        """validate role lab/model pairs together, then save the whole request atomically"""
        unknown = set(fields) - set(_SETTING_KEYS) - set(_EXTRA_SETTING_KEYS)
        if unknown:
            raise UnknownFieldError(f"no setting {sorted(unknown)!r}")
        fields = dict(fields)
        current = self.get_settings()
        catalog = load_catalog()
        for role in ROLES:
            lab_key, model_key = f"{role}_lab", f"{role}_model"
            if not ({lab_key, model_key} & fields.keys()):
                continue
            lab = fields.get(lab_key, current[lab_key]) or "anthropic"
            model = fields.get(model_key, current[model_key])
            if isinstance(model, str) and "/" in model:
                ref_lab, model = parse_ref(model)
                if fields.get(lab_key) is not None and fields[lab_key] != ref_lab:
                    raise ValueError("lab does not match the model ref")
                lab = ref_lab
                fields[lab_key], fields[model_key] = lab, model
            if not isinstance(lab, str) or lab not in catalog:
                raise ValueError(f"unknown lab: {lab!r}")
            if model is not None:
                _check_model(model)
                if resolve_ref(f"{lab}/{model}", catalog) is None:
                    raise ValueError(f"unknown model: {lab}/{model}")

        selection = {**current, **fields}
        for role in ROLES:
            effort_key = f"{role}_effort"
            model_changed = (
                effort_key not in fields and {f"{role}_lab", f"{role}_model"} & fields.keys()
            )
            # a stored effort the new model cannot take is dropped, not a reason to refuse
            if model_changed and selection.get(effort_key) is not None:
                fields[effort_key] = selection[effort_key] = compatible_effort(
                    *role_ref(selection, role), selection[effort_key]
                )
            if {f"{role}_lab", f"{role}_model", effort_key} & fields.keys():
                validate_effort(
                    *role_ref(selection, role), selection.get(f"{role}_effort"), catalog
                )

        updates = {}
        for key, value in fields.items():
            if key == "findings_route":
                _check_findings_route(value)
            if key == "usage_limit_route":
                _check_usage_limit_route(value)
            if key == "reviewer_input":
                _check_reviewer_input(value)
            if key in _BOARD_MODE_GATES or key == "allow_open_mode":
                _check_gate(key, value)
            if key == "off_limit_branches" and value not in (None, "off"):
                raise ValueError(f"off_limit_branches must be off or null, not {value!r}")
            if key == "resume_briefing" and value not in (None, "off"):
                raise ValueError(f"resume_briefing must be off or null, not {value!r}")
            if key == "enable_mouse":
                _check_gate(key, value)
            if key in {"max_parallel", "mall_cam_interval_seconds", "gate_timeout_seconds"}:
                _check_positive_int(key, value)
            if key in SPEND_CAP_KEYS:
                _check_positive_number(key, value)
            if key in _EFFORT_KEYS:
                _check_effort(key, value)
            stored = value
            if key == "repos_home":
                stored = _check_repos_home(value)
            if key == "mission_control_read_paths" or key in _FALLBACK_KEYS:
                if isinstance(value, str):
                    try:
                        value = json.loads(value)
                    except json.JSONDecodeError as exc:
                        raise ValueError(f"{key} must be a list, not {value!r}") from exc
                if key == "mission_control_read_paths":
                    stored = json.dumps(_check_read_paths(value)) if value else None
                else:
                    if value is None:
                        value = []
                    if not isinstance(value, list):
                        raise ValueError(f"{key} must be a list of model refs")
                    entries = []
                    for item in value:
                        entry = _fallback_entry(item)
                        ref = resolve_ref(entry["ref"], catalog)
                        if ref is None:
                            raise ValueError(f"unknown fallback model: {item!r}")
                        _check_effort(f"{key} effort", entry["effort"])
                        validate_effort(*ref, entry["effort"], catalog)
                        entries.append({"ref": "/".join(ref), "effort": entry["effort"]})
                    stored = json.dumps(entries) if entries else None
            updates[key] = stored
        with self._conn:
            for key, stored in updates.items():
                if stored is None:
                    self._conn.execute("DELETE FROM settings WHERE key = ?", (key,))
                else:
                    self._conn.execute(
                        "INSERT OR REPLACE INTO settings (key, value) VALUES (?, ?)", (key, stored)
                    )
        return self.get_settings()

    def mission_control_read_paths(self) -> list[str]:
        """the operator's extra read-only paths for mission control, parsed from the settings row.

        stored as a json list of absolute host paths. an unset or malformed value is no paths, never
        an error - a bad value must not stop a turn from running.
        """
        row = self._conn.execute(
            "SELECT value FROM settings WHERE key = ?", ("mission_control_read_paths",)
        ).fetchone()
        if row is None or not row["value"]:
            return []
        try:
            value = json.loads(row["value"])
        except (json.JSONDecodeError, TypeError):
            return []
        if not isinstance(value, list):
            return []
        return [str(p) for p in value if isinstance(p, str) and p.strip()]

    def findings_route(self, card_id: str) -> str:
        """where this card's reviewer findings go.

        the global value FORCES every card when set - the operator's reading of "global override",
        2026-09-10. unset, the card's own value decides, and a card with none gets the default
        """
        forced = self.get_settings()["findings_route"]
        if forced:
            return forced
        return self._card_row(card_id)["findings_route"] or DEFAULT_FINDINGS_ROUTE

    # -- tasks: progress checkboxes, distinct from criteria (see the comment above) -------------

    def set_task_done(self, task_id: str, done: bool) -> dict[str, Any]:
        """the one thing a card agent may record about its own tasks: ticking progress.

        does not touch text or position, and there is no equivalent for card_criteria.
        """
        row = self._conn.execute("SELECT * FROM card_tasks WHERE id = ?", (task_id,)).fetchone()
        if row is None:
            raise NotFoundError(f"no task {task_id}")
        self._conn.execute("UPDATE card_tasks SET done = ? WHERE id = ?", (int(done), task_id))
        self._conn.commit()
        updated = self._conn.execute("SELECT * FROM card_tasks WHERE id = ?", (task_id,)).fetchone()
        return _row_to_dict(updated)

    def add_task(self, card_id: str, text: str) -> dict[str, Any]:
        """for a human editing a card's checklist, not for a card agent - hence store-only,
        with no HTTP route."""
        self._card_row(card_id)  # raises NotFoundError on a bad id
        next_position_row = self._conn.execute(
            "SELECT COALESCE(MAX(position), -1) + 1 AS next_position FROM card_tasks "
            "WHERE card_id = ?",
            (card_id,),
        ).fetchone()
        task_id = _new_id()
        self._conn.execute(
            "INSERT INTO card_tasks (id, card_id, position, text, done) VALUES (?, ?, ?, ?, 0)",
            (task_id, card_id, next_position_row["next_position"], text),
        )
        self._conn.commit()
        row = self._conn.execute("SELECT * FROM card_tasks WHERE id = ?", (task_id,)).fetchone()
        return _row_to_dict(row)

    def remove_task(self, task_id: str) -> None:
        """for a human editing a card's checklist, not for a card agent - hence store-only,
        with no HTTP route."""
        row = self._conn.execute("SELECT * FROM card_tasks WHERE id = ?", (task_id,)).fetchone()
        if row is None:
            raise NotFoundError(f"no task {task_id}")
        self._conn.execute("DELETE FROM card_tasks WHERE id = ?", (task_id,))
        self._conn.commit()

    # every table that points at a card, so deleting one takes its children with it. named
    # explicitly rather than relying on ON DELETE CASCADE, which the schema does not declare and
    # which sqlite only honours when foreign_keys is on - a silent orphan is worse than a loud list
    _CARD_CHILDREN = (
        "card_tasks",
        "card_criteria",
        "card_leases",
        "attachments",
        "comments",
        "events",
    )

    def delete_card(self, card_id: str) -> None:
        """removes a card and everything hanging off it, in one transaction.

        this used to be a single DELETE against cards, which raised FOREIGN KEY constraint failed
        for any card that had ever been commented on, given a task, or run - so it worked in a test
        that deleted a bare card and failed on every real one.

        the card is snapshotted into card_backups first (see _backup_card), so this delete is
        reversible through restore_card for BACKUP_RETENTION_DAYS days rather than destructive.
        """
        with self._conn:
            card = self.get_card(card_id)  # raises NotFoundError; doubles as the backup snapshot
            self._backup_card(card)
            self._delete_card_rows(card_id)

    def _delete_card_rows(self, card_id: str) -> None:
        for table in self._CARD_CHILDREN:
            self._conn.execute(f"DELETE FROM {table} WHERE card_id = ?", (card_id,))
        # a dependency edge names a card at either end, so both directions have to go
        self._conn.execute(
            "DELETE FROM card_deps WHERE card_id = ? OR depends_on_card_id = ?",
            (card_id, card_id),
        )
        self._conn.execute("DELETE FROM cards WHERE id = ?", (card_id,))

    def _backup_card(self, card: dict[str, Any]) -> None:
        """writes one card_backups row holding everything restore_card needs to recreate the card
        exactly: its own fields plus tasks, criteria, leases, comments and dependency edges."""
        deps = self._conn.execute(
            "SELECT card_id, depends_on_card_id FROM card_deps "
            "WHERE card_id = ? OR depends_on_card_id = ?",
            (card["id"], card["id"]),
        ).fetchall()
        card_fields = (
            "id",
            "board_id",
            "repo_id",
            "title",
            "workstream",
            "status",
            "blocked_reason_code",
            "description",
            "position",
            "review_flag",
            "model",
            "lab",
            "effort",
            "model_efforts",
            "ledger_task",
            "findings_route",
            "created_at",
            "updated_at",
        )
        payload = {
            "card": {field: card[field] for field in card_fields},
            "tasks": card["tasks"],
            "criteria": card["criteria"],
            "leases": card["leases"],
            "comments": card["comments"],
            "deps": [dict(row) for row in deps],
        }
        self._conn.execute(
            "INSERT INTO card_backups (id, card_id, board_id, payload_json, deleted_at) "
            "VALUES (?, ?, ?, ?, ?)",
            (_new_id(), card["id"], card["board_id"], json.dumps(payload), _now()),
        )

    def restore_card(self, backup_id: str) -> dict[str, Any]:
        """undoes delete_card: recreates the card with its original id, fields, tasks, criteria,
        leases, comments and dependencies, then removes the backup - a card that has been restored
        is live again, not still pending purge."""
        row = self._conn.execute("SELECT * FROM card_backups WHERE id = ?", (backup_id,)).fetchone()
        if row is None:
            raise NotFoundError(f"no card backup {backup_id}")
        payload = json.loads(row["payload_json"])
        card = payload["card"]
        self._conn.execute(
            """
            INSERT INTO cards (id, board_id, repo_id, title, workstream, status,
                blocked_reason_code, description, position, review_flag, model, findings_route,
                created_at, updated_at, lab, ledger_task, effort, model_efforts)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                card["id"],
                card["board_id"],
                card["repo_id"],
                card["title"],
                card["workstream"],
                card["status"],
                card["blocked_reason_code"],
                card["description"],
                card["position"],
                card["review_flag"],
                card["model"],
                card["findings_route"],
                card["created_at"],
                card["updated_at"],
                card.get("lab"),
                card.get("ledger_task"),
                card.get("effort"),
                json.dumps(card["model_efforts"]) if card.get("model_efforts") else None,
            ),
        )
        for task in payload["tasks"]:
            self._conn.execute(
                "INSERT INTO card_tasks (id, card_id, position, text, done) VALUES (?, ?, ?, ?, ?)",
                (task["id"], task["card_id"], task["position"], task["text"], task["done"]),
            )
        for criterion in payload["criteria"]:
            self._conn.execute(
                "INSERT INTO card_criteria (id, card_id, position, text) VALUES (?, ?, ?, ?)",
                (criterion["id"], criterion["card_id"], criterion["position"], criterion["text"]),
            )
        for lease in payload["leases"]:
            self._conn.execute(
                "INSERT INTO card_leases (id, card_id, path_glob) VALUES (?, ?, ?)",
                (lease["id"], lease["card_id"], lease["path_glob"]),
            )
        for comment in payload["comments"]:
            self._conn.execute(
                "INSERT INTO comments (id, card_id, author, body, created_at) "
                "VALUES (?, ?, ?, ?, ?)",
                (
                    comment["id"],
                    comment["card_id"],
                    comment["author"],
                    comment["body"],
                    comment["created_at"],
                ),
            )
        for dep in payload["deps"]:
            # the other end of the edge may itself be gone (deleted and not restored) - restore
            # what still resolves rather than fail the whole card over one missing edge
            both_exist = (
                self._conn.execute(
                    "SELECT COUNT(*) FROM cards WHERE id IN (?, ?)",
                    (dep["card_id"], dep["depends_on_card_id"]),
                ).fetchone()[0]
                == 2
            )
            if both_exist:
                self._conn.execute(
                    "INSERT OR IGNORE INTO card_deps (card_id, depends_on_card_id) VALUES (?, ?)",
                    (dep["card_id"], dep["depends_on_card_id"]),
                )
        self._conn.execute("DELETE FROM card_backups WHERE id = ?", (backup_id,))
        self._conn.commit()
        return self.get_card(card["id"])

    def list_card_backups(self, board_id: str) -> list[dict[str, Any]]:
        """every backup still within its retention window for this board, newest first - without
        the payload, which is only ever read back whole by restore_card"""
        rows = self._conn.execute(
            "SELECT id, card_id, board_id, deleted_at FROM card_backups "
            "WHERE board_id = ? ORDER BY deleted_at DESC",
            (board_id,),
        ).fetchall()
        return [_row_to_dict(r) for r in rows]

    def _purge_expired_backups(self) -> None:
        """drops backups past BACKUP_RETENTION_DAYS. run on every store open, since there is no
        separate background scheduler for it here - see the phase 2 plan"""
        cutoff = (datetime.now(UTC) - timedelta(days=BACKUP_RETENTION_DAYS)).isoformat()
        self._conn.execute("DELETE FROM card_backups WHERE deleted_at < ?", (cutoff,))
        self._conn.commit()

    # -- dependencies (card_deps is the single source, queried both ways) ------

    def _check_dependency_ids_exist(self, card_ids: list[str]) -> None:
        if not card_ids:
            return
        placeholders = ",".join("?" * len(card_ids))
        rows = self._conn.execute(
            f"SELECT id FROM cards WHERE id IN ({placeholders})", card_ids
        ).fetchall()
        found = {row["id"] for row in rows}
        missing = [dep_id for dep_id in card_ids if dep_id not in found]
        if missing:
            raise ValueError(f"no card {missing[0]}")

    def _check_dependencies_not_rejected(self, card_ids: list[str]) -> None:
        # a card waiting on a rejected card never becomes ready, so refuse it at creation
        if not card_ids:
            return
        placeholders = ",".join("?" * len(card_ids))
        row = self._conn.execute(
            f"SELECT id FROM cards WHERE status = 'rejected' AND id IN ({placeholders})",
            card_ids,
        ).fetchone()
        if row:
            raise ValueError(f"cannot depend on rejected card {row['id']}")

    def _check_no_dependency_cycle(self, card_id: str, new_deps: list[str]) -> None:
        """raises ValueError if giving card_id exactly new_deps would create a cycle.

        walks the graph as it would look after the change - card_id's own edges become
        new_deps, every other card's edges are as stored - and fails if that walk from
        new_deps ever reaches back to card_id.
        """
        graph: dict[str, list[str]] = {card_id: new_deps}
        for row in self._conn.execute("SELECT card_id, depends_on_card_id FROM card_deps"):
            if row["card_id"] != card_id:
                graph.setdefault(row["card_id"], []).append(row["depends_on_card_id"])
        stack = list(new_deps)
        seen: set[str] = set()
        while stack:
            node = stack.pop()
            if node == card_id:
                raise ValueError(f"dependency cycle: {card_id} would depend on itself")
            if node in seen:
                continue
            seen.add(node)
            stack.extend(graph.get(node, []))

    def set_dependencies(self, card_id: str, depends_on: list[str]) -> dict[str, Any]:
        """replaces a card's whole dependency list, the same way set_leases replaces leases.

        validated before anything is written: an unknown id, a self-dependency, or a cycle
        would leave the board unable to schedule cards, so all three are refused outright and
        nothing changes.
        """
        with self._conn:
            self._conn.execute("BEGIN IMMEDIATE")
            return self._replace_dependencies(card_id, depends_on)

    def _replace_dependencies(self, card_id: str, depends_on: list[str]) -> dict[str, Any]:
        self._card_row(card_id)  # raises NotFoundError on a bad card_id itself
        cleaned = list(dict.fromkeys(depends_on))
        if card_id in cleaned:
            raise ValueError(f"a card cannot depend on itself: {card_id}")
        self._check_dependency_ids_exist(cleaned)
        self._check_no_dependency_cycle(card_id, cleaned)
        self._conn.execute("DELETE FROM card_deps WHERE card_id = ?", (card_id,))
        for dep_id in cleaned:
            self._conn.execute(
                "INSERT INTO card_deps (card_id, depends_on_card_id) VALUES (?, ?)",
                (card_id, dep_id),
            )
        self._conn.execute("UPDATE cards SET updated_at = ? WHERE id = ?", (_now(), card_id))
        return self.get_card(card_id)

    def add_dependency(self, card_id: str, depends_on_card_id: str) -> None:
        with self._conn:
            # hold the write lock while checking so concurrent edges cannot create a cycle
            self._conn.execute("BEGIN IMMEDIATE")
            self._replace_dependencies(
                card_id, [*self.get_dependencies(card_id), depends_on_card_id]
            )

    def remove_dependency(self, card_id: str, depends_on_card_id: str) -> None:
        self._conn.execute(
            "DELETE FROM card_deps WHERE card_id = ? AND depends_on_card_id = ?",
            (card_id, depends_on_card_id),
        )
        self._conn.commit()

    def get_dependencies(self, card_id: str) -> list[str]:
        """cards that card_id depends on"""
        rows = self._conn.execute(
            "SELECT depends_on_card_id FROM card_deps WHERE card_id = ?", (card_id,)
        ).fetchall()
        return [r["depends_on_card_id"] for r in rows]

    def get_dependents(self, card_id: str) -> list[str]:
        """cards that depend on card_id"""
        rows = self._conn.execute(
            "SELECT card_id FROM card_deps WHERE depends_on_card_id = ?", (card_id,)
        ).fetchall()
        return [r["card_id"] for r in rows]

    # -- comments -----------------------------------------------------------

    def add_comment(self, card_id: str, author: str, body: str) -> dict[str, Any]:
        comment_id = _new_id()
        created_at = _now()
        self._conn.execute(
            "INSERT INTO comments (id, card_id, author, body, created_at) VALUES (?, ?, ?, ?, ?)",
            (comment_id, card_id, author, body, created_at),
        )
        self._conn.commit()
        row = self._conn.execute("SELECT * FROM comments WHERE id = ?", (comment_id,)).fetchone()
        return _row_to_dict(row)

    def list_comments(self, card_id: str) -> list[dict[str, Any]]:
        rows = self._conn.execute(
            "SELECT * FROM comments WHERE card_id = ? ORDER BY created_at", (card_id,)
        ).fetchall()
        return [_row_to_dict(r) for r in rows]

    # -- attachments ----------------------------------------------------------

    def add_attachment(
        self, card_id: str, filename: str, media_type: str, data: bytes
    ) -> dict[str, Any]:
        attachment_id = _new_id()
        created_at = _now()
        self._conn.execute(
            """
            INSERT INTO attachments (id, card_id, filename, media_type, size_bytes, blob, created_at)
            VALUES (?, ?, ?, ?, ?, ?, ?)
            """,
            (attachment_id, card_id, filename, media_type, len(data), data, created_at),
        )
        self._conn.commit()
        return self.get_attachment_meta(attachment_id)

    def get_attachment_meta(self, attachment_id: str) -> dict[str, Any]:
        """attachment fields without the blob"""
        row = self._conn.execute(
            "SELECT id, card_id, filename, media_type, size_bytes, created_at "
            "FROM attachments WHERE id = ?",
            (attachment_id,),
        ).fetchone()
        if row is None:
            raise NotFoundError(f"no attachment {attachment_id}")
        return _row_to_dict(row)

    def get_attachment_blob(self, attachment_id: str) -> bytes:
        row = self._conn.execute(
            "SELECT blob FROM attachments WHERE id = ?", (attachment_id,)
        ).fetchone()
        if row is None:
            raise NotFoundError(f"no attachment {attachment_id}")
        return row["blob"]

    def list_attachments(self, card_id: str) -> list[dict[str, Any]]:
        rows = self._conn.execute(
            "SELECT id, card_id, filename, media_type, size_bytes, created_at "
            "FROM attachments WHERE card_id = ? ORDER BY created_at",
            (card_id,),
        ).fetchall()
        return [_row_to_dict(r) for r in rows]

    # -- events: append-only, never updated -----------------------------------

    def append_event(self, card_id: str, kind: str, payload: dict[str, Any]) -> dict[str, Any]:
        event_id = _new_id()
        created_at = _now()
        next_seq_row = self._conn.execute(
            "SELECT COALESCE(MAX(seq), 0) + 1 AS next_seq FROM events WHERE card_id = ?",
            (card_id,),
        ).fetchone()
        seq = next_seq_row["next_seq"]
        self._conn.execute(
            """
            INSERT INTO events (id, card_id, seq, kind, payload_json, created_at)
            VALUES (?, ?, ?, ?, ?, ?)
            """,
            (event_id, card_id, seq, kind, json.dumps(payload), created_at),
        )
        self._conn.commit()
        return self._event_dict(event_id)

    def _event_dict(self, event_id: str) -> dict[str, Any]:
        row = self._conn.execute("SELECT * FROM events WHERE id = ?", (event_id,)).fetchone()
        event = _row_to_dict(row)
        event["payload"] = json.loads(event.pop("payload_json"))
        return event

    def list_events(self, card_id: str) -> list[dict[str, Any]]:
        rows = self._conn.execute(
            "SELECT * FROM events WHERE card_id = ? ORDER BY seq", (card_id,)
        ).fetchall()
        events = []
        for row in rows:
            event = _row_to_dict(row)
            event["payload"] = json.loads(event.pop("payload_json"))
            events.append(event)
        return events

    # -- prompts: layered by role, every save a new version, history kept -----

    def get_prompt(self, role: str) -> dict[str, Any] | None:
        """the latest stored version for `role`, or None if it has never been saved -
        the caller falls back to that role's seed default (see smortboard.prompts.active_prompt)"""
        row = self._conn.execute(
            "SELECT * FROM prompts WHERE role = ? ORDER BY version DESC LIMIT 1", (role,)
        ).fetchone()
        return _row_to_dict(row) if row is not None else None

    def set_prompt(self, role: str, body: str) -> dict[str, Any]:
        """stores a new version for `role`. never overwrites - the old version stays in history"""
        next_version_row = self._conn.execute(
            "SELECT COALESCE(MAX(version), 0) + 1 AS next_version FROM prompts WHERE role = ?",
            (role,),
        ).fetchone()
        version = next_version_row["next_version"]
        self._conn.execute(
            "INSERT INTO prompts (role, version, body, created_at) VALUES (?, ?, ?, ?)",
            (role, version, body, _now()),
        )
        self._conn.commit()
        return self.get_prompt(role)

    def list_prompt_versions(self, role: str) -> list[dict[str, Any]]:
        rows = self._conn.execute(
            "SELECT * FROM prompts WHERE role = ? ORDER BY version", (role,)
        ).fetchall()
        return [_row_to_dict(r) for r in rows]

    # -- orchestrator: messages and plan, one board's mission control session ----

    def add_orchestrator_message(
        self, board_id: str, author: str, body: str, cards: list[dict[str, Any]] | None = None
    ) -> dict[str, Any]:
        message_id = _new_id()
        created_at = _now()
        self._conn.execute(
            """
            INSERT INTO orchestrator_messages (id, board_id, author, body, cards_json, created_at)
            VALUES (?, ?, ?, ?, ?, ?)
            """,
            (message_id, board_id, author, body, json.dumps(cards) if cards else None, created_at),
        )
        self._conn.commit()
        row = self._conn.execute(
            "SELECT * FROM orchestrator_messages WHERE id = ?", (message_id,)
        ).fetchone()
        return self._orchestrator_message_dict(row)

    def _orchestrator_message_dict(self, row: sqlite3.Row) -> dict[str, Any]:
        message = _row_to_dict(row)
        cards_json = message.pop("cards_json")
        message["cards"] = json.loads(cards_json) if cards_json else []
        return message

    def list_orchestrator_messages(
        self, board_id: str, limit: int | None = None
    ) -> list[dict[str, Any]]:
        query = "SELECT * FROM orchestrator_messages WHERE board_id = ? ORDER BY created_at"
        params: tuple[Any, ...] = (board_id,)
        if limit is not None:
            # the tail, not the head - the most recent `limit` messages, oldest first
            query = (
                "SELECT * FROM (SELECT * FROM orchestrator_messages WHERE board_id = ? "
                "ORDER BY created_at DESC LIMIT ?) ORDER BY created_at"
            )
            params = (board_id, limit)
        rows = self._conn.execute(query, params).fetchall()
        return [self._orchestrator_message_dict(r) for r in rows]

    def add_board_spend(
        self,
        board_id: str,
        role: str,
        cost_usd: float | None,
        *,
        lab: str = "anthropic",
        model: str | None = None,
        cost_estimated: bool = False,
        tokens: dict[str, int] | None = None,
    ) -> dict[str, Any]:
        """a mission control or fold turn's cost - not tied to a card run, so it lives on its own
        table rather than a card's events. see telemetry.board_spend_today, which sums these too.

        `tokens` holds any of input_tokens, output_tokens, cached_tokens and cache_creation_tokens;
        one left out stays null, unknown rather than zero."""
        tokens = tokens or {}
        spend_id = _new_id()
        created_at = _now()
        self._conn.execute(
            """
            INSERT INTO board_spend (
                id, board_id, role, cost_usd, created_at, lab, model, cost_estimated,
                input_tokens, output_tokens, cached_tokens, cache_creation_tokens
            )
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                spend_id,
                board_id,
                role,
                cost_usd,
                created_at,
                lab,
                model,
                int(cost_estimated),
                *(tokens.get(key) for key in BOARD_SPEND_TOKENS),
            ),
        )
        self._conn.commit()
        row = self._conn.execute("SELECT * FROM board_spend WHERE id = ?", (spend_id,)).fetchone()
        return {**_row_to_dict(row), "lab": row["lab"] or "anthropic"}

    def list_board_spend(self, board_id: str) -> list[dict[str, Any]]:
        from smortboard.labs.events import recover_usage

        rows = self._conn.execute(
            "SELECT * FROM board_spend WHERE board_id = ? ORDER BY created_at", (board_id,)
        ).fetchall()
        return [
            recover_usage(
                {**_row_to_dict(r), "lab": r["lab"] or "anthropic"},
                r["lab"] or "anthropic",
                r["model"],
            )
            for r in rows
        ]

    def get_plan(self, board_id: str) -> str | None:
        row = self._conn.execute(
            "SELECT body FROM orchestrator_plans WHERE board_id = ?", (board_id,)
        ).fetchone()
        return row["body"] if row is not None else None

    def set_plan(self, board_id: str, body: str) -> None:
        self._conn.execute(
            """
            INSERT INTO orchestrator_plans (board_id, body, updated_at) VALUES (?, ?, ?)
            ON CONFLICT (board_id) DO UPDATE SET body = excluded.body, updated_at = excluded.updated_at
            """,
            (board_id, body, _now()),
        )
        self._conn.commit()

    # -- telemetry projections: reads only, see smortboard/telemetry.py for the shaping ----

    def list_events_by_kind(self, kinds: list[str] | None) -> list[dict[str, Any]]:
        """every event of these kinds, across every card - usage is board-agnostic, see the
        /api/usage contract. ordered oldest first BY WALL-CLOCK TIME across cards - `seq` only
        orders events within one card, so `ORDER BY card_id, seq` grouped by card instead of time
        and let a stale event from an alphabetically-later card_id win telemetry's "latest wins"
        merge (usage_projection, scheduler._latest_reset)."""
        placeholders = ", ".join("?" for _ in kinds or [])
        where = f"WHERE kind IN ({placeholders})" if kinds is not None else ""
        rows = self._conn.execute(
            f"SELECT * FROM events {where} ORDER BY created_at, seq", kinds or []
        ).fetchall()
        events = []
        for row in rows:
            event = _row_to_dict(row)
            event["payload"] = json.loads(event.pop("payload_json"))
            events.append(event)
        return events

    def list_recent_events(self, kind: str, limit: int) -> list[dict[str, Any]]:
        """the newest `limit` events of one kind across every card, newest first - a bounded read
        where list_events_by_kind(None) would parse the whole table (74 MB measured 2026-09-23)"""
        rows = self._conn.execute(
            "SELECT * FROM events WHERE kind = ? ORDER BY created_at DESC, seq DESC LIMIT ?",
            (kind, limit),
        ).fetchall()
        events = []
        for row in rows:
            event = _row_to_dict(row)
            event["payload"] = json.loads(event.pop("payload_json"))
            events.append(event)
        return events

    def list_doing_cards_blocked(self) -> list[dict[str, Any]]:
        """cards in 'doing' with a blocked_reason_code set, across every board - half of the
        roster (the other half is whatever RunRegistry.active() says is actually running)"""
        rows = self._conn.execute(
            "SELECT id FROM cards WHERE status = 'doing' AND blocked_reason_code IS NOT NULL"
        ).fetchall()
        return [self.get_card(r["id"]) for r in rows]

    # -- export / import --------------------------------------------------

    def export(self, path: str | Path) -> None:
        from smortboard.store.export import export_bundle

        export_bundle(self._conn, path)

    def import_bundle(self, path: str | Path) -> None:
        from smortboard.store.export import import_bundle as _import

        _import(self._conn, path)

    def export_text(self) -> str:
        """the bundle export() writes, as text - what the board hands a browser to download"""
        from smortboard.store.export import bundle_text

        return bundle_text(self._conn)

    def import_as_new(self, bundle: object) -> list[str]:
        """adds a parsed bundle's boards beside the ones here, under fresh ids - see export.py"""
        from smortboard.store.export import import_as_new

        return import_as_new(self._conn, bundle)

    # -- landing lock: one holder per (repo_key, target), fifo queue behind it -------------

    def _evict_stale_landing(self, repo_key: str, target: str) -> str | None:
        """drops a holder whose heartbeat is older than its own ttl and promotes the next queued
        lease, if any. returns the evicted lease_id, or None if the holder (if any) is still live"""
        row = self._conn.execute(
            "SELECT * FROM landing_locks WHERE repo_key = ? AND target = ?", (repo_key, target)
        ).fetchone()
        if row is None:
            return None
        held_for = (
            datetime.now(UTC) - datetime.fromisoformat(row["last_heartbeat"])
        ).total_seconds()
        if held_for <= row["ttl_s"]:
            return None
        evicted = row["lease_id"]
        self._conn.execute(
            "DELETE FROM landing_locks WHERE repo_key = ? AND target = ?", (repo_key, target)
        )
        self._promote_next_landing(repo_key, target)
        self._conn.commit()
        return evicted

    def _promote_next_landing(self, repo_key: str, target: str) -> None:
        """moves the front of the queue into landing_locks and renumbers the rest. no-op if the
        slot is already held or the queue is empty - caller has already freed the slot"""
        held = self._conn.execute(
            "SELECT 1 FROM landing_locks WHERE repo_key = ? AND target = ?", (repo_key, target)
        ).fetchone()
        if held is not None:
            return
        next_row = self._conn.execute(
            "SELECT * FROM landing_queue WHERE repo_key = ? AND target = ? ORDER BY position LIMIT 1",
            (repo_key, target),
        ).fetchone()
        if next_row is None:
            return
        now = _now()
        self._conn.execute(
            """
            INSERT INTO landing_locks
                (repo_key, target, lease_id, holder, branch, ttl_s, since, last_heartbeat)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                repo_key,
                target,
                next_row["lease_id"],
                next_row["holder"],
                next_row["branch"],
                next_row["ttl_s"],
                now,
                now,
            ),
        )
        self._conn.execute("DELETE FROM landing_queue WHERE id = ?", (next_row["id"],))
        self._renumber_landing_queue(repo_key, target)

    def _renumber_landing_queue(self, repo_key: str, target: str) -> None:
        rows = self._conn.execute(
            "SELECT id FROM landing_queue WHERE repo_key = ? AND target = ? ORDER BY position",
            (repo_key, target),
        ).fetchall()
        for position, row in enumerate(rows, start=1):
            self._conn.execute(
                "UPDATE landing_queue SET position = ? WHERE id = ?", (position, row["id"])
            )

    def request_landing(
        self,
        repo_key: str,
        holder: str,
        branch: str,
        target: str = "development",
        ttl_s: int = 600,
        lease_id: str | None = None,
    ) -> dict[str, Any]:
        """grants the lock if the slot is free, else queues fifo behind whoever holds it. calling
        again with a lease_id already granted or queued is the poll/heartbeat - it refreshes the
        heartbeat rather than taking a second place in line. an unrecognised lease_id (evicted, or
        from a restarted client) is treated as a fresh request"""
        self._evict_stale_landing(repo_key, target)
        now = _now()
        if lease_id:
            held = self._conn.execute(
                "SELECT * FROM landing_locks WHERE repo_key = ? AND target = ? AND lease_id = ?",
                (repo_key, target, lease_id),
            ).fetchone()
            if held is not None:
                self._conn.execute(
                    "UPDATE landing_locks SET last_heartbeat = ?, ttl_s = ? WHERE lease_id = ?",
                    (now, ttl_s, lease_id),
                )
                self._conn.commit()
                return self._landing_status(repo_key, target, lease_id)
            queued = self._conn.execute(
                "SELECT * FROM landing_queue WHERE lease_id = ?", (lease_id,)
            ).fetchone()
            if queued is not None:
                self._conn.execute(
                    "UPDATE landing_queue SET ttl_s = ? WHERE lease_id = ?", (ttl_s, lease_id)
                )
                self._conn.commit()
                return self._landing_status(repo_key, target, lease_id)

        lease_id = lease_id or _new_id()
        current = self._conn.execute(
            "SELECT 1 FROM landing_locks WHERE repo_key = ? AND target = ?", (repo_key, target)
        ).fetchone()
        if current is None:
            self._conn.execute(
                """
                INSERT INTO landing_locks
                    (repo_key, target, lease_id, holder, branch, ttl_s, since, last_heartbeat)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (repo_key, target, lease_id, holder, branch, ttl_s, now, now),
            )
            self._conn.commit()
            return self._landing_status(repo_key, target, lease_id)

        next_position = (
            self._conn.execute(
                "SELECT COALESCE(MAX(position), 0) FROM landing_queue WHERE repo_key = ? "
                "AND target = ?",
                (repo_key, target),
            ).fetchone()[0]
            + 1
        )
        self._conn.execute(
            """
            INSERT INTO landing_queue
                (id, repo_key, target, lease_id, holder, branch, ttl_s, queued_at, position)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (_new_id(), repo_key, target, lease_id, holder, branch, ttl_s, now, next_position),
        )
        self._conn.commit()
        return self._landing_status(repo_key, target, lease_id)

    def _landing_status(self, repo_key: str, target: str, lease_id: str) -> dict[str, Any]:
        held = self._conn.execute(
            "SELECT * FROM landing_locks WHERE repo_key = ? AND target = ? AND lease_id = ?",
            (repo_key, target, lease_id),
        ).fetchone()
        if held is not None:
            row = _row_to_dict(held)
            row["granted"] = True
            return row
        queued = self._conn.execute(
            "SELECT * FROM landing_queue WHERE lease_id = ?", (lease_id,)
        ).fetchone()
        row = _row_to_dict(queued)
        row["granted"] = False
        row["position"] = queued["position"]
        return row

    def release_landing(self, lease_id: str) -> dict[str, Any]:
        """releases a held lease and promotes the next queued one, or drops a queued lease that
        gave up waiting. not an error to release an unknown lease_id - the caller's finally block
        should never itself fail"""
        held = self._conn.execute(
            "SELECT * FROM landing_locks WHERE lease_id = ?", (lease_id,)
        ).fetchone()
        if held is not None:
            repo_key, target = held["repo_key"], held["target"]
            self._conn.execute("DELETE FROM landing_locks WHERE lease_id = ?", (lease_id,))
            self._promote_next_landing(repo_key, target)
            self._conn.commit()
            return {"released": True}
        queued = self._conn.execute(
            "SELECT repo_key, target FROM landing_queue WHERE lease_id = ?", (lease_id,)
        ).fetchone()
        if queued is not None:
            self._conn.execute("DELETE FROM landing_queue WHERE lease_id = ?", (lease_id,))
            self._renumber_landing_queue(queued["repo_key"], queued["target"])
            self._conn.commit()
            return {"released": True}
        return {"released": False}

    def list_landing(self) -> list[dict[str, Any]]:
        """every repo/target that has a holder or a queue right now, holder first, queue in
        order. sweeps stale holders first so a restarted board still reports the truth"""
        keys = self._conn.execute(
            "SELECT DISTINCT repo_key, target FROM landing_locks "
            "UNION SELECT DISTINCT repo_key, target FROM landing_queue"
        ).fetchall()
        rows = []
        for key_row in keys:
            repo_key, target = key_row["repo_key"], key_row["target"]
            self._evict_stale_landing(repo_key, target)
            held = self._conn.execute(
                "SELECT * FROM landing_locks WHERE repo_key = ? AND target = ?",
                (repo_key, target),
            ).fetchone()
            queue = self._conn.execute(
                "SELECT * FROM landing_queue WHERE repo_key = ? AND target = ? ORDER BY position",
                (repo_key, target),
            ).fetchall()
            if held is None and not queue:
                continue
            rows.append(
                {
                    "repo_key": repo_key,
                    "target": target,
                    "holder": _row_to_dict(held) if held else None,
                    "queue": [_row_to_dict(q) for q in queue],
                }
            )
        return rows
