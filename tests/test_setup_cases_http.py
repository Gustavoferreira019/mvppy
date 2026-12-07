from http.server import ThreadingHTTPServer
import io
import json
from pathlib import Path
import threading
import time
import unittest
import zipfile
from unittest.mock import patch
from urllib.parse import urlencode
from urllib.error import HTTPError
from urllib.request import Request, urlopen
from uuid import uuid4

from recording.continuous import safe_name
from recording.retention import DAY, POLICY_VERSION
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
                page = response.read().decode("utf-8")
                self.assertIn("Revisar ocorrências", page)
                self.assertIn("<option value='checkout'>Totem</option>", page)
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
            json.dumps({"case_id": case_id, "ended_at": 123.0, "video_status": "no_video",
                        "items": [{"reasons": ["caixa_nao_observado"]}]}),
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
                self.assertIn("totem não observado", page)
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

    def test_export_preserve_and_delete_actions(self):
        base_dir = Path(__file__).resolve().parent / f"_http_lifecycle_{uuid4().hex[:8]}"
        cases_dir = base_dir / "cases"
        case_id = "C-ABCDEF123456"
        folder = cases_dir / safe_name(case_id)
        folder.mkdir(parents=True)
        metadata = {"case_id": case_id, "ended_at": time.time(), "video_status": "ready",
                    "retention_version": POLICY_VERSION}
        (folder / "caso.json").write_text(json.dumps(metadata), encoding="utf-8")
        (folder / "evidencia.mp4").write_bytes(b"video")
        server = ThreadingHTTPServer(("127.0.0.1", 0), SetupHandler)
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        try:
            with patch("setup_server.case_directory", return_value=cases_dir), patch("setup_server.ROOT", base_dir):
                url = f"http://127.0.0.1:{server.server_port}"
                with urlopen(url + "/cases", timeout=5) as response:
                    page = response.read().decode("utf-8")
                self.assertIn("Exportar caso completo", page)
                self.assertIn("Excluir ocorrência", page)
                with urlopen(url + "/cases/export?id=" + case_id, timeout=5) as response:
                    archive_bytes = response.read()
                with zipfile.ZipFile(io.BytesIO(archive_bytes)) as archive:
                    self.assertEqual(b"video", archive.read("evidencia.mp4"))
                body = urlencode({"case_id": case_id, "preserved": "1"}).encode()
                with urlopen(Request(url + "/cases/preserve", data=body, method="POST"), timeout=5):
                    pass
                self.assertTrue(json.loads((folder / "revisao.json").read_text(encoding="utf-8"))["preserved"])
                metadata["ended_at"] -= 91 * DAY
                (folder / "caso.json").write_text(json.dumps(metadata), encoding="utf-8")
                for route in ("download", "export"):
                    with self.assertRaises(HTTPError) as expired:
                        urlopen(f"{url}/cases/{route}?id={case_id}", timeout=5)
                    self.assertEqual(404, expired.exception.code)
                body = urlencode({"case_id": case_id, "confirm": case_id}).encode()
                with urlopen(Request(url + "/cases/delete", data=body, method="POST"), timeout=5):
                    pass
                self.assertFalse(folder.exists())
        finally:
            server.shutdown()
            server.server_close()
            thread.join(timeout=5)
            tests_root = Path(__file__).resolve().parent
            if not base_dir.resolve().is_relative_to(tests_root):
                raise RuntimeError("Diretório de teste fora do workspace")
            for item in sorted(base_dir.rglob("*"), key=lambda path: len(path.parts), reverse=True):
                if item.is_file():
                    item.unlink()
                else:
                    item.rmdir()
            base_dir.rmdir()
