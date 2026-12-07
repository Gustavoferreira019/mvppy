import os
import time
import unittest
from unittest.mock import patch

from integrations.telegram_pairing import TelegramPairing, TelegramPairingError


class TelegramPairingTests(unittest.TestCase):
    @patch.dict(os.environ, {"VIGILAI_TELEGRAM_BOT_TOKEN": "token-de-teste"})
    @patch("integrations.telegram_pairing.requests.post")
    def test_pairs_only_recent_group_command(self, post):
        def reply(url, data, timeout):
            response = type("Response", (), {"status_code": 200})()
            if url.endswith("/getMe"):
                response.json = lambda: {"ok": True, "result": {"username": "vigil_teste_bot"}}
            else:
                response.json = lambda: {"ok": True, "result": [
                    {"message": {"date": time.time(), "text": f"/vincular {pairing.code}",
                                 "chat": {"type": "private", "id": 1}}},
                    {"message": {"date": time.time(), "text": f"/vincular@vigil_teste_bot {pairing.code}",
                                 "chat": {"type": "supergroup", "id": -100123, "title": "Loja A"},
                                 "from": {"id": 456, "first_name": "Responsável"}}},
                ]}
            return response

        post.side_effect = reply
        pairing = TelegramPairing()
        started = pairing.start()
        self.assertEqual("vigil_teste_bot", started["bot_username"])
        self.assertEqual({"chat_id": "-100123", "title": "Loja A",
                          "reviewer_id": "456", "reviewer_name": "Responsável"}, pairing.check())
        with self.assertRaises(TelegramPairingError):
            pairing.check()

    def test_missing_token_is_explicit(self):
        with patch.dict(os.environ, {}, clear=True):
            with self.assertRaisesRegex(TelegramPairingError, "VIGILAI_TELEGRAM_BOT_TOKEN"):
                TelegramPairing().start()

    @patch.dict(os.environ, {"VIGILAI_TELEGRAM_BOT_TOKEN": "token-de-teste"})
    @patch("integrations.telegram_pairing.requests.post")
    def test_transport_error_does_not_expose_token(self, post):
        import requests
        post.side_effect = requests.RequestException("https://api.telegram.org/bottoken-de-teste/getMe")
        with self.assertRaises(TelegramPairingError) as raised:
            TelegramPairing().start()
        self.assertNotIn("token-de-teste", str(raised.exception))


if __name__ == "__main__":
    unittest.main()
