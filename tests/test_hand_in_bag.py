from types import SimpleNamespace
import unittest
from unittest.mock import patch

import numpy as np

from detector import detector as detector_module
from detector.scheduling import AnalysisScheduler
from events.hand_in_bag import HandInBagDetector
from events.visit_rules import VisitCaseEngine


FRAME = (480, 640, 3)
PRODUCTS = {"id": "p", "type": "products", "coordinates": [0.0, 0.0, 0.5, 1.0]}


def person(track_id=1, box=(100, 100, 220, 460), wrist=(150, 330), wrist_conf=0.9):
    points = [(0.0, 0.0, 0.0)] * 17
    points[9] = (wrist[0], wrist[1], wrist_conf)
    return detector_module.Detection(track_id, box, 0.9, "person", 0, tuple(points))


def bag(box=(130, 300, 200, 380), conf=0.4, label="backpack"):
    return detector_module.Detection(24_000_001, box, conf, label, 24)


ASSOCIATIONS = {1: SimpleNamespace(visit_id="V1", status="matched")}


class HandInBagDetectorTests(unittest.TestCase):
    def run_frames(self, rule, frames, zones=(PRODUCTS,), start=0.0):
        facts = []
        for index, detections in enumerate(frames):
            facts += rule.process("cam", detections, ASSOCIATIONS, list(zones), FRAME, start + 0.2 * index)
        return facts

    def test_two_observations_near_products_emit_one_fact_per_visit(self):
        rule = HandInBagDetector()
        facts = self.run_frames(rule, [[person(), bag()]] * 6)
        self.assertEqual(1, len(facts))
        self.assertEqual(("hand_in_bag", "V1", 2), (facts[0]["type"], facts[0]["visit_id"], facts[0]["observations"]))

    def test_a_single_observation_is_not_enough(self):
        rule = HandInBagDetector()
        self.assertEqual([], self.run_frames(rule, [[person(), bag()], [person(wrist=(400, 50)), bag()]]))

    def test_observations_outside_the_window_do_not_add_up(self):
        rule = HandInBagDetector(window_seconds=10)
        rule.process("cam", [person(), bag()], ASSOCIATIONS, [PRODUCTS], FRAME, 0.0)
        self.assertEqual([], rule.process("cam", [person(), bag()], ASSOCIATIONS, [PRODUCTS], FRAME, 11.0))

    def test_requires_a_recent_products_zone_unless_disabled(self):
        far = {"id": "p", "type": "products", "coordinates": [0.8, 0.0, 1.0, 0.2]}
        self.assertEqual([], self.run_frames(HandInBagDetector(), [[person(), bag()]] * 4, zones=(far,)))
        self.assertEqual(1, len(self.run_frames(HandInBagDetector(require_products_zone=False),
                                                [[person(), bag()]] * 4, zones=(far,))))

    def test_ignores_weak_bags_far_bags_and_weak_wrists(self):
        for frames in ([[person(), bag(conf=0.2)]] * 4,
                       [[person(), bag(box=(500, 10, 600, 90))]] * 4,
                       [[person(wrist_conf=0.3), bag()]] * 4):
            self.assertEqual([], self.run_frames(HandInBagDetector(), frames))


class VisitRulesHandInBagTests(unittest.TestCase):
    def gesture(self, engine, at=10.0, status="matched"):
        engine.observe({"type": "hand_in_bag", "visit_id": "V1", "occurred_at": at, "camera_id": "cam",
                        "association_status": status})

    def checkout(self, engine, start, seconds):
        for step in range(int(seconds) + 1):
            engine.observe({"type": "checkout_presence", "visit_id": "V1", "occurred_at": start + step,
                            "camera_id": "cam", "association_status": "matched"})

    def exit(self, engine, at=60.0):
        return engine.observe({"type": "exit", "visit_id": "V1", "occurred_at": at, "camera_id": "cam"})

    def test_gesture_without_totem_is_review(self):
        engine = VisitCaseEngine()
        self.gesture(engine)
        case = self.exit(engine)
        self.assertEqual("review", case["severity"])
        self.assertEqual(["totem_nao_observado", "mao_na_bolsa"], case["items"][0]["reasons"])
        self.assertEqual("item não identificado", case["items"][0]["label"])
        self.assertTrue(case["hand_in_bag"])

    def test_gesture_then_enough_totem_time_is_attention(self):
        engine = VisitCaseEngine()
        self.gesture(engine)
        self.checkout(engine, 20.0, 16)
        case = self.exit(engine)
        self.assertEqual("attention", case["severity"])
        self.assertEqual(["mao_na_bolsa"], case["items"][0]["reasons"])

    def test_gesture_after_paying_is_packing_and_opens_no_case(self):
        engine = VisitCaseEngine()
        self.checkout(engine, 5.0, 16)
        self.gesture(engine, at=30.0)
        self.assertIsNone(self.exit(engine))

    def test_uncertain_association_caps_at_attention(self):
        engine = VisitCaseEngine()
        self.gesture(engine, status="uncertain")
        self.assertEqual("attention", self.exit(engine)["severity"])

    def test_repeated_gestures_share_one_episode(self):
        engine = VisitCaseEngine()
        self.gesture(engine, at=10.0)
        self.gesture(engine, at=12.0)
        case = self.exit(engine)
        self.assertEqual(1, len(case["items"]))
        self.assertEqual(2, sum(fact["type"] == "hand_in_bag" for fact in case["facts"]))


class SchedulerTests(unittest.TestCase):
    def setUp(self):
        self.still = np.zeros((360, 640, 3), dtype=np.uint8)
        self.moving = self.still.copy()
        self.moving[100:250, 200:300] = 255

    def test_full_rate_with_people_and_reduced_rate_without(self):
        scheduler = AnalysisScheduler(active_fps=5, idle_fps=1, idle_after_seconds=5)
        self.assertTrue(scheduler.due("cam", 0.0, self.still))
        scheduler.analyzed("cam", 0.0, self.still, person_seen=True)
        self.assertFalse(scheduler.due("cam", 0.1, self.still))
        self.assertTrue(scheduler.due("cam", 0.2, self.still))
        scheduler.analyzed("cam", 6.0, self.still, person_seen=False)
        self.assertFalse(scheduler.due("cam", 6.3, self.still))
        self.assertTrue(scheduler.is_idle("cam"))
        self.assertTrue(scheduler.due("cam", 7.0, self.still))

    def test_motion_wakes_an_idle_camera_and_a_person_restores_full_rate(self):
        scheduler = AnalysisScheduler(active_fps=5, idle_fps=1, idle_after_seconds=5)
        scheduler.due("cam", 0.0, self.still)
        scheduler.analyzed("cam", 6.0, self.still, person_seen=False)
        self.assertTrue(scheduler.due("cam", 6.3, self.moving))
        scheduler.analyzed("cam", 6.3, self.moving, person_seen=True)
        self.assertFalse(scheduler.is_idle("cam"))
        self.assertTrue(scheduler.due("cam", 6.5, self.moving))

    def test_idle_rate_equal_to_full_rate_disables_the_reduction(self):
        scheduler = AnalysisScheduler(active_fps=5, idle_fps=5, idle_after_seconds=0)
        scheduler.due("cam", 0.0, self.still)
        scheduler.analyzed("cam", 100.0, self.still, person_seen=False)
        self.assertTrue(scheduler.due("cam", 100.2, self.still))
        self.assertFalse(scheduler.is_idle("cam"))


class FakeBoxes:
    def __init__(self, data):
        self.data = np.asarray(data, dtype=np.float32).reshape(-1, 6)

    def cpu(self):
        return self

    def numpy(self):
        return self


class FakeModel:
    names = {0: "person", 24: "backpack", 39: "bottle"}

    def __init__(self):
        self.calls = []
        self.rows = []

    def predict(self, frame, conf, imgsz, classes, verbose):
        self.calls.append((conf, classes))
        rows = [row for row in self.rows if row[4] >= conf and (classes is None or int(row[5]) in classes)]
        return [SimpleNamespace(boxes=FakeBoxes(rows))]


class DetectorPoseModeTests(unittest.TestCase):
    def setUp(self):
        self.model = FakeModel()
        with patch.object(detector_module, "YOLO", return_value=self.model), \
                self.assertLogs("vigilai.detector", "INFO"):
            self.detector = detector_module.Detector("yolov8n.pt", 0.5, 640, ["person", "backpack", "bottle"])
        self.frame = np.zeros(FRAME, dtype=np.uint8)

    def test_people_come_from_the_pose_with_keypoints_and_objects_are_reused(self):
        self.model.rows = [[300, 300, 360, 380, 0.8, 24]]
        keypoints = np.zeros((1, 17, 3), dtype=np.float32)
        keypoints[0, 9] = (150, 330, 0.9)
        people = (np.array([[100, 100, 220, 460, 0.9, 0]]), keypoints)
        first = self.detector.detect(self.frame, "cam", people=people, run_objects=True)
        self.assertEqual({"person", "backpack"}, {item.label for item in first})
        self.assertNotIn(0, self.model.calls[0][1])
        found = next(item for item in first if item.label == "person")
        self.assertEqual((150.0, 330.0), tuple(round(value) for value in found.keypoints[9][:2]))
        calls = len(self.model.calls)
        second = self.detector.detect(self.frame, "cam", people=people, run_objects=False)
        self.assertEqual(calls, len(self.model.calls))
        self.assertIn("backpack", {item.label for item in second})

    def test_a_bag_that_appears_mid_scene_reaches_the_rule_before_tracking_confirms_it(self):
        people = (np.array([[100, 100, 220, 460, 0.9, 0]]), np.zeros((1, 17, 3), dtype=np.float32))
        # An earlier bag creates the bag tracker; a new bag later is a new track.
        self.model.rows = [[20, 20, 60, 70, 0.8, 24]]
        self.detector.detect(self.frame, "cam", people=people, run_objects=True)
        self.model.rows = []
        self.detector.detect(self.frame, "cam", people=people, run_objects=True)
        self.model.rows = [[400, 300, 460, 380, 0.8, 24]]
        tracked = self.detector.detect(self.frame, "cam", people=people, run_objects=True)
        self.assertNotIn("backpack", {item.label for item in tracked})
        raw = self.detector.last_raw_objects("cam")
        self.assertEqual([("backpack", None)], [(item.label, item.track_id) for item in raw])
        self.detector.reset_camera("cam")
        self.assertEqual([], self.detector.last_raw_objects("cam"))

    def test_per_class_confidence_and_visible(self):
        self.model.rows = [[300, 300, 360, 380, 0.4, 24], [10, 10, 30, 60, 0.4, 39]]
        self.detector.configure_class_confidence({"backpack": 0.35})
        detections = self.detector.detect(self.frame, "cam")
        self.assertEqual(["backpack"], [item.label for item in detections])
        self.assertAlmostEqual(0.35, self.model.calls[-1][0])
        self.assertEqual([], self.detector.visible(detections))

    def test_without_pose_the_behaviour_is_unchanged(self):
        self.model.rows = [[100, 100, 220, 460, 0.9, 0], [300, 300, 360, 380, 0.8, 24]]
        detections = self.detector.detect(self.frame, "cam")
        self.assertEqual({"person", "backpack"}, {item.label for item in detections})
        self.assertTrue(all(item.keypoints is None for item in detections))
        self.assertEqual(0.5, self.model.calls[-1][0])


if __name__ == "__main__":
    unittest.main()
