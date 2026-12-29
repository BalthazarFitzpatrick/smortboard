"""the model lists come from the labs' own tools, and never break the packaged one"""

import json
import os
import time

import pytest

from smortboard.engine.vm import VmSpec
from smortboard.labs import catalog, models
from tests.fakes import FolderDriver, make_repo

CODEX = {
    "models": [
        {
            "slug": slug,
            "display_name": name,
            "visibility": seen,
            "default_reasoning_level": "low",
            "supported_reasoning_levels": [{"effort": x} for x in levels],
        }
        for slug, name, seen, levels in (
            ("gpt-6.3-astra", "GPT-6.3-Astra", "list", ("low", "high", "ultra", "persistent")),
            ("gpt-6.2-sol", "GPT-6.2-Sol", "list", ("low", "medium", "ultra")),
            ("codex-auto-review", "Codex Auto Review", "hide", ("low",)),
        )
    ]
}
CLAUDE = [
    {"value": "default", "resolvedModel": "claude-opus-5-6", "supportedEffortLevels": ["low"]},
    {"value": "opus", "resolvedModel": "claude-opus-5-6", "supportedEffortLevels": ["low", "max"]},
    {"value": "x", "resolvedModel": "claude-opus-7", "supportedEffortLevels": ["low", "medium"]},
    {"value": "y", "resolvedModel": "claude-haiku-4-5-20251001"},
]
ZAI = [
    {"id": "glm-6", "name": "GLM-6", "reasoning_options": [{"type": "effort", "values": ["high"]}]},
    {"id": "glm-6-flash", "name": "GLM-6-Flash"},
]
ACCOUNTS = [{"lab": lab, "profile": "a", "env": {}} for lab in ("anthropic", "openai", "zai")]


@pytest.fixture
def ask(tmp_path):
    """a container whose tools print what the real ones printed"""
    tools = tmp_path / "bin"
    tools.mkdir()
    reply = {"type": "control_response", "response": {"response": {"models": CLAUDE}}}
    for name, said in (("claude", reply), ("codex", CODEX), ("node", ZAI), ("curl", "")):
        (tools / f"{name}.json").write_text(json.dumps(said))
        script = f'#!/bin/sh\necho "$@" >> "{tools}/{name}.asked"\ncat "{tools}/{name}.json"\n'
        (tools / name).write_text(script)
        (tools / name).chmod(0o755)
    driver = FolderDriver(tmp_path / "vms", f"{tools}:{os.environ['PATH']}")
    driver.create(VmSpec(name="vm", workspace=make_repo(tmp_path / "repo")))
    told = []

    def run():
        models.refresh(driver, "vm", ACCOUNTS, lambda: told.append(1))
        return {lab: {row["id"]: row for row in entry["models"]} for lab, entry in load().items()}

    run.tools, run.told = tools, told
    return run


def load():
    return catalog.load_catalog()


@pytest.mark.posix_only
def test_new_models_and_efforts_come_from_the_labs(ask):
    before = {lab: {row["id"] for row in entry["models"]} for lab, entry in load().items()}
    found = ask()
    new = found["openai"]["gpt-6.3-astra"]
    # `persistent` is not one smortboard can use, and the tier comes from the older astra
    assert (new["label"], new["tier"]) == ("gpt-6.3 astra", "deep")
    assert (new["effort_levels"], new["default_effort"]) == (["low", "high", "ultra"], "low")
    assert found["openai"]["gpt-6.2-sol"]["effort_levels"] == ["low", "medium", "ultra"]
    assert "codex-auto-review" not in found["openai"]
    assert found["anthropic"]["claude-opus-7"]["label"] == "opus 7"
    assert found["anthropic"]["claude-opus-7"]["default_effort"] == "medium"
    assert found["anthropic"]["claude-opus-5-6"]["effort_levels"] == ["low", "max"]
    assert found["anthropic"]["claude-haiku-4-5"]["effort_levels"] == []
    assert (found["zai"]["glm-6"]["tier"], found["zai"]["glm-6-flash"]["tier"]) == (
        "standard",
        "light",
    )
    # nothing we know goes away, and a dialog still starts with the one we prefer
    assert all(names <= found[lab].keys() for lab, names in before.items())
    first = [next(iter(found[lab])) for lab in ("anthropic", "openai", "zai")]
    assert first == ["claude-opus-5-6", "gpt-6.2-sol", "glm-5.4"]
    assert ask.told == [1]


@pytest.mark.posix_only
def test_a_list_is_asked_once_a_day(ask):
    ask()
    ask()
    asked = ask.tools / "codex.asked"
    assert asked.read_text() == "debug models\n" and ask.told == [1]
    listed = models.read_listed()
    listed["openai"]["asked"] = time.time() - models.FRESH_SECONDS - 1
    models.listed_path().write_text(json.dumps(listed))
    ask()
    assert asked.read_text() == "debug models\n" * 2


@pytest.mark.posix_only
def test_a_lab_that_answers_nonsense_keeps_its_list(ask):
    (ask.tools / "codex.json").write_text("not json")
    (ask.tools / "claude.json").write_text('{"type": "other"}')
    found = ask()
    assert "glm-6" in found["zai"] and "gpt-6.2-sol" in found["openai"]
    assert models.read_listed().keys() == {"zai"}


@pytest.mark.parametrize(
    "text",
    ["{", "[]", '{"openai": 1}', '{"openai": {"models": [{"id": "x"}]}}',
     '{"openai": {"models": [{"id": "--x", "label": "x", "effort_levels": [], "default_effort": null}]}}'],
)  # fmt: skip
def test_a_broken_list_leaves_the_packaged_one(text):
    before = load()
    models.listed_path().write_text(text)
    assert load() == before
