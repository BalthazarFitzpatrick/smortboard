"""git and tests inside one session's vm

the main copy is the vm's own clone, and the only one that can become a pull request. agents that
only read or review get a second copy under ~/copies; tests always run in a third, made fresh
from what is committed
"""

import shlex
from dataclasses import dataclass

from smortboard.engine.vm import VmDriver

BASE_REF = "refs/smortboard/base"
TEST_SECONDS = 1200
# a reviewer cannot judge these line by line, and they drown the rest of the diff
NOISE = ("uv.lock", "poetry.lock", "package-lock.json", "pnpm-lock.yaml", "yarn.lock",
         "Cargo.lock", "go.sum", "*.min.js", "*.min.css")  # fmt: skip
DIFF_LIMIT = 300_000


class WorkspaceError(RuntimeError):
    pass


@dataclass(frozen=True)
class TestRun:
    passed: bool
    code: int
    output: str


class Workspace:
    def __init__(self, driver: VmDriver, vm: str, workdir: str, branch: str, base: str) -> None:
        self.driver, self.vm, self.workdir, self.branch = driver, vm, workdir, branch
        # the host fetched its remote first; without a remote this is its own branch
        self.base = base

    def sh(self, script: str, *args: str, workdir: str | None = None, check: bool = True, **opts):
        argv = ["sh", "-c", script, "sh", *args]
        done = self.driver.exec(self.vm, argv, workdir=workdir or self.workdir, **opts)
        if check and done.returncode != 0:
            raise WorkspaceError((done.stderr or done.stdout).strip()[-600:] or "a command failed")
        return done

    def fetch_base(self) -> None:
        # not `origin`: in the vm that is the host's own remote, and nobody is logged in to it there
        self.sh('git fetch -q "$1" "+$2:$3"', self.driver.source(self.vm), self.base, BASE_REF)

    def prepare(self, name: str, email: str) -> None:
        """the branch: this vm's own, else the newest the host has of it, else a new one from base"""
        self.fetch_base()
        self.sh('git config user.name "$1" && git config user.email "$2"', name, email)
        self.sh(
            # a clone starts on whatever the user has checked out, which can be an old state of this
            '[ "$(git config smortboard.branch)" = "$1" ] && exec git checkout -q "$1"; '
            'git checkout -q --detach; git fetch -q "$3" "refs/heads/$1:refs/heads/$1" 2>/dev/null; '
            # the copy made after its last turn, unless the branch already has all of that
            'if git fetch -q "$3" "refs/smortboard/$1" 2>/dev/null; then '
            'git merge-base --is-ancestor FETCH_HEAD "refs/heads/$1" 2>/dev/null '
            '|| git update-ref "refs/heads/$1" FETCH_HEAD; fi; '
            'if git show-ref -q --verify "refs/heads/$1"; then git checkout -q "$1"; '
            'else git checkout -q -b "$1" "$2"; fi && git config smortboard.branch "$1"',
            self.branch,
            BASE_REF,
            self.driver.source(self.vm),
        )

    def head(self) -> str:
        return self.sh('git rev-parse "refs/heads/$1"', self.branch).stdout.strip()

    def commits(self) -> int:
        found = self.sh('git rev-list --count "$1..refs/heads/$2"', BASE_REF, self.branch)
        return int(found.stdout.strip() or 0)

    def dirty(self) -> list[str]:
        return self.sh("git status --porcelain").stdout.splitlines()

    def exists(self, path: str) -> bool:
        # a path is evidence only inside the repo
        clean = path.strip().removeprefix(self.workdir).lstrip("/")
        if not clean or ".." in clean.split("/"):
            return False
        return self.sh('test -e "$1"', clean, check=False).returncode == 0

    def sync(self) -> list[str]:
        """merges the base in. returns the conflicting files, and leaves nothing half merged"""
        self.fetch_base()
        merged = self.sh(
            'git merge-base --is-ancestor "$1" HEAD || '
            'git merge -q --no-edit -m "merged the base branch" "$1"',
            BASE_REF,
            check=False,
        )
        if merged.returncode == 0:
            return []
        files = self.sh("git diff --name-only --diff-filter=U").stdout.split("\n")
        self.sh("git merge --abort", check=False)
        found = [name for name in files if name]
        return found or [(merged.stderr or merged.stdout).strip()[-300:] or "the merge failed"]

    def copy(self, agent_id: str, ref: str | None = None) -> str:
        """a reader's own copy at the branch's last commit, or at `ref`; what it installed stays"""
        # -n: the files of the branch the main copy is on are not wanted, and may not even be writable
        script = (
            'd="$HOME/copies/$1"; [ -d "$d/.git" ] || git clone -qn "$2" "$d" || exit 1; cd "$d" && '
            'git fetch -q origin "$3" && git reset -q --hard FETCH_HEAD && '
            "git clean -qfd && pwd"
        )
        ref = ref or f"refs/heads/{self.branch}"
        return self.sh(script, agent_id, self.workdir, ref).stdout.strip()

    def test(
        self, command: str, ref: str | None = None, extra: tuple[str, str] | None = None
    ) -> TestRun:
        """runs one command in a fresh checkout; extra is one file (path, content) to add first"""
        made = self.sh(
            'd="$HOME/check"; rm -rf "$d" && git clone -qn "$1" "$d" && cd "$d" && '
            'git fetch -q origin "$2" && git checkout -q --detach FETCH_HEAD && pwd',
            self.workdir,
            ref or f"refs/heads/{self.branch}",
        )
        folder = made.stdout.strip()
        if extra:
            path, content = extra
            if path.startswith("/") or ".." in path.split("/"):
                raise WorkspaceError(f"{path} is outside the repo")
            write = 'mkdir -p "$(dirname "$1")" && cat > "$1"'
            self.sh(write, path, workdir=folder, input=content)
        # the vm is always linux and has timeout; a mac running the tests of this file does not
        limit = f't=$(command -v timeout); exec ${{t:+"$t" {TEST_SECONDS}}} sh -c '
        done = self.sh(limit + shlex.quote(command) + " 2>&1", workdir=folder, check=False)
        return TestRun(done.returncode == 0, done.returncode, done.stdout[-6000:])

    def diff(self) -> str:
        skip = [f":(exclude,glob)**/{name}" for name in NOISE]
        text = self.sh(
            'r="$1...refs/heads/$2"; shift 2; git diff --stat "$r"; echo; git diff "$r" -- . "$@"',
            BASE_REF,
            self.branch,
            *skip,
        ).stdout
        if len(text) > DIFF_LIMIT:
            return text[:DIFF_LIMIT] + "\n[the diff goes on. read the rest in your copy]"
        return text
