# 阶段 4 迁移 006 / 007 部署检查报告

> 生成时间：2026-12-05 21:14 GMT+8
> 性质：幂等复验，未重复部署。首次部署时间见 `app_schema_migrations.applied_at`。

## 迁移状态

`migrate_db.py --status` 显示 7 条全部已应用：

| 版本 | 名称 | 应用时间 (UTC) |
|---|---|---|
| 6 | create_workflow_history_catalog | 2026-12-04 05:40 |
| 7 | add_import_batch_fingerprint | 2026-12-05 12:39 |

幂等复验：`migrate_db.py` 执行输出「✓ 数据库已是最新,无需迁移」；复验后 ledger 仍为 1–7，应用时间未变。

## 对象验收

**五张历史目录表全部存在：**
`workflow_history_runs` / `_artifacts` / `_sources` / `_import_batches` / `_import_items`

**索引齐全（13 项）：**
含 `idx_workflow_history_artifacts_thread`、`idx_workflow_history_import_items_batch`、`idx_workflow_history_runs_created`、`idx_workflow_history_runs_status`、`idx_workflow_history_sources_thread` 及唯一约束索引（artifact `thread_id+root_key+relative_path`、source `source_type+source_key`、import item `batch_id+source_type+source_key`）。

**迁移 007 三列已生效：**
`source_roots_canonical` / `db_fingerprint` / `params_fingerprint`（批次 2、3 fingerprint 完整，批次 1 为 NULL 且不可续跑）。

## 旧表未受影响

`workflow_run_events` min/max/count = 3 / 8784 / 6551（阶段 0 时为 6545，增长的 6 条来自 12:54–13:13 UTC 期间正在运行的任务，非迁移影响；事件 ID 连续无缺失）。`workflow_runs` = 1，未变化。Saver 四表未在本次迁移中改动。

## 阶段 4 验收

- [x] 版本 6 与 7 均在 `app_schema_migrations`
- [x] 五张新表与索引存在
- [x] 迁移幂等（重复执行无副作用）
- [x] 旧表行数与事件 ID 范围未因迁移变化
- [x] 未改 `workflow_runs` / `workflow_run_events` / Saver 四表
