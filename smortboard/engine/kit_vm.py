"""brings the kit into one session's vm, and keeps it there as the files change"""

import base64
import contextlib
import hashlib
import io
import json
import re
import secrets
import subprocess
import tarfile
import threading
import time
from collections.abc import Callable
from pathlib import Path
from typing import Any

from smortboard import skills
from smortboard.engine import kit_hook
from smortboard.engine.credentials import helper_command
from smortboard.engine.vm import SecretSpec, VmDriver
from smortboard.kit import CODEGRAPH, Kit, Server, secret_file
from smortboard.labs.base import TurnKit

# one skill with its files; more than this is a data set
SKILL_BYTES = 5_000_000
INDEX_SECONDS = 300
_SKIPPED_FOLDERS = {".git", "node_modules", "__pycache__", ".venv"}
_SECRET_NAME = re.compile(
    r"^\.env|\.(env|key|pem|p12|pfx)$|^(credentials|secrets?|token|auth)\b|^id_(rsa|ed25519)|"
    r"^\.(netrc|npmrc|pypirc|git-credentials)$|(credential|secret|token)s?[^.]*\.(json|ya?ml|toml|ini|txt)$",
    re.IGNORECASE,
)
_SECRET_TEXT = re.compile(
    rb"-----BEGIN [A-Z ]*PRIVATE KEY|\bsk-[A-Za-z0-9_-]{24}|\bgh[pousr]_[A-Za-z0-9]{30}|"
    rb"\bgithub_pat_\w{30}|\bxox[abprs]-[\w-]{20}|\bAKIA[A-Z0-9]{16}\b|"
    rb"\bAIza[\w-]{35}|_authToken\s*=\s*[^\s$]{16}"
)
# in one step: another agent's tool may read the file at this very moment
_PUT = 'mkdir -p "$(dirname "$1")" && t=$(mktemp "$1.XXXXXX") && cat > "$t" && mv "$t" "$1"'
# a server that did not start may have been without a network, or without its right key
TRY_AGAIN_SECONDS = 600
_UNPACK = (
    'k="$HOME/.smortboard/kit"; rm -rf "$k/.claude/skills"; mkdir -p "$k/.claude/skills" '
    '"$HOME/.agents/skills"; base64 -d | tar -xf - -C "$k/.claude/skills" || exit 1; '
    # only what an earlier kit put there goes away
    'for old in $(cat "$k/given" 2>/dev/null); do rm -rf "$HOME/.agents/skills/$old"; done; '
    'ls "$k/.claude/skills" > "$k/given"; '
    'cp -R "$k/.claude/skills/." "$HOME/.agents/skills/"'
)
# the first copy of an index saves building it again; only the main copy is ever built from nothing
_INDEX = (
    'if [ ! -d .codegraph ] && [ -d "$1/.codegraph" ]; then cp -R "$1/.codegraph" .; fi; '
    "if [ -d .codegraph ]; then codegraph sync; else codegraph init --local-only; fi "
    # a broken index would fail for good, and be copied to the others
    "|| { rm -rf .codegraph; exit 1; }"
)
_PLUGIN = json.dumps(
    {"name": "smortboard", "version": "1.0.0", "type": "module", "main": "index.js"}
)
_NO_TELEMETRY = {"CODEGRAPH_TELEMETRY": "0", "DO_NOT_TRACK": "1"}


def pack(folder: Path, name: str) -> tuple[list[tuple[str, bytes]], list[str]]:
    """a skill's files, and which were left out because they look like a credential"""
    found, skipped, size, home = [], [], 0, folder.resolve()
    for path in sorted(folder.rglob("*")):
        inside = path.relative_to(folder)
        if _SKIPPED_FOLDERS & set(inside.parts) or not path.is_file():
            continue
        # a link must not carry some other file of this computer into the vm
        if not path.resolve().is_relative_to(home):
            skipped.append(f"{name}/{inside.as_posix()}")
            continue
        data = path.read_bytes()
        if _SECRET_NAME.search(path.name) or _SECRET_TEXT.search(data):
            skipped.append(f"{name}/{inside.as_posix()}")
            continue
        size += len(data)
        if size > SKILL_BYTES:
            return [], [f"{name}, which is larger than {SKILL_BYTES // 1_000_000} mb"]
        found.append((f"{name}/{inside.as_posix()}", data))
    return found, skipped


def _tar(files: list[tuple[str, bytes]]) -> str:
    buffer = io.BytesIO()
    with tarfile.open(fileobj=buffer, mode="w") as tar:
        for name, data in files:
            info = tarfile.TarInfo(name)
            info.size, info.mode = len(data), 0o755 if data.startswith(b"#!") else 0o644
            tar.addfile(info, io.BytesIO(data))
    return base64.b64encode(buffer.getvalue()).decode()


class KitVm:
    """state is a dict the room keeps, so a restart does not send everything again"""

    def __init__(
        self, driver: VmDriver, vm: str, workdir: str, state: dict[str, Any],
        save: Callable[[dict[str, Any]], None], note: Callable[[str], None],
    ) -> None:  # fmt: skip
        self.driver, self.vm, self.workdir = driver, vm, workdir
        self.state, self.save, self.note = dict(state), save, note
        self._lock = threading.Lock()
        self._indexing = threading.Lock()
        self._home = ""

    def _keep(self, **values: Any) -> None:
        self.state.update(values)
        self.save(self.state)

    def _sh(self, script: str, *args: str, **opts: Any):
        return self.driver.exec(self.vm, ["sh", "-c", script, "sh", *args], **opts)

    def ready(
        self, kit: Kit, project: str, agent_id: str, stage: str, folder: str, codex_home: str = ""
    ) -> TurnKit:
        """everything in place for one turn of one agent"""
        with self._lock:
            if not self._home:
                self._home = self._sh('printf %s "$HOME"', check=True).stdout
            self._problems(kit)
            self._send_skills(kit, project)
            servers = self._start(kit.servers)
        root = f"{self._home}/.smortboard/kit"
        if any(server["name"] == CODEGRAPH for server in servers) and not self._index(folder):
            servers = [server for server in servers if server["name"] != CODEGRAPH]
        rules = kit.rules(stage)
        if rules:
            self._put(f"{root}/{agent_id}.json", json.dumps(rules))
            self._put(f"{root}/{agent_id}.count", "")
            command = f"python3 {root}/hook.py"
            row = [{"matcher": "", "hooks": [{"type": "command", "command": command}]}]
            settings = json.dumps({"hooks": {"PreToolUse": row, "PostToolUse": row}})
            self._put(f"{root}/settings.json", settings)
            if codex_home:
                self._put(f"{codex_home}/hooks.json", settings)
            # opencode takes no command as a hook, only a plugin in a folder of its own
            self._put(f"{root}/opencode/package.json", _PLUGIN)
            plugin = Path(kit_hook.__file__).with_name("kit_plugin.js")
            self._put(f"{root}/opencode/index.js", plugin.read_text(encoding="utf-8"))
        return TurnKit(root, tuple(servers), bool(rules))

    def _put(self, path: str, text: str) -> None:
        self._sh(_PUT, path, input=text, check=True)

    def _problems(self, kit: Kit) -> None:
        if kit.problems != self.state.get("problems", []):
            for line in kit.problems:
                self.note(line)
            self._keep(problems=kit.problems)

    def _send_skills(self, kit: Kit, project: str) -> None:
        folders = [(s["name"], skills.folder(project, s["name"])) for s in kit.skills]
        folders = [(name, path) for name, path in folders if path]
        script = Path(kit_hook.__file__).read_text(encoding="utf-8")
        mark = [script, *(kit_mark(name, path) for name, path in folders)]
        mark = hashlib.sha256(json.dumps(mark).encode()).hexdigest()
        if self.state.get("skills") == mark:
            return
        files, skipped = [], []
        for name, path in folders:
            found, left = pack(path, name)
            files += found
            skipped += left
        self._put(f"{self._home}/.smortboard/kit/hook.py", script)
        self._sh(_UNPACK, input=_tar(files), check=True)
        if skipped:
            some = ", ".join(skipped[:5]) + (" and more" if len(skipped) > 5 else "")
            self.note(f"left out of the skills, it looks like a credential or does not fit: {some}")
        self._keep(skills=mark)

    def _start(self, servers: list[Server]) -> list[dict[str, Any]]:
        """codex says nothing about a server that does not start, so each is tried first (s16)"""
        rows = [row for server in servers if (row := self._row(server))]
        keys = [secret_file(server.secret) for server in servers if server.secret]
        # a corrected key is worth a new try too
        times = [path.stat().st_mtime for path in keys if path.is_file()]
        mark = json.dumps([rows, times], sort_keys=True)
        before = self.state.get("broken", [])
        late = time.time() - self.state.get("tried_at", 0) > TRY_AGAIN_SECONDS
        if self.state.get("tried") != mark or (before and late):
            path, wrong = f"{self._home}/.smortboard/kit/hook.py", {}
            if rows:
                try:
                    done = self.driver.exec(
                        self.vm, ["python3", path, "probe"], input=json.dumps(rows),
                        workdir=self.workdir, timeout=120,
                    )  # fmt: skip
                    wrong = json.loads(done.stdout) if done.returncode == 0 else {}
                except subprocess.TimeoutExpired:
                    wrong = {row["name"]: "trying it took too long" for row in rows}
            for name, why in wrong.items():
                if name not in before:
                    self.note(f"the mcp server {name} does not start, so nobody has it: {why}")
            for name in before:
                if name not in wrong and name in {row["name"] for row in rows}:
                    self.note(f"the mcp server {name} starts now")
            self._keep(tried=mark, tried_at=time.time(), broken=sorted(wrong))
        return [row for row in rows if row["name"] not in self.state["broken"]]

    def _row(self, server: Server) -> dict[str, Any] | None:
        if not server.url:
            return {"name": server.name, "command": list(server.command), "env": server.env}
        headers = {}
        if server.secret:
            placeholder = self._secret(server)
            if not placeholder:
                return None
            headers["Authorization"] = f"Bearer {placeholder}"
        return {"name": server.name, "url": server.url, "headers": headers}

    def _secret(self, server: Server) -> str | None:
        """the vm gets a placeholder; sbx puts the value in on the way to this one host"""
        given = self.state.get("secrets", {})
        key = f"{server.secret}@{server.host}"
        if key in given:
            return given[key]
        path = secret_file(server.secret)
        if not path.is_file():
            if key not in self.state.get("missing", []):
                add = f"`smortboard secrets add {server.secret}`"
                self.note(f"the mcp server {server.name} needs a secret that is not there: {add}")
                self._keep(missing=[*self.state.get("missing", []), key])
            return None
        spec = SecretSpec(
            placeholder=f"sbx-cs-{secrets.token_hex(16)}",
            hosts=(server.host,),
            command=helper_command("oauth", path),
            open_hosts=True,
        )
        self.driver.set_secret(self.vm, spec)
        self._keep(secrets={**given, key: spec.placeholder})
        return spec.placeholder

    def _index(self, folder: str) -> bool:
        why = f"it took longer than {INDEX_SECONDS} seconds"
        # one at a time: a copy taken from an index that is still being written is broken
        with self._indexing, contextlib.suppress(subprocess.TimeoutExpired):
            if self.state.get("too_slow"):
                return False
            done = self._sh(
                _INDEX, self.workdir, workdir=folder, env=_NO_TELEMETRY, timeout=INDEX_SECONDS
            )
            if done.returncode == 0:
                return True
            why = (done.stderr or done.stdout).strip()[-200:]
        with self._lock:
            if not self.state.get("no_index"):
                self.note(f"codegraph cannot index this repo, so it is off here: {why}")
                self._keep(no_index=True, too_slow=why.startswith("it took longer"))
        return False


def kit_mark(name: str, folder: Path) -> list[Any]:
    """changes when a file of the skill does"""
    stats = [path.stat() for path in sorted(folder.rglob("*")) if path.is_file()]
    return [name, str(folder), len(stats), sum(s.st_size for s in stats),
            max((s.st_mtime_ns for s in stats), default=0)]  # fmt: skip
