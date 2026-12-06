# 阶段 0 基线报告 — 历史目录恢复执行

> 生成时间：2026-12-05 21:10 GMT+8
> 性质：只读核查，未写数据库、未改代码与任务目录。连接串不落本报告。

## 代码基线

| 项 | 值 |
|---|---|
| 分支 | `main`，与 `origin/main` 同步 |
| HEAD | `454c93663b661cac46b91255cbb4c20150eec0bb` |
| 提交说明 | `fix(history): 历史任务重开显示为空复核修复 P0~P3 全量落地` |
| 工作区 | 干净（`git status --short` 无输出） |

对照：复核文档审查基线 `3afb70a` 已过期；当前代码已含其 P0-01～P3-02 修复。

## 运行环境

| 项 | 值 |
|---|---|
| PostgreSQL 容器 | `edb-postgres16`，Up，healthy，`0.0.0.0:5432->5432/tcp` |
| 目标库 | `video_workflow`（已从配置解析，连接串未输出） |
| Agent Gate 独立 DB | 未配置 |
| `HISTORY_CATALOG_ENABLED` | `True` |
| 容器依赖 | `reach-mcp`（:8765）、`searxng`（:8080）均 Up |

## 数据库迁移（只读）

`app_schema_migrations` 已应用 7 条：

| 版本 | 名称 | 应用时间 (UTC) |
|---|---|---|
| 1 | create_chat_sessions | 2026-10-29 15:14 |
| 2 | upgrade_workflow_runs | 2026-10-29 15:14 |
| 3 | set_client_encoding_utf8 | 2026-10-29 16:16 |
| 4 | create_workflow_run_events | 2026-11-01 07:55 |
| 5 | create_workflow_chat_links | 2026-11-02 20:47 |
| 6 | create_workflow_history_catalog | 2026-12-04 05:40 |
| 7 | add_import_batch_fingerprint | 2026-12-05 12:39 |

**结论：文档阶段 4（迁移 006）及本次新增的迁移 007 均已在目标库应用，无需重复部署。**

## 表规模（只读）

| 表 | 行数 |
|---|---|
| `workflow_history_runs` | 919 |
| `workflow_history_artifacts` | 3085 |
| `workflow_history_sources` | 948 |
| `workflow_history_import_batches` | 2 |
| `workflow_history_import_items` | 1649 |
| `workflow_runs`（只读旧表） | 1 |
| `workflow_run_events`（只读旧表） | 6545 |

## 已有导入批次（只读）

| ID | 状态 | 模式 | inserted | skipped | conflict | failed | fingerprint |
|---|---|---|---|---|---|---|---|
| 1 | completed | apply | 730 | 0 | 0 | 0 | 全 NULL（迁移 007 前旧批次，不可续跑） |
| 2 | completed | apply | 189 | 730 | 0 | 0 | 完整 |

批次 2 来源根：`console_primary=<仓库>/outputs`；完成于 2026-12-05 12:47 UTC。

**结论：阶段 7 曾执行过两次。后续任何 dry-run/apply 必须按新代码重新盘点，旧批次 1 不得用 `--resume`。**

## 来源根映射

| 项 | 值 |
|---|---|
| `CONSOLE_OUTPUTS_ROOT` | `C:\Users\wayyet\Downloads\开发代码\kuaishou\auto-video-editor\outputs`（仓库内） |
| `CONSOLE_STORAGE_ROOT_KEY` | `console_primary` |
| `CONSOLE_STORAGE_ROOTS_JSON` keys | **空** |
| 仓库内 `outputs/` | 存在，173 entries，其中 71 个 `console-*` 目录 |
| 文档示例 `D:\auto-video-editor-data\outputs` | 不存在 |
| 文档示例 `E:\old-auto-video-editor\outputs` | 不存在 |

**缺口（阶段 5 待处理）：** allowlist 未配置，且主根仍位于仓库内；代码仓库迁移/重装会改变任务文件根路径语义。

## 阶段 0 验收

- [x] commit 与目标库确认（库名脱敏记录）
- [x] 迁移版本确认（6、7 均已应用）
- [x] root key 与路径映射记录
- [x] 未写 DB、未改文件、未输出敏感连接串
- [ ] 阶段 5 修复 allowlist 与仓库外根（后续阶段执行）
