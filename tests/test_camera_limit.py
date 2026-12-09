import copy
import json
import os
from pathlib import Path
import shutil
import threading
from http.server import ThreadingHTTPServer
import unittest
from unittest.mock import patch
from urllib.error import HTTPError
from urllib.parse import urlencode
from urllib.request import Request, urlopen
from uuid import uuid4

import licensing
from scripts.build_release import build_metadata, parser
from setup_server import SetupHandler


class CameraLimitTests(unittest.TestCase):
    def setUp(self):
        self.root = Path(__file__).parent / f"_licenca_{uuid4().hex}"
        self.root.mkdir()
        self.addCleanup(shutil.rmtree, self.root, ignore_errors=True)

    def version(self, content):
        path = self.root / "VERSION.json"
        path.write_text(content if isinstance(content, str) else json.dumps(content), encoding="utf-8")
        return path

    def test_reads_the_limit_recorded_by_the_build(self):
        self.assertEqual(8, licensing.camera_limit(self.version({"version": "x", "camera_limit": 8})))

    def test_missing_or_invalid_limit_falls_back_to_four(self):
        for content in ({"version": "x"}, {"camera_limit": 0}, {"camera_limit": "muitas"},
                        {"camera_limit": 500}, "não é json", "[]"):
            self.assertEqual(4, licensing.camera_limit(self.version(content)), content)
        self.assertEqual(4, licensing.camera_limit(self.root / "inexistente.json"))

    def test_development_override_only_from_source(self):
        with patch.dict(os.environ, {licensing.DEVELOPMENT_ENV: "6"}):
            self.assertEqual(6, licensing.camera_limit())
            # The installed program ignores the variable and reads VERSION.json.
            self.assertEqual(4, licensing.camera_limit(self.version({"version": "x"})))

    def test_build_records_the_plan(self):
        self.assertEqual(4, parser().parse_args(["--name", "alpha-0.5.0"]).cameras)
        self.assertEqual(6, parser().parse_args(["--name", "alpha-0.5.0", "--cameras", "6"]).cameras)
        with patch("sys.stderr"), self.assertRaises(SystemExit):
            parser().parse_args(["--name", "alpha-0.5.0", "--cameras", "0"])
        with patch("scripts.build_release.git_output", return_value=""):
            self.assertEqual(6, build_metadata("alpha-0.5.0", 6)["camera_limit"])


def camera(index, enabled=True):
    return {"id": f"cam{index}", "name": f"Câmera {index}", "source": f"rtsp://10.0.0.{index}/stream",
            "enabled": enabled}


class PanelCameraLimitTests(unittest.TestCase):
    def setUp(self):
        self.server = ThreadingHTTPServer(("127.0.0.1", 0), SetupHandler)
        thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        thread.start()
        self.addCleanup(thread.join, 5)
        self.addCleanup(self.server.server_close)
        self.addCleanup(self.server.shutdown)

    def save(self, cameras, name, camera_id=""):
        fields = {
            "action": "save", "source_type": "ip", "source": "rtsp://10.0.0.99/stream",
            "camera_name": name, "camera_id": camera_id,
            "detection_classes": json.dumps(["person"]),
            "zones_json": json.dumps([{"id": "main", "name": "Loja", "type": "interest",
                                       "coordinates": [0, 0, 1, 1]}]),
            "before": "10", "after": "5",
        }
        saved = []
        request = Request(f"http://127.0.0.1:{self.server.server_port}/",
                          data=urlencode(fields).encode(), method="POST")
        with patch("setup_server.load_config", side_effect=lambda: copy.deepcopy({"capture": {"cameras": cameras}})), \
             patch("setup_server.save_config", side_effect=lambda value: saved.append(copy.deepcopy(value))), \
             patch("setup_server.camera_limit", return_value=4), patch("setup_server.RTMP_MANAGER"):
            try:
                with urlopen(request, timeout=5) as response:
                    return response.status, saved, ""
            except HTTPError as error:
                return error.code, saved, error.read().decode("utf-8")

    def test_fifth_active_camera_is_refused(self):
        status, saved, message = self.save([camera(i) for i in range(1, 5)], "Câmera nova")
        self.assertEqual(409, status)
        self.assertEqual([], saved)
        self.assertIn("até 4 câmeras", message)

    def test_disabled_cameras_do_not_count(self):
        cameras = [camera(1), camera(2), camera(3), camera(4, enabled=False)]
        status, saved, _ = self.save(cameras, "Câmera nova")
        self.assertEqual(200, status)
        self.assertEqual(5, len(saved[0]["capture"]["cameras"]))

    def test_editing_a_camera_at_the_limit_is_allowed(self):
        status, saved, _ = self.save([camera(i) for i in range(1, 5)], "Câmera 2", "cam2")
        self.assertEqual(200, status)
        self.assertEqual(4, len(saved[0]["capture"]["cameras"]))


if __name__ == "__main__":
    unittest.main()
