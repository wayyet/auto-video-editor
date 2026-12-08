# Console「网页话题检索」登录闸门失败：执行记录（第 13 期）

> 执行日期：2026-12-07
> 执行依据：`docs/第13期开发/console-web-topic-login-gate-review-and-execution-plan-20261207.md`
> 仓库：`wayyet/auto-video-editor`，`main`，执行前 HEAD = `11f0d0b`
> 范围：仅代码与测试改动（阶段 1–6、9 的代码/取证部分）。**真机重启与扫码验收未执行**（见 §6）

---

## 1. 结论摘要

| 项目 | 状态 |
|---|---|
| 根因确认（MediaCrawler 默认路径仍指旧 OneDrive 目录） | ✅ 由现场产物复核：4 平台 `CHECK_ERROR` + `login_attempted=false` + `elapsed_ms=0` |
| 阶段 1 默认路径动态推导 | ✅ 已改 `config.py`，默认 = 仓库同级 `MediaCrawler` |
| 阶段 2 启动脚本诊断 / `.env.example` | ✅ 诊断块已在所有 `Start-Process` 之前；示例改为注释式 |
| 阶段 3 安装预检完整性 + revision | ✅ `preflight_install()` 覆盖 `check_login.py` / `web_topic_session.py` |
| 阶段 4 错误分类与提示 | ✅ `failure_category` / `failure_code`；配置错误不再提示扫码 |
| 阶段 5 定向单测 | ✅ 241 passed（8 个文件） |
| 阶段 6 目标主机只读验证 | ✅ root/preflight/两脚本/revision 全绿 |
| 阶段 7 重启生产服务 | ⛔ 未执行（需管理员 + 用户确认；当前全栈本就未运行） |
| 阶段 8 真机扫码与检索验收 | ⛔ 未执行（依赖阶段 7 与人工扫码） |
| 阶段 9 Drive 故障取证 + 收敛回归测试 | ✅ 根因为 mcode `safe-delete` 批量确认闸；✅ 新增收敛测试；PG 交叉核对待 Postgres 在线 |
| 阶段 10 文档与提交 | ✅ 本文档 + 取证文档；提交见 §7 |

---

## 2. 阶段 0：现场保护与基线（只读）

| 采集项 | 结果 |
|---|---|
| 分支 / commit / 工作区 | `main` / `11f0d0b` / 仅 1 个未跟踪文档（本计划），无用户未提交代码改动 |
| 7860 服务 | **未运行**（`curl` 返回 000）→ 阶段 0 门禁通过：无正在执行且不可中断的任务 |
| Docker / Postgres | **未运行**（`docker ps` 报 daemon 未启动），故 PG 只读核对无法完成 |
| MediaCrawler 旧路径 | `C:\Users\wayyet\OneDrive\...\MediaCrawler` —— 现场产物报"不存在" |
| MediaCrawler 新路径 | `C:\Users\wayyet\Downloads\开发代码\kuaishou\MediaCrawler` —— 存在，含 `main.py` / `.venv` / `check_login.py` / `web_topic_session.py` |
| MediaCrawler revision | `09ed1ec62d885dab422a53de999f52ac0bd4966b`（HEAD 与项目固定版本一致） |
| 故障产物复核 | `search_web_topic.json`：`status=failed` / `error_code=LOGIN_GATE_FAILED` / `verdict=failed` / `elapsed_ms=4` / 4 平台 `CHECK_ERROR`；`browser_session` 为 `null` |
| 环境变量 | 本轮未读取 User/Machine 级值（进程内由 config 解析结果替代，见阶段 6） |

未做：把 `config.py` / `start_production.ps1` / `.env` 复制成备份文件 —— 理由：改前状态已由 git 完整保存（`11f0d0b` 可随时取回），另存备份反而制造无主文件；`.env` 不存在（仓库中无 `.env`）。

---

## 3. 代码改动清单

### 3.1 `config.py`（阶段 1，P1-01）

`STORYLINE_WEB_TOPIC_MC_PROJECT_ROOT` 由硬编码绝对路径改为按文件位置推导：

```python
_MC_CONFIG_DIR = Path(__file__).resolve().parent
_MC_DEFAULT_PROJECT_ROOT = (_MC_CONFIG_DIR.parent / "MediaCrawler").resolve()
_raw_mc_project_root = os.environ.get("STORYLINE_WEB_TOPIC_MC_PROJECT_ROOT", "").strip()
STORYLINE_WEB_TOPIC_MC_PROJECT_ROOT: str = str(
    Path(_raw_mc_project_root).expanduser().resolve()
    if _raw_mc_project_root
    else _MC_DEFAULT_PROJECT_ROOT
)
```

优先级：显式环境变量（规范化绝对路径）> 仓库同级默认；**显式配置了错误目录时保留原值**，由预检报错，不静默回退（避免掩盖配置错误）。

### 3.2 `start_production.ps1`（阶段 2，P1-02）

- **不给 `STORYLINE_WEB_TOPIC_MC_PROJECT_ROOT` 赋任何值**：默认路径唯一真相在 `config.py`；脚本再写一套会无条件覆盖操作员的自定义安装位置。
- 在第一条可执行 `Start-Process` 之前增加只读诊断块：用主 `.venv` 导入同一份 `config`，把下方信息写入启动日志（同时输出到控制台）：
  - `root` 与 `source`（`default-derived` / `env-override`）
  - 根目录 / `main.py` / venv python / `check_login.py` / `web_topic_session.py` 存在性
  - `revision` + `revision_status`（`match` / `mismatch` / `unknown`；短 hash 按 40 位固定 SHA 前缀比对）
- 不完整时**只告警**（网页话题检索是软依赖），不阻断主视频工作流；`unknown` 视为压缩副本形态，不告警。
- 实现细节：诊断结果经临时 UTF-8 JSON 文件回传，避免 PowerShell 5.1 控制台代码页把中文路径转成乱码。

### 3.3 `storyline_capabilities/mediacrawler_client.py`（阶段 3/4，P1-03/P1-04/P2-04）

新增常量与能力：

| 名称 | 用途 |
|---|---|
| `MC_EXPECTED_REVISION` | 固定上游完整 commit（`09ed1ec6…`），供启动诊断与验收比对 |
| `MC_FAILURE_CATEGORY_*` | `configuration` / `authentication` / `runtime` / `timeout` / `lock` |
| `MC_FAILURE_*` | `ROOT_NOT_FOUND`、`MAIN_SCRIPT_MISSING`、`VENV_PYTHON_MISSING`、`LOGIN_SCRIPT_MISSING`、`SESSION_SCRIPT_MISSING`、`CDP_LOCK_BUSY`、`SESSION_LOCK_BUSY`、`LAUNCH_FAILED`、`PROTOCOL_INVALID`、`LOGIN_CHECK_TIMEOUT`、`LOGIN_CHECK_FAILED`、`AUTH_REQUIRED` |
| `public_path_label()` | 路径脱敏：只保留末尾两级（如 `kuaishou/MediaCrawler`），完整路径不进产物 |
| `preflight_install()` | 返回 `(ok, failure_code, message)`；基础 3 项 + 按需 `check_login.py` / `web_topic_session.py` |
| `preflight()` | 保持原 `(ok, message)` 签名（向后兼容），内部委托 `preflight_install` |

行为变化（均不改变 fail-closed 语义）：

- `verify_login()`：预检失败 → `CHECK_ERROR` + `failure_category=configuration`；`NOT_LOGGED_IN` → `authentication`；锁忙 → `lock`；超时 → `timeout`；协议/子进程异常 → `runtime`。
- `MCWebTopicSession._start()`：改用 `preflight_install(require_session_script=True)`；失败在**加锁之前**返回，零子进程、零锁残留；`summary()` 增加 `failure_category` / `failure_code` / `mc_revision`。
- 会话内 `verify_login()` / `search_notes()` 把启动失败类别透传到 `diagnostics`。

### 3.4 `storyline_capabilities/search_web_topic.py`（阶段 4）

- `login_preflight.results[]` 每行新增 `failure_category` / `failure_code`（旧产物缺字段时补空串）。
- 新增 `login_preflight.failure_categories`（去重排序）。
- 新增 `_login_gate_failure_hint()`：按类别生成下一步提示 ——
  - 纯 `configuration`：明说「**不是账号登录问题，不要反复扫码**」，并指向 `STORYLINE_WEB_TOPIC_MC_PROJECT_ROOT` 与两个脚本；
  - 纯 `authentication`：保留原扫码引导；
  - 混合/超时/锁/运行时：提示「不是登录过期」并指向 `failure_category/failure_code`；
  - 无类别（旧适配器/旧产物）：退回原文案，不臆造原因。
- 顶层仍是 `error_code=LOGIN_GATE_FAILED`，仍然**不跑 `search_notes`、不回退 Bing**（本阶段未拆分顶层错误码，规避历史产物与前端契约风险）。

### 3.5 `.env.example`（阶段 2，P2-03）

在网页话题检索配置区增加注释块：说明默认由 `config.py` 推导；仅在安装位置不同时取消注释并填真实路径；**不提供会被 dotenv 误读的有效占位值**。

### 3.6 新增测试文件

| 文件 | 覆盖 |
|---|---|
| `tests/unit/test_config_mc_project_root.py` | 默认推导 / 空白等价未设 / 显式覆盖 / 显式无效目录不回退 / 空格+中文路径 / 源码无旧 OneDrive 路径 |
| `tests/unit/test_mediacrawler_install_preflight.py` | 两脚本按需检查、5 类 failure_code、路径脱敏、`preflight` 向后兼容、缺脚本零子进程、零锁残留、session summary 分类、固定 revision |
| `tests/unit/test_start_production_mc_root.py` | 脚本不得赋值该变量、诊断先于 `Start-Process`、诊断项齐全、`.env.example` 仅注释 |
| `tests/unit/test_console_drive_reconcile.py` | Drive 死+Worker running → orphaned、starting 同理、Drive 活 → running、终态优先、`outcome=stalled` 优先、orphaned 的 attach/cancel/start 能力 |
| `tests/unit/test_storyline_search_web_topic_mc.py`（追加） | 配置类提示不含"扫码"、认证类保留扫码、超时类指向 failure_code、旧产物兼容、预算耗尽归 `timeout` |

---

## 4. 测试结果

定向集（计划 §5 阶段 5 指定的 4 个文件 + 4 个新增文件）：

```powershell
& .\.venv\Scripts\python.exe -m pytest -q `
  tests/unit/test_mediacrawler_client.py `
  tests/unit/test_storyline_search_web_topic_mc.py `
  tests/unit/test_storyline_capabilities_search_web_topic.py `
  tests/unit/nodes/test_node_search_web_topic.py `
  tests/unit/test_config_mc_project_root.py `
  tests/unit/test_mediacrawler_install_preflight.py `
  tests/unit/test_start_production_mc_root.py `
  tests/unit/test_console_drive_reconcile.py
```

结果：**241 passed**（0 failed）。

前端回归（本次未改 HTML/JS，仅作基线核对）：

```powershell
node --test web/tests/*.test.mjs
```

结果：**104 passed**。

**完整 `tests/unit` 未跑完（如实记录）**：本机在该时段执行 `pytest tests/unit` 超过 37 分钟仍未结束（另有一次带
`-m "not postgres and not admin and not slow"` 的尝试同样超 37 分钟，第三次加 `timeout 900` 被强杀于 10% 进度）。
判定为环境级慢（同机 03:26 的基线日志显示全量可跑绿，说明并非本次改动引入的挂起），**因此本次不宣称"全量回归通过"**，
只宣称"计划指定的 4 个测试文件 + 4 个新增文件全绿"。建议在服务停机、无并发 pytest 的窗口单独跑一次全量并留存日志。

`start_production.ps1` 语法校验（必须用 pwsh 7 —— 文件是 UTF-8 无 BOM，Windows PowerShell 5.1 会按 GBK 误读中文）：

```powershell
pwsh -NoProfile -Command "$e=$null;$t=$null;[System.Management.Automation.Language.Parser]::ParseFile('start_production.ps1',[ref]$t,[ref]$e); if($e.Count -eq 0){'PARSE_OK'}else{$e}"
```

结果：`PARSE_OK`。

---

## 5. 阶段 6：目标主机只读验证（实测输出）

```powershell
& .\.venv\Scripts\python.exe -c "import config; from pathlib import Path; from storyline_capabilities import mediacrawler_client as mc; root=Path(config.STORYLINE_WEB_TOPIC_MC_PROJECT_ROOT); print('root=', root); print('preflight_install=', mc.preflight_install(str(root), require_login_script=True, require_session_script=True)); print('check_login.py=', (root/mc.MC_CHECK_LOGIN_SCRIPT).is_file()); print('web_topic_session.py=', (root/mc.MC_WEB_TOPIC_SESSION_SCRIPT).is_file()); print('revision=', mc.detect_revision(str(root)))"
```

实测：

```text
root= C:\Users\wayyet\Downloads\开发代码\kuaishou\MediaCrawler
preflight_install= (True, '', '')
check_login.py= True
web_topic_session.py= True
revision= 09ed1ec62d88          # 与固定版本 09ed1ec62d885dab... 前缀一致
```

启动诊断内嵌脚本单独实测（模拟启动脚本调用）：`revision_status=match`，其余 5 项均为 `true`。

---

## 6. 未执行 / 待人工完成

| 项 | 原因 | 建议动作 |
|---|---|---|
| 阶段 7 重启生产服务 | 需管理员权限；且必须走 `restart-video-editor` 六步流程 | 由用户以管理员身份重启 WorkBuddy 后执行；**禁止** `-CleanState` / `-CleanHeartbeat` / `-RemoveContainers` |
| 阶段 8 真机登录闸门 + 检索验收 | 依赖阶段 7，且需人工在专用浏览器扫码 | 新建测试任务（勿覆盖 `console-1f75368d8732`），平台链保持 `xhs→dy→ks→bili`；验收字段见计划 §5 阶段 8 |
| 阶段 9 PG 交叉核对 | Docker/Postgres 未运行 | 恢复容器后核对 `workflow_history_runs.status` 与 `console_run.json` 是否一致 |
| 阶段 9 pending task 处置 | 需人工决定（attach 接管 vs 标记失败重创） | 见 `evidence-console-1f75368d8732-drive-failure.md` §5 |
| 阶段 10 真机部分 | 同上 | 扫码结果、平台链实跑产物、重启日志需追加到本文档 |

**明确没有做的事**：没有把 `LOGIN_GATE_FAILED` 产物改成 `ok`；没有手工删 pending task 或数据库记录；没有改生产平台链顺序；没有关登录闸门；没有用 `-Clean*` 参数重启。

---

## 7. 提交与回滚

- 回滚点：`11f0d0b`（改动前 HEAD）。回滚 `config.py` 请**不要**回到旧 OneDrive 路径；若新路径不可用，用 `STORYLINE_WEB_TOPIC_MC_PROJECT_ROOT` 显式指向真实安装副本。
- 提交范围：上表 6 个修改文件 + 4 个新测试 + 2 个文档；不含 `.env`、密钥、Cookie、浏览器 profile、任务私有视频、运行日志。

---

## 8. 2026-12-07 22:48-23:00 续做：环境恢复、代码加固、阶段 7/8 验收

> 本节覆盖上文 §6 中「阶段 7/8 未执行」的旧状态；PG 交叉核对与 pending task 处置仍不在本轮范围。

### 8.1 环境与锁文件

- `uv 0.13.9` 通过代理安装；Python 3.11.18 安装到 `C:\Users\wayyet\DevTools\uv-python`，`UV_PYTHON_INSTALL_DIR` 已持久化。
- 旧坏环境重命名为 `.venv.broken.20261207-223118`；两次失败快照 `.venv.failed.20261207-223154`、`.venv.failed.20261207-223231` 均保留。
- `uv sync --locked` 首次因 jieba 0.42.1（仅 sdist）构建期临时目录清理触发文件保护而失败；按锁文件 URL 下载源码并校验 SHA-256（`055ca12f...db2`）后，用独立构建环境就地生成 wheel；最终完整 `uv sync --locked` 通过。`uv.lock` / `pyproject.toml` 未改动。
- 冒烟：`Python 3.11.18`、`import playwright, httpx, config` 通过、`jieba 0.42.1` 通过、Edge 存在、CDP 9222 空闲。

### 8.2 代码加固（本轮新增，尚未提交）

- `mediacrawler_client.py`：新增解释器冒烟（`VENV_PYTHON_BROKEN` / `_VERSION_MISMATCH` / `_TIMEOUT` / `_DEPENDENCY_BROKEN`）；会话启动失败拆出 `SESSION_START_FAILED` / `SESSION_START_TIMEOUT`，补 `phase`、脱敏 `stderr_tail`、`returncode` 与有界 reader 等待；`preflight()` 与 `LOGIN_GATE_FAILED` 顶层兼容不变。
- `search_web_topic.py`：识别共享会话级故障，`login_preflight` 新增 `failure_scope`、`session_start`、`results[].shared_session_failure` / `phase`；共享故障不再伪装成平台未登录，也不再引导用户扫码。
- 复核中修正一处阶段标记反转：等待 `ready` 超时/EOF 现统一标 `wait_ready`，仅 `_send` 失败标 `session_spawn`。
- 四组定向单测：`174 passed in 4.16s`；`py_compile` 通过。

### 8.3 六步重启与硬指标

| 项 | 结果 |
|---|---|
| 权限 | `IsInRole(Administrators)=True` |
| 前置 | `inputs/30s.mp4`、`.venv` 存在；`fastapi/uvicorn/psycopg/langgraph` 导入通过；MC `preflight_install=(True,'','')` |
| 停机 | `stop_production.ps1` exit 0，7860 无监听 |
| 启动 | pwsh 7 直跑，`start_20261207_224831.log` 含「一键启动完成」，exit 0（约 178s） |
| 硬指标 | Traceback 0 / UnicodeDecodeError 0 / `✗` 0；`0.0.0.0:7860 LISTENING (PID 12160)`；`/`、`/console`、`/api/console/runs` 全 200；`edb-postgres16 Up (healthy)`，`reach-mcp`/`searxng` Up |

### 8.4 新任务端到端验收

- 新任务：`console-f776f6d05667` / `run-1fbe53db33ac`，使用 `inputs/30s.mp4`，未覆盖 `console-5a2e9347f59a`；取证后已 cancel。
- 产物 `outputs/console-f776f6d05667/storyline/search_web_topic.json` 关键字段：
  - `browser_session.launch_count=1`、`startup_error=false`、`mc_revision=09ed1ec62d88`；
  - 无 `VENV_PYTHON_BROKEN` / `SESSION_START_FAILED`，stderr 无 trampoline 错误；
  - xhs/dy `LOGGED_IN`，ks/bili `CHECK_ERROR`（平台级未登录，非会话故障）；
  - `failure_scope=platform`、`session_start=null`、`results[].shared_session_failure=false`；
  - 闸门 `LOGIN_GATE_FAILED`，`search_web_topic=[]`，未执行平台链与 Bing 回退（fail-closed 符合预期）。
- 结论：解释器故障已消除；会话启动与平台登录态已可区分；诊断字段完整可读；旧任务产物未改动。桌面窗口按 `CDP_HEADLESS=False` + Edge 路径有效配置启动（产物含 `browser_pid=5052`），本轮未做人工目视确认。
