"""Which mcprack server groups get registered in the client.

Only groups the user chose and confirmed are registered, one entry per group.
The choice is remembered, so an unattended run (systemd timer) never asks and
never adds a group by itself."""

from __future__ import annotations

import json
import re
import sys
from typing import Any

from .paths import managed_state_path
from .write import atomic_write_json


class NoSelection(Exception):
    """Nothing may be registered; the message says what to do."""


def entry_name(group: dict[str, Any]) -> str:
    """The entry name mcprack gives a group (catalog._build_client_config_json)."""
    slug = re.sub(r"[^a-z0-9]+", "-", group["name"].lower()).strip("-") or f"group-{group['id']}"
    return f"mcprack-{slug}"


def interactive() -> bool:
    return sys.stdin.isatty() and sys.stdout.isatty()


def load_selection(tool: str, url: str) -> list[int] | None:
    """The confirmed group ids for this mcprack, None when never confirmed."""
    try:
        data = json.loads(managed_state_path(f"{tool}-groups").read_text(encoding="utf-8"))
        if data["url"] != url:
            return None
        return [int(item) for item in data["groups"]]
    except (OSError, ValueError, KeyError, TypeError):
        return None


def save_selection(tool: str, url: str, ids: list[int]) -> None:
    atomic_write_json(managed_state_path(f"{tool}-groups"), {"url": url, "groups": ids}, backup=False)


def _ask(groups: list[dict[str, Any]], saved: list[int], url: str) -> list[dict[str, Any]]:
    print(f"Server groups on {url}:")
    for number, group in enumerate(groups, 1):
        print(f"  {number}) {group['name']}  ({', '.join(group['server_names']) or 'no usable servers'})")
    default = ",".join(str(n) for n, g in enumerate(groups, 1) if g["id"] in saved)
    while True:
        hint = f" [{default}]" if default else ""
        answer = input(f'Groups to register (numbers separated by commas, or "none"){hint}: ').strip() or default
        if answer.lower() == "none":
            chosen: list[dict[str, Any]] = []
            break
        parts = [p for p in re.split(r"[,\s]+", answer) if p]
        if parts and all(p.isascii() and p.isdigit() and 1 <= int(p) <= len(groups) for p in parts):
            chosen = [groups[i - 1] for i in sorted({int(p) for p in parts})]
            break
        print("Not a valid choice.")
    names = ", ".join(entry_name(g) for g in chosen) or "no MCP server"
    print(f"Will register: {names}. Entries added by earlier syncs and not listed here are removed.")
    if input("Continue? [y/N]: ").strip().lower() not in ("y", "yes"):
        raise NoSelection("Cancelled, the MCP servers were not changed.")
    return chosen


def choose_groups(
    groups: list[dict[str, Any]], *, tool: str, url: str, requested: list[str] | None
) -> list[dict[str, Any]]:
    """The groups to register: the ones named by --group, else asked on a
    terminal, else the remembered ones."""
    if requested:
        chosen = []
        for ref in requested:
            match = next(
                (g for g in groups if str(g["id"]) == ref or g["name"].lower() == ref.lower()), None
            )
            if match is None:
                raise NoSelection(f"No server group {ref!r} on {url}. Nothing was changed.")
            if match not in chosen:
                chosen.append(match)
        return chosen
    saved = load_selection(tool, url)
    if interactive():
        if not groups:
            raise NoSelection(f"You have no server group yet - create one at {url}/groups and sync again.")
        return _ask(groups, saved or [], url)
    if saved is None:
        raise NoSelection(
            "No server groups confirmed yet: run this sync in a terminal, or pass --group. Nothing was changed."
        )
    chosen = [g for g in groups if g["id"] in saved]
    if saved and not chosen:
        raise NoSelection(f"None of the confirmed server groups exists on {url} any more. Nothing was changed.")
    if len(chosen) < len(saved):
        print("warning: a confirmed server group no longer exists, its entry is removed", file=sys.stderr)
    return chosen
