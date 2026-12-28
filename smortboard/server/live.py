"""tells every open page what changed, so nobody polls"""

import json
import queue
import threading
from collections.abc import Iterator

PING_SECONDS = 15
# a burst of tool lines becomes one event
SETTLE_SECONDS = 0.08


class Live:
    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._listeners: set[queue.SimpleQueue] = set()

    def changed(self, session_id: str | None) -> None:
        with self._lock:
            for listener in self._listeners:
                listener.put(session_id)

    def close(self) -> None:
        with self._lock:
            for listener in self._listeners:
                listener.put(StopIteration)

    def events(self) -> Iterator[bytes]:
        """server-sent events: which sessions changed since the last one"""
        heard: queue.SimpleQueue = queue.SimpleQueue()
        with self._lock:
            self._listeners.add(heard)
        try:
            yield b": hello\n\n"
            while True:
                try:
                    found = {heard.get(timeout=PING_SECONDS)}
                except queue.Empty:
                    yield b": still here\n\n"
                    continue
                while True:
                    try:
                        found.add(heard.get(timeout=SETTLE_SECONDS))
                    except queue.Empty:
                        break
                    if len(found) > 50:
                        break
                if StopIteration in found:
                    return
                sessions = sorted(item for item in found if item)
                yield f"data: {json.dumps({'sessions': sessions})}\n\n".encode()
        finally:
            with self._lock:
                self._listeners.discard(heard)
