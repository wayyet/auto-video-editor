# 阶段 0 基线核验与逐阶段 Gap 分析

> 关联计划：`docs/第十一期开发/console_history_prompt_persistence_design_execution_plan.md` §9
> 核验时间：2026-12-06
> 核验方式：只读（Git / 源码 / 运行 API / PostgreSQL / 备份 / 导入源）
> 核心结论：7 个阶段中大量 P0 项已在 HEAD `454c936` 落地；真实缺口收敛为 4 项，均已处理。

---

## 1. 冻结基线

| 项 | 值 |
|---|---|
| 分支 | `main` |
| HEAD | `454c936`（fix(history): 历史任务重开显示为空复核修复 P0~P3 全量落地） |
| 上一提交 | `3afb70a`（第十一期数据库统一历史记录架构） |
| 工作区状态 | 6 个未提交修改（历史遗留的 artifact 修复：`.env.example`、`start_production.ps1`、`web/console_service.py`、`web/history_service.py`、2 个测试文件）+ 未跟踪的 `docs/第12期开发/`、`docs/第十一期开发/` 计划文档、`scripts/snapshot_outputs_manifest.py` |
| 服务 | 7860 运行中，详情 API 返回 200 / `ok=true` |
| 数据库 | PostgreSQL `edb-postgres16`（PG 16.11，:5432，healthy） |

说明：本次改动叠加在上述未提交改动之上，未覆盖它们（artifact 路径修复、透传修复）。

---

## 2. 原报告证据逐项复核（§1.3）

| 原报告引用 | 当前代码实况 | 判定 |
|---|---|---|
| `console.html:159-162` prompt textarea + 四栏 placeholder | 一致（line 160-162）；计数上限实际为动态 `limits.prompt_max_chars`，当前默认 4000 | 属实；"4000 vs 2000"是版本差异，非 bug |
| `console.html:594-602` `applyViewFormState()` 有值才回填 | 一致（line 594+，`const prompt = targets.user_request \|\| targets.script_request \|\| ""`；`if (prompt)` 才赋值） | 属实；行为正确（缺失保持空） |
| `console.html:550-566` historyBanner | 一致（line 540-568），覆盖事件推导状态、liveness、缺失字段、默认值声明 | 属实；已符合 P1-3 |
| `history_service.py:476-537` `get_run_detail()` | 一致（line 476-537），先磁盘 allowlist 再 DB `initial_state_json` | 属实；P0-04 路径安全已落地 |
| `history_service.py:459-473` `_missing_fields()` | 一致（line 459-473），prompt/initial_state/videos/controller/delivery 五项 | 属实 |
| 磁盘目录不存在 | 复核：`outputs/console-68615b19a105` 不存在；文件清单 7565 项零命中 | 属实 |

---

## 3. 运行时核验（详情 API）

`GET /api/console/runs/console-68615b19a105` 实测返回：

- `ok=true`，HTTP 200 → DB 可达，排除 503 伪装空列表
- `metadata_completeness=event_only`、`record_origin=database_import`
- `initial_state=null`、`artifacts=[]`
- `missing_fields=[prompt, initial_state, videos, controller]`
- `workflow_state=running`（来自最近事件）、`liveness=unknown`、`state_source=last_event`
- `agent=qoder`、`agent_source=event_summary`（record 内）/ `record`（history 内）

**未发现伪造历史值**，行为符合计划核心原则。

---

## 4. 逐阶段 Gap 分析

| 阶段 | 计划目标 | 当前状态 | 本次处理 |
|---|---|---|---|
| 0 基线核验 | 代码/DB/调用链证据 | ✅ 已完成 | 本报告 |
| 1 数据契约与完整性 | 字段权威来源、completeness 枚举、状态分层 | ✅ 大部分已落地（HEAD 已有 `_missing_fields`/liveness/workflow_state 分离/state_source/agent_source） | 补 field provenance（§3.6） |
| 2 新任务持久化 P0 | 执行前持久化输入快照、fail-closed | ✅ 已落地（`prepare_run`→`register_new_run` 单事务，失败即回滚并 503） | 核验通过，无需改代码 |
| 3 详情 API/UI P0/P1 | 真实值回填、缺失语义 | API ✅ 已完整；UI 缺 prompt 缺失提示 | **修复**：新增 `resolveViewPrompt()` + placeholder 替换 + Node 单测 |
| 4 导入补录 P1 | 幂等/可追溯；历史恢复 | ✅ 导入幂等/批次/fingerprint 已在 `454c936` 落地；恢复调查见专项报告 | 专项调查：**无可恢复来源，不补录** |
| 5 状态/心跳/产物 P1 | workflow/liveness 分离、事件原文 | ✅ 已落地（liveness 默认 unknown、artifact_health、事件原文/摘要分离） | 核验通过 |
| 6 监控/灰度/验收 P2 | 指标、告警、备份、回滚 | 部分（备份已存在；回归测试本次补齐） | 测试矩阵见下；灰度/发布为运维动作，不在代码范围 |

### 本次收敛的 4 个真实缺口

1. **前端 placeholder 语义**（§4.4 / P1-3）：prompt 缺失时曾显示四栏模板 → 已改为「该历史任务未保存原始提示词」。
2. **字段级 provenance**（§3.6 / P1-4）：详情 API 无字段来源 → 新增 `field_provenance`（native/imported/recovered/derived/unavailable/missing/unknown）。
3. **专项恢复调查**（§5.3 / §12）：证实无可恢复来源 → 出具调查报告，明确不补录。
4. **测试矩阵**（§8）：新增前端纯逻辑 6 用例 + provenance 6 用例。

---

## 5. 数据契约（阶段 1 交付物）

| 数据类别 | 权威来源 | 详情 API 字段 | 来源标注 |
|---|---|---|---|
| 原始/规范化 prompt | `initial_state.storyline_targets.user_request` / `script_request`（同源，优先级 user>script） | `initial_state` | `field_provenance.prompt` |
| initial_state | 磁盘 `initial_state.json`（allowlist）→ DB `initial_state_json` 兜底 | `initial_state` | `field_provenance.initial_state` |
| videos | artifact `input_video` → `record.files` 兜底 | `artifacts` / `record.files` | `field_provenance.videos` |
| controller | 主表 `controller` 字段 | `record.controller` | `field_provenance.controller` |
| 事件 | `workflow_run_events`（原文 payload 与摘要投影分离） | `history.last_event_type` / `state_source` | `state_source` |
| 产物 | `workflow_history_artifacts` manifest + 文件可达性 | `artifacts` / `artifact_health` | `field_provenance.artifacts` |

状态分层：`record.status`（记录态）/`state`（调和态）/`workflow_state`（事件投影）/`liveness`（进程存活，无心跳即 unknown）四者独立，不合并。

---

## 6. 测试矩阵结果

- 前端纯逻辑（Node）：`console_view_form.test.mjs` 6/6 通过；pytest 包装 4/4 通过。
- 后端 provenance：`test_history_service.py` 全绿（含新增 6 用例）。
- 本任务相关历史+前端完整测试集：见验收报告。
- 全量单测：一批 ffmpeg 探测/导出类用例失败，根因为沙箱 PATH 无 `ffprobe`（`RuntimeError: ffprobe not found on PATH`），与本任务改动无依赖，属环境限制；`inputs/30s.mp4` 素材存在。
