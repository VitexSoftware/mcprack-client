"""Shared argparse CLI factory for the per-client sync wrappers."""

from __future__ import annotations

import argparse
import getpass
import json
import os
import sys
from collections.abc import Callable, Sequence
from pathlib import Path
from typing import Any

from .api import McprackApiError, fetch_client_config, fetch_groups, fetch_skill_bundle, fetch_skills
from .config import load_settings, save_settings
from .groups import NoSelection, choose_groups, interactive, load_selection, save_selection
from .merge import merge_mcp_config, server_map
from .paths import managed_state_path
from .skills import sync_skills
from .timer import offer_timer
from .validate import UnsafeConfigError, validate_remote_config, validate_skill_bundle
from .write import ConcurrentModification, atomic_write_json, file_signature, load_json_file


ResolvePath = Callable[[], Path]
# Where the client looks for Agent Skills; None when it has no such directory.
ResolveSkillsDir = Callable[[], "Path | None"]
# Wrapper hooks (all optional):
#   extend_sync_parser(parser)            - add client-specific `sync` options
#   transform_remote(remote, settings)    - adjust the *validated* answer before
#                                            it is merged (e.g. add the token header)
#   after_sync(args, settings) -> int     - extra work after the servers are merged
#                                            (also on --dry-run; check args.dry_run)


def _load_managed(tool: str) -> list[str]:
    path = managed_state_path(tool)
    if not path.is_file():
        return []
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except json.JSONDecodeError:
        return []
    names = data.get("managed") if isinstance(data, dict) else None
    if isinstance(names, list):
        return [str(n) for n in names]
    return []


def _save_managed(tool: str, names: list[str], config_path: Path) -> None:
    path = managed_state_path(tool)
    payload = {
        "managed": names,
        "config_path": str(config_path),
    }
    atomic_write_json(path, payload, backup=False)


def managed_skills(tool: str, target: Path) -> list[str]:
    """Names of the skills `tool` manages in `target`."""
    return _skills_state(tool).get(str(target), [])


def _skills_state(tool: str) -> dict[str, list[str]]:
    """Managed skill names per skills directory (--skills-dir can differ)."""
    try:
        data = json.loads(managed_state_path(f"{tool}-skills").read_text(encoding="utf-8"))
        return {str(k): [str(n) for n in v] for k, v in data["dirs"].items() if isinstance(v, list)}
    except (OSError, ValueError, KeyError, TypeError, AttributeError):
        return {}


def skills_without_servers(
    error: McprackApiError, tool: str, target: Path, settings: Any, *, dry_run: bool
) -> int | None:
    """Sync the skills of a user who has selected no MCP server.

    mcprack answers the config request of such a user with 404 no_config, which
    must not keep the skills back. Returns the exit code, or None when this is
    another error or there is no skill to sync or remove - the error stands."""
    if error.status != 404 or '"no_config"' not in str(error):
        return None
    previous = managed_skills(tool, target)
    try:
        listed = fetch_skills(
            settings.url, settings.token,
            scripts=settings.allow_skill_scripts, allow_insecure=settings.allow_insecure,
        )
    except (McprackApiError, UnsafeConfigError):
        return None
    if not listed and not previous:
        return None
    print("remote:    no MCP server selected - syncing skills only")
    return run_skills_sync(tool, target, settings, dry_run=dry_run)


def run_skills_sync(tool: str, target: Path, settings: Any, *, dry_run: bool) -> int:
    """Fetch, check and write the selected skills; returns the exit code.

    For wrappers with their own command line; run_cli calls it itself."""
    scripts = settings.allow_skill_scripts
    options = {"scripts": scripts, "allow_insecure": settings.allow_insecure}
    state = _skills_state(tool)
    previous = state.get(str(target), [])
    listed = None
    try:
        listed = fetch_skills(settings.url, settings.token, **options)
        bundles = []
        for skill in listed:
            bundle = fetch_skill_bundle(settings.url, settings.token, skill["id"], **options)
            validate_skill_bundle(bundle, skill_id=skill["id"], allow_scripts=scripts)
            bundles.append(bundle)
    except McprackApiError as exc:
        if exc.status == 404 and listed is None:
            print("skills:    not offered by this mcprack")
            return 0
        print(f"skills:    not synced: {exc}", file=sys.stderr)
        return 1
    except UnsafeConfigError as exc:
        print(f"refusing the skills from {settings.url} - no skill was written:", file=sys.stderr)
        for problem in exc.problems:
            print(f"  - {problem}", file=sys.stderr)
        return 3

    if not listed and not previous:
        return 0
    try:
        result = sync_skills(target, bundles, previously_managed=previous, url=settings.url, dry_run=dry_run)
        if not dry_run:
            state[str(target)] = result.managed_names
            atomic_write_json(managed_state_path(f"{tool}-skills"), {"dirs": state}, backup=False)
    except OSError as exc:
        print(f"skills:    cannot write to {target}: {exc}", file=sys.stderr)
        return 1

    print(f"skills:    {len(bundles)} from {settings.url} -> {target}")
    for label, names in (
        ("added", result.added), ("updated", result.updated), ("removed", result.removed),
        ("unchanged", result.unchanged),
    ):
        if names:
            print(f"  {label + ':':<11}{', '.join(names)}")
    if result.conflicts:
        print(f"  conflict (kept local): {', '.join(result.conflicts)}")
    without_scripts = [s["id"] for s in listed if s["has_scripts"] and not scripts]
    if without_scripts:
        print(f"  scripts not synced: {', '.join(without_scripts)} (see configure --allow-skill-scripts)")
    return 0


def fetch_group_entries(
    settings: Any,
    api_client: str,
    servers_key: str,
    chosen: list[dict[str, Any]],
    *,
    auth: str | None = None,
    prepare: Callable[[dict[str, Any], Any], dict[str, Any]] | None = None,
) -> dict[str, Any]:
    """The client config answer covering exactly the chosen server groups."""
    remote: dict[str, Any] = {}
    servers: dict[str, Any] = {}
    for group in chosen:
        answer = fetch_client_config(
            settings.url, settings.token, api_client, allow_insecure=settings.allow_insecure,
            group=group["id"], auth=auth,
        )
        if prepare is not None:
            answer = prepare(answer, settings)
        for name, entry in server_map(answer, servers_key).items():
            # Cline's answer also lists every other group, switched off; only
            # the chosen one may end up in the client.
            if isinstance(entry, dict) and (entry.get("disabled") is True or entry.get("enabled") is False):
                continue
            servers[f"{name}-{group['id']}" if name in servers else name] = entry
        remote = answer
    return {**remote, servers_key: servers}


def build_parser(
    prog: str,
    description: str,
    extend_sync_parser: Callable[[argparse.ArgumentParser], None] | None = None,
) -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog=prog, description=description)
    sub = parser.add_subparsers(dest="command", required=True)

    sync = sub.add_parser("sync", help="Fetch config from mcprack and merge into the local client file")
    sync.add_argument("--dry-run", action="store_true", help="Show what would change without writing")
    sync.add_argument(
        "--replace",
        action="store_true",
        help="Replace the entire servers map (do not preserve local-only servers)",
    )
    sync.add_argument(
        "--config",
        type=Path,
        default=None,
        help="Override the target client config path",
    )
    sync.add_argument(
        "--group",
        "--preset",
        dest="group",
        action="append",
        default=None,
        help="mcprack server group (id or name) to register, repeatable; without it you are asked",
    )
    sync.add_argument("--no-skills", action="store_true", help="Do not sync Agent Skills")
    sync.add_argument("--skills-dir", type=Path, default=None, help="Override the client's skills directory")
    if extend_sync_parser is not None:
        extend_sync_parser(sync)

    sub.add_parser("status", help="Show settings, target path, and managed server names")

    configure = sub.add_parser("configure", help="Write ~/.config/mcprack/client.env")
    configure.add_argument(
        "--url",
        default=None,
        help="mcprack base URL, e.g. https://mcprack.example.com (default: the address already configured, "
        "e.g. in /etc/mcprack/client.env)",
    )
    configure.add_argument(
        "--token",
        default=None,
        help="Personal API token (visible in the process list - prefer --token-file, MCPRACK_TOKEN or the prompt)",
    )
    configure.add_argument("--token-file", type=Path, default=None, help="Read the API token from this file (first line)")
    configure.add_argument(
        "--trusted-origin",
        action="append",
        default=[],
        metavar="URL",
        help="Another origin the servers' URLs may point to (mcprack's PUBLIC_BASE_URL, when it differs from --url); repeatable",
    )
    configure.add_argument(
        "--allow-insecure",
        action="store_true",
        help="Send the token over plain http to a non-loopback host (trusted private network only)",
    )
    configure.add_argument(
        "--allow-skill-scripts",
        action="store_true",
        help="Also sync the scripts of Agent Skills: programs from mcprack your agent may run on this machine",
    )

    return parser


def run_cli(
    *,
    prog: str,
    description: str,
    tool: str,
    api_client: str,
    servers_key: str,
    resolve_config_path: ResolvePath,
    argv: Sequence[str] | None = None,
    extra_types: frozenset[str] = frozenset(),
    extra_keys: frozenset[str] = frozenset(),
    keep_local_keys: frozenset[str] = frozenset(),
    extend_sync_parser: Callable[[argparse.ArgumentParser], None] | None = None,
    transform_remote: Callable[[dict[str, Any], Any], dict[str, Any]] | None = None,
    after_sync: Callable[[argparse.Namespace, Any], int] | None = None,
    load_config: Callable[[Path], dict[str, Any]] | None = None,
    write_config: Callable[[Path, dict[str, Any], Any], None] | None = None,
    prepare_remote: Callable[[dict[str, Any], Any], dict[str, Any]] | None = None,
    strict_header_values: bool = False,
    auth: str | None = None,
    resolve_skills_dir: ResolveSkillsDir | None = None,
    timer_args: tuple[str, ...] = (),
) -> int:
    """The configure / sync / status command line of a client wrapper.

    For a client whose config is not JSON: `load_config(path)` returns its
    content as a dict ({} when missing, ValueError when unreadable) and
    `write_config(path, data, signature)` replaces it, raising
    ConcurrentModification when the file no longer matches `signature`.
    `prepare_remote(remote, settings)` adapts the answer *before* it is
    validated; `transform_remote` changes it after."""
    if load_config is None:
        load_config = load_json_file
    if write_config is None:
        def write_config(path: Path, data: dict[str, Any], signature: Any) -> None:
            atomic_write_json(path, data, backup=True, expect_signature=signature)
    # A Windows code page cannot print every server or skill name.
    for stream in (sys.stdout, sys.stderr):
        if hasattr(stream, "reconfigure"):
            stream.reconfigure(errors="replace")
    parser = build_parser(prog, description, extend_sync_parser)
    args = parser.parse_args(argv)

    if args.command == "configure":
        url = args.url or load_settings().url
        if not url:
            print("No mcprack address configured, pass --url.", file=sys.stderr)
            return 2
        token = args.token
        if token:
            print("warning: --token is visible to other users in the process list; prefer --token-file", file=sys.stderr)
        elif args.token_file:
            token = args.token_file.read_text(encoding="utf-8-sig").splitlines()[0].strip() if args.token_file.stat().st_size else ""
        else:
            token = os.environ.get("MCPRACK_TOKEN", "").strip() or getpass.getpass("mcprack API token (input hidden): ").strip()
        if not token:
            print("No API token given.", file=sys.stderr)
            return 2
        path = save_settings(
            url,
            token,
            trusted_origins=tuple(args.trusted_origin),
            allow_insecure=args.allow_insecure,
            allow_skill_scripts=args.allow_skill_scripts,
        )
        print(f"Wrote {path}")
        return 0

    settings = load_settings()
    config_path = args.config if getattr(args, "config", None) else resolve_config_path()

    if args.command == "status":
        managed = _load_managed(tool)
        print(f"settings:  url={settings.url or '(unset)'} source={settings.source}")
        print(f"token:     {'set' if settings.token else 'missing'}")
        print(f"api client:{api_client}")
        print(f"config:    {config_path} ({'exists' if config_path.is_file() else 'missing'})")
        print(f"servers key:{servers_key}")
        print(f"managed:   {', '.join(managed) if managed else '(none yet)'}")
        skills_dir = resolve_skills_dir() if resolve_skills_dir is not None else None
        if skills_dir is not None:
            names = _skills_state(tool).get(str(skills_dir), [])
            print(f"skills dir:{skills_dir}")
            print(f"skill scripts: {'allowed' if settings.allow_skill_scripts else 'not synced'}")
            print(f"skills:    {', '.join(names) if names else '(none yet)'}")
        return 0 if settings.ok() else 1

    # sync
    if not settings.ok():
        print(
            "Missing MCPRACK_URL / MCPRACK_TOKEN. Run "
            f"`{prog} configure --url … --token …` or export them.",
            file=sys.stderr,
        )
        return 2

    try:
        available = fetch_groups(settings.url, settings.token, allow_insecure=settings.allow_insecure)
        chosen = choose_groups(available, tool=tool, url=settings.url, requested=args.group)
        remote = fetch_group_entries(settings, api_client, servers_key, chosen, auth=auth, prepare=prepare_remote)
    except NoSelection as exc:
        print(str(exc), file=sys.stderr)
        return 2
    except McprackApiError as exc:
        target = args.skills_dir or (resolve_skills_dir() if resolve_skills_dir is not None else None)
        if target is not None and not args.no_skills:
            status = skills_without_servers(exc, tool, target.expanduser(), settings, dry_run=args.dry_run)
            if status is not None:
                return status
        print(str(exc), file=sys.stderr)
        return 1

    chosen_ids = [group["id"] for group in chosen]
    if args.group or chosen_ids != load_selection(tool, settings.url):
        # A newly chosen group must end up switched on.
        keep_local_keys = keep_local_keys - {"disabled", "enabled"}

    # Nothing from the answer is written until every entry has passed: an entry
    # that would make the client run a program, or talk to another host, is a
    # reason to stop - not to skip that one entry and carry on trusting the rest.
    try:
        validate_remote_config(
            remote,
            servers_key=servers_key,
            base_url=settings.url,
            trusted_origins=settings.trusted_origins,
            allow_insecure=settings.allow_insecure,
            extra_types=extra_types,
            extra_keys=extra_keys,
            strict_header_values=strict_header_values,
        )
    except UnsafeConfigError as exc:
        print(f"refusing the answer from {settings.url} - nothing was written:", file=sys.stderr)
        for problem in exc.problems:
            print(f"  - {problem}", file=sys.stderr)
        return 3

    if transform_remote is not None:
        remote = transform_remote(remote, settings)

    def read_and_merge():
        signature = file_signature(config_path)
        existing = load_config(config_path)
        return signature, merge_mcp_config(
            existing,
            remote,
            servers_key=servers_key,
            previously_managed=_load_managed(tool),
            replace_all=bool(args.replace),
            keep_local_keys=keep_local_keys,
        )

    try:
        signature, result = read_and_merge()
    except ValueError as exc:
        print(str(exc), file=sys.stderr)
        return 1

    print(f"target:    {config_path}")
    print(f"remote:    {len(result.managed_names)} server(s) from {settings.url}")
    if result.added:
        print(f"added:     {', '.join(result.added)}")
    if result.updated:
        print(f"updated:   {', '.join(result.updated)}")
    if result.removed:
        print(f"removed:   {', '.join(result.removed)}")
    if result.preserved:
        print(f"preserved: {', '.join(result.preserved)}")
    if not result.changed:
        print("unchanged: local config already matches mcprack selection")

    def finish() -> int:
        """Skills and the wrapper's own work, once the servers are dealt with."""
        status = 0
        if not args.no_skills:
            target = args.skills_dir or (resolve_skills_dir() if resolve_skills_dir is not None else None)
            if target is not None:
                status = run_skills_sync(tool, target.expanduser(), settings, dry_run=args.dry_run)
        after = after_sync(args, settings) if after_sync is not None else 0
        if not args.dry_run:
            save_selection(tool, settings.url, chosen_ids)
            if interactive():
                offer_timer(prog, timer_args)
        return status or after

    if args.dry_run:
        print("dry-run:   no files written")
        return finish()

    if result.changed or not config_path.is_file():
        # The client (Claude Code rewrites ~/.claude.json all the time) may save
        # while we merge. Writing over it would drop its change, so if the file
        # moved under us, merge again onto what is there now.
        for _attempt in range(3):
            try:
                write_config(config_path, result.config, signature)
                break
            except ConcurrentModification:
                try:
                    signature, result = read_and_merge()
                except ValueError as exc:
                    print(str(exc), file=sys.stderr)
                    return 1
        else:
            print(f"{config_path} keeps changing while it is being updated - nothing was written, try again", file=sys.stderr)
            return 1
        print(f"wrote:     {config_path}")
    _save_managed(tool, result.managed_names, config_path)
    return finish()
