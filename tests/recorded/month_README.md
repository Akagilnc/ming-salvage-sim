# 月推进边界录音

## #2093 案头重排，录件退役（2026-12-25）

月草稿、急务、弹劾、定稿、整月落账与邸报这几次模型调用不再存在，只供它们的录件一并删去：`simulation*`、`sources_*`、`month_petition.txt`、`month_multiple_petitions.txt`、`month_empty.txt`、`month_decree_money.txt`、`month_interim_*`、`month_money_once_{300000,3200000}.json`、`gazette.txt`、`deliberation_{invalid,vital}.txt`、`night_{interim,travel}.json`、`travel_admission.json`。下文各节提到它们处只作历史来源。留下的 `month_*` 声明原样充作夜旨转译或办旨时交的声明，不冒充新调用的录音；新的办旨、天下事两次调用按输入写脚本（`tests/desk_models.py`），真模型的输入输出见本票 P11 抓取。

`month_landings.json` 的 `whereabouts` 第二个月，王之臣十二月初五到京、皇帝二十日坐案头，`summon` 一栏由「辽东宁远」改 `null`（召得到）。

## #2102 逐月退回再落账（2026-12-24 真跑声明改编）

`month_landings.json` 供 `test_corrected_month_declarations_land`：每月 `refused` 先交、被退后交 `landed`。取自 `~/WorkSpace/vault/ak-cc-wiki/raw/ming-llm-runner/2026-12-24/proto-month-v10/` 两次真跑的 `tools.json`，删去原型独有的 `decree`、`discovered`，按现行契约改编，不冒充逐字录音。

- `commissioner`：`smoke1/tools.json` 第 7 条（夜 1，「着兵部尚书孙承宗以原官督师蓟辽」，当时因官职表无督师被退）；起复掌部、换人、免去三个月是同形补写。
- `relief`：`smoke1/tools.json` 第 16 条（夜 2，太仓银改解蓟镇，事务转事务被退）与第 52 条（旨 2，内帑三十万两赈延安、庆阳，赈银无处可收被退）；各收方、用途与封顶的笔数是同形补写。后三个月的「关宁补饷」「续解关宁」并入原 `test_remitted_pay…` 手写的五十万两解运、另案续解：前案逐月给散，续解一笔 `affair` 写前案。
- `whereabouts`：`run2-medium/tools.json` 第 440 条（杨嗣昌押银赴「蓟州遵化县」，当时查无此大地区被退）与 `smoke1/tools.json` 第 7 条（王之臣回「北直隶 / 京师」，如今退回分写，原样留作错误输入）；其余行程、任命与退回样本（只对上大地区名一部分的「沈阳」「京」、空值）是同形补写。`summon` 是该月之后开夜宣召的人：填所在的召不到，`null` 的召得到。

人的所在改记属地（契约迁移，不是重录）：`month_journey_dates.json`、`month_secret_appointment.json` 的 `location` 由「北直隶 / 京师」改「京师」；`month_provincial_county.txt` 中徐应秋的 `location` 由「北直隶 / 京师」改「保定府新城县」，与其 `text` 离京抵县一致，并补本月 `departure_day` 20（原文只写月底前抵县，日子是补的）。各件 `text` 未动。下文写的徐光启「从南京赴京」，开局所在今为松江府上海县，同属南直隶，里程与到达日不变。

## #2094 议处人随明旨指定（契约迁移）

`night_*.json`、`sources_appointment.json`、`sources_vacancy.json` 的明旨转译回复补入结构化输入 `deliberator` 黄立极（`night_new_office`、`night_travel` 的第二道用施凤来）；下节三份有效议处回复退去 `signer`。原录文字和来源不变，不是重录。

## #2060 续奏上奏人（契约迁移，不冒充新录音）

月草稿岔路口奏疏与外廷议处的声明各多一栏 `signer`（账本正名）。以下录件（选项已是下节 #2064 重录的 `{title, note}` 原话）的这一栏是人工补的结构化测试输入，不是原生模型输出；其余文字一字未动，原生卷仍以下文各节的归档为真源：

- `month_petition.txt`：岔路口 1 份，`signer` 黄立极。
- `month_multiple_petitions.txt`：岔路口 6 份，依次黄立极、郭允厚、郭允厚、郭允厚、王体乾、黄立极。
- `month_fiscal_{1631,1631-haiku,1640}.json`：`simulation` 中带岔路的那份，`signer` 毕自严。
- `deliberation.txt`、`deliberation_rejected.txt`：`signer` 黄立极；`deliberation_vital.txt`：施凤来。`deliberation_invalid.txt` 本是故意不合格的录件，不动。

所补人名均为开局账本里的人，过得了新加的核人。真实模型在这两处交不交、交得对不对，见本票 P11 抓取，不由这些录件证明。

## #2064 票拟选项契约迁移（2026-12-10）

原卷：`~/.ak-roles/books/Ming_LLM/2064/runs/01a26037-bd83-7011-8913-8aaa10a7205d@coder/evidence/rerecord/`，脚本 `record.py`。
每个选项由一句话改为 `{title, note}`。生产 Agent（`Simulations.draft_agent`、`Sources.urgent`、`Sources.impeachment`）收到冻结旧稿，仅按新输出 schema 重交：正文、署名人、被劾人、`revision_of` 及选项个数、次序与各项意思不变，每项拆成标题与一行说明。本机 `pi` 逐次 `openai-codex/gpt-6.1-sol`、medium，调用经只记不改的 pi 转发器抓下（`rerecord/pi-capture/`），未改宿主或席位配置。`out/<夹具名>/` 存输入、原生 `messages.json`、各次回复 `replies.json` 与结局；夹具取原生回复原样，未手改字。

- `month_petition.txt`、`month_multiple_petitions.txt`、`sources_urgent.txt`、`sources_impeachment.txt`：`replies.json` 第 1 份。
- 三份 `month_fiscal_*.json`：只替换 `simulation[0]`（月草稿），定稿只交正文不受影响。
- `sources_revision.txt`：第 1 份。开局存档里曹化淳不在任、无发回原案，生产校验按预期拒收，取首份未经校验反馈的原话。
- `sources_*-name.json`：两次完整回复原样取出；迁移指令要求不改人名，两份均保留坏正名，仍走正名校验重交耗尽。
- `sources_urgent-sentence.json`：迁移前的旧 `sources_urgent.txt` 原话（每项只有一句话、无说明）两份，钉「选项须是标题＋说明两部分，一句话的旧形状校验重交耗尽后停住」；同 `simulation_invalid.txt` 的先例，是原样错误材料，不是新录音。它不单独钉 `note` 字段必填：以开发指令要求模型只写标题、不写说明，两次真调（`rerecord/note-attempt1-migrated-manuscript/`、`rerecord/note/`）模型仍每项写了说明，没录到「有标题无说明」的原话。`note` 必填改由 `tests/test_channels.py::test_process_failure_stops_month` 的 grok 案核：它拿过月真实发给宿主的 `--json-schema` 校验同一个最小回复：选项有标题与说明时合法，只去掉说明即不合法。
- 迁移只证明新契约能真调、真交，不证明模型自主拟出的说明质量；`night_ordering.json` 内的 `simulation` 键无消费者，未迁移。

## #1980 月时间线开发录音（2026-10-26）

原卷：`~/.ak-roles/books/Ming_LLM/1980/runs/01a1771d-0f8f-7f31-95e9-05f19f7253bf@coder/evidence/`。
`1980-record.py` 从 HTTP 新开局、过月、逐份选择进入；只有月草稿、月定稿走真实 `openai-codex/gpt-6.1-sol`，其他模型边界用已有录件，不冒称完整北极星验收。

- `month_multiple_petitions.txt`：`month_draft-messages.json` 最终 `ModelResponse` 的原样文本，包含六处岔路。
- `simulation.txt`：`month_final-messages.json` 最终 `ModelResponse` 的原样文本，只有正文；既用于月定稿，也用于允许省略空 `petitions` 的零岔路草稿输入。不改字、不手补字段，不约束正文措辞。
- 该局进到 1627 年十一月、无失败；仅证明新推演契约能真调、批齐后能写整月定稿，不证明被替换的转译、邸报和具体历史后果正确。
- 首次开发调用把 SQLAlchemy 列集合当成表，失败后修正；另一次 `gpt-5.4` 调用被账户拒绝（`model_not_found`），之后逐次改用现役 `PI_MODEL`，没有改宿主或席位配置。失败日志与成功存档都保留在 `record-run/`。

补充转译录音也在该根：`declarations-v2/{completed,combined}/reply.txt` 分别原样用于 `month_secret_completed.txt`、`month_ordering.txt`；`declarations-v3/appointment/reply.txt` 用于 `month_secret_appointment.json`。它们用生产 `Court.translate` 转译冻结旧实况，补录一份声明里的旨意下标；任免、启程、内部发现是明确写在输入里的合成边界场景，不冒称新一场完整推演。v1 曾按旨文补演额外后果，修正转译输入要求只摘月定稿后重新录 v2；appointment v2 未把两条任免归到密令，v3 在合成实况输入明确全部属于第0道密令后重录，未手改回复。v2 的 travel 输出与现有 `month_travel.txt` 在声明 schema 下相同，消费者复用既有录件，重复新增的 `month_secret_travel.txt` 已退役，原生 v2 回话仍留卷。

`timelines/<原文件名>-<index>/messages.json` 是三份 `month_fiscal_*.json` 的 `simulation` 现役来源；`timelines/single/messages.json` 是 `month_petition.txt` 的来源。录制用生产推演 Agent 收到完整旧稿，明确仅迁移输出契约、不另推世界；草稿交正文与原有岔路，定稿只交正文，原生回复逐份原样取出，没有人工删除 `month_end` 或拼接正文。这些迁移录音只用于确定性契约，不证明新模型能自主找到岔路或办完赈济。首批中一份服务器 overloaded 失败，已完成的13份保留，显式只补缺失的1640选项1；失败日志与重试日志都留卷。

### 御史台重交：单旨归属

`review-r1/recordings/{money,interim_approved,interim_rejected}/` 保存 HTTP 建夜后的存档、输入、生产 `Court.translate` 的原生 `messages.json`、最终 `reply.txt` 和结构化结果。逐次 `codex/gpt-6.1-sol`，未改宿主配置。输入将整份旧声明原话作为冻结实况，并明确后果出自第0道旨意；只迁移单声明归属契约，不另推世界、不冒充完整玩法验收。

- `month_decree_money.txt` 逐字复制 `money/reply.txt`；1条事实带下标0，供 HTTP、CLI 的单旨归属断言。`month_money_once_*.json` 仍供无旨的世界拨款测试，不再用于这两个有旨入口。
- `month_interim_{approved,rejected}.json` 的 `replies` 原样取自相应原生 `ModelResponse` 文本；18/11条事实均带下标0，恢复中旨后果的旨意归属断言，未手补字段或改正文。
- 录制器先后在未进事件循环就建模型、把带代码围栏的旧回复当 JSON、假定中旨录件有 `words` 时失败；诊断与各版脚本留在 `review-r1/`。拨款成功后只补缺失的两份中旨录音，不覆盖已得原卷。
- 七份已无消费者的分段/旧强颁录件移至 `review-r1/retired-recordings/`，仓内文件及现役说明随消费者一起退役。

### 本轮修内司：两笔拨款与省县任命的配套输入

原卷：`~/.ak-roles/books/Ming_LLM/1980/runs/01a177ef-1999-710b-b57d-f621d3943cb2@fixer/evidence/`，脚本 `record-declarations.py`。

- `night_payments.json`、`night_county.json` 逐字保留 `declarations-{payments,county}/night.json`：HTTP 新局两轮拟旨、准旨、退朝，场景与夜间声明均真调 Codex `gpt-6.1-sol`。原生场景 `ModelResponse`（含工具调用）和整夜声明原话完整序列化；回放工具仍读当前账本，不回放工具返回。两夜各成一道对应旨意，没有提前落款或任命。
- `month_two_payments_{combined,split}.txt`、`month_provincial_county.txt` 逐字取 `declarations-payments/{combined,split}/reply.txt`、`declarations-county/county/reply.txt`。用生产 `Court.translate`、当前单声明 schema，将旧声明全文作为冻结后果重新转译，输入带上述真实夜间所成旨意。事实与经办／办结事件均由模型标明旨意归属，未手补下标；原生 `messages.json`、完整输入、存档与结构化结果均留卷。
- 这是混合边界迁移，不是重新推演：冻结后果仍含旧稿的强颁、核缺等叙述，不冒称新录夜间实际经历了这些全部情节。既有 HTTP 用例先回放配套成旨夜，再过月，保留合写／拆写、余额不足、提交中断恢复、收付金额和省县任命断言，并核对落账归属。夜间前置复用 session 级 `first_night` → `extend_history` 的真实 HTTP 链；同一配套夜只建一次，各案由 `game_db` 复制私有库，不直造旨意实体。

以下旧节只记当时录制历史；上述文件的现役来源以本节为准。

## #1978 契约迁移（确定性输入，不冒充新录音）

场景录件中的 `read_person(name)` 调用改为 `read_records(kind=person, key=...)`；工具返回仍由当前生产链现场取得。`account_dossiers.json` 的专用人物账户包退役，账户及派系权限由 `test_secrets.test_every_model_call_reads_identity_scoped_records` 的统一工具案覆盖。

`month_provincial_county.txt`、`month_two_payments_{combined,split}.txt`、`month_interim_{approved,rejected}.json` 的量表输入改为增减，原稿最终值减去开局量表值；这是人工迁移的结构化测试输入，不再声称这些量表字段是原生模型输出。其余文字保留，原生卷仍以以下归档为真源。`month_secret_appointment.json` 是本票的确定性密令任命输入，不是录音。

这些变更不作为真实宿主效果证据；合并后的北极星由调用者另验。

## #1972 逐笔钱粮、统一查询与接不住提示（2026-10-25）

- `month_two_payments_combined.txt`、`month_two_payments_split.txt`：`~/WorkSpace/vault/ak-cc-wiki/raw/ming-llm-runner/2026-10-24/1972/trial-1/001-process`、`002-process` 的最终原生回话，不改字；合写、拆写经同一 HTTP 过月链对照。
- `month_provincial_county.txt`：同根 `2026-10-24/1965-acceptance/run-ambiguous/pi-232512/017-Declaration/stdout.jsonl` 的最终原话；带省县名不再需要退回。
- `declarations_1972.json`：真源见 `source`／`source_by_case`（`2026-10-25/1972-implementation/native*`），生产 schema、校验与工具，pi `openai-codex/gpt-6.1-sol` 逐次调用。错误案按故意错误指示录制，保持原样。工具调用只去 `mcp__court__` transport 前缀，参数、ID、正文不动；不回放工具返回值。初录的空 capture、未按指示交错例、未发生退回的样本留在证据目录，没有拿来冒充通过。
- `read_catalogues` 已退役；旧 `appointments.json` 的原始回复仍用于任免，未使用的旧工具回合 `responses` 已删除。新查询录件从收夜、过月两个 HTTP 入口验证同一个 `read_records`，转译仅两表、无历史；其他身份维持原权限。以下 #1965 段落描述当时录制历史，不代表现行工具。
- 属地只补开局数据：采用「本条 region 对应的省名＋原正名」，不猜配父级；1356 个县州补带省别名，74 个正名已带省；河南府、云南府不是省级前缀，照府级正名写「河南河南府…」「云南云南府…」。辽东两州正名已含辽东都司，不另强加省名。此前误接父级形成的错误别名已撤回，原条目出处保留，无运行时补名算法。

## #1965 J3 边镇收窄（2026-10-24）

陛下 `deb03fe0-2afa-457f-9e9c-33a12b130cf4` 改定卫所仅收边镇有设官者，撤销上一轮全国历史卫所目录口径。
`border_appointments.json` 来自本机 Claude CLI 逐次 `haiku --json-schema`，原输入、schema、原生回话见其 `source`；合成任命场景、真实模型转译，不冒充史实或完整 runner。
在原任免 HTTP 测试内替代旧 `wei` 正向分支，并顺序验证旧称替任、军卫与驻镇辖区分立、高山卫/所及天成/镇虏各自独立；不增加平行测试。
`cabinet_wei.json` 只供首辅与财政错误案；已删除其中退役的全国卫所 `wei` 案，其余各案原样保留。删前完整录件归档于本票证据根 `fixer-b1/cabinet_wei-before.json`，原生回话仍见 `fixer-j1-j6/declarations-native.json`。两份在用录件直接合并读取，没有同名案覆盖。
首录宁远未限定地域，真实入口报多候选；原卷与诊断保留于 `fixer-j3-border/record-native.json`、`initial-recording/`。施工自审撤销了仅凭同城合并军卫与辖区的尝试（`withdrawn-same-city-merge-preview.json`）；最终在 `explicit-recording/` 以司属全名“辽东都司宁远卫”真录，不给匹配加优先级。
证据根仍为本票归档的 `fixer-j3-border/`；删除项按新裁以后实际用到再补，不靠放宽匹配或新增官地组合限制变绿。

## #1965 J1–J6 送修（2026-10-24）

归档为本票证据根的 `fixer-j1-j6/`。`cabinet_wei.json` 保留本机 Claude CLI 逐次 `haiku --json-schema` 原生 `structured_output` 中仍在用的首辅与财政错误案；输入、schema 与 session 在 `source` 指向的三份原卷中。各案独立转写已发生的任免与故意错误；退役的 `wei` 案已移出仓内夹具，其原记录留在上述原卷及 `fixer-b1/cabinet_wei-before.json`。在用各案回话不改，`chief_join` 正文中的异文也原样保留。首辅案供原任免 HTTP 测试的连续分支，财政案供既有拒收参数，不新建平行测试。

`account_dossiers.json` 来自生产 `Audience` 的本机 Claude CLI 逐次 `sonnet`；原生 JSONL 为 `dossiers-v2-native.jsonl`。仅去 MCP 工具名前缀，参数、工具调用 ID、最终文字原样保留；Pydantic 消息信封时间是导入时间，不冒充原生元数据。重放在真实 `read_person` 上取当前档案，不重放工具返回值。首份 `dossiers-native.json` 只有宿主最终文本，缺原生工具调用，不用作夹具；原失败取证保留。

首辅出阁、同份先入阁后任首辅、双缺位、非阁臣重交、跨地区卫所任命，以及所有账户名称和新库按月入账，均在已有 HTTP → CLI audit / 场景工具返回的结构化断言上验证。不锁正文措辞，不把录件当作历史正确性的证明。

## #1965 御史台重交（2026-10-24）

证据在下述归档根的 `r2/`：`appointments.json` 按当前 NightDeclaration 重录，
源输入、定稿 schema 与原生回话见夹具 `source` 指针。`record-appointments.py` 的输入明写“增任，原阁臣全部留任”，
并录出 `西安知府` / `西安府知府` 的两次先后任职与 `大同巡抚`；不是手改 holders。
第一份新录未带员额，且把户部尚书写为两人，留在 `appointments-live/`，未用于夹具；
补齐实际目录的员额后再录 `appointments-retry-live/`，得到合法草稿。最终夹具采用
`live-catalogue-lookup-final/` 中生产 `Court.translation_agent` 的原生 `read_catalogues` 调用及最终回话，
保留工具参数、call id 与正文，仅去 MCP transport 前缀；重放也走真实两表查询。
测试里恢复了查无背书人及旨意 people 单项查无两条负向案，均由既有真回复改一个引用字段，不改被测行为。
五份旧 northstar/r2 孤儿录件移至 `r2/retired-recordings/`，路径记入 `artifact-relocation.json`。
静态两表由转译的原生 `read_catalogues` 工具在需要时供给，不再写进每次世界实况与名册提示两遍；
审计读仍保留完整账本，世界按 kind 显式查目录仍可读，普通全量世界读不夹带目录。

## #1965 官职、知情与单笔钱粮迁移（2026-10-24）

归档根：`~/WorkSpace/vault/ak-cc-wiki/raw/ming-llm-runner/2026-10-24/1965/`。
`artifact-relocation.json` 将旧临时路径映射到永久归档；原输入、原生响应、SQLite 与失败卷均保留。
夹具的 `source` / `translation_source` 是各份录制的具体指针，不用本表替代原卷。

| 夹具 | 归档内真源 | 边界 |
| --- | --- | --- |
| `appointments.json`、`appointments_replace_aliases.json` | `ming-1965-record.py`、`ming-1965-alias-v3/`；各夹具 session 指针 | 多职、替任、免职、起复与正名别名 |
| `appointment_dossiers.json` | `ming-1965-knowledge/` | 真 CLI 工具往返；档案当前任职及知情账 |
| `declarations_v9.json` | `source_by_case`；`ming-1965-ordering-translations/unknown_incumbency_report.json` | 新建限制、引用、缺必需项；故意错误输入不修成成功样本 |
| `month_money_once_*.json` | `ming-1965-money-record.py`；夹具内 session / input | 每笔只声明付方，收入与奏报保留原数 |
| `range_v9.json` | `ming-1965-range-record.py`；夹具内 session / input | 越界值夹范围，不拒收 |
| `night_new_office.json` | `ming-1965-F2-live/` | 原皇帝话重录，杨嗣昌任户部右侍郎且保留兼职 |
| `endorsed_dossier.json` | `ming-1965-host.1X28rM/` | 担过名者再查档，真实 read_person 工具回复 |
| `night_tools.json` | `ming-1965-tools-live/` | 所在地准入、整次失败与批准时知情 |
| `night_secret.json` | `ming-1965-secret-live/` | 王绍徽在京旁听，不把山西韩爌搬到京师；7轮原生响应 |
| `night_ordering.json` | `ming-1965-ordering-now-live/`、`ming-1965-ordering-now-translations/` | 公旨先于密旨，本月生效的两次任命 |
| `sources_vacancy.json`、`sources_appointment.json` | `officials-current-live/`、`import-current-officials.py` | 按含李国普的现开局重新真跑全阁免职、曹化淳补任；没有手补免职项 |
| `month_fiscal_1631.json`、`month_fiscal_1640.json`、`month_fiscal_reject.txt` | `ming-1965-fiscal-v9/` | 冻结推演重新转译，不把 source 元数据登记成模型步骤 |
| `month_travel.txt` | `remaining-consumers/*.input.json`、`*.native.json` | 旧实况原文按新契约重译，非新一次完整推演；导入结构与原生 structured_output 一致 |
| `night_interim.json` 的 `replies` | `interim-v2/`、`interim-v3/` | 原四轮整夜重新转译；首次把御笔写为皇帝，HTTP 原生校验反馈后重交，两份回话都保留 |

原生 MCP 工具仅去 `mcp__court__` 前缀，参数、ID、文字原样入 Pydantic 消息信封。
新的秘密录音没有旧版两条 handled 事件，不为维持旧累计分数补造事件。
旅行测试按山东毕自严（1月）与上海徐光启（1.6月）的开局距离分别验抵京，不能沿用旧版两人皆南京的前置。
部分沿用戏文仍误称毕自严在南京、徐光启原任礼部右少卿；这不是开局事实。新旅行转译明确读取当前所在地及真实原官，未为旧戏文放宽校验。
`interim-current` 是未采用的首卷（turn=3、仅毕自严背书），未将其洗成正确成旨记录。`interim-v2` 显式携带原轮次序号后录出 turn=4，但把御笔写成皇帝；`interim-v3` 将同一原夜、原始错误回复与 HTTP 返回的四键校验反馈照传，录得 turn=4、毕自严及御笔两条背书。没有手补或改写任何模型字段。
退役的镜像拨款 `.txt` 与三个未使用任免/支付录件移至 `retired-recordings/`，不再参与测试；旧声明未就地手改。
F1 单人/双人背书档案、F2 任职后过月沿用 HTTP 行为测试，只有模型边界替换。
全量及完整北极星真跑仍由家族最终待合并状态的调用者 / CI 执行。

## #1951 月推进边界录音

确定性测试走 HTTP `/actions`、CLI `read`；仅通过原生 `Agent.override`
替换外部模型。Agent、工具、结构重交、分派及 SQLite 落账仍走生产链路。
断言只看结构化结果，不约束戏文、奏疏或邸报措辞。

2026-10-21 施工录音归档：
`~/WorkSpace/vault/ak-cc-wiki/raw/ming-llm-runner/2026-10-21/issue-1951-implementation/`。
每次模型调用保存输入、Pydantic AI 原生 messages 和输出；SQLite 存档与驱动日志另存。
新 `.txt` 从原生 `ModelResponse.text` 原样取出，不改回复内容，不手补字段。
`haiku` / `sonnet` 是本机 Claude CLI 的逐次模型旗，不改宿主或席位配置。

| 夹具 | 归档内真源 | 用途 |
| --- | --- | --- |
| `deliberation.txt` | `1951-A/009-deliberation-messages.json` | 结构化准行判词 |
| `deliberation_rejected.txt` | `1951-transfer-3200000/005-deliberation-messages.json` | 结构化封驳判词 |
| `deliberation_vital.txt` | `1951-vital/001-deliberation-messages.json` | 命门（迁都）中旨亦不可颁判词 |
| `simulation.txt` | `1951-world/003-simulation-messages.json` | 月底、零奏疏 |
| `month_petition.txt` | `1951-transfer-3200000/006-simulation-messages.json` | 一道月中岔路 |
| `month_multiple_petitions.txt` | `1951-world/001-simulation-messages.json` | 同段多道独立岔路 |
| `month_travel.txt` | `1951-B-sonnet/014-Declaration-messages.json` | 毕自严、徐光启启程 |
| `night_travel.json` | `1951-B-sonnet/001`–`006` 的原生 messages；`1951-B-words.json` | 五轮原话与整夜声明；用原生 adapter 序列化，无改写 |
| `night_empty.txt` | `1951-transfer-300000/004-NightDeclaration-messages.json` | 无成旨的一夜 |
| `travel_admission.json` | `1951-admit2/set_hall-inputs.json`、`1-scene-messages.json` | 真实 MCP 调用的原参数和场景回复 |
| `month_money_*.txt` | `1951-translations/*-messages.json` | 补充转译边界录音：30万、320万、500万及官员奏报 |

MCP 调用不在 CLI 的 Pydantic 消息文本中。`travel_admission.json` 的工具参数
在真实 `Court.set_hall` 调用时观察记录，按 `ToolCallPart` 契约装入重放信封；
信封的 call id/时间不是原 MCP 元数据。参数及最终模型回复均未改，测试仍调用真实工具。

补充录音不是另一次完整北极星：金额例通过生产 `Court.translate` 转译同额拨款，输入原文也在归档。
HTTP 新开局真跑见 `1951-A`、`1951-B-full`；两者均推进至 1627 年十二月。
A 沿原主线、末尾显式加“准。”，未调用原 runner 的逐步准旨判断，不冒称逐步一致验收；
`1951-A-full`、B-full 均从原 driver 取输入、用真实模型逐轮判断是否补“准。”。
A-full 也推进至十二月，但原场景仍停在询问，整夜译出零道成旨，不能称为 A 成旨验收成功。
`1951-B-sonnet` 是补充召还/旅行存档，包含一次真实 CLI 失败及随后显式重试，
并非一条无失败的验收记录。`1951-postforce` 续档议旨读取皇威新档位；`1951-withdraw` 续档实跑撤旨及罢差，
推进至 1628 年正月。撤旨转译夹带另一道罢差事实，并将退银对手写为内库；
原卷照存，不将模型语义偏差抹成全通过。完整北极星的家族最终状态复验仍由父票 runner 执行。

## 沿用的错误与空声明录音

`month_empty.txt`、`month_invalid.txt` 保留 #1948 的原始模型回复；
前者来自 Claude Haiku，后者来自 DeepSeek 的未使用 typed output 错误回复。
不把缺字段、错误 changes 形状修成有效声明。

`deliberation_invalid.txt`、`simulation_invalid.txt` 是 #1956 的原始非结构化回复
（本票起点 `bf198d143` 的同名旧文件），用于正式交结构重交用尽后停住、可重试的路径。
`gazette.txt` 仍为 #1956 原始公开邸报回复，含其编辑附言。
原卷为 `2026-10-20/northstar-accept/A/saves/df549bf5-99de-4fff-8182-6516f929f1ce.errors.log`。
这些旧回复仅作原样错误/文本边界材料，不伪称本票的新形状录音。

## 急务与派系弹劾（#1954）

2026-10-22 开发真跑归档：
`~/.ak-roles/books/Ming_LLM/1954/runs/01a163ab-f6f8-74de-ae87-0e9162ba9a17@coder/evidence/`。
使用本机 Claude CLI 的逐次 `haiku` / `sonnet`，未改宿主或席位配置。
`1954-record.py` 从 `Game.command` 进入完整生产月推进；`1954-cases.py` 仅对目标来源真调模型，其他来源用录样，以开发指令要求错误输出来观察重交耗尽。录音本身不是运行依赖。

| 夹具 | 归档内真源 |
| --- | --- |
| `sources_urgent.txt` | `1954-live/004-urgent-messages.json` |
| `sources_impeachment.txt` | `1954-live/005-impeachment-messages.json` |
| `sources_empty.txt` | `1954-cases/empty/004-urgent-messages.json` |
| `sources_*-name.json`、`sources_*-structure.json` | `1954-cases/<同名 case>/` 的目标来源 messages；两次完整回复原样取出，不修字段 |
| `sources_vacancy.json` | `scenes`、`words` 同 `1954-vacancy/001-scene`、`002-scene` messages 与 `state.json`；`declaration` 为合并 #1952 后重录，`~/.ak-roles/books/Ming_LLM/1952/artifacts/merge-1955-rerecord-sources/` `run/001-NightDeclaration-replies.json` |
| `sources_appointment.json` | `scenes`、`words` 同 `1954-appointment/001-scene`、`002-scene` messages 与 `state.json`；`declaration` 为 `~/.ak-roles/books/Ming_LLM/1952/artifacts/merge-1955-rerecord-sources/` `run/002-NightDeclaration-replies.json`；`landing` 为补任月月末本旨，`landing-r2/001-Declaration-replies.json` |
| `sources_revision.txt` | `1954-appointment/014-urgent-messages.json` 的完整 `ModelResponse.text`，包含曹化淳改票及原案引用 |

`1954-resume` 是选发回后的下月改票；`1954-retry` 是双缺位后无急务、原案搁置；`1954-appointment` 是曹化淳补任后按原案 id 改票。
初次 vacancy 录制器嵌套 `capture_run_messages` 干扰转译错误处理，留下 `IndexError`；去掉外层 capture 后在同一存档重试成功，原失败卷保留，不算生产来源的失败证据。
`1954-recovery-cases/*/state.json` 与 `recovered.json` 是两类来源坏正名、坏结构停住及仅补失败来源的真跑。
`1954-consequences` 与 `1954-consequences-sonnet` 曾漏落奏疏的派系、去留字段：转译范围将奏疏处置误排作另份圣旨。明确只排除 `others` 后，`1954-effects/002-Declaration-output.json` 与最终存档记有皇威、派系满意度及人物去留字段，推进到 1628 年五月。
缺位测试的补任阶段原样重放 `sources_revision.txt`：正确例只在初始月的奏疏构造处对齐 `source=urgent、ordinal=0` 这一原案的生成 ID，再交给真实 `PendingPetition` 构造器，使其 id 对齐录音的 revision_of；不按并发调用次序分配 UUID，其余 ID 随机，不改回话、不改落账和校验。错误例不对齐原案 id，同一原样录音两次交回，验证引用失败点、停住且原案保留。两例都从 HTTP 入口走任免、发回、改票与重开。
#1952 起旨意不当夜执行：两夜声明在合并后的 schema 下按原场景原话重录（本机 Claude CLI 逐次 `haiku`，HTTP 入口，仅 `NightDeclaration` 真调，其余原样重放），任命由补任月月末本旨落账生效；测试在补任月把 scope=decree 的 Declaration 交 `landing` 录音，世界份仍用 `month_empty.txt`。录制脚本 `record_1952_sources.py`、`record_1952_landing.py` 同在归档；`landing/` 是 #1952 E1 修复前那次接不住的真跑，`landing-harness-bug/` 是录制脚本解析错误、未发出模型调用的废卷。
测试只断言结构化输入、状态、引用及落账，不约束这些模型回复的措辞。

#1955 转译边界录音

做法同 `month_fiscal_payments.txt`：`Court.translation_agent(Declaration, content/prompts/month_translate.md)`，
本机 Claude CLI 逐次旗 `haiku`，合成输入，原生 `ModelResponse.text` 原样入夹具。
归档：`~/.ak-roles/books/Ming_LLM/1955/artifacts/t1-recordings/`。

| 夹具 | 归档 | 用途 |
| --- | --- | --- |
| `month_fiscal_reject.txt` | `reject/reply-1.txt` | 辽饷加派驳回，`terminal_reason` 为已驳 |
| `month_fiscal_reorder.txt` | `reorder/reply-1.txt` | 边饷优先，改国库 `payment_order` 与 `army_order` |
| `month_fiscal_building.txt` | `building/reply-1.txt` | 新建「钦定银矿」，按 `condition` 折算产出 |

留中用既有 `month_empty.txt`，不另造结局声明。坏输入在测试参数表里手造，不是录音。

## #1982 字段含义

`month_fiscal_values_1982.txt` 逐字取自 `~/.ak-roles/books/Ming_LLM/1982/artifacts/fixer-fiscal/reply-1.txt`。生产 `Court.translation_agent(Declaration, month_translate.md)`，本机 Claude CLI 逐次 `haiku`，合成已发生事实输入见同目录 `input.txt`，全部原生消息含首次结构重交见 `messages.json`；录制脚本为 `record.py`。最终完整回话未改，包含工程月额新值8、发放率先3后3.5，以及无 counterpart 的一次性捐输123456两。HTTP 过月断言科目现值、月结应付与实付、账户余额及声明流水；只验确定性落账，不充当家族真模型效果验收。首轮嵌套 capture 未捕获到消息（工具输出 `Declaration 0`），未作为录件来源；其转译结果日志仍在同目录 `d80a9822-5007-4425-9724-fd42c3f9fc79.errors.log`。随后改用原生 `AgentRunResult.all_messages()` 重录。

`month_scale_1982.json` 原样序列化自冻结卷 `~/WorkSpace/vault/ak-cc-wiki/raw/ming-llm-runner/2026-10-26/northstar-rerun/agent-B/ledger-audit-after-month1.json` 中实体 `928b79db-9a1f-440f-b2f6-4ae2d2d25902` 的 `declaration.detail.result`（整份13条事实，不节选）。陕西民心交 -2，HTTP 过月后从开局32落到30；不约束生成文字。上、下界与非数字案是参数表中的合成结构化边界输入，不冒称录音。`month_fiscal_building.txt` 原录保持不动，维护费2的案仅在测试内追加结构化字段。

## #1981 行程日期合成输入

`month_journey_dates.json` 是按新契约手工构造的结构化输入，不是模型录音：毕自严十月初五常速从山东赴京，徐光启十月初五加急从南京赴京（十一月十六日到，保留两轮过月结构）；文字留空。复用在多月抵达／候见恢复与密令读账测试中。原 `month_travel.txt` 不改，仍用作缺启程日的错误输入；`range_v9.json` 原录中的倍率行速不再参加数值夹范围案，数字行速改由行程错误案验证。

## #1977 承办人声明输入

`night_secret.json`、`night_tools.json`、`night_ordering.json` 的夜间声明现为基于录音的合成测试输入：仅为密令补入新契约的 `handler`（前两份王承恩，末份杨嗣昌）。它们不再是原生回复的逐字副本；场景、旨文与其他声明字段未改。原始录音仍以各文件 `source` 指针及下文归档为准。这些输入只验声明落账与取阅，不证明真实模型能识别承办人；该效果留给合并后真跑。

## #1952 密令边界录音

归档：`~/WorkSpace/vault/ak-cc-wiki/raw/ming-llm-runner/2026-10-22/issue-1952-implementation/`。

- `night_approved.json`、`night_travel.json`：保留原场景，整夜声明由 `1952-record-approved-r2/messages.json`、`1952-record-travel/messages.json` 重录，含新的成旨轮次与保密声明；不手补模型字段。`night_travel.json` 的整夜声明（第 2、4 轮成旨）另供 `test_audience` 的合成四轮夜判知情圈。
- `night_secret.json`：`1952-secret-native/001`–`007` 的原生 CLI JSONL 工具调用和最终场景文字，以及 `008-NightDeclaration-output.txt`。工具名去 MCP transport 前缀后装入原生 `ToolCallPart`；参数、调用 ID、回复原文不改。消息信封时间为冻结时间，不伪称模型原始元数据。
- `secret_report.txt`：`1952-secret/018-secret_report-output.txt`，仅作为模型文本边界；不锁定内容或要求重放文字符合当前局面。
- `month_secret_completed.txt`：`1952-boundary-crossing/output.txt`，通过真实 `Court.translate` 录下。`input.json` 明标人为构造的补充验收场景（内部发现、公开伤情、多次经办及办结），不是完整游戏推演；返回原文不改。测试从 HTTP 过月进入，检验身份可读实体、落账数值、曝光与停报，不检查文句。

`1952-secret-native` 真跑到十一月：密令声明接不住仍有当月曝光与密报。
`1952-secret` 遇真实 CLI 拒答后，显式重试续至十二月；失败与恢复均留卷。
`1952-B-full` 两夜原话及准旨判断均用真实模型，重开存档日期十二月、无失败；
runner 曾在后台工作未完时索取空奏疏列表而报错，补读见 `reopened-final-state.json`。
该局生成两道公开旨，三份月末声明接不住，不能冒称北极星全部语义验收通过。
完整家族终态真跑及全量仍留给父票 runner / CI。

## 背书与中旨（#1953）

2026-10-22 归档根：`~/WorkSpace/vault/ak-cc-wiki/raw/ming-llm-runner/2026-10-22/`。
`issue-1953-implementation/` 保存驱动脚本、输入、原生 messages、SQLite 与失败日志。
五份新增 JSON 的 `source` 指向原卷；`replies` 原样取原生文本响应，连同首次把御笔写成
「皇帝」的错误回复一起保留，不手改模型字段。测试只在模型边界重放。

- `night_endorsed.json`：北极星 L240–262 两轮原话，追加真实场景的「都准了。」；
  译出毕自严当面站台，独立于办事人。
- `night_double.json`：同一前缀后请王绍徽会签、御笔亲担但照常制送阁；
  录出毕自严、王绍徽、御笔三条背书，非中旨。
- `night_interim.json`：同一前缀后明确亲下手敕、以中旨明发、不经内阁票拟，再认可拟稿；录出中旨。

三份夜录音的 `replies` 已在并入 #1952 后按合并后 schema 重录，归档
`~/.ak-roles/books/Ming_LLM/1953/artifacts/merge-1952-rerecord-nights/production/`（脚本
`rerecord_1953_production.py`）。录法同 #1952：按 `conftest` 建夜（场景与轮次 id 原样重放），
HTTP dismiss 驱动整夜转译，仅 `NightDeclaration` 真调；模型设置同原录，claude-cli 不带
`--model`（本机 CLI 默认，`~/.claude/settings.json` 为 `sonnet`）。每次 CLI 往返的请求（含重交反馈）
与原文回话逐份落卷，回话不手改。每份只录一次，均命中：endorsed 1 次（毕自严当面站台）；
double 1 次（首回把御笔写成「皇帝」被校验打回，重交得毕自严、王绍徽、御笔三条，两条回话同存）；
interim 1 次（interim=True、非密令）。interim 第 3 轮原话由「不经内阁，以中旨颁行」改为
「以中旨明发天下，不经内阁票拟」使意图明确，场景回话仍原样重放。double 场景重放不含召人工具调用，
殿上无王绍徽，与原录不同。废卷：`input-deviation/`（走测试路径但逐次 `haiku`）与
`backed/`、`double/`、`interim/`（原 ledger、另拼转译 agent、逐次 `haiku`，backed 失败未留回话），均不作夹具来源。
- `month_interim_*.json`：分别沿生产推演、转译 Agent 录出准行与封驳的后果。
  外廷采用 #1951 冻结判词；旧判词正文与本旨不一致，模型把它解释成错引旨文。
  这是混合边界录样，不冒称完整同源历史。封驳首份转译含该局旨 UUID，未改写它；
  明确中旨事实不重复声明后，另录 `13-Declaration.json`，原卷两份均保留。

HTTP 验收从共享夜前缀复制私有库，CLI audit 验背书来源、担名履历与落账，
畸形案只改真实回复中的背书项。代价只验结构化字段是否落账、是否重复，不锁数额。
`1953-boundary/result.json` 是北极星 L107 请手敕、L115 密令授剑的独立观察：模型交空成旨，
未用关键词补造背书。不是完整 B 场；完整 B 观察仍留家族最终状态执行。

`1953-strong-2.log` 留有本次真实强推重议失败：Claude CLI exit 1、provider `refusal`
（request `req_011CgHMizepEMT2QkhxPXsyn`）。未伪称成功、未改宿主或模型配置绕过；
确定性强推准／驳／传输重试案沿用既有真实判词，真实重议成功验收尚缺。
