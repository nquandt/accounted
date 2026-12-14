"""Where footprint keeps its files.

Everything lives in one per-user directory (override with FOOTPRINT_HOME):

    footprint.db       SQLite database (services, evidence, scan history)
    profile.enc        encrypted personal profile (name, addresses, DOB, ...)
    jdm_sites.json     refreshed JustDeleteMe data (optional; overrides the vendored copy)
"""

from __future__ import annotations

import os
import sys
from pathlib import Path

from platformdirs import user_data_dir


def home() -> Path:
    override = os.environ.get("FOOTPRINT_HOME")
    path = Path(override) if override else Path(user_data_dir("footprint", appauthor=False))
    path.mkdir(parents=True, exist_ok=True)
    restrict_permissions(path, directory=True)
    return path


def db_path() -> Path:
    return home() / "footprint.db"


def profile_path() -> Path:
    return home() / "profile.enc"


def jdm_override_path() -> Path:
    return home() / "jdm_sites.json"


def restrict_permissions(path: Path, directory: bool = False) -> None:
    """Make a file or directory readable only by the current user (POSIX).

    On Windows the per-user AppData directory is already private to the user,
    so this is a no-op there.
    """
    if sys.platform.startswith("win"):
        return
    try:
        os.chmod(path, 0o700 if directory else 0o600)
    except OSError:
        pass
