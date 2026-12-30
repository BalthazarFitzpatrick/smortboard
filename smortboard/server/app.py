"""the http server: the gate in front of every request, the json api, the live stream, the assets"""

import json
import os
import re
import shutil
from collections.abc import Callable
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any
from urllib.parse import parse_qs, urlsplit

from smortboard import kit, profiles, repos, skills
from smortboard.checks import run_checks
from smortboard.crew import plan as plans
from smortboard.crew import teams
from smortboard.crew.crew import Crew, Refused
from smortboard.engine.git_bridge import (
    BridgeRefused,
    NoBranch,
    NotUsable,
    check_folder,
    repair_folder,
)
from smortboard.labs.registry import LABS
from smortboard.server import access
from smortboard.server.assets import AssetNotFound, content_type_for, resolve_asset
from smortboard.server.live import Live
from smortboard.server.view import board
from smortboard.store.api import NotFound, Store

MAX_BODY = 1_000_000
# a client that sends half a request must not hold its thread for ever
REQUEST_SECONDS = 30
# meters set their width in a style attribute; style elements and scripts stay 'self'
CSP = (
    "default-src 'self'; script-src 'self'; style-src 'self'; style-src-attr 'unsafe-inline'; "
    "img-src 'self' data:; object-src 'none'; base-uri 'none'; frame-ancestors 'none'; "
    "form-action 'none'"
)
_PAGE = "/ui/index.html"
_ID = "([0-9a-f]{8})"


class BadBody(ValueError):
    def __init__(self, status: int, text: str) -> None:
        super().__init__(text)
        self.status = status


class Api:
    """every route: what it needs from the body, and what it answers"""

    def __init__(self, store: Store, crew: Crew) -> None:
        self.store, self.crew = store, crew
        routes: list[tuple[str, str, Callable[..., Any]]] = [
            ("GET", "/api/state", lambda body, query: board(store)),
            ("GET", "/api/checks", lambda body, query: run_checks()),
            ("GET", "/api/folders", lambda body, query: repos.list_folders(query.get("under"))),
            ("GET", "/api/look", lambda body, query: repos.look_at(query["path"])),
            ("POST", "/api/projects", self.add_project),
            ("PATCH", f"/api/projects/{_ID}", self.edit_project),
            ("DELETE", f"/api/projects/{_ID}", self.remove_project),
            ("GET", f"/api/projects/{_ID}/skills", self.list_skills),
            ("GET", f"/api/projects/{_ID}/kit", self.show_kit),
            ("POST", "/api/kit", self.switch_kit),
            ("POST", f"/api/projects/{_ID}/cards", self.add_card),
            ("POST", f"/api/projects/{_ID}/sessions", lambda b, q, i: crew.new_session(i)),
            ("PATCH", f"/api/cards/{_ID}", self.edit_card),
            ("DELETE", f"/api/cards/{_ID}", self.remove_card),
            ("DELETE", f"/api/sessions/{_ID}", lambda b, q, i: self.crew.delete(i)),
            ("POST", f"/api/cards/{_ID}/open", lambda b, q, i: crew.open_card(i)),
            ("POST", f"/api/cards/{_ID}/accept", lambda b, q, i: crew.accept(i)),
            ("POST", f"/api/cards/{_ID}/reject", lambda b, q, i: crew.reject(i)),
            ("GET", f"/api/sessions/{_ID}/messages", self.messages),
            ("POST", f"/api/sessions/{_ID}/say", self.say),
            ("POST", f"/api/sessions/{_ID}/command", self.command),
            ("POST", "/api/board/stop", lambda b, q: {"stopped": crew.stop_board()}),
            ("POST", "/api/board/resume", lambda b, q: {"resumed": crew.resume_board()}),
            ("GET", rf"/api/sessions/{_ID}/plans/(\d+)", self.show_plan),
            ("POST", "/api/settings", self.set_setting),
            ("POST", "/api/accounts", self.add_account),
            ("POST", "/api/accounts/renew", self.renew_account),
            ("POST", "/api/accounts/use", self.use_account),
            ("DELETE", r"/api/accounts/([a-z]+)/([A-Za-z0-9_-]+)", self.remove_account),
            ("DELETE", r"/api/teams/([a-z0-9-]+)", lambda b, q, name: teams.forget(store, name)),
        ]
        self.routes = [(verb, re.compile(path), run) for verb, path, run in routes]

    def answer(self, verb: str, path: str, body: dict[str, Any], query: dict[str, str]):
        for method, pattern, run in self.routes:
            match = pattern.fullmatch(path) if method == verb else None
            if match:
                return 200, run(body, query, *match.groups())
        return 404, {"error": f"no route for {verb} {path}"}

    def add_project(self, body, query):
        found = repos.look_at(body["path"])
        test = body.get("test_command", found["test_command"])
        name, base = body.get("name") or found["name"], body.get("base") or found["base"]
        # said now, or the first session finds out
        (repair_folder if body.get("repair") is True else check_folder)(found["path"])
        repos.ready_base(found["path"], base, body.get("create") is True)
        return self.store.add_project(name, found["path"], base, test)

    def edit_project(self, body, query, project_id):
        if "merge" in body and body["merge"] not in ("ask", "free"):
            raise ValueError("merging is ask or free")
        if "base" in body:
            base = str(body["base"]).strip()
            self.crew.work_from(project_id, base, body.get("create") is True)
        return self.store.set_project(project_id, **_only(body, "name", "test_command", "merge"))

    def remove_project(self, body, query, project_id):
        """takes it off the board; the repo and its branches are not touched"""
        rows = self.store.sessions(project_id)
        if any(row["state"] in ("working", "queued") for row in rows):
            raise Refused("a session of this project is working. stop it first.")
        for row in rows:
            self.crew.end(row["id"])
        self.store.remove_project(project_id)
        for row in rows:
            shutil.rmtree(self.store.path.parent / "logs" / row["id"], ignore_errors=True)

    def list_skills(self, body, query, project_id):
        return skills.listed(self.store.project(project_id)["path"])

    def show_kit(self, body, query, project_id):
        return kit.shown(kit.load(self.store.project(project_id)["path"], self.store))

    def switch_kit(self, body, query):
        if not isinstance(body["key"], str) or not isinstance(body["on"], bool):
            raise ValueError("a key, and on as true or false")
        kit.switch(self.store, body["key"], body["on"])

    def add_card(self, body, query, project_id):
        return self.store.add_card(project_id, _title(body), str(body.get("body") or "").strip())

    def _not_started(self, card_id: str) -> None:
        if plans.started(self.store, self.store.card(card_id)):
            raise Refused("this card is under way. tell its session what should change.")

    def edit_card(self, body, query, card_id):
        self._not_started(card_id)
        text, before = str(body.get("body") or "").strip(), self.store.card(card_id)
        card = self.store.set_card(card_id, title=_title(body), body=text)
        plans.follow_board(self.store, card, before)
        return card

    def show_plan(self, body, query, session_id, number):
        found = plans.version(self.store, session_id, int(number))
        if found is None:
            raise NotFound(f"there is no plan {number} in this session")
        return found

    def remove_card(self, body, query, card_id):
        self._not_started(card_id)
        card = self.store.card(card_id)
        self.store.remove_card(card_id)
        plans.follow_board(self.store, card)
        # another one may have waited for nothing else
        self.crew.start_ready(card["project_id"])

    def messages(self, body, query, session_id):
        self.store.session(session_id)
        return self.store.messages(session_id, int(query.get("after", 0)))

    def say(self, body, query, session_id):
        return self.crew.say(session_id, body["text"], body.get("to") or "everyone")

    def set_setting(self, body, query):
        if body["key"] == "team":
            teams.make_default(self.store, body["value"])
        elif body["key"] == "kit_off":
            raise ValueError("the kit has its own switch")
        elif body["key"] == "stopped":
            raise ValueError("the board has its own button")
        else:
            self.store.set_setting(body["key"], body["value"])

    # a login goes from the request into its file and nowhere else: no answer and no log holds it

    def add_account(self, body, query):
        profiles.add_login(_text(body, "name"), _text(body, "token"), _lab(body["lab"]))
        self.store.on_change(None)

    def renew_account(self, body, query):
        lab = _lab(body["lab"])
        login = profiles.clean_login(_text(body, "token"), lab)
        profiles.renew_profile(_text(body, "name"), login, lab)
        self.store.on_change(None)

    def use_account(self, body, query):
        profiles.set_active(_text(body, "name"), _lab(body["lab"]))
        self.store.on_change(None)

    def remove_account(self, body, query, lab, name):
        """agents that ran on it go on with another account of the lab, or it stays"""
        lab = _lab(lab)
        self.crew.leave_account(lab, name)
        profiles.remove_profile(name, lab=lab, referenced_cards=[])
        other = profiles.pick_available(lab)
        if other and profiles.active_profile(lab) is None:
            profiles.set_active(other, lab)
        self.store.on_change(None)

    def command(self, body, query, session_id):
        words = body.get("words") or []
        if not all(isinstance(word, str) for word in words):
            raise ValueError("words are text")
        self.crew.command(session_id, str(body["name"]), words)


def _only(body: dict[str, Any], *keys: str) -> dict[str, Any]:
    return {key: body[key] or None if key == "test_command" else body[key]
            for key in keys if key in body}  # fmt: skip


def _lab(name: Any) -> str:
    if name not in LABS:
        raise ValueError(f"a lab is one of {', '.join(LABS)}")
    return LABS[name]


def _text(body: dict[str, Any], key: str) -> str:
    if not isinstance(body[key], str) or not body[key].strip():
        raise ValueError(f"{key} is missing")
    return body[key].strip()


def _title(body: dict[str, Any]) -> str:
    title = " ".join(str(body.get("title") or "").split())
    if not title:
        raise ValueError("a card needs a title")
    return title[:200]


class BoardServer(ThreadingHTTPServer):
    daemon_threads = True
    # on windows this option lets two servers share a port, on posix it only skips a wait
    allow_reuse_address = os.name != "nt"

    def __init__(self, address, handler, live: Live) -> None:
        # first: when the port is taken, the base class closes this before it is done
        self.live = live
        super().__init__(address, handler)

    def server_close(self) -> None:
        self.live.close()
        super().server_close()


def build_server(
    store: Store, crew: Crew, port: int, api_key: str, host: str = "127.0.0.1"
) -> BoardServer:
    live, api, hosts = Live(), Api(store, crew), access.allowed_hostnames(host)
    store.on_change = live.changed

    class Handler(BaseHTTPRequestHandler):
        timeout = REQUEST_SECONDS

        def log_message(self, *args: object) -> None:
            pass

        def do_GET(self) -> None:
            self._serve("GET")

        def do_POST(self) -> None:
            self._serve("POST")

        def do_PATCH(self) -> None:
            self._serve("PATCH")

        def do_DELETE(self) -> None:
            self._serve("DELETE")

        def _serve(self, verb: str) -> None:
            url = urlsplit(self.path)
            query = {key: values[0] for key, values in parse_qs(url.query).items()}
            refusal = self._refusal(verb, url.path)
            if refusal:
                self._json(*refusal)
            elif url.path == "/health":
                self._json(200, {"ok": True})
            elif url.path == "/api/stream":
                self._stream()
            elif url.path.startswith("/api/"):
                self._api(verb, url.path, query)
            elif verb != "GET":
                self._json(404, {"error": "no such page"})
            elif url.path == "/":
                self._redirect()
            else:
                self._asset(url.path, query)

        def _refusal(self, verb: str, path: str) -> tuple[int, dict] | None:
            headers = self.headers
            if not access.host_ok(headers.get("Host"), hosts):
                return 403, {"error": "unexpected host header"}
            origin, fetch_site = headers.get("Origin"), headers.get("Sec-Fetch-Site")
            if not access.origin_ok(verb, origin, fetch_site, headers.get("Host")):
                return 403, {"error": "cross-origin request refused"}
            if not path.startswith("/api/"):
                return None
            cookie = access.cookie_value(headers.get("Cookie"), self._cookie())
            if access.key_ok(headers.get(access.KEY_HEADER) or cookie, api_key):
                return None
            return 401, {"error": "no key. open the link smortboard printed on start."}

        def _cookie(self) -> str:
            return access.cookie_name(self.server.server_address[1])

        def _api(self, verb: str, path: str, query: dict[str, str]) -> None:
            try:
                status, answer = api.answer(verb, path, self._body(), query)
            except NotFound as exc:
                status, answer = 404, {"error": str(exc)}
            except BadBody as exc:
                status, answer = exc.status, {"error": str(exc)}
            except NoBranch as exc:
                status, answer = 409, {"error": str(exc), "missing": exc.branch}
                answer |= {"start": exc.start, "push": exc.push}
            except NotUsable as exc:
                status, answer = 409, {"error": str(exc), "repair": exc.repair}
            except (Refused, BridgeRefused, profiles.ProfileError) as exc:
                status, answer = 409, {"error": str(exc)}
            except KeyError as exc:
                status, answer = 400, {"error": f"{exc.args[0]} is missing"}
            except (ValueError, TypeError) as exc:
                status, answer = 400, {"error": str(exc)}
            except Exception as exc:  # an uncaught error would end the connection with no answer
                status, answer = 500, {"error": f"{type(exc).__name__}: {exc}"}
            self._json(status, answer if answer is not None else {"ok": True})

        def _body(self) -> dict[str, Any]:
            length = int(self.headers.get("Content-Length") or 0)
            if length <= 0:
                return {}
            if length > MAX_BODY:
                raise BadBody(413, "that is too long")
            # a form on another site can only send text or form bodies, never this type
            if self.headers.get_content_type() != "application/json":
                raise BadBody(415, "expected application/json")
            body = json.loads(self.rfile.read(length))
            if not isinstance(body, dict):
                raise BadBody(400, "expected an object")
            return body

        def _head(self, status: int, kind: str, length: int | None = None) -> None:
            self.send_response(status)
            self.send_header("Content-Type", kind)
            if length is not None:
                self.send_header("Content-Length", str(length))
            self.send_header("Cache-Control", "no-store")
            self.send_header("X-Content-Type-Options", "nosniff")
            self.send_header("Referrer-Policy", "no-referrer")
            self.send_header("Content-Security-Policy", CSP)
            self.end_headers()

        def _json(self, status: int, payload: object) -> None:
            data = json.dumps(payload).encode()
            self._head(status, "application/json", len(data))
            self.wfile.write(data)

        def _stream(self) -> None:
            self._head(200, "text/event-stream")
            self.close_connection = True
            try:
                for event in live.events():
                    self.wfile.write(event)
                    self.wfile.flush()
            except OSError:
                pass  # the page was closed

        def _redirect(self, cookie: str | None = None) -> None:
            self.send_response(303)
            if cookie:
                self.send_header("Set-Cookie", cookie)
            self.send_header("Location", _PAGE)
            self.send_header("Content-Length", "0")
            self.end_headers()

        def _asset(self, path: str, query: dict[str, str]) -> None:
            if path == _PAGE and access.key_ok(query.get(access.KEY_QUERY), api_key):
                # the key leaves the address bar and the history
                self._redirect(f"{self._cookie()}={api_key}; Path=/; HttpOnly; SameSite=Strict")
                return
            name = path.removeprefix("/ui/")
            try:
                data = resolve_asset(name) if path.startswith("/ui/") else None
            except AssetNotFound:
                data = None
            if data is None:
                self._json(404, {"error": "no such page"})
                return
            self._head(200, content_type_for(name), len(data))
            self.wfile.write(data)

    return BoardServer((host, port), Handler, live)
