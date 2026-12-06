# console-cf2d5d005d6a 现场取证报告（Phase 0）

> 取证时间：2026-12-07 00:20 GMT+8
> 对应计划：`console-prepared-stuck-review-and-execution-plan.md` §8 Phase 0
> 仓库 HEAD：`454c936`（工作树含第 12 期未提交改动，见文末）
> 结论等级：**根因已确认**（非强推断）

---

## 1. 结论

任务 `console-cf2d5d005d6a` 的 503 来自 `agent_gate/web_controller.py::_validate_launcher`
→ `_launcher_kwargs()` 的 MCode lock 配置校验：

- 服务端 `CONSOLE_AGENT_GATE_AGENT=mcode`（或等价地由 `CONSOLE_LLM_BACKEND=mcode-cli` 映射得到）；
- `CONSOLE_AGENT_GATE_MCODE_CONFIG` 未配置（空），`CONSOLE_AGENT_GATE_REQUIRE_MCODE_LOCK=True`（默认）；
- 抛 `GateControlError(503, "MCode 操作员缺少锁定配置：请设置 CONSOLE_AGENT_GATE_MCODE_CONFIG")`；
- `web/console_service.py::start_run` 捕获后直接 `raise`，**异常路径不调用 `_history_sync`**；
- PG 主记录因此停留在 `prepared`，无 error、无 attempt、无执行事件，形成僵尸状态。

这一结论由「源码调用链 + 现场文件时间线 + PG 只读查询 + 隔离复现」四路证据闭环，不再依赖
「operator/ 存在 + drive.log 缺失」的反推。

---

## 2. 时间线（统一 UTC+08:00）

| 时间 | 事件 | 证据 |
|---|---|---|
| 22:15:24 | 服务进程 19132 启动，Uvicorn 监听 7860 | `logs/monitor_20261206_221451.log` 1–4 行、启动横幅 |
| 23:42:39.766 | `inputs/0001.mov` (57,877,717 B) 落盘 | 文件 mtime |
| 23:42:39.833 | `inputs/0002.mov` (28,735,673 B) 落盘 | 文件 mtime |
| 23:42:39.866 | `console_run.json`（status=prepared）与 `initial_state.json` 写入 | 文件 mtime |
| 23:42:39.905 | PG 主记录 `workflow_history_runs` 写入，status=prepared | `created_at` / `updated_at` |
| 23:42:40.017 | `operator/.mcp.json` 生成 | 文件 mtime |
| 23:42:40.018 | `operator/AGENTS.md`、`CLAUDE.md`、`mcode.lock.snippet.yaml` 生成 | 文件 mtime |
| 23:42:40.020 | `operator/.claude/settings.json`、`hooks/guard_hook.py` 生成 | 文件 mtime |
| 随后 | `POST /api/console/runs` → **503** | `logs/monitor_20261206_221451.log` 第 41 行 |
| 之后 | 页面可见该 Thread，`GET /api/console/runs/{id}` 200；事件查询为空 | 同一日志 52–78 行 |

`operator/` 的最后写入时间是 23:42:40.020，且目录中 **无 `drive.log`**。源码中
`_prepare_operator_project()` 只在 `web_controller.start_run()` 第 364 行被调用，
而打开 `drive.log` 的 `Popen` 在第 386–395 行。因此失败点被夹逼在
`_validate_launcher()`（第 371 行）或其紧邻的 `_drive_argv()`（第 372 行）——后者只构造
参数列表、不会抛 503。

---

## 3. 四路证据

### 3.1 源码调用链（A 级）

`web/api_console.py::create_run`：

1. 第 374 行 `prepare_run(...)` → 写 PG 主记录 `prepared`；
2. 第 391 行 `start_run(result["task_dir"], agent=...)`；
3. 第 392–393 行捕获 `ConsoleLaunchError` → `HTTPException(status_code=e.status_code, detail=str(e))`。

`web/console_service.py::start_run`（686–713 行）：

- 委托 `agent_gate.web_controller.start_run`；
- **仅成功路径**执行 `_history_sync(record)`（第 712 行）；异常直接透传。

`agent_gate/web_controller.py::start_run`（332–450 行）顺序：

```
pg_check → resolve_agent → _current_gate_settings → _validate_initial_state
→ _prepare_operator_project → _validate_launcher → _drive_argv
→ 打开 drive.log + Popen → 写 starting 记录 → _emit_controller_event("controller.started")
```

`_launcher_kwargs`（195–219 行）：

```python
if agent == "mcode":
    lock_path = str(settings.get("mcode_config") or "").strip()
    if settings.get("require_mcode_lock", True):
        if not lock_path or not Path(lock_path).is_file():
            raise GateControlError(
                "MCode 操作员缺少锁定配置：请设置 CONSOLE_AGENT_GATE_MCODE_CONFIG",
                status_code=503,
            )
```

`_validate_launcher`（222–233 行）只捕获 `(OSError, ValueError)`，`GateControlError` 直接穿透。

### 3.2 配置证据（A 级）

- `config.py` 970–974 行：`CONSOLE_AGENT_GATE_MCODE_CONFIG` 默认 `""`，
  `CONSOLE_AGENT_GATE_REQUIRE_MCODE_LOCK` 默认 `True`。
- `start_production.ps1` 348–378 行：变量名在 `envBackup` 中（仅备份/还原），
  398–406 行只注入 `CONSOLE_LLM_BACKEND=mcode-cli` 并映射出 `CONSOLE_AGENT_GATE_AGENT=mcode`，
  **从未给 `CONSOLE_AGENT_GATE_MCODE_CONFIG` 赋值**。
- `start_20261206_221451.log` 第 1–2 行：注入清单里也没有该变量；
  服务配置接口 `/api/console/config` 返回 `default_agent: "mcode"`。
- 仓库内与当前 shell 均无 `CONSOLE_AGENT_GATE_MCODE_CONFIG` 值；`C:\Users\wayyet\.minimax-code\mcode.CMD`
  存在（CLI 本身不是故障点）。

### 3.3 PG / 事件 / 文件三方一致性（A 级）

只读 SQL 结果：

```
thread_id=console-cf2d5d005d6a
status=prepared | source_status=prepared | controller=agent_gate | agent=(空)
created_at=2026-12-06 15:42:39+00
updated_at=2026-12-06 15:42:39.904709+00
record_json->>'error' = NULL
record_json->>'status' = prepared
```

`workflow_run_events WHERE thread_id='console-cf2d5d005d6a'` → **0 行**。
`outputs/console-cf2d5d005d6a/console_run.json` → `status=prepared`，无 `error`、无 `attempts`、无 `pid`。
三方一致：没有任何启动尝试被记录。

### 3.4 隔离复现（A 级）

在当前工作树 HEAD 上用项目 venv 直接调用校验函数（未改动任何生产数据）：

```
CONFIG agent='' backend='' mcode_config='' require_lock=True
SETTINGS {'mcode_config': None, 'require_mcode_lock': True, ...}
VALIDATE ERROR GateControlError 503 MCode 操作员缺少锁定配置：请设置 CONSOLE_AGENT_GATE_MCODE_CONFIG
```

复现文本与预期 503 detail 完全一致。服务进程比当前 shell 多一项 `agent=mcode`，
但 `mcode_config` 来源相同（脚本不注入），所以结论不变。

---

## 4. 假设核验表

| 原计划假设 | 结论 | 依据 |
|---|---|---|
| 1. MCode lock 配置缺失 | **已确认** | §3.2 + §3.4 + 失败点夹逼 |
| 2. mcode CLI 不存在 | 排除 | `C:\Users\wayyet\.minimax-code\mcode.CMD` 存在；且校验在 CLI 解析前就失败 |
| 3. PG 瞬时不可达 | 排除 | prepare 刚成功写库；`pg_check` 在 operator 生成前，而 operator 已生成 |
| 4. 服务重启打断 | 排除 | 日志显示进程 19132 连续服务至 23:51，无重启 |
| 5. 其他前置校验失败 | 排除 | `_validate_initial_state` 抛 500 而非 503；`_prepare_operator_project` 已成功 |

---

## 5. 备份位置

```
backups/forensics_console-cf2d5d005d6a_20261207/
├── console-cf2d5d005d6a/        # 原任务目录完整副本（含 2 个 MOV、operator/）
├── console_launch_20261206_221451.log
├── monitor_20261206_221451.log
└── start_20261206_221451.log
```

未删除、未移动、未修改原任务目录；未直接 UPDATE/DELETE PG 任何行；未伪造事件。

---

## 6. 遗留与后续

- **Phase 1（恢复本次任务）需要先决定 MCode lock 配置**：仓库与用户目录内未发现可直接使用的
  locked 配置文件（只有 `operator/mcode.lock.snippet.yaml` 片段，不能替代完整 lock）。
  可选方案见计划 §7.3：生成/配置真实 lock（首选）、切换 Agent（需用户同意）、临时关闭强校验（不推荐）。
- **Phase 2/3 是根因修复本体**：无论 Phase 1 选哪种配置方案，都必须补失败收敛与 prepared 启动入口。
- 工作树存在第 12 期未提交改动（`.env.example`、`agent_gate/agent_bin.py`、`start_production.ps1`、
  `web/console_service.py`、`web/history_service.py`、测试等），本次开发在其之上增量修改，不覆盖。
