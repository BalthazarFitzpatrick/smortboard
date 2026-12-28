"""the vm image a session starts from: claude code and codex side by side, no credential in it

sbx ships one image per lab and a session mixes labs, so codex is copied into the claude image and
saved as a template (steps measured in docs/spikes/s9-sbx-basics.md)
"""

import subprocess
import tempfile
from collections.abc import Callable
from pathlib import Path

from smortboard.engine.vm import SbxDriver, VmError, VmSpec

TEMPLATE = "smortboard-card:v2"
_LINK = (
    "mkdir -p ~/.local/bin && f=$(find ~/.codex/packages -name codex -type f -perm -u+x | head -1)"
    ' && [ -n "$f" ] && ln -sf "$f" ~/.local/bin/codex && codex --version && claude --version'
)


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
            driver.stop(claude)
            say(f"saving {TEMPLATE}")
            driver.call("template", "save", claude, TEMPLATE)
        finally:
            made = {vm.name for vm in driver.list()}
            for name in {claude, codex} & made:
                driver.remove(name)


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
