# 阶段 1 只读盘点报告

> 生成时间：2026-12-05 21:12 GMT+8
> 性质：只读。未写数据库、未改源文件。
> 详细数据：`reports/history-inventory.json` / `.md`（923 条逐项计划）

## 盘点范围

- 来源根：`console_primary = <仓库>/outputs`（唯一存在的根；文档示例的 `D:\auto-video-editor-data\outputs` 与 `E:\old-auto-video-editor\outputs` 均不存在）
- `--include-db-threads`：已纳入
- 扫描错误：0；来源根解析问题：0

## 来源统计

| 维度 | 分类 | 数量 |
|---|---|---|
| origin | filesystem | 71 |
| origin | database | 852 |
| run_kind | legacy_orphan | 61 |
| run_kind | console | 10 |
| run_kind | workflow_only | 852 |
| metadata_completeness | complete | 10 |
| metadata_completeness | partial | 61 |
| metadata_completeness | workflow_only | 1 |
| metadata_completeness | event_only | 393 |
| metadata_completeness | checkpoint_only | 458 |

文件系统 71 个 `console-*` 目录中，46 个含 artifact，artifact 总数 3085（与库中 `workflow_history_artifacts` 行数一致）。
数据库来源：`threads=858`，其中 `with_events=399`、`with_workflow_run=1`、`with_checkpoints=471`。

## 目标 thread `console-ee51d5297784`

| 字段 | 值 |
|---|---|
| run_kind | `workflow_only` |
| status / source_status | `unknown` / `unknown` |
| metadata_completeness | `event_only` |
| controller / agent | `None` / `None` |
| video_count | 0 |
| storage_root_key / task_relpath | `None` / `None` |
| created_at | 2026-12-04 05:37:28 UTC（来源 `first_event`） |
| `workflow_runs` 记录 | 0 |
| `workflow_run_events` | 1 条：`id=8355`, `controller.started`, attempt=1 |
| 来源证据 | 1 条：`workflow_run_events:console-ee51d5297784` |
| artifacts | 0 |

事件 8355 原始证据：
- `run_id` 在专用列，实际值 **`run-1271784fb15f`**
- payload：`{"summary":{"agent":"qoder","attempt_id":"4ad9bc40c443"}}`
- 原根因分析附件写作 `run-127f184fb15f`，与库内值存在字符差异（`f` vs `7`），以库内值为准。

**结论：字段未丢失**。`run_id` 和 `attempt_id` 都可在 `workflow_run_events` 表中查到，无需从别处补录。

## 候选运行 ID 搜索

| ID | 结果 |
|---|---|
| `run-1271784fb15f` | 仅事件 8355 的 `run_id` 列；无控制器日志、无对应任务目录、无 workspace 文件 |
| `run-127f184fb15f`（附件写法） | 仅出现在原根因分析文档与测试/计划文档中，非库内真实值 |
| `4ad9bc40c443` | 事件 8355 payload 的 `summary.attempt_id`；无其它文件/日志证据 |

**结论：原始运行现场（控制器日志、视频、initial_state、Checkpoint）不可恢复。** 按设计保留 `event_only`，不伪造状态与字段。

## 阶段 1 验收

- [x] 923 个来源全部有 thread 归类，无 scan_errors
- [x] 可区分“根不存在”（文档示例两个根）与“无任务目录”
- [x] 目标 thread 按真实证据归为 `event_only`，无虚构 prompt/files
- [x] 922 个其它来源逐项记录在 `reports/history-inventory.json`
- [x] 未写数据库、未改源文件
