from http.server import ThreadingHTTPServer
import json
from pathlib import Path
import threading
import unittest
from unittest.mock import patch
from urllib.parse import urlencode
from urllib.request import Request, urlopen
from uuid import uuid4

from recording.continuous import safe_name
from setup_server import SetupHandler


class SetupCasesHTTPTests(unittest.TestCase):
    def test_case_page_and_navigation_are_served(self):
        server = ThreadingHTTPServer(("127.0.0.1", 0), SetupHandler)
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        try:
            base = f"http://127.0.0.1:{server.server_port}"
            with urlopen(base + "/cases", timeout=5) as response:
                self.assertEqual(200, response.status)
                self.assertIn("Ocorrências para revisão", response.read().decode("utf-8"))
            with urlopen(base + "/", timeout=5) as response:
                self.assertIn("Revisar ocorrências", response.read().decode("utf-8"))
        finally:
            server.shutdown()
            server.server_close()
            thread.join(timeout=5)

    def test_review_post_appears_in_case_page(self):
        root = Path(__file__).resolve().parent / f"_http_{uuid4().hex[:8]}"
        root.mkdir()
        case_id = "C-123456789ABC"
        folder = root / safe_name(case_id)
        folder.mkdir()
        (folder / "caso.json").write_text(
            json.dumps({"case_id": case_id, "ended_at": 123.0, "video_status": "no_video"}),
            encoding="utf-8",
        )
        server = ThreadingHTTPServer(("127.0.0.1", 0), SetupHandler)
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        try:
            with patch("setup_server.case_directory", return_value=root):
                url = f"http://127.0.0.1:{server.server_port}/cases/review"
                body = urlencode({"case_id": case_id, "decision": "false_alarm", "note": "Item devolvido"}).encode()
                with urlopen(Request(url, data=body, method="POST"), timeout=5) as response:
                    page = response.read().decode("utf-8")
                self.assertIn("Alarme falso", page)
                review = json.loads((folder / "revisao.json").read_text(encoding="utf-8"))
                self.assertEqual("false_alarm", review["decision"])
        finally:
            server.shutdown()
            server.server_close()
            thread.join(timeout=5)
            for child in folder.iterdir():
                child.unlink()
            folder.rmdir()
            root.rmdir()
