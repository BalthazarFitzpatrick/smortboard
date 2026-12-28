# smortboard

**you write a card. a small team of agents plans it, one of them builds it, the others review it.**
they come from any lab you have an account with, work together in one container, and ask you only
when they cannot agree. `main` is off limits to all of them.

![the board on the left and a session on the right: agents, their messages and a question to the user](docs/images/one-view.png)

## how it works

- **one screen per project.** `,` slides the board in from the left, `.` slides a session in from
  the right. `shift` + up or down goes to the next project.
- **it starts with a plan.** the plan of a project talks it through with a partner who reads the code. approve it, and it
  becomes cards. one that needs another starts by itself once that one is merged. plan again any time.
- **a card is a unit of work**, not a small task. open it with `enter`, say go.
- **one builds, the others keep it honest.** alone, as a pair or as a trio, with two dials: how much
  they plan before, and how hard they review after. save your own mix as a team.
- **an objection needs evidence**, a file, a line or a failing test. they go on until none is open.
- **the tests decide.** smortboard runs your test command itself on a fresh checkout. an agent saying
  the tests pass is not a pass.
- **a clean memory at the end.** the review sees the card, what done means and the diff, not the talk
  before it.
- **the same tools for everyone.** one file with mcp servers, skills and small hooks reaches every
  agent of every lab. codegraph is on from the start.
- **then a pull request.** it waits for your yes, or merges by itself if you set the project to free.
- **sessions without a card** are just talk: hire who you want, ask them things.

you manage them without leaving the keyboard: `space` shows what you can do with whatever is picked,
`/` in the one line at the bottom does or finds anything, `@` writes to one agent. every lab runs through its own tool. the conversation belongs to smortboard, so agents
from different labs share it, and it outlives any of them.

## start

needs [uv](https://docs.astral.sh/uv/getting-started/installation/), git, docker's
[sbx](https://docs.docker.com/ai/sandboxes/) and the [github cli](https://cli.github.com/).

```bash
git clone https://github.com/BalthazarFitzpatrick/smortboard && cd smortboard
uv sync
uv run smortboard template build
uv run smortboard
```

`uv run smortboard check` names whatever is still missing. the page asks for a project
and an account first. then `/plan` opens its plan, `/new card` writes a card by hand.

## more

- [install](docs/install.md): each step, accounts, coming from the first version
- [how it works](docs/how-it-works.md): what a card goes through, every key and command, security
- [protect main](docs/protect-main.md): keep every agent on your machine off `main`

**beta.** one user, on macos. linux and windows run tests in ci, nobody has run a session there yet.

[mit](LICENSE)
