"""a vm driver with no vm: tmux sessions are a set, the hold and the relay are local processes"""

import json
import subprocess
import sys
from pathlib import Path

from smortboard.engine.credentials import Delivery
from smortboard.engine.session import RELAY_PATH
from smortboard.engine.vm import SecretSpec, VmError, VmInfo

ECHO = Path(__file__).parent / "echo_relay.py"


def fake_deliver(lab: str, profile: str) -> Delivery:
    secret = SecretSpec(placeholder="sbx-cs-test", hosts=("api.example",), command=("true",))
    return Delivery(lab=lab, profile=profile, secret=secret)


class FakeVmDriver:
    def __init__(self, hold_lines: list[dict] | None = None, fail_create: str | None = None):
        self.hold_lines = hold_lines or []
        self.fail_create = fail_create
        self.vms: dict[str, set[str]] = {}
        self.calls: list[tuple] = []
        self.procs: list[subprocess.Popen] = []

    def create(self, spec, secrets=()):
        self.calls.append(("create", spec.name, len(secrets)))
        if self.fail_create:
            raise VmError(["sbx", "create"], 1, self.fail_create)
        self.vms[spec.name] = set()

    def exec(self, name, argv, input=None, check=False, **opts):
        self.calls.append(("exec", name, list(argv)))
        out, code = "", 0
        tmux = self.vms.setdefault(name, set())
        if argv[:2] == ["sh", "-c"] and "WORKSPACE_DIR" in argv[2]:
            out = "/work\n"
        elif argv[0] == "tmux" and argv[1] == "new-session":
            tmux.add(argv[argv.index("-s") + 1])
        elif argv[0] == "tmux" and argv[1] == "has-session":
            code = 0 if argv[-1] in tmux else 1
        elif argv[0] == "tmux" and argv[1] == "kill-session":
            tmux.discard(argv[-1])
        return subprocess.CompletedProcess(argv, code, out, "")

    def open(self, name, argv, **opts):
        self.calls.append(("open", name, list(argv)))
        if RELAY_PATH in argv:
            cmd = [sys.executable, str(ECHO), argv[-1]]
        else:
            lines = "".join(json.dumps(line) + "\n" for line in self.hold_lines)
            script = f"import sys;sys.stdout.write({lines!r});sys.stdout.flush();sys.stdin.read()"
            cmd = [sys.executable, "-c", script]
        proc = subprocess.Popen(cmd, stdin=subprocess.PIPE, stdout=subprocess.PIPE)
        self.procs.append(proc)
        return proc

    def remove(self, name):
        self.calls.append(("remove", name))
        if name not in self.vms:
            raise VmError(["sbx", "rm"], 1, f"sandbox {name} not found")
        del self.vms[name]

    def list(self):
        return [VmInfo(name=name, status="running", raw={}) for name in self.vms]

    def stop_all(self):
        for proc in self.procs:
            if proc.poll() is None:
                proc.kill()
                proc.wait()
