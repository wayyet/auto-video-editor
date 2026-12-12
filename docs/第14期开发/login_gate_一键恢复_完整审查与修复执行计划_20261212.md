# 登录关卡一键确认恢复：完整审查与修复执行计划

> **文档类型**：根因复核 + 设计修订 + 分阶段修复执行计划  
> **编制日期**：2026-12-12（GMT+8）  
> **审查对象**：`docs/第14期开发/登录关卡勾选后确认恢复无反应_根因分析-20261212.md`  
> **代码审查基线**：`wayyet/auto-video-editor`，`main`，审查时 HEAD：`9045adb0087d6c362895a819e83db68811c03902`  
> **实施状态**：**已按 §6 阶段 1–7 执行**(2026-12-12,执行记录见 §13);仅代码与测试改动,未改数据库、现场任务或 GitHub 远端。§8 真机端到端尚未执行。

---

## 0. 执行摘要

### 0.1 最终结论

原文对“点击确认恢复无反应”的两条主要故障链定位基本正确：

1. **登录会话不可用时，服务端动作白名单不允许 `confirm`，但创建台仍默认选择 `confirm`**，用户即使完成所有勾选，服务端仍会以 `422 ACTION_NOT_ALLOWED` 拒绝。
2. **`agent_gate` 恢复链路对所有 `mode=resume` 运行无条件执行草稿守卫**。登录关卡在剪映草稿产生前执行，`state.draft_path` 尚不存在，因而可能被 `409` 拦截。
3. **监控页通用恢复入口不理解 login_gate 专用载荷**。当 `checkpoint` 留空、`value=true` 时，API 当前只在客户端显式传入 `checkpoint=login_gate` 时才执行 login_gate 强校验，导致该请求可能绕过专用载荷校验，最终写出 `{"login_gate": true}`。

但原文仍有需要修订的关键设计和遗漏：

- **不能把 `confirm` 改为所有 phase 恒可用。** `session_unavailable` 表示会话不可用，此时开放 `confirm` 只会让服务端执行必然失败的同会话复核，并消耗确认轮次。正确做法是保留服务端 phase/health 动作白名单。
- **不能简单跳过 login_gate 的全部草稿守卫。** 仓库已有 `web.gate_state.resume_guard(..., allow_missing_draft=True)`，它会物理检查 staging 和正式剪映草稿目录：确认确实无草稿才放行；若发现草稿，仍执行完整的剪映进程、文件有效性和占用检查；目录不可读则 fail-closed。应复用该能力。
- **`retry_session` 还有状态持久化缺陷。** 当前实现没有检查 `open_platform_tabs` 的返回值，且成功/失败后的 phase、reason、session_ref 等只更新本地变量，没有完整写回 supervisor manifest。重放节点时可能重新读到旧状态。
- **MediaCrawler 会话可能被错误标记为 `ready`。** `MediacrawlerSessionBackend.start()` 即使内部启动异常或无子进程，也会返回 `state=ready`、`browser_pid=0`；`SessionSupervisor.create_or_get()` 随后无条件记录 `process_alive=true`。`process_alive=false` 不能单独证明“子进程启动后退出”，也可能是启动前就因全局锁冲突而没有创建子进程。
- **测试缺口的描述需要修正。** 当前 `tests/integration/test_login_gate_human_loop.py` 是节点级状态机测试，没有调用生产 API、`agent_gate.web_controller` 或 `draft_guard`。它并非“通过注入 draft_guard 掩盖了该缺陷”；真正缺少的是跨 API → controller → 默认守卫 → worker 的生产路径测试。

### 0.2 修复后的目标行为

- 移除 login_gate 的人工五项勾选；**保留服务端同一浏览器会话内逐平台 `verify_login` 复核**，由服务端认证结果决定是否放行。
- 会话可用且 phase 允许时，用户点击一次“确认恢复”即可发起复核；服务端校验 checkpoint、gate_id、nonce 和动作白名单。
- 会话不可用时，不显示或不允许提交 `confirm`；只显示 `retry_session` / `cancel`。重启失败必须明确留在 `session_unavailable`，不得伪装为 `waiting_human`。
- A（直接 CLI）与 B（`agent_gate` worker）两条恢复路径都正确处理“草稿尚未产生”的登录关卡；只有物理确认不存在本任务草稿时才允许跳过草稿文件检查。
- API 从服务端 checkpoint 状态解析真实挂起关卡；不能因 `checkpoint` 留空而跳过 login_gate 强校验。
- 创建台和监控页使用相同的登录关卡动作契约；通用 `value=true` 输入不得直接恢复 login_gate。
- 老的 schema v1 checkpoint 保持兼容；新 checkpoint 使用 schema v2 无勾选载荷。

### 0.3 当前风险等级

**P0：恢复链路阻断。** 现有 login_gate 在若干现场条件下无法恢复，且浏览器会话健康状态可能被误报。  
**P1：交互与诊断缺陷。** 操作反馈不明显，用户容易重复提交或误判按钮无响应。  
**P2：结构性改进。** 浏览器会话租约、诊断信息归一和 UI 组件复用需要进一步收敛。

---

## 1. 审查范围、依据与证据边界

### 1.1 审查范围

本次核对了原文所引用的主要代码入口，以及与恢复行为直接相关的当前 `main` 代码：

| 范围 | 文件 | 核对重点 |
|---|---|---|
| login_gate 状态机 | `nodes/storyline/node_login_gate.py` | phase、动作白名单、载荷校验、重试分支、同会话复核 |
| API 恢复入口 | `web/api_console.py` | `checkpoint` 解析、专用校验触发条件、HTTP 状态 |
| login_gate 载荷校验 | `web/login_gate_resume.py` | 服务端权威 manifest、动作白名单、nonce/schema 校验 |
| 创建台 UI | `web/console.html` | checklist 渲染、动作选择、提交载荷、错误展示 |
| 监控页 UI | `web/monitor.html` | 通用恢复 JSON 输入与提交行为 |
| 关卡展示载荷 | `web/human_gate_payload.py` | phase、available_actions、checklist schema 的透传 |
| B 链路恢复 | `agent_gate/web_controller.py` | `_resume_values`、`_spawn_resume_drive`、`resume_run`、草稿守卫 |
| 恢复调度 | `web/console_service.py` | A/B 控制器分派、legacy A 恢复守卫 |
| 共用草稿守卫 | `web/gate_state.py` | `allow_missing_draft` 的物理扫描和 fail-closed 行为 |
| A 链路 CLI | `scripts/resume_workflow.py` | 普通 checkpoint 恢复前的草稿守卫 |
| MediaCrawler 后端 | `login_gate/mc_backend.py` | session 启动、健康状态返回 |
| Session Supervisor | `login_gate/session_supervisor.py` | 会话注册、状态、健康检查、CDP 可用性 |
| MediaCrawler 客户端 | `storyline_capabilities/mediacrawler_client.py` | 子进程、全局锁、CDP 锁、启动失败信息 |
| 测试 | `tests/unit/*login_gate*`、`tests/integration/test_login_gate_human_loop.py`、`tests/unit/test_console_gate_controller.py`、`tests/unit/test_console_resume_guard.py` | 是否覆盖真实恢复入口与关键边界 |

### 1.2 证据分级

| 证据级别 | 来源 | 使用方式 |
|---|---|---|
| A：可从仓库复验 | `main` 分支代码、测试文件、Git commit | 用于判断现有实现、控制流、测试覆盖及确定性缺陷 |
| B：原文记录的现场证据 | `outputs/.login_supervisor/state/*.json`、mailbox JSON、`console_run.json`、现场截图、端口/进程命令输出 | 原文记录了这些内容，但这些本机运行产物未提交到仓库，本次无法独立读取；保留为现场观测，不将其伪装成仓库复验结果 |
| C：待验证假设 | 多 thread 同时创建、CDP 9222/Profile 锁竞争、浏览器启动参数与 venv | 需要通过日志、锁文件和进程树确认，不能直接当作已证实根因 |

### 1.3 审查限制

- 本次没有连接用户的运行主机，没有读取现场 `outputs/` 文件，也没有实际打开 Edge、MediaCrawler、CDP 或执行完整项目测试。
- 因此，原文中的 Thread ID、attempt ID、HTTP 422/409、浏览器 PID 和 9222 状态均作为**原文提供的现场记录**引用；代码是否会产生这些结果，则通过当前仓库控制流核对。
- 当前 `main` 的 HEAD 为 `9045adb0087d6c362895a819e83db68811c03902`。后续执行前必须重新确认本地分支是否仍基于该提交，避免按过期行号/行为实施。

---

## 2. 原文根因逐项复核

### 2.1 第一轮：`session_unavailable` 下仍提交 `confirm`

**结论：成立，属于确定性缺陷。**

当前 `nodes/storyline/node_login_gate.py` 中 `available_actions_for()` 的逻辑为：

- `phase=passed/cancelled`：不开放动作；
- `phase=configuration_error`：只开放 `cancel`；
- `phase=session_unavailable`：只开放 `retry_session`、`cancel`；
- 达到确认轮次上限：只开放 `retry_gate`、`cancel`；
- 其他允许人工交互的状态：开放 `confirm`、`retry_check`、`retry_session`、`cancel`。

`web/login_gate_resume.py` 会从 checkpoint 派生的挂起关卡视图中读取 `available_actions`，然后调用 `validate_resume_value()`。动作不在白名单时会在启动恢复进程之前拒绝。原文所述 `session_unavailable` 提交 `confirm` 被拒绝，和代码行为一致。

创建台前端的问题也成立：

1. `renderGateCards()` 每次渲染时都将 `loginGateAction` 重置为 `confirm`。
2. `btnResume` 根据该变量构造专用载荷，而不是根据 `available_actions` 再校验。
3. UI 将错误只写入 `resumeErr.textContent`，没有让失败原因在当前可视区域突出显示。

因此即使有勾选框、按钮可点击，也不代表服务端允许动作。

### 2.2 第一轮：四个平台预检错误与浏览器会话不可用

**结论：现场现象可信，但“子进程已启动后退出”的推断不充分。**

原文引用了以下现场现象：

- 四个平台预检为 `CHECK_ERROR / LOGIN_CHECK_FAILED`；
- `open_platform_tabs` 返回 `SESSION_BACKEND_FAILED`；
- registry 显示 `process_alive=false`、`browser_pid=0`；
- 本机 9222 无监听。

这些现象足以说明**登录关卡当时没有可用的 CDP/浏览器会话**，但不足以断定子进程一定启动后才退出。

原因是当前代码存在“启动失败仍登记 ready”的问题：

- `storyline_capabilities/mediacrawler_client.py` 的 `_start()` 在安装检查、全局 MediaCrawler 锁、CDP 锁、子进程启动或 ready 等环节失败时，可以记录 `_startup_error` 并返回；某些失败路径不会创建子进程。
- `login_gate/mc_backend.py` 的 `MediacrawlerSessionBackend.start()` 调用 `session.__enter__()` 后，即使 session 内部没有成功启动，也会返回形如 `state=ready`、`browser_pid=0` 的结果。
- `login_gate/session_supervisor.py` 的 `create_or_get()` 在 backend 返回后无条件把 registry 记录为 `state=ready`、`process_alive=true`。后续 `_resolve()` 才通过 health 检查将会话改成 `unavailable`。
- `MCWebTopicSession.health()` 中 `process_alive` 为 false，既可能表示子进程曾启动后退出，也可能表示 `proc` 从未创建。

因此更准确的结论是：**会话启动或运行健康检查失败，但 supervisor 的首次 ready 状态没有反映真实健康结果。**

原文提出的“多 thread 共用 CDP 9222/Profile 造成竞争”属于合理假设，但 MediaCrawler 客户端当前已有全局 session lock 与 CDP lock。应先查 `SESSION_LOCK_BUSY`、`CDP_LOCK_BUSY`、启动阶段、returncode、stderr，再决定是排队、单会话复用还是隔离。不能仅凭 `browser_pid=0` 就直接改为每 session 一个端口/Profile。

### 2.3 第二轮：B 链路恢复被草稿守卫拒绝

**结论：成立，属于确定性缺陷。**

`agent_gate/web_controller.py` 的 `_spawn_resume_drive()` 当前对 `mode=resume` 默认调用 `cs._resume_draft_guard(tid)`。而 login_gate 位于草稿生成前，正常情况下 state 没有 `draft_path`。如果沿默认守卫执行，便会得到 `state.draft_path 缺失` 一类问题并返回 409。

`retry` 分支和 `resume` 分支当前规则不同：`retry` 使用 `allow_missing_draft=True`，而 `resume` 不允许缺失草稿。这说明草稿守卫原本已存在“产草稿前失败”的兼容设计，只是没有按 checkpoint/阶段应用到 login_gate。

需要补充：不能直接让 login_gate 整体跳过守卫。`web/gate_state.py` 已实现更完整的 `allow_missing_draft=True` 逻辑：

1. 读取 checkpoint state；
2. 若无 `draft_path`，在任务 staging 和剪映正式草稿目录中查找本任务草稿产物；
3. 如果找到草稿，对每份候选草稿执行完整安全检查；
4. 如果目录不可读，fail-closed；
5. 只有明确确认没有本任务草稿产物，才按“草稿产生前失败”放行，并附带审计 note。

修复应复用此能力，不能伪造 `draft_path`，也不能关闭整条草稿安全门禁。

### 2.4 第二轮：监控页空 checkpoint 绕过 login_gate 校验

**结论：成立，必须在 API 层修。**

当前 `web/api_console.py` 仅在 `body.checkpoint == "login_gate"` 时调用 `validate_login_gate_resume()`。监控页 `web/monitor.html` 的通用恢复框允许 checkpoint 留空，并将 JSON 值默认设为 `true`。当服务端没有先将空 checkpoint 解析为真实挂起关卡时，login_gate 专用校验分支就会被跳过。

B 链路 `_resume_values()` 可以在唯一挂起关卡时推断 checkpoint，并将 `value=true` 转换成类似：

```json
{"login_gate": true}
```

此载荷不是 login_gate 定义的结构化动作载荷，缺少 `gate_id`、`gate_nonce` 和 `action`。它不应进入 worker 恢复路径。

API 必须以**服务端挂起 checkpoint** 为依据，先解析再校验；不能以客户端是否显式填写 checkpoint 决定是否校验。

### 2.5 第二轮：创建台“重启登录会话”按钮只选择，不提交

**结论：成立，属于交互设计缺陷。**

当前 `web/console.html` 中 `data-lg-action` 点击处理只设置 `loginGateAction`、更新按钮描边，然后返回；实际 POST 由下方通用“继续运行/确认恢复”按钮执行。因此用户点击“重启登录会话”后如果没有再点击提交按钮，页面不发生网络请求。

此设计不是 API 不可用，而是按钮文案与操作行为不一致。修复时应消除二义性：推荐每个动作按钮即提交动作；若仍采用“先选后提交”，必须将按钮文案改为“选择此操作”，并在面板顶部明确显示当前选择及最终提交按钮。

### 2.6 对原文测试结论的修正

原文声称 `tests/integration/test_login_gate_human_loop.py` 的恢复用例通过注入 `draft_guard` 桩或直接调用节点函数，绕过生产默认守卫。

经当前 `main` 文件核对：

- `tests/integration/test_login_gate_human_loop.py` 实际是**节点级状态机测试**，使用 fake supervisor、fake preflight 和 fake interrupt；该文件没有 `draft_guard` 参数，也不调用生产 API 或 `agent_gate.web_controller.resume_run()`。
- `tests/unit/test_console_gate_controller.py` 确实在通用 B 链路恢复用例中传入 `draft_guard` 桩，但这些恢复用例使用的是通用 checkpoint（例如 `①`），并没有验证 login_gate 的默认守卫分支。
- `tests/unit/test_console_resume_guard.py` 主要验证共用草稿守卫本身及 legacy A 路径，也没有覆盖 B 链路 login_gate 的无注入恢复。

因此问题不应描述为“某个 login_gate 集成测试注入桩掩盖了 bug”，准确表述应是：**节点级测试、控制器级测试和草稿守卫测试分别存在，但缺少把 login_gate 从 API 一直跑到 A/B 默认恢复控制器的集成测试。**

---

## 3. 原文未充分覆盖的缺陷与设计冲突

### 3.1 P0：MediaCrawler 启动失败仍被 supervisor 登记为 ready

| 项目 | 内容 |
|---|---|
| 文件 | `login_gate/mc_backend.py`、`login_gate/session_supervisor.py`、`storyline_capabilities/mediacrawler_client.py` |
| 现象 | backend `start()` 可能返回 `browser_pid=0`，supervisor 仍记录 `ready/process_alive=true`；后续健康检查才改为 unavailable |
| 影响 | UI 先显示可登录，实际没有浏览器窗口；诊断原因从启动期锁冲突/环境问题被延迟成笼统 `SESSION_BACKEND_FAILED` |
| 修复 | backend 启动后立即读取 `health()` / `summary()`，只有子进程存活、IPC 正常、CDP 已连接、Browser Context 可用才返回 ready；否则返回结构化失败，并释放资源/锁。supervisor 不得把失败启动记成 ready |
| 优先级 | **P0** |

需要从 backend 到 supervisor 传递稳定诊断字段，至少包含 `failure_category`、`failure_code`、`phase`、`returncode`、脱敏后的 `stderr_tail`、`cdp_port` 和锁冲突类型。不得把 Cookie、身份 token、完整 Profile 路径写入前端载荷。

### 3.2 P0：`retry_session` 忽略打开平台页结果，且状态没有完整持久化

当前 `nodes/storyline/node_login_gate.py` 的 `ACTION_RETRY_SESSION` 分支存在两个问题：

1. `create_or_get` 成功后调用 `open_platform_tabs`，但未检查该调用返回的 `ok`；
2. 无论 open tabs 是否成功，都会把本地 manifest phase 设置为 `waiting_human`、清空 reason；随后只做 nonce rotate，没有把完整的新 phase/reason/session_ref 等写回 supervisor manifest。

节点重新执行或 worker 重启时，manifest 可能仍保留之前的 `session_unavailable` 或旧 `session_ref`。这会造成界面动作、supervisor 状态和节点本地状态不同步。

**修复要求**：将 `retry_session` 作为原子状态迁移处理；只有新会话 health 通过且 `open_platform_tabs.ok=true` 时才能进入 `waiting_human`。任何一步失败均保持 `session_unavailable`，并记录结构化原因。nonce 轮换与 phase/session_ref/preflight 更新应通过一个 CAS（Compare-And-Swap，基于旧 nonce 的条件更新）或同等原子操作完成。

`retry_check`、`retry_gate` 也要核对 manifest 持久化：本地改动的 phase、reason_code、preflight、available_actions 所依赖字段必须在下一次 interrupt/重放时保持一致。

### 3.3 P0：B 链路把 resume mailbox 写在草稿守卫之前

`agent_gate/web_controller.py` 的 `resume_run()` 当前先写 `agent_gate/resume.json`，再进入 `_spawn_resume_drive()` 做草稿守卫。守卫失败时，worker 没有被成功启动，但现场可能留下刚写入的 resume 文件。

这会造成“API 拒绝/worker 未启动”与“mailbox 已存在”两种状态同时出现，增加重复提交、误判受理状态和残留载荷的风险。

**修复要求**：先解析挂起 checkpoint、校验载荷、执行草稿守卫、检查 Postgres 和启动参数；确认能够进入恢复阶段后，再原子写入 resume mailbox 并启动 drive。若因进程启动失败而必须预写 mailbox，则必须有可靠的清理/回滚和 attempt 状态记录，保证不会把未受理请求留作有效恢复值。

### 3.4 P0：前端对空 `available_actions` 的回退会扩大授权范围

`web/console.html` 当前 `loginActions(g)` 类似这样处理：

```js
const allow = Array.isArray(g.available_actions) && g.available_actions.length
  ? g.available_actions
  : ["confirm", "retry_check", "retry_session", "cancel"];
```

当服务端明确传回 `available_actions: []` 时，前端会把它当成“没有提供白名单”，继而回退到默认动作集合。终态或异常状态有机会因此显示本不允许的动作。

**修复要求**：区分“字段缺失”与“明确空数组”。对 login_gate，服务端必须始终提供权威白名单；字段缺失或为空时一律不开放动作并提示刷新/检查状态，绝不自动扩大权限。旧数据兼容必须基于明确 schema/version，而不是把空列表当作默认授权。

### 3.5 P0：原文将 `confirm` 设为所有 phase 恒可用，违反状态机语义

原文 P0-5 建议将 `confirm` 永久加入白名单，以适配“一键确认”。此方案不应实施。

原因：

- `session_unavailable` 表示会话不可用，服务端 `verify_login` 无法在同一会话得到可靠认证结果；
- 当前确认路径失败后会增加 `attempt_no`，轮换 nonce，最终可能耗尽确认轮次；
- 将 confirm 放开会把真实的会话故障转换成“确认复核失败”，误导用户重复点击；
- 一键确认诉求是**减少人工勾选步骤**，不是绕过 phase 动作白名单或同会话复核。

正确策略：`confirm` 仅在会话 health 正常且 phase 允许确认时出现；`session_unavailable` 只允许 `retry_session` / `cancel`；达到确认次数上限只允许 `retry_gate` / `cancel`。不应混淆 UI 简化与服务端授权。

### 3.6 P1：`action_hint` 与阶段状态不一致

`web/human_gate_payload.py` 中 login_gate 的 `action_hint` 目前是通用“逐平台登录并勾选五项检查”，没有按 phase 告知用户当前真正允许的操作。移除勾选后该文案也必须同步更新。

应至少区分：

- `waiting_human`：浏览器会话健康；完成平台登录后点击确认，由服务端复核；
- `session_unavailable`：当前无可用登录浏览器；先重启会话，确认窗口真正打开后再登录；
- `blocked_retryable`：确认轮次达到上限，只允许重新开始关卡或终止；
- `configuration_error`：环境/配置错误，不应诱导用户反复扫码。

### 3.7 P1：现有 UI 静态测试会阻止无勾选改造

`tests/unit/test_console_login_gate_ui.py` 当前明确要求 `lg-check`、`confirmed`、`checks` 等元素存在；`tests/unit/test_login_gate_api.py` 与 `tests/unit/test_login_gate_node.py` 也断言五项检查字段及校验行为。

移除勾选必须同步改测试，而不是为了让测试通过而保留隐藏勾选 DOM。要新增 schema v1/v2 兼容测试和“无勾选但仍服务端复核”的行为测试。

---

## 4. 优先级总表

> P0：不修无法可靠恢复、可能误放行或控制状态损坏。P1：影响可理解性、可操作性及故障诊断。P2：可在主链路修复后做结构性优化。

| 编号 | 优先级 | 缺陷 / 设计问题 | 主要影响范围 | 推荐方案 |
|---|---|---|---|---|
| P0-01 | P0 | API 只在客户端明确传 `checkpoint=login_gate` 时触发强校验 | 监控页、API、A/B 两条恢复入口 | 先从服务端 pending interrupts 解析 checkpoint，再按真实 checkpoint 校验；login_gate 拒绝 bool/非 dict 载荷 |
| P0-02 | P0 | B 链路 login_gate 恢复错误执行不允许缺草稿的守卫 | 所有 `agent_gate` login_gate 任务 | 调用 `resume_guard(..., allow_missing_draft=True)`；物理扫描 staging/正式库，存在草稿照常全量守卫 |
| P0-03 | P0 | A 链路 `scripts/resume_workflow.py` 对普通 interrupt 恢复无条件 `assert_resume_ready(None)` | legacy A/直接 CLI login_gate 恢复 | 对匹配到的 login_gate 调用共用 allow-missing-draft 安全守卫；①/② 保持原门禁 |
| P0-04 | P0 | MediaCrawler backend 启动失败仍报告 ready | 浏览器启动、所有登录平台、supervisor 状态 | 启动后真实 health 探测；未就绪不登记 ready，错误码/阶段/stderr 脱敏透传 |
| P0-05 | P0 | `retry_session` 忽略 open tabs 结果，且 phase/session 信息未完整持久化 | 会话重启、worker 重放、nonce 同步 | health + open_tabs 双成功才进入 waiting_human；失败保持 unavailable；manifest 原子 CAS 更新 |
| P0-06 | P0 | B 链路先写 `resume.json` 后过守卫 | mailbox、重复请求、恢复审计 | 校验/守卫通过后再写 mailbox；启动失败时清理/记录失败状态 |
| P0-07 | P0 | UI 默认 confirm，未与 server allowlist 交集；空白名单回退扩大权限 | 创建台 | 动作严格来自 server allowlist；空/缺失 fail-closed；不可用动作禁用且说明原因 |
| P0-08 | P0 | 把 confirm 改为所有 phase 恒可用 | 登录认证、安全状态、重试次数 | **不采纳原方案**；保留 phase/health 限制，移除 checklist 与动作授权解耦 |
| P0-09 | P0 | schema v2 无 checklist 与旧 checkpoint/缓存前端兼容策略不完整 | 正在运行的老任务、前后端混合版本 | v1/v2 双读；v1 保持旧校验，v2 无勾选；版本取自服务端 checkpoint，不由前端决定 |
| P0-10 | P0 | 测试未覆盖 API → controller → 默认 guard 的真实恢复链 | CI 与生产可靠性 | 加 A/B 无注入 guard 的生产路径测试，覆盖 202/409、resume mailbox、attempt 记录 |
| P1-01 | P1 | 点击重启/重检按钮只改变选择状态 | 创建台操作体验 | 动作按钮直接提交，或明确改成“选择此操作”并显示选择结果 |
| P1-02 | P1 | 422/409 错误只显示在浅灰小字 | 创建台/监控页 | 面板顶部错误区、错误类型/建议、409 后重载 gate nonce，不自动重试 |
| P1-03 | P1 | 监控页没有 login_gate 专用 UI，仍提供 `value=true` | `/` 监控页 | 共用登录关卡组件；至少阻断通用表单恢复并引导到创建台 |
| P1-04 | P1 | 操作员标识必填，与真正的一键操作冲突 | login_gate API/UI | 默认 `operator` 或允许空值并服务端归一为 `anonymous`；明确它只是审计字段，不是身份认证 |
| P1-05 | P1 | 测试仍断言 checkbox/旧 payload | 前后端测试 | 替换旧断言，补 schema 兼容、错误可见性、phase 白名单测试 |
| P2-01 | P2 | 多会话并发/单浏览器策略诊断不透明 | MediaCrawler 会话调度 | 明确单浏览器租约/排队或拒绝；诊断锁类型，不先盲目改成多端口 |
| P2-02 | P2 | 创建台与监控页恢复 UI 存在重复实现风险 | UI 可维护性 | 抽取共享 `login_gate` UI/载荷模块，统一 render、action、错误与刷新逻辑 |

---

## 5. 修订后的总体设计

### 5.1 关键原则

1. **服务端是权限与状态的唯一事实源。** 前端展示 `available_actions`，不得推导或扩大权限。
2. **一键确认不等于免认证。** 删除人工 checkbox；服务端同一 session 的多平台 `verify_login` 是放行硬证据，继续保留。
3. **会话不可用时禁止 confirm。** 先修复/重建会话；会话 health 与平台页打开验证通过后才允许确认。
4. **checkpoint 由服务端解析。** 客户端的空 checkpoint 不能绕过 login_gate schema 校验。
5. **草稿守卫按任务阶段处理，但不得无条件跳过。** 登录关卡通常无草稿；仍要查找实际产物，确认没有才允许缺省放行。
6. **先校验、再持久化、后启动。** 无效载荷不能写入 resume mailbox；未启动成功不能伪造恢复受理记录。
7. **状态迁移必须持久化。** worker 重启/节点重放后读取的 manifest 必须和 UI 展示的 phase、nonce、session_ref 一致。
8. **旧任务兼容是硬要求。** 不因新 schema 改造让已经挂起的 v1 checkpoint 永久不可恢复。

### 5.2 目标恢复时序

```mermaid
sequenceDiagram
    participant UI as 创建台/监控页
    participant API as POST /resume API
    participant PG as PostgreSQL Checkpoint
    participant Guard as 共用草稿守卫
    participant Ctrl as A/B 恢复控制器
    participant Worker as Workflow Worker
    participant Sup as Login Session Supervisor
    participant MC as MediaCrawler Session

    UI->>API: 结构化 login_gate action + nonce
    API->>PG: 读取真实 pending interrupts
    PG-->>API: login_gate + 服务端 gate payload
    API->>API: 解析 checkpoint + 校验 gate_id/nonce/action/schema
    API->>Ctrl: 传递 resolved_checkpoint 与结构化 value
    Ctrl->>Guard: login_gate 使用 allow_missing_draft=true
    Guard->>Guard: 扫描 staging/正式草稿目录
    alt 找到草稿或目录不可读
        Guard-->>Ctrl: 执行完整检查或 fail-closed
    else 确认无任务草稿
        Guard-->>Ctrl: 允许产草稿前恢复（带审计 note）
    end
    Ctrl->>Ctrl: 原子写 resume mailbox / 记录 attempt
    Ctrl->>Worker: 启动恢复 drive / CLI
    Worker->>Sup: 复用同一 session 并重放 login_gate
    Sup->>MC: health 检查
    alt session 不健康
        MC-->>Worker: session unavailable
        Worker-->>UI: 保持关卡，白名单仅 retry_session/cancel
    else session 健康
        Worker->>MC: verify_login(platform, interactive=false)
        MC-->>Worker: 各平台 LOGGED_IN / 失败原因
        alt 全部 LOGGED_IN
            Worker-->>UI: gate passed，继续检索节点
        else 有平台未通过
            Worker-->>UI: recheck_failed + attempt_no + 新 nonce
        end
    end
```

### 5.3 恢复入口契约

| 场景 | checkpoint 解析 | login_gate value | 预期处理 |
|---|---|---|---|
| 明确传 `login_gate` | 与服务端 pending gate 比对 | dict，含 gate_id、nonce、action | 通过 schema/白名单后进入守卫 |
| checkpoint 留空，唯一 pending gate 为 login_gate | 服务端补齐 `login_gate` | 仍必须为结构化 dict | 不允许把 `true` 自动包装成 login_gate 放行 |
| checkpoint 留空，唯一 pending gate 为 ①/② | 服务端补齐对应 checkpoint | 保持其既有布尔/JSON 语义 | 不影响原有关卡恢复 |
| 多个 pending gates，未指定 checkpoint | 无法唯一解析 | 任意 | 409，要求明确选择关卡 |
| `waiting_human` 但 checkpoint 查询失败 | 无法建立权威关卡 | 任意 | 503，fail-closed；不写 mailbox |
| 任务处于 failed/crashed，无 pending gate | 进入现有失败重试分支 | 原有 retry 语义 | 不被 login_gate checkpoint 解析改造误伤 |
| login_gate 请求提交 `value=true` / 字符串 / 数组 | checkpoint 已知为 login_gate | 非 dict | 422 `INVALID_TYPE`；不写 `resume.json` |

> `failed/crashed` 重试属于已有 `--continue` / `mode=retry` 语义，不要因为“无 pending gate”而把失败重试一律拒绝。API 需要结合当前 run/controller 状态区分“无挂起关卡的失败重试”和“等待人工但无法读取挂起关卡”。

### 5.4 草稿守卫策略（A/B 统一）

对匹配到的 login_gate checkpoint：

```python
resume_guard(thread_id, allow_missing_draft=True)
```

该参数的含义不是“跳过守卫”，而是：

- state 有 `draft_path`：按原规则检查该草稿；
- state 无 `draft_path`：查找任务 staging 与剪映正式草稿库中的任务产物；
- 找到候选草稿：对所有候选草稿执行完整 `assert_resume_ready`；
- 目录不可读或无法确定产物状态：拒绝恢复；
- 两处均确认无本任务草稿：按“产草稿前失败”放行，附带审计 note。

对 checkpoint `①`、`②` 及其他草稿相关人工关卡：继续使用原有严格守卫，不得因本次 login_gate 修改而放宽。

### 5.5 login_gate schema v1/v2 兼容

| 项目 | schema v1（存量 checkpoint） | schema v2（新 checkpoint） |
|---|---|---|
| `checklist_schema_version` | `1` | `2` |
| `checklist_items` | 原五项 | 空数组 `[]` |
| 前端勾选 | 保留旧任务勾选渲染（兼容） | 不渲染勾选框 |
| `confirm` 的 `checks/confirmed` | 按 v1 严格要求 | 不要求；允许旧缓存前端附带已知字段但不以其作为放行证据 |
| 服务端认证 | 同一 session `verify_login` | 同一 session `verify_login`，不变 |
| checkpoint/gate_id/nonce/action | 强校验 | 强校验，不变 |

实现要求：

- `CHECKLIST_SCHEMA_VERSION` 新值为 2，但 `build_gate_manifest()` / `build_login_gate_payload()` 必须按当前任务 manifest 的版本构造字段；不能只使用当前模块常量覆盖存量 payload。
- `web.human_gate_payload.build_gate_view()` 必须从 interrupt payload 读取并透传 `checklist_schema_version` 和 `checklist_items`；缺失字段的历史任务按 v1 兼容默认值处理。
- `validate_resume_value()` 根据**服务端 manifest** 中的 schema 版本决定是否要求勾选：v1 保留旧校验，v2 不要求。
- v2 可以容忍旧浏览器缓存提交的 `checks/confirmed` 字段，但这些字段必须忽略，不可成为服务端放行证据；其他未知字段仍拒绝。
- `operator_label` 改为可空，服务端统一规范为空时记录 `anonymous`；若 UI 默认提供 `operator`，也不能把它视为认证身份。
- 不修改 state 的其他 `SCHEMA_VERSION`，除非确认 state 数据结构确有破坏性变化；本次只提升 checklist schema version。

### 5.6 phase 与动作矩阵（保持服务端 fail-closed）

| phase / 状态 | 允许动作 | 禁止行为 |
|---|---|---|
| `waiting_human` 且 session health 正常 | `confirm`、`retry_check`、`retry_session`、`cancel`（受 attempt 上限约束） | 不允许提交未知动作/过期 nonce |
| `session_unavailable` | `retry_session`、`cancel` | 不显示/不接受 `confirm`；不能以“一键确认”为理由绕过会话健康 |
| `blocked_retryable` / 达到 max attempts | `retry_gate`、`cancel` | 不允许继续 confirm 消耗原轮次 |
| `configuration_error` | `cancel`（或按产品定义增加明确的修复配置动作） | 不诱导用户扫码或虚假确认 |
| `passed` / `cancelled` | 无恢复动作 | 不得再次恢复终态关卡 |

> `available_actions` 是服务端授权，不只是 UI 文案。所有入口都必须使用同一份白名单；前端即使伪造动作，也必须被 API 与节点双层拒绝。

---

## 6. 分阶段执行计划

> 以下阶段按依赖关系排序。**先修会话状态与持久化，再修入口和守卫，然后做无勾选改造，最后统一 UI 和 E2E。** 每一阶段都必须先有失败测试，再实施修复，再验证正向与反向行为。

### 阶段 0：执行前基线与现场留档

**目标**：避免在代码状态、会话现场或任务状态不明确时直接改动。

执行步骤：

1. 确认工作区干净、分支和 HEAD；保留用户当前未提交改动，不做强制 reset。
2. 备份现场 login supervisor 状态、mailbox、目标 thread 的 `console_run.json` 和日志；备份内容不得包含明文 Cookie/身份 token。敏感字段应脱敏后保存。
3. 记录当前 Thread 状态、pending checkpoint、controller 类型（legacy A / `agent_gate` B）、worker 状态、workflow attempt ID。
4. 采集 CDP 端口、MediaCrawler 子进程、session lock/CDP lock、supervisor health 和 stderr 证据。
5. 记录当前 4 个平台 preflight 结果、manifest phase/nonce/attempt_no、`available_actions`，用于修复前后对比。

**PowerShell 现场诊断命令**（在项目根目录执行）：

```powershell
# 1. 检查 CDP 9222 是否监听
Get-NetTCPConnection -LocalPort 9222 -ErrorAction SilentlyContinue

# 2. 查看 supervisor 会话注册表（分享前必须脱敏 identity_token 等字段）
Get-Content .\outputs\.login_supervisor\state\registry.json -Raw

# 3. 查看最新 mailbox 响应
Get-ChildItem .\outputs\.login_supervisor\mailbox\responses\*.json |
  Sort-Object LastWriteTime -Descending |
  Select-Object -First 20

# 4. 查看 MediaCrawler 会话相关进程及父子关系
Get-CimInstance Win32_Process |
  Where-Object { $_.CommandLine -match 'web_topic_session.py|MediaCrawler' } |
  Select-Object ProcessId, ParentProcessId, CreationDate, CommandLine

# 5. 查看 login supervisor lock 文件（不要直接删除）
Get-ChildItem .\outputs\.login_supervisor\locks -Force -ErrorAction SilentlyContinue |
  Select-Object Name, Length, LastWriteTime

# 6. 检查 9222 的监听进程
Get-NetTCPConnection -State Listen -LocalPort 9222 -ErrorAction SilentlyContinue |
  Select-Object LocalAddress, LocalPort, OwningProcess
```

若需查看 stderr，应从 `health()` / supervisor 诊断记录获取尾部内容；不要将 token、Cookie、个人 Profile 路径或完整浏览器启动参数原样贴入公开 issue。

**验收**：形成修复前现场快照；确认是否存在全局 session lock / CDP lock 冲突；不得因现场诊断而删除锁文件、强杀 Edge 或编辑 `console_run.json`。

### 阶段 1：修复 MediaCrawler 启动健康状态契约（P0-04）

**涉及文件**：

- `login_gate/mc_backend.py`
- `login_gate/session_supervisor.py`
- `storyline_capabilities/mediacrawler_client.py`
- 对应单测：`tests/unit/test_login_gate_supervisor.py`、`tests/integration/test_login_gate_supervisor_ipc.py`

**实现步骤**：

1. 在 `MediacrawlerSessionBackend.start()` 调用 `session.__enter__()` 后立即读取 `session.health()` 和必要的 `session.summary()`。
2. 仅当以下条件都满足时才返回 `state=ready`：
   - MediaCrawler 子进程确实存在且 `process_alive=true`；
   - IPC 通道可用；
   - CDP 已连接；
   - Browser Context 可用；
   - session 没有 `_startup_error` / `lost` 状态。
3. 若失败，返回明确 `ok=false` 或稳定失败结构，包含 `failure_category`、`failure_code`、`phase`、`returncode` 和脱敏 `stderr_tail`。具体结构需与 `SessionBackend` 协议保持兼容，不能只新增一个调用端无法识别的字段。
4. 启动失败时调用 close/清理，释放已持有的 named lock 和 CDP lock；清理失败应记录，不得假装已清理成功。
5. `SessionSupervisor.create_or_get()` 在 backend 未健康 ready 时，不得将 session 持久化为 `ready/process_alive=true`。可以记录 `unavailable` 及失败码，或返回明确结构化错误；对调用方保持统一语义。
6. `_resolve()` 在后续 health 失败时继续 fail-closed，并保存实际 failure code，不要统一压成空 message。
7. 确认全局 `MC_WEB_TOPIC_SESSION_LOCK` 和 CDP 锁冲突时，返回 `SESSION_LOCK_BUSY` / `CDP_LOCK_BUSY`，用户界面显示“另一会话占用单浏览器资源”，而不是“账号未登录”。

**测试要求**：

- fake session 在 `__enter__()` 后 health 正常 → registry ready；
- 子进程未创建 / `process_alive=false` → 不得 ready；
- `ipc_ok=false` / `cdp_connected=false` / Browser Context 不可用 → 不得 ready；
- global session lock 冲突与 CDP lock 冲突的 failure_code 区分正确；
- startup failure 的锁最终释放，二次启动不会误报“残留占用”；
- stderr 输出对 Cookie/token/Profile 信息完成脱敏。

**验收**：创建登录会话后，registry 的 `ready` 必须代表可用的真实浏览器；若不可用，界面能看到可操作的错误原因，不再出现“卡片显示 ready 但无浏览器窗口”。

### 阶段 2：修复 login_gate retry 状态迁移与 manifest 持久化（P0-05）

**涉及文件**：

- `nodes/storyline/node_login_gate.py`
- `login_gate/session_supervisor.py`
- `tests/unit/test_login_gate_node.py`
- `tests/integration/test_login_gate_human_loop.py`

**实现步骤**：

1. 抽取统一的 session health 检查与 manifest 状态迁移函数，避免 `retry_session`、`retry_check` 只更新局部变量。
2. `retry_session` 严格按顺序执行：
   - 关闭旧 session；
   - 创建/取回新 session；
   - 读取 health；
   - 执行 `_run_noninteractive_preflight()`（内部通过 `run_login_preflight` / `verify_login(interactive=False)` 检查平台并驱动其预检导航）；
   - 调用 `open_platform_tabs` 并检查 supervisor 返回结果；注意当前 `MediacrawlerSessionBackend.open_tabs()` 只是返回轻量 ready 元数据，不执行真实页面导航，因此不能把其 `ok=true` 单独当作“平台页面已打开”的证据；
   - 再次核验 health，并确认 preflight 有完整、可解释的平台结果；
   - 只有会话健康、预检导航/结果有效且 supervisor 检查均成功，才设 `phase=waiting_human` 并清空 `reason_code`。
3. `create_or_get` 失败、health 失败、`open_platform_tabs` 失败，任一失败都必须保持 `phase=session_unavailable`，并保留明确 `reason_code` / failure diagnostics。
4. 不允许忽略 `open_platform_tabs` 的返回值；失败必须被状态机消费。
5. nonce 轮换、phase、reason_code、session_ref、preflight、blocker_platforms、attempt_no 等字段应以旧 nonce 为 CAS 条件原子更新。若不能一次完成，则更新顺序必须保证任何中间态都不会错误开放 `confirm`。
6. retry 动作完成后，重新构造 interrupt payload 时必须从已持久化 manifest 读权威状态；worker 重放不得重新呈现旧的 session_ref / phase / available_actions。
7. `retry_check` 若发现会话不可用，应保持 `session_unavailable` 并提示重启会话，不能只把 phase 无条件设成 waiting_human。
8. `retry_gate` 重置 attempt_no 时保留历史审计；不能清空旧 attempt 的追踪信息。

**测试要求**：

- retry_session 成功：新 session health 正常、preflight 导航/结果完整、open_tabs supervisor 检查成功、manifest phase 变 waiting_human、nonce 更新；
- retry_session 的 `create_or_get` 失败：phase 仍为 session_unavailable，动作白名单不含 confirm；
- retry_session 的 open_tabs 失败：同上；
- health 在 open_tabs 之后丢失：仍不可开放 confirm；
- retry_check 在会话不可用时不得伪造 waiting_human；
- retry 之后模拟 LangGraph 节点重放，读取到的是最新持久化 phase/session_ref/nonce；
- stale nonce 的旧请求返回 409，不改变 manifest。

**验收**：点击“重启登录会话”后，如果浏览器没有真正可用，UI 仍明确显示不可用及重试原因；只有真实浏览器启动并成功打开目标页，才进入人工登录阶段。

### 阶段 3：修复 API checkpoint 解析与 login_gate 载荷强校验（P0-01）

**涉及文件**：

- `web/api_console.py`
- `web/login_gate_resume.py`
- `web/console_service.py`
- `agent_gate/web_controller.py`
- `tests/unit/test_login_gate_api.py`
- `tests/unit/test_api_console_runs.py` 或专门的 API resume 测试模块

**实现步骤**：

1. `POST /api/console/runs/{thread_id}/resume` 先读取服务端 pending gates，并识别请求关联的 run state。
2. 对 `waiting_human`：
   - 客户端传了 checkpoint：必须能匹配服务端实际挂起的 checkpoint；
   - 客户端未传 checkpoint 且只有一个 pending gate：服务端推断并回填 checkpoint；
   - 多个 pending gates 且未指定：返回 409，要求明确选择；
   - checkpoint 查询失败：返回 503，不能降级为普通布尔恢复。
3. 对 `failed/crashed`：保留已有失败重试语义，不要将“没有 pending gate”误判成“无法恢复”。这类任务通过现有状态机进入 `retry/--continue`，不进入 login_gate 专用 schema 校验。
4. 一旦服务端解析的真实 checkpoint 是 login_gate：
   - `value` 必须是 dict；
   - 校验 `checkpoint=login_gate`、`gate_id`、`gate_nonce`、`action`；
   - 按服务端 pending payload 校验 `available_actions`；
   - 校验 v1/v2 schema；
   - 非 dict（如 `true`、字符串、数组）返回 `422 INVALID_TYPE`。
5. 对其它 checkpoint，保持原来的 boolean/JSON value 契约。
6. API 不能只依靠请求 body 的 `checkpoint` 决定是否启动专用校验；必须以服务端读取的 pending interrupt 为准。
7. 只在所有前置校验通过后向 `console_service.resume_run()` 传递已解析的 checkpoint。避免 API 与 B controller 分别推断出不同结果。
8. 读取 pending gates 的异常处理要区分 `waiting_human` 与 `failed/crashed`：等待人工的 checkpoint 无法读取时 fail-closed；失败任务的 retry 依据原有 retry/checkpoint 规则处理。

**测试要求**：

- `checkpoint=null` + 唯一 login_gate + `value=true` → 422，`resume.json` 不存在/不变化；
- `checkpoint=null` + 唯一 login_gate + 正确结构化载荷 → 进入后续守卫；
- `checkpoint=null` + 唯一 ①/② gate + 原有 value → 保持兼容；
- 多挂起关卡且未指定 checkpoint → 409；
- 明确 checkpoint 与 pending 不匹配 → 409；
- pending 查询异常 + waiting_human → 503；
- failed/crashed 无 pending gate → 仍按既有失败重试路径工作；
- `action` 不在白名单、nonce 过期、gate_id 错误分别返回预期 422/409。

**验收**：任何 API 入口都无法用空 checkpoint + `true` 恢复 login_gate；无效请求不得写 mailbox、不得创建 resume attempt、不得启动 worker。

### 阶段 4：A/B 双链路正确豁免“草稿尚未产生”的检查（P0-02、P0-03）

**涉及文件**：

- `agent_gate/web_controller.py`
- `web/console_service.py`
- `web/gate_state.py`
- `scripts/resume_workflow.py`
- `tests/unit/test_console_gate_controller.py`
- `tests/unit/test_console_resume_guard.py`
- `tests/unit/test_resume_workflow_script.py`

**B 链路实现步骤**：

1. 在 `agent_gate.web_controller.resume_run()` 中从 `_resume_values()` 得到唯一匹配的 checkpoint；将**服务端解析后的 checkpoint**明确传递给 `_spawn_resume_drive()`，不要只保留客户端最初传入的 `None`。
2. 只有 `resolved_checkpoint == "login_gate"` 时，默认守卫使用 `cs._resume_draft_guard(tid, allow_missing_draft=True)`。
3. 其他 checkpoint 继续执行 `cs._resume_draft_guard(tid)`，保持①/②的安全约束。
4. 若 `draft_guard` 是显式注入的测试替身，应保持可注入性，但新增至少一组**不注入** `draft_guard` 的真实默认守卫测试。
5. 调整控制顺序：先解析 checkpoint 和 payload、再执行草稿守卫、Postgres 检查、launcher 检查；全部通过后才写 `resume.json`、启动 drive、追加 `resumes[]` 与 attempt 记录。
6. 若启动进程失败，应删除/作废本次 resume mailbox 内容，并在记录中留下失败状态；不得保留看起来已受理的有效 payload。

**A 链路实现步骤**：

1. 在 `scripts/resume_workflow.py` 的普通 interrupt resume 分支，完成 `match_interrupt()` 后按 `matched["checkpoint"]` 判定关卡类型。
2. 若是 `login_gate`，调用共用 `web.gate_state.resume_guard(thread_id, allow_missing_draft=True)`，复用 staging/正式草稿物理发现和 fail-closed 逻辑。
3. 若不是 login_gate，维持原来的 `assert_resume_ready(draft_path)` 严格检查。
4. 不要仅以 `draft_path is None` 判断没有草稿；必须由共用守卫确认 staging 和正式草稿目录都没有本任务产物。
5. CLI 的 `--continue` 失败重试路径维持原有语义，不要因为普通 login_gate 恢复修改而改变。

**测试矩阵**：

| controller | checkpoint | state.draft_path | 物理草稿 | 结果 |
|---|---|---|---|---|
| B | login_gate | 缺失 | staging/正式库均无 | 守卫通过，202，resume 记录追加 |
| B | login_gate | 缺失 | 找到有效草稿 | 运行完整守卫；守卫通过才继续 |
| B | login_gate | 缺失 | 找到损坏/占用草稿 | 409，不写有效 resume mailbox，不启动 drive |
| B | login_gate | 缺失 | 任务目录/草稿库不可读 | fail-closed，409，不启动 |
| A | login_gate | 缺失 | staging/正式库均无 | CLI exit code 0，继续到下一节点 |
| A | login_gate | 缺失 | 找到草稿但剪映运行/文件异常 | exit code 6，阻止恢复 |
| A/B | ①/② | 有/无 | 按各自原安全规则 | 不得被 login_gate 例外误伤 |

**验收**：B 和 A 两条入口都能恢复“尚未产出草稿”的 login_gate；一旦检测到真实草稿，仍保护剪映草稿不被并发改写。

### 阶段 5：移除五项人工勾选，升级 checklist schema v2（P0-09）

**涉及文件**：

- `nodes/storyline/node_login_gate.py`
- `web/human_gate_payload.py`
- `web/login_gate_resume.py`
- `web/console.html`
- `web/monitor.html`
- `tests/unit/test_login_gate_node.py`
- `tests/unit/test_login_gate_api.py`
- `tests/unit/test_console_login_gate_ui.py`
- `tests/integration/test_login_gate_human_loop.py`

#### 5.1 服务端改造

1. `CHECKLIST_SCHEMA_VERSION` 从 1 升到 2；新 manifest 的 `checklist_items=[]`。
2. 保留 `CHECKLIST_ITEMS` 常量以支持 v1 checkpoint 和历史任务回放。
3. `build_gate_manifest()` 将 schema version 与 items 写入任务级 manifest；`build_login_gate_payload()` 由该 manifest 决定，不得一律覆盖成当前版本。
4. `validate_resume_value()`：
   - 继续强校验 checkpoint、gate_id、gate_nonce、action；
   - v1 confirm 继续严格校验 `confirmed` 和五项全 true；
   - v2 confirm 不再要求 `confirmed/checks`；若老缓存前端带了这两个已知字段，允许接收但忽略其内容，不能让其产生放行效果；
   - 非 confirm action 仍拒绝携带 checks/confirmed（或按明确兼容策略忽略 v2 缓存字段，但不可改变动作语义）；
   - 未知字段仍返回 `UNKNOWN_FIELD`。
5. `operator_label` 改可空：空白/缺失时服务端记录 `anonymous`；长度和类型边界继续检查。该字段只供审计，不参与登录认证授权。
6. `ACTION_CONFIRM` 的执行仍须调用同 session 的 `verify_login`，每个平台结果必须为 `LOGGED_IN`。
7. `available_actions_for()` 保留 `session_unavailable` 不含 confirm 的限制，不采纳“confirm 恒可用”。
8. v2 的 `checklist_items` 为空不能导致 `available_actions` 默认扩大权限。

#### 5.2 关卡载荷与 UI 改造

`web/human_gate_payload.py`：

- 透传 payload 内的 `checklist_schema_version` 和 `checklist_items`；旧 checkpoint 缺字段时按 v1 默认值处理。
- 保留 `required_platforms`、`platform_urls`、`platform_states`、`preflight`、`phase`、`reason_code`、`attempt_no`、`max_attempts`、`available_actions`。
- 不透传 Cookie、identity token、session_ref、Profile 绝对路径。
- `action_hint` 改为按 phase/schema 生成，不再提示完成五项勾选。

`web/console.html`：

- v2：删除 `lg-check` 控件渲染；保留平台名称、预检状态、错误码、登录确认页链接。
- v1：根据 payload schema 保留旧勾选项，确保存量 checkpoint 可恢复。
- `buildLoginGateResumeValue()` 的 v2 confirm 不再构造 `checks`/`confirmed`；只提交 checkpoint、gate_id、gate_nonce、action、operator_label、operator_note。
- `operator_label` 默认填充 `operator` 或允许留空，由服务端归一。
- UI 提示：“人工勾选已取消；点击确认后，服务端将在同一浏览器会话中复核所有平台登录状态。”
- 动作只能来自服务端白名单。若列表缺失/为空，显示“当前关卡没有可用操作，请刷新状态或检查会话”，不得回退为通用动作列表。

#### 5.3 兼容与迁移

- 不批量改写正在运行的 LangGraph checkpoint。
- 老 v1 任务继续显示原清单并使用原校验；新任务创建 v2 payload。
- 服务端根据 checkpoint/manifest 中的 schema version 判定，不信任前端上报版本。
- 如发现旧浏览器页面缓存仍提交 `checks`/`confirmed`，v2 validator 忽略这两个已知字段，但继续验证 gate_id/nonce/action。
- 不增加 `LOGIN_GATE_SKIP_VERIFY` 之类跳过认证开关；本次不实现免复核。

**验收**：新任务不显示 checkbox；点击一次 confirm 即提交结构化载荷；服务端仍在同一 session 复核全部 required platforms；v1 存量任务继续可恢复。

### 阶段 6：统一创建台与监控页动作入口、修复错误反馈（P0-07、P1-01~P1-04）

**涉及文件**：

- `web/console.html`
- `web/monitor.html`
- 建议新增共享模块：`web/static/login_gate_ui.mjs`
- `web/human_gate_payload.py`
- `tests/unit/test_console_login_gate_ui.py`
- 前端相关 Node 测试（如需抽取纯逻辑）

**实现步骤**：

1. 抽取统一的 login_gate 动作/载荷/可用操作解析模块，供创建台和监控页复用，避免两个页面各自构造不同载荷。
2. 两个页面都通过 gates API 获取服务端 gate view；不自行生成 nonce、required_platforms 或动作白名单。
3. 创建台 v2 只显示平台状态、登录链接、phase 提示、轮次和动作按钮。
4. 监控页识别到 login_gate 时，不再使用“放行值(JSON，默认 true)”通用表单。推荐复用同一 login_gate 组件；若本期无法安全复用，则先隐藏通用恢复输入并提供“前往创建台处理登录关卡”链接。不得让用户继续提交 `true`。
5. **动作按钮直接提交**：点击“重启登录会话”就提交 `retry_session`；点击“确认恢复”就提交 `confirm`。如果决定保留“先选后提交”，必须把动作按钮改名为“选择此操作”，并在面板顶部显示当前选择，避免用户误以为已提交。
6. 提交时按钮进入 disabled/loading，防止重复提交；API 返回 202 后显示“已受理，正在恢复”，并跟随 SSE/状态刷新确认 worker 是否启动。
7. 422/409/503 必须在当前面板顶部显著展示：
   - 422：载荷/动作不合法，显示服务端错误码；
   - 409：关卡状态或 nonce 已变化，重新读取 gates 并刷新 nonce，不自动再次提交；
   - 503：checkpoint/DB/服务端不可达，提示先检查服务状态。
8. 不得将“HTTP 202”显示为“登录成功”。202 只表示恢复请求已受理；最终通过以 worker 完成同 session verify_login、更新 gate verdict 为准。
9. 在 `session_unavailable` 下直接显示原因和“重启登录会话”；不渲染 confirm。窗口真正可用之前不提示用户扫码。
10. v1 旧 checkpoint 继续按 schema 显示勾选区；v2 才隐藏勾选区。

**验收**：创建台和监控页相同行为、同一载荷结构；不存在通用 `true` 恢复 login_gate 的入口；所有错误在当前视口内可见。

### 阶段 7：补齐全链路测试与回归（P0-10、P1-05）

**必改/新增测试**：

| 测试文件 | 必须补齐的内容 |
|---|---|
| `tests/unit/test_login_gate_node.py` | phase/action 矩阵；session unavailable 不含 confirm；v1/v2 validator；operator_label 空值归一；同会话 verify_login 必须保留 |
| `tests/unit/test_login_gate_api.py` | v1/v2 payload；无勾选 v2 confirm；旧前端 checks 兼容；nonce 错误；未知 action；available_actions 空列表 |
| `tests/integration/test_login_gate_human_loop.py` | retry_session 成功/失败；open_tabs 失败；manifest 状态持久化；nonce 轮换；节点重放读取新状态 |
| `tests/unit/test_login_gate_supervisor.py` | backend 启动不健康不得 ready；lock conflict / startup failure 诊断正确 |
| `tests/integration/test_login_gate_supervisor_ipc.py` | 真实 IPC 协议的健康状态、失败状态和清理行为 |
| `tests/unit/test_console_gate_controller.py` | B login_gate 无注入 draft_guard 的默认恢复；确认无草稿可恢复；存在草稿时完整门禁继续执行 |
| `tests/unit/test_console_resume_guard.py` | 复用物理发现用例，增加 B login_gate、A login_gate 的调用/失败边界；目录不可读 fail-closed |
| `tests/unit/test_api_console_runs.py` 或新增 `tests/integration/test_login_gate_resume_api.py` | API 空 checkpoint 推断、raw bool 拒绝、无效请求无 mailbox 副作用、202 与 resumes 记录一致 |
| `tests/unit/test_console_login_gate_ui.py` | 改为断言 v2 无 checkbox、结构化载荷不含 checks/confirmed、v1 兼容、空白 allowlist 不扩大动作、动作按钮会提交 |
| `tests/integration/test_login_gate_topology.py` | 确认 gate pass 才进入检索，pending/self-loop、cancel/configuration_error 到 END 的拓扑不变 |

**必须增加的端到端场景**：

1. A 链路：模拟任务停在 login_gate、无 `draft_path`、无任何草稿产物；API/CLI 恢复成功，节点进入下一检索节点。
2. B 链路：模拟同样场景，完全不注入 `draft_guard`，走生产默认守卫；`resumes[]` 追加 attempt_id，drive 正常启动。
3. B 链路：无 `draft_path` 但 staging 中实际存在草稿，守卫仍检查草稿；不能因 login_gate 被跳过。
4. B 链路：草稿目录不可读时 fail-closed；`resume.json` 不残留为有效新载荷。
5. API：监控页请求 `checkpoint=null,value=true`，服务端解析到 login_gate 后返回 422，无进程启动。
6. session unavailable：confirm 在 UI/API 两层均不可用；retry_session 成功才切换到 waiting_human。
7. 同 session 全平台 `LOGGED_IN`：confirm 后 login_gate passed 并进入检索节点；任一平台未登录则 recheck_failed、attempt_no 增加、nonce 轮换。
8. 老 v1 checkpoint 使用旧 checklist 正常恢复；新 v2 checkpoint 不渲染 checklist 但服务端复核不变。

---

## 7. 自动化验证命令

> 以下命令为 Windows PowerShell 项目根目录执行。测试前确认虚拟环境和 Node.js 已安装。若项目的实际虚拟环境路径不同，应先按仓库运行说明核实；不要把环境路径猜测后直接执行。

### 7.1 本次改动相关测试

```powershell
.\.venv\Scripts\python.exe -m pytest `
  tests\unit\test_login_gate_node.py `
  tests\unit\test_login_gate_api.py `
  tests\unit\test_login_gate_supervisor.py `
  tests\integration\test_login_gate_human_loop.py `
  tests\integration\test_login_gate_supervisor_ipc.py `
  tests\unit\test_console_gate_controller.py `
  tests\unit\test_console_resume_guard.py `
  tests\unit\test_console_login_gate_ui.py `
  -q
```

新增的 `tests/integration/test_login_gate_resume_api.py` 若采用该文件名，应将其追加到上面的 pytest 命令。

### 7.2 API 与控制器专项测试

```powershell
.\.venv\Scripts\python.exe -m pytest `
  tests\unit\test_api_console_runs.py `
  tests\unit\test_console_resume.py `
  tests\unit\test_console_gate_controller.py `
  tests\unit\test_console_resume_guard.py `
  -q
```

### 7.3 创建台/监控页前端逻辑测试

```powershell
node --test web/tests/workflow_console.test.mjs
node --test web/tests/workflow_monitor.test.mjs
```

若新增 `web/tests/login_gate_ui.test.mjs`，也必须在 CI 中执行，并由 pytest 包装器纳入统一测试入口，避免本地手动运行后 CI 漏掉。

### 7.4 完整回归

```powershell
.\.venv\Scripts\python.exe -m pytest tests -q
```

若存在被 skip 的 Node 测试，必须检查 skip 原因并在有 Node 的 CI 环境执行；不能把“Node 缺失导致跳过”写成前端测试已通过。

### 7.5 代码质量与静态检查

按仓库现有配置执行格式化、lint、类型检查和导入检查；不要在本次计划中引入未经仓库配置确认的新工具或全局版本升级。至少检查：

- Python import、类型和异常分支；
- `console.html` / `monitor.html` 的 module script 语法；
- JSON schema / resume mailbox 兼容性；
- Windows 路径、子进程清理、SelectorEventLoop 现有行为无回归。

---

## 8. 真机端到端验收

### 8.1 环境准备

1. 确保只运行一个需要 MediaCrawler 登录浏览器的任务，除非已经验证多 session 调度方案支持并发。
2. 确认 supervisor 健康、CDP 端口监听、MediaCrawler 子进程和浏览器 Context 可用。
3. 确认 session lock / CDP lock 处于合法持有状态；不要手工删除活动锁。
4. 确认预检阶段真实打开了目标平台页面，任务专用浏览器窗口可见且页面可操作；当前 `open_platform_tabs()` 的 ready 元数据本身不等于真实页面已打开。
5. 确认小红书、抖音、快手、B站账号登录流程可在该任务专用浏览器窗口中操作。
6. 任务输出目录和剪映正式草稿目录可读；剪映没有与恢复中的草稿并发写入。

### 8.2 主流程：健康会话 + 一键确认

- [ ] 新建任务，等待进入 `storyline_login_gate`。
- [ ] 新版 UI 不出现五项勾选框；平台状态、预检错误、登录页链接正常显示。
- [ ] 确认 phase 为 `waiting_human`，available_actions 包含 confirm。
- [ ] 在任务专用浏览器窗口完成所有 required platforms 的登录。
- [ ] 点击一次“确认恢复”；网络请求载荷包含 checkpoint、gate_id、gate_nonce、action，不包含 v2 必需的 checks/confirmed。
- [ ] API 返回 202，`console_run.json.resumes[]` 有 attempt_id；这只表示受理，不直接等同登录通过。
- [ ] worker 在同一 session 对每个平台调用 `verify_login(interactive=False)`。
- [ ] 所有 required platforms 均为 `LOGGED_IN`，manifest / state 进入 passed。
- [ ] 图按现有拓扑进入 `storyline_search_web_topic`，后续文案链正常继续。

### 8.3 异常流程：浏览器会话不可用

- [ ] 制造/模拟 supervisor startup failure 或 CDP 不可用。
- [ ] registry 不得先显示虚假的 ready；phase 为 `session_unavailable`。
- [ ] UI 不显示 confirm；只显示 retry_session / cancel。
- [ ] 点击 retry_session；若重建仍失败，phase 保持 session_unavailable，reason_code 明确，不增加 confirm attempt_no。
- [ ] 当新 session health 和 open_platform_tabs 均成功后，phase 才变为 waiting_human，并更新 nonce。
- [ ] 旧 nonce 请求被 409 拒绝；刷新 UI 后能读取新 nonce。

### 8.4 异常流程：草稿守卫

- [ ] 无 `draft_path`、无 staging/正式草稿产物：A/B 都可恢复。
- [ ] 无 `draft_path`、有 staging 草稿：完整守卫执行；剪映打开/文件损坏/目录被占用时阻止恢复。
- [ ] 无 `draft_path`、有正式草稿：同样执行完整守卫。
- [ ] 目录权限不足/无法扫描：fail-closed。
- [ ] ①/② 原本依赖草稿的恢复仍保持严格守卫。

### 8.5 入口一致性

- [ ] 创建台和监控页都能识别 login_gate。
- [ ] 监控页不再允许通过通用 JSON `true` 恢复 login_gate。
- [ ] 两个页面展示的 phase、attempt_no、available_actions、reason_code 一致。
- [ ] 409 后刷新 nonce；422 显示具体字段/动作错误；503 明确提示服务端/数据库问题。

---

## 9. 部署、回滚与现场遗留任务处置

### 9.1 部署前检查

- [ ] 所有阶段的 pytest 与 Node 测试通过；无关键测试被环境缺失而跳过。
- [ ] `main` 与部署代码版本一致；A/B 恢复 worker 与 Web API 不允许跨版本混跑。
- [ ] 新代码可读取旧 v1 checkpoint；新建任务才生成 v2。
- [ ] 没有对既有 checkpoint、manifest、resume mailbox 做破坏性批量迁移。
- [ ] 部署前记录当前运行中任务；不在活跃 login_gate 恢复过程中滚动替换 worker 代码。

### 9.2 回滚策略

1. 通过 Git 回滚代码到已验证版本，不手工改写 PostgreSQL checkpoint。
2. 不批量删除 `outputs/.login_supervisor/`、profile、locks、registry 或 mailbox；这些可能包含其他任务仍在使用的会话信息。
3. 回滚前停止/等待使用新 schema 的活跃任务，避免新旧 Web 与 Worker 混用。
4. 若需要回退 checklist UI，恢复 schema v1 展示/校验逻辑；不得通过删除 server-side verify_login 来快速回滚。
5. 回滚后运行 login_gate、A/B resume、draft guard 相关测试，再执行一个新任务验证。

### 9.3 原现场任务 `console-58cb4156295c` 的建议处置

原文中的现场任务已出现 `session_unavailable`、浏览器会话不可用和恢复路径缺陷。修复代码部署前：

1. 不要继续重复点击确认恢复；不要伪造 `draft_path`；不要直接编辑 `console_run.json` 或 `agent_gate/resume.json`。
2. 若任务仍需保留，先导出其 checkpoint、manifest、attempt 与日志证据，脱敏保存。
3. 在确认不会影响其他活动任务后，按应用提供的 Cancel 流程结束该任务；取消不应通过恢复守卫。
4. 在检查 supervisor 健康、CDP 锁和全局 MediaCrawler lock 后，再创建新任务。若底层会话问题未解决，新任务仍可能复现 `session_unavailable`。
5. 新代码部署并通过验收后，重新运行任务验证全链路。

---

## 10. 原文执行内容保留与整合清单

以下列出原文的重要内容在本修订计划中的承接位置，供执行时逐项核对，防止重写遗漏：

| 原文内容 | 本计划承接位置 | 处理方式 |
|---|---|---|
| Thread ID / Workflow attempt / waiting_human 现场状态 | §1.3、§9.3 | 保留为现场记录，不宣称本次独立复验 |
| manifest phase=`session_unavailable`、reason_code | §2.1、§5.6、§8.3 | 保留并作为服务端动作白名单依据 |
| 4 平台 CHECK_ERROR / LOGIN_CHECK_FAILED | §2.2、§8.1、§8.3 | 保留，补充会话启动失败诊断要求 |
| open_platform_tabs 返回 SESSION_BACKEND_FAILED | §2.2、§3.1、§3.2 | 保留并补足 backend ready 假阳性、retry 忽略返回值问题 |
| browser_pid=0、process_alive=false、9222 无监听 | §2.2、§6 阶段0 | 保留为“没有可用会话”的证据，修正“必然是启动后退出”的推断 |
| phase 决定 available_actions | §2.1、§5.6 | 保留，不允许 UI 扩权 |
| 422 ACTION_NOT_ALLOWED 和前端固定 confirm | §2.1、§3.4、阶段6 | 保留并修正空 allowlist 处理 |
| 前端错误写入 resumeErr 小字 | §2.1、阶段6 | 保留并提升错误可见性 |
| 第一轮“先点重启登录会话”的恢复建议 | §2.5、阶段2、§8.3 | 保留动作，但要求按钮真正提交且后端持久化状态正确 |
| 9222 / registry / mailbox 诊断命令 | 阶段0 | 保留并补充进程树、锁文件检查 |
| 多会话共用 CDP/Profile 的并发假设 | §2.2、§3.1、P2-01 | 保留为待验证假设，不直接按它改造端口策略 |
| 监控页 `/` 通用 resume 面板 | §2.4、§5.3、阶段6 | 保留并修复 checkpoint 空值导致的校验绕过 |
| B 链路 draft guard 409 | §2.3、§5.4、阶段4 | 保留，采用物理扫描的 allow_missing_draft，不做无条件 bypass |
| `resume.json` 写入但 resumes 为空的现场差异 | §2.4、§3.3、阶段4 | 保留并补充“守卫前写 mailbox”的事务顺序修复 |
| A 链路 `scripts/resume_workflow.py` 同样有草稿守卫 | 阶段4 | 保留并落实 A/B 双链路一致行为 |
| 创建台动作按钮只选中、不提交 | §2.5、阶段6 | 保留，建议改成点击即提交 |
| 取消任务是独立出口 | §2.4、§9.3 | 保留，现场任务不建议伪造 resume 绕过守卫 |
| P0-1~P0-6 / P1-1~P1-4 原修复项 | §4、阶段1~7 | 全部吸收；修正 P0-5 恒开放 confirm 的错误方案，并补充额外 P0 |
| 移除五项勾选 | §5.5、阶段5 | 保留；明确保留服务端同 session verify_login |
| `verify_login(interactive=False)` 逐平台认证复核 | §5.1、§5.5、§8.2 | 保留为最终放行证据 |
| operator_label 必填可能阻碍一键确认 | §5.5、阶段5 | 保留并改可空/默认值，明确其不是认证字段 |
| schema v1/v2 兼容 | §5.5、阶段5、§9 | 保留并补足从 checkpoint payload 派生版本的要求 |
| 监控页 login_gate 专用载荷 | §5.3、阶段6 | 保留，要求与创建台共享组件或 fail-safe 跳转 |
| attempt_no / nonce 轮换 / max_attempts | §5.6、阶段2、阶段7、§8 | 保留并加入状态持久化测试 |
| 真机验收清单 | §8 | 完整保留并扩展 A/B、会话、草稿守卫和入口一致性 |
| 不要伪造 draft_path 或手改 console_run.json | §5.4、§9.3 | 保留为明确禁止事项 |

---

## 11. 最终交付标准（Definition of Done）

本次修复只有同时满足以下条件才允许关闭：

- [ ] supervisor 不会把启动失败或 CDP 不可用的 MediaCrawler session 标成 ready。
- [ ] retry_session 会检查健康状态和平台页打开结果，并原子持久化新的 phase、reason、session_ref、nonce。
- [ ] session_unavailable 时服务端与前端都不允许 confirm；不会因为无勾选而放宽动作授权。
- [ ] API 按服务端 pending checkpoint 解析恢复目标；空 checkpoint 不能绕过 login_gate 强校验。
- [ ] login_gate 的 `value=true` / 非 dict 载荷返回 422；无效请求不写 mailbox、不启动 worker、不新增成功 resume 记录。
- [ ] B 链路 login_gate 恢复走共用 `allow_missing_draft=True` 物理草稿检查。
- [ ] A 链路 login_gate 恢复也使用同一物理草稿检查；①/② 的严格草稿守卫没有被放宽。
- [ ] mailbox 写入时机调整为前置验证通过之后；启动失败不遗留有效的脏 resume payload。
- [ ] 新 schema v2 不再展示人工五项勾选，旧 v1 checkpoint 仍可恢复。
- [ ] 所有 confirm 最终仍由服务端同一 session 对全部 required platforms 执行 `verify_login`，全绿才 pass。
- [ ] 创建台与监控页共用/遵守相同的 gate schema、phase、available_actions 和 nonce；监控页不能再用通用 JSON true 恢复 login_gate。
- [ ] 422/409/503 错误明确显示；409 后刷新 gate 状态和 nonce，不自动重放用户动作。
- [ ] 补齐 API→controller→default guard→worker 的 A/B 生产路径测试；不再以节点级 fake 测试替代全链路验收。
- [ ] 本次相关测试、完整 pytest、Node 前端测试通过；真机端到端完成 §8 清单。
- [ ] 部署和回滚说明、现场诊断记录、修复前后状态差异均已归档。

**最终判定原则**：一键操作减少的是用户的重复勾选和页面操作；它不减少服务端的身份验证、会话健康检查、nonce 防重放、checkpoint 匹配、草稿安全守卫或动作白名单约束。

---

## 12. 代码审查参考链接

- 原根因分析文档：<https://github.com/wayyet/auto-video-editor/blob/main/docs/%E7%AC%AC14%E6%9C%9F%E5%BC%80%E5%8F%91/%E7%99%BB%E5%BD%95%E5%85%B3%E5%8D%A1%E5%8B%BE%E9%80%89%E5%90%8E%E7%A1%AE%E8%AE%A4%E6%81%A2%E5%A4%8D%E6%97%A0%E5%8F%8D%E5%BA%94_%E6%A0%B9%E5%9B%A0%E5%88%86%E6%9E%90-20261212.md>
- 审查基线 commit：<https://github.com/wayyet/auto-video-editor/commit/9045adb0087d6c362895a819e83db68811c03902>
- [node_login_gate.py](https://github.com/wayyet/auto-video-editor/blob/main/nodes/storyline/node_login_gate.py)
- [api_console.py](https://github.com/wayyet/auto-video-editor/blob/main/web/api_console.py)
- [login_gate_resume.py](https://github.com/wayyet/auto-video-editor/blob/main/web/login_gate_resume.py)
- [human_gate_payload.py](https://github.com/wayyet/auto-video-editor/blob/main/web/human_gate_payload.py)
- [console.html](https://github.com/wayyet/auto-video-editor/blob/main/web/console.html)
- [monitor.html](https://github.com/wayyet/auto-video-editor/blob/main/web/monitor.html)
- [web_controller.py](https://github.com/wayyet/auto-video-editor/blob/main/agent_gate/web_controller.py)
- [console_service.py](https://github.com/wayyet/auto-video-editor/blob/main/web/console_service.py)
- [gate_state.py](https://github.com/wayyet/auto-video-editor/blob/main/web/gate_state.py)
- [resume_workflow.py](https://github.com/wayyet/auto-video-editor/blob/main/scripts/resume_workflow.py)
- [mc_backend.py](https://github.com/wayyet/auto-video-editor/blob/main/login_gate/mc_backend.py)
- [session_supervisor.py](https://github.com/wayyet/auto-video-editor/blob/main/login_gate/session_supervisor.py)
- [mediacrawler_client.py](https://github.com/wayyet/auto-video-editor/blob/main/storyline_capabilities/mediacrawler_client.py)
- [test_login_gate_human_loop.py](https://github.com/wayyet/auto-video-editor/blob/main/tests/integration/test_login_gate_human_loop.py)
- [test_console_gate_controller.py](https://github.com/wayyet/auto-video-editor/blob/main/tests/unit/test_console_gate_controller.py)
- [test_console_resume_guard.py](https://github.com/wayyet/auto-video-editor/blob/main/tests/unit/test_console_resume_guard.py)
- [test_console_login_gate_ui.py](https://github.com/wayyet/auto-video-editor/blob/main/tests/unit/test_console_login_gate_ui.py)
- [test_login_gate_api.py](https://github.com/wayyet/auto-video-editor/blob/main/tests/unit/test_login_gate_api.py)
- [test_login_gate_node.py](https://github.com/wayyet/auto-video-editor/blob/main/tests/unit/test_login_gate_node.py)

---

## 13. 实施记录(2026-12-12 执行)

> 基线与本文档一致:分支 `main`,执行前 HEAD `9045adb0087d6c362895a819e83db68811c03902`;执行后仅代码/测试改动 + 本节记录,未改数据库与现场任务。

### 13.1 按阶段落地内容

| 阶段 | 涉及文件 | 实际改动 |
|---|---|---|
| 1(P0-04) | `login_gate/mc_backend.py`、`login_gate/session_supervisor.py` | `start()` 改为显式 `session._start()`(此前只调 `__enter__`,子进程根本没启动)并立刻做 health 探测;未就绪返回结构化失败(`failure_category`/`failure_code`/`phase`/`returncode`/`stderr_tail`/`cdp_port`/`lock_busy`/`cdp_lock_busy`)并 close 释放锁;`create_or_get` 不再把失败启动登记为 `ready`/`process_alive=true`,改记 `unavailable` + 诊断;锁冲突映射 `SESSION_LOCK_BUSY` / `CDP_LOCK_BUSY`;`_resolve` 失败保留真实 failure_code |
| 2(P0-05) | `nodes/storyline/node_login_gate.py` | `retry_session` 原子迁移:close → create_or_get → health → 预检分类 → open_tabs → 再核 health,全绿才 `waiting_human`;任一失败保持 `session_unavailable` 并写结构化失败;phase/reason/session_ref/preflight 以旧 nonce 为 CAS 条件先落盘再轮换 nonce,CAS 失败返回 `GATE_STATE_STALE`;`retry_check` 会话不可用时不再伪造 `waiting_human`;`retry_gate` 补落盘 phase/reason |
| 3(P0-01) | `web/api_console.py`、`web/login_gate_resume.py` | resume 端点先读服务端 pending gates:空 checkpoint 唯一关卡自动补齐、多关卡 409、显式关卡不匹配 409、等待态取数失败 503、failed/crashed 无挂起仍走原重试;解析为 `login_gate` 时强制 dict + gate_id/nonce/action + 服务端白名单校验;`available_actions` 存在即权威,空数组 fail-closed(仅 cancel 逃生);operator_label 空值归一 `anonymous` |
| 4(P0-02/03/06) | `agent_gate/web_controller.py`、`web/console_service.py`、`web/gate_state.py`、`scripts/resume_workflow.py` | `_resume_values` 返回服务端解析出的 checkpoint 并向下传;`login_gate` 默认守卫用 `allow_missing_draft=True`(物理扫描 staging/正式库),①/② 保持严格;`resume.json` 移到守卫/Postgres/launcher 全部通过后写入,spawn 失败即删除;抽出 `resume_guard_from_values` 供 A 链路复用(fail-closed 与审计 note 一致) |
| 5(P0-09) | `node_login_gate.py`、`web/human_gate_payload.py` | `CHECKLIST_SCHEMA_VERSION=2`,新 manifest 写空 `checklist_items`;payload 版本取自任务 manifest(缺字段按 v1),v1 存量仍要五项全 true;v2 confirm 容忍旧缓存 `checks`/`confirmed` 但忽略;gate view 透传 schema 版本与勾选项,`action_hint` 按 phase 生成 |
| 6(P0-07/P1-01~04) | `web/console.html`、`web/monitor.html` | 动作按钮点击即提交(不再"先选后提交");空白名单不回退默认授权,显示"无可用操作";错误在面板顶部 banner 展示,409 只刷新 nonce 不自动重放;operator 默认 `operator` 且可留空;监控页识别 login_gate 后禁用通用表单 + "前往创建台"入口,并拦截 `value=true` |
| 7(P0-10/P1-05) | 见 13.2 | 补齐 v1/v2 校验、API 推断与拒绝、retry 迁移、默认守卫与 mailbox 时序、CLI 双分支守卫等用例 |

### 13.2 新增/更新测试

- 新增 `tests/integration/test_login_gate_resume_api.py`(12 例):空 checkpoint 推断、`value=true` → 422、v1 仍要 checks、多关卡/不匹配 409、取数失败 503、failed 重试放行、空白名单 fail-closed、cancel 逃生。
- `tests/unit/test_login_gate_supervisor.py`(+5):真启动、启动失败不 ready、SESSION_LOCK_BUSY/CDP_LOCK_BUSY 区分、启动异常结构化。
- `tests/integration/test_login_gate_human_loop.py`(+7):retry_session 成功落盘、create/open_tabs/health 失败保持 unavailable、retry_check 不伪造 waiting_human、CAS 过期返回 GATE_STATE_STALE。
- `tests/unit/test_console_gate_controller.py`(+6):login_gate 默认守卫 `allow_missing_draft=True`、① 仍严格、守卫失败/启动失败不留 mailbox、空 checkpoint 审计写解析结果。
- `tests/unit/test_resume_workflow_script.py`(+3):A 链路 login_gate 走共用守卫、① 保持严格、守卫失败退出码 6。
- `tests/unit/test_login_gate_node.py`、`test_login_gate_api.py`、`test_console_login_gate_ui.py`:改为 v2 无勾选契约 + v1 兼容断言。

### 13.3 验证结果

- `pytest`(文档 §7.1 相关 11 个文件):**157 passed**。
- `pytest`(受影响 console/API/只读边界等 7 个文件,含 `test_api_console_runs.py`):**168 passed**。
- `pytest tests/unit` 全量:进度 100% 无失败用例;进程退出码非 0 来自环境 `safe-delete` 拦截 pytest 临时目录批量清理(既有环境问题,与本次改动无关)。
- `node --test web/tests/workflow_console.test.mjs web/tests/workflow_monitor.test.mjs`:**52 passed**。
- `console.html` / `monitor.html` 内联 module 脚本经 `node --check` 语法通过;改动 Python 文件 `compileall` + AST 解析通过。

### 13.4 未完成/遗留

- §8 真机端到端未执行(需可见浏览器会话、剪映与真实现场任务);现场任务 `console-58cb4156295c` 未按 §9.3 处置(未取消、未改库、未伪造 resume)。
- 阶段 7 的"API → controller → 默认守卫 → 真实 worker 启动"仍以 `Popen` 桩验证,未在真实 drive 进程跑通。
- P2-01(单浏览器租约/排队策略)、P2-02(抽取共享 `login_gate_ui` 模块)未实施:创建台与监控页仍是两套实现,监控页本期只做 fail-safe 跳转。


