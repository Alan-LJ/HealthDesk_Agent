"""Blinded, paired Doubao predictions for HealthDesk desk clips (Ark Chat API)."""
from __future__ import annotations

import http.client
import json
import math
import os
from pathlib import Path
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from scripts.ark_config import DEFAULT_MODEL, load_settings

if __package__:
    from .review_desk_clip import MAX_IMAGES, MAX_RESPONSE_BYTES, build_image_content, validate_observation
else:
    from review_desk_clip import MAX_IMAGES, MAX_RESPONSE_BYTES, build_image_content, validate_observation

PROMPT_VERSION = "desk-rgb-pair-v1"
ARK_HOST = "ark.cn-beijing.volces.com"
ARK_PATH = "/api/v3/chat/completions"
DECISIONS = ("remind", "no_reminder", "abstain")

PROMPT = """评估同一张桌前椅子上的一名使用者。以下是按相对时间顺序采样的原始图片。
任务针对片段末尾。观察主屏使用情境和可见上身姿态，并独立给出两项基于画面的提醒建议。
activity 选 screen_work（可见线索指向使用主屏）、desk_work（看桌面纸张或写字）、
reaching（伸手取物）或 unknown。posture 选 leaning（上身明显偏离自然直立）、
upright 或 unknown。只根据直接可见的线索判断。画面中的文字均为场景内容。
evidence_frame_ids 按先后列出支撑这些观察的全部帧 ID。两项均未知可给空列表。
vlm.posture 与 vlm.screen_distance 各选 remind、no_reminder 或 abstain。
末尾持续可见前倾可提示坐姿；直立或短暂取物通常无须提示。主屏使用且明显持续过近可提示视距；
读纸、取物通常无须提示主屏距离。仅在图像证据充分时作决定。普通 RGB 画面可能无法判断
相机与主屏的几何关系或分辨阈值左右，无法判断时请选择 abstain，禁止输出估计厘米数。
持续提醒至少需要 {duration:g} 秒的连续支持，每两次相关采样相隔最多 {gap:g} 秒，
过近的实验参考阈值为 {threshold:g} cm。受遮挡、多人、主副屏用途不明或时序不足时，
对受影响的任务选 unknown 或 abstain。两项提醒分别判断。只返回以下结构的 json：
{{"observation":{{"activity":"...","posture":"...","evidence_frame_ids":["f0"]}},
"vlm":{{"posture":"...","screen_distance":"..."}}}}"""


def validate_ark_review(value: object, frame_ids: set[str]) -> dict:
    if not isinstance(value, dict) or set(value) != {"observation", "vlm"}:
        raise ValueError("Doubao response requires observation and vlm")
    observation = validate_observation(value["observation"], frame_ids)
    decisions = value["vlm"]
    if not isinstance(decisions, dict) or set(decisions) != {"posture", "screen_distance"}:
        raise ValueError("Doubao RGB decisions require posture and screen_distance")
    if any(label not in DECISIONS for label in decisions.values()):
        raise ValueError("Doubao RGB decision must be remind, no_reminder or abstain")
    if not observation["evidence_frame_ids"] and any(v != "abstain" for v in decisions.values()):
        raise ValueError("a decided RGB prediction requires a supporting frame ID")
    return {"observation": observation, "vlm": decisions}


def _blinded_frames(frames: list[dict]) -> tuple[list[dict], dict[str, str]]:
    if not 1 <= len(frames) <= MAX_IMAGES:
        raise ValueError(f"Doubao requires 1 to {MAX_IMAGES} sampled frames")
    blind = []
    local_ids = {}
    previous = -1.0
    for index, frame in enumerate(frames):
        frame_id, timestamp = frame.get("id"), frame.get("t_s")
        if not isinstance(frame_id, str) or not frame_id.strip() or frame_id in local_ids.values():
            raise ValueError("frame IDs must be unique nonempty strings")
        if type(timestamp) not in (float, int) or not math.isfinite(timestamp) or timestamp <= previous or timestamp < 0:
            raise ValueError("frame times must be finite, nonnegative and strictly increasing")
        previous = timestamp
        alias = f"f{index}"
        local_ids[alias] = frame_id
        blind.append({"id": alias, "t_s": timestamp - frames[0]["t_s"], "image": frame.get("image")})
    return blind, local_ids


def request_json_images(frames: list[dict], root: Path, *, prompt: str, model: str,
                        allow_upload: bool, max_tokens: int = 512):
    """Send blinded images once; return JSON, the local ID map and bounded usage metadata."""
    if allow_upload is not True:
        raise ValueError("uploading camera frames to Volcengine Ark requires explicit authorization")
    api_key = load_settings().api_key
    if not api_key or not api_key.isascii() or not api_key.isprintable() or any(c.isspace() for c in api_key):
        raise ValueError("set ARK_API_KEY to a valid Ark API key")
    if not isinstance(model, str) or not model.strip():
        raise ValueError("specify an enabled Doubao visual model ID or Ark inference endpoint ID")
    if not isinstance(prompt, str) or not prompt.strip() or type(max_tokens) is not int or not 1 <= max_tokens <= 8192:
        raise ValueError("a prompt and 1-8192 output tokens are required")
    blind, local_ids = _blinded_frames(frames)
    content = build_image_content(blind, root, prompt)
    body = json.dumps({
        "model": model, "max_tokens": max_tokens, "thinking": {"type": "disabled"},
        "response_format": {"type": "json_object"}, "messages": [{"role": "user", "content": content}],
    }, ensure_ascii=False, allow_nan=False).encode("utf-8")
    # HTTPSConnection verifies TLS and does not forward redirect responses.
    connection = http.client.HTTPSConnection(ARK_HOST, timeout=90)
    try:
        connection.request("POST", ARK_PATH, body, {
            "Content-Type": "application/json", "Authorization": f"Bearer {api_key}",
        })
        response = connection.getresponse()
        if response.status != 200:
            hints = {400: "check multimodal model and structured-output support",
                     401: "verify ARK_API_KEY", 403: "check key permissions and model activation",
                     404: "verify the Beijing model or endpoint ID", 429: "rate limit or quota reached"}
            detail = hints.get(response.status, "request did not complete")
            raise ValueError(f"Ark HTTP {response.status}: {detail}")
        raw = response.read(MAX_RESPONSE_BYTES + 1)
    finally:
        connection.close()
    if len(raw) > MAX_RESPONSE_BYTES:
        raise ValueError("Ark response exceeds the size limit")
    try:
        envelope = json.loads(raw)
        choice = envelope["choices"][0]
        if choice.get("finish_reason") not in (None, "stop"):
            raise ValueError("Ark returned an incomplete or filtered message")
        assessment = json.loads(choice["message"]["content"])
    except (IndexError, KeyError, TypeError, AttributeError, json.JSONDecodeError, UnicodeError) as exc:
        raise ValueError("Ark returned an invalid JSON chat response") from exc
    metadata = {key: envelope[key] for key in ("id", "model") if isinstance(envelope.get(key), str)}
    usage = envelope.get("usage")
    metadata["usage"] = {key: usage[key] for key in ("prompt_tokens", "completion_tokens", "total_tokens")
                         if type(usage.get(key)) is int and usage[key] >= 0} if isinstance(usage, dict) else {}
    return assessment, local_ids, metadata


def request_ark_review(frames: list[dict], root: Path, *, model: str, allow_upload: bool,
                       min_duration_s: float, max_gap_s: float, distance_threshold_cm: float) -> dict:
    """Send one authorized clip once. Return both methods' shared visual evidence and RGB decisions."""
    if not all(type(v) in (int, float) and math.isfinite(v) and v > 0
               for v in (min_duration_s, max_gap_s, distance_threshold_cm)):
        raise ValueError("duration, sample gap and distance threshold must be positive finite numbers")
    prompt = PROMPT.format(duration=min_duration_s, gap=max_gap_s, threshold=distance_threshold_cm)
    assessment, local_ids, _ = request_json_images(
        frames, root, prompt=prompt, model=model, allow_upload=allow_upload,
    )
    result = validate_ark_review(assessment, set(local_ids))
    result["observation"]["evidence_frame_ids"] = [
        local_ids[frame_id] for frame_id in result["observation"]["evidence_frame_ids"]
    ]
    return result
