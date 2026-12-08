"""Score pre-registered same-person, same-distance screen/paper clip pairs."""

from collections import Counter, defaultdict
from math import isfinite

METHODS = ("geometry", "vlm", "fusion")
CONDITIONS = ("screen_work", "desk_work")


def validate_pair_label(label):
    """Validate optional pairing metadata before sending any images."""
    if "pair_id" not in label and "condition" not in label:
        return
    for key in ("pair_id", "participant_id", "session_id"):
        if not isinstance(label.get(key), str) or not label[key].strip():
            raise ValueError(f"clip {label.get('clip_id')!r}: pairing requires a nonempty {key}")
    if label.get("condition") not in CONDITIONS:
        raise ValueError(f"clip {label.get('clip_id')!r}: pairing requires condition in {CONDITIONS}")


def _eligibility(conditions, tolerance_cm):
    if any(len(conditions[condition]) != 1 for condition in CONDITIONS):
        return "missing_or_duplicate_condition", None
    screen, desk = (conditions[condition][0].get("truth") or {} for condition in CONDITIONS)
    distances = (screen.get("distance_cm"), desk.get("distance_cm"))
    if any(type(d) not in (int, float) or not isfinite(d) or d <= 0 for d in distances):
        return "missing_or_invalid_reference_distance", None
    difference = abs(distances[0] - distances[1])
    if difference > tolerance_cm:
        return "reference_distance_mismatch", difference
    if any(type(row.get("screen_distance")) is not bool for row in (screen, desk)):
        return "missing_reminder_truth", difference
    if not screen["screen_distance"] or desk["screen_distance"]:
        return "truth_not_screen_positive_desk_negative", difference
    return None, difference


def evaluate_context_pairs(predictions, labels, *, tolerance_cm=5.0):
    """Score both decisions jointly. An abstention stays in the eligible denominator."""
    if type(tolerance_cm) not in (int, float) or not isfinite(tolerance_cm) or tolerance_cm < 0:
        raise ValueError("tolerance_cm must be finite and nonnegative")
    by_id = {}
    for row in predictions:
        if row["clip_id"] in by_id:
            raise ValueError(f"duplicate prediction for clip {row['clip_id']!r}")
        by_id[row["clip_id"]] = row
    groups = defaultdict(lambda: defaultdict(list))
    unpaired_clips = 0
    seen = set()
    for label in labels:
        clip_id = label["clip_id"]
        if clip_id in seen:
            raise ValueError(f"duplicate label for clip {clip_id!r}")
        seen.add(clip_id)
        validate_pair_label(label)
        if "pair_id" not in label:
            unpaired_clips += 1
            continue
        key = (label["participant_id"], label["session_id"], label["pair_id"])
        groups[key][label["condition"]].append(label)

    eligible = 0
    correct = Counter()
    excluded = Counter()
    details = []
    for (person, session, pair), conditions in sorted(groups.items()):
        ids = {c: [row["clip_id"] for row in conditions[c]] for c in CONDITIONS}
        reason, difference = _eligibility(conditions, tolerance_cm)
        detail = {
            "participant_id": person, "session_id": session, "pair_id": pair,
            "clip_ids": ids, "reference_difference_cm": difference, "exclusion_reason": reason,
        }
        details.append(detail)
        if reason:
            excluded[reason] += 1
            continue
        eligible += 1
        detail["decisions"] = {}
        for method in METHODS:
            decisions = {}
            for condition in CONDITIONS:
                clip_id = ids[condition][0]
                if clip_id not in by_id:
                    raise ValueError(f"missing prediction for eligible clip {clip_id!r}")
                decision = by_id[clip_id][method]["screen_distance"]
                if decision not in ("remind", "no_reminder", "abstain"):
                    raise ValueError(f"invalid {method} screen_distance for {clip_id!r}")
                decisions[condition] = decision
            both = decisions["screen_work"] == "remind" and decisions["desk_work"] == "no_reminder"
            correct[method] += both
            detail["decisions"][method] = {**decisions, "both_correct": both}
    return {
        "tolerance_cm": tolerance_cm, "registered_pairs": len(groups), "eligible_pairs": eligible,
        "unpaired_clips": unpaired_clips, "excluded_by_reason": dict(excluded),
        "methods": {
            m: {"both_correct": correct[m], "eligible_pairs": eligible,
                "both_correct_rate": correct[m] / eligible if eligible else None}
            for m in METHODS
        },
        "pairs": details,
    }
