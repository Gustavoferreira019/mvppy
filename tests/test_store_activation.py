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
from events.visit_rules import VisitCaseEngine
from monitoring_activation import (StoreActivation, coverage, direct_destination, scene_outcome, scene_settings,
                                   scene_summary)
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


def record_scenes(store, start, paid_cases=0, unpaid_cases=2, paid=3, unpaid=3):
    """Simulate the core recording exits, as during the installer's scenes."""
    visits = []
    for index in range(paid + unpaid):
        kind = "paid" if index < paid else "unpaid"
        case = index < paid_cases if kind == "paid" else index - paid < unpaid_cases
        visit_id = f"V-{index}"
        store.record_scene_outcome({"visit_id": visit_id, "exit_at": start + 1 + index, "camera": "Loja",
                                    "items": 1, "case": case, "severity": "review" if case else None,
                                    "reasons": ["totem_nao_observado"] if case else []})
        visits.append((visit_id, kind))
    return visits


def run_scenes(store, config, **counts):
    revision = coverage(config)[1]
    start = store.start_scenes(config, {"coverage_revision": revision})["scenes"]["started_at"]
    for visit_id, kind in record_scenes(store, start, **counts):
        store.label_scene(config, {"visit_id": visit_id, "kind": kind})


SITE = {"lighting": True, "signage": True}


class SceneRuleTests(unittest.TestCase):
    def outcomes(self, paid_cases, unpaid_cases):
        items = [{"visit_id": f"P{i}", "case": i < paid_cases} for i in range(3)]
        items += [{"visit_id": f"U{i}", "case": i < unpaid_cases} for i in range(3)]
        labels = {item["visit_id"]: "paid" if item["visit_id"][0] == "P" else "unpaid" for item in items}
        return items, labels

    def test_pass_and_fail_rules(self):
        settings = scene_settings({})
        self.assertEqual({"paid": 3, "unpaid": 3, "min_unpaid_cases": 2}, settings)
        self.assertTrue(scene_summary(settings, *self.outcomes(0, 2))["passed"])
        self.assertTrue(scene_summary(settings, *self.outcomes(0, 3))["passed"])
        one_paid_case = scene_summary(settings, *self.outcomes(1, 3))
        self.assertTrue(one_paid_case["failed"])
        self.assertFalse(one_paid_case["passed"])
        self.assertTrue(scene_summary(settings, *self.outcomes(0, 1))["failed"])

    def test_incomplete_is_neither_passed_nor_failed(self):
        settings = scene_settings({})
        items, labels = self.outcomes(0, 0)
        labels.pop("U2")
        labels.pop("U1")
        summary = scene_summary(settings, items, labels)
        self.assertFalse(summary["passed"] or summary["failed"] or summary["complete"])

    def test_settings_are_configurable_and_clamped(self):
        config = {"pilot": {"activation_scenes": {"paid": 2, "unpaid": 4, "min_unpaid_cases": 9}}}
        self.assertEqual({"paid": 2, "unpaid": 4, "min_unpaid_cases": 4}, scene_settings(config))
        self.assertEqual(3, scene_settings({"pilot": {"activation_scenes": {"paid": "x"}}})["paid"])


class SceneOutcomeTests(unittest.TestCase):
    def fact(self, kind, when, visit, **extra):
        return {"type": kind, "occurred_at": when, "visit_id": visit, "camera_id": "Loja", **extra}

    def test_unpaid_scene_opens_a_review_case(self):
        engine = VisitCaseEngine(minimum_checkout_seconds=15)
        engine.observe(self.fact("pickup", 1, "V1", item_id="I1", label="bottle"))
        outcome = scene_outcome(engine, self.fact("exit", 5, "V1"))
        self.assertEqual({"visit_id": "V1", "exit_at": 5.0, "camera": "Loja", "items": 1, "case": True,
                          "severity": "review", "reasons": ["totem_nao_observado"]}, outcome)

    def test_paid_scene_and_empty_exit_open_no_case(self):
        engine = VisitCaseEngine(minimum_checkout_seconds=15)
        engine.observe(self.fact("pickup", 1, "V2", item_id="I2", label="bottle"))
        for second in range(2, 20):
            engine.observe(self.fact("checkout_presence", second, "V2"))
        paid = scene_outcome(engine, self.fact("exit", 22, "V2"))
        self.assertEqual((1, False, None), (paid["items"], paid["case"], paid["severity"]))
        empty = scene_outcome(engine, self.fact("exit", 23, "V3"))
        self.assertEqual((0, False), (empty["items"], empty["case"]))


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
                         "coverage_revision": coverage(config)[1], **SITE}
            with self.assertRaisesRegex(ValueError, "responsável"):
                store.save(config, "group1", "pending", submitted, activate=True)
            store.save(config, "group1", "pending", submitted, activate=False)
            with self.assertRaisesRegex(ValueError, "cenas de teste"):
                store.save(config, "group1", "confirmed", submitted, activate=True)
            run_scenes(store, config)
            self.assertTrue(store.scene_test_running(config))
            with self.assertRaisesRegex(ValueError, "iluminação"):
                store.save(config, "group1", "confirmed", {**submitted, "signage": False}, activate=True)
            store.save(config, "group1", "confirmed", submitted, activate=True)
            self.assertFalse(store.scene_test_running(config))
            # The labeled scenes are kept in the activation record.
            store.outcomes_path.unlink()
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
                fields = {"coverage_revision": status["coverage_revision"], "trajectory": True, "direction": True,
                          **SITE}
                self.assertTrue(request("checks", fields)["trajectory_approved"])
                started = request("scenes/start", fields)["scenes"]
                self.assertTrue(started["running"])
                store = StoreActivation(directory)
                for visit_id, kind in record_scenes(store, started["started_at"]):
                    scenes = request("scenes/label", {**fields, "visit_id": visit_id, "kind": kind})["scenes"]
                self.assertTrue(scenes["passed"])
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

class SceneTestTests(unittest.TestCase):
    def test_labels_are_limited_and_reset_with_the_areas(self):
        config = configuration()
        with state_directory() as directory:
            store = StoreActivation(directory)
            revision = coverage(config)[1]
            with self.assertRaisesRegex(ValueError, "percurso"):
                store.start_scenes(config, {"coverage_revision": revision})
            store.save(config, "", "untested", {"trajectory": True, "direction": True,
                                                "coverage_revision": revision}, activate=False)
            start = store.start_scenes(config, {"coverage_revision": revision})["scenes"]["started_at"]
            visits = record_scenes(store, start, paid=4, unpaid=0)
            for visit_id, _ in visits[:3]:
                store.label_scene(config, {"visit_id": visit_id, "kind": "paid"})
            with self.assertRaisesRegex(ValueError, "já foram marcadas"):
                store.label_scene(config, {"visit_id": visits[3][0], "kind": "paid"})
            store.label_scene(config, {"visit_id": visits[0][0], "kind": ""})
            store.label_scene(config, {"visit_id": visits[3][0], "kind": "paid"})
            with self.assertRaisesRegex(ValueError, "não encontrada"):
                store.label_scene(config, {"visit_id": "V-desconhecida", "kind": "unpaid"})
            status = store.status(config, "", "untested")
            self.assertEqual(3, status["scenes"]["paid"]["done"])
            config["capture"]["cameras"][0]["zones"][1]["coordinates"] = [.2, .1, .9, .9]
            self.assertFalse(store.scene_test_running(config))
            self.assertIsNone(store.status(config, "", "untested")["scenes"]["started_at"])

    def test_old_results_are_ignored_after_restart(self):
        config = configuration()
        with state_directory() as directory:
            store = StoreActivation(directory)
            revision = coverage(config)[1]
            store.save(config, "", "untested", {"trajectory": True, "direction": True,
                                                "coverage_revision": revision}, activate=False)
            start = store.start_scenes(config, {"coverage_revision": revision})["scenes"]["started_at"]
            record_scenes(store, start)
            store.start_scenes(config, {"coverage_revision": revision})
            self.assertEqual([], store.status(config, "", "untested")["scenes"]["outcomes"])

    def test_activation_saved_before_the_scene_test_stays_active(self):
        config = configuration()
        with state_directory() as directory:
            store = StoreActivation(directory)
            store.write({"coverage": coverage(config)[1], "telegram": "group1", "activated_at": 1})
            status = store.status(config, "group1", "confirmed")
            self.assertTrue(status["active"])
            self.assertTrue(status["legacy_activation"])

