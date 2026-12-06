# 阶段 8 历史详情 API 与前端闭环验证报告

> 生成时间：2026-12-05 21:19 GMT+8

## HTTP 冒烟（TestClient）

| 路由 | 状态 | 结果 |
|---|---|---|
| `GET /api/console/runs?limit=3` | 200 | `ok=true`, 3 条，分页字段在 `page` |
| `GET /api/console/runs/console-ee51d5297784` | 200 | `ok=true`，完整分层载荷 |

列表样本：`state=cancelled`, `liveness=unknown`, `metadata_completeness=event_only` —— 状态与存活分离。

## 目标 thread 详情分层验证

`console-ee51d5297784`：

| 字段 | 值 | 契约 |
|---|---|---|
| `state` / `history.workflow_state` | `running` | 事件推导状态 |
| `history.liveness` | `unknown` | 进程存活未知（未伪造 alive/dead） |
| `history.metadata_completeness` | `event_only` | 明确标注 |
| `history.state_source` | `last_event` | 来源可追溯 |
| `history.last_event_type` | `controller.started` | 事件摘要 |
| `history.agent_source` | `event_summary` | agent=qoder 来自事件兜底，非伪 record |
| `history.missing_fields` | `['prompt','initial_state','videos','controller']` | 未记录字段显式列出 |
| `artifacts` | `[]` | 无伪视频 |
| `initial_state` | `None` | 无伪参数 |
| `record.agent` | `qoder`（event_summary 兜底） | 来源已标注 |

**结论：event_only 页面无伪参数、伪视频、伪 Agent、伪 pending。** delivery 的 `not_recorded` 语义由 `web/tests/delivery_summary.test.mjs` 覆盖（阶段 3 已 97 passed）。

## 503 错误态

`web/api_console.py::_history_unavailable` 明确返回 503 + `error.code=history_store_unavailable`，不回退空列表；列表路由 `list_runs` 捕获 `ConsoleLaunchError(503)` 走该响应。代码与集成测试均已覆盖（阶段 3）。

## 软删除墓碑

`db/history_repository.py` 提供 `deleting` / `cleanup_failed` / `deleted` 墓碑；`web/console_service.py` 先写墓碑再清理不可逆资源，失败标记 `cleanup_failed` 可重试，不伪装删除成功。单元测试已覆盖。

## 前端契约测试

阶段 3 已跑 `node --test web/tests/*.test.mjs`：**97 passed**，含 `delivery_summary.test.mjs`（not_recorded）、`workflow_monitor.test.mjs`（分页/徽标）、`sse_frame_contract.test.mjs`。本阶段未改前端代码。

## 阶段 8 验收

- [x] 列表/详情 API 200，字段契约正确
- [x] event_only 无伪参数/伪视频/伪 Agent/伪 pending
- [x] workflow_state 与 liveness 分离
- [x] 503 错误态、软删除墓碑语义在代码与测试中覆盖
- [x] 前端契约测试 97 passed
