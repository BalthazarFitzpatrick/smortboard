"""what has to be there before a session can run, and the one thing to do when it is not"""

import shutil
from typing import Any

from smortboard import kit, profiles
from smortboard.engine import template
from smortboard.engine.vm import SbxDriver, VmError, sbx_available
from smortboard.labs.registry import NAMES


def run_checks() -> list[dict[str, Any]]:
    return [*_containers(), _accounts(), _github(), *_kit()]


def _row(name: str, ok: bool, fix: str = "", needed: bool = True) -> dict[str, Any]:
    return {"name": name, "ok": ok, "fix": "" if ok else fix, "needed": needed}


def _containers() -> list[dict[str, Any]]:
    if not sbx_available():
        return [_row("sbx is installed", False, "install docker's sbx: docs/install.md")]
    driver = SbxDriver()
    try:
        driver.list()
    except (VmError, OSError):
        return [_row("sbx answers", False, "run `sbx login`, then `sbx ls` to see it work")]
    built = template.exists(driver)
    return [
        _row("sbx answers", True),
        _row("the container image is built", built, "run `smortboard template build`"),
    ]


def _accounts() -> dict[str, Any]:
    ready = [row for row in profiles.list_all_profiles() if row["present"]]
    labs = sorted({NAMES[row["lab"]] for row in ready})
    fix = "add an account of a lab: on the page, or with `smortboard accounts add`"
    return _row(f"accounts: {', '.join(labs) or 'none'}", bool(ready), fix)


def _github() -> dict[str, Any]:
    fix = "install `gh` and run `gh auth login`. without it a finished card stays a local branch"
    return _row("gh is installed", shutil.which("gh") is not None, fix, needed=False)


def _kit() -> list[dict[str, Any]]:
    # only shown when something is wrong: most people have no such file
    found = kit.own_problems()
    return [_row("your kit is readable", False, "; ".join(found), needed=False)] if found else []
