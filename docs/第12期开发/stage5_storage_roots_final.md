# 阶段 5 遗留项收口报告（2026-12-06）

> 用户决定：权威输出根 = 仓库内 `outputs`，不做 D/E 盘搬迁。
> 本轮目标：把该决定从隐式默认变成显式可追溯配置，并修复收口过程中发现的两个真实 bug。

## 1. 配置显式化

| 文件 | 改动 |
|---|---|
| `start_production.ps1` | 备份数组加入 `CONSOLE_OUTPUTS_ROOT`；注入区无条件钉 `$env:CONSOLE_OUTPUTS_ROOT = Join-Path $RepoRoot 'outputs'`；日志行输出该根；finally 自动还原 |
| `.env.example` | 移除误导性的 `D:\auto-video-editor-data\outputs` 示例，改为仓库内实际路径并说明由启动脚本注入 |

设计要点：用 `$RepoRoot` 动态推导（非硬编码盘符），仓库搬迁时自动跟随；无条件注入覆盖调用方残留的外部路径，避免历史文件错位；与 config.py 默认、导入批次 1/2/3 的 `console_primary` fingerprint 完全一致。

## 2. 收口时发现并修复的两个真实 bug

### Bug A：`_detail_artifacts` 路径少一层任务目录

- 现象：文件 `outputs\console-00dcb13277c7\storyline\load_media.json` 真实存在，但详情返回 `available=False`、`resolved=None`。
- 根因：`workflow_history_artifacts.relative_path` 相对**任务目录**（3085 条中 0 条带 `console-` 前缀），实现却用 `root / relative_path` 拼接，漏掉 `console-<hex>` 层，解析到 `outputs\storyline\...`。
- 修复：`web/history_service.py` 改为 `root / task_relpath / relative_path`，保留 allowlist 与 containment 校验。
- 回归测试：`tests/unit/test_history_service.py::test_detail_artifact_resolved_under_task_dir`（覆盖存在=True / 根失效=False 两态）。

### Bug B：详情 API 未透传 artifacts

- 现象：`console-00dcb13277c7` 的 DB 有 1 条 artifact，但 `GET /api/console/runs/{tid}` 响应没有 `artifacts` 字段；前端 `console.html` 视频列表依赖 `detail.artifacts`，只能走 `record.files` 回退 → 已登记文件永远不显示。
- 根因：`web/console_service.py::get_console_run` 从 `history_service.get_run_detail` 只取了 `record/task_dir/state/initial_state/history`，漏了 `artifacts`。
- 修复：初始化 `artifacts=None`，catalog 分支取 `detail.get("artifacts")`，结果中 `if artifacts is not None: result["artifacts"] = artifacts`。
- 回归测试：`tests/integration/test_console_history_db.py::test_create_registers_history_then_list_from_db` 增加断言（含 `input_video` 存在且 `available=True`）。

注：Bug B 说明原报告的「P0-05 artifact 详情已闭环」在 API 层并未完全成立，本次补齐。

## 3. 验证

| 项 | 结果 |
|---|---|
| pwsh 7 语法检查（start_production.ps1） | PARSE_OK（5.1 的 GBK 误读为假报错） |
| pwsh 7 语法检查（两个 py 文件） | AST_OK |
| 后端测试 | 91 passed（原 90 + 新增 1） |
| 前端测试 | 97 passed |
| 重启 6 步 | IsAdmin=True；前置全绿；stop exit 0 / 7860 释放；start exit 0 |
| 5 项硬指标 | 日志含「一键启动完成」；Traceback/UDE/✗ = 0/0/0；7860 LISTENING PID 16264；`/` 与 `/console` 200；PG healthy + runs ok:true |
| 启动日志根注入 | `CONSOLE_OUTPUTS_ROOT = C:\...\auto-video-editor\outputs` 已记录 |
| 生产详情 API | `has_artifacts=True, count=1, available=1` |

## 4. 遗留项状态

| 遗留项 | 状态 |
|---|---|
| 仓库外持久根 | **已按用户决定关闭**：仓库内 outputs 为权威根，显式注入且动态跟随 |
| artifact 路径解析 | **已修复**（Bug A） |
| 详情 API artifact 透传 | **已修复**（Bug B） |
| per-run heartbeat/liveness 证据 | 保持设计保留项：无 controller 逐任务心跳证据，liveness 维持 unknown，不伪造 |
| 旧设计文档正文 as-built | 文档债，头部已有状态说明；本轮未改正文 |
