"""
WHAT IS UNDER TEST
    The "runs with no connection to anything" requirement.

HOW IT WORKS
    1. Checks the socket guard from conftest.py is really active.
    2. Reads every scrubber source file and fails if it imports a networking
       module. The one exception is ui.py (the local page), which may import
       exactly the modules in UI_ALLOWED: a web server that listens on
       127.0.0.1 only, URL parsing, and opening the local browser. Its
       loopback-only behaviour is tested in test_ui.py. (The end-to-end
       tests in test_cli.py then run the whole tool with the guard active,
       so any runtime network attempt also fails.)
"""

from __future__ import annotations

import ast
import socket
from pathlib import Path

import pytest

from tests.conftest import NetworkBlocked

SOURCE = Path(__file__).resolve().parent.parent / "scrubber"
NETWORK_MODULES = {"socket", "ssl", "http", "urllib", "urllib3", "requests", "httpx",
                   "ftplib", "smtplib", "poplib", "imaplib", "telnetlib", "xmlrpc",
                   "asyncio", "aiohttp", "websocket", "websockets", "paramiko",
                   "socketserver", "webbrowser"}
# Exact module names ui.py may import (and no other file).
UI_ALLOWED = {"http.server", "urllib.parse", "webbrowser"}


# Scenario: any code tries to open a connection during the tests.
# Protects: the guard that makes every other test an offline test.
# A failure means tests could pass while the tool talks to the network.
def test_network_is_blocked():
    with pytest.raises(NetworkBlocked):
        socket.create_connection(("example.com", 80))
    with pytest.raises(NetworkBlocked):
        socket.getaddrinfo("example.com", 80)
    with pytest.raises(NetworkBlocked):
        socket.create_connection(("10.0.0.1", 80))
    with pytest.raises(NetworkBlocked):
        socket.socket().connect(("93.184.216.34", 80))


# Scenario: a connection to this computer's own loopback address.
# Protects: the guard allows exactly loopback (the local page's tests need
# it) and nothing more.
# A failure means the page can't be tested, or the guard lets more through.
def test_only_loopback_allowed():
    assert socket.getaddrinfo("127.0.0.1", 80)
    with pytest.raises(NetworkBlocked):
        socket.getaddrinfo("127.0.0.2.example", 80)


# Scenario: scan every source file's imports.
# Protects: no networking library is ever imported by the scrubber.
# A failure means someone added code that could send data off the machine.
@pytest.mark.parametrize("path", sorted(SOURCE.rglob("*.py")), ids=lambda p: p.name)
def test_no_network_imports(path):
    tree = ast.parse(path.read_text(encoding="utf-8"))
    for node in ast.walk(tree):
        names = []
        if isinstance(node, ast.Import):
            names = [alias.name for alias in node.names]
        elif isinstance(node, ast.ImportFrom) and node.module:
            names = [node.module]
        for name in names:
            if path.name == "ui.py" and name in UI_ALLOWED:
                continue
            assert name.split(".")[0] not in NETWORK_MODULES, f"{path.name} imports {name}"
