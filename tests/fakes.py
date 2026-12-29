"""a vm that is a folder on this machine, and agents that say what a test tells them to"""

import os
import shutil
import subprocess
from pathlib import Path

from smortboard.engine import credentials
from smortboard.engine.vm import SecretSpec, VmInfo


def git(repo, *args: str) -> str:
    ident = ["-c", "user.name=t", "-c", "user.email=t@t"]
    done = subprocess.run(
        ["git", "-C", str(repo), *ident, *args], capture_output=True, text=True, check=True
    )
    return done.stdout.strip()


def make_repo(path: Path, files: dict[str, str] | None = None) -> Path:
    path.mkdir(parents=True)
    git(path, "init", "-q", "-b", "development")
    git(path, "config", "user.name", "someone")
    git(path, "config", "user.email", "someone@example.com")
    for name, text in (files or {"readme.md": "hello\n"}).items():
        (path / name).parent.mkdir(parents=True, exist_ok=True)
        (path / name).write_text(text)
    git(path, "add", "-A")
    git(path, "commit", "-q", "-m", "first")
    return path


class FolderDriver:
    """the same seam as SbxDriver; a clone in a folder stands in for the vm's own copy"""

    def __init__(self, root: Path, path: str | None = None) -> None:
        self.root, self.vms, self.secrets, self.sources = root, {}, {}, {}
        self.path = path or os.environ["PATH"]

    def create(self, spec, secrets=()) -> None:
        home = self.root / spec.name
        home.mkdir(parents=True)
        subprocess.run(["git", "clone", "-q", str(spec.workspace), str(home / "repo")], check=True)
        remote = f"sandbox-{spec.name}"
        subprocess.run(["git", "-C", str(spec.workspace), "remote", "remove", remote], check=False)
        git(spec.workspace, "remote", "add", remote, str(home / "repo"))
        # as in a real one: the clone gets the remote of the host's repo, and no login for it
        if "origin" in git(spec.workspace, "remote").split():
            git(home / "repo", "remote", "set-url", "origin", str(self.root / "needs-a-login"))
        self.sources[spec.name] = str(spec.workspace)
        self.vms[spec.name] = home
        self.secrets[spec.name] = list(secrets)

    def _opts(self, name, env=None, workdir=None):
        home = self.vms[name]
        merged = {"HOME": str(home), "PATH": self.path, "WORKSPACE_DIR": str(home / "repo")}
        return {"env": {**merged, **(env or {})}, "cwd": workdir or home}

    def exec(self, name, argv, input=None, timeout=None, check=False, **opts):
        return subprocess.run(
            list(argv), input=input, capture_output=True, encoding="utf-8", errors="replace", timeout=timeout,
            check=check, **self._opts(name, **opts),
        )  # fmt: skip

    def open(self, name, argv, stderr=subprocess.PIPE, **opts):
        pipe = subprocess.PIPE
        return subprocess.Popen(
            list(argv), stdin=pipe, stdout=pipe, stderr=stderr, **self._opts(name, **opts)
        )

    def list(self):
        return [VmInfo(name, "running", {}) for name in self.vms]

    def source(self, name) -> str:
        return self.sources[name]

    def remove(self, name) -> None:
        home = self.vms.pop(name)
        for path in home.rglob("*"):
            # git keeps its objects read only, and windows does not delete those
            if path.is_file() and not path.is_symlink():
                path.chmod(0o600)
        shutil.rmtree(home)

    def set_secret(self, name, secret) -> None:
        self.secrets[name].append(secret)


def deliver(lab: str, name: str) -> credentials.Delivery:
    secret = SecretSpec(placeholder=f"placeholder-{lab}-{name}", hosts=("x",), command=("true",))
    return credentials.Delivery(lab, name, secret, {"ACCOUNT": name})


class Script:
    """stands in for TurnRunner: answer(agent, task, workdir) gives the reply for a turn"""

    def __init__(self, answer) -> None:
        self.answer, self.turns = answer, []

    def __call__(self, store, driver) -> "Script":
        self.store, self.driver = store, driver
        return self

    def run(
        self,
        session,
        agent,
        task,
        schema,
        workdir,
        env,
        check=None,
        on_step=None,
        blind=False,
        **kit,
    ):
        self.turns.append((agent["name"], task, blind, env))
        reply = self.answer(agent, task, workdir)
        wrong = check(reply) if check else None
        assert wrong is None, f"{agent['name']}: {wrong}"
        return reply

    def stop(self, vm, agent_id) -> bool:
        return False
