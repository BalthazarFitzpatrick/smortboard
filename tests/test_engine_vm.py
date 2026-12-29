"""vm runtime: argv shapes against a recording fake, plus one live run when sbx is installed"""

import subprocess
import sys
import uuid
from dataclasses import replace
from pathlib import Path

import pytest

from smortboard.engine.vm import (
    SBX_FAILED,
    SbxDriver,
    SecretSpec,
    VmError,
    VmSpec,
    git_remote,
    parse_ls,
    sbx_available,
    shell_command,
)


class FakeRun:
    def __init__(self, code: int = 0, stdout: str = "", stderr: str = "") -> None:
        self.calls: list[dict] = []
        self.code, self.stdout, self.stderr = code, stdout, stderr

    def __call__(self, argv, **kwargs):
        self.calls.append({"argv": argv, **kwargs})
        return subprocess.CompletedProcess(argv, self.code, self.stdout, self.stderr)

    @property
    def argv(self) -> list[str]:
        return self.calls[-1]["argv"]


def test_create_builds_clone_argv_with_template_and_env():
    run = FakeRun()
    spec = VmSpec(name="card-7", workspace=Path("/repo"), template="smortcard:v2", env={"A": "1"})
    SbxDriver(run=run).create(spec)
    assert run.argv == [
        "sbx", "create", "--no-input", "--name", "card-7", "--clone",
        "--template", "smortcard:v2", "--pull", "never", "--env", "A=1", "shell", str(Path("/repo")),
    ]  # fmt: skip
    assert run.calls[-1]["env"]["SBX_NO_TELEMETRY"] == "1"


def test_exec_passes_input_as_interactive_and_returns_output():
    run = FakeRun(stdout="abc123\n")
    result = SbxDriver(run=run).exec("t1", ["git", "log", "-1"], input="x", workdir="/w")
    assert run.argv == [
        "sbx", "exec", "--no-input", "--interactive", "--workdir", "/w", "t1", "git", "log", "-1",
    ]  # fmt: skip
    assert run.calls[-1]["input"] == "x"
    assert result.stdout == "abc123\n"


def test_exec_raises_on_sbx_failure_but_not_on_command_failure():
    with pytest.raises(VmError) as err:
        SbxDriver(run=FakeRun(code=SBX_FAILED, stderr="no such sandbox")).exec("gone", ["true"])
    assert err.value.code == SBX_FAILED
    assert "no such sandbox" in str(err.value)
    assert SbxDriver(run=FakeRun(code=1)).exec("t1", ["false"]).returncode == 1
    with pytest.raises(VmError):
        SbxDriver(run=FakeRun(code=1)).exec("t1", ["false"], check=True)


def test_start_stop_remove_and_policy_argv():
    run = FakeRun()
    driver = SbxDriver(run=run)
    driver.start("t1")
    assert run.argv[-2:] == ["t1", "true"]
    driver.stop("t1")
    assert run.argv == ["sbx", "stop", "--no-input", "t1"]
    driver.remove("t1")
    assert run.argv == ["sbx", "rm", "--no-input", "--force", "t1"]
    driver.allow("t1", ["api.anthropic.com", "api.openai.com"])
    assert run.argv == [
        "sbx", "policy", "--no-input", "allow", "network", "--sandbox", "t1",
        "api.anthropic.com,api.openai.com",
    ]  # fmt: skip


SECRET = SecretSpec(
    placeholder="sbx-cs-abc",
    hosts=("api.anthropic.com",),
    command=("/usr/bin/python3", "-m", "helper", "oauth", "/p/my profile"),
    env="CLAUDE_CODE_OAUTH_TOKEN",
)


def test_set_and_remove_secret_argv():
    run = FakeRun()
    driver = SbxDriver(run=run)
    driver.set_secret("t1", SECRET)
    assert run.argv == [
        "sbx", "secret", "--no-input", "set-custom", "--sandbox", "t1",
        "--host", "api.anthropic.com", "--header", "Authorization", "--placeholder", "sbx-cs-abc",
        "--env", "CLAUDE_CODE_OAUTH_TOKEN", "--refresh", "30m",
        "--command", shell_command(SECRET.command),
    ]  # fmt: skip
    driver.remove_secret("t1", "sbx-cs-abc")
    assert run.argv == [
        "sbx", "secret", "--no-input", "rm", "--force", "--sandbox", "t1",
        "--placeholder", "sbx-cs-abc",
    ]  # fmt: skip


@pytest.mark.skipif(sys.platform == "win32", reason="posix quoting")
def test_shell_command_quotes_for_the_shell():
    assert shell_command(["/a b/py", "-m", "x"]) == "'/a b/py' -m x"


class ScriptedRun(FakeRun):
    """fails the first call whose verb is `fail_verb`"""

    def __init__(self, fail_verb: str) -> None:
        super().__init__()
        self.fail_verb = fail_verb
        self.fail_on: str | None = None

    def __call__(self, argv, **kwargs):
        self.calls.append({"argv": argv, **kwargs})
        failed = argv[1] == self.fail_verb or (self.fail_on in argv and "set-custom" in argv)
        code = 1 if failed else 0
        return subprocess.CompletedProcess(argv, code, "", "boom" if code else "")


def test_create_registers_secrets_first_and_removes_them_when_create_fails():
    ok = ScriptedRun(fail_verb="none")
    SbxDriver(run=ok).create(VmSpec(name="c1", workspace=Path("/r")), [SECRET])
    assert [call["argv"][1] for call in ok.calls] == ["secret", "create"]

    other = replace(SECRET, hosts=("api.z.ai",), open_hosts=True)
    opened = ScriptedRun(fail_verb="none")
    SbxDriver(run=opened).create(VmSpec(name="c1", workspace=Path("/r")), [SECRET, other])
    assert [call["argv"][1] for call in opened.calls] == ["secret", "secret", "create", "policy"]
    assert opened.calls[-1]["argv"][-2:] == ["c1", "api.z.ai"]

    failing = ScriptedRun(fail_verb="create")
    with pytest.raises(VmError):
        SbxDriver(run=failing).create(VmSpec(name="c1", workspace=Path("/r")), [SECRET])
    verbs = [call["argv"][1:4] for call in failing.calls]
    assert verbs == [
        ["secret", "--no-input", "set-custom"], ["create", "--no-input", "--name"],
        ["secret", "--no-input", "rm"],
    ]  # fmt: skip

    # the second secret fails to register: the first comes back out, create never runs
    second = SecretSpec(placeholder="sbx-cs-def", hosts=("chatgpt.com",), command=("h",))
    refusing = ScriptedRun(fail_verb="none")
    refusing.fail_on = "sbx-cs-def"
    with pytest.raises(VmError):
        SbxDriver(run=refusing).create(VmSpec(name="c1", workspace=Path("/r")), [SECRET, second])
    assert [call["argv"][3] for call in refusing.calls] == ["set-custom", "set-custom", "rm"]
    assert refusing.calls[-1]["argv"][-1] == "sbx-cs-abc"


def test_policy_returns_rule_ids_and_reads_the_block_log():
    rule = "cdc55ce1-ff93-4cf2-8c3a-a79dec3df919"
    run = FakeRun(stdout=f"Added rule {rule} to policy local (scope: sandbox:t1): pypi.org [tcp]")
    driver = SbxDriver(run=run)
    assert driver.deny("t1", ["pypi.org"]) == [rule]
    driver.remove_rule("t1", rule)
    assert run.argv == [
        "sbx", "policy", "--no-input", "rm", "network", "--force", "--sandbox", "t1", "--id", rule,
    ]  # fmt: skip
    log = '{"allowed": [], "blocked": [{"host": "example.com:443", "count": 2}]}'
    assert SbxDriver(run=FakeRun(stdout=log)).blocked("t1") == [
        {"host": "example.com:443", "count": 2}
    ]


def test_open_pipes_both_ways():
    seen = {}

    def popen(argv, **kwargs):
        seen.update(argv=argv, **kwargs)
        return "proc"

    assert SbxDriver(popen=popen).open("t1", ["relay"], tty=True) == "proc"
    assert seen["argv"][-2:] == ["t1", "relay"]
    assert "--interactive" in seen["argv"] and "--tty" in seen["argv"]
    assert seen["stdin"] is subprocess.PIPE and seen["stdout"] is subprocess.PIPE


def test_parse_ls_accepts_list_or_wrapped_object():
    assert [vm.name for vm in parse_ls('[{"Name": "a", "Status": "running"}]')] == ["a"]
    wrapped = parse_ls('{"sandboxes": [{"name": "b", "status": "stopped"}]}')
    assert (wrapped[0].name, wrapped[0].status) == ("b", "stopped")
    assert parse_ls("") == []


def test_git_remote_name():
    assert git_remote("card-7") == "sandbox-card-7"


@pytest.mark.skipif(not sbx_available(), reason="sbx not installed")
def test_live_create_exec_remove(tmp_path):
    repo = tmp_path / "fixture"
    repo.mkdir()
    git = ["git", "-C", str(repo)]
    subprocess.run([*git, "init", "-q"], check=True)
    subprocess.run(
        [*git, "-c", "user.name=t", "-c", "user.email=t@t", "commit", "-q", "--allow-empty",
         "-m", "fixture"],
        check=True,
    )  # fmt: skip
    head = subprocess.run([*git, "rev-parse", "HEAD"], capture_output=True, text=True).stdout
    name = f"t1-{uuid.uuid4().hex[:8]}"
    driver = SbxDriver()
    driver.create(VmSpec(name=name, workspace=repo))
    try:
        result = driver.exec(name, ["git", "log", "-1", "--format=%H"], check=True)
        assert result.stdout.strip() == head.strip()
    finally:
        driver.remove(name)
    assert name not in [vm.name for vm in driver.list()]
