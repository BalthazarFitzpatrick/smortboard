"""opencode, headless, on z.ai's coding plan: argv, its json events, and what its errors mean

z.ai has no tool of its own and names opencode as one its plan may be used in. all settings go in
through one variable, so nothing of a repo's own opencode setup counts (docs/spikes/s17-zai.md)
"""

import json
import re
from typing import Any

from smortboard.labs.base import AUTH, CRASH, LIMIT, UNREACHABLE, Event, Result, Turn, Window
from smortboard.labs.claude_code import unreachable

PROVIDER, HOST = "zai-coding-plan", "api.z.ai"
KEY_ENV = "SMORTBOARD_ZAI_KEY"
# all three models of the plan have the same size
CONTEXT = 1_000_000
# what opencode 2.7.0 knows by itself; it refuses any other model that is not named in the settings
_SHIPPED = ("glm-5.4", "glm-5.3", "glm-5.3-flash")
_OFF = ("PROJECT_CONFIG", "MODELS_FETCH", "AUTOUPDATE", "CLAUDE_CODE_PROMPT")
# opencode starts an unknown session as a new, empty one and does not say so
_KNOWN = (
    'grep -qa "$1" "$HOME"/.local/share/opencode/opencode.db* 2>/dev/null '
    '|| { echo "no such session" >&2; exit 1; }; shift; exec "$@"'
)
_TOOLS = {
    "shell": ("Bash", "ran", "command"),
    "read": ("Read", "read", "path"),
    "edit": ("Edit", "edited", "path"),
    "write": ("Write", "wrote", "path"),
    "grep": ("Grep", "searched for", "pattern"),
    "glob": ("Glob", "looked for", "pattern"),
    "webfetch": ("WebFetch", "opened", "url"),
    "skill": ("Skill", "used the skill", "id"),
}
# `edit` stands for write too. what is not named here is off, such as questions nobody would answer
_ALLOWED = ("shell", "read", "edit", "grep", "glob", "webfetch", "skill", "external_directory")
_REASONS = {"provider.auth": AUTH, "provider.quota": LIMIT, "provider.transport": UNREACHABLE}
_LIMIT = re.compile(r"\b429\b|usage limit|rate limit|quota", re.IGNORECASE)
# z.ai documents no list of its own. this is the one opencode itself is built from
_LIST = (
    "curl -fsS --max-time 40 https://models.dev/api.json | node -e "
    '\'let s="";process.stdin.on("data",d=>s+=d).on("end",()=>console.log(JSON.stringify('
    f'Object.values(JSON.parse(s)["{PROVIDER}"].models))))\''
)
# it tries again on its own, each time later; after this many the turn is given up
RETRIES = 6


class OpenCode:
    lab = "zai"

    def __init__(self) -> None:
        self._thread: str | None = None
        self._text = ""
        self._error: dict[str, Any] = {}
        self._done = False
        self._tokens = self._context = 0
        self._servers: list[str] = []

    def command(self, turn: Turn) -> list[str]:
        self._thread = turn.thread
        settings = json.dumps(self._settings(turn))
        argv = ["env", *(f"OPENCODE_DISABLE_{name}=1" for name in _OFF)]
        argv += [f"OPENCODE_CONFIG_CONTENT={settings}", "opencode", "run", "--standalone"]
        # the vm is the fence, so nothing inside it asks for permission
        argv += ["--auto", "--format", "json", "--model"]
        argv.append(f"{PROVIDER}/{turn.model}" + (f"#{turn.effort}" if turn.effort else ""))
        if turn.thread:
            return ["sh", "-c", _KNOWN, "sh", turn.thread, *argv, "--session", turn.thread]
        return argv

    def _settings(self, turn: Turn) -> dict[str, Any]:
        system = turn.system
        if turn.schema:
            system += (
                "\n\nyour last message of a turn is only one json object, no other words and no "
                f"code fence. it fits this json schema:\n{json.dumps(turn.schema)}"
            )
        servers = turn.kit.servers if turn.kit else ()
        self._servers = sorted((row["name"] for row in servers), key=len, reverse=True)
        # the last rule that fits wins. `edit` would also bring tools for more working copies
        rules = [("*", "deny"), *((name, "allow") for name in _ALLOWED), ("*worktree*", "deny")]
        rules += [(f"{name}_*", "allow") for name in self._servers]
        named = {} if turn.model in _SHIPPED else {turn.model: {"name": turn.model}}
        found: dict[str, Any] = {
            "update": "disable",
            "snapshot": False,
            # with the repo's own settings off, its instructions have to be named
            "instructions": ["{env:PWD}/AGENTS.md"],
            "providers": {
                PROVIDER: {
                    "settings": {
                        "baseURL": f"https://{HOST}/api/coding/paas/v4",
                        "apiKey": f"{{env:{KEY_ENV}}}",
                    },
                    "models": named,
                }
            },
            "default_agent": "smortboard",
            "agents": {
                "smortboard": {"mode": "primary", "system": system},
                # a name for each session would cost a call of its own
                "title": {"disabled": True},
            },
            "mcp": {"servers": {row["name"]: _server(row) for row in servers}},
            "permissions": [
                {"action": name, "resource": "*", "effect": effect} for name, effect in rules
            ],
        }
        if turn.kit and turn.kit.hooks:
            options = {"servers": self._servers}
            found["plugins"] = [{"package": f"{turn.kit.root}/opencode", "options": options}]
        return found

    def read(self, raw: dict[str, Any]) -> list[Event]:
        kind, part = raw.get("type"), raw.get("part") or {}
        self._thread = raw.get("sessionID") or self._thread
        if kind == "error":
            self._error = raw.get("error") or {"message": "it stopped without saying why"}
            if self._error.get("type") == "provider.auth":
                return [Event("bad_login")]
        elif kind == "retry":
            if (raw.get("attempt") or 0) >= RETRIES:
                self._error = raw.get("error") or {}
                return [Event("give_up")]
        elif kind == "step_finish":
            used = part.get("tokens") or {}
            cache = used.get("cache") or {}
            keys = ("input", "output", "reasoning")
            fresh = sum(int(used.get(key) or 0) for key in keys) + int(cache.get("write") or 0)
            self._tokens += fresh
            self._context = fresh + int(cache.get("read") or 0)
            self._done = part.get("reason") == "stop"
        elif kind == "text" and (part.get("text") or "").strip():
            self._text = part["text"]
            return [Event("text", self._text)]
        elif kind == "tool_use":
            return [self._tool(part)]
        return []

    def _tool(self, part: dict[str, Any]) -> Event:
        tool = str(part.get("tool") or "")
        given = (part.get("state") or {}).get("input") or {}
        if tool in _TOOLS:
            name, verb, key = _TOOLS[tool]
            return Event("tool", f"{verb} {given.get(key) or ''}".strip(), {"tool": name})
        server = next((name for name in self._servers if tool.startswith(f"{name}_")), None)
        name = f"mcp__{server}__{tool[len(server) + 1 :]}" if server else tool
        return Event("tool", f"used {name}", {"tool": name})

    def result(self, exit_code: int, stderr: str) -> Result:
        # an error ends with exit code 0 as well
        ok = self._done and not self._error and exit_code == 0
        text = self._text
        if not ok:
            text = str(self._error.get("message") or stderr.strip()[-600:] or self._text)
        return Result(
            reason=None if ok else self._reason(text),
            text=text,
            reply=_reply(self._text),
            thread=self._thread,
            tokens=self._tokens,
            context_pct=round(100 * self._context / CONTEXT, 1) if self._context else None,
        )

    def _reason(self, text: str) -> str:
        found = _REASONS.get(str(self._error.get("type")))
        if found:
            return found
        if self._error and _LIMIT.search(text):
            return LIMIT
        return UNREACHABLE if unreachable(text) else CRASH

    def probe(self) -> None:
        return None

    def read_probe(self, text: str, result: Result) -> list[Window]:
        return []

    def list_models(self) -> list[str]:
        return ["sh", "-c", _LIST]

    def read_models(self, text: str) -> list[dict[str, Any]]:
        found = []
        for row in json.loads(text):
            options = row.get("reasoning_options") or []
            levels = next((x["values"] for x in options if x.get("type") == "effort"), [])
            label = row["name"].lower().replace("-", " ")
            default = "high" if "high" in levels else None
            found.append(
                {
                    "id": row["id"],
                    "label": label,
                    "effort_levels": levels,
                    "default_effort": default,
                }
            )
        return found


def _reply(text: str) -> dict[str, Any] | None:
    """the form is only asked for here, not enforced, so words or a fence around it are let pass"""
    start, end = text.find("{"), text.rfind("}")
    try:
        found = json.loads(text[start : end + 1])
    except ValueError:
        return None
    return found if isinstance(found, dict) else None


def _server(row: dict[str, Any]) -> dict[str, Any]:
    if row.get("url"):
        # without this it would look for a browser login
        return {"type": "remote", "url": row["url"], "headers": row["headers"], "oauth": False}
    return {"type": "local", "command": list(row["command"]), "environment": row["env"]}
