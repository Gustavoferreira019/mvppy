import ctypes
from collections import deque
import json
import logging
import subprocess
import sys
import threading
import time
import traceback
import urllib.error
import urllib.request
import webbrowser
from pathlib import Path

from capture.redaction import RedactingFormatter, redact_text
from observability.logging_setup import DatedSizeLogHandler


BASE_DIR = Path(sys.executable).resolve().parent if getattr(sys, "frozen", False) else Path(__file__).resolve().parent
CORE_EXE = BASE_DIR / "core" / "VigilAI-Core.exe"
CONFIG_EXE = BASE_DIR / "configurator" / "VigilAI-Config.exe"
PANEL_URL = "http://127.0.0.1:8765"
LOG_DIR = BASE_DIR / "core" / "logs" if getattr(sys, "frozen", False) else BASE_DIR / "logs"
CORE_LOG = LOG_DIR / "core-stdio.log"
CONFIG_LOG = LOG_DIR / "configurator-stdio.log"


class ChildOutputLog:
    """Drain child output while rotating it; never leave a pipe unread."""

    def __init__(self, name, path):
        path.parent.mkdir(parents=True, exist_ok=True)
        self.logger = logging.getLogger(f"vigilai.launcher.{name}")
        self.logger.setLevel(logging.INFO)
        self.logger.propagate = False
        self.handler = DatedSizeLogHandler(path.parent, path.stem)
        self.handler.setFormatter(RedactingFormatter("%(asctime)s %(levelname)s %(message)s"))
        self.logger.addHandler(self.handler)
        self.threads = []

    def start(self, command):
        process = subprocess.Popen(command, cwd=str(BASE_DIR), stdout=subprocess.PIPE,
                                   stderr=subprocess.STDOUT, text=True, encoding="utf-8",
                                   errors="replace", bufsize=1)
        thread = threading.Thread(target=self._drain, args=(process,), daemon=True)
        thread.start()
        self.threads.append(thread)
        return process

    def _drain(self, process):
        try:
            for line in process.stdout:
                self.logger.info("%s", line.rstrip("\r\n"))
        finally:
            process.stdout.close()

    def close(self):
        for thread in self.threads:
            thread.join(timeout=2)
        self.logger.removeHandler(self.handler)
        self.handler.close()


def wait_for_panel(config_process, timeout=20):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if config_process.poll() is not None:
            raise RuntimeError("O painel de configuração foi encerrado antes de ficar disponível.")
        try:
            with urllib.request.urlopen(PANEL_URL, timeout=1):
                return
        except (urllib.error.URLError, TimeoutError, OSError):
            time.sleep(0.5)
    raise RuntimeError("O painel não respondeu em http://127.0.0.1:8765.")


def show_error(error):
    relative_log = LOG_DIR.relative_to(BASE_DIR) / "launcher_error.log"
    message = f"Não foi possível iniciar o VIGIL.AI.\n\n{redact_text(error)}\n\nConsulte {relative_log}."
    try:
        LOG_DIR.mkdir(parents=True, exist_ok=True)
        (LOG_DIR / "launcher_error.log").write_text(redact_text(traceback.format_exc()), encoding="utf-8")
    except OSError:
        pass
    ctypes.windll.user32.MessageBoxW(None, message, "VIGIL.AI", 0x10)


def main():
    if not CORE_EXE.exists() or not CONFIG_EXE.exists():
        raise FileNotFoundError("Os componentes do VIGIL.AI não foram encontrados na pasta do programa.")

    core_log = ChildOutputLog("core", CORE_LOG)
    config_log = ChildOutputLog("configurator", CONFIG_LOG)
    app_process = None
    config_process = None
    try:
        config_process = config_log.start([str(CONFIG_EXE)])
        wait_for_panel(config_process)
        app_process = core_log.start([str(CORE_EXE)])
        webbrowser.open(PANEL_URL)

        recent_restarts = deque()
        while config_process.poll() is None:
            if app_process.poll() is not None:
                now = time.monotonic()
                while recent_restarts and now - recent_restarts[0] > 300:
                    recent_restarts.popleft()
                if len(recent_restarts) >= 5:
                    raise RuntimeError(
                        "O núcleo encerrou repetidamente em cinco minutos. Consulte core/logs/core-*.log e core/logs/core-stdio-*.log."
                    )
                recent_restarts.append(now)
                delay = min(16, 2 ** (len(recent_restarts) - 1))
                core_log.logger.warning("Núcleo encerrado (código %s); reinício em %s s",
                                        app_process.returncode, delay)
                time.sleep(delay)
                if config_process.poll() is not None:
                    break
                app_process = core_log.start([str(CORE_EXE)])
            time.sleep(0.5)

    finally:
        if app_process is not None and app_process.poll() is None:
            app_process.terminate()
            try:
                app_process.wait(timeout=10)
            except subprocess.TimeoutExpired:
                app_process.kill()
        if config_process is not None and config_process.poll() is None:
            config_process.terminate()
            try:
                config_process.wait(timeout=5)
            except subprocess.TimeoutExpired:
                config_process.kill()
        core_log.close()
        config_log.close()


if __name__ == "__main__":
    try:
        main()
    except Exception as error:
        show_error(error)
