"""Extract cautious item-interaction facts from tracked detections.

Only classes the detector can actually see are considered. Movement and
proximity are hypotheses, so every generated fact is review evidence rather
than a claim that an item was stolen or a transaction did not happen.
"""

from dataclasses import dataclass
from math import hypot
from uuid import uuid4


@dataclass
class ObjectState:
    camera_id: str
    local_track_id: int
    label: str
    origin_zone_id: str
    origin_center: tuple[float, float]
    center: tuple[float, float]
    first_seen: float
    last_seen: float
    contact_visit_id: str | None = None
    contact_at: float | None = None
    item_id: str | None = None
    owner_visit_id: str | None = None
    new_owner_id: str | None = None
    new_owner_count: int = 0
    alone_since: float | None = None
    concealment_reported: bool = False


class InteractionExtractor:
    def __init__(self, product_classes=None, movement_fraction=0.04, contact_seconds=2.0):
        self.product_classes = {str(label).casefold() for label in (product_classes or [
            "bottle", "cup", "laptop", "cell phone",
        ])}
        self.movement_fraction = float(movement_fraction)
        self.contact_seconds = float(contact_seconds)
        self.objects: dict[tuple[str, int], ObjectState] = {}

    def reset_camera(self, camera_id):
        for key in [key for key in self.objects if key[0] == str(camera_id)]:
            self.objects.pop(key, None)

    @staticmethod
    def _center(box):
        return ((box[0] + box[2]) / 2, (box[1] + box[3]) / 2)

    @staticmethod
    def _inside(center, zone, frame_shape):
        height, width = frame_shape[:2]
        x1, y1, x2, y2 = [float(value) for value in zone["coordinates"]]
        return x1 * width <= center[0] <= x2 * width and y1 * height <= center[1] <= y2 * height

    @staticmethod
    def _near_person(center, box):
        x1, y1, x2, y2 = box
        width = x2 - x1
        height = y2 - y1
        return (
            x1 - 0.35 * width <= center[0] <= x2 + 0.35 * width
            and y1 - 0.15 * height <= center[1] <= y2 + 0.15 * height
        )

    def _owner_near(self, center, people):
        candidates = []
        for person, association in people:
            if not self._near_person(center, person.box):
                continue
            pcenter = self._center(person.box)
            scale = max(person.box[2] - person.box[0], person.box[3] - person.box[1], 1)
            candidates.append((hypot(center[0] - pcenter[0], center[1] - pcenter[1]) / scale, association))
        candidates.sort(key=lambda item: item[0])
        if not candidates or (len(candidates) > 1 and candidates[1][0] - candidates[0][0] < 0.15):
            return None
        return candidates[0][1]

    @staticmethod
    def _bag_contains(center, detections, people, owner_visit_id):
        for detection in detections:
            if detection.label.casefold() not in {"backpack", "handbag", "suitcase"}:
                continue
            x1, y1, x2, y2 = detection.box
            if x1 <= center[0] <= x2 and y1 <= center[1] <= y2 and any(
                association.visit_id == owner_visit_id
                and InteractionExtractor._near_person(InteractionExtractor._center(detection.box), person.box)
                for person, association in people
            ):
                return True
        return False

    def process(self, camera_id, detections, associations, zones, frame_shape, observed_at):
        camera_id = str(camera_id)
        now = float(observed_at)
        product_zones = [zone for zone in zones if zone.get("type") == "products"]
        checkout_zones = [zone for zone in zones if zone.get("type") == "checkout"]
        people = [
            (detection, associations[detection.track_id])
            for detection in detections
            if detection.label.casefold() == "person" and detection.track_id in associations
        ]
        facts = []
        for person, association in people:
            if any(self._inside(self._center(person.box), zone, frame_shape) for zone in checkout_zones):
                facts.append({
                    "type": "checkout_presence", "visit_id": association.visit_id,
                    "occurred_at": now, "camera_id": camera_id,
                    "association_status": association.status,
                })

        seen = set()
        for detection in detections:
            if detection.label.casefold() not in self.product_classes or detection.track_id is None:
                continue
            key = camera_id, int(detection.track_id)
            seen.add(key)
            center = self._center(detection.box)
            origin_zone = next(
                (zone for zone in product_zones if self._inside(center, zone, frame_shape)), None
            )
            owner = self._owner_near(center, people)
            state = self.objects.get(key)
            if state is None:
                if origin_zone is None:
                    continue
                state = ObjectState(
                    camera_id, key[1], detection.label, str(origin_zone.get("id", "main")),
                    center, center, now, now,
                )
                self.objects[key] = state
            state.center = center
            state.last_seen = now
            if state.item_id is None:
                if owner is not None:
                    state.contact_visit_id = owner.visit_id
                    state.contact_at = now
                moved = hypot(center[0] - state.origin_center[0], center[1] - state.origin_center[1])
                distance = hypot(frame_shape[1], frame_shape[0])
                if (
                    state.contact_visit_id is not None
                    and state.contact_at is not None
                    and now - state.contact_at <= self.contact_seconds
                    and (moved >= self.movement_fraction * distance or origin_zone is None)
                ):
                    state.item_id = f"I-{uuid4().hex[:12].upper()}"
                    state.owner_visit_id = state.contact_visit_id
                    facts.append({
                        "type": "pickup", "item_id": state.item_id,
                        "visit_id": state.owner_visit_id, "label": state.label,
                        "occurred_at": now, "camera_id": camera_id,
                        "zone_id": state.origin_zone_id,
                        "association_status": owner.status if owner is not None else "uncertain",
                        "observation": "item_moved_after_person_contact",
                    })
                continue

            if owner is not None and owner.visit_id != state.owner_visit_id:
                if state.new_owner_id == owner.visit_id:
                    state.new_owner_count += 1
                else:
                    state.new_owner_id = owner.visit_id
                    state.new_owner_count = 1
                if state.new_owner_count >= 2:
                    facts.append({
                        "type": "transfer", "item_id": state.item_id,
                        "visit_id": state.owner_visit_id, "to_visit_id": owner.visit_id,
                        "occurred_at": now, "camera_id": camera_id,
                        "association_status": owner.status,
                        "observation": "item_near_second_person",
                    })
                    state.owner_visit_id = owner.visit_id
                    state.new_owner_id = None
                    state.new_owner_count = 0
            elif owner is not None:
                state.new_owner_id = None
                state.new_owner_count = 0

            if owner is None:
                state.alone_since = state.alone_since or now
                if now - state.alone_since >= 2.0:
                    distance_from_origin = hypot(
                        center[0] - state.origin_center[0], center[1] - state.origin_center[1]
                    )
                    threshold = self.movement_fraction * hypot(frame_shape[1], frame_shape[0])
                    kind = "return" if origin_zone is not None and distance_from_origin <= threshold else "left_behind"
                    facts.append({
                        "type": kind, "item_id": state.item_id,
                        "visit_id": state.owner_visit_id,
                        "occurred_at": now, "camera_id": camera_id,
                        "observation": "item_visible_without_person",
                    })
                    self.objects.pop(key, None)
            else:
                state.alone_since = None

        for key, state in list(self.objects.items()):
            if key[0] != camera_id or key in seen:
                continue
            if state.item_id is not None and not state.concealment_reported:
                if now - state.last_seen <= self.contact_seconds and self._bag_contains(
                    state.center, detections, people, state.owner_visit_id
                ):
                    state.concealment_reported = True
                    facts.append({
                        "type": "possible_concealment", "item_id": state.item_id,
                        "visit_id": state.owner_visit_id,
                        "occurred_at": now, "camera_id": camera_id,
                        "observation": "item_lost_near_bag",
                    })
            if now - state.last_seen > (1800 if state.item_id else 30):
                self.objects.pop(key, None)
        return facts
