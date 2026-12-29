# smortboard

> define work on a board, and let a crew of coding agents build it

## project mission

one screen per project: a board of cards on the left, sessions with agents on the right. a session
holds one to four agents, from any lab, in one container. on a card one agent builds, the others plan
with it and review it, as thoroughly as two dials say. the operator is asked only when they cannot go
on. single user, local-first.

target os: macos daily; linux and windows are kept portable and tested in ci.

**it is not a harness.** every lab runs through its own command line tool. smortboard owns the
conversation and the state, and never calls one lab through another.

the design test for every feature: does it help the operator define work and then walk away?
anything that rewards hovering is wrong, and should be argued against rather than built.

## architecture

```
smortboard/
  store/     sqlite schema and the only code that writes to it (board.db)
  labs/      one adapter per lab: its command line in, neutral events out. catalog.json lists models
  engine/    sbx vms, credentials, git between vm and host, the container image
  crew/      forms the agents answer in, briefs, one turn, one room, a card's phases, free talk
  kit.py     mcp servers, skills and hooks for every agent, out of kit.toml
  server/    http api, change stream, access key, assets (own files first, then ui_base)
  ui/        the page: state.js, draw.js, dialogs.js, keys.js, no build step. actions.js holds what can be
             done with each thing, read by the space menu and by the line in command.js. help.js holds
             the recipes
```

**the hard constraint: `ui/` holds wiring, not widgets.** a visual primitive that does not exist yet
gets built in `ui_base`, never here, in domain-free words: no card, board, kanban or agent in class
names, ids or comments there.

a card's phases: new -> plan -> build -> verify -> ship -> checking -> closed, `fix` loops
back to verify. **a room never waits on a person**: it raises `Hold(reason, text)`, saves its phase
and returns; the next message wakes it at the same place. a phase may run again from its start, so
whatever must not repeat is saved the moment it is done.

plan mode (`sessions.mode`) is a switch any session without a card has: everyone works in a copy of the
base, so nothing gets built. `crew/plan.py` keeps that session's plan: every change is a new version, made
on top of the one its author saw. the plan rules a card until it starts, then its session does.

`crew/memory.py` decides what an agent reads when its thread is gone. the record itself is never cut.

rules the code keeps: smortboard runs the tests itself, on a fresh checkout. a merge is pinned to the
commit that was tested and reviewed. nothing is force-pushed. `main`, `master` and `trunk` are never
merged into. a credential never enters the vm, only a placeholder.

what users read is in `docs/how-it-works.md`; what was measured, in `docs/spikes/`.

## active context

second version, rebuilt from scratch on 2026-12-28; the first one is in git history before that.
parked: `docs/plans/host-broker.md`, a way for a sandboxed agent to run something on the host.

## the local loop

**commit as often as the work wants. only ruff runs at commit time, and it takes about a second.**
never run the suite per commit - it buys nothing ci does not already guarantee, and it is what turns
an afternoon of small commits into an afternoon of waiting.

| when | what runs | cost |
|---|---|---|
| while writing | nothing you start by hand - a hook formats python on save | - |
| every commit | `uv run ruff check . --fix && uv run ruff format .` | ~1s |
| the file you are changing | `uv run pytest tests/test_<thing>.py -q` | a second or two |
| after a failure | `uv run pytest --lf -q` | only what broke |
| before a push or a pull request | `uv run pytest -q` - the whole suite, parallel | ~15s |
| pushing, merging | ci, on github | not your wait |

the suite runs `-n auto` by default (`pyproject.toml`), which is what makes the last line
affordable: many small i/o-bound tests.
pass `-n0` when you are reading one test's output or using a debugger.

ci is the guarantee nobody can skip: it runs ruff, the format check and the suite on every pull
request, and again on a push to `main` or `development`. a markdown-only change skips the heavy
steps but still reports, so a docs pull request stays mergeable without running the suite. a
second push to a branch cancels the run it superseded.

**never point `UV_CACHE_DIR` at a directory inside the repo.** the shared `~/.cache/uv` is warm and
large; a project-local cache starts empty and makes every worktree sync re-download everything.

## tech stack

python (uv, ruff, pytest): `uv run ruff check . --fix && uv run ruff format .` before every commit.

frontend: plain css and script globals, `ui_base` first. no build step, no npm, no framework, no
inline script or style element (the page's policy refuses them). keys resolve on `event.code`, only `/` and `@` on
what they type.

`tests/test_page.py` drives the page in headless chromium: `uv run playwright install chromium` once.
`PAGE_SHOTS=<folder>` keeps its screenshots.

ui_base (repo `smortui`) is a pinned git dependency: a sha while co-developing, a tag once it lands.

## constraints and gotchas

- **the page tests read the installed `ui_base`**, like production. to try an uncommitted change:
  `uv pip install -e <smortui worktree>`, then `uv sync` to go back
- **the database lives in the platform's data dir**, never the working directory
- **the container image has node, python, rust and codegraph**, but no go or java
- **live runs cost real quota.** use haiku and luna on a small repo, and remove the vms afterwards

## rules

these hold in this project even if `~/.claude/CLAUDE.md` isn't loaded (a teammate's machine, a
stripped agent). the full version — with rationale — lives in the global playbook.

**git — never commit to `main`/`master`.** not once, not for a hotfix. the only commit that lands
on main is the initial scaffold. all work happens in worktrees on feature branches, cut from
`development` if it exists, else `main` — never in the main checkout, which the human switches at will.

before every commit, in order:
1. `git status` — confirm nothing sensitive is staged
2. (python) `uv run ruff check . --fix && uv run ruff format .`

commit messages: past tense, lowercase, no trailing period. branches: `feature/`, `fix/`, `chore/`.
never commit `.env`, `*.key`, `*.pem`, `credentials*.yaml`, or anything that looks like a token.
open prs with `gh pr create` (installed, authenticated) — real lowercase title, plain lowercase bullet body.
human merges main. before work that could end in a development merge, ask this session's mode
via AskUserQuestion: free or review. record the explicit answer using
`sh ~/.claude/hooks/session-merge-mode.sh <session_id> free|review` (SessionStart supplies the id).
read the same session state after compaction. a project preference is not consent.
in review mode, finish tests and open the pr, then ask before each merge; a yes covers that one merge.
the mode mirrors the board's merge modes and is kept by the agent; the local hook guards main only.
never force-push to main.

**lowercase.** everything you produce is lowercase, in text and code: replies, docs and headings,
comments, commits, pr text, release notes, ui strings, log messages. case stays only where it
carries meaning — identifiers a language or tool dictates (class names, constants, env vars),
existing names quoted verbatim, text quoted from others.

**releases.** once the human has merged into `main`, draft a release unasked: next tag (pre-1.0:
minor for features or a changed default, patch for fixes only), notes in their voice via
`write-like-fabs` — an upgrading section first (backup, migrations, changed defaults, rebuilds),
then changes by area, every pr since the last tag. `gh release create <tag> --draft --target main`
only; never publish, never push a tag. share the draft link.

**scope.** implement exactly what was asked — no unrequested extras; propose them in one line
instead. if a second attempt at the same bug fails, stop and state the root cause before editing again.

**evidence.** only state a cause, mechanism, or metric backed by a specific log line, code path, or
test output — prefix anything else with "unverified hypothesis:".

**code.** no emojis, anywhere, in any output. comments lowercase, no trailing period, 1-3 lines max
per block, explaining intent plus the few mechanics that matter. never bare `except:`. no credential literals — env vars
or `.env`, never committed.

**python.** always `uv run <script/tool>`, never bare `python`/`python3`. ruff must pass before
every commit. if python appears in a project that has no toolchain yet, set it up rather than
asking: `pyproject.toml` with the tuned ruff config, `uv sync`, `tests/`.

**prose.** anything a person will read — a pull request body, a comment, a doc — says what happened
and what it cost, in plain words. no filler adjectives, no restating the obvious, no summary of a
summary.
