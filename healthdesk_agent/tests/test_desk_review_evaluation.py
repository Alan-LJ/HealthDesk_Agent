"""Regression tests for paired clip-level evaluation and explicit abstention."""

import importlib.util
import json
from pathlib import Path
import unittest


SCRIPT = Path(__file__).resolve().parents[2] / "scripts" / "evaluate_desk_review.py"
spec = importlib.util.spec_from_file_location("evaluate_desk_review", SCRIPT)
evaluator = importlib.util.module_from_spec(spec)
spec.loader.exec_module(evaluator)


def clip(clip_id, posture, screen, cm, geometry, fusion):
    def method(values):
        return dict(zip(("posture", "screen_distance", "distance_cm"), values))

    return {
        "clip_id": clip_id,
        "truth": {"posture": posture, "screen_distance": screen, "distance_cm": cm},
        "geometry": method(geometry),
        "vlm": {"posture": "abstain", "screen_distance": "abstain"},
        "fusion": method(fusion),
    }


class DeskReviewEvaluationTest(unittest.TestCase):
    def setUp(self):
        yes, no, skip = "remind", "no_reminder", "abstain"
        self.clips = [
            clip("a", True, False, 40, (yes, yes, 42), (skip, no, None)),
            clip("b", True, True, 60, (no, yes, 57), (yes, yes, 59)),
            clip("c", False, True, None, (yes, no, 100), (no, no, 50)),
            clip("d", False, False, 55, (skip, no, None), (no, no, 55)),
        ]

    def test_common_denominator_and_abstentions(self):
        result = evaluator.evaluate(map(json.dumps, self.clips))
        self.assertEqual(result["clips"], 4)
        posture = result["reminder_metrics"]["posture"]
        self.assertEqual(posture["geometry"], {
            "positive_clips": 2, "reminders": 2, "true_positives": 1,
            "negative_clips": 2, "false_positive_clips": 1, "false_positive_rate": 0.5,
            "missed_positive_clips": 1, "abstained_clips": 1, "abstention_rate": 0.25,
            "decided_clips": 3, "decided_errors": 2, "precision": 0.5,
            "recall": 0.5, "coverage": 0.75, "decided_error_rate": 2 / 3,
        })
        self.assertEqual(posture["fusion"]["recall"], 0.5)
        self.assertEqual(posture["vlm"]["recall"], 0)
        self.assertEqual(posture["vlm"]["coverage"], 0)
        self.assertIsNone(posture["vlm"]["decided_error_rate"])
        self.assertIsNone(posture["vlm"]["precision"])
        self.assertEqual(result["reminder_metrics"]["screen_distance"]["fusion"]["precision"], 1)
        self.assertEqual(result["distance_metrics"]["geometry"], {
            "reference_clips": 3, "valid_pairs": 2, "coverage": 2 / 3, "mae_cm": 2.5,
        })
        self.assertEqual(result["distance_metrics"]["fusion"]["mae_cm"], 0.5)

    def test_missing_measurements_and_truth(self):
        row = self.clips[3]
        result = evaluator.evaluate([json.dumps(row)])
        self.assertIsNone(result["reminder_metrics"]["posture"]["geometry"]["recall"])
        distance = result["distance_metrics"]["geometry"]
        self.assertEqual(distance["coverage"], 0)
        self.assertIsNone(distance["mae_cm"])
        row["truth"]["distance_cm"] = None
        result = evaluator.evaluate([json.dumps(row)])
        self.assertIsNone(result["distance_metrics"]["fusion"]["coverage"])
        self.assertIsNone(evaluator.evaluate([])["reminder_metrics"]["posture"]["fusion"]["coverage"])

    def test_deduplicates_events_within_person_and_session(self):
        labels = [{
            "clip_id": c["clip_id"], "participant_id": "p1", "session_id": "s1",
            "truth": c["truth"],
            "event_ids": {target: "e1" if c["truth"][target] else None for target in evaluator.TARGETS},
        } for c in self.clips]
        # a and b belong to the same posture event. b and c use the same
        # screen event ID in different recordings and count separately.
        labels[2]["session_id"] = "s2"
        events = evaluator.evaluate_event_recall(self.clips, reversed(labels))
        self.assertEqual(events["posture"]["fusion"], {
            "positive_events": 1, "detected_events": 1, "missed_events": 0, "recall": 1,
        })
        self.assertEqual(events["screen_distance"]["geometry"]["recall"], 0.5)
        self.assertEqual(events["screen_distance"]["vlm"]["missed_events"], 2)
        labels[2].update(participant_id="p2", session_id="s1")
        events = evaluator.evaluate_event_recall(self.clips, labels)
        self.assertEqual(events["screen_distance"]["geometry"]["positive_events"], 2)
        self.assertIsNone(evaluator.evaluate_event_recall([self.clips[3]], [labels[3]])["posture"]["vlm"]["recall"])

    def test_event_recall_requires_explicit_complete_independent_labels(self):
        c = self.clips[0]
        row = {"clip_id": "a", "participant_id": "p1", "session_id": "s1", "truth": c["truth"]}
        self.assertIsNone(evaluator.evaluate_event_recall([c], [row]))
        full = {**row, "event_ids": {"posture": "e1", "screen_distance": None}}
        for label, rows in {
            "missing annotation": [full, {**row, "clip_id": "b"}],
            "unscoped session": [{**full, "session_id": ""}],
            "missing positive event": [{**full, "event_ids": {"posture": None, "screen_distance": None}}],
            "event on a negative": [{**full, "event_ids": {"posture": "e1", "screen_distance": "e2"}}],
            "duplicate annotation": [full, full],
            "unmatched prediction": [{**full, "clip_id": "unknown"}],
        }.items():
            with self.subTest(label=label), self.assertRaises(ValueError):
                evaluator.evaluate_event_recall([c], rows)
        with self.assertRaisesRegex(ValueError, "disagree on truth"):
            evaluator.evaluate_event_recall([c], [{**full, "truth": {**c["truth"], "distance_cm": 50}}])

    def test_rejects_bad_inputs_with_line_number(self):
        row = self.clips[0]
        good = json.dumps(row)
        for label, bad in {
            "missing method": json.dumps({k: v for k, v in row.items() if k != "vlm"}),
            "missing distance": json.dumps({**row, "fusion": row["vlm"]}),
            "invalid decision": good.replace('"abstain"', '"unsure"'),
            "non-boolean truth": good.replace("true", "1"),
            "non-finite distance": good.replace("40", "1e9999"),
            "nonstandard NaN": good.replace("40", "NaN"),
            "zero distance": good.replace("40", "0"),
            "boolean distance": good.replace("40", "true"),
            "duplicate key": good.replace('"clip_id":', '"clip_id": "x", "clip_id":'),
            "malformed JSON": "{",
        }.items():
            with self.subTest(label=label), self.assertRaisesRegex(ValueError, "line 2"):
                evaluator.evaluate(["", bad])
        with self.assertRaisesRegex(ValueError, "line 2: duplicate clip_id"):
            evaluator.evaluate([good, good])


if __name__ == "__main__":
    unittest.main()
