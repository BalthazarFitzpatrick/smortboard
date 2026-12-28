# s15: claude and codex in one vm, sharing one conversation

run live on 2026-12-28. sbx 0.55.2, claude code 2.1.340, codex-cli 0.175.0, macos.

**question:** can two labs' own tools work in one vm, on one conversation that smortboard holds?
**answer:** yes.

| what | measured |
|---|---|
| vm with two secrets | 8.5 s to create |
| a claude haiku turn | 3.0-4.6 s |
| a codex luna turn | 4.2-7.9 s |
| both answer in a json schema | yes, `--json-schema` and `--output-schema` |
| each repeats a word only the other was told | yes, also after a model or effort change |
| the same after both labs' session files were deleted | yes, from smortboard's record alone |
| two claude accounts in one vm | yes, by environment per command |

## what follows from it

- **the record is the source.** a lab's own thread only saves tokens. lost thread: the whole record
  goes in again.
- `codex exec resume <id>` takes `--json`, `--output-schema` and `--ignore-user-config`.
- claude keeps the session id across a model change but loses its cache: 20k tokens written again.
- claude's `total_cost_usd` looked cumulative over a resumed thread while `usage` is per run. codex
  usage is cumulative per thread. both are turned into per-turn numbers.
- context: claude reports it with each reply against `modelUsage.contextWindow`. codex writes
  `token_count` events into its session file, which also hold its limit windows (300 and 10080 min).
- limit windows differ by plan, claude's `rate_limit_event` names the ones an account has. none are
  assumed.
- resuming a claude session that is gone exits with 1.
