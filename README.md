# smortboard

**you write a card. two agents argue about how to build it, one builds it, the other reviews it.**
they come from any lab you have an account with, work together in one container, and ask you only
when they cannot agree. `main` is off limits to all of them.

![the board on the left and a session on the right: agents, their messages and a question to the user](docs/images/one-view.png)

## how it works

- **one screen per project.** `,` slides the board in from the left, `.` slides a session in from
  the right. `shift` + up or down goes to the next project, `p` shows all of them.
- **a card is a unit of work**, not a small task. open it with `enter`, say go.
- **they argue first.** builder and reviewer each write an approach without seeing the other's, then
  attack each other's. an objection counts only when it names a file or a line. what they agree on is
  written down before a line of code is.
- **the tests decide.** smortboard runs your test command itself on a fresh checkout. an agent saying
  the tests pass is not a pass.
- **a fresh pair of eyes at the end.** the final review sees the card and the diff, not the talk
  before it.
- **then a pull request.** it waits for your yes, or merges by itself if you set the project to free.
- **sessions without a card** are just talk: hire who you want, ask them things.

you manage the crew with keys or commands: `/hire`, `/fire`, `/model`, `/effort`, `/skill`,
`/message`. every lab runs through its own tool. the conversation belongs to smortboard, so agents
from different labs share it, and it outlives any of them.

## start

needs [uv](https://docs.astral.sh/uv/getting-started/installation/), git, docker's
[sbx](https://docs.docker.com/ai/sandboxes/) and the [github cli](https://cli.github.com/).

```bash
git clone https://github.com/BalthazarFitzpatrick/smortboard && cd smortboard
uv sync
uv run smortboard template build
uv run smortboard accounts add claude <name>
uv run smortboard
```

`uv run smortboard check` names whatever is still missing. in the page: `n` adds a project, `,` then
`n` writes a card, `enter` opens it.

## more

- [install](docs/install.md): each step, accounts, coming from the first version
- [how it works](docs/how-it-works.md): what a card goes through, every key and command, security
- [protect main](docs/protect-main.md): keep every agent on your machine off `main`

**beta.** one user, on macos. linux and windows run tests in ci, nobody has run a session there yet.

[mit](LICENSE)
