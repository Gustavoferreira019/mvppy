import unittest
from types import SimpleNamespace

from detector.detector import Detection
from events.exit_watcher import ExitWatcher
from tracking.visits import Association


def person(box):
    return Detection(1, box, 0.95, "person", 0)


class ExitWatcherTests(unittest.TestCase):
    def setUp(self):
        self.watcher = ExitWatcher(absence_seconds=3)
        self.zones = [
            {"type": "exit", "coordinates": [0.8, 0, 1, 1]},
            {"type": "products", "coordinates": [0, 0, 0.6, 1]},
        ]
        self.associations = {1: Association("P1", "matched")}
        self.visits = {"P1": SimpleNamespace(last_seen=10.0)}

    def test_exit_requires_disappearance_and_healthy_camera(self):
        self.watcher.observe("door", [person((80, 10, 100, 90))], self.associations, self.zones, (100, 100, 3), 10)
        self.assertEqual([], self.watcher.poll(12, self.visits, {"door"}))
        self.assertEqual([], self.watcher.poll(14, self.visits, set()))
        facts = self.watcher.poll(14, self.visits, {"door"})
        self.assertEqual(["exit"], [fact["type"] for fact in facts])
        self.assertEqual("P1", facts[0]["visit_id"])

    def test_return_to_store_cancels_pending_exit(self):
        self.watcher.observe("door", [person((80, 10, 100, 90))], self.associations, self.zones, (100, 100, 3), 10)
        self.watcher.observe("door", [person((10, 10, 40, 90))], self.associations, self.zones, (100, 100, 3), 11)
        self.assertEqual([], self.watcher.poll(20, self.visits, {"door"}))


if __name__ == "__main__":
    unittest.main()
