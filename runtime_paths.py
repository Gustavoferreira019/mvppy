"""Where VIGIL.AI keeps its data in development and in the installed package.

Development keeps configuration, recordings, queues and logs in the project
root. The Windows installer writes ``data-dir.txt`` in the installation
folder, so both services keep that data outside Program Files and an update
never replaces it. ``VIGILAI_DATA_DIR`` overrides both, for tests and
diagnostics.
"""

from __future__ import annotations

import hashlib
import os
import re
from pathlib import Path


DATA_DIR_ENV = "VIGILAI_DATA_DIR"
DATA_DIR_FILE = "data-dir.txt"
ENVIRONMENT_FILE = Path("config") / "vigilai.env"
_KEY = re.compile(r"VIGILAI_[A-Z0-9_]+")


def live_frame_path(directory, camera_name, *, markings=True):
    key = hashlib.sha1(str(camera_name).encode("utf-8")).hexdigest()
    suffix = ".jpg" if markings else ".clean.jpg"
    return Path(directory) / (key + suffix)


def installed_data_dir(install_root):
    """Return the data folder chosen by the installer, if this is an installation."""
    try:
        value = (Path(install_root) / DATA_DIR_FILE).read_text(encoding="utf-8-sig").strip()
    except (OSError, UnicodeDecodeError):
        return None
    return Path(value) if value else None


def resolve_data_dir(default, *, install_root=None):
    value = os.environ.get(DATA_DIR_ENV, "").strip()
    if value:
        return Path(value)
    if install_root is not None:
        installed = installed_data_dir(install_root)
        if installed is not None:
            return installed
    return Path(default)


def load_environment_file(data_dir):
    """Apply VIGILAI_* settings saved in the data folder.

    Windows services do not see the variables of the user who installed the
    program, so the hub credentials and the legacy bot token can be kept in
    ``config/vigilai.env``. Variables already present in the environment win.
    Returns the names applied, never their values.
    """
    try:
        lines = (Path(data_dir) / ENVIRONMENT_FILE).read_text(encoding="utf-8-sig").splitlines()
    except (OSError, UnicodeDecodeError):
        return []
    applied = []
    for line in lines:
        line = line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, value = (part.strip() for part in line.split("=", 1))
        if len(value) >= 2 and value[0] == value[-1] and value[0] in "\"'":
            value = value[1:-1]
        if not _KEY.fullmatch(key) or key == DATA_DIR_ENV or key in os.environ:
            continue
        os.environ[key] = value
        applied.append(key)
    return applied
