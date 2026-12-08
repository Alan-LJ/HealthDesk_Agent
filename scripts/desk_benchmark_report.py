"""Render the paired desk-clip experiment in a shareable Markdown table."""


METHODS = {"geometry": "纯几何", "vlm": "纯 RGB 视觉模型", "fusion": "几何＋视觉模型"}
TARGETS = {"posture": "坐姿", "screen_distance": "近距看屏"}


def fraction(count, total):
    return f"{count}/{total}（{count / total:.1%}）" if total else "—"


def render_report(metrics, run_info):
    replay = run_info["source"] == "recorded"
    description = (
        "读取预录观察，本轮未调用云模型。仓库示例的视觉观察和真值为人工构造。"
        if replay else f"火山方舟在线推理，本轮请求模型为 `{run_info['model']}`。"
    )
    lines = [
        "# 普通摄像头三组对照",
        "",
        f"{description} 共 {metrics['clips']} 段、{run_info['participants']} 位参与者，"
        f"数据划分为 `{run_info['split']}`。",
        "",
        f"实验近距阈值为 {run_info['distance_threshold_cm']:g} cm，"
        f"判定窗口至少 {run_info['min_duration_s']:g} 秒，相邻采样间隔最多 {run_info['max_gap_s']:g} 秒。",
        "",
        "| 目标 | 方法 | 误提醒 / 阴性片段 | 命中 / 阳性片段 | 弃权 / 全部片段 | 命中 / 持续事件 |",
        "|---|---|---:|---:|---:|---:|",
    ]
    for target, title in TARGETS.items():
        for method, name in METHODS.items():
            item = metrics["reminder_metrics"][target][method]
            events = metrics["event_recall"]
            event_rate = "—"
            if events is not None:
                event = events[target][method]
                event_rate = fraction(event["detected_events"], event["positive_events"])
            values = [
                title, name, fraction(item["false_positive_clips"], item["negative_clips"]),
                fraction(item["true_positives"], item["positive_clips"]),
                fraction(item["abstained_clips"], metrics["clips"]), event_rate,
            ]
            lines.append("| " + " | ".join(values) + " |")

    pairs = metrics["context_pairs"]
    lines.extend([
        "", "## 同人同距看屏与读纸", "",
        f"登记 {pairs['registered_pairs']} 对，满足真值与距离条件的有 {pairs['eligible_pairs']} 对。"
        f"两段参考距离最多相差 {pairs['tolerance_cm']:g} cm。两段都判对才算命中。",
        "", "| 方法 | 两段均正确 / 有效对数 |", "|---|---:|",
    ])
    for method, name in METHODS.items():
        pair = pairs["methods"][method]
        lines.append(f"| {name} | {fraction(pair['both_correct'], pair['eligible_pairs'])} |")

    lines.extend([
        "", "## 距离与耗时", "",
        "| 方法 | 有效测距 / 有参考值的片段 | 距离 MAE（cm） | 片段处理 P95（ms） |",
        "|---|---:|---:|---:|",
    ])
    for method, name in METHODS.items():
        distance = metrics["distance_metrics"].get(method)
        coverage = fraction(distance["valid_pairs"], distance["reference_clips"]) if distance else "—"
        mae = f"{distance['mae_cm']:.2f}" if distance and distance["mae_cm"] is not None else "—"
        p95 = metrics["latency_ms"][method]["p95_ms"]
        elapsed = "—" if p95 is None else f"{p95:.3f}"
        lines.append(f"| {name} | {coverage} | {mae} | {elapsed} |")
    lines.extend([
        "", "阳性片段上的弃权计入漏报。事件按参与者、会话及人工事件标识去重。"
        "破折号表示分母为零、未标注或该项未测。",
        "", "处理耗时从已生成的几何快照与关键帧开始计时。在线融合含共享模型请求，"
        "回放只计本地规则耗时。逐片段证据见 `trace.jsonl`，按人统计见 `metrics.json`。",
    ])
    return "\n".join(lines) + "\n"
