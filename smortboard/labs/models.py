"""which models each lab offers right now, asked from its own tool inside a container

the tool in the container is the one that runs the turns, so it lists what really works there. the
answer goes into a file that the packaged list is laid under; no turn is run and no quota is used
"""

import json
import logging
import subprocess
import threading
import time
from collections.abc import Callable, Iterable
from pathlib import Path
from typing import Any

from smortboard import paths
from smortboard.engine.vm import VmDriver, VmError
from smortboard.labs.registry import get_adapter

FRESH_SECONDS = 24 * 3600
ASK_SECONDS = 60
_asking = threading.Lock()
log = logging.getLogger(__name__)


def listed_path() -> Path:
    return paths.config_base() / paths.APP / "models.json"


def read_listed() -> dict[str, Any]:
    """what the labs said last; a missing or broken file is only a shortcut that is gone"""
    try:
        found = json.loads(listed_path().read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    return found if isinstance(found, dict) else {}


def refresh_soon(
    driver: VmDriver, vm: str, accounts: Iterable[dict[str, Any]], done: Callable[[], None]
) -> None:
    """beside the work, so nobody waits for a list"""
    args = (driver, vm, list(accounts), done)
    threading.Thread(target=refresh, args=args, name=f"models-{vm}", daemon=True).start()


def refresh(
    driver: VmDriver, vm: str, accounts: Iterable[dict[str, Any]], done: Callable[[], None]
) -> None:
    """asks every lab whose list is older than a day; one that does not answer keeps its old list"""
    if not _asking.acquire(blocking=False):
        return
    try:
        listed, now = read_listed(), time.time()
        first = {row["lab"]: row["env"] for row in reversed(list(accounts))}
        found = {}
        for lab, env in first.items():
            if now - _asked(listed.get(lab)) < FRESH_SECONDS:
                continue
            models = _ask(driver, vm, lab, env)
            if models:
                found[lab] = {"asked": now, "models": models}
        if found:
            _write({**listed, **found})
            done()
    except OSError as exc:
        log.warning("the model lists could not be saved: %s", exc)
    finally:
        _asking.release()


def _asked(entry: Any) -> float:
    asked = entry.get("asked") if isinstance(entry, dict) else None
    return asked if isinstance(asked, int | float) else 0


def _ask(driver: VmDriver, vm: str, lab: str, env: dict[str, str]) -> list[dict[str, Any]]:
    adapter = get_adapter(lab)
    try:
        said = driver.exec(vm, adapter.list_models(), env=env, timeout=ASK_SECONDS)
        return adapter.read_models(said.stdout)
    except (VmError, OSError, subprocess.TimeoutExpired) as exc:
        log.warning("%s did not list its models: %s", lab, exc)
    except (ValueError, KeyError, TypeError, AttributeError, StopIteration) as exc:
        log.warning("%s lists its models in a new way: %r", lab, exc)
    return []


def _write(listed: dict[str, Any]) -> None:
    path = listed_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    fresh = path.with_name(f"{path.name}.tmp")
    fresh.write_text(json.dumps(listed, indent=1), encoding="utf-8")
    fresh.replace(path)
