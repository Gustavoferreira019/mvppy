"""Fetch and verify the pinned Windows receiver for development and releases."""

from __future__ import annotations

import hashlib
import shutil
import urllib.request
from pathlib import Path
from zipfile import ZipFile


VERSION = "1.21.3"
ARCHIVE_NAME = f"mediamtx_v{VERSION}_windows_amd64.zip"
ARCHIVE_SHA256 = "b2f5246b07cb72961df03b8d5e8cad43dc657bcf3f49a87bb031bdf22721af74"
ARCHIVE_URL = f"https://github.com/bluenviron/mediamtx/releases/download/v{VERSION}/{ARCHIVE_NAME}"


def _valid_archive(path: Path) -> bool:
    if not path.is_file():
        return False
    digest = hashlib.sha256()
    with path.open("rb") as stream:
        for block in iter(lambda: stream.read(1024 * 1024), b""):
            digest.update(block)
    return digest.hexdigest() == ARCHIVE_SHA256


def ensure_mediamtx(destination: Path, cache_dir: Path) -> Path:
    destination = Path(destination)
    cache_dir = Path(cache_dir)
    archive = cache_dir / ARCHIVE_NAME
    if not _valid_archive(archive):
        cache_dir.mkdir(parents=True, exist_ok=True)
        temporary = archive.with_suffix(".download")
        with urllib.request.urlopen(ARCHIVE_URL, timeout=60) as source, temporary.open("wb") as output:
            shutil.copyfileobj(source, output)
        if not _valid_archive(temporary):
            temporary.unlink(missing_ok=True)
            raise ValueError("O pacote MediaMTX baixado não corresponde ao checksum SHA256 oficial.")
        temporary.replace(archive)
    destination.mkdir(parents=True, exist_ok=True)
    with ZipFile(archive) as package:
        for name, target in (("mediamtx.exe", "mediamtx.exe"), ("LICENSE", "LICENSE-MediaMTX.txt")):
            with package.open(name) as source, (destination / target).open("wb") as output:
                shutil.copyfileobj(source, output)
    return destination / "mediamtx.exe"
