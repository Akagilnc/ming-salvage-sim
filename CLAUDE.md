# Ming_LLM — 项目 CLAUDE.md

## 📚 工作手册（每回合开始前必查，别凭"我以为"）
- **[docs/design-principles.md](docs/design-principles.md)** — 核心设计宪法（正反例与引擎边界）+ **[ADR 0169](docs/adr/0169-no-engine-gameplay-gates.md)** 禁设玩法门禁。
- **[docs/adr/0164-four-layers.md](docs/adr/0164-four-layers.md)** — 四层分工、四条规矩、中间层边界。**[0165](docs/adr/0165-unhandled-definition.md)** 接不住。**[0166](docs/adr/0166-stack-and-code-shapes.md)** 技术栈与合法代码形状。**[0159](docs/adr/0159-ledger-entities-events-and-landing.md)** 账本（实体＋事件）、落账与重交。**动任何代码前查。**
- **[docs/AUDIENCE_NORTH_STAR.md](docs/AUDIENCE_NORTH_STAR.md)** — 召对体验**北极星案例**（单场·越次召对·杨嗣昌 + 连场·乾清宫一夜）：召对记录全文 + 海报 html + 王承恩递话旁白层 + 召对流程用词。**做 / 评召对时对着它比。**
- **[M11「北极星·召对效果」总计划/进度 = issue #486](https://github.com/Akagilnc/ming-salvage-sim/issues/486)** 大方向执行顺序 

## 架构（#1943 重写，已 grill 定；真源 ADR 0164、0165、0166，此处只是摘要）
- **四层，自上而下**：前端 → 使用者（召对、过月）→ 中间层 → 账本。依赖只向下；账本只有一个门＝中间层；使用者之间只经账本交接；前端读走中间层往外的口（身份＝皇帝），写与动作走使用者。代码不判断。
- **技术栈**：Python；`eventsourcing`（只用 Aggregate＋`@event`）＋ `eventsourcing-sqlalchemy` 落 SQLite（一局一个文件），普通 ORM 表与事件同一事务更新；Pydantic AI `output_type` 声明；ruff（P8 规则、`TID251` 禁正则）、import-linter、pyright，CI 禁 `# noqa`；PyInstaller＋pywebview 打包。
- 账本、落账、重交、皇帝视图的全部决定 → **ADR 0159**（真源，此处不复述）；接不住 → **ADR 0165**。

## 探针设计铁律

**总纲**：引擎存在的唯一理由是 LLM 记忆有限——**引擎=物理事实账本**，负责记录、记住、提供世界的物理事实（P1 因此是第一铁律）。**物理事实和人（皇帝、大臣）能看见的没有任何强制关联**：奏报可载假象、账面可虚存、国库数字可以是假的（看着有花不出不稀奇）——真相只活在账本，呈现层是「人在说话」，而人会骗人。

- **P1 决策当回合全量落账本（第一铁律）**：凡下旨，后果**当回合全量落进账本**（实体上的事件）；转译接不住的，也落一条「接不住」，不丢。**判据**：重开只读账本能无损接续=到位；需"我记得"补=漏了。落盘频率：每回合自动存档即可；现选 SQLite 一局一文件，每次落账即提交。
- **P3 品味护栏 → [docs/ROLE_FIDELITY.md](docs/ROLE_FIDELITY.md)**：国策=旨意的具体后果（建军/人物去向/营建/财政/局势的此刻实体后果）；真护栏=皇帝角色保真 + 冰汽时代式高压求生（破局可真）；长线发展须「diegetic 形态 + 史实合理尺度」两轴过。⚠️ 只写 docs、不进游戏 prompt。全文与理由变更史见专档。
- **P2 军备/城防建模（数据轴，判战永远 LLM 软判，代码只 clamp 不算胜负）**：军队 `firearm_equipment` 0-100（鸟铳，野战+守城）、`cannon_equipment` 随军红夷炮门数 cap 12（野战带不动多）；地区 `city_level` 0-5（静态史实分级，京师5）、`cannon` 城防红夷炮门数 cap=`city_level×8`（城头炮，守城关键）。佛郎机轻炮归 firearm；随军炮利攻、城防炮利守。
- **P4 呈现层：DB 有数，皇帝无表**：玩家（皇帝）**不见裸数值**——忠诚/能力/家产等一律定性叙事呈现（「军事能力优秀」，不是「98」；家产例外——报约数放行：「家赀约数十万两」式奏报口吻合法）；皇帝透过奏对/行为/传闻读人，不看角色卡。数值照旧活在 DB 供引擎（与 P2 不冲突：P2 管引擎侧建模，P4 管呈现侧翻译）。配套方向：锦衣卫可查家产但不保证准、精度拟挂目标「阴谋」类能力；叙事可留线索（「国丈哭穷」本身就是信息）。落 prompt 时用正向表述（「以奏疏口吻定性描述人物」）。
- **P5 LLM 流程并行优先**：设计任何涉 LLM 调用的流程，**第一考虑「能不能并行 LLM 调用以缩短用户等待」**。单次 LLM 调用就很慢（召对回话 ~15-30s、simulator ~47s+、extractor ~30s、codex 每调用 ~15s 固定开销）= UX 真瓶颈；而**写 DB 多写几次根本无所谓**（毫秒级、免费）。密令抽取从对话上下文取→与回话并行；结算 extractor 多模块无依赖→并行。**严禁为「省 DB 写次数 / 少建几条记录 / 少加一列」而把本可并行的 LLM 调用串起来 = 拿免费的换最贵的。** streaming 也是缩短**感知**等待的手段（simulator 边算边出填等待）。
- **P6 判断与文字都归 LLM**：引擎只管物理事实账本与客观物理推进，不设玩法门禁，不做人工告警计数，严禁用上限、触发器或白名单控制 LLM。
  玩家什么都能做，反馈与危机感来自世界演化和事件优先级。见[设计原则](docs/design-principles.md)与 [ADR 0169](docs/adr/0169-no-engine-gameplay-gates.md)。
- **P7 文字模板=违宪**：玩家可感文本由 LLM 从特征化输入长出；固定句式/占位符拼装/单句模板不问理由判死。LLM 游戏与普通文本游戏的全部区别=玩家几句话摸不到模板的底。「同一话术呈皇帝」=大臣会骗人（真伪同以可信口吻呈上）。呈现准绳=docs/AUDIENCE_NORTH_STAR.md。 标题、菜单、按钮、过月／等待／锁定提示等界面固定话语不在此列——「这只是游戏必备的固定提示」。

- **P8 代码规模上限**：「max-statements 200 条语句；另 max-args 5、max-branches 12、max-locals 15、max-returns 6　max-module-lines 1000 」
- **P9 史实是参考，不是枷锁（owner 2026-10-23 拍）**：「1 没有那么严谨。我们是游戏，不是历史课。能查到严谨的最好。查不到的，野史，传说也行。」「我让你事情参考历史。我可没说过凡事严格按照历史，查不到就写什么待核」。涉及历史的数据与设计先查正史；查不到的，取野史、传说或合理的游戏设定直接定下，注明出处或「游戏设定」；票面、数据、提示词里不留「待核」一类占位。

  | 上限 | 值 |
  |---|---|
  | 单函数语句数（max-statements） | 200 |
  | 单函数参数（max-args） | 5 |
  | 单函数分支（max-branches） | 12 |
  | 单函数局部变量（max-locals） | 15 |
  | 单函数 return（max-returns） | 6 |
  | 单文件行数（max-module-lines） | 1000 |

  超限即违宪。

- **P10 运行时重复＝重复（DRY，owner 2026-10-27 拍）**：「DRY懂不懂？盯着代码里面2次3次都叫repeat。这你吗一个行为几百上千次都不叫repeat？？」「把性能这一条dry规则给我丢到游戏的claude.md去。以后哪个审核衙门再给我说什么不管他的事，我就砍死他」。同一行为在运行时重复成百上千次（每读一次账重拼一遍同一权限条件、一次过月同一问题问几百遍、同一查询逐条重发），与源码里写了两三份同形代码同罪，按全局 #14（DRY）、#12（同形逻辑不许两份）判。任何审核衙门不得以「这是性能问题」「不归本站管」放过；施工、评审、判词一律查这一条。前车：#1959 修过一次（「查询要合理：一件小事不查整个世界」），#1970/#1972/#1977/#1978 又长回来，见 #1987。修法只能是改查询本身；为去重而加的「记一笔」层（官方示范不带的）一律不加、已加的删，由此在同一次操作内多查、多算的那几次不算违反本条（owner 2026-12-13，见 [ADR 0160](docs/adr/0160-read-tables-by-library-projection.md)「本次操作只取一次同份材料」）。
- **P11 模型的输入输出必须亲眼看（owner 2026-11-06 拍）**：「为什么不看？一个llm模型游戏，你给我不看输入输出？」「写进CLAUDE.md」。凡改到模型调用的票（提示、材料、工具、交付方式、后端），验收必须附真实调用抓下来的输入与输出原文——参数、系统提示、逐轮消息、工具往返、回复——并逐项对照 ADR 所定；北极星闸先核输入，再核戏文与账本。只看账本结果、只看代码怎么组装，都不算看过。抓取用只记不改的转发记录：起游戏前在 PATH 最前面放一个同名的 pi（或 claude、grok）脚本，把参数、标准输入、标准输出各存一份（grok 经 `--prompt-file` 传输入，连那个文件一起拷下），再原样转给真程序（现成脚本 `~/WorkSpace/vault/ak-cc-wiki/raw/ming-llm-runner/2026-11-06/yang-retest/pi-capture-wrapper.zsh`）；不改游戏代码。前车：对话被压成 JSON、材料每轮重发、查档结果被截断等问题累积多轮无人发现，2026-11-06 第一次抓调用才全部露出（`yang-retest/INPUT-AUDIT.md`、#2009）。

## 关键技术事实
- **领域素材在 `content/`**：新包按 `ming/middle/opening.py` 导入开局数据；尚未使用的数据保留，按需另票导入。`content/prompts/scene_agent.md` 是在用提示词素材，其他提示在 `ming/` 内声明。

## LLM 后端（换模型时查，非每回合）
- **工程坑（换 codex/claude 前必改）**：codex 必须 `--skip-git-repo-check` + 并发 `--ephemeral`，干净输出在 stdout（日志在 stderr）；claude 用 `MAX_THINKING_TOKENS`（~10k≈medium）代 gpt 的 reasoning_effort，`claude -p` 默认重思考会拖慢。

## 金手指改动
已从 `content/buildings.json` 移除皇家天佑金矿、大明中央银行和帝国航空。已有存档中的建筑不受影响。

## 规则

- **不考虑老存档向后兼容（owner 2026-12-30 拍）**：游戏尚在早期迭代，严禁为兼容老存档写回退分支或双口径读取，直接按新结构写。
- **`CLAUDE.md` 限 150 行内**：只放红线与文档索引；细则、正反例进 `docs/design-principles.md` 与 ADR，审查清单进 `.claude/rules/` 与 `.cursor/BUGBOT.md`。
- **本仓分支规则**：任何代码工作先开分支，**纯叙事文档可直改 main**。上述金手指建筑移除后，`content/buildings.json` 不再享有常驻例外。
- **`probe/tianmu-fiscal` 孤本分支勿删**（#72 squash 后 22 轮评审迭代史只活在该分支）。
- 测试分级见本文件「## 测试分级」。

## 测试分级（#1185，owner 2026-08-13 裁定）

公共前置的共享与隔离遵循 [ADR 0161](docs/adr/0161-shared-test-prefix-built-once.md)。

**本仓测试分级政策真源**：

- **切片轮次** 推荐逐片 implement / fixer 聚焦测试；不以复跑全量 suite 为必须复核手段。
- **聚焦测试** 本片触及的测试。
- **家族/批次收尾**＝在**最终待合并状态**执行一次全量 suite。
- **全量跑法**只以 [CI 的 Python pytest 步骤](.github/workflows/ci.yml)为准；聚焦、单条、调试默认串行。CI 另含 Web 构建/类型检查（`tsc` + vite build），不含 Web vitest。

正向口径：切片只跑聚焦；全量在最终待合并状态跑到绿（失败/修复后重跑）

### 报错断言在本仓的落法（规则本身见全局硬规 #13）

#13 禁盯文、保闸类契约的负向案。

## Agent skills

**发票纪律**：父子与依赖关系一律用 GitHub 原生 sub_issues / blocked_by。

### Triage labels

See `docs/agents/triage-labels.md`.

### Domain docs

单语境：根目录 `CONTEXT.md` + `docs/adr/`。 用法见 `docs/agents/domain.md`。
