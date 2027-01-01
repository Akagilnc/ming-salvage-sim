# 残明朱批：崇祯

![残明朱批：崇祯主页](docs/screenshots/home.png)

你是崇祯。

你知道十七年后北京城破，知道煤山那棵树在等你，也知道大明不是死于某一个敌人，而是死于国库空虚、辽东失血、流民四起、党争内耗、官僚敷衍、军队欠饷和一次次“朕已知悉”之后的无力。

但这一次，朕已知悉不能只是四个字。

你可以召见大臣，追问户部银子去了哪里，追问兵部边军为什么又欠饷，追问司礼监宫里谁在递话，追问锦衣卫地方官到底有没有瞒灾。你可以下旨、任免、追责、赈灾、练兵、加税、清丈、议和、开战。大臣会给你建议，也会推诿、隐瞒、站队、阳奉阴违。

你以为自己写下的是圣旨。真正落到地方时，可能已经变成另一件事。

这不是一款“选择 A/B/C”的历史问答游戏，而是一场围绕晚明国家机器的对话式政略模拟：你说什么、信谁、逼谁、放过谁，都会变成下一月的财政、军情、民变和朝局。

这里没有开局送神兵，没有天降忠臣，没有科技树一键升级，也没有一键中兴。你能依靠的只有奏报、大臣嘴里的半真半假、账本上的银子、欠饷的边军、动乱的地方，以及自己的判断：怎么借力打力，怎么拆东墙补西墙，怎么把一句话说成一道能落地的旨。

## 本分支是什么

本仓库基于 [wangwei-ying3/ming-salvage-sim](https://github.com/wangwei-ying3/ming-salvage-sim) 继续开发，方向是一个更重视后果落地与状态可信的晚明皇帝模拟器。

> **AI 负责奏对、推演和人心；引擎负责账本、状态和后果。**

当前仍是实验分支。重写后的游戏只有 `ming/` 一套：前端 → 召对／过月使用者 → 中间层 → 实体与事件账本。旧实现与迁移过程查 git 历史；历史文档不代表当前已迁入的玩法。

## 安装与启动

需要 Python 3.14、Node.js 20+，以及 OpenAI 兼容 API，或本机已登录的 Claude、Codex、Grok、Pi 订阅。Claude 订阅要自己先装 Claude Code 2.1.248 或更新版，游戏不自带。

```bash
git clone https://github.com/Akagilnc/ming-salvage-sim.git Ming_LLM
cd Ming_LLM
python3.14 -m venv .venv
source .venv/bin/activate
python -m pip install -r requirements.txt
python -m ming build-opening
./start.sh
```

`start.sh` 安装 Python 依赖、构建前端、启动本地浏览器入口。可用 `--port 8010` 指定端口，已有前端构建时可加 `--no-build`。手动等价入口：

```bash
(cd web && npm ci && npm run build)
python -m ming.desktop
# 原生桌面窗口：python -m ming.desktop --desktop
# 开发数据目录：python -m ming.desktop --directory /tmp/ming-dev
```

开局模板是独立构建产物，源码运行放在 `~/.ming/opening.sqlite`，不进 git。改了 `content/` 或导入代码后，自己再跑 `python -m ming build-opening`；每跑一次整份重建，成功才原子替换，失败非零退出并保留旧模板。所有启动入口（含 `start.sh`）都不构建；新开局只复制现有模板，没有模板时报错，不留存档。忘记构建会继续使用旧模板，不自动检查。不同 content 可用 `build-opening --content <目录> --output <模板路径>` 构建，再由 `Court.new_game(..., template=<模板路径>)` 复制，不改统一模板。

启动先到主菜单：新开一局、继续（最新存档）、读取存档、设置。每局一个 SQLite 文件，每次落账自动保存，没有存档位或另存。默认存档与模型设置在 `~/.ming/saves/`。

主菜单设置分「主模型」和「过月模型」两套通道，各自可填后端、模型、档位；后端选 OpenAI 兼容 API 时另填接口（OpenAI 官方 Responses，默认；或其他兼容服务的 Chat Completions）、API 地址和 Key。召对及夜里转译走主模型；过月使用者（含外廷议处、办旨、定题、上疏、天下事、京中见闻和密报）整段走过月模型。过月栏没填全就整组沿用主模型，不逐项借值：必须选后端，API 必填模型和地址，Codex 必填模型；API Key 可空。档位留空用宿主默认档，填写则原样透传，不在游戏里校验词。保存设置会重开当前局，新设置立即生效。原生开关及已知缺口见 [事实单](docs/1968-native-effort.md)。网页／桌面设置不从 `.env` 读取；`.env.example` 仅说明命令行开发入口的可选环境变量。订阅通道用本机已有登录，不替用户登录。工具经该通道自己的原生工具或本地 MCP 交付，戏文按该通道的流式输出增量送到界面。Grok、Pi 的进程自然结束，不强杀；Claude 的进程由官方 SDK 管理，输入关闭约 5 秒后仍未退出的由它停掉。关窗正常退出会先等在飞工作，浏览器断线不打断已接受的说话动作。

不改宿主配置，只有两处例外：Codex 刷新令牌时写回 Codex CLI 自己的 `~/.codex/auth.json`（不写 `config.toml`），刷新后 Codex CLI 仍读同一条链；Grok 在载入游戏的项目 MCP 配置时，按其原生 `--trust` 处理项目信任。Grok 仍会读到 `~/.grok` 里用户自己登记的 MCP，以及被关闭兼容扫描后仍列在 `~/.claude.json` 里的服务（那些服务处于关闭状态）。Pi 没有只关掉 `~/.pi/agent/mcp.json` 的开关，本局用 `--tools mcp__court__*` 把声明给模型的工具收窄到这一局的服务；Pi 对超过约 20KB 的 MCP 文本会截断并留下全文临时文件，没有关闭该截断的开关。

## 怎么玩

新开一局，奏疏里先摆着开局三件待裁（局势介绍末尾那三事），批完才能召对、过月。

从御案进入召对，直接说话、宣人、追问或下旨。皇帝吩咐的事由领旨人拟成正式圣旨念出，认可才成旨，没表态即默拒。

退朝后后台转译整夜，实况和旨意落账。按下过月才议处、经办。奏疏匣呈上京中见闻、旨意回音、有司请旨、天下事和候见，写成一件呈一件；请旨的疏到一件批一件，批下即定，全部批完才能再召对或过月。错误提示附本局 `.errors.log` 路径，待重试的动作从原处继续。

重开未收夜的存档会续到最后一轮；已收夜缺转译结果的夜补转，已落不重落。

## 命令行开发入口

构建模板、新开局与对账不调用模型：

```bash
python -m ming build-opening  # 首次运行或改过 content / 导入代码后
python -m ming new --directory saves
python -m ming read --db saves/<新局文件>.sqlite --identity audit
python -m ming read --db saves/<新局文件>.sqlite --identity audit --replay
```

`new` 输出新局路径；继续操作使用该路径。默认读取皇帝材料，`audit` 用于内部对账，`--replay` 从事件重放读取。

除 `build-opening` 外，子命令用同一套两槽旗：`--backend`、`--interface`、`--model`、`--base-url`、`--api-key`、`--effort` 是主模型；加 `month-` 前缀就是过月模型（例如 `--month-backend`、`--month-effort`）。后端选 `api`（OpenAI 兼容 API；`--interface` 选 `responses`＝OpenAI 官方 Responses，默认，或 `chat`＝其他兼容服务的 Chat Completions）、`claude-cli`、`codex`、`grok` 或 `pi`；模型填宿主自己的 id，Pi 的 `provider/id:thinking` 后缀仍原样传入。主模型默认已登录的 Claude 订阅。过月栏后端未选或必填项不全则沿用主模型，规则同网页设置。CLI 不读取网页的 settings.json；两边各自显式配置。旧的 scene/translation 分槽已移除。

例如召对 medium、过月 high：

```bash
python -m ming audience --db saves/<新局文件>.sqlite \
  --backend pi --model openai-codex/gpt-6.1-sol --effort medium \
  --month-backend pi --month-model openai-codex/gpt-6.1-sol --month-effort high
```

stdin/stdout 为逐行 JSON。进入时输出夜 id。案头还有待裁时，进入不会开新夜：新局输出的 `night` 为 `null`，以后各月是上一夜、已散的 id，都不能据此说话。

先看 `state` 的 `desk.closed`：不为 `true`，就从 `petitions` 取奏疏 id 逐疏 `choose`，批完再 `open`，然后才能 `say`；`month` 同理。输入示例：

```json
{"action":"state"}
{"action":"choose","petition":"<奏疏 id>","option":0}
{"action":"open"}
{"action":"say","words":"宣杨嗣昌。"}
{"action":"dismiss"}
{"action":"drain"}
{"action":"month"}
```

`say` 返回原样带标记的戏文及夜状态。`dismiss` 请求收夜；若仍有回话在生成，先完成并落账最后一轮，再记收夜。打字退朝由场景模型调退朝工具走同一路径。收夜后后台转译整夜一次，退朝不等；`open` 续未收夜，或在案头批完后开新夜。`drain` 等在飞回话与所有已收夜的转译；EOF 也先排空再关档，不自动收夜。

夜的 `result` 为 `null`、`translated` 或 `unhandled`，状态只读账本。「接不住」不含字段诊断，调用／传输／代码异常仍抛出。

`month` 立即返回，`month_running` 表示后台仍在执行；`state` 可查看日期、奏折匣 `petitions` 与原始 `month_error`。`choose` 的选项下标从 0 起。`drain`／EOF 等候后台工作。重开后再次过月，只补账本里缺的产物；没有另立进度文件。

单次开发调用也可用：

```bash
python -m ming choose --db saves/<新局文件>.sqlite \
  --petition <奏疏id> --option 0 --backend pi --model openai-codex/gpt-6.1-sol \
  --effort medium --month-backend pi --month-model openai-codex/gpt-6.1-sol --month-effort high
python -m ming month --db saves/<新局文件>.sqlite \
  --backend api --model <模型名> --base-url "$OPENAI_BASE_URL" --api-key "$OPENAI_API_KEY" \
  --month-backend pi --month-model openai-codex/gpt-6.1-sol --month-effort high
```

错误与模型原文写在存档旁的同名 `.errors.log`（Python 标准日志）。API 的 5xx／超时按 #1846 共三次、间隔五秒，429 不自动重试；退朝后转译未成，过月时补跑。声明校验仍由 Pydantic AI 单层回喂；CLI 的不可分类错误保留原文，不猜 HTTP 状态。

## 开发检查

```bash
ruff check --ignore-noqa .
lint-imports
pyright
# 聚焦示例；全量执行时点见 CLAUDE.md「测试分级」
python -m pytest tests/test_web.py -q
(cd web && npm ci && npm run build)
```

CI 命令以 [ci.yml](.github/workflows/ci.yml) 为准。P8、禁正则、禁裸 noqa 和 Python 单文件行数检查覆盖全仓，pyright strict 与分层检查限定游戏包。

### 桌面浏览器冒烟测试

激活上面的 Python 虚拟环境并装好前端依赖后，首次在 `web/` 运行 `npx playwright install chromium`。之后从仓库根目录运行：

```bash
npm --prefix web run e2e
```

脚本构建前端，在临时目录开局，用录制回复离线检查御案、奏疏、过月确认和名册。两种桌面尺寸的全页截图保存在 `web/output/e2e/`。

### 评测（真模型）

```bash
evals/run.sh
```

脚本先同步 Python 与前端依赖，再用真模型在浏览器里走完一条线并按账本判分，约十分钟。需要 `uv`、npm、Google Chrome，并已登录 codex CLI。每次运行都会重建开局模板 `~/.ming/opening.sqlite`。每局的账本、模型调用记录和截图保存在 `evals/runs/`（不进仓库）；没有全绿的局另留存档和回放。

### 读表示范：月历与夜

设计真源见 [ADR 0160](docs/adr/0160-read-tables-by-library-projection.md)。照着新增读法时，沿这条链看：

1. `ming/middle/calendar.py:advance_month`、`ming/middle/night.py:dismiss` 修改聚合并 `commit()`。
2. `ming/ledger/domain.py:Entity` 的 `@event` 方法定义状态变化；`ming/ledger/projection.py:ReadModel` 经库的 runner 写相应读表行及事实，不在使用者里刷新。
3. `Court.calendar()` 只取月历行，`read_night()` 与待转译查询共用 `ming/middle/queries.py` 的夜结果表达式；`Court.products()` 按实体、类型、日期查询。领域条件用 SQLAlchemy `Select` 组合后交给 `Ledger.read()`，人物与账户照此选条件，不向通用读口添加领域模式。
4. `tests/test_read_budget.py` 从 HTTP 入口比较三局无关旧夜不同的 SQL 条数和返回行数；原子性测试也从 HTTP 进入，在外层提交前注入失败，随后由审计 CLI 重开核对。

`--replay` 在临时内存读表上运行同一个库策略，不改原存档。

## 目录与文档

```text
.
├── launcher.py              # 桌面 Web 窗口入口
├── ming/                    # 使用者、中间层、账本与包内服务
├── tests/                   # 游戏契约测试与录制样本
├── content/                 # 开局素材与提示词；未使用的数据保留待迁入
├── web/                     # 网页界面
├── docs/                    # 设定、架构、ADR 与历史开发资料
├── scripts/                 # 构建与素材工具
└── requirements.txt         # Python 依赖
```

- [账本与落账](docs/adr/0159-ledger-entities-events-and-landing.md)
- [召对北极星](docs/AUDIENCE_NORTH_STAR.md)
- [领域词表](CONTEXT.md)
- [开发规则](CLAUDE.md)
- [历史 TODO / TOFIX](TODOS.md)

## 打包发行（桌面包 · 自部署）

群友各自跑实例，LLM 后端在游戏内设置。PyInstaller 冻结后端、前端与 content，pywebview 渲染原生窗口。

```bash
pip install -r requirements.txt -r requirements-release.txt  # Python 3.14 venv
# Windows 打包另装：pip install -r requirements-release-windows.txt

scripts/build_release.sh        # macOS / Linux
scripts\build_release.bat       # Windows

# macOS   → dist/Ming_LLM-macos.zip   → Ming_LLM.app
# Linux   → dist/Ming_LLM-linux.zip   → Ming_LLM + _internal/
# Windows → dist/Ming_LLM-windows.zip → Ming_LLM.exe + _internal\
```

脚本先构建前端，再走 `Ming_LLM.spec`（调用同一构建命令生成开局模板并随包发），最后打 zip。打包版新开局只复制包内模板，不在运行时构建。`web/dist` 被 `.gitignore` 排除，不先 build 会缺前端。spec 在前端未构建、`content/buildings.json` 带金手指或有未提交改动时响亮中止。

解压后启动应用，自动开 webview 原生窗口；`MING_DEBUG=1` 开 devtools。默认数据位置与后端设置见「安装与启动」。

金手指建筑（皇家天佑金矿／大明中央银行／帝国航空）只活在开发工作区，发行包不带。

## 许可与致谢

本仓库继承上游 [wangwei-ying3/ming-salvage-sim](https://github.com/wangwei-ying3/ming-salvage-sim) 的 **GPLv3** 许可。发行包按 GPLv3 附源码指向：<https://github.com/Akagilnc/ming-salvage-sim>。

感谢原项目提供的晚明皇帝模拟器框架、内容基础和玩法方向。本仓库继续探索状态可信、结构化落库和长期跑局稳定性。
