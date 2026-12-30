"""Local servers that never finish an answer, for the clients that must not wait for them."""

from __future__ import annotations

import contextlib
import socket
import threading
from collections.abc import Callable, Iterator
from contextlib import AbstractContextManager


@contextlib.contextmanager
def local_server(answer: Callable[[socket.socket, threading.Event], object]) -> Iterator[str]:
    """Each connection goes to ``answer(conn, stop)`` in a thread of its own and is closed after
    it. ``stop`` is set when the server goes down."""
    srv = socket.socket()
    srv.bind(("127.0.0.1", 0))
    srv.listen(64)
    srv.settimeout(0.05)
    stop = threading.Event()

    def serve(conn: socket.socket) -> None:
        with conn, contextlib.suppress(OSError):
            answer(conn, stop)

    def accept() -> None:
        while not stop.is_set():
            try:
                conn = srv.accept()[0]
            except TimeoutError:
                continue
            except OSError:
                return
            threading.Thread(target=serve, args=(conn,), daemon=True).start()

    t = threading.Thread(target=accept, daemon=True)
    t.start()
    try:
        yield f"http://127.0.0.1:{srv.getsockname()[1]}"
    finally:
        stop.set()
        t.join(2)
        srv.close()


def hung_server() -> AbstractContextManager[str]:
    """Accepts connections and never answers (an upload or listing that hangs)."""
    return local_server(lambda _, stop: stop.wait())


def refused_url() -> str:
    s = socket.socket()
    s.bind(("127.0.0.1", 0))
    port = s.getsockname()[1]
    s.close()
    return f"http://127.0.0.1:{port}"
