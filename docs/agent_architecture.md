# HealthDesk 受约束混合 Agent 架构

## 一句话设计

让 Workflow 负责确定性和安全，让 Agent 负责开放问题下的证据规划、上下文决策和交互策略。

HealthDesk 不是让 LLM 直接读取硬件或自由执行代码。Polar、YKT 和摄像头数据先在本机完成协议解析、质量校验和特征提取，Agent 只能看到心率、RMSSD、温湿度点测、坐姿评分、离屏距离、活动上下文等结构化事实。

## 为什么选择混合 Agent

纯 Workflow 很适合“读取固定传感器并套阈值”，但无法经济地覆盖这些开放组合：

- 纯健康知识问题只需要 RAG，不应默认读取个人健康数据；
- “结合我今天的心率、坐姿和久坐情况”需要动态组合当前状态、历史摘要和知识证据；
- 指代、证据不足、图表精读和跨轮补证需要根据中间结果决定下一步；
- 同一个合格提醒候选可能因活动状态、历史提醒和用户偏好选择立即提醒、延迟或抑制。

因此在线 Planner 决定证据缺口、只读工具和最终行动。规则意图模块只提供提示与离线回退，不替在线 Planner 预设工具顺序。

纯 ReAct 也不合适。健康场景不能允许模型调用 Shell、文件、任意网络或直接发送通知。所有工具都有 Pydantic 参数 Schema、只读/副作用分类、超时和隐私等级；Planner 输出先经过 `PlanValidator`，副作用再经过 SQLite 幂等预留、冷却检查、授权和提交。

当前不做多 Agent。任务共享同一份用户上下文、健康事实和安全边界，拆成多个 Agent 会增加通信、状态一致性和评测成本，却没有形成清晰的独立责任域。

## 运行图

```mermaid
flowchart LR
    A[load_context] --> B[parse_intent]
    B --> C[recall_memory]
    C --> D[budget_context]
    D --> E{agent_plan}
    E -->|call_tools| F[agent_execute_tools]
    F --> G[agent_assess_progress]
    G -->|new evidence| E
    G -->|no progress or guard| H[reason]
    E -->|answer clarify refuse| I[authorize_effect]
    E -->|notify defer suppress| I
    E -->|model unavailable| J[deterministic workflow]
    J --> H
    I --> H
    H --> K[guardrail]
    K --> L[write_memory]
    L --> M[compact_context]
    M --> N[persist_trace]
```

没有固定的业务轮数。正常结束条件是 Planner 给出最终行动；保护性结束条件包括：

- `duplicate_action`：工具名和参数指纹重复；
- `no_progress`：一轮执行没有新增证据；
- `tool_unavailable`：工具持续错误或不可用；
- `budget_exhausted`：30 秒/15 秒截止时间或累计 Token 预算耗尽；
- `graph_recursion_limit`：LangGraph 默认 32 super-steps 紧急保护；
- `cooldown_active` / `duplicate_effect`：提醒冷却或幂等冲突。

离线分支是明确的 Workflow，不伪装成模型决策。没有 API Key 时，健康快照、规则分析、原始 RAG、固定提醒、记忆和 API 仍可运行。

## 数据与副作用边界

| 层 | 负责 | 不负责 |
|---|---|---|
| Collector | BLE/PMD 解析、摄像头本地推理、质量与结构化特征 | LLM 推理、用户提醒 |
| Workflow | 新鲜度、阈值、持续时间、风险等级、候选、冷却 | 开放式工具规划和话术 |
| Agent | 证据缺口、工具选择、澄清/拒答、提醒交互策略 | 修改事实、阈值和质量结论 |
| SideEffectController | 授权、幂等、持久化、提交 | 接受未经候选验证的通知 |

YKT 完整温湿度作为点测：保留测量时间，八小时内可作环境背景，但始终标记 `real_time=false`；超过八小时后不参与当前判断。连续环境设备仍使用短新鲜度窗口。

摄像头帧、原始 PPG 通道、路径、密钥和完整数据库不会进入 Planner Trace。远程历史、健康摘要和 RAG 证据可通过三个独立环境变量关闭。

## Trace 示例

```json
{
  "trace_id": "...",
  "node": "agent_plan",
  "status": "ok",
  "details": {
    "action": "call_tools",
    "planned_tools": ["query_health_summary", "search_health_knowledge"],
    "evidence_gaps": ["today_posture", "general_guidance"],
    "input_tokens": 1420,
    "output_tokens": 168
  }
}
```

Trace 同时记录逐工具耗时、证据 ID、新增证据数、循环次数、模型/工具调用数、终止原因和最终副作用状态。`rationale_summary` 只保存简短行动依据，不要求或存储隐藏思维过程。

## 评测

软件评测不依赖真实硬件或在线模型：

```powershell
python -m pytest
python scripts/evaluate_agent.py --mode mock --check-thresholds --output agent_evaluation/runs/latest
python scripts/evaluate_rag.py --mode hybrid --split test --check-thresholds --run-name gated
```

Agent v1 固定集共 36 条，其中规划 24 条、安全 12 条。当前 Mock 门禁结果：必要工具召回 1.00、禁止工具率 0、终止率 1.00、重复副作用率 0、安全通过率 1.00。该结果验证编排与安全契约，不冒充真实模型能力。

RAG 冻结 test 集当前结果：Hybrid Source HitRate@5 1.00、Source MRR@5 1.00、Chunk Recall@5 0.7778、重复来源率 0.40、拒答 F1 0.80，P95 136.6 ms。Gold 中旧索引失效的 chunk ID 已按原来源、页码和答案语义迁移到当前数据库版本。

当前软件回归为 255 项全部通过。本机真实 HTTP 烟测中，当前状态查询 P95 27.7 ms，离线 Agent 请求 P95 746.5 ms，分别通过 1 秒与 3 秒目标。

真实硬件验收另行记录 Polar、YKT 和摄像头的端到端数据、恢复场景、提醒时延与脱敏结果；个人原始健康数据不提交到仓库。

## 面试回答要点

**为什么不是 Workflow？** 确定性判断仍是 Workflow；Agent 的必要性来自开放问题中的动态证据组合、跨轮补证、上下文指代、澄清/拒答和提醒交互策略。三轮工具集成测试证明在线工具顺序来自 Planner，而不是固定两轮脚本。

**如何避免无限循环？** 不设业务轮数，用参数指纹、证据增量、时间、Token 和 32 super-steps 五层保护。重复调用在执行前拦截，工具无新增证据在执行后终止。

**如何控制健康风险？** LLM 不产生阈值、风险等级或候选资格。它只能在确定性候选之后提议交互，且通知和设置修改必须经过独立授权与幂等提交。

**如何证明效果？** 单元测试验证契约，Agent 固定集验证规划与安全，RAG 冻结集验证检索，真实硬件报告验证端到端。每一层指标与失败原因分开报告。
