# 阶段 6 验收报告

> 关联计划：`docs/第十一期开发/console_history_prompt_persistence_design_execution_plan.md` §9 阶段 6 / §11
> 验收时间：2026-12-06 21:51（GMT+8）
> 结论：**通过**（代码层全部交付；数据层经调查确认无可恢复来源，不补录）

---

## 1. 交付清单

| 阶段 | 交付项 | 状态 |
|---|---|---|
| 0 | 基线核验 + gap 分析（`stage0_baseline_and_gap_analysis.md`） | ✅ |
| 1 | 数据契约（详情 API 新增 `field_provenance`） | ✅ |
| 2 | 新任务持久化（核验：`prepare_run`→`register_new_run` fail-closed 已在 HEAD 落地） | ✅ 无需改码 |
| 3 | 前端 prompt 缺失语义（`resolveViewPrompt` + placeholder 替换 + 单测） | ✅ |
| 4 | 专项恢复调查（`console-68615b19a105_recovery_investigation.md`） | ✅ 结论：不补录 |
| 5 | 状态/心跳/产物（核验：已落地，无回归） | ✅ 无需改码 |
| 6 | 测试矩阵 + 服务重启 + 端到端验收 | ✅ |

## 2. 代码变更清单

- `web/static/console_view_form.mjs`（新增）：查看模式 prompt 回填纯逻辑 `resolveViewPrompt()` + `PROMPT_MISSING_PLACEHOLDER`。
- `web/tests/console_view_form.test.mjs`（新增）：6 个 Node 用例（真实值回填、兼容优先级、event_only 缺失、空白值、占位不计字数、异常形状降级）。
- `web/console.html`：导入新模块；`applyViewFormState()` 改用 `resolveViewPrompt()`，prompt 缺失时 value 为空 + placeholder 替换为缺失提示。
- `web/history_service.py`：新增 `_field_provenance()` 与来源常量；`get_run_detail()` 的 history 载荷新增 `field_provenance`。
- `tests/unit/test_history_service.py`：新增 `TestFieldProvenance` 6 用例。
- `tests/test_workflow_console_frontend.py`：新增前端 Node 测试的 pytest 包装器。
- 文档 3 份：`stage0_baseline_and_gap_analysis.md`、`console-68615b19a105_recovery_investigation.md`、本报告。

未覆盖/未覆盖用户历史遗留的 6 个未提交改动（artifact 路径与透传修复），这些改动被保留。

## 3. 测试结果

| 测试集 | 结果 |
|---|---|
| 前端 Node 单测 `console_view_form.test.mjs` | 6/6 通过 |
| 前端 pytest 包装 `test_workflow_console_frontend.py` | 4/4 通过 |
| `test_history_service.py`（含新增 provenance 6 例） | 全绿 |
| 本任务相关完整测试集（13 个 unit/integration 文件） | 216 测试点全通过（进度 33%+33%+33%，无 F/E） |
| 全量 `tests/unit/` | 一批 ffmpeg 探测/导出类用例失败，根因 `ffprobe not found on PATH`（环境限制，与本任务改动无依赖；`inputs/30s.mp4` 素材在位） |

## 4. 服务重启（skill 固定 6 步）

| 项 | 结果 |
|---|---|
| 1 权限自检 | `IsInRole('Administrators')=True` |
| 2 前置 | repo/30s.mp4/venv 全 True，venv 导入 OK |
| 3 停机 | exit 0，7860 释放（无 LISTENING） |
| 4 启动 | `start_20261206_215124.log`，30s，exit 0 |
| 5 硬指标 | 一键启动完成 ✅；Traceback 0 / UnicodeDecodeError 0 / ✗ 0；`0.0.0.0:7860 LISTENING (PID 9460)`；`/` 200 ｜ `/console` 200；`edb-postgres16 Up (healthy)`；`/api/console/runs` 返回 `{"ok":true,...}` |
| 6 收尾 | 本报告 + 工作日志 |

入口：本机 `http://127.0.0.1:7860/console`

## 5. 端到端验证详情 API（重启后新代码生效）

`GET /api/console/runs/console-68615b19a105`：

```json
{
  "ok": true,
  "history": {
    "metadata_completeness": "event_only",
    "liveness": "unknown",
    "missing_fields": ["prompt", "initial_state", "videos", "controller"],
    "field_provenance": {
      "prompt": "missing", "initial_state": "missing", "videos": "missing",
      "controller": "missing", "artifacts": "missing"
    }
  }
}
```

- `field_provenance` 五项全 `missing`，如实反映缺失，未伪造历史值。
- 前端静态模块 `/static/console_view_form.mjs` 返回 200，`/console` 页面已引用（计数 1）。

## 6. 已知限制与后续建议

1. **数据不可恢复**：`console-68615b19a105` 原始 prompt 在所有可用来源中均不存在，维持 `event_only`。这是调查结论，非未完成项。
2. **liveness 仍为 unknown**：现有心跳是全局文件与 Agent Gate mailbox，非 per-run PID+进程身份探测（第十一期遗留）；本次未新增 per-run 心跳，属计划 §6.2 的后续增强项，不影响本次「不把 started 当存活证据」的目标。
3. **ffmpeg/ffprobe 环境**：全量单测中依赖 ffprobe 的用例在本沙箱 PATH 下失败；如需全绿，应在运行环境 PATH 中加入 ffmpeg/ffprobe。
4. **灰度/回滚**：本次为本地开发环境的代码+验证闭环，未执行多实例灰度；数据库无 schema 变更（仅新增 API 只读字段），回滚只需还原代码文件并重启。

## 7. 验收标准对照（§11）

- 新任务持久化：✅ 已落地（HEAD 既有）
- 历史任务完整性准确、不伪造：✅ provenance + event_only 如实展示
- 前端 prompt 缺失提示、placeholder 不当历史值、字数只统计 value：✅
- Thread ID / 详情 / 监控一致：✅ 未改动，回归通过
- worker 心跳可观测、事件原文可追溯、状态投影可重建：✅ 既有能力保留
