# 第 15 期启动失败二次诊断 — 修复实施记录

> **日期**：2026-12-14（Asia/Singapore）  
> **依据计划**：`docs/第15期开发/第15期启动失败二次诊断与完整修复执行计划-Python-config预检exit31-20261214-v2.md`  
> **代码基线**：`7d10da71282eb887013bf41ba82680dfaf39a4a9`  
> **实施范围**：`start_production.ps1` + `tests/unit/test_start_production_web_topic_engine.py`（未改 `config.py`，未削弱任何 fail-closed 校验）  
> **状态**：代码修复完成，生产启动验证通过（5 项硬指标全绿）

---

## 1. 根因与修复目标

第一轮修复（commit `7d10da7`）已把 `STORYLINE_WEB_TOPIC_ENGINE` 空串规范化并加入 Python `config` 导入预检，但 2026-12-14 00:27 批次仍在预检处以 exit 31 失败，且日志只有一句退出信息，无法定位具体配置项。

代码级审查确认三个缺陷：

| 编号 | 缺陷 | 后果 |
|---|---|---|
| F-01 | 预检调用处于全局 `$ErrorActionPreference='Stop'` + `$PSNativeCommandUseErrorActionPreference=$true` 之下，Python 非零退出被转成 `NativeCommandExitException` | `catch` 只保留 `$_.Exception.Message`，**Python stderr / traceback 全文丢失** |
| F-02 | `catch` 把退出码写死为 1 | 真实退出码无法区分「配置错误 / 进程未启动 / 协议异常」 |
| F-03 | 用「最后一行以 `{` 开头」宽松匹配 JSON | stdout 一旦出现其他 JSON 行，可能解析错对象；解析失败被静默当作预检失败 |

修复目标：**保留 fail-fast 与 exit 31 外部契约不变**，只把可诊断性补齐。

---

## 2. 代码改动

### 2.1 `start_production.ps1`（+167 / −23 行）

预检块整体重写为「固定 marker 协议 + 局部关闭错误偏好 + 四类错误分类」：

1. **局部偏好隔离**：调用前保存 `$ErrorActionPreference` 与 `$PSNativeCommandUseErrorActionPreference`，预检期间改为 `Continue` / `$false`；`finally` 按「原生偏好 → 错误偏好 → `Pop-Location`」顺序恢复。其余 Phase 的严格模式完全不变。
2. **立即取退出码**：`& $VenvPy -X utf8 -c $configCheckPy 2>&1` 之后紧跟 `$configCheckExit = $LASTEXITCODE`，中间不插入任何原生命令；`-X utf8` 固定中文异常消息编码。
3. **唯一输出标记**：Python 侧固定 `CONFIG_PRECHECK_RESULT:<json>`，PowerShell 按前缀 `StartsWith(..., Ordinal)` 严格解析，删除原「`{` 开头」宽松匹配。
4. **结构化失败信息**：失败 JSON 含 `schema / ok / category / exception_type / message`；traceback 由 Python 写 stderr 并做敏感值脱敏（变量名含 `PASSWORD / SECRET / TOKEN / API_KEY / POSTGRES_URI / DATABASE_URL / DSN / AUTH` 时替换为 `<REDACTED>`；不输出环境全量）。
5. **四类错误分类**（统一 exit 31）：
   - `config_import_failed` — import 抛异常，日志带异常类型、消息、完整 traceback；
   - `process_launch_failed` — 解释器未启动；
   - `protocol_invalid` — marker 缺失/损坏/schema 不符，或 `ok=true` 却非零退出；
   - `engine_mismatch` — PowerShell 解析值与 Python 实际值不一致。
6. **成功路径增加证据日志**：`python_path / cwd / expected_engine / python / config_file / engine / result=passed`。
7. **维持既有不变量**：预检位置仍在所有 `Start-Process` 与 Docker 阶段之前；exit 31 与 venv 缺失 exit 18 不变；预检后到 monitor 启动前不改任何影响 `config.py` 的环境变量。

### 2.2 `tests/unit/test_start_production_web_topic_engine.py`（+237 / −15 行）

- 新增清洁环境构造器 `_clean_config_env()`：剔除宿主继承的 `STORYLINE_* / NODE13_* / ASSEMBLY_* / CONSOLE_* / AGENT_GATE_* / TTS_* / JY_*` 与 `APP_ENV / HISTORY_CATALOG_ENABLED / FINAL_EXPORT_ENABLED / OPENING_HOOK_ENABLED`，保留系统必需变量并默认 `HISTORY_CATALOG_ENABLED=0`，避免测试依赖开发机环境或触碰生产库。
- 新增 `TestPreflightDiagnosticsContract`：11 项静态合同（偏好保存/恢复顺序、`$LASTEXITCODE` 即时捕获、marker 前缀严格解析、四类分类、traceback 与引导日志、脱敏、预检环境 == monitor 环境）。
- 扩展 `TestConfigPyFailClosed`：基础 PY-01~05 + CFG-03~06（`MC_LOGIN_GATE=0`、`MC_TIMEOUT=not-a-number`、`LOGIN_HUMAN_GATE=invalid`、`REACH_ENDPOINT=invalid-url`）+ PY-09（显式空串回退链合法）。
- 原「`& $VenvPy -c`」断言更新为 `-X utf8` 版本。

---

## 3. 验证证据

### 3.1 配置场景子进程矩阵（8/8 通过）

用真实 `.venv` 抽取预检代码片段执行：unset → `mediacrawler`；`bing_html` → 保留；显式空串回退链 → 合法；5 组非法配置 → 全部 exit 31、marker `ok=false`、异常类型 `ValueError`，traceback 含具体变量名与 `config.py` 行号（例如 `STORYLINE_WEB_TOPIC_MC_TIMEOUT` at `config.py:219`）。

### 3.2 隔离子 PowerShell 失败回归（exit 31）

- `logs/start_20261214_012112.log`：`STORYLINE_WEB_TOPIC_MC_LOGIN_GATE=0` → `category=config_import_failed`、`exception_type=ValueError`、完整 traceback、变量名可见。
- `logs/start_20261214_012132.log`：`STORYLINE_WEB_TOPIC_MC_TIMEOUT=not-a-number` → 同上，定位到 `config.py:219`。
- 两次均在 Phase 0.5（Docker）之前退出，**未创建 monitor 子进程**。

### 3.3 测试

| 范围 | 结果 |
|---|---|
| `test_start_production_web_topic_engine.py` | **47 passed** |
| `warmup_profile / llm_backend / check_console_readiness / apply_app_migrations / monitor_lifespan` | **33 passed** |
| `console_resume / console_resume_guard / console_start_retry / preflight`（Postgres healthy 后） | **80 passed** |
| `tests/unit` 全量（Postgres healthy 后） | **无失败**（4m09s，仅少量 skip） |
| PS 5.1 与 PS 7 双版本语法解析 | 均 OK（UTF-8 读取） |

首次 `tests/unit` 全量跑出现 10 条失败：其中 9 条来自 `edb-postgres16` 当时未运行（`Postgres 不可达`，容器 `Exited`），数据库恢复后同批 80 条全绿；另 1 条是测试文件与全量跑并发编辑造成的旧断言产物，单独重跑通过。

### 3.4 生产启动（第 15 期阶段 G）

按项目固定 6 步流程：权限自检 `IsAdmin=True` → 前置素材/venv/依赖 OK → 停机 exit 0 → 受控清理 00:08 批次遗留 monitor（PID 文件 `monitor_pids_20261214_000832.json` 的 `web_pid=20872` 与存活父进程及命令行一致，归属证据完整）→ `start_production.ps1 -WarmupProfile none` exit 0。

`logs/start_20261214_201115.log` 关键行：

```
[20:11:15] [PRECHECK] python_path=...\.venv\Scripts\python.exe
[20:11:15] [PRECHECK] expected_engine=mediacrawler (source=default-unset)
[20:11:16] [PRECHECK] category=ok
[20:11:16] [PRECHECK] result=passed
[20:11:40] 一键启动完成
```

5 项硬指标：

| 指标 | 结果 |
|---|---|
| 最新 `start_*.log` 含「一键启动完成」，无非零 exit | ✅ 第 719 行 |
| 致命扫描 `Traceback` / `UnicodeDecodeError` / `✗` | ✅ 0 / 0 / 0 |
| `netstat :7860` | ✅ `0.0.0.0:7860 LISTENING`（PID 7152） |
| `http://127.0.0.1:7860/` 与 `/console` | ✅ 200 / 200 |
| `edb-postgres16` healthy，`/api/console/runs` | ✅ `Up (healthy)`；`{"ok":true,...}` |

---

## 4. 已知限制与遗留

1. PowerShell `2>&1` 对 stdout/stderr 的合并不保证严格时序，失败日志里 marker 行可能插在 traceback 块中间；异常类型、消息与 traceback 全文均完整保留，可定位，不影响判定。
2. `stop_production.ps1` 取**最新** PID 文件；00:27 批次的 `monitor_pids_20261214_001104.json` 标记 `reused=true` 导致停机时跳过仍在监听的 monitor（归属记录在更早的 `000832` 文件）。本次按归属证据手工清理，**本次启动后未复现**。是否修改停机脚本的 PID 选取策略不在本期授权范围。
3. 未改 `config.py`：白名单、范围校验、fail-fast 语义完全保留；非法配置仍拒绝启动。
4. 计划文档本身为新增未跟踪文件，未纳入本次代码提交。

---

## 5. 交付清单

- [x] F-01/F-02：`start_production.ps1` 预检局部关闭错误偏好，完整保留 stdout/stderr 与真实退出码
- [x] F-03：固定 marker 协议 + 严格前缀解析，删除宽松 `{` 匹配
- [x] P0 F-07：四类错误分类 + 针对性排障提示 + traceback 落 `start_*.log`
- [x] 敏感信息脱敏，不输出环境全量
- [x] 静态合同 + 配置子进程测试扩充（清洁环境）
- [x] 生产启动 5 项硬指标全绿
- [ ] 提交/推送：等待用户确认采用「独立分支 + PR」还是仓库惯例「提交 main 后同步」

**运行方式**：`pwsh -NoProfile -ExecutionPolicy Bypass -File .\start_production.ps1 -WarmupProfile none`（需管理员，pwsh 7）。
