# 阶段 6 dry-run 导入计划审阅报告

> 生成时间：2026-12-05 21:16 GMT+8
> 命令：`import_history_to_postgres.py --source-root console_primary=<仓库>/outputs --include-db-threads --verify-hash --dry-run`
> 报告：`reports/history-import-dry-run.json` / `.md`

## 计划统计

| 项 | 值 |
|---|---|
| total | 925 |
| inserted | 6 |
| updated | 0 |
| skipped | 919 |
| conflict | **0** |
| failed | **0** |
| filesystem_threads | 71 |
| database_threads | 854 |
| scan_errors | 0 |
| source_root_problems | 0 |
| db_summary | threads=860, with_events=401, with_workflow_run=1, with_checkpoints=471 |

## 6 条 inserted 逐项审阅

| thread_id | origin | run_kind | completeness | artifact | created_at (UTC) |
|---|---|---|---|---|---|
| console-73003f056d39 | database | workflow_only | event_only | 0 | 13:12:59 |
| console-b8ad89176531 | database | workflow_only | event_only | 0 | 12:54:00 |
| console-9dac3a149d8c | database | workflow_only | event_only | 0 | 12:54:46 |
| console-9f196486a73a | database | workflow_only | event_only | 0 | 13:13:55 |
| console-a119f37804b0 | database | workflow_only | event_only | 0 | 13:07:57 |
| console-e078911bf581 | database | workflow_only | event_only | 0 | 13:07:54 |

6 条均为阶段 4 期间（12:54–13:13 UTC）新产生的运行，只有 `workflow_run_events` 来源，无 workflow_runs/checkpoint/filesystem 证据。按设计归为 `event_only`，`artifact_count=0`，**无虚构 prompt/files/Agent**。

## 人工审阅项

- [x] inserted=6 / skipped=919 / updated=0 / conflict=0 / failed=0，无未解释冲突
- [x] 每条 inserted 的 `run_kind` 与 `metadata_completeness` 已核对
- [x] 同一 thread 多 root 冲突：0（只有一个来源根，无重复 thread）
- [x] 文件系统来源：10 个 `complete`、61 个 `partial`（缺 initial_state），无损坏 JSON 报告项
- [x] 来源根 allowlist 一致；`--verify-hash` 已启用，scan_errors=0
- [x] DB sources 已存在不会阻止补导入其它来源：6 条新来源均列在 `new_sources`
- [x] `workflow_runs/events/checkpoints` 已通过 `--include-db-threads` 纳入（db_summary 有据）
- [x] 目标 `console-ee51d5297784`：`skipped`、`event_only`、0 artifact，按真实证据归类，无虚构字段
- [x] 旧路径映射与 root allowlist 一致（唯一 `console_primary`）
- [x] dry-run 未写数据库、未改源文件

## 阶段 6 验收

- [x] 报告可重复生成且可复核
- [x] 每条计划项动作明确，无未解释冲突
- [x] dry-run 无副作用

**可进入阶段 7（正式导入）。** 预期只新增 6 条 event_only 记录，不触碰已有 919 条主记录。
