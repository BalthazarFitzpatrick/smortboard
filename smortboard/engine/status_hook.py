"""status hook: runs inside the vm as claude's hook and statusline, stdlib only (s13)

appends one json line per event to the status file, which the host tails through the vm's
keepalive exec. it prints nothing, so claude draws no statusline and sees no hook output
"""

import json
import os
import sys
import time

STATUS = os.path.expanduser("~/.smortboard/status.jsonl")


def hook_line(payload: dict, session: str | None) -> dict:
    line = {
        "session": session,
        "at": round(time.time(), 3),
        "event": payload.get("hook_event_name"),
    }
    if payload.get("notification_type"):
        line["kind"] = payload["notification_type"]
    if payload.get("last_assistant_message"):
        line["text"] = str(payload["last_assistant_message"])[:2000]
    return line


def status_line(payload: dict, session: str | None) -> dict:
    cost = payload.get("cost") or {}
    return {
        "session": session,
        "at": round(time.time(), 3),
        "event": "status",
        "model": (payload.get("model") or {}).get("id"),
        "cost_usd": cost.get("total_cost_usd"),
        "duration_ms": cost.get("total_duration_ms"),
        "context_pct": (payload.get("context_window") or {}).get("used_percentage"),
    }


def changed(line: dict, session: str | None) -> bool:
    """the statusline runs often; only a new model, cost or context figure is worth a line"""
    key = json.dumps([line["model"], line["cost_usd"], line["context_pct"]])
    marker = os.path.join(os.path.dirname(STATUS), f".last-{session or 'none'}")
    try:
        with open(marker, encoding="utf-8") as handle:
            if handle.read() == key:
                return False
    except OSError:
        pass
    with open(marker, "w", encoding="utf-8") as handle:
        handle.write(key)
    return True


def main(argv: list[str]) -> int:
    try:
        payload = json.load(sys.stdin)
    except ValueError:
        return 0
    session = os.environ.get("SMORTBOARD_SESSION")
    if argv[:1] == ["status"]:
        line = status_line(payload, session)
        if not changed(line, session):
            return 0
    else:
        line = hook_line(payload, session)
    os.makedirs(os.path.dirname(STATUS), exist_ok=True)
    with open(STATUS, "a", encoding="utf-8") as handle:
        handle.write(json.dumps(line) + "\n")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
