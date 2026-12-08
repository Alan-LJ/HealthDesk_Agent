"""Read replay artifacts and export a whitelist-only, image-free public demo."""
from __future__ import annotations

from collections import Counter
import json
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parents[1]
DEFAULT_DEMO = PROJECT_ROOT / "examples" / "head_eye_demo" / "demo_run.json"
FEATURES = (
    "score", "posture_state", "head_pitch_deg", "head_yaw_deg", "head_roll_deg",
    "screen_distance_cm", "screen_distance_quality", "screen_distance_confidence",
    "screen_distance_attention_cm", "screen_distance_too_close",
)
DECISIONS = {"remind": "提醒候选", "no_reminder": "无需提醒", "abstain": "证据不足"}
CATEGORIES = {
    "unknown": "无法确定", "screen_likely": "可能看屏", "offscreen_likely": "可能离屏",
    "frontal": "正向", "down": "低头", "turned": "转头", "upright": "直立",
    "leaning": "前倾 / 偏离", "clear": "清晰", "limited": "受限", "unusable": "不可用",
}
REASONS = {
    "insufficient_visual_attention_evidence": "画面不足以确认主屏注视方向，暂不生成近距看屏提醒。",
    "posture_evidence_disagreement": "几何评分偏离基线，但视觉显示上身直立；两路证据冲突，保留判断。",
    "baseline_and_upright": "几何评分符合个人基线，视觉也显示上身直立。",
    "vlm_pending": "尚无可用的视觉复核结果。",
    "distance_unavailable": "缺少通过质量筛选的距离读数。",
    "insufficient_joint_distance_evidence": "有效测距与注视证据的共同持续时间不足。",
    "insufficient_joint_posture_evidence": "几何与视觉姿态证据的共同持续时间不足。",
    "sustained_offscreen_visual_evidence": "连续视觉证据支持离屏，抑制主屏近距提醒。",
    "sustained_near_screen_use": "有效近距测量与看屏证据持续重合，形成提醒候选。",
    "distance_above_or_at_threshold": "有效距离不小于配置阈值。",
    "posture_deviation_confirmed": "几何与视觉共同支持持续偏离个人坐姿基线。",
}


def read_json(path):
    return json.loads(Path(path).read_text(encoding="utf-8-sig"))


def read_rows(path):
    path = Path(path)
    if not path.exists():
        return []
    return [json.loads(line) for line in path.read_text(encoding="utf-8-sig").splitlines() if line.strip()]


def _decision(value):
    return {k: value[k] for k in ("decision", "reason", "geometry_frame_ids", "visual_frame_ids")}


def export_run(run_path):
    """Do not copy file paths, participant IDs, provider IDs, keys or image bytes."""
    run_path = Path(run_path).resolve()
    info = read_json(run_path / "run.json")
    events = read_rows(run_path / "events.jsonl")
    observations = {r["clip_id"]: r["observation"] for r in read_rows(run_path / "observations.jsonl")}
    traces = {r["clip_id"]: r for r in read_rows(run_path / "trace.jsonl")}
    features = {}
    for row in read_rows(run_path / "features.jsonl"):
        features.setdefault(row["clip_id"], []).append(row)
    clips = []
    for i, event in enumerate(events, 1):
        cid, review = event["clip_id"], event["review"]
        observation = observations.get(cid, {"frames": []})
        rows = {r["frame_id"]: r for r in observation["frames"]}
        frames = []
        for row in features.get(cid, []):
            visual = rows.get(row["frame_id"])
            frames.append({"id": row["frame_id"], "t_s": row["t_s"],
                           "features": {k: row["features"].get(k) for k in FEATURES},
                           "observation": ({k: visual[k] for k in
                               ("attention", "head", "posture", "visibility", "evidence")} if visual else None)})
        if not frames:
            raise ValueError("replay event has no feature frames")
        trace = traces.get(cid, {})
        # Use neutral titles: task instructions are not human-reviewed truth labels.
        clips.append({"id": f"clip_{i:02d}", "title": f"采集片段 {i:02d}", "frames": frames,
                      "vlm_status": event["vlm_status"], "latency_ms": trace.get("vlm_latency_ms"),
                      "review": {"geometry": {k: review["geometry"][k] for k in
                          ("posture", "screen_distance", "distance_cm")},
                          "attention": review["attention"], "head": review["head"],
                          "posture": _decision(review["posture"]),
                          "screen_distance": _decision(review["screen_distance"])}})
    if not clips:
        raise ValueError("run contains no completed replay events")
    return {"schema_version": "head-eye-demo-v1", "provenance": "recorded_pipeline_outputs",
            "model": info.get("model_requested"), "prompt_version": info.get("prompt_version"),
            "labels_status": "pending_review", "accuracy_metrics_available": False,
            "contains_original_images": False, "clips": clips}


def load_demo(path=DEFAULT_DEMO):
    data = read_json(path)
    if data.get("schema_version") != "head-eye-demo-v1" or not data.get("clips"):
        raise ValueError("unsupported or empty demo replay")
    return data


def local_images(run_path):
    """Resolve preview images only when explicitly requested; never part of the export."""
    info = read_json(Path(run_path) / "run.json")
    root = Path(info["session"]).resolve().parent
    result = []
    for event in read_rows(Path(run_path) / "events.jsonl"):
        manifest = Path(event["manifest"]).resolve()
        if not manifest.is_relative_to(root):
            raise ValueError("preview manifest is outside the captured session")
        paths = []
        for frame in read_json(manifest)["frames"]:
            image = (manifest.parent / frame["image"]).resolve()
            if not image.is_relative_to(manifest.parent) or not image.is_file():
                raise ValueError("preview image is missing or outside the clip")
            paths.append(image)
        result.append(paths)
    return result


def summary(data):
    clips = data["clips"]
    return {"clips": len(clips), "frames": sum(len(c["frames"]) for c in clips),
            "vlm_ok": sum(c["vlm_status"] == "ok" for c in clips),
            "distance": dict(Counter(c["review"]["screen_distance"]["decision"] for c in clips)),
            "posture_conflicts": sum(c["review"]["posture"]["reason"] == "posture_evidence_disagreement" for c in clips)}
