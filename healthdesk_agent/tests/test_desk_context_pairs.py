"""Regression tests for joint same-distance activity decisions."""

import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "scripts"))
try:
    from desk_context_pairs import evaluate_context_pairs, validate_pair_label
finally:
    sys.path.pop(0)


def pair():
    labels = [
        {"clip_id": "s", "participant_id": "p", "session_id": "a", "pair_id": "1",
         "condition": "screen_work", "truth": {"screen_distance": True, "distance_cm": 40.0}},
        {"clip_id": "d", "participant_id": "p", "session_id": "a", "pair_id": "1",
         "condition": "desk_work", "truth": {"screen_distance": False, "distance_cm": 45.0}},
    ]
    rows = [
        {"clip_id": "s", "geometry": {"screen_distance": "remind"}, "vlm": {"screen_distance": "abstain"},
         "fusion": {"screen_distance": "remind"}},
        {"clip_id": "d", "geometry": {"screen_distance": "remind"}, "vlm": {"screen_distance": "no_reminder"},
         "fusion": {"screen_distance": "no_reminder"}},
    ]
    return rows, labels


class ContextPairsTest(unittest.TestCase):
    def test_pair_subsets_share_a_denominator_even_if_a_method_abstains(self):
        rows, labels = pair()
        result = evaluate_context_pairs(rows[::-1], labels + [{"clip_id": "unpaired"}])
        self.assertEqual(result["eligible_pairs"], 1)
        self.assertEqual(result["unpaired_clips"], 1)
        self.assertEqual([result["methods"][m]["both_correct"] for m in ("geometry", "vlm", "fusion")], [0, 0, 1])
        self.assertEqual(result["pairs"][0]["decisions"]["vlm"]["screen_work"], "abstain")
        self.assertEqual(result["pairs"][0]["reference_difference_cm"], 5.0)

    def test_exclusions_reflect_independent_labels(self):
        for changes, reason in (
            ({"distance_cm": None}, "missing_or_invalid_reference_distance"),
            ({"distance_cm": 45.1}, "reference_distance_mismatch"),
            ({"screen_distance": None}, "missing_reminder_truth"),
            ({"screen_distance": True}, "truth_not_screen_positive_desk_negative"),
        ):
            with self.subTest(changes=changes):
                rows, labels = pair()
                labels[1]["truth"].update(changes)
                result = evaluate_context_pairs(rows, labels)
                self.assertEqual(result["eligible_pairs"], 0)
                self.assertIsNone(result["methods"]["fusion"]["both_correct_rate"])
                self.assertEqual(result["excluded_by_reason"], {reason: 1})

    def test_no_pairing_across_people_or_sessions(self):
        for key in ("participant_id", "session_id"):
            with self.subTest(key=key):
                rows, labels = pair()
                labels[1][key] = "other"
                result = evaluate_context_pairs(rows, labels)
                self.assertEqual(result["registered_pairs"], 2)
                self.assertEqual(result["excluded_by_reason"], {"missing_or_duplicate_condition": 2})

    def test_invalid_metadata_and_incomplete_predictions_do_not_raise_scores(self):
        rows, labels = pair()
        validate_pair_label({"clip_id": "unpaired"})
        with self.assertRaises(ValueError):
            validate_pair_label({"clip_id": "bad", "condition": "desk_work"})
        with self.assertRaises(ValueError):
            validate_pair_label({**labels[0], "session_id": ""})
        with self.assertRaises(ValueError):
            evaluate_context_pairs(rows[:1], labels)
        with self.assertRaises(ValueError):
            evaluate_context_pairs(rows, labels, tolerance_cm=float("nan"))


if __name__ == "__main__":
    unittest.main()
