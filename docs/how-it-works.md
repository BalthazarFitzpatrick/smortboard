# how it works

## plan mode

`/plan` in a session turns plan mode on: you talk, the planners read the code, ask and object, and nothing
gets built. the frame of the session breathes until it is off again.

![a finished plan in the chat, with accept, revise and reject under it](images/plan.png)

- **who plans.** at least one agent has to be a planner, all of them can be. tick it in the team window
  (`space` `t`) or on an agent (`space` `l`). a session that builds a card has its own planning, so plan
  mode runs in the others.
- **the plan is ready** once the planners have looked at each other's changes, twice at most, and nothing is
  open. then it stands in the chat, with three choices under it, `↑` from the line:
  - **accept** puts its cards on the board and they start by themselves, each once the ones it waits for
    are merged. without github that is once their work is in the base, looked at every minute.
  - **revise** is just writing what should be different.
  - **reject** leaves plan mode, nothing is built. the last accepted plan counts again.
- **everything becomes a card.** something small is one card.
- **the team of the session builds them.** if there is only one agent, the usual team from the settings does.
- **every version stays**, under the agents on the right, with what it changed. `enter` opens one.
- **plan again any time.** the planners read the code as it is now, and what became of each card: what it
  did differently, what you said later, where it is stuck. a card that has started stays as it is; what
  should be different becomes a new card.

## who works on it

exactly one agent builds, and only its changes count. up to three others plan with it, review it, or
both, each in its own copy.

| team | who | planning | review |
|---|---|---|---|
| solo | a builder | low | low |
| pair, the usual one | a builder and one partner | medium | medium |
| trio | a builder and two partners | high | high |

`space` `t` in a session picks a team. change an agent or a dial, then `s` in the same dialog saves it as your own, for
every project. settings hold the team a new card gets.

`space` `n` on an agent gives it another name, up to 24 small letters, digits and dashes. its earlier
messages get the new name too. it works while nobody in the session is at work, and only for this
session.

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
| checking | a pull request is open. `space` `a` accepts, and merges the exact commit that was tested and reviewed |

**an objection needs evidence**: a file, a line, a command. one without does not hold anything up.
**tests have the last word**: an objection that came with a failing test closes when that test passes.

**when it needs you** the card goes to attention and the question stands out in the session. your
answer goes on from the same place and settles what was open. if they cannot
agree on the plan and you are away, they go on only when the choice is easy to undo, and the pull request says so at its top.

## what every agent gets: the kit

mcp servers, skills and hooks, the same for every agent of every lab. one file for all projects,
`~/.config/smortboard/kit.toml` (windows: `%APPDATA%\smortboard\kit.toml`), and one in a repo,
`.smortboard/kit.toml`, on top. the last row of the settings lists all of it with a switch for each.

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

## the models on offer

once a day, when a container is opened, smortboard asks each lab's own tool in it which models it has and
which efforts they take. that runs no turn and uses nothing of your limits. z.ai has no list of its own,
so its models come from [models.dev](https://models.dev), which opencode is built from.

- a new model shows up in the lists by itself. new sessions keep starting with the ones named in
  `smortboard/labs/catalog.json`.
- a lab that does not answer keeps its last list. a model a lab stops naming stays in ours.
- a very new model can need a newer tool than the one in the container.
- your own `catalog.json` in the config folder goes on top of all that.

## what survives

- **a restart.** sessions go on by themselves where they were. one you stopped, or that waits for you,
  stays as it is. after two restarts without any progress it asks.
- **a lost container.** what the builder committed is copied into your repo after every turn, out of
  sight under `refs/smortboard/`, and a new container starts from there.
- **a lost or full conversation.** the record belongs to smortboard. an agent starts over from it and
  from its own handover notes: whole when it is short, else a summary and the latest messages. the summary is only
  a shortcut, the full transcript always stays.

the copies under `refs/smortboard/` stay on your computer. to put the work on origin, `space` `u` in a session pushes its
branch there now, or turns on auto push so every turn home goes up by itself. a card's branch is
pushed anyway when its pull request opens. smortboard never pushes `main`, `master` or `trunk`.

agents answer in markdown, and it is drawn: tables, lists, code, headings, quotes and links, in the
transcript, in plans and on an open card. html in it stays text.

everything a lab's tool printed is in `logs/` beside the database, one file per turn.

## keys

a few keys, the same everywhere. the bottom line shows them.

| key | |
|---|---|
| `,` `.` | slide the board, the session, in and out. nothing else closes them |
| `shift` + up, down | the project above or below |
| arrows | move through what is open. they stop at the edge |
| `enter` | go in: a card's session, a message, the thing itself |
| `space` | what you can do with whatever is picked, a letter for each. `space` `a` accepts a card |
| `space` `s` | in a session: stop everyone, or resume when they are stopped |
| `esc` | one step back |
| any letter | goes into the line at the bottom |

a right click opens the same menu as `space`.

`stop board` at the top right stops every session of every project, and nothing starts by itself, also
after a restart. `resume board` carries on what it stopped. a session you stopped alone stays stopped.

a lane shows its cards whole while they fit. then they overlap, and what still does not fit lies in a
pile above and below, with a count. arrows walk through all of them and the picked card is always
whole. a click on a pile spreads the lane out until you leave it.

## the line

one line at the bottom. in a session it writes to the agents, on the board it finds things.

![the list that opens over the line after a slash](images/line.png)

| you type | |
|---|---|
| text | a message to everyone, or to the agent picked on the right. on the board: a search |
| `@` | the agents. pick one and the message goes to that one alone. on the board it opens their session |
| `/` | everything you can do or go to: first what fits the picked thing, then settings, plan mode, a new card, projects, cards, sessions |

type on after `/` and it narrows down, in one go if you like: `/effort builder low`, `/review high`,
`/hire codex`. `@builder /` shows only what you can do with the builder. what you wrote and did not
send waits in its session.

`/focus` cuts the chat down to what is said to you: your own messages, what an agent addresses to you,
finished plans and questions. steps and the talk among the agents are hidden, not lost: `/focus` again
shows them. it counts for every session in this browser.

## one after another, or all at once

a message to everyone is answered turn by turn: each one reads what the others said first. `space` `b` on
a session without a card, or `/turn based`, turns that off. then all answer at the same time, without
seeing each other, and after that each gets one more turn to react and to change the plan. you get
separate opinions sooner, for about twice the turns. it counts from your next message, in that session.

## naming, ending and deleting a session

`space` `n` on a session gives it another name. its branch and container keep theirs.

`space` on a session. **end** removes its container and keeps the talk. **delete** removes both, and its
plans, for a session without a card; cards that are on the board stay. commits stay on their branch in both
cases. a card's session goes with its card.

## help

`/help` opens a few recipes, one page each: an account, a plan, a card from start to end, a team of three,
skills and tools, and what to set before you walk away. left and right turn the pages.

## settings

`/settings`. the accounts come first: `space` on one uses it for new agents, renews its login or
removes it. **add an account** asks for a name and the login, which goes into a file on this computer
that only you can read. below, per project: the branch work
starts from and goes back to, and does a finished card wait for you. a branch
that does not exist yet can be created there, from `development` or the repo's main branch, and pushed. then the team for a new
card, what happens at a usage limit, how many sessions work at once, and the kit.

## what a repo needs

a session gets its container as soon as it is opened, a card's when the card starts. so what is wrong
with a repo is said before you write. inside, the newest state is read from the repo on this computer,
never from github, because no container has a login there.

a container copies the main folder of a repo, so that folder needs its files checked out. a normal
clone with worktrees beside it is what works best. smortboard looks when a project is added and
again before a container starts:

- **a worktree** is refused, with the path of the main folder to add instead.
- **a repo without files** (a bare one) is refused.
- **a repo git wrongly takes for one without files** can be repaired, with `y` while adding it or
  with `/repair` in the session. it turns `core.bare` off and touches no file and no branch.

the last one is an accident with a known cause. git tells a hook which repo it belongs to in
`GIT_DIR`. during a push from a worktree, a `git init` run by the hook, or by a test it starts, then
hits the real repo and marks it as bare. so a hook that runs tests clears those variables first: `unset
$(git rev-parse --local-env-vars)`.

## security

- **agents work in a virtual machine**, on a clone of the repo. your working folder is mounted read
  only, and what they commit comes back as a branch, nothing else.
- **your logins stay outside.** the machine sees placeholders; sbx puts the real token in on the way
  to that lab's own servers.
- **agents never push.** smortboard does, only the session's own branch, and never with force.
- **never into `main`, `master` or `trunk`**, whatever the settings say.
- **the page** answers only on this machine and only with the key. text from agents is never run as
  code in it.
- what agents may reach on the internet follows the policy of sbx (`sbx policy ls`).

## what was measured

the numbers and dead ends behind this are in [spikes](spikes/), the latest in
[two labs in one vm](spikes/s15-two-labs-one-vm.md). not built yet: a way for a sandboxed agent to
run something on your machine, see [the host broker](plans/host-broker.md).
