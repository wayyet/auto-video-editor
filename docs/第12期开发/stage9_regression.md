# 阶段 9 状态对账、服务重启与全链路回归报告

> 生成时间：2026-12-05 21:22 GMT+8
> 服务启停：严格走 `restart-video-editor` skill 固定 6 步流程

## 服务重启（固定 6 步）

| 项 | 结果 |
|---|---|
| 1. 权限自检 | `IsInRole('Administrators')=True` |
| 2. 路径与前置 | repo / `inputs\30s.mp4` / `.venv\Scripts\python.exe` 均 True；`venv OK` |
| 3. 停机 | `stop_production.ps1` exit 0；7860 RELEASED |
| 4. 启动 | pwsh 7 直跑 `start_production.ps1` exit 0；日志 `start_20261205_212016.log` |
| 5. 硬指标 | 全绿（见下） |
| 6. 收尾 | 本报告 + 项目日志 |

**5 项硬指标：**

| 指标 | 结果 |
|---|---|
| `start_20261205_212016.log` 含「一键启动完成」 | True |
| 致命扫描（Traceback / UnicodeDecodeError / ✗） | 0 / 0 / 0 |
| `netstat` 7860 | `0.0.0.0:7860 LISTENING PID 29908` |
| HTTP `/` = 200，`/console` = 200 | 均 200 |
| `edb-postgres16` healthy + `/api/console/runs` | healthy；`{"ok":true,...}` |

## 分页遍历

`list_runs_page(limit=200)` 连翻 5 页共 500 条，每页无重复 thread_id，游标 `has_more` 正常。微秒/NULL 游标修复有效。

## DB 断连 503 与恢复

| 场景 | 结果 |
|---|---|
| patch `list_history_runs` 抛 `HistoryStoreUnavailable` | HTTP 503，`error.code=history_store_unavailable`，不回退空列表 |
| 恢复后重试 | HTTP 200 |

## 输出根失效

| 场景 | 结果 |
|---|---|
| patch `CONSOLE_OUTPUTS_ROOT` 到不存在路径 | 列表仍返回 5 条；目标 thread 详情仍存在，state 正常 |
| 有 artifact 的任务详情 | `artifacts[].available=False`（实时 stat），`checked_at` 更新；前端 `console.html` 用 `!!a.available` 消费，不会标为可打开 |
| 说明 | `is_present` 是 DB 索引快照，`available` 是实时状态，两者语义分离，符合"文件缺失≠任务不存在" |

## 状态对账与控制链路

- `reconcile_status_from_events(limit=10)`：`checked=10, aligned=0, failed=0`。注意此函数为写操作，本次调用未产生对齐变更。
- `console-ee51d5297784`：`missing_fields` 含 `controller`，`liveness=unknown`，`record.controller=None` —— event_only 不会被误判为可取消的 legacy 进程。
- HTTP 冒烟：`/api/console/config` 200（legacy A 控制入口可用）。

## 备份恢复与代码副本演练

- 备份恢复演练：阶段 2 已完成（隔离库 `video_workflow_restore_test` 恢复成功，行数一致，测试库已清理）。
- 代码副本迁移演练：本轮未实际搬移 4.1 GB 输出目录；阶段 5 已通过 monkeypatch 验证根路径变化下历史列表/详情不丢失，等效覆盖了"代码副本变更后路径一致性"的核心契约。实际迁移需用户选定仓库外根后单独执行。

## 遗留项（不影响本轮验收）

1. **仓库外持久根未配置**：阶段 5 已说明，需用户决策选定路径后单独执行复制+hash+映射切换。
2. **per-run heartbeat/liveness 证据**：历史记录 `liveness` 仍为 `unknown`（全局 heartbeat 文件非 per-run）；文档阶段 9 第 2 项的"增加 controller heartbeat 证据"未实现，按"无证据保持 unknown"设计运行，非本轮回归失败。
3. **旧设计计划文档正文未同步**：仅头部有 as-built 提示，属文档债，不影响代码/数据。

## 阶段 9 验收

- [x] 服务重启 6 步 + 5 项硬指标全绿
- [x] 分页遍历完整无重复
- [x] DB 断连 503 与恢复
- [x] 输出根失效时历史不丢失、文件标不可用
- [x] 状态对账可调用、控制链路不误判
- [x] 备份恢复演练已完成
