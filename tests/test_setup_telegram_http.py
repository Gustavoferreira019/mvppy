from http.server import ThreadingHTTPServer
import json
import threading
import unittest
from unittest.mock import patch
from urllib.error import HTTPError
from urllib.request import Request, urlopen

from setup_server import SetupHandler


class SetupTelegramHTTPTests(unittest.TestCase):
    def test_pair_test_and_disconnect_use_only_bound_group(self):
        config = {"pilot": {"telegram": {"enabled": False, "chat_id": ""}}}
        server = ThreadingHTTPServer(("127.0.0.1", 0), SetupHandler)
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        try:
            base = f"http://127.0.0.1:{server.server_port}"

            def post(route):
                with urlopen(Request(base + route, data=b"", method="POST"), timeout=5) as response:
                    return json.loads(response.read())

            with patch("setup_server.load_config", return_value=config), \
                 patch("setup_server.save_config") as save, \
                 patch("setup_server.TELEGRAM_PAIRING") as pairing:
                pairing.token.return_value = "token-de-teste"
                pairing.start.return_value = {"bot_username": "bot", "command": "/vincular abc"}
                pairing.check.return_value = {"chat_id": "-100123", "title": "Cliente A"}
                with urlopen(base + "/", timeout=5) as response:
                    page = response.read().decode("utf-8")
                self.assertIn("<option value='telegram'>Telegram</option>", page)
                self.assertIn("id='telegramSection'", page)
                self.assertEqual("/vincular abc", post("/telegram/pair")["command"])
                self.assertEqual("linked", post("/telegram/check")["status"])
                self.assertEqual("-100123", config["pilot"]["telegram"]["chat_id"])
                self.assertEqual("sent", post("/telegram/test")["status"])
                self.assertEqual("disconnected", post("/telegram/disconnect")["status"])
                self.assertEqual("", config["pilot"]["telegram"]["chat_id"])
                self.assertEqual(2, save.call_count)
                self.assertEqual("-100123", pairing.request.call_args_list[1].args[1]["chat_id"])
                with self.assertRaises(HTTPError) as rejected:
                    urlopen(Request(base + "/telegram/disconnect", data=b"", method="POST",
                                    headers={"Origin": "https://outro-site.example"}), timeout=5)
                self.assertEqual(403, rejected.exception.code)
        finally:
            server.shutdown()
            server.server_close()
            thread.join(timeout=5)


if __name__ == "__main__":
    unittest.main()
