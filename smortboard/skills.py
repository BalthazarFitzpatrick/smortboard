"""skills an agent can be given: the project's own first, then the user's

a skill is handed over as text in a message, so it works the same for every lab
"""

import re
from pathlib import Path

PLACES = (".claude/skills", ".agents/skills")
_ABOUT = re.compile(r"^description:\s*(.+)$", re.MULTILINE)
_NAME = re.compile(r"[A-Za-z0-9._-]+")


def _folders(project: str) -> list[Path]:
    return [Path(project) / place for place in PLACES] + [Path.home() / place for place in PLACES]


def listed(project: str) -> list[dict[str, str]]:
    found: dict[str, str] = {}
    for folder in _folders(project):
        for path in sorted(folder.glob("*/SKILL.md")):
            text = path.read_text(encoding="utf-8", errors="replace")[:4000]
            about = _ABOUT.search(text)
            line = about.group(1).strip(" \"'>|")[:120] if about else ""
            found.setdefault(path.parent.name, line)
    return [{"name": name, "about": about} for name, about in sorted(found.items())]


def read(project: str, name: str) -> str | None:
    if not _NAME.fullmatch(name) or name.startswith("."):
        return None
    for folder in _folders(project):
        path = folder / name / "SKILL.md"
        if path.is_file():
            return path.read_text(encoding="utf-8", errors="replace")
    return None
