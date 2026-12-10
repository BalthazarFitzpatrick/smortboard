"""one browser terminal joined to one relay process: websocket messages in, relay frames out

the wire to the page is term.js's: binary messages are terminal bytes, text messages are json
(resize from the page, exit to it). the wire to the vm is the relay's framing (engine/relay.py)
"""

from __future__ import annotations

import contextlib
import json
import subprocess
import threading
from typing import Any

from smortboard.engine.relay import DATA, EXIT, FrameReader, encode, encode_resize
from smortboard.server.websocket import BINARY, TEXT, WebSocket


def _pump_out(ws: WebSocket, proc: Any) -> None:
    """relay -> page, until the relay ends; then the page hears how it ended"""
    reader = FrameReader()
    code: int | None = None
    while True:
        chunk = proc.stdout.read1(65536)
        if not chunk:
            break
        for kind, payload in reader.feed(chunk):
            if kind == DATA:
                ws.send_binary(payload)
            elif kind == EXIT:
                with contextlib.suppress(ValueError):
                    code = int(payload.decode() or 0)
    if code is None:
        code = proc.wait()
    ws.send_text(json.dumps({"type": "exit", "code": code}))
    ws.close()


def _write(proc: Any, frame: bytes) -> bool:
    try:
        proc.stdin.write(frame)
        proc.stdin.flush()
    except (BrokenPipeError, ValueError, OSError):
        return False
    return True


def bridge(ws: WebSocket, proc: Any) -> None:
    """page -> relay on this thread, relay -> page on another; closing the page only detaches"""
    out = threading.Thread(target=_pump_out, args=(ws, proc), daemon=True)
    out.start()
    while True:
        message = ws.recv()
        if message is None:
            break
        kind, payload = message
        if kind == BINARY:
            ok = _write(proc, encode(DATA, payload))
        elif kind == TEXT:
            try:
                msg = json.loads(payload)
                ok = msg.get("type") != "resize" or _write(
                    proc, encode_resize(int(msg["cols"]), int(msg["rows"]))
                )
            except (ValueError, KeyError, TypeError, AttributeError):
                ok = True  # a malformed control message is dropped, not fatal
        if not ok:
            break
    # the relay detaches tmux when its stdin ends; the agent keeps running in the vm
    with contextlib.suppress(OSError, ValueError):
        proc.stdin.close()
    try:
        proc.wait(timeout=10)
    except subprocess.TimeoutExpired:
        proc.kill()
    out.join(timeout=5)
    ws.close()
