# console-68615b19a105 专项恢复调查报告

> 关联计划：`docs/第十一期开发/console_history_prompt_persistence_design_execution_plan.md` §5.3 / §12
> 调查方式：全部只读（未改任何数据、未执行补录）
> 调查时间：2026-12-06
> 结论状态：**无可恢复来源，维持 event_only，不补录**

---

## 1. 结论（先说结果）

该历史任务的原始 prompt / videos / controller / initial_state / artifacts **在当前所有可访问的可信来源中均不存在**。按计划 §5.1「只从可验证来源恢复、不写入猜测值」与 §13.2 禁止事项，**不执行补录**，维持 `event_only` 现状。

这不是「遗漏补录」，而是调查后的**正确结论**：没有任何来源可供恢复，任何填充都会违反「不伪造历史数据」的核心原则。

最终结论表述（对齐计划 §12）：

> 该历史任务的原始提示词未被当前可用数据源保存或恢复。系统保留 event-only 历史记录，并明确提示原始输入缺失；不使用默认模板、推导文本或其他任务的参数填充。

---

## 2. 调查范围与证据（按 §5.2 顺序）

| 顺序 | 数据源 | 检查动作 | 结果 |
|---|---|---|---|
| 1 | 当前 PostgreSQL `workflow_run_events` | 按 thread_id 查全部事件类型 | 仅 `controller.started` × 1 |
| 1 | 当前 PostgreSQL 事件原文 | 读取该事件完整 `payload`（非 API 摘要） | 仅 `{"summary":{"agent":"qoder","attempt_id":"a77bc34e1e25"}}`，**无 prompt** |
| 2 | 导入源 `history-inventory.json` | 按 thread_id 定位条目 | `source_type=workflow_run_events`、`metadata_completeness=event_only`、`artifact_count=0` |
| 2 | 导入源 `history-import-apply.json` / `...-after-p0` | 同上 | 一致：`event_only`、无输入快照来源 |
| 3 | 事件原文 | `run_id=run-d0f70ec9e890`，`occurred_at=2026-12-05T12:03:07.881Z` | payload 只有 agent/attempt_id，**无 prompt** |
| 4 | `outputs-file-manifest.json`（7565 文件清单） | 全量匹配 thread_id | **0 命中** |
| 4 | 磁盘 `outputs/console-68615b19a105` | 目录是否存在 | 不存在 |
| 5 | 备份 dump × 3（`before_history_20261204/20261205`、`before_mig007`） | `pg_restore --data-only` 导出事件表后匹配 | **0 命中**（备份早于该记录进入本库） |
| 6 | 其他输出根 / 挂载卷 / 对象存储 | 盘点 `CONSOLE_OUTPUTS_ROOT` 配置与 D/E 盘挂载 | 仅仓库内 `outputs`，无其他历史根 |

---

## 3. 关键证据详情

### 3.1 事件原文（最高证据强度）

只读查询 `workflow_run_events`（表结构：`id/thread_id/run_id/event_type/node_id/attempt/occurred_at/payload`）：

- 该 thread 事件数：**1**
- `event_type`：`controller.started`
- `run_id`：`run-d0f70ec9e890`
- `occurred_at`：`2026-12-05 12:03:07.881000+00:00`
- `payload`（完整原始 JSON）：

```json
{ "summary": { "agent": "qoder", "attempt_id": "a77bc34e1e25" } }
```

计划 §1.7 要求「`controller.started` 的完整原始 payload，而不只是 API 摘要投影」——此处即为数据库原始 payload，确认其中没有任何 prompt / initial_state / 视频字段，也没有可被解析为输入快照的嵌套结构。

### 3.2 导入源字段映射

三条导入记录（inventory / dry-run / apply）一致显示：该记录来自 `workflow_run_events`，完整性 `event_only`，`artifact_count=0`，`origin=database`。即导入时源本身就没有输入快照，不存在「导入程序把 prompt 丢了」的情形。

### 3.3 文件与备份

- `outputs-file-manifest.json` 是当前输出的完整文件清单（7565 项），该 thread_id 零命中。
- 磁盘目录不存在（与原诊断报告一致）。
- 三个备份 dump 均为 custom 二进制格式（已用 `pg_restore --data-only` 正确读取，非 grep 误判），事件表数据中该 thread 零命中。

---

## 4. 字段处置结论（对齐 §12）

| 字段 | 处置 | 理由 |
|---|---|---|
| `metadata_completeness` | 维持 `event_only` | 无可信来源，不伪造完整性 |
| `record_origin` | 维持 `database_import` | 保留导入来源事实 |
| `initial_state` | 维持 `null` | 无可恢复快照 |
| `prompt` | 维持缺失（前端显示"未保存原始提示词"） | 无任何来源含 prompt |
| `videos` | 维持缺失 | 文件清单与磁盘均无 |
| `controller` | 维持缺失 | 原始 payload 无 controller 字段 |
| `last_event_type` | 维持 `controller.started` | 事件事实 |
| `liveness` | 维持 `unknown` | 无 per-run 心跳，不把 started 当存活证据 |
| `artifacts` | 维持 `[]` | 无产物 manifest |
| 原始 prompt 是否永久丢失 | 不作绝对结论 | 仅能表述"当前可用来源均未发现" |

---

## 5. 已实施的相关改进（本次）

虽无法补录数据，但按计划 §4.4 / P1-3 修复了展示语义，避免用户误把模板当历史值：

- 查看模式下 `prompt` 缺失时，textarea `value` 保持空，`placeholder` 替换为「该历史任务未保存原始提示词，无法回填历史内容。」
- 新增字段级 `field_provenance`（`prompt`/`initial_state`/`videos`/`controller`/`artifacts`），该记录全部返回 `missing`，前端/审计可明确区分来源。
- 详见阶段交付报告。
