"""skills on this computer: the project's own first, then smortboard's folder, then the user's

all of them go into the container with the kit; `/skill` also hands one over as text, to run it now
"""

import re
from pathlib import Path

from smortboard.paths import APP, config_base

HOME = Path.home()
PLACES = (".claude/skills", ".agents/skills")
# the text can also start on the next line, after a > or |
_ABOUT = re.compile(r"^description:\s*(?:[>|][+-]?\s*\n\s+)?(.+)$", re.MULTILINE)
_NAME = re.compile(r"[A-Za-z0-9._-]+")


def _folders(project: str) -> list[Path]:
    ours = config_base() / APP / "skills"
    return [*(Path(project) / place for place in PLACES), ours, *(HOME / p for p in PLACES)]


def _found(folder: Path, project: str) -> bool:
    """a repo's skill must not be a link to something else on this computer"""
    path, repo = folder / "SKILL.md", Path(project)
    if not path.is_file():
        return False
    return not folder.is_relative_to(repo) or path.resolve().is_relative_to(repo.resolve())


def folder(project: str, name: str) -> Path | None:
    if not _NAME.fullmatch(name) or name.startswith("."):
        return None
    return next((f / name for f in _folders(project) if _found(f / name, project)), None)


def listed(project: str) -> list[dict[str, str]]:
    found: dict[str, str] = {}
    for place in _folders(project):
        for path in sorted(place.glob("*/SKILL.md")):
            if not _NAME.fullmatch(path.parent.name) or not _found(path.parent, project):
                continue
            text = path.read_text(encoding="utf-8", errors="replace")[:4000]
            about = _ABOUT.search(text)
            line = about.group(1).strip(" \"'>|")[:120] if about else ""
            found.setdefault(path.parent.name, line)
    return [{"name": name, "about": about} for name, about in sorted(found.items())]


def read(project: str, name: str) -> str | None:
    found = folder(project, name)
    return (found / "SKILL.md").read_text(encoding="utf-8", errors="replace") if found else None
