# Console「已就绪未启动（prepared）」卡住问题：审查结论与设计执行计划

> 文档版本：v2.0  
> 编制日期：2026-12-07  
> 依据材料：`console-cf2d5d005d6a_prepared_stuck_analysis.md`  
> 目标 Thread ID：`console-cf2d5d005d6a`  
> 适用范围：Console 创建任务、启动 Agent Gate、PostgreSQL 历史记录、执行事件及查看模式 UI  
> 本文定位：问题复核、修复设计、分阶段执行与验收清单；不是已经执行完毕的变更记录。

---

## 1. 执行摘要

### 1.1 当前最可信的判断

附件提供的现场信息能够支持以下判断：该任务的创建请求最终返回了 HTTP 503；任务目录中存在输入素材、`initial_state.json`、`console_run.json` 和 `operator/`；`console_run.json` 当前记录为 `prepared`；现场没有发现 `drive.log`；监控页面能查询到该 Thread，但没有执行事件。

因此，**任务很可能在“准备记录已持久化”之后、子进程启动之前失败**。`CONSOLE_AGENT_GATE_MCODE_CONFIG` 未配置，而 `CONSOLE_AGENT_GATE_REQUIRE_MCODE_LOCK` 默认为 `True`，是目前最值得优先验证的失败原因。

但现有材料尚不足以把“失败点确定为 `_validate_launcher`”或“准确错误就是缺少 MCode 锁定配置”写成已证实事实。附件没有提供 503 响应体、应用层异常堆栈、目标 PostgreSQL 行的实际查询结果，也没有提供对应代码版本或 commit。新版计划将这两项保留为**高优先级待证假设**，通过现场证据完成闭环。

### 1.2 核心工程问题

即使 MCode 配置缺失是本次直接原因，长期卡在 `prepared` 的根本工程问题仍是状态机和失败补偿设计不完整：

1. `prepare_run` 已将任务登记为 `prepared`。
2. 启动预检或 spawn 前阶段发生异常。
3. 失败路径没有可靠地把 PostgreSQL 主记录、运行目录元数据和执行事件收敛到一致状态。
4. 已存在的 `prepared` 记录又缺少明确的重新启动入口。
5. 用户看到一条长期存在、无执行事件、无法从 UI 继续推进的记录。

**修复重点不能只停留在补一个环境变量。** 必须同时补齐失败状态收敛、幂等启动/重试、状态一致性、可观测性和回归测试。

### 1.3 优先级结论

| 优先级 | 工作项 | 影响范围 | 处理原则 |
|---|---|---|---|
| P0 | 取证并确认 503 的真实错误、当前运行进程的有效配置、PG 主记录 | 决定本次任务是否确因 MCode 配置失败，避免误删或误改配置 | 先只读取证，不先删除任务 |
| P0 | 恢复任务启动能力或安全地重建任务 | 影响当前用户任务能否执行 | 配置验证通过后优先提供同 Thread 安全重试；若当前代码确无入口，再创建新任务，旧记录保留审计 |
| P1 | 启动失败时统一收敛状态 | 所有 Agent、所有启动前异常 | PG 主记录必须进入明确失败状态，错误阶段和错误原因可查询 |
| P1 | 为 `prepared` 提供显式、幂等的启动入口 | 所有准备成功但尚未启动的任务 | 同一 Thread 可安全重新发起，防止重复 spawn |
| P1 | 建立 PG、文件元数据和事件之间的一致性规则 | 历史列表、监控详情、执行事件 | 明确唯一事实来源，禁止各层独立维护互相矛盾的状态 |
| P2 | 修复查看模式按钮的视觉/交互不一致 | Console 查看模式 | `disabled` 属性、视觉样式和提示语必须一致 |
| P2 | 增强日志、事件和启动阶段诊断 | 后续所有启动故障 | 能直接定位失败阶段，不依赖目录文件是否存在进行反推 |

---

## 2. 审查范围、证据等级与限制

### 2.1 本次审查依据

本次直接审查的材料是附件《console-cf2d5d005d6a「已就绪未启动」卡住根因分析》。其中列出的目录状态、日志行、配置默认值、函数名、代码行号和 API 行为，均按附件原文记录。

本次没有收到以下材料：

- 与该分析对应的仓库代码快照或 commit SHA；
- `agent_gate/web_controller.py`、`console_service.py`、`api_console.py`、`config.py` 的实际文件内容；
- `start_production.ps1` 对应版本；
- `POST /api/console/runs` 的 503 响应体及应用层堆栈；
- 目标 Thread 在 `workflow_history_runs` 中的实际查询结果；
- 运行中服务进程的有效环境变量快照。

所以，本次可以完成**文档内部的完整性、一致性、因果逻辑和执行方案审查**；不能在没有源码与运行证据的情况下，宣称已独立验证附件所引用的具体代码行及函数实现。

### 2.2 证据等级

| 等级 | 定义 | 本文用法 |
|---|---|---|
| A：现场直接证据 | 附件明确列出文件、日志、截图或查询结果 | 可作为已观察事实，但仍以原始文件未被篡改为前提 |
| B：代码/配置自述 | 附件引用了源码路径、行号、默认值或调用顺序，但未附源码 | 可作为待源码复核的代码事实，不等同于本次独立验证 |
| C：强推断 | 多项现象与代码自述相符，但缺少直接异常信息 | 可确定排查优先级，不可写成最终根因 |
| D：待确认 | 需要响应体、数据库查询、进程配置或 UI 实测 | 必须在执行阶段补证 |

### 2.3 已观察到的现场信息

以下内容来自附件，不代表本次重新访问了用户机器：

| 项目 | 附件记录 | 判断 |
|---|---|---|
| Thread | `console-cf2d5d005d6a` | 目标任务标识 |
| 输入素材 | 2 个 MOV，总计约 82.6 MB | 准备阶段至少已保存部分输入文件 |
| `console_run.json` | 存在，`status: "prepared"`，没有 `error` 字段 | 文件侧状态未收敛到失败 |
| `initial_state.json` | 存在 | 准备阶段已生成初始状态文件 |
| `inputs/` | 存在，`0001.mov` 约 55.2 MB、`0002.mov` 约 27.4 MB | 输入落盘完成的证据 |
| `drafts/` | 存在 | 准备阶段创建了草稿目录 |
| `operator/` | 存在，含 `.mcp.json`、`.claude/settings.json`、`AGENTS.md`、`CLAUDE.md`、`mcode.lock.snippet.yaml` | 操作员目录及配置片段已生成；生成阶段必须由源码确认 |
| `drive.log` | 未发现 | 支持“未到达打开该日志文件的代码位置”的判断，但不能单独证明未 spawn |
| HTTP 请求 | `POST /api/console/runs` 返回 503 | 请求没有按成功创建/启动的预期返回 |
| 历史查询 | `GET /api/console/runs?limit=50` 返回 200，列表可见该 Thread | 历史列表可读；不单独证明 PG 记录的每个字段值 |
| 执行事件 | 页面显示无事件，事件表为空 | 当前页面未展示执行事件；仍需核对事件存储层 |

### 2.4 时间与时区

附件记录 `created_at=2026-12-06T15:42:39+00:00`。按 UTC+08:00 换算为 `2026-12-06 23:42:39`。分析和排查记录应统一使用带时区的 ISO 8601 时间，避免把日志文件名中的时间、服务启动时间和任务创建时间混为一谈。

---

## 3. 原分析文档的完整性、一致性与正确性审查

### 3.1 必须修正的问题

| 编号 | 优先级 | 原文问题 | 影响范围 | 更优解决方案 |
|---|---|---|---|---|
| F-01 | P0 | **`operator/` 的生成阶段前后矛盾。** §2.3 将 `_prepare_operator_project` 放在 `start_run` 中；§4 又把生成 `operator/` 写在 `prepare_run` 的子步骤中。 | 直接影响用 `operator/` 存在来推断 `start_run` 已执行到哪一步，可能导致错误锁定失败位置。 | 对照同一 commit 的实际调用图，明确 `operator/` 究竟由 `prepare_run` 还是 `start_run` 创建；统一所有流程图和证据解释。 |
| F-02 | P0 | **`prepared` 的语义定义过强。** 原文称 `prepared` 代表“前置条件全部满足”，但启动流程仍会在其后执行 `_validate_launcher`、`_drive_argv` 等可能失败的预检。 | 状态标签误导用户和排查人员；容易把“素材准备完成”误读为“已具备启动条件”。 | 将 `prepared` 定义为“运行数据已持久化、尚未确认启动”；只有启动预检通过并进入启动阶段后，才进入 `starting`。 |
| F-03 | P0 | **把 503 与缺少 MCode lock 配置之间的关系写得过于确定。** 503 只证明 HTTP 状态码，不直接证明异常文本和抛错函数。 | 可能修错配置，忽略 PG 瞬时不可达、CLI 解析失败、初始状态校验失败或其他启动前异常。 | 获取浏览器 Network 响应体、服务端异常堆栈和有效配置；将 `_validate_launcher` 与 `CONSOLE_AGENT_GATE_MCODE_CONFIG` 结论升级为已证实前必须有直接证据。 |
| F-04 | P1 | **`drive.log` 不存在被用于证明“从未 spawn”。** 若代码确实先打开日志文件再调用 `Popen`，缺文件可说明未到达日志打开位置；但它本身不是子进程状态证据。路径差异、清理、运行目录映射错误也可能造成缺失。 | 可能错误排除“已 spawn 后异常退出”或“日志写到其他目录”的情况。 | 同时检查 PID/进程、启动事件、worker 状态、准确日志路径、文件创建时间；将 `drive.log` 作为辅助证据。 |
| F-05 | P1 | **“PG 主记录确实停在 prepared”没有现场 SQL 结果支撑。** 附件有文件 JSON 和历史列表查询结果，但未展示该行实际字段值。 | 无法排除文件元数据与 PG 记录不同步；可能修错数据源。 | 查询 `workflow_history_runs` 中目标 Thread 的 `status/error/created_at` 及更新时间；将 PG、JSON、事件三方结果并列。 |
| F-06 | P1 | **失败补偿建议不够完整。** 只提出在 `except` 中同步 `failed`，未定义多类异常、二次写库失败、文件同步失败、并发重试和进程已启动但确认失败时的行为。 | 可能从 `prepared` 僵尸变成 PG/文件状态不一致，或重试产生重复 worker。 | 实现统一的启动失败收敛函数、幂等状态迁移、启动锁/版本条件更新、阶段化错误码及补偿日志。 |
| F-07 | P1 | **“只能删除、无法续命”是当前 UI/API 能力描述，不等于唯一正确处理方案。** 原文直接建议删除重建，但没有评估增加启动入口或安全重试的可行性。 | 可能丢失任务素材、历史证据和审计记录；还会产生新的 Thread，切断原记录追踪。 | 先保留原任务并取证；优先设计同 Thread 的显式启动/重试入口。只有确认当前版本无安全重试能力且业务决定放弃原记录时，才清理旧任务。 |
| F-08 | P1 | **环境变量排查方式不准确。** 原文提出可通过 `Get-Process -Id 19132` 后读取其环境；标准 PowerShell `Get-Process` 对象并不直接提供目标进程完整环境变量块。 | 容易得到当前 PowerShell 会话的变量，却误认为是服务进程的有效值。 | 通过启动脚本/服务管理器的实际注入配置、启动时脱敏日志或受控诊断接口确认服务进程配置；`Get-ChildItem Env:` 只能证明当前 shell 的环境。 |
| F-09 | P1 | **CLI 缺失与配置缺失被放在相近阶段，步骤定位不够精确。** 原文调用顺序把 `_validate_launcher` 放在 `_drive_argv` 之前，但候选原因表把 CLI 不存在概括为 launcher 环节失败。 | 无法精确定位失败阶段，也会降低日志和回归测试的针对性。 | 分别验证 lock 配置校验、CLI 路径解析、可执行文件存在性、参数构造和 `Popen`；每一步记录 `phase` 与 `error_code`。 |
| F-10 | P2 | **UI 问题仅凭按钮蓝色外观推断。** 原文同时指出 `disabled` 应由 `VIEW_MODE` 控制，但没有 DOM 属性、事件行为或 CSS 计算结果。 | 可能把 CSS 样式缺陷误判为交互逻辑缺陷，或反之。 | 实测 `VIEW_MODE`、按钮 `disabled` 属性、点击事件是否执行、键盘触发是否生效，再分别修复状态逻辑与样式。 |
| F-11 | P2 | **缺少启动阶段事件与诊断字段。** 页面只有“无事件”，无法区分尚未请求启动、预检失败、spawn 失败、worker 没有回报或事件入库失败。 | 后续同类问题只能依赖文件是否存在和访问日志反推。 | 增加结构化阶段日志与持久化事件，至少覆盖创建、预检开始/失败、spawn 成功/失败、worker 确认启动。 |

### 3.2 结论强度应如何调整

| 原分析结论 | 原文证据 | 审查后的准确表述 |
|---|---|---|
| 任务处于 `prepared` | `console_run.json` 与 UI 状态 | 文件侧 `prepared` 已有附件证据；PG 侧状态仍需直接查询确认 |
| 请求返回 503 | 服务访问日志第 41 行 | 附件所列访问日志可以证明请求返回 503 |
| 准备阶段成功 | `initial_state.json`、素材、目录存在 | 输入和若干准备产物已落盘；准备步骤的完整边界需源码核对 |
| 从未产生 worker | 无事件、无 `drive.log` | 页面未展示事件且未发现该日志文件；必须再核查进程、PID、事件表和日志路径 |
| 失败在 `_validate_launcher` | `operator/` 存在、`drive.log` 不存在、附件列出的调用顺序 | 仅在调用顺序和 `operator/` 生成阶段均经源码证实时，才能收窄到此范围；当前仍是强推断 |
| 原因是 MCode 缺少 lock 配置 | 配置默认值及 Agent 映射 | 高优先级假设；必须用有效运行配置和 503 响应体/堆栈确认 |
| 启动失败未同步 PG | 附件摘录的 `console_service.start_run` 代码 | 附件代码摘录显示该风险；需在目标 commit 检查完整异常分支及同步方法行为 |
| 查看模式按钮存在 UI bug | 截图蓝色外观与代码行号 | 尚未证实；需要 DOM 和交互测试 |

### 3.3 原文中保留但需要补充前提的内容

1. **`start_run` 只在成功时调用 `_history_sync`**：若目标版本确实如此，且异常没有在更外层统一处理，则会出现 PG 状态未收敛风险。必须检查完整调用栈，不能只看局部代码片段。
2. **`resume_run` 不接受 `prepared`**：若目标版本行为如原文所述，则它不适合作为 `prepared` 的启动入口；应新增明确的 start/retry 能力，而不是绕用 resume。
3. **`attach_run` 不接受 `worker_state=not_started`**：从语义上合理，但不能把 attach 用作启动操作。attach 应只负责连接已有 worker。
4. **`canResumeOrRetry` / `canAttach` 不含 `prepared`**：这可以解释 UI 为什么没有相应操作，但应同时检查服务端 API 是否有未被前端使用的入口。
5. **Popen 失败分支只更新 JSON 文件**：若属实，会导致 PG 和文件状态再次分叉。必须将 Popen 之前的预检异常、Popen 本身异常和 spawn 后 worker 启动失败纳入统一状态管理。

---

## 4. 修订后的问题模型

### 4.1 需要分开的三种状态

原分析将业务任务状态、启动阶段和 worker 进程状态混在一起。建议在设计中明确区分：

- **任务状态 `status`**：用户在历史列表看到的生命周期状态，例如 `prepared`、`starting`、`running`、`waiting_human`、`completed`、`failed`。具体枚举应以现有代码为准，新增状态前先盘点兼容性。
- **启动阶段 `start_phase`**：本次启动尝试执行到哪一步，例如 `preflight`、`operator_prepare`、`launcher_validate`、`argv_resolve`、`log_open`、`spawn`、`worker_ack`。
- **Worker 状态 `worker_state`**：是否存在/确认有 worker，例如 `not_started`、`starting`、`running`、`exited`、`unknown`。不得仅根据任务状态推断进程一定存在。

`prepared` 应定义为：**任务所需的初始数据和输入已持久化，但系统尚未确认 worker 启动。** 它不应承诺所有 Agent、CLI、lock 文件或外部依赖的启动校验均已通过。

### 4.2 建议的状态迁移

```text
创建请求
   |
   v
prepare_run
   |  输入/初始状态/运行元数据持久化
   v
prepared  ------------------------------+
   |                                    |
   | POST /runs/{thread_id}/start       | 启动预检失败
   v                                    v
starting ----------------------------> failed
   |                                    |
   | Popen 成功且 worker 确认            | 修复配置后显式 retry/start
   v                                    |
running / waiting_human                 +----> starting
   |
   +----> completed / failed / cancelled（按现有生命周期定义）
```

约束：

1. `prepared` 必须有明确动作可以继续启动，或者明确显示为失败/不可启动原因，不能成为无操作入口的长期终态。
2. 只有在启动预检通过后，才进入 `starting`；预检失败应将该次启动尝试标记失败，并保留可重试信息。
3. `Popen` 返回成功不必然等于 worker 已正常工作。若架构有 worker 启动确认事件，应在收到确认后才将 `worker_state` 标记为 `running`。
4. 如果进程已创建但服务在写入 PG 状态前崩溃，恢复程序必须通过 PID/进程标识、启动 token 和事件核验，不能盲目再次 spawn。
5. 所有状态迁移都必须有时间、原因、尝试次数和来源记录。

### 4.3 状态数据的权威来源

建议以 PostgreSQL 中的任务主记录作为历史列表和生命周期状态的权威来源；`console_run.json` 作为运行目录中的可恢复元数据/镜像，不应与 PG 各自独立决定任务状态；执行事件作为阶段事实记录。

| 数据 | 主要职责 | 建议规则 |
|---|---|---|
| PostgreSQL 主记录 | Thread 当前状态、错误、启动尝试、时间戳、worker 标识 | 权威状态来源；所有状态迁移集中管理 |
| `console_run.json` | 运行目录本地元数据与必要恢复信息 | 通过统一同步函数更新；PG 更新失败时必须记录可恢复告警 |
| 执行事件表 | 状态迁移和关键阶段的不可歧义审计轨迹 | 追加式事件；事件写入失败不能静默吞掉 |
| `drive.log` | 子进程运行输出 | 诊断日志，不作为唯一状态判据 |
| 前端状态 | 展示和操作权限 | 只读服务端状态，不本地推断状态迁移 |

---

## 5. 根因假设及验证顺序

### 5.1 当前假设排序

| 排序 | 假设 | 当前证据 | 尚缺证据 | 验证方法 |
|---|---|---|---|---|
| 1 | `CONSOLE_AGENT_GATE_MCODE_CONFIG` 在服务进程中为空，且 `REQUIRE_MCODE_LOCK=True`，导致 lock 校验失败 | 附件称默认配置为空、默认要求 lock；运行 Agent 映射为 mcode；目录中存在 `mcode.lock.snippet.yaml` | 运行进程实际值、503 `detail`、异常堆栈 | 查看 Network 响应体；核对服务启动环境；检查目标 lock 文件是否存在且路径有效 |
| 2 | mcode CLI 不存在、路径无效或不可执行，导致 launcher/argv 解析失败 | 附件提供候选路径 `C:\Users\wayyet\.minimax-code\mcode.CMD` | 该路径是否为当前配置实际使用路径；运行账号权限 | `Test-Path`、检查脚本配置、用服务相同账号进行只读版本/可执行性检查 |
| 3 | PostgreSQL 在 start 阶段短暂不可达 | 附件提到 `pg_check` 位于启动流程前段；prepare 刚写库只降低概率，不能排除瞬时故障 | 对应时刻 PG 连接日志、异常堆栈 | 检索同时间段 PG/应用日志，检查连接池错误与健康检查记录 |
| 4 | 准备完成后服务进程重启或异常退出 | 两步骤被描述为同请求连续执行，窗口较短 | 服务重启、崩溃、请求取消的时间证据 | 对齐服务启动时间、请求时间、进程退出码和错误日志 |
| 5 | 实际错误发生在其他前置步骤或路径/权限检查 | 目前没有 503 响应体；`operator/` 生成阶段本身存在文档矛盾 | 目标版本准确调用顺序 | 对照 commit 和带阶段标记的应用日志 |

### 5.2 必须取得的证据

按以下顺序完成，不要先删除目录或重建 Thread：

1. **503 响应体**：浏览器开发者工具 → Network → 选择 `POST /api/console/runs` → 查看 Response/Preview，保存完整 `detail`、请求时间和响应头中的 request/correlation ID（如有）。
2. **服务端异常**：在同一时间窗口检索应用日志和 stderr，获取异常类型、堆栈、启动阶段及 Thread ID。
3. **运行进程有效配置**：确认服务进程实际收到的 `CONSOLE_AGENT_GATE_AGENT`、`CONSOLE_AGENT_GATE_MCODE_CONFIG`、`CONSOLE_AGENT_GATE_REQUIRE_MCODE_LOCK`。不得用当前交互式 shell 的变量值替代服务进程变量值。
4. **MCode 文件和 CLI**：确认配置指向的 lock 文件存在、内容符合当前校验规则、服务账号可读；确认实际 launcher 路径存在且可执行。
5. **PG 主记录**：查询目标 Thread 的当前状态、错误、创建/更新时间及启动尝试字段（若已有）。
6. **进程和事件**：核查该 Thread 是否存在 worker PID、进程启动时间、`controller.started` 或等价事件、事件存储层记录，以及 `drive.log` 的真实路径。
7. **UI 实测**：检查查看模式下按钮的 `disabled` 属性和点击行为，不以颜色作为唯一依据。

### 5.3 Windows 只读核查命令

以下命令仅用于在当前 PowerShell 会话中查看环境与文件，不会修改配置：

```powershell
# 查看当前 PowerShell 会话的相关环境变量。
# 注意：这不等于查看已经运行的 Web 服务进程环境。
Get-ChildItem Env:CONSOLE_AGENT_GATE_AGENT, Env:CONSOLE_AGENT_GATE_MCODE_CONFIG, Env:CONSOLE_AGENT_GATE_REQUIRE_MCODE_LOCK -ErrorAction SilentlyContinue |
    Format-Table -AutoSize

# 核查附件提到的候选 MCode CLI 路径是否存在。
Test-Path 'C:\Users\wayyet\.minimax-code\mcode.CMD'

# 核查项目启动脚本及 .env 中是否存在相关配置声明。
# 请在项目根目录执行；若 .env 不存在，命令仍可处理现有文件。
$files = @('.env', 'start_production.ps1') | Where-Object { Test-Path $_ }
if ($files.Count -gt 0) {
    Select-String -Path $files -Pattern 'CONSOLE_AGENT_GATE_AGENT|CONSOLE_AGENT_GATE_MCODE_CONFIG|CONSOLE_AGENT_GATE_REQUIRE_MCODE_LOCK'
}

# 获取指定 PID 的可执行文件路径和命令行，用于确认进程身份。
# 该命令不会读取目标进程的完整环境变量。
Get-CimInstance Win32_Process -Filter 'ProcessId = 19132' |
    Select-Object ProcessId, ExecutablePath, CommandLine
```

**重要：** `Get-Process -Id 19132` 本身不能直接提供目标进程的完整环境变量。若需要确认服务进程的有效配置，应从服务启动器/任务计划/进程管理器的实际注入配置核对，或在应用启动时增加脱敏配置诊断。不要在日志中打印密钥、令牌或 lock 文件敏感内容。

### 5.4 PostgreSQL 只读核查

在确认实际数据库连接目标和表结构后，使用只读事务查询。下列列名按附件提及字段编写；若目标版本表结构不同，先查看 schema，再按真实列名调整：

```sql
BEGIN READ ONLY;

SELECT
    thread_id,
    status,
    error,
    created_at
FROM workflow_history_runs
WHERE thread_id = 'console-cf2d5d005d6a';

COMMIT;
```

建议同时核对 `updated_at`、`worker_state`、`worker_pid`、`start_attempt`、`last_error_phase` 等字段（仅在实际 schema 存在时查询）。不得为了排查直接 UPDATE 或 DELETE 目标行。

---

## 6. 设计方案

### 6.1 方案 A：启动失败统一收敛（必须实施）

在 `console_service.start_run` 或其统一编排层增加唯一失败处理路径。无论异常发生在 PG 检查、Agent 解析、初始状态校验、operator 准备、launcher 校验、参数解析、打开日志还是 `Popen` 阶段，都必须记录启动失败阶段，并按状态机规则更新任务记录。

建议的失败处理逻辑：

1. 捕获启动流程中可预期的业务异常和基础设施异常；保留原始异常类型、错误文本和堆栈关联 ID。
2. 生成标准字段：`error_code`、`error_message`、`error_phase`、`retryable`、`start_attempt`、`failed_at`。
3. 使用统一的 history/state service 更新 PostgreSQL 主记录，条件更新必须检查当前状态及版本，避免覆盖已经进入 `running` 或终态的记录。
4. 同步更新 `console_run.json`；若 PG 更新成功而文件同步失败，记录一致性告警并由修复任务补齐，不能反过来把 PG 成功状态回滚成错误状态。
5. 追加 `start_failed` 或 `preflight_failed` 事件，事件中包含 Thread ID、attempt ID、phase、错误码和时间。
6. 向 API 返回正确的 HTTP 状态码和可操作错误信息；不要把内部堆栈、密钥或敏感配置回传给浏览器。
7. 失败处理本身如果再次失败，应保留原始启动异常，并额外记录状态持久化失败；不能用第二个异常覆盖第一个异常。

建议接口/服务内部抽象（名称可按项目风格调整）：

```python
mark_start_failed(
    thread_id=thread_id,
    attempt_id=attempt_id,
    phase=phase,
    error_code=error_code,
    error_message=safe_message,
    retryable=retryable,
)
```

该函数应是统一状态迁移入口，而不是在多个异常分支重复写 SQL 或直接修改 JSON。

### 6.2 方案 B：为已有 `prepared` 任务提供显式启动入口（必须实施）

建议新增或补齐：

```text
POST /api/console/runs/{thread_id}/start
```

职责：启动已存在且尚未启动的 Thread。其行为与“创建新任务”分离，不创建新的 Thread ID。

核心约束：

- 只允许符合状态机条件的记录进入启动；至少支持 `prepared`，是否支持 `failed` 重试由 `retryable` 和错误阶段决定。
- 使用数据库条件更新、行锁或版本号实现并发保护；只有一个请求能取得启动权。
- 每次尝试生成唯一 `attempt_id`，并将该值传递给 worker，避免旧 worker 事件污染新尝试。
- 重复请求应返回当前 attempt 状态或明确的冲突响应，不得重复 spawn。
- `resume_run` 只处理已有 checkpoint 的恢复语义；`attach_run` 只连接已经存在的 worker；两者不能被混作 `prepared` 的启动入口。
- 成功响应应返回 Thread ID、attempt ID 和当前状态；异步启动时使用与现有 API 约定一致的 HTTP 状态码。

### 6.3 方案 C：将创建与启动拆成可恢复操作

现有流程据附件描述为：`prepare_run` 先持久化 `prepared`，再调用 `start_run`。该拆分本身可以保留，但必须让中间状态具备恢复能力。

推荐职责边界：

| 阶段 | 职责 | 成功状态 | 失败处理 |
|---|---|---|---|
| `prepare_run` | 验证上传输入、保存素材、写初始状态、登记 Thread | `prepared` | 不创建可见的半成品历史记录；或清理失败准备产物并记录明确错误 |
| `start_run` 预检 | 检查 PG、Agent、lock、CLI、参数和运行目录 | 仍为 `prepared`，但更新 attempt/phase | 写入可诊断的启动失败信息，允许安全重试 |
| 启动提交 | 原子取得启动权，切换为 `starting` | `starting` | 无法取得启动权时返回冲突，不 spawn |
| `Popen` | 创建子进程并记录 PID/启动 token | `starting` | Popen 异常收敛为 `failed` |
| Worker 确认 | worker 回报已接管当前 attempt | `running` 或现有等价状态 | 超时后进入 `failed`/`unknown`，由 reconciliation 核实，不盲目重启 |

### 6.4 方案 D：配置治理与 MCode 启动前检查

如果最终确认本次错误为 lock 配置缺失：

1. 在 `start_production.ps1` 或实际服务启动配置中明确设置 `CONSOLE_AGENT_GATE_MCODE_CONFIG`，指向真实存在且符合当前格式的 lock 配置文件。
2. 启动时校验路径是否为空、文件是否存在、服务账号是否可读；校验失败应在应用启动或任务启动预检阶段给出明确配置错误。
3. 不要仅凭 `operator/mcode.lock.snippet.yaml` 存在就认为它是实际 lock 文件。snippet 与真正生效的 lock 配置必须明确区分。
4. 若使用 MCode，确认 `CONSOLE_AGENT_GATE_AGENT=mcode` 与 CLI 路径、版本和运行账号匹配。
5. 若不使用 MCode，可按项目实际支持情况切换到 `claude` 或 `qoder`，但必须确认目标 CLI 已安装、版本兼容且符合当前任务选择；不能为了绕过 503 而无条件切换 Agent。
6. `CONSOLE_AGENT_GATE_REQUIRE_MCODE_LOCK=false` 只可作为经过评估的临时例外，优先限于隔离开发环境；生产环境不得默认关闭 lock 强校验。
7. 在启动日志中只记录配置是否设置、配置来源、路径校验结果和脱敏后的 launcher 信息，不输出敏感配置全文。

### 6.5 方案 E：查看模式 UI 一致性

当 `VIEW_MODE=true` 时：

- “创建并运行工作流”按钮应隐藏或明确禁用；
- `disabled` 属性必须真实生效，鼠标、键盘和脚本触发均不得绕过；
- 禁用样式必须与真实状态一致，不能保留看似可点击的蓝色主按钮样式；
- 页面提示、按钮状态和后端权限应一致；
- 如果查看模式页面仍允许操作已有任务，应只展示该 Thread 当前合法的动作，例如查看、attach、resume、retry 或 delete，并由后端再次校验权限和状态。

---

## 7. 当前 Thread 的处置 Runbook

### 7.1 处置原则

**先保全证据，再恢复执行。不要将“删除重建”作为第一步。** 该任务目录包含用户上传的 2 个 MOV 和准备产物，直接删除可能丢失素材与故障现场。

### 7.2 操作步骤

| 步骤 | 操作 | 预期结果 | 未通过时的处理 |
|---|---|---|---|
| 1 | 备份 `outputs/console-cf2d5d005d6a/` 和相关服务日志；记录文件清单、大小和时间戳 | 保留素材与故障证据 | 先解决备份权限/磁盘问题，不继续删除或重建 |
| 2 | 在 Network 面板取得 503 响应体；同步检索服务端堆栈 | 得到真实错误码、错误文本和失败阶段 | 若无响应体，使用服务端 request ID/时间窗口定位，不以推测替代 |
| 3 | 查询 PG 主记录和事件表；核对文件 `console_run.json` | 明确 PG、JSON、事件的真实状态是否一致 | 出现不一致时先导出记录，禁止手工直接改状态 |
| 4 | 核对服务进程实际配置、MCode lock 文件和 CLI | 判断是否缺少 lock 配置或 launcher | 未确认实际服务配置前，不修改用户 shell 环境变量作为替代 |
| 5 | 修复已证实的配置问题并重启/热加载服务（按项目部署方式执行） | 新启动请求通过配置预检 | 预检仍失败时保留日志，继续按阶段定位 |
| 6 | 若已有安全的同 Thread start/retry API，使用该入口重试 | 原 Thread 进入 `starting`，随后收到 worker 启动确认 | 若 API 尚不存在，不要手工调用内部函数或直接 UPDATE 数据库 |
| 7 | 若当前版本确无同 Thread 启动入口，且业务确认必须立即继续，则创建新 Thread | 新任务正常进入启动流程 | 旧 Thread 保留为故障记录，待确认备份和保留策略后再清理 |
| 8 | 检查 `controller.started` 或等价事件、worker PID、`drive.log`、监控 UI | 多个证据一致表明 worker 已启动 | 只有 API 202/200 不足以单独证明 worker 已正常运行 |

### 7.3 配置修复决策

| 选项 | 使用条件 | 建议 |
|---|---|---|
| A. 配置有效 MCode lock 文件 | 任务本来就应由 MCode 执行，且项目要求 lock | **首选**。补齐真实配置路径并验证文件内容、权限和 CLI |
| B. 切换到 `claude` 或 `qoder` | 用户明确接受更换 Agent，且项目确实支持该 Agent、CLI 可用 | 作为有意识的替代方案，不作为默认绕过措施 |
| C. 关闭 `REQUIRE_MCODE_LOCK` | 已完成安全评估，明确当前环境允许不使用 lock | 仅限受控开发/临时环境；生产环境不建议 |

### 7.4 删除与重建的准入条件

仅在同时满足以下条件后，才考虑删除旧 Thread：

- 任务目录及相关日志已经备份；
- 确认当前版本没有可用的同 Thread start/retry 能力，或该记录已不适合重试；
- 确认不会删除唯一素材副本或审计证据；
- 已明确 API 删除会影响哪些文件、PG 记录、事件和外部资源；
- 业务侧接受新建 Thread ID，且新旧任务之间保留关联信息。

删除不应替代状态机修复。即使旧记录被清理，P1 失败收敛和重试入口仍必须实施。

---

## 8. 分阶段设计与执行计划

### Phase 0：现场取证与基线冻结（P0）

**目标：** 确定真实失败阶段，保护原始任务数据。

执行内容：

- [ ] 备份 `outputs/console-cf2d5d005d6a/`、`logs/monitor_20261206_221451.log` 及同一时间窗口内的应用日志。
- [ ] 记录任务目录文件清单、大小、修改时间；确认 `drive.log` 检查的是准确目录。
- [ ] 从浏览器 Network 导出 `POST /api/console/runs` 的响应体和请求时间。
- [ ] 检索服务端异常堆栈，按 Thread ID、请求时间和 request ID 关联。
- [ ] 使用只读 SQL 查询 `workflow_history_runs` 中目标行。
- [ ] 检查事件存储层是否有该 Thread 的 `controller.started` 或等价事件。
- [ ] 核对服务进程实际 Agent、lock 配置、CLI 路径和启动账号。
- [ ] 对照目标部署 commit，确认 `operator/` 生成阶段和 `start_run` 的真实调用顺序。

交付物：

- [ ] `evidence-console-cf2d5d005d6a.md`：事实、时间线、原始证据位置、证据等级。
- [ ] 根因确认结论：明确写出“已确认”或“仍未确认”，不得用强推断填补证据空缺。

通过标准：

- 503 的真实异常至少由响应体或服务端堆栈之一确认；
- PG、JSON、事件、worker 进程状态完成交叉核对；
- `operator/` 和 `drive.log` 被用于定位前，已验证路径与代码调用顺序。

### Phase 1：恢复本次任务（P0）

**目标：** 在不丢失素材和历史证据的前提下恢复执行。

执行内容：

- [ ] 按 Phase 0 的根因结果修复 MCode lock/CLI/PG/其他实际故障。
- [ ] 运行配置预检，确保当前服务账号有权限读取配置和执行 CLI。
- [ ] 如果现有版本有经过验证的同 Thread 启动入口，执行一次受控重试。
- [ ] 如果没有安全入口，不直接改数据库、不手工伪造 `controller.started` 事件；按 §7.2 创建新任务作为临时恢复路径。
- [ ] 将旧 Thread 标记/记录为待修复或失败的处置事项；保留原始目录和日志。
- [ ] 验证 worker 进程、启动事件、`drive.log` 和页面状态一致。

通过标准：

- 有明确的 worker 启动确认，而不只是 API 返回成功；
- 新旧任务的输入素材和 Thread ID 可追踪；
- 失败现场未被无审计地删除或覆盖。

### Phase 2：启动状态收敛与数据一致性（P1）

**目标：** 消除“启动失败但记录停留在 prepared”的僵尸状态。

执行内容：

- [ ] 盘点 `prepare_run`、`start_run`、`_history_sync`、`sync_status`、Popen 异常分支的完整实现。
- [ ] 梳理所有 `start_run` 可能抛出的异常类型，包含业务校验、配置校验、PG、文件系统、CLI 解析和 Popen 错误。
- [ ] 增加统一 `mark_start_failed`/等价服务，集中更新 PG 主记录。
- [ ] 定义 PG 主记录为权威状态源，明确 JSON 镜像和事件记录的同步策略。
- [ ] 对状态更新使用行锁、版本号或条件更新，防止并发请求覆盖正在运行的任务。
- [ ] 记录 `start_attempt`、`attempt_id`、`start_phase`、`error_code`、`error_message`、`retryable` 和时间戳。
- [ ] 处理失败补偿中的二次异常，确保原始异常不会被覆盖。
- [ ] 将 Popen 失败分支纳入同一失败收敛机制，不再只更新本地 JSON。
- [ ] 为服务重启后遗留的 `starting` 记录增加 reconciliation（状态对账）逻辑：核验 PID、启动 token 和事件后再判定 `running`、`failed` 或 `unknown`。

测试要求：

- [ ] 启动预检抛出 `GateControlError(503)` 后，PG 不得停留在无错误的 `prepared`。
- [ ] lock 配置缺失、lock 文件不可读、CLI 不存在、argv 解析失败、PG 不可达、目录不可写、Popen 异常均有对应测试。
- [ ] PG 更新失败时，API 不得谎报已完成失败收敛；必须产生可观察告警并保留原始错误。
- [ ] JSON 同步失败时，PG 权威状态不被回滚，并能由对账机制修复 JSON。
- [ ] 同一 Thread 并发触发启动时，只允许一个请求 spawn。
- [ ] spawn 已成功但 worker 尚未确认时，重试不能再创建第二个 worker。

通过标准：

- 任一启动前异常均能被定位到具体 phase；
- 启动失败后 PG 中存在明确错误及失败时间；
- PG、JSON 和事件最终一致，或存在明确可告警、可恢复的不一致状态；
- 不会发生同一 Thread 重复 spawn。

### Phase 3：prepared 启动/重试 API 与 UI（P1）

**目标：** 让已准备但未启动的记录拥有明确恢复路径。

执行内容：

- [ ] 设计并实现 `POST /api/console/runs/{thread_id}/start` 或项目等价接口。
- [ ] 将“创建新任务”和“启动已有任务”分离，启动已有任务不得重新生成 Thread ID。
- [ ] 为每次启动尝试生成 `attempt_id`，并建立幂等保护。
- [ ] 定义 `prepared`、`starting`、`failed` 等状态允许的 start/retry 条件。
- [ ] 对不可重试的失败原因返回清晰错误；可重试失败必须在配置修复后允许再次启动。
- [ ] 更新前端能力判断：`prepared` 显示“启动/重试”操作；`failed` 根据 `retryable` 显示“重试”或只读原因。
- [ ] 保持 `resume_run` 与 checkpoint 恢复语义分离；保持 `attach_run` 只连接已有 worker。
- [ ] 查看模式中禁止创建新任务，但允许展示该 Thread 合法的启动/重试/查看操作（如业务权限允许）。
- [ ] 修复查看模式按钮 `disabled` 属性、样式、提示语和后端约束不一致的问题。

测试要求：

- [ ] prepared 记录启动成功。
- [ ] prepared 记录启动预检失败后转入可诊断失败状态。
- [ ] 修复配置后对原 Thread 重试成功。
- [ ] 连续点击/并发请求不会重复 spawn。
- [ ] 已经 running 的 Thread 再次 start 返回冲突或当前状态，不重复创建 worker。
- [ ] `VIEW_MODE=true` 下创建按钮不可执行；键盘触发也不能绕过。
- [ ] 不同状态下按钮可见性、禁用状态和 API 权限一致。

通过标准：

- `prepared` 不再是“只能删除”的死胡同；
- 用户能从 UI 清楚看到任务为什么不能启动，以及是否可以重试；
- 前端和后端对合法操作的判断一致。

### Phase 4：启动可观测性与自动对账（P2）

**目标：** 后续故障不再依赖文件存在性进行猜测。

执行内容：

- [ ] 为每次启动生成贯穿 API、服务、子进程和 worker 的 correlation ID/attempt ID。
- [ ] 增加结构化阶段日志：`prepare`、`preflight`、`operator_prepare`、`launcher_validate`、`argv_resolve`、`log_open`、`spawn`、`worker_ack`。
- [ ] 增加事件：`start_requested`、`preflight_passed`、`preflight_failed`、`spawn_succeeded`、`spawn_failed`、`worker_started`、`start_failed`。
- [ ] 记录阶段耗时、退出码、PID（如适用）、配置校验结果和错误码；不记录敏感值。
- [ ] 在监控详情页展示当前阶段、最近一次启动失败原因、尝试次数和可重试性。
- [ ] 对长期停留在 `prepared`/`starting` 的记录建立监控告警和人工对账入口。
- [ ] 增加启动状态 reconciliation 任务，但必须先确认进程身份，禁止仅凭超时自动重复 spawn。

通过标准：

- 任意一个启动请求均可用 Thread ID + attempt ID 追踪；
- 页面可区分“未请求启动”“预检失败”“spawn 失败”“worker 未确认”“事件持久化失败”；
- stale 状态能够被发现、告警和安全处置。

### Phase 5：回归、发布与回滚（P1/P2）

执行内容：

- [ ] 运行单元测试、服务层测试、API 测试和前端测试。
- [ ] 在隔离环境模拟 MCode lock 缺失，确认错误信息准确、状态收敛正确。
- [ ] 在隔离环境模拟 CLI 不存在、PG 暂时不可达、Popen 失败、worker 启动超时和服务中断。
- [ ] 使用一条真实或脱敏任务完成从创建、启动、worker 确认到执行事件显示的端到端验证。
- [ ] 确认历史列表、详情页、运行目录 JSON 和 PG 状态一致。
- [ ] 发布前记录数据库迁移、API 变更、前端变更和部署配置变更。
- [ ] 准备回滚：若新状态字段/API 有兼容问题，先关闭新 UI 操作入口，不删除历史数据；必要时回滚应用代码但保留兼容字段。

发布验收标准：

- [ ] 启动失败不再留下无错误信息的 `prepared` 记录。
- [ ] `prepared` 有明确的启动/重试路径，或明确显示不可重试原因。
- [ ] 同一 Thread 不会被并发重复启动。
- [ ] PG、JSON、执行事件和页面状态最终一致。
- [ ] 日志能定位失败阶段及 attempt ID。
- [ ] 查看模式创建按钮的真实交互和视觉状态一致。
- [ ] 历史任务删除仍遵守备份、审计和资源清理规则。

---

## 9. 建议的回归测试矩阵

| 场景 | 注入故障/操作 | 预期 API 行为 | 预期 PG 状态 | 预期事件/日志 | 是否允许重试 |
|---|---|---|---|---|---|
| 正常启动 | 配置、CLI、PG 均正常 | 返回项目约定的启动成功/已接受响应 | `starting` 后到 `running` | 记录 start、spawn、worker ack | 不需要 |
| MCode lock 配置为空 | `MCODE_CONFIG` 为空且 lock 强制开启 | 返回明确配置错误 | 不得留在无错误的 `prepared`；进入失败记录 | `preflight_failed`，phase 明确 | 修复配置后允许 |
| lock 文件不存在 | 配置路径指向不存在文件 | 返回配置路径错误 | `failed` | 错误码、路径校验失败 | 修复后允许 |
| lock 文件无权限 | 服务账号不可读 | 返回权限错误 | `failed` | phase 与账号/权限诊断（不泄密） | 修复权限后允许 |
| CLI 不存在 | launcher 路径无效 | 返回 CLI 不可用错误 | `failed` | `argv_resolve` 或对应 phase 失败 | 安装/修复后允许 |
| PG 不可达 | start 预检期间数据库连接失败 | 返回服务不可用 | 状态持久化若也失败，必须有独立告警 | 记录 PG 故障与补偿失败 | PG 恢复后允许 |
| 运行目录不可写 | 创建日志文件失败 | 返回文件系统错误 | `failed` | `log_open` 失败 | 修复权限后允许 |
| Popen 失败 | mock/注入进程创建异常 | 返回启动失败 | `failed` | `spawn_failed` | 视错误类型允许 |
| Popen 成功但 worker 不确认 | worker 未发 ack | 返回启动处理中或项目约定错误 | 不可直接误标 `running` | `worker_ack_timeout` | 先对账，禁止盲目重启 |
| 并发启动 | 两个请求同时 start 同一 Thread | 一个成功取得启动权，另一个冲突/返回现状 | 只发生一次有效迁移 | 仅一个 attempt spawn | 第二请求不触发 |
| 运行中重复启动 | 对 running Thread 再次 start | 返回当前状态/冲突 | 保持 running | 不产生第二次 spawn | 不允许 |
| 服务在 starting 阶段崩溃 | 模拟进程中断 | 重启后由 reconciliation 处理 | `failed` 或 `unknown`，依核验结果 | 可追踪 attempt 与恢复过程 | 核验后决定 |
| JSON 同步失败 | PG 更新成功，文件写入失败 | 不谎报全量同步成功 | PG 保持权威状态 | 输出一致性告警 | 按状态判断 |
| 查看模式按钮 | `VIEW_MODE=true` | 创建 API 仍受后端保护 | 不改变任务状态 | 前端无创建动作 | 不适用 |

---

## 10. 风险、兼容性与回滚要求

### 10.1 主要风险

| 风险 | 影响 | 控制措施 |
|---|---|---|
| 把 `prepared` 直接批量改为 `failed` | 可能误伤实际上可以启动或正在启动的任务 | 先盘点状态、PID、attempt 和事件；只对证据充分的记录执行迁移 |
| 新增状态/字段但旧代码不识别 | 历史列表、Worker、前端状态判断异常 | 采用向后兼容字段；先部署后端兼容层，再启用 UI |
| 重试时重复 spawn | 同一 Thread 同时运行多个 Worker，可能争用同一目录和资源 | 数据库锁/条件更新、attempt ID、worker PID/启动 token 校验 |
| PG 与文件双写不一致 | 历史列表和详情状态不同 | PG 权威状态、统一同步服务、对账告警 |
| 关闭 MCode lock 校验 | Agent 执行来源/配置不受预期约束 | 不作为默认修复；仅限经过批准的隔离环境 |
| 删除旧任务导致素材丢失 | 无法复盘或重试 | 先备份，明确 API 删除级联范围和保留策略 |
| UI 显示可重试但服务端拒绝 | 用户操作体验不一致 | 前后端共享状态规则；后端始终重新校验 |

### 10.2 回滚原则

- 不回滚或删除故障现场备份。
- 若新 UI/API 有问题，可以先关闭新启动入口；保留数据库记录和诊断字段。
- 数据库新增字段优先采用可忽略的 nullable 字段，避免旧版本读取失败。
- 状态迁移脚本必须有 dry-run、执行统计和回滚/补偿方案；未经核对不得批量修改历史 `prepared` 记录。
- 不通过删除 PG 行、清空事件表或手工伪造启动事件进行回滚。

---

## 11. 最终验收清单

### 现场根因

- [ ] 已取得 503 的真实 `detail` 或服务端异常堆栈。
- [ ] 已确认服务进程有效的 Agent、MCode 配置和 lock 强制策略。
- [ ] 已确认 CLI 与 lock 文件实际路径、存在性和权限。
- [ ] 已查询 PG 目标记录，并与 JSON、事件、worker 进程进行核对。
- [ ] 已通过源码和 commit 确认 `operator/` 生成阶段及启动函数调用顺序。

### 后端状态机

- [ ] 启动任意阶段失败都会留下可查询的失败信息。
- [ ] 失败状态写入 PG，并同步或可恢复地同步运行目录元数据。
- [ ] 启动失败具备错误阶段、错误码、attempt ID 和 retryable 信息。
- [ ] `prepared` 存在同 Thread 启动入口。
- [ ] 并发和重复请求不会产生重复 Worker。
- [ ] `resume`、`attach`、`start/retry` 的职责边界清晰。

### 前端与可观测性

- [ ] 查看模式下创建操作真实禁用，视觉和交互一致。
- [ ] 任务详情能显示启动阶段、失败原因、最近一次尝试和重试资格。
- [ ] 日志与事件可以按 Thread ID 和 attempt ID 关联。
- [ ] `prepared`、`starting` 超时任务有告警和安全对账手段。

### 数据与发布

- [ ] 历史数据兼容性测试通过。
- [ ] 单元、服务、API、前端、端到端回归测试通过。
- [ ] 备份、迁移、发布和回滚步骤有记录。
- [ ] 没有未经确认删除原 Thread 或原始素材。

---

## 12. 原分析文档执行内容保留映射

下表用于确认新版没有遗漏原文关键排查内容和处理方向：

| 原文章节/内容 | 新版承接位置 | 处理结果 |
|---|---|---|
| §0 结论摘要：503、operator 目录、无 drive.log、MCode 配置推断、prepared 未收敛 | §1、§2、§5 | 保留原结论，同时降低未经响应体确认的结论强度 |
| §1 背景与现象：任务内容、2 个 MOV、prepared、无事件 | §2.3 | 保留任务现场信息 |
| §2.1 文件系统证据 | §2.3、§5.2 | 保留文件和目录证据，增加路径/时间核验要求 |
| §2.2 服务日志：POST 503、历史列表可查询、事件查询 | §2.3、§5.2 | 保留 API 结果，补充“列表可读不等于 PG 所有字段已确认” |
| §2.3 调用顺序和默认配置 | §3、§5、§6.4 | 保留 `pg_check`、Agent、initial state、operator、launcher、argv、log、spawn 相关检查；要求按 commit 核实顺序 |
| §3 三层矛盾：prepared 语义、无重新启动入口、查看模式 UI | §3.1 F-01/F-02/F-10、§4、§6.2、§6.5 | 全部保留并改为可执行的设计约束 |
| §4 根因因果链 | §4.2、§5 | 保留调用链思想，拆分已知事实与待验证环节 |
| §5 start_run 异常未同步历史库 | §3.1 F-06、§6.1、Phase 2 | 保留并扩展为统一失败补偿设计 |
| §6 原因排序：MCode 配置、CLI、PG、进程中断 | §5.1 | 全部保留并补充验证证据 |
| §7 五项待确认信息：503 文本、进程变量、CLI、PG 字段、按钮实际状态 | §5.2、§5.3、§5.4、§6.5 | 全部纳入现场取证步骤，并修正进程环境读取说明 |
| §8.1 删除重建、配置 A/B/C | §7 | 保留 A/B/C 选项，但调整为先备份、优先同 Thread 重试、删除有准入条件 |
| §8.2 失败分支更新 failed、补回归测试 | §6.1、Phase 2、§9 | 保留并扩展异常覆盖、并发、双写和 worker 确认测试 |
| §8.3 查看模式按钮灰显/隐藏 | §6.5、Phase 3 | 保留并增加 DOM、键盘和后端权限验证 |
| §9 事实 vs 推测对照表 | §2.2、§2.3、§3.2、§5 | 保留事实等级，修订过强表述 |

---

## 13. 最终建议

1. **立即执行 Phase 0，不要先删除目标 Thread。** 当前最重要的是取到 503 的实际错误、PG 真实状态和服务进程配置。
2. 如果确认是 MCode lock 配置为空，按 §6.4 补齐真实配置并验证 CLI；不要把关闭 lock 强校验作为常规修复。
3. 当前任务优先通过同 Thread 的安全 start/retry 恢复。若当前版本没有该能力，可临时新建任务，但旧 Thread 和素材应保留供审计与修复。
4. 后续开发必须同时交付 Phase 2 的失败收敛和 Phase 3 的 prepared 启动入口。仅修复环境变量不能消除同类僵尸状态。
5. 以 §11 的验收清单作为合并和发布门槛；未通过并发防重、失败状态收敛和 PG/JSON 一致性测试，不应将修复视为完成。

