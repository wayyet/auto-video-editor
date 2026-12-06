# 第 13 期执行记录：prepared 卡住问题修复

> 依据计划：`console-prepared-stuck-review-and-execution-plan.md`
> 取证报告：`evidence-console-cf2d5d005d6a.md`
> 执行日期：2026-12-07

---

## 一、各阶段状态

| 阶段 | 状态 | 结果 |
|---|---|---|
| Phase 0 现场取证 | ✅ 完成 | 根因已确认（非推断）：MCode lock 配置为空 + `REQUIRE_MCODE_LOCK=True` → `_validate_launcher` 抛 503；失败路径不收敛 PG |
| Phase 1 恢复本次任务 | ✅ 完成 | 2026-12-07 01:33 管理员会话执行：lock 配置注入生效，服务 restart 成功，`POST /runs/{tid}/start` 返回 202（attempt `c1bcf3388e1b`），worker 已跑起来 |
| Phase 2 启动失败收敛 | ✅ 完成 | 统一 `mark_start_failed`、带行锁条件更新、阶段/错误码/attempt/retryable 全链路落库 |
| Phase 3 prepared 启动入口 | ✅ 完成 | `POST /api/console/runs/{tid}/start` + 前端「启动任务/重试启动」按钮；VIEW_MODE 创建按钮隐藏 |
| Phase 4 可观测与对账 | ✅ 完成 | 7 类启动阶段事件、详情页展示失败阶段与资格、stale 只读对账 API |
| Phase 5 回归验收 | ✅ 完成 | 核心测试集 + 前端 104 例全绿；全量 3574 例中 20 例 `assembly_capabilities` 因 suite 顺序污染失败，单独运行全通过（基线问题，与本次改动无关） |

---

## 二、根因（已证实）

`POST /api/console/runs` = `prepare_run`（写 PG `prepared`）→ `start_run`。
`start_run` 在 `_validate_launcher` 因 `CONSOLE_AGENT_GATE_MCODE_CONFIG` 为空抛 `GateControlError(503)`；
`console_service.start_run` 只在成功时 `_history_sync`，异常直接透传 → PG/JSON 均停在 `prepared`，
无 error、无 attempt、无事件。四路证据见取证报告。

---

## 三、代码变更清单

### 后端

| 文件 | 变更 |
|---|---|
| `db/history_repository.py` | 新增 `update_history_run_conditional()`：`SELECT … FOR UPDATE` + 状态白名单，防并发覆盖 running/终态 |
| `web/history_service.py` | `sync_status()` 支持 `allowed_statuses`，返回布尔值反映是否真正落库 |
| `web/console_service.py` | 新增 `START_PHASES`、`emit_start_event()`、`mark_start_failed()`、`start_existing_run()`、`stale_start_report()` |
| `agent_gate/web_controller.py` | `start_run()` 全程 phase 追踪；异常统一经 `mark_start_failed`；`capabilities.start` |
| `web/api_console.py` | 新增 `StartBody`、`POST /runs/{tid}/start`、`GET /stale-starts` |
| `monitoring/workflow_events.py` | 新增 7 类启动阶段事件类型（控制器级，不参与状态派生） |

### 前端

| 文件 | 变更 |
|---|---|
| `web/static/workflow_console.mjs` | `canStart()`、`historyActions().start`、`CONSOLE_API_PATHS.startRun` |
| `web/console.html` | 新增「启动任务/重试启动」按钮及处理；启动前失败隐藏 checkpoint 恢复按钮；控制栏展示阶段/错误码/重试资格；VIEW_MODE 下创建按钮隐藏 |

### 配置与运维

| 文件 | 变更 |
|---|---|
| `agent_gate/web_controller.py` | `start_production.ps1` 新增 MCode lock 默认注入（用户目录 `~/.minimax/config.locked.yaml`）+ 脱敏启动日志 |
| `tests/unit/test_console_start_retry.py` | 新增 11 例：失败收敛、幂等、PG 未落库可见、同 Thread 重试、冲突防重、API 202、stale 盘点 |
| `tests/unit/test_console_service_launch.py` | 更新 PG 故障断言为 `failed` + phase/error_code/retryable |
| `web/tests/workflow_console.test.mjs` | `canStart` 与 `historyActions().start` 断言 |

新生成的运行期配置（**不入库**）：`C:\Users\wayyet\.minimax\config.locked.yaml`
（由 `python -m agent_gate mcode-lock --base ~/.minimax/config.yaml --out …` 生成，4805 B，
`agents.default.tools=[]`，provider 保留）。

---

## 四、行为契约

1. `prepared` = 素材与初始状态已持久化、worker 未确认启动；不再承诺启动预检已通过。
2. 任一启动前异常（PG / Agent / 初始状态 / operator / launcher / argv / log / Popen）
   都进入 `failed`，带 `error_phase`、`error_code`、`last_attempt_id`、`retryable`、`failed_at`。
3. PG 是权威状态源；`console_run.json` 是镜像。PG 投影失败时镜像写 `history_sync_failed=true`
   并告警，不回滚也不谎报。
4. 条件更新保证并发下只有一个请求能推进状态；`claimed` / `starting` / `running` 重复 start 返回 409。
5. `resume` 仍是 checkpoint 恢复，`attach` 仍是接管已有 worker，均不作为 prepared 入口。
6. 启动阶段事件不参与历史状态派生（落在 `_LAST_EVENT_STATE` 映射外），状态只信 PG 主记录。

---

## 五、核验结果（2026-12-07 01:27–01:37，管理员会话）

**服务重启（skill 固定 6 步）**

| 项 | 结果 |
|---|---|
| 权限自检 | `IsInRole('Administrators')=True` |
| 停机 | exit 0，`7860` 已释放 |
| 启动 | `logs/start_20261207_013017.log`，169s，exit 0 |
| 端口 | `0.0.0.0:7860 LISTENING` PID 15380 |
| HTTP | `/` 200 ｜ `/console` 200 |
| 致命扫描 | Traceback 0 / UnicodeDecodeError 0 / ✗ 0 |
| 容器 | `edb-postgres16` Up (healthy)、`reach-mcp` Up、`searxng` Up |
| 业务接口 | `/api/console/runs` → `ok:true`，50 条 |
| MCode lock | `Console Gate MCode lock: set(file_exists=True)`（启动日志第 3 行） |

**新入口启动 `console-cf2d5d005d6a`**

- `POST /api/console/runs/console-cf2d5d005d6a/start` → **HTTP 202**，`state=starting`，`attempt_id=c1bcf3388e1b`
- `console_run.json`：`attempts=[{attempt_id:c1bcf3388e1b, mode:start}]`、`gate_settings.mcode_config=~/.minimax/config.locked.yaml`、`require_mcode_lock=true`
- 事件链（PG `workflow_run_events`）：`spawn_succeeded`(pid 12584) → `controller.started`(agent=mcode, attempt=c1bcf3388e1b) → `run.started` → `node.started/succeeded`（`load_media`/`split_shots`/`understand_clips`/`filter_clips`/`group_clips`）
- 进程链：`15380(uvicorn) → 12584(drive) → 5456(drive) → 1724(worker) → 11876(worker 内层)`
- `agent_gate/status.json`：`state=running`，heartbeat 持续刷新；抽帧与 `understanding.json` 已产出
- 详情 API：`state=running`、`worker_state=running`、`next_action=wait`，无 `error_phase`

**核验中发现并修复的缺陷（P1）**

`web/history_service.py::_gate_liveness` 原先取 `pid = status.json.pid or worker.pid`，
而 `token` 来自 `drive_control.json.worker`（绑定外层 Popen 实例）。Windows 下
`agent_gate worker` 会派生同名子进程（实测 1724 → 11876），两者 PID 不同：

- `status.pid=11876` + `worker.token`(属于 1724) → `process_matches=False` → **误报 `dead`**
- 列表载荷实测 `state=running` 但 `liveness=dead`，页面会把正在跑的任务显示成已停止

修复：PID 改为 `worker.pid or status.pid`（与 token 同源），补注释与回归用例
`tests/unit/test_per_run_liveness.py::test_worker_pid_wins_when_status_pid_differs`。
真实任务目录求值由 `dead` → `alive`；`test_per_run_liveness.py` 8 passed，
`test_history_service.py` + `test_workflow_console_frontend.py` 42 passed。

> 注意：该修复需 7860 进程重新加载才在 API/页面生效。重启会连带回收 uvicorn 子进程树
> （drive/worker），即中断当前运行中的任务。

**二次重启与验证（01:40–02:01，用户选择「立刻重启」）**

| 项 | 结果 |
|---|---|
| 停机 | exit 0，但**旧 drive 12584/5456 未被停掉**（Phase 1 只匹配 `agent_gate worker`），01:47 还自动 `run.resumed` 派生了新 worker；手动清理 4 个残留后归零 |
| 启动（第一次） | `start_20261207_014056.log`：冷启 + `select_bgm` 耗时超 10 分钟，被工具超时连带杀掉 |
| 启动（最终） | `start_20261207_015142.log`，**501s exit 0**，48324 B 含「一键启动完成」 |
| 硬指标 | Traceback 0 / UnicodeDecodeError 0 / ✗ 0；`0.0.0.0:7860 LISTENING` PID 6484；`/`、`/console` 200；三容器 Up；`/api/console/runs` ok:true |
| liveness 修复 | 恢复任务后详情与列表均 `liveness=alive`（修复前同场景为 `dead`）→ **已生效** |
| 任务恢复 | `POST /runs/console-cf2d5d005d6a/resume` → 202，`attempt_id=6d9c0490bdf0`；事件 `controller.started → run.resumed → node.retrying → node.started(group_clips)`，从 checkpoint 继续 |

**本次新增问题及修复状态（2026-12-07 02:32–02:45 收口）**

| # | 问题 | 修复 |
|---|---|---|
| 2 | `stop_production.ps1` Phase 1 只匹配 `agent_gate worker`，**不杀 `agent_gate drive`**；残留 drive 在服务重启后自动 `run.resumed` 派生新 worker，形成双驱动 | ✅ 正则改为 `-m\s+agent_gate\s+(worker|drive)\b`（`\b` 保证不误伤 `agent_gate_driver`）。实测停机日志出现 `kill PID=29908 ... -m agent_gate drive` |
| 3 | 最新事件为 `branch.selected` 时 `_derive_state_from_event` 返回 idle，`resolve_state` 回退主表 status，列表从 running 掉回 starting | ✅ `_LAST_EVENT_STATE` 补 `run.started` / `branch.selected` / `node.succeeded` → running；新增用例 `test_branch_selected_not_fallback_to_starting` |
| 4 | `reconcile_stale_starting` 与 `reconcile_status_projections` **只有实现与单测，生产路径从未调用** → 服务重启后僵尸 `starting` 永不收敛（`console-cf2d5d005d6a` 实测） | ✅ `monitor_fastapi._lifespan` 启动时执行两段对账（镜像收敛 + 主表事件对齐），异常只告警不阻断；`limit=1000`（200 会把最新记录挤出窗口）；新增 `tests/unit/test_monitor_lifespan.py` |

对账实测：手工触发一次即收敛 `console-cf2d5d005d6a`，PG 主表 `status` 由 `starting` → `stalled`，
列表 `state=stalled` / `liveness=dead`；`reconcile_status_projections(limit=1000)` 对齐 7 条历史记录。

**重启验证（最终，02:42–02:46）**：`start_20261207_024258.log`，173s exit 0；致命扫描 0；
`0.0.0.0:7860 LISTENING` PID 26552；`/`、`/console` 200；三容器 Up；`/api/console/runs` ok:true。
回归：`test_monitor_lifespan.py` + `test_history_service.py` + `test_per_run_liveness.py` 52 passed；
控制台相关 `test_console_start_retry.py` / `test_api_console_runs.py` / `test_console_service_launch.py` / 前端契约 100 passed。


---

## 六、待办（原 Phase 1 阻塞已解除）

Phase 1 的四步已于 2026-12-07 01:27–01:37 在管理员会话全部执行完毕（结果见第五节）。
原任务目录与日志备份在 `backups/forensics_console-cf2d5d005d6a_20261207/`，未删除、
未改库、未伪造事件。

剩一项待决策：

1. liveness 修复需要 7860 重新加载才在 API/页面生效；重启会打断 `console-cf2d5d005d6a`
   当前运行（可从 checkpoint 恢复），建议等该任务跑完再重启。

---

## 七、测试结果明细

| 测试集 | 结果 |
|---|---|
| `tests/unit/test_console_start_retry.py`（新增 11 例） | 11 passed |
| `tests/unit/test_console_service_launch.py` | passed（旧断言已按新契约更新） |
| `tests/unit/test_api_console_runs.py` / `test_console_gates_api.py` | passed |
| `tests/unit/test_history_service.py` / `tests/integration/test_console_history_db.py` | passed |
| `tests/unit/monitoring/`（事件协议） | 34 passed（期望集合已含 7 类新事件） |
| `tests/test_workflow_console_frontend.py` + `web/tests/*.test.mjs` | 104 passed |
| 全量 `pytest -q` | 3574 例；20 例 `assembly_capabilities/test_candidate_draft_qc.py` 在全量序中失败，`--lf` 与单独运行均通过 → suite 顺序污染，非本次改动引入 |
| 编译 | `compileall` 全通过；`start_production.ps1` 按 UTF-8 解析语法 OK |
| 预检实测 | 设置 `CONSOLE_AGENT_GATE_MCODE_CONFIG=~/.minimax/config.locked.yaml` 后 `_validate_launcher('mcode', …)` → `VALIDATE OK` |

---

## 八、回滚

- 关闭新入口：移除 `POST /runs/{tid}/start` 路由与前端 `btnStart` 即可，历史数据和诊断字段保留。
- 配置回滚：`start_production.ps1` 删除 MCode lock 默认注入段；`config.locked.yaml` 可直接删除。
- 不回滚、不删除取证备份；不通过删 PG 行或清事件表回滚。
