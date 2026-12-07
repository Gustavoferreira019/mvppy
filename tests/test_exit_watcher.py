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

    def test_one_shared_door_keeps_passages_separate_per_visit(self):
        zones = [{"id": "main", "type": "door", "directions": {
            "entrance": {"coordinates": [0, 0, 1, 1], "arrow": [.2, .5, .8, .5]},
            "exit": {"coordinates": [0, 0, 1, 1], "arrow": [.8, .5, .2, .5]},
        }}]
        associations = {i: Association(f"P{i}", "uncertain" if i == 7 else "matched") for i in range(1, 8)}

        def observe(x_positions, now):
            people = [Detection(i, (x - 3, 10, x + 3, 50), .95, "person", 0)
                      for i, x in enumerate(x_positions, 1)]
            return self.watcher.observe("camera", people, associations, zones, (100, 100, 3), now)

        self.assertEqual([], observe([25] * 5 + [75] * 2, 1))
        crossings = observe([75] * 5 + [25] * 2, 1.2)
        self.assertEqual([("entrance", f"P{i}") for i in range(1, 6)] +
                         [("exit", "P6"), ("exit", "P7")],
                         [(fact["type"], fact["visit_id"]) for fact in crossings])
        self.assertEqual([], observe([75] * 5 + [25] * 2, 1.4))
        exits = self.watcher.poll(1.4, {}, {"camera"})
        self.assertEqual(["P6", "P7"], [fact["visit_id"] for fact in exits])
        self.assertEqual("uncertain", exits[-1]["association_status"])

    def test_exit_only_ignores_approach_reverse_disappearance_and_reconnect(self):
        zones = [{"id": "main", "type": "door", "directions": {
            "exit": {"coordinates": [.2, 0, .8, 1], "arrow": [.7, .5, .3, .5]},
        }}]

        def observe(x, now):
            return self.watcher.observe("camera", [person((x - 3, 10, x + 3, 50))], self.associations,
                                        zones, (100, 100, 3), now)

        self.assertEqual([], observe(30, 1))
        self.assertEqual([], observe(70, 1.2))
        self.assertEqual([], observe(50, 1.4))
        self.assertEqual([], observe(70, 1.6))
        self.assertEqual([], self.watcher.poll(4, self.visits, {"camera"}))
        self.assertEqual([], observe(30, 4))
        self.assertEqual([], observe(70, 4.2))
        self.watcher.reset_camera("camera")
        self.assertEqual([], observe(30, 4.4))
        self.assertEqual([], self.watcher.poll(5, self.visits, {"camera"}))


if __name__ == "__main__":
    unittest.main()
