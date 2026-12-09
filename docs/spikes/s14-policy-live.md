# s14: tightening one vm's network while it runs

measured 2026-12-10 with sbx v0.55.2, global policy `balanced`.

## question

can smortboard change one vm's egress while it runs, without a restart and without touching other
vms, and read back what was blocked?

decided in advance: a deny takes effect on the next connection; `sbx rm` leaves no rule behind.

## result: pass, with one limit

`balanced` is a default deny plus 196 allow rules (`sbx policy ls`): `pypi.org` 200, `example.com`
403 before any change.

| change on vm `s10e` only | pypi.org | api.anthropic.com | example.com |
|---|---|---|---|
| before | 200 | 401 (reached, no key) | 403 |
| `deny network --sandbox s10e pypi.org` | 403 | 401 | 403 |
| plus `deny ... '**'` | 403 | 403 | 403 |
| `'**'` removed, plus `allow ... example.com` | 403 | 401 | 200 |
| after `sbx rm s10e` | no rule left in `sbx policy ls` | | |

each probe ran right after the rule command; every change applied on the next connection, with no
restart.

## the limit

a deny beats an allow wherever they meet, so a vm cannot be narrowed to an allowlist: `deny '**'`
plus `allow api.anthropic.com` still blocks the api. what works:

- **narrow by name:** deny the hosts a phase must not reach (a reviewer gets `deny github.com`,
  say)
- **widen by name:** a sandbox-scoped allow on top of the global policy (`example.com` above)
- **allowlist-only vms** need a `deny-all` global policy with per-vm allows. that changes every
  other sbx vm on the machine, so it is the operator's call, not smortboard's default

## for the driver

- `policy rm` needs `--force` under `--no-input`, and the rule id from `policy ls`
- `policy log <vm> --json` gives `allowed` and `blocked` lists, each entry with `host`, `count`,
  `first_seen`, `last_seen` and, for a block, `reason` ("no matching allow rule (default deny)").
  the card's ui can name what a run was refused
