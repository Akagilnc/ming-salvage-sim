# #2071：CI 全量耗时复核

截至 `c30556c3a`，两次同树 CI 都在线内，原有行为覆盖没有因提速而裁减。**主要降幅可追到 #2073 的权限查询改写**：取全量前列的 11 案，固定输入只换这次合并前后的生产代码，串行从约 52 秒降至 22 秒。按身份查档、CLI 失败续跑和急务跨月降幅最大；开局与回放仍是当前最慢的单项。

## 实际等待时间

[CI](../.github/workflows/ci.yml) 的 `python -m pytest tests/ -q -n auto` 在各版未变。下表每格按 **PR / 合并后 main** 排列，单位秒。每一行的两次检出树相同，Python、Web 都成功。

| 版本 | Actions run ID（PR / main） | 各通过 | pytest 汇总 | pytest 步骤（参考 120） | 整套（参考 180） |
|---|---|---:|---:|---:|---:|
| #2060 `9b0c78bbf` | 48931252700 / 48945585903 | 246 | 226.84 / 307.55 | 231 / 312 | 282 / 354 |
| #2073 前 `d807b32c2` | 49093748033 / 49094188605 | 246 | 199.71 / 288.96 | 203 / 293 | 234 / 343 |
| #2073 `d011c4f97` | 49129001817 / 49130388871 | 247 | 115.83 / 151.15 | 119 / 156 | 158 / 202 |
| #2074 `ff145408e` | 49153270297 / 49154338372 | 248 | 154.63 / 140.01 | 160 / 145 | 225 / 192 |
| #1986 `ec9325435` | 49302540742 / 49304963934 | 248 | 94.80 / 138.94 | 99 / 144 | 152 / 193 |
| #2072 `c30556c3a` | 49402226951 / 49404577982 | 252 | 101.57 / 87.27 | 106 / 91 | 157 / 125 |

取 `gh run view ID --json jobs` 的步骤起止，整套从两 job 最早开始到最晚结束（包括安装、检查、构建和收尾，重叠不相加）。`gh run view ID --log` 查 pytest 汇总和 checkout 实际 SHA；以 `gh api repos/{owner}/{repo}/git/commits/SHA --jq .tree.sha` 对 `git rev-parse '版本^{tree}'`，不用 PR 分支头代替合并树。

从 #2060 的 PR #2068 到 #2072 的 PR #2092，整套少 125 秒，恰好 pytest 步骤也少 125 秒。Python 的 checkout、装依赖、pyright 分别从 17、15、7 秒变为 15、15、9 秒；Web 从 27 到 24 秒，均在 Python 结束前完成。PR #2092 与对应 main 相差 15 秒测试、32 秒整套；#1986 同树甚至分处参考线两侧。不能把最后一次 main 快了 53 秒都归功于 #2072，也不能保证以后每次都在线内。

## 全量里哪些项变快了

CI 没有逐案耗时。用两组本地全量记录定位慢项：`python -m pytest tests/ -q -n auto --durations=N -p no:cacheprovider`，保留 CI 的收集范围和并行方式。箭头表示 `9b0c78bbf` → `a7c20bac7`（后者比 `c30556c3a` 只多本文）。A（N=25）246 通过 / 78.67 秒 → 252 通过 / 38.50 秒；B（N=30）246 / 82.24 → 252 / 33.43。原始输出见 #2071 卷 A `01a2789e-c672-7871-b1b2-8bb71dcf8ff9@judge` 记录 `eccb49a9-92aa-4b66-a90c-1388ecd3c9d1`，B `01a27898-8e6e-73c2-9132-a59d1f5e1236@reviewer` 记录 `0a5ab7c4-af72-4455-82c8-3b553ca2f395`、`f78373a9-023b-42bd-9208-3c2484ca0bbd`。

取四张榜各自前六名的并集，都是 `call`，不含共享前置的 `setup`。下表单位秒；A 旧版两项未进前 25，只给第 25 名读数作上界。并行计时重叠且受争用影响，不相加、不折算 CI 秒数。先用 `git diff 9b0c78bbf c30556c3a -- tests` 核对同名节点；**归因只看右侧固定输入对照**，不是把两端差值都算给生产。

| 节点（省略 `tests/test_`） | 两端测试差异 | 全量 A | 全量 B | 固定输入串行：#2073 前 → 后（两次范围） |
|---|---|---:|---:|---:|
| `opening.py::test_cli_new_games_never_overwrite_and_missing_game_is_not_created` | 本体未改；#2073 的 `measure_reads` 去掉目录计数，仍核回放写入量 | 14.65 → 8.38 | 16.74 → 9.26 | 5.27–5.41 → 4.74–4.76 |
| `cli.py::test_cli_preserves_jsonl_and_resumes_failed_month[approved_night]` | #1986 增验待批拒开夜、跨月重试 | 14.21 → 4.67 | 14.06 → 3.87 | 6.42–6.45 → 2.06–2.07 |
| `secrets.py::test_every_model_call_reads_identity_scoped_records[secret_night]` | #2073 撤目录次数断言、核实报文；#1986 加验急务和弹章收到的明旨 | 10.82 → 2.38 | 20.14 → 3.15 | 7.70–7.92 → 1.34–1.38 |
| `month_steps.py::test_returned_urgent_waits_through_vacancy[False]` | #1986 增改选、重开，改验选齐后定稿；错引原疏 | 10.00 → 2.40 | 13.06 → 2.47 | 4.60–5.05 → 1.14 |
| `month_steps.py::test_returned_urgent_waits_through_vacancy[True]` | 同上，正确引用原疏 | 9.91 → 2.72 | 13.12 → 2.35 | 4.66–4.70 → 1.14–1.17 |
| `court.py::test_translation_queries_preserve_two_table_permissions[first_night]` | 本体未改，仍查目录、任职和分页 | 9.13 → 2.80 | 8.66 → 2.14 | 4.09–4.16 → 1.04–1.11 |
| `court.py::test_common_declaration_updates_entities_and_displaces_incumbent_atomically[holders-first_night]` | #1986 改按声明落账前的在任者核急务署名 | 8.75 → 3.55 | 9.74 → 3.56 | 4.58–4.62 → 1.74–1.82 |
| `channels.py::test_subscription_month_completes[channel1-opening_db-expected_calls1]` | #1986 改用 `play_month`，增加一次定稿预期 | ≤5.13 → 5.62 | 7.63 → 4.38 | 2.11–2.14 → 1.55–1.61 |
| `month.py::test_month_advances_after_reopening[sources-write-None]` | #1986 换有疏推演录件，核三路齐呈、选齐定稿 | 8.47 → 5.13 | 8.18 → 3.97 | 4.02–4.06 → 2.04–2.09 |
| `channels.py::test_subscription_month_completes[channel3-opening_db-expected_calls3]` | 同 channel1，保留答完后断流 | ≤5.13 → 4.37 | 6.58 → 2.91 | 2.09–2.16 → 1.37–1.41 |
| `channels.py::test_codex_forwards_a_ledger_sized_tool_result` | 本体未改，仍批查 24 个官职 | 5.36 → 4.23 | 7.40 → 2.64 | 2.37–2.40 → 1.82–1.97 |

**怎样隔离 #2073**：同机同环境（macOS arm64，Python 3.14.8、pytest 9.2.0、SQLAlchemy 2.0.59、SQLite 3.53.4），每版把 `git archive 输入版 tests content pyproject.toml` 和 `git archive 生产版 ming` 解到空目录。每次新进程 `python -m pytest -q --durations=0 --tb=short` 指定表中节点（急务两参一起跑），版本顺序为前、后、后、前。两组共八次均 `11 passed`（#2071 卷 `01a278b7-7af9-7324-8229-f529d13fb77e@fixer`，依次 `call_bc4b9b5e`、`call_2109dca8`、`call_d3592f61`、`call_b2f74075`）：

- 右列固定 `d011c4f97` 输入，连身份案的计数改动和开局案的观测器都相同。只将 `ming` 从第一父提交 `d807b32c2` 换成 `d011c4f97`，汇总 52.27 / 51.50 → 22.02 / 21.74。到这一步尚没有 #1986 的流程和录件变动。两个急务分支、身份、CLI、两表权限五项各降约 3–6.6 秒，远超同版波动。这些路径都要为不同身份准备材料或查档；下节拆看目录和实体查询的开销。
- 用 `9b0c78bbf`、`c30556c3a` 各自原配输入和生产代码复核，汇总 51.46 / 51.74 → 22.08 / 21.05。**开局**还要两次新建、过月和多次回放（含损坏副本），原配串行 5.69 / 5.32 → 6.36 / 4.70，范围重叠，不能认领并行榜上约 6–7 秒的降幅。**channel1** 原配串行 2.08 / 2.12 → 1.73 / 1.78，并行却在 A 变慢、B 变快。channel3 在 A 的方向不明。两个通道都能确认 #2073 在固定输入下有小幅收益，不能断言每轮并行都更快。

## 为什么权限查询变轻了

另选下列六案追踪 SQL：覆盖召对任免、付款与欠款、查无此人重交、两夜过月，能用同一组输入贯穿六版，不是全量慢项榜。固定 `c30556c3a` 输入，用 `python -m pytest -q --durations=0` 按表从早到晚再反向跑，12 次均为 `6 passed`。

| `tests/` 下的入口 | 参数 ID |
|---|---|
| `test_audience.py::test_nights_are_persistent_and_translate_only_after_dismissal` | `first_night-approved-approved`、`first_night-new_office-new_office` |
| `test_month.py::test_month_lands_both_sides_at_source_stock_and_preserves_nominal` | `None-case0-payment_night` |
| `test_month.py::test_month_keeps_debt_separate_from_reduction_and_temporary_deferral` | `shared_obligation` |
| `test_month.py::test_exhausted_declaration_is_unhandled_not_a_stopped_action` | `unknown_person` |
| `test_month_steps.py::test_two_nights_feed_world_and_arrivals_wait_for_audience` | `False-two_nights` |

| 版本 | 六案汇总秒（正 / 反） | 其中两夜过月 call 秒 | 另测：目录 SQL 次数 / 执行秒 | SQLAlchemy 游标总秒数 |
|---|---:|---:|---:|---:|
| `9b0c78bbf` | 11.06 / 10.00 | 2.64 / 2.51 | 79 / 1.139 | 2.214 |
| `d807b32c2` | 11.25 / 9.92 | 3.11 / 2.52 | 79 / 1.138 | 2.177 |
| `d011c4f97` | 5.79 / 4.10 | 1.40 / 0.86 | 79 / 0.050 | 0.259 |
| `ff145408e` | 3.90 / 4.13 | 0.89 / 0.98 | 79 / 0.050 | 0.199 |
| `ec9325435` | 4.12 / 3.92 | 0.93 / 0.88 | 79 / 0.041 | 0.186 |
| `c30556c3a` | 3.81 / 3.83 | 0.83 / 0.81 | 79 / 0.041 | 0.184 |

SQL 列来自单独一轮相同六案，按 SQLAlchemy `before_cursor_execute` 至 `after_cursor_execute` 累计，按最近的被观察调用点归类；目录指 `RecordQuery.listing`，权限准备另计入总数。只量游标执行，不含构造查询、取完结果和 Python 处理，不与墙钟相加。

- **#2073 前后**：旧 `ming/middle/record_queries.py::RecordQuery.visible` 合并可见事实所指的实体 ID 和 `VISIBLE_IDS`，后者嵌入实体可见性判断，任职和账户判断又嵌套事实、旨意权限子查询。新 `listing` 由 `ming/middle/view.py::view_parameters` 按读取范围准备权限，根目录不查余额授权；`appointment_access`、`decree_access` 成批查现任变动与相关知情人。六案目录 SQL 总长度从 5,068,740 降到 276,581 字符；`entities` 游标从 0.483 到 0.010 秒。即使计入新分出的权限准备（180 次、0.018 秒），游标总耗时仍大降，执行次数反从 7,336 升到 7,526。收益来自每次读变轻，不是少走入口。
- **#2074**：旧 `ming/middle/translate.py::declaration_records` 读取导入类别及事务、旨意目录，六案 13 次。改为按声明引用核名（`rules.py::reference_key` 等）。另用 SQLite 每千条虚拟机指令一次的进度回调观察，六案总回调从 14,605 降至 12,564。是局部减负，不能由此认领固定的 CI 秒数。
- **#1986、#2072**：同样六案的 `read_nights` 执行从 250 到 238 次，随后 `dispatch.py::check_decrees` 改用已读的 `origin.turns`，该处查库从 6 到 0 次。后几版墙钟相近，没有证据表明这里还有一次与 #2073 相当的提速。

## 覆盖核对

分别在原版 `9b0c78bbf`、`c30556c3a` 执行 `python -m pytest tests/ --collect-only -q`，原 246 个节点全部保留。新增 6 个：#2073 事务消息随说话人和在场人变化；#2074 解运按实散销欠；#2072 改制、超员、缺属地三种重交，以及旧任无处安置时重交耗尽。CI 汇总无跳过或失败。

再核 `git diff 9b0c78bbf c30556c3a -- tests content`，不把同名节点直接当作同等覆盖：

- 录件文件和开局数据表未改；部分测试换用了已有录件，见上表。`content/` 的差异是开局邸报与两份提示。六案固定同版输入，从 HTTP 动作、重开到状态和账本，检查成旨、任免、付款、欠款、到达和重交耗尽。共享节点和私有存档仍按 [ADR 0161](adr/0161-shared-test-prefix-built-once.md) 隔离；改经 HTTP 重开并开夜的是开局导入和坏数据案，不是榜首的 CLI 防覆盖案。
- #2073 按 [ADR 0160](adr/0160-read-tables-by-library-projection.md) 撤掉同一批调用按身份复用输入的缓存，`test_secrets.py` 不再断言同身份只查一次目录；仍逐次核对实际交付目录、身份、工具结果和续页，新增隐秘事务与不存在事务不可区分的检查。`test_read_budget.py` 仍在 1、2、4 段历史上比请求读次数、行数和事件行。
- #1986 按 [ADR 0163](adr/0163-one-month-timeline-forks-at-once-travel-by-day.md) 取消候选预推，急务、弹章移到本月齐呈。`pending_histories` 不再喂废弃候选稿，仍用同一多疏录件。CLI、HTTP、通道和过月用例改验待批时不能开夜、选齐前无定稿、改选撤旧稿、重试只补缺口，以及最终选择与账本结果。不是跳过仍应发生的调用。
- `test_travel.py` 缺出发日案先独立触发日期反馈，再用原录件重交并核第二个失败字段；`test_court.py` 保留原任免和数值矩阵；`test_month_steps.py` 延付案追加实散并验实收与余欠。没有用减少失败路径换速度。
