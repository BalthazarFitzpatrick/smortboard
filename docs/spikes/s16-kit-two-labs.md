# s16: one kit of mcp servers, skills and hooks for claude and codex

run live on 2026-12-28. sbx 0.55.2, claude code 2.1.358 on haiku 5.5, codex-cli 0.180.0 on gpt-6 luna,
macos on apple silicon, on a clone of this repo.

**question:** can both labs use the same mcp server, the same skill and the same hook script in one vm?
**answer:** yes, with one script and one skill folder. only the way they are handed over differs.

| what | claude | codex |
|---|---|---|
| mcp server | `--mcp-config <file> --strict-mcp-config` | `-c 'mcp_servers.<name>={command="..",args=[..]}'` |
| hooks | `--settings <file>` | the same json as `$CODEX_HOME/hooks.json`, plus `--dangerously-bypass-hook-trust` |
| skills | `--add-dir <kit>`, folder `<kit>/.claude/skills` | `~/.agents/skills` |
| called codegraph | yes | yes |
| a deny stopped `git push`, reason shown to the agent | yes | yes, also on a resumed thread |
| extra text after a tool call reached the agent | yes | yes |
| read a second file beside `SKILL.md` | yes | yes, in 2 of 3 runs |

both work beside the flags in use today, `--setting-sources project` and `--ignore-user-config`.
the third codex run answered that it could not access the skill and made no attempt to read it.

## what to know

- **without the trust flag codex skips the hooks and says nothing.** the push went through to git.
- **codex says nothing about an mcp server that does not start.** claude's `system/init` event has
  `status: failed`. so smortboard has to try the servers itself.
- the hook script gets the same fields from both: `hook_event_name`, `tool_name`, `tool_input`, `cwd`.
  the shell is `Bash` in both, mcp tools are `mcp__<server>__<tool>` in both.
- codex reports an mcp call as an `mcp_tool_call` item with `server` and `tool`.

## codegraph 1.6.7 on this repo, 66 files

| step | time |
|---|---|
| `init --local-only` | 0.8 s |
| `sync`, nothing changed | 0.2 s |
| `sync` after one changed file | 0.3 s |
| a second clone with the index copied over, then `sync` | 0.2 s |

- the index is 4.6 mb and never shows in `git status`.
- the image grows by about 300 mb for codegraph, which brings its own node.
- `smortboard template build` adds node 24.24.0 and codegraph, both pinned by sha256. `npm install`
  works inside the vm.

not run: an mcp server on the web with a key, and codegraph on a large repo.
