"""Run a captured frontal session through geometry, optional VLM review and event fusion.

No human truth labels are required. Default mode never contacts a model.
Use --mode ark --allow-cloud-images only to authorize the selected local images.
"""
from __future__ import annotations

import argparse
from collections import Counter
from datetime import datetime, timedelta, timezone
import hashlib
import http.client
import json
import math
import os
from pathlib import Path
import sys
from time import perf_counter

SCRIPTS = Path(__file__).resolve().parent
PROJECT_ROOT = SCRIPTS.parent
sys.path.insert(0, str(SCRIPTS))
sys.path.insert(0, str(PROJECT_ROOT))
sys.path.insert(0, str(PROJECT_ROOT / "healthdesk_agent"))
from head_eye_review import review_head_eye_clip, validate_head_eye_observation
from ark_desk_vision import DEFAULT_MODEL
from ark_head_eye_vision import PROMPT, PROMPT_VERSION, request_head_eye_review
from check_ark_connection import check_connection, prompted_ark_key
from scripts.ark_config import load_settings
from review_desk_clip import build_image_content, read_limited, read_manifest


FEATURE_KEYS = (
    "source", "camera_index", "person_detected", "calibrated", "last_update_time",
    "score", "posture_state", "signal_quality", "confidence", "scoring_mode",
    "head_pitch_deg", "head_yaw_deg", "head_roll_deg", "iris_diameter_px", "binocular_difference_ratio",
    "screen_distance_cm", "screen_distance_quality", "screen_distance_confidence",
    "screen_distance_calibrated", "screen_distance_sample_count", "screen_distance_attention_cm",
    "screen_distance_too_close",
)


def write_json(path, value):
    temp = path.with_suffix(".tmp")
    temp.write_text(json.dumps(value, ensure_ascii=False, allow_nan=False, indent=2) + "\n", encoding="utf-8")
    temp.replace(path)


def write_row(stream, value):
    stream.write(json.dumps(value, ensure_ascii=False, allow_nan=False) + "\n")
    stream.flush()


def contained_file(root, name):
    if not isinstance(name, str) or not name.strip() or Path(name).anchor:
        raise ValueError("a session manifest must be a relative file path")
    path = (root / name).resolve()
    if not path.is_relative_to(root) or not path.is_file():
        raise ValueError("session manifests must stay inside the session directory")
    return path


def latest_session():
    paths = list((PROJECT_ROOT / "data" / "vision_review" / "pilot").rglob("session.json"))
    if not paths:
        raise ValueError("no capture session found; pass its session.json explicitly")
    return max(paths, key=lambda p: p.stat().st_mtime)


def load_inputs(session_path, opts):
    session_path = session_path.resolve()
    root = session_path.parent
    session = json.loads(read_limited(session_path, 4 * 1024 * 1024).decode("utf-8-sig"))
    if not isinstance(session, dict) or not isinstance(session.get("jobs"), list):
        raise ValueError("input requires a capture session.json with jobs")
    clips, seen = [], set()
    for job in session["jobs"]:
        if job.get("action") == "calibration" or job.get("status") != "complete":
            continue
        attempts = [a for a in job.get("attempts", []) if a.get("status") == "complete"]
        if not attempts:
            raise ValueError("completed action has no completed capture attempt")
        manifest = contained_file(root, attempts[-1].get("manifest"))
        clip_id = manifest.parent.name
        if clip_id in seen:
            raise ValueError("duplicate clip IDs in capture session")
        seen.add(clip_id)
        frames, _ = read_manifest(manifest)
        # Validate every image/path/size before any cloud request, including
        # geometry-only runs, while keeping task instructions out of model input.
        images = [{k: f.get(k) for k in ("id", "t_s", "image")} for f in frames]
        build_image_content(images, manifest.parent, "input preflight")
        geometry = review_head_eye_clip(frames, **opts)
        fingerprint = hashlib.sha256(manifest.read_bytes())
        for frame in frames:
            fingerprint.update((manifest.parent / frame["image"]).read_bytes())
        clips.append({"clip_id": clip_id, "manifest": manifest, "frames": frames,
                      "images": images, "input_sha256": fingerprint.hexdigest(), "geometry": geometry})
    if not clips:
        raise ValueError("session contains no completed action clips")
    return session_path, session, clips


def load_replay(path, clips):
    observations = {}
    for number, line in enumerate(read_limited(path, 16 * 1024 * 1024).decode("utf-8-sig").splitlines(), 1):
        if not line.strip():
            continue
        row = json.loads(line)
        if not isinstance(row, dict) or set(row) != {"clip_id", "observation"}:
            raise ValueError(f"replay line {number} requires only clip_id and observation")
        cid = row["clip_id"]
        if not isinstance(cid, str) or cid in observations:
            raise ValueError("invalid or duplicate replay clip ID")
        observations[cid] = row["observation"]
    if observations.keys() != {c["clip_id"] for c in clips}:
        raise ValueError("replay must contain exactly the selected session clips")
    for clip in clips:
        validate_head_eye_observation(observations[clip["clip_id"]], [f["id"] for f in clip["frames"]])
    return observations


def run(args):
    opts = {"min_duration_s": args.min_duration_s, "max_gap_s": args.max_gap_s}
    if any(type(v) not in (int, float) or not math.isfinite(v) or v <= 0 for v in opts.values()):
        raise ValueError("duration and gap must be positive finite numbers")
    if args.mode not in ("geometry", "replay", "ark"):
        raise ValueError("unknown pipeline mode")
    if args.mode == "ark" and not args.allow_cloud_images:
        raise ValueError("Ark mode requires explicit --allow-cloud-images")
    if args.mode != "ark" and (args.allow_cloud_images or args.model):
        raise ValueError("cloud consent and model apply only to Ark mode")
    if (args.mode == "replay") != (args.observations is not None):
        raise ValueError("--observations is required only in replay mode")
    path, session, clips = load_inputs(args.session or latest_session(), opts)
    limit = getattr(args, "limit_clips", None)
    if limit is not None:
        if type(limit) is not int or limit < 1:
            raise ValueError("limit-clips must be a positive integer")
        clips = clips[:limit]
    replay = load_replay(args.observations, clips) if args.mode == "replay" else None
    model = load_settings(args.model).model if args.mode == "ark" else None
    output = args.output.resolve() if args.output else (
        PROJECT_ROOT / "data" / "vision_review" / "pipeline_runs"
        / datetime.now(timezone(timedelta(hours=8))).strftime("head_eye_%Y%m%d_%H%M%S_%f")
    )
    output.mkdir(parents=True, exist_ok=False)
    run_info = {"schema_version": "1.0", "status": "running", "mode": args.mode,
                "data_acceptance": "pilot_accepted_for_pipeline", "labels_status": "pending_review",
                "evaluation_performed": False, "session": str(path),
                "source_session_sha256": hashlib.sha256(path.read_bytes()).hexdigest(),
                "model_requested": model, "prompt_version": PROMPT_VERSION,
                "prompt_sha256": hashlib.sha256(PROMPT.encode("utf-8")).hexdigest(),
                "selected_clips": len(clips), "completed_clips": 0, "cloud_calls_attempted": 0,
                "vlm_errors": 0, **opts,
                "input_fingerprints": {c["clip_id"]: c["input_sha256"] for c in clips}}
    write_json(output / "run.json", run_info)
    counts = Counter()
    try:
        with ((output / "features.jsonl").open("x", encoding="utf-8") as features,
              (output / "observations.jsonl").open("x", encoding="utf-8") as observations,
              (output / "events.jsonl").open("x", encoding="utf-8") as events,
              (output / "trace.jsonl").open("x", encoding="utf-8") as trace):
            for index, clip in enumerate(clips, 1):
                cid, frames = clip["clip_id"], clip["frames"]
                print(f"[{index}/{len(clips)}] Processing {cid} ({args.mode})", flush=True)
                for frame in frames:
                    payload = frame["posture"] or {}
                    write_row(features, {"clip_id": cid, "frame_id": frame["id"], "t_s": frame["t_s"],
                        "features": {k: payload.get(k) for k in FEATURE_KEYS},
                        "eye_corner_normalized_features_available": False})
                visual, metadata, error = None, {}, None
                state = "not_requested" if args.mode == "geometry" else "ok"
                start = perf_counter()
                if args.mode == "replay":
                    visual = replay[cid]
                elif args.mode == "ark":
                    run_info["cloud_calls_attempted"] += 1
                    try:
                        visual, metadata = request_head_eye_review(clip["images"], clip["manifest"].parent,
                                                                 model=model, allow_upload=True)
                    except (OSError, ValueError, http.client.HTTPException) as exc:
                        state = "error"
                        error = type(exc).__name__
                        run_info["vlm_errors"] += 1
                elapsed = round(1000 * (perf_counter() - start), 3) if args.mode == "ark" else None
                if visual is not None:
                    validate_head_eye_observation(visual, [f["id"] for f in frames])
                    write_row(observations, {"clip_id": cid, "observation": visual})
                review = review_head_eye_clip(frames, visual, **opts)
                identity = json.dumps({"input": clip["input_sha256"], "observation": visual, "options": opts,
                                       "prompt_version": PROMPT_VERSION}, sort_keys=True, ensure_ascii=False)
                event = {"schema_version": "1.0", "event_id": hashlib.sha256(identity.encode()).hexdigest()[:24],
                         "event_type": "head_eye_clip_review", "clip_id": cid,
                         "session_id": path.parent.name, "manifest": str(clip["manifest"]),
                         "window_start": (frames[0]["posture"] or {}).get("last_update_time"),
                         "window_end": (frames[-1]["posture"] or {}).get("last_update_time"),
                         "vlm_status": state, "vlm_source": args.mode, "review": review,
                         "labels_status": "pending_review", "notification_sent": False}
                write_row(events, event)
                write_row(trace, {"clip_id": cid, "input_sha256": clip["input_sha256"], "vlm_status": state,
                                  "error_type": error, "vlm_latency_ms": elapsed, "provider": metadata,
                                  "head_eye_prompt_version": PROMPT_VERSION, "event_id": event["event_id"]})
                counts[review["screen_distance"]["decision"]] += 1
                run_info["completed_clips"] += 1
                write_json(output / "run.json", run_info)
        status = "complete_geometry_only" if args.mode == "geometry" else (
            "complete_with_vlm_errors" if run_info["vlm_errors"] else "complete")
        run_info["status"] = status
        summary = {"status": status, "clips": len(clips), "vlm_mode": args.mode,
                   "screen_distance_decisions": dict(counts), "labels_status": "pending_review",
                   "accuracy_metrics_available": False, "output": str(output)}
        write_json(output / "summary.json", summary)
        print(json.dumps(summary, ensure_ascii=False, indent=2))
        return summary
    except BaseException:
        run_info["status"] = "incomplete"
        raise
    finally:
        write_json(output / "run.json", run_info)


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("session", nargs="?", type=Path, help="capture session.json; defaults to latest pilot session")
    parser.add_argument("--mode", choices=("geometry", "replay", "ark"), default="geometry")
    parser.add_argument("--observations", type=Path, help="recorded head/eye observations for replay")
    parser.add_argument("--allow-cloud-images", action="store_true")
    parser.add_argument("--model", help="Override model in project-local ark_config.local.json")
    parser.add_argument("--output", type=Path, help="new run directory")
    parser.add_argument("--limit-clips", type=int, help="process only the first N action clips, e.g. 1 for connection validation")
    key_input = parser.add_mutually_exclusive_group()
    key_input.add_argument("--prompt-key", action="store_true", help="Read a hidden key and check text connectivity before running Ark mode")
    key_input.add_argument("--key-dialog", action="store_true", help="Enter the key in a masked window with an explicit Paste button")
    parser.add_argument("--min-duration-s", type=float, default=5.0)
    parser.add_argument("--max-gap-s", type=float, default=4.0)
    args = parser.parse_args(argv)
    if (args.prompt_key or args.key_dialog) and (args.mode != "ark" or not args.allow_cloud_images):
        parser.error("interactive key entry requires --mode ark --allow-cloud-images")
    try:
        if args.prompt_key or args.key_dialog:
            with prompted_ark_key(dialog=args.key_dialog):
                connection = check_connection(args.model)
                print(json.dumps(connection, ensure_ascii=False, indent=2))
                if not connection["ok"]:
                    return 1
                summary = run(args)
        else:
            summary = run(args)
    except (KeyboardInterrupt, EOFError):
        print("\n运行已取消，已完成的输出保留。")
        return 130
    except (OSError, ValueError) as exc:
        parser.exit(2, f"head/eye pipeline failed: {exc}\n")
    return 1 if summary["status"] == "complete_with_vlm_errors" else 0


if __name__ == "__main__":
    raise SystemExit(main())
