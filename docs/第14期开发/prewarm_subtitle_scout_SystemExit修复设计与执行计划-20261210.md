# `prewarm_subtitle_scout` 节点 `SystemExit` 故障修复设计与执行计划

> 文档类型：故障复核、设计修订与分阶段修复计划  
> 编制日期：2026-12-10（Asia/Singapore）  
> 状态：**待执行；本文只完成文档与源码审查，不代表代码已修改或测试已通过**  
> 目标仓库：`https://github.com/wayyet/auto-video-editor`  
> 目标分支：`main`  
> 本次源码核对基线：`715935efb30040bbaadf070d5b660e453a756573`  
> 原始故障分析：`docs/第14期开发/prewarm_subtitle_scout节点SystemExit失败分析-20261210.md`

---

## 0. 执行摘要

### 0.1 最终判断

本次故障最有力的解释是：`subtitle_scout` 在复用的帧缓存目录中主动执行陈旧 JPG 清理；WorkBuddy 注入的批量删除守卫拒绝其中一次删除，并以 `SystemExit(1)` 终止当前 Python 调用。由于项目使用 `except Exception` 做降级，`SystemExit` 逃出字幕侦察辅助函数及预热节点，最终使 LangGraph 执行中断。

**根因判断可信度：高，但不是所有外部守卫细节均已由仓库源码独立验证。** 仓库源码确认了删除触发点、异常捕获边界、固定产物路径、图依赖及 runner 的异常处理方式；WorkBuddy shim 的实际实现、当时进程环境变量值和 guard 状态文件来自原始事故文档所附运行证据，本次无法从项目仓库重新读取这些外部文件。

### 0.2 修复总原则

1. **从源头消除不必要的删除**：帧缓存不再通过 `Path.unlink()` 清空；每次 scout 使用独立工作目录和报告路径。
2. **恢复可选能力的 fail-open 契约**：字幕侦察失败只能降级为默认样式，不得中止工作流；只在字幕侦察边界窄范围处理 `SystemExit`，不使用宽泛 `except BaseException`。
3. **保障运行级异常可观测**：runner 对未被节点消化的 `SystemExit` 也发布 `run.failed`，然后继续向上抛出，不能静默吞掉进程退出信号。
4. **保留图依赖语义**：预热返回成功但报告为空，仍应允许 `storyline_group_clips` 继续；后续 `node_08_add_subtitles` 可以按既有契约回退默认样式。
5. **不以关闭安全守卫作为永久修复**：不默认关闭批量删除确认，不盲目提高阈值，不整体清空 `PYTHONPATH` 或 `NODE_OPTIONS`。
6. **用故障注入测试锁定回归**：覆盖 `SystemExit`、普通异常、预热跳过、node_08 现场重试、runner 运行级失败事件以及并发目录隔离。

### 0.3 优先级总览

| 优先级 | 问题 | 必须交付 | 主要影响范围 |
|---|---|---|---|
| P0 | 删除守卫触发 `SystemExit`，可选 scout 故障升级为工作流故障 | 删除陈旧文件清理；隔离每轮产物；scout 边界安全降级 | `subtitle_scout`、预热节点、node_08、storyline 主链 |
| P0 | `SystemExit` 绕过 runner 的 `except Exception`，运行级失败事件可能缺失 | runner 显式处理 `SystemExit`：上报 `run.failed` 后重新抛出 | 工作流事件、Worker 进程、Console 运行状态 |
| P1 | 固定帧目录和固定报告名导致跨运行/并发覆盖 | 唯一化 `frames_dir`、`output_json`；补并发回归测试 | 同名视频、重复运行、并行 workflow |
| P1 | WorkBuddy 注入环境和删除预算作用范围未充分确认 | 关联 `tool_call_id`、进程树环境和 guard state；评估安全隔离 | `start_production.ps1`、WorkBuddy、MCode 子进程 |
| P2 | 故障事件缺少可诊断上下文 | 结构化错误分类、脱敏诊断信息、日志关联 ID | 监控 UI、事件表、worker.log |
| P2 | 当前测试未覆盖真实异常类型与图级行为 | 单元、图集成、runner 事件和实际线程验收 | 自动化测试及生产验收 |

---

## 1. 审查范围、版本与证据等级

### 1.1 审查基线

| 项目 | 值 |
|---|---|
| 仓库 | `wayyet/auto-video-editor` |
| 分支 | `main` |
| 核对提交 | `715935efb30040bbaadf070d5b660e453a756573` |
| 提交时间 | `2026-12-09T16:44:18Z`（新加坡时间 2026-12-10 00:44:18） |
| 原分析文档 Blob SHA | `d51e200e8bf98ae45fbd8da76bbadda9fcd1abae` |
| Python 最低版本 | `>=3.10`（`pyproject.toml`） |
| 测试框架 | pytest；测试依赖定义在 `[project.optional-dependencies].test` |

本计划引用的 GitHub 源码均固定到上述提交，避免 `main` 后续变化导致行号与实现漂移。执行前应重新确认当前工作区 HEAD；若代码已变化，应先做差异复核，再按新基线调整本计划。

### 1.2 证据等级

| 等级 | 含义 | 本次材料 |
|---|---|---|
| A：仓库源码已核对 | 在固定提交中可直接确认 | 删除循环、异常捕获、graph fan-in、runner 异常处理、测试缺口、固定路径 |
| B：原文提供的运行证据 | 原始故障文档记录了日志/状态，但本次无法访问原始运行目录重新验证 | `worker.log`、checkpoint 事件、guard `state.json`、进程环境、残留帧、agent_gate 状态 |
| C：基于 A/B 的推断 | 机制合理且与证据吻合，但需要在目标运行环境复核 | 每个服务进程树共享同一删除预算、长驻服务周期性达到阈值、MCode 同秒故障与 scout 故障的直接因果 |

**边界说明：** WorkBuddy 5.12.3 的 `sitecustomize.py`、`safe-delete-bulk-guard.py`、Node shim 属于项目仓库之外的运行环境。本次没有读取其实际安装文件，因此原文引用的行号、`CODEBUDDY_SAFE_DELETE_BULK_APPROVAL_ENABLED=0` 语义及计数实现，均需在执行前以目标机器安装版本重新核对，不能把它们当作已由本次仓库审查独立证明的事实。

### 1.3 本次核对的关键源码

| 文件 | 相关位置 | 核对结果 |
|---|---|---|
| `video_edit_capabilities/subtitle_scout.py` | 79–82、84–100、119–122 | 默认使用固定帧目录；先清理所有 JPG；之后按本轮 `frames` 列表抽帧并构建图像；报告默认写入固定 `out/subtitle_scout.json` |
| `nodes/node_08_add_subtitles.py` | 884–901、950–956 | `_run_subtitle_scout()` 只捕获 `Exception`；state 报告为空时会再次现场执行 scout |
| `nodes/prewarm_subtitle_scout.py` | 全文件 | 预热节点只捕获 `Exception`；失败返回 `subtitle_scout_report=None` 和 skipped 状态 |
| `graph.py` | 727–739 | `split_shots` 并行触发理解分支和预热分支；`filter_clips` 与预热节点以列表边汇入 `group_clips` |
| `monitoring/workflow_runner.py` | 599–623 | `graph.astream()` 外层只捕获 `Exception`，捕获后发 `run.failed` 并原样抛出；`SystemExit` 不进入该处理分支 |
| `assembly_capabilities/run_context.py` | 全文件 | 工作目录基于 `Path.cwd()`；`.video_agent` 与 `out` 均在项目目录下，`resolve()` 把相对路径解析到项目根 |
| `state.py` | 203 附近 | `subtitle_scout_report` 是可选 state 字段 |
| `config.py` | 881–885 | `SUBTITLE_SCOUT_PREWARM_ENABLED` 默认启用；注释说明关闭时只是跳过预热，node_08 会现场侦察 |
| `tests/unit/test_prewarm_subtitle_scout.py` | 全文件 | 覆盖开关关闭、缺路径、成功、`RuntimeError` 降级、旧报告清空；未覆盖 `SystemExit` |
| `tests/unit/test_node_08_add_subtitles.py` | 130–226、1082–1121 | 覆盖普通异常回退、预热报告优先、报告缺失时现场 scout；未覆盖 `SystemExit` |
| `tests/unit/video_edit_capabilities/test_subtitle.py` | 69–103 | 覆盖 scout 缺输入、缺 ffmpeg、视频不存在、正常抽帧；未覆盖清理守卫或并发产物隔离 |

---

## 2. 原始事故事实与因果复核

### 2.1 事故标识与时间线

以下数据来自原始分析文档，属于 B 级运行证据。

| 项目 | 原文记录 |
|---|---|
| 故障线程 | `console-455b2c17f0e8` |
| run_id | `run-bbd95dd3e82c` |
| agent_gate drive | `agent_gate` drive |
| 线程创建时间 | `2026-12-09 16:30:06Z` |
| 故障节点 | `prewarm_subtitle_scout` |
| 节点属性 | `kind=task`、`group=storyline_understand`、`modes=auto` |
| 上游节点 | `storyline_split_shots`，原文记录已于 `16:30:20.432Z` succeeded |
| 本节点 started | `16:30:20.446Z` |
| 本节点 failed | workflow event id `16366` |
| 失败时长 | `2987 ms` |
| 失败类型 | `SystemExit` |
| 失败消息 | `1` |
| 原始 payload | `{"error":{"type":"SystemExit","message":"1"},"duration_ms":2987}` |
| 时间换算 | 上述 UTC 时间加 8 小时即新加坡时间 `2026-12-10 00:30` 左右 |

### 2.2 原文提供的运行证据

| 证据 | 原文记录 | 支持的判断 | 本次复核限制 |
|---|---|---|---|
| E1 `worker.log` | `SAFE_DELETE_BULK_CONFIRM_REQUIRED`；`count=50`、`threshold=50`、`scope=turn`；目标包含 `.video_agent\subtitle_scout\0001\f002.jpg` | 删除守卫拒绝了针对采样帧的操作 | 未重新读取事故机器的原始日志 |
| E2 checkpoint | `node.started` 后约 2.99 秒记录 `node.failed`，错误为 `SystemExit: 1` | 本节点异常类型和持续时间 | 没有完整 traceback |
| E3 guard state | 原文称两个 `tool_call_id` 的计数均为 49，存在 `confirmRequired` signal | 删除计数已接近阈值 | 必须将事故进程实际 `CODEBUDDY_TOOL_CALL_ID` 与 state 文件中的键对应，才能证明具体计数归属 |
| E4 帧目录残留 | `f002.jpg`–`f011.jpg` 与 `overview.jpg` 共 11 项；缺少 `f000`、`f001`、`caption_band.jpg` | 与先删前几个旧文件、后续某次删除被拒的时序吻合 | 残留列表本身不等于完整文件操作审计 |
| E5 进程环境 | `PYTHONPATH` 指向 WorkBuddy shim；同时存在 `CODEBUDDY_SAFE_DELETE_BULK_STATE_DIR`、`CODEBUDDY_TOOL_CALL_ID`、`CODEBUDDY_SAFE_DELETE_BULK_THRESHOLD=50` | Python 进程受外部 shim 注入影响 | 需记录实际环境值与 state 文件对应关系；敏感路径应脱敏 |
| E6 shim 源码 | 原文指向 `sitecustomize.py` 对 `os.unlink` / `Path.unlink` 的包装，并在拒绝时 `raise SystemExit(1)` | 解释 `SystemExit` 的产生机制 | shim 位于仓库外，本次未独立读取安装源码 |
| E7 guard 规则 | 原文引用 `total < threshold` 可放行，否则 `confirmRequired` | 解释 `count=50` 时拒绝的机制 | 需按目标机器实际安装版本复核 |
| E8 同秒旁证 | 原文记录同一时间附近 MCode `migration.lock.reclaim` 被拒，并出现 `RUNTIME_SHUTDOWN_FAILED` | 说明删除守卫可能影响同一运行环境中的其他子进程 | 与 scout 失败是否属于同一个计数键/同一直接因果，尚需 PID 与 `tool_call_id` 关联证明 |

原文还记录了 2026-12-10 00:08–00:24 左右另一次启动失败，日志出现 `SAFE_DELETE_BULK_CONFIRM_REQUIRED`、`count=54`、`threshold=50`，目标为剪映草稿 `.snapshots` GC。该信息支持“同类删除守卫冲突并非只发生在本节点”的判断，但不能据此推定所有删除操作都会周期性失败。

### 2.3 源码确认的直接触发点

当前基线 `video_edit_capabilities/subtitle_scout.py` 的核心路径：

```python
work_dir = ctx.resolve(
    args.get("frames_dir") or f".video_agent/subtitle_scout/{video_path.stem}"
)
work_dir.mkdir(parents=True, exist_ok=True)
for stale in work_dir.glob("*.jpg"):
    stale.unlink()

frames: list[tuple[float, Path]] = []
for idx, ts in enumerate(timestamps):
    frame_path = work_dir / f"f{idx:03d}.jpg"
    error = run_ffmpeg([
        "ffmpeg", "-y", "-v", "error", "-ss", f"{ts:.3f}", "-i", str(video_path),
        "-frames:v", "1", "-q:v", "3", str(frame_path),
    ])
```

复核结论：

- `work_dir` 默认按 `video_path.stem` 命名；同名视频、重复任务会命中同一目录。
- 进入抽帧之前无条件枚举并删除该目录下所有 JPG，是本次 guard 目标路径的直接代码对应点。
- 每张当前帧使用 `ffmpeg -y` 写入；本轮生成的帧通过 `frames` 列表显式传给 `build_scout_images()`，不是通过再次 glob 目录来收集。因此，**移除旧帧清理循环不会令旧的高编号 JPG 自动进入本轮样本列表**。
- 目录中的历史 JPG 可能残留并占用磁盘；这应通过隔离工作目录和独立维护策略解决，不应在每次节点运行时先删除。
- 报告默认写入 `out/subtitle_scout.json`，同样存在多个任务覆盖同一文件的风险。

### 2.4 异常如何逃逸

当前代码的异常边界：

```python
# nodes/node_08_add_subtitles.py
try:
    ctx = RunContext()
    result = subtitle_scout({"video_path": video_path}, ctx=ctx)
except Exception:
    return None
```

```python
# nodes/prewarm_subtitle_scout.py
try:
    from nodes import node_08_add_subtitles as node_08
    report = node_08._run_subtitle_scout(state.get("video_input_path", ""))
except Exception:
    report = None
```

`SystemExit`、`KeyboardInterrupt`、`GeneratorExit` 都不属于普通 `Exception`。所以两个 `except Exception` 都不会捕获 `SystemExit(1)`。

**重要补充：** node_08 在预热报告缺失时会执行：

```python
scout_report = state.get("subtitle_scout_report")
if scout_report is None:
    scout_report = _run_subtitle_scout(state.get("video_input_path", ""))
```

这意味着预热阶段失败并返回 `None` 后，node_08 后面仍可能再次调用相同 scout。当前 `_run_subtitle_scout()` 必须具备统一降级能力，否则只在预热节点外围增加异常捕获仍不够。

### 2.5 图依赖与实际失败语义修正

当前图边：

```python
g.add_edge("storyline_load_media", "storyline_split_shots")
g.add_edge("storyline_split_shots", "storyline_understand_clips")
g.add_edge("storyline_split_shots", "prewarm_subtitle_scout")
g.add_edge("storyline_understand_clips", "storyline_filter_clips")
g.add_edge(
    ["storyline_filter_clips", "prewarm_subtitle_scout"],
    "storyline_group_clips",
)
```

列表边构成多源汇合条件：`storyline_filter_clips` 与 `prewarm_subtitle_scout` 均正常完成后，`storyline_group_clips` 才能被触发。

但原文的“屏障永不满足，所以一直卡在等待”并非完整描述。项目 `monitoring/workflow_runner.py` 的执行契约是：

- 从 `graph.astream()` 消费任务事件；
- 对流内 task end error 发布 `node.failed`；
- 图执行异常由外层 `except Exception` 发布 `run.failed` 后重新抛出。

`SystemExit` 不进入 `except Exception` 分支。因此更准确的行为是：**节点执行发生未捕获的 `SystemExit`，图执行无法正常走到该汇合节点及后续主链；runner 的普通异常上报路径也可能被绕过。** 若 worker 进程因此退出，而上层状态收尾没有执行，Console 便可能显示陈旧的 `running` / `starting` 状态。

原文记录 `agent_gate/status.json` 仍为 running、`console_run.json` 停在 starting、没有 `run.failed` / `run.completed`。这与 runner 的异常处理缺口吻合，但最终是否更新 `workflow_runs` 台账，还需连同 `agent_gate` worker 的进程退出收尾逻辑一起验证，不能仅凭 `workflow_runner.py` 一处推断所有状态存储都会如何变化。

### 2.6 影响范围

| 层面 | 影响 | 定性 |
|---|---|---|
| `subtitle_scout` | 清理陈旧帧时可能被外部守卫拒绝；本轮报告无法正常产出 | 直接影响 |
| 预热节点 | `SystemExit` 绕过 `except Exception`，节点异常结束 | 直接影响 |
| `storyline_group_clips` | 依赖预热节点与 filter 两个上游均完成；异常会阻止正常汇合 | 直接影响 |
| storyline 后续链 | group 之后的模板推荐、检索、脚本、时间线和草稿构建无法按正常路径继续 | 级联影响 |
| node_08 | 预热报告为空时会现场重试 scout；若同一故障仍存在，会再次触发 | 直接影响 |
| 运行监控 | runner 的 `run.failed` 发布可能被 `SystemExit` 绕过，状态可能残留 | 高风险影响，需与 worker 收尾流程联合验证 |
| MCode / 其他 Node 子进程 | 原文记录同秒批量删除守卫拒绝 MCode 锁回收 | 旁路风险，直接因果待核 |
| API、PostgreSQL、7860 监听服务 | 原文称服务本体和数据库正常，异常集中在工作流执行层 | 原始现场结论；本次未连接事故机器验证 |

**业务语义说明：** `subtitle_scout_report` 是字幕排版建议产物，不是视频切片或 storyline 生成脚本的业务输入。代码契约明确 scout 失败应回退默认字幕样式、不阻塞主链。因此把此节点作为 `storyline_group_clips` 的硬成功依赖，在架构上过度耦合了非关键预热能力。

---

## 3. 原始文档问题清单与修订意见

| 编号 | 优先级 | 原文问题 | 影响 | 修订后的方案 |
|---|---|---|---|---|
| R-01 | P0 | 将 `SystemExit` 视为一般异常兜底即可处理，未充分区分 `Exception` / `BaseException` | 修复代码仍可能漏接本次故障，或误吞进程控制信号 | 在 scout 可选能力边界显式处理 `SystemExit`；禁止宽泛捕获 `BaseException`；保留 `KeyboardInterrupt` / `GeneratorExit` 传播 |
| R-02 | P0 | 没有把 node_08 的现场重试路径作为独立验收对象 | 预热降级后 node_08 可能再次触发同一删除故障 | 把 `_run_subtitle_scout()` 作为两个调用入口共用的唯一降级边界，并增加 node_08 无预热报告时的 `SystemExit` 测试 |
| R-03 | P0 | 推荐关闭 `CODEBUDDY_SAFE_DELETE_BULK_APPROVAL_ENABLED` 或把 threshold 提高到 100000 作为环境修复 | 可能弱化批量删除保护；阈值增大只推迟触发，未解决计数范围与生命周期错配 | 不作为常态方案；优先消除无必要删除并隔离进程产物。环境隔离仅作为经批准的临时应急措施 |
| R-04 | P0 | 建议剥离整个 `PYTHONPATH` 和 `NODE_OPTIONS` | 可能同时移除其他必要 Python 模块路径、Node 启动参数或安全策略，导致新的启动故障 | 不整体清空；若经批准做 shim 隔离，只精确移除对应 shim 项，保留其他路径和参数，并记录恢复值 |
| R-05 | P0 | 将“列表屏障不满足”直接描述为“永久卡住” | 混淆图调度、图异常传播和运行状态残留 | 按当前 runner 契约描述为图执行中止；补 `SystemExit → run.failed` 和 Worker 终态验证 |
| R-06 | P1 | 只关注 stale JPG 删除，没有充分处理固定 `frames_dir` 与固定 `output_json` | 同名素材、重跑、并发 workflow 可能互相覆盖帧和 JSON 报告 | 每次调用生成唯一工作目录和唯一报告路径；增加同名/并发测试 |
| R-07 | P1 | “长驻服务越久越容易撞线、属于必现周期性故障”表述过强 | 未证明事故进程的 `CODEBUDDY_TOOL_CALL_ID` 与 state.json 中计数键精确对应，也未证明服务进程生命周期和 guard scope 完全一致 | 降级为“在同一 guard 计数作用域持续累积时会重复触发”；补充实际 ID 对账 |
| R-08 | P1 | E3 的两个 `tool_call_id` 计数与 E1 的 `count=50` 未提供完整关联 | 删除计数来源不够闭环 | 记录事故进程的调用 ID（脱敏/哈希）、state key、当前 count、threshold、signal 文件名及时间戳 |
| R-09 | P1 | 同秒 MCode `migration.lock.reclaim` 失败被列入影响链，但直接关系未证明 | 可能把并发旁路现象误写成 scout 故障的必然后果 | 将其列为相关风险；通过 PID、tool_call_id、进程树和 guard signal 关联后再提升为因果结论 |
| R-10 | P1 | 把“`node.failed` payload 只有 type/message”与“应该塞入完整 traceback”直接关联 | 完整 traceback 可能包含绝对路径、用户目录或其他敏感上下文；事件 payload 可能被 UI / API 广泛暴露 | 事件中放错误分类、异常类型、节点、阶段、守卫 marker 摘要；完整 traceback 留在受控 worker log，写入前脱敏 |
| R-11 | P1 | 验收要求 `prewarm_subtitle_scout_done`，没有把可接受的 `skipped` 降级路径纳入标准 | 视频缺少 ffmpeg、输入路径缺失等合法降级场景会被误判为失败 | 验收核心应是节点正常完成且主链继续；`done` 或带明确原因的 `skipped` 均可接受 |
| R-12 | P1 | `SUBTITLE_SCOUT_PREWARM_ENABLED=false` 容易被误解为整个 scout 功能关闭 | config 注释明确：它只跳过预热，node_08 仍会现场侦察 | 文档明确此开关不是全局停用开关；不得将它作为本次故障的完整绕过方案 |
| R-13 | P2 | 运行证据、推断和源码证据没有分级 | 读者容易把外部 shim 行为、运行现场状态和仓库代码事实混为一谈 | 统一使用 A/B/C 证据等级；外部运行环境证据需保存原始日志和哈希 |
| R-14 | P2 | 测试方案只列单个 `Path.unlink` mock，未覆盖 runner 和 graph 整体行为 | 可能单测通过但工作流仍出现假运行状态或图节点无法继续 | 增加 helper、prewarm、node_08、runner、graph 五层测试及运行线程验收 |

---

## 4. 目标设计

### 4.1 目标调用链

```mermaid
flowchart TD
    A[storyline_split_shots] --> B[prewarm_subtitle_scout]
    B --> C{字幕侦察成功?}
    C -->|成功| D[写入 subtitle_scout_report]
    C -->|普通异常 / SystemExit / 无输入| E[记录降级原因并返回 None]
    D --> F[节点正常结束]
    E --> F
    G[storyline_understand_clips] --> H[storyline_filter_clips]
    F --> I{两个上游均正常结束?}
    H --> I
    I --> J[storyline_group_clips]
    K[node_08_add_subtitles] --> L{state 是否已有报告?}
    L -->|有| M[直接消费预热报告]
    L -->|无| N[现场调用同一安全 scout helper]
    N --> O{scout 返回报告?}
    O -->|是| P[按现有逻辑换算建议]
    O -->|否| Q[采用 _JIANYING_DEFAULT_STYLE]
    M --> P
    Q --> R[node_08 主职责继续]
    P --> R
```

### 4.2 关键设计约束

| 编号 | 约束 | 验收含义 |
|---|---|---|
| D-01 | Scout 是可选的排版分析能力，不是切片、分组或脚本生成的硬业务前提 | scout 失败不导致图失败 |
| D-02 | 工作流节点不得为幂等而删除上一次运行的共享缓存 | 帧产物按调用隔离；不在执行路径内清理共享目录 |
| D-03 | 同一 helper 统一处理预热和现场 scout 的失败语义 | 不存在一个入口 fail-open、另一个入口仍抛 `SystemExit` 的情况 |
| D-04 | `SystemExit` 处理必须局部且有明确理由 | 只在可选 scout 边界处理；不使用 `except BaseException` 吞掉所有控制信号 |
| D-05 | runner 对逃逸到图层的 `SystemExit` 必须发布运行级失败事件 | `run.failed` 可观察，之后仍保留非零退出行为 |
| D-06 | 报告和图像路径不跨 workflow 共享 | 并发任务互不覆盖 |
| D-07 | 既有 state 字段和降级语义保持兼容 | 不新增必填 state 字段；旧 checkpoint 缺字段仍能执行 |
| D-08 | 不改变 node_08 的字幕业务实现和剪映草稿写入职责 | 本修复不扩大字幕功能范围、不改写草稿构造逻辑 |
| D-09 | 运行事件只存必要且脱敏的信息 | 不将完整环境变量、令牌或无约束绝对路径放入数据库事件 |

### 4.3 推荐实现决策

#### A. 移除删除循环，而不是提高删除阈值

推荐直接删除：

```python
for stale in work_dir.glob("*.jpg"):
    stale.unlink()
```

理由：

- 当前代码只把本轮成功抽取的 `frames` 交给 `build_scout_images()`；没有必要在调用前遍历目录清空所有 JPG。
- `ffmpeg -y` 会覆盖本轮会使用的同名 `f000.jpg`、`f001.jpg` 等文件。
- 上一轮多出的高编号文件不会进入本轮 `frames` 列表。
- 删除动作是当前已定位的 guard 触发点；移除比试图修改外部守卫阈值更小、更可控。

如果后续证明确实有目录清理需求，应将清理设计为独立维护任务，限定目录、保留窗口、并发锁和可恢复策略；不要把它放回每次 scout 的同步执行路径。

#### B. 使用唯一工作目录和唯一报告路径

推荐目录结构示例：

```text
.video_agent/
  subtitle_scout/
    <video_stem>/
      <invocation_id>/
        f000.jpg
        f001.jpg
        overview.jpg
        caption_band.jpg

out/
  subtitle_scout/
    <invocation_id>.json
```

实现要求：

1. `invocation_id` 在一次 `_run_subtitle_scout()` 调用开始时生成；可以使用 `uuid.uuid4().hex`，或使用已经可靠传入且唯一的 workflow/run 标识。
2. 不得只使用 `video_path.stem` 作为目录唯一键。
3. `_run_subtitle_scout()` 应支持明确传入 `frames_dir` 和 `output_json`，再把两个参数传到 `subtitle_scout()`。
4. 报告中的 `images.overview`、`images.caption_band` 和 `ToolResult.artifacts` 应指向本轮目录。
5. 不要在本次修复中对旧目录进行自动 `rmtree`；磁盘保留策略另行审计。
6. 若项目需要让同一 workflow 重试复用同一产物，优先用明确的 `thread_id/run_id/attempt` 组成路径；若暂时无法获得这些标识，则使用每次调用唯一 ID，避免碰撞优先于复用。

#### C. 在 scout 边界窄范围处理 `SystemExit`

推荐把 `_run_subtitle_scout()` 作为统一安全边界：

- `except Exception`：保持当前普通异常降级行为。
- `except SystemExit as exc`：只针对这个可选 scout 调用记录诊断并返回 `None`，不得把退出信号传播到整个工作流。
- 不捕获 `KeyboardInterrupt` 或 `GeneratorExit`。
- 不要使用下面这种写法：

```python
except BaseException as exc:
    if isinstance(exc, (KeyboardInterrupt, GeneratorExit, SystemExit)) is False:
        raise
    # 不可这样把 KeyboardInterrupt / GeneratorExit / SystemExit 全部吞掉
```

如果能从真实 shim 中稳定读取并验证 guard marker，可进一步把 `SystemExit` 分类为 `safe_delete_guard_blocked`；如果无法稳定拿到 marker，不应伪造精确分类，应记录 `SystemExit` 类型、退出码和 scout 阶段，并按可选能力失败降级。

**边界原则：** 这里处理 `SystemExit` 是因为被调用操作明确是可选、可安全回退的图像侦察；不代表允许在全项目通用异常处理中吞掉 `SystemExit`。

#### D. runner 对 `SystemExit` 上报但不吞掉

在 `monitoring/workflow_runner.py` 的 `graph.astream()` 异常边界增加单独分支：

```python
except SystemExit as exc:
    emit(
        EVENT_RUN_FAILED,
        payload={
            "error": sanitize_exception(exc),
            "reason": "graph execution raised SystemExit",
        },
    )
    raise
except Exception as exc:
    emit(
        EVENT_RUN_FAILED,
        payload={
            "error": sanitize_exception(exc),
            "reason": "graph execution raised",
        },
    )
    raise
```

这段仅表达设计意图，实际修改时应复用项目现有的事件常量、payload schema 和异常脱敏函数，不要重复定义事件名称或绕过 `emit()`。

验收要点：

- `SystemExit` 仍然向上抛出，保持异常退出语义；
- 在退出前先尽力发布 `run.failed`；
- 事件落库失败时按现有 runner 降级规则记录日志，不得因为事件上报异常覆盖原始退出原因；
- 还要检查 `agent_gate` worker 的 finally / 子进程退出收尾逻辑，确认工作流台账和 `agent_gate/status.json` 不会永久停留在 running。runner 事件并不自动等价于所有运行状态表都已更新。

---

## 5. 分阶段执行计划

### 阶段 0：执行前基线确认与现场保护

**目标：** 确认代码版本、当前任务状态和事故现场；不破坏已有日志、帧缓存或回收站证据。

执行步骤：

1. 确认工作区和分支：

```powershell
git status --short
git branch --show-current
git rev-parse HEAD
git diff --stat
```

2. 若有未提交变更，逐项确认归属；不得直接 `git reset --hard` 或覆盖用户工作区。
3. 保存原始事故日志及其哈希：`worker.log`、`events.jsonl`、`status.json`、checkpoint 事件、guard state / signal 文件。敏感 token 与个人路径应脱敏，但原始证据应在受控位置保留。
4. 核对事故 Python / Node 进程实际继承的环境变量：
   - `PYTHONPATH` 中 shim 路径；
   - `NODE_OPTIONS` 中 `--require` 项；
   - `CODEBUDDY_SAFE_DELETE_BULK_GUARD`；
   - `CODEBUDDY_SAFE_DELETE_BULK_STATE_DIR`；
   - `CODEBUDDY_TOOL_CALL_ID`；
   - `CODEBUDDY_SAFE_DELETE_BULK_THRESHOLD`；
   - 与审批开关有关的变量。
5. 用实际 `CODEBUDDY_TOOL_CALL_ID` 对应 guard `state.json` 的 key；对照 count、threshold、signal 时间和拒绝目标。
6. 若要验证 WorkBuddy shim 的代码行为，先读取当前安装版本的源码并记录版本、文件路径、SHA256 和相关行；不得用其他机器或其他版本的 shim 代替。
7. 保留 `.video_agent/subtitle_scout`、`out/subtitle_scout.json`、MCode 锁文件以及回收站项目；**不得为了重跑而先手工清目录或清空回收站**。

阶段 0 完成条件：

- [ ] Git 基线和工作区状态已记录。
- [ ] 原始运行证据已备份并脱敏。
- [ ] guard 实际计数键与当前进程环境已对账，或明确记录“尚无法对应”。
- [ ] 当前仍存活的 worker / mcode 进程已核查，不对未确认的活进程锁文件做删除。

### 阶段 1：消除 scout 内部不必要的删除

**涉及文件：**

- `video_edit_capabilities/subtitle_scout.py`
- `nodes/node_08_add_subtitles.py`
- 对应单元测试

执行步骤：

1. 在 `_run_subtitle_scout()` 中创建本次调用唯一的 invocation ID。
2. 根据 `video_path.stem` 和 invocation ID 生成独立 `frames_dir`。
3. 在独立目录下创建本轮报告 JSON 路径。
4. 将 `frames_dir` 与 `output_json` 作为参数传入 `subtitle_scout()`。
5. 删除遍历 `work_dir.glob("*.jpg")` 并逐个 `unlink()` 的逻辑。
6. 保留 `mkdir(parents=True, exist_ok=True)`；不得在此处增加对父目录或历史目录的递归删除。
7. 检查 `build_scout_images()` 是否仅处理本轮 `frames`，维持其现有数据流；若实现中存在依赖整个目录 glob 的隐藏路径，应先改成显式输入列表，再移除清理。
8. 确认 `ToolResult.data`、`artifacts` 和 `image_paths` 均指向本轮结果，报告 schema 不发生无关变化。
9. 为相同 stem 的两个源文件、相同视频的两次运行、两个并发调用增加目录隔离测试。

阶段 1 完成条件：

- [ ] scout 正常执行路径不再调用 `Path.unlink()` 清理旧帧。
- [ ] 不同 invocation 的帧图像目录互不相同。
- [ ] 不同 invocation 的 JSON 报告路径互不相同。
- [ ] 本轮报告只包含本轮采样帧，不读取其他 invocation 的 JPG。
- [ ] 原有报告字段和 `ToolResult` 返回契约保持兼容。

### 阶段 2：修复可选 scout 的异常降级

**涉及文件：**

- `nodes/node_08_add_subtitles.py`
- `nodes/prewarm_subtitle_scout.py`
- `tests/unit/test_prewarm_subtitle_scout.py`
- `tests/unit/test_node_08_add_subtitles.py`

执行步骤：

1. 在 `_run_subtitle_scout()` 的实际 `subtitle_scout()` 调用边界增加窄范围的 `except SystemExit`。
2. 捕获后返回 `None`，使调用方按 `_JIANYING_DEFAULT_STYLE` 继续；记录错误类型、退出码、阶段和可用的 guard marker 摘要。
3. 保留 `except Exception` 的普通异常降级逻辑；不要把它改成宽泛 `BaseException`。
4. 预热节点保留普通 `Exception` fail-open；可增加显式 `except SystemExit` 作为节点级保护，主要覆盖导入/封装边界的异常，但应避免重复记录同一错误。
5. 统一 status 语义：
   - 成功：`prewarm_subtitle_scout_done`；
   - 未启用或无视频输入：`prewarm_subtitle_scout_skipped`；
   - scout 普通异常或 `SystemExit` 降级：`prewarm_subtitle_scout_skipped`，并在可用的诊断通道写明原因。
6. node_08 在 state 没有预热报告时仍允许现场 scout，但该现场调用必须复用同一 `_run_subtitle_scout()` 安全边界。
7. 保持 `SUBTITLE_SCOUT_PREWARM_ENABLED=false` 的既有定义：它只跳过预热，node_08 仍会现场侦察。不要擅自把这个开关改成全链路禁用开关。
8. 检查 status_log / error_log reducer 行为，避免把高基数、含绝对路径的异常字符串无限追加到 state；建议错误类别固定化，细节写 worker log。

阶段 2 完成条件：

- [ ] 普通 `RuntimeError` 降级测试继续通过。
- [ ] `SystemExit(1)` 不会从 scout helper 逃逸。
- [ ] 预热节点在 helper 返回 `None` 时仍正常完成。
- [ ] node_08 现场重试遇到 `SystemExit` 时仍按默认样式继续。
- [ ] `KeyboardInterrupt` / `GeneratorExit` 未被宽泛吞掉。
- [ ] 成功报告仍优先复用，不会在 node_08 重复执行 scout。

### 阶段 3：补齐 workflow runner 的运行级失败事件

**涉及文件：**

- `monitoring/workflow_runner.py`
- 对应 `tests/unit/monitoring/` 测试
- 必要时 `agent_gate/runner.py` 及其 worker 状态收尾测试

执行步骤：

1. 在 `graph.astream()` 的外围异常处理处为 `SystemExit` 增加独立分支。
2. 在重新抛出之前发布 `EVENT_RUN_FAILED`；使用现有 `sanitize_exception()` 与事件存储接口。
3. 不吞掉 `SystemExit`，保留原始非零退出语义。
4. 确保事件写入异常不会覆盖原始 `SystemExit`；遵守当前 `emit()` 的降级模式。
5. 构造一个 fake graph，其 `astream()` 在开始运行后抛出 `SystemExit(1)`；验证事件序列包含 `run.started` 和 `run.failed`，并验证调用方仍收到 `SystemExit`。
6. 检查 `agent_gate` worker：当 Python 子进程以非零退出码结束时，是否一定执行状态收尾、写入最终退出码和错误原因；不得只修 runner 事件而遗漏外层 `status.json` / `console_run.json` 状态。
7. 对普通 `Exception` 路径做回归，确保原有 `run.failed` 语义不变。

阶段 3 完成条件：

- [ ] 普通异常仍产生 `run.failed` 并继续向上抛出。
- [ ] `SystemExit` 也能先产生 `run.failed`，再向上抛出。
- [ ] worker 非零退出后运行状态最终进入明确终态，不残留永久 `running`。
- [ ] 事件 payload 不包含未经脱敏的完整环境变量或密钥。

### 阶段 4：排查其他删除调用点与安全守卫边界

**涉及范围：**

- `draft_ops/atomic_writer.py` 中 `SNAPSHOT_KEEP` / 快照 GC
- 剪映草稿 `.snapshots` 清理逻辑
- `.video_agent` 下其他 `unlink()` / `rmtree()` / `shutil.rmtree()` 路径
- 项目启动脚本 `start_production.ps1`
- Agent Gate / MCode 子进程环境继承

执行步骤：

1. 搜索项目内 `Path.unlink`、`os.unlink`、`os.remove`、`rmdir`、`shutil.rmtree`、PowerShell `Remove-Item` 和 Node 删除操作。
2. 对每个删除点记录：目标目录、是否用户数据、每次最大数量、计数是否可能跨任务累积、失败后是否可恢复、是否在长驻进程内触发。
3. 对快照 GC 进行单独审查：
   - 是否只删除应用自己生成的快照；
   - `SNAPSHOT_KEEP=3` 的计数单位及并发锁；
   - guard 拒绝时是否破坏原子写入或令快照目录不一致；
   - 删除失败是否应降级为“空间暂时增长”而不是令主业务失败。
4. 对 WorkBuddy 环境变量做实际验证：确认 `scope=turn` 是否以 `CODEBUDDY_TOOL_CALL_ID` 为计数键、服务子进程是否持续继承同一键、不同 worker / mcode 进程是否共享键。
5. 评估是否应在服务启动时隔离 WorkBuddy 注入的 shim。**默认不关闭守卫。** 如确有必要，仅作为经批准的临时应急设计：
   - 只对项目服务子进程生效；
   - 只精确移除经核实的 shim 参数；
   - `PYTHONPATH` 保留非 shim 条目；
   - `NODE_OPTIONS` 保留非 shim 参数；
   - 保存旧值并在脚本结束时恢复；
   - 对该进程树的删除调用点先完成审查；
   - 在启动日志里明确记录隔离状态，但不输出敏感变量值。
6. 不把 `CODEBUDDY_SAFE_DELETE_BULK_THRESHOLD=100000` 当作治本修复；不把关闭 approval/guard 当作默认生产配置。
7. 对原文提到的 MCode `migration.lock.reclaim` 事件单独对齐 PID、时间戳和 tool_call_id；如果无法对齐，继续标为相关风险，不得写成已证明的因果链。

阶段 4 完成条件：

- [ ] 项目内重要删除点形成审计表。
- [ ] 快照 GC 在 guard 拒绝时不会破坏业务数据或导致服务主流程失败。
- [ ] WorkBuddy guard scope 与服务进程环境已验证或明确保留为未确认项。
- [ ] 没有未经批准的全局禁用安全守卫配置。

### 阶段 5：诊断信息与可观测性

**涉及文件：**

- `nodes/prewarm_subtitle_scout.py`
- `nodes/node_08_add_subtitles.py`
- `monitoring/workflow_runner.py`
- `agent_gate/runner.py` / Worker 日志路径（按实际调用链确定）

执行步骤：

1. 为 scout 降级定义稳定错误类别，例如：
   - `subtitle_scout_disabled`
   - `subtitle_scout_missing_input`
   - `subtitle_scout_runtime_error`
   - `subtitle_scout_system_exit`
   - 若已验证 marker：`safe_delete_guard_blocked`
2. 事件 payload 只包含：`node_id`、`stage`、`error_type`、退出码、已脱敏的简短 message、可选 invocation ID。
3. 完整 traceback 写入受控 `worker.log`，不直接放入面向 UI 的事件 payload；在日志中关联 thread_id / run_id / invocation_id。
4. guard marker 摘要可以记录 `count`、`threshold`、`scope`、`targetCount`，但路径必须脱敏；不记录 API key、Cookie、token 或整个进程环境。
5. 在 UI 中区分“节点已正常完成但 scout 跳过”和“节点执行失败”，避免把降级显示成 node.failed。
6. 对同一错误只记录一次主诊断，不要让 helper、prewarm、node_08、runner 重复追加同一长文本。

阶段 5 完成条件：

- [ ] 从 `node.failed` / `run.failed` 可区分普通异常和 SystemExit。
- [ ] 从 worker log 可定位出错阶段、调用 ID 和 guard marker。
- [ ] UI 不显示永久运行中状态。
- [ ] 日志、事件和 state 中无密钥泄漏。

### 阶段 6：自动化测试与整体回归

#### 6.1 单元测试矩阵

| 测试模块 | 新增/保留用例 | 预期结果 |
|---|---|---|
| `tests/unit/video_edit_capabilities/test_subtitle.py` | 两个 invocation 使用独立帧目录和报告路径 | 文件不覆盖；报告图片均属于本次运行 |
| 同上 | 模拟存在旧 JPG，执行 scout，不触发对旧文件的 `unlink()` | 不调用删除接口；当前采样结果正确 |
| `tests/unit/test_prewarm_subtitle_scout.py` | 预热 helper 返回 `None` | `subtitle_scout_report=None`、状态为 skipped，节点正常返回 |
| 同上 | mock helper 抛 `SystemExit(1)`（验证节点外围防御路径） | 节点按可选能力跳过，不传播 SystemExit |
| 同上 | 普通 `RuntimeError` | 继续 fail-open |
| 同上 | 旧 state 带过期报告，当前失败 | 输出明确覆盖为 `None`，不沿用旧视频的报告 |
| `tests/unit/test_node_08_add_subtitles.py` | state 有预热报告 | 不再次调用 scout |
| 同上 | state 无报告，现场 scout 抛 `SystemExit(1)` | 采用 `_JIANYING_DEFAULT_STYLE`，node_08 主职责继续完成 |
| 同上 | 普通异常和 `[ERROR]` ToolResult | 保持既有默认样式降级语义 |
| runner 单测 | fake graph 抛 `SystemExit(1)` | 先发布 `run.failed`，再重新抛出 SystemExit |
| runner 单测 | fake graph 抛 `RuntimeError` | 原有 `run.failed` 行为不回归 |
| 图集成测试 | prewarm 返回 `None`，filter 正常成功 | `storyline_group_clips` 仍被触发 |
| 图集成测试 | prewarm 抛出未预期普通异常（防御边界验证） | 按预期标记 run failed，不能显示成成功或无限等待 |

特别注意：对 `Path.unlink` 的测试不要只 mock `_run_subtitle_scout`。至少需要一条测试真正进入 `subtitle_scout()` 的目录准备阶段，验证删除循环已经被移除；另外用 `SystemExit` mock 验证共享 helper 的 fail-open。两种测试证明的是不同契约。

#### 6.2 Windows PowerShell 测试命令

从仓库根目录执行。先确认 `.venv\Scripts\python.exe` 存在并且测试依赖已安装。

```powershell
# 核心受影响单元测试
.\.venv\Scripts\python.exe -m pytest `
  tests\unit\test_prewarm_subtitle_scout.py `
  tests\unit\test_node_08_add_subtitles.py `
  tests\unit\video_edit_capabilities\test_subtitle.py `
  -q

# 监控 / runner 单元测试
.\.venv\Scripts\python.exe -m pytest tests\unit\monitoring\ -q

# 图编译与工作流流事件集成测试
.\.venv\Scripts\python.exe -m pytest `
  tests\integration\test_graph_compiles.py `
  tests\integration\test_workflow_stream_events.py `
  -q

# 全部单元测试
.\.venv\Scripts\python.exe -m pytest tests\unit\ -v
```

若虚拟环境尚未安装 test extra，按仓库既有依赖管理方式补齐 pytest 测试依赖；不要为了执行测试临时安装与项目锁定环境不一致的媒体依赖版本。

#### 6.3 通过标准

- 所有核心受影响单元测试通过。
- runner 的 `SystemExit` 与普通异常测试均通过。
- 图集成测试证明 scout 降级不会阻止 `storyline_group_clips`。
- 全部单元测试通过；若有 skip，必须核对 skip 原因，不能把跳过测试计入已验证功能。
- 至少执行一次带真实短视频素材的本地 scout 冒烟测试；需要 ffmpeg 及项目要求的字体/图像依赖。
- 至少执行一次两任务并行、视频文件 stem 相同的目录隔离测试。

### 阶段 7：真实线程验收与生产启动验证

**执行前置：** 阶段 0–6 的代码审查、单测和图集成测试已通过；运行环境中的 guard 版本和环境变量已留证。

执行步骤：

1. 不手动清理旧 `.video_agent/subtitle_scout` 目录，不清空回收站，不删除 MCode 锁文件。
2. 使用新的 workflow thread/run 执行同一类素材；保留原事故线程用于对照，不通过覆盖历史线程数据来“修复”。
3. 监控 `worker.log`、`events.jsonl`、PostgreSQL workflow events、`agent_gate/status.json` 和 `console_run.json`。
4. 验证 scout：
   - 旧 JPG 不再被本轮 scout 主动删除；
   - 本轮帧图像与 JSON 报告写入独立目录；
   - 若 ffmpeg 正常，报告应包含 `shot_cut_count`、`band_luminance`、`font_recommendation` 等原有字段；
   - 若 scout 仍遇到外部异常，节点应返回 skipped，而非 `node.failed`。
5. 验证图执行：
   - `prewarm_subtitle_scout` 为 `node.succeeded`；其状态可为 `done` 或带明确原因的 `skipped`；
   - `storyline_filter_clips` 正常后，`storyline_group_clips` 被触发；
   - `storyline/group_clips.json` 在业务输入满足条件时生成；
   - 后续 storyline 主链能够继续推进。
6. 验证 node_08：
   - 有预热报告时不再次运行 scout；
   - 无报告时现场 scout 失败，也能沿用 `_JIANYING_DEFAULT_STYLE` 完成节点；
   - 不因 scout 降级改变剪映草稿的其他人工内容或字幕写入语义。
7. 验证运行状态：
   - 正常执行结束应有 `run.completed`；
   - 注入一个非 scout 的未预期 `SystemExit` 时应有 `run.failed`，并由 Worker 正确收尾；
   - 不应出现 worker 已退出但 `status.json` 长期为 `running` 或 `console_run.json` 长期为 `starting`。
8. 确认启动脚本仍通过既有健康检查，7860/API/PostgreSQL 状态正常；不要因本次修复顺带更改数据库、容器或服务启动架构。

真实线程验收通过条件：

- [ ] 目标删除守卫 marker 不再指向 `subtitle_scout` 的 stale JPG。
- [ ] scout 成功或降级都不会使工作流图中断。
- [ ] `storyline_group_clips` 被正常触发。
- [ ] node_08 的现场 fallback 不会再泄漏 `SystemExit`。
- [ ] 运行级异常有 `run.failed`，运行终态不会残留。
- [ ] 并发任务之间无帧图像或 JSON 报告覆盖。
- [ ] 剪映草稿及其他业务产物无回归。

---

## 6. 环境应急处置策略

### 6.1 不推荐作为永久修复的做法

| 原文方案 | 风险 | 结论 |
|---|---|---|
| `CODEBUDDY_SAFE_DELETE_BULK_APPROVAL_ENABLED=0` | 可能关闭批量删除确认，扩大误删或恶意删除的影响范围 | 不作为默认生产修复；只有确认实际 shim 语义、审查所有删除点并获批准后，才可做临时隔离测试 |
| 将 `CODEBUDDY_SAFE_DELETE_BULK_THRESHOLD` 提高到 100000 | 只是提高触发门槛；计数范围仍可能错误地跨越长驻服务生命周期 | 不治本，不作为固定配置 |
| 整体清空 `PYTHONPATH` | 可能删除其他依赖路径，改变 Python import 解析 | 禁止直接整体清空 |
| 整体清空 `NODE_OPTIONS` | 可能移除其他 Node 启动配置或运行所需参数 | 禁止直接整体清空 |
| 手动清空 `.video_agent/subtitle_scout` | 正好再次触发被拒绝的删除动作，且破坏现场证据 | 禁止作为重跑前置步骤 |
| 手动删除 MCode 锁 / 回收站文件 | 未确认进程持有关系可能造成锁竞争或数据损失 | 不在本计划中执行 |

### 6.2 应急优先顺序

1. 优先合入/部署阶段 1 和阶段 2 的代码修复：消除 stale JPG 删除并保证 scout 安全降级。
2. 若需临时隔离 WorkBuddy shim，先确认具体环境变量和进程树；只做进程级、可恢复的最小隔离，不更改系统级用户环境。
3. 若无法确认 shim 语义，不要擅自改 approval 或 threshold；应将其作为外部运行时问题保留证据并向 WorkBuddy 维护方确认。
4. 不建议把 `SUBTITLE_SCOUT_PREWARM_ENABLED=false` 当作完整绕过方式：仓库 `config.py` 明确写明，关闭预热后 node_08 仍会现场侦察。

---

## 7. 回滚方案

### 7.1 代码回滚

- 在独立修复分支提交阶段性变更，避免直接在 `main` 上无审查修改。
- 回滚时优先使用针对修复提交的 `git revert <commit>`，不要对包含其他用户改动的工作区执行 `git reset --hard`。
- 若仅需回退某个阶段，应先确认后续阶段是否依赖其接口；例如唯一产物路径与 `ToolResult.artifacts` 消费方必须保持一致。

### 7.2 数据与产物回滚

- 本方案不删除旧缓存、旧报告和历史日志，因此通常无需恢复用户文件。
- 新旧路径并存时，旧路径只作为历史产物保留；不得将旧报告自动读回新任务 state。
- 若唯一目录造成空间增长，先统计文件数量和大小，再制定单独的保留策略；不得重新引入每次执行前全量删除。

### 7.3 环境变量回滚

- 若曾做过 shim 进程级隔离，必须恢复启动前的原始变量值。
- 不能把空值当作原值；需要区分“原先未设置”与“原先为空字符串”。
- 验证恢复不会影响后续启动的 WorkBuddy、Node、Python 和 MCode 子进程。

---

## 8. 风险、未确认事项与后续跟踪

| 编号 | 待确认事项 | 为什么重要 | 所需证据/处理 |
|---|---|---|---|
| U-01 | 事故进程 `CODEBUDDY_TOOL_CALL_ID` 与 guard `state.json` 中的计数键是否完全一致 | 决定“50 次预算跨整个服务生命周期继承”的结论是否成立 | 采集进程环境值（脱敏）、state key、进程树和时间戳 |
| U-02 | WorkBuddy 5.12.3 shim 实际拒绝条件及 approval 开关精确语义 | 决定环境应急配置是否会削弱安全策略 | 对目标安装文件做版本、SHA256 和代码行核对 |
| U-03 | MCode `migration.lock.reclaim` 拒绝与 scout 删除是否共享同一个 tool_call_id / guard state | 关系到是否存在跨语言进程共同消耗预算 | 对齐 PID、调用 ID、guard signal、worker 事件时间线 |
| U-04 | `agent_gate` 在 `SystemExit` 导致子进程退出时如何更新 `status.json` 和 `console_run.json` | 决定是否还需修改 runner 之外的状态收尾逻辑 | 检查 Worker wait/exit/finally 路径并补集成测试 |
| U-05 | scout 并发运行的实际数量和触发方式 | 决定唯一目录键及报告保留策略 | 用两个同名视频任务做并发验证 |
| U-06 | 其他目录清理点是否受同一 shim 影响 | 可能存在 SNAPSHOT GC、MCode 资源回收等旁路故障 | 完成阶段 4 删除操作审计 |
| U-07 | 事故中的 `drive.log` 为 0 字节是否源于日志初始化失败 | 影响故障追踪能力 | 检查日志创建与 flush 路径；不可将空日志当作 scout 根因证据 |
| U-08 | 运行时是否存在旧版本 worker 与新版本代码混跑 | 事故时间和源码检查基线并非天然相同 | 记录 worker 启动时的 Git SHA、版本标识及部署目录 |

---

## 9. 相关文件索引与源码链接

以下链接固定到本次核对提交 `715935efb30040bbaadf070d5b660e453a756573`。

| 用途 | 仓库路径 | 链接 |
|---|---|---|
| 原始故障分析 | `docs/第14期开发/prewarm_subtitle_scout节点SystemExit失败分析-20261210.md` | [原始分析文档](https://github.com/wayyet/auto-video-editor/blob/main/docs/%E7%AC%AC14%E6%9C%9F%E5%BC%80%E5%8F%91/prewarm_subtitle_scout%E8%8A%82%E7%82%B9SystemExit%E5%A4%B1%E8%B4%A5%E5%88%86%E6%9E%90-20261210.md) |
| 预热节点 | `nodes/prewarm_subtitle_scout.py` | [固定提交源码](https://github.com/wayyet/auto-video-editor/blob/715935efb30040bbaadf070d5b660e453a756573/nodes/prewarm_subtitle_scout.py) |
| node_08 scout helper 和 fallback | `nodes/node_08_add_subtitles.py` | [固定提交源码](https://github.com/wayyet/auto-video-editor/blob/715935efb30040bbaadf070d5b660e453a756573/nodes/node_08_add_subtitles.py) |
| scout 删除触发点和产物写入 | `video_edit_capabilities/subtitle_scout.py` | [固定提交源码](https://github.com/wayyet/auto-video-editor/blob/715935efb30040bbaadf070d5b660e453a756573/video_edit_capabilities/subtitle_scout.py) |
| 图边和 fan-in | `graph.py` | [固定提交源码](https://github.com/wayyet/auto-video-editor/blob/715935efb30040bbaadf070d5b660e453a756573/graph.py) |
| runner 异常事件 | `monitoring/workflow_runner.py` | [固定提交源码](https://github.com/wayyet/auto-video-editor/blob/715935efb30040bbaadf070d5b660e453a756573/monitoring/workflow_runner.py) |
| RunContext 路径解析 | `assembly_capabilities/run_context.py` | [固定提交源码](https://github.com/wayyet/auto-video-editor/blob/715935efb30040bbaadf070d5b660e453a756573/assembly_capabilities/run_context.py) |
| state schema | `state.py` | [固定提交源码](https://github.com/wayyet/auto-video-editor/blob/715935efb30040bbaadf070d5b660e453a756573/state.py) |
| 预热开关 | `config.py` | [固定提交源码](https://github.com/wayyet/auto-video-editor/blob/715935efb30040bbaadf070d5b660e453a756573/config.py) |
| 预热单测 | `tests/unit/test_prewarm_subtitle_scout.py` | [固定提交测试](https://github.com/wayyet/auto-video-editor/blob/715935efb30040bbaadf070d5b660e453a756573/tests/unit/test_prewarm_subtitle_scout.py) |
| node_08 单测 | `tests/unit/test_node_08_add_subtitles.py` | [固定提交测试](https://github.com/wayyet/auto-video-editor/blob/715935efb30040bbaadf070d5b660e453a756573/tests/unit/test_node_08_add_subtitles.py) |
| scout 工具单测 | `tests/unit/video_edit_capabilities/test_subtitle.py` | [固定提交测试](https://github.com/wayyet/auto-video-editor/blob/715935efb30040bbaadf070d5b660e453a756573/tests/unit/video_edit_capabilities/test_subtitle.py) |
| pytest / Python 版本 | `pyproject.toml` | [固定提交配置](https://github.com/wayyet/auto-video-editor/blob/715935efb30040bbaadf070d5b660e453a756573/pyproject.toml) |

### 原始事故文件索引（按原文记录）

| 用途 | 路径 |
|---|---|
| 运行日志 | `outputs/console-455b2c17f0e8/agent_gate/worker.log` |
| agent_gate 事件 | `outputs/console-455b2c17f0e8/agent_gate/events.jsonl` |
| agent_gate 状态 | `outputs/console-455b2c17f0e8/agent_gate/status.json` |
| 运行线程输入 | `outputs/console-455b2c17f0e8/inputs/0001.mov` |
| 帧缓存目录 | `.video_agent/subtitle_scout/0001/` |
| checkpoint 事件 | workflow events / checkpoint 数据库中 event id `16364`、`16366` |
| 外部 guard 状态 | `%TEMP%\codebuddy-safe-delete-bulk\<state-dir>\state.json` 及 `signal-*.json` |
| Python shim | WorkBuddy 5.12.3 的 `sandbox-center-runtime-kit/shim/sitecustomize.py` |
| guard 规则 | WorkBuddy 5.12.3 的 `sandbox-center-runtime-kit/shim/safe-delete-bulk-guard.py` |

---

## 10. 最终交付清单

代码修复合并前必须全部完成：

- [ ] 阶段 0：基线、现场日志和 guard 计数键核对。
- [ ] 阶段 1：移除 stale JPG 删除；实现每次 scout 独立帧目录和 JSON 报告路径。
- [ ] 阶段 2：`_run_subtitle_scout()` 对 `SystemExit` 做窄范围降级；预热和 node_08 统一走安全 helper。
- [ ] 阶段 3：runner 对 `SystemExit` 发布 `run.failed` 后重新抛出；worker 退出后状态收尾正常。
- [ ] 阶段 4：审查快照 GC、`.snapshots` 和 `.video_agent` 其他删除点；不默认关闭 WorkBuddy 守卫。
- [ ] 阶段 5：日志和事件提供脱敏、结构化的错误诊断。
- [ ] 阶段 6：核心单元、runner、图集成和并发目录隔离测试通过。
- [ ] 阶段 7：真实 workflow thread 验收通过，主链继续、监控终态正确、草稿无回归。
- [ ] 更新本文件执行记录：填写实际修复提交 SHA、测试命令和完整测试输出摘要。

**完成定义：** 字幕侦察无论成功、普通失败或遇到已知删除守卫的 `SystemExit`，都不能再中止 storyline 主链；运行级未预期 `SystemExit` 必须被监控记录为失败并由 worker 正确收尾；不同 workflow 的 scout 产物不能互相覆盖；所有结论以代码、测试和真实运行事件为证，不以“服务端口能启动”代替工作流验收。
