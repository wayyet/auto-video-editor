# console-cf2d5d005d6a「已就绪未启动」卡住根因分析

> 分析日期：2026-12-07
> 对象 Thread ID：`console-cf2d5d005d6a`
> 现象：任务长期停在「已就绪未启动」（`prepared`），右侧「执行状态：无事件」，执行事件表为空。

---

## 0. 结论摘要（TL;DR）

**创建请求在「落盘登记成功」之后、「spawn `agent_gate drive` 子进程」之前，以 HTTP 503 失败返回；而失败路径没有把数据库主记录从 `prepared` 收敛到 `failed`，于是留下一条「已就绪未启动」的僵尸记录。**

- 决定性证据：服务日志 `logs/monitor_20261206_221451.log` 第 41 行 `POST /api/console/runs HTTP/1.1" 503 Service Unavailable`。
- 现场证据：任务目录里 `operator/` 已完整生成（说明 `_prepare_operator_project` 成功），但**没有 `drive.log`**（说明流程从未走到打开日志文件 / spawn 那一步）。
- 失败点锁定：`start_run` 第 12 步 `_validate_launcher`（mcode 操作员缺少锁定配置 `CONSOLE_AGENT_GATE_MCODE_CONFIG`，默认空 + `REQUIRE_MCODE_LOCK=True` → 抛 503）。
- 代码缺陷：`start_run` 只在**成功**时同步历史库（`_history_sync`），失败时直接抛异常、不收敛主记录，导致 `prepared` 成为「无前进路径、只能删除」的死胡同状态。

---

## 1. 背景与现象

- 用户在创建台提交了「马来西亚吉隆坡武吉免登中甲海上清真寺旅行 Vlog」任务（导入 2 个 MOV，共 82.6 MB）。
- 提交后任务未执行，监控首页历史列表显示该 Thread 状态为 **「已就绪未启动」**（对应调和态 `prepared`）。
- 点进查看模式（`/console?thread_id=console-cf2d5d005d6a`）后：右侧「执行状态：无事件」，执行事件表为空，交付状态 7 项全部「待发生」。

---

## 2. 现场证据（事实，非推测）

### 2.1 文件系统（`outputs/console-cf2d5d005d6a/`）

| 路径 | 状态 | 说明 |
| --- | --- | --- |
| `console_run.json` | 存在 | `status: "prepared"`，`created_at: 2026-12-06T15:42:39+00:00`（北京 23:42:39），无 `error` 字段 |
| `initial_state.json` | 存在 | `prepare_run` 已成功落盘 |
| `inputs/` | 存在 | 2 个 MOV 已落盘（0001.mov 55.2MB / 0002.mov 27.4MB） |
| `drafts/` | 存在 | `prepare_run` 预创建 |
| `operator/` | **完整生成** | `.mcp.json`、`.claude/settings.json`、`AGENTS.md`、`CLAUDE.md`、`mcode.lock.snippet.yaml` 齐全 |
| `drive.log` | **不存在** | 关键：说明从未走到 `start_run` 的「打开日志文件 → spawn」这一步 |

### 2.2 服务日志（`logs/monitor_20261206_221451.log`）

```text
40  GET  /api/console/csrf HTTP/1.1                      200 OK
41  POST /api/console/runs HTTP/1.1                      503 Service Unavailable   ← 创建请求失败
...
52  GET  /api/console/runs?limit=50                      200 OK                   ← 历史列表已能查到该 Thread
53  GET  /api/workflow/runs/console-cf2d5d005d6a/events  200 OK
54  GET  /console?thread_id=console-cf2d5d005d6a         200 OK                   ← 用户进入查看模式
```

- 第 41 行证明创建请求返回了 **503**（而非 202）。
- 第 52–54 行证明 `prepare_run` 已经把主记录写进历史库（否则列表查不到），用户随后进入查看模式。

### 2.3 配置默认值（代码事实）

- `agent_gate/web_controller.py` 的 `start_run` 流程：`pg_check` → `resolve_agent` → `_validate_initial_state` → `_prepare_operator_project`（生成 `operator/`）→ `_validate_launcher` → `_drive_argv` → `open("drive.log","ab")` → `spawn`。
- `config.py`：`CONSOLE_AGENT_GATE_MCODE_CONFIG` 默认 `""`，`CONSOLE_AGENT_GATE_REQUIRE_MCODE_LOCK` 默认 `True`。
- `start_production.ps1` 第 400–404 行：`CONSOLE_LLM_BACKEND` 未设时钉 `mcode-cli`，并映射 `CONSOLE_AGENT_GATE_AGENT=mcode`。**未给 `CONSOLE_AGENT_GATE_MCODE_CONFIG` 设置默认值。**

---

## 3. 状态与执行触发条件之间的矛盾（核心）

这是本次卡住问题的本质，共有三层矛盾：

### 矛盾一：`prepared` 是一个「自相矛盾」的瞬态中间态

- `prepared`（前端标签「已就绪未启动」）的语义 = **前置条件全部满足**（素材落盘、`initial_state` 写入、`console_run.json` 写入、PG 主记录登记），但**执行触发动作从未完成**（没有 `controller.started` 事件、没有 worker 进程）。
- 在正常路径下，`create_run` 是「`prepare_run`（写 `prepared`）→ `start_run`（秒级覆盖为 `starting`）」两步连续执行，`prepared` 只在内存中存活微秒级。
- 它能在数据库里「卡住」，只有一种可能：**`start_run` 在成功之前失败/中断，且没有任何代码把它收敛到终态。**

### 矛盾二：`prepared` 是 `start_run` 的合法前置，却没有任何入口能重新触发它

- `web_controller.py::start_run` 第 349–352 行：`if record.get("status") != "prepared": raise 409` —— 即 `prepared` 是「可启动」的前置状态。
- 但对一条**已存在**的 `prepared` 记录，前端与 API 没有任何「重新启动」路径：
  - `create_run` 会新建一个全新 `thread_id`，不会复用这条记录；
  - `resume_run`（`console_service.py` 1872–1879 行）明确注释「prepared 从未跑过（无 checkpoint）」，非 `waiting_human`/`failed` 一律 409 拒；
  - `attach_run` 要求 `worker_state in (starting, running, waiting_human)`，`prepared` 的 `worker_state` 是 `not_started`，不满足；
  - 前端 `canResumeOrRetry` / `canAttach` 都不含 `prepared`，只有 `canDelete` 含 `prepared`。

**结论：`prepared` 是一条「只能删除、无法续命」的死胡同状态。**

### 矛盾三：UI 状态与可操作性不一致（次要）

- 页面顶部提示「查看模式：已托管任务 … 创建已被禁用」，但左侧「创建并运行工作流」按钮仍可见。
- 代码 `console.html` 第 729 行：`btnCreate.disabled = VIEW_MODE || busy || ...`，即查看模式下按钮**应恒为禁用**。截图中按钮呈「蓝色可点击」外观，需确认是视觉误导（CSS 未灰显）还是 `VIEW_MODE` 标志未生效的前端缺陷。

---

## 4. 根因因果链（完整闭合）

```
1. 用户在创建台提交 → POST /api/console/runs
2. api_console.py::create_run
   ├─ prepare_run 成功
   │    ├─ 落盘素材 / initial_state / console_run.json(status="prepared")
   │    ├─ 登记 PG 主记录 status="prepared"        ← 第十一期 fail-closed 设计
   │    └─ 预创建 drafts/、生成 operator/           ← 现场 operator/ 完整 = 走到过 init_project
   └─ start_run(result["task_dir"], agent=mcode)
        ├─ pg_check ✓ / resolve_agent → "mcode" ✓
        ├─ _validate_initial_state ✓
        ├─ _prepare_operator_project ✓              ← operator/ 已生成
        ├─ _validate_launcher ✗
        │    └─ _launcher_kwargs: agent=="mcode"
        │         ├─ mcode_config = "" (未配置)
        │         ├─ require_mcode_lock = True (默认)
        │         └─ raise GateControlError("MCode 操作员缺少锁定配置：请设置
        │             CONSOLE_AGENT_GATE_MCODE_CONFIG", status_code=503)
        └─ 抛 ConsoleLaunchError(503)
3. create_run 把异常映射为 HTTP 503            ← 日志第 41 行证实
4. 无任何代码收敛 PG 主记录                     ← start_run 只在成功时 _history_sync
5. 主记录永久停在 status="prepared" =「已就绪未启动」
```

> 关于「503 的准确错误文本」：uvicorn access log 只记状态码不记响应体，上面第 2 步的 `GateControlError("MCode 操作员缺少锁定配置…")` 是**由代码推导**的最可能文本（依据：agent=mcode + mcode_config 默认空 + require_mcode_lock 默认 True，且失败点被 operator/ 存在 + drive.log 不存在夹逼在 `_validate_launcher`）。最终文本需以复现时前端收到的 `detail` 或应用层日志为准，见 §7。

---

## 5. 代码缺陷定位：为什么会留下僵尸 `prepared` 记录

这是本次问题「卡住不放行也不报错」的直接原因，属于**工程缺陷**而非配置问题的单一结果：

- `console_service.py::start_run`（686–713 行）：
  ```python
  try:
      record = start_gate_run(...)      # 失败抛 ConsoleLaunchError
  except GateControlError as e:
      raise ConsoleLaunchError(str(e), status_code=e.status_code) from e
  _history_sync(record)                 # ← 只有成功才走到这里
  return record
  ```
- `prepare_run` 已经把 `status="prepared"` 写进 PG 主记录（`register_new_run`）。而 `start_run` 失败时直接向上抛，**既不回滚主记录，也不把主记录标记为 `failed`**。
- 唯一会写 `failed` 的分支在 `web_controller.py::start_run` 的 Popen 失败处（397–399 行），但那只写 `console_run.json` 文件、且发生在 `open("drive.log","ab")` 之后；本次失败早于该处，连文件都没写。
- 结果：主记录与文件记录都停在 `prepared`，前端只能看到「已就绪未启动」，既不能重试也不能恢复。

**修复方向（建议）**：在 `console_service.start_run` 的 `except` 分支里，把主记录收敛为 `failed`（调用 `_history_sync` 或直接 `history_service.sync_status(thread_id, "failed", error=...)`），与「fail-closed、不伪造成功」的既有纪律保持一致。

---

## 6. 最可能的原因排序

| 排序 | 原因 | 证据强度 | 性质 |
| --- | --- | --- | --- |
| 1 | **mcode 操作员缺少锁定配置**（`CONSOLE_AGENT_GATE_MCODE_CONFIG` 未设置，`REQUIRE_MCODE_LOCK=True` → `_validate_launcher` 抛 503） | 高（代码 + 配置默认值 + 现场夹逼定位） | 配置缺失 |
| 2 | mcode / 对应 CLI 可执行文件未安装或路径不可用 | 中（若配置存在但 CLI 缺失，同样在 launcher 环节失败） | 环境缺失 |
| 3 | `_check_postgres` 在 `start_run` 瞬间不可达 | 低（`prepare_run` 刚成功写库，间隔极短） | 环境抖动 |
| 4 | 服务在 `prepare_run` 与 `start_run` 之间重启/崩溃 | 低（两步骤同线程连续执行，窗口极小） | 进程中断 |

---

## 7. 需要确认的关键信息

1. **503 响应体的准确文本**：前端提交瞬间收到的 `detail`（或复现一次抓取），用于与「MCode 操作员缺少锁定配置」这个推导文本对账。
2. **当前运行进程的环境变量**：`CONSOLE_AGENT_GATE_MCODE_CONFIG` 是否为空、`CONSOLE_AGENT_GATE_AGENT` 是否确为 `mcode`（可 `Get-Process -Id 19132` 后读其环境，或直接查 `.env`/启动脚本注入值）。
3. **mcode CLI 是否安装**：`C:\Users\wayyet\.minimax-code\mcode.CMD` 是否存在（`agent_bin.py` 注释里提到的路径）。
4. **PG 主记录字段**：`workflow_history_runs` 中该 `thread_id` 的 `status` / `error` / `created_at`，确认主记录确实停在 `prepared` 且 `error` 为空。
5. **截图按钮视觉状态**：确认「创建并运行工作流」按钮是否真的可点击（`disabled` 属性是否生效），用于判定矛盾三是 UI 缺陷还是仅视觉误导。

---

## 8. 下一步排查 / 处理建议

### 8.1 立即处理（让任务跑起来）

- 这条 `prepared` 记录**无恢复路径，只能删除重建**：在监控首页历史列表对该行执行「删除」（`canDelete` 已对 `prepared` 放行），或后端 `DELETE /api/console/runs/console-cf2d5d005d6a`。
- 补齐配置后重新创建任务：
  - 方案 A（推荐）：设置 `CONSOLE_AGENT_GATE_MCODE_CONFIG` 指向真实的 mcode lock 配置文件；
  - 方案 B：若暂不使用 mcode，改 `CONSOLE_AGENT_GATE_AGENT=claude`（或 `qoder`）并确认对应 CLI 可用；
  - 方案 C：显式 `CONSOLE_AGENT_GATE_REQUIRE_MCODE_LOCK=false`（仅在确知可安全放开锁定时使用）。

### 8.2 修复代码缺陷（防止再次产生僵尸记录）

- 在 `console_service.py::start_run` 的失败分支收敛主记录到 `failed`（带 `error` 文本），与 §5 一致。
- 补回归测试：构造 `start_run` 抛 `GateControlError(503)` 的场景，断言 PG 主记录 `status` 变为 `failed` 而非停留在 `prepared`。

### 8.3 修复 UI 矛盾（次要）

- 查看模式（`VIEW_MODE=true`）下，让「创建并运行工作流」按钮明确灰显或隐藏，避免「提示已禁用、按钮却可点」的误导（`console.html` 第 729 行附近）。

---

## 9. 事实 vs 推测对照表

| 结论 | 直接事实 / 推测 |
| --- | --- |
| 任务状态为 `prepared`（「已就绪未启动」） | ✅ 事实：`console_run.json` `status="prepared"` + 截图历史标签 |
| 从未产生任何执行事件 / 从未 spawn worker | ✅ 事实：执行事件表为空 + 右侧「无事件」+ 无 `drive.log` |
| `prepare_run` 已成功 | ✅ 事实：`initial_state.json`、`inputs/`、`operator/`、`console_run.json` 均存在 |
| 创建请求以 503 失败返回 | ✅ 事实：日志第 41 行 `POST /api/console/runs → 503` |
| 失败发生在 `start_run`、且早于 spawn（早于打开 `drive.log`） | ✅ 事实：`operator/` 存在（init_project 已跑）+ `drive.log` 不存在（未到 spawn） |
| 失败点是 `_validate_launcher` | ⚠️ 强推测：由「operator/ 存在 + drive.log 不存在」夹逼到该步，未拿到 503 响应体文本直接确认 |
| 失败原因是「mcode 缺少锁定配置」 | ⚠️ 强推测：由 agent=mcode + `MCODE_CONFIG` 默认空 + `REQUIRE_MCODE_LOCK=True` 推导，需 §7.1 的 503 文本最终确认 |
| 主记录停在 `prepared` 是代码缺陷所致 | ✅ 事实（代码层面）：`start_run` 仅成功时 `_history_sync`，失败不收敛 |
| 「创建并运行」按钮可点击是前端 bug | ⚠️ 推测：需确认 `disabled` 属性实际状态（§7.5） |
