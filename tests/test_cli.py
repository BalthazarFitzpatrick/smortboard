"""the command line, without a server"""

import socket
import sqlite3

import pytest

from smortboard import cli, profiles
from smortboard.store import Store
from tests.fakes import make_repo


@pytest.mark.fresh_install
def test_the_first_account_is_used_at_once(monkeypatch, capsys):
    monkeypatch.setattr("getpass.getpass", lambda prompt: "secret-token-value")
    cli.main(["accounts", "add", "claude", "home"])
    cli.main(["accounts"])
    out = capsys.readouterr().out
    assert "home" in out and "in use" in out
    assert "secret-token-value" not in out
    assert profiles.read_profile_token("anthropic", "home") == "secret-token-value"


@pytest.mark.fresh_install
def test_codex_wants_its_login_file(tmp_path):
    with pytest.raises(SystemExit, match="codex login"):
        cli.main(["accounts", "add", "codex", "work"])
    bad = tmp_path / "auth.json"
    bad.write_text("{}")
    with pytest.raises(SystemExit, match="access_token"):
        cli.main(["accounts", "add", "codex", "work", "--from", str(bad)])
    assert profiles.list_all_profiles() == []


def test_export_never_overwrites(tmp_path):
    db, copy = tmp_path / "board.db", tmp_path / "copy.db"
    Store(db).close()
    cli.main(["--db", str(db), "export", str(copy)])
    with pytest.raises(SystemExit, match="already there"):
        cli.main(["--db", str(db), "export", str(copy)])


def test_import_copies_open_cards_and_only_reads_the_old_file(tmp_path, capsys):
    repo = make_repo(tmp_path / "shop")
    path = tmp_path / "smortboard.db"
    old = sqlite3.connect(path)
    old.executescript(f"""
        CREATE TABLE boards (id, name, position);
        CREATE TABLE repos (id, board_id, name, path, default_branch, test_command);
        CREATE TABLE cards (id, repo_id, title, status, description, position);
        CREATE TABLE card_criteria (card_id, position, text);
        INSERT INTO boards VALUES ('b', 'shop', 0);
        INSERT INTO repos VALUES ('r', 'b', 'shop', '{repo.as_posix()}', 'development', 'true');
        INSERT INTO repos VALUES ('x', 'b', 'gone', '/not/there', 'main', NULL);
        INSERT INTO cards VALUES ('1', 'r', 'open one', 'todo', 'text', 0);
        INSERT INTO cards VALUES ('2', 'r', 'done one', 'accepted', '', 1);
        INSERT INTO card_criteria VALUES ('1', 0, 'it works');
    """)
    old.commit()
    old.close()
    before = path.read_bytes()
    db = tmp_path / "board.db"
    for _ in range(2):
        cli.main(["--db", str(db), "import-v1", str(path)])
    out = capsys.readouterr().out
    assert "1 open cards" in out and "gone: skipped" in out and "already a project" in out
    with Store(db) as store:
        [project] = store.projects()
        [card] = store.cards(project["id"])
    assert (card["title"], card["body"]) == ("open one", "text\n\ndone when:\n- it works")
    assert path.read_bytes() == before


def test_a_taken_port_is_said_in_words(tmp_path):
    with socket.socket() as taken:
        taken.bind(("127.0.0.1", 0))
        taken.listen()
        port = str(taken.getsockname()[1])
        with pytest.raises(SystemExit, match="cannot open port"):
            cli.main(["--db", str(tmp_path / "b.db"), "--port", port, "--no-browser"])


def test_a_secret_is_stored_out_of_sight_and_listed_by_name(monkeypatch, capsys):
    monkeypatch.setattr("getpass.getpass", lambda prompt: "a-key-of-mine")
    cli.main(["secrets", "add", "docs"])
    cli.main(["secrets"])
    out = capsys.readouterr().out
    assert "docs" in out and "a-key-of-mine" not in out
    cli.main(["secrets", "remove", "docs"])
    cli.main(["secrets"])
    assert "no secrets yet" in capsys.readouterr().out
    with pytest.raises(SystemExit, match="not a name"):
        cli.main(["secrets", "add", "../x"])
