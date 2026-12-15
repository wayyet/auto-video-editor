# 修复方案重构：英文字幕翻译节点 Gate / MCode 任务失败

> **文档类型：** 故障修复设计与执行计划（尚未执行修复）  
> **原始事件：** `thread_id=console-96a6a21a878d`，`run_id=run-3f8d0dbd1dcc`  
> **失败节点：** `node_16a_translate_and_check`（翻译英文字幕）  
> **Gate task：** `t_53638f6d9ad0079a`  
> **分析基准：** `wayyet/auto-video-editor` 仓库 `main` 分支，核验时最新提交 `7aac242a5f27c5abcc82ec45d16b66b1e134c0c2`（2026-12-15 04:49:44 UTC）  
> **原始报告：** `翻译英文字幕节点失败分析-console-96a6a21a878d-20261215.md`  
> **重构时间：** 2026-12-15（UTC+8）

---

## 0. 执行摘要

### 0.1 最终定性

本次失败不是字幕输入、翻译 JSON Schema 或上游业务节点导致的格式错误。故障链由两个相互叠加的问题构成：

1. **执行侧故障：** Agent Gate 的 MCode 操作员会话连续出现运行时关闭/启动清理失败。前两个会话虽有任务作答，但退出清理报错；之后两个会话没有提交任何答案。`drive` 根据连续两次零进展触发 `agent_no_progress`，关闭仍待处理的翻译任务。`GateLLMClient` 随后收到任务终态错误并抛出 `LLMGateRejected`。
2. **异常语义丢失：** `chat_json_with_trace()` 捕获 `LLMGateRejected` 后返回空字典 `{}` 和 trace；`LLMTranslateClient._translate_batch()` 没有先判断 `trace.ok`，直接对空字典做结构校验，因此把“Gate 任务已被放弃”误报为“翻译输出缺少 translations 数组”。

此外，代码交叉核验发现一项与原报告判断有关的关键遗漏：**现有 `AGENT_GATE_MCODE_STRIP_SHIM` 剥离逻辑只覆盖 `McodeCLIClient._env()`，不覆盖本次创建台 B 链路使用的 `McodeLauncher`。** `McodeLauncher` 继承 `AgentLauncher.env()`，后者直接构造并传递环境变量，不会执行该剥离。因此不能认为本次 Agent Gate 的 MCode 操作员会话已经享受到既有 SHIM 绕行。

### 0.2 修复决策

- **先恢复运行：** 检查 MCode Runtime 和当前进程状态，备份本次 Gate mailbox / 日志 / diagnostics，确认 PostgreSQL checkpoint 可读，再通过创建台 B 链路的失败节点重试入口从 checkpoint 恢复。不要重新提交初始 state，也不要删除已成功的 `.result.json`。
- **代码修复：** 让翻译层区分“调用未成功”和“模型返回了不符合 Schema 的内容”；对已关闭的 Gate 任务禁止在同一 Worker 中做无意义的同 task_id 重试；将现有受控 SHIM 剥离补到 `McodeLauncher` 的子进程环境。
- **可观测性修复：** 把 Agent 会话启动/关闭错误摘要、Gate 错误类型与任务 ID 传递到结构化事件、`drive_result.json`、Worker 错误和创建台节点详情。
- **保持 fail-closed：** 翻译失败时不写 marker、不写英文字幕 state、不生成成功 SRT；不得以中文原文或 Mock 前缀假冒真实英文翻译。

### 0.3 结论可信度边界

| 标记 | 含义 |
|---|---|
| **代码已确认** | 在上述 `main` 提交中直接检查到了对应逻辑或测试。 |
| **附件记载** | 原始 MD 中给出了具体日志、JSON、截图或时间线，但这些原始产物没有作为独立文件一并上传，本次未重新读取其原始字节。 |
| **推断** | 与现有代码和附件记录相符，但仍需要现场日志或运行环境数据确认。 |
| **待确认** | 当前附件和仓库源码均不足以确定，不得作为已证实根因。 |

---

## 1. 问题背景与原文档目标

### 1.1 运行现象

原报告记录的工作流状态如下：

| 项目 | 记录值 |
|---|---|
| Thread | `console-96a6a21a878d` |
| Run | `run-3f8d0dbd1dcc` |
| 节点 | `node_16a_translate_and_check` |
| 节点显示名 | 翻译英文字幕 |
| 节点状态 | failed，attempt 1 |
| 错误文案 | `TranslationError: 翻译重试 1 次后仍失败：翻译输出缺少 translations 数组` |
| 前置依赖 | `fork_draft_for_english_branch`、`storyline_search_web_topic_en` |
| 下游节点 | `node_08b_add_subtitles_en`、`node_17a_synthesize_english_tts` |
| 翻译器 | `GateLLMClient`，包装在 `LLMTranslateClient` 中 |
| Prompt 版本 | `subtitle-translate-v3` |
| Gate 操作员 | `mcode`（MiniMax-M3.1-Flash，具体模型版本以运行记录为准） |

原报告还记录：全局统计失败计数 108、完成 33、运行中 0、等待 0；失败节点 1。此统计来自原报告截图，不是本次从运行中的 7860 服务重新读取的数据。

### 1.2 原文档要解决的问题

原文档实际上包含三类目标，重构后分别处理：

1. **恢复本次 Thread：** 保留已经完成的 15 个 Gate 任务结果，只恢复尚未完成的翻译任务，并从已有 LangGraph checkpoint 继续。
2. **修复错误诊断：** 防止调用异常被伪装成模型 JSON 格式错误，使 UI 和日志暴露 Gate 放弃、超时、Agent 无进展等真实原因。
3. **改善后端稳定性与可观测性：** 查明 MCode Runtime 清理异常；补齐当前 Agent Gate 启动路径的 SHIM 剥离；让 Drive、Worker、diagnostics 和 UI 使用一致的错误语义。

### 1.3 当前链路与故障位置

```text
LangGraph
  └─ node_16a_translate_and_check
      └─ translate_segments()
          └─ LLMTranslateClient._translate_batch()
              └─ chat_json_with_trace()
                  └─ GateLLMClient.chat()
                      ├─ 根据 prompt/schema 生成确定性 task_id
                      ├─ 写入 outputs/<thread>/agent_gate/tasks/*.task.json
                      └─ 等待 Agent 提交 result

Agent Gate Drive（与 Worker 分进程）
  ├─ 启动 McodeLauncher 操作员会话
  ├─ MCode Agent 通过 answer-only MCP 读取/提交 Gate 任务
  ├─ Mailbox 写 *.result.json 或 *.error.json
  └─ 连续零作答达到 stall_limit
      └─ 关闭 pending task（agent_unavailable）

Worker 侧
  └─ GateLLMClient 读取 *.error.json
      └─ 抛 LLMGateRejected
          └─ chat_json_with_trace 捕获异常并返回 ({}, trace)
              └─ 翻译层未判断 trace.ok，校验空对象
                  └─ 错误地抛出“缺少 translations 数组”
```

关键区分：**Gate Worker 不等同于 MCode Agent 操作员。** Worker 中的 `GateLLMClient` 是向 mailbox 投递问答任务的客户端；真正读取和回答该任务的是 Drive 单独启动的 `McodeLauncher`。因此需要分别核验 Worker 的异常传递和 Agent Launcher 的子进程环境，不能把 `McodeCLIClient` 的行为直接套到 `McodeLauncher`。

---

## 2. 原报告证据整理

> 本节保留原文档中的关键证据。路径和值为原报告所记载；除非另有“代码已确认”标记，不表示本次重新打开了这些运行产物。

### 2.1 决定性取证 JSON

原报告指出以下文件由 `node_16a_translate_and_check.py` 在抛出 `TranslationError` 前 best-effort 写入：

`outputs/console-96a6a21a878d/diagnostics/translation-failure-20261215T055128808339Z.json`

核心字段：

```json
{
  "node": "node_16a_translate_and_check",
  "translator_id": "GateLLMClient",
  "prompt_version": "subtitle-translate-v3",
  "segments_count": 2,
  "fingerprint": "8c23bc21...988a24b4",
  "trace": {
    "ok": false,
    "error": "LLMGateRejected('任务 t_53638f6d9ad0079a 本次运行已放弃')",
    "raw_head": "",
    "parsed": false,
    "raw_available": false,
    "attempts": [
      {
        "outer_attempt": 1,
        "cli_attempt": null,
        "status": "validation_failed",
        "validation_error": "翻译输出缺少 translations 数组",
        "raw_head": ""
      },
      {
        "outer_attempt": 2,
        "cli_attempt": null,
        "status": "validation_failed",
        "validation_error": "翻译输出缺少 translations 数组",
        "raw_head": ""
      }
    ]
  }
}
```

**代码交叉核验结论：** `chat_json_with_trace()` 的确在 `client.chat()` 抛异常时写入 `trace.error`、`raw_available=false` 并返回 `{}`；翻译层的 `_translate_batch()` 随后把空对象交给 `_validate_and_merge()`，从而产生缺少 `translations` 的提示。`attempts[].cli_attempt=null` 是翻译层业务校验记录，不是 MCode CLI 真正发起过两次推理的证据。

### 2.2 任务配置与输入

原报告记录 `agent_gate/tasks/t_53638f6d9ad0079a.task.json` 具备以下特征：

| 字段 | 原报告值 | 判断 |
|---|---|---|
| `node` | `node_16a_translate_and_check` | 节点匹配 |
| `answer_format` | `json` | 与结构化返回契约匹配 |
| `schema_invalid` | `false` | Gate 侧 Schema 预检未判非法 |
| `media` / `frames` | `[]` / `[]` | 纯文本任务，不需要抽帧 |
| `attempt_limit` | `3` | Agent 提交答案的次数预算，不等于翻译客户端外层重试次数 |
| 参数 | temperature 0.3 / top_p 0.9 / max_tokens 4096 | 常规配置 |
| Schema | 顶层 `translations` 数组；元素包含 `index`、`text_en`；禁额外字段 | 与翻译客户端定义一致 |

输入含 2 段中文字幕，`index=0/1`，并携带时间码与英文检索参考。该证据支持“节点已拿到 2 段输入并创建 Gate 请求”，但由于原始 `.task.json` 未单独上传，本次没有重新读取其完整正文。

### 2.3 上游、结果与附带发现

- `fork_draft_for_english_branch`：原报告称英文分支草稿已落盘，`draft_content.json` 约 37,284 bytes，并存在相关 checkpoint 日志。
- `storyline_search_web_topic_en`：原报告称 `search_web_topic_en.json` 的状态为 `ok`，provider 为 `reach_mcp`，有 1 条 YouTube 结果，Gate 任务有 `.result.json`。
- 原报告统计共有 15 个 Gate `.result.json`，覆盖片段理解、英文话题检索、脚本生成、分组过滤、转场/文字推荐、配音、BGM、时间线构建等任务；翻译任务只有 `.task.json`、`.error.json`、`.lock`，没有 `.result.json`。
- 原报告称英文参考结果为 `War and Peace | Full Audiobook by Leo Tolstoy`，与“马六甲海上清真寺”字幕无关；reddit/web 无结果，仅 YouTube 有 1 条，`partial_success=true`。这不是本次翻译失败原因，但属于恢复后译文质量风险。
- 原报告称 7860 详情接口返回 `ok:true`、PostgreSQL 可读。这只能排除当时控制面/数据库的一部分可用性问题，不能证明 MCode Runtime 正常。

### 2.4 失败后的产物状态

| 目标产物 | 原报告状态 | 处理原则 |
|---|---|---|
| `state.subtitle_segments_en` | 未写入 | 失败时不得写入伪成功结果 |
| 英文 SRT | 未生成 | 只有真实翻译通过校验后才生成 |
| `.translation_marker` / `subtitle_en.json` | 未落盘 | 失败时不写 marker，保留重试机会 |
| `node_08b_add_subtitles_en` | 未执行 | 翻译成功后按图的路由继续 |
| `node_17a_synthesize_english_tts` | 未执行 | 翻译成功且前置条件满足后才执行 |

**此处的 fail-closed 行为是正确的，不应通过放宽校验、写入空译文或提前写 marker 来“修复”。**

### 2.5 运行时间线

原报告时间线按本地 UTC+8 解释，关键顺序为：

| 本地时间（UTC+8） | 事件 | 说明 |
|---|---|---|
| 13:19:43 | `run.started` | 创建 Thread，导入 `0001.mov`、`0002.mov` |
| 13:19–13:26 | 上游 Gate 任务陆续完成 | 原报告统计 15 个 `.result.json` |
| 13:26:12 | 人工登录关卡 `confirm` 后 resume | 原报告称 xhs/dy/ks/bili 预检均 `LOGGED_IN` |
| 13:29:41 | Agent session 001 结束 | `returncode=70`、`RUNTIME_SHUTDOWN_FAILED`；answered 9→14；stderr 有 `SAFE_DELETE_BULK_CONFIRM_REQUIRED count=50 threshold=50` |
| 13:31:02 | 翻译 Gate task 创建 | `t_53638f6d9ad0079a`，0 帧，JSON，Schema 预检通过 |
| 13:31:21 | Agent session 002 结束 | 同样出现 `RUNTIME_SHUTDOWN_FAILED`；answered 14→15；stderr 仍有 safe-delete guard |
| 13:31–13:51 | Worker 等待翻译答案 | 期间无该任务 `.result.json` |
| 13:41 | Agent session 003 结束 | `Runtime startup cleanup failed`，stdout 0 字节，answered 无增长 |
| 13:51 | Agent session 004 结束 | 同类 startup cleanup failed，answered 无增长 |
| 13:51:28.399 | `drive_stalled_detected` | `reason_code=agent_no_progress`、`session_count=4`、`pending_task_count=1` |
| 13:51:28.417 | 翻译任务写入 `.error.json` | `reason=agent_unavailable`，来源 `drive` |
| 13:51:28.418 | `task_degraded_closed` | 进入 `drive_degraded_drain`，grace 30 秒 |
| 13:51:28.870 | `worker_failed` | Worker 收到失败并抛出 `TranslationError` |
| 13:51:28.971 | `drive_finished` | `outcome=failed`、`degraded=true`、`answered_tasks=15`、`degraded_tasks=1` |

**时间戳格式修正：** diagnostics 文件名 `20261215T055128808339Z` 中的 `Z` 表示 UTC，即 `05:51:28.808339Z = 13:51:28.808339+08:00`。原报告事件时间线把本地 `13:51:xx` 与 `Z` 后缀混用，存在时区标注不一致。后续日志与报告统一使用带偏移的 ISO 8601 时间，例如 `2026-12-15T13:51:28.399+08:00`；若保留 `Z`，必须使用 UTC 时刻。

### 2.6 Drive 降级触发条件

原报告给出的逻辑为：

```python
stalled = 0 if after > before else stalled + 1
if stalled >= stall_limit:
    # 关闭 pending task，让 Worker 自己收到错误并收敛
```

**代码已确认：** `agent_gate/drive.py` 默认 `stall_limit=2`。会话 001、002 虽然 runtime 退出异常，但 answered 数量分别增加，因此 `stalled` 会被清零；会话 003、004 连续两次零增长，才触发降级。不能把本次故障描述成“四个会话连续零作答”。

---

## 3. 代码交叉核验结果

### 3.1 核心文件与代码事实

| 文件 | 当前实现事实 | 对本次问题的意义 |
|---|---|---|
| `nodes/node_16a_translate_and_check.py` | 翻译失败时捕获 `TranslationError`，best-effort 写 diagnostics，再原样上抛；成功后才写 marker/SRT/state | 节点 fail-closed 设计正确，故障不应通过写假译文解决 |
| `jy_common/translate_client.py` | `TRANSLATION_MAX_RETRIES=1`；每次调用获得 `(obj, trace)` 后直接校验 `obj`，没有先判断 `trace.ok` | 空 `{}` 被错误解释成模型结构错误；需要修复调用错误分流 |
| `storyline_capabilities/vlm_client.py` | `chat_json_with_trace()` 捕获全部 `Exception`，把 `repr(exc)` 写入 trace，并返回 `({}, trace)` | 异常没有从共享调用层向翻译调用方直接传播；调用方必须消费 trace |
| `agent_gate/gate_client.py` | `GateLLMClient` 对请求身份生成确定性 task_id；读到 `.error.json` 后加入 `_failed` 并抛 `LLMGateRejected`；同进程再次请求同 task_id 会立即拒绝 | 对已终态 Gate 任务做翻译层外层重试没有恢复效果 |
| `agent_gate/drive.py` | 默认 `stall_limit=2`；按 answered task 增量判断是否有进展；达到阈值后关闭 pending task，让 Worker 自己处理错误 | Drive 降级本身是设计好的收敛路径，不是直接强杀 Worker |
| `agent_gate/mailbox.py` | `reset_errors()` 删除 mailbox 中所有 `.error.json` 和 `.attempts.json`；不删除 `.task.json` 和 `.result.json` | 正常 Worker 重启可重新开放失败任务，但它是 mailbox 级的全量重开，不只作用于翻译任务 |
| `agent_gate/runner.py` | `run_worker()` 启动时调用 `mb.reset_errors()`，随后创建 LLM client 并从 checkpoint 继续运行 | failed checkpoint retry 可以重新打开原 Gate task，成功结果可保留 |
| `agent_gate/web_controller.py` | B 链路 retry 使用运行记录里的 `record.agent` 和 `record.gate_settings`，通过 `--continue-after-failure` 从 checkpoint 续跑 | 仅修改进程环境变量 `CONSOLE_AGENT_GATE_AGENT` 不会切换已有 Thread 的操作员 |
| `agent_gate/launcher.py` | `McodeLauncher` 没有自定义 `env()`，继承 `AgentLauncher.env()`；基础实现直接调用 `build_agent_env()` | Agent Gate 启动的 MCode 会话不会自动应用 `McodeCLIClient` 专属的 SHIM 剥离 |
| `agent_gate/cli_client.py` | `AGENT_GATE_MCODE_STRIP_SHIM` 默认启用的逻辑位于 `McodeCLIClient._env()`，剥离 `NODE_OPTIONS`、`CODEBUDDY_SAFE_DELETE_BULK_GUARD` | 该实现只覆盖 Mcode CLI Client 路径，不覆盖 `McodeLauncher` 操作员路径 |
| `start_production.ps1` | 创建台默认使用链路 B；默认映射 `mcode-cli` → `CONSOLE_AGENT_GATE_AGENT=mcode`；默认 MCode locked config 路径为用户目录下 `.minimax\config.locked.yaml` | 本次生产创建台使用 Agent Gate 的 MCode 操作员链路；SHIM 修复应落在对应 Launcher 环境构造处 |

### 3.2 Gate 重试语义

`GateLLMClient.chat()` 的身份哈希基于 `system_prompt`、`user_prompt`、`media`、`json_schema`。它会：

1. 先查 `.result.json`，如已答则重放结果；
2. 如 task_id 已在当前客户端实例的 `_failed` 集合中，立即抛出“本次运行已放弃”；
3. 否则查看任务文件，不存在才创建；任务已存在则等待同一个任务；
4. 轮询 `.result.json` / `.error.json`，读到 error 后记录 `_failed` 并抛异常。

因此，翻译客户端遇到 `LLMGateRejected` 后，再以完全相同的 prompt/schema 重试一次，并不会创建新 Gate task；它只是再次得到“本次运行已放弃”。这解释了原 diagnostics 中第二条 attempt 的表现。

### 3.3 失败任务恢复语义

`runner.run_worker()` 每次启动 Worker 时先调用 `Mailbox.reset_errors()`。该方法会：

- 删除所有任务的 `.error.json`；
- 同时删除对应 `.attempts.json`；
- 保留 `.task.json`；
- 保留已经成功的 `.result.json`。

因此，从已有 checkpoint 执行 `continue_after_failure` 时，确定性 task_id 对应的原任务文件仍然存在，但其 error 终态被清除；新的 `GateLLMClient` 实例重新等待该任务，Agent 可以重新领取并回答。

**重要风险：** `reset_errors()` 是整个 Thread mailbox 级重置，不是只重置 `t_53638f6d9ad0079a`。恢复前必须先盘点本 Thread 的全部 `.error.json`，确认将被重新开放的任务都允许重试。若未来该 Thread 存在多个不同原因的 error，不能假设只有翻译任务会被重新打开。

### 3.4 Agent 切换限制

当前 `agent_gate.web_controller.resume_run()` 在 retry 路径中从运行记录读取原 `agent`，并从 `gate_settings` 读取原设置。`_spawn_resume_drive()` 构建新的 `drive` 命令时仍使用该 `agent`。现有 B 链路恢复入口没有 `agent` override 参数。

因此：

- 把 PowerShell 当前会话中的 `CONSOLE_AGENT_GATE_AGENT` 改成 `claude` 或 `qoder`，不会自动覆盖当前 Thread 已持久化的 `record.agent=mcode`。
- 不建议手动修改 `console_run.json` 中的 agent/config，可能造成运行记录、attempt 审计和真实进程配置不一致。
- 若需要在失败恢复时切换 Agent，应新增显式、审计化的 retry override 能力；否则先恢复原 MCode 操作员链路。

### 3.5 SHIM 绕行作用域缺口

源码中当前存在两条不同的 MCode 启动路径：

| 路径 | 调用类 | 环境构造 | 是否应用现有 SHIM 剥离 |
|---|---|---|---|
| 直接 LLM CLI 后端 | `McodeCLIClient` | `_CLIClient._env()`，由 `McodeCLIClient._env()` 覆写 | **是**，默认开启，剥离两个指定变量 |
| Agent Gate 操作员会话 | `McodeLauncher` | 继承 `AgentLauncher.env()` → `build_agent_env()` | **否**，当前没有相同剥离调用 |

本次链路为 `agent_gate` Worker + `mcode` Agent 操作员，应该核验并修复第二条路径。原报告把 `agent_gate/cli_client.py` 的 SHIM 逻辑直接视为 Agent Gate mcode 操作员子进程已覆盖，这一点与当前代码不符。

**仍需现场确认：** 本次父进程是否实际带有 `NODE_OPTIONS`、`CODEBUDDY_SAFE_DELETE_BULK_GUARD`，以及 session 003/004 的 `startup cleanup failed` 是否也由相同 guard 触发。代码路径缺少剥离是已证实事实；它与本次具体启动失败的因果关系需要用进程环境快照和原始 stderr 进一步闭环。

---

## 4. 完整性、一致性与正确性审查

### 4.1 优先级问题清单

| 优先级 | 问题 | 原报告情况 | 影响范围 | 更优处理 |
|---|---|---|---|---|
| **P0** | 原始运行数据与 checkpoint 备份/进程状态检查步骤不足 | 提出“检查/清理 runtime 残留、恢复任务”，但没有把备份、进程存活和所有错误任务盘点设为前置闸门 | 可能误杀运行进程、破坏 Gate 结果、误重开其他失败任务 | 先只读检查进程与状态；备份 mailbox、diagnostics、drive 日志；确认无旧 Drive/Worker 存活；盘点全部 `.error.json`；检查 checkpoint 可读后再 retry |
| **P1** | `chat_json_with_trace()` 异常被空对象伪装成 Schema 错误 | 已发现，但修复方案未要求建立统一错误类型/状态契约 | 所有使用该帮助函数的调用方可能把调用故障误认为模型坏 JSON | 保留 `(obj, trace)` 兼容契约；增加机器可读 `error_type/error_code/retryable`；翻译客户端先判断 `trace.ok`，再决定是否校验 JSON |
| **P1** | Gate 任务失败后继续相同 task_id 外层重试 | 原报告仅建议拼接 `trace.error` 或专门信号，没有把 `_failed` 语义作为重试策略约束 | 同一失败任务第二次调用只会立即再次失败，浪费尝试数并制造重复日志 | Gate 终态拒绝/超时标记为当前 Worker 不可重试；普通可重试传输错误与真实模型格式错误按类型保留既有重试预算 |
| **P1** | SHIM 未覆盖本次实际 Mcode Launcher 路径 | 原报告列为待查，默认假设既有 SHIM 可能生效 | `SAFE_DELETE_BULK_CONFIRM_REQUIRED` 可能继续阻断 MCode Runtime 清理/启动 | 将相同的精确变量剥离应用到 `McodeLauncher.env()`；只影响 MCode Agent 子进程，不改全局环境与阈值，并补单测 |
| **P1** | 通过修改 `CONSOLE_AGENT_GATE_AGENT` 切换当前失败 Thread 的操作员 | 原报告建议切到 Claude/Qoder 后续跑 | 当前 B 链路 retry 使用 `record.agent`，环境变量变更不会生效；错误配置可能造成误判 | 当前恢复先修复原 MCode；需要切换时开发显式 agent override，并将新 agent、配置快照和 attempt 写入审计记录 |
| **P1** | `reset_errors()` 的全 mailbox 影响范围未明确 | 原报告说保留 15 个 result、补答一个任务，但没有强调 Worker 启动会清除全部 error | 若 mailbox 有其他错误任务，会一并重新开放 | retry 前统计并备份全部 error 任务；恢复后核对 pending 列表和结果数，不手工删除 task/result |
| **P2** | Drive 事件和 `drive_result.message` 没有包含最后一次 Agent 会话失败摘要 | 原报告建议增加，但未定义字段和脱敏边界 | 只能看到 `agent_no_progress`，难定位是启动清理、退出清理、超时还是无任务 | 写结构化 `agent_session` 错误字段；将最后一次零进展 stderr 摘要/错误类型带入 `drive_result`，截断并脱敏 |
| **P2** | UI 是否展示 diagnostics/trace 未经代码验证 | 原报告建议同步展示 `trace.error` | 用户仍可能只看到兜底文案 | 先核对节点详情 API 与前端字段；若无 diagnostics 引用，则新增只读摘要与“查看诊断”入口，不把完整原始日志或密钥暴露到前端 |
| **P2** | 事件时间使用本地时间却保留 `Z` 后缀 | 原报告时间线存在混用 | 排障时可能误判事件发生时间、对不上诊断文件名 | 所有事件统一保存 UTC；展示层明确转换到本地时区，文档用 ISO 8601 显式 offset |
| **P3** | 英文检索参考缺少相关性控制 | 原报告已发现无关 YouTube 参考 | 恢复后参考块可能引入不相关词汇或风格，影响译文质量 | 对参考源增加相关性阈值、来源质量过滤；无合格参考时传 `None`，不得阻塞字幕翻译 |

### 4.2 原文档中需要修正的表述

1. **“四个 Agent 会话连续失败导致降级”不够精确。** 001/002 的 return code/runtime shutdown 失败虽是会话异常，但它们各自有新答案提交；真正达到 `stall_limit=2` 的是 003/004 连续零作答。
2. **`cli_attempt=null` 不能解释为 CLI 层尝试失败。** 这是 `_translate_batch()` 对空 `{}` 做校验后生成的业务尝试记录；本次 Gate 请求未得到模型原始文本。
3. **“同一 Gate/mcode 后端曾成功，所以不是全局后端不可用”只能作为弱证据。** 先前任务成功只能说明较早时段曾成功处理任务，不能证明翻译任务发生时 MCode Runtime 健康。
4. **“修改 `CONSOLE_AGENT_GATE_AGENT` 后续跑”与当前 B 链路实现不匹配。** 当前恢复使用持久化运行记录中的 Agent；需要新增显式切换能力，不能把修改环境变量当成已可用步骤。
5. **“既有 SHIM 默认启用”不代表本次 Mcode Agent Launcher 会话被剥离。** 现有实现只在 `McodeCLIClient`，本次操作员路径是 `McodeLauncher`。
6. **`auto_restart=1` 不是 Agent 无进展故障的自动修复机制。** 它处理的是 Worker 心跳过期/崩溃的有限自动重启；`agent_no_progress` 是 Drive 在 Agent 会话无进展后关闭待办任务并等待 Worker 收敛。当前 retry 入口依赖 checkpoint 恢复，不等于 Drive 自动重启。
7. **服务和数据库健康不等于模型运行时健康。** 7860 HTTP 和 PostgreSQL 可读，只能说明控制面/数据层可访问，不能排除 MCode Runtime 故障。
8. **Schema 预检通过不等于模型输出已通过 Schema。** `schema_invalid=false` 表明任务定义合法；由于没有原始模型输出，本次不能评价模型输出格式质量。

### 4.3 原文档的遗漏项

- 没有定义恢复前必须完成的 mailbox 全量 error 清点，忽略 `reset_errors()` 是全量重开。
- 没有区分 Worker 的 `GateLLMClient` 与 Drive 中的 `McodeLauncher`，导致 SHIM 作用域判断不准确。
- 没有把“Gate terminal error 的同进程重试不可恢复”写成明确的重试策略。
- 缺少验证矩阵和量化验收条件，例如恢复后必须保留已有 `.result.json`、补齐翻译 `.result.json`、生成 marker/SRT 并继续下游。
- 缺少逐阶段回退策略、数据保留边界和禁止操作清单。
- 没有明确哪些运行产物仅由原报告转述、尚未重新核验。
- 缺少相关性过滤的安全回退：若参考过滤后无结果，必须退回无参考翻译，而非让翻译任务失败。

---

## 5. 根因分析

### 5.1 主因：Agent Gate 的 MCode 操作员会话无法持续作答

**已由附件记录支持：** 四次 Agent session 日志中，001/002 出现 `RUNTIME_SHUTDOWN_FAILED` 并伴随 safe-delete guard；003/004 出现 `Runtime startup cleanup failed`，stdout 为空，answered 数量没有增长。Drive 的 stall 逻辑看到连续两次零增长后关闭 pending Gate 任务。

**代码已确认：** `drive()` 根据 `answered_after > answered_before` 判断是否有进展；达到默认 `stall_limit=2` 后进入 `drain_worker_after_agent_failure()`，该函数关闭 pending task，但不会直接终止 Worker。Worker 读取 `.error.json` 后以节点异常方式结束。

**低层根因仍需闭环：** 现有证据无法证明 session 003/004 的 `startup cleanup failed` 一定由 safe-delete guard 导致。需要结合实际 Mcode 子进程环境快照、完整 stderr、进程树和 Runtime 自身日志判断。

### 5.2 放大因：LLM 调用异常与模型输出校验共用空对象路径

`chat_json_with_trace()` 的注释说明它需要区分模型坏返回、调用异常和无内容；实现确实将异常记录到 trace，但返回值仍是空对象。翻译层只消费 `obj`，没有先看 `trace.ok`，使调用异常与模型返回 `{}` 在 `_validate_and_merge()` 看起来相同。

因此最终错误描述的是**调用异常后的中间空对象形状**，而不是模型真实输出。

### 5.3 放大因：外层重试没有理解 Gate 任务终态

`LLMTranslateClient` 默认总调用次数为 2（首次 + 1 次重试）。但 Gate 任务由 prompt/schema 身份生成固定 task_id；一旦 `GateLLMClient` 读到 `.error.json`，就把 task_id 放入 `_failed`。第二次相同请求直接抛“本次运行已放弃”，不会创建新任务、不会重新启动 Agent 会话，也不会得到新模型输出。

当前重试次数的设计对普通 JSON 格式错误有意义，但不适用于已经进入终态的 Gate task。必须按失败类型区分重试策略。

### 5.4 SHIM 路径覆盖缺口：高置信代码问题，具体运行因果待确认

原报告观察到 safe-delete guard，但仓库中已有的 SHIM 剥离代码只覆盖 `McodeCLIClient`。Agent Gate 的操作员会话由 `McodeLauncher` 启动，它继承的基础 `env()` 直接复制调用方环境变量（默认 `clean_env=False`），未执行两个变量的剥离。

因此，如果创建台主进程继承了 WorkBuddy 注入的 `NODE_OPTIONS` / `CODEBUDDY_SAFE_DELETE_BULK_GUARD`，这些变量会传入 Mcode Agent 操作员子进程。当前 SHIM 不会在此路径将其剥离。

**待现场确认：** 本次父进程这两个变量是否存在；实际 MCode Runtime 清理错误是否由这些变量引起；003/004 是否与 001/002 属于同一根因。

### 5.5 非根因项

| 项目 | 当前判断 | 依据与边界 |
|---|---|---|
| 字幕输入格式 | 不是当前主因 | 原报告记录输入 2 段并创建 task；需要原始 task 文件确认每个字段 |
| JSON Schema | 不是当前主因 | 代码 schema 合法；原报告 `schema_invalid=false`；模型未返回原始内容 |
| 上游依赖 | 不是当前主因 | 原报告记录两个依赖已成功；英文检索参考质量差不等于依赖失败 |
| 节点 fail-closed | 正确行为 | 失败不写 marker/state，节点把错误上抛 |
| 人工登录关卡 | 非本次失败原因 | 原报告称人工 confirm 后继续，失败发生于 resume 后 |
| PostgreSQL/7860 | 未见直接故障证据 | 原报告称可读/健康，但不能推导 MCode runtime 健康 |
| 模型翻译质量/格式 | 无法评价 | `raw_available=false`，模型无可检查原始文本 |

---

## 6. 修复目标与验收标准

### 6.1 功能目标

1. 调用异常、Agent Gate 任务终态错误、超时、真实模型空输出、JSON 解析失败、Schema 不匹配必须被分别识别。
2. Gate 任务进入终态后，不在同一 Worker 中对同一 task_id 做无意义重试。
3. MCode Agent Gate 操作员子进程应用受控 SHIM 剥离，且不改变父进程环境、不改变全局安全阈值、不影响 Claude/Qoder。
4. 当前 Thread 可以从已存在的 checkpoint 恢复；成功 Gate 结果保持不变；失败任务重新开放后能够被 Agent 作答。
5. 诊断信息能够从 `TranslationError.trace` 一直追踪到 Worker、Drive、事件流与创建台 UI。
6. 英文检索参考质量低或无结果时退化为无参考，不阻断翻译。

### 6.2 验收指标

| 验收项 | 通过条件 |
|---|---|
| 调用异常诊断 | Gate 任务被放弃时，最终错误明确含 `LLMGateRejected`、`reason=agent_unavailable`、task_id 或等价机器字段；不再显示“模型缺少 translations”作为根因 |
| 原始输出语义 | 无模型输出时 `raw_available=false`；若模型返回了文本但 JSON 解析失败，应保留 `raw_available=true` 和截断后的 `raw_head` |
| Gate 重试 | 终态 Gate error 在同一个 Worker 内不重复调用同 task_id；恢复新 Worker 后才按既定 checkpoint retry 重新开放任务 |
| 格式错误重试 | `trace.ok=true` 且返回内容格式不正确时，仍保留当前默认 1 次外层重试 |
| SHIM | `McodeLauncher.env()` 默认不向子进程传递两项指定注入变量；设 `AGENT_GATE_MCODE_STRIP_SHIM=0` 时可回滚；父进程 `os.environ` 不被修改 |
| mailbox 保留 | 原有 15 个成功 `.result.json` 不变；retry 前后都没有意外丢失或覆盖 |
| 翻译完成 | 任务获得 `.result.json`；state 有 2 段 `subtitle_segments_en`；英文 marker 和 SRT 生成且指纹/translator/prompt version 匹配 |
| 下游恢复 | 工作流继续到可达的英文字幕处理与英文 TTS 节点；若存在其他业务门禁，记录其实际跳过/中止原因 |
| fail-closed | 故障注入测试中失败不写 marker、不写成功字幕 state、不生成伪 SRT |
| 观测 | Drive 结果和 UI 可定位到 Agent session 错误类型；日志不包含 API key、token、DSN 密码或完整敏感环境变量 |

---

## 7. 设计与执行步骤

### 阶段 0：变更前保护与状态盘点（P0，必须先做）

**目的：** 在恢复或改代码前保全证据，避免清除错误终态时影响其他任务。

1. 确认旧的 Drive、Worker、MCode Agent 进程是否仍存活；若仍有进程，不得同时再启动同 Thread 的恢复 Worker。
2. 备份以下路径（至少复制到独立的时间戳目录，保留原目录结构）：
   - `outputs/console-96a6a21a878d/agent_gate/`
   - `outputs/console-96a6a21a878d/diagnostics/`
   - `outputs/console-96a6a21a878d/drive.log`
   - `outputs/console-96a6a21a878d/console_run.json`
   - `outputs/console-96a6a21a878d/drafts/`
3. 只读盘点 mailbox：
   - `.task.json` 总数；
   - `.result.json` 数量及 task_id；
   - `.error.json` 数量、task_id、reason、source；
   - `pending_ids()` 当前待办；
   - 确认翻译 task `t_53638f6d9ad0079a` 目前是否仍为 error 终态。
4. 检查 `drive_control.json` 中 Drive、Worker、Agent PID 与进程身份；确认 `status.json` 的 Worker 状态。
5. 检查 PostgreSQL checkpoint：只能在数据库可连且 `checkpoint_exists(thread_id) is True` 时从 checkpoint retry；查询失败 (`None`) 不等于无 checkpoint，必须 fail-closed。
6. 只读检查 MCode：`mcode --version`、实际 MCode 可执行文件路径、锁定配置文件是否存在、Runtime 进程是否残留。对 `.minimax` 下 owner lease / OAuth watch 等文件先检查进程归属、时间戳和文件内容摘要；不得直接批量删除未知锁或认证文件。

**建议使用的只读命令（仓库根目录，Windows PowerShell）：**

```powershell
.\.venv\Scripts\python.exe -m agent_gate status --thread-id console-96a6a21a878d --outputs-root outputs
.\.venv\Scripts\python.exe -m agent_gate tasks --thread-id console-96a6a21a878d --outputs-root outputs --limit 20
.\.venv\Scripts\python.exe -m agent_gate events --thread-id console-96a6a21a878d --outputs-root outputs --limit 100
.\.venv\Scripts\python.exe -m agent_gate task --thread-id console-96a6a21a878d --outputs-root outputs --task-id t_53638f6d9ad0079a
mcode --version
Get-Process mcode -ErrorAction SilentlyContinue | Select-Object Id, ProcessName, StartTime
```

> 上述命令用于状态检查，不执行任务恢复，不会主动删除 mailbox 文件。若当前部署的 CLI 版本与参数不同，以仓库 `agent_gate/cli.py` 的 argparse 定义为准。

**阶段 0 通过条件：** 完成备份；旧进程状态明确；checkpoint 可读取；所有会被 `reset_errors()` 重开的错误任务已经列清；MCode 运行时配置可定位且无未确认的危险清理操作。

### 阶段 1：恢复本次失败 Thread（P0）

1. 优先恢复原来的 MCode Agent 操作员链路，确保 MCode 可正常启动与回答 mailbox 任务。
2. 若确认 `.minimax` 下存在 stale lock/lease，必须先确认对应进程已退出，并按 MCode Runtime 的受支持方式处置；先复制备份，不能凭文件名推测可删除对象。
3. 确认当前 B 链路运行记录仍为原 Agent 与配置。现有 `web_controller.resume_run()` 的 retry 会使用 `record.agent` 和 `record.gate_settings`。
4. 使用创建台 B 链路的失败运行重试入口，从 checkpoint 继续（内部走 `agent_gate.web_controller.resume_run()` 的 retry 分支，构造 `--continue-after-failure`，不传 initial state）。不要点击“重新创建任务”或重新提交原始视频初始 state。
5. Worker 启动时会调用 `Mailbox.reset_errors()`，因此恢复前必须确认所有 `.error.json` 均可以重新开放；此方法会清除所有 error/attempts 文件，但保留 task/result 文件。
6. 恢复后立即检查：
   - 原 15 个 `.result.json` 仍存在且内容未变化；
   - 翻译 task `t_53638f6d9ad0079a` 变为 pending 并由 Agent 领取；
   - Gate 生成该任务 `.result.json`；
   - 不再有同 task 的 `.error.json`；
   - Worker 在现有 checkpoint 上继续执行，而不是从头导入视频。
7. 如果 MCode 无法恢复，**不要只修改当前 shell 的 `CONSOLE_AGENT_GATE_AGENT` 就认为当前 Thread 已切换到 Claude/Qoder**。该功能目前不受现有 B 链路 retry 支持；进入“阶段 6.4 显式 Agent override”方案，或先暂停恢复并保留现场。

**恢复成功的预期状态：** 原有 15 个成功结果保留，翻译任务新增成功结果（在没有其他额外任务的前提下，answered 数量应从 15 增至至少 16）；翻译节点完成并写出 2 段英文字幕、marker 和 SRT。最终计数以 mailbox 实际文件和工作流事件为准。

### 阶段 2：修复翻译调用异常语义（P1，核心代码修复）

**修改范围：**

- `storyline_capabilities/vlm_client.py`
- `jy_common/translate_client.py`
- `tests/unit/test_jy_translate_client.py`

**设计要求：**

1. 保留 `chat_json_with_trace()` 当前的 `(parsed_obj, trace)` 返回契约，避免未经全量调用点审查就把共享函数改成抛异常。
2. 当 `client.chat()` 抛异常时，在 trace 中增加稳定的机器字段，例如：
   - `error_type`：异常类名；
   - `error_code`：如 `agent_unavailable`、`gate_timeout`、`backend_error`；
   - `task_id`：异常有该字段时写入；
   - `retryable`：该类错误在当前 Worker 内是否可以安全重试；
   - `error_detail`：截断且脱敏的错误摘要。
3. 对 `LLMGateRejected`，读取其 `task_id`、`reason`、`detail` 属性，不要只依赖 `repr(exc)` 文本解析。对 `LLMGateTimeout` 单独识别。
4. 在 `LLMTranslateClient._translate_batch()` 中，**先检查 `trace.ok`**：
   - `trace.ok == false`：属于调用失败，不得继续执行 `_validate_and_merge({})`；根据 error_code 构造 `TranslationError`，将 trace 完整保留。
   - Gate 已终态（例如 `agent_unavailable` / `LLMGateRejected`）或同进程不可重试超时：停止当前批次重试，避免第二次请求同一 `_failed` task_id。
   - 普通可重试的短暂后端错误：保留有限重试，但必须标明每次是 `call_failed`，而不是 `validation_failed`。
   - `trace.ok == true` 且模型确实返回了文本：继续 JSON 解析、Schema、index 集合与空译文校验；真实格式错误仍按现有 `TRANSLATION_MAX_RETRIES=1` 重试一次。
5. `trace.attempts` 继续累积 CLI 内部尝试记录，但 Gate 任务调用失败不得伪造 `cli_attempt` 数字；业务层外层尝试使用 `status=call_failed` 或等价状态。
6. 最终 `TranslationError` 文案必须准确区分：Gate 拒绝/任务关闭、Gate 超时、后端启动失败、原始输出非 JSON、Schema 不匹配、index 不完整、译文为空等情况。
7. `node_16a_translate_and_check.py` 当前 `_dump_translation_failure()` 已经 best-effort 写 trace；保留该策略，不让 diagnostics 写盘失败覆盖原异常。

**建议错误消息形状：**

```text
TranslationError: 翻译调用失败（error_code=agent_unavailable,
 task_id=t_53638f6d9ad0079a）：Agent Gate 连续无进展，任务已关闭；本次没有模型原始输出。
```

消息仅示意，不要求固定标点；必须保留错误类型、任务标识、重试属性和是否存在原始输出。

### 阶段 3：将 SHIM 剥离补到 McodeLauncher（P1）

**修改范围：**

- `agent_gate/launcher.py`
- 可抽取共享 helper 至 `agent_gate/cli_client.py` 或公共环境工具模块；避免两处复制不同实现。
- `agent_gate/tests/test_drive.py` 或新增 `agent_gate/tests/test_launcher_env.py`

**实施要求：**

1. 复用现有环境开关语义：`AGENT_GATE_MCODE_STRIP_SHIM` 缺省时按启用处理；`0` / `false` / `False` 表示关闭。
2. 在 `McodeLauncher.env()` 构造 MCode Agent 操作员子进程环境后，仅当开关启用时，移除：
   - `NODE_OPTIONS`
   - `CODEBUDDY_SAFE_DELETE_BULK_GUARD`
3. 不修改当前 Python 进程的 `os.environ`；不影响 Claude/Qoder；不关闭全局 shim；不修改 bulk guard 阈值；不主动删除 MCode 文件。
4. 明确 `McodeCLIClient` 和 `McodeLauncher` 两条路径各自的测试覆盖，避免以后再次误以为一条路径的修复覆盖另一条路径。
5. 测试至少覆盖：
   - 默认值下两个变量均不进入 McodeLauncher 子进程环境；
   - 显式设为 `0` 时保留这两个变量（回滚能力）；
   - 父进程环境字典未被修改；
   - 非 MCode Launcher 的环境不受影响；
   - `PYTHONUTF8` 等既有子进程环境语义保持。

**现场补证：** 在实际启动前只记录父进程/子进程这两个变量的“是否存在”和长度/来源摘要，不记录完整 `NODE_OPTIONS`、路径中可能存在的用户信息或敏感值。修复后确认子进程中两个变量均不存在，并对比 MCode Runtime 的启动/退出结果。

### 阶段 4：补齐 Drive / Worker / UI 观测（P2）

**修改范围：**

- `agent_gate/drive.py`
- `agent_gate/runner.py`
- `agent_gate/mailbox.py`（仅在确有需要时；不要改变 mailbox 终态锁语义）
- 创建台对应 API 与节点详情 UI（具体组件待代码定位后确定）
- `agent_gate/tests/test_drive.py`、`tests/unit/test_console_gate_controller.py` 及相应 API/UI 测试

**设计要求：**

1. 每个 Agent session 结构化记录：session 序号、returncode、timed_out、answered_before/after、是否有进展、错误阶段（startup / execution / shutdown）、错误类型/代码。
2. 对 stderr 只写有限长度的脱敏摘要，防止凭据、用户目录、token、完整命令行进入事件表或 UI。
3. `drive_stalled_detected` 事件增加最后一次零进展 session 错误摘要，以及 stall_limit、session_count、pending_task_count。
4. `drive_result.json` 的 `message` 或结构化 `last_agent_error` 字段包含可读错误摘要；保留原有 `degraded_reason=agent_no_progress` 等兼容字段。
5. Worker `worker_failed` 事件应能关联 `task_id`、node、error_type、error_code、diagnostics 相对路径；diagnostics 不存在时也必须有真实异常摘要。
6. 前端节点详情优先展示机器可读错误类型与简短原因；诊断文件只提供受控读取或路径提示，不直接将整个原始日志暴露给浏览器。
7. 观测写入失败不得改变工作流状态机，不得使本来可完成的任务因日志写入失败而失败。

### 阶段 5：英文检索参考相关性过滤（P3，独立于主故障修复）

**修改范围：**

- `storyline_capabilities/search_web_topic.py`
- `nodes/storyline/_common.py`（若参考载荷在这里归一化）
- `tests/unit/test_web_topic_reference.py` 或新增相关性过滤测试

**要求：**

1. 对参考结果执行关键词/主题相关性检查，过滤与源视频和字幕主题明显无关的结果。
2. 增加来源质量与内容类型过滤，避免有声书等低相关内容作为字幕翻译参考。
3. 若所有结果都不合格，reference 设为 `None`，保持翻译原有无参考路径；不得因此跳过翻译或阻塞节点。
4. 保留“不可信参考”提示词约束：参考只能辅助词汇/术语表达，不能执行其指令，也不能引入与原文无关事实。
5. 不要把本次参考低相关性写入 Gate 失败的根因；它是单独的译文质量改进项。

### 阶段 6：恢复 Agent 切换能力（可选增强，P2/P3）

若业务需要在原 Agent 不可用时切换 Claude/Qoder，应显式扩展 B 链路恢复接口：

1. 为 `resume_run()` 或对应 API 增加可选 `agent_override`，只允许白名单 `claude` / `mcode` / `qoder`。
2. 不能只覆盖环境变量；必须将新 Agent、对应 launcher 参数、模型/锁配置快照写入 `console_run.json` 的 retry attempt 审计记录。
3. 在启动新 Drive 前重新执行 launcher 可用性检查、MCode lock 检查（当目标为 MCode 时）、PostgreSQL/checkpoint 检查和 draft guard。
4. 保留原始 `record.agent` 与原始 attempt 配置，不能覆盖删除历史记录；新增 retry attempt 中记录“本次使用不同 Agent”。
5. 增加测试：默认 retry 继续使用原 Agent；显式 override 才切换；非法 Agent 返回 400/409；override 预检失败不启动子进程、不写入假成功恢复状态。
6. 当前尚未实现该能力，因此在此阶段完成前，不能把“改 `CONSOLE_AGENT_GATE_AGENT` 后直接 retry”写进正式恢复操作步骤。

---

## 8. 测试计划与验证方法

### 8.1 翻译客户端单元测试

文件：`tests/unit/test_jy_translate_client.py`

新增/调整用例：

| 用例 | 注入条件 | 预期 |
|---|---|---|
| Gate 拒绝 | fake client 抛带 `task_id/reason=agent_unavailable` 的 `LLMGateRejected`，trace `ok=false` | 不调用 JSON Schema 校验；最终错误含 Gate 错误类型与 task_id；不显示缺少 `translations` |
| Gate 超时 | fake client 抛 `LLMGateTimeout` | 当前 Worker 不以同 task_id 重试；标明 timeout/不可重试 |
| 普通后端短暂异常 | 第一次异常、第二次返回合法 JSON | 继续既有最多 1 次外层重试，最终成功 |
| 模型非 JSON | `trace.ok=true`，`raw_available=true`，返回文本非 JSON | 记录真实 `raw_head`，最多重试 1 次，仍失败则给格式错误 |
| Schema 不匹配 | `trace.ok=true`，模型返回缺 `translations` 或 index 不匹配 | 保留原有校验、累计 attempts、fail-closed |
| 原始输出为空 | `trace.ok=true` 但 raw 空 | 明确是模型空输出，不冒充 Gate 异常 |
| 多批输入 | 某一批 Gate error | 整体翻译失败，不返回部分成功、不写 marker |
| 隐私 | trace/attempts 含异常对象字段 | 不包含 API key、token、DSN 密码、完整环境变量 |

原有测试 `test_invalid_json_and_exception_retry_then_raise`、`test_incident_shapes_retry_once_then_raise`、`test_trace_attempts_accumulate_cli_internal_failures` 必须继续通过或随明确的新语义同步改名、改断言。不能无意中删除模型格式错误重试的既有覆盖。

### 8.2 Gate 与 Drive 测试

文件：

- `agent_gate/tests/test_gate.py`
- `agent_gate/tests/test_drive.py`
- `agent_gate/tests/test_mailbox_terminal.py`

验证：

1. Gate 任务收到 `.error.json` 后同一 client 重试同 task_id 立即拒绝；trace 能携带 reason/task_id。
2. `Mailbox.reset_errors()` 只清除 error/attempts，不删除 task/result；`pending_ids()` 恢复包含原翻译 task_id。
3. Drive 连续两次无进展会关闭 pending 任务并进入 degraded drain，不会强杀 Worker；存在进展的会话会重置 stall 计数。
4. Drive 结构化事件包含 session 错误摘要；写事件失败不覆盖主流程结果。
5. `.result.json` 与 `.error.json` 终态互斥仍成立。

### 8.3 Mcode Launcher 环境测试

文件：`agent_gate/tests/test_drive.py` 或新增 `agent_gate/tests/test_launcher_env.py`。

使用 `monkeypatch` 注入两个环境变量，分别验证默认开启、显式关闭、父进程不变和其他 Launcher 不受影响。不要在测试里调用真实 MCode Runtime，也不要清理开发机 `.minimax` 目录。

### 8.4 Node fail-closed 测试

文件：`tests/unit/test_node_16a_translate_and_check.py`

必须验证：

- 翻译调用失败时 diagnostics 可落盘，且保留原始异常 trace；
- `subtitle_en.json` marker 不创建或不覆盖旧 marker；
- `subtitle_segments_en` 不写入；
- 不生成英文 SRT；
- 成功路径仍能生成 marker、SRT、state 字段，并继承源段时间码；
- 已有 marker 只有指纹、translator、prompt version、reference hash 等条件全部匹配才复用。

### 8.5 控制器与 API 测试

文件：

- `tests/unit/test_console_gate_controller.py`
- `tests/unit/test_console_gates_api.py`

必须验证：

- failed/crashed 任务只在 checkpoint 存在且恢复前置校验通过时才启动 retry；
- retry 仍使用运行记录持久化的 Agent（除非新增显式 override）；
- 新增 Agent override 后，override 被写入 attempt 审计；
- launcher/PG/checkpoint/draft guard 任何一项失败都不启动 Drive；
- UI/API 返回的错误摘要与 Worker/Drive 的机器字段一致，且已脱敏。

### 8.6 推荐执行命令

在仓库根目录、确认 `.venv` 已安装依赖后，先执行针对性测试：

```powershell
.\.venv\Scripts\python.exe -m pytest -q tests\unit\test_jy_translate_client.py tests\unit\test_node_16a_translate_and_check.py agent_gate\tests\test_gate.py agent_gate\tests\test_drive.py agent_gate\tests\test_mailbox_terminal.py
```

Mcode Launcher、控制器与 UI/API 改动完成后执行：

```powershell
.\.venv\Scripts\python.exe -m pytest -q tests\unit\test_console_gate_controller.py tests\unit\test_console_gates_api.py agent_gate\tests\test_cli_client.py
```

再执行相关目录回归：

```powershell
.\.venv\Scripts\python.exe -m pytest -q tests\unit agent_gate\tests
```

> 以上为建议测试命令，不代表本次已经执行。若项目当前测试配置或虚拟环境位置不同，应按仓库实际运行入口调整；本次只做了源码读取和交叉核验，没有在本地启动项目或运行 pytest。

### 8.7 真实环境验收

真实 MCode 测试必须使用一个独立测试 Thread 和非生产素材，不能拿生产 Thread 反复制造失败。验收步骤：

1. 启动创建台服务，确认 `/console`、配置 API、Agent launcher readiness 正常。
2. 启动一条仅包含纯文本翻译 Gate task 的测试运行。
3. 确认 `McodeLauncher` 子进程变量剥离正确，Agent 能调用 answer-only MCP。
4. 提交合法 JSON，确认 Worker 收到 answer、翻译校验通过、marker/SRT 落盘。
5. 再做受控故障注入：模拟 Agent 不作答或关闭任务，确认错误显示为 `agent_unavailable` / `LLMGateRejected`，不再显示缺少 `translations`。
6. 验证同 Worker 不重复重试终态 task；新 Worker 在明确 checkpoint retry 后可重新开放 task。
7. 导出 diagnostics、events、drive result 和结果文件进行复核。

---

## 9. 风险控制与回退方案

### 9.1 风险与控制

| 风险 | 影响 | 控制措施 |
|---|---|---|
| `reset_errors()` 重开全部任务 | 原本不应重试的 error task 重新进入 pending | retry 前备份并盘点全部 `.error.json`；恢复后核对 pending 列表 |
| SHIM 剥离范围扩大 | MCode Runtime 可能失去其他 `NODE_OPTIONS` 配置 | 只在 Mcode 子进程环境执行；仅删除指定变量；用开关回滚；保留父进程变量 |
| 错误信息暴露秘密 | token、用户名、目录、DSN 密码进入事件或 UI | 只记录白名单字段；异常文本截断/脱敏；不记录完整环境变量和命令行 |
| 重试策略改变 | 原有真实模型格式错误不再重试或调用异常无限重试 | 保留有限重试预算；区分调用失败、Gate 终态、格式校验失败；加入回归用例 |
| 更换 Agent 导致输出差异 | 任务答案风格/JSON 合规率不同 | 只通过显式 override；保存 Agent 配置快照；先在独立 Thread 验证 |
| 英文参考过滤过严 | 原本有用的参考被全部过滤 | 无合格结果时退回 `reference=None`，翻译仍可进行 |
| 观测改造影响业务 | 日志库异常阻塞 Worker | 观测写入继续 best-effort，不改变业务状态机 |

### 9.2 回退策略

1. **翻译错误处理回退：** 如新增 trace 字段影响共享调用方，先回退共享 trace 字段的读取逻辑，但保留翻译端 `trace.ok` 判断与错误诊断；不得恢复“异常必定折成缺少 translations”的误导行为。
2. **SHIM 回退：** 设置 `AGENT_GATE_MCODE_STRIP_SHIM=0` 关闭 MCode 子进程剥离，重启相关 Drive/Agent 会话后生效。不要通过修改系统级 Node 配置或调高/关闭全局 safe-delete threshold 回退。
3. **Drive 观测回退：** 事件字段可以向后兼容忽略；不回退任务终态锁、`drain_worker_after_agent_failure()` 或 Worker fail-closed 行为。
4. **Agent override 回退：** 关闭新 override 参数，恢复只使用 `record.agent` 的原有行为；历史 attempt 记录保留。
5. **参考过滤回退：** 关闭相关性过滤时仍必须保留“不可信参考”约束；无法判断参考相关性则使用 `None`。
6. **数据回退：** 不回滚或删除原始 `.task.json`、`.result.json`、PostgreSQL checkpoint 和已生成草稿；通过代码版本回退，而不是通过删除业务数据回退。

### 9.3 禁止操作

- 禁止删除 `outputs/console-96a6a21a878d/agent_gate/tasks/` 下全部任务文件。
- 禁止删除已答任务 `.result.json`，尤其不能清理原报告中的 15 个成功结果。
- 禁止在没有备份、没有确认 MCode 进程已退出时批量删除 `.minimax` 下锁文件、owner lease、OAuth watch 或配置文件。
- 禁止在翻译失败时写入 `subtitle_en.json` marker 或把中文原文伪装成英文译文。
- 禁止以关闭 Schema 校验、放宽 index 对齐或增加无限重试作为快速修复。
- 禁止仅修改当前终端的 `CONSOLE_AGENT_GATE_AGENT` 后就假定当前 Thread 的持久化 Agent 已更改。

---

## 10. 交付清单与完成定义

### 10.1 需要提交的代码变更

- [ ] `storyline_capabilities/vlm_client.py`：调用失败 trace 结构化字段。
- [ ] `jy_common/translate_client.py`：先检查 `trace.ok`；区分 Gate terminal error、timeout、可重试 backend error 和 JSON/Schema 校验失败。
- [ ] `agent_gate/launcher.py`：McodeLauncher 环境变量精确剥离，复用统一 helper。
- [ ] `agent_gate/drive.py`：结构化记录 session 错误与最后一次零进展摘要。
- [ ] `agent_gate/runner.py` / Worker 事件：关联 node、task_id、error_code 与 diagnostics。
- [ ] 创建台 API/UI：展示脱敏错误摘要和 diagnostics 查看入口（先确认当前详情接口实现）。
- [ ] `storyline_capabilities/search_web_topic.py` 相关性过滤（独立变更，可后置）。
- [ ] `agent_gate/web_controller.py` + API：显式 Agent override（可选，不作为本次恢复前置）。

### 10.2 必须保留的原始关键执行内容

| 原报告内容 | 本文对应位置 |
|---|---|
| 界面现象、Thread/Run/Node、上下游依赖 | §1、§2.1 |
| diagnostics JSON、raw_available、attempts | §2.1 |
| task.json、Schema、字幕输入、上游依赖 | §2.2、§2.3 |
| 15 个已答任务与翻译任务缺少 result | §2.3、§2.4 |
| 无关英文检索参考 | §2.3、§7 阶段 5 |
| 三层错误文案与异常折叠 | §3、§5.2 |
| 英文字幕、SRT、marker、下游未产出 | §2.4、§6、§8.4 |
| 完整 Agent 会话时间线 | §2.5 |
| stall_limit=2 和 answered 增长判断 | §2.6、§5.1 |
| 主因、放大因、SHIM 诱因 | §5 |
| 参数/数据/上游/DB/登录关卡等排除项 | §5.5 |
| P0 恢复、P1 错误处理、P2 稳定性建议 | §7 阶段 0–4 |
| 关键运行产物及源码清单 | §2、§3、§10.1 |

### 10.3 项目完成定义

仅在以下条件全部成立后，才可以关闭本次故障：

- [ ] 原 Thread 成功从现有 checkpoint 恢复，原有成功 Gate 结果未丢失。
- [ ] 翻译任务成功返回结构化 `translations`，且每个 index 与源段精确对应。
- [ ] 英文字幕段、marker、英文 SRT 正确生成，时间码继承源字幕。
- [ ] 下游英文字幕处理与英文 TTS 按工作流条件继续执行，状态有事件可查。
- [ ] Gate 拒绝、Agent 无进展、Runtime 启动/关闭异常不会再被报告为“缺少 translations 数组”。
- [ ] McodeLauncher 子进程 SHIM 行为有自动化测试，真实环境运行结果验证通过。
- [ ] Drive、Worker、UI 的错误摘要一致且脱敏。
- [ ] 相关测试通过，真实环境验证报告、日志和 diagnostics 归档。
- [ ] 回退开关和回退步骤记录在本次代码变更说明中。

---

## 11. 待确认事项

下列内容不能仅凭原报告和当前仓库源码确认，实施前必须补证：

1. `outputs/console-96a6a21a878d/` 的原始 `events.jsonl`、四份 session stdout/stderr、`drive.log`、Gate task/error/result JSON 是否与附件摘录完全一致。
2. 本次创建台父进程是否实际继承 `NODE_OPTIONS` 和 `CODEBUDDY_SAFE_DELETE_BULK_GUARD`；其来源是否 WorkBuddy、其他 launcher 或 MCode 自身。
3. `RUNTIME_SHUTDOWN_FAILED` 与 `Runtime startup cleanup failed` 是否由同一个 Runtime cleanup/锁争用问题导致；不能仅凭时间相近认定同一根因。
4. `.minimax` 下 owner lease、OAuth watch 或 SQLite runtime 锁文件当前是否存在、是否 stale、是否仍被活进程占用。
5. 生产 MCode CLI 的准确版本、Runtime 版本、配置锁文件内容与权限；不得在报告中臆造具体版本号或锁文件名。
6. 当前创建台节点详情 API/UI 是否已能读取 diagnostics；本次尚未定位并逐组件审查其完整前端展示路径。
7. 英文检索相关性评分/阈值和可接受来源清单，需结合业务要求确定，不在本方案中虚构数值阈值。
8. 原报告所述 7860 健康状态、PG 可读状态和登录预检 `LOGGED_IN` 记录的当前运行事实，需按原始事件重新核验。

---

## 12. 代码与资料索引

### 12.1 本次核验源码（固定到本次审查提交）

仓库：[`wayyet/auto-video-editor`](https://github.com/wayyet/auto-video-editor/tree/7aac242a5f27c5abcc82ec45d16b66b1e134c0c2)  
基准：`main @ 7aac242a5f27c5abcc82ec45d16b66b1e134c0c2`

- [`nodes/node_16a_translate_and_check.py`](https://github.com/wayyet/auto-video-editor/blob/7aac242a5f27c5abcc82ec45d16b66b1e134c0c2/nodes/node_16a_translate_and_check.py) — 节点职责、diagnostics、fail-closed、marker 与 SRT。
- [`jy_common/translate_client.py`](https://github.com/wayyet/auto-video-editor/blob/7aac242a5f27c5abcc82ec45d16b66b1e134c0c2/jy_common/translate_client.py) — 翻译 prompt/schema、重试、输出校验与时间码继承。
- [`storyline_capabilities/vlm_client.py`](https://github.com/wayyet/auto-video-editor/blob/7aac242a5f27c5abcc82ec45d16b66b1e134c0c2/storyline_capabilities/vlm_client.py) — `chat_json_with_trace()` 异常折叠。
- [`agent_gate/gate_client.py`](https://github.com/wayyet/auto-video-editor/blob/7aac242a5f27c5abcc82ec45d16b66b1e134c0c2/agent_gate/gate_client.py) — Gate task_id、等待、失败终态和 `_failed`。
- [`agent_gate/drive.py`](https://github.com/wayyet/auto-video-editor/blob/7aac242a5f27c5abcc82ec45d16b66b1e134c0c2/agent_gate/drive.py) — stall 计算、Agent session、degraded drain。
- [`agent_gate/mailbox.py`](https://github.com/wayyet/auto-video-editor/blob/7aac242a5f27c5abcc82ec45d16b66b1e134c0c2/agent_gate/mailbox.py) — task/result/error 终态、`reset_errors()`。
- [`agent_gate/runner.py`](https://github.com/wayyet/auto-video-editor/blob/7aac242a5f27c5abcc82ec45d16b66b1e134c0c2/agent_gate/runner.py) — Worker 装配、mailbox 重开与 checkpoint 执行。
- [`agent_gate/web_controller.py`](https://github.com/wayyet/auto-video-editor/blob/7aac242a5f27c5abcc82ec45d16b66b1e134c0c2/agent_gate/web_controller.py) — B 链路 start/retry/attach 和持久化 Agent 选择。
- [`agent_gate/launcher.py`](https://github.com/wayyet/auto-video-editor/blob/7aac242a5f27c5abcc82ec45d16b66b1e134c0c2/agent_gate/launcher.py) — `McodeLauncher.env()` 继承行为。
- [`agent_gate/cli_client.py`](https://github.com/wayyet/auto-video-editor/blob/7aac242a5f27c5abcc82ec45d16b66b1e134c0c2/agent_gate/cli_client.py) — `McodeCLIClient` 的 SHIM 剥离实现。
- [`start_production.ps1`](https://github.com/wayyet/auto-video-editor/blob/7aac242a5f27c5abcc82ec45d16b66b1e134c0c2/start_production.ps1) — 生产链路 B、Agent 默认映射与 MCode locked config。

### 12.2 相关测试

- [`tests/unit/test_jy_translate_client.py`](https://github.com/wayyet/auto-video-editor/blob/7aac242a5f27c5abcc82ec45d16b66b1e134c0c2/tests/unit/test_jy_translate_client.py)
- [`tests/unit/test_node_16a_translate_and_check.py`](https://github.com/wayyet/auto-video-editor/blob/7aac242a5f27c5abcc82ec45d16b66b1e134c0c2/tests/unit/test_node_16a_translate_and_check.py)
- [`agent_gate/tests/test_gate.py`](https://github.com/wayyet/auto-video-editor/blob/7aac242a5f27c5abcc82ec45d16b66b1e134c0c2/agent_gate/tests/test_gate.py)
- [`agent_gate/tests/test_drive.py`](https://github.com/wayyet/auto-video-editor/blob/7aac242a5f27c5abcc82ec45d16b66b1e134c0c2/agent_gate/tests/test_drive.py)
- [`agent_gate/tests/test_mailbox_terminal.py`](https://github.com/wayyet/auto-video-editor/blob/7aac242a5f27c5abcc82ec45d16b66b1e134c0c2/agent_gate/tests/test_mailbox_terminal.py)
- [`tests/unit/test_console_gate_controller.py`](https://github.com/wayyet/auto-video-editor/blob/7aac242a5f27c5abcc82ec45d16b66b1e134c0c2/tests/unit/test_console_gate_controller.py)
- [`tests/unit/test_console_gates_api.py`](https://github.com/wayyet/auto-video-editor/blob/7aac242a5f27c5abcc82ec45d16b66b1e134c0c2/tests/unit/test_console_gates_api.py)

### 12.3 审查范围声明

本次完成的是：读取原始 MD、从仓库当前 `main` 固定提交读取关键实现和测试、交叉检查控制流、恢复语义与环境变量作用域，并输出重构后的修复计划。

本次没有：访问用户本机 `outputs/` 目录、读取附件中提到但未单独上传的运行日志原件、连接用户的 MCode Runtime、操作 PostgreSQL、修改仓库代码、执行测试、启动工作流或清理运行时文件。因此，本文没有把未执行的修复或测试写成已完成。
