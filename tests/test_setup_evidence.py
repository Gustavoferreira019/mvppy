import copy
from http.server import ThreadingHTTPServer
import json
import threading
import unittest
from unittest.mock import patch
from urllib.error import HTTPError
from urllib.parse import urlencode
from urllib.request import Request, urlopen

from setup_server import SetupHandler


class EvidenceSettingsHTTPTests(unittest.TestCase):
    def test_panel_shows_clip_duration_and_save_enforces_limit(self):
        saved = []
        base_config = {"capture": {"cameras": []}, "pilot": {"evidence_clip_seconds": 30}}
        def remember(config):
            saved.append(copy.deepcopy(config))
            base_config.clear()
            base_config.update(copy.deepcopy(config))
        server = ThreadingHTTPServer(("127.0.0.1", 0), SetupHandler)
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        try:
            base = f"http://127.0.0.1:{server.server_port}/"
            with patch("setup_server.load_config", side_effect=lambda: copy.deepcopy(base_config)), \
                 patch("setup_server.save_config", side_effect=remember), \
                 patch("setup_server.RTMP_MANAGER"):
                with urlopen(base, timeout=5) as response:
                    page = response.read().decode("utf-8")
                self.assertIn("id='evidenceClipSeconds'", page)
                self.assertIn("Padrão: 30 segundos (15 + 15)", page)
                self.assertIn("updateClipSplit", page)
                fields = {
                    "action": "save", "source_type": "ip",
                    "source": "rtsp://camera.local/stream", "camera_name": "Entrada",
                    "detection_classes": json.dumps(["person"]),
                    "zones_json": json.dumps([{"id": "exit", "name": "Saída", "type": "exit",
                                               "coordinates": [0, 0, 1, 1]}]),
                    "evidence_clip_seconds": "60",
                }
                with urlopen(Request(base, data=urlencode(fields).encode(), method="POST"), timeout=5):
                    pass
                self.assertEqual(60, saved[-1]["capture"]["cameras"][0]["evidence_clip_seconds"])
                with urlopen(base, timeout=5) as response:
                    edited_page = response.read().decode("utf-8")
                self.assertIn('"evidence_clip_seconds": 60', edited_page)
                fields["camera_id"] = "entrada"
                fields["evidence_clip_seconds"] = "10"
                with urlopen(Request(base, data=urlencode(fields).encode(), method="POST"), timeout=5):
                    pass
                self.assertEqual(10, saved[-1]["capture"]["cameras"][0]["evidence_clip_seconds"])
                fields["evidence_clip_seconds"] = "61"
                with self.assertRaises(HTTPError) as rejected:
                    urlopen(Request(base, data=urlencode(fields).encode(), method="POST"), timeout=5)
                self.assertEqual(400, rejected.exception.code)
                self.assertEqual(2, len(saved))
        finally:
            server.shutdown()
            server.server_close()
            thread.join(timeout=5)
