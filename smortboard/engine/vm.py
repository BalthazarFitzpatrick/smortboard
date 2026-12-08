"""vm runtime: every sbx call the engine makes goes through this one driver

argv shapes follow the sbx docs (v0.55); the ones marked s9 are confirmed by that spike, not yet
by a live run
"""

import json
import os
import shutil
import subprocess
from collections.abc import Callable, Sequence
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Protocol

# sbx exits 125 when it could not run the command at all, e.g. no such sandbox
SBX_FAILED = 125


class VmError(RuntimeError):
    def __init__(self, argv: Sequence[str], code: int, stderr: str) -> None:
        super().__init__(
            f"{argv[1] if len(argv) > 1 else argv[0]} failed ({code}): {stderr.strip()}"
        )
        self.argv = list(argv)
        self.code = code
        self.stderr = stderr


@dataclass(frozen=True)
class VmSpec:
    name: str
    workspace: Path
    # "shell" is sbx's agent-less sandbox; the engine starts the agent itself inside tmux
    agent: str = "shell"
    template: str | None = None
    # a private clone inside the vm, reachable from the host as the git remote sandbox-<name>
    clone: bool = True
    cpus: int = 0
    memory: str | None = None
    env: dict[str, str] = field(default_factory=dict)


@dataclass(frozen=True)
class VmInfo:
    name: str
    status: str
    raw: dict[str, Any]


class VmDriver(Protocol):
    def create(self, spec: VmSpec) -> None: ...
    def exec(self, name: str, argv: Sequence[str], **opts: Any) -> subprocess.CompletedProcess: ...
    def open(self, name: str, argv: Sequence[str], **opts: Any) -> subprocess.Popen: ...
    def start(self, name: str) -> None: ...
    def stop(self, name: str) -> None: ...
    def remove(self, name: str) -> None: ...
    def list(self) -> list[VmInfo]: ...
    def allow(self, name: str, hosts: Sequence[str]) -> None: ...
    def deny(self, name: str, hosts: Sequence[str]) -> None: ...


def sbx_available(cli: str = "sbx") -> bool:
    return shutil.which(cli) is not None


def git_remote(name: str) -> str:
    """the host-side remote sbx adds for a --clone sandbox"""
    return f"sandbox-{name}"


class SbxDriver:
    def __init__(
        self,
        cli: str = "sbx",
        run: Callable[..., subprocess.CompletedProcess] = subprocess.run,
        popen: Callable[..., subprocess.Popen] = subprocess.Popen,
    ) -> None:
        self.cli = cli
        self._run = run
        self._popen = popen
        # telemetry off for every call, whatever the saved sbx setting says
        self._env = {**os.environ, "SBX_NO_TELEMETRY": "1"}

    def _argv(self, verb: str, *rest: str) -> list[str]:
        # never prompt: a call that needs an answer fails and names the command instead
        return [self.cli, verb, "--no-input", *rest]

    def _call(self, argv: list[str], **kwargs: Any) -> subprocess.CompletedProcess:
        result = self._run(argv, capture_output=True, text=True, env=self._env, **kwargs)
        if result.returncode != 0:
            raise VmError(argv, result.returncode, result.stderr or "")
        return result

    def create(self, spec: VmSpec) -> None:
        argv = self._argv("create", "--name", spec.name)
        if spec.clone:
            argv.append("--clone")
        if spec.template:
            argv += ["--template", spec.template, "--pull", "never"]
        if spec.cpus:
            argv += ["--cpus", str(spec.cpus)]
        if spec.memory:
            argv += ["--memory", spec.memory]
        for key, value in spec.env.items():
            argv += ["--env", f"{key}={value}"]
        argv += [spec.agent, str(spec.workspace)]
        self._call(argv)

    def _exec_argv(
        self,
        name: str,
        argv: Sequence[str],
        interactive: bool = False,
        tty: bool = False,
        env: dict[str, str] | None = None,
        workdir: str | None = None,
        user: str | None = None,
    ) -> list[str]:
        out = self._argv("exec")
        if interactive:
            out.append("--interactive")
        if tty:
            out.append("--tty")
        for key, value in (env or {}).items():
            out += ["--env", f"{key}={value}"]
        if workdir:
            out += ["--workdir", workdir]
        if user:
            out += ["--user", user]
        return [*out, name, *argv]

    def exec(
        self,
        name: str,
        argv: Sequence[str],
        input: str | None = None,
        timeout: float | None = None,
        check: bool = False,
        **opts: Any,
    ) -> subprocess.CompletedProcess:
        """run to completion; a 125 is always raised, other exit codes only with check"""
        full = self._exec_argv(name, argv, interactive=input is not None, **opts)
        result = self._run(
            full, input=input, capture_output=True, text=True, env=self._env, timeout=timeout
        )
        if result.returncode == SBX_FAILED or (check and result.returncode != 0):
            raise VmError(full, result.returncode, result.stderr or "")
        return result

    def open(self, name: str, argv: Sequence[str], **opts: Any) -> subprocess.Popen:
        """a live byte pipe into the vm, for the relay and for headless stream-json"""
        full = self._exec_argv(name, argv, interactive=True, **opts)
        return self._popen(
            full,
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            env=self._env,
        )

    def start(self, name: str) -> None:
        # sbx has no start verb; exec starts a stopped sandbox first
        self.exec(name, ["true"], check=True)

    def stop(self, name: str) -> None:
        self._call(self._argv("stop", name))

    def remove(self, name: str) -> None:
        self._call(self._argv("rm", "--force", name))

    def list(self) -> list[VmInfo]:
        result = self._call(self._argv("ls", "--json"))
        return parse_ls(result.stdout)

    def allow(self, name: str, hosts: Sequence[str]) -> None:
        self._policy("allow", name, hosts)

    def deny(self, name: str, hosts: Sequence[str]) -> None:
        self._policy("deny", name, hosts)

    def _policy(self, verb: str, name: str, hosts: Sequence[str]) -> None:
        self._call(self._argv("policy", verb, "network", "--sandbox", name, ",".join(hosts)))


def parse_ls(text: str) -> list[VmInfo]:
    """sbx ls --json field names are undocumented; accept a bare list or a wrapping object (s9)"""
    data = json.loads(text or "[]")
    if isinstance(data, dict):
        data = next((value for value in data.values() if isinstance(value, list)), [])
    rows = []
    for item in data:
        lowered = {key.lower(): value for key, value in item.items()}
        name = lowered.get("name") or lowered.get("sandbox") or ""
        rows.append(VmInfo(name=name, status=str(lowered.get("status", "")), raw=item))
    return rows
