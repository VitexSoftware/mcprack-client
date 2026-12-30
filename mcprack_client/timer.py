"""Offer the periodic sync (the package's systemd user timer)."""

from __future__ import annotations

import os
import shlex
import shutil
import subprocess
from pathlib import Path

UNIT_DIRS = (Path("/usr/lib/systemd/user"), Path("/etc/systemd/user"))


def _user_unit_dir() -> Path:
    return Path(os.environ.get("XDG_CONFIG_HOME", Path.home() / ".config")) / "systemd" / "user"


def _systemctl(*args: str) -> bool:
    try:
        return subprocess.run(["systemctl", "--user", *args], capture_output=True, timeout=30).returncode == 0
    except (OSError, subprocess.TimeoutExpired):
        return False


def offer_timer(prog: str, extra_args: tuple[str, ...] = ()) -> None:
    """Ask whether to sync periodically; do nothing without an explicit yes."""
    unit = f"{prog}.timer"
    command = shlex.join([f"/usr/bin/{prog}", "sync", *extra_args])
    installed = any((d / unit).is_file() for d in (*UNIT_DIRS, _user_unit_dir()))
    if not installed or shutil.which("systemctl") is None:
        print(f"periodic sync: no systemd timer here, a crontab line would be:\n  @hourly {command}")
        return

    enabled = _systemctl("is-enabled", "--quiet", unit)
    service_d = _user_unit_dir() / f"{prog}.service.d"
    name = "-".join(arg.lstrip("-") for arg in extra_args) or "sync"
    existing = sorted(service_d.glob("*.conf")) if service_d.is_dir() else []
    commands = [
        line.partition("=")[2]
        for path in existing
        for line in path.read_text(encoding="utf-8").splitlines()
        if line.startswith("ExecStart=") and line != "ExecStart="
    ]
    if enabled:
        commands = commands or [f"/usr/bin/{prog} sync"]
        if command in commands:
            return

    if input(f"Set up periodic sync (hourly systemd user timer, runs: {command})? [y/N]: ").strip().lower() not in (
        "y",
        "yes",
    ):
        return

    if command not in commands:
        commands.append(command)
    try:
        if commands != [f"/usr/bin/{prog} sync"]:
            # One drop-in of ours holds every command; `ExecStart=` resets the unit's.
            target = existing[-1] if existing else service_d / f"{name}.conf"
            target.parent.mkdir(parents=True, exist_ok=True)
            lines = ["[Service]", "ExecStart=", *(f"ExecStart={c}" for c in commands)]
            target.write_text("\n".join(lines) + "\n", encoding="utf-8")
    except OSError as exc:
        print(f"periodic sync: cannot write {service_d}: {exc}")
        return
    if _systemctl("daemon-reload") and _systemctl("enable", "--now", unit):
        print(f"periodic sync: {unit} enabled")
    else:
        print(f"periodic sync: could not enable {unit}, run: systemctl --user enable --now {unit}")
