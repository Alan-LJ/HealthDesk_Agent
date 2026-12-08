"""Collect frontal head/eye actions interactively, closing the camera between clips.

Run with the project environment: python scripts/capture_desk_session.py --save-frames
The default pilot records a fresh calibration, then six actions at 60 and 40 cm.
Only Enter starts a camera process; every clip finishes before the next prompt.
"""
from __future__ import annotations

import argparse
from datetime import datetime, timedelta, timezone
import json
import math
from pathlib import Path
import re
import subprocess
import sys

if __package__:
    from .capture_desk_clip import load_calibration
else:
    from capture_desk_clip import load_calibration


PROJECT_ROOT = Path(__file__).resolve().parents[1]
CAPTURE_SCRIPT = Path(__file__).with_name("capture_desk_clip.py")
PROTOCOL_VERSION = "frontal-head-eye-pilot-v1"
# These are task instructions, not observed gaze or reminder ground truth.
ACTIONS = (
    ("screen_center", "正面看主屏中心", "自然正坐，头部基本不动，持续看主屏中央的一段文字。"),
    ("screen_lower_eyes", "头不动，眼睛看屏幕下部", "保持头部自然正向，只移动眼睛，持续看主屏下部的内容。"),
    ("offscreen_lower_eyes", "头不动，眼睛看屏幕外下方", "保持头部基本不动，只移动眼睛，持续看主屏下边框之外的下方位置。"),
    ("head_down_screen", "轻微低头，眼睛仍看主屏", "在舒适范围内轻微低头，同时用眼睛持续看主屏内容；不要勉强扭颈。"),
    ("head_down_offscreen", "低头，眼睛看屏幕外", "自然低头，持续看主屏之外的下方位置，不要求桌面物品入镜。"),
    ("turned_away", "转头看主屏外侧", "自然向一侧转头，持续看主屏范围之外，直到本次采集结束。"),
)


def now_iso():
    return datetime.now(timezone.utc).isoformat()


def write_status(path: Path, value: dict):
    temp = path.with_suffix(".tmp")
    temp.write_text(json.dumps(value, ensure_ascii=False, allow_nan=False, indent=2) + "\n", encoding="utf-8")
    temp.replace(path)


def build_jobs(distances, repetitions, *, include_calibration):
    jobs = []
    if include_calibration:
        jobs.append({"action": "calibration", "title": "个人正坐与虹膜校准",
                     "instruction": "在参考距离处自然正坐、正对主屏。校准完成后仍保持原姿势，直到本段结束。",
                     "target_distance_cm": None, "repetition": 1})
    for repetition in range(1, repetitions + 1):
        for distance in distances:
            for action, title, instruction in ACTIONS:
                jobs.append({"action": action, "title": title, "instruction": instruction,
                             "target_distance_cm": distance, "repetition": repetition})
    for index, job in enumerate(jobs, 1):
        job.update(index=index, status="pending", attempts=[])
    return jobs


def capture_command(args, output, calibration):
    command = [sys.executable, str(CAPTURE_SCRIPT), "--save-frames", "--progress",
               "--reference-cm", str(args.reference_cm), "--camera-index", str(args.camera_index),
               "--distance-threshold-cm", str(args.distance_threshold_cm),
               "--frames", str(args.frames), "--timeout-s", str(args.timeout_s),
               "--output", str(output)]
    if calibration is not None:
        command.extend(["--reuse-calibration-from", str(calibration)])
    return command


def run_session(args):
    calibration = args.reuse_calibration_from
    if calibration is not None:
        calibration = calibration.resolve()
        load_calibration(calibration, args.camera_index, args.reference_cm)
    output = args.output.resolve() if args.output else (
        PROJECT_ROOT / "data" / "vision_review" / "pilot" / args.participant_id
        / datetime.now(timezone(timedelta(hours=8))).strftime("session_%Y%m%d_%H%M%S_%f")
    )
    output.mkdir(parents=True, exist_ok=False)
    status_path = output / "session.json"
    session = {
        "protocol_version": PROTOCOL_VERSION, "participant_id": args.participant_id,
        "created_at": now_iso(), "status": "running", "camera_index": args.camera_index,
        "calibration_reference_cm": args.reference_cm, "distance_threshold_cm": args.distance_threshold_cm,
        "frames_per_clip": args.frames, "calibration_manifest": str(calibration) if calibration else None,
        "label_note": "动作和目标距离是实验指令，不是经核验的注视、测距或提醒真值；本轮属于试采。",
        "jobs": build_jobs(args.distances_cm, args.repetitions, include_calibration=calibration is None),
    }
    write_status(status_path, session)
    print(f"\n采集目录：{output}\n共 {len(session['jobs'])} 项。只保存本地关键帧和几何结果。", flush=True)
    print("固定摄像头和屏幕角度；每段先摆好动作再按 Enter，保持到采样结束。", flush=True)
    if calibration is not None:
        print("正在复用校准，仅适用于同一参与者、同一机位、分辨率、缩放和屏幕角度。", flush=True)
    print("动作之间摄像头关闭。Enter 开始当前动作，s 跳过动作，q 结束本轮。", flush=True)
    active_attempt = None
    try:
        for job in session["jobs"]:
            while True:
                distance = job["target_distance_cm"] or args.reference_cm
                print(f"\n[{job['index']}/{len(session['jobs'])}] {job['title']} · 目标位置 {distance:g} cm", flush=True)
                print(job["instruction"], flush=True)
                print("先独立测量位置；机位、屏幕角度及缩放保持不变。", flush=True)
                command = input("摄像头已关闭。准备好后按 Enter 开始（s 跳过 / q 退出）：").strip().lower()
                if command == "q":
                    session["status"] = "stopped"
                    return 0
                if command == "s":
                    if job["action"] == "calibration":
                        print("后续动作需要有效校准，请先完成校准，或输入 q 结束。", flush=True)
                        continue
                    job["status"] = "skipped"
                    write_status(status_path, session)
                    break
                if command:
                    print("请输入 Enter、s 或 q。", flush=True)
                    continue
                take = len(job["attempts"]) + 1
                clip_dir = output / f"{job['index']:02d}_{job['action']}_{distance:g}cm_take{take:02d}"
                active_attempt = {"take": take, "directory": clip_dir.name, "status": "running", "started_at": now_iso()}
                job["attempts"].append(active_attempt)
                job["status"] = "running"
                write_status(status_path, session)
                print("正在开启摄像头……请持续保持当前动作。", flush=True)
                try:
                    # A separate process owns each camera lifetime. run() waits
                    # for exit; timeout/interrupt also terminates and reaps it.
                    result = subprocess.run(
                        capture_command(args, clip_dir, calibration), input="\n", text=True,
                        cwd=PROJECT_ROOT, timeout=args.timeout_s + 30,
                    )
                    if result.returncode:
                        raise RuntimeError(f"采集进程退出码为 {result.returncode}，请查看上方错误。")
                    manifest = clip_dir / "manifest.json"
                    load_calibration(manifest, args.camera_index, args.reference_cm)
                except (OSError, ValueError, RuntimeError, subprocess.TimeoutExpired) as exc:
                    active_attempt.update(status="failed", ended_at=now_iso(), error=str(exc))
                    job["status"] = "failed"
                    write_status(status_path, session)
                    print(f"本段失败，采集进程已结束：{exc}\n下一次 Enter 重试同一动作，并使用新的目录。", flush=True)
                    active_attempt = None
                    continue
                active_attempt.update(status="complete", ended_at=now_iso(), manifest=str(manifest.relative_to(output)))
                job["status"] = "complete"
                if job["action"] == "calibration":
                    calibration = manifest
                    session["calibration_manifest"] = str(calibration)
                write_status(status_path, session)
                print(f"本段完成，摄像头已关闭。已保存：{manifest}", flush=True)
                active_attempt = None
                break
        session["status"] = "complete_with_skips" if any(j["status"] == "skipped" for j in session["jobs"]) else "complete"
        return 0
    except (KeyboardInterrupt, EOFError):
        if active_attempt is not None:
            active_attempt.update(status="interrupted", ended_at=now_iso())
            job["status"] = "interrupted"
        session["status"] = "interrupted"
        print("\n本轮已停止，已完成的片段保留。", flush=True)
        return 130
    except BaseException:
        session["status"] = "failed"
        raise
    finally:
        session["updated_at"] = now_iso()
        write_status(status_path, session)
        print(f"本轮状态：{session['status']}；记录：{status_path}", flush=True)


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--save-frames", action="store_true", required=True, help="Allow saving local camera images")
    parser.add_argument("--participant-id", default="p01", help="Anonymous participant ID")
    parser.add_argument("--output", type=Path, help="New session directory; default is timestamped under data/vision_review/pilot")
    parser.add_argument("--reference-cm", type=float, default=60.0, help="Physically measured personal calibration distance")
    parser.add_argument("--reuse-calibration-from", type=Path, metavar="MANIFEST", help="Only reuse for unchanged person/camera/display setup")
    parser.add_argument("--distances-cm", type=float, nargs="+", default=[60.0, 40.0], help="Intended positions, not measured distance ground truth")
    parser.add_argument("--repetitions", type=int, choices=range(1, 6), default=1)
    parser.add_argument("--frames", type=int, choices=range(2, 9), default=4)
    parser.add_argument("--camera-index", type=int, default=0)
    parser.add_argument("--distance-threshold-cm", type=float, default=50.0)
    parser.add_argument("--timeout-s", type=float, default=60.0)
    args = parser.parse_args(argv)
    if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_-]{0,63}", args.participant_id):
        parser.error("participant-id must be 1-64 letters, digits, underscores or hyphens")
    if not math.isfinite(args.reference_cm) or not 30 <= args.reference_cm <= 120 or args.camera_index < 0:
        parser.error("use 30-120 reference cm and a nonnegative camera index")
    if any(not math.isfinite(d) or not 30 <= d <= 120 for d in args.distances_cm) or len(set(args.distances_cm)) != len(args.distances_cm):
        parser.error("distances-cm must contain unique finite positions between 30 and 120 cm")
    if not math.isfinite(args.timeout_s) or not 1 <= args.timeout_s <= 300:
        parser.error("timeout-s must be between 1 and 300 seconds")
    if (not math.isfinite(args.distance_threshold_cm) or not 25 <= args.distance_threshold_cm <= 100
            or round(args.distance_threshold_cm, 1) != args.distance_threshold_cm):
        parser.error("distance-threshold-cm must be 25-100 cm, to one decimal place")
    try:
        return run_session(args)
    except (OSError, ValueError) as exc:
        parser.exit(2, f"采集会话无法启动：{exc}\n")


if __name__ == "__main__":
    raise SystemExit(main())
