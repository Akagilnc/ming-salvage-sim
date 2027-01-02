# 真模型评测架构

## 1. 定位与四层分工

| 评测层 | 核心问题 |
| --- | --- |
| CI `pytest` | 用替身模型或录播核对账本收支、身份隔离与状态推进。 |
| CI 目标层 `web/e2e` | 由 [web server](../../web/e2e/server.py) 接入替身模型，验证前端能否提交动作、等待、显示结果并从错误恢复。 |
| 本地 `evals/` | 用真模型检查使用者经中间层取得的角色可读材料、转译落账结果与同一事务的跨月接续。 |
| 长局黑盒 + Transcript | 从自由操作中发现漏测场景。按[领域词表](../../CONTEXT.md)区分世界实况与公开说法，读递话人等角色的原话时记住御前是「人在说话」。 |

依[设计原则](../design-principles.md)与 [ADR 0169](../adr/0169-no-engine-gameplay-gates.md)，**评测只在开发期判卷，Grader 绝不回流为运行时玩法门禁或提示词禁令。**

## 2. 双轨制与正负平衡

**Regression** 用纯代码确定性 Grader 检查重开存档后的账本实况、越权材料零泄密和输出洁净，目标为 `pass^k ≈ 100%`。

**Capability** 收高难题与开放题，起步允许低分，跟踪均分与 `pass@k`。
确定性检查连续 3 轮通过率均 ≥90% 后，迁入 Regression。

**正负平衡** 要求每类核心行为同时测「该做」与「不该做」。
成旨与商议、强颁与留中、该查账与无需查账、有权可见与无权零泄密分别配对，两侧单报，一侧高分不能抵消另一侧失败。

**多试次** 按同题同配置独立跑 `K` 次为一组，模型失败计为已测失败。

- `pass@k` 统计完测组中至少一次通过的组数，`pass^k` 统计每次都通过的组数，两者均除以计划总组数。
- 基础设施中断或缺测导致的不完整组仍计入总分母，两项均记 0。
- 并排报告完测率（完测组数 / 计划总组数）和两项完测组条件通过率（对应通过组数 / 完测组数）。无完测组时条件通过率显示「—」。

## 3. 三层速度金字塔与共用 Harness

| 拟议路径 | 职责与单次耗时目标 |
| --- | --- |
| `evals/_harness.py` | 批次准备、试次隔离、按需启动 web server、重开存档、收集证据、汇总评分与清理。 |
| `evals/tier1/` | 固定快照，单 Agent 单步，保留真实材料与工具，无浏览器，几十秒。 |
| `evals/tier2/` | 直调 [`Game` API](../../ming/game.py) 跑跨月闭环，无浏览器，几分钟。 |
| `evals/tier3/` | Playwright 仅保留 2–4 条浏览器黄金路径。 |

按 [ADR 0161](../adr/0161-shared-test-prefix-built-once.md)，每批将开局模板与前端构建产物直接输出到**本批次独立临时目录**，前端仅在选中 Tier 3 时构建。
批内产物只读，绝不覆写共享的 `~/.ming/opening.sqlite` 与 `web/dist`。
每个 trial 取独立可写的开局副本，隔离会话、日志与浏览器上下文。无依赖的 trial 并行。
红局与异常保留现场，绿局在报告落盘后清理存档和 trace 等大文件。

拟议入口为 `evals/run.sh --tier 1|2|3|all --suite regression|capability --trials K [--case NAME]`。

## 4. 观测补全（`.calls.jsonl`）

[`client_request.py`](../../ming/middle/client_request.py) 与 [`cli_model.py`](../../ming/middle/cli_model.py) 已记录
`start / end / call / backend / session_id / input / output / error`，CLI 命令记录另带 `argv`。

拟在 `Call.finish` 为 `api`、`codex`、`claude-cli` 补齐四组字段。CLI 无原生数据时填 `null`，不估算。

- `duration_ms` 取单调时钟 `time.perf_counter()` 的结束与开始读数之差乘 1000，保留墙钟 `start`、`end` 供排序对照，同时记录实际 `model` 与 `effort`。
- `usage` 从安装版 [`AgentRun.usage`](https://pydantic.dev/docs/ai/api/pydantic-ai/agent/#pydantic_ai.agent.AgentRun) 属性读取本次用量，核对
  `requests / input_tokens / output_tokens / cache_read_tokens / cache_write_tokens`。
- `tool_calls` 遍历 `run.new_messages()`，按工具名计数并摘要参数。
- `retries` 在同次遍历中按 `RetryPromptPart` 计数，记录打回字段，与网络重试分列。

固定版本、题集、LLM 执行通道、模型、档位与并发度，按 `call` 汇总 P50/P95 耗时、总 token、缓存命中率、工具调用与打回次数。
缓存命中率按 `cache_read_tokens / input_tokens` 计算，两项齐全的记录先求和再相除，缺测或分母为零时显示「—」。

## 5. 评审与演进纪律

- 红局必读 Transcript。对照 `.calls.jsonl`、`desk.txt` 与 `audit.json`，区分模型出错、题意含混与 Grader 误判。`pass@k = 0%` 时先查任务规范。
- 后续若引入 LLM-Judge，每次独立评一个维度，允许答 `Unknown`。用人工判定的真实案例逐维校准，一致率 ≥85% 后才启用该维度。
- 具体题库清单、灰色边界与排期另立 Issue 追踪。
