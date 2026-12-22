# DevPrompt AI

> 把一句模糊的需求，变成**带行号与token 出处、可被 ripgrep 反向验证**的工程级提示词。

本地运行的提示词工程工具，两种交付形态：**Web**（浏览器访问 8000 端口）与**桌面端**（Windows / macOS / Linux 安装包，独立窗口）。给定一个代码仓库与一句自然语言需求，它会先**检索定位**（符号表 → 候选集 → 全文定位 → 七项事实验证），信息不足时**反问澄清**，最后产出**单套 B 标准方案**；仅在生成异常时回落到 A 档保守模板，不再输出 A/B/C 三套，也不再给推荐标记。两种形态共用同一份业务逻辑与 `~/.devprompt-ai` 数据，可交替使用（宪法 MUST-10 双形态）。

---

## 核心特点

| | |
|---|---|
| **取证优先** | 不编造。候选集硬上限 25 条、仅含符号名与路径不含代码正文；七项事实逐项验证真伪并附证据 |
| **按需追问** | 由「具体未知项」驱动批量反问；**信息充足时不提问**（七项取证全过即丢弃模型给出的问题直接生成），已答项按语义归一化去重、同一话题不再追问；随时可「直接生成」走保守路径 |
| **单套输出** | 默认只产出 B 标准方案；仅生成异常时回落到 A 保守模板，不拼凑多套、不越级 |
| **交付门** | RED / YELLOW / GREEN 三态门禁：结构占位符、锚点与断言逐项对账，未通过必须披露原因 |
| **两种形态** | Web（浏览器）与桌面安装包（Windows / macOS / Linux）共用同一份业务逻辑与数据，可交替使用；桌面端零命令行启动，无需装 ripgrep/ctags |
| **上下文分层** | current / recent / digest / older / memory 五层装配，压缩顺序固定，本轮原句永不裁剪 |
| **过程可见** | 检索与取证的真实命令、命中行数与输出摘要逐条展示（路径与 stderr 均脱敏）；检索失败也会留下一张带 `Exit code` 的失败卡片，不会静默；结束后整组收成一行摘要，可展开回看 |
| **本地优先** | 单进程本地服务，内嵌 PostgreSQL（pg0）存储，密钥只落 0600 文件不进库不进日志 |
| **可验证锚点** | 方案中的路径与行号来自真实取证，可直接 `rg -n` 复核；无证据时不给行号 |

---

## 快速启动

### 前置要求

| 工具 | 版本 | 用途 |
|---|---|---|
| [Python](https://www.python.org/) | ≥ 3.10（推荐 3.13） | 后端运行时 |
| [uv](https://docs.astral.sh/uv/) | 任意 | Python 依赖管理 |
| [Node.js](https://nodejs.org/) | ≥ 20.19 或 ≥ 22.12（Vite 7 引擎要求，实测 24.x 可用） | 前端构建 |
| [pnpm](https://pnpm.io/) | ≥ 10.15（实测 10.33） | 前端依赖管理 |
| [ripgrep](https://github.com/BurntSushi/ripgrep) | 任意 | 代码检索（**必需**） |
| [universal-ctags](https://github.com/universal-ctags/ctags) | 任意 | 符号表构建（**必需**） |
| [electron-builder](https://www.electron.build/) | 26.18.0（desktop devDependency） | **仅打包桌面安装包时需要**（Windows NSIS；随依赖安装，无需单独安装） |

> **不必手工配置 PATH**：项目会依次尝试 ①系统 PATH → ②环境变量
> `DPROMPT_RG_PATH` / `DPROMPT_CTAGS_PATH` → ③WinGet 与编辑器内置工具目录扫描，
> 自动定位这两个可执行文件。找不到时会在启动自检（`GET /api/v1/health`）中报告并给出安装指引。
> 桌面安装包已随附这两个二进制（`resources\tools\`），终端用户无需安装。

> **已验证环境**（2026-10-22，Windows）：uv 0.11.28 · Node v24.14.0 · pnpm 10.33.0 ·
> ripgrep 15.0.0 · Universal Ctags 6.1.0。下文命令均在该环境端到端跑通：
> `uv sync` → `pnpm build` → 启动后 `GET /api/v1/health` 六项检查全绿。

### 三步启动

> 已初始化过的机器（`.venv` 与 `frontend/node_modules` 均已存在）可跳过第 2、3 步，
> 直接进入下方「启动」；`.env` 已配置好模型服务时无需任何额外步骤。

```powershell
# 1. 配置（复制后填入你的模型服务信息）
copy .env.example .env

# 2. 安装依赖（后端 + 前端）
uv sync --frozen --extra dev
cd frontend; pnpm install --frozen-lockfile; cd ..

# 3. 构建前端产物（后端会单端口托管它）
cd frontend; pnpm build; cd ..
```

### 启动

```powershell
# 生产形态：单端口同时提供 API 与前端
uv run devprompt-ai
```

打开 <http://127.0.0.1:8000> 即可使用。

> 也可以 `uv run devprompt-ai --open` 自动打开浏览器，或 `--port 9000` 换端口，
> `--host 0.0.0.0` 供局域网访问。

---

## 开发模式

前后端分离热更新，**需两个终端**：

```powershell
# 终端 1：后端（普通启动；见下方关于 --reload 的说明）
uv run devprompt-ai
```

```powershell
# 终端 2：前端（Vite 热更新，/api 自动代理到 8000）
cd frontend
pnpm dev
```

打开 <http://localhost:5173>。前端 dev server 会把 `/api` 代理到后端 8000 端口。

> ⛔ **Windows 下 `--reload` 已被拒绝**：uvicorn 的热重载会把 asyncio 事件循环切成
> Selector，子进程随之不可用——`rg` / `ctags` / `git` 版本探测抛 `NotImplementedError`
> （启动体检三项变黄）、符号表扫描失效、原生文件夹选择器弹不出来。
> 因此 Windows 上带 `--reload` 启动会直接报错退出（退出码 2）；后端改完手动重启即可，
> 前端热更新交给 Vite。

> ⚠️ 端口必须一致：`main.py` 的 `DEFAULT_PORT` 与 `frontend/vite.config.ts` 的 proxy
> 目标同为 8000，改一侧需同步另一侧（有测试 `test_default_port_matches_vite_dev_proxy` 兜底）。

---

## 桌面端（Windows / macOS / Linux 安装包）

把同一套前端与后端打进一个可安装的桌面应用：安装后从开始菜单、应用菜单或桌面图标双击启动，
独立窗口承载完整界面，无需终端、无需浏览器、无需装 ripgrep/ctags。
业务逻辑与 Web 版**完全同一份**，两边共用 `~/.devprompt-ai` 数据，可交替使用。

桌面形态是**桌面工作台**而非网页套壳：左侧 48px 活动栏（对话 / 历史 / 可观测性 / 设置）
+ 296px 项目会话侧栏 + 宽幅对话区 + 可折叠「运行日志」面板（实时事件流）+ 22px 状态栏。
视觉取 Trae SOLO / Builder 的「背景色块分层 + 发丝描边」，配色与字体基调与 Web 端共用
同一套 token，未新增色值。完整形态说明见 `desktop/README.md`。

### 用户使用

到 [Releases](https://github.com/gyhgyhgyhgyh92/DevPrompt-AI/releases) 下载对应平台的安装包：

| 平台 | 产物 | 安装位置 / 运行方式 |
|---|---|---|
| Windows 10+ (x64) | `DevPromptAI-<version>-win-x64.exe` | 每用户安装到 `%LOCALAPPDATA%` 的 `Programs` 目录，免 UAC |
| macOS 11+ (arm64) | `DevPromptAI-<version>-mac-arm64.dmg` | 拖入「应用程序」后双击运行 |
| Linux (x86_64) | `DevPromptAI-<version>-linux-x86_64.AppImage` | `chmod +x` 后直接运行，无需安装 |

升级：Windows 0.3.0 起桌面端会在启动后检查更新（GitHub 镜像优先，失败回落 GitHub 直连），
弹窗确认后下载并静默覆盖安装；也可继续重跑新安装包手动覆盖。0.2.0 及更早版本没有更新器，
需手动安装 0.3.0 一次，之后才会自动更新。

> 未做代码签名：项目未购买代码签名证书。Windows 首次运行若见 SmartScreen
> 「未知发布商」，点「更多信息 → 仍要运行」；macOS 首次打开需在
> 「系统设置 → 隐私与安全性」中点「仍要打开」。

Web 形态无需安装，见上文「快速启动」；桌面端与 Web 形态共用同一份数据，可交替使用。

### 开发者构建

```bash
# 前置：Node >=22.12 / pnpm >=10.15 / uv
# Electron 二进制经 npmmirror 下载（desktop/.npmrc 已配镜像）

# 一条命令：前端构建 -> 壳编译 -> PyInstaller sidecar -> 检索工具随包 -> 安装包
uv run python desktop/scripts/build-desktop.py
# 产物：desktop/dist/packages/（版本号读 pyproject.toml）

# 只验证打包后的 sidecar 能跑（不等安装包，模拟安装态环境变量）
uv run python desktop/scripts/smoke-sidecar.py
```

> PyInstaller 不能交叉编译，sidecar 必须在各平台本机构建——三平台安装包由
> `.github/workflows/release.yml` 的 matrix 并行产出。macOS 的 `.dmg` 无签名无公证。

架构、开发态跑壳、已知边界（macOS/Linux 无自动更新 / 无代码签名 / 无应用图标）见
`desktop/README.md`；桌面端需求条目 F-905-1~4 见功能清单。

### 开发态跑壳

```powershell
pnpm -C desktop install          # 首次（Electron 二进制经 npmmirror 下载）
pnpm -C frontend build           # 壳开发态直接读仓库 frontend/dist，改前端后需重新 build
pnpm -C desktop start            # tsc 编译 + 起 Electron 窗口
```

### 构建安全

安装包与 sidecar 可执行文件已用腾讯电脑管家逐个扫描，**均报「无风险」，无误报**。
打包规格做了四层防误报处理：one-dir（非 one-file）、禁用 UPX、嵌入版本资源元数据、
console 模式。未做代码签名，故首次运行有 SmartScreen 提示（见上文「用户使用」第 3 步）。

### 发布流程

发版由 [release-please](https://github.com/googleapis/release-please) 接管，从 Conventional Commits 生成 Release PR：

1. **合并 Release PR** —— 它会把版本号同步到 `version.txt`、`pyproject.toml`、
   `desktop/package.json`、`app.py` 与 `openapi.json`，并更新 `CHANGELOG.md`。
2. **合并即打 tag 并建 Release**（形如 `v0.4.0`），触发现有的 `release.yml` 构建三平台安装包；
   `release.yml` 复用同名 Release、挂上产物，并把正文换成本仓库手写的 `release-notes.md`。
3. **`publish-updates` 更新客户端指针** —— 把 `latest.yml`、安装包与 `changelog.json`
   传到 `updates` 预发布 tag，桌面端随后即可读到。

> **必须配置 `RELEASE_PLEASE_TOKEN`**（fine-grained PAT，`contents` + `pull-requests` 写权限）。
> GitHub 规定用 `GITHUB_TOKEN` 推送的 tag 不触发 `push` 事件——不配 PAT 就会出现
> 「Release PR 合并了但没构建」。

`changelog.json` 由 `node scripts/build-changelog.mjs CHANGELOG.md <out.json>` 从 `CHANGELOG.md`
转出，桌面端「设置 → 关于与更新」经现有镜像链读取并展示。提交信息须遵循
`type(scope): subject`（AGENTS.md MUST-21）；release-please 只收录 `feat` / `fix` /
`perf` / `refactor`，其余类型（`docs` / `chore` / `test` / `ci` / `style` / `build`）隐藏。

---

## 首次使用

1. **配置模型**——启动后进「⚙ 设置 → 模型服务」，按供应商配置一次：
   - 选供应商、填 Base URL（如 `https://api.deepseek.com/v1`）与 API Key
     （只写入本地设置文件，0600 权限，不入库不进日志，回显恒脱敏）
   - 点「刷新模型列表」拉取该端点的可用模型，勾选需要的模型并保存
   - 启动页的模型下拉里选择当前生效项，可对该模型微调上下文窗口与思考强度

   也可以直接写进 `.env` 的 `LLM_BASE_URL` / `LLM_API_KEY` / `LLM_MODEL`。

2. **选择项目目录**——启动卡片点「选择文件夹（本地）」，浏览并选定代码仓库根目录。
   桌面端会直接弹 Windows 原生目录对话框；Web 形态需先装一次浏览器扩展
   （`pwsh -File scripts/install_native_picker.ps1`，再在扩展页加载 `browser-extension/`）。

3. **描述需求**——用一句话说明想改什么，例如：
   > 把提交按钮改成 primary-500 主色，并补一个导出 CSV 的次要按钮

4. **回答反问**（如触发）——工具会列出它**具体不确定的项**，逐条回答即可。
   信息足够时直接出结果；想跳过就点「直接生成」（走 A 档保守路径）。

5. **取用结果**——每套方案都有「复制」按钮，C 档还附带可直接 `rg -n` 复核的路径与行号；
   服务端会把本轮结论写入会话历史，供侧边栏回看与多轮追加。

---

## 常用命令

| 命令 | 说明 |
|---|---|
| `uv run devprompt-ai` | 启动服务（单端口托管前端） |
| `.\.venv\Scripts\devprompt-ai.exe` | 同一入口的直接调用形式（uv 托管解释器异常时的兜底） |
| `uv run devprompt-ai --reload` | 源码变更自动重载（**Windows 下被拒绝、退出码 2，见「开发模式」**） |
| `uv run pytest` | 后端测试 |
| `uv run ruff check .` / `uv run ruff format .` | 后端 lint / 格式化 |
| `uv run mypy` | 后端类型检查 |
| `uv run python scripts/check_architecture.py` | 架构约束检查（7 项） |
| `cd frontend && pnpm dev` | 前端 dev server |
| `cd frontend && pnpm test` | 前端测试 |
| `cd frontend && pnpm check:contract` | 契约一致性校验 |
| `uv run python scripts/smoke_provider.py` | 供应商能力冒烟（遍历模型注册表） |
| `uv build` | 产出 wheel |
| `pnpm -C desktop start` | 开发态跑桌面壳（需先 `pnpm -C frontend build`） |
| `uv run python desktop/scripts/build-desktop.py` | 打桌面安装包（前端→壳→tree-sitter 缓存→sidecar→Hindsight 运行时→检索工具→electron-builder NSIS） |
| `uv run python desktop/scripts/smoke-sidecar.py` | 打包后 sidecar 冒烟（模拟安装态环境变量） |
| `uv run python desktop/scripts/accept-hindsight.py` | 打包形态 Hindsight 验收（临时 DATA_DIR，retain/alist/GET/DELETE） |

---

## 配置说明

完整清单见 `.env.example`。最关键的三项：

| 变量 | 必填 | 说明 |
|---|---|---|
| `LLM_BASE_URL` | ✅ | OpenAI 兼容端点，如 `https://api.deepseek.com/v1` |
| `LLM_API_KEY` | ✅ | 模型服务密钥 |
| `LLM_MODEL` | ✅ | 模型标识 |

配置加载优先级：**进程环境变量 > 本地设置（设置中心写入的 `~/.devprompt-ai/settings.json`）> `.env` 文件 > 默认值**。
在设置中心改的配置会覆盖 `.env`，排查「改了 `.env` 没生效」时先看设置中心。

### 数据存放

| 内容 | 位置 |
|---|---|
| 会话（L1）、轮次（turn）、事件与长期记忆 | 内嵌 PostgreSQL（数据目录 `~/.devprompt-ai/pg`，记忆引擎库 `hindsight`） |
| 模型配置与 API Key | `~/.devprompt-ai/settings.json`（0600） |
| 前端外观等本地设置 | 浏览器 localStorage（`devprompt:v1:` 前缀） |

启动时会自动体检数据库：结构缺失自动补建，反序列化失败的行移入 `forge_quarantine` 隔离表（**不删除**，修复报告可在 `/api/v1/health` 查看）；首次启动检测到旧 `devprompt.db` 时自动全量迁移并改名为 `.migrated`。

### 记忆系统

| 层 | 内容 | 存放 |
|---|---|---|
| L1 会话记忆 | 上一轮方案、已确认问答、取证结论 + 代码快照指纹 | 会话快照（`session.data`），跨轮继承，代码一改指纹即判 stale |
| L2 项目记忆 | 目标 / 决策 / 回答偏好 | Hindsight 项目桶（`devprompt-proj-<hash>`） |
| 全局记忆 | 回答风格（跨项目复用） | Hindsight 全局桶（`devprompt-global`） |

- **写入有门禁**：只接受交互会话、可信来源（`owner`/`agent`）、且被反复召回、问法多样的内容；`untrusted` 一律拒绝。
- **巩固**：dreaming 三阶段（去重 → 归纳 → 过门禁写 curated），每 `MEMORY_DREAM_INTERVAL`（默认 10）轮后台跑一次；失败只降级，不影响对话。
- **管理入口**：设置中心 → 记忆，按项目路径查看并逐条失效（标记 `invalidated`，可逆，不物理删除）。
- **端到端验证**：`uv run python scripts/verify_memory_e2e.py`（临时库 + 随机 bank，不碰既有数据）；可选 `--concurrent 4` 追加并发写/可见/并发召回场景（opt-in）。最近一次 `--timeout 180 --concurrent 4` 为 13/13（2026-12-21，见 `eval/evals/report-2026-12-21.md`；历史记录见 `eval/memory/report-2026-12-19-concurrent.md`）。

---

---

## 评测体系（Eval，2026-12-18；2026-12-21 收口）

本地模型回放评测，与可观测性共用一个 `/observability` 页面（新增「评测」页签）：任务集、运行对比、盲标队列、Judge 校准。

### 本地模型（Ollama / 本地回环代理）

评测的真实 LLM **只允许回环端点**，统一复用模型注册表：在「设置 → 模型服务」新增一条本地供应商（`provider=openai_compatible`，Base URL `http://127.0.0.1:11434/v1`，`api_key` 可留空）并勾选模型（本机已验证 `qwen3.5:4b`）。如需更强的云端模型，可在本机回环起一个 OpenAI 兼容代理（例如 `127.0.0.1:18080`）并登记为该供应商，评测策略仍只认回环地址。评测 arm 必须显式给出 `model_id`，非本地/未登记条目会被 `7009` / `7010` 拒绝；Judge 可用 `judge_model_id` 单独指定本地模型，缺省与被测模型相同。

### 评测资产

| 路径 | 内容 |
|---|---|
| `eval/datasets/agent_v1/` | Agent 端到端方案质量（5 仓 × 4 = 20 条，句式取自 `eval/recall`） |
| `eval/datasets/skill_v1/` + `eval/fixtures/skills/{v1,v2}/` | Skill 注入效果（v1 / v2 三臂对比） |
| `eval/datasets/reply_multiturn_v1/` | 纯回答（10 条）与多轮追问（1 个 2 轮场景） |
| `eval/datasets/smoke_v1/` | 单例端到端冒烟 |
| `eval/promptfoo/` | promptfoo 导出配置（`promptfooconfig.yaml` + `tests.jsonl`） |

回放环境（`src/devprompt_ai/evals/replay_env.py`）：固定 `tool.result` / `file.read` / `symbols.scan` 三类证据（`$ROOT` 相对路径 + `call_key` 重算），模型、Prompt、Skill 走指定本地模型；配置指纹记录 `model_id` / `params` / `prompt_digest` / `skill_digest` / `fixture_digest`，两次运行对比直接显示指纹差异、指标 delta 与 case 翻转。

### 判定与校准

规则断言（`domain/eval/assertions.py`）→ 运行验证（真实 `ForgeService.optimize`）→ LLM-as-Judge（rubric：`plan_quality` v2 / `skill_adherence` v2 / `answer_quality` v1，版本化 + pairwise 换序一致性）→ 盲标（提交前不展示自动判定；2026-12-21 本轮经用户授权使用 AI 代理盲标，非人工盲标）→ Cohen's kappa / agreement / precision-recalls 校准（样本 < 20 返回 `insufficient`）。

回放遇到 `ASKING`（模型反问）时，`EvalReplayEnv` 会从问题选项里**随机选答**（多选随机取非空子集；无选项用 `best_guess` 或「已确认」）并调用 `ask_followup` 继续，直到 `DONE` 或达到轮次上限（默认 3；case 可用 `max_auto_answer_rounds` / `auto_answer_seed` 覆盖）；达到上限仍 `ASKING` 时调用 `escape`「直接生成」兜底产出正文，供 Judge 与盲标校准；payload 记录 `auto_answer_rounds` / `auto_answers` / `auto_escaped`。

### 套件实跑与超时

本地小模型生成慢：决策阶段超时由 `LLM_PROBE_TIMEOUT` / `LLM_RANK_TIMEOUT`（默认 30s）控制，生成阶段由 `LLM_GENERATE_TIMEOUT`（默认 120s）控制，`LLM_TIMEOUT` 只覆盖普通结构化调用——只调 `LLM_TIMEOUT` 不够。`scripts/run_eval_suite.py` 会在隔离 pg0（`.tmp/eval-suite/<stamp>/`，不碰 `~/.devprompt-ai`）中顺序执行 skill 三臂 / smoke_v1 / promptfoo eval（agent_v1）并 import / 原生 agent_v1 --judge，写出 `summary.json`（含校准门槛判断）；前置：启动 Ollama（或本地回环代理）并准备本地模型设置文件（如 `.tmp/eval-local-settings.json`）。最新一轮实跑结果（2026-12-21，含 2026-12-22 桌面补完）见 `eval/evals/report-2026-12-21.md`；历史见 `eval/evals/report-2026-12-19.md`。

```powershell
uv run python scripts/run_eval_suite.py --model-id m-qwen --judge-model-id m-qwen
```

> Judge 校准需要同一 run 至少 20 条有效 `pass/fail` 判定 + 盲标；样本不足时脚本只报告门槛未达，不伪造校准结论。2026-12-21 最终校准的标注人为 AI 代理盲标（`ai-proxy`），如作为正式结论引用需注明非人工盲标。

### CLI（examples）

```powershell
# 0) 预检本地模型（用临时设置文件，不碰既有 settings.json）
$env:DEVPROMPT_SETTINGS_FILE = ".tmp/eval-local-settings.json"
uv run python scripts/eval_cli.py preflight --model-id m-qwen
# 1) 发起评测（本地模型 + 可选 Judge）
$env:DATA_DIR = ".tmp/eval-smoke-data"
uv run python scripts/eval_cli.py run --dataset smoke_v1 --model-id m-qwen --judge --judge-model-id m-qwen
# 2) 摄入既有 report / promptfoo 结果 / 校准
uv run python scripts/eval_cli.py ingest-report --path eval/recall/report-2026-11-12.json
uv run python scripts/eval_cli.py export-promptfoo --dataset agent_v1 --model-id qwen3.5:4b
#   npx promptfoo@0.127.0 eval -c eval/promptfoo/promptfooconfig.yaml -o eval/promptfoo/out.json
uv run python scripts/eval_cli.py import-promptfoo --file eval/promptfoo/out.json
uv run python scripts/eval_cli.py calibrate --run-id <run_id>
```

### promptfoo（dev-only）

`frontend/package.json` devDependencies 固定 `promptfoo@0.127.0`（需要 Node `^22.22.2 || ^24.15.0 || >=26`；本机用 nvm 的 `22.22.2`）。Provider 为 `scripts/promptfoo_provider.py`（复用 `EvalReplayEnv`，只走本地模型/本地回环代理）；需设置 `PROMPTFOO_PYTHON` 指向 `.venv` 的 python（promptfoo 默认用 PATH 里的系统 Python，会缺 `pydantic_settings`），本地慢模型建议 `-j 1`；`llm-rubric` 与自建 Judge 共用 `domain/eval/rubrics.py` 同一常量，grader 走 `scripts/promptfoo_judge_provider.py`（`chat_structured` + pydantic 结构化判定，模型优先取 `defaultTest.options.provider.config.judge_model_id`，其次 `EVAL_JUDGE_MODEL_ID`）；验收 fresh 时必须 `--no-cache` 且不设 `PROMPTFOO_CACHE_FILE`；CI 只跑 `promptfoo validate`（离线，不调用模型）。

> 口径边界：LLM-as-Judge 只评本轮方案自身质量与证据引用，不跑真实下游 Agent；下游真实 Agent 效果评测由项目所有者自行开展（与 AGENTS MUST-25 第三段一致）。
> 数据边界：评测输出/任务集存本地 PG（类比 Trace 本地明文例外），报告与导出经 `evals/redact.py` 相对化路径，不写日志。

## 项目结构

```
src/devprompt_ai/
├── main.py            ASGI 入口（console script：devprompt-ai）
├── service.py         ForgeService —— 唯一业务入口
├── state.py           优化流程状态机（9 态）
├── config.py          配置加载
├── domain/            纯领域逻辑（无 I/O）
│   ├── retrieval/     符号表 / 候选检索 / 全文定位 / 事实验证
│   ├── decision/      决策端口 / 事实探针 / 自适应反问
│   ├── generate/      单套生成与 A 档兜底模板
│   ├── delivery/      交付门 / 结构校验 / 锚点核验
│   ├── error_codes.py 集中错误码表
│   └── prompt_guard.py prompt 边界与注入防护
├── harness/           LLM 客户端 / 子进程 / 目录浏览
├── memory/            PostgreSQL/pg0 存储 + 启动自愈 + Hindsight 记忆引擎
└── interfaces/api/    HTTP 薄壳（零业务逻辑）

frontend/src/
├── pages/             OptimizePage（主工作台）/ HistoryPage（历史会话）
├── components/        optimize（对话流 / 反问面板 / 输入卡片）/ settings / history / ui（通用件）
├── stores/            Zustand（optimize / settings / history）
├── hooks/             useSSE（进度流）、其它通用 hooks
├── schemas/           Zod 校验 + 契约生成类型 + 错误码文案表
└── api/               endpoints / client（统一请求与 SSE 帧解析）

desktop/               Electron 桌面壳（Windows / macOS / Linux，2026-10-22）
├── src/main.ts        spawn sidecar / 解析就绪协议 / 建窗 / 单实例 / 退出杀树
├── src/preload.ts     contextBridge：window.devpromptDesktop.pickFolder()
├── pyinstaller/       sidecar 打包规格（one-dir + Windows 版本资源）
├── electron-builder.yml 三目标打包配置（nsis / dmg / AppImage）
└── scripts/           build-desktop / smoke-sidecar（跨平台 Python）
```

架构规范、接口定义与错误码清单见 `DevPrompt-AI-项目架构文档.md`；开发约定见 `AGENTS.md`。

---

## 已知限制

| 限制 | 说明 |
|---|---|
| 未做代码签名与公证 | 项目未购买代码签名证书。Windows 首次运行有 SmartScreen 提示，macOS 首次打开需在「系统设置 → 隐私与安全性」放行；均属信誉警告而非病毒判定 |
| 桌面安装包需按平台构建 | PyInstaller 不能交叉编译，sidecar 必须各平台本机构建；安装包由 `.github/workflows/release.yml` 的 matrix 产出，本地构建只覆盖当前平台 |
| 浏览器扩展仅 Chromium 系 | 原生文件夹选择器依赖 Chromium 系扩展 + native messaging；Firefox 未适配，未装扩展时没有回退入口 |
| 后端改代码需手动重启 | Windows 下 `--reload` 被拒绝（见「开发模式」），其余平台可用 |
| 真实 LLM 评测与桌面打包验证 | 本地模型回放评测已落地（2026-12-18）；2026-12-21 完成 DTMaaS 强模型回放、promptfoo fresh 20/20 与 Judge 校准（AI 代理盲标）；桌面安装包内 Hindsight 已验收通过（2026-12-22：electron-builder 全量构建，构建态/unpacked sidecar 与 unpacked Electron 应用均通过记忆读写删）；下游真实 Agent 效果评测按 MUST-25 第三段不做；W3 排序重跑、真实用户召回质量仍需外部 Key / 数据 |

---

## 常见问题

**Q：提示「找不到 ripgrep / ctags」**
项目会自动扫描 PATH、`DPROMPT_*_PATH` 环境变量与 WinGet/编辑器内置目录，多数情况
开箱即用。仍找不到时安装一个即可（Windows：`winget install BurntSushi.ripgrep.MSVC`
与 `winget install UniversalCtags.Ctags`）；或用环境变量指定完整路径：
```powershell
$env:DPROMPT_RG_PATH = "C:\path\to\rg.exe"
```

**Q：改了 `.env` 但不生效**
检查是否在设置中心改过配置——本地设置优先级高于 `.env`。

**Q：提示「LLM 调用超时」**
调大 `.env` 的 `LLM_TIMEOUT`（默认 60 秒）；B 标准方案输出较长时尤其需要。

**Q：提示「服务商余额或配额不足」**
模型服务账户余额不足，充值后重试。

**Q：检索不到目标组件**
工具会反问确认。也可在需求里直接给出组件名或文件路径，能显著提高一次命中率。

**Q：端口被占用**
`uv run devprompt-ai --port 9000`；若同时改前端 dev proxy，记得同步 `vite.config.ts`。
桌面端不受影响——它用的是内核分配的随机端口，与 Web 版 8000 互不冲突。

**Q：桌面端提示「未找到 sidecar 可执行文件」**
开发态请确认跑过 `uv sync --extra dev`（会生成 `.venv\Scripts\devprompt-ai-desktop.exe`）；
安装包形态下该文件应位于安装目录的 `resources\sidecar\`，缺失说明安装包损坏，重装即可。

**Q：覆盖安装时提示文件被占用**
先关掉正在运行的 DevPrompt AI 窗口再重装。若之前用任务管理器强杀过主进程，
sidecar 可能残留占着数据库，需手动结束 `devprompt-ai-desktop.exe`。

**Q：桌面端窗口一片空白 / 立即报错退出**
多半是模型服务未配置或后端自检失败。可在 Web 形态下打开
<http://127.0.0.1:8000/api/v1/health> 看六项检查（rg/ctags/git/DB/LLM/存储自愈）
哪项不通过；桌面端的同一份检查在窗口内以错误弹窗呈现。

**Q：接口返回 `405 Method Not Allowed`（例如答复反问时）**
说明**正在跑的后端进程是旧版本**，新路由没注册，请求落到单端口托管前端的静态兜底上（StaticFiles 只接受 GET/HEAD）。核验方式：

```powershell
(Invoke-RestMethod http://127.0.0.1:8000/openapi.json).paths.PSObject.Properties.Name
# 最新版本应有 47 条，含 /api/v1/evals/* 10 条与 /api/v1/followup/{flow_id}/stream
```

确认后重启后端即可；前端 Vite dev（5173）不用动。

**Q：`uv run` 报 `无法遍历该路径，因为它包含不受信任的装入点 (os error 448)`**
uv 托管的 Python 安装目录被系统判定为不可遍历（常见于安全软件或目录被移动）。两种绕法：

```powershell
uv run --no-managed-python devprompt-ai        # 改用系统 Python
.\.venv\Scripts\devprompt-ai.exe               # 完全绕过 uv
```

---

## 许可证

[MIT](LICENSE) License — Copyright (c) 2026 DevPrompt AI contributors。
