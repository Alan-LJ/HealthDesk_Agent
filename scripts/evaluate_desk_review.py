"""Compare precomputed predictions on the same independently labelled desk clips."""

import argparse
import json
import math
from pathlib import Path
from statistics import mean


METHODS = ("geometry", "vlm", "fusion")
TARGETS = ("posture", "screen_distance")
DECISIONS = ("remind", "no_reminder", "abstain")


def unique_keys(pairs):
    result = {}
    for key, value in pairs:
        if key in result:
            raise ValueError(f"duplicate JSON key {key!r}")
        result[key] = value
    return result


def reject_constant(value):
    raise ValueError(f"invalid JSON constant {value!r}")


def check_keys(value, expected, name):
    if not isinstance(value, dict):
        raise ValueError(f"{name} must be an object")
    missing = set(expected) - value.keys()
    extra = value.keys() - set(expected)
    if missing or extra:
        raise ValueError(f"{name}: missing {sorted(missing)}, unexpected {sorted(extra)}")


def check_distance(value, name):
    if value is None:
        return
    if type(value) in (int, float) and value > 0:
        try:
            if math.isfinite(value):
                return
        except OverflowError:
            pass
    raise ValueError(f"{name} must be positive finite centimetres or null")


def validate_clip(clip):
    check_keys(clip, ("clip_id", "truth", *METHODS), "clip")
    clip_id = clip["clip_id"]
    if not isinstance(clip_id, str) or not clip_id.strip() or clip_id != clip_id.strip():
        raise ValueError("clip_id must be a non-empty string without surrounding whitespace")
    for source in ("truth", *METHODS):
        labels = clip[source]
        fields = TARGETS if source == "vlm" else (*TARGETS, "distance_cm")
        check_keys(labels, fields, source)
        for target in TARGETS:
            value = labels[target]
            if source == "truth":
                if type(value) is not bool:
                    raise ValueError(f"truth.{target} must be a JSON boolean")
            elif value not in DECISIONS:
                raise ValueError(f"{source}.{target} must be one of {DECISIONS}")
        if "distance_cm" in fields:
            check_distance(labels["distance_cm"], f"{source}.distance_cm")


def load_clips(lines):
    clips = []
    seen_ids = set()
    for number, line in enumerate(lines, 1):
        if not line.strip():
            continue
        try:
            clip = json.loads(line, object_pairs_hook=unique_keys, parse_constant=reject_constant)
            validate_clip(clip)
            if clip["clip_id"] in seen_ids:
                raise ValueError(f"duplicate clip_id {clip['clip_id']!r}")
            seen_ids.add(clip["clip_id"])
            clips.append(clip)
        except ValueError as error:
            raise ValueError(f"line {number}: {error}") from error
    return clips


def ratio(numerator, denominator):
    return numerator / denominator if denominator else None


def reminder_metrics(clips, method, target):
    positives = reminders = true_positives = decided = errors = 0
    for clip in clips:
        truth = clip["truth"][target]
        positives += truth
        decision = clip[method][target]
        if decision == "abstain":
            continue
        predicted = decision == "remind"
        decided += 1
        reminders += predicted
        true_positives += predicted and truth
        errors += predicted != truth
    negatives = len(clips) - positives
    false_positives = reminders - true_positives
    abstentions = len(clips) - decided
    return {
        "positive_clips": positives,
        "negative_clips": negatives,
        "false_positive_clips": false_positives,
        "false_positive_rate": ratio(false_positives, negatives),
        "missed_positive_clips": positives - true_positives,
        "abstained_clips": abstentions,
        "abstention_rate": ratio(abstentions, len(clips)),
        "reminders": reminders,
        "true_positives": true_positives,
        "decided_clips": decided,
        "decided_errors": errors,
        "precision": ratio(true_positives, reminders),
        "recall": ratio(true_positives, positives),
        "coverage": ratio(decided, len(clips)),
        "decided_error_rate": ratio(errors, decided),
    }


def validate_event_labels(labels):
    """Require complete event IDs whenever any clip has manual event annotations."""
    labels = list(labels)
    if not any("event_ids" in row for row in labels):
        return False
    seen = set()
    for row in labels:
        clip_id = row.get("clip_id")
        for field in ("clip_id", "participant_id", "session_id"):
            value = row.get(field)
            if not isinstance(value, str) or not value.strip() or value != value.strip():
                raise ValueError(f"event labels for {clip_id!r} require a nonempty {field}")
        if clip_id in seen:
            raise ValueError(f"duplicate event label for clip {clip_id!r}")
        seen.add(clip_id)
        event_ids = row.get("event_ids")
        check_keys(event_ids, TARGETS, f"event_ids for {clip_id!r}")
        for target in TARGETS:
            event = event_ids[target]
            truth = row.get("truth")
            if not isinstance(truth, dict) or type(truth.get(target)) is not bool:
                raise ValueError(f"clip {clip_id!r} needs a boolean truth.{target}")
            if truth[target]:
                if not isinstance(event, str) or not event.strip() or event != event.strip():
                    raise ValueError(f"positive {target} clip {clip_id!r} needs an event ID")
            elif event is not None:
                raise ValueError(f"negative {target} clip {clip_id!r} must have a null event ID")
    return True


def evaluate_event_recall(clips, labels):
    """Count each manual event once, including events with only abstentions."""
    labels = list(labels)
    if not validate_event_labels(labels):
        return None
    by_id = {}
    for clip in clips:
        validate_clip(clip)
        clip_id = clip["clip_id"]
        if clip_id in by_id:
            raise ValueError(f"duplicate predictions for {clip_id!r}")
        by_id[clip_id] = clip
    if by_id.keys() != {row["clip_id"] for row in labels}:
        raise ValueError("event labels and predictions must contain the same clip IDs")

    # Scope event IDs to the person, recording session and target.
    events = {target: {} for target in TARGETS}
    for row in labels:
        clip = by_id[row["clip_id"]]
        if clip["truth"] != row["truth"]:
            raise ValueError(f"event labels and predictions disagree on truth for {row['clip_id']!r}")
        for target, event in row["event_ids"].items():
            if event is None:
                continue
            key = (row["participant_id"], row["session_id"], event)
            hits = events[target].setdefault(key, set())
            hits.update(method for method in METHODS if clip[method][target] == "remind")

    results = {target: {} for target in TARGETS}
    for target, occurrences in events.items():
        total = len(occurrences)
        for method in METHODS:
            hits = sum(method in detected for detected in occurrences.values())
            results[target][method] = {
                "positive_events": total,
                "detected_events": hits,
                "missed_events": total - hits,
                "recall": ratio(hits, total),
            }
    return results


def distance_metrics(clips, method):
    reference_clips = 0
    errors = []
    for clip in clips:
        reference = clip["truth"]["distance_cm"]
        if reference is None:
            continue
        reference_clips += 1
        estimate = clip[method]["distance_cm"]
        if estimate is not None:
            errors.append(abs(estimate - reference))
    return {
        "reference_clips": reference_clips,
        "valid_pairs": len(errors),
        "coverage": ratio(len(errors), reference_clips),
        "mae_cm": mean(errors) if errors else None,
    }


def evaluate(lines):
    clips = load_clips(lines)
    return {
        "clips": len(clips),
        "reminder_metrics": {
            target: {method: reminder_metrics(clips, method, target) for method in METHODS}
            for target in TARGETS
        },
        "distance_metrics": {
            method: distance_metrics(clips, method) for method in ("geometry", "fusion")
        },
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("jsonl", type=Path, help="one labelled clip with all predictions per line")
    args = parser.parse_args()
    try:
        with args.jsonl.open(encoding="utf-8-sig") as stream:
            result = evaluate(stream)
    except (ValueError, OSError) as error:
        parser.exit(2, f"{args.jsonl}: {error}\n")
    print(json.dumps(result, indent=2, allow_nan=False))


if __name__ == "__main__":
    main()
