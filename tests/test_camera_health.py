from pathlib import Path
import unittest
from uuid import uuid4

from capture.health import CameraHealthMonitor


class CameraHealthTests(unittest.TestCase):
    def setUp(self):
        self.path = Path(__file__).parent / f"_health_{uuid4().hex}.json"
        self.addCleanup(self.path.unlink, missing_ok=True)

    def test_one_offline_and_one_recovery_notice_survive_restart(self):
        monitor = CameraHealthMonitor(self.path, offline_after_seconds=30)
        self.assertIsNone(monitor.observe("cam-1", False, now=100))
        self.assertIsNone(monitor.observe("cam-1", False, now=129))
        offline = monitor.observe("cam-1", False, now=130)
        self.assertEqual("offline", offline[0])
        monitor.acknowledge("cam-1", "offline", offline[1])

        restarted = CameraHealthMonitor(self.path, offline_after_seconds=30)
        self.assertIsNone(restarted.observe("cam-1", False, now=150))
        recovered = restarted.observe("cam-1", True, now=160)
        self.assertEqual(("recovered", offline[1], 60), recovered)
        restarted.acknowledge("cam-1", "recovered", offline[1])
        self.assertIsNone(restarted.observe("cam-1", True, now=170))

    def test_short_outage_is_silent(self):
        monitor = CameraHealthMonitor(self.path, offline_after_seconds=30)
        monitor.observe("cam-1", False, now=100)
        self.assertIsNone(monitor.observe("cam-1", True, now=105))
        self.assertEqual({}, monitor.outages)


if __name__ == "__main__":
    unittest.main()
