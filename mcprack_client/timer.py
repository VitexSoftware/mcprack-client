"""Offer the periodic sync: the package's systemd user timer, on Windows an
hourly task in Task Scheduler."""

from __future__ import annotations

import os
import shlex
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path
from xml.sax.saxutils import escape

from . import compat

UNIT_DIRS = (Path("/usr/lib/systemd/user"), Path("/etc/systemd/user"))


# By full path: Windows looks for a bare name also in the current directory.
SCHTASKS = os.path.join(os.environ.get("SystemRoot", r"C:\Windows"), "System32", "schtasks.exe")


def _user_unit_dir() -> Path:
    return Path(os.environ.get("XDG_CONFIG_HOME", Path.home() / ".config")) / "systemd" / "user"


def _systemctl(*args: str) -> bool:
    try:
        return subprocess.run(["systemctl", "--user", *args], capture_output=True, timeout=30).returncode == 0
    except (OSError, subprocess.TimeoutExpired):
        return False


_TASK_XML = """<?xml version="1.0" encoding="UTF-16"?>
<Task version="1.2" xmlns="http://schemas.microsoft.com/windows/2004/02/mit/task">
  <Triggers>
    <TimeTrigger>
      <Repetition><Interval>PT1H</Interval></Repetition>
      <StartBoundary>2000-01-01T00:00:00</StartBoundary>
    </TimeTrigger>
  </Triggers>
  <Principals>
    <Principal id="Author">
      <UserId>{user}</UserId>
      <LogonType>InteractiveToken</LogonType>
      <RunLevel>LeastPrivilege</RunLevel>
    </Principal>
  </Principals>
  <Settings>
    <MultipleInstancesPolicy>IgnoreNew</MultipleInstancesPolicy>
    <DisallowStartIfOnBatteries>false</DisallowStartIfOnBatteries>
    <StopIfGoingOnBatteries>false</StopIfGoingOnBatteries>
    <StartWhenAvailable>true</StartWhenAvailable>
    <ExecutionTimeLimit>PT15M</ExecutionTimeLimit>
  </Settings>
  <Actions Context="Author">
    <Exec>
      <Command>{command}</Command>
      <Arguments>{arguments}</Arguments>
    </Exec>
  </Actions>
</Task>
"""


def task_name(prog: str, extra_args: tuple[str, ...] = ()) -> str:
    """The scheduled task of one tool and target (Claude Desktop, Claude Code)."""
    return "-".join([prog, *(arg.lstrip("-") for arg in extra_args)])


def _schtasks(*args: str) -> subprocess.CompletedProcess | None:
    try:
        return subprocess.run([SCHTASKS, *args], capture_output=True, text=True, errors="replace", timeout=30)
    except (OSError, subprocess.TimeoutExpired):
        return None


def _windows_action(prog: str, extra_args: tuple[str, ...]) -> tuple[str, str]:
    # pythonw.exe: a console program would flash a window every hour.
    python = Path(sys.executable)
    windowless = python.with_name("pythonw.exe")
    if windowless.is_file():
        python = windowless
    return str(python), subprocess.list2cmdline(["-m", prog.replace("-", "_"), "sync", *extra_args])


def _offer_task(prog: str, extra_args: tuple[str, ...]) -> None:
    name = task_name(prog, extra_args)
    command, arguments = _windows_action(prog, extra_args)
    current = _schtasks("/Query", "/TN", name, "/XML")
    if current is not None and current.returncode == 0:
        if escape(command) in current.stdout and escape(arguments) in current.stdout:
            return

    shown = f"{subprocess.list2cmdline([command])} {arguments}"
    if input(f"Set up periodic sync (hourly scheduled task {name}, runs: {shown})? [y/N]: ").strip().lower() not in (
        "y",
        "yes",
    ):
        return

    user = "\\".join(filter(None, (os.environ.get("USERDOMAIN"), os.environ.get("USERNAME"))))
    xml = _TASK_XML.format(user=escape(user), command=escape(command), arguments=escape(arguments))
    with tempfile.TemporaryDirectory() as directory:
        definition = Path(directory) / "task.xml"
        definition.write_text(xml, encoding="utf-16")
        result = _schtasks("/Create", "/TN", name, "/XML", str(definition), "/F")
    if result is not None and result.returncode == 0:
        print(f"periodic sync: scheduled task {name} created")
    else:
        reason = result.stderr.strip() if result is not None else "schtasks cannot be run"
        print(f"periodic sync: could not create the task ({reason}), sync by hand with:\n  {shown}")


def offer_timer(prog: str, extra_args: tuple[str, ...] = ()) -> None:
    """Ask whether to sync periodically; do nothing without an explicit yes."""
    if compat.is_windows():
        _offer_task(prog, extra_args)
        return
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
