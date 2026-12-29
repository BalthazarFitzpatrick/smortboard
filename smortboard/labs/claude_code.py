"""claude code, headless: argv, its stream-json output, and what a refusal means"""

import json
import re
from datetime import UTC, datetime, timedelta
from typing import Any

from smortboard.labs.base import AUTH, CRASH, LIMIT, UNREACHABLE, Event, Result, Turn, Window

_SESSION_LIMIT = re.compile(r"limit.*?resets\s+(?P<when>.+?)\s*\(UTC\)", re.IGNORECASE | re.DOTALL)
_UNREACHABLE = re.compile(
    r"unable to connect to (the )?api|connection\s*refused|connection\s*reset|"
    r"\b5\d{2}\b.{0,20}\b(error|status)\b|\boverloaded\b",
    re.IGNORECASE,
)
_WINDOWS = {"five_hour": "5h", "seven_day": "7d"}
# what a tool call is called in the transcript, and which input field says on what
_TOOLS = {
    "Bash": ("ran", "command"),
    "Read": ("read", "file_path"),
    "Edit": ("edited", "file_path"),
    "Write": ("wrote", "file_path"),
    "NotebookEdit": ("edited", "notebook_path"),
    "Grep": ("searched for", "pattern"),
    "Glob": ("looked for", "pattern"),
    "WebFetch": ("opened", "url"),
    "WebSearch": ("searched the web for", "query"),
}


def unreachable(text: str) -> bool:
    return bool(_UNREACHABLE.search(text or ""))


def reset_time(text: str, now: datetime | None = None) -> float | None:
    """the soonest future moment "3:40pm" or "Sep 15" can mean, or None when it cannot be read"""
    match = _SESSION_LIMIT.search(text or "")
    if not match:
        return None
    now = now or datetime.now(UTC)
    when = match.group("when").strip()
    for fmt in ("%I:%M%p", "%I%p"):
        try:
            parsed = datetime.strptime(when.upper().replace(" ", ""), fmt)
        except ValueError:
            continue
        found = now.replace(hour=parsed.hour, minute=parsed.minute, second=0, microsecond=0)
        return (found if found > now else found + timedelta(days=1)).timestamp()
    for fmt in ("%b %d %Y", "%B %d %Y"):
        try:
            parsed = datetime.strptime(f"{when} {now.year}", fmt).replace(tzinfo=UTC)
        except ValueError:
            continue
        return (parsed if parsed > now else parsed.replace(year=now.year + 1)).timestamp()
    return None


class ClaudeCode:
    lab = "anthropic"

    def __init__(self) -> None:
        self._final: dict[str, Any] | None = None
        self._context = 0
        self._bad_login = False
        self._before: dict[str, float] = {}

    def command(self, turn: Turn) -> list[str]:
        self._before = turn.before
        argv = ["claude", "-p", "--output-format", "stream-json", "--verbose"]
        # the vm is the fence, so nothing inside it asks for permission
        argv += ["--dangerously-skip-permissions", "--setting-sources", "project"]
        argv += ["--model", turn.model, "--append-system-prompt", turn.system]
        if turn.effort:
            argv += ["--effort", turn.effort]
        if turn.schema:
            argv += ["--json-schema", json.dumps(turn.schema)]
        if turn.kit:
            servers = {row["name"]: _server(row) for row in turn.kit.servers}
            # strict: the repo's own .mcp.json would give this lab something the other does not have
            argv += ["--mcp-config", json.dumps({"mcpServers": servers}), "--strict-mcp-config"]
            argv += ["--add-dir", turn.kit.root]
            if turn.kit.hooks:
                argv += ["--settings", f"{turn.kit.root}/settings.json"]
        if turn.thread:
            argv += ["--resume", turn.thread]
        return argv

    def read(self, raw: dict[str, Any]) -> list[Event]:
        kind = raw.get("type")
        if kind == "assistant":
            return self._assistant(raw.get("message") or {})
        if kind == "system" and raw.get("subtype") == "api_retry":
            # a 401 is retried ten times over a minute and a half; the login will not heal (s10)
            if raw.get("error_status") == 401:
                self._bad_login = True
                return [Event("bad_login")]
        elif kind == "rate_limit_event":
            return [Event("limits", data={"windows": _windows(raw.get("rate_limit_info") or {})})]
        elif kind == "result":
            self._final = raw
        return []

    def _assistant(self, message: dict[str, Any]) -> list[Event]:
        usage = message.get("usage") or {}
        keys = ("input_tokens", "cache_read_input_tokens", "cache_creation_input_tokens")
        self._context = sum(int(usage.get(key) or 0) for key in keys) or self._context
        events = []
        for block in message.get("content") or []:
            if block.get("type") == "text" and (block.get("text") or "").strip():
                events.append(Event("text", block["text"]))
            elif block.get("type") == "tool_use" and block.get("name") != "StructuredOutput":
                verb, key = _TOOLS.get(block.get("name"), (f"used {block.get('name')}", ""))
                what = str((block.get("input") or {}).get(key) or "")
                data = {"tool": block.get("name")}
                events.append(Event("tool", f"{verb} {what}".strip(), data))
        return events

    def result(self, exit_code: int, stderr: str) -> Result:
        final = self._final
        if final is None:
            reason = AUTH if self._bad_login else CRASH
            return Result(reason=reason, text=stderr.strip()[-600:])
        text = str(final.get("result") or stderr.strip()[-600:])
        usage = final.get("usage") or {}
        total = final.get("total_cost_usd")
        # total_cost_usd counts the whole resumed thread, usage only this turn (measured, s15)
        cost = None if total is None else max(0.0, total - self._before.get("cost", 0.0))
        return Result(
            reason=self._reason(final, text, exit_code),
            text=text,
            reply=final.get("structured_output"),
            thread=final.get("session_id"),
            tokens=sum(
                int(usage.get(key) or 0)
                for key in ("input_tokens", "cache_creation_input_tokens", "output_tokens")
            ),
            cost_usd=cost,
            context_pct=self._percent(final),
            resets_at=reset_time(text),
            totals={"cost": total or 0.0},
        )

    def _reason(self, final: dict[str, Any], text: str, exit_code: int) -> str | None:
        if final.get("api_error_status") == 401 or self._bad_login:
            return AUTH
        failed = bool(final.get("is_error")) or exit_code != 0
        # only a failed run can be a refusal: a finished one may quote any of these words
        if final.get("api_error_status") == 429 or (failed and _SESSION_LIMIT.search(text)):
            return LIMIT
        if not failed:
            return None
        return UNREACHABLE if unreachable(text) else CRASH

    def _percent(self, final: dict[str, Any]) -> float | None:
        sizes = [m.get("contextWindow") or 0 for m in (final.get("modelUsage") or {}).values()]
        size = max(sizes, default=0)
        return round(100 * self._context / size, 1) if size and self._context else None

    def probe(self) -> None:
        return None

    def read_probe(self, text: str, result: Result) -> list[Window]:
        return []

    def list_models(self) -> list[str]:
        """the first handshake of its sdk names the models, and it ends there without a prompt"""
        ask = {"type": "control_request", "request_id": "1", "request": {"subtype": "initialize"}}
        flags = "--input-format stream-json --output-format stream-json --verbose"
        flags += ' --setting-sources "" --strict-mcp-config'
        return ["sh", "-c", f"printf '%s\\n' \"$1\" | claude -p {flags}", "sh", json.dumps(ask)]

    def read_models(self, text: str) -> list[dict[str, Any]]:
        lines = [json.loads(line) for line in text.splitlines() if line.startswith("{")]
        reply = next(line for line in lines if line.get("type") == "control_response")
        found = {}
        for row in reply["response"]["response"]["models"]:
            # some names carry the day they were made: claude-haiku-4-5-20251001
            name = re.sub(r"-\d{8}$", "", row["resolvedModel"])
            family, *version = name.removeprefix("claude-").split("-")
            levels = row.get("supportedEffortLevels") or []
            found[name] = {
                "id": name,
                "label": f"{family} {'.'.join(version)}",
                "effort_levels": levels,
                "default_effort": "medium" if "medium" in levels else None,
            }
        return list(found.values())


def _server(row: dict[str, Any]) -> dict[str, Any]:
    if row.get("url"):
        return {"type": "http", "url": row["url"], "headers": row["headers"]}
    return {"command": row["command"][0], "args": row["command"][1:], "env": row["env"]}


def _windows(info: dict[str, Any]) -> list[Window]:
    found = info.get("unifiedWindows")
    if not isinstance(found, dict):
        found = {info.get("rateLimitType") or "limit": info}
    return [
        Window(
            _WINDOWS.get(name, name.replace("_", " ")), row.get("utilization"), row.get("resetsAt")
        )
        for name, row in found.items()
    ]
