"""Review single-person clips aligned to local PositionDetect snapshots.

Decisions concern the end of the clip. Both geometry and cited visual samples
must span the configured duration without a gap larger than the sampling limit.
Only the calibrated monocular iris measurement can supply a distance.
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from datetime import datetime
from math import isfinite
from sys import float_info
from statistics import median


@dataclass(frozen=True)
class _Frame:
    id: str
    t_s: float
    payload: Mapping
    measured_s: float | None


def _number(value) -> bool:
    if type(value) is int:
        return abs(value) <= float_info.max
    return type(value) is float and isfinite(value)


def _parse_frames(frames) -> list[_Frame]:
    if not isinstance(frames, (list, tuple)) or not frames:
        raise ValueError("frames must be a nonempty sequence")
    samples = []
    seen = set()
    for entry in frames:
        if not isinstance(entry, Mapping):
            raise ValueError("each frame must be an object")
        frame_id, t_s, payload = entry.get("id"), entry.get("t_s"), entry.get("posture")
        if not isinstance(frame_id, str) or not frame_id.strip() or frame_id in seen:
            raise ValueError("frame ids must be unique nonempty strings")
        if not _number(t_s) or t_s < 0 or (samples and t_s <= samples[-1].t_s):
            raise ValueError("timestamps must be finite, nonnegative and strictly increasing")
        if payload is not None and not isinstance(payload, Mapping):
            raise ValueError("posture must be a PostureSnapshot payload or null")
        payload = payload or {}
        recorded = payload.get("last_update_time")
        measured_s = None
        if recorded is not None and recorded != "":
            if not isinstance(recorded, str):
                raise ValueError("last_update_time must be an ISO timestamp")
            stamp = datetime.fromisoformat(recorded.replace("Z", "+00:00"))
            if stamp.utcoffset() is None:
                raise ValueError("last_update_time must include a timezone")
            measured_s = stamp.timestamp()
            if samples and samples[-1].measured_s is not None and measured_s <= samples[-1].measured_s:
                raise ValueError("source snapshots must be distinct and chronologically ordered")
        samples.append(_Frame(frame_id, t_s, payload, measured_s))
        seen.add(frame_id)
    return samples


def _quality(payload, quality_key, confidence_key):
    confidence = payload.get(confidence_key)
    return (
        payload.get("source") == "positiondetect_local"
        and payload.get("person_detected") is True
        and payload.get(quality_key) in ("medium", "high")
        and _number(confidence)
        and 0.45 <= confidence <= 1
    )


def _posture_state(payload) -> bool | None:
    score, state = payload.get("score"), payload.get("posture_state")
    if (
        not _quality(payload, "signal_quality", "confidence")
        or payload.get("calibrated") is not True
        or not _number(score)
        or not 0 <= score <= 100
        or state not in ("good", "attention", "bad")
    ):
        return None
    return state != "good"


def _distance_state(payload) -> tuple[bool, float] | None:
    cm = payload.get("screen_distance_cm")
    limit = payload.get("screen_distance_attention_cm")
    close = payload.get("screen_distance_too_close")
    count = payload.get("screen_distance_sample_count")
    if (
        not _quality(payload, "screen_distance_quality", "screen_distance_confidence")
        or payload.get("screen_distance_calibrated") is not True
        or type(count) is not int or count < 3
        or not _number(cm) or not 15 <= cm <= 200
        or not _number(limit) or limit <= 0
        or type(close) is not bool
    ):
        return None
    # The collector serializes both lengths to one decimal place. Keep the
    # original comparison within that rounding interval.
    if abs(cm - limit) > 0.100001 and close != (cm < limit):
        return None
    return close, limit


def _visual_observation(observation, frames):
    if not isinstance(observation, Mapping):
        return "unknown", "unknown", set(), "missing_visual_observation"
    activity = observation.get("activity")
    posture = observation.get("posture")
    ids = observation.get("evidence_frame_ids")
    if (
        activity not in ("screen_work", "desk_work", "reaching", "unknown")
        or posture not in ("leaning", "upright", "unknown")
        or not isinstance(ids, list)
        or not all(isinstance(i, str) for i in ids)
        or len(set(ids)) != len(ids)
        or not set(ids).issubset(f.id for f in frames)
    ):
        return "unknown", "unknown", set(), "invalid_visual_observation"
    return activity, posture, set(ids), None


def _source_span(left, right):
    if left.measured_s is not None and right.measured_s is not None:
        return right.measured_s - left.measured_s
    return right.t_s - left.t_s


def _terminal_run(frames, states, max_gap_s):
    """Return the last consecutive run with one known state and camera."""
    end = len(frames) - 1
    if states[end] is None:
        return []
    start = end
    while start > 0:
        left, right = frames[start - 1], frames[start]
        if (
            states[start - 1] != states[end]
            or (left.measured_s is None) != (right.measured_s is None)
            or _source_span(left, right) > max_gap_s
            or right.t_s - left.t_s > max_gap_s
            or left.payload.get("camera_index") != right.payload.get("camera_index")
        ):
            break
        start -= 1
    return frames[start:]


def _geometry_windows(frames, min_duration_s, max_gap_s):
    if not all(_number(v) and v > 0 for v in (min_duration_s, max_gap_s)):
        raise ValueError("min_duration_s and max_gap_s must be finite and positive")
    samples = _parse_frames(frames)
    pose_run = _terminal_run(samples, [_posture_state(f.payload) for f in samples], max_gap_s)
    distance_run = _terminal_run(samples, [_distance_state(f.payload) for f in samples], max_gap_s)
    return samples, pose_run, distance_run


def _geometry_reason(run, min_duration_s):
    if not run:
        return "invalid_geometry"
    duration = min(run[-1].t_s - run[0].t_s, _source_span(run[0], run[-1]))
    if duration < min_duration_s:
        return "insufficient_geometry_duration"
    return None


def _median_proxy_cm(distance_run):
    if not distance_run:
        return None
    return round(median(f.payload["screen_distance_cm"] for f in distance_run), 1)


def review_geometry(frames, *, min_duration_s=5.0, max_gap_s=2.0):
    """Return geometry-only predictions in the evaluator's per-method format.

    The duration gates reminder decisions. A shorter valid terminal run can
    still yield a distance measurement, just as it does for the fusion arm.
    """
    _, pose_run, distance_run = _geometry_windows(frames, min_duration_s, max_gap_s)
    posture = "abstain"
    if _geometry_reason(pose_run, min_duration_s) is None:
        posture = "no_reminder" if pose_run[-1].payload["posture_state"] == "good" else "remind"
    distance = "abstain"
    if _geometry_reason(distance_run, min_duration_s) is None:
        distance = "remind" if distance_run[-1].payload["screen_distance_too_close"] else "no_reminder"
    return {
        "posture": posture,
        "screen_distance": distance,
        "distance_cm": _median_proxy_cm(distance_run),
    }


def _evidence(run, citations, visual_error, min_duration_s, max_gap_s):
    """Intersect the current geometry window with contiguous cited frames."""
    cited = []
    for frame in run:
        if frame.id in citations:
            if cited and frame.t_s - cited[-1].t_s > max_gap_s:
                cited.clear()
            cited.append(frame)
    reason = _geometry_reason(run, min_duration_s) or visual_error
    if reason is None and (
        not cited or cited[-1].id != run[-1].id or cited[-1].t_s - cited[0].t_s < min_duration_s
    ):
        reason = "insufficient_visual_coverage"
    return {
        "decision": "abstain",
        "reason": reason,
        "geometry_frame_ids": [f.id for f in run],
        "visual_frame_ids": [f.id for f in cited],
    }


def review_clip(frames, observation, *, min_duration_s=5.0, max_gap_s=2.0):
    """Review synchronized samples and return two clip-end reminder proposals.

    A frame supplies id, t_s, and posture (PostureSnapshot.to_payload() or null).
    The observer supplies activity, posture, and evidence_frame_ids. Observer
    fields cannot supply measurements. Duration defaults are for offline clips.
    """
    samples, pose_run, distance_run = _geometry_windows(frames, min_duration_s, max_gap_s)
    activity, visual_pose, ids, error = _visual_observation(observation, samples)
    posture = _evidence(pose_run, ids, error, min_duration_s, max_gap_s)
    posture["latest_score"] = pose_run[-1].payload["score"] if pose_run else None
    posture["geometry_state"] = pose_run[-1].payload["posture_state"] if pose_run else None
    if posture["reason"] is None:
        deviating = posture["geometry_state"] != "good"
        if activity == "reaching":
            posture.update(decision="no_reminder", reason="reaching")
        elif activity == "unknown" or visual_pose == "unknown":
            posture["reason"] = "unknown_visual_context"
        elif deviating != (visual_pose == "leaning"):
            posture["reason"] = "posture_evidence_disagreement"
        elif deviating:
            posture.update(decision="remind", reason="posture_deviation_and_visible_lean")
        else:
            posture.update(decision="no_reminder", reason="baseline_and_upright")

    distance = _evidence(distance_run, ids, error, min_duration_s, max_gap_s)
    distance.update(
        source="calibrated_monocular_iris",
        valid_samples=len(distance_run),
        attention_threshold_cm=distance_run[-1].payload["screen_distance_attention_cm"] if distance_run else None,
        median_proxy_cm=_median_proxy_cm(distance_run),
    )
    if distance["reason"] is None:
        if activity == "unknown":
            distance["reason"] = "unknown_viewing_activity"
        elif activity in ("desk_work", "reaching"):
            distance.update(decision="no_reminder", reason="off_screen_activity")
        elif distance_run[-1].payload["screen_distance_too_close"]:
            distance.update(decision="remind", reason="near_proxy_during_screen_work")
        else:
            distance.update(decision="no_reminder", reason="proxy_above_or_at_threshold")
    return {
        "activity": activity,
        "visual_posture": visual_pose,
        "posture": posture,
        "screen_distance": distance,
    }
