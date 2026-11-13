import unittest
from http.server import ThreadingHTTPServer
import threading
from unittest.mock import patch
from urllib.error import HTTPError
from urllib.parse import urlencode
from urllib.request import Request, urlopen

from capture.redaction import redact_text
from capture.source import SourceFailure
from setup_server import SetupHandler, valid_rtmp_url


class SetupSecurityTests(unittest.TestCase):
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
