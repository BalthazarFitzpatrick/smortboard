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

## the whole path, live on the finished code

same day, with codex-cli 0.180.0 and claude code 2.1.358 in the image `smortboard template build`
made. builder on gpt-6 luna, reviewer on haiku 5.5, a four-file python repo without a remote.

- **a plain card** went from "go" to a tested, reviewed branch in under two minutes.
- **a planted mistake**: the builder alone was told to write its own rounding helper although the repo
  has `round_money`. the reviewer objected on its own and named `shop/money.py:1-4` and a value where
  the two differ (8.925). the builder pushed back that the user had asked for it, and the reviewer
  closed the objection for that reason.
- **talk without a card**: one lab's agent told the other something, which repeated it and checked it.
- a stopped agent went on after a restart of smortboard and still knew the conversation.

not run live: opening and merging a real pull request, a usage limit, a spend cap. tests with a fake
cover them.
