from datetime import datetime, timedelta
import json
from pathlib import Path
import shutil
import time
import unittest
from unittest.mock import Mock, patch
from uuid import uuid4

from capture.health import CameraHealthMonitor
from integrations.telegram import EVENT_AT_KEY, TelegramNotifier
from observability.metrics import (MetricsLog, PerformanceTracker, PerformanceWindow, ResourceMonitor,
                                  disk_snapshot)


class MetricsLogTests(unittest.TestCase):
    def setUp(self):
        self.directory = Path(__file__).parent / f"_metrics_{uuid4().hex}"
        self.addCleanup(shutil.rmtree, self.directory, ignore_errors=True)

    def test_records_json_lines_per_day_and_removes_expired_days(self):
        now = datetime(2026, 12, 7, 10, 0).timestamp()
        self.directory.mkdir()
        old = self.directory / f"metricas-{(datetime(2026, 12, 7) - timedelta(days=5)).date().isoformat()}.jsonl"
        kept = self.directory / "metricas-2026-12-05.jsonl"
        other = self.directory / "anotacoes.txt"
        for path in (old, kept, other):
            path.write_text("x\n", encoding="utf-8")

        log = MetricsLog(self.directory, retention_days=3, clock=lambda: now)
        log.record("delivery", case_id="C-1", seconds=42.0)
        log.record("core_stopped")

        lines = (self.directory / "metricas-2026-12-07.jsonl").read_text(encoding="utf-8").splitlines()
        self.assertEqual(["delivery", "core_stopped"], [json.loads(line)["kind"] for line in lines])
        self.assertEqual(42.0, json.loads(lines[0])["seconds"])
        self.assertFalse(old.exists())
        self.assertTrue(kept.exists())
        self.assertTrue(other.exists())

    def test_write_failure_does_not_raise(self):
        self.directory.write_text("um arquivo no lugar da pasta", encoding="utf-8")
        self.addCleanup(self.directory.unlink, missing_ok=True)
        log = MetricsLog(self.directory)
        with self.assertLogs("vigilai.metrics", "WARNING"):
            log.record("performance")
        log.record("performance")  # warns only once
        self.assertTrue(log.failed)


class PerformanceTests(unittest.TestCase):
    def test_window_reports_rates_and_analysis_time_then_resets(self):
        clock = Mock(side_effect=[0.0, 10.0, 15.0])
        window = PerformanceWindow(clock)
        for _ in range(100):
            window.frame("entrada")
        window.analysis("entrada", 0.040)
        window.analysis("entrada", 0.060)
        elapsed, cameras = window.take()
        self.assertEqual(10.0, elapsed)
        self.assertEqual({"frames_per_second": 10.0, "analyses_per_second": 0.2,
                          "analysis_ms_avg": 50.0, "analysis_ms_max": 60.0}, cameras["entrada"])
        self.assertEqual((5.0, {}), window.take())

    def test_tracker_feeds_live_and_summary_windows(self):
        tracker = PerformanceTracker()
        tracker.frame("caixa")
        tracker.analysis("caixa", 0.01)
        self.assertEqual(1, tracker.live.cameras["caixa"]["analyses"])
        self.assertEqual(1, tracker.summary.cameras["caixa"]["frames"])

    def test_resource_snapshot_includes_core_and_capture_processes(self):
        snapshot = ResourceMonitor().snapshot()
        self.assertTrue(snapshot["available"])
        for key in ("total_cpu_percent", "total_memory_bytes", "system_cpu_percent",
                    "system_memory_percent", "capture_processes"):
            self.assertIn(key, snapshot)
        self.assertGreater(snapshot["total_memory_bytes"], 0)


class DiskSnapshotTests(unittest.TestCase):
    def test_counts_recordings_and_reads_the_disk(self):
        root = Path(__file__).parent / f"_disco_{uuid4().hex}"
        self.addCleanup(shutil.rmtree, root, ignore_errors=True)
        (root / "cases" / "C-1").mkdir(parents=True)
        (root / "cases" / "C-1" / "evidencia.mp4").write_bytes(b"x" * 1000)
        (root / "buffer.mp4").write_bytes(b"y" * 500)
        snapshot = disk_snapshot(root)
        self.assertEqual(1500, snapshot["recordings_bytes"])
        self.assertGreater(snapshot["free_bytes"], 0)
        self.assertGreaterEqual(snapshot["total_bytes"], snapshot["free_bytes"])


class CameraOutageHistoryTests(unittest.TestCase):
    def setUp(self):
        self.path = Path(__file__).parent / f"_health_{uuid4().hex}.json"
        self.addCleanup(self.path.unlink, missing_ok=True)
        self.ended = []
        self.monitor = CameraHealthMonitor(self.path, offline_after_seconds=30,
                                           on_outage_end=lambda *args: self.ended.append(args))

    def test_short_outage_is_recorded_without_alert(self):
        self.monitor.observe("cam-1", False, now=100)
        self.assertIsNone(self.monitor.observe("cam-1", True, now=105))
        self.assertEqual([("cam-1", 100.0, 105.0)], self.ended)

    def test_alerted_outage_is_recorded_once_when_recovery_is_confirmed(self):
        self.monitor.observe("cam-1", False, now=100)
        offline = self.monitor.observe("cam-1", False, now=130)
        self.monitor.acknowledge("cam-1", "offline", offline[1])
        self.assertEqual(("recovered", offline[1], 60), self.monitor.observe("cam-1", True, now=160))
        # The recovery notice failed; the next poll keeps the original end time.
        self.assertEqual(("recovered", offline[1], 60), self.monitor.observe("cam-1", True, now=170))
        self.assertEqual([], self.ended)
        self.monitor.acknowledge("cam-1", "recovered", offline[1])
        self.assertEqual([("cam-1", 100.0, 160.0)], self.ended)

    def test_falling_again_before_confirmation_extends_the_same_outage(self):
        self.monitor.observe("cam-1", False, now=100)
        offline = self.monitor.observe("cam-1", False, now=130)
        self.monitor.acknowledge("cam-1", "offline", offline[1])
        self.monitor.observe("cam-1", True, now=160)
        self.assertIsNone(self.monitor.observe("cam-1", False, now=165))
        self.assertEqual(("recovered", offline[1], 100), self.monitor.observe("cam-1", True, now=200))

    def test_callback_failure_does_not_break_monitoring(self):
        monitor = CameraHealthMonitor(self.path, on_outage_end=Mock(side_effect=RuntimeError))
        monitor.observe("cam-1", False, now=100)
        self.assertIsNone(monitor.observe("cam-1", True, now=101))


class DeliveryTimeTests(unittest.TestCase):
    def setUp(self):
        self.outbox_path = Path(__file__).parent / f"_telegram_{uuid4().hex}.sqlite3"
        self.addCleanup(self._cleanup_outbox)

    def _cleanup_outbox(self):
        for suffix in ("", "-wal", "-shm"):
            Path(str(self.outbox_path) + suffix).unlink(missing_ok=True)

    @patch.dict("os.environ", {"VIGILAI_TELEGRAM_BOT_TOKEN": "test-token"})
    @patch("integrations.telegram.requests.post")
    def test_alert_delivery_time_is_measured_from_exit_and_not_sent(self, post):
        post.return_value = Mock(status_code=200, json=lambda: {"ok": True, "result": {"message_id": 7}})
        notifier = TelegramNotifier("123", outbox_path=self.outbox_path)
        notifier.metrics = Mock()
        notifier.alert({"case_id": "C-123456789ABC", "ended_at": time.time() - 30})
        notifier.close()

        self.assertNotIn(EVENT_AT_KEY, post.call_args.kwargs["data"])
        notifier.metrics.record.assert_called_once()
        kind = notifier.metrics.record.call_args.args[0]
        fields = notifier.metrics.record.call_args.kwargs
        self.assertEqual("delivery", kind)
        self.assertEqual(("C-123456789ABC", "alert", 1), (fields["case_id"], fields["message"], fields["attempts"]))
        self.assertGreaterEqual(fields["seconds"], 30)
        self.assertLess(fields["seconds"], 60)

    @patch.dict("os.environ", {"VIGILAI_TELEGRAM_BOT_TOKEN": "test-token"})
    @patch("integrations.telegram.requests.post")
    def test_camera_notices_are_not_measured(self, post):
        post.return_value = Mock(status_code=200, json=lambda: {"ok": True, "result": {"message_id": 7}})
        notifier = TelegramNotifier("123", outbox_path=self.outbox_path)
        notifier.metrics = Mock()
        notifier.camera_offline("H-1", "Entrada", 30)
        notifier.close()
        self.assertEqual(1, post.call_count)
        notifier.metrics.record.assert_not_called()


if __name__ == "__main__":
    unittest.main()
