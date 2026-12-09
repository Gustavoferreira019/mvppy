"""Fato "mão na mochila/bolsa": o punho da pessoa dentro da caixa de uma bolsa.

O detector genérico não reconhece a maioria dos produtos de um minimercado
(seção 10 da proposta v0.4), então este fato olha o gesto, não o produto. Num
conjunto público de vídeos encenados (MNNIT, 182 vídeos), o punho dentro da
caixa de uma mochila/bolsa em pelo menos 2 análises marcou 58% dos furtos e 12%
dos vídeos normais. É um indício para revisão, nunca uma prova.
"""

from collections import deque

from detector.pose import LEFT_WRIST, RIGHT_WRIST
from events.interactions import InteractionExtractor


BAG_LABELS = {"backpack", "handbag", "suitcase"}


class HandInBagDetector:
    def __init__(self, bag_confidence=0.35, keypoint_confidence=0.5, min_observations=2,
                 window_seconds=10.0, products_zone_seconds=60.0, require_products_zone=True,
                 margin=0.05):
        self.bag_confidence = float(bag_confidence)
        self.keypoint_confidence = float(keypoint_confidence)
        self.min_observations = max(1, int(min_observations))
        self.window_seconds = float(window_seconds)
        self.products_zone_seconds = float(products_zone_seconds)
        self.require_products_zone = bool(require_products_zone)
        self.margin = float(margin)
        self.observations = {}      # visit_id -> deque de horários com o punho na bolsa
        self.products_seen = {}     # visit_id -> último horário perto da área Produtos
        self.reported = {}          # visit_id -> horário em que o fato foi emitido

    def reset_camera(self, camera_id):
        # O estado é por visita (que atravessa câmeras); nada a descartar por câmera.
        return None

    def reset(self):
        self.observations.clear()
        self.products_seen.clear()
        self.reported.clear()

    def _inside(self, point, box):
        x, y = point
        x1, y1, x2, y2 = box
        width, height = x2 - x1, y2 - y1
        return (x1 - self.margin * width <= x <= x2 + self.margin * width
                and y1 - self.margin * height <= y <= y2 + self.margin * height)

    @staticmethod
    def _touches_zone(box, zone, frame_shape):
        height, width = frame_shape[:2]
        x1, y1, x2, y2 = [float(value) for value in zone["coordinates"]]
        return not (box[2] < x1 * width or box[0] > x2 * width or box[3] < y1 * height or box[1] > y2 * height)

    def _wrist_in_bag(self, person, bags):
        points = person.keypoints or ()
        for index in (LEFT_WRIST, RIGHT_WRIST):
            if index >= len(points) or points[index][2] <= self.keypoint_confidence:
                continue
            wrist = points[index][:2]
            if any(self._inside(wrist, bag.box) for bag in bags):
                return True
        return False

    def process(self, camera_id, detections, associations, zones, frame_shape, observed_at, bags=None):
        """Emit hand_in_bag facts; ``bags`` are untracked bag detections, when available."""
        now = float(observed_at)
        product_zones = [zone for zone in zones if zone.get("type") == "products"]
        bags = [item for item in (detections if bags is None else bags)
                if item.label.casefold() in BAG_LABELS and item.conf >= self.bag_confidence]
        facts = []
        for person in detections:
            if person.label.casefold() != "person" or person.track_id not in associations:
                continue
            association = associations[person.track_id]
            visit_id = association.visit_id
            if any(self._touches_zone(person.box, zone, frame_shape) for zone in product_zones):
                self.products_seen[visit_id] = now
            near = [bag for bag in bags if InteractionExtractor._near_person(
                InteractionExtractor._center(bag.box), person.box)]
            if not near or not self._wrist_in_bag(person, near):
                continue
            history = self.observations.setdefault(visit_id, deque())
            history.append(now)
            while history and now - history[0] > self.window_seconds:
                history.popleft()
            if len(history) < self.min_observations or visit_id in self.reported:
                continue
            last_products = self.products_seen.get(visit_id)
            if self.require_products_zone and (
                    last_products is None or now - last_products > self.products_zone_seconds):
                continue
            self.reported[visit_id] = now
            facts.append({
                "type": "hand_in_bag", "visit_id": visit_id,
                "occurred_at": now, "camera_id": str(camera_id),
                "association_status": association.status,
                "observation": "wrist_inside_bag", "observations": len(history),
            })
        self._expire(now)
        return facts

    def _expire(self, now, max_age=1800.0):
        for store in (self.observations, self.products_seen, self.reported):
            for visit_id in list(store):
                value = store[visit_id]
                last = value[-1] if isinstance(value, deque) and value else value
                if not isinstance(last, (int, float)) or now - last > max_age:
                    store.pop(visit_id, None)
