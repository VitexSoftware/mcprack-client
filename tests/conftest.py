import json
import threading
from http.server import BaseHTTPRequestHandler, HTTPServer

import pytest

from mcprack_client import config as client_config


@pytest.fixture(autouse=True)
def isolated_settings(tmp_path, monkeypatch):
    """Never read or write the developer's real settings, state or config."""
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "xdg-config"))
    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path / "xdg-state"))
    monkeypatch.setattr(client_config, "system_config_path", lambda: tmp_path / "no-system-client.env")
    for name in ("MCPRACK_URL", "MCPRACK_TOKEN", "MCPRACK_TRUSTED_ORIGINS", "MCPRACK_ALLOW_INSECURE",
                 "MCPRACK_ALLOW_SKILL_SCRIPTS"):
        monkeypatch.delenv(name, raising=False)
    # The package build environment sets http_proxy (apt cache): urllib would
    # send the requests for the loopback fake mcprack to that proxy, and every
    # test using it failed with "Connection refused" (Jenkins builds 8-10).
    for name in ("http_proxy", "HTTP_PROXY", "https_proxy", "HTTPS_PROXY", "all_proxy", "ALL_PROXY"):
        monkeypatch.delenv(name, raising=False)


@pytest.fixture(autouse=True)
def one_group(monkeypatch):
    """The user has one server group and has chosen it (group selection itself
    is covered by test_groups.py)."""
    from mcprack_client import cli

    group = {"id": 1, "name": "g", "server_names": []}
    monkeypatch.setattr(cli, "fetch_groups", lambda *a, **kw: [group])
    monkeypatch.setattr(cli, "choose_groups", lambda *a, **kw: [group])


class FakeMcprack:
    """A loopback HTTP server standing in for mcprack. `answer` is what
    /api/v1/me/config/<client> returns; `hits` records what it was asked."""

    def __init__(self):
        self.answer = {"mcpServers": {}}
        self.status = 200
        self.raw = None
        self.location = None
        self.hits = []
        outer = self

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *args):
                pass

            def do_GET(self):
                outer.hits.append({"path": self.path, "authorization": self.headers.get("Authorization")})
                if outer.location:
                    self.send_response(outer.status if 300 <= outer.status < 400 else 302)
                    self.send_header("Location", outer.location)
                    self.end_headers()
                    return
                body = outer.raw if outer.raw is not None else json.dumps({"ok": True, "data": {"config": outer.answer, "group": 1}}).encode()
                self.send_response(outer.status)
                self.send_header("Content-Type", "application/json")
                self.end_headers()
                self.wfile.write(body)

            def do_POST(self):
                length = int(self.headers.get("Content-Length") or 0)
                outer.hits.append({"path": self.path, "authorization": self.headers.get("Authorization"),
                                   "method": "POST", "body": json.loads(self.rfile.read(length) or b"null")})
                body = outer.raw if outer.raw is not None else b"{}"
                self.send_response(outer.status)
                self.send_header("Content-Type", "application/json")
                self.end_headers()
                self.wfile.write(body)

        self.server = HTTPServer(("127.0.0.1", 0), Handler)
        self.url = f"http://127.0.0.1:{self.server.server_port}"
        threading.Thread(target=self.server.serve_forever, daemon=True).start()

    def close(self):
        self.server.shutdown()


@pytest.fixture
def mcprack():
    server = FakeMcprack()
    yield server
    server.close()
