# how it works

## what a card goes through

| step | what happens |
|---|---|
| to do | written, nothing runs. opening it gives it a builder and a reviewer. say go |
| argue | both write an approach without seeing the other's, then object to each other's. two rounds at most |
| design note | what they agreed on, and the steps. an objection still open goes to you |
| build | the builder works through the steps and commits |
| test | smortboard runs the test command on a fresh checkout of what was committed |
| review | the reviewer, with a fresh head: the card, the design note and the diff, not the talk |
| fix | tests or review said no: back to the builder, twice at most, then it asks you |
| checking | a pull request is open. `a` accepts, and merges the exact commit that was tested and reviewed |

**an objection needs evidence**: a file, a line, a command. one without does not hold anything up.

**when it needs you** the card goes to attention and the question stands out in the session. your
answer goes on from the same place, also after a restart. if they cannot agree and you are away, they
go on only when the choice is easy to undo, and the pull request says so at its top.

`t` before the start switches a card to build straight away, without the argument.

## keys

`n`, `enter` and `esc` always mean new, in and out. the bottom line shows what works right now.

| key | |
|---|---|
| `,` `.` | board, session |
| arrows | walk through what is open, in the order it stands on screen |
| `shift` + up, down | the project above or below |
| `p` | all projects: `n` adds one, `del` takes one off |
| `1`-`9` | a session |
| `o` | settings and accounts |
| on a card | `enter` its session, `space` details, `e` change, `a` accept, `x` reject, `del` remove |
| in a session | `enter` type, `h` hire, `f` fire, `e` adjust, `+` `-` effort, `s` skill, `v` who talks, `t` design first or not |

## commands

type `/` for the list. with an agent picked in the roster, commands and messages go to that agent.

| command | |
|---|---|
| `/message <agent> <text>`, `@<agent> <text>` | say something to one agent |
| `/hire`, `/fire` | bring one in, send one home. what it said stays |
| `/model`, `/effort`, `/mode` | takes effect with its next turn. modes: plan, edit, review |
| `/skill` | run a skill from the repo or from your own `~/.claude/skills` |
| `/stop` | stop one agent, or all |
| `/team` | without a card: work together, or split the work |
| `/design` | with a card, before it starts: argue first, or build straight away |
| `/end` | end the session. the container goes, transcript and branch stay |

## settings

four, all in `o`: does a finished card wait for you (per project), what happens at a usage limit, a
spend cap per card, how many sessions work at once. the cap counts what a lab reports. claude reports
a cost, codex does not, so a codex agent never reaches it.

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
