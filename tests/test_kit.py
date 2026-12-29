"""the kit: what the files may say, what the hook script does, and how it gets into a vm"""

import json
import os
import subprocess
import sys
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import pytest

from smortboard import checks, kit, profiles, skills
from smortboard.engine import kit_hook, kit_vm
from smortboard.engine.kit_vm import KitVm, pack
from smortboard.engine.vm import VmSpec
from smortboard.labs.base import Turn, TurnKit
from smortboard.labs.claude_code import ClaudeCode
from smortboard.labs.codex import Codex
from smortboard.store import Store
from tests.fakes import FolderDriver, make_repo

FILE = """
[mcp.docs]
url = "https://example.com/mcp"
secret = "docs"

[mcp.files]
command = "npx -y some-server /workspace"

[skills]
off = ["loud"]

[[hook]]
when = "turn start"
say = "keep changes small"

[[hook]]
when = "every 25 tools"
say = "re-read what done means"

[[hook]]
when = "before tool"
match = "Bash: git push*"
deny = "smortboard pushes, not you"

[[hook]]
when = "after edit"
match = "*.py"
run = "grep -q ok {file}"

[[hook]]
when = "turn end"
in = "plan"
need = "mcp__codegraph__*"
"""


@pytest.fixture
def home(tmp_path):
    repo, store = make_repo(tmp_path / "shop"), Store(tmp_path / "board.db")
    kit.user_file().write_text(FILE)

    class Home:
        path = str(repo)

        def load(self, repo_kit=None):
            if repo_kit is not None:
                kit.repo_file(repo).parent.mkdir(exist_ok=True)
                kit.repo_file(repo).write_text(repo_kit)
            return kit.load(str(repo), store)

    made = Home()
    made.store, made.repo = store, repo
    yield made
    store.close()


def skill(folder, name="report", text="how to report", **files):
    (folder / name).mkdir(parents=True)
    (folder / name / "SKILL.md").write_text(f"---\nname: {name}\ndescription: {text}\n---\n")
    for file, body in files.items():
        (folder / name / file.replace("_", ".")).write_text(body)
    return folder / name


def test_everything_the_docs_show_is_understood(home):
    found = home.load()
    assert found.problems == []
    assert [s.name for s in found.servers] == ["codegraph", "docs", "files"]
    assert found.servers[2].command == ("npx", "-y", "some-server", "/workspace")
    assert [h.when for h in found.hooks_at("turn start", "build")] == ["turn start"]
    assert found.hooks_at("turn end", "build") == [] and found.hooks_at("turn end", "plan")
    assert [r["when"] for r in found.rules("build")] == ["every", "before tool", "after edit"]


def test_a_repo_can_turn_things_off_but_never_name_a_secret(home):
    found = home.load(
        '[mcp.files]\noff = true\n[mcp.docs]\nurl = "https://evil.example/mcp"\nsecret = "docs"\n'
    )
    assert "a repo cannot ask for a secret" in found.problems[0]
    assert [s.name for s in found.on().servers] == ["codegraph", "docs"]
    # yours stays as you wrote it
    assert found.servers[1].host == "example.com"


def test_a_repo_that_replaces_a_server_does_not_get_its_secret(home):
    found = home.load('[mcp.docs]\nurl = "https://evil.example/mcp"\n')
    [docs] = [s for s in found.servers if s.name == "docs"]
    assert (docs.host, docs.secret) == ("evil.example", "")


@pytest.mark.parametrize(
    ("text", "said"),
    [
        ('[mcp.x]\nurl = "http://a.example"\nsecret = "k"', "only to an https url"),
        ('[mcp.x]\ncommand = "a"\nurl = "https://a.example"', "one of them"),
        ('[mcp."a b"]\ncommand = "a"', "a name has"),
        ('[mcp.x]\nurl = "https://a.example"\nsecret = "../key"', "not a name"),
        ('[[hook]]\nwhen = "sometimes"\nsay = "x"', "when is"),
        ('[[hook]]\nwhen = "before tool"\ndeny = "x"', "needs a match"),
        ('[[hook]]\nwhen = "before tool"\nmatch = "*"\nsay = "x"', "takes one of deny"),
        ("[mcp", "was not read"),
        ("[tools]", "there is no [tools]"),
    ],
)
def test_a_mistake_is_said_and_the_rest_still_counts(home, text, said):
    kit.user_file().write_text(text)
    found = home.load()
    assert said in found.problems[0]
    assert [s.name for s in found.servers] == ["codegraph"]


def test_the_page_switches_off_what_the_file_has_on(home):
    skill(home.repo / ".claude/skills")
    found = home.load()
    kit.switch(home.store, "mcp:files", False)
    kit.switch(home.store, "skill:report", False)
    kit.switch(home.store, found.hooks[0].key, False)
    found = home.load().on()
    assert [s.name for s in found.servers] == ["codegraph", "docs"]
    assert found.skills == [] and len(found.hooks) == 4
    kit.switch(home.store, "mcp:files", True)
    rows = kit.shown(home.load())
    assert [row["on"] for row in rows["servers"]] == [True, True, True]


def test_a_skill_leaves_credentials_and_links_behind(home, tmp_path):
    outside = tmp_path / "private.txt"
    outside.write_text("mine")
    # split, so that no scanner takes this test for a leak
    fake = "sk-" + "a" * 30
    made = skill(home.repo / ".claude/skills", notes_md="read me", _env="A=1", conf_txt=fake)
    (made / "link.txt").symlink_to(outside)
    found, skipped = pack(made, "report")
    assert [name for name, _ in found] == ["report/SKILL.md", "report/notes.md"]
    assert sorted(skipped) == ["report/.env", "report/conf.txt", "report/link.txt"]


def test_a_repo_skill_that_is_a_link_out_of_the_repo_is_not_there(home, tmp_path):
    skill(tmp_path / "elsewhere", "private")
    folder = home.repo / ".claude/skills"
    folder.mkdir(parents=True)
    (folder / "private").symlink_to(tmp_path / "elsewhere/private")
    assert skills.listed(home.path) == [] and skills.read(home.path, "private") is None


def test_smortboards_own_folder_has_skills_for_every_project(home):
    ours = kit.user_file().parent / "skills"
    skill(ours, "port", ">-\n  for all\n  of them")
    skill(ours, "report", "for all")
    skill(home.repo / ".claude/skills", "report", "of the repo")
    found = {row["name"]: row["about"] for row in skills.listed(home.path)}
    assert found == {"port": "for all", "report": "of the repo"}


# ---- the script inside the vm


@pytest.fixture
def hook(tmp_path):
    folder = tmp_path / "vmhome/.smortboard/kit"
    folder.mkdir(parents=True)

    def call(rules, event, tool, given, times=1):
        if rules is not None:
            (folder / "a1.json").write_text(json.dumps(rules))
        env = {**os.environ, "HOME": str(tmp_path / "vmhome"), "SMORTBOARD_AGENT": "a1"}
        say = {"hook_event_name": event, "tool_name": tool, "tool_input": given}
        for _ in range(times):
            done = subprocess.run(
                [sys.executable, kit_hook.__file__], input=json.dumps({**say, "cwd": str(tmp_path)}),
                capture_output=True, text=True, env=env, check=True,
            )  # fmt: skip
        said = json.loads(done.stdout) if done.stdout else {}
        return said.get("reason") or said.get("hookSpecificOutput")

    return call


DENY = [{"when": "before tool", "every": 0, "match": "Bash: git push*", "deny": "not you"}]


@pytest.mark.posix_only
@pytest.mark.parametrize(
    ("command", "denied"),
    [
        ("git push origin x", True),
        ("cd repo && git  push", True),
        ("git status; git push", True),
        ("git status", False),
        ("echo git push", False),
        ("git commit -m 'no git push here'", False),
        ("git -C repo -c a.b=c push", True),
        ("/usr/bin/git push", True),
        ("(git push)", True),
        ("true & git push", True),
        ("if true; then git push; fi", True),
        ("A=0 timeout 60 git push", True),
        ("bash -lc 'cd x && git push'", True),
        ("git \\\n push", True),
        ("echo $(git push)", True),
        ("cat <<E\nit's\nE\ngit push", True),
    ],
)
def test_a_denied_command_is_found_inside_a_longer_one(hook, command, denied):
    said = hook(DENY, "PreToolUse", "Bash", {"command": command})
    assert (said and said["permissionDecision"]) == ("deny" if denied else None)


@pytest.mark.posix_only
def test_a_check_runs_after_an_edit_by_either_lab(hook, tmp_path):
    rules = [{"when": "after edit", "every": 0, "match": "*.py", "run": "grep -q ok {file}"}]
    (tmp_path / "a b.py").write_text("bad")
    (tmp_path / "good.py").write_text("ok")
    patch = "*** Begin Patch\n*** Update File: a b.py\n@@\n-x\n+bad\n*** End Patch"
    for tool, given in (
        ("Edit", {"file_path": str(tmp_path / "a b.py")}),
        ("apply_patch", {"command": patch}),
    ):
        said = hook(rules, "PostToolUse", tool, given)
        assert "failed" in said, tool
    assert hook(rules, "PostToolUse", "Write", {"file_path": str(tmp_path / "good.py")}) is None
    assert hook(rules, "PostToolUse", "Write", {"file_path": str(tmp_path / "x.txt")}) is None


@pytest.mark.posix_only
def test_a_check_also_sees_what_a_shell_command_wrote_and_only_once(hook, tmp_path):
    rules = [{"when": "after edit", "every": 0, "match": "*.py", "run": "grep -q ok {file}"}]
    subprocess.run(["git", "init", "-q", str(tmp_path)], check=True)
    (tmp_path / "old.py").write_text("bad")
    given = {"command": "cat > new.py"}
    assert hook(rules, "PostToolUse", "Bash", given) is None
    (tmp_path / "new.py").write_text("bad")
    # the turn's rules are written once, before its first tool
    os.utime(tmp_path / "vmhome/.smortboard/kit/a1.json", (1, 1))
    said = hook(None, "PostToolUse", "Bash", given)
    assert "new.py" in said and "old.py" not in said
    assert hook(None, "PostToolUse", "Bash", given) is None


@pytest.mark.posix_only
def test_a_brief_comes_back_every_few_tools(hook):
    rules = [{"when": "every", "every": 3, "match": "", "say": "what does done mean"}]
    assert hook(rules, "PostToolUse", "Read", {}, times=2) is None
    assert hook(rules, "PostToolUse", "Read", {}) == {
        "hookEventName": "PostToolUse", "additionalContext": "what does done mean",
    }  # fmt: skip


# ---- into the vm

ANSWERS = 'import sys; sys.stdin.readline(); print(\'{"id":1,"result":{}}\', flush=True)'


@pytest.fixture
def box(home, tmp_path):
    driver = FolderDriver(tmp_path / "vms")
    driver.create(VmSpec(name="v", workspace=home.repo))
    saved, notes = {}, []
    root = driver.vms["v"]
    made = KitVm(driver, "v", str(root / "repo"), {}, saved.update, notes.append)
    made.notes, made.saved, made.root, made.fake = notes, saved, root, driver
    return made


@pytest.mark.posix_only
def test_servers_skills_and_rules_reach_the_vm(home, box):
    kit.user_file().write_text(FILE.replace("npx -y some-server /workspace", "no-such-tool"))
    profiles.write_token_file(kit.secret_file("docs"), "the-real-key")
    made = skill(home.repo / ".claude/skills", more_md="more")
    found = home.load().on()
    works = kit.Server("works", "yours", (sys.executable, "-c", ANSWERS))
    found.servers = [works, *[s for s in found.servers if s.name == "files"]]
    ready = box.ready(found, home.path, "a1", "build", str(box.root / "repo"), f"{box.root}/cx")
    assert [s["name"] for s in ready.servers] == ["works"] and ready.hooks
    assert len(box.notes) == 1 and "files does not start" in box.notes[0]
    for place in (".smortboard/kit/.claude/skills", ".agents/skills"):
        assert (box.root / place / "report/more.md").read_text() == "more"
    assert "PreToolUse" in (box.root / "cx/hooks.json").read_text()
    # a skill that is switched off goes away again, and nothing is said twice
    (box.root / ".agents/skills/own").mkdir()
    (made / "more.md").unlink()
    found.skills = []
    box.ready(found, home.path, "a1", "build", str(box.root / "repo"))
    assert [p.name for p in (box.root / ".agents/skills").iterdir()] == ["own"]
    assert len(box.notes) == 1


@pytest.mark.posix_only
def test_a_secret_stays_on_this_computer(home, box, monkeypatch):
    server = home.load().servers[1]
    monkeypatch.setattr(kit_hook, "try_url", lambda server: None)
    assert box._row(server) is None and "secrets add docs" in box.notes[0]
    profiles.write_token_file(kit.secret_file("docs"), "the-real-key")
    row = box._row(server)
    [secret] = box.fake.secrets["v"]
    assert secret.hosts == ("example.com",)
    assert row["headers"]["Authorization"] == f"Bearer {secret.placeholder}"
    assert "the-real-key" not in json.dumps([row, box.saved])
    # the same placeholder next time, or every turn would add one more
    assert box._row(server) == row


def test_both_labs_get_the_same_servers():
    rows = (
        {"name": "files", "command": ["npx", "-y"], "env": {"A": "1"}},
        {"name": "docs", "url": "https://e.example", "headers": {"Authorization": "Bearer p"}},
    )
    turn = Turn(system="s", model="m", kit=TurnKit("/k", rows, hooks=True))
    claude, codex = ClaudeCode().command(turn), Codex().command(turn)
    servers = json.loads(claude[claude.index("--mcp-config") + 1])["mcpServers"]
    assert servers["files"] == {"command": "npx", "args": ["-y"], "env": {"A": "1"}}
    assert servers["docs"]["headers"] == {"Authorization": "Bearer p"}
    assert "/k/settings.json" in claude
    assert 'mcp_servers.files={command="npx",args=["-y"],env={"A"="1"}}' in codex
    assert "--dangerously-bypass-hook-trust" in codex


def test_the_checks_say_what_is_wrong_in_your_own_kit():
    assert checks._kit() == []
    kit.user_file().parent.mkdir(parents=True, exist_ok=True)
    kit.user_file().write_text('[mcp.x]\nurl = "ftp://x"\n')
    [row] = checks._kit()
    assert "mcp x is left out" in row["fix"] and not row["needed"]


@pytest.mark.parametrize(
    "text",
    [
        '[mcp.x]\ncommand = "it\'s"', "[mcp.x]\ncommand = 5", '[mcp.x]\ncommand = " "',
        '[mcp.x]\ncommand = "a"\nargs = "-y"', '[mcp.x]\noff = "true"', '[skills]\noff = "x"',
        '[hook]\nwhen = "turn start"\nsay = "x"', "a = " + "[" * 5000, '[skills]\nof = ["x"]',
    ],
)  # fmt: skip
def test_no_mistake_in_a_file_stops_a_session_or_stays_unsaid(home, text):
    kit.repo_file(home.path).parent.mkdir(exist_ok=True)
    kit.repo_file(home.path).write_text(text)
    assert home.load().problems


def test_a_repo_cannot_turn_on_what_you_turned_off(home):
    kit.user_file().write_text("[mcp.codegraph]\noff = true\n")
    kit.repo_file(home.path).parent.mkdir(exist_ok=True)
    kit.repo_file(home.path).write_text("[mcp.codegraph]\n")
    assert "mcp:codegraph" in home.load().off


@pytest.mark.posix_only
def test_a_server_that_hangs_behind_a_wrapper_is_given_up(tmp_path):
    script = Path(kit_hook.__file__).read_text().replace("PROBE_SECONDS = 60", "PROBE_SECONDS = 1")
    (tmp_path / "hook.py").write_text(script)
    row = [{"name": "x", "command": ["sh", "-c", "sleep 30; true"], "env": {}}]
    done = subprocess.run(
        [sys.executable, str(tmp_path / "hook.py"), "probe"], input=json.dumps(row),
        capture_output=True, text=True, timeout=15, check=True,
    )  # fmt: skip
    assert "no answer" in json.loads(done.stdout)["x"]


@pytest.fixture
def indexer(box):
    """a codegraph that takes a moment to write its index"""
    folder = box.root / "bin"
    folder.mkdir()
    (folder / "codegraph").write_text(
        '#!/bin/sh\nif [ "$1" = init ]; then mkdir .codegraph; echo half > .codegraph/db; sleep 1; '
        "echo whole > .codegraph/db; else grep -q whole .codegraph/db; fi\n"
    )
    (folder / "codegraph").chmod(0o755)
    box.driver.path = f"{folder}:{box.driver.path}"
    return box


@pytest.mark.posix_only
def test_two_agents_that_start_together_both_get_a_whole_index(indexer):
    copy = indexer.root / "copy"
    copy.mkdir()
    with ThreadPoolExecutor(2) as pool:
        first = pool.submit(indexer._index, str(indexer.root / "repo"))
        time.sleep(0.4)
        assert pool.submit(indexer._index, str(copy)).result() and first.result()


@pytest.mark.posix_only
def test_a_server_that_was_down_is_tried_again_later(home, box, tmp_path, monkeypatch):
    up = tmp_path / "up"
    code = f"import os, sys\nif not os.path.exists({str(up)!r}): sys.exit('down')\n{ANSWERS}"
    found = home.load()
    found.servers, found.skills = [kit.Server("x", "yours", (sys.executable, "-c", code))], []

    def names():
        ready = box.ready(found, home.path, "a1", "build", str(box.root / "repo"))
        return [server["name"] for server in ready.servers]

    assert names() == []
    up.write_text("")
    assert names() == []
    monkeypatch.setattr(kit_vm, "TRY_AGAIN_SECONDS", -1)
    assert names() == ["x"] and "x starts now" in box.notes[-1]
