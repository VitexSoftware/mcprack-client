"""A server that stalls or hangs up must end in McprackApiError, not a traceback."""

import socket
import threading

import pytest

from mcprack_client import api
from mcprack_client.cli import run_cli


@pytest.fixture
def raw_server():
    """A listener that runs `behave(connection)` for each request."""
    listeners, held = [], []

    def start(behave):
        listener = socket.create_server(("127.0.0.1", 0))
        listeners.append(listener)

        def serve():
            while True:
                try:
                    connection, _ = listener.accept()
                except OSError:
                    return
                held.append(connection)
                connection.recv(65536)
                behave(connection)

        threading.Thread(target=serve, daemon=True).start()
        return f"http://127.0.0.1:{listener.getsockname()[1]}"

    yield start
    for sock in listeners + held:
        sock.close()


@pytest.mark.parametrize("behave,message", [
    (lambda c: None, "did not answer within 0.2 s for skills"),
    (lambda c: c.sendall(b"HTTP/1.1 200 OK\r\nContent-Length: 50\r\n\r\n{"), "did not answer within 0.2 s"),
    (lambda c: c.close(), "connection failed for skills"),
])
def test_stalled_or_dropped_answer_is_an_api_error(raw_server, behave, message):
    with pytest.raises(api.McprackApiError, match=message):
        api.fetch_skills(raw_server(behave), "tok", timeout=0.2)


def test_sync_reports_a_skills_timeout_and_keeps_the_servers(tmp_path, monkeypatch, capsys):
    monkeypatch.setenv("MCPRACK_URL", "http://127.0.0.1:1")
    monkeypatch.setenv("MCPRACK_TOKEN", "tok")
    monkeypatch.setattr("mcprack_client.cli.fetch_client_config", lambda *a, **k: {"mcpServers": {}})

    def stalled(*args, **kwargs):
        raise api.McprackApiError("mcprack API did not answer within 30 s for skills")

    monkeypatch.setattr("mcprack_client.cli.fetch_skills", stalled)
    status = run_cli(
        prog="t", description="t", tool="t", api_client="claude", servers_key="mcpServers",
        resolve_config_path=lambda: tmp_path / "config.json",
        resolve_skills_dir=lambda: tmp_path / "skills", argv=["sync"],
    )
    assert status == 1
    assert (tmp_path / "config.json").is_file()
    assert "skills:    not synced" in capsys.readouterr().err
