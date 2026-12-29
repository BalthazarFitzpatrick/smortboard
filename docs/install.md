# install

| what | why |
|---|---|
| [uv](https://docs.astral.sh/uv/getting-started/installation/), git | run smortboard, hold your code |
| docker's [sbx](https://docs.docker.com/ai/sandboxes/) | every session works in its own small virtual machine |
| [github cli](https://cli.github.com/), logged in | opens and merges the pull requests. without it a finished card stays a local branch |
| an account with claude, codex or z.ai | their tools are in the container image, not needed on your machine except to log in once |

## steps

1. **get it.**

   ```bash
   git clone https://github.com/BalthazarFitzpatrick/smortboard && cd smortboard
   uv sync
   ```

2. **sbx.** install it, run `sbx login`, then `sbx ls`. an empty list means it works.

3. **the container image.** `uv run smortboard template build` puts claude code, codex, opencode, node, rust with a c compiler, and codegraph into one
   image. there is no login in it. run it again to get newer versions of claude code and codex.

4. **accounts.** as many per lab as you like. on the page: `/` and "add an account". it asks for a
   name and the login:

   | lab | run this in a terminal | paste |
   |---|---|---|
   | claude | `claude setup-token` | the token it prints |
   | codex | `codex login` | everything in `~/.codex/auth.json` |
   | zai | nothing. make a key on [z.ai](https://z.ai/manage-apikey/apikey-list) | the key |

   z.ai runs on its glm coding plan, through opencode, one of the tools z.ai allows for that plan. its
   limits do not show yet: opencode does not report them.

   `/settings` lists them. `space` on one uses it for new agents, renews or removes it. the same without
   the page:

   ```bash
   uv run smortboard accounts add claude <name>         # paste it, it stays hidden
   uv run smortboard accounts add codex <name> --from ~/.codex/auth.json
   ```

   `accounts use`, `accounts renew` and `accounts remove` do the rest. a key for an mcp server on the
   web: `uv run smortboard secrets add <name>`.

5. **check and start.** `uv run smortboard check`, then `uv run smortboard`. it opens the page with a
   key in the link. a tab opened by hand has no key, so use the printed link.

## a project

`/` and "add a project", or `enter` on the empty page. pick a git repo, then check three things:

- **the branch** work starts from and goes back to. use `development`, not `main`: smortboard never
  merges into `main`, `master` or `trunk`, there a finished card waits for you to merge it.
- **the test command.** it runs in the container on a fresh checkout, so it has to install what it
  needs: `uv run pytest -q` does. the image has python, uv, git, node and rust, but no go or java. without a command, only the reviewer checks.

## from the first version

```bash
uv run smortboard import-v1
```

copies projects and open cards. the old database is only read and stays where it is. accounts carry
over by themselves. closed cards, costs and transcripts do not come along.

## files

| | macos | linux | windows |
|---|---|---|---|
| the board | `~/Library/Application Support/smortboard/board.db` | `~/.local/share/smortboard/board.db` | `%LOCALAPPDATA%\smortboard\smortboard\board.db` |
| the kit | `~/.config/smortboard/kit.toml` | `~/.config/smortboard/kit.toml` | `%APPDATA%\smortboard\kit.toml` |
| skills for every project | `~/.config/smortboard/skills` | `~/.config/smortboard/skills` | `%APPDATA%\smortboard\skills` |
| accounts and the key | `~/.config/smortboard` | `~/.config/smortboard` | `%APPDATA%\smortboard` |

`uv run smortboard export <file>` writes a copy of the board. a flag wins over its variable:
`--db` / `SMORTBOARD_DB`, `--port` / `SMORTBOARD_PORT` (8000), `--host` / `SMORTBOARD_HOST`.
