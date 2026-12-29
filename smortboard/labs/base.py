"""the neutral contract between smortboard and a lab's own command line tool

one adapter per lab. an adapter only builds argv and reads output: smortboard owns the
conversation, so a lab's thread is a way to save tokens and never the source
"""

from dataclasses import dataclass, field
from typing import Any, Protocol

# why a turn did not end well
LIMIT, CRASH, UNREACHABLE, AUTH = "USAGE_LIMIT", "CRASH", "API_UNREACHABLE", "BAD_LOGIN"


@dataclass(frozen=True)
class TurnKit:
    """mcp servers, skills and hooks as they lie in the vm; root is an absolute path there"""

    root: str
    # {name, command, env} or {name, url, headers}
    servers: tuple[dict[str, Any], ...] = ()
    hooks: bool = False


@dataclass(frozen=True)
class Turn:
    """one run of one agent; the prompt goes in on stdin, since argv caps out at 128 kb"""

    system: str
    model: str
    effort: str | None = None
    schema: dict[str, Any] | None = None
    # the same schema as a file inside the vm, for a tool that wants a path
    schema_path: str | None = None
    # the lab's own thread to continue, or None to start from smortboard's record
    thread: str | None = None
    # what that thread had used before this turn; both tools report some totals per thread
    before: dict[str, float] = field(default_factory=dict)
    kit: TurnKit | None = None


@dataclass(frozen=True)
class Event:
    # text, tool (data has its name), limits, or bad_login and give_up, which end the turn
    kind: str
    text: str = ""
    data: dict[str, Any] = field(default_factory=dict)


@dataclass
class Result:
    reason: str | None = None
    text: str = ""
    reply: dict[str, Any] | None = None
    thread: str | None = None
    tokens: int = 0
    # None when the lab does not say what a turn cost
    cost_usd: float | None = None
    context_pct: float | None = None
    resets_at: float | None = None
    totals: dict[str, float] = field(default_factory=dict)


@dataclass(frozen=True)
class Window:
    """one limit window of one account, whatever length that plan has"""

    name: str
    used: float | None
    resets_at: float | None

    def as_dict(self) -> dict[str, Any]:
        return {"name": self.name, "used": self.used, "resets_at": self.resets_at}


class LabAdapter(Protocol):
    lab: str

    def command(self, turn: Turn) -> list[str]: ...
    def read(self, raw: dict[str, Any]) -> list[Event]: ...
    def result(self, exit_code: int, stderr: str) -> Result: ...
    def probe(self) -> list[str] | None: ...
    def read_probe(self, text: str, result: Result) -> list[Window]: ...

    # the models on offer, each with id, label, effort_levels and default_effort
    def list_models(self) -> list[str]: ...
    def read_models(self, text: str) -> list[dict[str, Any]]: ...


def window_name(minutes: float) -> str:
    """300 is 5h, 10080 is 7d; an unknown length still gets a name"""
    if minutes >= 1440 and minutes % 1440 == 0:
        return f"{int(minutes // 1440)}d"
    if minutes >= 60 and minutes % 60 == 0:
        return f"{int(minutes // 60)}h"
    return f"{int(minutes)}m"
