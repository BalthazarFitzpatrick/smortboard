"""one fresh adapter per turn, so what it reads never leaks into the next one"""

from smortboard.labs.base import LabAdapter
from smortboard.labs.claude_code import ClaudeCode
from smortboard.labs.codex import Codex
from smortboard.labs.opencode import OpenCode

# the name people type, and the lab behind it
LABS = {"claude": "anthropic", "codex": "openai", "zai": "zai"}
NAMES = {lab: name for name, lab in LABS.items()}
_ADAPTERS = {"anthropic": ClaudeCode, "openai": Codex, "zai": OpenCode}


def get_adapter(lab: str) -> LabAdapter:
    if lab not in _ADAPTERS:
        raise ValueError(f"unknown lab: {lab}")
    return _ADAPTERS[lab]()
