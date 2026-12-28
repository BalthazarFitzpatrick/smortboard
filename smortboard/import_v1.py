"""projects and open cards out of the first version's database, which is only ever read"""

import sqlite3
from pathlib import Path

from smortboard.store.api import Store


def import_v1(store: Store, path: Path) -> list[str]:
    """one line per project or problem. a project that is already there gets no cards twice"""
    if not path.is_file():
        raise FileNotFoundError(f"no old database at {path}")
    old = sqlite3.connect(f"{path.resolve().as_uri()}?mode=ro", uri=True)
    old.row_factory = sqlite3.Row
    try:
        return [_repo(store, old, row) for row in old.execute(
            "SELECT repos.*, boards.name AS board FROM repos JOIN boards ON boards.id = board_id "
            "ORDER BY boards.position, repos.rowid"
        ).fetchall()]  # fmt: skip
    finally:
        old.close()


def _repo(store: Store, old: sqlite3.Connection, repo: sqlite3.Row) -> str:
    path = Path(repo["path"]).expanduser()
    if not (path / ".git").exists():
        return f"{repo['name']}: skipped, {path} is not a git repo any more"
    try:
        project = store.add_project(
            repo["name"], str(path.resolve()), repo["default_branch"], repo["test_command"]
        )
    except ValueError as exc:
        return f"{repo['name']}: skipped, {exc}"
    cards = old.execute(
        "SELECT * FROM cards WHERE repo_id = ? AND status IN ('todo', 'doing', 'checking') "
        "ORDER BY position",
        (repo["id"],),
    ).fetchall()
    for card in cards:
        store.add_card(project["id"], card["title"], _body(old, card))
    return f"{repo['name']}: {len(cards)} open cards, all in to do"


def _body(old: sqlite3.Connection, card: sqlite3.Row) -> str:
    wanted = "SELECT text FROM card_criteria WHERE card_id = ? ORDER BY position"
    lines = [f"- {row['text']}" for row in old.execute(wanted, (card["id"],))]
    parts = [card["description"] or "", "done when:\n" + "\n".join(lines) if lines else ""]
    return "\n\n".join(part for part in parts if part)
