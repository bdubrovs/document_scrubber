"""
Offline guard for child processes started by tests/test_end_to_end.py.

WHAT IT DOES
    Python imports a module named sitecustomize at startup if it is on the
    path. The end-to-end tests put this folder on PYTHONPATH for the real
    `python -m scrubber` and `python -m scrubber.ui` processes, so this
    file blocks every network connection and host-name lookup in them,
    except to this computer's own loopback address (which the page server
    needs). It mirrors the guard in tests/conftest.py, which only covers
    the test process itself.

    It is never imported by the scrubber itself and is not installed with it.
"""

import socket

LOOPBACK = {"127.0.0.1", "::1", "localhost"}


def _host_of(address):
    """The host part of a socket address ("127.0.0.1" from ("127.0.0.1", 80))."""
    return address[0] if isinstance(address, tuple) and address else str(address)


def _guard(real, address_of):
    """Wrap a socket function so it only works for loopback addresses."""

    def guarded(*args, **kwargs):
        if _host_of(address_of(args)) not in LOOPBACK:
            raise RuntimeError("network access attempted by the scrubber (blocked by test guard)")
        return real(*args, **kwargs)

    return guarded


socket.socket.connect = _guard(socket.socket.connect, lambda a: a[1])
socket.socket.connect_ex = _guard(socket.socket.connect_ex, lambda a: a[1])
socket.create_connection = _guard(socket.create_connection, lambda a: a[0])
socket.getaddrinfo = _guard(socket.getaddrinfo, lambda a: (a[0],))
