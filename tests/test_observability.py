import logging
from datetime import datetime, timedelta
from pathlib import Path
import shutil
import sys
import unittest
from unittest.mock import patch
from uuid import uuid4

from capture.redaction import redact_text
from launcher import ChildOutputLog
from observability import logging_setup


TEST_DIR = Path(__file__).resolve().parent


class ObservabilityTests(unittest.TestCase):
    def test_rtmp_channel_key_is_redacted(self):
        secret = "a" * 48
        self.assertNotIn(secret, redact_text(f"path live/{secret} online"))

    def setUp(self):
        self.directory = TEST_DIR / f"_logging_{uuid4().hex[:8]}"
        self.directory.mkdir()
        self.addCleanup(shutil.rmtree, self.directory)

    def test_process_log_redacts_credentials_and_rotates(self):
        with patch.object(logging_setup, "SEGMENT_LIMIT", 250), \
                patch.object(logging_setup, "FAMILY_LIMIT", 350):
            handler = logging_setup.configure_logging(self.directory, "test", persist=True)
            root = logging.getLogger()
            try:
                logger = logging.getLogger("vigilai.test")
                for index in range(5):
                    logger.info("Diagnóstico %s %s", index, "x" * 70)
                logger.warning("Falha na fonte rtsp://admin:segredo@camera.local/live")
            finally:
                root.removeHandler(handler)
                handler.close()
            files = list((self.directory / "logs").glob("test-*.log"))
            self.assertLessEqual(len(files), 3)
            content = "\n".join(file.read_text(encoding="utf-8") for file in files)
            self.assertIn("Falha na fonte <fonte-de-rede>", content)
            self.assertNotIn("segredo", content)

    def test_development_uses_console_without_creating_log_files(self):
        self.assertIsNone(logging_setup.configure_logging(self.directory, "dev", persist=False))
        self.assertFalse((self.directory / "logs").exists())

    def test_expired_daily_file_is_removed(self):
        logs = self.directory / "logs"
        logs.mkdir()
        old = logs / "test-2020-01-01-000.log"
        old.write_text("old", encoding="utf-8")
        handler = logging_setup.DatedSizeLogHandler(logs, "test")
        handler.close()
        self.assertFalse(old.exists())

    def test_new_day_starts_a_new_file(self):
        class Clock(datetime):
            current = datetime.now().astimezone()

            @classmethod
            def now(cls, tz=None):
                return cls.current

        with patch.object(logging_setup, "datetime", Clock):
            handler = logging_setup.DatedSizeLogHandler(self.directory / "logs", "test")
            handler.setFormatter(logging.Formatter("%(message)s"))
            try:
                handler.emit(logging.makeLogRecord({"msg": "primeiro dia"}))
                Clock.current += timedelta(days=1)
                handler.emit(logging.makeLogRecord({"msg": "segundo dia"}))
            finally:
                handler.close()
        self.assertEqual(len(list((self.directory / "logs").glob("test-*.log"))), 2)

    def test_launcher_captures_child_output_with_redaction(self):
        sink = ChildOutputLog("test", self.directory / "stdio.log")
        try:
            process = sink.start([sys.executable, "-c", "print('rtsp://admin:segredo@camera.local/live')"])
            self.assertEqual(process.wait(timeout=5), 0)
        finally:
            sink.close()
        files = list(self.directory.glob("stdio-*.log"))
        self.assertEqual(len(files), 1)
        content = files[0].read_text(encoding="utf-8")
        self.assertIn("<fonte-de-rede>", content)
        self.assertNotIn("segredo", content)


if __name__ == "__main__":
    unittest.main()
