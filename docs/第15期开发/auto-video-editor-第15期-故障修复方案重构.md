# 第15期故障修复方案重构与执行计划

> **目标任务：** `console-3c662ab005e9`  
> **原始报告：** [`docs/第15期开发/故障分析报告.md`](https://github.com/wayyet/auto-video-editor/blob/main/docs/%E7%AC%AC15%E6%9C%9F%E5%BC%80%E5%8F%91/%E6%95%85%E9%9A%9C%E5%88%86%E6%9E%90%E6%8A%A5%E5%91%8A.md)  
> **审查仓库：** [`wayyet/auto-video-editor`](https://github.com/wayyet/auto-video-editor)  
> **审查基准：** `main`，commit `5a3ef19053988aae58cb74010e3fb29f1bd5c994`  
> **基准提交时间：** `2026-12-15T00:47:22Z`  
> **文档状态：** 设计与执行计划；尚未实施本文件提出的修复  
> **审查边界：** 本次读取 GitHub 仓库文件和提交记录；未连接事故现场的 WorkBuddy 运行环境、PostgreSQL 实例，也未取得报告中列出的 `outputs/console-3c662ab005e9/` 运行目录、截图和日志原件。

---

## 0. 执行摘要

本次事故包含三个相互独立、但在同一工作流任务中同时出现的问题：

| 编号 | 问题 | 结论 | 优先级 |
|---|---|---|---|
| P0-1 | `generate_draft` 发布剪映草稿时触发 safe-delete 护栏，进而 `SystemExit(1)` | 当前 `draft_publisher.py` 仍使用 `mkstemp()` 创建临时文件，再用 `os.remove()` 删除文件以腾出目录路径；该删除触及剪映草稿库目录。节点和发布器仅捕获 `Exception`，无法捕获 `SystemExit`，所以原本“发布失败则继续使用 staging 草稿”的降级分支被绕过 | P0 |
| P0-2 | 恢复后并行节点被监控页长期显示为“执行中” | 当前 runner 的 resume 归因、活动任务跟踪和前端节点状态归约之间存在缺口。`run.interrupted` 只更新运行级状态，不会结束其他节点的 `running` 状态；未收到节点级终态事件的活动节点会成为孤儿状态 | P0 |
| P1-1 | 配音参数提取 Gate 任务 `bad_schema` | `tts_ref.yaml` 中把 Python 类型名 `str`、`float` 当成 JSON Schema 类型；解析器原样传递，`generate_voiceover` 将其放入 Gate `json_schema`。Gate 对非法 schema 拒绝是正确的，问题在 schema 生产端 | P1 |

**重要区分：** 仓库在事故发生前已存在 `SystemExit` 的 runner 级观测处理：runner 会先记录 `run.failed`，再原样抛出 `SystemExit`。这只是保证故障可观测，不是故障恢复。因此不能把“增加 runner 对 SystemExit 的捕获”作为本次草稿发布的修复措施。

**本计划推荐的修复方向：**

1. 草稿发布临时目录改用同盘 `tempfile.mkdtemp()` 直接创建；不关闭、不扩大 safe-delete 护栏；异常清理仅作为次级清理，不能遮蔽原始异常；必要时登记可识别的残留目录，后续受控清理。
2. 工作流暂停/终止时，明确对尚未结束的并行节点进行对账；节点状态改为“本轮中断/已中止”，而不是回退成上一次成功，也不继续显示“执行中”。
3. 在 TTS provider 配置加载边界规范化类型，并基于合法 Draft-07 schema 传递参数约束；为全部 provider 配置增加 schema 合法性测试。

---

## 1. 审查基准、证据等级与限制

### 1.1 当前代码基准

本次以 `main` 当前 HEAD `5a3ef19053988aae58cb74010e3fb29f1bd5c994` 为审查基准。此提交时间为 `2026-12-15T00:47:22Z`，晚于事故报告记录的任务创建时间 `2026-12-15 00:13:59 UTC`。

HEAD 提交包含 Agent Gate stalled 降级收敛、Mailbox 任务终态、Agent 无进展处理、console Gate 状态同步等改动，但**没有修改**本计划重点涉及的以下文件：

- `draft_ops/draft_publisher.py`
- `nodes/node_05_generate_draft.py`
- `monitoring/workflow_runner.py`
- `web/static/workflow_monitor.mjs`
- `storyline_capabilities/resource/tts_ref.yaml`
- `storyline_capabilities/tts_runner.py`
- `storyline_capabilities/generate_voiceover.py`

因此，以上代码路径的当前实现仍可用于核验报告中的对应问题。不能把同一 HEAD 中的 Agent stalled 修复误认为本次三项问题已全部修复。

### 1.2 证据等级

本文件使用以下标记，避免将报告中的现场数据误写成已由本次审查独立验证：

| 标记 | 含义 | 使用方式 |
|---|---|---|
| **代码已核验** | 当前仓库源码或测试可直接确认 | 可以作为设计依据 |
| **报告现场证据** | 原报告给出了日志、数据库、截图或产物中的具体内容，但本次未取得原件 | 保留原结论，实施前需现场复核 |
| **待确认** | 现有资料不足，或存在多种可能解释 | 不作为确定性实现前提 |
| **待实施** | 方案提出但尚无修复提交或回归结果 | 不能标记为已修复 |

### 1.3 本次无法独立复验的内容

以下资料只存在于原报告描述中，未包含在本次可读取的公开仓库文件中：

- `outputs/console-3c662ab005e9/` 下的 `console_run.json`、`drive.log`、`agent_gate/status.json`、`drive_result.json`、`events.jsonl`、`worker.log`、`agent_sessions/*.err.txt`、Gate task 文件以及草稿/assembly/storyline 产物。
- Workflow Monitor 两张截图。
- PostgreSQL `video_workflow.workflow_run_events`、`workflow_runs` 的真实查询结果。
- WorkBuddy 注入的 `sitecustomize.py` shim 源码、完整删除操作计数以及护栏策略配置。

因此，报告中事件 ID、日志时间、产物大小、SHA256、任务统计等数值在新计划中作为**报告现场证据**完整保留，但应在实施阶段重新导出原始记录并核对。尤其是 `workflow_runs` 表“0 rows”的含义、删除计数达到阈值的具体累计过程，不应仅凭报告文字推断。

---

## 2. 原始文档目标与执行流程梳理

### 2.1 原始文档目标

原始《故障分析报告》主要完成了以下工作：

1. 记录 `console-3c662ab005e9` 失败以及两个检索节点显示“执行中”的现象。
2. 利用 Worker/Gate 日志和 traceback 定位 `generate_draft` 的 `SystemExit(1)`。
3. 利用数据库节点事件和产物文件判断节点 10、11 曾成功，但恢复后又出现未结束的 attempt 2。
4. 记录两次人工登录关卡中断及 mcode 子进程的 safe-delete 降级现象。
5. 发现配音参数提取任务使用了非法 JSON Schema 类型。
6. 给出 A1/A2/A3、B1/B2、C1 六项建议，并记录尚未实施修复。

原文属于**故障分析报告**，不是完整的可执行修复计划。它缺少修复顺序、明确的代码修改边界、事件契约、迁移兼容性、测试矩阵、验收阈值和回退步骤。本文件在保留原始证据与建议的基础上补齐这些内容。

### 2.2 原始事故执行链

按报告记录，事故执行过程可归纳为：

```text
工作流启动
  │
  ├─ storyline 分支并行执行
  │    ├─ storyline_login_gate
  │    ├─ storyline_script_template_recommendation
  │    └─ storyline_search_web_topic_en
  │
  ├─ login_gate 首次中断：bili 未登录
  │    └─ 用户执行 retry_check 后恢复
  │
  ├─ login_gate 第二次中断：要求人工确认
  │    └─ 用户执行 confirm 后恢复
  │
  ├─ 后续节点继续执行，assembly 产物完成
  │
  ├─ generate_draft
  │    └─ publish_draft 首次发布创建临时目标
  │         └─ os.remove(tmp_dir)
  │              └─ WorkBuddy safe-delete shim 拦截
  │                   └─ SystemExit(1)
  │                        └─ run.failed / Worker failed
  │
  └─ Workflow Monitor
       ├─ generate_draft：失败
       ├─ storyline_search_web_topic_en：残留 running
       └─ storyline_script_template_recommendation：残留 running
```

上述运行顺序和现场数据来自原报告；其中并行调度和具体时间点仍需用原始事件表复验。

---

## 3. 原始报告完整性、一致性和正确性审查

### 3.1 完整性结论

原始报告对故障发现和现场取证写得较完整，已包含三个问题的主要证据索引、节点事件时间线和初步处理建议。但从“能够直接交给工程师执行修复”的标准看，至少缺少：

- 事故环境、仓库 commit、运行配置和 WorkBuddy shim 版本的可复现快照。
- `publish_draft` 对 `SystemExit` 的异常传播路径，以及 `node_05_generate_draft.py` 的降级捕获路径核对。
- 临时目录成功、复制中断、发布失败、清理失败等完整生命周期设计。
- `run.interrupted` 与活动并行节点之间的事件契约，以及结束时对 `_active` 节点的 flush/reconcile 规则。
- 监控前端节点状态的生命周期规则和“中断”状态定义。
- JSON Schema 类型错误的配置来源、全 Provider 影响范围，以及生产端合法性测试。
- 精确的测试文件、命令、验收条件和回退步骤。
- 对 `workflow_runs` 为空这一数据库观察的解释边界。

### 3.2 重点问题清单

| 优先级 | 原报告/现状问题 | 影响范围与原因 | 修正后的处理方式 |
|---|---|---|---|
| **P0** | 把草稿发布失败主要归为环境/工具链问题，没有充分指出业务代码使用了“创建临时文件后立即删除”的危险模式 | `draft_publisher.py` 主动在剪映草稿库路径调用 `os.remove`；外部删除护栏正常履行保护职责时，业务路径就可能失败 | 将临时目录生命周期设计为不依赖删除占位文件，改为 `tempfile.mkdtemp(dir=target.parent, ...)`；不关闭安全护栏 |
| **P0** | 未把 `SystemExit` 穿透 `publish_draft` 和 `node_05` 的降级捕获作为独立根因层 | 两处都是 `except Exception`；`SystemExit` 属于 `BaseException` 分支，因此既无法执行发布器普通清理，也无法进入“继续使用 staging 草稿”的降级路径 | 保持 runner 对 `SystemExit` 的观测并原样抛出；在发布器层消除触发源。仅在次级清理逻辑中防止清理异常覆盖主异常，不要全局吞掉 `BaseException` |
| **P0** | B1 建议“旧 attempt succeeded + 新 attempt started 无终态时回退成成功” | 这会把真正仍在执行的重试、刚开始的新 attempt 或尚未完成的重放错误显示成成功，可能掩盖实际失败 | 增加明确的 `interrupted/aborted` 节点状态与活动节点对账；旧成功只保留为历史 attempt，不替代新 attempt 状态 |
| **P1** | B2 把检查重点放在 `web/console_service.py` 的 `_PENDING_STATES`、`_pending_or_missing` | 当前代码中这两个对象服务于内容详情面板对“pending/missing”的兜底判断，不负责 Workflow Monitor 的节点事件状态机 | 重点修改 `monitoring/workflow_runner.py` 的活动任务收敛和 `web/static/workflow_monitor.mjs` 的节点事件归约，并补集成测试 |
| **P1** | 对节点 10/11 的根因只描述为“最后事件派生” | 这是表象机制；未解释为什么 resume 后成功兄弟节点会产生新的 started attempt，也没有说明中断时哪些活动任务应被终结 | 同时修正 runner resume 归因、并行活动任务的暂停边界处理、前端 reducer；不只改 UI |
| **P1** | C1 只建议 `str → string`、`float → number`，未明确 schema 生产端和完整约束 | 当前 YAML 的多个 provider 都存在该问题；仅修 Jianying 会让 MiniMax、Bytedance 或 302 的 schema 继续可能失败 | 在 `tts_runner.py` 配置解析/规范化边界统一映射别名；生成合法 Draft-07 schema，并检查 enum/range；对全部 provider 自动验证 |
| **P1** | 把 `SystemExit` 未被 `except Exception` 捕获当作后续建议，但没有核对 runner 是否已做 SystemExit 观测 | 当前 runner 已明确发出 `run.failed` 再原样抛出，且有同步/异步单测；重复增加相同逻辑没有收益 | 保留现有 runner 行为，将修复集中于发布器和节点降级路径；回归确认当前测试不退化 |
| **P2** | safe-delete 阈值调整被列为可选方向，没有风险排序 | 提高阈值或全局关闭护栏可能影响其它用户文件清理路径，且会隐藏不合理删除行为 | 不将修改阈值或扩展 shim 剥离作为默认方案；仅在拿到 shim 官方配置与安全评审后考虑局部策略 |
| **P2** | 未充分处理重发布路径 | `draft_publisher.py` 对已存在目标目录采用就地覆盖；注释说明复制非原子，虽非本次拦截点，但可能产生发布过程中的半成品窗口 | 本次先修首次发布路径；重发布原子替换作为独立增强，需考虑剪映锁、目录备份、根索引注册一致性后再实施 |
| **P2** | 未界定数据库 `workflow_runs` 0 rows 的结论 | 项目存在 `workflow_run_events` 与 `console_run.json`/Gate 生命周期等多个状态载体；0 rows 不足以证明任务不存在或事件无效 | 先查表用途、写入入口、迁移版本、thread/run 映射；不要以单表空记录作为根因 |

### 3.3 源码交叉核验结果

| 核验对象 | 当前 `main` 代码结论 | 与原报告关系 |
|---|---|---|
| `draft_ops/draft_publisher.py` 首次发布分支 | `mkstemp` 创建普通文件，`os.remove(tmp_dir)` 后才 `copytree`，最后 `os.replace`；失败时 `shutil.rmtree` 清理 | 与报告中拦截点一致；危险临时文件删除模式当前仍存在 |
| `nodes/node_05_generate_draft.py` 发布调用 | `publish_draft` 外层使用 `except Exception`，失败时记录 `draft.publish_failed` 并保留 staging | 原报告没有充分展开此处；这是降级没有执行的重要原因 |
| `monitoring/workflow_runner.py` | `SystemExit` 单独捕获，发 `run.failed` 后重新抛出；正常 `Exception` 使用普通失败事件 | 原报告对 runner 级事件可以补充；现有逻辑是观测保护，不是容错继续 |
| `agent_gate/cli_client.py` | `AGENT_GATE_MCODE_STRIP_SHIM` 只在构造 mcode 子进程环境时剥离 `NODE_OPTIONS`、`CODEBUDDY_SAFE_DELETE_BULK_GUARD` | 原报告关于绕行范围的判断与当前代码一致；主图本地节点不在该子进程环境范围 |
| `monitoring/workflow_runner.py` resume adapter | 从恢复前 checkpoint 的 `tasks` 中仅把带 `interrupts` 的 task 名识别为 resumed；其它重新出现的同名 task 会按新 attempt 计数 | 与原报告的 attempt 2 事件现象具有实现层对应关系；具体事件仍需原始 DB 复验 |
| `web/static/workflow_monitor.mjs` | `run.interrupted` 只更新 run state；`node.started` 置 running；没有节点级中断终态 | 可直接解释为什么孤儿节点继续显示“执行中” |
| `web/console_service.py` | `_PENDING_STATES`、`_pending_or_missing` 用于内容区块产物状态兜底；`reconcile_stale_starting` 用于任务/进程级收敛 | 原报告 B2 的主要调查位置不准确 |
| `storyline_capabilities/resource/tts_ref.yaml` | Jianying、MiniMax、Bytedance、302 的参数 schema 都使用 `str`/`float` 类型别名 | 影响范围大于单次 Jianying 配音任务 |
| `storyline_capabilities/tts_runner.py` | `_parse_params_schema` 直接保留 YAML `type` 字符串，不进行 JSON Schema 规范化 | 是非法 schema 进入 Gate 的源头之一 |
| `storyline_capabilities/generate_voiceover.py` | 为 Gate 构建 JSON Schema 时，把 provider 的 `type` 原样放入 `properties` | 直接触发 Gate 对非法 `float`/`str` 类型的拒绝 |
| `agent_gate/tests/test_schema_failclosed.py` | Gate 对非法 schema fail-closed，关闭任务并返回 `schema_invalid` | Gate 行为正确，不应为了本任务放宽验证 |

---

## 4. 故障背景与现场证据（保留原报告关键内容）

### 4.1 故障概述

| 项目 | 原报告记录 |
|---|---|
| 故障任务 | `console-3c662ab005e9`；Workflow Monitor 显示失败；失败计数 108 |
| 创建时间 | `2026-12-15 00:13:59 UTC` |
| 运行标识 | `run-3cc020511ce3` |
| 控制器 | `agent_gate` |
| Worker 后端 | `gate` |
| Agent | `mcode` |
| `drive_result.json` | `outcome=failed`、`exit_code=1`、`sessions=2`、`answered_tasks=13`、`degraded_tasks=1` |
| 直接失败节点 | `generate_draft`（监控显示名“生成剪映草稿”） |
| 直接触发原因 | safe-delete 批量删除护栏在 `os.remove(tmp_dir)` 处引发 `SystemExit(1)` |
| 伴生现象 | `storyline_search_web_topic_en`、`storyline_script_template_recommendation` 持续显示“执行中” |

以上为原报告所载现场值，本次没有访问原始任务文件和数据库进行二次核对。

### 4.2 已确认影响（按原报告）

- 正式剪映草稿发布未完成：`generate_draft` 在 `publish_draft` 阶段被 `SystemExit(1)` 终止。
- `assembly/report.md` §8 中 `mapped_draft_sha256` 仍为“(待 generate_draft 消费后回写)”，报告据此判断草稿正式发布回写未发生。
- `outputs/console-3c662ab005e9/drafts/` 下已有 `draft_content.json`、`draft_info.json`，报告记录二者大小均为 31,540 字节；另有 `autovideo_storyline_source.json`、`.snapshots/`、`.autovideo_draft_mutations.jsonl`。
- assembly 的 QC 状态记录为 `pass_with_warnings`，timeline 校验为 `pass`；`final_plan.json` SHA256 为 `78bf6d7b91d3ea828f03fe69bfe9452aeebdb0c3b6e8fc12309cb14ec4070e64`。
- `storyline/search_web_topic_en.json` 记录大小 3,781 字节；`storyline/script_template_plan.json` 记录大小 4,549 字节，报告称时间戳均为 08:18。
- `storyline_generate_voiceover` 的 Gate 参数抽取任务降级，但节点本身产出 2 个 WAV；`voiceover.json` 记录 `provider="jianying"`、`stub_count=0`、`params={}`、`method="default_params"`。

### 4.3 未确认影响（保留原报告限制）

- 是否有下游交付/导出流程消费了本次未发布的 staging 草稿：**待确认**。
- 是否存在其它并行任务受同一 WorkBuddy safe-delete 护栏影响：**待确认**。
- 截图中 `console-e06db07bff38`、`console-278d934ce278` 等任务是否与本事故同源：**待确认**。
- 剪映客户端是否存在因目标文件夹未注册而无法打开、或用户手工复制发布的后续操作：**待确认**。

### 4.4 运行产物和监控现象（报告现场证据）

原报告记录：

- `agent_gate/status.json`：`state=failed`，`error.type=SystemExit`，`error.message=1`。
- `agent_gate/drive_result.json`：`outcome=failed`、`worker_state=failed`、`next_action=report_failure`。
- `agent_gate/events.jsonl`：`worker_failed` 时间 `00:27:20.470`，后续 `drive_finished outcome=failed` 时间 `00:27:40.297`。
- `worker.log` 第 2 行出现：

```text
[safe-delete][SAFE_DELETE_BULK_CONFIRM_REQUIRED]
{"count":50,"threshold":50,"scope":"turn",
 "targets":["C:\\Users\\wayyet\\AppData\\Local\\JianyingPro\\User Data\\Projects\\com.lveditor.draft\\.AutoVideo_console-3c662ab005e9.tmp_ym0k63j5"],
 "targetCount":1}
```

- Monitor 顶部统计记录为失败 `count=108`、完成 24、执行中 2、等待 0（截图完整字段需现场复核）。
- 节点 10、11 的状态和 attempt 显示为“执行中”、`attempt=2`。

### 4.5 原报告完整排查步骤与事件链

#### 步骤一：定位任务产物与运行日志

在 `outputs/console-3c662ab005e9/` 下检查：

- `console_run.json`
- `drive.log`
- `agent_gate/status.json`
- `agent_gate/drive_result.json`
- `agent_gate/events.jsonl`
- `agent_gate/worker.log`
- `agent_gate/agent_sessions/*.err.txt`
- `agent_gate/tasks/`
- `assembly/`
- `storyline/`
- `drafts/`

原报告称任务经历一次 `start` 和两次 `resume`，共三个执行阶段/attempt。不同文件中 `attempt` 的含义需区分：console resume 次数、LangGraph node attempt、Gate task attempt 不是同一个计数器。

#### 步骤二：提取 `generate_draft` 完整 traceback

原报告给出的调用链：

```text
graph.py:569                       generate_draft_wrapped
  → nodes/node_05_generate_draft.py:333   publish_draft(draft_dir, thread_id=..., duration_us=...)
    → draft_ops/draft_publisher.py:267     os.remove(tmp_dir)
      → sandbox shim sitecustomize.py:1435   _safe_remove
        → sitecustomize.py:1167              _try_trash
          → sitecustomize.py:1035             _check_bulk_delete_guard
            → sitecustomize.py:1014            _exit_bulk_guard_control
              → raise SystemExit(1)
```

`sitecustomize.py` 并不在本仓库中，以上 shim 内部行号、分支判断与触发阈值语义均属于报告现场证据，修复时需从实际运行环境重新取得。

#### 步骤三：核对草稿发布代码

当前 `draft_ops/draft_publisher.py` 中首次发布逻辑仍然是：

```python
# 首次发布:同盘临时目录复制 → os.replace 原子出现,剪映首页不会看到半成品
target.parent.mkdir(parents=True, exist_ok=True)
fd, tmp_name = tempfile.mkstemp(dir=target.parent, prefix=f".{target.name}.tmp_")
os.close(fd)
tmp_dir = Path(tmp_name)
try:
    os.remove(tmp_dir)  # mkstemp 生成的是文件;要的是同盘空目录名
    _copy_tree(staging_dir, tmp_dir)
    ...
    os.replace(tmp_dir, target)
except Exception:
    shutil.rmtree(tmp_dir, ignore_errors=True)
    raise
```

`mkstemp()` 返回的是一个已创建的普通文件路径，而后续 `_copy_tree()` 需要一个目录目标。当前实现通过删除文件来腾出路径。这次删除发生在 `target.parent`，也就是剪映草稿库所在目录。该设计不应依赖外部安全删除 shim 对删除操作放行。

#### 步骤四：保留 PostgreSQL 节点事件明细

原报告在 `video_workflow.workflow_run_events` 中按 `thread_id='console-3c662ab005e9'` 查到 92 行。报告列出的关键事件如下：

| 事件 ID | 时间（UTC） | 事件 | 节点 | attempt |
|---:|---|---|---|---:|
| 38605 | 00:18:37.653 | `node.started` | `storyline_login_gate` | 1 |
| 38606 | 00:18:37.679 | `node.started` | `storyline_script_template_recommendation` | 1 |
| 38607 | 00:18:37.695 | `node.started` | `storyline_search_web_topic_en` | 1 |
| 38608 | 00:18:37.722 | `node.succeeded` | `storyline_script_template_recommendation` | 1 |
| 38611 | 00:18:48.879 | `node.succeeded` | `storyline_search_web_topic_en` | 1 |
| 38615 | 00:19:10.663 | `node.waiting_input` | `storyline_login_gate` | 1 |
| 38620 | 00:20:09.341 | `node.resumed` | `storyline_login_gate` | 1 |
| 38621 | 00:20:09.357 | `node.retrying` | `storyline_script_template_recommendation` | 2 |
| 38622 | 00:20:09.373 | `node.started` | `storyline_script_template_recommendation` | 2 |
| 38623 | 00:20:09.390 | `node.retrying` | `storyline_search_web_topic_en` | 2 |
| 38624 | 00:20:09.405 | `node.started` | `storyline_search_web_topic_en` | 2 |
| 38627 | 00:20:24.037 | `node.succeeded` | `storyline_login_gate` | 1 |
| 38628 | 00:20:24.052 | `node.retrying` | `storyline_login_gate` | 2 |
| 38629 | 00:20:24.067 | `node.started` | `storyline_login_gate` | 2 |
| 38632 | 00:20:24.192 | `node.waiting_input` | `storyline_login_gate` | 2 |
| 38637 | 00:20:41.685 | `node.resumed` | `storyline_login_gate` | 2 |
| 38641 | 00:20:54.847 | `node.succeeded` | `storyline_login_gate` | 2 |
| 38690 | 00:27:19.983 | `node.started` | `generate_draft` | 1 |
| 38691 | 00:27:19.998 | `branch.selected` | `generate_draft` | 1 |
| 38692 | 00:27:20.286 | `node.progress` | `generate_draft` | 1 |
| 38693 | 00:27:20.401 | `node.failed` | `generate_draft` | 1；错误 `{"type":"SystemExit","message":"1"}` |

原报告称检索和模板节点各只有一次 `node.succeeded`（attempt 1），attempt 2 只有 `node.retrying` 与 `node.started`，没有 `node.succeeded` 或 `node.failed`。这与当前 runner/frontend 代码对“started 未终结”状态的处理方式一致；事件原件和 SQL 查询结果仍需复验。

原报告同时记录：`workflow_runs` 表中未查到该 `thread_id`（0 rows），但未证明这张表应当为该类 `agent_gate` 任务建立何种关联记录。该事实不能单独推导为数据库异常，需检查表定义、写入入口和历史迁移。

#### 步骤五：核对人工登录关卡两次中断

原报告 `drive.log` 记录两次 `ask_human`（`exit_code=10`）：

- 第一次约 `00:19:55`：`reason_code=GATE_AUTH_REQUIRED`，`blocker_platforms=["bili"]`，bili 预检 `NOT_LOGGED_IN` / `AUTH_REQUIRED`。
- 第二次约 `00:20:25`：`reason_code=GATE_MANUAL_CONFIRM_REQUIRED`，四个平台预检均为 `LOGGED_IN`、`verdict=pass`，`blocker_platforms=[]`，仍要求人工确认。
- `console_run.json` 中对应两次 `login_gate` 操作：`retry_check`（约 `00:20:06`）和 `confirm`（约 `00:20:39`）。

#### 步骤六：核对 mcode shim 绕行范围

当前 `agent_gate/cli_client.py` 定义：

```python
_SHIM_INJECT_VARS = frozenset({"NODE_OPTIONS", "CODEBUDDY_SAFE_DELETE_BULK_GUARD"})


def _mcode_strip_shim_enabled() -> bool:
    return os.environ.get("AGENT_GATE_MCODE_STRIP_SHIM", "1").strip() not in ("0", "false", "False")
```

该开关只在 mcode 子进程环境生成时剥离指定变量，不影响主 Worker 进程，也不关闭系统级 shim。因此它不能修复在主图进程中运行的本地节点 `generate_draft`。

原报告还记录 `agent_gate/agent_sessions/002.err.txt` 出现 mcode 子进程侧 `RUNTIME_SHUTDOWN_FAILED`，涉及 `runtime-owner-leases/*.owner` 与 `.minimax/run/mt-visW0R`；报告将其定性为非致命降级。这些文件未从仓库取到，实际错误和是否影响本次主故障需现场复验。

#### 步骤七：核对 voiceover `bad_schema`

原报告 Gate task 文件记录：

- `reason=bad_schema`。
- 报错：`json_schema 不是合法的 draft-07 schema: 'float' is not valid under any of the given schemas`。
- 任务节点为 `storyline_generate_voiceover`，schema 中出现 `"type":"str"` / `"type":"float"`。
- `events.jsonl` 顺序：`task_created schema_invalid=true` → `input_rejected code=schema_invalid` → `task_closed_bad_schema`。
- `storyline_generate_voiceover` 节点本身记录为 `node.succeeded`；`voiceover.json` 有两个配音结果，参数回落到默认值。

当前源码已核实 YAML 中多个 TTS provider 均存在 `str`/`float` 类型；`tts_runner.py` 的解析器原样保留它们；`generate_voiceover.py` 将类型原样构造成 Gate JSON Schema。Gate 的 `agent_gate/tests/test_schema_failclosed.py` 明确要求非法 schema fail-closed，不能通过关闭校验来消除现象。

---

## 5. 根因分析

### 5.1 P0-1：剪映草稿发布触发 safe-delete 护栏

#### 5.1.1 根因链

```text
publish_draft 首次发布
  │
  ├─ tempfile.mkstemp(dir=剪映草稿库父目录)
  │    └─ 创建一个普通临时文件
  │
  ├─ os.remove(tmp_dir)
  │    └─ 删除目标位于剪映草稿库路径
  │         └─ WorkBuddy safe-delete shim 拦截
  │              └─ SAFE_DELETE_BULK_CONFIRM_REQUIRED
  │                   └─ SystemExit(1)
  │
  ├─ publish_draft 的 except Exception 不捕获 SystemExit
  │
  ├─ node_05_generate_draft 的 except Exception 也不捕获 SystemExit
  │    └─ “发布失败继续使用 staging 草稿”没有执行
  │
  └─ workflow_runner 记录 run.failed 后原样抛出
       └─ Worker / run 失败
```

**根因不是“删除阈值太低”这一单点环境配置问题，而是应用发布流程把一次不必要的删除放进了剪映草稿库目录，并将安全护栏触发升级成控制流退出。** WorkBuddy 护栏是外部保护机制；在没有安全评估前，不应为了应用兼容而全局关闭。

#### 5.1.2 `SystemExit` 穿透为何影响降级

Python 的 `SystemExit` 继承自 `BaseException`，不是 `Exception` 的子类。当前两层业务处理均写成 `except Exception`：

- `draft_publisher.py`：发布中普通异常会进入 `shutil.rmtree(..., ignore_errors=True)` 清理并重新抛出；但 `SystemExit` 不进入该分支。
- `node_05_generate_draft.py`：普通发布异常会记录 `draft.publish_failed` 并保留 staging；但 `SystemExit` 不会进入该分支。

runner 目前有显式 `except SystemExit`：会尽力记录 `run.failed`，然后 `raise` 原异常。该实现是正确的可观测性策略，不应被改成吞掉退出异常。

#### 5.1.3 “偶发”的证据边界

报告现场消息写明 `count=50`、`threshold=50`、`scope=turn`。原报告将偶发归因于 assembly 阶段的帧/观察帧清理操作累计达到阈值。但本次未取得 shim 源码和逐操作删除日志，**无法独立证明**：

- `count` 是否只统计成功删除还是所有尝试；
- 计数是否在单个 Python 进程、单个 WorkBuddy turn 或更大作用域共享；
- 阈值比较是 `>=` 还是其他条件；
- 恰好是哪一批前置清理操作使计数到达 50。

该解释保留为**合理假设，待现场确认**，不要将其作为已经证明的代码事实。

### 5.2 P0-2：并行节点残留 running

#### 5.2.1 runner 侧机制

当前 `monitoring/workflow_runner.py` 的 `WorkflowStreamAdapter`：

- 维护 `task_id → node_id` 的活动任务映射 `_active`。
- `handle_task_start()` 在节点开始时加入 `_active`，并根据恢复前 `pre_snapshot.tasks` 中带 `interrupts` 的节点名称判断是否属于 `node.resumed`。
- 未被识别为 resumed 的同名节点再次 start 时，会递增 node attempt；attempt 大于 1 时发出 `node.retrying` 和 `node.started`。
- `handle_task_end()` 只移除当前结束的 `task_id`。普通成功发 `node.succeeded`；异常发 `node.failed`；LangGraph interrupt 发 `node.waiting_input` 和 `run.interrupted`。
- 当前实现没有完整的暂停边界活动任务 flush/reconcile 协议，无法保证所有已开始但没有 task-end 的兄弟节点都拥有明确状态。

事故报告中的 attempt 2 事件序列与这一实现机制相符：恢复时如果图流重新输出了已完成兄弟节点的任务 start，而它们又不在 interrupt task 名单中，就可能被归为新 attempt；如果后续没有对应 task end，就会留下无终态的 `started`。

#### 5.2.2 前端状态机制

当前 `web/static/workflow_monitor.mjs`：

- `run.interrupted` 分支只把 `state.run.state` 设置为 `WAITING_HUMAN`，然后返回。
- 节点状态由节点事件单独驱动：`node.started → running`、`node.retrying → retrying`、`node.resumed → running`、`node.succeeded → done`、`node.failed → failed`、`node.waiting_input → waiting`。
- 因此一个节点若收到 `node.started(attempt=2)` 后没有节点终态，它就会一直显示 running。运行级 `run.interrupted` 不会自动结束该节点。

#### 5.2.3 原报告 B1 为什么不宜直接实施

“如果发现更早 succeeded，较晚 started 没有终态，就回退成 done”存在状态误报风险：

- 新 attempt 可能是真实重试，正在运行；
- 新 attempt 可能正在等待外部资源，但终态尚未抵达；
- 旧 attempt 产物可能已过期或被后续尝试覆盖；
- 只靠事件顺序不能证明当前 checkpoint 复用了旧结果。

正确设计应将每次 attempt 作为独立历史保留，并把暂停边界未结束的 attempt 明确标记为 `interrupted`（或等价的 `aborted`），而不是伪造成功。

### 5.3 P1-1：TTS 参数 schema 非法

#### 5.3.1 源头

当前 `storyline_capabilities/resource/tts_ref.yaml` provider schema 使用 Python 类型别名：

- Jianying：`voice: str`、`speed: float`。
- MiniMax：`model/voice/emotion: str`、`speed: float`。
- Bytedance：`voice_type/encoding: str`、`speed_ratio: float`。
- 302：`model/voice: str`。

当前 `storyline_capabilities/tts_runner.py::_parse_params_schema()` 从 YAML 读出 `type` 后原样保存；没有将 `str` 转成 `string`、将 `float` 转成 `number`。

`storyline_capabilities/generate_voiceover.py::_infer_tts_params()` 又把 provider `type` 原样写入 Gate 的 `json_schema.properties`。因此非法类型传到 Gate schema 校验层。

#### 5.3.2 Gate 行为

Gate 对非法 Draft-07 schema fail-closed，报告任务被标为 `schema_invalid` 并关闭，不会因为重试而得到有效答案。这符合 `agent_gate/tests/test_schema_failclosed.py` 的安全契约。修复必须在 TTS schema 生产端，而不是放宽 Gate。

#### 5.3.3 额外发现

当前 `_infer_tts_params()` 构建发送给 LLM 的 schema 时只复制 `type`，没有充分传递 YAML 中的 `enum` 和 `range`；接收返回值后主要进行键白名单过滤，没有完整的类型、枚举和数值范围校验。修复本次 `str/float` 映射时，应一并补足 provider 参数约束，否则即使 schema 合法，也可能生成超出供应商约定范围的参数。

---

## 6. 修复目标、非目标与设计原则

### 6.1 修复目标

| ID | 可验证目标 |
|---|---|
| G-01 | 首次发布剪映草稿时，不再通过 `os.remove()` 删除临时占位文件来创建目标目录 |
| G-02 | safe-delete 护栏触发时，不扩大 shim 绕行范围；发布降级和主异常处理有确定行为，次级清理异常不覆盖主异常 |
| G-03 | 工作流暂停或终止后，任何已发出 start、但未完成的节点都不能永久显示 running |
| G-04 | 不将旧 attempt 的成功状态直接伪装成新 attempt 成功；每次 attempt 保留可追溯状态 |
| G-05 | TTS provider schema 在进入 Gate 前符合 Draft-07；所有 provider 参数约束有自动化验证 |
| G-06 | 现有剪映注册、草稿内容校验、双文件一致、原子发布和 runner `SystemExit` 观测行为不退化 |
| G-07 | 新增测试可复现事故中的关键控制流，无需连接 WorkBuddy shim、真实剪映账号或真实 TTS 服务 |

### 6.2 非目标

- 不全局禁用 WorkBuddy safe-delete shim。
- 不扩大 `AGENT_GATE_MCODE_STRIP_SHIM` 的作用域，不从主 Worker 环境删除用户/系统注入变量。
- 不通过提高/取消 safe-delete 阈值掩盖业务代码的不必要删除。
- 不全局吞掉 `SystemExit`、`KeyboardInterrupt` 等 `BaseException`。
- 不把历史成功的 attempt 自动覆盖成当前 attempt 成功。
- 不为了让测试通过而放宽 Agent Gate 的 JSON Schema fail-closed 规则。
- 本计划不直接修改数据库 schema；如后续实现必须新增持久化字段，应先单独评估迁移和历史数据兼容性。

### 6.3 共同设计原则

1. **保护边界不扩大：** 修复业务代码触发安全护栏的路径，而不是让整个 Worker 绕过安全机制。
2. **主异常优先：** 主要执行异常是业务失败原因；清理异常只能记录，不得覆盖主异常。
3. **状态表达真实：** `running` 必须有活动执行证据；被工作流中断不等于成功，也不等于失败。
4. **事件按 attempt 追踪：** attempt 是独立执行历史，恢复与重试必须区分。
5. **上游 schema 合法：** 非法 schema 应在配置加载或任务创建之前失败，不把错误拖到 Gate 运行时。
6. **小步提交、每步可回退：** 三个问题分开修复、分别验收，不一次性混合发布。

---

## 7. 目标设计与详细修复方案

### 7.1 P0-1：重构剪映草稿发布临时目录

#### 7.1.1 修改范围

主要文件：

- `draft_ops/draft_publisher.py`
- `nodes/node_05_generate_draft.py`（必要时调整发布异常分类/记录方式）
- `tests/unit/test_jianying_draft_publish.py`
- `tests/unit/test_node_05_generate_draft.py`

#### 7.1.2 首次发布临时目录方案

将当前“mkstemp 文件 → os.remove 文件 → 以相同路径创建目录”的做法替换为直接创建目录：

```python
# 目标父目录与正式目录位于同一卷，保证 os.replace 的同卷要求。
target.parent.mkdir(parents=True, exist_ok=True)
tmp_dir = Path(
    tempfile.mkdtemp(
        dir=target.parent,
        prefix=f".{target.name}.tmp_",
    )
)
try:
    _copy_tree(staging_dir, tmp_dir)
    if native_obj is not content_obj:
        _materialize_payload(tmp_dir, native_obj, sidecar_obj)
    os.replace(tmp_dir, target)
except Exception:
    # 只处理普通异常；清理失败必须记录，但不能掩盖主异常。
    ...
    raise
```

**注意：** 上面是目标实现形态，不是已经提交的补丁。具体异常清理方式按下一节实现，不能把 `...` 原样留在代码中。

`tempfile.mkdtemp()` 直接创建一个唯一空目录，不需要先生成普通文件再删除。`dir=target.parent` 保证临时目录仍和正式目录处于同一卷，保留目录级 `os.replace()` 的原子出现语义。不要将 staging 临时目录改到系统 `%TEMP%` 或其他卷，否则 `os.replace()` 可能跨卷失败，且会失去当前同卷发布设计。

#### 7.1.3 异常清理和残留目录处理

`shutil.rmtree()` 本身也可能触发外部 safe-delete shim；不能假设改为 `mkdtemp()` 后所有删除风险自然消失。

实施要求：

1. 捕获发布的主要普通异常时，保留原始异常对象/traceback。
2. 对临时目录执行 best-effort 清理；清理错误必须单独记录（例如 `cleanup_error`、临时目录 basename、thread_id、主异常类型），不能替换原始异常。
3. 如果环境护栏在清理路径中抛出 `SystemExit`，清理逻辑必须确保它不会覆盖正在传播的主要异常。可在**仅限次级清理**的窄作用域中捕获 `BaseException`，完成脱敏日志/残留登记后继续重新抛出原异常；不允许把这种捕获扩展到业务主流程。
4. 如果目标临时目录无法安全删除，登记为可识别残留，不要递归强删，不要改写用户文件；残留目录应使用唯一前缀并带 thread 标识，且不能被剪映注册索引误识别为正式草稿。
5. 后续清理任务必须先确认：目录前缀符合本项目命名、创建时间超过安全保留期、不是当前发布锁持有目录、未被正式注册索引引用、目录内有本项目可验证的标记文件。缺少任何证据都不应自动删除。
6. 运行日志不得输出敏感的完整用户路径；记录 thread_id、目标 basename、阶段、异常类型和脱敏原因即可。

**不推荐**单纯改用 `Path.unlink(missing_ok=True)`，因为它仍会调用删除路径；也不建议仅把 `except Exception` 改成 `except BaseException` 然后静默吞掉，否则会把安全护栏退出、用户中断等系统级控制流误当成普通发布失败。

#### 7.1.4 保持现有发布契约

改动不得破坏以下既有逻辑：

- staging 的 `draft_content.json`、`draft_info.json` 存在、JSON 可解析、内容一致的发布前校验。
- 剪映客户端正在运行时的 fail-closed 门禁（受 `JY_PUBLISH_FAIL_ON_JIANYING_RUNNING` 控制）。
- storyline 旧格式到剪映原生格式的转换，以及 `autovideo_storyline_source.json` sidecar。
- `.snapshots` 不复制到正式草稿目录。
- `draft_meta_info.json` 和 `root_meta_info.json` 注册逻辑、已有元数据备份与 ID 幂等复用。
- 发布后回读校验：正式目录 `draft_content.json` 与 `draft_info.json` 内容一致，且与目标 payload 一致。
- `JY_DRAFT_PUBLISH_ENABLED=0` 关闭正式发布的回退能力。
- `node_05_generate_draft` 发布失败时应继续保留 staging 草稿并记录明确的降级标签（仅对可恢复的发布失败类型生效；`SystemExit` 等非普通退出不应被全局吞掉）。

#### 7.1.5 发布失败处理边界

建议在节点层明确区分：

| 异常类型 | 行为 |
|---|---|
| `DraftPublishError` / 可恢复 `OSError` 等普通发布异常 | 记录发布失败，保留 staging 草稿；按现有业务设计继续执行人工关卡/后续降级路径 |
| safe-delete shim `SystemExit` | 不应再由正常发布路径触发；若仍在其他位置触发，记录 `run.failed` 并保留非零退出，不做全局吞掉 |
| Python 进程被强制终止/断电 | 可能留下带唯一前缀的临时目录；由受控残留扫描识别，不立即删除 |

### 7.2 P0-2：补齐并行节点中断状态对账

#### 7.2.1 修改范围

主要文件：

- `monitoring/workflow_runner.py`
- `monitoring/workflow_events.py`（如仅扩充 `detail` 字段，不需要新事件类型；需要确保现有白名单允许）
- `web/static/workflow_monitor.mjs`
- `web/tests/workflow_monitor.test.mjs`
- `tests/integration/test_workflow_stream_events.py`
- 必要时同步 `web/monitor.html` / 事件状态样式与文案

不要将此修复主要放在 `web/console_service.py::_PENDING_STATES` 或 `_pending_or_missing`；这两个对象不是 Workflow Monitor 节点事件 reducer。

#### 7.2.2 事件协议建议

优先复用当前 `run.interrupted` 的 `payload.detail`，增加一个经过脱敏的 `unfinished_nodes` 字段，例如：

```json
{
  "reason": "等待人工操作(storyline_login_gate)",
  "detail": {
    "node_id": "storyline_login_gate",
    "interrupt_count": 1,
    "unfinished_nodes": [
      {
        "node_id": "storyline_search_web_topic_en",
        "attempt": 2
      },
      {
        "node_id": "storyline_script_template_recommendation",
        "attempt": 2
      }
    ]
  }
}
```

上述 JSON 只是协议示例，实际列表必须由 runner 活动任务状态计算，不能写死节点名。

**关键时序要求：** `run.interrupted` 应代表本轮流已进入暂停边界。不能在某个节点发出 interrupt 的瞬间，就把当时仍在 `_active` 中的所有兄弟节点直接判定为中断；部分兄弟节点可能随后正常结束。应在 LangGraph stream 确认暂停/结束后统一收敛，或在当前事件先暂存、在流结束处发出最终中断事件。节点结束事件必须有机会先到达，避免把稍后成功的节点误标为 interrupted。

#### 7.2.3 runner 侧状态收敛

1. 在每次 `run_with_events` 调用中，维护每个节点的 `task_id`、`attempt`、start 时间和结束状态。
2. resume 时继续读取当前 checkpoint 中真正带 `interrupts` 的任务；对重新出现的已完成节点，不要仅凭节点名被重放就无条件当作真实新 attempt。应结合 LangGraph task id、checkpoint task 状态和上一轮事件记录判定是同一任务恢复、成功结果复用还是实际重新执行。
3. 若 LangGraph 确认本轮暂停，在发出最终 `run.interrupted` 前遍历活动任务，对没有对应 task-end 的项形成 `unfinished_nodes`。
4. 若运行进入 `run.failed` / `run.cancelled` / `run.completed`，也要检查是否还有活动 task 未关闭；按实际终止原因统一收敛，不能在终态后保留 running。
5. 事件需保留 `node_id`、`attempt`、`run_id`、时间顺序；同一个节点不同 attempt 不合并覆盖。
6. 活动列表只包含节点 ID、attempt 等必要信息，不携带绝对路径、prompt、token 或任务原始输入。

#### 7.2.4 前端 reducer 侧状态

在 `web/static/workflow_monitor.mjs` 中为节点添加明确的 `interrupted`（或团队确认后的 `aborted`）状态：

- UI 文案建议：“本轮中断”或“已随工作流暂停”，不能显示成成功。
- `run.interrupted` 事件处理时，根据 `detail.unfinished_nodes` 更新相应节点状态；保留旧 attempt 的历史耗时和错误信息，但不要把旧 attempt 状态当作新 attempt 完成。
- `activeNodeIds()`、`computeCounts()`、节点状态标签、颜色、边投影和 `finalizeSkipped()` 必须同步考虑新状态。
- `interrupted` 不属于 running，不应继续计入“执行中”。
- 后续若节点真正恢复，`node.resumed` 或真实 `node.started` 再将状态切回 running；如果从 checkpoint 确实复用已成功输出，必须有明确的复用证据或事件，不能用旧成功事件推断。
- 断线重连时依赖 PG 事件 ID 游标恢复 reducer；状态快照和 SSE 补发应得出同样状态。

#### 7.2.5 关于 attempt 重放

当前 runner 识别 resumed 的依据主要是恢复前 `pre_snapshot.tasks` 中带 `interrupts` 的 task 名称。对事故中节点 10/11 这种已成功的并行兄弟节点，resume 时如果重新看到 task start，但它们没有被识别为挂起任务，adapter 会把它们当作新的 attempt。

实现时需要用最小化的 LangGraph 探针测试确认：

- 中断时已成功的节点是否会再次出现 task start；
- task id 在 resume 前后是否保持稳定；
- 不同分支同名节点/重复执行节点是否可能出现；
- checkpoint snapshot 的 `tasks` 能否稳定区分“挂起待恢复”与“已完成但图重放”。

不能只根据事故报告的 attempt=2 现象猜测 LangGraph 内部重放规则；若探针结果与当前推断不同，以探针事实修订实现。

### 7.3 P1-1：修复 TTS provider JSON Schema 生产端

#### 7.3.1 修改范围

主要文件：

- `storyline_capabilities/resource/tts_ref.yaml`
- `storyline_capabilities/tts_runner.py`
- `storyline_capabilities/generate_voiceover.py`
- 新增 `tests/unit/test_tts_provider_schema.py`（当前仓库没有此专项测试文件；由本计划新增）
- 如修改配置解析器行为，同步检查现有 TTS provider、adapter 和 voiceover 测试。

#### 7.3.2 类型规范化

推荐在 `load_tts_providers()` / `_parse_params_schema()` 边界统一规范化类型：

| 当前配置类型 | JSON Schema Draft-07 类型 |
|---|---|
| `str` | `string` |
| `float` | `number` |
| `int` | `integer` |
| `bool` | `boolean` |
| `dict` | `object` |
| `list` | `array` |

合法 Draft-07 原生类型（`string`、`number`、`integer`、`boolean`、`object`、`array`、`null`）可直接保留。未知类型必须在 provider 配置加载阶段抛出带 provider/参数名的配置错误，不能默默改成 string，也不能把非法类型传给 Gate。

如选择直接修正 YAML 中的 `str`/`float` 为 `string`/`number`，仍建议保留解析器规范化层，防止以后新配置再次引入别名；两层职责应避免互相冲突，并以单一标准 schema 输出。

#### 7.3.3 构建完整参数 schema

不能只复制 `type`。至少需要根据 provider YAML 当前语义映射：

- `enum` → JSON Schema `enum`；
- `range: [min, max]` → 对 `number`/`integer` 参数生成 `minimum`、`maximum`；
- `description` → `description`；
- 仅当 provider 明确要求时才添加 `required`，不得臆造所有参数必填。

LLM 返回后还应按规范化 schema 做一次本地校验（类型、枚举、范围），未知字段丢弃或拒绝的策略要明确。不能因为 LLM 输出 JSON 结构正确，就默认参数值符合 TTS provider 要求。

#### 7.3.4 Gate 失败行为

- Gate 对非法 schema 的 `fail-closed` 行为保持不变。
- 参数推断失败时允许按既有设计返回 `{}` 并使用默认 TTS 参数，但必须写明降级原因，且不能把 schema_invalid 伪装成普通模型无结果。
- `voiceover.json` 中建议保留实际使用参数来源/降级标记，例如 `method="default_params"` 与简短原因；不得写入 Key、Token 或完整用户敏感输入。
- 本次修复不改变真实 TTS Provider 的调用协议，不要求接入真实外部 API。

---

## 8. 分阶段执行步骤

### 阶段 0：冻结现场与建立基线（必须先做）

**目的：** 避免在故障现场证据未保存前修改输出目录、数据库或剪映草稿库。

执行步骤：

1. 记录仓库 `git rev-parse HEAD`、`git status --short`、`git branch --show-current`。
2. 将事故目录 `outputs/console-3c662ab005e9/` 只读打包备份；保留文件时间、大小和 SHA256。
3. 导出 `workflow_run_events` 中该 thread 的全部 92 条（或重新查询后的真实行数），至少包含 `id, thread_id, run_id, event_type, node_id, attempt, occurred_at, payload`，按 `id` 升序保存。
4. 读取 `workflow_runs` 表 DDL、相关写入代码和该 thread 查询条件，解释 0 rows 的业务含义。
5. 保存两张 Monitor 截图、`sitecustomize.py` shim 版本/策略信息（如用户环境允许）、WorkBuddy safe-delete 相关日志；敏感路径脱敏。
6. 记录本机 Python、uv、Node 版本和仓库依赖锁定状态，避免把环境差异引入回归判断。
7. 暂不清理剪映草稿库中 `.AutoVideo_console-3c662ab005e9.tmp_*` 临时目录；先核实它是否存在、是否被登记、是否仍被进程占用。

**验收：** 现场资料可重复读取；不修改事故产物、不删除用户草稿、不变更系统 shim 配置。

### 阶段 1：修复草稿发布临时目录（P0-1）

1. 为 `draft_ops/draft_publisher.py` 增加可注入的临时目录创建点，便于单测验证；生产默认使用 `tempfile.mkdtemp(dir=target.parent, prefix=...)`。
2. 删除 `mkstemp()` + `os.remove()` 占位逻辑。
3. 保留同卷 `os.replace()`；确认目标目录已存在时仍走现有重发布分支，本阶段不要顺带改写重发布语义。
4. 实现主异常优先的 best-effort 清理和残留登记；避免清理异常覆盖原始异常。
5. 确保 `node_05_generate_draft` 对 `DraftPublishError` 等普通可恢复异常仍能记录 `draft.publish_failed` 并保留 staging。
6. 新增测试：断言临时目录直接创建；发布首次成功；复制中断；`os.replace` 失败；清理抛出普通异常；清理抛出 `SystemExit`；不捕获/吞掉主流程 `SystemExit`；重发布既有测试继续通过。
7. 单独检查 `target.parent` 与目标路径解析后的卷一致性，确保 Windows 环境下目录替换语义有效。

**阶段验收：** 首次发布路径不再执行“创建临时文件后删除”；发布成功后正式目录和注册信息完整；发布普通失败后 staging 可用；清理异常不会覆盖主异常；安全护栏仍处于启用状态。

### 阶段 2：修复并行节点中断事件对账（P0-2）

1. 构造最小 LangGraph 探针：两个或多个并行兄弟节点与一个 `interrupt()` 节点位于同一调度前沿；分别测试兄弟节点先结束、后结束、被恢复重放等情况。
2. 在 `WorkflowStreamAdapter` 增加可查询的活动节点快照，保留 task_id/node_id/attempt 关联；明确每种 task 结束事件何时从活动集合移除。
3. 调整 `run.interrupted` 事件发出时机：必须在确认本轮暂停且所有可观察的 task-end 事件处理后生成 `unfinished_nodes`，不能过早截取 `_active`。
4. 为 run-level terminal（completed/failed/cancelled）同样设计活动节点收敛；确保终态后无活动 running 节点。
5. 在 `workflow_monitor.mjs` 新增 interrupted 状态映射和展示；更新计数、活动节点集合、边状态和 skipped 规则。
6. 补前端纯逻辑单测：run interrupted 必须终结 unfinished nodes；成功节点仍然 done；真实重试仍显示 retrying/running；恢复后节点可重新进入 running；旧 attempt 成功不能覆盖新 attempt 状态。
7. 补后端集成测试：复现事故拓扑；第一次运行暂停；检查所有活动节点被明确收敛；恢复后仅真实执行/恢复的节点出现新生命周期事件；SSE 游标跨 resume 递增；PG 快照与前端归约结果一致。
8. 确认历史事件兼容：旧任务没有 `unfinished_nodes` 时，前端仍可正常展示旧事件；不能把旧 `run.interrupted` 解释为所有节点中断。

**阶段验收：** 暂停后的 Monitor 不存在永久 running 孤儿节点；没有误报 done；重试、并行、人工等待和 SSE 重放测试全部通过。

### 阶段 3：修复 TTS provider schema（P1-1）

1. 规范化 `tts_ref.yaml` 参数类型；实现统一类型映射。
2. 保留并传递 provider `enum`、`range`、`description`，构建完整 JSON Schema 属性。
3. 在 provider 配置加载时执行 Draft-07 schema 检查；未知别名/非法约束给出 provider 名、参数名和具体错误。
4. 对 LLM 推断返回值做本地 schema 校验；无效结果按既有默认参数降级，并记录可观察的降级原因。
5. 新增 `tests/unit/test_tts_provider_schema.py`：遍历当前所有 provider，验证 schema 类型合法、enum/range 保留、错误别名 fail-fast、推断值校验、默认参数回退。
6. 回归 `tests/unit/test_storyline_tts_adapter.py`、`tests/unit/test_jianying_tts.py` 和 voiceover 相关现有测试。

**阶段验收：** 所有 provider schema 符合 Draft-07；Gate 不再因为 `str`/`float` 类型非法关闭任务；无效 LLM 参数不会传给 TTS；默认参数降级仍可工作。

### 阶段 4：整体验收与发布

1. 分别运行三项专项测试，再运行全量 Python 测试。
2. 确认 Node 前端测试已实际执行（不能只因为 pytest 跳过 Node 测试就判定全绿）。
3. 执行隔离目录的草稿发布 smoke test；不使用真实剪映生产草稿库做破坏性测试。
4. 用模拟事件和真实 PG 测试库验证 `run.interrupted` 事件和 Monitor 状态一致。
5. 用全部 provider schema 静态校验与 Stub TTS 流程验证 voiceover 降级。
6. 记录测试命令、退出码、通过/失败用例数、测试环境、commit SHA。
7. 将修复拆分为独立提交：草稿发布、节点事件状态、TTS schema；各自附回归结果。
8. 发布后观察新任务的 `draft.publish_failed`、`SystemExit`、节点残留 running、`schema_invalid` 指标；不直接重跑历史事故任务，先评估 checkpoint 和副作用安全性。

---

## 9. 自动化测试与验证方法

> 下面的测试文件中，标记为“现有”的路径已由仓库核验；标记为“新增”的路径需要随修复创建。命令以项目根目录为当前工作目录。`pyproject.toml` 的 test extra 声明了 pytest 依赖；如本地虚拟环境已安装测试依赖，可用 `python -m pytest` 替代 `uv run --extra test pytest`。

### 9.1 草稿发布测试

**现有测试：**

- `tests/unit/test_jianying_draft_publish.py`
- `tests/unit/test_node_05_generate_draft.py`
- `tests/unit/monitoring/test_runner_system_exit.py`

**新增必测用例：**

| 用例 | 验收断言 |
|---|---|
| 首次发布 | 临时目录通过目录创建 API 创建；不调用 `os.remove` 删除临时占位文件 |
| 同卷 | 临时目录位于 `target.parent` 下，`os.replace` 正常完成 |
| 复制失败 | 主异常保留；staging 不变；未注册正式草稿 |
| replace 失败 | 记录发布失败；临时目录可清理或进入残留登记；不生成成功注册记录 |
| 清理失败 | 清理错误被记录；不能覆盖原始复制/发布异常 |
| 清理触发 `SystemExit` | 次级清理路径不得遮蔽主异常；不得全局吞掉主流程 `SystemExit` |
| 幂等重发布 | 已有 `draft_id`/root index 行为与当前契约一致 |
| 剪映运行门禁 | strict 模式下剪映运行则拒绝发布，正式目录不被修改 |

推荐命令：

```powershell
uv run --extra test pytest -q tests/unit/test_jianying_draft_publish.py tests/unit/test_node_05_generate_draft.py tests/unit/monitoring/test_runner_system_exit.py
```

### 9.2 并行中断和监控状态测试

**现有测试：**

- `tests/integration/test_workflow_stream_events.py`
- `tests/unit/monitoring/test_workflow_events.py`
- `tests/unit/monitoring/test_sse_frame_contract.py`
- `web/tests/workflow_monitor.test.mjs`
- `tests/test_workflow_monitor_frontend.py`

**新增必测场景：**

1. `parallel-A`、`parallel-B` 与 `login_gate` 并行启动。
2. `parallel-A` 先成功，`parallel-B` 仍活动，`login_gate` interrupt。
3. Stream 达到暂停边界后，`parallel-B` 被标记 `interrupted`，`parallel-A` 仍为 done，login_gate 为 waiting。
4. Resume 后 login_gate 产生 `node.resumed` 并成功；`parallel-B` 若未真正重新执行，不应伪造 `node.started`；若确实重新执行，必须产生对应新 attempt 并最终有明确终态。
5. run failed/cancelled/completed 时活动节点全部收敛。
6. SSE 断线重连重复收到旧 event ID，不重复改变节点状态；快照和完整事件回放得出一致结果。

推荐命令：

```powershell
uv run --extra test pytest -q tests/integration/test_workflow_stream_events.py tests/unit/monitoring/test_workflow_events.py tests/unit/monitoring/test_sse_frame_contract.py tests/test_workflow_monitor_frontend.py
node --test web/tests/workflow_monitor.test.mjs
```

### 9.3 TTS provider schema 测试

**新增：** `tests/unit/test_tts_provider_schema.py`

测试内容：

- 遍历 `storyline_capabilities/resource/tts_ref.yaml` 中每个 provider 的全部参数。
- schema 中不再出现非法 `str`、`float`、`int` 等 Python alias。
- 字符串 enum 被保留；数值 range 被转为 `minimum`/`maximum`。
- Draft-07 schema validator 检查通过。
- 未知类型 alias 在配置加载时抛出明确异常。
- LLM 返回值违反类型/enum/range 时被拒绝，并按配置执行默认参数降级。
- Gate `schema_invalid` 不再由当前 provider 配置触发。

推荐命令（新增测试文件创建后执行）：

```powershell
uv run --extra test pytest -q tests/unit/test_tts_provider_schema.py tests/unit/test_storyline_tts_adapter.py tests/unit/test_jianying_tts.py tests/unit/test_storyline_voiceover_failure_freshness.py
```

### 9.4 全量回归

```powershell
uv run --extra test pytest -q
```

全量回归前确认 PostgreSQL/外部服务测试标记的运行要求；`pyproject.toml` 定义了 `postgres`、`slow` 和 `admin` 标记。不能把需要真实 PG 的测试因环境缺失而跳过，随后仍宣称 DB 集成回归完全通过。

### 9.5 Windows 手动 smoke test

必须使用隔离草稿根目录，不要直接指向真实剪映草稿库：

1. 准备一份最小合法 staging 草稿，包含 `draft_content.json` 和 `draft_info.json`。
2. 将测试 `root` 指向 pytest `tmp_path` 或一个明确的临时目录。
3. `proc_checker` 注入为 `lambda: False`。
4. 执行 `publish_draft()`，检查正式草稿目录、双 JSON 文件、`draft_meta_info.json`、`root_meta_info.json`。
5. 对正式目录双文件执行 JSON 解析和内容一致性比较。
6. 模拟一次 `os.replace` 失败，确认原始异常可见且残留目录被登记/可识别。
7. 检查整个过程中不需要修改 WorkBuddy safe-delete 变量或关闭系统护栏。

**禁止：** 对真实 `%LOCALAPPDATA%\JianyingPro\User Data\Projects\com.lveditor.draft` 执行批量测试删除；禁止清理用户未知草稿；禁止在剪映打开期间对正式草稿库进行未经确认的覆盖测试。

---

## 10. 验收标准

### 10.1 发布链路

- [ ] `draft_publisher.py` 首次发布路径不再出现 `mkstemp()` 后 `os.remove()` 占位模式。
- [ ] 临时目录在正式草稿库同卷创建，目录级 `os.replace()` 成功。
- [ ] 普通发布异常仍触发 staging 降级，不丢失可用草稿。
- [ ] 次级清理异常不会遮蔽主异常；残留目录可被识别且不会误注册成正式草稿。
- [ ] `draft_content.json`、`draft_info.json`、元数据索引和发布后回读校验全部通过。
- [ ] safe-delete shim 未被全局关闭，mcode shim 剥离范围未扩大。

### 10.2 Monitor 状态链路

- [ ] `run.interrupted` 能准确给出中断边界上的未结束节点列表。
- [ ] 前端对未结束节点显示“本轮中断/已中止”，不再计入 running。
- [ ] 已成功的并行节点仍显示 done，不会被误标 interrupted。
- [ ] 不会把旧 attempt 成功错误回退为新 attempt 成功。
- [ ] Resume 后节点按实际 checkpoint/task 执行情况产生 resumed 或新的 attempt。
- [ ] run completed/failed/cancelled 后无残留活动节点。
- [ ] SSE 快照、事件回放、前端 reducer 的状态一致。

### 10.3 TTS schema

- [ ] 当前全部 provider schema 通过 Draft-07 校验。
- [ ] Gate 不再因为 provider YAML 中 `str`/`float` 类型产生 `schema_invalid`。
- [ ] `enum`、`range` 和 description 约束被正确传递及校验。
- [ ] 推断异常时默认参数回退仍可用，并清晰标识降级原因。
- [ ] Agent Gate 对非法 schema 的 fail-closed 测试继续通过。

### 10.4 交付质量

- [ ] 三个修复各自有独立 commit 和回归记录。
- [ ] 测试结果包含环境、commit SHA、命令、退出码和统计。
- [ ] 未确认事项有明确负责人/证据项，不以假设替代结论。

---

## 11. 风险评估与回退方案

### 11.1 风险清单

| 风险 | 影响 | 控制措施 |
|---|---|---|
| `mkdtemp` 与 Windows 目录替换行为差异 | 正式发布失败或残留临时目录 | 使用 `target.parent` 同卷创建；在 Windows CI/本机隔离目录验证 `os.replace` |
| 清理仍触发外部删除护栏 | 残留临时目录、清理异常 | best-effort 清理、主异常优先、登记残留；不自动大范围删除 |
| 把所有活动任务都标为 interrupted | 误报稍后实际成功的节点 | 在 stream 暂停边界收敛；先处理所有可观察 task end，再形成最终列表 |
| 只加 UI 状态不修 runner | 数据层仍无活动节点结束证据；刷新后状态复现 | runner 事件契约和前端 reducer 必须成对修复 |
| attempt 识别规则过度复杂 | 重试/恢复历史错乱 | 先用 LangGraph 探针测试 task id 和 checkpoint 语义，再实现 |
| schema 全量校验导致旧配置加载失败 | voiceover 功能不可用 | 先做所有 provider schema 兼容测试；未知 alias fail-fast 仅在测试和启动诊断中明确报错 |
| TTS 参数校验过严 | 合法供应商参数被误拒绝 | 基于当前 `tts_ref.yaml` 配置逐项建立期望值测试，不自行新增范围约束 |
| 多问题一次性发布 | 故障定位困难、回退范围大 | 分三个独立 commit，分别上线和观察 |

### 11.2 分项回退

**草稿发布回退：**

- 若新的临时目录创建或替换在目标 Windows 环境不稳定，回退 `draft_publisher.py` 的代码提交。
- 回退后必须同步关闭正式发布功能（`JY_DRAFT_PUBLISH_ENABLED=0`）或明确暂停相关自动任务，不能回到“在剪映库路径删除占位文件”的危险路径后继续照常运行。
- staging 草稿继续保留，必要时通过受控人工流程发布；不要删除事故输出目录。

**Monitor 状态回退：**

- 前后端使用独立提交；若新状态展示有问题，可先回退前端展示，但保留 runner 的诊断字段和事件原始记录。
- 不要删除 PG `workflow_run_events` 历史事件，也不要重写旧 attempt 的状态。
- 若事件契约新增字段影响旧前端，应保证字段可选；先回退消费逻辑，再回退生产端字段，避免旧数据不兼容。

**TTS schema 回退：**

- 回退类型规范化代码时，不能把 `str`/`float` 再发给 Gate。短期回退策略应是禁止参数 LLM 推断，统一使用明确的默认参数并记录降级，而不是发送非法 schema。
- 保留 Gate fail-closed 测试，不得为了恢复运行而删除/跳过它。

### 11.3 事故任务重试注意事项

不得在没有检查 checkpoint、正式草稿目录、根注册索引和历史 Gate task 的情况下直接对 `console-3c662ab005e9` 执行 retry/resume。应先确认：

1. `generate_draft` 失败前 staging 草稿仍完整。
2. 正式剪映草稿库中是否存在 `.AutoVideo_console-3c662ab005e9` 或对应 `.tmp_*` 目录。
3. `draft_meta_info.json` 和 `root_meta_info.json` 是否已经注册该 draft。
4. resume 会不会重新执行已有副作用节点、覆盖草稿或重复调用外部服务。
5. 相关 checkpoint 仍可读，且目标代码版本兼容。

不满足条件时，先在副本/隔离环境恢复验证，不直接对用户草稿库操作。

---

## 12. 需要现场补充确认的项目

| 编号 | 待确认事项 | 需要的证据 | 为什么重要 |
|---|---|---|---|
| Q-01 | WorkBuddy shim 实际版本、触发阈值、计数作用域与比较逻辑 | `sitecustomize.py` 对应版本、safe-delete 文档和该 turn 完整日志 | 确认 `count=50/threshold=50` 的具体语义和偶发性解释 |
| Q-02 | 事故时 `outputs/console-3c662ab005e9` 的文件及时间戳 | 原始目录只读副本、SHA256 manifest | 验证草稿内容已落盘但正式发布未完成 |
| Q-03 | PostgreSQL 92 条事件和 `workflow_runs` 0 rows | SQL、表 DDL、迁移版本、原始结果 | 验证 attempt 事件序列、状态归属和表之间的关系 |
| Q-04 | 事故时 LangGraph snapshot 中的 tasks、task_id 和 interrupts | checkpoint snapshot 导出或可复现实验 | 验证节点10/11在 resume 中被重新 start 的真实原因 |
| Q-05 | 事故截图中的“失败 count=108”等聚合字段口径 | Monitor API 响应和截图原图 | 避免把全局统计误归因给单个 thread |
| Q-06 | `agent_sessions/002.err.txt` 是否影响主任务 | 原始日志、Worker/Drive 进程关系 | 区分 mcode 子进程非致命降级与主图进程致命退出 |
| Q-07 | `workflow_runs` 表是否设计为记录此类 Agent Gate 任务 | schema、写入路径、查询路径 | 防止对正常的分层存储做错误修复 |
| Q-08 | TTS 当前 `voiceover.json` 的默认参数、provider 实际执行情况 | 事故产物、TTS 日志和 `TTS_BACKEND` 配置快照 | 确认 `params={}` 对本次输出的实际影响 |
| Q-09 | 事故任务是否被人工二次发布/修改 | 正式草稿库索引与用户确认 | 防止恢复时覆盖已有用户数据 |

---

## 13. 修复后持续观测指标

至少观测以下指标，按 thread_id、run_id、node_id 和 attempt 关联：

| 领域 | 指标/日志 | 告警条件 |
|---|---|---|
| 草稿发布 | `draft.publish_failed`、`DraftPublishError`、`SystemExit`、残留临时目录数量 | 新发布任务再出现 safe-delete `SystemExit`；残留临时目录持续增长 |
| 发布结果 | staging 与正式目录双文件校验结果、注册成功/失败 | 节点显示成功但正式目录/根索引不一致 |
| Monitor | `node.started` 到 succeeded/failed/waiting/interrupted 的闭环率 | run 进入终态后仍有节点处于 running/retrying |
| Resume | 同一 thread 的 run_id、task_id、attempt 关联 | 恢复后出现没有终态的 attempt，或 attempt 非预期递增 |
| TTS schema | provider schema load/check 结果、`schema_invalid` 计数、参数降级原因 | 当前配置再次产生非法 Draft-07 schema |
| 数据一致性 | PG 最新事件、SSE 快照、前端 reducer 最终状态 | API 快照与事件回放状态不一致 |

---

## 14. 原始处理方案 A1/A2/A3、B1/B2、C1 的最终决策

| 原建议 | 原意 | 本计划结论 | 最终决策 |
|---|---|---|---|
| A1 | 将主图进程纳入 safe-delete shim 剥离，使 `generate_draft` 不继承护栏变量 | 不推荐；会扩大安全保护绕行面，并且改变主 Worker 的进程环境 | **拒绝作为修复方案** |
| A2 | 改造 `publish_draft` 临时文件/目录创建方式，避免 `os.remove` 删除占位文件 | 方向正确，但需补上清理失败、残留登记和主异常优先处理 | **采纳并扩展为 P0-1** |
| A3 | 调整 safe-delete 阈值或释放策略 | 无 shim 源码和完整计数证据；调阈值只会推迟触发，不消除不必要删除 | **不作为本次默认实施项** |
| B1 | 新 attempt started 无终态、旧 attempt succeeded 时回退成功 | 可能掩盖真实重试，破坏 attempt 语义 | **拒绝简单回退；改为 interrupted 状态与明确对账** |
| B2 | 检查 `web/console_service.py` 的 `_PENDING_STATES`、`_pending_or_missing` 和 starting/running 收敛 | 这些代码不是 Monitor 节点事件 reducer 的主要责任层 | **修正调查范围：runner + workflow_monitor.mjs + 集成测试** |
| C1 | 将 schema 类型 `str → string`、`float → number` | 正确，但应覆盖所有 provider 并保留 enum/range | **采纳并扩展为 P1-1** |

---

## 15. 原始报告关键内容保留核对表

以下核对表用于证明原文核心执行内容已被本计划保留并扩展：

- [x] `console-3c662ab005e9` 故障任务、run_id、controller、worker backend、agent 信息。
- [x] `drive_result.json` 的 failed、exit_code、sessions、answered_tasks、degraded_tasks 记录。
- [x] `generate_draft` 为直接失败节点，safe-delete 护栏触发 `SystemExit(1)`。
- [x] WorkBuddy safe-delete 日志原文、count/threshold/scope/目标 basename。
- [x] `graph.py → node_05_generate_draft.py → draft_publisher.py → sitecustomize.py` traceback 调用链。
- [x] `mkstemp + os.remove + copytree + os.replace` 的原始发布流程。
- [x] 正式草稿未发布、staging 草稿文件已生成、assembly QC/timeline/final plan 信息。
- [x] 节点 10/11 监控显示执行中、attempt 2、产物存在。
- [x] `workflow_run_events` 92 行及原报告列出的关键事件 ID、UTC 时间、节点、attempt。
- [x] `workflow_runs` 0 rows 现象及其关系待确认标记。
- [x] login_gate 两次 `ask_human`、bili 未登录、全部平台 pass 后仍要求人工确认、两次 resume 操作。
- [x] `AGENT_GATE_MCODE_STRIP_SHIM` 的变量、默认值和只作用于 mcode 子进程的边界。
- [x] mcode session `RUNTIME_SHUTDOWN_FAILED` 的报告记录及待复验说明。
- [x] voiceover Gate `bad_schema`、非法 `str/float` 类型、任务关闭行为及节点降级产物。
- [x] 原报告“已实施处理待补充”“修复后验证待补充”的事实状态。
- [x] A1/A2/A3、B1/B2、C1 全部建议及本计划的采纳/拒绝理由。
- [x] safe-delete 影响面盘点、异常类型边界、状态对账、人工关卡重放、schema 加固、诊断清单等后续建议。
- [x] 原报告关键证据文件索引，并补充不可独立访问的证据边界。

---

## 16. 最终实施顺序与交付物

### 16.1 推荐顺序

```text
阶段 0：冻结事故现场与核对数据库/日志
   ↓
阶段 1：修复草稿临时目录及清理异常（P0-1）
   ↓
阶段 1 回归：草稿发布和 SystemExit 行为
   ↓
阶段 2：修复 runner 并行节点中断状态对账（P0-2）
   ↓
阶段 2 回归：LangGraph 集成 + Monitor 前端 + SSE
   ↓
阶段 3：修复 TTS provider schema（P1-1）
   ↓
阶段 3 回归：全部 provider + Gate fail-closed + TTS adapter
   ↓
阶段 4：全量回归、分提交发布、持续观测
```

### 16.2 预期交付物

| 交付物 | 内容 |
|---|---|
| 草稿发布修复提交 | 直接创建临时目录、异常清理优先级、残留登记、发布回归测试 |
| 并行中断状态修复提交 | runner 活动任务终结协议、前端 interrupted 状态、后端/前端集成测试 |
| TTS schema 修复提交 | provider 类型规范化、enum/range 约束、schema 自动校验和降级测试 |
| 现场复核附件 | 原始日志、事件导出、截图、文件 SHA256 manifest、shim 版本/策略说明（脱敏） |
| 验收报告 | 每个提交对应测试命令、退出码、覆盖用例、遗留问题和回退方式 |

### 16.3 实施完成定义

只有当第10节全部验收项通过、Q-01 至 Q-09 中会影响方案正确性的现场问题得到确认、三个修复各有独立回归证据时，才可以将本故障标记为“修复完成”。

在此之前，正确状态应为：**根因已完成代码级分析；修复方案已重构；实施和修复后回归尚待执行。**

---

## 附录 A：关键源码与测试入口

以下链接以本次审查基准 commit 为准，便于审查者打开同一版本：

- [`draft_ops/draft_publisher.py`](https://github.com/wayyet/auto-video-editor/blob/5a3ef19053988aae58cb74010e3fb29f1bd5c994/draft_ops/draft_publisher.py)
- [`nodes/node_05_generate_draft.py`](https://github.com/wayyet/auto-video-editor/blob/5a3ef19053988aae58cb74010e3fb29f1bd5c994/nodes/node_05_generate_draft.py)
- [`graph.py`](https://github.com/wayyet/auto-video-editor/blob/5a3ef19053988aae58cb74010e3fb29f1bd5c994/graph.py)
- [`agent_gate/cli_client.py`](https://github.com/wayyet/auto-video-editor/blob/5a3ef19053988aae58cb74010e3fb29f1bd5c994/agent_gate/cli_client.py)
- [`monitoring/workflow_runner.py`](https://github.com/wayyet/auto-video-editor/blob/5a3ef19053988aae58cb74010e3fb29f1bd5c994/monitoring/workflow_runner.py)
- [`monitoring/workflow_events.py`](https://github.com/wayyet/auto-video-editor/blob/5a3ef19053988aae58cb74010e3fb29f1bd5c994/monitoring/workflow_events.py)
- [`web/static/workflow_monitor.mjs`](https://github.com/wayyet/auto-video-editor/blob/5a3ef19053988aae58cb74010e3fb29f1bd5c994/web/static/workflow_monitor.mjs)
- [`web/api_workflow.py`](https://github.com/wayyet/auto-video-editor/blob/5a3ef19053988aae58cb74010e3fb29f1bd5c994/web/api_workflow.py)
- [`web/console_service.py`](https://github.com/wayyet/auto-video-editor/blob/5a3ef19053988aae58cb74010e3fb29f1bd5c994/web/console_service.py)
- [`storyline_capabilities/resource/tts_ref.yaml`](https://github.com/wayyet/auto-video-editor/blob/5a3ef19053988aae58cb74010e3fb29f1bd5c994/storyline_capabilities/resource/tts_ref.yaml)
- [`storyline_capabilities/tts_runner.py`](https://github.com/wayyet/auto-video-editor/blob/5a3ef19053988aae58cb74010e3fb29f1bd5c994/storyline_capabilities/tts_runner.py)
- [`storyline_capabilities/generate_voiceover.py`](https://github.com/wayyet/auto-video-editor/blob/5a3ef19053988aae58cb74010e3fb29f1bd5c994/storyline_capabilities/generate_voiceover.py)
- [`agent_gate/tests/test_schema_failclosed.py`](https://github.com/wayyet/auto-video-editor/blob/5a3ef19053988aae58cb74010e3fb29f1bd5c994/agent_gate/tests/test_schema_failclosed.py)
- [`tests/unit/test_jianying_draft_publish.py`](https://github.com/wayyet/auto-video-editor/blob/5a3ef19053988aae58cb74010e3fb29f1bd5c994/tests/unit/test_jianying_draft_publish.py)
- [`tests/unit/monitoring/test_runner_system_exit.py`](https://github.com/wayyet/auto-video-editor/blob/5a3ef19053988aae58cb74010e3fb29f1bd5c994/tests/unit/monitoring/test_runner_system_exit.py)
- [`tests/integration/test_workflow_stream_events.py`](https://github.com/wayyet/auto-video-editor/blob/5a3ef19053988aae58cb74010e3fb29f1bd5c994/tests/integration/test_workflow_stream_events.py)
- [`web/tests/workflow_monitor.test.mjs`](https://github.com/wayyet/auto-video-editor/blob/5a3ef19053988aae58cb74010e3fb29f1bd5c994/web/tests/workflow_monitor.test.mjs)
- [`tests/test_workflow_monitor_frontend.py`](https://github.com/wayyet/auto-video-editor/blob/5a3ef19053988aae58cb74010e3fb29f1bd5c994/tests/test_workflow_monitor_frontend.py)

## 附录 B：原始报告现场证据文件索引

| 文件/数据源 | 原报告用途 | 本次复验状态 |
|---|---|---|
| `outputs/console-3c662ab005e9/agent_gate/status.json` | SystemExit:1 与完整 traceback | 报告提供；原件待确认 |
| `outputs/console-3c662ab005e9/agent_gate/drive_result.json` | outcome、exit_code、answered_tasks、degraded_tasks | 报告提供；原件待确认 |
| `outputs/console-3c662ab005e9/agent_gate/events.jsonl` | Gate task 生命周期与 Worker 失败时序 | 报告提供；原件待确认 |
| `outputs/console-3c662ab005e9/agent_gate/worker.log` | safe-delete 原文、count/threshold/target | 报告提供；原件待确认 |
| `outputs/console-3c662ab005e9/agent_gate/tasks/t_1f2b7f2393ef6be7.task.json` | voiceover 非法 schema | 报告提供；原件待确认 |
| `outputs/console-3c662ab005e9/agent_gate/tasks/t_1f2b7f2393ef6be7.error.json` | `bad_schema` 错误信息 | 报告提供；原件待确认 |
| `outputs/console-3c662ab005e9/agent_gate/agent_sessions/002.err.txt` | mcode 侧 `RUNTIME_SHUTDOWN_FAILED` | 报告提供；原件待确认 |
| `outputs/console-3c662ab005e9/console_run.json` | start/resume 轨迹和两次人工操作 | 报告提供；原件待确认 |
| `outputs/console-3c662ab005e9/drive.log` | 两次 ask_human 原因与平台预检 | 报告提供；原件待确认 |
| `outputs/console-3c662ab005e9/assembly/report.md` | QC、timeline、final_plan SHA、draft SHA 回写状态 | 报告提供；原件待确认 |
| `outputs/console-3c662ab005e9/storyline/search_web_topic_en.json` | 搜索产物已生成 | 报告提供；原件待确认 |
| `outputs/console-3c662ab005e9/storyline/script_template_plan.json` | 模板推荐产物已生成 | 报告提供；原件待确认 |
| `outputs/console-3c662ab005e9/storyline/voiceover.json` | 默认参数回退及配音产物 | 报告提供；原件待确认 |
| PostgreSQL `video_workflow.workflow_run_events` | 节点级事件时序及终态缺失 | 报告 SQL 结果；需重新导出 |
| PostgreSQL `workflow_runs` | thread 查询 0 rows | 含义待确认 |
| Workflow Monitor 截图（2 张） | 统计和节点状态展示 | 报告提及；图片原件待确认 |

---

**文档结束。**
