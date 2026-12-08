"""Matched geometry-only controls for the three-arm desk experiment."""

import json
import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "healthdesk_agent"))
try:
    from vision_review import review_clip, review_geometry
finally:
    sys.path.pop(0)


def manifest(activity="screen_work"):
    return json.loads((ROOT / "examples" / "vision_review" / (activity + ".json")).read_text(encoding="utf-8"))


class GeometryBaselineTest(unittest.TestCase):
    def test_same_geometry_in_different_activities(self):
        screen = manifest()
        paper = manifest("desk_work")
        expected = {"posture": "no_reminder", "screen_distance": "remind", "distance_cm": 40.0}
        self.assertEqual(review_geometry(screen["frames"]), expected)
        self.assertEqual(review_geometry(paper["frames"]), expected)
        fused = review_clip(paper["frames"], paper["observation"])
        self.assertEqual(fused["screen_distance"]["decision"], "no_reminder")
        self.assertEqual(fused["screen_distance"]["median_proxy_cm"], expected["distance_cm"])

    def test_conflicting_visual_pose_does_not_affect_geometry(self):
        clip = manifest()
        for frame in clip["frames"]:
            frame["posture"].update(score=62, posture_state="attention")
        rule = review_geometry(clip["frames"])
        fusion = review_clip(clip["frames"], clip["observation"])
        self.assertEqual(rule["posture"], "remind")
        self.assertEqual(fusion["posture"]["decision"], "abstain")

    def test_geometry_and_fusion_share_duration_and_quality_gates(self):
        clip = manifest()
        for frame in clip["frames"]:
            frame["posture"]["screen_distance_calibrated"] = False
        rule = review_geometry(clip["frames"])
        self.assertEqual(rule, {"posture": "no_reminder", "screen_distance": "abstain", "distance_cm": None})
        for sensor in ("screen_distance", "posture"):
            fusion = review_clip(clip["frames"], clip["observation"])[sensor]
            self.assertEqual(rule[sensor], fusion["decision"])

        clip = manifest()
        clip["frames"][-1]["t_s"] = 10.0
        rule = review_geometry(clip["frames"], min_duration_s=4.0, max_gap_s=2.0)
        fusion = review_clip(clip["frames"], clip["observation"], min_duration_s=4.0, max_gap_s=2.0)
        self.assertEqual(rule["posture"], "abstain")
        self.assertEqual(rule["screen_distance"], "abstain")
        self.assertEqual(rule["distance_cm"], fusion["screen_distance"]["median_proxy_cm"])

    def test_distance_follows_clip_threshold_and_is_independent_of_posture(self):
        clip = manifest()
        for frame in clip["frames"]:
            frame["posture"].update(calibrated=False, screen_distance_attention_cm=35.0,
                                    screen_distance_too_close=False)
        self.assertEqual(review_geometry(clip["frames"]),
                         {"posture": "abstain", "screen_distance": "no_reminder", "distance_cm": 40.0})


if __name__ == "__main__":
    unittest.main()
