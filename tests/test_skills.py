import os
import hashlib
import json

import pytest

from mcprack_client.cli import run_cli
from mcprack_client.skills import MARKER, sync_skills
from mcprack_client.validate import UnsafeConfigError, validate_skill_bundle

SKILL_MD = "---\nname: demo\ndescription: A demo\n---\n\nBody\n"


def _file(path, content, kind="text", executable=False):
    return {"path": path, "content": content, "kind": kind, "executable": executable,
            "sha256": hashlib.sha256(content.encode()).hexdigest()}


def _bundle(*files, skill_id="demo"):
    files = list(files) or [_file("SKILL.md", SKILL_MD)]
    lines = sorted(f"{f['path']}\0{f['sha256']}\0{f['kind']}\n" for f in files)
    return {"id": skill_id, "digest": hashlib.sha256("".join(lines).encode()).hexdigest(), "files": files}


def _check(bundle, allow_scripts=False):
    validate_skill_bundle(bundle, skill_id="demo", allow_scripts=allow_scripts)


def test_valid_bundles_pass():
    _check(_bundle(_file("SKILL.md", SKILL_MD), _file("references/a.md", "x")))
    _check(_bundle(_file("SKILL.md", SKILL_MD), _file("scripts/a.sh", "x", "script", True)), allow_scripts=True)


@pytest.mark.parametrize("extra", [
    _file("../evil.md", "x"), _file("/etc/passwd", "x"), _file(".env", "x"), _file("a/.git/config", "x"),
    _file("a\\b.md", "x"), _file("a.md\n", "x"), _file("skill.md", "x"), _file(MARKER, "x"),
    _file("run.sh", "x"), _file("scripts/run", "x"), _file("tool", "x", executable=True),
    _file("run.sh", "x", "script"), _file("big.md", "x" * (256 * 1024 + 1)), _file("nul.md", "a\0b"),
    {**_file("a.md", "x"), "sha256": "0" * 64},
])
def test_unsafe_files_are_refused(extra):
    with pytest.raises(UnsafeConfigError):
        _check(_bundle(_file("SKILL.md", SKILL_MD), extra))


@pytest.mark.parametrize("text", [
    "no frontmatter",
    "---\nname: demo\n---\nbody",
    SKILL_MD + "Run !`id` now\n",
    SKILL_MD + "```!\nid\n```\n",
    "---\nname: demo\ndescription: d\nhooks:\n  Stop: []\n---\nbody",
    "---\nname: demo\ndescription: d\nallowed-tools: Bash\n---\nbody",
    "---\nname: demo\ndescription: d\n\"ho\\x6Fks\": {}\n---\nbody",
    "---\nname: demo\ndescription: d\n<<: {hooks: {}}\n---\nbody",
    "---\n  hooks: {}\nname: demo\ndescription: d\n---\nbody",
])
def test_skill_md_that_is_broken_or_runs_programs_is_refused(text):
    with pytest.raises(UnsafeConfigError):
        _check(_bundle(_file("SKILL.md", text)))


def test_wrong_digest_and_id_are_refused():
    with pytest.raises(UnsafeConfigError):
        _check({**_bundle(), "digest": "0" * 64})
    with pytest.raises(UnsafeConfigError):
        _check(_bundle(skill_id="other"))


def test_sync_adds_updates_removes_and_keeps_local(tmp_path):
    target = tmp_path / "skills"
    run = lambda bundles, previous, **kw: sync_skills(target, bundles, previously_managed=previous, url="u", **kw)

    assert run([_bundle()], [], dry_run=True).added == ["demo"]
    assert not target.exists()
    assert run([_bundle()], []).added == ["demo"]
    assert (target / "demo" / "SKILL.md").read_text() == SKILL_MD
    assert run([_bundle()], ["demo"]).unchanged == ["demo"]
    (target / "demo" / "SKILL.md").write_text("tampered")
    assert run([_bundle()], ["demo"]).updated == ["demo"]
    with_script = _bundle(_file("SKILL.md", SKILL_MD), _file("scripts/a.sh", "x", "script", True))
    assert run([with_script], ["demo"]).updated == ["demo"]
    assert os.name == "nt" or (target / "demo" / "scripts" / "a.sh").stat().st_mode & 0o111
    assert run([], ["demo"]).removed == ["demo"]
    assert list(target.iterdir()) == []

    (target / "demo").mkdir()
    (target / "demo" / "SKILL.md").write_text("mine")
    assert run([_bundle()], []).conflicts == ["demo"]
    assert run([], ["demo", "../x"]).removed == []
    assert (target / "demo" / "SKILL.md").read_text() == "mine"


@pytest.mark.skipif(os.name == "nt", reason="POSIX symlinks")
def test_sync_keeps_a_symlinked_skill(tmp_path):
    own = tmp_path / "own"
    own.mkdir()
    (own / MARKER).write_text("{}")
    target = tmp_path / "skills"
    target.mkdir()
    (target / "demo").symlink_to(own)
    assert sync_skills(target, [_bundle()], previously_managed=["demo"], url="u").conflicts == ["demo"]
    assert sync_skills(target, [], previously_managed=["demo"], url="u").removed == []
    assert (target / "demo").is_symlink()


class _Server:
    """Answers per path, unlike the shared FakeMcprack."""

    def __init__(self, mcprack, monkeypatch, bundles, status=None):
        from mcprack_client import api

        def fake(base_url, token, path, **kwargs):
            if status:
                raise api.McprackApiError("nope", status=status)
            if path.startswith("/api/v1/me/config/"):
                return {"data": {"config": {"mcpServers": {}}}}
            name = path.split("?")[0].removeprefix("/api/v1/me/skills").strip("/")
            if not name:
                return {"data": [{"id": b["id"], "has_scripts": False} for b in bundles]}
            return {"data": next(b for b in bundles if b["id"] == name)}

        original = api._api_get
        self.skills_only = lambda base_url, token, path, **kwargs: (
            original(base_url, token, path, **kwargs) if "/config/" in path else fake(base_url, token, path, **kwargs)
        )
        monkeypatch.setattr(api, "_api_get", self.skills_only)


def _cli(tmp_path, *argv):
    return run_cli(
        prog="t", description="t", tool="t", api_client="claude", servers_key="mcpServers",
        resolve_config_path=lambda: tmp_path / "config.json",
        resolve_skills_dir=lambda: tmp_path / "skills", argv=list(argv),
    )


def test_cli_syncs_skills(mcprack, monkeypatch, tmp_path, capsys):
    _cli(tmp_path, "configure", "--url", mcprack.url, "--token-file", str(_token(tmp_path)))
    _Server(mcprack, monkeypatch, [_bundle()])
    assert _cli(tmp_path, "sync") == 0
    assert (tmp_path / "skills" / "demo" / "SKILL.md").is_file()
    assert _cli(tmp_path, "sync") == 0
    assert "unchanged:" in capsys.readouterr().out
    assert _cli(tmp_path, "status") == 0
    assert "skills:    demo" in capsys.readouterr().out


def test_cli_one_bad_bundle_writes_no_skill(mcprack, monkeypatch, tmp_path):
    _cli(tmp_path, "configure", "--url", mcprack.url, "--token-file", str(_token(tmp_path)))
    bad = _bundle(_file("SKILL.md", SKILL_MD), _file("../x", "x"), skill_id="evil")
    _Server(mcprack, monkeypatch, [_bundle(), bad])
    assert _cli(tmp_path, "sync") == 3
    assert not (tmp_path / "skills").exists()


def test_cli_old_server_only_gets_a_note(mcprack, monkeypatch, tmp_path, capsys):
    _cli(tmp_path, "configure", "--url", mcprack.url, "--token-file", str(_token(tmp_path)))
    _Server(mcprack, monkeypatch, [], status=404)
    assert _cli(tmp_path, "sync") == 0
    assert "not offered" in capsys.readouterr().out


@pytest.mark.parametrize("bundles,expected", [([_bundle()], 0), ([], 1)])
def test_cli_syncs_skills_without_any_server(mcprack, monkeypatch, tmp_path, bundles, expected):
    from mcprack_client import api

    _cli(tmp_path, "configure", "--url", mcprack.url, "--token-file", str(_token(tmp_path)))
    _Server(mcprack, monkeypatch, bundles)

    def no_config(*args, **kwargs):
        raise api.McprackApiError('HTTP 404: {"error":{"code":"no_config"}}', status=404)

    monkeypatch.setattr("mcprack_client.cli.fetch_client_config", no_config)
    assert _cli(tmp_path, "sync") == expected
    assert (tmp_path / "skills" / "demo").exists() == bool(bundles)
    assert not (tmp_path / "config.json").exists()


def _token(tmp_path):
    path = tmp_path / "token"
    path.write_text("tok\n")
    return path
