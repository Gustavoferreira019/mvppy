import unittest

from events.visit_rules import VisitCaseEngine


def fact(kind, when, person, item=None, **extra):
    result = {"type": kind, "occurred_at": when, "visit_id": person}
    if item is not None:
        result["item_id"] = item
    result.update(extra)
    return result


class VisitRulesTests(unittest.TestCase):
    def setUp(self):
        self.engine = VisitCaseEngine(minimum_checkout_seconds=15)

    def test_transfer_and_checkout_wait_still_require_review_after_concealment(self):
        self.engine.observe(fact("pickup", 1, "P4", "right-item", label="bottle"))
        self.engine.observe(fact("transfer", 2, "P4", "right-item", to_visit_id="P3"))
        self.engine.observe(fact("possible_concealment", 3, "P3", "right-item"))
        for second in range(10, 31):
            self.engine.observe(fact("checkout_presence", second, "P3"))
        case = self.engine.observe(fact("exit", 33, "P3"))
        self.assertEqual({"P3", "P4"}, set(case["participants"]))
        self.assertEqual("P3", case["visit_id"])
        self.assertEqual(["possivel_ocultacao"], case["items"][0]["reasons"])
        self.assertEqual("review", case["severity"])
        self.assertEqual(1, sum(entry["type"] == "checkout_observed" for entry in case["facts"]))

    def test_returned_or_left_behind_item_does_not_generate_case(self):
        self.engine.observe(fact("pickup", 1, "P5", "first", label="bottle"))
        self.engine.observe(fact("return", 2, "P5", "first"))
        self.assertIsNone(self.engine.observe(fact("exit", 3, "P5")))
        self.engine.observe(fact("pickup", 4, "P6", "second", label="cup"))
        self.engine.observe(fact("left_behind", 5, "P6", "second"))
        self.assertIsNone(self.engine.observe(fact("exit", 6, "P6")))

    def test_new_checkout_item_has_its_own_timer_and_one_case(self):
        self.engine.observe(fact("pickup", 1, "P6", "original", label="bottle"))
        for second in range(2, 23):
            self.engine.observe(fact("checkout_presence", second, "P6"))
        self.engine.observe(fact("pickup", 23, "P6", "impulse", label="cup"))
        for second in range(24, 27):
            self.engine.observe(fact("checkout_presence", second, "P6"))
        case = self.engine.observe(fact("exit", 28, "P6"))
        self.assertEqual(["impulse"], [item["item_id"] for item in case["items"]])
        self.assertEqual(["tempo_no_totem_curto"], case["items"][0]["reasons"])
        self.assertEqual("attention", case["severity"])

    def test_uncertain_association_is_attention_after_sufficient_totem_time(self):
        self.engine.observe(fact("pickup", 1, "P1", "item", label="bottle",
                                 association_status="uncertain"))
        for second in range(2, 23):
            self.engine.observe(fact("checkout_presence", second, "P1"))
        case = self.engine.observe(fact("exit", 24, "P1"))
        self.assertEqual("attention", case["severity"])
        self.assertEqual(["associacao_incerta"], case["items"][0]["reasons"])

    def test_uncertain_association_caps_strong_reason_at_attention(self):
        # A group where one person pays: the item's owner is uncertain and
        # nobody holding it was seen at the totem.
        self.engine.observe(fact("pickup", 1, "P1", "item", label="bottle",
                                 association_status="uncertain"))
        case = self.engine.observe(fact("exit", 5, "P1"))
        self.assertEqual("attention", case["severity"])
        self.assertEqual(["totem_nao_observado", "associacao_incerta"], case["items"][0]["reasons"])
        self.assertTrue(case["identity_uncertain"])

    def test_uncertain_exit_caps_concealment_at_attention(self):
        self.engine.observe(fact("pickup", 1, "P1", "item", label="bottle"))
        self.engine.observe(fact("possible_concealment", 2, "P1", "item"))
        case = self.engine.observe(fact("exit", 5, "P1", association_status="uncertain"))
        self.assertEqual("attention", case["severity"])
        self.assertIn("possivel_ocultacao", case["items"][0]["reasons"])

    def test_certain_item_keeps_review_when_another_item_is_uncertain(self):
        self.engine.observe(fact("pickup", 1, "P1", "certain", label="bottle"))
        self.engine.observe(fact("pickup", 2, "P1", "uncertain", label="cup",
                                 association_status="uncertain"))
        case = self.engine.observe(fact("exit", 5, "P1"))
        self.assertEqual("review", case["severity"])

    def test_strong_reason_overrides_weak_reason_for_one_case(self):
        self.engine.observe(fact("pickup", 1, "P1", "item", label="bottle"))
        self.engine.observe(fact("checkout_presence", 2, "P1"))
        self.engine.observe(fact("possible_concealment", 3, "P1", "item"))
        case = self.engine.observe(fact("exit", 4, "P1"))
        self.assertEqual("review", case["severity"])
        self.assertIn("tempo_no_totem_curto", case["items"][0]["reasons"])
        self.assertIn("possivel_ocultacao", case["items"][0]["reasons"])

    def test_checkout_timer_pauses_when_person_leaves_and_resumes_on_return(self):
        self.engine.observe(fact("pickup", 1, "P1", "item", label="bottle"))
        for second in range(2, 8):
            self.engine.observe(fact("checkout_presence", second, "P1"))
        self.engine.observe(fact("checkout_leave", 8, "P1"))
        self.engine.observe(fact("checkout_presence", 30, "P1"))
        for second in range(31, 36):
            self.engine.observe(fact("checkout_presence", second, "P1"))
        case = self.engine.observe(fact("exit", 37, "P1"))
        self.assertEqual(10.0, case["items"][0]["checkout_seconds_observed"])

    def test_regular_checkout_or_no_item_does_not_alert(self):
        self.engine.observe(fact("pickup", 1, "P1", "item", label="bottle"))
        for second in range(2, 25):
            self.engine.observe(fact("checkout_presence", second, "P1"))
        self.assertIsNone(self.engine.observe(fact("exit", 26, "P1")))
        self.assertIsNone(self.engine.observe(fact("exit", 27, "P2")))


if __name__ == "__main__":
    unittest.main()
