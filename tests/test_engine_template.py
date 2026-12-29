import subprocess

import pytest

from smortboard.engine import template
from smortboard.engine.vm import VmError


class Machine:
    def __init__(self, cpu: str) -> None:
        self.cpu, self.calls = cpu, []

    def exec(self, name, argv, **opts):
        self.calls.append(argv)
        out = self.cpu if argv[0] == "uname" else "done"
        return subprocess.CompletedProcess(argv, 0, out + "\n", "")


@pytest.mark.parametrize(("cpu", "named"), [("aarch64", "arm64"), ("x86_64", "x64")])
def test_the_tools_are_pinned_for_the_cpu(cpu, named):
    machine = Machine(cpu)
    assert template.add_tools(machine, "vm") == "done"
    fetched = {argv[4]: argv[4:] for argv in machine.calls if len(argv) > 4}
    hosts = sorted(url.split("/")[2] for url in fetched)
    assert hosts == ["github.com", "github.com", "nodejs.org", "static.rust-lang.org"]
    # rust cannot link without one
    assert any(template._COMPILER in argv for argv in machine.calls)
    for url, checksum, *_folder in fetched.values():
        assert (f"linux-{named}" in url or f"{cpu}-unknown-linux" in url) and len(checksum) == 64


def test_an_unknown_cpu_is_said():
    with pytest.raises(VmError, match="riscv64"):
        template.add_tools(Machine("riscv64"), "vm")
