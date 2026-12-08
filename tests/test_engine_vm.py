"""vm runtime: argv shapes against a recording fake, plus one live run when sbx is installed"""

import subprocess
import uuid
from pathlib import Path

import pytest

from smortboard.engine.vm import (
    SBX_FAILED,
    SbxDriver,
    VmError,
    VmSpec,
    git_remote,
    parse_ls,
    sbx_available,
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
        "--template", "smortcard:v2", "--pull", "never", "--env", "A=1", "shell", "/repo",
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
