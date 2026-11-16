"""Isolated network-video reader. Frames carry capture time and JPEG data."""

import json
import logging
import struct
import sys
import time

import cv2

from .redaction import install_log_redaction
from .source import SourceFailure, open_source, safe_release


LOGGER = logging.getLogger("vigilai.capture.worker")


def report_failure(code, error_type=""):
    """Send an allowlisted error packet over the frame protocol."""
    payload = json.dumps({"code": code, "error_type": error_type}).encode("utf-8")
    if len(payload) > 2048:
        return
    try:
        stream = sys.stdout.buffer
        stream.write((0).to_bytes(4, "big"))
        stream.write(len(payload).to_bytes(4, "big"))
        stream.write(payload)
        stream.flush()
    except (BrokenPipeError, OSError):
        pass


def main():
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s [%(name)s] %(message)s")
    install_log_redaction()
    cap = None
    source = ""
    try:
        request = json.loads(sys.stdin.buffer.readline())
        source = request["source"]
        fps = max(1.0, float(request.get("fps", 10)))
        cap, frame, _backend = open_source(
            source,
            network_open_timeout_seconds=float(request.get("open_timeout", 8)),
            network_read_timeout_seconds=float(request.get("read_timeout", 5)),
        )
        captured_at = time.time()
        next_send = 0.0
        while True:
            now = time.monotonic()
            if now >= next_send:
                ok, encoded = cv2.imencode(".jpg", frame, [cv2.IMWRITE_JPEG_QUALITY, 95])
                if not ok:
                    raise RuntimeError("Não foi possível codificar um quadro da câmera")
                data = encoded.tobytes()
                sys.stdout.buffer.write(len(data).to_bytes(4, "big"))
                sys.stdout.buffer.write(struct.pack("!d", captured_at))
                sys.stdout.buffer.write(data)
                sys.stdout.buffer.flush()
                next_send = now + 1.0 / fps
            ok, frame = cap.read()
            captured_at = time.time()
            if not ok or frame is None:
                raise SourceFailure("SOURCE_READ_FAILED", "A fonte parou de entregar quadros.")
    except BrokenPipeError:
        return 0
    except SourceFailure as error:
        report_failure(error.code)
        return 2
    except Exception as error:
        report_failure("SOURCE_WORKER_ERROR", type(error).__name__)
        return 3
    finally:
        safe_release(cap, source, "leitor isolado")


if __name__ == "__main__":
    raise SystemExit(main())
