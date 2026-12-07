"""Retention and export must preserve case identity and evidence integrity."""

import hashlib
import io
import json
from pathlib import Path
import time
import unittest
from unittest.mock import patch
import zipfile
from uuid import uuid4

from integrations.outbox import NotificationOutbox, case_has_pending_delivery
from integrations.telegram import DeliveryError, TelegramNotifier
from recording.cases import CaseManager
from recording.review import (DAY, case_path, delete_case, export_case, list_cases,
                              preserve_case, prune_cases, prune_generic_incidents, read_available_case, review_case)
from recording.retention import MIGRATION_MARKER, POLICY_VERSION


class CaseLifecycleTests(unittest.TestCase):
    def setUp(self):
        self.root = Path(__file__).resolve().parent / f"_lifecycle_{uuid4().hex[:8]}"
        self.root.mkdir()
        self.addCleanup(self._cleanup)
        self.directory = self.root / "cases"
        self.directory.mkdir()
        self.outbox_path = self.root / "outbox.sqlite3"
        self.case_id = "C-123456789ABC"

    def _cleanup(self):
        tests_root = Path(__file__).resolve().parent
        if not self.root.resolve().is_relative_to(tests_root):
            raise RuntimeError("Diretório de teste fora do workspace")
        for path in sorted(self.root.rglob("*"), key=lambda value: len(value.parts), reverse=True):
            if path.is_file():
                path.unlink()
            else:
                path.rmdir()
        self.root.rmdir()

    def make_case(self, age_days=1):
        path = case_path(self.directory, self.case_id)
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps({"case_id": self.case_id, "ended_at": time.time() - age_days * DAY,
                                    "video_status": "ready"}), encoding="utf-8")
        (path.parent / "evidencia.mp4").write_bytes(b"video-evidence")
        original = path.parent / "originais" / "camera"
        original.mkdir(parents=True)
        (original / "segment.mp4").write_bytes(b"original-segment")
        return path

    def test_export_contains_video_originals_review_and_hashes(self):
        self.make_case()
        review_case(self.directory, self.case_id, "confirmed_theft", "Revisado")
        output = io.BytesIO()
        export_case(self.directory, self.case_id, output)
        with zipfile.ZipFile(output) as archive:
            self.assertIn("evidencia.mp4", archive.namelist())
            self.assertIn("originais/camera/segment.mp4", archive.namelist())
            self.assertIn("revisao.json", archive.namelist())
            manifest = json.loads(archive.read("manifesto.json"))
            self.assertEqual(hashlib.sha256(b"video-evidence").hexdigest(),
                             manifest["files"]["evidencia.mp4"]["sha256"])

    def test_retention_keeps_preserved_and_pending_cases(self):
        self.make_case(age_days=31)
        preserve_case(self.directory, self.case_id, True)
        self.assertEqual([], prune_cases(self.directory, now=time.time()))
        preserve_case(self.directory, self.case_id, False)
        outbox = NotificationOutbox(self.outbox_path)
        outbox.enqueue(self.case_id, "evidence", {"chat_id": "123"}, "evidencia.mp4")
        outbox.close()
        self.assertEqual([], prune_cases(self.directory, now=time.time(), outbox_path=self.outbox_path))
        self.assertTrue(case_has_pending_delivery(self.outbox_path, self.case_id))
        self.assertEqual([self.case_id], prune_cases(self.directory, now=time.time()))
        self.assertEqual([], list_cases(self.directory))

    def test_manual_delete_cancels_pending_delivery(self):
        path = self.make_case()
        outbox = NotificationOutbox(self.outbox_path)
        outbox.enqueue(self.case_id, "evidence", {"chat_id": "123"}, path.with_name("evidencia.mp4"))
        outbox.close()
        delete_case(self.directory, self.case_id, outbox_path=self.outbox_path)
        self.assertFalse(path.exists())
        self.assertFalse(case_has_pending_delivery(self.outbox_path, self.case_id))

    def test_review_status_changes_retention_deadline(self):
        self.make_case(age_days=31)
        reviewed = time.time()
        review_case(self.directory, self.case_id, "false_alarm", "")
        self.assertEqual([], prune_cases(self.directory, now=reviewed + 6 * DAY))
        self.assertEqual([self.case_id], prune_cases(self.directory, now=reviewed + 8 * DAY))

        self.case_id = "C-ABCDEF123456"
        self.make_case(age_days=31)
        reviewed = time.time()
        review_case(self.directory, self.case_id, "confirmed_theft", "")
        self.assertEqual([], prune_cases(self.directory, now=reviewed + 89 * DAY))
        self.assertEqual([self.case_id], prune_cases(self.directory, now=reviewed + 91 * DAY))

    def test_deleted_pending_case_is_not_recreated(self):
        manager = CaseManager(self.root)
        case = {"case_id": self.case_id, "ended_at": time.time() - 20,
                "items": [], "facts": [], "participants": []}
        try:
            manager.queue(case)
            self.assertTrue(case_path(self.directory, self.case_id).exists())
            delete_case(self.directory, self.case_id)
            manager.flush_due({}, {}, now=time.time() + 30)
            self.assertFalse(case_path(self.directory, self.case_id).exists())
            self.assertEqual([], list_cases(self.directory))
        finally:
            manager.close()

    def test_generic_incident_retention_removes_area_reference(self):
        camera = self.root / "Entrada"
        incident_id = "event_20260101_120000_123456"
        incident = camera / "incidents" / incident_id
        area = camera / "Prateleira"
        incident.mkdir(parents=True)
        area.mkdir()
        (incident / "evento.json").write_text(
            json.dumps({"incident_id": incident_id, "video_ended_at": time.time() - 31 * DAY}),
            encoding="utf-8",
        )
        (incident / "original.mp4").write_bytes(b"video")
        (area / f"{incident_id}.json").write_text("{}", encoding="utf-8")
        self.assertEqual(1, prune_generic_incidents(self.root, now=time.time()))
        self.assertFalse(incident.exists())
        self.assertFalse((area / f"{incident_id}.json").exists())

    def test_new_expired_case_cannot_be_exported_or_sent_and_both_queues_are_cancelled(self):
        path = self.make_case(age_days=31)
        metadata = json.loads(path.read_text(encoding="utf-8"))
        metadata["retention_version"] = POLICY_VERSION
        path.write_text(json.dumps(metadata), encoding="utf-8")
        (path.parent / "retirada.jpg").write_bytes(b"photo")
        queues = (self.outbox_path, self.root / "shared.sqlite3")
        for queue_path in queues:
            queue = NotificationOutbox(queue_path)
            queue.enqueue(self.case_id, "evidence", {"chat_id": "123"}, path.with_name("evidencia.mp4"))
            queue.close()
        with self.assertRaises(FileNotFoundError):
            export_case(self.directory, self.case_id, io.BytesIO())
        with self.assertRaises(FileNotFoundError):
            preserve_case(self.directory, self.case_id, True)
        with patch.dict("os.environ", {"VIGILAI_TELEGRAM_BOT_TOKEN": "test"}), \
                patch("integrations.telegram.requests.post") as post:
            notifier = TelegramNotifier("123", review_directory=self.directory, outbox_path=queues[0])
            try:
                with self.assertRaises(DeliveryError):
                    notifier._require_live_case(self.case_id)
            finally:
                notifier.close()
            post.assert_not_called()
        self.assertEqual([self.case_id], prune_cases(self.directory, outbox_path=queues))
        self.assertFalse(path.parent.exists())
        for queue_path in queues:
            self.assertFalse(case_has_pending_delivery(queue_path, self.case_id))

    def test_current_preservation_and_false_alarm_deadlines(self):
        path = self.make_case(age_days=28)
        case = json.loads(path.read_text(encoding="utf-8"))
        case["retention_version"] = POLICY_VERSION
        path.write_text(json.dumps(case), encoding="utf-8")
        review_case(self.directory, self.case_id, "false_alarm", "")
        _, deadline = read_available_case(self.directory, self.case_id)
        self.assertEqual(case["ended_at"] + 30 * DAY, deadline)
        preserve_case(self.directory, self.case_id, True)
        _, deadline = read_available_case(self.directory, self.case_id)
        self.assertEqual(case["ended_at"] + 90 * DAY, deadline)
        self.assertEqual([self.case_id], prune_cases(self.directory, now=deadline))

    def test_incidents_keep_legacy_window_until_migration(self):
        for number, tagged in enumerate((False, True)):
            incident_id = f"event_20260101_120000_{number:06}"
            folder = self.root / "Entrada" / "incidents" / incident_id
            folder.mkdir(parents=True)
            metadata = {"incident_id": incident_id, "video_ended_at": time.time() - 8 * DAY}
            if tagged:
                metadata["retention_version"] = POLICY_VERSION
            (folder / "evento.json").write_text(json.dumps(metadata), encoding="utf-8")
        self.assertEqual(1, prune_generic_incidents(self.root))
        (self.root / MIGRATION_MARKER).touch()
        self.assertEqual(1, prune_generic_incidents(self.root))
