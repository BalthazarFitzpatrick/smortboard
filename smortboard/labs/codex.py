"""codex, headless: argv, its json events, and the session file that holds context and limits"""

import json
import re
import shlex
from typing import Any

from smortboard.labs.base import (
    AUTH,
    CRASH,
    LIMIT,
    UNREACHABLE,
    Event,
    Result,
    Turn,
    Window,
    window_name,
)
from smortboard.labs.claude_code import unreachable

_SHELL = re.compile(r"^(?:/\S*/)?(?:ba|z)?sh -l?c (?P<command>.+)$", re.DOTALL)
_BAD_LOGIN = re.compile(r"\b401\b|unauthorized|not logged in|authentication failed", re.IGNORECASE)
_LIMIT = re.compile(r"\b429\b|usage limit|rate limit|quota exceeded", re.IGNORECASE)


def shell_text(command: Any) -> str:
    """what the agent typed, without the `sh -lc '...'` codex wraps around it"""
    text = " ".join(command) if isinstance(command, list) else str(command or "")
    match = _SHELL.match(text)
    if not match:
        return text
    try:
        return shlex.split(match.group("command"))[0]
    except (ValueError, IndexError):
        return match.group("command")


class Codex:
    lab = "openai"

    def __init__(self) -> None:
        self._thread: str | None = None
        self._text = ""
        self._error = ""
        self._done = False
        self._usage: dict[str, int] = {}
        self._before: dict[str, float] = {}

    def command(self, turn: Turn) -> list[str]:
        self._before = turn.before
        self._thread = turn.thread
        argv = ["codex", "exec", *(["resume"] if turn.thread else []), "--json"]
        # the vm is the fence, so codex's own sandbox and approvals stay out of the way
        argv += ["--ignore-user-config", "--dangerously-bypass-approvals-and-sandbox"]
        argv += ["--skip-git-repo-check", "--model", turn.model]
        argv += ["-c", "developer_instructions=" + _toml(turn.system)]
        for row in turn.kit.servers if turn.kit else ():
            argv += ["-c", f"mcp_servers.{row['name']}={_server(row)}"]
        if turn.kit and turn.kit.hooks:
            # without this flag codex skips the hooks and does not say so (s16)
            argv.append("--dangerously-bypass-hook-trust")
        if turn.effort:
            argv += ["-c", "model_reasoning_effort=" + _toml(turn.effort)]
        if turn.schema_path:
            argv += ["--output-schema", turn.schema_path]
        return [*argv, *([turn.thread] if turn.thread else []), "-"]

    def read(self, raw: dict[str, Any]) -> list[Event]:
        kind, item = raw.get("type"), raw.get("item") or {}
        if kind == "thread.started":
            self._thread = raw.get("thread_id")
        elif kind == "error":
            self._error = str(raw.get("message") or "")
        elif kind == "turn.failed":
            self._error = str((raw.get("error") or {}).get("message") or self._error)
        elif kind == "turn.completed":
            self._done, self._usage = True, raw.get("usage") or {}
        elif kind == "item.started" and item.get("type") == "command_execution":
            return [Event("tool", f"ran {shell_text(item.get('command'))}", {"tool": "Bash"})]
        elif kind == "item.started" and item.get("type") == "mcp_tool_call":
            name = f"mcp__{item.get('server')}__{item.get('tool')}"
            return [Event("tool", f"used {name}", {"tool": name})]
        elif kind == "item.completed" and item.get("type") == "file_change":
            paths = [str(change.get("path")) for change in item.get("changes") or []]
            return [Event("tool", "edited " + ", ".join(paths), {"tool": "apply_patch"})]
        elif kind == "item.completed" and item.get("type") == "agent_message":
            self._text = item.get("text") or ""
            return [Event("text", self._text)]
        return []

    def result(self, exit_code: int, stderr: str) -> Result:
        # codex counts the whole thread, so a turn is the difference to the last one
        used = self._usage
        fresh = int(used.get("input_tokens") or 0) - int(used.get("cached_input_tokens") or 0)
        total = fresh + int(used.get("output_tokens") or 0)
        ok = self._done and exit_code == 0
        text = self._text if ok else (self._error or stderr.strip()[-600:] or self._text)
        try:
            reply = json.loads(self._text)
        except json.JSONDecodeError:
            reply = None
        return Result(
            reason=None if ok else _reason(text),
            text=text,
            reply=reply if isinstance(reply, dict) else None,
            thread=self._thread,
            tokens=max(0, total - int(self._before.get("tokens", 0))),
            totals={"tokens": total},
        )

    def probe(self) -> list[str] | None:
        """the session file has the context size and the limit windows; the json events do not"""
        if not self._thread:
            return None
        find = f'find "$CODEX_HOME/sessions" -name "*{self._thread}*" | tail -1'
        return ["sh", "-c", f'f=$({find}); [ -n "$f" ] && grep token_count "$f" | tail -1']

    def read_probe(self, text: str, result: Result) -> list[Window]:
        try:
            payload = json.loads(text)["payload"]
        except (ValueError, KeyError, TypeError):
            return []
        info = payload.get("info") or {}
        size, last = info.get("model_context_window"), info.get("last_token_usage") or {}
        if size and last.get("total_tokens"):
            result.context_pct = round(100 * last["total_tokens"] / size, 1)
        windows = []
        for block in ("primary", "secondary"):
            row = (payload.get("rate_limits") or {}).get(block)
            if row and row.get("window_minutes"):
                used, resets = row.get("used_percent"), row.get("resets_at")
                share = None if used is None else used / 100
                windows.append(Window(window_name(row["window_minutes"]), share, resets))
                if result.reason == LIMIT and (used or 0) >= 100:
                    result.resets_at = max(result.resets_at or 0, resets or 0) or None
        return windows

    def list_models(self) -> list[str]:
        return ["codex", "debug", "models"]

    def read_models(self, text: str) -> list[dict[str, Any]]:
        return [
            {
                "id": row["slug"],
                # GPT-6.3-Astra reads as gpt-6.3 astra
                "label": re.sub(r"(?<=\d)-(?=[a-z])", " ", row["display_name"].lower()),
                "effort_levels": [level["effort"] for level in row["supported_reasoning_levels"]],
                "default_effort": row.get("default_reasoning_level"),
            }
            for row in json.loads(text)["models"]
            if row.get("visibility") == "list"
        ]


def _server(row: dict[str, Any]) -> str:
    """as an inline toml table; a json string is a toml string too"""

    def table(values: dict[str, Any]) -> str:
        return "{" + ",".join(f"{_toml(k)}={_toml(v)}" for k, v in values.items()) + "}"

    if row.get("url"):
        return f"{{url={_toml(row['url'])},http_headers={table(row['headers'])}}}"
    program, args = _toml(row["command"][0]), _toml(row["command"][1:])
    return f"{{command={program},args={args},env={table(row['env'])}}}"


def _reason(text: str) -> str:
    if _LIMIT.search(text):
        return LIMIT
    if _BAD_LOGIN.search(text):
        return AUTH
    return UNREACHABLE if unreachable(text) else CRASH


def _toml(value: object) -> str:
    """json reads as toml, except for its escapes of characters beyond the first 65536"""
    return json.dumps(value, ensure_ascii=False)
