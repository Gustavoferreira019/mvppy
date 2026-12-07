"""Observed crossings of configured doors, tracked independently per person."""

from dataclasses import dataclass
from math import hypot, isfinite


DIRECTIONS = ("entrance", "exit")


def normalize_door(directions):
    if not isinstance(directions, dict) or not directions or set(directions) - set(DIRECTIONS):
        raise ValueError("Configure pelo menos um sentido na porta.")
    result = {}
    for direction, value in directions.items():
        try:
            if not all(isinstance(value[key], (list, tuple)) for key in ("coordinates", "arrow")):
                raise ValueError
            coordinates = [float(number) for number in value["coordinates"]]
            arrow = [float(number) for number in value["arrow"]]
            left, top, right, bottom = coordinates
            ax, ay, bx, by = arrow
        except (KeyError, TypeError, ValueError, OverflowError):
            raise ValueError("Confirme a área e a seta de cada sentido da porta.") from None
        if not (all(isfinite(value) and 0 <= value <= 1 for value in coordinates + arrow)
                and right - left >= .01 and bottom - top >= .01
                and left <= ax <= right and left <= bx <= right
                and top <= ay <= bottom and top <= by <= bottom
                and hypot(bx - ax, by - ay) >= .01):
            raise ValueError("Desenhe uma área válida e uma seta com as duas pontas dentro da área.")
        result[direction] = {"coordinates": coordinates, "arrow": arrow}
    if len(result) == 2:
        entrance, exit = (result[direction] for direction in DIRECTIONS)
        if entrance["coordinates"] == exit["coordinates"]:
            ax, ay, bx, by = entrance["arrow"]
            cx, cy, dx, dy = exit["arrow"]
            if (bx - ax) * (dx - cx) + (by - ay) * (dy - cy) >= 0:
                raise ValueError("Entrada e Saída na mesma área precisam apontar para lados opostos.")
    return result


@dataclass
class DoorSample:
    side: int
    seen_at: float


class DoorCrossing:
    def __init__(self, max_gap_seconds=1.5):
        self.max_gap_seconds = max_gap_seconds
        self.samples = {}

    def reset_camera(self, camera_id):
        self.samples.pop(str(camera_id), None)

    def observe(self, camera_id, detections, associations, zones, frame_shape, observed_at):
        """Yield crossings and visits currently within a directional door."""
        height, width = frame_shape[:2]
        camera_id = str(camera_id)
        now = float(observed_at)
        samples = self.samples.setdefault(camera_id, {})
        for key, sample in tuple(samples.items()):
            if not 0 <= now - sample.seen_at <= self.max_gap_seconds:
                del samples[key]

        gates = {}
        for zone in zones:
            if zone.get("type") != "door":
                continue
            try:
                directions = normalize_door(zone.get("directions"))
            except ValueError:
                continue
            for direction, gate in directions.items():
                gates[(str(zone["id"]), direction)] = (zone, gate)

        facts = []
        inside_visits = set()
        for person in detections:
            if person.label.casefold() != "person" or person.track_id not in associations:
                continue
            association = associations[person.track_id]
            left, _, right, bottom = person.box
            x, y = (left + right) / (2 * width), bottom / height
            for (door_id, direction), (zone, gate) in gates.items():
                key = (person.track_id, association.visit_id, door_id, direction)
                x1, y1, x2, y2 = gate["coordinates"]
                if not (x1 <= x <= x2 and y1 <= y <= y2):
                    samples.pop(key, None)
                    continue
                inside_visits.add(association.visit_id)
                ax, ay, bx, by = gate["arrow"]
                dx, dy = (bx - ax) * width, (by - ay) * height
                length = hypot(dx, dy)
                distance = ((x - (ax + bx) / 2) * width * dx +
                            (y - (ay + by) / 2) * height * dy) / length
                margin = min(max(length * .10, 1), length * .35)
                previous = samples.get(key)
                if abs(distance) <= margin:
                    if previous is not None:
                        previous.seen_at = now
                    continue
                side = 1 if distance > 0 else -1
                samples[key] = DoorSample(side, now)
                if previous is not None and previous.side == -1 and side == 1:
                    facts.append({
                        "type": direction, "visit_id": association.visit_id,
                        "occurred_at": now, "camera_id": camera_id, "track_id": person.track_id,
                        "zone_id": door_id, "zone_name": zone.get("name", "Porta"),
                        "zone": gate["coordinates"], "association_status": association.status,
                        "observation": "directional_door_crossing",
                    })
        return facts, inside_visits
