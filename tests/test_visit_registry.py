import unittest
from dataclasses import dataclass

import numpy as np

from tracking.visits import VisitRegistry


@dataclass
class Person:
    track_id: int
    box: tuple
    label: str = "person"


class FeatureFromBox:
    def extract(self, _frame, box):
        vector = np.asarray(box[:2], dtype=np.float32)
        return vector / np.linalg.norm(vector)


class VisitRegistryTests(unittest.TestCase):
    def setUp(self):
        self.registry = VisitRegistry(
            FeatureFromBox(), min_similarity=0.9, min_margin=0.08,
            max_gap_seconds=30, sample_interval_seconds=0,
        )
        self.frame = np.zeros((200, 200, 3), dtype=np.uint8)

    def test_two_people_keep_distinct_ids_across_cameras(self):
        first = self.registry.observe("entrance", [
            Person(1, (1, 0, 40, 150)),
            Person(2, (0, 1, 40, 150)),
        ], self.frame, 100)
        later = self.registry.observe("shelf", [
            Person(7, (1, 0.01, 40, 150)),
            Person(8, (0.01, 1, 40, 150)),
        ], self.frame, 102)
        self.assertNotEqual(first[1].visit_id, first[2].visit_id)
        self.assertEqual(first[1].visit_id, later[7].visit_id)
        self.assertEqual(first[2].visit_id, later[8].visit_id)

    def test_tied_candidates_stay_separate_and_mark_uncertainty(self):
        first = self.registry.observe("entrance", [
            Person(1, (1, 0, 40, 150)),
            Person(2, (0.99, 0.1, 40, 150)),
        ], self.frame, 100)
        candidate = self.registry.observe("checkout", [
            Person(5, (0.997, 0.05, 40, 150)),
        ], self.frame, 102)[5]
        self.assertEqual("uncertain", candidate.status)
        self.assertNotIn(candidate.visit_id, {first[1].visit_id, first[2].visit_id})
        self.assertEqual(2, len(candidate.candidates))

    def test_a_gap_or_reconnection_does_not_reuse_local_identity(self):
        initial = self.registry.observe("entrance", [Person(1, (1, 0, 40, 150))], self.frame, 100)[1]
        self.registry.reset_camera("entrance")
        after_gap = self.registry.observe("entrance", [Person(1, (1, 0, 40, 150))], self.frame, 140)[1]
        self.assertNotEqual(initial.visit_id, after_gap.visit_id)


if __name__ == "__main__":
    unittest.main()
