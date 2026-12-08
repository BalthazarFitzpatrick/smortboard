"""terminal relay: runs inside the vm, owns the pty, and speaks framed bytes over stdin/stdout

stdlib only and self-contained, so it can be copied into a vm as one file. the host side uses
encode/FrameReader from here too, so both ends share one definition of a frame
"""

import json
import os
import select
import signal
import struct
import sys

# a frame is one kind byte, a 4-byte big-endian length, then the payload
DATA, RESIZE, EXIT = b"d", b"r", b"x"
HEADER = struct.Struct(">cI")


def encode(kind: bytes, payload: bytes = b"") -> bytes:
    return HEADER.pack(kind, len(payload)) + payload


def encode_resize(cols: int, rows: int) -> bytes:
    return encode(RESIZE, json.dumps({"cols": cols, "rows": rows}).encode())


class FrameReader:
    """turns an arbitrary byte stream back into (kind, payload) frames"""

    def __init__(self) -> None:
        self._buf = b""

    def feed(self, chunk: bytes) -> list[tuple[bytes, bytes]]:
        self._buf += chunk
        frames = []
        while len(self._buf) >= HEADER.size:
            kind, size = HEADER.unpack_from(self._buf)
            end = HEADER.size + size
            if len(self._buf) < end:
                break
            frames.append((kind, self._buf[HEADER.size : end]))
            self._buf = self._buf[end:]
        return frames


def _set_size(fd: int, cols: int, rows: int) -> None:
    import fcntl
    import termios

    # the kernel sends sigwinch to the pty's foreground group, which is what tmux listens for
    fcntl.ioctl(fd, termios.TIOCSWINSZ, struct.pack("HHHH", rows, cols, 0, 0))


def run(argv: list[str], stdin: int = 0, stdout: int = 1) -> int:
    import pty

    pid, master = pty.fork()
    if pid == 0:
        # sbx exec without a tty sets no TERM; tmux and the tuis need one to draw
        os.environ.setdefault("TERM", "xterm-256color")
        os.execvp(argv[0], argv)
    reader = FrameReader()
    code = 0
    open_fds = [stdin, master]
    while master in open_fds:
        ready, _, _ = select.select(open_fds, [], [])
        if master in ready:
            try:
                chunk = os.read(master, 65536)
            except OSError:
                chunk = b""
            if chunk:
                os.write(stdout, encode(DATA, chunk))
            else:
                open_fds.remove(master)
        if stdin in ready:
            chunk = os.read(stdin, 65536)
            if not chunk:
                # host went away: hang up the client below; the tmux server keeps the session
                open_fds.remove(stdin)
                break
            for kind, payload in reader.feed(chunk):
                if kind == DATA:
                    os.write(master, payload)
                elif kind == RESIZE:
                    size = json.loads(payload)
                    _set_size(master, int(size["cols"]), int(size["rows"]))
    if master not in open_fds:
        _, status = os.waitpid(pid, 0)
        code = os.waitstatus_to_exitcode(status)
        os.write(stdout, encode(EXIT, str(code).encode()))
    else:
        os.kill(pid, signal.SIGHUP)
    os.close(master)
    return code


if __name__ == "__main__":
    args = sys.argv[1:]
    if args[:1] == ["--"]:
        args = args[1:]
    sys.exit(run(args or ["tmux", "new-session", "-A", "-s", "main"]))
