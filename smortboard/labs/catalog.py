"""packaged model choices, with what the labs list now and then operator data on top"""

import json
import math
import os
import re
from importlib.resources import files
from pathlib import Path
from typing import Any

from smortboard.labs import models as live

_LAB = re.compile(r"[a-z][a-z0-9_-]{0,49}\Z")
_MODEL = re.compile(r"[A-Za-z0-9][A-Za-z0-9._:\[\]-]{0,99}\Z")
_TIERS = {"light", "standard", "deep"}
# what a model can be preferred for: the one that builds, or those who plan and review with it
ROLES = ("builder", "partner")
EFFORT_LEVELS = ("none", "minimal", "low", "medium", "high", "xhigh", "max", "ultra")
LEGACY_EFFORT_LEVELS = ("low", "medium", "high")


def parse_ref(value: str) -> tuple[str, str]:
    """split a model ref; a bare legacy model belongs to anthropic"""
    if not isinstance(value, str):
        raise ValueError("model ref must be a string")
    lab, model = value.split("/", 1) if "/" in value else ("anthropic", value)
    if not _LAB.fullmatch(lab) or not _MODEL.fullmatch(model):
        raise ValueError(f"invalid model ref: {value!r}")
    return lab, model


def _validate(catalog: Any) -> None:
    if not isinstance(catalog, dict):
        raise ValueError("catalog must be an object keyed by lab")
    for lab, entry in catalog.items():
        if not _LAB.fullmatch(lab) or not isinstance(entry, dict):
            raise ValueError(f"invalid catalog lab: {lab!r}")
        if not isinstance(entry.get("adapter"), str) or not entry["adapter"]:
            raise ValueError(f"catalog lab {lab!r} needs an adapter")
        if not isinstance(entry.get("models"), list):
            raise ValueError(f"catalog lab {lab!r} needs a models list")
        seen = set()
        for model in entry["models"]:
            if not isinstance(model, dict):
                raise ValueError(f"invalid model in catalog lab {lab!r}")
            _, name = parse_ref(f"{lab}/{model.get('id', '')}")
            if name in seen:
                raise ValueError(f"duplicate catalog model: {lab}/{name}")
            seen.add(name)
            if model.get("tier") not in _TIERS:
                raise ValueError(f"invalid tier for {lab}/{name}")
            if not isinstance(model.get("label"), str) or not model["label"]:
                raise ValueError(f"missing label for {lab}/{name}")
            levels = model.setdefault("effort_levels", list(LEGACY_EFFORT_LEVELS))
            if (
                not isinstance(levels, list)
                or any(not isinstance(level, str) or level not in EFFORT_LEVELS for level in levels)
                or len(set(levels)) != len(levels)
            ):
                raise ValueError(f"invalid effort_levels for {lab}/{name}")
            default = model.setdefault("default_effort", None)
            if default is not None and default not in levels:
                raise ValueError(f"invalid default_effort for {lab}/{name}")
            preferred = model.get("prefer_for", [])
            if not isinstance(preferred, list) or any(role not in ROLES for role in preferred):
                raise ValueError(f"invalid prefer_for for {lab}/{name}")
            prices = model.get("price_per_mtok")
            if prices is not None:
                if not isinstance(prices, dict):
                    raise ValueError(f"invalid prices for {lab}/{name}")
                for key, price in prices.items():
                    if (
                        key not in {"input", "cached_input", "output"}
                        or isinstance(price, bool)
                        or not isinstance(price, int | float)
                        or not math.isfinite(price)
                        or price < 0
                    ):
                        raise ValueError(f"invalid price for {lab}/{name}: {key}")


def _with_listed(catalog: dict[str, Any], listed: dict[str, Any]) -> dict[str, Any]:
    """what a lab lists decides efforts and order. our own names, tiers and preferences stay, and so
    do models it leaves out, since a tool may list only the newest"""
    for lab in catalog.keys() & listed.keys():
        known = {row["id"]: row for row in catalog[lab]["models"]}
        tiers = {_family(row["label"]): row["tier"] for row in known.values()}
        rows = {}
        for row in listed[lab]["models"]:
            old = known.get(row["id"], {})
            levels = [level for level in row["effort_levels"] if level in EFFORT_LEVELS]
            default = old.get("default_effort") or row["default_effort"]
            rows[row["id"]] = {
                "label": row["label"],
                "tier": tiers.get(_family(row["label"]), "standard"),
                **old,
                "id": row["id"],
                "effort_levels": levels,
                "default_effort": default if default in levels else None,
            }
        # the dialogs start with the first one, and they are for partners
        both = {**rows, **{name: row for name, row in known.items() if name not in rows}}
        catalog[lab]["models"] = sorted(
            both.values(),
            key=lambda row: ("partner" not in row.get("prefer_for", []), "prefer_for" not in row),
        )
    return catalog


def _family(label: str) -> str:
    """astra for gpt-6.3 astra, opus for opus 5.6"""
    return (re.findall(r"[a-z]+", label) or [""])[-1]


def load_catalog(override_path: str | Path | None = None) -> dict[str, Any]:
    """merge overrides by lab/model; missing override files have no side effects"""
    packaged = files("smortboard.labs").joinpath("catalog.json").read_text(encoding="utf-8")
    try:
        catalog = _with_listed(json.loads(packaged), live.read_listed())
        _validate(catalog)
    except (ValueError, KeyError, TypeError, AttributeError):
        # a list a lab gave must never keep the board from starting
        catalog = json.loads(packaged)
    config_root = (
        Path(os.environ.get("APPDATA", Path.home() / "AppData" / "Roaming"))
        if os.name == "nt"
        else Path(os.environ.get("XDG_CONFIG_HOME", Path.home() / ".config"))
    )
    path = (
        Path(override_path)
        if override_path is not None
        else config_root / "smortboard" / "catalog.json"
    )
    if path.exists():
        override = json.loads(path.read_text(encoding="utf-8"))
        if not isinstance(override, dict):
            raise ValueError("catalog override must be an object keyed by lab")
        for lab, entry in override.items():
            if not isinstance(entry, dict) or not isinstance(entry.get("models", []), list):
                raise ValueError(f"invalid override for lab {lab!r}")
            base = catalog.get(lab, {"models": []})
            models = {model["id"]: model for model in base["models"]}
            for model in entry.get("models", []):
                if not isinstance(model, dict) or not isinstance(model.get("id"), str):
                    raise ValueError(f"invalid model override for lab {lab!r}")
                name = model["id"]
                models[name] = {**models.get(name, {}), **model}
            catalog[lab] = {**base, **entry, "models": list(models.values())}
    _validate(catalog)
    return catalog


def resolve_ref(value: str | None, catalog: dict[str, Any] | None = None) -> tuple[str, str] | None:
    """return a known ref, or None so a proposed unknown model can use the board default"""
    try:
        lab, model = parse_ref(value)
    except ValueError:
        return None
    catalog = load_catalog() if catalog is None else catalog
    if any(row["id"] == model for row in catalog.get(lab, {}).get("models", [])):
        return lab, model
    return None


def tier_of(value: str | None, catalog: dict[str, Any] | None = None) -> str | None:
    catalog = load_catalog() if catalog is None else catalog
    ref = resolve_ref(value, catalog)
    if ref is None:
        return None
    lab, model = ref
    return next(row["tier"] for row in catalog[lab]["models"] if row["id"] == model)


def supported_efforts(lab: str, model: str, catalog: dict | None = None) -> list[str]:
    """legacy uncatalogued names retain the old effort contract"""
    catalog = load_catalog() if catalog is None else catalog
    row = next((row for row in catalog.get(lab, {}).get("models", []) if row["id"] == model), {})
    return list(row.get("effort_levels", LEGACY_EFFORT_LEVELS))


def validate_effort(lab: str, model: str, effort: Any, catalog: dict | None = None) -> None:
    if effort is not None and effort not in supported_efforts(lab, model, catalog):
        raise ValueError(f"effort {effort!r} is not supported by {lab}/{model}")


def pick_model(lab: str, role: str, catalog: dict | None = None) -> dict[str, Any]:
    """the lab's own preference for a role, else its first standard model"""
    catalog = load_catalog() if catalog is None else catalog
    rows = catalog[lab]["models"]
    preferred = [row for row in rows if role in row.get("prefer_for", [])]
    standard = [row for row in rows if row["tier"] == "standard"]
    return (preferred or standard or rows)[0]


def find_model(lab: str, text: str, catalog: dict | None = None) -> dict[str, Any] | None:
    """a model by id or by its label as typed on the command line: opus-5.6"""
    catalog = load_catalog() if catalog is None else catalog
    wanted = text.strip().lower().replace(" ", "-")
    for row in catalog.get(lab, {}).get("models", []):
        if wanted in (row["id"].lower(), row["label"].lower().replace(" ", "-")):
            return row
    return None
