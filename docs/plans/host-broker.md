# host broker (parked idea)

status: parked by fabian on 2026-12-28. nothing is built. this page keeps the idea so it can be
picked up without the conversation it came from.

## the problem

agents work inside a vm and must stay there. some tests need the real computer: a game, a screen, a
keyboard, a device. first case: wowtomate, a bot that reads the game's pixels and sends key presses.

running the agent's branch on the host would solve it and end the separation, because agent-written
code would then run outside the vm.

## the idea

a small program of ours on the host, the broker, does a fixed list of things on request. an agent
asks for a test, never for a command. the broker is a general part of smortboard and wowtomate is
its first user.

## three levels

1. **in the vm.** unit tests, and decisions replayed against recorded footage. wowtomate has
   `tools/replay_drive.py`; not checked on linux.
2. **live, code stays in the vm (the goal).** the host runs only a trusted "eyes and hands" program:
   frames go in, key presses come out. wowtomate already separates senses, mind and actuator.
3. **live, the branch runs on the host.** only after a yes from fabian, for one exact commit. a spare
   machine is safer.

## how an agent asks

- requests: `start_live_test(commit, scenario, minutes)`, `status`, `stop`. no free-form command
- answer: result, logs, a short clip, stored on the card
- transport, option a: a tool server on the host, registered with `sbx mcp add --command`. sbx's own
  help says such a server runs "on the host with your full permissions", so it has to be ours, small,
  and out of reach of agents
- transport, option b, for a frame stream: one host port, opened with
  `sbx policy allow network localhost:PORT`, reached from the vm as `host.docker.internal`

## rules

- key presses go only to the target window, and only while it is in front. otherwise an agent could
  open a terminal and type its way out of the vm
- a short list of allowed keys, no system shortcuts
- capture only the target window, never the whole screen
- one live test at a time, a time limit, and a stop key for the operator
- text on the screen, such as game chat, is untrusted input
- a throwaway game account: the game's maker bans bots

## not proven

- whether frames reach the vm and key presses come back fast enough. wowtomate's example run uses
  `--hz 10`, so about 100 ms per decision
- whether the image models run fast enough in the vm. if not, they stay on the host as trusted code

## first step when this is picked up

send recorded frames into a vm and time the round trip. no game, no real key presses. the result
decides between level 2 and level 3.
