# s13: session status from claude's hooks

measured 2026-12-10 with sbx v0.55.2, claude 2.1.340 on haiku, an interactive session in tmux (s11).

## question

can the host learn, within a second, when an interactive session starts working, stops and waits,
or goes idle, plus its model and cost, without polling the screen?

decided in advance: start, prompt, stop and idle each reach the host in under 1s; model and cost
arrive with them.

## result: pass

one stdlib script in the vm (`~/.smortboard/hook.py`) serves as both claude's hook and its
statusline. it appends one json line per event to `~/.smortboard/status.jsonl` and prints nothing.
the keepalive exec that s11 needs anyway is `tail -n0 -F` on that file, so it carries the status
stream to the host for free.

| event (claude hook) | means | reached the host after |
|---|---|---|
| `SessionStart` | tui up | 111ms |
| `UserPromptSubmit` | working | 197ms |
| `Stop` | answered, waiting for you | 234ms |
| statusline change | model, cost, duration, context % | 74ms to 917ms |
| `Notification` `idle_prompt` | waiting for 60s | about 60s after `Stop` (run 1) |

vm and host clocks differed by 4-5ms, so the lags are real. the slowest line fits `tail`'s 1s
poll interval; `tail -s 0.2` or a fifo would close that gap.

## what it showed

- the session's name reaches the hook through the environment: `tmux new-session -e
  SMORTBOARD_SESSION=<id>`. claude passes it on to every hook it runs
- `Stop` carries `last_assistant_message`, and `UserPromptSubmit` carries `prompt`. a tile can show
  the last answer without reading the screen
- the statusline payload carries `model.id`, `cost.total_cost_usd`, `cost.total_duration_ms` and
  `context_window.used_percentage`: the card meta line of style c (model, cost, time) comes from
  here for sessions. it runs often, so the script writes a line only when model, cost or context
  change
- the template's own `settings.json` points every hook at `/usr/local/bin/sbx-claude-hook`, which
  feeds docker's desktop app. smortboard replaces that file in the vm
- hooks use the user-scope `settings.json`; headless runs load project settings only (s12), so they
  stay quiet

## open

codex: its `notify` hook was not tested, because there is no live codex login (s10).
