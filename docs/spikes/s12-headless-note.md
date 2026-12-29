# s12: a headless run in a vm, with a note mid-run

measured 2026-12-10 with sbx v0.55.2, claude 2.1.340 on haiku, credentials as in s10. script:
`engine.session.HeadlessSession` with `SbxDriver` and today's `ClaudeCodeAdapter` (stream-json in
and out, `acceptEdits`, the v1 tool list).

## question

does a `-p` run inside a vm stream its events back through `sbx exec -i`, take a note written to its
stdin while it works, and end with a result the adapter classifies?

decided in advance: events arrive while the run works, the note's effect shows up in the files, the
outcome is `done` with exit 0.

## result: pass, two runs alike

| check | run 1 | run 2 |
|---|---|---|
| first event after start | - | 2.63s |
| whole run | about 12s | 13.0s |
| note sent at the first `Write` of `step1.txt` | yes | 2.63s, accepted |
| `NOTE.txt` = `steer` | yes | yes |
| `step1.txt`..`step5.txt` hold 1..5 | yes | yes |
| outcome | done, exit 0 | done, exit 0, reason none |

event counts in run 2: 7 `tool_use`, 6 `assistant_text`, 1 `rate_limit`, 1 `usage`, 1 `result`.

## what it showed

- the run is its own exec, so the vm stays up for its whole length without a keepalive (s11)
- the note lands while tools are still running. in run 1 claude finished the five files, then said
  "now the NOTE.txt you asked for in your message", wrote it, and only then ran the final `Glob`. it
  does not interrupt a tool call; it is read at the next turn boundary
- `--setting-sources project` keeps the vm's user `settings.json` (hooks, statusline, s13) out of
  headless runs, so status hooks only fire for interactive sessions
- the v1 adapter argv works unchanged inside the vm. the vm is the permission boundary now, so
  `acceptEdits` plus a tool list could become `bypassPermissions`. that is u6's decision, not this
  spike's

## carried over from s10

a 401 makes claude retry ten times with backoff before the result arrives. the adapter should read
the first `api_retry` event with `error_status` 401 as a credential failure and stop the run, or a
dead credential costs a card about a minute and a half per role.
