"""stands in for engine/relay.py attached to tmux: names its session, echoes keys, reports sizes"""

import json
import os
import sys

from smortboard.engine.relay import DATA, EXIT, RESIZE, FrameReader, encode


def main(name: str) -> int:
    out = sys.stdout.fileno()
    os.write(out, encode(DATA, f"session {name}\r\n".encode()))
    reader = FrameReader()
    while True:
        chunk = os.read(sys.stdin.fileno(), 65536)
        if not chunk:
            break
        for kind, payload in reader.feed(chunk):
            if kind == DATA:
                if payload == b"exit\r":
                    os.write(out, encode(EXIT, b"7"))
                    return 7
                os.write(out, encode(DATA, payload.replace(b"\r", b"\r\n")))
            elif kind == RESIZE:
                size = json.loads(payload)
                os.write(out, encode(DATA, f"[{size['cols']}x{size['rows']}]\r\n".encode()))
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1]))
