from http.server import ThreadingHTTPServer
import json
import threading
import unittest
from unittest.mock import patch
from urllib.error import HTTPError
from urllib.parse import urlencode
from urllib.request import Request, urlopen

from setup_server import SetupHandler


class SetupTelegramHTTPTests(unittest.TestCase):
    def test_alert_preferences_validate_quiet_hours(self):
        config = {"pilot": {"telegram": {}}}
        server = ThreadingHTTPServer(("127.0.0.1", 0), SetupHandler)
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        try:
            url = f"http://127.0.0.1:{server.server_port}/telegram/policy"
            with patch("setup_server.load_config", return_value=config), patch("setup_server.save_config") as save:
                with self.assertRaises(HTTPError) as invalid:
                    urlopen(Request(url, data=urlencode({"quiet_hours_start": "22:00"}).encode(),
                                    method="POST"), timeout=5)
                self.assertEqual(400, invalid.exception.code)
                with urlopen(Request(url, data=urlencode({"notify_attention": "1",
                                                       "quiet_hours_start": "22:00",
                                                       "quiet_hours_end": "06:00"}).encode(),
                                     method="POST"), timeout=5) as response:
                    self.assertEqual("saved", json.loads(response.read())["status"])
                self.assertTrue(config["pilot"]["telegram"]["notify_attention"])
                self.assertEqual("06:00", config["pilot"]["telegram"]["quiet_hours_end"])
                save.assert_called_once()
        finally:
            server.shutdown()
            server.server_close()
            thread.join(timeout=5)

    def test_shared_bot_shows_link_and_checks_link_without_manual_pairing(self):
        config = {"store": {"name": "Mercado Azul"}, "pilot": {"telegram": {"enabled": False}}}
        server = ThreadingHTTPServer(("127.0.0.1", 0), SetupHandler)
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        try:
            base = f"http://127.0.0.1:{server.server_port}"
            with patch.dict("os.environ", {"VIGILAI_HUB_URL": "https://hub.example"}), \
                 patch("setup_server.load_config", return_value=config), \
                 patch("setup_server.HubClient") as client:
                client.return_value.request.side_effect = lambda method, path, *_args, **_kwargs: (
                    {"linked": False} if path == "/v1/status" else
                    {"link": "https://t.me/VigilAI_bot?startgroup=unique-code"})
                with urlopen(base + "/", timeout=5) as response:
                    page = response.read().decode("utf-8")
                self.assertIn("Adicionar bot ao grupo desta loja", page)
                self.assertIn("https://t.me/VigilAI_bot?startgroup=unique-code", page)
                self.assertNotIn("Gerar código de vínculo", page)
                with urlopen(base + "/telegram/hub-status", timeout=5) as response:
                    self.assertFalse(json.loads(response.read())["linked"])
                client.return_value.request.side_effect = lambda method, path, *_args, **_kwargs: (
                    {"status": "unbound"} if path == "/v1/unbind" else {"linked": False})
                with urlopen(Request(base + "/telegram/hub-unbind", data=b"", method="POST"),
                             timeout=5) as response:
                    self.assertEqual("unbound", json.loads(response.read())["status"])
        finally:
            server.shutdown()
            server.server_close()
            thread.join(timeout=5)

    def test_store_name_requires_explicit_correction_and_is_read_only_after_save(self):
        config = {"store": {"name": ""}, "pilot": {"telegram": {"enabled": False, "chat_id": ""}}}
        server = ThreadingHTTPServer(("127.0.0.1", 0), SetupHandler)
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        try:
            url = f"http://127.0.0.1:{server.server_port}/telegram/store-name"
            with patch("setup_server.load_config", return_value=config), patch("setup_server.save_config") as save:
                with urlopen(Request(url, data=urlencode({"name": "  Loja  Azul  "}).encode(),
                                     method="POST"), timeout=5) as response:
                    self.assertEqual("Loja Azul", json.loads(response.read())["name"])
                with urlopen(f"http://127.0.0.1:{server.server_port}/", timeout=5) as response:
                    self.assertIn("id='storeName' maxlength='80' value='Loja Azul' readonly",
                                  response.read().decode("utf-8"))
                with self.assertRaises(HTTPError) as rejected:
                    urlopen(Request(url, data=urlencode({"name": "Loja Verde"}).encode(),
                                    method="POST"), timeout=5)
                self.assertEqual(409, rejected.exception.code)
                with urlopen(Request(url, data=urlencode({"name": "Loja Verde", "confirm": "1"}).encode(),
                                     method="POST"), timeout=5):
                    pass
                self.assertEqual("Loja Verde", config["store"]["name"])
                self.assertEqual(2, save.call_count)
        finally:
            server.shutdown()
            server.server_close()
            thread.join(timeout=5)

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
                pairing.check.return_value = {"chat_id": "-100123", "title": "Cliente A",
                                              "reviewer_id": "456", "reviewer_name": "Dono"}
                with urlopen(base + "/", timeout=5) as response:
                    page = response.read().decode("utf-8")
                self.assertIn("<option value='telegram'>Telegram</option>", page)
                self.assertIn("id='telegramSection'", page)
                self.assertEqual("/vincular abc", post("/telegram/pair")["command"])
                self.assertEqual("linked", post("/telegram/check")["status"])
                self.assertEqual("-100123", config["pilot"]["telegram"]["chat_id"])
                self.assertEqual("456", config["pilot"]["telegram"]["reviewer_id"])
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
