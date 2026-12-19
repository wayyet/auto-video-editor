# MediaCrawler 合并到 auto-video-editor — 开发计划

| 项 | 内容 |
|---|---|
| 文档版本 | v1.2（as-built + §10 统一 venv 变更说明） |
| 编制日期 | 2026-12-19 |
| 文档状态 | **已执行（方案 A，阶段 0–5 完成，阶段 6 验证见文末 as-built 记录）** |
| 执行日期 | 2026-12-19 |
| AVE HEAD（执行前） | `b2deff8b1de7d8f64933beb18b54a15f053002d4` |
| MC HEAD（内嵌基线） | `72bf11f131ae6314441c7f24b615774d715f2d01` |
| 目标项目（Host） | `C:\Users\wayyet\Downloads\开发代码\kuaishou\auto-video-editor`（AVE，main，worktree 有未跟踪 .bak/probe 文件） |
| 源项目（Guest） | `C:\Users\wayyet\Downloads\开发代码\kuaishou\MediaCrawler`（MC，main，HEAD `72bf11f`，worktree 干净） |
| 编制角色 | 高级开发工程师（Senior Developer） |

---

## v1.2 变更说明（2026-12-19，§10 统一 venv）

> **本节为最新口径；正文 §1–§11 中"独立 venv / 单 venv 融合否决 / 依赖互斥"等描述为
> v1.1 当时的历史事实记录，执行细节以本节为准。** 用户于第16期核查 §10 拍板将双
> 虚拟环境合并为统一 venv，原方案 A 的"独立 3.11 venv 运行时隔离"已被取代。

- **原否决理由已消解**：v1.1 §4.3 否决"单 venv 融合"的两大理由是"依赖版本互斥"与
  "Python 3.11 强契约"。本次通过 §10.4 版本收敛逐一解决：fastapi/uvicorn/tenacity/
  requests/opencv 等冲突项统一收敛到 AVE 钉版，opencv 保留 headless 发行版；
  Python 基线统一为 3.13（用户拍板，MC 依赖已在 3.13 逐项验证可安装可导入，
  MC 为子进程软依赖）。§2.2/§3.2/§4.1/§4.3/§11 中的"互斥""不可融合"结论在
  新基线下不再成立。
- **`sys.path` 隔离仍成立**：源码仍以 `vendor/MediaCrawler/` 子目录内嵌，MC 的
  `config/` 目录遮蔽 AVE `config.py` 的机制不变；子进程 cwd=MC 根、`sys.path[0]`
  为脚本目录，`import config` 解析到 MC 的 `config/`。统一解释器只统一"用哪个
  Python"，不混用配置与源码命名空间。
- **落地改动**：`requirements.txt` 并入 MC 依赖（单一真相）；`--python 3.11` 与
  内嵌 venv 重建分支移除；子进程解释器改用 `sys.executable`；新增
  `scripts/install_unified_dependencies.ps1`，旧 `install_mc_dependencies.ps1`
  废弃为兼容转发；`vendor/MediaCrawler/.venv/` 整体移除。

---

## 1. 执行摘要

**核心判断：本次"合并"不应理解为把两套源码平铺进同一目录。** 实测确认 MC 的 `config/` 目录会遮蔽 AVE 的 `config.py`（`import config` 解析到目录包），平铺会立即让 AVE 全部配置读取失效；同时两项目 fastapi/uvicorn/opencv/tenacity 等关键依赖版本互斥，AVE venv 为 Python 3.13、MC 为 3.11 强契约。

**推荐方案：物理内嵌 + 运行时隔离（vendor 子系统）。** 把 MC 源码作为 `vendor/MediaCrawler/` 内嵌进 AVE 单仓库，保留 MC 独立 `.venv`（3.11）与独立依赖清单；AVE 继续以子进程方式调用 MC（这是现有已跑通的架构），仅切换路径默认值与诊断口径。达成"单一仓库可分发 + AVE 功能零回归 + MC 必要能力完整保留"。

**不推荐方案：根目录平铺 / 单 venv 融合** —— 见 §4.2、§4.3 否决理由。

---

## 2. 现状调研结果

### 2.1 目录结构对比

| 维度 | AVE（目标） | MC（源） |
|---|---|---|
| 顶层 Python 包 | `agent_gate/ db/ nodes/ web/ storyline/ storyline_capabilities/ video_edit_capabilities/ assembly_capabilities/ mcp_clients/ login_gate/ monitoring/ vendor/ jianying_sdk/ jy_common/ resource/ templates/ prompts/` | `api/ base/ cache/ cmd_arg/ config/ constant/ database/ libs/ media_downloader/ media_platform/ model/ proxy/ store/ tools/ webui/ test/ tests/ docs/` |
| 顶层 .py 文件 | `config.py graph.py state.py monitor_fastapi.py resume_utils.py probe_*.py _diag_*.py` | `main.py var.py check_login.py web_topic_session.py ks_login_probe.py recv_sms.py` |
| 测试目录 | `tests/`（301 个 .py，含 10 个文件引用 MC） | `test/` + `tests/`（两套） |
| 第三方内嵌 | `vendor/pyJianYingDraft/`、`vendor/transnetv2/`（**已有内嵌先例**） | — |
| 运行时资源 | `outputs/`（8240 文件）、`runtime/ logs/ inputs/ drafts/ out/` | `browser_data/`（**1.4 GB 登录态 Profile**）、`data/`（空）、`webui/`（895 KB） |
| 入口脚本 | `start_production.ps1`（95 KB）、`start_production.sh`、`stop_production.ps1` | `main.py`（CLI）、`api/main.py`（WebUI API，8080） |
| 配置/依赖文件 | `pyproject.toml`、`requirements.txt`、`requirements-local-dev.txt`、`config.toml.local`、`docker/` | `pyproject.toml`、`requirements.txt`、`uv.lock`、`package.json`（仅 docs 构建）、`.python-version`、`.env.example` |

### 2.2 依赖配置对比（★ 为冲突）

| 包 | AVE | MC | 判定 |
|---|---|---|---|
| fastapi | `==0.162.0` | `==0.110.2` | ★ 互斥钉版 |
| uvicorn | `[standard]==0.54.0` | `==0.29.0` | ★ 互斥钉版 |
| opencv | `opencv-python-headless==4.10.0.84` | `opencv-python>=4.11.0.86` | ★ 同包不同发行版，不可共存 |
| tenacity | `==9.1.4` | `==8.2.2` | ★ 互斥钉版 |
| requests | `[socks]==2.34.2` | `==2.32.3` | ★ 互斥钉版 |
| websockets | `==16.1.1` | `>=15.0.1` | 可兼容（AVE 更高） |
| pydantic | `==2.13.5` | `>=2.13.4` | 可兼容 |
| pillow | `==12.3.0` | `>=12.2.0` | 可兼容 |
| httpx | `==0.28.1` | `==0.28.1` | 一致 |
| jieba | `==0.42.1` | `==0.42.1` | 一致 |
| playwright | `>=1.40`（test extra，未装） | `>=1.61.0` | 可兼容（装到 MC venv） |
| MC 独有 | — | aiomysql/redis/aiofiles/wordcloud/matplotlib/parsel/pyexecjs/pandas/aiosqlite/pyhumps/cryptography/alembic/asyncmy/sqlalchemy/motor/openpyxl/python-dotenv/typer/asyncpg/xhshow | 仅进 MC 依赖清单 |
| AVE 禁令 | 明确禁止 torch/torchaudio/moviepy（ADR-001 进程隔离） | 无 | 保持禁令，MC 依赖不得污染主环境 |

### 2.3 入口文件

| 项目 | 入口 | 端口/形态 |
|---|---|---|
| AVE | `monitor_fastapi.py` + `start_production.ps1` / `graph.py` | 7860（监控+创建台，`/`=监控，`/console`=创建台） |
| MC | `main.py`（CLI，`--platform/--type/--keywords/...`）、`api/main.py`（WebUI API）、`webui/`（Vite 前端） | 8080（WebUI，独立可选） |

MC 侧被 AVE 实际调用的是 `main.py`、`check_login.py`、`web_topic_session.py` 三个 CLI 脚本；`api/main.py` 与 `webui/` 属于**附属能力**，非 AVE 主链依赖。

### 2.4 环境变量

| 来源 | 变量族 | 用途 |
|---|---|---|
| AVE | `STORYLINE_WEB_TOPIC_ENGINE`、`STORYLINE_WEB_TOPIC_MC_PROJECT_ROOT`、`MC_MAX_NOTES`、`MC_TIMEOUT`、`MC_CHAIN_TIMEOUT`、`MC_HEADLESS`、`MC_LOGIN_GATE`、`MC_FALLBACK_PLATFORMS`、`POSTGRES_URI` 等 | AVE 进程启动时读模块常量 |
| MC | `.env.example`：`MYSQL_DB_*`、`REDIS_DB_*`、`MONGODB_*`、`POSTGRES_DB_*`、`WANDOU_APP_KEY`、`KDL_*`、`jisu_*` | MC 侧数据库/代理配置（由 MC 自身 dotenv 读取） |
| 冲突点 | `POSTGRES_DB_*`（MC）与 `POSTGRES_URI`（AVE）语义重叠但命名不同；两套 dotenv 若共用根目录会互相污染 | 隔离到各自目录，禁止共用 `.env` |

### 2.5 现有集成链路（必须保持不变）

1. `config.py:198-207`：`STORYLINE_WEB_TOPIC_MC_PROJECT_ROOT` 默认按 `__file__` 推导为**仓库同级** `MediaCrawler`，显式配置优先，错误路径不静默回退。
2. `storyline_capabilities/mediacrawler_client.py`（2051 行）：子进程调用 MC，含登录预检、CDP 锁、NDJSON 会话协议、错误分类等大量加固逻辑；`MC_EXPECTED_REVISION = "09ed1ec6..."`（本地 MC 实际 `72bf11f`，设计上只告警不阻断）。
3. `start_production.ps1:773-847`：启动期 MC 安装诊断（软依赖，只告警不阻断）。
4. `tests/unit/` 中 10 个测试文件直接引用上述模块与配置。

---

## 3. 冲突分析

### 3.1 ★ P0 命名/路径冲突（已实测）

- **实测**：同目录下同时存在 `config.py` 与 `config/__init__.py` 时，`import config` 解析到**目录包**（`IMPORT RESULT: directory-package | from: .../config/__init__.py`）。AVE 的 `import config` 遍布 `graph.py`/`nodes/`/`web/`，一旦平铺 MC 的 `config/` 到根目录，AVE 配置读取全盘失效。
- 其他同名/近名目录：`api/`、`base/`、`cache/`、`database/`（vs AVE `db/`）、`model/`、`constant/`、`proxy/`、`tools/`、`data/`、`test/`、`tests/`（vs AVE `tests/`）。
- 结论：**MC 源码不得平铺到 AVE 根目录**，必须置于独立命名空间下。

### 3.2 ★ P0 依赖冲突
见 §2.2。fastapi/uvicorn/opencv/tenacity/requests 五项互斥，单 venv 无法同时满足。

### 3.3 P1 Python 版本契约
AVE venv = 3.13.17（`pyvenv.cfg` 指向系统 Python313）；MC `.python-version` = 3.11，venv = 3.11.18（uv 管理，指向 `AppData\Roaming\uv\python\cpython-3.11...`）。MC 强契约 3.11，不可降/升到 3.13 了事。

### 3.4 P1 revision 漂移
适配器固定 `09ed1ec6`，本地 MC HEAD `72bf11f`。当前只告警；内嵌后若排除 `.git`，`detect_revision()` 会返回 `unknown`，需同步调整诊断口径（见 §5 阶段 3）。

### 3.5 P1 登录态与资源迁移
MC `browser_data/` 1.4 GB 为专用 Edge/CDP 登录态 Profile，含已登录 Cookie，**不能入库但必须随目录迁移保留**，否则内嵌后需重新扫码。`webui/` 895 KB 可入库。

### 3.6 P2 许可合规
MC 采用 **NON-COMMERCIAL LEARNING LICENSE 1.1**（非商业学习），AVE 为 Internal。内嵌需保留 MC `LICENSE` 与源码头声明，并在 AVE README 注明用途边界；**若 AVE 有商业用途须先取得授权**（列入 §9 待确认）。

---

## 4. 合并策略

### 4.1 方案 A（推荐）：vendor 内嵌 + 独立 venv 运行时隔离

- 把 MC 源码（排除 `.git`、`.venv`、`browser_data/`、`data/`、`__pycache__`、`.pytest_cache`、`.ruff_cache`）复制到 `AVE/vendor/MediaCrawler/`。
- 保留 MC 独立 `.venv`（3.11）与 `pyproject.toml`/`requirements.txt`/`uv.lock`，在 MC 子目录内独立安装依赖。
- AVE 通过 `STORYLINE_WEB_TOPIC_MC_PROJECT_ROOT` 指向 `vendor/MediaCrawler`，继续子进程调用；子进程 `cwd=MC根目录`，`sys.path[0]` 为 MC 根目录，MC 的 `config/` 包与 AVE 根 `config.py` 处于**不同 sys.path 根**，互不遮蔽。
- 优点：AVE 主环境零改动、现有 10 个测试与启动链零回归、单仓库可分发、MC 全部能力保留、符合 `vendor/` 既有先例。
- 缺点：仓库体积增加（源码约几 MB + webui 895 KB），仍为两套 venv（但这是稳定性的代价，且已是现状）。

### 4.2 方案 B（否决）：根目录平铺
P0 命名冲突（§3.1）实测致命；依赖冲突无解；Python 版本契约冲突；违反"保持原有功能稳定"。**直接否决。**

### 4.3 方案 C（备选，不推荐）：完全融合单 venv
把 MC 依赖并入 AVE `requirements.txt` 并统一到 3.13。需解决 opencv-headless vs opencv-python、fastapi/uvicorn/tenacity 互斥，且 MC 依赖 playwright 1.61 会触发 AVE 未装依赖的连锁变更；改动面大、回归风险高，且 MC 上游按 3.11 测试。**仅当用户明确要求"单一 Python 环境"且接受大规模回归测试时再评估。**

### 4.4 方案 A 目标结构

```
auto-video-editor/
├── config.py                      # AVE 配置，保持不变（仅新增默认路径指向 vendor）
├── monitor_fastapi.py / graph.py  # 不变
├── vendor/
│   ├── pyJianYingDraft/           # 既有
│   ├── transnetv2/                # 既有
│   └── MediaCrawler/              # 【新增】完整 MC 源码子系统
│       ├── main.py / check_login.py / web_topic_session.py
│       ├── config/ api/ base/ cache/ database/ media_platform/ ...
│       ├── webui/                 # 保留（可选能力）
│       ├── pyproject.toml / requirements.txt / uv.lock / .python-version
│       ├── LICENSE / README*.md   # 许可与声明必须保留
│       ├── .venv/                 # 【本地，gitignore】3.11 独立环境
│       └── browser_data/          # 【本地，gitignore】1.4G 登录态，迁移保留
```

---

## 5. 实施步骤（方案 A，分阶段）

> 纪律：每阶段"写→验→报"；服务启停一律走 `restart-video-editor` skill 的 6 步流程，不手工起服务；阶段 6 收尾前不执行 `sync-github`。

### 阶段 0 — 基线记录与备份
- 记录 AVE `git status`（现有未跟踪 .bak/probe 文件不动）、`git rev-parse HEAD`、MC HEAD `72bf11f`。
- 备份 `config.py`、`start_production.ps1`、`mediacrawler_client.py` 到 `backups/merge_mc_20261219/`。
- 校验 Docker `edb-postgres16` healthy（否则 unit 测试会假失败）。
- **验收**：备份文件存在且校验通过。

### 阶段 1 — vendor 内嵌源码
- 复制 MC 源码到 `vendor/MediaCrawler/`，排除清单见 §4.1。
- 本地迁移（不入 git）：`browser_data/` 复制到内嵌目录；重建 `.venv`（3.11，`uv sync`）。
- AVE `.gitignore` 增加 `vendor/MediaCrawler/.venv/`、`vendor/MediaCrawler/browser_data/`、`vendor/MediaCrawler/data/`、`vendor/MediaCrawler/__pycache__/` 等。
- **验收**：`git status` 中不出现 `.venv`/`browser_data`；MC 源码文件数完整。

### 阶段 2 — 路径配置切换
- `config.py`：把 `_MC_DEFAULT_PROJECT_ROOT` 改为 `Path(__file__).parent / "vendor" / "MediaCrawler"`（保留显式 env 优先、错误路径不回退语义）。
- `start_production.ps1:797` 诊断默认路径同步改为 `vendor/MediaCrawler`。
- `tests/unit/test_config_mc_project_root.py`、`test_start_production_mc_root.py` 更新断言。
- **验收**：`python -c "import config; print(config.STORYLINE_WEB_TOPIC_MC_PROJECT_ROOT)"` 指向内嵌目录；相关单测全绿。

### 阶段 3 — 适配器与诊断适配
- `mediacrawler_client.py`：`detect_revision()` 在无 `.git` 时返回 `vendor-embedded` 或写入 `MC_REVISION` 常量文件，避免 `unknown` 引发误告警；`MC_EXPECTED_REVISION` 更新为内嵌版本基线 `72bf11f`（或保留告警策略需用户确认）。
- `start_production.ps1` MC 诊断 revision 比对口径同步。
- **验收**：启动诊断输出 `MC 安装预检通过`，不再因 revision 误告警。

### 阶段 4 — 依赖安装脚本
- 新增 `scripts/install_mc_dependencies.ps1`（或 sh）：进入 `vendor/MediaCrawler` 用 `uv sync --python 3.11` 安装；国内源用清华 index（MC pyproject 已配）。
- AVE `README.md` 增加"内嵌 MC 安装"小节；明确主环境不装 MC 依赖。
- **验收**：全新删除 `.venv` 后脚本可重建；`python -c "import config,httpx,playwright"` 在 MC venv 通过（沿用 `_PY_SMOKE_CODE`）。

### 阶段 5 — 环境变量与文档
- 新增 `vendor/MediaCrawler/.env.example`（已有）说明；AVE `.env.example` 增加 `STORYLINE_WEB_TOPIC_MC_PROJECT_ROOT` 注释（默认即内嵌，无需手填）。
- 更新 `docs/integration/` 本计划为 as-built 记录，补合并变更清单。
- **验收**：文档与代码一致，无残留"同级 MediaCrawler"过时描述。

### 阶段 6 — 全量验证
见 §7。

---

## 6. 冲突处理清单

| 冲突 | 处理方式 | 责任阶段 |
|---|---|---|
| `config/` 遮蔽 `config.py` | MC 置于 `vendor/MediaCrawler/`，不进 AVE 根 sys.path | 阶段 1 |
| 同名 `api/ database/ model/ ...` | 同上，命名空间隔离 | 阶段 1 |
| fastapi/uvicorn/opencv/tenacity/requests 互斥 | MC 独立 venv，依赖不并入主环境 | 阶段 1/4 |
| Python 3.13 vs 3.11 | MC venv 固定 3.11（`uv sync --python 3.11`） | 阶段 4 |
| 环境变量两族 | 各自目录独立 `.env`，禁止共用 | 阶段 5 |
| revision 漂移 | 更新期望值或改内嵌标记，消除误告警 | 阶段 3 |
| 1.4G 登录态 | 本地迁移保留，gitignore 排除，不入库 | 阶段 1 |
| 许可合规 | 保留 MC LICENSE 与源码头，README 注明用途边界 | 阶段 1/5 |

---

## 7. 验证计划

1. **安装验证**：删除 MC `.venv` → 执行阶段 4 脚本 → `python -c "import config,httpx,playwright"` 通过；AVE 主 venv `pip check` 无新增 broken。
2. **构建验证**：AVE 无前端构建产物（静态页面在 `web/`）；MC `webui/` 为可选，如启用则 `npm run docs:build` 通过。
3. **启动验证**：按 `restart-video-editor` skill 6 步流程重启，检查 5 项硬指标（7860 监听、`/api/console/runs` 非 503、日志无异常、PID 归属、MC 诊断通过）。
4. **功能回归**：
   - `pytest tests/unit -q`（确认 `edb-postgres16` healthy）；重点 10 个 MC 相关测试文件。
   - MC 子进程冒烟：用现有 `search_notes()` 或 `preflight_install()` 验证内嵌路径下子进程可启动、登录预检可达。
   - 端到端：创建一个走 `storyline_search_web_topic` 的任务，确认 MC 引擎出结果或按设计回退 Bing。
5. **回滚验证**：还原阶段 0 备份的 3 个文件与 env 值后，启动恢复正常。

---

## 8. 风险与回滚

| 风险 | 缓解 |
|---|---|
| 内嵌后 MC 子进程 `cwd` 变化导致相对路径（`STOP_WORDS_FILE`、`FONT_PATH`）失效 | 子进程 cwd 仍为 MC 根目录，相对路径语义不变；阶段 6 冒烟覆盖 |
| 登录态丢失需重新扫码 | 阶段 1 本地迁移 `browser_data/`；烟测登录预检 |
| 仓库体积增大 | 排除 `.venv`/`browser_data`/缓存，仅入库源码+webui |
| 上游 MC 升级 | 内嵌版本固定，升级需重做阶段 1 并核协议版本 |
| 商业用途许可风险 | §9 待确认，未获授权前不得商用 |

**回滚**：阶段 0 备份的 `config.py`/`start_production.ps1`/`mediacrawler_client.py` 直接覆盖还原；删除 `vendor/MediaCrawler/`；env 恢复原值。AVE 主 venv 与 DB 未改动，回滚成本低。

---

## 9. 待用户确认的决策点

1. **合并方式**：确认采用方案 A（vendor 内嵌 + 独立 venv）。若坚持单 venv 融合，需先接受大规模回归（§4.3）。
2. **MC WebUI/API**：是否需要在 AVE 中暴露 MC WebUI（8080）？默认**不暴露**，仅保留代码作为附属能力。
3. **许可**：AVE 是否存在商业用途？若有，需先处理 MC 非商业许可授权。
4. **revision 策略**：内嵌后期望版本固定为 `72bf11f`，还是保留 `09ed1ec6` 并仅告警？

---

## 10. 交付清单（执行完成后）

- [ ] `vendor/MediaCrawler/` 内嵌子系统（源码/配置/资源/许可完整）
- [ ] `config.py` / `start_production.ps1` / `mediacrawler_client.py` 路径与诊断适配
- [ ] `.gitignore` 排除规则 + 依赖安装脚本 + README 说明
- [ ] 相关单测断言更新并通过
- [ ] 服务按 6 步流程重启，5 项硬指标全绿
- [ ] 合并变更清单、冲突处理记录、验证结果报告

---

> 原文（v1.0）基于 2026-12-19 实测调研生成，当时尚未执行。以下内容为 v1.1 as-built 执行记录。

---

## 11. as-built 执行记录（2026-12-19）

> 方案 A（vendor 内嵌 + 独立 venv 运行时隔离）已按阶段 0–5 执行完成，AVE 主 venv / PostgreSQL 未改动。

### 11.1 已实现改动与涉及文件

| 阶段 | 改动 | 文件 |
|---|---|---|
| 0 | 三份关键文件备份 + SHA-256 | `backups/merge_mc_20261219/{config.py,start_production.ps1,mediacrawler_client.py}`（gitignore 排除，不入库） |
| 1 | MC 源码内嵌（203 .py / 373 文件，排除 `.git/.venv/browser_data/data/缓存`） | `vendor/MediaCrawler/**`（新增，入库） |
| 1 | 登录态本地迁移（11260 文件，未入库） | `vendor/MediaCrawler/browser_data/`（gitignore 排除） |
| 1 | 独立 venv 复制（Python 3.11.18，654 MB，未入库） | `vendor/MediaCrawler/.venv/`（gitignore 排除） |
| 1 | gitignore 排除规则 | `.gitignore` |
| 2 | 默认根推导改为 `vendor/MediaCrawler`（env 优先 / 错误不回退语义保留） | `config.py` |
| 2 | 启动诊断 default_root 与告警文案同步 | `start_production.ps1` |
| 2 | **执行中发现的隐藏依赖**：停机 Phase 2.6 的第二套默认路径推导（仓库同级→内嵌），否则 Edge Profile 清理指向旧外置目录 | `stop_production.ps1` |
| 2 | 默认路径断言更新 + 停止脚本路径同源契约测试 | `tests/unit/test_config_mc_project_root.py`、`tests/unit/test_start_production_mc_root.py` |
| 3 | 版本基线 `09ed1ec6` → `72bf11f`；新增 `MC_REVISION_FILE`；`detect_revision()` 无 `.git` 时回退读标记文件 | `storyline_capabilities/mediacrawler_client.py` |
| 3 | 内嵌版本标记文件 | `vendor/MediaCrawler/MC_REVISION`（新增，入库） |
| 3 | revision 诊断口径注释同步 + 2 条新单测 | `start_production.ps1`、`tests/unit/test_mediacrawler_client.py` |
| 4 | 依赖安装/重建脚本 | `scripts/install_mc_dependencies.ps1`（新增，入库） |
| 4 | README 目录结构 + 「2.3b 内嵌 MediaCrawler」小节 | `README.md` |
| 5 | `.env.example` 默认路径说明改为内嵌 | `.env.example` |
| 5 | 本计划 as-built 记录 | 本文档 |

### 11.2 §9 决策点实际取值

1. **合并方式**：采用方案 A（vendor 内嵌 + 独立 venv）。方案 B/C 按文档否决理由未采纳。
2. **MC WebUI/API**：未暴露 8080（按默认）；`api/`、`webui/` 源码随内嵌保留为附属能力，非 AVE 主链依赖。
3. **许可**：保留 MC `LICENSE` 与源码头；用途限定个人非商业学习/研究（config.py 已有 P0-01 门禁）。**AVE 若商用须先取得授权——此项仍需用户确认。**
4. **revision 策略**：内嵌基线固定为 `72bf11f`（`MC_REVISION` 标记文件记录），消除 `unknown` 误告警。

### 11.3 验证结果（阶段 6）

- `config.STORYLINE_WEB_TOPIC_MC_PROJECT_ROOT` → `...\auto-video-editor\vendor\MediaCrawler` ✅
- MC venv（cwd=内嵌根）`import config, httpx, playwright` → OK（httpx 0.28.1）✅；`python --version` 3.11.18 ✅
- git status：`.venv/` 与 `browser_data/` 均被 gitignore（显示 `!!`），源码作为单一未跟踪目录待提交 ✅
- `scripts/install_mc_dependencies.ps1` UTF-8 语法解析通过 ✅
- `preflight_install(内嵌根)` → `ok=True`；`detect_revision` → `72bf11f131ae`、`startswith(EXPECTED)` → `True` ✅
- 启动诊断 payload 复现 → source=default-derived / 四文件齐全 / revision_status=match（应输出「安装预检通过」）✅
- MC 相关 6 个单测文件 166 passed；新增 stop 脚本路径契约测试 passed ✅
- 全量 `pytest tests/unit`（约 1000+ 用例，进度 100%）：唯一失败为
  `test_jianying_draft_publish.py::TestPublishDraft::test_default_tmp_dir_inherits_parent_acl`，
  单独运行同样失败，根因是本机 `icacls` 中文输出解码/ACL 继承在该沙箱上下文不成立
  （与 MC 合并无关的既有环境问题，且失败 traceback 显示旧 OneDrive 路径）。
- `--deselect` 该环境失败用例后重跑：进度 100%、无 FAILED/ERROR 行（全部通过）；
  进程 exit=1 系 pytest 退出时清理临时目录触发 safe-delete bulk guard
  （`SAFE_DELETE_BULK_CONFIRM_REQUIRED`, count=5906）拦截所致，非测试失败。

### 11.4 未覆盖项 / 需用户确认或验证的关键点

- **未执行**服务重启（7860 五指标）——按项目纪律，服务启停需走 `restart-video-editor` skill 6 步流程且 requiring 管理员权限；本次合并未重启线上服务，改动待下次重启生效。
- **未执行** `git commit/push`——按纪律阶段 6 收尾前不 `sync-github`；入库由用户后续决定。
- **未实际删除 `.venv` 后重建验证**——本机 `uv sync` 已知受 safe-delete 批量删除保护拦截（见 AGENTS.md F2）；现有 venv 已复制且冒烟通过，重建脚本已备好但 `-Force` 路径需在无删除守卫终端验证。
- **登录态** `browser_data/` 已全量迁移，但 MC 子进程真机扫码/检索端到端未在本次执行（需真人扫码 + 平台网络）。
- **许可商用授权**待用户确认（§9-3）。
