from pathlib import Path
import unittest
from uuid import uuid4

from integrations.outbox import NotificationOutbox


class OutboxTests(unittest.TestCase):
    def setUp(self):
        self.path = Path(__file__).parent / f"_outbox_{uuid4().hex}.sqlite3"
        self.addCleanup(self._cleanup_outbox)

    def _cleanup_outbox(self):
        tests_root = Path(__file__).resolve().parent
        if not self.path.resolve().is_relative_to(tests_root):
            raise RuntimeError("Fila de teste fora do workspace")
        for suffix in ("", "-wal", "-shm"):
            Path(str(self.path) + suffix).unlink(missing_ok=True)

    def test_retry_survives_restart_and_enqueue_is_deduplicated(self):
        first = NotificationOutbox(self.path)
        self.assertTrue(first.enqueue("C-123", "alert", {"chat_id": "1", "text": "alerta"}))
        self.assertFalse(first.enqueue("C-123", "alert", {"chat_id": "1", "text": "alerta"}))
        job = first.next_due()
        self.assertEqual("C-123:alert", job["key"])
        first.failed(job["key"], "rede indisponível", retryable=True)
        first.close()

        second = NotificationOutbox(self.path)
        self.assertEqual({"pending": 1}, second.counts())
        second.connection.execute("UPDATE deliveries SET next_attempt_at=0")
        second.connection.commit()
        retry = second.next_due()
        self.assertEqual("C-123:alert", retry["key"])
        self.assertEqual(1, retry["attempts"])
        second.delivered(retry["key"], 123)
        self.assertEqual({"sent": 1}, second.counts())
        second.close()

    def test_inflight_delivery_is_retried_after_crash(self):
        first = NotificationOutbox(self.path)
        first.enqueue("C-456", "alert", {"chat_id": "1", "text": "alerta"})
        first.next_due()
        first.close()
        second = NotificationOutbox(self.path)
        self.assertEqual("C-456:alert", second.next_due()["key"])
        second.close()

    def test_recovery_notice_waits_for_offline_notice(self):
        outbox = NotificationOutbox(self.path)
        outbox.enqueue("H-123", "camera_offline", {"text": "offline"})
        outbox.enqueue("H-123", "camera_recovered", {"text": "recuperada"})
        offline = outbox.next_due()
        self.assertEqual("camera_offline", offline["kind"])
        self.assertIsNone(outbox.next_due())
        outbox.delivered(offline["key"])
        self.assertEqual("camera_recovered", outbox.next_due()["kind"])
        outbox.close()


if __name__ == "__main__":
    unittest.main()
