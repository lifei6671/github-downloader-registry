"""Bounded anonymous verification of the public catalog on GitHub Raw."""
from contextlib import contextmanager
import signal
import threading
import time
import urllib.request

from registry import require

TIMEOUT = 15
RAW = "https://raw.githubusercontent.com"


class NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *args):
        return None


def remaining(expires):
    seconds = expires - time.monotonic()
    if seconds <= 0:
        raise TimeoutError("source deadline exceeded")
    return seconds


class _ReadExpired(Exception):
    """Escape socket.create_connection's per-address OSError retry loop."""


def interrupt_read(signum, frame):
    raise _ReadExpired


@contextmanager
def read_budget(expires):
    # Registry workflows run serially on Linux. The timer also interrupts a
    # blocked resolver, slow headers or a chunk whose framing never completes.
    if hasattr(signal, "setitimer") and threading.current_thread() is threading.main_thread():
        previous = signal.signal(signal.SIGALRM, interrupt_read)
        try:
            signal.setitimer(signal.ITIMER_REAL, remaining(expires))
            yield
        except _ReadExpired as exc:
            raise TimeoutError("source deadline exceeded") from exc
        finally:
            signal.setitimer(signal.ITIMER_REAL, 0)
            signal.signal(signal.SIGALRM, previous)
    else:
        yield


def read(url, size):
    require(url.startswith("https://"), "https required")
    expires = time.monotonic() + TIMEOUT
    request = urllib.request.Request(url, headers={"User-Agent": "GitTrove-Registry"})
    with read_budget(expires), urllib.request.build_opener(NoRedirect).open(
            request, timeout=remaining(expires)) as response:
        require(response.status == 200, "incomplete response")
        body = bytearray()
        while len(body) <= size:
            remaining(expires)
            chunk = response.read1(size + 1 - len(body))
            remaining(expires)
            if not chunk:
                break
            body.extend(chunk)
        require(0 < len(body) <= size and len(body) == int(response.headers.get("Content-Length", len(body))),
                "invalid body size")
        return bytes(body)
