"""vm runtime: every sbx call the engine makes goes through this one driver

argv shapes follow sbx v0.55 and were run live in spikes s9-s14 (docs/spikes)
"""

# the classes below define a list method, which would shadow list[...] in their annotations
from __future__ import annotations

import contextlib
import json
import os
import re
import shlex
import shutil
import subprocess
from collections.abc import Callable, Sequence
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Protocol

# sbx exits 125 when it could not run the command at all, e.g. no such sandbox
SBX_FAILED = 125
# "Added rule <uuid> to policy local (scope: sandbox:<name>): ..."
RULE_ID = re.compile(r"Added rule ([0-9a-f-]{36})")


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
    # "shell" is sbx's agent-less sandbox; the engine starts each turn itself
    agent: str = "shell"
    template: str | None = None
    # a private clone inside the vm, reachable from the host as the git remote sandbox-<name>
    clone: bool = True
    cpus: int = 0
    memory: str | None = None
    env: dict[str, str] = field(default_factory=dict)


@dataclass(frozen=True)
class SecretSpec:
    """a credential the proxy puts into requests; the vm only ever sees the placeholder (s10)"""

    placeholder: str
    hosts: tuple[str, ...]
    # runs on the host whenever sbx resolves the secret; prints the real value to stdout
    command: tuple[str, ...]
    header: str = "Authorization"
    # an env var the vm gets, set to the placeholder at create
    env: str | None = None
    refresh: str = "30m"
    # a vm reaches only well known hosts by itself; true opens these for the one vm
    open_hosts: bool = False


@dataclass(frozen=True)
class VmInfo:
    name: str
    status: str
    raw: dict[str, Any]


class VmDriver(Protocol):
    def create(self, spec: VmSpec, secrets: Sequence[SecretSpec] = ()) -> None: ...
    def exec(self, name: str, argv: Sequence[str], **opts: Any) -> subprocess.CompletedProcess: ...
    def open(self, name: str, argv: Sequence[str], **opts: Any) -> subprocess.Popen: ...
    def start(self, name: str) -> None: ...
    def stop(self, name: str) -> None: ...
    def remove(self, name: str) -> None: ...
    def list(self) -> list[VmInfo]: ...
    def source(self, name: str) -> str: ...
    def allow(self, name: str, hosts: Sequence[str]) -> list[str]: ...
    def deny(self, name: str, hosts: Sequence[str]) -> list[str]: ...
    def remove_rule(self, name: str, rule_id: str) -> None: ...
    def blocked(self, name: str) -> list[dict[str, Any]]: ...
    def set_secret(self, name: str, secret: SecretSpec) -> None: ...
    def remove_secret(self, name: str, placeholder: str) -> None: ...


# where a --clone sandbox finds the host's repo, read only
SOURCE = "/run/sandbox/source"

# a repo may hold files in any encoding, and their diff must not break a card
_TEXT = {"encoding": "utf-8", "errors": "replace"}


def sbx_available(cli: str = "sbx") -> bool:
    return shutil.which(cli) is not None


def shell_command(argv: Sequence[str]) -> str:
    """sbx runs a secret's --command through a shell; quote it for the host's own"""
    if os.name == "nt":
        # unverified: how sbx on windows runs a command secret
        return subprocess.list2cmdline(list(argv))
    return shlex.join(argv)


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
        result = self._run(argv, capture_output=True, env=self._env, **_TEXT, **kwargs)
        if result.returncode != 0:
            raise VmError(argv, result.returncode, result.stderr or "")
        return result

    def call(self, verb: str, *rest: str) -> subprocess.CompletedProcess:
        """a verb that takes its own subcommand, such as template"""
        return self._call([self.cli, verb, rest[0], "--no-input", *rest[1:]])

    def create(self, spec: VmSpec, secrets: Sequence[SecretSpec] = ()) -> None:
        """secrets go in first: sbx sets their env vars at create, and only then (s10)"""
        registered: list[SecretSpec] = []
        try:
            for secret in secrets:
                self._register(spec.name, secret)
                registered.append(secret)
            self._create(spec)
        except VmError:
            # a later vm reusing this name would inherit them; the create error is the one to raise
            for secret in registered:
                with contextlib.suppress(VmError):
                    self.remove_secret(spec.name, secret.placeholder)
            raise
        for secret in secrets:
            if secret.open_hosts:
                # refused by a company's policy: only the agents on this account cannot work then
                with contextlib.suppress(VmError):
                    self.allow(spec.name, secret.hosts)

    def _create(self, spec: VmSpec) -> None:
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

    def exec_argv(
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
        full = self.exec_argv(name, argv, interactive=input is not None, **opts)
        result = self._run(
            full, input=input, capture_output=True, env=self._env, timeout=timeout, **_TEXT
        )
        if result.returncode == SBX_FAILED or (check and result.returncode != 0):
            raise VmError(full, result.returncode, result.stderr or "")
        return result

    def open(
        self, name: str, argv: Sequence[str], stderr: Any = subprocess.PIPE, **opts: Any
    ) -> subprocess.Popen:
        """a live byte pipe into the vm: a turn's prompt goes in, its events come out"""
        full = self.exec_argv(name, argv, interactive=True, **opts)
        return self._popen(
            full,
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=stderr,
            env=self._env,
        )

    def start(self, name: str) -> None:
        # sbx has no start verb; exec starts a stopped sandbox first
        self.exec(name, ["true"], check=True)

    def stop(self, name: str) -> None:
        self._call(self._argv("stop", name))

    def remove(self, name: str) -> None:
        self._call(self._argv("rm", "--force", name))

    def source(self, name: str) -> str:
        return SOURCE

    def list(self) -> list[VmInfo]:
        result = self._call(self._argv("ls", "--json"))
        return parse_ls(result.stdout)

    def allow(self, name: str, hosts: Sequence[str]) -> list[str]:
        """widens one vm past the global policy; returns the rule ids for remove_rule"""
        return self._policy("allow", name, hosts)

    def deny(self, name: str, hosts: Sequence[str]) -> list[str]:
        """a deny beats any allow, so it narrows by name; it cannot make an allowlist (s14)"""
        return self._policy("deny", name, hosts)

    def _policy(self, verb: str, name: str, hosts: Sequence[str]) -> list[str]:
        argv = self._argv("policy", verb, "network", "--sandbox", name, ",".join(hosts))
        return RULE_ID.findall(self._call(argv).stdout or "")

    def remove_rule(self, name: str, rule_id: str) -> None:
        self._call(
            self._argv("policy", "rm", "network", "--force", "--sandbox", name, "--id", rule_id)
        )

    def blocked(self, name: str) -> list[dict[str, Any]]:
        """what the proxy refused this vm: host, count, first_seen, last_seen, reason"""
        result = self._call(self._argv("policy", "log", name, "--json"))
        data = json.loads(result.stdout or "{}")
        return list(data.get("blocked") or []) if isinstance(data, dict) else []

    def set_secret(self, name: str, secret: SecretSpec) -> None:
        """for a vm that is there already"""
        self._register(name, secret)
        if secret.open_hosts:
            self.allow(name, secret.hosts)

    def _register(self, name: str, secret: SecretSpec) -> None:
        argv = self._argv("secret", "set-custom", "--sandbox", name)
        for host in secret.hosts:
            argv += ["--host", host]
        argv += ["--header", secret.header, "--placeholder", secret.placeholder]
        if secret.env:
            argv += ["--env", secret.env]
        argv += ["--refresh", secret.refresh, "--command", shell_command(secret.command)]
        self._call(argv)

    def remove_secret(self, name: str, placeholder: str) -> None:
        self._call(
            self._argv("secret", "rm", "--force", "--sandbox", name, "--placeholder", placeholder)
        )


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
