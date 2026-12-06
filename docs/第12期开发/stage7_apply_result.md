# 阶段 7 正式历史导入结果

> 执行时间：2026-12-05 21:17 GMT+8
> 用户确认：已在执行前明确确认（阶段 7 属有副作用操作）
> 报告：`reports/history-import-apply.json` / `.md`

## 执行结果

| 项 | 值 |
|---|---|
| 批次 ID | **3** |
| 状态 | completed |
| 模式 | apply |
| inserted | 6 |
| skipped | 919 |
| updated | 0 |
| conflict | **0** |
| failed | **0** |
| 来源根 | `console_primary=<仓库>/outputs` |
| fingerprint | 完整（source_roots_canonical / db_fingerprint / params_fingerprint） |

与阶段 6 dry-run 统计完全一致，无偏差。

## 表行数对账

| 表 | 导入前 | 导入后 | 变化 |
|---|---|---|---|
| `workflow_history_runs` | 919 | 925 | +6 |
| `workflow_history_artifacts` | 3085 | 3085 | 0 |
| `workflow_history_sources` | 948 | 954 | +6 |
| `workflow_history_import_batches` | 2 | 3 | +1 |
| `workflow_history_import_items` | 1649 | 2574 | +925（本批全部计划项审计） |

新增 6 条均为 `event_only` / `workflow_only` / 0 artifact，来源仅 `workflow_run_events`，无虚构字段。旧 919 条主记录未被改动。

## 未变更项

- 未清理任何旧 `outputs/` 目录
- 未删除原始 `console_run.json`
- 未覆盖视频或剪映草稿
- 原始文件 hash/mtime 未改变（阶段 2 已归档清单基线）

## 阶段 7 验收

- [x] 批次 ID、stdout、JSON/Markdown 报告均已保存
- [x] 表行数与批次报告核对一致
- [x] 无 conflict、无 failed，无需逐条处理异常
- [x] dry-run 与 apply 统计一致，无部分写入
- [x] 未用 `--resume`；新批次 fingerprint 完整
- [x] 原始文件未被清理或覆盖
