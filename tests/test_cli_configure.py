from mcprack_client import cli


def test_configure_without_url_uses_configured_address(monkeypatch, tmp_path):
    monkeypatch.setenv("MCPRACK_URL", "https://preset.example")
    saved = {}
    monkeypatch.setattr(cli, "save_settings", lambda url, token, **kw: saved.update(url=url) or tmp_path)
    monkeypatch.setenv("MCPRACK_TOKEN", "t")
    assert cli.run_cli(
        prog="x", description="x", tool="x", api_client="x", servers_key="x",
        resolve_config_path=lambda: tmp_path, argv=["configure"],
    ) == 0
    assert saved["url"] == "https://preset.example"
