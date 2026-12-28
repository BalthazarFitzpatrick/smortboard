"""the plan of a project: one text, and the cards that come out of it

every change is a new version. the user and an agent may change it at the same time: each says which
version it started from, and both changes are put together. where both touched the same lines the
user's stay, and what had to go is written into the transcript, so nothing disappears unseen
"""

import difflib
import re
import subprocess
import tempfile
import threading
from pathlib import Path
from typing import Any

from smortboard.crew import briefs, forms
from smortboard.crew.room import Room
from smortboard.engine import git_bridge
from smortboard.store.api import Store

MOST_CARDS = 40
_KEY = re.compile(r"[a-z0-9][a-z0-9-]{0,39}")
_FIELDS = ("title", "body", "after")
_EMPTY = {"number": 0, "author": "", "at": None, "text": "", "cards": [], "approved": 0}
_MARK = 23
# a version is read, changed and written as one step
_writing = threading.RLock()

Row = dict[str, Any]


class PlanError(ValueError):
    """why this change of the plan cannot be, in words for whoever made it"""


# ---- what stands


def started(store: Store, card: Row) -> bool:
    """from here on its session decides what it is, no longer the plan"""
    if card["status"] != "to do":
        return True
    session = store.session_of(card["id"])
    return bool(session) and session["state"] in ("queued", "working")


def on_board(store: Store, project_id: str) -> dict[str, Row]:
    return {card["plan_key"]: card for card in store.cards(project_id) if card["plan_key"]}


def _as_planned(card: Row, keys: dict[str, str]) -> Row:
    after = [keys[other] for other in card["waits_for"] if other in keys]
    return {"key": card["plan_key"], "title": card["title"], "body": card["body"], "after": after}


def current(store: Store, project_id: str) -> Row:
    """the newest version. a card that has started stands in it the way it started"""
    found = store.plan(project_id) or {**_EMPTY, "project_id": project_id}
    board = on_board(store, project_id)
    keys = {card["id"]: key for key, card in board.items()}
    fixed = {k: _as_planned(card, keys) for k, card in board.items() if started(store, card)}
    rows = [fixed.pop(row["key"], row) for row in found["cards"]]
    return {**found, "cards": [*fixed.values(), *rows]}


def difference(store: Store, project_id: str) -> list[Row]:
    """what an approval does to the board: which cards are new, changed or dropped"""
    plan, board = current(store, project_id), on_board(store, project_id)
    keys = {card["id"]: key for key, card in board.items()}
    rows = []
    for row in plan["cards"]:
        card = board.pop(row["key"], None)
        if card is None:
            rows.append({"what": "new", "key": row["key"], "title": row["title"]})
        elif not started(store, card) and _as_planned(card, keys) != row:
            rows.append({"what": "changed", "key": row["key"], "title": row["title"]})
    rows += [
        {"what": "dropped", "key": key, "title": card["title"]}
        for key, card in board.items()
        if not started(store, card)
    ]
    return rows


# ---- changing it


def save(
    store: Store, project_id: str, author: str, base: int, text: str, cards: list[Row]
) -> tuple[Row, list[str]]:
    """a new version out of this change to version `base`; also what the change had to give up"""
    with _writing:
        now = current(store, project_id)
        lost: list[str] = []
        if base != now["number"]:
            old = store.plan(project_id, base) or _EMPTY
            mine = author == "you"
            text, gone = _merge_text(old["text"], now["text"], text, mine)
            lost += gone
            cards, gone = _merge_cards(old["cards"], now["cards"], cards, mine)
            lost += gone
        cards = _checked(store, project_id, now, cards)
        if (text, cards) == (now["text"], now["cards"]):
            return now, lost
        return store.add_plan(project_id, author, text, cards), lost


def _checked(store: Store, project_id: str, now: Row, cards: list[Row]) -> list[Row]:
    if len(cards) > MOST_CARDS:
        raise PlanError(f"at most {MOST_CARDS} cards. plan the later ones when you get there")
    rows, board = {}, on_board(store, project_id)
    for card in cards:
        row = {
            "key": card["key"], "title": " ".join(card["title"].split())[:200],
            "body": card["body"].strip(), "after": list(dict.fromkeys(card["after"])),
        }  # fmt: skip
        if not _KEY.fullmatch(row["key"]):
            raise PlanError(f"{row['key'] or 'an empty key'}: a key is small letters, digits and -")
        if row["key"] in rows:
            raise PlanError(f"two cards have the key {row['key']}")
        if not row["title"]:
            raise PlanError(f"the card {row['key']} needs a title")
        rows[row["key"]] = row
    for before in now["cards"]:
        key = before["key"]
        if key in board and started(store, board[key]) and rows.get(key) != before:
            raise PlanError(
                f"the card {key} has started and stays as it is. make a new card for what is different"
            )
    for row in rows.values():
        for other in row["after"]:
            if other not in rows:
                raise PlanError(f"{row['key']} waits for {other}, and there is no such card")
    if circle := _circle(rows):
        raise PlanError(f"these cards wait for each other: {', '.join(circle)}")
    return list(rows.values())


def _circle(rows: dict[str, Row]) -> list[str]:
    left = dict(rows)
    while free := [key for key, row in left.items() if not set(row["after"]) & left.keys()]:
        for key in free:
            del left[key]
    return list(left)


def _merge_text(old: str, now: str, new: str, prefer_new: bool) -> tuple[str, list[str]]:
    if new == old:
        return now, []
    if now in (old, new):
        return new, []
    with tempfile.TemporaryDirectory() as folder:
        paths = [Path(folder, name) for name in ("now", "old", "new")]
        for path, text in zip(paths, (now, old, new), strict=True):
            path.write_bytes((text.rstrip("\n") + "\n").encode())
        argv = ["git", "merge-file", "-p", f"--marker-size={_MARK}", *map(str, paths)]
        done = subprocess.run(argv, capture_output=True, timeout=30)
    if done.returncode < 0 or done.returncode > 127:
        raise PlanError(f"the two changes could not be put together: {done.stderr.decode()[-200:]}")
    lines, lost, side, gone = [], [], "", []
    for line in done.stdout.decode().split("\n"):
        if line.startswith("<" * _MARK):
            side, gone = "now", []
        elif side and line == "=" * _MARK:
            side = "new"
        elif side and line.startswith(">" * _MARK):
            side = ""
            if any(part.strip() for part in gone):
                lost.append("\n".join(gone))
        elif side and (side == "new") != prefer_new:
            gone.append(line)
        else:
            lines.append(line)
    return "\n".join(lines).rstrip("\n"), lost


def _merge_cards(
    old: list[Row], now: list[Row], new: list[Row], prefer_new: bool
) -> tuple[list[Row], list[str]]:
    was, theirs, mine = ({row["key"]: row for row in rows} for rows in (old, now, new))
    found, lost = [], []
    for key in dict.fromkeys([*mine, *theirs]):
        before, a, b = was.get(key), theirs.get(key), mine.get(key)
        if a is None or b is None:
            kept = a or b
            # taken out by one side counts, unless the other side worked on it meanwhile
            if kept != before:
                found.append(kept)
        elif before is None and a != b:
            other = key
            while other in theirs or other in mine:
                other = f"{other[:36]}-2"
            found += [a, {**b, "key": other}]
        else:
            row, before = {"key": key}, before or a
            for field in _FIELDS:
                if b[field] == before[field] or a[field] == b[field]:
                    row[field] = a[field]
                elif a[field] == before[field]:
                    row[field] = b[field]
                elif field == "body":
                    row[field], gone = _merge_text(before[field], a[field], b[field], prefer_new)
                    lost += [f"{key}: {part}" for part in gone]
                else:
                    row[field] = b[field] if prefer_new else a[field]
                    lost.append(f"{key}: {field} {a[field] if prefer_new else b[field]}")
            found.append(row)
    # a card both kept can wait for one that the other side took out
    keys = {row["key"] for row in found}
    return [{**r, "after": [k for k in r["after"] if k in keys]} for r in found], lost


def edit(store: Store, project_id: str, base: int, change: Row) -> tuple[Row, list[str]]:
    """what the user changed on the page: the text, one card, or one card taken out"""
    plan = store.plan(project_id, base) or _EMPTY
    if base == (store.plan(project_id) or _EMPTY)["number"]:
        plan = current(store, project_id)
    cards = {row["key"]: row for row in plan["cards"]}
    if key := change.get("drop"):
        cards = _without(cards, key)
    if card := change.get("card"):
        cards[card["key"]] = {**cards.get(card["key"], {}), **card}
    text = change["text"] if "text" in change else plan["text"]
    return save(store, project_id, "you", base, text, list(cards.values()))


def _without(cards: dict[str, Row], key: str) -> dict[str, Row]:
    left = {k: row for k, row in cards.items() if k != key}
    return {k: {**row, "after": [a for a in row["after"] if a != key]} for k, row in left.items()}


def follow_board(store: Store, card: Row, gone: bool = False) -> None:
    """a planned card was changed or removed on the board itself, so the plan says the same"""
    key, project_id = card["plan_key"], card["project_id"]
    if not key or not store.plan(project_id):
        return
    change = {"drop": key} if gone else {"card": {k: card[k] for k in ("title", "body")}}
    if not gone:
        change["card"]["key"] = key
        if key not in {row["key"] for row in current(store, project_id)["cards"]}:
            return
    edit(store, project_id, store.plan(project_id)["number"], change)


# ---- the talk about it


def follow_base(room: Room) -> None:
    """what the partners read is the base as it is today, also weeks after the first talk"""
    project = room.project
    space = room.space()
    space.base = git_bridge.base_ref(project["path"], project["base"])
    space.restart_from_base()


def turn(room: Room, agent: Row, names: list[str]) -> list[Row]:
    """one turn of a partner: what it says, and what it changes in the plan"""
    store, project_id = room.store, room.project["id"]
    plan = current(store, project_id)
    seen = room.data.get("plan_seen", {})
    task = briefs.PLANNING.format(
        talk=briefs.TALK.format(how=briefs.TOGETHER if len(names) > 1 else ""),
        plan=plan_text(plan), edits=_edits(store, plan, seen.get(agent["name"])),
        became=_became(store, project_id), more="" if plan["number"] else briefs.FIRST_PLAN,
    )  # fmt: skip

    def changed(reply: Row) -> tuple[str, list[Row]]:
        cards = {row["key"]: row for row in plan["cards"]}
        for row in reply["cards"]:
            if row["drop"]:
                cards = _without(cards, row["key"])
            else:
                cards[row["key"]] = {k: row[k] for k in ("key", *_FIELDS)}
        return reply["text"].strip() or plan["text"], list(cards.values())

    def check(reply: Row) -> str | None:
        try:
            _checked(store, project_id, current(store, project_id), changed(reply)[1])
        except PlanError as exc:
            # a card that started during this very turn is not a mistake; save() deals with it
            return str(exc)
        return None

    schema = forms.planning_form([name for name in names if name != agent["name"]])
    reply = room.turn(agent, task, schema, check)
    text, cards = changed(reply)
    before = store.plan(project_id) or _EMPTY
    after, lost = save(store, project_id, agent["name"], plan["number"], text, cards)
    if after["number"] != before["number"]:
        room.note(f"{agent['name']} changed the plan: {summary(before, after)}")
    if lost:
        room.say(agent, "note", _lost_text(lost, "yours stays. mine was"))
    room.save(plan_seen={**room.data.get("plan_seen", {}), agent["name"]: after["number"]})
    return reply["messages"]


def _lost_text(lost: list[str], how: str) -> str:
    return f"we both changed the same lines of the plan. {how}:\n" + "\n---\n".join(lost)


def summary(before: Row, after: Row) -> str:
    old, new = ({row["key"]: row for row in plan["cards"]} for plan in (before, after))
    counts = (
        ("new", sum(key not in old for key in new)),
        ("changed", sum(key in old and old[key] != row for key, row in new.items())),
        ("dropped", sum(key not in new for key in old)),
    )
    parts = ["the text"] if before["text"] != after["text"] else []
    parts += [f"{n} card{'' if n == 1 else 's'} {what}" for what, n in counts if n]
    return ", ".join(parts) or "the order"


def plan_text(plan: Row) -> str:
    if not plan["number"]:
        return "there is none yet."
    parts = [plan["text"] or "no text yet"]
    for row in plan["cards"]:
        after = f"\nafter: {', '.join(row['after'])}" if row["after"] else ""
        parts.append(f"card {row['key']}: {row['title']}{after}\n{row['body']}".strip())
    return "\n\n".join(parts)


def _edits(store: Store, plan: Row, seen: int | None) -> str:
    before = store.plan(plan["project_id"], seen) if seen else None
    if not before or seen == plan["number"]:
        return ""
    old, new = plan_text(before).split("\n"), plan_text(plan).split("\n")
    lines = list(difflib.unified_diff(old, new, n=0, lineterm=""))[2:]
    return "\nsince your last turn it was changed, by the user or another partner:\n" + "\n".join(
        line for line in lines if not line.startswith("@@")
    )


def _became(store: Store, project_id: str) -> str:
    """what became of the cards so far, and what turned out differently on the way"""
    lines = []
    for card in store.cards(project_id):
        session = store.session_of(card["id"])
        data = session["data"] if session else {}
        name = card["plan_key"] or "not from the plan"
        state = "started" if card["status"] == "to do" and started(store, card) else card["status"]
        lines.append(f"- {name}: {card['title']}. {state}")
        if state == "to do":
            continue
        lines += [f"  left its plan: {text}" for text in data.get("left_the_plan") or []]
        lines += [f"  the user said later: {text}" for text in data.get("words") or []]
        if data.get("overruled"):
            lines.append(f"  the agents never agreed on: {data['overruled']}")
        if card["status"] == "attention" and card["reason"]:
            lines.append(f"  stuck: {card['reason'].lower().replace('_', ' ')}")
    return "\nthe board now:\n" + "\n".join(lines) if lines else ""
