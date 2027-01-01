"""Write the Agent Skills mcprack delivers into a client's skills directory.

Only directories this tool created (they carry the marker file) are ever
replaced or removed. Anything else with the same name - the user's own skill, a
symlink to one - is kept and reported.
"""

from __future__ import annotations

import json
import os
import shutil
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from . import compat

MARKER = ".mcprack-managed"


@dataclass
class SkillSyncResult:
    added: list[str] = field(default_factory=list)
    updated: list[str] = field(default_factory=list)
    removed: list[str] = field(default_factory=list)
    unchanged: list[str] = field(default_factory=list)
    conflicts: list[str] = field(default_factory=list)

    @property
    def managed_names(self) -> list[str]:
        return sorted(self.added + self.updated + self.unchanged)


def _is_managed(path: Path) -> bool:
    marker = path / MARKER
    return not path.is_symlink() and path.is_dir() and marker.is_file() and not marker.is_symlink()


def _is_current(dest: Path, bundle: dict[str, Any]) -> bool:
    """The directory holds exactly this bundle, content and modes."""
    try:
        if json.loads((dest / MARKER).read_text(encoding="utf-8")).get("digest") != bundle["digest"]:
            return False
        present = {p.relative_to(dest).as_posix() for p in dest.rglob("*") if p.is_symlink() or not p.is_dir()}
        if present != {f["path"] for f in bundle["files"]} | {MARKER}:
            return False
        for entry in bundle["files"]:
            path = dest / entry["path"]
            if path.is_symlink() or path.read_bytes() != entry["content"].encode("utf-8"):
                return False
            # Windows has no execute bit to compare.
            if not compat.is_windows() and bool(path.stat().st_mode & 0o111) != (entry["kind"] == "script" and entry["executable"]):
                return False
    except (OSError, ValueError, AttributeError):
        return False
    return True


def _remove(path: Path) -> None:
    if path.is_symlink() or path.is_file():
        path.unlink()
    elif path.is_dir():
        shutil.rmtree(path)


def _write_file(path: Path, data: bytes, mode: int) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, mode)
    with os.fdopen(fd, "wb") as handle:
        compat.fchmod(handle.fileno(), mode)
        handle.write(data)


def _install(target: Path, bundle: dict[str, Any], url: str) -> None:
    """Build the skill beside its final place, then swap the directories."""
    name = bundle["id"]
    dest = target / name
    staging = target / f".{name}.mcprack-tmp"
    old = target / f".{name}.mcprack-old"
    _remove(staging)
    _remove(old)
    staging.mkdir()
    try:
        for entry in bundle["files"]:
            mode = 0o755 if entry["kind"] == "script" and entry["executable"] else 0o644
            _write_file(staging / entry["path"], entry["content"].encode("utf-8"), mode)
        marker = json.dumps({"digest": bundle["digest"], "url": url}) + "\n"
        _write_file(staging / MARKER, marker.encode("utf-8"), 0o644)
        if dest.exists():
            dest.rename(old)
        try:
            staging.rename(dest)
        except OSError:
            if old.exists():
                old.rename(dest)
            raise
    finally:
        _remove(staging)
    _remove(old)


def sync_skills(
    target: Path,
    bundles: list[dict[str, Any]],
    *,
    previously_managed: list[str],
    url: str,
    dry_run: bool = False,
) -> SkillSyncResult:
    """Make `target` hold the delivered skills. `bundles` must have passed
    validate_skill_bundle() - their ids and paths are used as file names."""
    result = SkillSyncResult()
    if bundles and not dry_run:
        target.mkdir(parents=True, exist_ok=True)

    for bundle in bundles:
        name = bundle["id"]
        dest = target / name
        exists = dest.exists() or dest.is_symlink()
        if exists and not _is_managed(dest):
            result.conflicts.append(name)
        elif exists and _is_current(dest, bundle):
            result.unchanged.append(name)
        else:
            (result.updated if exists else result.added).append(name)
            if not dry_run:
                _install(target, bundle, url)

    delivered = {bundle["id"] for bundle in bundles}
    for name in sorted(set(previously_managed) - delivered):
        # The name comes from the local state file; it still must stay inside.
        if Path(name).name != name or name.startswith("."):
            continue
        if _is_managed(target / name):
            result.removed.append(name)
            if not dry_run:
                shutil.rmtree(target / name)
    return result
