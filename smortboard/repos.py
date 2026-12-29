"""a repo's test command, read from its committed tree, and the folders a person can pick one from"""

from __future__ import annotations

import json
import re
import subprocess
from dataclasses import dataclass
from pathlib import Path

from smortboard.engine import git_bridge

# a fresh checkout has nothing installed, so each command installs first; caches make it quick
PYTHON_COMMAND = "uv run pytest -q"
NPM_COMMAND = "npm ci && npm test"
NODE_COMMAND = "node --test"
# what `npm init` writes: a test script that only fails, so it counts as none
_NPM_PLACEHOLDER = re.compile(r"no test specified")

_TEST_PATH = re.compile(
    r"(^|/)(tests?|__tests__)/"
    r"|(^|/)test_[^/]*\.py$"
    r"|_test\.(py|go)$"
    r"|\.(test|spec)\.[cm]?[jt]sx?$"
)


@dataclass(frozen=True)
class RepoTests:
    """a command to run, and whether any test exists for it to find"""

    command: str | None
    has_tests: bool


def tracked_files(path: str, ref: str) -> list[str]:
    """every path committed on `ref`, or [] when git cannot say - one per line, so a path with a
    space in it stays one path"""
    try:
        out = subprocess.run(
            ["git", "-C", path, "ls-tree", "-r", "--name-only", ref],
            capture_output=True,
            text=True,
            timeout=10,
        )
    except (OSError, subprocess.TimeoutExpired):
        return []
    return out.stdout.splitlines() if out.returncode == 0 else []


def has_tests(files: list[str]) -> bool:
    return any(_TEST_PATH.search(path) for path in files)


def _package_test_script(path: str, ref: str) -> str | None:
    try:
        out = subprocess.run(
            ["git", "-C", path, "show", f"{ref}:package.json"],
            capture_output=True,
            text=True,
            timeout=10,
        )
    except (OSError, subprocess.TimeoutExpired):
        return None
    if out.returncode != 0:
        return None
    try:
        scripts = json.loads(out.stdout).get("scripts") or {}
    except (json.JSONDecodeError, AttributeError):
        return None
    script = scripts.get("test") if isinstance(scripts, dict) else None
    return script if isinstance(script, str) and not _NPM_PLACEHOLDER.search(script) else None


def detect_tests(path: str, ref: str, files: list[str] | None = None) -> RepoTests:
    """the test command for the repo's stack, and whether it has tests yet. python wins over node;
    an unknown stack gets no command"""
    files = tracked_files(path, ref) if files is None else files
    root = {name for name in files if "/" not in name}
    if root & {"uv.lock", "pyproject.toml"}:
        command = PYTHON_COMMAND
    elif "package.json" in root:
        command = NPM_COMMAND if _package_test_script(path, ref) else NODE_COMMAND
    else:
        command = None
    return RepoTests(command=command, has_tests=has_tests(files))


def list_folders(under: str | None = None) -> dict:
    """the folders directly under `under` (default: home), each marked when it is a git repo"""
    here = (Path(under).expanduser() if under else Path.home()).resolve()
    if not here.is_dir():
        raise ValueError(f"not a folder: {here}")
    try:
        children = sorted(here.iterdir(), key=lambda p: p.name.lower())
    except OSError as exc:
        raise ValueError(f"cannot open {here}: {exc}") from exc
    folders = []
    for child in children:
        # hidden folders stay hidden, like a file browser; a repo inside one is still reachable
        if child.name.startswith(".") or not child.is_dir():
            continue
        folders.append({"name": child.name, "path": str(child), "repo": (child / ".git").exists()})
    parent = str(here.parent) if here.parent != here else None
    return {
        "here": str(here),
        "parent": parent,
        "repo": (here / ".git").exists(),
        "folders": folders,
    }


def detect_default_branch(path: str) -> str:
    """development when there is one, else origin's HEAD, else the branch that is checked out"""
    for ref in ("refs/remotes/origin/development", "refs/heads/development"):
        found = subprocess.run(["git", "-C", path, "show-ref", "-q", "--verify", ref], timeout=5)
        if found.returncode == 0:
            return "development"
    for args in (
        ["symbolic-ref", "--short", "refs/remotes/origin/HEAD"],
        ["branch", "--show-current"],
    ):
        try:
            result = subprocess.run(
                ["git", "-C", path, *args], capture_output=True, text=True, timeout=5
            )
        except OSError as exc:
            raise ValueError(f"could not run git: {exc}") from exc
        name = result.stdout.strip()
        if result.returncode == 0 and name:
            return name.removeprefix("origin/")
    raise ValueError(f"no default branch found in {path}")


def look_at(path: str) -> dict:
    """what smortboard proposes for a picked repo; the person can change each of it"""
    top = Path(path).expanduser().resolve()
    if not (top / ".git").exists():
        raise ValueError(f"{top} is not a git repo")
    base = detect_default_branch(str(top))
    remote = f"origin/{base}"
    ref = remote if tracked_files(str(top), remote) else base
    found = detect_tests(str(top), ref)
    return {
        "path": str(top),
        "name": top.name.lower(),
        "base": base,
        "test_command": found.command if found.has_tests else None,
    }


def ready_base(path: str, base: str, create: bool = False) -> None:
    """the branch a project works from is there, or made now when the user said so"""
    try:
        git_bridge.base_ref(path, base)
    except git_bridge.NoBranch as missing:
        here = git_bridge.git(path, "show-ref", "-q", "--verify", f"refs/heads/{base}")
        missing.start = base if here.returncode == 0 else detect_default_branch(path)
        missing.push = git_bridge.has_remote(path)
        if not create:
            raise
        git_bridge.make_branch(path, base, missing.start)
        git_bridge.base_ref(path, base)
