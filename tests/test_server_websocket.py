"""the stdlib websocket and the terminal bridge, over a socket pair and a local echo relay"""

import json
import os
import socket
import struct
import subprocess
import sys
import threading

import pytest

from smortboard.server import terminal
from smortboard.server.websocket import (
    BINARY,
    CLOSE,
    PING,
    PONG,
    TEXT,
    WebSocket,
    upgrade_answer,
)

from .fixtures.engine.fake_vm import ECHO


def frame(opcode, payload=b"", fin=True, masked=True):
    """a client frame, masked as a browser sends it"""
    head = bytes([(0x80 if fin else 0) | opcode])
    size = len(payload)
    bit = 0x80 if masked else 0
    if size < 126:
        head += bytes([bit | size])
    elif size < 1 << 16:
        head += bytes([bit | 126]) + struct.pack(">H", size)
    else:
        head += bytes([bit | 127]) + struct.pack(">Q", size)
    if not masked:
        return head + payload
    mask = os.urandom(4)
    return head + mask + bytes(b ^ mask[i % 4] for i, b in enumerate(payload))


def read_frame(sock):
    """a server frame: (opcode, payload); server frames are never masked"""
    first, second = recv_exact(sock, 2)
    assert not second & 0x80
    size = second & 0x7F
    if size == 126:
        (size,) = struct.unpack(">H", recv_exact(sock, 2))
    elif size == 127:
        (size,) = struct.unpack(">Q", recv_exact(sock, 8))
    return first & 0x0F, recv_exact(sock, size)


def recv_exact(sock, size):
    data = b""
    while len(data) < size:
        chunk = sock.recv(size - len(data))
        assert chunk, "socket closed early"
        data += chunk
    return data


@pytest.fixture
def pair():
    server, client = socket.socketpair()
    client.settimeout(10)
    yield WebSocket(server), client
    client.close()
    server.close()


def test_the_handshake_answer_matches_the_rfc_example():
    headers = {
        "Upgrade": "websocket",
        "Connection": "keep-alive, Upgrade",
        "Sec-WebSocket-Version": "13",
        "Sec-WebSocket-Key": "dGhlIHNhbXBsZSBub25jZQ==",
    }
    assert upgrade_answer(headers) == "s3pPLMBiTxaQ9kYGzzhZRbK+xOo="
    assert upgrade_answer({**headers, "Sec-WebSocket-Version": "8"}) is None
    assert upgrade_answer({**headers, "Sec-WebSocket-Key": "c2hvcnQ="}) is None
    assert upgrade_answer({**headers, "Upgrade": "h2c"}) is None


def test_messages_arrive_whole_across_fragments_and_pings_are_answered(pair):
    ws, client = pair
    client.sendall(frame(TEXT, b'{"type":', fin=False) + frame(PING, b"hb") + frame(0, b'"x"}'))
    assert ws.recv() == (TEXT, b'{"type":"x"}')
    assert read_frame(client) == (PONG, b"hb")
    # a socket pair buffers only a few kb, so the big frame is sent while recv runs
    big = os.urandom(70_000)
    sender = threading.Thread(target=client.sendall, args=(frame(BINARY, big),))
    sender.start()
    assert ws.recv() == (BINARY, big)
    sender.join(10)


@pytest.mark.parametrize("size", [5, 126, 70_000])
def test_server_frames_carry_every_length_form(pair, size):
    ws, client = pair
    sender = threading.Thread(target=ws.send_binary, args=(b"x" * size,))
    sender.start()
    assert read_frame(client) == (BINARY, b"x" * size)
    sender.join(10)


def test_an_unmasked_frame_closes_with_a_protocol_error(pair):
    ws, client = pair
    client.sendall(frame(BINARY, b"hi", masked=False))
    assert ws.recv() is None
    assert read_frame(client) == (CLOSE, struct.pack(">H", 1002))


def test_a_close_from_the_page_is_answered_and_ends_recv(pair):
    ws, client = pair
    client.sendall(frame(CLOSE, struct.pack(">H", 1001)))
    assert ws.recv() is None
    assert read_frame(client) == (CLOSE, struct.pack(">H", 1001))
    assert ws.send_text("late") is False


def bridged():
    server, client = socket.socketpair()
    client.settimeout(10)
    proc = subprocess.Popen(
        [sys.executable, str(ECHO), "s1"], stdin=subprocess.PIPE, stdout=subprocess.PIPE
    )
    thread = threading.Thread(target=terminal.bridge, args=(WebSocket(server), proc))
    thread.start()
    return client, proc, thread


def read_until(client, needle):
    seen = b""
    while needle not in seen:
        opcode, payload = read_frame(client)
        if opcode == TEXT:
            return seen, json.loads(payload)
        seen += payload
    return seen, None


def test_keys_and_sizes_reach_the_relay_and_its_bytes_reach_the_page():
    client, proc, thread = bridged()
    assert b"session s1" in read_until(client, b"session s1")[0]
    client.sendall(frame(TEXT, json.dumps({"type": "resize", "cols": 120, "rows": 40}).encode()))
    assert b"[120x40]" in read_until(client, b"[120x40]")[0]
    client.sendall(frame(BINARY, b"ls\r"))
    assert b"ls\r\n" in read_until(client, b"ls\r\n")[0]
    client.sendall(frame(TEXT, b"not json"))  # dropped, the bridge stays up
    client.sendall(frame(CLOSE, struct.pack(">H", 1000)))
    thread.join(10)
    assert not thread.is_alive() and proc.wait(5) == 0, "closing the page only detached"
    client.close()


def test_a_relay_that_ends_tells_the_page_its_exit_code():
    client, proc, thread = bridged()
    client.sendall(frame(BINARY, b"exit\r"))
    _, message = read_until(client, b"never")
    assert message == {"type": "exit", "code": 7}
    assert read_frame(client)[0] == CLOSE
    thread.join(10)
    assert not thread.is_alive()
    client.close()
