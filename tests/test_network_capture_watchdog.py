"""Exercise the isolated reader without opening a real camera or network URL."""

import base64
import io
import json
import sys
import time
import unittest
from types import SimpleNamespace
from unittest.mock import patch

import cv2
import numpy as np

from capture.capture import Capture
from capture.worker import report_failure


class NetworkCaptureWatchdogTests(unittest.TestCase):
    def test_recording_queue_keeps_intermediate_network_frames(self):
        ok, encoded = cv2.imencode(".jpg", np.zeros((16, 16, 3), dtype=np.uint8))
        self.assertTrue(ok)
        image = base64.b64encode(encoded.tobytes()).decode("ascii")
        script = (
            "import base64,struct,sys,time;"
            "sys.stdin.buffer.readline();"
            f"data=base64.b64decode('{image}');"
            "start=time.time();"
            "packets=b''.join(len(data).to_bytes(4,'big')+struct.pack('!d',start+i*0.05)+data for i in range(20));"
            "sys.stdout.buffer.write(packets);sys.stdout.buffer.flush();time.sleep(10)"
        )
        with patch.object(Capture, "_worker_command", return_value=[sys.executable, "-c", script]):
            capture = Capture("rtsp://example.invalid/live", connection={"reconnect_initial_seconds": 10})
            try:
                deadline = time.monotonic() + 5
                while capture.read()[0] < 20 and time.monotonic() < deadline:
                    time.sleep(0.01)
                frames = capture.drain_recording_frames()
                self.assertEqual(list(range(1, 21)), [item[0] for item in frames])
                self.assertEqual({1}, {item[3] for item in frames})
                self.assertEqual([round(i * 0.05, 2) for i in range(20)],
                                 [round(item[2] - frames[0][2], 2) for item in frames])
                self.assertEqual(0, capture.status()["recording_frames_dropped"])
                self.assertEqual([], capture.drain_recording_frames())
            finally:
                capture.release()

    def test_worker_reports_only_error_code_and_exception_type(self):
        output = io.BytesIO()
        with patch("capture.worker.sys.stdout", SimpleNamespace(buffer=output)):
            report_failure("SOURCE_OPEN_FAILED", "TimeoutError")
        packet = output.getvalue()
        self.assertEqual(0, int.from_bytes(packet[:4], "big"))
        size = int.from_bytes(packet[4:8], "big")
        self.assertEqual({"code": "SOURCE_OPEN_FAILED", "error_type": "TimeoutError"},
                         json.loads(packet[8:8 + size]))

    def test_worker_error_code_reaches_camera_status_without_source_url(self):
        payload = json.dumps({"code": "SOURCE_OPEN_FAILED", "error_type": ""}).encode()
        packet = (0).to_bytes(4, "big") + len(payload).to_bytes(4, "big") + payload
        encoded = base64.b64encode(packet).decode("ascii")
        script = (
            "import base64,sys;sys.stdin.buffer.readline();"
            f"sys.stdout.buffer.write(base64.b64decode('{encoded}'));"
            "sys.stdout.buffer.flush()"
        )
        with patch.object(Capture, "_worker_command", return_value=[sys.executable, "-c", script]):
            with self.assertLogs("vigilai.capture", level="WARNING") as logs:
                capture = Capture("rtsp://admin:segredo@camera.local/live", camera_name="Entrada",
                                  connection={"reconnect_initial_seconds": 10})
                try:
                    deadline = time.monotonic() + 3
                    while capture.status()["reconnect_attempt"] == 0 and time.monotonic() < deadline:
                        time.sleep(0.02)
                    status = capture.status()
                    self.assertEqual("SOURCE_OPEN_FAILED", status["error_code"])
                    self.assertEqual(1, status["reconnect_attempt"])
                finally:
                    capture.release()
            self.assertIn("camera=Entrada estado=sem_imagem codigo=SOURCE_OPEN_FAILED", "\n".join(logs.output))
            self.assertNotIn("segredo", "\n".join(logs.output))

    def test_reader_stuck_while_opening_is_killed(self):
        script = "import sys,time;sys.stdin.buffer.readline();time.sleep(60)"
        with patch.object(Capture, "_worker_command", return_value=[sys.executable, "-c", script]):
            capture = Capture("rtmp://example.invalid/live", connection={
                "network_open_timeout_seconds": 0.1,
                "network_read_timeout_seconds": 0.1,
                "reconnect_initial_seconds": 10,
            })
            try:
                deadline = time.monotonic() + 7
                while capture.status()["reconnect_attempt"] == 0 and time.monotonic() < deadline:
                    time.sleep(0.02)
                status = capture.status()
                self.assertEqual("reconnecting", status["state"])
                self.assertEqual("SOURCE_STALLED", status["error_code"])
                self.assertEqual(1, status["reconnect_attempt"])
            finally:
                capture.release()

    def test_stalled_reader_is_killed_and_capture_schedules_retry(self):
        ok, encoded = cv2.imencode(".jpg", np.zeros((16, 16, 3), dtype=np.uint8))
        self.assertTrue(ok)
        frame = base64.b64encode(encoded.tobytes()).decode("ascii")
        script = (
            "import base64,struct,sys,time;"
            "sys.stdin.buffer.readline();"
            f"data=base64.b64decode('{frame}');"
            "sys.stdout.buffer.write(len(data).to_bytes(4,'big')+struct.pack('!d',time.time())+data);"
            "sys.stdout.buffer.flush();"
            "time.sleep(60)"
        )
        with patch.object(Capture, "_worker_command", return_value=[sys.executable, "-c", script]):
            capture = Capture("rtsp://example.invalid/live", connection={
                "network_open_timeout_seconds": 0.1,
                "network_read_timeout_seconds": 0.1,
                "frame_stall_timeout_seconds": 0.2,
                "reconnect_initial_seconds": 10,
            })
            try:
                deadline = time.monotonic() + 6
                while capture.read()[0] == 0 and time.monotonic() < deadline:
                    time.sleep(0.02)
                self.assertGreater(capture.read()[0], 0, "O leitor não entregou o primeiro quadro")
                frame_id, image, captured_at = capture.read_packet()
                self.assertGreater(frame_id, 0)
                self.assertEqual((16, 16), image.shape[:2])
                self.assertLess(abs(time.time() - captured_at), 5)

                while capture.status()["reconnect_attempt"] == 0 and time.monotonic() < deadline:
                    time.sleep(0.02)
                status = capture.status()
                self.assertEqual("reconnecting", status["state"])
                self.assertEqual("SOURCE_STALLED", status["error_code"])
                self.assertEqual(1, status["reconnect_attempt"])
                self.assertGreater(status["retry_in_seconds"], 0)
            finally:
                capture.release()


if __name__ == "__main__":
    unittest.main()
