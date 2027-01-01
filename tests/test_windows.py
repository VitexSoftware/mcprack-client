"""Windows behaviour, checked on any system."""

from __future__ import annotations

import io
import os
import subprocess

import pytest

from mcprack_client import compat, config, groups, timer
from mcprack_client.validate import _unusable_on_windows
from mcprack_client.write import atomic_write_json, load_json_file


@pytest.fixture
def windows(monkeypatch):
    monkeypatch.setattr(compat, "is_windows", lambda: True)


def test_writes_without_fchmod(tmp_path, monkeypatch):
    monkeypatch.delattr(os, "fchmod", raising=False)
    target = tmp_path / "config.json"
    atomic_write_json(target, {"a": 1})
    atomic_write_json(target, {"a": 2})
    assert load_json_file(target) == {"a": 2}
    assert load_json_file(target.with_suffix(".json.bak")) == {"a": 1}
    config.save_settings("https://m.example.com", "t", path=tmp_path / "client.env")


def test_files_with_a_bom_are_read(tmp_path):
    env = tmp_path / "client.env"
    env.write_text("MCPRACK_URL=https://m.example.com\n", encoding="utf-8-sig")
    assert config.load_settings(env={}, user_path=env, system_path=tmp_path / "none").url == "https://m.example.com"
    target = tmp_path / "config.json"
    target.write_text('{"a": 1}', encoding="utf-8-sig")
    assert load_json_file(target) == {"a": 1}


def test_locked_target_is_retried_and_explained(windows, monkeypatch):
    calls = []

    def locked(source, target):
        calls.append(target)
        raise PermissionError(13, "in use")

    monkeypatch.setattr(os, "replace", locked)
    monkeypatch.setattr(compat.time, "sleep", lambda delay: None)
    with pytest.raises(PermissionError, match="close the application"):
        compat.replace("a", "b")
    assert len(calls) == 5


def test_no_system_file_on_windows(windows, monkeypatch):
    monkeypatch.undo()  # the autouse fixture replaces system_config_path
    monkeypatch.setattr(compat, "is_windows", lambda: True)
    assert config.system_config_path() is None


@pytest.mark.parametrize("path", ["con", "scripts/NUL.txt", "com1.md", "a./b", "notes."])
def test_reserved_names(path):
    assert _unusable_on_windows(path)


def test_ordinary_names():
    assert not _unusable_on_windows("scripts/console.py")


def test_not_interactive_without_streams(monkeypatch):
    monkeypatch.setattr("sys.stdin", None)
    monkeypatch.setattr("sys.stdout", None)
    assert not groups.interactive()


def _fake_schtasks(monkeypatch, query_output=None):
    calls, definitions = [], []

    def run(command, **kwargs):
        calls.append(command)
        if command[1] == "/Query":
            return subprocess.CompletedProcess(command, 0 if query_output else 1, query_output or "", "")
        definitions.append(open(command[command.index("/XML") + 1], encoding="utf-16").read())
        return subprocess.CompletedProcess(command, 0, "", "")

    monkeypatch.setattr(timer.subprocess, "run", run)
    return calls, definitions


def test_task_is_created_only_after_yes(windows, monkeypatch, capsys):
    calls, definitions = _fake_schtasks(monkeypatch)
    monkeypatch.setattr("sys.stdin", io.StringIO("n\n"))
    timer.offer_timer("mcprack-sync-claude", ("--claude-code",))
    assert not definitions

    monkeypatch.setattr("sys.stdin", io.StringIO("y\n"))
    timer.offer_timer("mcprack-sync-claude", ("--claude-code",))
    assert calls[-1][:4] == [timer.SCHTASKS, "/Create", "/TN", "mcprack-sync-claude-claude-code"]
    assert "-m mcprack_sync_claude sync --claude-code" in definitions[0]
    assert "<DisallowStartIfOnBatteries>false" in definitions[0]


def test_existing_task_is_not_offered_again(windows, monkeypatch):
    command, arguments = timer._windows_action("mcprack-sync-cline", ())
    calls, _ = _fake_schtasks(monkeypatch, f"<Command>{command}</Command><Arguments>{arguments}</Arguments>")
    monkeypatch.setattr("builtins.input", lambda prompt: pytest.fail("asked again"))
    timer.offer_timer("mcprack-sync-cline")
    assert len(calls) == 1
