"""the whole board as the page draws it, in one read"""

from typing import Any

from smortboard import profiles
from smortboard.crew import plan as plans
from smortboard.crew import teams
from smortboard.labs import catalog
from smortboard.labs.registry import LABS, NAMES
from smortboard.store.api import SETTINGS, Store


def board(store: Store) -> dict[str, Any]:
    return {
        "projects": [_project(store, row) for row in store.projects()],
        "accounts": _accounts(store),
        "labs": _labs(),
        "settings": store.settings(),
        "choices": {key: list(options) for key, (_, options) in SETTINGS.items() if options},
        "teams": teams.shown(store),
    }


def _project(store: Store, project: dict[str, Any]) -> dict[str, Any]:
    return {
        **project,
        "cards": store.cards(project["id"]),
        "sessions": [_session(store, row) for row in store.sessions(project["id"])],
    }


def _session(store: Store, session: dict[str, Any]) -> dict[str, Any]:
    keep = ("id", "card_id", "mode", "name", "branch", "state", "planning", "reviewing", "phase",
            "steps", "ended")  # fmt: skip
    asks = session["state"] == "waiting"
    count, last = store.talk(session["id"])
    return {
        **{key: session[key] for key in keep},
        "hold": session["data"].get("hold"),
        "at_once": bool(session["data"].get("at_once")),
        "push": bool(session["data"].get("push")),
        "stopped": any(agent["stopped"] for agent in store.agents(session["id"])),
        "plans": store.plans(session["id"]),
        # the number of a plan that is ready and waits for a yes or no
        "proposed": plans.offered(store, session),
        "agents": [_agent(row, last if asks else None) for row in store.agents(session["id"])],
        "messages": count,
        "last": last and f"{last['author']}: {last['text'][:200]}",
    }


def _agent(agent: dict[str, Any], asked: dict[str, Any] | None) -> dict[str, Any]:
    keep = ("id", "name", "model", "effort", "tokens", "cost_usd", "context_pct")
    if agent["busy"]:
        state = "working"
    elif agent["stopped"]:
        state = "stopped"
    elif asked and asked["kind"] == "ask" and asked["author"] == agent["name"]:
        state = "waiting"
    else:
        state = "idle"
    found = catalog.find_model(agent["lab"], agent["model"])
    return {
        **{key: agent[key] for key in keep},
        "lab": NAMES.get(agent["lab"], agent["lab"]),
        "label": found["label"] if found else agent["model"],
        "job": teams.job_of(agent),
        "state": state,
    }


def _accounts(store: Store) -> list[dict[str, Any]]:
    windows = store.windows()
    return [
        {
            "lab": NAMES.get(row["lab"], row["lab"]),
            "name": row["name"],
            "active": row["active"],
            "limited_until": row["limited_until"] if row["limited_now"] else None,
            "windows": windows.get((row["lab"], row["name"]), []),
        }
        for row in profiles.list_all_profiles()
    ]


def _labs() -> list[dict[str, Any]]:
    ready, models = profiles.configured_labs(), catalog.load_catalog()
    return [
        {
            "name": name,
            "ready": lab in ready,
            "models": [
                {
                    "id": row["id"],
                    "label": row["label"],
                    "efforts": row["effort_levels"],
                    "effort": row["default_effort"],
                }
                for row in models[lab]["models"]
            ],
        }
        for name, lab in LABS.items()
    ]
