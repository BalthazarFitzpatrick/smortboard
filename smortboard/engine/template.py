"""the vm image a session starts from: claude code and codex side by side, no credential in it

sbx ships one image per lab and a session mixes labs, so codex is copied into the claude image and
saved as a template (steps measured in docs/spikes/s9-sbx-basics.md). node and codegraph go in as
pinned downloads, checked against the sums below
"""

import subprocess
import tempfile
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

from smortboard.engine.vm import SbxDriver, VmError, VmSpec

TEMPLATE = "smortboard-card:v2"
_LINK = (
    "mkdir -p ~/.local/bin && f=$(find ~/.codex/packages -name codex -type f -perm -u+x | head -1)"
    ' && [ -n "$f" ] && ln -sf "$f" ~/.local/bin/codex && codex --version && claude --version'
)

_NODE, _GRAPH = "24.24.0", "1.6.7"
# by what `uname -m` says: node's name for the cpu, then the sums of both archives
_SUMS = {
    "aarch64": (
        "arm64",
        "b6f6681e3560e4d61ffbcd6686e25640624276f4b6b28015647bbeee0fb9a5a8",
        "bc1628a1c1aed58db08976fcbf7f297c9a166b6a112c09ca08c588549c4e4dec",
    ),
    "x86_64": (
        "x64",
        "dde10a3a9dc4b3a942ecd0aef322dd9ed3ad869eebe7988cfba8101efd6ea937",
        "55910bef8053997c5ffd0224e87d6543a498f0ad7ac320458fb33df662217a16",
    ),
}
# $1 is an address, $2 its sha256, $3 the folder it is unpacked into
_FETCH = (
    'f=$(mktemp) && curl -fsSL --retry 3 "$1" -o "$f" && echo "$2  $f" | sha256sum -c --quiet - && '
    'sudo -n mkdir -p "$3" && sudo -n tar -xzf "$f" -C "$3" --strip-components=1 --no-same-owner; '
    'code=$?; rm -f "$f"; exit $code'
)
_GRAPH_HOME = "/opt/codegraph"


def exists(driver: SbxDriver) -> bool:
    name, tag = TEMPLATE.split(":")
    try:
        listed = driver.call("template", "ls").stdout
    except (VmError, OSError):
        return False
    rows = [line.split() for line in listed.splitlines()]
    return any(len(row) > 1 and row[0].endswith(name) and row[1] == tag for row in rows)


def build(driver: SbxDriver, say: Callable[[str], None] = print) -> None:
    claude, codex = "sb-template-claude", "sb-template-codex"
    with tempfile.TemporaryDirectory() as folder:
        try:
            for name, agent in ((claude, "claude"), (codex, "codex")):
                say(f"starting the {agent} image")
                driver.create(VmSpec(name=name, workspace=Path(folder), agent=agent, clone=False))
            say("copying codex into the claude image")
            _pipe(driver, codex, claude)
            say(driver.exec(claude, ["sh", "-c", _LINK], check=True).stdout.strip())
            say("adding node and codegraph")
            say(add_tools(driver, claude))
            driver.stop(claude)
            say(f"saving {TEMPLATE}")
            driver.call("template", "save", claude, TEMPLATE)
        finally:
            made = {vm.name for vm in driver.list()}
            for name in {claude, codex} & made:
                driver.remove(name)


def add_tools(driver: SbxDriver, vm: str) -> str:
    machine = driver.exec(vm, ["uname", "-m"], check=True).stdout.strip()
    if machine not in _SUMS:
        raise VmError(["sbx", "template"], 1, f"no node or codegraph for a {machine} cpu")
    cpu, node_sum, graph_sum = _SUMS[machine]
    node = f"https://nodejs.org/dist/v{_NODE}/node-v{_NODE}-linux-{cpu}.tar.gz"
    graph = "https://github.com/colbymchenry/codegraph/releases/download/"
    graph += f"v{_GRAPH}/codegraph-linux-{cpu}.tar.gz"
    wanted = ((node, node_sum, "/usr/local"), (graph, graph_sum, _GRAPH_HOME))
    with ThreadPoolExecutor() as pool:
        list(pool.map(lambda row: driver.exec(vm, ["sh", "-c", _FETCH, "sh", *row], check=True),
                      wanted))  # fmt: skip
    link = f"sudo -n ln -sf {_GRAPH_HOME}/bin/codegraph /usr/local/bin/codegraph"
    show = 'echo "node $(node --version), npm $(npm --version), codegraph $(codegraph --version)"'
    return driver.exec(vm, ["sh", "-ec", f"{link}; {show}"], check=True).stdout.strip()


def _pipe(driver: SbxDriver, source: str, target: str) -> None:
    """420 mb straight from one vm into the other, never on the host's disk"""
    pack = ["tar", "-C", "/home/agent", "-cf", "-", ".codex/packages"]
    reader = driver.open(source, pack)
    reader.stdin.close()
    writer = subprocess.run(
        driver.exec_argv(target, ["tar", "-C", "/home/agent", "-xf", "-"], interactive=True),
        stdin=reader.stdout,
        capture_output=True,
    )
    reader.stdout.close()
    if reader.wait() != 0 or writer.returncode != 0:
        raise VmError(["sbx", "copy"], writer.returncode, writer.stderr.decode(errors="replace"))
