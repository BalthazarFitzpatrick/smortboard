"""a session without a script: agents answer the user and each other until nobody has more to say"""

from collections import deque
from typing import Any

from smortboard.crew import briefs, forms, plan
from smortboard.crew.room import Left, Room
from smortboard.engine import git_bridge
from smortboard.engine.git_bridge import BridgeRefused

# what stops two agents from talking to each other for ever
TURNS_EACH = 6


def talk(room: Room) -> str:
    """runs until it is quiet; returns the state the session is left in"""
    # saved, so whoever still owes an answer gives it after a limit, a crash or a restart
    waiting: deque[str] = deque(room.data.get("waiting", []))
    planning = room.session["kind"] == "plan"
    if planning:
        plan.follow_base(room)
    left = TURNS_EACH * max(1, len(room.agents()))
    asked = False
    while True:
        crew = {a["name"]: a for a in room.agents()}
        for order in room.orders():
            asked, left = False, TURNS_EACH * len(crew)
            targets = crew if order["target"] == "everyone" else [order["target"]]
            waiting.extend(n for n in targets if n in crew and n not in waiting)
        room.save(waiting=list(waiting))
        if not waiting:
            break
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
        for message in said:
            asked = asked or (message["to"] == "user" and message["needs_an_answer"])
            if message["to"] in crew and message["to"] != name and message["to"] not in waiting:
                waiting.append(message["to"])
    if not planning:
        _bring_home(room)
    return "waiting" if asked else "idle"


def _turn(room: Room, agent: dict[str, Any], names: list[str]) -> list[dict[str, Any]]:
    if room.session["kind"] == "plan":
        said = plan.turn(room, agent, names)
    else:
        how = briefs.TOGETHER if len(names) > 1 else ""
        schema = forms.talk_form([name for name in names if name != agent["name"]])
        said = room.turn(agent, briefs.TALK.format(how=how), schema)["messages"]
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
