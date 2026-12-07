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
LOCK = RLock()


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


class StoreActivation:
    def __init__(self, root):
        self.path = Path(root) / "state" / "store-activation.json"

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
        active = approved and confirmed and saved.get("telegram") == destination
        return {"roles": roles, "coverage_revision": geometry, "analysis_enabled": enabled,
                "coverage_complete": complete, "trajectory_approved": approved,
                "telegram_linked": bool(destination), "telegram_test": proof, "active": active,
                "activated_at": saved.get("activated_at") if active else None}

    def invalidate_coverage(self, config):
        with LOCK:
            saved = self.read()
            if not saved.get("coverage"):
                return
            _, geometry, enabled = coverage(config)
            if not enabled or saved["coverage"] != geometry:
                saved.pop("coverage", None)
                saved.pop("telegram", None)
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
            if activate:
                if not destination or proof != "confirmed":
                    raise ValueError("O responsável precisa confirmar o clipe no grupo do Telegram.")
                saved.update(telegram=destination, activated_at=int(time()))
            elif not status["trajectory_approved"]:
                saved.pop("telegram", None)
            self.write(saved)
            return self.status(config, destination, proof, saved=saved)
