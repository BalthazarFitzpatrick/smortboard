"""the kit: mcp servers, skills and hooks every agent of a session gets, whatever its lab

one file for all projects, one in the repo on top. a repo's file comes from whoever wrote the repo,
so it can never name a secret and its commands run only inside the container
"""

import hashlib
import json
import re
import shlex
import threading
import tomllib
from dataclasses import dataclass, field
from fnmatch import fnmatchcase
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

from smortboard import skills
from smortboard.paths import APP, config_base
from smortboard.store.api import Store

STAGES = ("plan", "build", "review")
CODEGRAPH = "codegraph"
_NAME = re.compile(r"[A-Za-z0-9_-]{1,40}")
_EVERY = re.compile(r"every (\d+) tools")
# what each moment can do. start and end run in smortboard, the others inside the lab's own hooks
_ACTIONS = {
    "turn start": ("say", "run"), "every": ("say",), "before tool": ("deny",),
    "after edit": ("run",), "turn end": ("need", "run"),
}  # fmt: skip
_BUILT_IN = {
    CODEGRAPH: {
        "command": ["codegraph", "serve", "--mcp"],
        "env": {"CODEGRAPH_TELEMETRY": "0", "DO_NOT_TRACK": "1"},
    }
}


_switching = threading.Lock()


class KitError(ValueError):
    """what is wrong with one entry, in words for the settings page"""


@dataclass(frozen=True)
class Server:
    name: str
    source: str
    command: tuple[str, ...] = ()
    env: dict[str, str] = field(default_factory=dict)
    url: str = ""
    secret: str = ""

    @property
    def host(self) -> str:
        return urlsplit(self.url).hostname or ""


@dataclass(frozen=True)
class Hook:
    source: str
    when: str
    action: str
    text: str
    match: str = ""
    stage: str = ""
    every: int = 0

    @property
    def key(self) -> str:
        parts = json.dumps([self.when, self.every, self.action, self.text, self.match, self.stage])
        return "hook:" + hashlib.sha256(parts.encode()).hexdigest()[:10]

    @property
    def inside(self) -> bool:
        return self.when not in ("turn start", "turn end")

    def about(self) -> str:
        when = f"every {self.every} tools" if self.every else self.when
        where = f" in {self.stage}" if self.stage else ""
        on = f" {self.match}" if self.match else ""
        return f"{when}{where}{on}: {self.action} {self.text}"


@dataclass
class Kit:
    servers: list[Server] = field(default_factory=list)
    skills: list[dict[str, str]] = field(default_factory=list)
    hooks: list[Hook] = field(default_factory=list)
    # keys that are off, and the ones among them that only the file can turn on again
    off: set[str] = field(default_factory=set)
    fixed: set[str] = field(default_factory=set)
    problems: list[str] = field(default_factory=list)

    def on(self) -> "Kit":
        return Kit(
            [s for s in self.servers if f"mcp:{s.name}" not in self.off],
            [s for s in self.skills if f"skill:{s['name']}" not in self.off],
            [h for h in self.hooks if h.key not in self.off],
            problems=self.problems,
        )

    def hooks_at(self, when: str, stage: str) -> list[Hook]:
        return [h for h in self.hooks if h.when == when and h.stage in ("", stage)]

    def rules(self, stage: str) -> list[dict[str, Any]]:
        """what the hook script in the container has to know for one turn"""
        rows = [h for h in self.hooks if h.inside and h.stage in ("", stage)]
        return [
            {"when": h.when, "every": h.every, "match": h.match, h.action: h.text} for h in rows
        ]


def user_file() -> Path:
    return config_base() / APP / "kit.toml"


def repo_file(project: str) -> Path:
    return Path(project) / ".smortboard" / "kit.toml"


def secret_file(name: str) -> Path:
    if not _NAME.fullmatch(name):
        raise KitError(f"{name} is not a name for a secret")
    return config_base() / APP / "secrets" / name


def used(pattern: str, tools: set[str]) -> bool:
    return any(fnmatchcase(tool, pattern) for tool in tools)


def can_use(pattern: str, servers: set[str]) -> bool:
    """no server, no tool: nobody can be asked for one that is off or did not start"""
    if not pattern.startswith("mcp__"):
        return True
    return any(fnmatchcase(name, pattern.split("__")[1]) for name in servers)


def load(project: str, store: Store) -> Kit:
    kit = Kit()
    servers = {name: _server(name, row, "built in") for name, row in _BUILT_IN.items()}
    for source, path in (("yours", user_file()), ("repo", repo_file(project))):
        _read(kit, servers, source, path, Path(project))
    kit.servers = list(servers.values())
    kit.skills = skills.listed(project)
    kit.fixed = set(kit.off)
    known = {f"mcp:{name}" for name in servers} | {f"skill:{s['name']}" for s in kit.skills}
    known |= {hook.key for hook in kit.hooks}
    kit.off |= known & set(json.loads(store.settings()["kit_off"]))
    return kit


def own_problems() -> list[str]:
    """what is wrong in the user's own file, without any project"""
    kit = Kit()
    _read(kit, {}, "yours", user_file(), Path())
    return kit.problems


def switch(store: Store, key: str, on: bool) -> None:
    """the page's switch, for every project. what a file turned off stays off"""
    with _switching:
        off = set(json.loads(store.settings()["kit_off"])) - {key}
        store.set_setting("kit_off", json.dumps(sorted(off if on else off | {key})))


def shown(kit: Kit) -> dict[str, Any]:
    def row(key: str, name: str, about: str, source: str) -> dict[str, Any]:
        on, fixed = key not in kit.off, key in kit.fixed
        return {
            "key": key, "name": name, "about": about, "source": source, "on": on, "fixed": fixed,
        }  # fmt: skip

    return {
        "file": str(user_file()),
        "problems": kit.problems,
        "servers": [
            row(f"mcp:{s.name}", s.name, s.url or shlex.join(s.command), s.source)
            for s in kit.servers
        ],
        "hooks": [row(h.key, h.when, h.about(), h.source) for h in kit.hooks],
        "skills": [row(f"skill:{s['name']}", s["name"], s["about"], "") for s in kit.skills],
    }


def _read(kit: Kit, servers: dict[str, Server], source: str, path: Path, project: Path) -> None:
    where = path if source == "yours" else ".smortboard/kit.toml"
    try:
        if source == "repo" and not path.resolve().is_relative_to(project.resolve()):
            raise KitError("it is a link out of the repo")
        data = tomllib.loads(path.read_text(encoding="utf-8"))
    except FileNotFoundError:
        return
    except (OSError, ValueError, RecursionError) as exc:
        kit.problems.append(f"{where} was not read: {exc}")
        return
    for key in data.keys() - {"mcp", "skills", "hook"}:
        kit.problems.append(f"{where}: there is no [{key}]")
    for key, kind, form in (("mcp", dict, "[mcp.name]"), ("skills", dict, "[skills]"),
                            ("hook", list, "[[hook]]")):  # fmt: skip
        if not isinstance(data.get(key, kind()), kind):
            kit.problems.append(f"{where}: {key} is not read, it is written {form}")
    # what the user turned off, a repo cannot turn on again
    settled = set(kit.off) if source == "repo" else set()
    for name, row in _table(data.get("mcp")).items():
        key = f"mcp:{name}"
        try:
            row = _table(row)
            if not isinstance(row.get("off", False), bool):
                raise KitError("off is true or false, without quotes")
            if set(row) - {"off"}:
                servers[name] = _server(name, row, source)
            if row.get("off"):
                kit.off.add(key)
            elif key not in settled:
                kit.off.discard(key)
        except (ValueError, TypeError) as exc:
            kit.problems.append(f"{where}: mcp {name} is left out: {exc}")
    for extra in _table(data.get("skills")).keys() - {"off"}:
        kit.problems.append(f"{where}: [skills] has only off, not {extra}")
    off = _table(data.get("skills")).get("off")
    if off is not None and not isinstance(off, list):
        kit.problems.append(f'{where}: off in [skills] is a list, such as ["{off}"]')
    kit.off |= {f"skill:{name}" for name in off} if isinstance(off, list) else set()
    rows = data.get("hook")
    for number, row in enumerate(rows if isinstance(rows, list) else [], start=1):
        try:
            kit.hooks.append(_hook(_table(row), source))
        except (ValueError, TypeError) as exc:
            kit.problems.append(f"{where}: hook {number} is left out: {exc}")


def _table(value: Any) -> dict[str, Any]:
    return value if isinstance(value, dict) else {}


def _server(name: str, row: dict[str, Any], source: str) -> Server:
    if not _NAME.fullmatch(name):
        raise KitError("a name has letters, digits, - and _")
    if extra := set(row) - {"command", "args", "env", "url", "secret", "off"}:
        raise KitError(f"it cannot have {', '.join(sorted(extra))}")
    command, url, secret = row.get("command"), row.get("url", ""), row.get("secret", "")
    if bool(command) == bool(url):
        raise KitError("it needs a command or a url, one of them")
    if secret and source == "repo":
        raise KitError("a repo cannot ask for a secret. put this server into your own kit")
    if secret and not str(url).startswith("https://"):
        raise KitError("a secret goes only to an https url")
    if url and not str(url).startswith(("https://", "http://")):
        raise KitError("its url has to start with https://")
    if secret:
        secret_file(str(secret))
    for key, value in (("command", command or ""), ("args", row.get("args", []))):
        texts = isinstance(value, list) and all(isinstance(word, str) for word in value)
        if not texts and (key == "args" or not isinstance(value, str)):
            raise KitError(f"{key} is a list of texts" + ("" if key == "args" else ", or one text"))
    words = shlex.split(command) if isinstance(command, str) else list(command or [])
    if not url and not words:
        raise KitError("its command is empty")
    env = {str(key): str(value) for key, value in _table(row.get("env")).items()}
    args = [str(word) for word in [*words, *row.get("args", [])]]
    return Server(name, source, tuple(args), env, str(url), str(secret))


def _hook(row: dict[str, Any], source: str) -> Hook:
    when, every = str(row.get("when", "")), 0
    if found := _EVERY.fullmatch(when):
        when, every = "every", int(found.group(1))
        if every < 1:
            raise KitError("every 0 tools is never")
    if when not in _ACTIONS:
        raise KitError(
            'when is "turn start", "every 25 tools", "before tool", "after edit" or "turn end"'
        )
    actions = [key for key in ("say", "run", "deny", "need") if key in row]
    if len(actions) != 1 or actions[0] not in _ACTIONS[when]:
        raise KitError(f"{when} takes one of {', '.join(_ACTIONS[when])}")
    if extra := set(row) - {"when", "match", "in", actions[0]}:
        raise KitError(f"it cannot have {', '.join(sorted(extra))}")
    stage, match = str(row.get("in", "")), str(row.get("match", ""))
    if stage and stage not in STAGES:
        raise KitError(f"in is one of {', '.join(STAGES)}")
    if when == "before tool" and not match:
        raise KitError('it needs a match, such as "Bash: git push*"')
    return Hook(source, when, actions[0], str(row[actions[0]]), match, stage, every)
