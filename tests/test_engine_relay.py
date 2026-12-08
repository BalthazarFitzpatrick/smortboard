"""terminal relay: framing round trips and a real pty behind a fake host pipe"""

import os
import select
import subprocess
import sys
import time
from pathlib import Path

import pytest

from smortboard.engine import relay
from smortboard.engine.relay import DATA, EXIT, FrameReader, encode, encode_resize

RELAY = Path(relay.__file__)


def test_frames_survive_arbitrary_chunking():
    stream = encode(DATA, b"hello") + encode_resize(120, 40) + encode(DATA, b"")
    reader = FrameReader()
    frames = []
    for i in range(len(stream)):
        frames += reader.feed(stream[i : i + 1])
    assert frames[0] == (DATA, b"hello")
    assert frames[1][0] == relay.RESIZE
    assert frames[2] == (DATA, b"")


def read_until(proc, reader, needle: bytes, timeout: float = 5.0) -> tuple[bytes, bool]:
    out, exited = b"", False
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline and needle not in out and not exited:
        ready, _, _ = select.select([proc.stdout], [], [], 0.1)
        if not ready:
            continue
        chunk = os.read(proc.stdout.fileno(), 65536)
        if not chunk:
            break
        for kind, payload in reader.feed(chunk):
            if kind == DATA:
                out += payload
            elif kind == EXIT:
                exited = True
    return out, exited


@pytest.mark.skipif(sys.platform == "win32", reason="the relay runs inside a linux vm")
def test_relay_echoes_resizes_and_reports_exit():
    proc = subprocess.Popen(
        [sys.executable, str(RELAY), "--", "sh"],
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        env={**os.environ, "PS1": "$ "},
    )
    reader = FrameReader()
    try:
        proc.stdin.write(encode(DATA, b"echo h''i\r"))
        proc.stdin.flush()
        out, _ = read_until(proc, reader, b"hi\r\n")
        assert b"hi\r\n" in out
        proc.stdin.write(encode_resize(120, 40) + encode(DATA, b"stty size\r"))
        proc.stdin.flush()
        out, _ = read_until(proc, reader, b"40 120")
        assert b"40 120" in out
        proc.stdin.write(encode(DATA, b"exit 3\r"))
        proc.stdin.flush()
        _, exited = read_until(proc, reader, b"\x00never")
        assert exited
        assert proc.wait(timeout=5) == 3
    finally:
        proc.kill()


@pytest.mark.skipif(sys.platform == "win32", reason="the relay runs inside a linux vm")
def test_relay_hangs_up_child_when_host_goes_away():
    proc = subprocess.Popen(
        [sys.executable, str(RELAY), "--", "sleep", "30"],
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
    )
    try:
        proc.stdin.close()
        assert proc.wait(timeout=5) == 0
    finally:
        proc.kill()
