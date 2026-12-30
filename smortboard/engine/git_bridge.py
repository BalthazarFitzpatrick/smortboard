"""the host's side of git and github: the vm commits, only the host pushes, opens and merges

no github credential enters a vm. a branch comes over fast-forward only and pinned to the commit
that passed, and nothing here ever writes main, master or trunk
"""

import json
import os
import shutil
import subprocess
import tempfile
import threading
from collections import defaultdict
from dataclasses import dataclass
from pathlib import Path

from smortboard.engine.vm import git_remote

OFF_LIMITS = frozenset({"main", "master", "trunk"})
SECONDS = 120
# two sessions of one repo must not write its refs or config at the same time
_locks: dict[str, threading.Lock] = defaultdict(threading.Lock)


class BridgeRefused(RuntimeError):
    pass


class NoBranch(BridgeRefused):
    """the branch a project works from does not exist; `start` is what it could be made from"""

    def __init__(self, text: str, branch: str, start: str = "", push: bool = False) -> None:
        super().__init__(text)
        self.branch, self.start, self.push = branch, start, push


class NotUsable(BridgeRefused):
    """no container can copy this repo; `repair` says that turning one git setting off helps"""

    def __init__(self, text: str, repair: bool = False) -> None:
        super().__init__(text)
        self.repair = repair


class Rewritten(BridgeRefused):
    """the vm's branch no longer holds commits that were already delivered"""


@dataclass(frozen=True)
class Pull:
    state: str  # open, merged or closed
    base: str
    sha: str


def _run(argv: list[str], cwd: str | Path) -> subprocess.CompletedProcess:
    # never wait for a password nobody is there to type
    env = {**os.environ, "GIT_TERMINAL_PROMPT": "0", "GH_PROMPT_DISABLED": "1"}
    try:
        return subprocess.run(
            argv,
            cwd=cwd,
            capture_output=True,
            encoding="utf-8",
            errors="replace",
            timeout=SECONDS,
            env=env,
            check=False,
        )
    except (OSError, subprocess.TimeoutExpired) as exc:
        return subprocess.CompletedProcess(argv, 1, "", str(exc))


def git(repo: str | Path, *args: str) -> subprocess.CompletedProcess:
    return _run(["git", *args], repo)


def has_remote(repo: str | Path) -> bool:
    return git(repo, "remote", "get-url", "origin").returncode == 0


def on_github(repo: str | Path) -> bool:
    url = git(repo, "remote", "get-url", "origin").stdout
    return "github" in url and shutil.which("gh") is not None


def identity(repo: str | Path) -> tuple[str, str]:
    name = git(repo, "config", "user.name").stdout.strip()
    email = git(repo, "config", "user.email").stdout.strip()
    return name or "smortboard", email or "smortboard@localhost"


def base_ref(repo: str | Path, base: str) -> str:
    """brings the remote's base up to date and says which ref of this repo holds it"""
    if has_remote(repo):
        with _locks[str(repo)]:
            fetched = git(repo, "fetch", "-q", "origin", base)
        remote = f"refs/remotes/origin/{base}"
        if git(repo, "show-ref", "-q", "--verify", remote).returncode == 0:
            return remote
        if fetched.returncode != 0:
            said = fetched.stderr.strip()[-300:]
            if "couldn't find remote ref" in said:
                raise NoBranch(
                    f"there is no branch {base} on origin, and this project works from it. pick "
                    "another one in the settings, or have it created there",
                    base,
                )
            raise BridgeRefused(f"origin could not be read for {base}: {said}")
    local = f"refs/heads/{base}"
    if git(repo, "show-ref", "-q", "--verify", local).returncode != 0:
        raise NoBranch(f"{repo} has no branch {base}", base)
    return local


def check_folder(repo: str | Path) -> None:
    """a container copies the main folder of a repo only, and only one git sees files in"""
    asked = git(repo, "rev-parse", "--is-inside-work-tree")
    if asked.returncode != 0:
        raise NotUsable(f"git cannot read this repo: {asked.stderr.strip()[-300:]}")
    if asked.stdout.strip() == "true":
        dirs = git(repo, "rev-parse", "--path-format=absolute", "--git-dir", "--git-common-dir")
        mine, shared = dirs.stdout.splitlines()
        if mine != shared:
            main = Path(shared).parent
            raise NotUsable(f"this is a worktree. add the main folder of the repo instead: {main}")
        return
    # an index is left behind by a checkout, a repo meant to be bare never had one
    if (Path(repo) / ".git" / "index").is_file():
        raise NotUsable(
            "git has this repo down as one without files (core.bare is on), though they are there. "
            "that happens when a test or script runs `git init` during a push from a worktree.",
            repair=True,
        )
    raise NotUsable("this repo has no files checked out, only its history. add a normal clone.")


def repair_folder(repo: str | Path) -> None:
    """turns core.bare off where git reads it. no file, branch or worktree is touched"""
    try:
        return check_folder(repo)
    except NotUsable as found:
        if not found.repair:
            raise
    with _locks[str(repo)]:
        done = [git(repo, "config", "--local", "core.bare", "false")]
        # with this extension on, a second file counts for the main folder and wins
        if git(repo, "config", "--bool", "extensions.worktreeConfig").stdout.strip() == "true":
            done.append(git(repo, "config", "--worktree", "core.bare", "false"))
    for step in done:
        if step.returncode != 0:
            raise BridgeRefused(f"core.bare could not be turned off: {step.stderr.strip()[-300:]}")
    check_folder(repo)


def make_branch(repo: str | Path, name: str, start: str) -> None:
    """a new branch at `start`, on origin when there is one. nothing is checked out, and what is
    there already is never moved"""
    if name in OFF_LIMITS:
        raise BridgeRefused(f"{name} is off limits; smortboard never creates it")
    if git(repo, "check-ref-format", "--branch", name).returncode != 0:
        raise BridgeRefused(f"{name} cannot be the name of a branch")
    # one that only this computer has is the one that is meant
    ref = f"refs/heads/{name}"
    here = git(repo, "show-ref", "-q", "--verify", ref).returncode == 0
    ref = ref if here else base_ref(repo, start)
    sha = git(repo, "rev-parse", f"{ref}^{{commit}}").stdout.strip()
    to = ("push", "-q", "origin") if has_remote(repo) else ("fetch", "-q", ".")
    with _locks[str(repo)]:
        made = git(repo, *to, f"{sha}:refs/heads/{name}")
    if made.returncode != 0:
        raise BridgeRefused(f"creating {name} failed: {made.stderr.strip()[-400:]}")


def local_base(repo: str | Path, base: str) -> str:
    """the base as this repo knows it, without asking the network"""
    remote = f"refs/remotes/origin/{base}"
    known = git(repo, "show-ref", "-q", "--verify", remote).returncode == 0
    return remote if known else f"refs/heads/{base}"


def pull_branch(repo: str | Path, vm: str, branch: str, expect_sha: str | None = None) -> str:
    """one branch from the vm into the same host branch; returns its commit"""
    if branch in OFF_LIMITS:
        raise BridgeRefused(f"{branch} is off limits; a vm never delivers it")
    # no leading +: a vm that rewrote history is refused rather than overwriting the host branch
    refspec = f"refs/heads/{branch}:refs/heads/{branch}"
    with _locks[str(repo)]:
        fetched = git(repo, "fetch", "--no-tags", git_remote(vm), refspec)
    if fetched.returncode != 0 and "[rejected]" in fetched.stderr:
        raise Rewritten(f"{branch} was rewritten in the container")
    if fetched.returncode != 0:
        raise BridgeRefused(f"fetching {branch} from the vm failed: {fetched.stderr.strip()}")
    sha = git(repo, "rev-parse", f"refs/heads/{branch}").stdout.strip()
    if expect_sha and sha != expect_sha:
        raise BridgeRefused(f"{branch} is at {sha[:10]}, the checks passed {expect_sha[:10]}")
    return sha


def keep_branch(repo: str | Path, vm: str, branch: str, base: str) -> str | None:
    """what the vm committed, in a branch of this repo, before the vm goes. returns its name, or
    None when there is nothing to keep"""
    listed = git(repo, "ls-remote", git_remote(vm), f"refs/heads/{branch}")
    if listed.returncode != 0:
        raise BridgeRefused(f"its commits cannot be read: {listed.stderr.strip()[-300:]}")
    if not listed.stdout.strip():
        return None
    sha = listed.stdout.split()[0]
    if git(repo, "merge-base", "--is-ancestor", sha, base).returncode == 0:
        return None
    try:
        pull_branch(repo, vm, branch)
        return branch
    except Rewritten:
        # both versions stay: the delivered one under its name, this one beside it
        other = f"{branch}-{sha[:7]}"
        with _locks[str(repo)]:
            args = ("fetch", "--no-tags", git_remote(vm), f"refs/heads/{branch}:refs/heads/{other}")
            fetched = git(repo, *args)
        if fetched.returncode != 0:
            raise BridgeRefused(f"its commits cannot be fetched: {fetched.stderr}") from None
        return other


def _saved(branch: str) -> str:
    # not a branch: it may be overwritten, and it does not show up among the user's own
    return f"refs/smortboard/{branch}"


def save_work(repo: str | Path, vm: str, branch: str) -> None:
    """a copy of the vm's commits in this repo after every turn, so losing the vm loses nothing"""
    with _locks[str(repo)]:
        before = _sha(repo, _saved(branch))
        refspec = f"+refs/heads/{branch}:{_saved(branch)}"
        fetched = git(repo, "fetch", "--no-tags", git_remote(vm), refspec)
        if before and not _holds(repo, _saved(branch), before):
            # the branch was rewritten in the vm. the older line stays too, out of the way
            git(repo, "update-ref", f"refs/smortboard/older/{branch}-{before[:7]}", before)
    if fetched.returncode != 0:
        raise BridgeRefused(fetched.stderr.strip()[-300:] or "the fetch failed")


def _sha(repo: str | Path, ref: str) -> str:
    return git(repo, "rev-parse", "-q", "--verify", ref).stdout.strip()


def _holds(repo: str | Path, ref: str, sha: str) -> bool:
    return git(repo, "merge-base", "--is-ancestor", sha, ref).returncode == 0


def holds(repo: str | Path, base: str, sha: str) -> bool:
    """whether this commit is in the base by now, however it got there"""
    ref = base_ref(repo, base)
    if _holds(repo, ref, sha):
        return True
    # squashed or rebased: the commit is not there, but merging it would change nothing
    merged = git(repo, "merge-tree", "--write-tree", ref, sha)
    tree = git(repo, "rev-parse", f"{ref}^{{tree}}")
    return merged.returncode == tree.returncode == 0 and merged.stdout == tree.stdout


def settle_saved(repo: str | Path, branch: str, base: str) -> str | None:
    """the session ends, so its last copy goes. commits no branch holds become one first: the
    branch itself, or one beside it when that is checked out or went another way. returns its name"""
    saved, name = _saved(branch), None
    with _locks[str(repo)]:
        sha = _sha(repo, saved)
        if not sha:
            return None
        if not any(_holds(repo, ref, sha) for ref in (base, f"refs/heads/{branch}")):
            name = branch
            moved = git(repo, "fetch", "--no-tags", ".", f"{saved}:refs/heads/{branch}")
            if moved.returncode != 0:
                name = f"{branch}-{sha[:7]}"
                moved = git(repo, "update-ref", f"refs/heads/{name}", sha)
            if moved.returncode != 0:
                raise BridgeRefused(f"the last commits stay on {saved}: {moved.stderr.strip()}")
        git(repo, "update-ref", "-d", saved)
    return name


def push(repo: str | Path, branch: str) -> None:
    """never forced, and always an explicit destination"""
    if branch in OFF_LIMITS:
        raise BridgeRefused(f"{branch} is off limits; smortboard never pushes it")
    refs = (f"refs/heads/{branch}", _saved(branch))
    # a branch that was not delivered yet has its commits only in the copy made after each turn
    source = next((ref for ref in refs if _sha(repo, ref)), None)
    if source is None:
        raise BridgeRefused(f"nothing is committed on {branch} yet")
    refspec = f"{source}:refs/heads/{branch}"
    with _locks[str(repo)]:
        pushed = git(repo, "push", "origin", refspec)
    if pushed.returncode != 0:
        raise BridgeRefused(f"pushing {branch} failed: {pushed.stderr.strip()[-400:]}")


def open_pull(repo: str | Path, branch: str, base: str, title: str, body: str) -> str:
    """the branch's pull request: a new one, or the open one with its text brought up to date"""
    fields = "url,baseRefName"
    found = _run(
        ["gh", "pr", "list", "--head", branch, "--state", "open", "--json", fields], cwd=repo
    )
    if found.returncode != 0:
        raise BridgeRefused(f"gh could not list pull requests: {found.stderr.strip()[-300:]}")
    rows = json.loads(found.stdout or "[]")
    # a file, not an argument: a body that quotes a git command can trip a local command guard
    with tempfile.TemporaryDirectory() as folder:
        path = Path(folder) / "body.md"
        path.write_text(body, encoding="utf-8")
        if rows:
            done = _run(["gh", "pr", "edit", rows[0]["url"], "--body-file", str(path)], cwd=repo)
        else:
            argv = ["gh", "pr", "create", "--base", base, "--head", branch, "--title", title]
            done = _run([*argv, "--body-file", str(path)], cwd=repo)
    if rows:
        # an old description is no reason to hold the work back
        return rows[0]["url"]
    url = next((word for word in done.stdout.split() if word.startswith("https://")), None)
    if done.returncode != 0 or url is None:
        raise BridgeRefused(f"gh could not open the pull request: {done.stderr.strip()[-300:]}")
    return url


def view_pull(repo: str | Path, url: str) -> Pull:
    done = _run(["gh", "pr", "view", url, "--json", "state,baseRefName,headRefOid"], cwd=repo)
    if done.returncode != 0:
        raise BridgeRefused(f"gh could not read {url}: {done.stderr.strip()[-300:]}")
    data = json.loads(done.stdout)
    return Pull(data["state"].lower(), data["baseRefName"], data["headRefOid"])


def merge_pull(repo: str | Path, url: str, sha: str) -> None:
    """merges exactly the commit that passed; the pull request's real base decides if it may"""
    pull = view_pull(repo, url)
    if pull.base in OFF_LIMITS:
        raise BridgeRefused(f"{pull.base} is yours to merge: {url}")
    done = _run(["gh", "pr", "merge", url, "--merge", "--match-head-commit", sha], cwd=repo)
    if done.returncode != 0:
        said = (done.stderr or done.stdout).strip()[-400:]
        raise BridgeRefused(f"github refused the merge: {said}")


def close_pull(repo: str | Path, url: str) -> None:
    done = _run(["gh", "pr", "close", url, "--comment", "rejected on the board."], cwd=repo)
    if done.returncode != 0:
        raise BridgeRefused(f"gh could not close {url}: {done.stderr.strip()[-300:]}")
