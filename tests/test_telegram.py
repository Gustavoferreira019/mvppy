from pathlib import Path
import unittest
from unittest.mock import Mock, patch
from uuid import uuid4

from integrations.telegram import DeliveryError, MAX_DOCUMENT_BYTES, TelegramNotifier


class TelegramTests(unittest.TestCase):
    def setUp(self):
        self.outbox_path = Path(__file__).parent / f"_telegram_{uuid4().hex}.sqlite3"
        self.addCleanup(self._cleanup_outbox)

    def _cleanup_outbox(self):
        tests_root = Path(__file__).resolve().parent
        if not self.outbox_path.resolve().is_relative_to(tests_root):
            raise RuntimeError("Fila de teste fora do workspace")
        for suffix in ("", "-wal", "-shm"):
            Path(str(self.outbox_path) + suffix).unlink(missing_ok=True)

    @patch.dict("os.environ", {"VIGILAI_TELEGRAM_BOT_TOKEN": "test-token"})
    @patch("integrations.telegram.requests.post")
    def test_prealert_and_evidence_use_official_bot_methods(self, post):
        post.return_value = Mock(status_code=200, json=lambda: {"ok": True})
        notifier = TelegramNotifier("123", outbox_path=self.outbox_path)
        case = {"case_id": "C-123456789ABC"}
        notifier.alert(case)
        with patch.object(Path, "stat", return_value=Mock(st_size=100)):
            with patch.object(Path, "open", return_value=Mock(__enter__=lambda value: value, __exit__=lambda *args: None)):
                notifier.evidence(case, "sample.mp4")
                notifier.close()
        self.assertEqual(2, post.call_count)
        self.assertTrue(post.call_args_list[0].args[0].endswith("/sendMessage"))
        self.assertTrue(post.call_args_list[1].args[0].endswith("/sendDocument"))

    def test_missing_token_is_explicit(self):
        with patch.dict("os.environ", {}, clear=True):
            with self.assertRaises(ValueError):
                TelegramNotifier("123", outbox_path=self.outbox_path)

    def test_upload_policy_caps_video_at_eight_megabytes(self):
        self.assertEqual(8 * 1024 * 1024, MAX_DOCUMENT_BYTES)

    @patch.dict("os.environ", {"VIGILAI_TELEGRAM_BOT_TOKEN": "test-token"})
    @patch("integrations.telegram.requests.post")
    def test_old_group_is_not_sent_after_rebinding(self, post):
        config_path = self.outbox_path.with_suffix(".yaml")
        config_path.write_text("pilot:\n  telegram:\n    enabled: true\n    chat_id: '-100new'\n", encoding="utf-8")
        self.addCleanup(lambda: config_path.unlink(missing_ok=True))
        notifier = TelegramNotifier("-100old", outbox_path=self.outbox_path, config_path=config_path)
        try:
            with self.assertRaises(DeliveryError) as raised:
                notifier._deliver({"kind": "alert", "payload": '{"chat_id":"-100old","text":"teste"}'})
            self.assertFalse(raised.exception.retryable)
            post.assert_not_called()
        finally:
            notifier.close()

    @patch.dict("os.environ", {"VIGILAI_TELEGRAM_BOT_TOKEN": "test-token"})
    @patch("integrations.telegram.requests.post")
    def test_large_video_sends_local_download_instruction(self, post):
        post.return_value = Mock(status_code=200, json=lambda: {"ok": True})
        notifier = TelegramNotifier("123", outbox_path=self.outbox_path)
        with patch.object(Path, "stat", return_value=Mock(st_size=MAX_DOCUMENT_BYTES + 1)):
            notifier.evidence({"case_id": "C-123456789ABC"}, "large.mp4")
            notifier.close()
        self.assertEqual(1, post.call_count)
        self.assertTrue(post.call_args.args[0].endswith("/sendMessage"))
