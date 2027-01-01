"""What differs on Windows."""

from __future__ import annotations

import os
import sys
import time
from pathlib import Path


def is_windows() -> bool:
    return sys.platform == "win32"


def fchmod(fd: int, mode: int) -> None:
    """os.fchmod where it exists (on Windows only from Python 3.13). There the
    user profile's ACL protects the files, not a POSIX mode."""
    if hasattr(os, "fchmod"):
        os.fchmod(fd, mode)


def replace(source: str | Path, target: str | Path) -> None:
    """os.replace, waiting out a Windows program that has the target open."""
    for delay in (0.1, 0.2, 0.5, 1.0):
        try:
            os.replace(source, target)
            return
        except PermissionError:
            if not is_windows():
                raise
            time.sleep(delay)
    try:
        os.replace(source, target)
    except PermissionError as exc:
        raise PermissionError(
            f"{target} is locked by another program - close the application that uses it and try again"
        ) from exc
