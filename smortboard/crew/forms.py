"""the fixed forms a turn ends in, and what makes a filled in form acceptable

codex refuses a schema with an optional property, so every property is required and an empty
string or list means "nothing"
"""

import copy
import difflib
from typing import Any

MAX_OBJECTIONS = 3
RISKS = ["stored data", "public interface", "security", "money"]

TEXT = {"type": "string"}
BOOL = {"type": "boolean"}
INT = {"type": "integer"}


def form(**fields: Any) -> dict[str, Any]:
    return {
        "type": "object",
        "additionalProperties": False,
        "required": list(fields),
        "properties": fields,
    }


def many(item: dict[str, Any]) -> dict[str, Any]:
    return {"type": "array", "items": item}


def one_of(*values: str) -> dict[str, Any]:
    return {"type": "string", "enum": list(values)}


EVIDENCE = form(kind=one_of("file", "test", "case", "none"), where=TEXT, text=TEXT)
OBJECTION = form(claim=TEXT, evidence=EVIDENCE)

APPROACH = form(summary=TEXT, files=many(TEXT), rejected=TEXT, proof=TEXT)
PLAN = form(
    approach=TEXT, rejected=TEXT, done_when=many(TEXT), steps=many(TEXT), open_risk=TEXT,
    touches=many(one_of(*RISKS)),
)  # fmt: skip
OBJECT = form(checked=TEXT, objections=many(OBJECTION))
REVISE = form(
    answers=many(form(objection=INT, answer=one_of("give in", "push back"), text=TEXT)), plan=PLAN
)
VERDICTS = many(form(objection=INT, closed=BOOL, reason=TEXT))
JUDGE = form(verdicts=VERDICTS, objections=many(OBJECTION))
BUILT = form(summary=TEXT, left_the_plan=TEXT)
FIXED = form(
    summary=TEXT, left_the_plan=TEXT,
    answers=many(form(objection=INT, answer=one_of("fixed", "push back"), text=TEXT)),
)  # fmt: skip
_REVIEW = {
    "summary": TEXT,
    "verdicts": VERDICTS,
    "findings": many(form(blocking=BOOL, file=TEXT, line=INT, problem=TEXT)),
}
REVIEW = form(**_REVIEW)
# at the high level a reviewer also tries to break it, with tests smortboard runs
REVIEW_HARD = form(**_REVIEW, tests=many(form(claim=TEXT, path=TEXT, content=TEXT, command=TEXT)))


def talk_form(names: list[str]) -> dict[str, Any]:
    to = one_of("user", "everyone", *names)
    return form(messages=many(form(to=to, text=TEXT, needs_an_answer=BOOL)))


def planning_form(names: list[str]) -> dict[str, Any]:
    card = form(key=TEXT, title=TEXT, body=TEXT, after=many(TEXT), drop=BOOL)
    return form(**talk_form(names)["properties"], text=TEXT, cards=many(card), ready=BOOL)


# left out, each of these can only mean "no" or "nothing". whether a finding blocks is not among them
_UNSAID: dict[str, Any] = {
    "needs_an_answer": False,
    "drop": False,
    "ready": False,
    "after": [],
    "cards": [],
}


def fill_in(value: Any, schema: dict[str, Any]) -> None:
    """a misspelled field gets its name back, an unsaid one its value. z.ai's tool only asks for the
    form, and glm wrote needs_answer for needs_an_answer, also when told"""
    if schema["type"] == "array" and isinstance(value, list):
        for item in value:
            fill_in(item, schema["items"])
    if schema["type"] == "object" and isinstance(value, dict):
        for key, inner in schema["properties"].items():
            strange = [name for name in value if name not in schema["properties"]]
            if key not in value and (near := difflib.get_close_matches(key, strange, 1, 0.8)):
                value[key] = value.pop(near[0])
            if key not in value and key in _UNSAID:
                value[key] = copy.copy(_UNSAID[key])
            fill_in(value.get(key), inner)


def misfit(value: Any, schema: dict[str, Any], where: str = "the reply") -> str | None:
    """the first way a value does not fit its form; claude and codex both check it, we do too"""
    kind = schema["type"]
    if kind == "object":
        if not isinstance(value, dict):
            return f"{where} is not an object"
        for key, inner in schema["properties"].items():
            if key not in value:
                return f"{where} has no {key}"
            wrong = misfit(value[key], inner, key)
            if wrong:
                return wrong
        return None
    if kind == "array":
        if not isinstance(value, list):
            return f"{where} is not a list"
        return next((w for item in value if (w := misfit(item, schema["items"], where))), None)
    types = {"string": str, "boolean": bool, "integer": int}
    if not isinstance(value, types[kind]) or (kind == "integer" and isinstance(value, bool)):
        return f"{where} is not a {kind}"
    if "enum" in schema and value not in schema["enum"]:
        return f"{where} must be one of {', '.join(schema['enum'])}"
    return None


# "agreed" on its own is politeness, not an answer
_EMPTY = {
    "agreed",
    "ok",
    "okay",
    "fine",
    "yes",
    "sure",
    "good point",
    "makes sense",
    "you are right",
}


def says_nothing(text: str) -> bool:
    plain = text.strip().strip(".!").lower()
    return len(plain) < 12 or plain in _EMPTY


def check_approach(reply: dict[str, Any]) -> str | None:
    if says_nothing(reply["summary"]) or not reply["files"]:
        return "name what you would change and the files it is in"
    return None


def check_objections(reply: dict[str, Any]) -> str | None:
    if len(reply["objections"]) > MAX_OBJECTIONS:
        return f"at most {MAX_OBJECTIONS} objections. keep the ones that matter"
    if not reply["objections"] and says_nothing(reply["checked"]):
        return "no objections is fine, but say what you checked"
    return None


def check_answers(numbers: list[int]):
    def check(reply: dict[str, Any]) -> str | None:
        given = {row["objection"]: row for row in reply["answers"]}
        for number in numbers:
            if number not in given:
                return f"objection {number} has no answer"
            if says_nothing(given[number]["text"]):
                return f"objection {number}: say what changes, or give your evidence"
        return None

    return check


def check_revised(numbers: list[int]):
    def check(reply: dict[str, Any]) -> str | None:
        return check_answers(numbers)(reply) or check_plan(reply["plan"])

    return check


def check_verdicts(numbers: list[int], new_allowed: bool = True):
    def check(reply: dict[str, Any]) -> str | None:
        given = {row["objection"]: row for row in reply["verdicts"]}
        for number in numbers:
            if number not in given:
                return f"objection {number} has no verdict"
            if says_nothing(given[number]["reason"]):
                return f"objection {number}: give the reason for your verdict"
        fresh = reply.get("objections", [])
        if fresh and not new_allowed:
            return "no new objections any more. only close or keep the open ones"
        if len(fresh) > MAX_OBJECTIONS:
            return f"at most {MAX_OBJECTIONS} objections. keep the ones that matter"
        return None

    return check


def check_plan(reply: dict[str, Any]) -> str | None:
    if says_nothing(reply["approach"]) or not reply["steps"]:
        return "the plan needs the approach and at least one step"
    if not reply["done_when"]:
        return "say when it is done: at least one line that a test or a command can show"
    return None


# ---- how a filled in form reads in the transcript


def approach_text(reply: dict[str, Any]) -> str:
    lines = [reply["summary"], "files: " + ", ".join(reply["files"])]
    if reply["rejected"]:
        lines.append("chose against: " + reply["rejected"])
    lines.append("proof: " + reply["proof"])
    return "\n".join(lines)


def evidence_text(evidence: dict[str, Any]) -> str:
    return ": ".join(part for part in (evidence["where"].strip(), evidence["text"].strip()) if part)


def bullets(rows: list[str]) -> str:
    return "\n".join(f"- {row}" for row in rows)


def plan_text(plan: dict[str, Any]) -> str:
    steps = [f"{number}. {step}" for number, step in enumerate(plan["steps"], start=1)]
    parts = [plan["approach"]]
    if plan["rejected"]:
        parts.append("chose against: " + plan["rejected"])
    parts.append("done when:\n" + bullets(plan["done_when"]))
    parts.append("steps:\n" + "\n".join(steps))
    if plan["open_risk"]:
        parts.append("open risk: " + plan["open_risk"])
    return "\n\n".join(parts)


def finding_text(finding: dict[str, Any]) -> str:
    line = f":{finding['line']}" if finding["line"] > 0 else ""
    return f"{finding['file']}{line} {finding['problem']}"
