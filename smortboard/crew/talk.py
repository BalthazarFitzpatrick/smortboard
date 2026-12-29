"""a session without a script: agents answer the user and each other until nobody has more to say"""

import contextlib
from collections import Counter, deque
from typing import Any

from smortboard.crew import briefs, forms, plan
from smortboard.crew.room import Left, Room
from smortboard.engine import git_bridge
from smortboard.engine.git_bridge import BridgeRefused

# what stops two agents from talking to each other for ever
TURNS_EACH = 6
# how often a planner is asked to look at what the others made of the plan, per message of the user
LOOKS = 2


def talk(room: Room) -> str:
    """runs until it is quiet; returns the state the session is left in"""
    # saved, so whoever still owes an answer gives it after a limit, a crash or a restart
    waiting: deque[str] = deque(room.data.get("waiting", []))
    planning = room.session["mode"] == "plan"
    if planning:
        plan.follow_base(room)
    left = TURNS_EACH * max(1, len(room.agents()))
    # who asked the user something and has no answer yet. saved, or a limit or a restart forgets it
    asking = set(room.data.get("asking", []))
    looks: Counter[str] = Counter()
    # who answered along with the others and has yet to react; nobody has replied to its question
    reacting: set[str] = set()
    while True:
        crew = {a["name"]: a for a in room.agents()}
        at_once: list[str] = []
        for order in room.orders():
            left = TURNS_EACH * len(crew)
            asking = set() if order["target"] == "everyone" else asking - {order["target"]}
            looks.clear()
            # to everyone in plan mode means to those who plan; the others answer when asked by name
            everyone = [name for name, a in crew.items() if a["plans"] or not planning]
            targets = everyone if order["target"] == "everyone" else [order["target"]]
            waiting.extend(n for n in targets if n in crew and n not in waiting)
            if order["target"] == "everyone" and room.data.get("at_once"):
                at_once = [name for name in targets if not crew[name]["stopped"]]
        asking &= crew.keys()
        if planning and not waiting and not asking and room.data.get("ready"):
            # before you get to see it, everyone who plans has read what the last one made of it
            waiting.extend(n for n in plan.not_seen(room) if looks[n] < LOOKS)
            looks.update(waiting)
        room.save(waiting=list(waiting), asking=sorted(asking))
        if not waiting:
            break
        if len(at_once) > 1:
            left -= len(at_once)
            reacting = set(at_once)
            asking |= _all_at_once(room, [crew[name] for name in at_once], waiting)
            continue
        name = waiting[0]
        if name not in crew or crew[name]["stopped"]:
            waiting.popleft()
            continue
        if left <= 0:
            room.note("they have talked enough for one message from you. say go to let them go on.")
            break
        left -= 1
        try:
            said = _turn(room, crew[name], list(crew))
        except Left:
            continue
        waiting.popleft()
        asks = any(m["to"] == "user" and m["needs_an_answer"] for m in said)
        if asks:
            asking.add(name)
        elif name not in reacting:
            asking.discard(name)
        reacting.discard(name)
        for message in said:
            if message["to"] in crew and message["to"] != name and message["to"] not in waiting:
                waiting.append(message["to"])
    if planning:
        # with someone still in line they were cut off, so the plan is not finished
        return "waiting" if asking or (not waiting and plan.propose(room)) else "idle"
    _bring_home(room)
    return "waiting" if asking else "idle"


def _all_at_once(room: Room, agents: list[dict[str, Any]], waiting: deque[str]) -> set[str]:
    """each answers without knowing what the others say, then all stand in line to react. returns who
    asked the user something. one that fails leaves the answers of the others in place"""
    names, done, asking = [a["name"] for a in room.agents()], [], set()

    def answer(agent: dict[str, Any]) -> None:
        with contextlib.suppress(Left):
            said = _turn(room, agent, names, at_once=True)
            done.append(agent["name"])
            if any(m["to"] == "user" and m["needs_an_answer"] for m in said):
                asking.add(agent["name"])

    try:
        room.together(agents, answer)
    finally:
        # whoever has not answered yet goes first
        again = [name for name in waiting if name not in done]
        again += [agent["name"] for agent in agents if agent["name"] in done]
        waiting.clear()
        waiting.extend(again)
        room.save(waiting=again, asking=sorted({*room.data.get("asking", []), *asking}))
    return asking


def _turn(
    room: Room, agent: dict[str, Any], names: list[str], at_once: bool = False
) -> list[dict[str, Any]]:
    planning = room.session["mode"] == "plan"
    if planning and agent["plans"] and not at_once:
        said = plan.turn(room, agent, names)
    else:
        how = briefs.TOGETHER if len(names) > 1 else ""
        task = briefs.TALK.format(how=briefs.AT_ONCE if at_once else how)
        if planning and at_once:
            task += briefs.PLAN_LATER.format(plan=plan.plan_text(plan.current(room.store, room.id)))
        schema = forms.talk_form([name for name in names if name != agent["name"]])
        said = room.turn(agent, task, schema)["messages"]
    for message in said:
        to = "you" if message["to"] == "user" else message["to"]
        kind = "ask" if to == "you" and message["needs_an_answer"] else "say"
        room.say(agent, kind, message["text"], to)
    return said


def _bring_home(room: Room) -> None:
    """what they committed goes to a branch of the user's own repo, so no work lives only in a vm"""
    space, session = room.space(), room.session
    sha = space.head()
    if not space.commits() or room.data.get("home") == sha:
        return
    try:
        git_bridge.pull_branch(room.project["path"], session["vm"], session["branch"])
    except BridgeRefused as exc:
        room.note(f"the commits are still only in the container: {exc}")
        return
    room.save(home=sha)
    room.note(f"the commits are on branch {session['branch']} in your repo")
    if room.data.get("push") and git_bridge.has_remote(room.project["path"]):
        try:
            git_bridge.push(room.project["path"], session["branch"])
            room.note(f"pushed {session['branch']} to origin")
        except BridgeRefused as exc:
            room.note(f"the push to origin failed: {exc}")
