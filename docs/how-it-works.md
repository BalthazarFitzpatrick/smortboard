# how it works

## the plan

`l` opens the plan of a project: a talk with one or two partners, and beside it the text and the cards
that come out of it. the partners read the code in their own copy and build nothing.

![the talk with a partner on the left, the text of the plan on the right](images/plan.png)

- **both of you write it.** `enter` on the text or a card changes it, `del` drops a card. if you and a
  partner change the same lines at once yours stay, and theirs are shown in the transcript.
- **`a` approves.** first it shows which cards are new, changed or dropped. `enter` puts them on the
  board, `s` also starts them.
- **a card can wait for others.** approved with `s`, it starts by itself once they are merged. without
  github, that is once their work is in the base, looked at every minute. say go in its session to
  start it sooner.
- **come back any time.** the partners read the code as it is now, and what became of each card: what it
  did differently, what you said later, where it is stuck.
- **a card that has started stays as it is.** what should be different becomes a new card.

## who works on it

exactly one agent builds, and only its changes count. up to three others plan with it, review it, or
both, each in its own copy.

| team | who | planning | review |
|---|---|---|---|
| solo | a builder | low | low |
| pair, the usual one | a builder and one partner | medium | medium |
| trio | a builder and two partners | high | high |

`t` picks a team. change an agent or a dial, then `s` in the same dialog saves it as your own, for
every project. settings hold the team a new card gets.

| | planning | review |
|---|---|---|
| low | the builder starts at once | one agent, real bugs only |
| medium | the builder writes a plan that says when it is done, the others object, two rounds at most | everyone who reviews. the builder fixes it or argues back |
| high | everyone proposes without seeing the others, then the same | the same, and in the first round each writes tests that try to break it |

## what a card goes through

| step | what happens |
|---|---|
| to do | written, nothing runs. opening it gives it its team. say go |
| plan | see above. an objection still open goes to you if it is hard to undo |
| build | the builder works through the steps and commits |
| test | smortboard runs the test command on a fresh checkout of what was committed |
| review | with a clean memory: the card, what done means and the diff, not the plan or the talk |
| fix | back to the builder until nobody has an open objection. it asks you after five rounds, or when a round changed nothing |
| checking | a pull request is open. `a` accepts, and merges the exact commit that was tested and reviewed |

**an objection needs evidence**: a file, a line, a command. one without does not hold anything up.
**tests have the last word**: an objection that came with a failing test closes when that test passes.

**when it needs you** the card goes to attention and the question stands out in the session. your
answer goes on from the same place and settles what was open. if they cannot
agree on the plan and you are away, they go on only when the choice is easy to undo, and the pull request says so at its top.

## what every agent gets: the kit

mcp servers, skills and hooks, the same for every agent of every lab. one file for all projects,
`~/.config/smortboard/kit.toml` (windows: `%APPDATA%\smortboard\kit.toml`), and one in a repo,
`.smortboard/kit.toml`, on top. `o`, then `k` lists all of it with a switch for each.

```toml
[mcp.docs]
url = "https://example.com/mcp"
secret = "docs"                 # only its name. `smortboard secrets add docs` asks for the value

[mcp.files]
command = "npx -y some-server"  # runs inside the container

[skills]
off = ["some-skill"]

[[hook]]
when = "turn start"
say = "keep changes small. use codegraph before grep."

[[hook]]
when = "every 25 tools"
say = "read again what done means."

[[hook]]
when = "before tool"
match = "Bash: git push*"
deny = "smortboard pushes, not you"

[[hook]]
when = "after edit"
match = "*.py"
run = "uv run ruff check {file}"

[[hook]]
when = "turn end"
in = "build"                    # plan, build or review. without it: all three
need = "mcp__codegraph__*"      # sent back once when it was not used, then only noted
```

- **codegraph is built in and on.** each working copy has its own index, brought up to date before every
  turn and never committed. `[mcp.codegraph]` with `off = true` turns it off.
- **skills** come from the repo and from your own `~/.claude/skills`. files that look like credentials
  are not copied. agents use them on their own, `/skill` runs one now.
- **a repo's kit cannot name a secret**, so a cloned repo can never send yours anywhere.
- what you turned off in your own file stays off, whatever a repo's file says.
- **a deny is a reminder, not a wall.** it finds `git push` inside longer commands, but an agent that
  wants to get past it can. what holds is that the container has no login to push with.
- a server that does not start is said in the transcript, and the session goes on without it. it is
  tried again after ten minutes.
- not yet: servers that need a login in the browser.

## what survives

- **a restart.** sessions go on by themselves where they were. one you stopped, or that waits for you,
  stays as it is. after two restarts without any progress it asks.
- **a lost container.** what the builder committed is copied into your repo after every turn, out of
  sight under `refs/smortboard/`, and a new container starts from there.
- **a lost or full conversation.** the record belongs to smortboard. an agent starts over from it and
  from its own handover notes: whole when it is short, else a summary and the latest messages. the summary is only
  a shortcut, the full transcript always stays.

everything a lab's tool printed is in `logs/` beside the database, one file per turn.

## keys

`n`, `enter` and `esc` always mean new, in and out. the bottom line shows what works right now.

| key | |
|---|---|
| `,` `.` | board, session |
| arrows | walk through what is open, in the order it stands on screen |
| `shift` + up, down | the project above or below |
| `p` | all projects: `n` adds one, `del` takes one off |
| `1`-`9` | a session |
| `l` | the plan of this project |
| `o` | settings and accounts, then `k` for servers, skills and hooks |
| on a card | `enter` its session, `space` details, `e` change, `a` accept, `x` reject, `del` remove |
| in the plan | `enter` type or change what is picked, `a` approve, `del` drop a card |
| in a session | `enter` type, `h` hire, `f` fire, `e` adjust, `+` `-` effort, `s` skill, `t` team, `v` who talks |

## commands

type `/` for the list. with an agent picked in the roster, commands and messages go to that agent.

| command | |
|---|---|
| `/message <agent> <text>`, `@<agent> <text>` | say something to one agent |
| `/hire`, `/fire` | bring one in, send one home. what it said stays |
| `/model`, `/effort` | takes effect with its next turn |
| `/job` | who builds, and who plans, reviews or does both |
| `/skill` | run a skill from the repo or from your own `~/.claude/skills` |
| `/stop` | stop one agent, or all |
| `/team`, `/save` | bring in a team, save these agents as one |
| `/plan`, `/review` | low, medium or high |
| `/end` | end the session. the container goes, transcript and branch stay |

## settings

four, all in `o`: does a finished card wait for you (per project), the team for a new card, what happens
at a usage limit, how many sessions work at once.

## security

- **agents work in a virtual machine**, on a clone of the repo. your working folder is mounted read
  only, and what they commit comes back as a branch, nothing else.
- **your logins stay outside.** the machine sees placeholders; sbx puts the real token in on the way
  to that lab's own servers.
- **agents never push.** smortboard does, only the card's own branch, and never with force.
- **never into `main`, `master` or `trunk`**, whatever the settings say.
- **the page** answers only on this machine and only with the key. text from agents is never run as
  code in it.
- what agents may reach on the internet follows the policy of sbx (`sbx policy ls`).

## what was measured

the numbers and dead ends behind this are in [spikes](spikes/), the latest in
[two labs in one vm](spikes/s15-two-labs-one-vm.md). not built yet: a way for a sandboxed agent to
run something on your machine, see [the host broker](plans/host-broker.md).
