"""Run both development processes in one readable terminal session."""

import os
from pathlib import Path
import subprocess
import sys
import threading
import time
import urllib.error
import urllib.request
import webbrowser


ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from capture.redaction import redact_text  # noqa: E402


PANEL_URL = "http://127.0.0.1:8765"
def forward_output(process, label):
    try:
        for raw in process.stdout:
            line = f"[{label}] {redact_text(raw.rstrip())}"
            print(line, flush=True)
    finally:
        process.stdout.close()


def wait_for_panel(config_process, timeout=20):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if config_process.poll() is not None:
            raise RuntimeError("O configurador encerrou antes de abrir o painel; veja as linhas [CONFIG].")
        try:
            with urllib.request.urlopen(PANEL_URL, timeout=1):
                return
        except (urllib.error.URLError, TimeoutError, OSError):
            time.sleep(0.5)
    raise RuntimeError("O painel não respondeu em 20 segundos; veja as linhas [CONFIG].")


def main():
    processes = []
    readers = []
    environment = os.environ.copy()
    environment["PYTHONUNBUFFERED"] = "1"
    environment["PYTHONIOENCODING"] = "utf-8"
    try:
        print("VIGIL.AI em desenvolvimento. Logs exibidos neste terminal.", flush=True)
        for label, entry in (("CONFIG", "setup_server.py"), ("CORE", "app.py")):
            process = subprocess.Popen(
                [sys.executable, str(ROOT / entry)], cwd=ROOT, env=environment,
                stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True,
                encoding="utf-8", errors="replace", bufsize=1,
            )
            processes.append((label, process))
            reader = threading.Thread(target=forward_output, args=(process, label), daemon=True)
            reader.start()
            readers.append(reader)
        wait_for_panel(processes[0][1])
        webbrowser.open(PANEL_URL)
        print(f"Painel: {PANEL_URL}. Pressione Ctrl+C para encerrar.", flush=True)
        while all(process.poll() is None for _, process in processes):
            time.sleep(0.5)
        for label, process in processes:
            if process.poll() is not None:
                message = f"[{label}] Processo encerrado com código {process.returncode}."
                print(message, flush=True)
        return 1
    except KeyboardInterrupt:
        print("Encerrando VIGIL.AI em desenvolvimento...", flush=True)
        return 0
    except Exception as error:
        message = f"[DEV] {redact_text(error)}"
        print(message, file=sys.stderr, flush=True)
        return 1
    finally:
        for _, process in processes:
            if process.poll() is None:
                process.terminate()
        for _, process in processes:
            try:
                process.wait(timeout=5)
            except subprocess.TimeoutExpired:
                process.kill()
                process.wait(timeout=5)
        for reader in readers:
            reader.join(timeout=2)


if __name__ == "__main__":
    raise SystemExit(main())
