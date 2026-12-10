"""session routes and the terminal websocket, end to end through the board server"""

import base64
import json
import os
import socket
import struct
import threading
import time
import urllib.error
import urllib.request

import pytest

import smortboard.exec  # noqa: F401  # labs<->exec import cycle, see test_engine_session
from smortboard.engine.manager import SessionManager
from smortboard.server.access import KEY_HEADER, cookie_name
from smortboard.server.app import build_server
from smortboard.store.api import Store

from .fixtures.engine.fake_vm import FakeVmDriver, fake_deliver
from .test_server_websocket import frame, read_frame

KEY = "test-key"


@pytest.fixture
def board(tmp_path):
    ready, holder = threading.Event(), {}
    driver = FakeVmDriver()

    def run():
        store = Store(tmp_path / "board.db")
        manager = SessionManager(store.path, driver=lambda: driver, deliver=fake_deliver)
        server = build_server(store, port=0, host="127.0.0.1", api_key=KEY, sessions=manager)
        holder.update(server=server, manager=manager)
        ready.set()
        server.serve_forever()
        store.close()

    thread = threading.Thread(target=run, daemon=True)
    thread.start()
    ready.wait()
    server = holder["server"]
    yield server.server_address[1], holder["manager"], tmp_path
    server.shutdown()
    thread.join()
    server.server_close()
    driver.stop_all()


def call(port, path, method="GET", body=None):
    data = json.dumps(body).encode() if body is not None else None
    headers = {KEY_HEADER: KEY, "Content-Type": "application/json"}
    req = urllib.request.Request(
        f"http://127.0.0.1:{port}{path}", data=data, method=method, headers=headers
    )
    try:
        with urllib.request.urlopen(req) as resp:
            return resp.status, json.loads(resp.read() or b"null")
    except urllib.error.HTTPError as exc:
        return exc.code, json.loads(exc.read() or b"null")


def live_session(port, repo):
    status, row = call(port, "/api/sessions", "POST", {
        "repo": str(repo), "lab": "anthropic", "model": "claude-haiku-5-5", "profile": "me",
    })  # fmt: skip
    assert status == 202 and row["state"] == "starting"
    end = time.monotonic() + 10
    while time.monotonic() < end:
        _, rows = call(port, "/api/sessions")
        if rows and rows[0]["state"] == "idle":
            return rows[0]
        time.sleep(0.05)
    raise AssertionError(rows)


def upgrade(port, session_id, origin=None, cookie=True):
    sock = socket.create_connection(("127.0.0.1", port), timeout=10)
    key = base64.b64encode(os.urandom(16)).decode()
    lines = [
        f"GET /api/sessions/{session_id}/term HTTP/1.1",
        f"Host: 127.0.0.1:{port}",
        "Upgrade: websocket",
        "Connection: Upgrade",
        "Sec-WebSocket-Version: 13",
        f"Sec-WebSocket-Key: {key}",
        f"Origin: {origin or f'http://127.0.0.1:{port}'}",
    ]
    if cookie:
        lines.append(f"Cookie: {cookie_name(port)}={KEY}")
    sock.sendall(("\r\n".join(lines) + "\r\n\r\n").encode())
    head = b""
    while b"\r\n\r\n" not in head:
        head += sock.recv(1)
    return sock, int(head.split(b" ")[1])


def test_a_session_starts_lists_and_closes_over_the_api(board):
    port, manager, repo = board
    row = live_session(port, repo)
    assert row["lab"] == "anthropic" and row["repo"] == str(repo.resolve())
    status, closing = call(port, f"/api/sessions/{row['id']}", "DELETE")
    assert status == 202 and closing["state"] == "closing"
    manager.join()
    assert call(port, "/api/sessions") == (200, [])


def test_a_bad_start_and_an_unknown_session_are_refused(board):
    port, _, repo = board
    status, body = call(port, "/api/sessions", "POST", {"repo": str(repo), "lab": "zai"})
    assert status == 409 and "unknown lab" in body["error"]
    assert call(port, "/api/sessions/nope/resume", "POST")[0] == 409


def test_the_terminal_websocket_carries_keys_and_the_board_keeps_serving(board):
    port, _, repo = board
    row = live_session(port, repo)
    sock, status = upgrade(port, row["id"])
    assert status == 101
    seen = b""
    while b"session " + row["id"].encode() not in seen:
        seen += read_frame(sock)[1]
    sock.sendall(frame(0x2, b"hello\r"))
    while b"hello\r\n" not in seen:
        seen += read_frame(sock)[1]
    # the socket is the bridge's now: the single-threaded server still answers
    assert call(port, "/api/sessions")[0] == 200
    sock.sendall(frame(0x8, struct.pack(">H", 1000)))
    sock.close()


@pytest.mark.parametrize(
    "origin, cookie, expected",
    [("http://evil.example", True, 403), (None, False, 401)],
)
def test_a_terminal_from_another_site_or_without_the_key_is_refused(
    board, origin, cookie, expected
):
    port, _, repo = board
    row = live_session(port, repo)
    sock, status = upgrade(port, row["id"], origin=origin, cookie=cookie)
    sock.close()
    assert status == expected


def test_a_terminal_for_a_session_that_is_not_live_is_refused(board):
    port, _, _ = board
    sock, status = upgrade(port, "nope")
    sock.close()
    assert status == 409


def test_only_the_terminal_page_allows_inline_styles_and_scripts_stay_self(board):
    port, _, _ = board

    def csp(name):
        req = urllib.request.Request(f"http://127.0.0.1:{port}/ui/{name}")
        with urllib.request.urlopen(req) as resp:
            return resp.headers["Content-Security-Policy"]

    assert "style-src 'self' 'unsafe-inline'" in csp("sessions.html")
    assert "script-src 'self';" in csp("sessions.html")
    assert "style-src 'self';" in csp("index.html")
