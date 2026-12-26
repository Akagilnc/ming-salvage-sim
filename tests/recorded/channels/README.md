# #1964 原生通道录件

源卷归档：`~/WorkSpace/vault/ak-cc-wiki/raw/ming-llm-runner/2026-10-23/1964-channels/`。

这里的 gzip 文件只压缩原始响应字节；解压后与源文件逐字节相同。没有重序列化、筛事件、删思考块、改正文或替换工具 ID。归档中的 `codex-fixture-provenance.json`、`pi-fixture-provenance.json`、`grok-fixture-provenance.json` 记录源路径、字节数和 SHA256；哈希仅供核对来源，不用于测试约束生成内容。录件内的临时路径按原样保留；测试不打开那些路径或外部归档目录。

| 文件名（省略压缩后缀） | Codex：`codex-183740/<调用>/response.sse` | Pi：`pi-184816/<调用>/stdout.jsonl` | Grok：`grok-202203/<调用>/stdout.jsonl` |
| --- | --- | --- | --- |
| scene-tool | 001-scene | — | — |
| scene | 003-scene | 001-scene | 001-scene |
| NightDeclaration | 004-NightDeclaration | 002-NightDeclaration | 002-NightDeclaration |
| read-records | 005-simulation | — | — |
| simulation | 006-simulation | 003-simulation | 003-simulation |
| Declaration | 007-Declaration | 004-Declaration | 004-Declaration |
| urgent | 024-urgent | 005-urgent | 005-urgent |
| impeachment | 025-impeachment | 006-impeachment | 007-impeachment |
| gazette | 019-gazette | 013-gazette | 013-gazette |

- Codex 使用现有订阅 HTTP 通道，模型 `gpt-6.1-sol`；保存的是响应 SSE，不是 `codex exec` 的另一套 JSON 事件。
- Pi 1.4.0 使用 `openai-codex/gpt-6.1-sol`，保存整次 CLI 调用的 stdout。上述两次游戏都从真实 HTTP 入口完成召对、退朝转译及十月至十一月的推进。
- Grok 1.0.67 使用宿主默认 `grok-4.7`，亦经真实 HTTP 入口完成一夜一月。输入使用普通文本文件和原生 `--verbatim`；结构化调用使用原生 `--json-schema`。录件完整保留工具前的中间 JSON 消息，最终结构结果取宿主 `end.structuredOutput`，没有截取正文。失败轮及长输入外置问题也保留在归档，未用作成功录件。
- `pi/empty.jsonl.gz` 来自另一次原生 CLI 探针 `pi-empty.jsonl`：显式请求空响应，宿主退出码 0，助手 `stopReason=stop`，正文为空，`agent_settled.aborted=false`。它不是游戏中自然发生的空流。命令和输入在归档回执中。
- 按现有 agent 名选回放，不扫描提示词。每个阶段保留一份完整响应；奏疏阶段复用一份录件，只验证通道与落账，不以它裁定其他派系的生成质量。Codex 的工具回包继续走真实应用工具；进程替身继续经实际 MCP 端点调用工具。
- 既有网页场景测试继续走 `/actions`，现在退朝并断言结构化夜结果 `translated`；没有对录件正文、措辞或条数新增断言。真实宿主验收只在归档，pytest 不调用宿主或真实模型。

## #1980 月草稿契约迁移（2026-10-26）

三份 `simulation` 的现役原卷在 `~/.ak-roles/books/Ming_LLM/1980/runs/01a177ef-1999-710b-b57d-f621d3943cb2@fixer/evidence/`：

| 渠道 | 原生响应（gzip 解压后逐字节相同） |
| --- | --- |
| Codex | `codex-202225/001-simulation/response.sse` |
| Pi | `pi-202225/001-simulation/stdout.jsonl` |
| Grok | `grok-202225/001-simulation/stdout.jsonl` |

`record-channels.py` 复用 #1964 原生字节观察器，从 HTTP 新开局、过月进入；仅月草稿真调，其余模型边界回放既有录件。输入附完整冻结零岔路稿，要求按当前生产输出契约重交，不另推世界；原生响应未经删字段、筛事件或重序列化。三局均到十一月且无失败，只证明当前草稿契约与宿主回放链，不冒称完整玩法验收。Codex/Pi 逐次使用 `gpt-6.1-sol`，Grok 使用 `grok-4.7`。配置文件哈希前后相同，Grok 复用已有受信目录，未改宿主或席位配置。

其他阶段仍用上表 #1964 原卷。Pi 的旧 `Declaration` 事件所携历史提示中仍有 `month_end` 字样；它不是当前返回的声明字段，不参与 `Simulation` 校验，未加工原卷来消除该字样。

## #2064 票拟选项契约迁移（2026-12-10）

原卷：`~/.ak-roles/books/Ming_LLM/2064/runs/01a26037-bd83-7011-8913-8aaa10a7205d@coder/evidence/channels/`，脚本 `record-channels.py`（复用 #1964 观察器；httpx2 2.18 不再经 `aiter_raw` 读流，改在 `response.stream` 上原样旁记字节）。

| 渠道 | urgent | impeachment |
| --- | --- | --- |
| Codex | `codex-231754/001-urgent/response.sse` | `codex-231754/002-impeachment/response.sse` |
| Pi | `pi-231621/001-urgent/stdout.jsonl` | `pi-231621/002-impeachment/stdout.jsonl` |

从 HTTP 新开局、过月进入；仅急务与阉党弹劾两次真调，其余模型边界回放既有录件。输入附该来源迁移前的模型原话（`git show HEAD:tests/recorded/sources_{urgent,impeachment}.txt`），要求按当前输出契约重交：正文、署名人、被劾人不变，每个选项拆成标题与一行说明，个数、次序与意思不变。两局均到十一月且无失败；原生响应 gzip 后解压与源文件逐字节相同。Codex/Pi 逐次 `gpt-6.1-sol`、medium，未改宿主或席位配置。

Grok 未迁移，月相关录件退役：本机 grok 2.0.13 以 cursor.com 登录，对 `--json-schema` 报「does not apply to Cursor-managed inference」退出 1（`grok-231624/`；逐次旗 `grok-4.7` 同样退出 1，`grok-233436/`；陛下 2026-12-10 新加 x.ai 登录后重试仍同，`grok-234713/`；`grok models` 见 `grok-models.txt`）。旧形状的 `grok/urgent`、`grok/impeachment` 已不合当前契约，又不得手改，经陛下准许删去（源卷 `a45c2e6b-8c9a-4f56-85fb-73324ee40299`，user `c4145386-e12e-420b-8d15-9993cf52470f`，陛下选「准许删除」，该项原文：「准许本票删除用例和无消费者录件，接受暂时没有整月回放覆盖。」）；唯一读它们的 `test_subscription_month_completes[grok]` 一并删去，此后 `grok/simulation`、`grok/Declaration`、`grok/gazette` 再无消费者，同删。上表 #1964 与 #1980 的 Grok 月份录件只留作历史来源。Grok 现存 `scene`、`NightDeclaration` 仍供召对通道用例。Grok 过月通道回放待宿主能结构化调用时整月真调重录补回。

## #2093 月录件退役（2026-12-25）

月草稿、急务、弹劾、整月声明这几次调用不再存在，Codex、Pi 的 `simulation`、`Declaration`、`urgent`、`impeachment` 随之删去，上文各表只作历史来源。`gazette` 与 `read-records` 仍在用：京中见闻同是从公开材料写一段散文，回放它们验证通道。定题目、写疏、天下事、办旨四次调用尚无原生录件，测试按各宿主的事件形状在边界造回复，不冒充原生回放。

## 尚未覆盖

Grok 成功退出时带 stderr 警告尚无原生样本；测试在进程边界注入警告，与原生 stdout 回放共同验证 failure 为 None，不冒充原生警告录件。

Grok 成功事件制造器已删除；既有进程退出、缺 CLI 负向案仍在进程边界注入故障。Grok 语义失败与自然中途请求重试尚无原生样本；不能把工具轮次或框架校验重交算作宿主重试。Pi 语义失败事件仍保留原替身，不冒称原样回放。Claude 不在本轮真跑范围。此次录件替换不能证明尚未发生的 Codex 真实过期刷新。
