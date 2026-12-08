"""git bridge: the vm commits, the host fetches and ships. no github credential enters the vm

the vm's clone is reachable from the host as the remote sandbox-<name> (sbx --clone). the host
pulls one branch, pinned to the sha the gates passed, then reuses today's pr and landing code
"""

import subprocess
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from smortboard.engine.vm import git_remote
from smortboard.review.integrate import IntegrateResult, integrate
from smortboard.review.merge_request import MergeRequestResult, open_merge_request

FETCH_TIMEOUT_SECONDS = 120


class BridgeRefused(RuntimeError):
    pass


@dataclass(frozen=True)
class Pulled:
    branch: str
    sha: str


def _git(repo: str | Path, *args: str) -> subprocess.CompletedProcess:
    return subprocess.run(
        ["git", "-C", str(repo), *args],
        capture_output=True,
        text=True,
        timeout=FETCH_TIMEOUT_SECONDS,
        check=False,
    )


def pull_branch(
    repo: str | Path,
    vm_name: str,
    branch: str,
    off_limits: frozenset[str],
    expect_sha: str | None = None,
) -> Pulled:
    """fetches one branch from the vm into the same host branch, fast-forward only"""
    if branch in off_limits:
        raise BridgeRefused(f"{branch} is off limits; a vm never delivers it")
    remote = git_remote(vm_name)
    # no leading +: a vm that rewrote history is refused rather than overwriting the host branch
    refspec = f"refs/heads/{branch}:refs/heads/{branch}"
    fetched = _git(repo, "fetch", "--no-tags", remote, refspec)
    if fetched.returncode != 0:
        raise BridgeRefused(f"fetching {branch} from {remote} failed: {fetched.stderr.strip()}")
    sha = _git(repo, "rev-parse", f"refs/heads/{branch}").stdout.strip()
    # the host ships the commit the gates passed, never a later one the vm made after them
    if expect_sha and sha != expect_sha:
        raise BridgeRefused(
            f"{branch} is at {sha[:10]} in the vm, the gates passed {expect_sha[:10]}"
        )
    return Pulled(branch, sha)


def ship(
    store: Any,
    card_id: str,
    repo: str | Path,
    vm_name: str,
    branch: str,
    base: str,
    off_limits: frozenset[str],
    reviewed_sha: str,
) -> MergeRequestResult:
    """pulls the reviewed commit and opens (or updates) the branch's pull request from the host"""
    pull_branch(repo, vm_name, branch, off_limits, expect_sha=reviewed_sha)
    return open_merge_request(store, card_id, repo, branch, base=base)


def land(
    repo: str | Path,
    branch: str,
    base: str,
    title: str,
    url: str | None,
    off_limits: frozenset[str],
) -> IntegrateResult:
    """merges the pull request pinned to the branch tip; refuses an off-limit base"""
    return integrate(repo, branch, base, title, url, off_limits=off_limits)
