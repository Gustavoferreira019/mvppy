"""Persistent commissioning checks shared by the configurator and the core."""

import hashlib
import json
import os
from pathlib import Path
import secrets
from math import isfinite
from threading import RLock
from time import time

from events.door_crossing import normalize_door


ROLES = {"entrance": "Entrada", "products": "Produtos", "checkout": "Totem", "exit": "Saída"}
CHECKS = ("trajectory", "direction")
# Confirmações presenciais da seção 9 (checklist de ativação).
SITE_CHECKS = ("lighting", "signage")
SCENE_KINDS = ("paid", "unpaid")
SCENE_DEFAULTS = {"paid": 3, "unpaid": 3, "min_unpaid_cases": 2}
# Activations saved before the scene test keep working; any new activation
# (or a re-activation after the areas change) goes through the full checklist.
CHECKLIST_VERSION = 2
MAX_SCENE_OUTCOMES = 200
LOCK = RLock()


def scene_settings(config):
    """Scenes the installer runs before activation (pilot.activation_scenes).

    Paid scenes must not open a case; at least min_unpaid_cases of the unpaid
    scenes must. The system does not catch every theft, so requiring all of
    them would fail good installations.
    """
    values = (config.get("pilot") or {}).get("activation_scenes") or {}
    settings = {}
    for key, default in SCENE_DEFAULTS.items():
        try:
            settings[key] = max(0, int(values.get(key, default)))
        except (TypeError, ValueError):
            settings[key] = default
    settings["paid"] = max(1, settings["paid"])
    settings["unpaid"] = max(1, settings["unpaid"])
    settings["min_unpaid_cases"] = min(max(1, settings["min_unpaid_cases"]), settings["unpaid"])
    return settings


def scene_summary(settings, outcomes, labels):
    """Count the labeled scenes and decide whether the test passed."""
    by_visit = {item["visit_id"]: item for item in outcomes}
    counts = {kind: {"done": 0, "cases": 0, "required": settings[kind]} for kind in SCENE_KINDS}
    for visit_id, kind in labels.items():
        outcome = by_visit.get(visit_id)
        if outcome is None or kind not in counts:
            continue
        counts[kind]["done"] += 1
        counts[kind]["cases"] += bool(outcome.get("case"))
    paid, unpaid = counts["paid"], counts["unpaid"]
    complete = paid["done"] >= paid["required"] and unpaid["done"] >= unpaid["required"]
    failed = paid["cases"] > 0 or (
        unpaid["done"] >= unpaid["required"] and unpaid["cases"] < settings["min_unpaid_cases"])
    return {"paid": paid, "unpaid": unpaid, "min_unpaid_cases": settings["min_unpaid_cases"],
            "complete": complete, "failed": failed, "passed": complete and not failed}


def revision(data):
    return hashlib.sha256(json.dumps(data, sort_keys=True).encode()).hexdigest()


def coverage(config):
    roles = {role: [] for role in ROLES}
    geometry = []
    for camera in (config.get("capture") or {}).get("cameras") or []:
        if camera.get("enabled", True) in (False, 0, "false", "0"):
            continue
        source = camera.get("source")
        if not isinstance(source, str) or not source.lower().startswith(
            ("rtsp://", "rtsps://", "rtmp://", "rtmps://")
        ):
            continue
        name = camera.get("name") or "Câmera"
        zones = camera.get("zones") or [{
            "type": camera.get("zone_type"), "coordinates": camera.get("zone"),
            "name": camera.get("zone_name"),
        }]
        for zone in zones:
            kind = zone.get("type")
            if kind == "door":
                try:
                    directions = normalize_door(zone.get("directions"))
                except ValueError:
                    continue
            elif kind in ("products", "checkout"):
                try:
                    coordinates = [float(value) for value in zone.get("coordinates")]
                    x1, y1, x2, y2 = coordinates
                except (TypeError, ValueError, OverflowError):
                    continue
                if not (all(isfinite(value) for value in coordinates)
                        and 0 <= x1 < x2 <= 1 and 0 <= y1 < y2 <= 1):
                    continue
                directions = {kind: {"coordinates": coordinates}}
            else:
                continue
            for role, shape in directions.items():
                roles[role].append({"camera": name, "area": zone.get("name") or ROLES[role]})
                geometry.append(revision([camera.get("id") or source, source, role, shape]))
    pilot = config.get("pilot") or {}
    available = bool(pilot.get("enabled", True) and (config.get("tracking") or {}).get("enabled", True))
    return roles, revision(sorted(geometry)), available


def direct_destination(config):
    values = (config.get("pilot") or {}).get("telegram") or {}
    token_env = str(values.get("token_env") or "VIGILAI_TELEGRAM_BOT_TOKEN")
    token = os.environ.get(token_env, "").strip()
    chat = str(values.get("chat_id") or "")
    reviewer = str(values.get("reviewer_id") or "")
    identity = (revision(["direct", chat, reviewer, token, values.get("linked_at", "")])
                if values.get("enabled") and chat and reviewer and token else "")
    return identity, chat, reviewer, token_env


def hub_destination(client, status):
    binding = status.get("binding")
    reviewer = status.get("reviewer_id")
    return revision(["hub", client.url, client.installation_id, binding, reviewer]) if binding and reviewer else ""


def scene_outcome(engine, exit_fact):
    """Evaluate an exit with the case engine and describe it for the scene test.

    The engine is the same one that runs in production, so a scene opens a
    case exactly when a real exit would; the case itself is discarded.
    """
    visit_id = exit_fact.get("visit_id")
    held = sum(1 for item in engine.items.values() if item.owner_visit_id == visit_id and item.status == "held")
    case = engine.observe(exit_fact)
    reasons = sorted({reason for item in (case or {}).get("items", []) for reason in item["reasons"]})
    return {"visit_id": visit_id, "exit_at": float(exit_fact["occurred_at"]), "camera": exit_fact.get("camera_id"),
            "items": held, "case": case is not None, "severity": case["severity"] if case else None,
            "reasons": reasons}


class StoreActivation:
    def __init__(self, root):
        self.path = Path(root) / "state" / "store-activation.json"
        # Written by the core during the scene test, read by the configurator.
        self.outcomes_path = Path(root) / "state" / "activation-scenes.jsonl"

    def read(self):
        try:
            data = json.loads(self.path.read_text(encoding="utf-8"))
            return data if isinstance(data, dict) else {}
        except (OSError, ValueError):
            return {}

    def status(self, config, destination, proof, *, saved=None):
        roles, geometry, enabled = coverage(config)
        saved = self.read() if saved is None else saved
        complete = enabled and all(roles.values())
        approved = complete and saved.get("coverage") == geometry
        confirmed = bool(destination and proof == "confirmed")
        scenes = self._scenes(config, saved, geometry, approved)
        site = {check: bool((saved.get("site") or {}).get(check)) for check in SITE_CHECKS}
        legacy = bool(saved.get("activated_at")) and saved.get("checklist") != CHECKLIST_VERSION
        checklist = legacy or (scenes["passed"] and all(site.values()))
        active = approved and confirmed and saved.get("telegram") == destination and checklist
        return {"roles": roles, "coverage_revision": geometry, "analysis_enabled": enabled,
                "coverage_complete": complete, "trajectory_approved": approved,
                "telegram_linked": bool(destination), "telegram_test": proof, "active": active,
                "activated_at": saved.get("activated_at") if active else None,
                "scenes": scenes, "site": site, "legacy_activation": legacy and active}

    def _scenes(self, config, saved, geometry, approved):
        settings = scene_settings(config)
        record = saved.get("scenes") or {}
        current = approved and record.get("coverage") == geometry
        if current and record.get("finished"):
            # Recorded at activation: the result of the test, kept as evidence.
            outcomes = list(record.get("outcomes") or [])
        else:
            outcomes = self.scene_outcomes(record.get("started_at")) if current else []
        labels = dict(record.get("labels") or {}) if current else {}
        return {"running": bool(current and not record.get("finished")), "started_at": record.get("started_at") if current else None,
                "outcomes": outcomes[-30:][::-1], "labels": labels, "settings": settings,
                **scene_summary(settings, outcomes, labels)}

    def scene_test_running(self, config):
        """True while the core should evaluate exits for the scene test instead of sending alerts."""
        saved = self.read()
        roles, geometry, enabled = coverage(config)
        record = saved.get("scenes") or {}
        return bool(enabled and all(roles.values()) and saved.get("coverage") == geometry
                    and record.get("coverage") == geometry and record.get("started_at")
                    and not record.get("finished"))

    def scene_outcomes(self, started_at):
        if not started_at:
            return []
        try:
            lines = self.outcomes_path.read_text(encoding="utf-8").splitlines()
        except OSError:
            return []
        outcomes = []
        for line in lines[-MAX_SCENE_OUTCOMES:]:
            try:
                item = json.loads(line)
            except ValueError:
                continue
            if isinstance(item, dict) and item.get("visit_id") and float(item.get("exit_at") or 0) >= started_at:
                outcomes.append(item)
        return outcomes

    def record_scene_outcome(self, outcome):
        """Append one exit evaluated during the scene test (called by the core)."""
        self.outcomes_path.parent.mkdir(parents=True, exist_ok=True)
        with self.outcomes_path.open("a", encoding="utf-8") as output:
            output.write(json.dumps(outcome, ensure_ascii=False) + "\n")

    def start_scenes(self, config, submitted):
        """Start (or restart) the scene test; previous results are discarded."""
        with LOCK:
            saved = self.read()
            _, geometry, _ = coverage(config)
            if submitted.get("coverage_revision") != geometry:
                raise ValueError("As áreas mudaram. Atualize o checklist e refaça o teste de percurso.")
            if saved.get("coverage") != geometry:
                raise ValueError("Salve os testes de percurso antes das cenas de teste.")
            saved["scenes"] = {"coverage": geometry, "started_at": time(), "labels": {}}
            self.outcomes_path.unlink(missing_ok=True)
            self.write(saved)
            return saved

    def label_scene(self, config, submitted):
        """Mark an evaluated exit as a paid or unpaid scene, or clear the mark."""
        with LOCK:
            saved = self.read()
            _, geometry, _ = coverage(config)
            record = saved.get("scenes") or {}
            if not record.get("started_at") or record.get("coverage") != geometry or saved.get("coverage") != geometry:
                raise ValueError("Inicie as cenas de teste de novo: as áreas mudaram.")
            visit_id = str(submitted.get("visit_id") or "")
            kind = submitted.get("kind")
            if not any(item["visit_id"] == visit_id for item in self.scene_outcomes(record["started_at"])):
                raise ValueError("Saída não encontrada no teste atual.")
            labels = dict(record.get("labels") or {})
            if kind in SCENE_KINDS:
                settings = scene_settings(config)
                used = sum(1 for other, value in labels.items() if value == kind and other != visit_id)
                if used >= settings[kind]:
                    raise ValueError("Todas as cenas desse tipo já foram marcadas. Desmarque uma para trocar.")
                labels[visit_id] = kind
            elif kind in (None, ""):
                labels.pop(visit_id, None)
            else:
                raise ValueError("Tipo de cena inválido.")
            record["labels"] = labels
            saved["scenes"] = record
            self.write(saved)
            return saved

    def invalidate_coverage(self, config):
        with LOCK:
            saved = self.read()
            if not saved.get("coverage"):
                return
            _, geometry, enabled = coverage(config)
            if not enabled or saved["coverage"] != geometry:
                saved.pop("coverage", None)
                saved.pop("telegram", None)
                saved.pop("scenes", None)
                self.write(saved)

    def write(self, saved):
        self.path.parent.mkdir(parents=True, exist_ok=True)
        temporary = self.path.with_suffix(f".{secrets.token_hex(6)}.tmp")
        try:
            temporary.write_text(json.dumps(saved), encoding="utf-8")
            os.replace(temporary, self.path)
        finally:
            temporary.unlink(missing_ok=True)

    def save(self, config, destination, proof, submitted, *, activate):
        with LOCK:
            saved = self.read()
            status = self.status(config, destination, proof, saved=saved)
            if submitted.get("coverage_revision") != status["coverage_revision"]:
                raise ValueError("As áreas mudaram. Atualize o checklist e refaça o teste de percurso.")
            if not status["coverage_complete"]:
                raise ValueError("Habilite a análise e configure Entrada, Produtos, Totem e Saída.")
            if all(submitted.get(check) is True for check in CHECKS):
                saved["coverage"] = status["coverage_revision"]
            elif not status["trajectory_approved"]:
                raise ValueError("Confirme os dois testes de percurso.")
            saved["site"] = {check: submitted.get(check) is True for check in SITE_CHECKS}
            if activate:
                if not destination or proof != "confirmed":
                    raise ValueError("O responsável precisa confirmar o clipe no grupo do Telegram.")
                scenes = self.status(config, destination, proof, saved=saved)["scenes"]
                if not scenes["passed"]:
                    raise ValueError("Conclua as cenas de teste com resultado aprovado antes de ativar.")
                if not all(saved["site"].values()):
                    raise ValueError("Confirme a iluminação e a placa de aviso de monitoramento.")
                labeled = set(saved["scenes"].get("labels") or {})
                saved["scenes"].update(finished=True, outcomes=[
                    item for item in self.scene_outcomes(saved["scenes"]["started_at"])
                    if item["visit_id"] in labeled])
                saved.update(telegram=destination, activated_at=int(time()), checklist=CHECKLIST_VERSION)
            elif not status["trajectory_approved"]:
                saved.pop("telegram", None)
            self.write(saved)
            return self.status(config, destination, proof, saved=saved)
