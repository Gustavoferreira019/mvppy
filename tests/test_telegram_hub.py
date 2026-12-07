"""Shared bot enrollment and tenant isolation without Telegram network access."""

import json
from http.server import ThreadingHTTPServer
import shutil
from threading import Thread
import time
import unittest
from urllib.error import HTTPError
from urllib.request import Request, urlopen
from pathlib import Path
from unittest.mock import patch
from uuid import uuid4

from integrations.telegram_hub import HubError, TelegramHub, handler_class
from integrations.outbox import NotificationOutbox, cancel_case_deliveries
from integrations.telegram_hub_client import HubTelegramNotifier
from recording.review import case_path, load_review


class TelegramHubTests(unittest.TestCase):
    def setUp(self):
        self.root = Path(__file__).parent / f"_hub_{uuid4().hex[:8]}"
        self.root.mkdir()
        self.hub = TelegramHub(self.root / "hub.sqlite3", "test-token",
                               {"store_001": "a" * 40, "store_002": "b" * 40})
        self.hub.bot_username = "VigilAITestBot"
        self.next_message = 100
        def telegram(method, data=None, files=None, **_kwargs):
            if method == "getChatMember":
                return {"status": "administrator" if str(data["user_id"]) == "10" else "member"}
            self.next_message += 1
            return {"message_id": self.next_message}
        self.telegram = patch.object(self.hub, "bot_request", side_effect=telegram)
        self.bot = self.telegram.start()

    def tearDown(self):
        self.telegram.stop()
        self.hub.close()
        if not self.root.resolve().is_relative_to(Path(__file__).parent.resolve()):
            raise RuntimeError("Diretório temporário fora dos testes")
        shutil.rmtree(self.root)

    def link(self, installation_id, chat_id):
        link = self.hub.enroll(installation_id, installation_id)["link"]
        code = link.split("startgroup=", 1)[1]
        message = {"text": f"/start@VigilAITestBot {code}", "date": 1,
                   "from": {"id": 10},
                   "chat": {"id": chat_id, "type": "supergroup", "title": installation_id}}
        self.assertTrue(self.hub.handle_message(message))
        self.assertFalse(self.hub.handle_message(message))

    def test_link_routes_two_stores_and_reviews_only_matching_evidence(self):
        self.link("store_001", -1001)
        self.link("store_002", -1002)
        self.assertTrue(self.hub.status("store_001")["linked"])
        binding = self.hub.status("store_001")["binding"]
        self.assertTrue(self.hub.handle_message({"chat": {"id": -1001}, "from": {"id": 10},
            "text": "/revisor@VigilAITestBot", "reply_to_message": {"from": {"id": 42}}}))
        case_id = "C-123456789ABC"
        payload = {"kind": "evidence", "case_id": case_id, "binding": binding,
                   "caption": "Loja 1", "video_b64": "dmlkZW8="}
        with self.assertRaisesRegex(HubError, "Prazo"):
            self.hub.send("store_001", {**payload, "expires_at": time.time() - 1})
        with self.assertRaises(HubError):
            self.hub.send("store_002", payload)
        first = self.hub.send("store_001", payload)
        duplicate = self.hub.send("store_001", payload)
        self.assertEqual(first["message_id"], duplicate["message_id"])
        self.assertTrue(duplicate["duplicate"])
        callback = {"id": "cb1", "data": f"review:store_001:{case_id}:not_paid",
                    "from": {"id": 42}, "message": {"message_id": first["message_id"],
                    "chat": {"id": -1002}, "caption": "Loja 1"}}
        self.hub.handle_callback(callback)
        self.assertEqual([], self.hub.reviews("store_001", 0))
        callback["message"]["chat"]["id"] = -1001
        callback["from"]["id"] = 43
        self.hub.handle_callback(callback)
        self.assertEqual([], self.hub.reviews("store_001", 0))
        callback["from"]["id"] = 42
        self.hub.handle_callback(callback)
        callback["data"] = f"review:store_001:{case_id}:paid"
        self.hub.handle_callback(callback)
        review = self.hub.reviews("store_001", 0)
        self.assertEqual(1, len(review))
        self.assertEqual("not_paid", review[0]["decision"])
        self.assertEqual([], self.hub.reviews("store_002", 0))
        self.assertEqual([], self.hub.reviews("store_001", review[0]["id"]))
        self.assertTrue(self.hub.handle_message({"chat": {"id": -1001}, "from": {"id": 42},
                                                "text": "/clipes", "message_id": 123}))
        self.assertEqual(["123"], self.hub.clip_requests("store_001"))
        self.hub.unbind("store_001")
        self.link("store_001", -1003)
        self.assertEqual([], self.hub.clip_requests("store_001"))
        with self.assertRaises(HubError):
            self.hub.send("store_001", payload)

    def test_activation_clip_confirmation_is_bound_to_current_group_and_reviewer(self):
        self.link("store_001", -1001)
        self.link("store_002", -1002)
        def reviewer(chat, user):
            self.assertTrue(self.hub.handle_message({"chat": {"id": chat}, "from": {"id": 10},
                "text": "/revisor", "reply_to_message": {"from": {"id": user}}}))

        reviewer(-1001, 42)
        reviewer(-1002, 42)
        with patch("integrations.telegram_hub.test_document", return_value=b"synthetic clip"):
            self.assertEqual("pending", self.hub.activation_test("store_001")["activation_test"])
        method, payload, files = self.bot.call_args.args
        self.assertEqual("sendDocument", method)
        self.assertEqual("-1001", payload["chat_id"])
        self.assertEqual(b"synthetic clip", files["document"][1])
        nonce = json.loads(payload["reply_markup"])["inline_keyboard"][0][0]["callback_data"]
        callback = {"id": "callback", "data": nonce, "from": {"id": 42},
                    "message": {"message_id": self.next_message, "chat": {"id": -1002}}}
        self.hub.handle_callback(callback)
        self.assertEqual("untested", self.hub.status("store_002")["activation_test"])
        self.assertEqual("pending", self.hub.status("store_001")["activation_test"])
        callback["message"]["chat"]["id"] = -1001
        self.hub.handle_callback(callback)
        self.assertEqual("confirmed", self.hub.status("store_001")["activation_test"])
        self.assertEqual([], self.hub.reviews("store_001", 0))
        reviewer(-1001, 43)
        self.assertEqual("untested", self.hub.status("store_001")["activation_test"])

    def test_overflow_counted_per_case_and_deleted_evidence_cannot_be_released(self):
        path = self.root / "overflow.sqlite3"
        queue = NotificationOutbox(path)
        try:
            for index in range(12):
                case_id = f"C-{index:012X}"
                with patch("integrations.outbox.time.time", return_value=100):
                    queue.enqueue(case_id, "alert", {"chat_id": "store"})
                    queue.enqueue(case_id, "evidence", {"chat_id": "store"})
            self.assertEqual({"pending": 20, "held": 2, "suppressed": 2}, queue.counts())
            cancel_case_deliveries(path, "C-00000000000A")
            with patch("integrations.outbox.time.time", return_value=3601):
                queue.summarize_overflow("store")
                queue.summarize_overflow("store")
            self.assertEqual(21, queue.counts()["pending"])
            self.assertEqual(1, queue.release_overflow("store", 1))
            self.assertEqual(1, queue.release_overflow("store", 1))
            self.assertEqual(22, queue.counts()["pending"])
            self.assertEqual(0, queue.release_overflow("store", 2))
        finally:
            queue.close()

    def test_authentication_and_link_expiry(self):
        self.assertTrue(self.hub.authenticate("store_001", "a" * 40))
        self.assertFalse(self.hub.authenticate("store_001", "b" * 40))
        link = self.hub.enroll("store_001", "Mercado Azul")["link"]
        self.assertIn("startgroup=", link)
        self.hub.unbind("store_001")
        self.assertFalse(self.hub.status("store_001")["linked"])
        self.assertEqual([], self.hub.db.execute("SELECT * FROM enrollments").fetchall())

    def test_http_requires_installation_key_and_returns_scoped_link(self):
        server = ThreadingHTTPServer(("127.0.0.1", 0), handler_class(self.hub))
        worker = Thread(target=server.serve_forever, daemon=True)
        worker.start()
        try:
            url = f"http://127.0.0.1:{server.server_port}/v1/enroll"
            body = json.dumps({"store_name": "Mercado Azul"}).encode()
            with self.assertRaises(HTTPError) as rejected:
                urlopen(Request(url, data=body, method="POST"), timeout=5)
            self.assertEqual(403, rejected.exception.code)
            headers = {"X-Vigilai-Installation": "store_001", "X-Vigilai-Key": "a" * 40}
            with urlopen(Request(url, data=body, method="POST", headers=headers), timeout=5) as response:
                self.assertIn("startgroup=", json.loads(response.read())["link"])
            with urlopen(Request(f"http://127.0.0.1:{server.server_port}/v1/status",
                                 headers=headers), timeout=5) as response:
                status = json.loads(response.read())
            self.assertEqual("Mercado Azul", status["store_name"])
            self.assertFalse(status["linked"])
        finally:
            server.shutdown()
            server.server_close()
            worker.join(timeout=5)

    def test_installation_sends_evidence_and_receives_review_without_bot_token(self):
        case_id = "C-123456789ABC"
        metadata = case_path(self.root / "cases", case_id)
        metadata.parent.mkdir(parents=True)
        metadata.write_text(json.dumps({"case_id": case_id}), encoding="utf-8")
        video = metadata.with_name("evidencia.mp4")
        video.write_bytes(b"video")
        class Client:
            installation_id = "store_001"
            def __init__(self):
                self.sent = []
            def request(self, method, path, payload=None, **_kwargs):
                if path == "/v1/status":
                    return {"binding": "test-binding"}
                if path == "/v1/clip-requests":
                    return {"requests": []}
                if path.startswith("/v1/reviews"):
                    return {"reviews": [{"id": 1, "case_id": case_id,
                                         "decision": "paid", "actor_id": "42"}]}
                self.sent.append(payload)
                return {"message_id": len(self.sent)}
        client = Client()
        notifier = HubTelegramNotifier(outbox_path=self.root / "outbox.sqlite3",
                                       config_path=self.root / "config.yaml", store_name="Mercado Azul",
                                       review_directory=self.root / "cases", client=client)
        try:
            case = {"case_id": case_id, "ended_at": time.time(), "telegram_binding": "test-binding"}
            notifier.alert(case)
            notifier.evidence(case, video)
            for _ in range(100):
                if len(client.sent) == 2 and load_review(metadata).get("decision") == "paid":
                    break
                time.sleep(0.02)
            self.assertEqual(["alert", "evidence"], [item["kind"] for item in client.sent])
            self.assertEqual("paid", load_review(metadata)["decision"])
            self.assertEqual("42", load_review(metadata)["reviewed_by"])
            self.assertEqual("1", notifier.outbox.state_value("hub_review_offset:store_001"))
        finally:
            notifier.close()


if __name__ == "__main__":
    unittest.main()
