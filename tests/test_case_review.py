import json
from pathlib import Path
import unittest
from uuid import uuid4

from recording.continuous import safe_name
from recording.review import case_directory, case_path, list_cases, review_case


class CaseReviewTests(unittest.TestCase):
    def setUp(self):
        self.root = Path(__file__).resolve().parent / f"_review_{uuid4().hex[:8]}"
        self.root.mkdir()
        self.addCleanup(self._cleanup)
        self.case_id = "C-123456789ABC"
        self.directory = self.root / "cases"
        self.case_dir = self.directory / safe_name(self.case_id)
        self.case_dir.mkdir(parents=True)
        (self.case_dir / "caso.json").write_text(
            json.dumps({"case_id": self.case_id, "ended_at": 123.0, "video_status": "processing"}),
            encoding="utf-8",
        )

    def _cleanup(self):
        tests_root = Path(__file__).resolve().parent
        if not self.root.resolve().is_relative_to(tests_root):
            raise RuntimeError("Diretório fora dos testes")
        for path in sorted(self.root.rglob("*"), key=lambda value: len(value.parts), reverse=True):
            if path.is_file():
                path.unlink()
            else:
                path.rmdir()
        self.root.rmdir()

    def test_review_is_separate_from_generated_case_and_persists(self):
        review_case(self.directory, self.case_id, "false_alarm", "Item devolvido")
        self.assertNotIn("review", json.loads((self.case_dir / "caso.json").read_text(encoding="utf-8")))
        listed = list_cases(self.directory)
        self.assertEqual(listed[0]["review"]["decision"], "false_alarm")
        self.assertEqual(listed[0]["review"]["note"], "Item devolvido")

    def test_rejects_path_traversal_and_invalid_decision(self):
        with self.assertRaises(ValueError):
            case_path(self.directory, "../../config/config.yaml")
        with self.assertRaises(ValueError):
            review_case(self.directory, self.case_id, "confirmed_crime", "")

    def test_telegram_decision_is_single_and_panel_correction_keeps_history(self):
        first = review_case(self.directory, self.case_id, "not_paid", "",
                            source="telegram", actor_id="456", allow_change=False)
        ignored = review_case(self.directory, self.case_id, "paid", "",
                              source="telegram", actor_id="456", allow_change=False)
        self.assertEqual(first, ignored)
        corrected = review_case(self.directory, self.case_id, "paid", "Venda conferida")
        self.assertEqual("paid", corrected["decision"])
        self.assertEqual(["not_paid", "paid"], [entry["decision"] for entry in corrected["history"]])
        self.assertEqual("456", corrected["history"][0]["actor_id"])
        self.assertEqual("panel", corrected["history"][1]["source"])

    def test_directory_tracks_configured_recording_root(self):
        self.assertEqual(
            case_directory({"recording": {"output_dir": "events/clips"}}, self.root),
            self.root / "events" / "clips" / "cases",
        )
