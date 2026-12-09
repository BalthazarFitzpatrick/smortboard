# s11: an interactive tui in a vm, through the relay

measured 2026-12-10 with sbx v0.55.2 on macos, vm from template `smortboard-card:s9`, claude 2.1.340
on haiku, credentials as in s10. script: `engine.session.InteractiveSession` plus
`engine.relay` framing over `SbxDriver.open` (`sbx exec -i`, no tty).

## question

can the host drive claude's own tui inside a vm through the relay, detach and reattach without
losing the session, and resize it live?

decided in advance: keystroke echo under 50ms, reattach shows the earlier conversation, a resize
frame changes the tmux window size.

## result: pass, with one lifecycle rule

| check | result |
|---|---|
| attach to first output | 0.13s (both attaches) |
| keystroke echo through relay, tmux and claude (10 samples) | 5.5ms median, 6.2ms max |
| typed prompt answered on screen | yes |
| detach (close the relay's stdin) | relay exits 0, tmux session alive |
| 45s later, keepalive held | vm `running`, session alive |
| reattach redraw holds the earlier answer | yes |
| resize frame 100x30, then a live 140x45 | window 100x29, then 140x44 (tmux status line takes a row) |
| keepalive closed | vm stopped after 31.3s, tmux session gone |
| `claude -p --continue` after the stop | answered from the earlier conversation |

## the lifecycle rule: sbx stops an idle vm after 30s

the daemon log says it plainly: `session disconnected, deferring auto-stop` with `delay` 30s, then
`auto-stopped runtime after last session disconnected`. "session" is any `sbx exec`. there is no
setting for it (`sbx settings ls`, `create --help`).

- a tmux session only lives while something holds an exec open. smortboard keeps one keepalive per
  vm that should stay up: `sbx exec -i <vm> cat`, which ends on its own when smortboard dies and its
  pipe closes
- a headless run is its own exec, so it needs no keepalive
- a stopped vm keeps its disk: claude's conversation files survive, and `claude --continue`
  resumes. after a smortboard restart longer than 30s, an interactive session comes back by
  relaunching the tui with `--continue`, not by reattaching
- this replaces the plan's "tmux outlives any host restart": it outlives a browser tab and a short
  restart, not a long one

## what claude asks on first launch in a fresh path

- the template's `~/.claude.json` trusts only the path it was saved from. any other workdir opens the
  "is this a project you trust?" dialog, whose default is "no, exit": an enter there ends claude
  and the tmux server with it. v2 seeds `projects.<workdir>.hasTrustDialogAccepted` before launch,
  the way the claude kit's own install hook does
- claude 2.1.340 also showed a one-time announcement ("autocompact now defaults to 400k"). typed text
  queues behind it ("waiting in the prompt"), so nothing is lost, but the first enter answers the
  dialog. in a person's tile that is fine; mission control's `send` should check the screen first

## left to u5

the browser tile prefix `ctrl+;` is caught by the tile layer in the capture phase before xterm.js
sees it, and tmux keeps its own prefix `ctrl+b`, so the two do not meet. that needs the browser to
prove, not this spike.
