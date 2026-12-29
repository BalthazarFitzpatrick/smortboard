"""teams: who works on a card, and how thoroughly they plan and review

three come with smortboard, made from the labs there is an account for. a saved one is a changed team
under its own name; it belongs to no project, so every project has it
"""

import re
from typing import Any

from smortboard import profiles
from smortboard.labs import catalog
from smortboard.labs.registry import LABS, NAMES
from smortboard.store.api import Store

LEVELS = ("low", "medium", "high")
MOST = 4
JOBS = {
    "builds": {"builds": 1, "plans": 0, "reviews": 0},
    # on a card the builder always plans; this one also takes part in plan mode
    "builds-plans": {"builds": 1, "plans": 1, "reviews": 0},
    "plans": {"builds": 0, "plans": 1, "reviews": 0},
    "reviews": {"builds": 0, "plans": 0, "reviews": 1},
    "both": {"builds": 0, "plans": 1, "reviews": 1},
}
_CALLED = {
    "builds": "builder",
    "builds-plans": "builder",
    "plans": "planner",
    "reviews": "reviewer",
    "both": "partner",
}
# name: agents beside the builder, planning, reviewing
_PREMADE = {"solo": (0, "low", "low"), "pair": (1, "medium", "medium"), "trio": (2, "high", "high")}
_NAME = re.compile(r"[a-z0-9][a-z0-9-]{0,23}")


def ready_labs() -> list[str]:
    """labs with an account, claude first; with none at all a team is still shown"""
    ready = set(profiles.configured_labs())
    return [lab for lab in LABS.values() if lab in ready] or ["anthropic"]


def job_of(agent: dict[str, Any]) -> str:
    ticks = {key: int(bool(agent[key])) for key in ("builds", "plans", "reviews")}
    return next(job for job, wanted in JOBS.items() if wanted == ticks)


def called(job: str) -> str:
    return _CALLED[job]


def member(lab: str, job: str) -> dict[str, Any]:
    model = catalog.pick_model(lab, "builder" if JOBS[job]["builds"] else "partner")
    return {"lab": lab, "model": model["id"], "effort": model["default_effort"], "job": job}


def _premade() -> dict[str, dict[str, Any]]:
    """codex builds where there is one, else the last lab. the others take turns beside it, the
    builder's own lab last, so different labs check each other"""
    labs = ready_labs()
    first = "openai" if "openai" in labs else labs[-1]
    beside = [*(lab for lab in labs if lab != first), first]
    return {
        name: {
            "planning": planning,
            "reviewing": reviewing,
            "agents": [
                # alone it also has to plan
                member(first, "builds" if others else "builds-plans"),
                *(member(beside[i % len(beside)], "both") for i in range(others)),
            ],
        }
        for name, (others, planning, reviewing) in _PREMADE.items()
    }


def listed(store: Store) -> dict[str, dict[str, Any]]:
    return {**_premade(), **store.teams()}


def usable(team: dict[str, Any]) -> list[dict[str, Any]]:
    """its agents as they can work today: a lab or model that is gone is replaced by one there is"""
    labs = ready_labs()
    found = []
    for row in team["agents"]:
        lab = row["lab"] if row["lab"] in labs else labs[0]
        known = lab == row["lab"] and catalog.find_model(lab, row["model"])
        found.append(row if known else member(lab, row["job"]))
    return found


def of_session(store: Store, session: dict[str, Any]) -> dict[str, Any]:
    agents = sorted(store.agents(session["id"]), key=lambda agent: not agent["builds"])
    return {
        "planning": session["planning"],
        "reviewing": session["reviewing"],
        "agents": [
            {"lab": a["lab"], "model": a["model"], "effort": a["effort"], "job": job_of(a)}
            for a in agents
        ],
    }


def save(store: Store, name: str, team: dict[str, Any]) -> None:
    if name in _PREMADE:
        raise ValueError(f"{name} comes with smortboard. save yours under another name")
    if not _NAME.fullmatch(name):
        raise ValueError("a team's name is up to 24 small letters, digits and dashes")
    store.save_team(name, team)


def forget(store: Store, name: str) -> None:
    if name not in store.teams():
        raise ValueError(f"{name} is not a team you saved")
    store.drop_team(name)
    if store.settings()["team"] == name:
        store.set_setting("team", "pair")


def make_default(store: Store, name: str) -> None:
    if name not in listed(store):
        raise ValueError(f"there is no team {name}")
    store.set_setting("team", name)


def default(store: Store) -> dict[str, Any]:
    teams = listed(store)
    return teams.get(store.settings()["team"], teams["pair"])


def shown(store: Store) -> list[dict[str, Any]]:
    """for the page: labs and models by the names people see"""
    own = store.teams()
    return [
        {
            "name": name, "own": name in own, "planning": team["planning"],
            "reviewing": team["reviewing"],
            "agents": [{
                **row, "lab": NAMES.get(row["lab"], row["lab"]),
                "label": (catalog.find_model(row["lab"], row["model"]) or {"label": row["model"]})["label"],
            } for row in team["agents"]],
        }
        for name, team in listed(store).items()
    ]  # fmt: skip
