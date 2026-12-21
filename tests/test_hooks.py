"""run_cli's hooks for clients whose configuration is not JSON."""

from pathlib import Path

from mcprack_client import cli


def test_format_hooks_replace_json(tmp_path, monkeypatch):
    target = tmp_path / "client.conf"
    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path / "state"))
    monkeypatch.setenv("MCPRACK_URL", "https://rack.example.com")
    monkeypatch.setenv("MCPRACK_TOKEN", "secret")
    monkeypatch.setattr(
        cli, "fetch_client_config",
        lambda *a, **kw: {"servers": {"one": {"url": "https://rack.example.com/proxy/mcp/1"}}},
    )
    written = {}

    def write(path: Path, data, signature):
        written.update(data)
        path.write_text("own format")

    def prepare(remote, settings):
        return {"servers": {n: {**e, "type": "http"} for n, e in remote["servers"].items()}}

    code = cli.run_cli(
        prog="t", description="t", tool="hooks-test", api_client="test", servers_key="servers",
        resolve_config_path=lambda: target, argv=["sync"],
        load_config=lambda path: {"keep": True}, write_config=write, prepare_remote=prepare,
    )

    assert code == 0
    assert target.read_text() == "own format"
    assert written["keep"] is True
    assert written["servers"]["one"]["type"] == "http"
