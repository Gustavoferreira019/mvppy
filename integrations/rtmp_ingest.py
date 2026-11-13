"""Manage the local RTMP receiver used by cameras that publish video."""

from __future__ import annotations

import logging
import os
import secrets
import socket
import subprocess
import sys
import threading
import time
import urllib.request
import json
from pathlib import Path
from typing import Callable

import yaml
from capture.redaction import RedactingFormatter
from observability.logging_setup import DatedSizeLogHandler
from .windows_job import KillOnCloseJob


LOGGER = logging.getLogger("vigilai.rtmp")
RTMP_PORT = 1935
ENROLLMENT_TTL_SECONDS = 20 * 60


def valid_key(key: str) -> bool:
    return isinstance(key, str) and len(key) == 48 and all(c in "0123456789abcdef" for c in key)


def read_url(key: str) -> str:
    if not valid_key(key):
        raise ValueError("Chave RTMP inválida")
    return f"rtmp://127.0.0.1:{RTMP_PORT}/live/{key}"


def suggested_lan_ip() -> str:
    """Return a useful default; the installer can correct it in the panel."""
    try:
        with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as probe:
            probe.connect(("192.0.2.1", 80))
            address = probe.getsockname()[0]
            if address and not address.startswith("127."):
                return address
    except OSError:
        pass
    return ""


def build_receiver_config(keys: set[str]) -> dict:
    if any(not valid_key(key) for key in keys):
        raise ValueError("Chave RTMP inválida")
    paths = {f"live/{key}": {"source": "publisher"} for key in sorted(keys)}
    users = []
    for path in paths:
        users.append({"user": "any", "ips": [], "permissions": [{"action": "publish", "path": path}]})
        users.append({"user": "any", "ips": ["127.0.0.1", "::1"],
                      "permissions": [{"action": "read", "path": path}]})
    users.append({"user": "any", "ips": ["127.0.0.1", "::1"],
                  "permissions": [{"action": "api"}]})
    return {
        "rtsp": False,
        "hls": False,
        "webrtc": False,
        "srt": False,
        "moq": False,
        "rtmp": True,
        "rtmpAddress": f":{RTMP_PORT}",
        "api": True,
        "apiAddress": "127.0.0.1:9997",
        "authMethod": "internal",
        "authInternalUsers": users,
        "paths": paths,
    }


class RtmpIngestManager:
    def __init__(self, root: Path, binary: Path, load_saved_keys: Callable[[], set[str]]):
        self.root = Path(root)
        self.binary = Path(binary)
        self.load_saved_keys = load_saved_keys
        self.config_path = self.root / "state" / "mediamtx-managed.yml"
        self.log_path = self.root / "logs" / "mediamtx.log"
        self._lock = threading.RLock()
        self._pending: dict[str, dict] = {}
        self._keys: set[str] = set()
        self._process: subprocess.Popen | None = None
        self._output_thread = None
        self._output_logger = None
        self._output_handler = None
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None
        self._job: KillOnCloseJob | None = None
        self._next_start = 0.0
        self._restart_delay = 2.0
        self._started_at = 0.0
        self.error = ""

    def available(self) -> bool:
        return self.binary.is_file()

    def start(self) -> None:
        if self._thread is not None:
            return
        self._stop.clear()
        self._thread = threading.Thread(target=self._supervise, name="rtmp-receiver", daemon=True)
        self._thread.start()

    def _supervise(self) -> None:
        while not self._stop.is_set():
            try:
                self.refresh()
            except Exception:
                LOGGER.exception("Falha ao supervisionar o receptor RTMP")
            self._stop.wait(2)

    def reserve(self) -> str:
        if not self.available():
            raise FileNotFoundError("Receptor RTMP não encontrado. Execute scripts/fetch_mediamtx.py no desenvolvimento.")
        with self._lock:
            key = secrets.token_hex(24)
            self._pending[key] = {"expires_at": time.monotonic() + ENROLLMENT_TTL_SECONDS,
                                  "verified": False}
            try:
                self._refresh_locked()
            except Exception:
                self._pending.pop(key, None)
                raise
            return key

    def pending(self, key: str) -> bool:
        with self._lock:
            item = self._pending.get(key)
            return bool(item and item["expires_at"] > time.monotonic())

    def verified(self, key: str) -> bool:
        with self._lock:
            item = self._pending.get(key)
            return bool(item and item["expires_at"] > time.monotonic() and item["verified"])

    def mark_verified(self, key: str) -> None:
        with self._lock:
            if self.pending(key):
                self._pending[key]["verified"] = True

    def cancel(self, key: str) -> None:
        with self._lock:
            self._pending.pop(key, None)
            self._refresh_locked()

    def commit(self, key: str) -> None:
        self.cancel(key)

    def running(self) -> bool:
        with self._lock:
            return self._process is not None and self._process.poll() is None

    def stream_published(self, key: str) -> bool:
        if not self.running() or not valid_key(key):
            return False
        try:
            with urllib.request.urlopen("http://127.0.0.1:9997/v3/paths/list", timeout=2) as response:
                paths = json.load(response).get("items", [])
            return any(item.get("name") == f"live/{key}" and item.get("ready") for item in paths)
        except (OSError, ValueError, TypeError):
            return False

    def refresh(self) -> None:
        with self._lock:
            self._refresh_locked()

    def _refresh_locked(self) -> None:
        now = time.monotonic()
        for key in [key for key, item in self._pending.items() if item["expires_at"] <= now]:
            self._pending.pop(key, None)
        keys = set(self.load_saved_keys()) | set(self._pending)
        if keys != self._keys:
            if keys:
                self.config_path.parent.mkdir(parents=True, exist_ok=True)
                temporary = self.config_path.with_suffix(".tmp")
                temporary.write_text(yaml.safe_dump(build_receiver_config(keys), sort_keys=False), encoding="utf-8")
                os.replace(temporary, self.config_path)
            self._keys = keys
        if not keys:
            self._stop_process_locked()
            self._next_start = 0.0
            self._restart_delay = 2.0
            self.error = ""
            return
        if not self.available():
            self.error = "Receptor RTMP indisponível: mediamtx.exe não está instalado no pacote."
            self._stop_process_locked()
            return
        if self._process is not None and self._process.poll() is None:
            if time.monotonic() - self._started_at >= 30:
                self._restart_delay = 2.0
            return
        if self._process is not None:
            LOGGER.error("Receptor RTMP encerrou com código %s; consulte %s", self._process.returncode, self.log_path)
            hint = "logs/mediamtx-*.log" if getattr(sys, "frozen", False) else "o terminal"
            self.error = f"O receptor RTMP encerrou inesperadamente. Consulte {hint}; a porta 1935 pode estar ocupada."
            self._next_start = time.monotonic() + self._restart_delay
            self._restart_delay = min(self._restart_delay * 2, 30.0)
            self._stop_process_locked()
        if time.monotonic() < self._next_start:
            return
        if self._process is None:
            try:
                packaged = getattr(sys, "frozen", False)
                if packaged and self._output_handler is None:
                    self._output_logger = logging.getLogger(f"vigilai.mediamtx.output.{id(self)}")
                    self._output_logger.setLevel(logging.INFO)
                    self._output_logger.propagate = False
                    self._output_handler = DatedSizeLogHandler(self.log_path.parent, "mediamtx")
                    self._output_handler.setFormatter(RedactingFormatter("%(asctime)s %(levelname)s %(message)s"))
                    self._output_logger.addHandler(self._output_handler)
                if self._job is None:
                    self._job = KillOnCloseJob()
                flags = getattr(subprocess, "CREATE_NO_WINDOW", 0)
                self._process = subprocess.Popen(
                    [str(self.binary), str(self.config_path)], cwd=str(self.root),
                    stdout=subprocess.PIPE if packaged else None,
                    stderr=subprocess.STDOUT if packaged else None, text=True,
                    encoding="utf-8", errors="replace", bufsize=1, creationflags=flags,
                )
                if packaged:
                    self._output_thread = threading.Thread(
                        target=self._drain_output, args=(self._process,), daemon=True,
                        name="rtmp-output",
                    )
                    self._output_thread.start()
                self._job.add(self._process)
                self._started_at = time.monotonic()
                self.error = ""
                LOGGER.info("Receptor RTMP iniciado")
            except (OSError, ValueError) as error:
                self.error = f"Não foi possível iniciar o receptor RTMP: {error}"
                LOGGER.exception("Falha ao iniciar MediaMTX")
                self._stop_process_locked()
                self._next_start = time.monotonic() + self._restart_delay
                self._restart_delay = min(self._restart_delay * 2, 30.0)

    def _drain_output(self, process) -> None:
        try:
            for line in process.stdout:
                self._output_logger.info("%s", line.rstrip("\r\n"))
        finally:
            process.stdout.close()

    def _stop_process_locked(self) -> None:
        if self._process is not None and self._process.poll() is None:
            self._process.terminate()
            try:
                self._process.wait(timeout=5)
            except subprocess.TimeoutExpired:
                self._process.kill()
                self._process.wait(timeout=5)
        self._process = None
        if self._output_thread is not None:
            self._output_thread.join(timeout=2)
            self._output_thread = None

    def close(self) -> None:
        self._stop.set()
        if self._thread is not None:
            self._thread.join(timeout=5)
        with self._lock:
            self._stop_process_locked()
            if self._job is not None:
                self._job.close()
                self._job = None
            if self._output_handler is not None:
                self._output_logger.removeHandler(self._output_handler)
                self._output_handler.close()
                self._output_handler = None
