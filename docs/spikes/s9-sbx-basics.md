# s9: sbx basics on this mac

measured 2026-12-09 with sbx v0.55.2 on macos, apple silicon, 10 cores. global network policy
`balanced`, telemetry off (`sbx settings set telemetry.disabled true`).

## question

can sbx create, run, stop, restart and remove a vm fast enough for one vm per card, and can a
template carry everything a card needs?

decided in advance: create under 10s, stop and restart under 5s, the repo's test command runs inside.

## result: pass

| step | time |
|---|---|
| create `shell`, `--clone` of a fixture repo | 4.2s |
| create from the saved template | 2.6s (3.6s with `--clone`) |
| exec `true`, warm | 0.2s |
| stop | 0.2s |
| restart (exec on a stopped vm) | 1.2-1.3s |
| rm | 0.3s |
| `template save` (vm stopped first) | 14s |
| `uv run --with pytest pytest -q` on the fixture, inside | 1.3s, 1 passed |

## what the images hold

- all three agent images (`shell`, `claude`, `codex`) are debian (docker hardened images), kernel
  `7.0.14-sailor.8-arm64-16k`, user `agent` (uid 1000) with passwordless sudo and the docker group,
  10 cpus, 12 gb memory by default
- every image has git 2.47.3, python 3.14.10, tmux 3.5a, uv, curl. no node
- `claude` image: claude code 2.1.340. `codex` image: codex-cli 0.175.0 (a standalone musl binary
  in `~/.codex/packages/standalone/...`). neither has the other cli
- `TERM` is empty under `sbx exec`; the relay sets `xterm-256color`

## one template for both labs

a card mixes labs (worker on one, reviewer on another), so its vm needs both clis. built without a
docker daemon:

1. `sbx create claude` and `sbx create codex`
2. `sbx exec s9-codex tar -C /home/agent -cf - .codex/packages | sbx exec -i s9-claude tar -C /home/agent -xf -`
   (420 mb in 3s; `sbx exec` stdout and stdin are byte-clean)
3. link `codex` into `~/.local/bin`
4. `sbx stop`, then `sbx template save --no-input s9-claude smortboard-card:s9`. a running vm makes
   `save` prompt, which `--no-input` turns into an error
5. `sbx create --template smortboard-card:s9 --pull never shell <repo>` runs both clis, tmux and python

no credential is baked in: `sbx secret ls` was empty, and the vm's `GH_TOKEN` (40 chars) is the
proxy placeholder.

## clone mode

- the vm's workdir is the host repo's absolute path; the host repo is mounted read-only at
  `/run/sandbox/source` and is the clone's `origin`
- the host gains a remote `sandbox-<name>` with url `/sandbox/<name>`. a fetch of
  `refs/heads/card/1:refs/heads/card/1` worked, and also wrote `sandbox-<name>/card/1` and
  `refs/sandboxes/<name>/card/1` from the remote's own refspecs
- `rm` removes the remote

## state

- files in `$HOME` and `/tmp` survive stop and restart
- there is no `sbx start`; `sbx exec` on a stopped vm starts it

## driver fixes this confirmed

- `--no-input` right after the verb is accepted by `create`, `exec`, `stop`, `rm`, `ls`, `template save`
- `sbx ls --json` is a bare list of `{name, id, agent, status, last_used_at, mounts, workspaces,
  created_at}`; status is `running` or `stopped`. `parse_ls` already reads that
- `sbx create` fails until a global policy exists: `sbx policy init balanced|deny-all|allow-all`.
  a fresh machine needs that once; smortboard's preflight should name it
