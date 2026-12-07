import unittest
from http.server import ThreadingHTTPServer
import json
import os
from pathlib import Path
import threading
import time
from unittest.mock import patch
from urllib.error import HTTPError
from urllib.parse import urlencode
from urllib.request import Request, urlopen
from uuid import uuid4

from capture.redaction import redact_text
from capture.source import SourceFailure
from runtime_paths import live_frame_path
from setup_server import SetupHandler, valid_rtmp_url


class SetupSecurityTests(unittest.TestCase):
    def test_door_directions_can_be_saved_and_edited_but_cannot_both_be_skipped(self):
        camera = {"id": "cam1", "name": "Entrada", "source": "rtsp://camera.local/stream"}
        config = {"capture": {"cameras": [camera]}}
        server = ThreadingHTTPServer(("127.0.0.1", 0), SetupHandler)
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        entrance = {"coordinates": [.1, .1, .9, .9], "arrow": [.2, .5, .8, .5]}
        exit = {"coordinates": [.1, .1, .9, .9], "arrow": [.8, .5, .2, .5]}
        base = f"http://127.0.0.1:{server.server_port}"

        def save_door(directions):
            fields = {
                "action": "save", "camera_id": "cam1", "camera_name": "Entrada",
                "source": camera["source"], "source_type": "ip",
                "detection_classes": '["person"]',
                "zones_json": json.dumps([{"id": "door1", "type": "door", "name": "Principal",
                                           "directions": directions}]),
            }
            with urlopen(Request(base + "/", data=urlencode(fields).encode()), timeout=5) as response:
                self.assertEqual(200, response.status)

        try:
            with patch("setup_server.load_config", return_value=config), \
                    patch("setup_server.save_config") as save, patch("setup_server.RTMP_MANAGER"):
                save_door({"entrance": entrance, "exit": exit})
                self.assertEqual({"entrance": entrance, "exit": exit},
                                 config["capture"]["cameras"][0]["zones"][0]["directions"])
                save_door({"exit": exit})
                self.assertEqual({"exit": exit}, config["capture"]["cameras"][0]["zones"][0]["directions"])
                for invalid in ({}, {"entrance": entrance, "exit": entrance}):
                    with self.assertRaises(HTTPError) as failure:
                        save_door(invalid)
                    self.assertEqual(400, failure.exception.code)
                self.assertEqual(2, save.call_count)
        finally:
            server.shutdown()
            server.server_close()
            thread.join(timeout=5)

    def test_monitor_switches_between_live_frames_and_rejects_stale_images(self):
        directory = Path(__file__).parent / f"_live_{uuid4().hex[:8]}"
        directory.mkdir()
        marked = live_frame_path(directory, "Entrada")
        clean = live_frame_path(directory, "Entrada", markings=False)
        marked.write_bytes(b"marked")
        clean.write_bytes(b"clean")
        server = ThreadingHTTPServer(("127.0.0.1", 0), SetupHandler)
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        camera = {"id": "cam1", "name": "Entrada", "source": "rtsp://user:secret@camera/stream"}
        state = {"cameras": ["Entrada"], "capture_states": {"Entrada": {"state": "connected"}}}
        try:
            base = f"http://127.0.0.1:{server.server_port}"
            with patch("setup_server.load_config", return_value={"capture": {"cameras": [camera]}}), \
                    patch("setup_server.runtime_status", return_value=state), \
                    patch("setup_server.RUNTIME_PREVIEW_DIR", directory):
                with urlopen(base + "/monitor?camera_id=cam1", timeout=5) as response:
                    page = response.read().decode("utf-8")
                self.assertIn("Mostrar marcações", page)
                self.assertNotIn(camera["source"], page)
                for toggle, expected in (("1", b"marked"), ("0", b"clean"), ("1", b"marked")):
                    with urlopen(base + f"/monitor/frame?camera_id=cam1&markings={toggle}", timeout=5) as response:
                        self.assertEqual(expected, response.read())
                        self.assertEqual("no-store", response.headers["Cache-Control"])
                expired = time.time() - 10
                os.utime(clean, (expired, expired))
                with self.assertRaises(HTTPError) as unavailable:
                    urlopen(base + "/monitor/frame?camera_id=cam1&markings=0", timeout=5)
                self.assertEqual(503, unavailable.exception.code)
                with self.assertRaises(HTTPError) as unknown:
                    urlopen(base + "/monitor/frame?camera_id=unknown", timeout=5)
                self.assertEqual(404, unknown.exception.code)
        finally:
            server.shutdown()
            server.server_close()
            thread.join(timeout=5)
            marked.unlink()
            clean.unlink()
            directory.rmdir()

    def test_rtmp_url_requires_server_and_stream_path(self):
        self.assertTrue(valid_rtmp_url("rtmp://video.local/live/cam"))
        self.assertTrue(valid_rtmp_url("rtmps://video.local/live/cam"))
        for url in ("rtmp://", "rtmp://video.local", "rtmp://video.local/", "rtmp://video.local:abc/live/cam", "rtsp://video.local/live/cam"):
            self.assertFalse(valid_rtmp_url(url))

    def test_network_credentials_are_redacted_from_diagnostics(self):
        message = "Falha em rtmp://admin:segredo@10.0.0.9/live?token=abc password=segredo"
        sanitized = redact_text(message)
        self.assertNotIn("segredo", sanitized)
        self.assertNotIn("abc", sanitized)
        self.assertNotIn("admin", sanitized)
        self.assertEqual("host=<ip-oculto>", redact_text("host=10.0.0.9"))

    def test_sensitive_browser_requests_use_post_and_stream_identifier(self):
        handler = SetupHandler.__new__(SetupHandler)
        handler.path = "/"
        pages = []
        handler._respond = lambda page, *args, **kwargs: pages.append(page)
        handler.do_GET()
        page = pages[0]
        self.assertIn("href='/favicon.svg'", page)
        self.assertIn("fetch('/test',{method:'POST'", page)
        self.assertIn("value='rtmp'>Stream RTMP/RTMPS", page)
        self.assertIn("value='ip'>Câmera de rede (RTSP)", page)
        self.assertIn("value='rtmp_push'>Câmera que envia RTMP", page)
        self.assertIn("id='createRtmpChannelButton'", page)
        self.assertNotIn("id='createRtmpChannel'", page)
        self.assertNotIn("value='webcam'", page)
        self.assertNotIn("/webcams", page)
        self.assertNotIn("ONVIF", page)
        self.assertIn("'/stream?camera_id='", page)
        self.assertNotIn("'/stream?source='", page)
        self.assertNotIn("fetch('/test?", page)
        self.assertNotIn("{default_evidence_clip}", page)

    def test_favicon_is_served_as_svg(self):
        server = ThreadingHTTPServer(("127.0.0.1", 0), SetupHandler)
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        try:
            with urlopen(f"http://127.0.0.1:{server.server_port}/favicon.svg", timeout=5) as response:
                self.assertEqual("image/svg+xml", response.headers.get_content_type())
                self.assertIn(b"<svg", response.read())
        finally:
            server.shutdown()
            server.server_close()
            thread.join(timeout=5)

    def test_test_endpoint_accepts_post_and_rejects_get(self):
        server = ThreadingHTTPServer(("127.0.0.1", 0), SetupHandler)
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        try:
            url = f"http://127.0.0.1:{server.server_port}/test"
            body = urlencode({"type": "ip", "source": "rtsp://video.local/live/cam", "name": "Teste"}).encode()
            with patch("setup_server.load_config", return_value={"capture": {"cameras": []}}), \
                 patch("setup_server.safe_probe_source", return_value=(True, 640, 480, None)):
                with urlopen(Request(url, data=body, method="POST"), timeout=5) as response:
                    self.assertEqual(200, response.status)
                    self.assertTrue(response.headers.get("X-Vigil-Preview-Token"))
                with self.assertRaises(HTTPError) as error:
                    urlopen(url + "?source=rtsp://video.local/live/cam", timeout=5)
                self.assertEqual(405, error.exception.code)
        finally:
            server.shutdown()
            server.server_close()
            thread.join(timeout=5)

    def test_failed_rtsp_probe_logs_only_allowlisted_camera_details(self):
        server = ThreadingHTTPServer(("127.0.0.1", 0), SetupHandler)
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        try:
            source = "rtsp://admin:segredo@10.0.0.9/live"
            body = urlencode({"type": "ip", "source": source, "name": "Entrada"}).encode()
            failure = SourceFailure("SOURCE_OPEN_FAILED", "Fonte indisponível", "senha=segredo")
            with patch("setup_server.load_config", return_value={"capture": {"cameras": []}}), \
                 patch("setup_server.safe_probe_source", return_value=(False, 0, 0, failure)), \
                 self.assertLogs("vigilai.setup", level="WARNING") as captured:
                with self.assertRaises(HTTPError):
                    urlopen(Request(f"http://127.0.0.1:{server.server_port}/test",
                                    data=body, method="POST"), timeout=5)
            log = "\n".join(captured.output)
            self.assertIn("camera=Entrada operacao=testar_fonte tipo=ip codigo=SOURCE_OPEN_FAILED", log)
            self.assertNotIn("segredo", log)
            self.assertNotIn("10.0.0.9", log)
        finally:
            server.shutdown()
            server.server_close()
            thread.join(timeout=5)

    def test_webcam_source_is_rejected_before_probe(self):
        server = ThreadingHTTPServer(("127.0.0.1", 0), SetupHandler)
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        try:
            url = f"http://127.0.0.1:{server.server_port}/test"
            body = urlencode({"type": "webcam", "source": "0", "name": "Teste"}).encode()
            with patch("setup_server.load_config", return_value={"capture": {"cameras": []}}), \
                 patch("setup_server.safe_probe_source") as probe:
                with self.assertRaises(HTTPError) as error:
                    urlopen(Request(url, data=body, method="POST"), timeout=5)
                self.assertEqual(400, error.exception.code)
                probe.assert_not_called()
        finally:
            server.shutdown()
            server.server_close()
            thread.join(timeout=5)

    def test_rtmp_url_uses_post_and_is_tested_as_a_network_source(self):
        server = ThreadingHTTPServer(("127.0.0.1", 0), SetupHandler)
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        try:
            url = f"http://127.0.0.1:{server.server_port}/test"
            source = "rtmp://127.0.0.1:1935/live/cam1"
            body = urlencode({"type": "rtmp", "source": source, "name": "Cam1"}).encode()
            with patch("setup_server.load_config", return_value={"capture": {"cameras": []}}), \
                 patch("setup_server.safe_probe_source", return_value=(True, 640, 480, None)) as probe:
                with urlopen(Request(url, data=body, method="POST"), timeout=5) as response:
                    self.assertEqual(200, response.status)
                probe.assert_called_once_with(source, log_failure=False)
        finally:
            server.shutdown()
            server.server_close()
            thread.join(timeout=5)


if __name__ == "__main__":
    unittest.main()
