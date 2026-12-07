from datetime import datetime, timezone
import re


class EventEngine:
    """Transforma detecções configuradas em eventos explicáveis."""

    def __init__(self, zone, cooldown_seconds: float = 10.0, classes=None, zones=None, camera_id=None):
        self.zone = tuple(float(value) for value in zone)
        self.cooldown_seconds = float(cooldown_seconds)
        self.allowed_classes = {
            str(value).strip().casefold()
            for value in (classes or [])
            if str(value).strip()
        }
        self.zones = zones or [{
            "id": "main",
            "name": "Área monitorada",
            "type": "interest",
            "coordinates": list(self.zone),
        }]
        self._zone_by_detection = {}
        self._last_event_at = {}
        self.camera_id = camera_id

    def reset_tracks(self):
        """Remove IDs locais antigos apos uma reconexao da camera."""
        self._zone_by_detection.clear()
        self._last_event_at.clear()

    def process(self, detections, frame_shape):
        height, width = frame_shape[:2]
        current_zones = {}
        events = []
        now = datetime.now(timezone.utc)

        for index, detection in enumerate(detections):
            left, top, right, bottom = detection.box
            center = ((left + right) / 2, (top + bottom) / 2)
            label = detection.label.casefold()
            if self.allowed_classes and label not in self.allowed_classes:
                continue

            matching_zones = []
            for configured_zone in self.zones:
                if configured_zone.get("type") == "door":
                    continue
                coordinates = configured_zone.get("coordinates", self.zone)
                zx1, zy1, zx2, zy2 = [float(value) for value in coordinates]
                candidate = (zx1 * width, zy1 * height, zx2 * width, zy2 * height)
                if candidate[0] <= center[0] <= candidate[2] and candidate[1] <= center[1] <= candidate[3]:
                    matching_zones.append(configured_zone)
            detection_key = (
                f"{label}:{detection.track_id}"
                if detection.track_id is not None
                else f"{label}:anonymous-{index}"
            )
            if not matching_zones:
                continue
            current_zones[detection_key] = {str(zone.get("id", "main")) for zone in matching_zones}
            previous_zone_ids = self._zone_by_detection.get(detection_key, set())
            for matching_zone in matching_zones:
                zone_id = str(matching_zone.get("id", "main"))
                event_key = f"{detection_key}:{zone_id}"
                previous = self._last_event_at.get(event_key)
                elapsed = (now - previous).total_seconds() if previous else None
                # Uma detecção pode estar em Produtos e Totem ao mesmo tempo.
                if zone_id in previous_zone_ids or (elapsed is not None and elapsed < self.cooldown_seconds):
                    continue
                event_label = re.sub(r"[^a-z0-9]+", "_", label).strip("_") or "objeto"
                events.append({
                    "type": f"{event_label}_in_restricted_zone",
                    "camera_id": self.camera_id,
                    "label": detection.label,
                    "class_id": detection.class_id,
                    "track_id": detection.track_id,
                    "confidence": detection.conf,
                    "zone": list(matching_zone.get("coordinates", self.zone)),
                    "zone_id": zone_id,
                    "zone_name": matching_zone.get("name", "Área monitorada"),
                    "zone_type": matching_zone.get("type", "interest"),
                    "occurred_at": now.isoformat(),
                })
                self._last_event_at[event_key] = now

        self._zone_by_detection = current_zones
        return events
