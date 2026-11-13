"""Regression tests for independent camera trackers."""

import unittest
from unittest.mock import patch

import numpy as np
from ultralytics.engine.results import Boxes

from detector.detector import Detector
from events.engine import EventEngine
from recording.recorder import EventRecorder


class FakeModel:
    names = {0: "person"}

    def predict(self, frame, **_kwargs):
        x = 10 if frame[0, 0, 0] == 1 else 180
        data = np.array([[x, 10, x + 60, 140, 0.95, 0]], dtype=np.float32)
        return [type("Result", (), {"boxes": Boxes(data, frame.shape[:2])})()]


class FakeMixedModel:
    names = {0: "person", 1: "bottle"}

    def predict(self, frame, **_kwargs):
        label = 0 if frame[0, 0, 0] == 1 else 1
        data = np.array([[10, 10, 60, 140, 0.95, label]], dtype=np.float32)
        return [type("Result", (), {"boxes": Boxes(data, frame.shape[:2])})()]


class MultiCameraTrackingTests(unittest.TestCase):
    def test_object_cannot_inherit_person_track_at_same_position(self):
        with patch("detector.detector.YOLO", return_value=FakeMixedModel()):
            detector = Detector("unused.pt", 0.5, classes=["person", "bottle"])
        frame = np.zeros((200, 320, 3), dtype=np.uint8)
        frame[0, 0, 0] = 1
        person = detector.detect(frame, "shelf")[0]
        frame[0, 0, 0] = 2
        bottle = detector.detect(frame, "shelf")[0]
        self.assertNotEqual(person.track_id, bottle.track_id)
        self.assertEqual("bottle", bottle.label)

    def test_tracks_are_isolated_and_reconnection_discards_only_one_camera(self):
        with patch("detector.detector.YOLO", return_value=FakeModel()):
            detector = Detector("unused.pt", 0.5)

        left = np.zeros((200, 320, 3), dtype=np.uint8)
        right = np.zeros_like(left)
        left[0, 0, 0] = 1
        right[0, 0, 0] = 2

        first_left = detector.detect(left, camera_id="entrance")
        first_right = detector.detect(right, camera_id="checkout")
        next_left = detector.detect(left, camera_id="entrance")
        next_right = detector.detect(right, camera_id="checkout")

        self.assertEqual(1, first_left[0].track_id)
        self.assertEqual(1, first_right[0].track_id)
        self.assertEqual(first_left[0].track_id, next_left[0].track_id)
        self.assertEqual(first_right[0].track_id, next_right[0].track_id)
        self.assertEqual(2, len(detector._trackers))

        detector.reset_camera("entrance")
        self.assertEqual({"checkout"}, set(detector._trackers))
        self.assertEqual(next_right[0].track_id, detector.detect(right, camera_id="checkout")[0].track_id)

    def test_events_preserve_camera_origin(self):
        engine = EventEngine([0, 0, 1, 1], camera_id="shelf-camera")
        detection = type("Detected", (), {
            "box": (10, 10, 60, 140), "label": "person", "track_id": 1,
            "class_id": 0, "conf": 0.95,
        })()
        events = engine.process([detection], (200, 320, 3))
        self.assertEqual("shelf-camera", events[0]["camera_id"])

    def test_overlapping_product_and_checkout_areas_both_emit_events(self):
        zones = [
            {"id": "checkout", "name": "Caixa", "type": "checkout", "coordinates": [0, 0, 1, 1]},
            {"id": "impulse", "name": "Produtos do caixa", "type": "products", "coordinates": [0, 0, 1, 1]},
        ]
        engine = EventEngine([0, 0, 1, 1], zones=zones)
        detection = type("Detected", (), {
            "box": (10, 10, 60, 140), "label": "person", "track_id": 1,
            "class_id": 0, "conf": 0.95,
        })()
        events = engine.process([detection], (200, 320, 3))
        self.assertEqual({"checkout", "impulse"}, {event["zone_id"] for event in events})

    def test_reconnection_discards_old_recording_frames(self):
        with patch("recording.recorder.Path.mkdir"):
            recorder = EventRecorder(output_dir="unused-test-output", fps=1)
        frame = np.zeros((20, 20, 3), dtype=np.uint8)
        recorder.buffer.append(frame)
        recorder.annotated_buffer.append(frame)
        recorder.reset_source()
        self.assertEqual(0, len(recorder.buffer))
        self.assertEqual(0, len(recorder.annotated_buffer))


if __name__ == "__main__":
    unittest.main()
