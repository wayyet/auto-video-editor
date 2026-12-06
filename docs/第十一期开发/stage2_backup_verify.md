# 阶段 2 数据库备份与恢复验证报告

> 生成时间：2026-12-05 21:13 GMT+8

## 备份

| 项 | 值 |
|---|---|
| 容器 | `edb-postgres16` |
| 源库 | `video_workflow` |
| 格式 | `pg_dump -Fc`（custom, gzip） |
| 容器内路径 | `/tmp/video_workflow_before_history_20261205.dump` |
| 宿主路径 | `backups/video_workflow_before_history_20261205.dump` |
| 大小 | 11 MB |
| SHA-256 | `031169936a008622c3ee8d9deace0e8a03290290db56a28967ae3d71ed2e1063` |
| 源库版本 | PostgreSQL 16.11，dump version 1.15-0 |
| TOC 条目 | 91（含 5 张历史目录表、4 张 Saver 表） |

## 可读性验证

`pg_restore --list` 成功，输出 101 行，包含全部预期表与索引。

## 隔离恢复演练

| 项 | 值 |
|---|---|
| 测试库 | `video_workflow_restore_test`（新建，未碰生产库） |
| 恢复命令 | `pg_restore -U postgres -d <测试库> --no-owner --no-privileges <dump>` |
| 退出码 | 0，无错误输出 |
| 迁移版本 | 1–7 全部存在（含 `add_import_batch_fingerprint`） |
| 行数对账 | runs=919, artifacts=3085, events=6545, workflow_runs=1（与生产库一致） |
| 清理 | 测试库已 `DROP DATABASE` |

## 源目录归档

| 项 | 值 |
|---|---|
| 根 | `<仓库>/outputs` |
| 文件数 | 7565 |
| 总字节 | 4,405,388,083（约 4.1 GB） |
| 清单 | `reports/outputs-file-manifest.json`（路径/大小/mtime_ns；未计算大文件 hash） |
| 生成脚本 | `scripts/snapshot_outputs_manifest.py`（只读） |

注意：数据库备份不包含 outputs 中的视频与剪映草稿；文件清单仅作只读基线，不等同于文件级备份。

## 阶段 2 验收

- [x] 备份文件存在、大小合理、SHA-256 已归档
- [x] `pg_restore --list` 成功，TOC 完整
- [x] 隔离库恢复成功，迁移版本与行数一致
- [x] 未对生产库执行 `--clean` 恢复
- [x] 源目录文件清单已归档
