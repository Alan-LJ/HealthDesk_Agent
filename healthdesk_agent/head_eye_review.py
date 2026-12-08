"""Fuse frontal head/eye observations with local geometry; never invent distances."""
from __future__ import annotations

if __package__:
    from .vision_review import _geometry_reason, _geometry_windows, _terminal_run, review_geometry
else:
    from vision_review import _geometry_reason, _geometry_windows, _terminal_run, review_geometry


ATTENTION = ("screen_likely", "offscreen_likely", "unknown")
HEAD = ("frontal", "down", "turned", "unknown")
POSTURE = ("upright", "leaning", "unknown")
VISIBILITY = ("clear", "limited", "unusable")


def validate_head_eye_observation(value, frame_ids):
    """Require one ordered, bounded observation per input frame; no measurements accepted."""
    if not isinstance(value, dict) or set(value) != {"frames"} or not isinstance(value["frames"], list):
        raise ValueError("head/eye observation requires exactly a frames list")
    if len(value["frames"]) != len(frame_ids):
        raise ValueError("head/eye observation must cover every input frame")
    for row, expected in zip(value["frames"], frame_ids):
        if not isinstance(row, dict) or set(row) != {"frame_id", "attention", "head", "posture", "visibility", "evidence"}:
            raise ValueError("head/eye frame contains missing or unexpected fields")
        if row["frame_id"] != expected:
            raise ValueError("head/eye frame IDs must match the input order without duplicates")
        if row["attention"] not in ATTENTION or row["head"] not in HEAD or row["posture"] not in POSTURE or row["visibility"] not in VISIBILITY:
            raise ValueError("invalid head/eye category")
        if not isinstance(row["evidence"], str) or not 1 <= len(row["evidence"].strip()) <= 240:
            raise ValueError("head/eye evidence must contain 1-240 characters")
        if row["visibility"] == "unusable" and (row["attention"] != "unknown" or row["posture"] != "unknown"):
            raise ValueError("unusable visibility requires unknown attention and posture")
    return value


def _visual_run(samples, rows, key, max_gap_s):
    # Partly occluded eyes cannot supply positive screen-attention evidence.
    states = [r[key] if r["visibility"] == "clear" and r[key] != "unknown" else None for r in rows]
    return _terminal_run(samples, states, max_gap_s)


def _shared_run(left, right):
    ids = {f.id for f in right}
    return [f for f in left if f.id in ids]


def review_head_eye_clip(frames, observation=None, *, min_duration_s=5.0, max_gap_s=4.0):
    samples, pose_run, distance_run = _geometry_windows(frames, min_duration_s, max_gap_s)
    geometry = review_geometry(frames, min_duration_s=min_duration_s, max_gap_s=max_gap_s)
    distance = {"decision": "abstain", "reason": "vlm_pending", "distance_cm": geometry["distance_cm"],
                "measurement_source": "calibrated_monocular_iris", "geometry_frame_ids": [f.id for f in distance_run],
                "visual_frame_ids": []}
    posture = {"decision": "abstain", "reason": "vlm_pending", "geometry_frame_ids": [f.id for f in pose_run],
               "visual_frame_ids": []}
    result = {"geometry": geometry, "attention": "unknown", "head": "unknown", "posture": posture,
              "screen_distance": distance, "visual_observation_available": observation is not None}
    if observation is None:
        return result
    rows = validate_head_eye_observation(observation, [f.id for f in samples])["frames"]
    result["head"] = rows[-1]["head"]
    attention_run = _visual_run(samples, rows, "attention", max_gap_s)
    attention_error = _geometry_reason(attention_run, min_duration_s)
    distance["visual_frame_ids"] = [f.id for f in attention_run]
    if attention_error:
        distance["reason"] = "insufficient_visual_attention_evidence"
    else:
        result["attention"] = rows[-1]["attention"]
        if result["attention"] == "offscreen_likely":
            distance.update(decision="no_reminder", reason="sustained_offscreen_visual_evidence")
        else:
            joint = _shared_run(distance_run, attention_run)
            error = _geometry_reason(joint, min_duration_s)
            if error:
                distance["reason"] = "distance_unavailable" if not distance_run else "insufficient_joint_distance_evidence"
            else:
                near = joint[-1].payload["screen_distance_too_close"]
                distance.update(decision="remind" if near else "no_reminder",
                                reason="sustained_near_screen_use" if near else "distance_above_or_at_threshold")
    visual_pose_run = _visual_run(samples, rows, "posture", max_gap_s)
    posture["visual_frame_ids"] = [f.id for f in visual_pose_run]
    joint_pose = _shared_run(pose_run, visual_pose_run)
    if _geometry_reason(joint_pose, min_duration_s):
        posture["reason"] = "insufficient_joint_posture_evidence"
    else:
        deviating = joint_pose[-1].payload["posture_state"] != "good"
        if deviating != (rows[-1]["posture"] == "leaning"):
            posture["reason"] = "posture_evidence_disagreement"
        else:
            posture.update(decision="remind" if deviating else "no_reminder",
                           reason="posture_deviation_confirmed" if deviating else "baseline_and_upright")
    return result
