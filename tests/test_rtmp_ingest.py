import unittest
import copy
import json
import threading
from http.server import ThreadingHTTPServer
from pathlib import Path
from unittest.mock import patch
from urllib.error import HTTPError
from urllib.parse import urlencode
from urllib.request import Request, urlopen

from integrations.rtmp_ingest import RtmpIngestManager, build_receiver_config, read_url
from scripts.prepare_rtmp_ingest import build_config
from setup_server import SetupHandler


class RtmpIngestConfigTests(unittest.TestCase):
    def test_managed_receiver_separates_channels_and_limits_read_to_localhost(self):
        keys = {"a" * 48, "b" * 48}
        config = build_receiver_config(keys)
        self.assertEqual({f"live/{key}" for key in keys}, set(config["paths"]))
        self.assertEqual(4, sum(len(user["permissions"]) for user in config["authInternalUsers"] if
                                user["permissions"][0]["action"] in {"publish", "read"}))
        for user in config["authInternalUsers"]:
            permission = user["permissions"][0]
            if permission["action"] == "read":
                self.assertEqual(["127.0.0.1", "::1"], user["ips"])
        self.assertFalse(config["rtsp"])
        self.assertEqual("rtmp://127.0.0.1:1935/live/" + "a" * 48, read_url("a" * 48))

    def test_failed_reservation_does_not_leave_a_pending_channel(self):
        root = Path(__file__).resolve().parents[1]
        manager = RtmpIngestManager(root, root / "mediamtx.exe", lambda: set())
        with patch.object(manager, "available", return_value=True), \
             patch.object(manager, "_refresh_locked", side_effect=OSError("disk full")):
            with self.assertRaises(OSError):
                manager.reserve()
        self.assertEqual({}, manager._pending)

    def test_receiver_uses_saved_channels_after_restart(self):
        root = Path(__file__).resolve().parents[1]
        key = "c" * 48
        manager = RtmpIngestManager(root, root / "missing.exe", lambda: {key})
        written = []
        with patch("pathlib.Path.mkdir"), patch("pathlib.Path.write_text", side_effect=lambda text, **_: written.append(text)), \
             patch("integrations.rtmp_ingest.os.replace"):
            manager.refresh()
        self.assertIn(f"live/{key}", written[0])
        self.assertFalse(manager.running())
        self.assertIn("indisponível", manager.error)

    def test_enrollment_requires_a_verified_stream_before_save(self):
        key = "d" * 48
        saved = []
        server = ThreadingHTTPServer(("127.0.0.1", 0), SetupHandler)
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        fields = {
            "action": "save", "source_type": "rtmp_push", "rtmp_key": key,
            "source": read_url(key), "camera_name": "Caixa",
            "detection_classes": json.dumps(["person"]),
            "zones_json": json.dumps([{"id": "main", "name": "Caixa", "type": "checkout",
                                       "coordinates": [0, 0, 1, 1]}]),
            "before": "10", "after": "5",
        }
        request = Request(f"http://127.0.0.1:{server.server_port}/",
                          data=urlencode(fields).encode(), method="POST")
        try:
            with patch("setup_server.load_config", side_effect=lambda: copy.deepcopy({"capture": {"cameras": []}})), \
                 patch("setup_server.save_config", side_effect=lambda value: saved.append(copy.deepcopy(value))), \
                 patch("setup_server.RTMP_MANAGER") as manager:
                manager.verified.return_value = False
                with self.assertRaises(HTTPError) as rejected:
                    urlopen(request, timeout=5)
                self.assertEqual(409, rejected.exception.code)
                self.assertEqual([], saved)
                manager.verified.return_value = True
                with urlopen(request, timeout=5) as response:
                    self.assertEqual(200, response.status)
                self.assertEqual(key, saved[0]["capture"]["cameras"][0]["rtmp_key"])
                self.assertEqual(read_url(key), saved[0]["capture"]["cameras"][0]["source"])
                manager.commit.assert_called_once_with(key)
        finally:
            server.shutdown()
            server.server_close()
            thread.join(timeout=5)

    def test_publish_is_limited_to_secret_path_and_read_to_local_host(self):
        key = "a" * 48
        config = build_config(key, ["127.0.0.1", "::1"])
        path = f"live/{key}"
        self.assertEqual({path: {"source": "publisher"}}, config["paths"])
        publish, read = config["authInternalUsers"]
        self.assertEqual([{"action": "publish", "path": path}], publish["permissions"])
        self.assertEqual([{"action": "read", "path": path}], read["permissions"])
        self.assertEqual(["127.0.0.1", "::1"], read["ips"])

    def test_short_or_invalid_keys_are_rejected(self):
        for key in ("abc", "z" * 48, "a" * 47 + "/"):
            with self.assertRaises(ValueError):
                build_config(key, ["127.0.0.1"])


if __name__ == "__main__":
    unittest.main()
