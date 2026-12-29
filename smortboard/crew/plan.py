"""the plan of a session: one text, and the cards that come out of it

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
_EMPTY = {"number": 0, "base": 0, "author": "", "at": None, "text": "", "cards": []}
_MARK = 23
# a version is read, changed and written, or put on the board, as one step. inside the crew's lock,
# never around it
writing = threading.RLock()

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


def on_board(store: Store, session_id: str) -> dict[str, Row]:
    cards = store.cards(store.session(session_id)["project_id"])
    return {card["plan_key"]: card for card in cards if card["planned_in"] == session_id}


def _as_planned(card: Row, keys: dict[str, str]) -> Row:
    after = [keys[other] for other in card["waits_for"] if other in keys]
    return {"key": card["plan_key"], "title": card["title"], "body": card["body"], "after": after}


def current(store: Store, session_id: str) -> Row:
    """the newest version. a card that has started stands in it the way it started"""
    found = store.plan(session_id) or {**_EMPTY, "session_id": session_id}
    board = on_board(store, session_id)
    keys = {card["id"]: key for key, card in board.items()}
    fixed = {k: _as_planned(card, keys) for k, card in board.items() if started(store, card)}
    rows = [fixed.pop(row["key"], row) for row in found["cards"]]
    return {**found, "cards": _known([*fixed.values(), *rows])}


def _known(rows: list[Row]) -> list[Row]:
    """without waiting for cards that are not there any more"""
    keys = {row["key"] for row in rows}
    return [{**row, "after": [key for key in row["after"] if key in keys]} for row in rows]


def difference(store: Store, session_id: str) -> list[Row]:
    """what an approval does to the board: which cards are new, changed or dropped"""
    plan, board = current(store, session_id), on_board(store, session_id)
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
    store: Store, session_id: str, author: str, base: int, text: str, cards: list[Row]
) -> tuple[Row, list[str]]:
    """a new version out of this change to version `base`; also what the change had to give up"""
    with writing:
        now, text, cards, lost = _put_together(store, session_id, author, base, text, cards)
        if (text, cards) == (now["text"], now["cards"]):
            return now, lost
        # out of plan mode only the board itself changes it, and there it already counts
        drafting = store.session(session_id)["mode"] == "plan"
        made = store.add_plan(
            session_id, author=author, base=now["number"], text=text, cards=cards,
            what=summary(now, {"text": text, "cards": cards}),
            state="draft" if drafting else "accepted",
        )  # fmt: skip
        return made, lost


def _put_together(
    store: Store, session_id: str, author: str, base: int, text: str, cards: list[Row]
) -> tuple[Row, str, list[Row], list[str]]:
    """this change on top of what stands now: that version, the new text and cards, what is lost"""
    now, old = current(store, session_id), store.plan(session_id, base) or _EMPTY
    lost: list[str] = []
    if base != now["number"]:
        mine = author == "you"
        text, gone = _merge_text(old["text"], now["text"], text, mine)
        yours = cards if mine else now["cards"]
        cards, lost = _merge_cards(old["cards"], now["cards"], cards, mine)
        cards, order = _untangled(cards, yours)
        lost = [*gone, *lost, *order]
    # one that started since then stands as it started, unless this very change is about it
    was, new = ({row["key"]: row for row in rows} for rows in (old["cards"], cards))
    board = on_board(store, session_id)
    begun = [row for row in now["cards"] if (c := board.get(row["key"])) and started(store, c)]
    as_begun = {r["key"]: r for r in begun if new.get(r["key"]) == was.get(r["key"])}
    cards = [as_begun.pop(row["key"], row) for row in cards]
    return now, text, _checked(store, session_id, now, [*as_begun.values(), *cards]), lost


def _untangled(cards: list[Row], yours: list[Row]) -> tuple[list[Row], list[str]]:
    """each side's order works alone, together they can be a circle. then the user's order counts"""
    circle, order = _circle({row["key"]: row for row in cards}), {r["key"]: r for r in yours}
    rows, lost = [], []
    for row in cards:
        if row["key"] in circle and row["key"] in order:
            kept = order[row["key"]]["after"]
            if gone := [key for key in row["after"] if key not in kept]:
                lost.append(f"{row['key']}: after {', '.join(gone)}")
            row = {**row, "after": kept}
        rows.append(row)
    return _known(rows), lost


def _checked(store: Store, session_id: str, now: Row, cards: list[Row]) -> list[Row]:
    rows, board = {}, on_board(store, session_id)
    begun = {key for key, card in board.items() if started(store, card)}
    if len({card["key"] for card in cards} - begun) > MOST_CARDS:
        raise PlanError(f"at most {MOST_CARDS} open cards. plan the later ones when you get there")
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
        key, row = before["key"], rows.get(before["key"])
        if key not in begun:
            continue
        if not row or any(row[field] != before[field] for field in ("title", "body")):
            raise PlanError(
                f"the card {key} has started and stays as it is. make a new card for what is different"
            )
        row["after"] = [other for other in before["after"] if other in rows]
    for row in rows.values():
        for other in row["after"]:
            if other not in rows:
                raise PlanError(f"{row['key']} waits for {other}, and there is no such card")
    if circle := _circle({key: row for key, row in rows.items() if key not in begun}):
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
        # the user's own git may be set to show the old lines too, which nobody here expects
        plain = ("-c", "merge.conflictStyle=merge")
        argv = ["git", *plain, "merge-file", "-p", f"--marker-size={_MARK}", *map(str, paths)]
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
            kept, side = (a, theirs) if b is None else (b, mine)
            # taken out by one side counts, unless the other side worked on it meanwhile. that it
            # no longer waits for a card which went is no work on it
            left = before and [other for other in before["after"] if other in side]
            if not before or kept not in (before, {**before, "after": left}):
                found.append(kept)
                if before:
                    lost.append(f"{key}: taking it out. it was changed meanwhile, so it stays")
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
    return _known(found), lost


def edit(store: Store, session_id: str, base: int, change: Row) -> tuple[Row, list[str]]:
    """what the user changed: the text, one card, or one card taken out"""
    with writing:
        after, lost = _edit(store, session_id, base, change)
    if lost:
        store.add_message(session_id, "sys", "smortboard", _lost_text(lost))
    return after, lost


def _edit(store: Store, session_id: str, base: int, change: Row) -> tuple[Row, list[str]]:
    plan = store.plan(session_id, base) or _EMPTY
    if base == (store.plan(session_id) or _EMPTY)["number"]:
        plan = current(store, session_id)
    cards = {row["key"]: row for row in plan["cards"]}
    if key := change.get("drop"):
        cards = _without(cards, key)
    if card := change.get("card"):
        cards[card["key"]] = {**cards.get(card["key"], {}), **card}
    text = change["text"] if "text" in change else plan["text"]
    return save(store, session_id, "you", base, text, list(cards.values()))


def _without(cards: dict[str, Row], key: str) -> dict[str, Row]:
    left = {k: row for k, row in cards.items() if k != key}
    return {k: {**row, "after": [a for a in row["after"] if a != key]} for k, row in left.items()}


def follow_board(store: Store, card: Row, before: Row | None = None) -> None:
    """a planned card was changed on the board itself, or removed when there is no `before`. the plan
    follows in just that, so what else is planned for the card stays"""
    key, session_id = card["plan_key"], card["planned_in"]
    if not session_id or not store.plan(session_id):
        return
    with writing:
        if key not in {row["key"] for row in current(store, session_id)["cards"]}:
            return
        change: Row = {"drop": key}
        if before:
            new = {k: card[k] for k in ("title", "body") if card[k] != before[k]}
            change = {"card": {"key": key, **new}}
        edit(store, session_id, store.plan(session_id)["number"], change)


def back_to_board(store: Store, session_id: str) -> None:
    """after a reject: the last accepted plan, with what the user changed on the board since then"""
    plan = current(store, session_id)
    if not plan["number"]:
        return
    with writing:
        board = on_board(store, session_id)
        keys = {card["id"]: key for key, card in board.items()}
        rows = [_as_planned(board[r["key"]], keys) for r in plan["cards"] if r["key"] in board]
        save(store, session_id, "you", plan["number"], plan["text"], rows)


# ---- the talk about it


def follow_base(room: Room) -> None:
    """what the planners read is the base as it is today, also weeks after the first talk"""
    project, space = room.project, room.space()
    space.base = git_bridge.base_ref(project["path"], project["base"])
    space.fetch_base()


def turn(room: Room, agent: Row, names: list[str]) -> list[Row]:
    """one turn of a planner: what it says, and what it changes in the plan"""
    store, session_id = room.store, room.id
    plan = current(store, session_id)
    seen = room.data.get("plan_seen", {})
    task = briefs.PLANNING.format(
        talk=briefs.TALK.format(how=briefs.TOGETHER if len(names) > 1 else ""),
        plan=plan_text(plan), edits=_edits(store, plan, seen.get(agent["name"])),
        became=_became(store, room.session), more="" if plan["number"] else briefs.FIRST_PLAN,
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
        text, cards = changed(reply)
        if reply["ready"] and not cards:
            return "a plan that is ready has at least one card"
        try:
            _put_together(store, session_id, agent["name"], plan["number"], text, cards)
        except PlanError as exc:
            return str(exc)
        return None

    schema = forms.planning_form([name for name in names if name != agent["name"]])
    reply = room.turn(agent, task, schema, check)
    text, cards = changed(reply)
    before = store.plan(session_id) or _EMPTY
    try:
        after, lost = save(store, session_id, agent["name"], plan["number"], text, cards)
    except PlanError as exc:
        # it fitted a moment ago. what the agent said is still worth reading
        room.note(f"{agent['name']}'s change of the plan was left out: {exc}")
        return reply["messages"]
    if after["number"] != before["number"]:
        room.note(f"{agent['name']} changed the plan: {summary(before, after)}")
    if lost:
        room.say(agent, "note", _lost_text(lost))
    seen = {**room.data.get("plan_seen", {}), agent["name"]: after["number"]}
    # who takes it back takes the offer back too
    shown = room.data.get("shown") if reply["ready"] else None
    room.save(plan_seen=seen, ready=reply["ready"], shown=shown)
    return reply["messages"]


def not_seen(room: Room) -> list[str]:
    """planners who did not read the newest version yet"""
    number, seen = current(room.store, room.id)["number"], room.data.get("plan_seen", {})
    return [a["name"] for a in room.agents() if a["plans"] and seen.get(a["name"]) != number]


def offered(store: Store, session: Row) -> int | None:
    """the version that waits for the user's yes or no. what they changed on the board since it was
    shown is in it"""
    shown = session["data"].get("shown")
    if session["mode"] != "plan" or not shown:
        return None
    rows = store.plans(session["id"])
    later = [row for row in rows if row["number"] > shown]
    if rows[0]["state"] != "draft" or any(row["author"] != "you" for row in later):
        return None
    return rows[0]["number"]


def propose(room: Room) -> bool:
    """shows the finished plan to the user, each version once. true while one waits for their word"""
    plan = current(room.store, room.id)
    # one that was accepted is no news, also when somebody calls it ready again
    if not room.data.get("ready") or not plan["cards"] or plan["state"] != "draft":
        return False
    if not offered(room.store, room.session):
        author = plan["author"] if plan["author"] != "you" else "smortboard"
        data = {"number": plan["number"]}
        room.store.add_message(room.id, "plan", author, shown_text(plan), "you", data)
        room.save(shown=plan["number"])
    return True


def shown_text(plan: Row) -> str:
    """for people: cards by their number, not by their key"""
    at = {row["key"]: n for n, row in enumerate(plan["cards"], start=1)}
    parts = [plan["text"] or "no text"]
    for row in plan["cards"]:
        after = ", ".join(str(at[key]) for key in row["after"])
        parts.append(
            f"card {at[row['key']]}: {row['title']}{f' (after {after})' if after else ''}\n"
            f"{row['body']}".strip()
        )
    return "\n\n".join(parts)


def version(store: Store, session_id: str, number: int) -> Row | None:
    """one version for the page, with what it did to the one before it"""
    plan = store.plan(session_id, number)
    if plan is None:
        return None
    before = store.plan(session_id, plan["base"]) or _EMPTY
    old, new = ({row["key"]: row for row in one["cards"]} for one in (before, plan))
    what = {
        k: "new" if k not in old else "" if old[k] == row else "changed" for k, row in new.items()
    }
    return {
        **{key: plan[key] for key in ("number", "author", "at", "state", "text", "what")},
        "text_changed": before["number"] > 0 and before["text"] != plan["text"],
        "cards": [{**row, "what": what[row["key"]]} for row in plan["cards"]],
        "dropped": [row["title"] for key, row in old.items() if key not in new],
    }


def _lost_text(lost: list[str]) -> str:
    return (
        "the user and a partner changed the same part of the plan at once. the user's stays, this "
        "is not in it:\n" + "\n---\n".join(lost)
    )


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
    before = store.plan(plan["session_id"], seen) if seen and plan["number"] else None
    if not before or seen == plan["number"]:
        return ""
    old, new = plan_text(before).split("\n"), plan_text(plan).split("\n")
    lines = list(difflib.unified_diff(old, new, n=0, lineterm=""))[2:]
    return "\nsince your last turn it was changed, by the user or another partner:\n" + "\n".join(
        line for line in lines if not line.startswith("@@")
    )


def _became(store: Store, session: Row) -> str:
    """what became of the cards so far, and what turned out differently on the way"""
    lines = []
    for card in store.cards(session["project_id"]):
        built_in = store.session_of(card["id"])
        data = built_in["data"] if built_in else {}
        name = card["plan_key"] if card["planned_in"] == session["id"] else "not from this plan"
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
