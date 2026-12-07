import json
from contextlib import contextmanager
from copy import deepcopy
from http.server import ThreadingHTTPServer
import os
from pathlib import Path
import shutil
from threading import Thread
import unittest
from unittest.mock import patch
from urllib.error import HTTPError
from urllib.request import Request, urlopen
from uuid import uuid4

from integrations.activation_probe import confirm_probe, local_database
from monitoring_activation import StoreActivation, coverage, direct_destination
from setup_server import SetupHandler


@contextmanager
def state_directory():
    parent = Path(__file__).resolve().parent
    path = parent / f"_activation_{uuid4().hex}"
    path.mkdir()
    try:
        yield path
    finally:
        if path.resolve().parent != parent:
            raise RuntimeError("Diretório de ativação fora dos testes")
        shutil.rmtree(path)


def configuration():
    bounds = [.1, .1, .9, .9]
    return {"capture": {"cameras": [{
        "id": "one", "name": "Loja", "source": "rtsp://camera.local/video",
        "zones": [
            {"type": "door", "name": "Principal", "directions": {
                "entrance": {"coordinates": bounds, "arrow": [.2, .5, .8, .5]},
                "exit": {"coordinates": bounds, "arrow": [.8, .5, .2, .5]},
            }},
            {"type": "products", "coordinates": bounds},
            {"type": "checkout", "coordinates": bounds},
        ],
    }]}, "pilot": {"telegram": {"enabled": True, "chat_id": "-123", "reviewer_id": "42"}}}


class StoreActivationTests(unittest.TestCase):
    def test_directional_coverage_across_cameras(self):
        config = configuration()
        cameras = config["capture"]["cameras"]
        door = cameras[0]["zones"][0]
        second_camera = deepcopy(cameras[0])
        second_camera.update(id="two", name="Acesso auxiliar", source="rtsp://aux.local/video")
        second_door = second_camera["zones"][0]
        second_camera["zones"] = [second_door]
        del second_door["directions"]["entrance"]
        del door["directions"]["exit"]
        cameras.append(second_camera)
        roles, _, _ = coverage(config)
        self.assertTrue(all(roles.values()))
        self.assertEqual(roles["entrance"][0]["camera"], "Loja")
        self.assertEqual(roles["exit"][0]["camera"], "Acesso auxiliar")
        second_camera["enabled"] = False
        self.assertFalse(coverage(config)[0]["exit"])
        second_camera["zones"].append({"type": "exit", "coordinates": [.1, .1, .9, .9]})
        second_camera["enabled"] = True
        second_door["directions"] = {}
        self.assertFalse(coverage(config)[0]["exit"])

    def test_approvals_survive_restart_and_invalidate_independently(self):
        config = configuration()
        with state_directory() as directory:
            store = StoreActivation(directory)
            submitted = {"trajectory": True, "direction": True,
                         "coverage_revision": coverage(config)[1]}
            with self.assertRaisesRegex(ValueError, "responsável"):
                store.save(config, "group1", "pending", submitted, activate=True)
            store.save(config, "group1", "pending", submitted, activate=False)
            store.save(config, "group1", "confirmed", submitted, activate=True)
            restarted = StoreActivation(directory)
            self.assertTrue(restarted.status(config, "group1", "confirmed")["active"])
            camera = config["capture"]["cameras"][0]
            camera["name"] = "Novo nome"
            camera["zones"][0]["name"] = "Nova descrição"
            self.assertTrue(restarted.status(config, "group1", "confirmed")["active"])
            moved_group = restarted.status(config, "group2", "untested")
            self.assertTrue(moved_group["trajectory_approved"])
            self.assertFalse(moved_group["active"])
            camera["zones"][0]["directions"]["exit"]["arrow"] = [.7, .5, .2, .5]
            geometry_changed = restarted.status(config, "group1", "confirmed")
            self.assertFalse(geometry_changed["trajectory_approved"])
            self.assertEqual("confirmed", geometry_changed["telegram_test"])
            with self.assertRaisesRegex(ValueError, "áreas mudaram"):
                restarted.save(config, "group1", "confirmed", submitted, activate=True)

    def test_configurator_rejects_activation_until_bound_reviewer_confirms_clip(self):
        config = configuration()
        server = ThreadingHTTPServer(("127.0.0.1", 0), SetupHandler)
        thread = Thread(target=server.serve_forever, daemon=True)
        thread.start()

        def request(action, data=None):
            url = f"http://127.0.0.1:{server.server_port}/activation/{action}"
            body = json.dumps(data).encode() if data is not None else None
            with urlopen(Request(url, data=body, headers={"Content-Type": "application/json"}), timeout=5) as response:
                return json.load(response)

        try:
            with state_directory() as directory, \
                    patch.dict(os.environ, {"VIGILAI_HUB_URL": "", "VIGILAI_TELEGRAM_BOT_TOKEN": "test"}), \
                    patch("setup_server.ROOT", Path(directory)), patch("setup_server.load_config", return_value=config), \
                    patch("setup_server.test_document", return_value=b"synthetic clip"), \
                    patch("setup_server.TELEGRAM_PAIRING.request", return_value={"message_id": 101}) as telegram:
                status = request("status")
                self.assertFalse(status["active"])
                self.assertTrue(status["coverage_complete"])
                fields = {"coverage_revision": status["coverage_revision"], "trajectory": True, "direction": True}
                self.assertTrue(request("checks", fields)["trajectory_approved"])
                with self.assertRaises(HTTPError) as failure:
                    request("enable", fields)
                self.assertEqual(failure.exception.code, 400)
                failure.exception.close()
                self.assertEqual(request("test", {})["telegram_test"], "pending")
                send_method, payload, files = telegram.call_args.args
                self.assertEqual(send_method, "sendDocument")
                self.assertEqual(payload["chat_id"], "-123")
                self.assertEqual(files["document"][1], b"synthetic clip")
                button = json.loads(payload["reply_markup"])["inline_keyboard"][0][0]
                callback = {"data": button["callback_data"], "from": {"id": 41},
                            "message": {"message_id": 101, "chat": {"id": -123}}}
                with local_database(directory) as db:
                    confirm_probe(db, "local", direct_destination(config)[0], callback)
                self.assertEqual(request("status")["telegram_test"], "pending")
                callback["from"]["id"] = 42
                with local_database(directory) as db:
                    confirm_probe(db, "local", direct_destination(config)[0], callback)
                self.assertTrue(request("enable", fields)["active"])
                config["pilot"]["telegram"]["chat_id"] = "-456"
                status = request("status")
                self.assertFalse(status["active"])
                self.assertTrue(status["trajectory_approved"])
        finally:
            server.shutdown()
            server.server_close()
            thread.join(timeout=5)
