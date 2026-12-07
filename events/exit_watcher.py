"""Wait for a person to leave an exit view before closing a visit."""

from dataclasses import dataclass

from .door_crossing import DoorCrossing


@dataclass
class PendingExit:
    visit_id: str
    camera_id: str
    last_seen_at: float
    association_status: str


class ExitWatcher:
    def __init__(self, absence_seconds=3.0):
        self.absence_seconds = float(absence_seconds)
        self.pending: dict[str, PendingExit] = {}
        self.directional = DoorCrossing()
        self.confirmed_exits = []

    def reset_camera(self, camera_id):
        self.directional.reset_camera(camera_id)
        self.confirmed_exits = [
            fact for fact in self.confirmed_exits if fact["camera_id"] != str(camera_id)
        ]
        for visit_id, pending in list(self.pending.items()):
            if pending.camera_id == str(camera_id):
                self.pending.pop(visit_id, None)

    @staticmethod
    def _inside(person, zone, frame_shape):
        height, width = frame_shape[:2]
        x1, y1, x2, y2 = [float(value) for value in zone["coordinates"]]
        left, top, right, bottom = person.box
        center = (left + right) / 2, (top + bottom) / 2
        return x1 * width <= center[0] <= x2 * width and y1 * height <= center[1] <= y2 * height

    def observe(self, camera_id, detections, associations, zones, frame_shape, observed_at):
        crossings, door_visits = self.directional.observe(
            camera_id, detections, associations, zones, frame_shape, observed_at,
        )
        for fact in crossings:
            self.pending.pop(fact["visit_id"], None)
            if fact["type"] == "exit":
                self.confirmed_exits.append(fact)
        exits = [zone for zone in zones if zone.get("type") == "exit"]
        inside_store = [zone for zone in zones if zone.get("type") in {"products", "checkout", "entrance"}]
        for person in detections:
            if person.label.casefold() != "person" or person.track_id not in associations:
                continue
            association = associations[person.track_id]
            visit_id = association.visit_id
            if visit_id in door_visits:
                self.pending.pop(visit_id, None)
                continue
            on_exit = any(self._inside(person, zone, frame_shape) for zone in exits)
            if on_exit:
                self.pending[visit_id] = PendingExit(visit_id, str(camera_id), float(observed_at), association.status)
            elif visit_id in self.pending:
                pending = self.pending[visit_id]
                if pending.camera_id == str(camera_id) or any(
                    self._inside(person, zone, frame_shape) for zone in inside_store
                ):
                    self.pending.pop(visit_id, None)
        return crossings

    def poll(self, now, visits, connected_cameras):
        facts, self.confirmed_exits = self.confirmed_exits, []
        for visit_id, pending in list(self.pending.items()):
            visit = visits.get(visit_id)
            if visit is None:
                self.pending.pop(visit_id, None)
                continue
            if pending.camera_id not in connected_cameras:
                continue
            if now - visit.last_seen < self.absence_seconds:
                continue
            facts.append({
                "type": "exit", "visit_id": visit_id,
                "occurred_at": pending.last_seen_at,
                "camera_id": pending.camera_id,
                "association_status": pending.association_status,
                "observation": "person_left_exit_view_and_was_not_seen_again",
            })
            self.pending.pop(visit_id, None)
        return facts
