import unittest

from detector.detector import Detection
from events.interactions import InteractionExtractor
from tracking.visits import Association


def detected(track_id, label, box):
    return Detection(track_id, box, 0.95, label, 0)


class InteractionTests(unittest.TestCase):
    def setUp(self):
        self.engine = InteractionExtractor(product_classes=["bottle"])
        self.zones = [
            {"id": "shelf", "type": "products", "coordinates": [0, 0, 0.6, 1]},
            {"id": "checkout", "type": "checkout", "coordinates": [0.7, 0, 1, 1]},
        ]
        self.shape = (100, 100, 3)
        self.first_person = detected(1, "person", (20, 10, 60, 90))
        self.first = {1: Association("P1", "linked")}

    def process(self, detections, associations, when):
        return self.engine.process("cam", detections, associations, self.zones, self.shape, when)

    def test_stationary_item_is_not_a_pickup_but_movement_after_contact_is(self):
        shelf_item = detected(8, "bottle", (40, 35, 50, 45))
        self.assertEqual([], self.process([shelf_item], {}, 1))
        self.assertEqual([], self.process([shelf_item, self.first_person], self.first, 2))
        moved = detected(8, "bottle", (66, 35, 76, 45))
        facts = self.process([moved, self.first_person], self.first, 3)
        self.assertEqual(["pickup"], [item["type"] for item in facts])
        self.assertEqual("P1", facts[0]["visit_id"])

    def test_visible_item_left_on_shelf_is_returned(self):
        item = detected(8, "bottle", (40, 35, 50, 45))
        self.process([item, self.first_person], self.first, 1)
        moved = detected(8, "bottle", (66, 35, 76, 45))
        pickup = self.process([moved, self.first_person], self.first, 2)[0]
        self.assertEqual("pickup", pickup["type"])
        self.assertEqual([], self.process([item], {}, 3))
        returned = self.process([item], {}, 5)
        self.assertEqual(["return"], [fact["type"] for fact in returned])
        self.assertEqual(pickup["item_id"], returned[0]["item_id"])

    def test_same_item_can_transfer_between_two_people(self):
        item = detected(8, "bottle", (40, 35, 50, 45))
        self.process([item, self.first_person], self.first, 1)
        moved = detected(8, "bottle", (66, 35, 76, 45))
        pickup = self.process([moved, self.first_person], self.first, 2)[0]
        second_person = detected(2, "person", (60, 10, 100, 90))
        second = {2: Association("P2", "linked")}
        self.assertFalse(any(fact["type"] == "transfer" for fact in self.process([moved, second_person], second, 3)))
        transfer = self.process([moved, second_person], second, 4)
        transfer = [fact for fact in transfer if fact["type"] == "transfer"]
        self.assertEqual(1, len(transfer))
        self.assertEqual("P2", transfer[0]["to_visit_id"])
        self.assertEqual(pickup["item_id"], transfer[0]["item_id"])

    def test_checkout_presence_uses_global_visit_id(self):
        cashier_person = detected(1, "person", (70, 10, 95, 90))
        facts = self.process([cashier_person], self.first, 10)
        self.assertEqual("checkout_presence", facts[0]["type"])
        self.assertEqual("P1", facts[0]["visit_id"])


if __name__ == "__main__":
    unittest.main()
