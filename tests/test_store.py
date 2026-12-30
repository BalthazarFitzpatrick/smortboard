"""the store: its file, its rules, and what survives"""

import sqlite3

import pytest

from smortboard.store import Store
from smortboard.store.api import NotFound, WrongDatabase


@pytest.fixture
def store(tmp_path):
    with Store(tmp_path / "board.db") as made:
        yield made


def test_a_file_of_the_first_version_is_refused_and_left_alone(tmp_path):
    path = tmp_path / "smortboard.db"
    old = sqlite3.connect(path)
    old.execute("CREATE TABLE boards (id TEXT)")
    old.commit()
    old.close()
    before = path.read_bytes()
    with pytest.raises(WrongDatabase, match="import-v1"):
        Store(path)
    assert path.read_bytes() == before


def test_a_newer_file_is_refused(tmp_path):
    path = tmp_path / "board.db"
    Store(path).close()
    db = sqlite3.connect(path)
    db.execute("PRAGMA user_version = 99")
    db.close()
    with pytest.raises(WrongDatabase, match="newer"):
        Store(path)


def test_everything_is_there_after_a_restart_and_in_a_backup(tmp_path):
    with Store(tmp_path / "board.db") as store:
        project = store.add_project("p", "/p", "main")
        card = store.add_card(project["id"], "title", "body")
        session = store.add_session(project["id"], "s", "card/s", card["id"])
        store.add_message(session["id"], "you", "you", "hello", data={"prompt": "x"})
        store.backup(tmp_path / "copy.db")
    for name in ("board.db", "copy.db"):
        with Store(tmp_path / name) as store:
            assert store.session_of(card["id"])["name"] == "s"
            assert store.messages(session["id"])[0]["data"] == {"prompt": "x"}


def test_a_gone_agent_keeps_its_name(store):
    project = store.add_project("p", "/p", "main")
    session = store.add_session(project["id"], "s", "b")
    values = {"lab": "openai", "profile": "a", "model": "m", "builds": 1}
    first = store.add_agent(session["id"], "builder", **values)
    store.set_agent(first["id"], gone=1)
    assert store.add_agent(session["id"], "builder", **values)["name"] == "builder-2"
    assert len(store.agents(session["id"])) == 1


def test_an_objection_is_closed_once(store):
    project = store.add_project("p", "/p", "main")
    session = store.add_session(project["id"], "s", "b")
    row = store.add_objection(session["id"], "reviewer", "c", "e", 1)
    store.close_objection(row["id"], "you", "decided", "mine")
    store.close_objection(row["id"], "reviewer", "settled", "late")
    assert store.objections(session["id"])[0]["closed_by"] == "you"


def test_settings_take_only_their_own_choices(store):
    defaults = {"limit": "ask me", "many": "4", "team": "pair", "kit_off": "[]", "stopped": "no"}
    assert store.settings() == defaults
    store.set_setting("many", "8")
    assert store.settings()["many"] == "8"
    with pytest.raises(ValueError):
        store.set_setting("many", "7")


def test_removing_a_project_takes_its_cards_along(store):
    project = store.add_project("p", "/p", "main")
    card = store.add_card(project["id"], "t")
    store.remove_project(project["id"])
    with pytest.raises(NotFound):
        store.card(card["id"])


def test_changes_are_announced_with_their_session(store):
    heard = []
    store.on_change = heard.append
    project = store.add_project("p", "/p", "main")
    session = store.add_session(project["id"], "s", "b")
    store.add_message(session["id"], "you", "you", "hi")
    assert heard == [None, session["id"], session["id"]]
