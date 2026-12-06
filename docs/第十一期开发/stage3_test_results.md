# 阶段 3 测试复跑报告

> 生成时间：2026-12-05 21:14 GMT+8
> 代码基线：`454c936`（P0~P3 全量落地，本阶段未改代码）

## 后端（pytest）

```
python -m pytest \
  tests/unit/test_history_service.py \
  tests/unit/test_history_importer.py \
  tests/unit/test_console_history.py \
  tests/integration/test_history_repository_postgres.py \
  tests/integration/test_history_catalog_migrations.py \
  tests/integration/test_history_importer_postgres.py \
  tests/integration/test_console_history_db.py -q
```

结果：**90 passed**（72 单元 + 18 集成 / DB），0 failed。仅 1 条 `StarletteDeprecationWarning`（httpx/starlette 版本提示，与历史链路无关）。

覆盖点（与文档 §9 对照）：
- 逐来源幂等 / source merge / conflict
- 微秒与 NULL `created_at` 游标分页
- `register_history_bundle` / `apply_history_import_item` 单事务
- artifact replace 原子性、JSON NULL 语义
- storage root allowlist、未知 key fail-closed
- liveness 与 workflow_state 分离、event_only 展示
- 删除墓碑、状态对账、fingerprint 续跑校验

## 前端（node --test）

```
node --test web/tests/*.test.mjs
```

结果：**97 passed**，0 failed，171.9 ms。含 `delivery_summary.test.mjs`（not_recorded 语义）、`workflow_console.test.mjs`、`workflow_monitor.test.mjs`（列表分页/徽标契约）、`sse_frame_contract.test.mjs`。

## 阶段 3 验收

- [x] P0/P1/P2/P3 修复代码已存在且测试通过
- [x] 后端 90 passed
- [x] 前端 97 passed
- [x] 无回归、无需新增代码修复
