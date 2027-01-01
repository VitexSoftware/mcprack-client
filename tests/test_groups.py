"""Only the server groups the user confirmed get registered."""

from mcprack_client import cli
from types import SimpleNamespace
import json

import pytest
from prompt_toolkit.application import create_app_session
from prompt_toolkit.input import create_pipe_input
from prompt_toolkit.output import DummyOutput

from mcprack_client import api, cli, groups, timer

GROUPS = [
    {"id": 3, "name": "Dev Tools", "server_names": ["git"]},
    {"id": 5, "name": "Office", "server_names": ["mail"]},
]
URL = "https://rack.example.com"


def choose(requested=None):
    return groups.choose_groups(GROUPS, tool="t", url=URL, requested=requested)


def test_unattended_without_a_confirmed_selection_does_nothing(monkeypatch):
    monkeypatch.setattr(groups, "interactive", lambda: False)
    with pytest.raises(groups.NoSelection):
        choose()


def test_unattended_uses_the_saved_selection_only(monkeypatch):
    monkeypatch.setattr(groups, "interactive", lambda: False)
    groups.save_selection("t", URL, [5])
    assert [g["id"] for g in choose()] == [5]
    groups.save_selection("t", "https://other.example.com", [5])
    with pytest.raises(groups.NoSelection):
        choose()


DOWN, SPACE, ENTER, CTRL_C = "\x1b[B", " ", "\r", "\x03"


def typed(monkeypatch, keys):
    """Run the real questionary prompts with these keys pressed."""
    monkeypatch.setattr(groups, "interactive", lambda: True)
    with create_pipe_input() as pipe, create_app_session(input=pipe, output=DummyOutput()):
        pipe.send_text(keys)
        return [g["id"] for g in choose()]


def test_checked_with_space_and_confirmed(monkeypatch):
    assert typed(monkeypatch, DOWN + SPACE + ENTER + "y") == [5]


def test_saved_groups_are_checked_in_advance(monkeypatch):
    groups.save_selection("t", URL, [3])
    assert typed(monkeypatch, ENTER + "y") == [3]
    assert typed(monkeypatch, SPACE + DOWN + SPACE + ENTER + "y") == [5]


@pytest.mark.parametrize("keys", [SPACE + ENTER + ENTER, SPACE + ENTER + "n", CTRL_C, SPACE + ENTER + CTRL_C])
def test_not_confirmed_changes_nothing(monkeypatch, keys):
    with pytest.raises(groups.NoSelection):
        typed(monkeypatch, keys)


def test_group_by_id_or_name():
    assert [g["id"] for g in choose(["office", "3"])] == [5, 3]
    with pytest.raises(groups.NoSelection):
        choose(["nope"])


def test_an_answer_without_the_group_is_refused(monkeypatch):
    monkeypatch.setattr(api, "_api_get", lambda *a, **kw: {"data": {"config": {"mcpServers": {}}}})
    with pytest.raises(api.McprackApiError):
        api.fetch_client_config(URL, "t", "claude", group=3)


def test_sync_registers_one_entry_per_chosen_group(tmp_path, monkeypatch):
    target = tmp_path / "client.json"
    monkeypatch.setenv("MCPRACK_URL", URL)
    monkeypatch.setenv("MCPRACK_TOKEN", "secret")
    monkeypatch.setattr(cli, "fetch_groups", lambda *a, **kw: GROUPS)
    monkeypatch.setattr(cli, "choose_groups", groups.choose_groups)
    monkeypatch.setattr(groups, "interactive", lambda: False)
    monkeypatch.setattr(cli, "interactive", lambda: False)
    names = {3: "mcprack-dev-tools", 5: "mcprack-office"}
    monkeypatch.setattr(
        cli, "fetch_client_config",
        lambda *a, **kw: {"mcpServers": {names[kw["group"]]: {"type": "http", "url": f"{URL}/g/{kw['group']}"}}},
    )

    def run(*extra):
        return cli.run_cli(
            prog="t", description="t", tool="groups-test", api_client="test", servers_key="mcpServers",
            resolve_config_path=lambda: target, argv=["sync", *extra],
        )

    assert run() == 2
    assert not target.exists()
    assert run("--group", "3", "--group", "Office") == 0
    assert sorted(json.loads(target.read_text())["mcpServers"]) == sorted(names.values())
    assert run("--group", "5") == 0
    assert list(json.loads(target.read_text())["mcpServers"]) == ["mcprack-office"]
    assert run() == 0


def test_timer_is_set_up_only_after_yes(tmp_path, monkeypatch):
    units = tmp_path / "units"
    units.mkdir()
    (units / "p.timer").write_text("")
    calls = []
    monkeypatch.setattr(timer.compat, "is_windows", lambda: False)
    monkeypatch.setattr(timer, "UNIT_DIRS", (units,))
    monkeypatch.setattr(timer.shutil, "which", lambda name: "/bin/systemctl")
    monkeypatch.setattr(timer, "_systemctl", lambda *a: calls.append(a) or a[0] != "is-enabled")
    dropin = timer._user_unit_dir() / "p.service.d" / "claude-code.conf"

    monkeypatch.setattr("builtins.input", lambda prompt="": "")
    timer.offer_timer("p", ("--claude-code",))
    assert not dropin.exists() and ("enable", "--now", "p.timer") not in calls

    monkeypatch.setattr("builtins.input", lambda prompt="": "y")
    timer.offer_timer("p", ("--claude-code",))
    assert dropin.read_text() == "[Service]\nExecStart=\nExecStart=/usr/bin/p sync --claude-code\n"
    assert ("enable", "--now", "p.timer") in calls


@pytest.mark.parametrize("off", [{"disabled": True}, {"enabled": False}])
def test_groups_listed_switched_off_are_not_registered(monkeypatch, off):
    answer = {"mcpServers": {"mcprack-ops": {"url": "u1"}, "mcprack-other": {"url": "u2", **off}}}
    monkeypatch.setattr(cli, "fetch_client_config", lambda *a, **k: answer)
    settings = SimpleNamespace(url="https://m.example", token="t", allow_insecure=False)

    remote = cli.fetch_group_entries(settings, "cline", "mcpServers", [{"id": 1, "name": "Ops"}])

    assert list(remote["mcpServers"]) == ["mcprack-ops"]
