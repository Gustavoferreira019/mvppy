import os
import json
import math
import re
import struct
from collections import deque
from pathlib import Path
import subprocess
import sys
import threading
import time
import logging

import cv2
import numpy as np

from .source import SourceFailure, is_network_source, normalize_source, open_source, safe_release
from .redaction import redact_text


os.environ.setdefault("OPENCV_FFMPEG_CAPTURE_OPTIONS", "rtsp_transport;tcp")
LOGGER = logging.getLogger("vigilai.capture")


DEFAULT_CONNECTION_POLICY = {
    "network_open_timeout_seconds": 8.0,
    "network_read_timeout_seconds": 5.0,
    "frame_stall_timeout_seconds": 5.0,
    "reconnect_initial_seconds": 2.0,
    "reconnect_max_seconds": 30.0,
    "reconnect_stable_seconds": 60.0,
    "webcam_retry_seconds": 10.0,
    "network_worker_fps": 30.0,
}

MAX_FRAME_BYTES = 20 * 1024 * 1024
WORKER_FAILURE_MESSAGES = {
    "SOURCE_EMPTY": "Nenhuma fonte de vídeo foi informada.",
    "SOURCE_OPEN_FAILED": "Não foi possível abrir a fonte RTSP/RTMP.",
    "SOURCE_FRAME_FAILED": "A fonte abriu, mas não entregou imagem.",
    "SOURCE_READ_FAILED": "A fonte parou de entregar imagem.",
    "SOURCE_WORKER_ERROR": "O leitor de vídeo terminou com um erro inesperado.",
}


def _read_exact(stream, size):
    chunks = []
    remaining = size
    while remaining:
        chunk = stream.read(remaining)
        if not chunk:
            raise EOFError("O leitor de vídeo encerrou o stream")
        chunks.append(chunk)
        remaining -= len(chunk)
    return b"".join(chunks)


def _positive_number(values, key, default):
    try:
        return max(float(values.get(key, default)), 0.1)
    except (AttributeError, TypeError, ValueError):
        return float(default)


class Capture:
    """Leitura contínua de uma fonte com watchdog e reconexão escalonada."""

    def __init__(self, source, connection=None, camera_name=None):
        self.source = source
        self.camera_name = camera_name or "sem cadastro"
        self.cap = None
        self.frame = None
        self.frame_id = 0
        self._last_id = 0
        self._recording_queue = deque(maxlen=60)
        self.recording_frames_dropped = 0
        self._last_drop_log_at = 0.0
        self.running = True
        self.lock = threading.Lock()
        self._stop_event = threading.Event()
        self.read_interval = 0.0
        self.last_error = None
        self.backend = None
        self.connection_state = "connecting"
        self.connected_at = None
        self.connection_generation = 0
        self.last_frame_at = None
        self.frame_captured_at = None
        self.next_retry_at = None
        self.reconnect_attempt = 0
        self._worker_process = None
        self._worker_last_packet_at = None
        self._worker_had_frame = False
        self._retry_delay = DEFAULT_CONNECTION_POLICY["reconnect_initial_seconds"]
        self.configure_connection(connection)
        self._is_webcam = isinstance(normalize_source(source), int)
        self._is_network = is_network_source(source)
        thread_name = "capture-network" if self._is_network else "capture-local"
        self._thread = threading.Thread(target=self._reader, daemon=True, name=thread_name)
        self._thread.start()

    def configure_connection(self, connection=None):
        """Apply advanced connection values without restarting a healthy source."""
        values = connection or {}
        self.network_open_timeout_seconds = _positive_number(
            values, "network_open_timeout_seconds", DEFAULT_CONNECTION_POLICY["network_open_timeout_seconds"]
        )
        self.network_read_timeout_seconds = _positive_number(
            values, "network_read_timeout_seconds", DEFAULT_CONNECTION_POLICY["network_read_timeout_seconds"]
        )
        self.frame_stall_timeout_seconds = _positive_number(
            values, "frame_stall_timeout_seconds", DEFAULT_CONNECTION_POLICY["frame_stall_timeout_seconds"]
        )
        self.reconnect_initial_seconds = _positive_number(
            values, "reconnect_initial_seconds", DEFAULT_CONNECTION_POLICY["reconnect_initial_seconds"]
        )
        self.reconnect_max_seconds = max(
            self.reconnect_initial_seconds,
            _positive_number(values, "reconnect_max_seconds", DEFAULT_CONNECTION_POLICY["reconnect_max_seconds"]),
        )
        self.reconnect_stable_seconds = _positive_number(
            values, "reconnect_stable_seconds", DEFAULT_CONNECTION_POLICY["reconnect_stable_seconds"]
        )
        self.webcam_retry_seconds = _positive_number(
            values, "webcam_retry_seconds", DEFAULT_CONNECTION_POLICY["webcam_retry_seconds"]
        )
        # Older installations capped capture at 10 or 20 FPS. The camera's
        # actual cadence determines how many frames are delivered, up to 30.
        self.network_worker_fps = 30.0
        if self.reconnect_attempt == 0:
            self._retry_delay = self.reconnect_initial_seconds
        else:
            self._retry_delay = min(max(self._retry_delay, self.reconnect_initial_seconds), self.reconnect_max_seconds)

    def _release_capture(self):
        safe_release(self.cap, self.source, self.backend or "captura")
        self.cap = None

    def _queue_frame_locked(self, frame, encoded, captured_at):
        if len(self._recording_queue) == self._recording_queue.maxlen:
            self.recording_frames_dropped += 1
            if time.monotonic() - self._last_drop_log_at >= 60:
                LOGGER.warning("camera=%s gravação atrasada: quadros descartados=%d",
                               self.camera_name, self.recording_frames_dropped)
                self._last_drop_log_at = time.monotonic()
        payload = encoded if encoded is not None else frame.copy()
        self._recording_queue.append((self.frame_id, payload, captured_at, self.connection_generation))

    def _mark_connected(self, first_frame, encoded=None, captured_at=None):
        now = time.monotonic()
        attempts = self.reconnect_attempt
        with self.lock:
            self._recording_queue.clear()
            self.frame = first_frame
            self.frame_id += 1
            self.connection_state = "connected"
            self.connected_at = now
            self.connection_generation += 1
            self.last_frame_at = now
            self.frame_captured_at = captured_at if captured_at is not None else time.time()
            self._queue_frame_locked(first_frame, encoded, self.frame_captured_at)
            self.next_retry_at = None
            self.last_error = None
        LOGGER.info("camera=%s estado=conectada tentativas_anteriores=%d",
                    self.camera_name, attempts)

    def _reset_backoff_if_stable(self, now):
        if self.connected_at is not None and now - self.connected_at >= self.reconnect_stable_seconds:
            self.reconnect_attempt = 0
            self._retry_delay = self.reconnect_initial_seconds

    def _record_frame(self, frame, encoded=None, captured_at=None):
        now = time.monotonic()
        with self.lock:
            self.frame = frame
            self.frame_id += 1
            self.last_frame_at = now
            self.frame_captured_at = captured_at if captured_at is not None else time.time()
            self._queue_frame_locked(frame, encoded, self.frame_captured_at)
            self.connection_state = "connected"
        self._reset_backoff_if_stable(now)

    def _schedule_retry(self, error):
        now = time.monotonic()
        stable = self.connected_at is not None and now - self.connected_at >= self.reconnect_stable_seconds
        if stable:
            self.reconnect_attempt = 0
            self._retry_delay = self.reconnect_initial_seconds

        if self._is_webcam:
            delay = self.webcam_retry_seconds
        else:
            delay = self._retry_delay
            self._retry_delay = min(self.reconnect_max_seconds, self._retry_delay * 2)

        self.reconnect_attempt += 1
        with self.lock:
            self.last_error = error
            self.connection_state = "reconnecting"
            self.connected_at = None
            self.next_retry_at = now + delay
        code = error.code if isinstance(error, SourceFailure) else "CAPTURE_UNEXPECTED_ERROR"
        LOGGER.warning("camera=%s estado=sem_imagem codigo=%s tentativa=%d retry_s=%.1f",
                       self.camera_name, code, self.reconnect_attempt, delay)
        return not self._stop_event.wait(delay)

    def _reader(self):
        if self._is_network:
            self._reader_network()
            return
        while self.running and not self._stop_event.is_set():
            if self.cap is None or not self.cap.isOpened():
                try:
                    self.cap, first_frame, self.backend = open_source(
                        self.source,
                        network_open_timeout_seconds=self.network_open_timeout_seconds,
                        network_read_timeout_seconds=self.network_read_timeout_seconds,
                    )
                    self._mark_connected(first_frame)
                except SourceFailure as error:
                    self._release_capture()
                    if not self._schedule_retry(error):
                        break
                    continue
                except Exception as error:
                    LOGGER.exception("Erro inesperado ao abrir a fonte %r", self.source)
                    self._release_capture()
                    if not self._schedule_retry(error):
                        break
                    continue

                # Arquivos devem ser lidos no ritmo original; câmeras ao vivo
                # já bloqueiam em read() até o próximo quadro.
                source_text = str(self.source).lower()
                if isinstance(self.source, str) and not is_network_source(source_text):
                    try:
                        fps = self.cap.get(cv2.CAP_PROP_FPS)
                        self.read_interval = 1.0 / fps if fps and fps > 1 else 0.0
                    except cv2.error:
                        self.read_interval = 0.0

            try:
                ok, frame = self.cap.read()
            except cv2.error as error:
                LOGGER.exception("OpenCV falhou ao ler a fonte %r", self.source)
                ok, frame = False, None
            except Exception as error:
                LOGGER.exception("Erro inesperado ao ler a fonte %r", self.source)
                ok, frame = False, None

            if not ok or frame is None:
                error = SourceFailure(
                    "WEBCAM_READ_FAILED" if self._is_webcam else "SOURCE_READ_FAILED",
                    "A webcam parou de entregar quadros." if self._is_webcam else "A fonte parou de entregar quadros.",
                )
                self._release_capture()
                if not self._schedule_retry(error):
                    break
                continue

            self._record_frame(frame)
            if self.read_interval:
                self._stop_event.wait(self.read_interval)

    @staticmethod
    def _worker_command():
        if getattr(sys, "frozen", False):
            return [sys.executable, "--capture-worker"]
        return [sys.executable, str(Path(__file__).resolve().parents[1] / "app.py"), "--capture-worker"]

    def _watch_network_worker(self, process, done):
        while not done.wait(0.25) and not self._stop_event.is_set() and process.poll() is None:
            with self.lock:
                last_packet = self._worker_last_packet_at
                had_frame = self._worker_had_frame
            if last_packet is None:
                continue
            limit = (
                max(self.frame_stall_timeout_seconds, self.network_read_timeout_seconds) + 1.0
                if had_frame else
                2 * (self.network_open_timeout_seconds + self.network_read_timeout_seconds) + 3.0
            )
            if time.monotonic() - last_packet <= limit:
                continue
            with self.lock:
                self.last_error = SourceFailure(
                    "SOURCE_STALLED", "A fonte de rede parou de responder ao leitor isolado."
                )
                self.connection_state = "stalled"
            LOGGER.debug("camera=%s leitor travou após %.1f s; encerrando processo isolado",
                         self.camera_name, limit)
            try:
                process.kill()
            except OSError:
                pass
            return

    def _reader_network(self):
        while self.running and not self._stop_event.is_set():
            process = None
            done = threading.Event()
            error = None
            try:
                process = subprocess.Popen(
                    self._worker_command(), stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                    stderr=subprocess.DEVNULL, bufsize=0,
                    creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
                )
                with self.lock:
                    self._worker_process = process
                    self._worker_last_packet_at = time.monotonic()
                    self._worker_had_frame = False
                    self.connection_state = "connecting"
                request = {
                    "source": self.source,
                    "open_timeout": self.network_open_timeout_seconds,
                    "read_timeout": self.network_read_timeout_seconds,
                    "fps": self.network_worker_fps,
                }
                process.stdin.write((json.dumps(request) + "\n").encode("utf-8"))
                process.stdin.close()
                watcher = threading.Thread(
                    target=self._watch_network_worker, args=(process, done), daemon=True,
                    name="capture-network-watchdog",
                )
                watcher.start()
                while self.running and not self._stop_event.is_set():
                    size = int.from_bytes(_read_exact(process.stdout, 4), "big")
                    if size == 0:
                        failure_size = int.from_bytes(_read_exact(process.stdout, 4), "big")
                        if failure_size < 1 or failure_size > 2048:
                            raise ValueError("Pacote de erro do leitor inválido")
                        report = json.loads(_read_exact(process.stdout, failure_size))
                        code = str(report.get("code", ""))
                        if not re.fullmatch(r"[A-Z][A-Z0-9_]{1,47}", code):
                            raise ValueError("Código de erro do leitor inválido")
                        error_type = str(report.get("error_type", ""))
                        if code not in WORKER_FAILURE_MESSAGES:
                            raise ValueError("Código de erro do leitor desconhecido")
                        if error_type and re.fullmatch(r"[A-Za-z][A-Za-z0-9_]{0,79}", error_type):
                            LOGGER.error("Câmera %s: erro interno no leitor: %s", self.camera_name, error_type)
                        raise SourceFailure(code, WORKER_FAILURE_MESSAGES[code])
                    if size < 1 or size > MAX_FRAME_BYTES:
                        raise ValueError("Quadro recebido com tamanho inválido")
                    captured_at = struct.unpack("!d", _read_exact(process.stdout, 8))[0]
                    if not math.isfinite(captured_at) or captured_at <= 0:
                        raise ValueError("Horario do quadro invalido")
                    data = _read_exact(process.stdout, size)
                    frame = cv2.imdecode(np.frombuffer(data, dtype=np.uint8), cv2.IMREAD_COLOR)
                    if frame is None:
                        raise ValueError("O leitor enviou um quadro inválido")
                    with self.lock:
                        self._worker_last_packet_at = time.monotonic()
                        self._worker_had_frame = True
                    if self.connection_state != "connected":
                        self._mark_connected(frame, encoded=data, captured_at=captured_at)
                    else:
                        self._record_frame(frame, encoded=data, captured_at=captured_at)
            except SourceFailure as failure:
                error = failure
            except (EOFError, OSError, ValueError) as failure:
                error = SourceFailure("SOURCE_WORKER_FAILED", "Leitor isolado da fonte encerrou ou falhou.")
                if getattr(self.last_error, "code", None) != "SOURCE_STALLED":
                    LOGGER.warning("camera=%s codigo=SOURCE_WORKER_FAILED erro=%s",
                                   self.camera_name, type(failure).__name__)
            except Exception:
                error = SourceFailure("SOURCE_WORKER_FAILED", "Leitor isolado da fonte falhou.")
                LOGGER.exception("Falha inesperada no leitor isolado da fonte")
            finally:
                done.set()
                if process is not None:
                    if process.poll() is None:
                        try:
                            process.kill()
                        except OSError:
                            pass
                    try:
                        process.wait(timeout=2)
                    except subprocess.TimeoutExpired:
                        LOGGER.warning("Leitor de rede não encerrou após solicitação de término")
                    if process.stdout is not None:
                        process.stdout.close()
                with self.lock:
                    if self._worker_process is process:
                        self._worker_process = None
            if self._stop_event.is_set():
                break
            with self.lock:
                stalled_error = self.last_error if getattr(self.last_error, "code", None) == "SOURCE_STALLED" else None
            if not self._schedule_retry(stalled_error or error or SourceFailure(
                "SOURCE_WORKER_FAILED", "O leitor da fonte encerrou sem entregar quadros."
            )):
                break

    def status(self):
        """Return a serializable health snapshot for the panel and logs."""
        now = time.monotonic()
        with self.lock:
            state = self.connection_state
            if state == "connected" and self.last_frame_at is not None:
                if now - self.last_frame_at > self.frame_stall_timeout_seconds:
                    state = "stalled"
            retry_in = max(0.0, self.next_retry_at - now) if self.next_retry_at else None
            error = self.last_error
            return {
                "state": state,
                "connection_generation": self.connection_generation,
                "reconnect_attempt": self.reconnect_attempt,
                "retry_in_seconds": round(retry_in, 1) if retry_in is not None else None,
                "last_frame_age_seconds": round(now - self.last_frame_at, 1) if self.last_frame_at else None,
                "recording_queue_frames": len(self._recording_queue),
                "recording_frames_dropped": self.recording_frames_dropped,
                "error_code": getattr(error, "code", type(error).__name__) if error else None,
                "error_message": redact_text(error) if error else None,
            }

    def read(self):
        """Retorna (frame_id, frame) mais recente, ou (0, None)."""
        frame_id, frame, _ = self.read_packet()
        return frame_id, frame

    def read_packet(self):
        """Return the latest frame with its acquisition time atomically."""
        with self.lock:
            if self.frame is None:
                return 0, None, None
            return self.frame_id, self.frame.copy(), self.frame_captured_at

    def drain_recording_frames(self):
        """Return all queued frames in capture order, not only the latest one."""
        with self.lock:
            pending = list(self._recording_queue)
            self._recording_queue.clear()
        frames = []
        for frame_id, payload, captured_at, generation in pending:
            if isinstance(payload, bytes):
                frame = cv2.imdecode(np.frombuffer(payload, dtype=np.uint8), cv2.IMREAD_COLOR)
                if frame is None:
                    LOGGER.warning("camera=%s quadro de gravação inválido: id=%d", self.camera_name, frame_id)
                    continue
            else:
                frame = payload
            frames.append((frame_id, frame, captured_at, generation))
        return frames

    def __iter__(self):
        return self

    def __next__(self):
        while self.running:
            frame_id, frame = self.read()
            if frame is not None and frame_id != self._last_id:
                self._last_id = frame_id
                return frame
            self._stop_event.wait(0.01)
        raise StopIteration

    def release(self):
        self.running = False
        self._stop_event.set()
        with self.lock:
            process = self._worker_process
        if process is not None and process.poll() is None:
            try:
                process.kill()
            except OSError:
                pass
        self._release_capture()
