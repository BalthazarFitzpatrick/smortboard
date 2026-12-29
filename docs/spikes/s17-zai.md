# s17: z.ai through opencode

2026-12-29, opencode 2.7.0 in the session image, against a small stand-in server that speaks z.ai's api.
no z.ai account was used, so nothing here says how good the models are.

## why opencode

z.ai's coding plan "may only be used within officially supported tools and products"
([usage policy](https://docs.z.ai/devpack/usage-policy)), and opencode is
[one of them](https://docs.z.ai/devpack/tool/opencode). the policy does not say anything about runs
without a person in front of the screen.

## what holds

| question | answer |
|---|---|
| prompt on stdin, json events | yes, `opencode run --standalone --format json` |
| settings without a file | `OPENCODE_CONFIG_CONTENT` holds all of them |
| the repo's own opencode settings | off with `OPENCODE_DISABLE_PROJECT_CONFIG=1`. its `AGENTS.md` goes off too, so it is named under `instructions` |
| effort | `--model zai-coding-plan/glm-5.4#high`. the plan's models know low, high and max |
| continue a session | `--session <id>`. **an unknown id starts an empty session without a word**, so the adapter looks for the id first |
| hooks | no commands, only plugins. a plugin has to be a folder. throwing in `execute.before` refuses the call, and text added to the result in `execute.after` reaches the model |
| mcp | works. with the action `execute` denied, each tool has its own name, `<server>_<tool>` |
| a reply in a form | not enforced, so the form is asked for in the instructions |
| errors | exit code 0. an `error` event has `provider.auth`, `provider.quota` or `provider.transport` |
| no network | tries again by itself, later each time, so the adapter gives up after a few |
| several at once | three in one container at the same time, no trouble |

it reports the tokens of each step, but no limits.

sbx lets a container reach only well known hosts, and `api.z.ai` is not one of them. so smortboard opens
it for the containers that hold a z.ai account, and does the same for an mcp server that has a key.
