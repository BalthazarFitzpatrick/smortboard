# s10: credentials into a vm without the vm holding them

measured 2026-12-09 with sbx v0.55.2 on macos, template `smortboard-card:s9`, global policy
`balanced`. decision from the operator: smortboard's mode-600 profile files stay the source of truth;
sbx only delivers.

## question

can a vm run claude and codex on a smortboard profile while the vm only ever holds placeholders,
with one account per vm and no global secret?

decided in advance: both clis answer a one-word prompt from inside; a scan of the vm finds no token.

## result: pass (codex proven 2026-12-10 after a fresh login)

| check | result |
|---|---|
| claude `-p` on profile `balthazarfitzpatrick`, custom secret | `pong` in 3.3s |
| token scan, vm filesystem (1.68 gb tar, `/proc` `/sys` `/dev` left out) | 0 hits |
| token scan, every process's `environ` and `cmdline` | 0 hits |
| scanner positive control (token inside 5 mb of noise) | 1 hit |
| built-in `anthropic` secret with the same profile | 401 `invalid x-api-key` |
| codex on profile `bf_openai`, first try | 401: the stored login was dead (below) |
| codex after a fresh login, placeholder auth.json + custom secret | `pong` in 4.8s |
| token scan after the codex run (1.68 gb + process env) | 0 hits for access, refresh and id-token signature |
| host refresh through `cred_helper` | refresh token rotated, profile written back at mode 600 |
| `sbx rm` removes that sandbox's secrets | yes, including one set before create |

## what works for claude

the profile holds a claude setup token (`sk-ant-oat...`, 108 chars). the built-in service secret is
the wrong tool for it:

- `sbx secret set anthropic --sandbox <vm> --command ...` makes the claude kit pick `apikey` mode
  (`SBX_CRED_ANTHROPIC_MODE=apikey`, from `/usr/share/sandbox/kit/claude/kit.yaml`). the proxy then
  puts the token in `x-api-key`, which the api refuses: `401 invalid x-api-key`
- the kit's `oauth` mode expects a full login (access plus refresh token, refreshed by sbx's own
  token manager against `platform.claude.com`), which a setup token is not
- claude in `-p` retries a 401 ten times with backoff (`api_retry` events in stream-json, attempt 7
  at about 40s) before giving up. a headless run must read the first 401 retry as a credential
  failure instead of waiting it out

a custom secret does it:

```
sbx secret set-custom --sandbox <vm> --host api.anthropic.com --header Authorization \
  --env CLAUDE_CODE_OAUTH_TOKEN --command '<abs uv> run --project <abs install> python <abs helper> anthropic <profile>'
```

- the vm gets `CLAUDE_CODE_OAUTH_TOKEN=sbx-cs-<rand>`; claude sends `Authorization: Bearer <placeholder>`
  and the proxy swaps the placeholder for the real token on `api.anthropic.com` only
- the env var is set at create, so the secret goes in **before** `sbx create`. `--sandbox <name>`
  is accepted for a sandbox that does not exist yet
- the helper reads the profile file on the host each time sbx resolves it and writes only the token
  to stdout. sbx refuses a relative helper path; the helper and what it loads must sit outside any
  writable vm mount (clone mode mounts the repo read-only, which is allowed)
- custom secrets default to `--refresh on-demand`; the driver should pass an explicit `--refresh`

## codex: the mechanism, and why it is not proven yet

codex on a chatgpt login sends `Authorization: Bearer <access token>` to `chatgpt.com`, and on a 401
or an expired token it refreshes against `https://auth.openai.com/oauth/token` with the refresh
token in the request body. the proxy only rewrites headers, so the vm cannot refresh through a
placeholder. what was built:

- `~/.codex/auth.json` in the vm holds only placeholders: an unsigned jwt with the access token's
  claims and `exp` ten years out (a plain string made codex refresh before its first call; the
  jwt shape stopped that), a refresh placeholder, and the id token's claims with the signature
  dropped. `account_id` stays, it is no credential
- `sbx secret set-custom --host chatgpt.com --header Authorization --placeholder <that jwt>`
  with the helper as `--command`
- the helper refreshes on the host when the access token is under 10 minutes from expiry (client
  id `app_EMoamEEZ73f0CkXaXp7hrann`, read from the codex 0.160.0 binary) and writes the new login
  back to the profile file with `profiles.write_token_file`

the profile `bf_openai` could not test it: its access token expired 2026-10-14 (last refresh
2026-10-04), and the host refresh got `http 401`. the file was left unchanged.

unverified hypothesis: v1 writes the whole login into each container, codex refreshes there, and
the rotated refresh token dies with the container, which leaves the stored one revoked. if so,
every codex profile in v1 stops working ten days after import. the host-side refresh above fixes
that by keeping one refresh chain, owned by the profile.

## what v2 takes from this

- one custom secret per lab per vm, registered before create, removed with the vm. never a global
  secret, never the built-in `anthropic` or `openai` service
- the jwt placeholder's claims show up in `sbx secret ls` (email, name, plan). keep only the claims
  codex reads
- a reused vm name inherits a secret left behind by a failed create; the driver removes secrets on
  a failed create
- a profile the operator also uses on the host must not share a refresh chain with it: import a
  separate login (`CODEX_HOME=<new dir> codex login`), or the two refreshes revoke each other
- open: windows `--command` behaviour, codex end to end on a live login

## codex, proven (2026-12-10)

the operator signed in once more into a separate codex home (`CODEX_HOME=/tmp/sb-codex codex
login`), and that login went into `bf_openai` unprinted. then, through `engine.credentials.deliver`
and `SbxDriver.create`:

- `codex exec` in the vm answered `pong` in 4.8s. the vm's `~/.codex/auth.json` still held only
  placeholders afterwards; codex did not try to refresh
- a forced host refresh (`cred_helper.chatgpt_access` with the expiry window widened) got a new
  access and refresh token from `auth.openai.com/oauth/token` and wrote them back; codex in a new vm
  worked on the refreshed login
- `codex exec` waits for stdin to close ("reading additional input from stdin") when stdin is not
  a terminal. under `sbx exec` without `-i` it waits forever. `HeadlessSession` opens with `-i` and
  closes stdin for a lab without live steering: codex through it on `gpt-6-luna` ended `done` in
  2.6s (assistant text, usage, result)
- a model outside what a chatgpt login allows fails the turn at once: `gpt-5.4-mini` gave "not
  supported when using codex with a chatgpt account"; the catalog's models are the ones to use
- the adapter still passes `writable_roots=["/workspace/.git"]`, the v1 container's path; the vm's
  workspace path differs, so u6 has to set it from the vm
