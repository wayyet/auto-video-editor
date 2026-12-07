# console-1f75368d8732 Drive/Worker 故障取证（第 13 期阶段 9）

> 取证时间：2026-12-07 19:00 GMT+8（只读，未修改任何任务产物）
> 对应计划：`console-web-topic-login-gate-review-and-execution-plan-20261207.md` §2.7 / §5 阶段 9
> 取证范围：`outputs/console-1f75368d8732/**`（任务产物，仓库内）
> 结论等级：**Agent runtime 侧根因已确认（重复出现 5 次）**；PG 交叉核对**本次未完成**（Docker/Postgres 未运行）

---

## 1. 结论（先说要点）

1. `RUNTIME_SHUTDOWN_FAILED` **与 MediaCrawler 无关**，来自创建台链路 B 的 Agent runtime（`mcode` / minimax-code），
   与中文网页话题检索的路径失效是**两条独立故障线**。计划原文判断正确。
2. 直接触发点可从会话 stderr 复现，是 mcode 内置 runtime 的**批量删除安全闸**：
   `[safe-delete][SAFE_DELETE_BULK_CONFIRM_REQUIRED] {"count":50,"threshold":50,...}` ——
   清理 `~/.minimax/...` 下的 owner lease / run 临时目录时命中「待删对象 50 = 阈值 50，需批量确认」，
   清理未完成 → `Runtime shutdown did not complete cleanly` → returncode 70。
3. 该故障**不是一次性的**：7 次 agent 会话中 5 次异常（1/2/4/5 次为 shutdown 失败，3/6/7 次为 startup cleanup 失败，
   后三次 returncode=4 且 answered_before == answered_after，即**零新增答案**）。最终 Drive 以
   `outcome=stalled` 退出（exit_code 4），而非 `failed`。
4. 任务状态**已能收敛**：`reconcile_state()` 的「Drive 已死 + worker_state=running → orphaned」分支已生效，
   当前 `console_run.json` 为 `status=orphaned`，前端提供 `attach`（接管）入口而**不提供 cancel**。
   即：不会永久停在无事件的 `starting`，但**接管/重放仍需要人工决定**。
5. 残余风险：`pending_tasks=1`（`t_b57610153e71ce74`，节点 `assembly_build_timeline`）**没有 result.json**，
   即未被任何会话处理。该任务内容是纯 LLM 选段/搭时间线（task.json 只有提示词与 schema，无副作用写入），
   但按计划 §4.7 与 §7.2，**不得在未核验幂等性前自动重放**，也不得手工删除 pending task。

---

## 2. 事件时间线（UTC，任务产物内 `ts` 字段）

| 时间（UTC） | 事件 | 关键字段 |
|---|---|---|
| 18:52:15 | 任务创建 | thread_id=`console-1f75368d8732`，run=`run-160c09d035d6` |
| 18:52:17.997 | `worker_started` | mode=start |
| 18:55:00.804 | `agent_session n=1` | rc=70, RUNTIME_SHUTDOWN_FAILED, durationMs=81141, answered 0→5 |
| 18:56:31 | 中文检索产物写出 | `search_web_topic.json`：LOGIN_GATE_FAILED（另一条故障线） |
| 18:57:08.778 | `agent_session n=2` | rc=70, RUNTIME_SHUTDOWN_FAILED, durationMs=122642, answered 5→10 |
| 19:07:11.257 | `agent_session n=3` | rc=4, 无 error 字段, answered 10→10（零进展） |
| 19:14:47.800 | `agent_session n=4` | rc=70, RUNTIME_SHUTDOWN_FAILED, durationMs=32078, answered 10→11 |
| 19:20:47.309 | `agent_session n=5` | rc=70, RUNTIME_SHUTDOWN_FAILED, durationMs=76361, answered 11→13 |
| 19:32:14.304 | `agent_session n=6` | rc=4, answered 13→13（零进展） |
| 19:42:16.514 | `agent_session n=7` | rc=4, answered 13→13（零进展） |
| 19:42:16.522 | `drive_finished` | outcome=stalled, sessions=7 |

`status.json` 最后心跳 19:42:12Z（pid=3356，state=running）；`drive_result.json` 的 `message` 为
「连续 2 个 Agent 会话没有提交任何答案」。

---

## 3. 根因证据（stderr 原文）

`agent_gate/agent_sessions/002.err.txt`（第 1/4/5 次同型）：

```text
[minimax-code] embedded Runtime cleanup failed: [safe-delete][SAFE_DELETE_BULK_CONFIRM_REQUIRED]
  {"count":50,"threshold":50,"scope":"turn",
   "targets":["C:\\Users\\wayyet\\.minimax\\v2\\runtime-owner-leases\\169d2f10-...owner"],"targetCount":1}
[minimax-code] shared OAuth watch cleanup failed: [safe-delete][SAFE_DELETE_BULK_CONFIRM_REQUIRED]
  {"count":50,"threshold":50,"scope":"turn",
   "targets":["C:\\Users\\wayyet\\.minimax\\run\\mt-mV75rK"],"targetCount":1}
mcode exec failed: MCode encountered an internal error: Runtime shutdown did not complete cleanly.
```

配套 `002.out.txt` 的 `exec.result`：

```json
{"status":"failed","durationMs":122642,
 "error":{"category":"internal","code":"RUNTIME_SHUTDOWN_FAILED",
          "message":"Runtime shutdown did not complete cleanly.","retryable":false}}
```

第 3/6/7 次是另一形态（启动期清理失败，未进入有效推理）：

```text
mcode exec failed: The run failed: Minimax Code Runtime startup cleanup failed.. Retry after the connection recovers.
```

判读：

- `count` 与 `threshold` 都是 50 → 命中批量删除确认阈值，清理被安全闸拒绝，属 **runtime 自身的清理策略**，
  不是本项目代码抛错，也不是登录态问题。
- `targetCount=1` 说明「本轮待删 1 个」，但计数 50 是累计口径 —— 与"7 次会话反复在同一目录上重试"吻合。
- 该类错误出现在**收尾阶段**（`durationMs` 6 万级、已产出部分答案），因此表现为"做了一部分事然后退出"，
  容易被误读成任务卡死。

---

## 4. 状态收敛核对

| 事实源 | 当前值 | 说明 |
|---|---|---|
| `console_run.json` | `status=orphaned` | Drive 已死且 worker_state=running → 收敛为 orphaned |
| `agent_gate/drive_result.json` | `outcome=stalled`, exit_code=4, sessions=7 | 终态优先：`_OUTCOME_TO_STATE["stalled"]="stalled"` |
| `agent_gate/status.json` | `state=running`, 心跳 19:42:12Z | Worker 心跳文件，**不能单独作为"任务正常"的依据** |
| 前端 capabilities | `attach=true`, `cancel=false`, `start=false` | 有接管入口；不允许悄悄起第二个 Drive 抢同一 run |
| `workflow_history_runs` | **未核对** | Docker Desktop/Postgres 未运行（`docker ps` 报 daemon 未启动），本次只读取证失败 |

回归测试锁定：`tests/unit/test_console_drive_reconcile.py`（10 例，见执行记录）。

---

## 5. 未完成项与后续处置建议

1. **Docker/Postgres 恢复后**再做 PG 主记录与 `console_run.json` 的一致性核对（`workflow_history_runs.status`
   是否已同步为 orphaned/stalled），以及 pending task 在库中的租约状态。
2. `t_b57610153e71ce74`（`assembly_build_timeline`）处置需人工拍板，可选：
   - 通过创建台「接管（attach）」让 worker 重新领取并完成该任务（推荐，先确认 PG 中无同 id 执行租约）；
   - 或将该 run 标记失败后重新创建任务（保留原产物作为故障记录）。
3. **mcode runtime 侧**问题（safe-delete 阈值）不属本仓库代码，建议在 mcode/agent 侧排查清理策略；
   本项目可做的加固仅限于：明确记录 returncode 与 error.code、保持 orphaned 收敛、避免误重放。
