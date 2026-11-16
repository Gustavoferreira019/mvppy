"""Video duration must follow capture time, even when frames arrive slowly."""

import json
from pathlib import Path
import subprocess
import unittest
from uuid import uuid4

import cv2
import imageio_ffmpeg
import numpy as np

from recording.continuous import ContinuousRecorder, render_case_video
from recording.continuous import fit_without_upscaling
from recording.cases import CaseManager
from recording.recorder import EventRecorder
from recording.timing import missing_intervals, observed_fps


class RecordingTimingTests(unittest.TestCase):
    def setUp(self):
        self.root = Path(__file__).resolve().parent / f"_timing_{uuid4().hex[:8]}"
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

    @staticmethod
    def duration(path):
        capture = cv2.VideoCapture(str(path))
        try:
            return capture.get(cv2.CAP_PROP_FRAME_COUNT) / capture.get(cv2.CAP_PROP_FPS)
        finally:
            capture.release()

    def test_generic_event_keeps_wall_clock_duration_at_half_source_rate(self):
        recorder = EventRecorder(self.root, fps=20, before_seconds=2, after_seconds=2)
        frame = np.full((36, 64, 3), 90, dtype=np.uint8)
        event = {"camera_id": "Entrada", "zone_id": "porta", "zone_name": "Porta", "label": "person"}
        for index in range(70):
            recorder.process(frame, [event] if index == 30 else [], frame,
                             timestamp=100.0 + index / 10.0)
        recorder.close()
        folder = next((self.root / "incidents").iterdir())
        self.assertAlmostEqual(4.1, self.duration(folder / "original.mp4"), delta=0.15)
        self.assertFalse((folder / "analise.mp4").exists())
        probe = subprocess.run([imageio_ffmpeg.get_ffmpeg_exe(), "-hide_banner", "-i",
                                str(folder / "original.mp4")], capture_output=True, text=True)
        self.assertIn("Video: h264", probe.stderr)
        metadata = json.loads((folder / "evento.json").read_text(encoding="utf-8"))
        self.assertAlmostEqual(10.0, metadata["video_fps"], delta=0.2)
        self.assertEqual([], metadata["missing_intervals"])
        self.assertAlmostEqual(10.0, metadata["source_fps_observed"], delta=0.2)

    def test_temporary_segment_keeps_wall_clock_duration(self):
        recorder = ContinuousRecorder(self.root, "Entrada", fps=20, segment_seconds=10)
        frame = np.full((36, 64, 3), 90, dtype=np.uint8)
        for index in range(11):
            recorder.append(frame, 100.0 + index / 10.0)
        recorder.close()
        sidecar = next(recorder.directory.glob("*.json"))
        metadata = json.loads(sidecar.read_text(encoding="utf-8"))
        self.assertAlmostEqual(1.0, metadata["timestamps"][-1] - metadata["timestamps"][0], delta=0.05)
        self.assertAlmostEqual(1.05, self.duration(sidecar.with_suffix(".mp4")), delta=0.10)
        self.assertAlmostEqual(10.0, metadata["source_fps_observed"], delta=0.2)

    def test_case_keeps_real_resolution_and_25_fps(self):
        recorder = ContinuousRecorder(self.root, "Entrada", fps=30)
        frame = np.full((720, 1280, 3), 90, dtype=np.uint8)
        for index in range(26):
            recorder.append(frame, 100.0 + index / 25.0)
        case = {
            "case_id": "C-252525252525", "participants": [], "started_at": 100.0,
            "ended_at": 100.5, "status": "possible_incident",
            "facts": [{"type": "exit", "camera_id": "Entrada", "occurred_at": 100.5}],
        }
        manager = CaseManager(self.root, review_fps=30, clip_seconds=2)
        folder = manager.save(case, {}, {"Entrada": recorder})
        manager.close()
        metadata = json.loads((folder / "caso.json").read_text(encoding="utf-8"))
        self.assertAlmostEqual(25.0, metadata["evidence_fps"], delta=0.2)
        self.assertEqual([1280, 720], metadata["evidence_tile_size"])
        capture = cv2.VideoCapture(str(folder / "evidencia.mp4"))
        try:
            self.assertEqual((1280, 720), (
                int(capture.get(cv2.CAP_PROP_FRAME_WIDTH)),
                int(capture.get(cv2.CAP_PROP_FRAME_HEIGHT)),
            ))
            self.assertAlmostEqual(25.0, capture.get(cv2.CAP_PROP_FPS), delta=0.2)
        finally:
            capture.release()
        recorder.close()

    def test_resolution_change_never_upscales_lower_quality_frames(self):
        recorder = ContinuousRecorder(self.root, "Entrada", fps=30)
        for index in range(10):
            recorder.append(np.full((360, 640, 3), 90, dtype=np.uint8), 100.0 + index / 20.0)
        for index in range(10):
            recorder.append(np.full((180, 320, 3), 120, dtype=np.uint8), 100.5 + index / 20.0)
        segments = recorder.collect(100.0, 101.0, self.root / "case" / "originais")
        video = render_case_video(self.root / "case" / "evidencia.mp4", 100.0, 101.0,
                                  {"Entrada": segments})
        capture = cv2.VideoCapture(str(video))
        try:
            self.assertEqual((320, 180), (
                int(capture.get(cv2.CAP_PROP_FRAME_WIDTH)),
                int(capture.get(cv2.CAP_PROP_FRAME_HEIGHT)),
            ))
        finally:
            capture.release()
        smaller = np.full((180, 320, 3), 120, dtype=np.uint8)
        tile = fit_without_upscaling(smaller, 640, 360)
        self.assertEqual(0, int(tile[0, 0, 0]))
        self.assertEqual(120, int(tile[180, 320, 0]))
        recorder.close()

    def test_missing_frames_are_recorded_as_a_gap(self):
        stamps = [100.0, 100.1, 100.2, 100.8, 100.9]
        self.assertAlmostEqual(10.0, observed_fps(stamps), delta=0.2)
        gaps = missing_intervals(stamps, 10)
        self.assertEqual(1, len(gaps))
        self.assertAlmostEqual(0.6, gaps[0]["missing_seconds"], delta=0.01)

    def test_single_camera_video_cuts_missing_interval(self):
        recorder = ContinuousRecorder(self.root, "Entrada", fps=20)
        frame = np.full((36, 64, 3), 90, dtype=np.uint8)
        for index in range(11):
            recorder.append(frame, 100.0 + index / 10.0)
        for index in range(11):
            recorder.append(frame, 101.6 + index / 10.0)
        segments = recorder.collect(100.0, 102.6, self.root / "case" / "originais")
        video = render_case_video(self.root / "case" / "corte.mp4", 100.0, 102.6,
                                  {"Entrada": segments}, fps=20, tile_size=(64, 36))
        self.assertLess(self.duration(video), 2.4)
        self.assertGreater(self.duration(video), 1.9)
        case = {
            "case_id": "C-0123456789AB", "participants": [], "started_at": 100.0,
            "ended_at": 101.6, "status": "possible_incident",
            "facts": [{"type": "exit", "camera_id": "Entrada", "occurred_at": 101.6}],
        }
        manager = CaseManager(self.root, review_fps=20, clip_seconds=4)
        folder = manager.save(case, {}, {"Entrada": recorder})
        manager.close()
        metadata = json.loads((folder / "caso.json").read_text(encoding="utf-8"))
        self.assertEqual(1, len(metadata["evidence_gaps"]))
        self.assertAlmostEqual(0.6, metadata["evidence_gaps"][0]["missing_seconds"], delta=0.01)
        recorder.close()

    def test_thirty_second_case_does_not_play_in_fifteen_seconds(self):
        recorder = ContinuousRecorder(self.root, "Entrada", fps=20)
        frame = np.full((36, 64, 3), 90, dtype=np.uint8)
        for index in range(301):
            recorder.append(frame, 100.0 + index / 10.0)
        segments = recorder.collect(100.0, 130.0, self.root / "case" / "originais")
        video = render_case_video(self.root / "case" / "evidencia.mp4", 100.0, 130.0,
                                  {"Entrada": segments}, fps=20, tile_size=(64, 36))
        self.assertAlmostEqual(30.0, self.duration(video), delta=0.2)
        recorder.close()


if __name__ == "__main__":
    unittest.main()
