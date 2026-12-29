"""where smortboard keeps its files on each os: one place for every os difference in paths"""

import os
from pathlib import Path

from platformdirs import user_data_dir

APP = "smortboard"
DB_ENV = "SMORTBOARD_DB"
CARD_TOKEN_PATH_ENV = "SMORTBOARD_CARD_TOKEN_PATH"


def config_base() -> Path:
    """APPDATA on windows, XDG_CONFIG_HOME or ~/.config elsewhere"""
    if os.name == "nt":
        return Path(os.environ.get("APPDATA", Path.home() / "AppData" / "Roaming"))
    return Path(os.environ.get("XDG_CONFIG_HOME", Path.home() / ".config"))


def card_token_path() -> Path:
    """the first version's single claude token, still read as the profile named default"""
    override = os.environ.get(CARD_TOKEN_PATH_ENV)
    return Path(override) if override else config_base() / APP / "card_token"


def data_dir() -> Path:
    path = Path(user_data_dir(APP))
    path.mkdir(parents=True, exist_ok=True)
    # the db holds repo paths and whole conversations; mkdir's mode is skipped on an existing dir
    path.chmod(0o700)
    return path


def db_path(flag: str | None = None) -> Path:
    if flag or os.environ.get(DB_ENV):
        return Path(flag or os.environ[DB_ENV])
    return data_dir() / "board.db"


def v1_db_path() -> Path:
    return Path(user_data_dir(APP)) / "smortboard.db"
