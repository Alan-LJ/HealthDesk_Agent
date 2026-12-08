"""Run a paired geometry, RGB-only Doubao and fused benchmark on labelled desk clips."""
from __future__ import annotations

import argparse
import http.client
import json
import math
import os
import sys
from collections import defaultdict
from pathlib import Path
from time import perf_counter

# These standalone tools do not need the web/desktop application dependencies.
SCRIPTS = Path(__file__).resolve().parent
sys.path.insert(0, str(SCRIPTS))
sys.path.insert(0, str(SCRIPTS.parent / "healthdesk_agent"))
import evaluate_desk_review as scoring
from desk_benchmark_report import render_report
from desk_context_pairs import evaluate_context_pairs, validate_pair_label
from ark_desk_vision import DEFAULT_MODEL, PROMPT_VERSION, request_ark_review, validate_ark_review
from scripts.ark_config import load_settings
from review_desk_clip import read_manifest
from vision_review import review_clip, review_geometry


def json_rows(path):
    with path.open(encoding="utf-8-sig") as stream:
        for number, line in enumerate(stream, 1):
            if not line.strip():
                continue
            try:
                value = json.loads(line, object_pairs_hook=scoring.unique_keys,
                                   parse_constant=scoring.reject_constant)
                if not isinstance(value, dict):
                    raise ValueError("expected an object")
            except ValueError as exc:
                raise ValueError(f"{path.name}:{number}: {exc}") from exc
            yield value


def identifier(value):
    return isinstance(value, str) and bool(value.strip()) and value.strip() == value


def labels_for_run(path, split):
    labels = list(json_rows(path))
    if not labels:
        raise ValueError("label file contains no clips")
    seen_ids, seen_paths, people = set(), set(), {}
    for row in labels:
        required = {"clip_id", "participant_id", "manifest", "truth"}
        optional = {"session_id", "split", "event_ids", "pair_id", "condition"}
        if not required <= row.keys() or row.keys() - (required | optional):
            raise ValueError("labels require clip_id, participant_id, manifest and truth; optional session_id, split, event_ids, pair_id and condition")
        clip_id, pid = row["clip_id"], row["participant_id"]
        if not identifier(clip_id) or clip_id in seen_ids or not identifier(pid):
            raise ValueError(f"invalid or duplicate clip/participant identifier at {clip_id!r}")
        seen_ids.add(clip_id)
        if "session_id" in row and not identifier(row["session_id"]):
            raise ValueError(f"{clip_id}: invalid session_id")
        if "split" in row and row["split"] not in ("train", "dev", "test"):
            raise ValueError(f"{clip_id}: split must be train, dev or test")
        if people.setdefault(pid, row.get("split")) != row.get("split"):
            raise ValueError(f"participant {pid!r} appears in multiple splits")
        if not identifier(row["manifest"]) or Path(row["manifest"]).anchor:
            raise ValueError(f"{clip_id}: manifest must be a relative path")
        manifest = (path.parent / row["manifest"]).resolve()
        if manifest in seen_paths:
            raise ValueError(f"{clip_id}: manifest already used by another clip")
        seen_paths.add(manifest)
        validate_pair_label(row)
        truth = row["truth"]
        scoring.check_keys(truth, (*scoring.TARGETS, "distance_cm"), f"{clip_id}.truth")
        if any(type(truth[t]) is not bool for t in scoring.TARGETS):
            raise ValueError(f"{clip_id}: both reminder truths must be JSON booleans")
        scoring.check_distance(truth["distance_cm"], f"{clip_id}.truth.distance_cm")
    partitions = set(people.values())
    if None in partitions and len(partitions) != 1:
        raise ValueError("split must be provided for all participants or none")
    if split is not None and partitions == {None}:
        raise ValueError("--split requires a split column in the labels")
    selected_split = split or ("test" if None not in partitions else None)
    selected = [r for r in labels if r.get("split") == selected_split]
    if not selected:
        raise ValueError(f"no clips in selected split {selected_split!r}")
    scoring.validate_event_labels(labels)
    return selected, seen_ids, selected_split or "unsplit"


def load_replay(path, selected_ids, all_ids):
    rows = {}
    for row in json_rows(path):
        scoring.check_keys(row, ("clip_id", "observation", "vlm"), "recorded review")
        clip_id = row["clip_id"]
        if not identifier(clip_id) or clip_id in rows:
            raise ValueError(f"invalid or duplicate replay ID {clip_id!r}")
        rows[clip_id] = {"observation": row["observation"], "vlm": row["vlm"]}
    if rows.keys() != selected_ids and rows.keys() != all_ids:
        raise ValueError("replay IDs must match all selected clips or the entire label file")
    return rows


def replay_provenance(path, protocol):
    if path is None:
        return None
    sidecar = path.with_name("run.json")
    if path.name != "observations.jsonl" or not sidecar.is_file():
        return {"kind": "external_recording", "protocol_verified": False}
    previous = json.loads(sidecar.read_text(encoding="utf-8-sig"))
    if not isinstance(previous, dict) or previous.get("source") not in ("recorded", "doubao_ark"):
        raise ValueError("invalid benchmark run.json beside observations.jsonl")
    if any(previous.get(k) != v for k, v in protocol.items()):
        raise ValueError("replay protocol differs from the duration, sampling gap or distance threshold used to obtain the recorded decisions")
    return {"kind": "benchmark_recording", "source": previous["source"],
            "model": previous.get("model"), "prompt_version": previous.get("prompt_version"),
            "protocol_verified": previous["source"] == "doubao_ark"
                                 or (previous.get("replay_provenance") or {}).get("protocol_verified", False)}


def check_threshold(frames, threshold):
    for frame in frames:
        p = frame["posture"] or {}
        limit = p.get("screen_distance_attention_cm")
        if limit is None and p.get("screen_distance_cm") is None and p.get("screen_distance_too_close") is None:
            continue
        if type(limit) not in (int, float) or not math.isclose(limit, threshold, abs_tol=1e-8):
            raise ValueError(f"frame {frame['id']}: captured distance threshold differs from --distance-threshold-cm")


def write_row(file, row):
    file.write(json.dumps(row, ensure_ascii=False, allow_nan=False) + "\n")


def write_json(path, value):
    # One small status/score document is published by atomic replacement.
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps(value, ensure_ascii=False, allow_nan=False, indent=2) + "\n", encoding="utf-8")
    tmp.replace(path)


def score_rows(predictions, labels):
    metrics = scoring.evaluate(json.dumps(row, allow_nan=False) for row in predictions)
    metrics["event_recall"] = scoring.evaluate_event_recall(predictions, labels)
    metrics["context_pairs"] = evaluate_context_pairs(predictions, labels, tolerance_cm=5.0)
    return metrics


def latency_metrics(samples):
    result = {}
    for name, values in samples.items():
        observed = sorted(v for v in values if v is not None)
        result[name] = {
            "n": len(observed),
            "mean_ms": sum(observed) / len(observed) if observed else None,
            "p95_ms": observed[math.ceil(0.95 * len(observed)) - 1] if observed else None,
        }
    return result


def run(args):
    opts = {"min_duration_s": args.min_duration_s, "max_gap_s": args.max_gap_s}
    if any(not math.isfinite(v) or v <= 0 for v in (*opts.values(), args.distance_threshold_cm)):
        raise ValueError("duration, gap and distance threshold must be finite and positive")
    labels, all_ids, split = labels_for_run(args.labels, args.split)
    selected_ids = {row["clip_id"] for row in labels}
    replay = load_replay(args.observations, selected_ids, all_ids) if args.observations else None
    provenance = replay_provenance(args.observations, {**opts, "distance_threshold_cm": args.distance_threshold_cm})
    if replay is None and not args.allow_cloud_images:
        raise ValueError("live Doubao review requires --allow-cloud-images")
    if args.model and replay is not None:
        raise ValueError("--model applies only to live Doubao inference")
    model = load_settings(args.model).model if replay is None else None
    if args.output.exists():
        raise ValueError("output directory already exists; choose a fresh output directory")

    # Validate input geometry and recorded evidence before any billable requests.
    inputs = []
    for row in labels:
        cid = row["clip_id"]
        manifest = (args.labels.parent / row["manifest"]).resolve()
        try:
            frames, _ = read_manifest(manifest)
            check_threshold(frames, args.distance_threshold_cm)
            start = perf_counter()
            geometry = review_geometry(frames, **opts)
            geometric_ms = 1000 * (perf_counter() - start)
            if replay is not None:
                validate_ark_review(replay[cid], {f["id"] for f in frames})
        except (OSError, ValueError) as exc:
            raise ValueError(f"{cid}: {exc}") from exc
        inputs.append((row, manifest, frames, geometry, geometric_ms))

    args.output.mkdir(parents=True, exist_ok=False)
    source = "recorded" if replay is not None else "doubao_ark"
    run_info = {"status": "running", "source": source, "model": model,
                "prompt_version": PROMPT_VERSION if model else None, "split": split,
                **opts, "distance_threshold_cm": args.distance_threshold_cm, "pair_tolerance_cm": 5.0,
                "selected_clips": len(labels), "participants": len({r["participant_id"] for r in labels}),
                "cloud_calls_completed": 0, "completed_clips": 0}
    if provenance is not None:
        run_info["replay_provenance"] = provenance
    status_path = args.output / "run.json"
    write_json(status_path, run_info)
    predictions, latency = [], defaultdict(list)
    per_person = defaultdict(list)
    current = None
    try:
        with (
            (args.output / "observations.jsonl").open("x", encoding="utf-8") as observations,
            (args.output / "predictions.jsonl").open("x", encoding="utf-8") as paired,
            (args.output / "trace.jsonl").open("x", encoding="utf-8") as trace,
        ):
            for row, manifest, frames, geometry, geometric_ms in inputs:
                current = row["clip_id"]
                api_ms = None
                if replay is None:
                    # Keep even the caller's in-memory model input blind to landmarks and annotated truth.
                    images = [{k: frame.get(k) for k in ("id", "t_s", "image")} for frame in frames]
                    start = perf_counter()
                    review = request_ark_review(images, manifest.parent, model=model, allow_upload=True,
                                                distance_threshold_cm=args.distance_threshold_cm, **opts)
                    api_ms = 1000 * (perf_counter() - start)
                    run_info["cloud_calls_completed"] += 1
                else:
                    review = replay[current]
                write_row(observations, {"clip_id": current, **review})
                observations.flush()
                start = perf_counter()
                fused = review_clip(frames, review["observation"], **opts)
                fused_ms = 1000 * (perf_counter() - start)
                fusion = {t: fused[t]["decision"] for t in scoring.TARGETS}
                fusion["distance_cm"] = fused["screen_distance"]["median_proxy_cm"]
                prediction = {"clip_id": current, "truth": row["truth"], "geometry": geometry,
                              "vlm": review["vlm"], "fusion": fusion}
                scoring.validate_clip(prediction)
                write_row(paired, prediction)
                timings = {"geometry": geometric_ms, "vlm": api_ms,
                           "fusion": fused_ms + api_ms if api_ms is not None else None,
                           "fusion_rule_only": fused_ms}
                write_row(trace, {"clip_id": current, "participant_id": row["participant_id"],
                                  "session_id": row.get("session_id"), "source": source,
                                  "review": fused, "latency_ms": timings})
                predictions.append(prediction)
                per_person[row["participant_id"]].append((prediction, row))
                for name, elapsed in timings.items():
                    latency[name].append(elapsed)
                run_info["completed_clips"] += 1
        metrics = score_rows(predictions, labels)
        metrics["by_participant"] = {pid: score_rows(*zip(*pairs)) for pid, pairs in per_person.items()}
        metrics["latency_ms"] = latency_metrics(latency)
        (args.output / "report.md").write_text(render_report(metrics, {**run_info, "status": "complete"}), encoding="utf-8")
        write_json(args.output / "metrics.json", metrics)
    except (Exception, KeyboardInterrupt) as exc:
        run_info.update(status="incomplete", failed_clip=current)
        write_json(status_path, run_info)
        if isinstance(exc, KeyboardInterrupt):
            raise
        raise ValueError(f"batch failed near {current!r}: {exc}") from exc
    run_info["status"] = "complete"
    write_json(status_path, run_info)
    return metrics


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("labels", type=Path, help="labelled clips as JSON Lines")
    source = parser.add_mutually_exclusive_group(required=True)
    source.add_argument("--observations", type=Path, help="recorded blind model results; no network access")
    source.add_argument("--allow-cloud-images", action="store_true", help="allow sending selected frames to Volcengine Ark")
    parser.add_argument("--model", help="Ark model or endpoint ID; defaults to ARK_MODEL or Doubao Seed")
    parser.add_argument("--output", required=True, type=Path, help="new run directory")
    parser.add_argument("--split", choices=("train", "dev", "test"), help="defaults to test for partitioned datasets")
    parser.add_argument("--min-duration-s", type=float, default=5.0)
    parser.add_argument("--max-gap-s", type=float, default=4.0, help="maximum gap between webcam evaluation windows")
    parser.add_argument("--distance-threshold-cm", type=float, default=50.0)
    args = parser.parse_args(argv)
    try:
        metrics = run(args)
    except (OSError, ValueError, http.client.HTTPException) as exc:
        parser.exit(2, f"benchmark failed: {exc}\n")
    print(f"{metrics['clips']} paired clips scored. Results: {args.output / 'metrics.json'}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
