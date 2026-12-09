"""Limits of the customer's plan.

For now the plan is recorded by the build in VERSION.json, in the program
folder (Program Files), which only administrators can change. The build sets
it with ``build_release.py --cameras N``. A signed license, issued by the
team or by the cloud, will replace this reading without changing the callers.
"""

import json
import os
from pathlib import Path
import sys

DEFAULT_CAMERA_LIMIT = 4
MAX_CAMERA_LIMIT = 64
# Only honored when running from the source tree, to test more cameras.
DEVELOPMENT_ENV = "VIGILAI_CAMERA_LIMIT"


def version_file():
    """VERSION.json of the installed program; None when running from source."""
    if not getattr(sys, "frozen", False):
        return None
    return Path(sys.executable).resolve().parent.parent / "VERSION.json"


def _valid(value):
    try:
        number = int(value)
    except (TypeError, ValueError):
        return None
    return number if 1 <= number <= MAX_CAMERA_LIMIT else None


def camera_limit(path=None):
    """How many cameras may be active at the same time."""
    path = version_file() if path is None else Path(path)
    if path is None:
        return _valid(os.environ.get(DEVELOPMENT_ENV)) or DEFAULT_CAMERA_LIMIT
    try:
        metadata = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return DEFAULT_CAMERA_LIMIT
    if not isinstance(metadata, dict):
        return DEFAULT_CAMERA_LIMIT
    return _valid(metadata.get("camera_limit")) or DEFAULT_CAMERA_LIMIT
