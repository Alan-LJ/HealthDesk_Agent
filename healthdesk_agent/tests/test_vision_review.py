"""Regression tests for clip-end dual-evidence review (standard library only)."""

import unittest

import sys
from pathlib import Path

# The package initializer starts API imports. Keep offline replay usable with
# a plain Python install, as in the replay CLI.
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
try:
    from vision_review import review_clip
finally:
    sys.path.pop(0)


def frames(**changes):
    payload = {
        "source": "positiondetect_local",
        "camera_index": 0,
        "person_detected": True,
        "calibrated": True,
        "score": 62,
        "posture_state": "attention",
        "signal_quality": "high",
        "confidence": 0.91,
        "screen_distance_cm": 40.0,
        "screen_distance_attention_cm": 50.0,
        "screen_distance_too_close": True,
        "screen_distance_sample_count": 5,
        "screen_distance_confidence": 0.86,
        "screen_distance_quality": "high",
        "screen_distance_calibrated": True,
    }
    payload.update(changes)
    return [{"id": f"f{i}", "t_s": i, "posture": payload.copy()} for i in range(6)]


def visual(activity="screen_work", posture="leaning", ids=None, **extra):
    return {
        "activity": activity,
        "posture": posture,
        "evidence_frame_ids": [f"f{i}" for i in range(6)] if ids is None else ids,
        **extra,
    }


class ClipReviewTests(unittest.TestCase):
    def test_same_distance_off_screen_changes_only_distance_advice(self):
        screen = review_clip(frames(), visual())
        paper = review_clip(frames(), visual("desk_work"))
        self.assertEqual(screen["posture"]["decision"], "remind")
        self.assertEqual(paper["posture"]["decision"], "remind")
        self.assertEqual(screen["screen_distance"]["decision"], "remind")
        self.assertEqual(paper["screen_distance"]["decision"], "no_reminder")
        self.assertEqual(screen["screen_distance"]["median_proxy_cm"], 40.0)
        self.assertEqual(paper["screen_distance"]["median_proxy_cm"], 40.0)

    def test_posture_disagreement_does_not_override_iris_measurement(self):
        result = review_clip(frames(), visual(posture="upright"))
        self.assertEqual(result["posture"]["decision"], "abstain")
        self.assertEqual(result["posture"]["reason"], "posture_evidence_disagreement")
        self.assertEqual(result["screen_distance"]["decision"], "remind")

    def test_observer_cannot_supply_distance(self):
        result = review_clip(frames(screen_distance_calibrated=False), visual(distance_cm=41))
        self.assertIsNone(result["screen_distance"]["median_proxy_cm"])
        self.assertEqual(result["screen_distance"]["decision"], "abstain")
        self.assertEqual(result["posture"]["decision"], "remind")

    def test_calibration_quality_and_measurement_bounds(self):
        for changes in (
            {"screen_distance_quality": "low"},
            {"screen_distance_confidence": float("nan")},
            {"screen_distance_sample_count": True},
            {"screen_distance_cm": float("inf")},
            {"screen_distance_cm": 999},
            {"screen_distance_too_close": False},
            {"person_detected": False},
            {"source": "model_estimate"},
        ):
            with self.subTest(changes=changes):
                result = review_clip(frames(**changes), visual())["screen_distance"]
                self.assertIsNone(result["median_proxy_cm"])
                self.assertEqual(result["decision"], "abstain")
        for changes in ({"score": None}, {"score": True}, {"calibrated": False}, {"signal_quality": "low"}):
            with self.subTest(changes=changes):
                result = review_clip(frames(**changes), visual())
                self.assertEqual(result["posture"]["decision"], "abstain")
                self.assertEqual(result["screen_distance"]["decision"], "remind")

    def test_unknown_and_invalid_observation(self):
        for observation in (None, visual(ids=["outside"]), visual(ids=["f0", "f0"]), visual("unknown")):
            with self.subTest(observation=observation):
                result = review_clip(frames(), observation)
                self.assertEqual(result["posture"]["decision"], "abstain")
                self.assertEqual(result["screen_distance"]["decision"], "abstain")
                self.assertEqual(result["screen_distance"]["median_proxy_cm"], 40)

    def test_geometry_gap_and_last_sample(self):
        samples = frames()
        samples[-1]["t_s"] = 10
        distance = review_clip(samples, visual())["screen_distance"]
        self.assertEqual(distance["reason"], "insufficient_geometry_duration")
        self.assertEqual(distance["valid_samples"], 1)
        samples[-1]["posture"] = None
        distance = review_clip(samples, visual())["screen_distance"]
        self.assertIsNone(distance["median_proxy_cm"])
        self.assertEqual(distance["geometry_frame_ids"], [])

    def test_visual_citations_must_cover_valid_terminal_geometry(self):
        for ids in ([], ["f0", "f5"], [f"f{i}" for i in range(5)]):
            with self.subTest(ids=ids):
                result = review_clip(frames(), visual(ids=ids))
                self.assertEqual(result["screen_distance"]["reason"], "insufficient_visual_coverage")
        valid_ids = ["f0", "f2", "f4", "f5"]
        result = review_clip(frames(), visual(ids=valid_ids))
        self.assertEqual(result["screen_distance"]["visual_frame_ids"], valid_ids)
        self.assertEqual(result["screen_distance"]["decision"], "remind")

    def test_camera_or_threshold_change_breaks_distance_run(self):
        for key, value in (("camera_index", 1), ("screen_distance_attention_cm", 60.0)):
            with self.subTest(key=key):
                samples = frames()
                samples[-1]["posture"][key] = value
                distance = review_clip(samples, visual())["screen_distance"]
                self.assertEqual(distance["geometry_frame_ids"], ["f5"])
                self.assertEqual(distance["decision"], "abstain")

    def test_unknown_pose_is_independent_of_viewing_activity(self):
        result = review_clip(frames(), visual(posture="unknown"))
        self.assertEqual(result["posture"]["decision"], "abstain")
        self.assertEqual(result["screen_distance"]["decision"], "remind")

    def test_no_reminder_when_upright_and_above_threshold(self):
        samples = frames(score=90, posture_state="good", screen_distance_cm=65,
                         screen_distance_too_close=False)
        result = review_clip(samples, visual(posture="upright"))
        self.assertEqual(result["posture"]["decision"], "no_reminder")
        self.assertEqual(result["screen_distance"]["decision"], "no_reminder")

    def test_snapshot_cannot_be_reused_or_stretched(self):
        samples = frames(last_update_time="2026-01-01T00:00:00+00:00")
        with self.assertRaises(ValueError):
            review_clip(samples, visual())
        for i, sample in enumerate(samples):
            sample["posture"]["last_update_time"] = f"2026-01-01T00:00:00.{i}00+00:00"
        result = review_clip(samples, visual())
        self.assertEqual(result["screen_distance"]["reason"], "insufficient_geometry_duration")

    def test_malformed_timeline_is_rejected(self):
        for key, value in (("id", "f0"), ("t_s", 0), ("t_s", float("nan")), ("t_s", True)):
            with self.subTest(key=key):
                samples = frames()
                samples[-1][key] = value
                with self.assertRaises(ValueError):
                    review_clip(samples, visual())
        with self.assertRaises(ValueError):
            review_clip(frames(), visual(), min_duration_s=0)


if __name__ == "__main__":
    unittest.main()
