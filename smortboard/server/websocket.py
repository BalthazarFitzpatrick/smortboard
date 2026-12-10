"""a server-side websocket (rfc 6455) over a plain socket: the handshake answer and the frames

stdlib only, because the board's http server is http.server. one browser terminal is one socket;
the handler answers the upgrade, then hands the socket to a thread that owns it from there
"""

from __future__ import annotations

import base64
import binascii
import contextlib
import hashlib
import socket
import struct
import threading
from collections.abc import Mapping

GUID = "258EAFA5-E914-47DA-95CA-C5AB0DC85B11"
CONT, TEXT, BINARY, CLOSE, PING, PONG = 0x0, 0x1, 0x2, 0x8, 0x9, 0xA
# a terminal sends keystrokes and pastes; anything larger is not a terminal talking
MAX_MESSAGE = 1 << 20


class WebSocketError(Exception):
    """the peer broke the protocol; the socket is closed with the given code"""

    def __init__(self, code: int, reason: str) -> None:
        super().__init__(reason)
        self.code = code


def accept_key(key: str) -> str:
    return base64.b64encode(hashlib.sha1((key + GUID).encode()).digest()).decode()


def upgrade_answer(headers: Mapping[str, str]) -> str | None:
    """the Sec-WebSocket-Accept value for a valid upgrade request, None for anything else"""
    if (headers.get("Upgrade") or "").lower() != "websocket":
        return None
    connection = {part.strip().lower() for part in (headers.get("Connection") or "").split(",")}
    if "upgrade" not in connection or headers.get("Sec-WebSocket-Version") != "13":
        return None
    key = headers.get("Sec-WebSocket-Key") or ""
    try:
        if len(base64.b64decode(key, validate=True)) != 16:
            return None
    except (binascii.Error, ValueError):
        return None
    return accept_key(key)


class WebSocket:
    """one open connection; recv() from one thread, send() from any"""

    def __init__(self, sock: socket.socket) -> None:
        self.sock = sock
        self.sock.settimeout(None)
        self._send_lock = threading.Lock()
        self.closed = False

    def _read_exact(self, size: int) -> bytes:
        chunks, left = [], size
        while left:
            chunk = self.sock.recv(left)
            if not chunk:
                raise ConnectionError("peer closed the socket")
            chunks.append(chunk)
            left -= len(chunk)
        return b"".join(chunks)

    def _read_frame(self) -> tuple[bool, int, bytes]:
        first, second = self._read_exact(2)
        fin, opcode = bool(first & 0x80), first & 0x0F
        if first & 0x70:
            raise WebSocketError(1002, "reserved bits set")
        if not second & 0x80:
            raise WebSocketError(1002, "client frames must be masked")
        size = second & 0x7F
        if size == 126:
            (size,) = struct.unpack(">H", self._read_exact(2))
        elif size == 127:
            (size,) = struct.unpack(">Q", self._read_exact(8))
        if size > MAX_MESSAGE:
            raise WebSocketError(1009, "frame too large")
        mask = self._read_exact(4)
        data = self._read_exact(size)
        # unmask as one big integer xor, not byte by byte
        key = (mask * (size // 4 + 1))[:size]
        payload = (int.from_bytes(data, "big") ^ int.from_bytes(key, "big")).to_bytes(size, "big")
        return fin, opcode, payload

    def recv(self) -> tuple[int, bytes] | None:
        """the next whole TEXT or BINARY message; None once the connection is closed"""
        parts: list[bytes] = []
        kind = None
        while not self.closed:
            try:
                fin, opcode, payload = self._read_frame()
            except WebSocketError as exc:
                self.close(exc.code)
                return None
            except OSError:
                self.closed = True
                return None
            # control frames may sit between the fragments of a message; they never end it
            if opcode == PING:
                self.send(PONG, payload)
                continue
            if opcode == PONG:
                continue
            if opcode == CLOSE:
                code = struct.unpack(">H", payload[:2])[0] if len(payload) >= 2 else 1000
                self.close(code)
                return None
            if opcode in (TEXT, BINARY) and kind is None:
                kind, parts = opcode, [payload]
            elif opcode == CONT and kind is not None:
                parts.append(payload)
            else:
                self.close(1002)
                return None
            if fin:
                message = b"".join(parts)
                if len(message) > MAX_MESSAGE:
                    self.close(1009)
                    return None
                return kind, message
        return None

    def send(self, opcode: int, payload: bytes = b"") -> bool:
        """False when the connection is already gone; server frames are never masked"""
        size = len(payload)
        if size < 126:
            header = struct.pack(">BB", 0x80 | opcode, size)
        elif size < 1 << 16:
            header = struct.pack(">BBH", 0x80 | opcode, 126, size)
        else:
            header = struct.pack(">BBQ", 0x80 | opcode, 127, size)
        with self._send_lock:
            if self.closed and opcode != CLOSE:
                return False
            try:
                self.sock.sendall(header + payload)
            except OSError:
                self.closed = True
                return False
        return True

    def send_text(self, text: str) -> bool:
        return self.send(TEXT, text.encode())

    def send_binary(self, data: bytes) -> bool:
        return self.send(BINARY, data)

    def close(self, code: int = 1000) -> None:
        if self.closed:
            return
        self.send(CLOSE, struct.pack(">H", code))
        self.closed = True
        # the peer may have gone first
        with contextlib.suppress(OSError):
            self.sock.shutdown(socket.SHUT_RDWR)
        self.sock.close()
