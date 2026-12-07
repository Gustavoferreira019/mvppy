from pathlib import Path
import json
import shutil
import time
import unittest
from unittest.mock import Mock, patch
from uuid import uuid4

from integrations.telegram import DeliveryError, MAX_DOCUMENT_BYTES, TelegramNotifier
from recording.review import case_path, load_review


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
    def test_review_polling_persists_update_offset(self):
        notifier = TelegramNotifier("-100123", outbox_path=self.outbox_path)
        callback = {"id": "query-1", "data": "review:C-123456789ABC:paid"}
        update = {"update_id": 42, "callback_query": callback}
        def receive(_method, **_kwargs):
            notifier.stop_event.set()
            return [update]
        try:
            with patch.object(notifier, "_request_result", side_effect=receive) as request:
                with patch.object(notifier, "_handle_callback") as handle:
                    notifier._review_loop()
            self.assertEqual("43", notifier.outbox.state_value("callback_offset:-100123"))
            self.assertEqual(callback, handle.call_args.args[0])
            self.assertEqual("getUpdates", request.call_args.args[0])
            self.assertEqual(0, request.call_args.kwargs["data"]["offset"])
        finally:
            notifier.close()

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

    @patch.dict("os.environ", {"VIGILAI_TELEGRAM_BOT_TOKEN": "test-token"})
    @patch("integrations.telegram.requests.post")
    def test_alert_has_context_and_only_bound_telegram_account_can_review(self, post):
        root = Path(__file__).resolve().parent / f"_telegram_review_{uuid4().hex[:8]}"
        case_id = "C-123456789ABC"
        path = case_path(root / "cases", case_id)
        path.parent.mkdir(parents=True)
        path.write_text(json.dumps({"case_id": case_id, "ended_at": time.time(),
                                    "video_status": "ready"}), encoding="utf-8")
        video = path.with_name("evidencia.mp4")
        video.write_bytes(b"video")
        config_path = root / "config.yaml"
        config_path.write_text("pilot:\n  telegram:\n    enabled: true\n    chat_id: '-100123'\n    reviewer_id: '456'\n",
                               encoding="utf-8")
        def response(url, **_kwargs):
            message_id = 321 if url.endswith("/sendDocument") else 320
            return Mock(status_code=200, json=lambda: {"ok": True,
                                                        "result": {"message_id": message_id}})
        post.side_effect = response
        notifier = TelegramNotifier("-100123", outbox_path=self.outbox_path,
                                    store_name="Mercado Azul", reviewer_id="456")
        notifier.config_path = config_path
        notifier.review_directory = root / "cases"
        case = {"case_id": case_id, "ended_at": time.time(),
                "facts": [{"type": "exit", "camera_id": "Saída 1"}],
                "items": [{"reasons": ["totem_nao_observado"]}]}
        try:
            notifier.alert(case)
            notifier.evidence(case, video)
            for _ in range(100):
                if notifier.outbox.sent_message_id(case_id, "evidence") == 321:
                    break
                time.sleep(0.02)
            self.assertEqual(321, notifier.outbox.sent_message_id(case_id, "evidence"))
            sent_alert = next(call.kwargs["data"]["text"] for call in post.call_args_list
                              if call.args[0].endswith("/sendMessage"))
            self.assertIn("Mercado Azul", sent_alert)
            self.assertIn("Totem", sent_alert)
            self.assertIn("Saída 1", sent_alert)
            sent_video = next(call.kwargs["data"] for call in post.call_args_list
                              if call.args[0].endswith("/sendDocument"))
            self.assertIn("inline_keyboard", sent_video["reply_markup"])
            callback = {"id": "q1", "data": f"review:{case_id}:not_paid",
                        "from": {"id": 999},
                        "message": {"message_id": 321,
                                    "chat": {"id": -100123},
                                    "caption": sent_video["caption"]}}
            notifier._handle_callback(callback)
            self.assertEqual({}, load_review(path))
            callback["from"] = {"id": 456}
            notifier._handle_callback(callback)
            notifier._handle_callback(callback)
            review = load_review(path)
            self.assertEqual("not_paid", review["decision"])
            self.assertEqual(1, len(review["history"]))
            self.assertEqual("456", review["reviewed_by"])
            self.assertTrue(any(call.args[0].endswith("/editMessageCaption")
                                for call in post.call_args_list))
        finally:
            notifier.close()
            tests_root = Path(__file__).resolve().parent
            if not root.resolve().is_relative_to(tests_root):
                raise RuntimeError("Diretório de teste fora do workspace")
            shutil.rmtree(root)
