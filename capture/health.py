"""Persist camera outage transitions independently from the video stream."""

import json
from pathlib import Path
import time
from uuid import uuid4


class CameraHealthMonitor:
    def __init__(self, path, offline_after_seconds=30):
        self.path = Path(path)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self.offline_after_seconds = max(1.0, float(offline_after_seconds))
        try:
            loaded = json.loads(self.path.read_text(encoding="utf-8"))
            self.outages = loaded if isinstance(loaded, dict) else {}
        except FileNotFoundError:
            self.outages = {}
        except (OSError, ValueError):
            # A corrupt status file must not prevent camera monitoring.
            self.outages = {}

    def _save(self):
        temporary = self.path.with_suffix(".tmp")
        temporary.write_text(json.dumps(self.outages, ensure_ascii=False), encoding="utf-8")
        temporary.replace(self.path)

    def update_active(self, camera_ids):
        active = {str(camera_id) for camera_id in camera_ids}
        removed = set(self.outages) - active
        for camera_id in removed:
            del self.outages[camera_id]
        if removed:
            self._save()

    def observe(self, camera_id, healthy, now=None):
        """Return (kind, outage_id, elapsed) when an alert can be enqueued."""
        camera_id = str(camera_id)
        now = time.time() if now is None else float(now)
        outage = self.outages.get(camera_id)
        if healthy:
            if outage is None:
                return None
            if outage.get("alerted"):
                return "recovered", outage["id"], max(0.0, now - outage["since"])
            del self.outages[camera_id]
            self._save()
            return None
        if outage is None:
            outage = {"id": f"H-{uuid4().hex[:12].upper()}", "since": now, "alerted": False}
            self.outages[camera_id] = outage
            self._save()
        if not outage.get("alerted") and now - outage["since"] >= self.offline_after_seconds:
            return "offline", outage["id"], max(0.0, now - outage["since"])
        return None

    def acknowledge(self, camera_id, kind, outage_id):
        camera_id = str(camera_id)
        outage = self.outages.get(camera_id)
        if outage is None or outage["id"] != outage_id:
            return
        if kind == "offline":
            outage["alerted"] = True
        elif kind == "recovered":
            del self.outages[camera_id]
        else:
            raise ValueError("Transição de câmera desconhecida")
        self._save()
