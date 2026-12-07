import json
import unittest
from datetime import datetime
from unittest.mock import Mock
from pathlib import Path
from uuid import uuid4

import cv2
import numpy as np

from recording.continuous import ContinuousRecorder, render_case_video, safe_name
from recording.cases import CaseManager, parse_quiet_hours, select_evidence_windows


class EvidenceTests(unittest.TestCase):
    def setUp(self):
        self.root = Path(__file__).resolve().parent / f"_evidence_{uuid4().hex[:8]}"
        self.root.mkdir()
        self.addCleanup(self._cleanup)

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

    def test_attention_stays_local_by_default_and_silence_freezes_notification_intent(self):
        notifier = Mock()
        case = {"case_id": "C-AAAAAAAAAAAA", "participants": ["P1"],
                "started_at": 100.0, "ended_at": 100.8, "severity": "attention",
                "items": [], "facts": [], "status": "possible_incident"}
        manager = CaseManager(self.root, notifier=notifier)
        try:
            manager.queue(case)
            notifier.alert.assert_not_called()
            metadata = json.loads((manager.directory / safe_name(case["case_id"]) / "caso.json").read_text())
            self.assertFalse(metadata["notification_intent"])
        finally:
            manager.close()
        notifier.reset_mock()
        manager = CaseManager(self.root, notifier=notifier, notify_attention=True)
        try:
            manager.queue({**case, "case_id": "C-BBBBBBBBBBBB"})
            notifier.alert.assert_called_once()
        finally:
            manager.close()
        notifier.reset_mock()
        moment = datetime(2026, 1, 1, 23, 30).timestamp()
        manager = CaseManager(self.root / "quiet", notifier=notifier,
                              quiet_hours=parse_quiet_hours("22:00", "06:00"))
        try:
            manager.queue({**case, "case_id": "C-CCCCCCCCCCCC", "severity": "review",
                           "ended_at": moment})
            notifier.alert.assert_not_called()
        finally:
            manager.close()
        with self.assertRaises(ValueError):
            parse_quiet_hours("22:00", "")

    def test_two_cameras_produce_one_review_video_with_originals(self):
        entry = ContinuousRecorder(self.root, "Entrada", fps=5, segment_seconds=0.6)
        checkout = ContinuousRecorder(self.root, "Totem", fps=5, segment_seconds=0.6)
        red = np.full((36, 64, 3), (0, 0, 255), dtype=np.uint8)
        green = np.full((36, 64, 3), (0, 255, 0), dtype=np.uint8)
        for index in range(8):
            stamp = 100.0 + index * 0.21
            entry.append(red, stamp)
            checkout.append(green, stamp)
        first = entry.collect(100, 102, self.root / "case" / "entry")
        second = checkout.collect(100, 102, self.root / "case" / "checkout")
        self.assertTrue(all(Path(segment["video_path"]).is_file() for segment in first + second))
        output = render_case_video(
            self.root / "case" / "evidence.mp4", 100, 101.5,
            {"Entrada": first, "Totem": second}, fps=5, tile_size=(64, 36),
        )
        self.assertTrue(output.is_file())
        capture = cv2.VideoCapture(str(output))
        ok, read_frame = capture.read()
        capture.release()
        self.assertTrue(ok)
        self.assertEqual((36, 128), read_frame.shape[:2])
        entry.close()
        checkout.close()

    def test_case_manager_persists_case_and_rendered_video(self):
        recorder = ContinuousRecorder(self.root, "Entrada", fps=5, segment_seconds=1)
        frame = np.full((36, 64, 3), (10, 40, 90), dtype=np.uint8)
        for index in range(5):
            recorder.append(frame, 100.0 + index * 0.21)
        notifier = Mock()
        manager = CaseManager(self.root, review_fps=2, notifier=notifier)
        case = {
            "case_id": "C-123456789ABC", "participants": ["P1"],
            "started_at": 100.0, "ended_at": 100.8,
            "items": [], "facts": [{"type": "pickup", "camera_id": "Entrada", "occurred_at": 100.21}],
            "status": "possible_incident", "severity": "attention",
        }
        folder = manager.save(case, {}, {"Entrada": recorder})
        manager.close()
        metadata = json.loads((folder / "caso.json").read_text(encoding="utf-8"))
        self.assertEqual("ready", metadata["video_status"])
        self.assertEqual(100.0, metadata["evidence_windows"][0]["start_at"])
        self.assertTrue(metadata["evidence_windows"][0]["truncated_before"])
        self.assertTrue((folder / "evidencia.mp4").is_file())
        self.assertEqual("retirada.jpg", metadata["pickup_photo"])
        self.assertIsNotNone(cv2.imread(str(folder / "retirada.jpg")))
        self.assertTrue(any((folder / "originais").rglob("*.mp4")))
        notifier.alert.assert_not_called()
        notifier.evidence.assert_not_called()
        recorder.close()

    def test_interrupted_render_is_rebuilt_from_preserved_originals(self):
        recorder = ContinuousRecorder(self.root, "Entrada", fps=5, segment_seconds=1)
        frame = np.full((36, 64, 3), (10, 40, 90), dtype=np.uint8)
        for index in range(5):
            recorder.append(frame, 100.0 + index * 0.21)
        manager = CaseManager(self.root, review_fps=2)
        case = {
            "case_id": "C-111111111111", "participants": ["P1"],
            "started_at": 100.0, "ended_at": 100.8,
            "items": [], "facts": [], "status": "possible_incident",
        }
        folder = manager.save(case, {}, {"Entrada": recorder})
        manager.close()
        metadata_path = folder / "caso.json"
        metadata = json.loads(metadata_path.read_text(encoding="utf-8"))
        metadata["video_status"] = "processing"
        metadata_path.write_text(json.dumps(metadata), encoding="utf-8")
        (folder / "evidencia.mp4").unlink()

        recovered = CaseManager(self.root, review_fps=2)
        recovered.close()
        final = json.loads(metadata_path.read_text(encoding="utf-8"))
        self.assertEqual("ready", final["video_status"])
        self.assertTrue((folder / "evidencia.mp4").is_file())
        recorder.close()

    def test_long_visit_uses_one_clip_centered_on_exit(self):
        case = {
            "ended_at": 1100.0,
            "facts": [
                {"type": "pickup", "occurred_at": 100.0},
                {"type": "possible_concealment", "occurred_at": 400.0},
                {"type": "exit", "occurred_at": 1100.0},
            ],
        }
        windows = select_evidence_windows(case)
        self.assertEqual(1, len(windows))
        self.assertEqual((1085.0, 1115.0), (windows[0]["start_at"], windows[0]["end_at"]))
        custom = select_evidence_windows(case, clip_seconds=60)
        self.assertEqual((1070.0, 1130.0), (custom[0]["start_at"], custom[0]["end_at"]))

    def test_continuous_buffer_preserves_source_dimensions(self):
        recorder = ContinuousRecorder(self.root, "Entrada", fps=30)
        recorder.append(np.zeros((1080, 1920, 3), dtype=np.uint8), 100.0)
        recorder.close()
        sidecar = next(recorder.directory.glob("*.json"))
        metadata = json.loads(sidecar.read_text(encoding="utf-8"))
        self.assertEqual((1920, 1080), (metadata["width"], metadata["height"]))

    def test_buffer_retention_limits_still_apply_without_resolution_cap(self):
        recorder = ContinuousRecorder(self.root, "Entrada", fps=40, segment_seconds=30,
                                      retention_seconds=3600)
        self.assertEqual(30, recorder.fps)
        self.assertEqual(10, recorder.segment_seconds)
        self.assertEqual(900, recorder.retention_seconds)
        recorder.close()

    def test_case_video_omits_unrelated_middle_of_visit(self):
        recorder = ContinuousRecorder(self.root, "Entrada", fps=2, segment_seconds=2)
        frame = np.full((36, 64, 3), 80, dtype=np.uint8)
        for index in range(81):
            recorder.append(frame, 100.0 + index * 0.5)
        case = {
            "case_id": "C-222222222222", "participants": ["P1"],
            "started_at": 101.0, "ended_at": 139.0, "status": "possible_incident",
            "facts": [
                {"type": "pickup", "occurred_at": 101.0, "camera_id": "Entrada"},
                {"type": "exit", "occurred_at": 139.0, "camera_id": "Entrada"},
            ],
        }
        manager = CaseManager(self.root, review_fps=2)
        folder = manager.save(case, {}, {"Entrada": recorder})
        manager.close()
        metadata = json.loads((folder / "caso.json").read_text(encoding="utf-8"))
        self.assertEqual(1, len(metadata["evidence_windows"]))
        self.assertEqual(30, metadata["clip_seconds_requested"])
        self.assertEqual("ready", metadata["video_status"])
        capture = cv2.VideoCapture(str(folder / "evidencia.mp4"))
        frames = capture.get(cv2.CAP_PROP_FRAME_COUNT)
        capture.release()
        self.assertLess(frames, 70)
        recorder.close()

    def test_pending_case_waits_for_post_event_frames_and_survives_restart(self):
        recorder = ContinuousRecorder(self.root, "Entrada", fps=5, segment_seconds=2)
        frame = np.full((36, 64, 3), 100, dtype=np.uint8)
        for index in range(75):
            recorder.append(frame, 85.0 + index * 0.2)
        case = {
            "case_id": "C-333333333333", "participants": ["P1"],
            "started_at": 90.0, "ended_at": 100.0,
            "status": "possible_incident", "facts": [
                {"type": "exit", "occurred_at": 100.0, "camera_id": "Entrada"},
            ],
        }
        notifier = Mock()
        manager = CaseManager(self.root, review_fps=2, notifier=notifier)
        manager.queue(case)
        notifier.alert.assert_called()
        notifier.evidence.assert_not_called()
        pending_metadata = json.loads((manager.directory / safe_name(case["case_id"]) / "caso.json")
                                      .read_text(encoding="utf-8"))
        self.assertEqual("recording", pending_metadata["video_status"])
        self.assertEqual(0, manager.flush_due({}, {"Entrada": recorder}, now=114.9))
        manager.close()
        for index in range(75, 151):
            recorder.append(frame, 85.0 + index * 0.2)
        recovered = CaseManager(self.root, review_fps=2, notifier=notifier)
        self.assertEqual(1, recovered.flush_due({}, {"Entrada": recorder}, now=115.0))
        recovered.close()
        notifier.evidence.assert_called_once()
        folder = recovered.directory / safe_name(case["case_id"])
        metadata = json.loads((folder / "caso.json").read_text(encoding="utf-8"))
        self.assertEqual(115.0, metadata["evidence_windows"][0]["end_at"])
        self.assertFalse(list(recovered.pending_directory.glob("*.json")))
        recorder.close()


if __name__ == "__main__":
    unittest.main()
