"""the `smortboard` command: serve the board, and the few things that are done outside of it"""

import argparse
import contextlib
import getpass
import importlib.metadata
import os
import signal
import sqlite3
import webbrowser
from collections.abc import Iterator
from pathlib import Path

from smortboard import kit, profiles
from smortboard.checks import run_checks
from smortboard.crew.crew import Crew
from smortboard.engine import template
from smortboard.engine.vm import SbxDriver, VmError
from smortboard.import_v1 import import_v1
from smortboard.labs.registry import LABS
from smortboard.paths import db_path, v1_db_path
from smortboard.server.access import KEY_QUERY, load_or_create_api_key
from smortboard.server.app import build_server
from smortboard.store.api import Store, WrongDatabase

PORT = 8000
# loopback only: the key guards against web pages, not against other machines
HOST = "127.0.0.1"


def parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        prog="smortboard",
        description="define work on a board, and let a crew of coding agents build it",
        epilog="a flag wins over its SMORTBOARD_* variable, which wins over the default",
    )
    parser.add_argument(
        "--version", action="version", version=importlib.metadata.version("smortboard")
    )
    parser.add_argument("--db", help="database file (SMORTBOARD_DB; default: the user data folder)")
    parser.add_argument("--port", type=int, help=f"SMORTBOARD_PORT, default {PORT}")
    parser.add_argument("--host", help=f"SMORTBOARD_HOST, default {HOST}, this machine only")
    parser.add_argument("--no-browser", action="store_true", help="do not open a browser tab")
    verbs = parser.add_subparsers(dest="verb")

    accounts = verbs.add_parser("accounts", help="lab accounts: list, add, use, renew, remove")
    accounts.add_argument(
        "what", nargs="?", default="list", choices=["list", "add", "use", "renew", "remove"]
    )
    accounts.add_argument("lab", nargs="?", choices=list(LABS))
    accounts.add_argument("name", nargs="?")
    accounts.add_argument("--from", dest="source", help="read the login from this file")

    secret = verbs.add_parser("secrets", help="keys for mcp servers on the web: list, add, remove")
    secret.add_argument("what", nargs="?", default="list", choices=["list", "add", "remove"])
    secret.add_argument("name", nargs="?")

    image = verbs.add_parser("template", help="the container image sessions start from")
    image.add_argument("what", choices=["build"])
    verbs.add_parser("check", help="what is missing before a session can run")
    export = verbs.add_parser("export", help="write a copy of the whole board to a file")
    export.add_argument("path")
    old = verbs.add_parser("import-v1", help="copy projects and open cards from the first version")
    old.add_argument("path", nargs="?", help="its database file, default: where it always was")
    return parser.parse_args(argv)


def _accounts(args: argparse.Namespace) -> None:
    if args.what == "list":
        rows = profiles.list_all_profiles()
        for row in rows:
            lab = next(name for name, lab in LABS.items() if lab == row["lab"])
            marks = [
                word
                for word, on in (("in use", row["active"]), ("no file", not row["present"]))
                if on
            ]
            print(f"{lab:8} {row['name']:24} {', '.join(marks)}")
        if not rows:
            print("no accounts yet. `smortboard accounts add claude <name>`")
        return
    if not args.lab or not args.name:
        raise SystemExit(f"which one? smortboard accounts {args.what} <claude|codex> <name>")
    lab = LABS[args.lab]
    if args.what == "add":
        # codex runs on its chatgpt login file, claude on the token of `claude setup-token`
        kind = "auth_json" if args.lab == "codex" else "oauth"
        profiles.add_profile(args.name, _login(args), lab, kind)
        if profiles.active_profile(lab) is None:
            profiles.set_active(args.name, lab)
    elif args.what == "renew":
        profiles.renew_profile(args.name, _login(args), lab)
    elif args.what == "use":
        profiles.set_active(args.name, lab)
    else:
        profiles.remove_profile(args.name, lab=lab, referenced_cards=[])
    print(f"{args.what}: {args.lab} {args.name}")


def _login(args: argparse.Namespace) -> str:
    if args.source:
        return Path(args.source).expanduser().read_text(encoding="utf-8")
    if args.lab == "codex":
        raise SystemExit(
            "codex needs its login file: run `codex login`, then add `--from ~/.codex/auth.json`"
        )
    # never echoed, and never an argument, which would end up in the shell's history
    token = getpass.getpass("paste the token `claude setup-token` printed (it stays hidden): ")
    if not token.strip():
        raise SystemExit("nothing pasted")
    return token


def _secrets(args: argparse.Namespace) -> None:
    if args.what == "list":
        folder = kit.secret_file("x").parent
        names = sorted(path.name for path in folder.iterdir()) if folder.is_dir() else []
        print("\n".join(names) or "no secrets yet. `smortboard secrets add <name>`")
        return
    if not args.name:
        raise SystemExit(f"which one? smortboard secrets {args.what} <name>")
    path = kit.secret_file(args.name)
    if args.what == "remove":
        path.unlink(missing_ok=True)
    else:
        value = getpass.getpass(f"paste the key for {args.name} (it stays hidden): ").strip()
        if not value or any(char.isspace() for char in value):
            raise SystemExit("a key is one word")
        profiles.write_token_file(path, value)
    print(f"{args.what}: {args.name}")


def _check() -> None:
    rows = run_checks()
    for row in rows:
        mark = "ok     " if row["ok"] else "missing" if row["needed"] else "note   "
        print(f"{mark} {row['name']}" + (f"\n        {row['fix']}" if row["fix"] else ""))
    if any(row["needed"] and not row["ok"] for row in rows):
        raise SystemExit(1)


def _export(path: str, db: Path) -> None:
    if not db.exists():
        raise SystemExit(f"there is no board at {db}")
    if Path(path).exists():
        raise SystemExit(f"{path} is already there")
    with Store(db) as store:
        store.backup(path)
    print(f"wrote {path}. to use it: smortboard --db {path}")


def _import(path: str | None, db: Path) -> None:
    with Store(db) as store:
        for line in import_v1(store, Path(path) if path else v1_db_path()):
            print(line)
    print("the old database was only read and is still there")


@contextlib.contextmanager
def _only_one(db: Path) -> Iterator[None]:
    """one smortboard per board: a second would call the running sessions of the first broken.
    sqlite's lock works the same on every os and goes with the process, however it ends"""
    db.parent.mkdir(parents=True, exist_ok=True)
    lock = sqlite3.connect(f"{db}.lock", timeout=0, isolation_level=None)
    try:
        lock.execute("BEGIN EXCLUSIVE")
        yield
    except sqlite3.OperationalError as exc:
        if "locked" not in str(exc):
            raise
        raise SystemExit(f"smortboard already runs on {db}") from exc
    finally:
        lock.close()


def _serve(args: argparse.Namespace, db: Path) -> None:
    key = load_or_create_api_key()
    port = args.port if args.port is not None else int(os.environ.get("SMORTBOARD_PORT") or PORT)
    host = args.host or os.environ.get("SMORTBOARD_HOST") or HOST
    with _only_one(db), Store(db) as store:
        crew = Crew(store)
        try:
            server = build_server(store, crew, port, key, host)
        except OSError as exc:
            raise SystemExit(f"cannot open port {port}: {exc.strerror}. try --port") from exc
        crew.carry_on()
        # the key rides the first page load only; the page swaps it for a cookie
        url = f"http://127.0.0.1:{server.server_address[1]}/ui/index.html?{KEY_QUERY}={key}"
        print(f"smortboard is on {url}\nboard: {db}", flush=True)
        if not args.no_browser:
            webbrowser.open(url)
        # a kill ends it like ctrl c does, or its agents would work on with nobody listening
        signal.signal(signal.SIGTERM, signal.default_int_handler)
        with contextlib.suppress(KeyboardInterrupt):
            server.serve_forever()
        server.server_close()
        crew.close()
        with contextlib.suppress(TimeoutError):
            crew.join(10)


def main(argv: list[str] | None = None) -> None:
    args = parse_args(argv)
    try:
        if args.verb == "accounts":
            _accounts(args)
        elif args.verb == "secrets":
            _secrets(args)
        elif args.verb == "template":
            template.build(SbxDriver())
        elif args.verb == "check":
            _check()
        elif args.verb == "export":
            _export(args.path, db_path(args.db))
        elif args.verb == "import-v1":
            _import(args.path, db_path(args.db))
        else:
            _serve(args, db_path(args.db))
    except (kit.KitError, profiles.ProfileError, WrongDatabase, VmError, OSError) as exc:
        raise SystemExit(str(exc)) from exc


if __name__ == "__main__":
    main()
