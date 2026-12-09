# `prewarm_subtitle_scout` 节点 SystemExit 失败分析（console-455b2c17f0e8）

- 分析时间：2026-12-10 00:34–00:41（GMT+8）
- 故障线程：`console-455b2c17f0e8`（run_id `run-bbd95dd3e82c`，agent_gate drive，创建于 2026-12-09 16:30:06Z）
- 故障节点：`prewarm_subtitle_scout`（字幕侦察预热，kind=task，group=`storyline_understand`，modes=auto）
- 失败事件：`workflow_run_events` id=16366 `node.failed`，payload `{"error":{"type":"SystemExit","message":"1"},"duration_ms":2987}`
- 结论定性：**非业务失败、非上游数据问题**，而是节点内的一次「删除陈旧采样帧」动作被 WorkBuddy 注入的批量删除守卫拒绝，守卫以 `SystemExit(1)` 终止进程，穿透了节点全部兜底逻辑。

---

## 1. 节点定位

### 1.1 节点定义

| 项 | 值 |
|---|---|
| id | `prewarm_subtitle_scout` |
| 实现 | `nodes/prewarm_subtitle_scout.py`（全文 30 行，只读源视频，不写剪映草稿） |
| 开关 | `config.SUBTITLE_SCOUT_PREWARM_ENABLED`，环境变量缺省 `true`（`config.py:882`） |
| 用户可配参数 | **无**。节点无 params 面板，仅读 `state["video_input_path"]` |
| 输入 | `video_input_path` = `outputs/console-455b2c17f0e8/inputs/0001.mov` |
| 预期输出 | `subtitle_scout_report`（dict）+ `status_log` 追加 `prewarm_subtitle_scout_done` / `..._skipped` |
| 侧写 | 采样帧落到 `.video_agent/subtitle_scout/<video_stem>/`，报告落 `out/subtitle_scout.json` |

### 1.2 上下游依赖（`graph.py`）

```
storyline_load_media → storyline_split_shots ─┬→ storyline_understand_clips → storyline_filter_clips ─┐
                                              └→ prewarm_subtitle_scout ───────────────────────────────┴→ storyline_group_clips
```

- 上游唯一依赖：`storyline_split_shots`（`graph.py:732`）。该节点 **16:30:20.432 已 node.succeeded**，`storyline/split_shots.json` 正常落盘，素材被切成 clip_0001…clip_0005，分属 `inputs/0001.mov` 与 `0002.mov`。
- 下游：`graph.py:737` 把 `storyline_group_clips` 建成 `[storyline_filter_clips, prewarm_subtitle_scout]` 的**列表屏障**（两源缺一不触发）。
- 因此本节点失败的直接后果是：屏障永不满足 → `group_clips → 模板推荐/检索 → 生成脚本 → 时间线 → 草稿构建` 整条 storyline 链停住。

---

## 2. 失败因果链

```mermaid
flowchart TD
    A["storyline_split_shots · node.succeeded<br/>16:30:20.432Z，上游正常"] --> B["prewarm_subtitle_scout · node.started<br/>16:30:20.446Z，video_input_path=0001.mov"]
    B --> C["subtitle_scout 清理陈旧帧<br/>bulk guard 拒绝：count 50 / threshold 50<br/>target …/subtitle_scout/0001/f002.jpg"]
    C --> D["sitecustomize.py raise SystemExit(1)<br/>非 Exception 子类，两层 except Exception 漏接"]
    D --> E["node.failed #16366（2.99s）<br/>storyline_group_clips 屏障永不触发 → 整链停住"]
```

---

## 3. 证据链（按时间对齐）

| # | 证据来源 | 关键内容 |
|---|---|---|
| E1 | `outputs/console-455b2c17f0e8/agent_gate/worker.log`（241 B，写于 00:30:23） | `[safe-delete][SAFE_DELETE_BULK_CONFIRM_REQUIRED] {"count":50,"threshold":50,"scope":"turn","targets":["C:\\...\\.video_agent\\subtitle_scout\\0001\\f002.jpg"],"targetCount":1}` |
| E2 | 检查点库 | `16364 node.started prewarm_subtitle_scout 2026-12-09 16:30:20.446+00`；`16366 node.failed prewarm_subtitle_scout 16:30:23.42+00`，payload 仅 `{"error":{"type":"SystemExit","message":"1"},"duration_ms":2987}` |
| E3 | Guard 状态 `%TEMP%\codebuddy-safe-delete-bulk\e7d260ec…\state.json` | 两个 `tool_call_id` 计数均为 **49**（阈值为 50，差 1 即触顶）；同目录两个 `signal-*.json` 记录 `confirmRequired`，其中一条 targets 为 `C:\Users\wayyet\.minimax\v2\migration\migration.lock.reclaim` |
| E4 | `.video_agent/subtitle_scout/0001/` 目录残留 | 仅剩 `f002.jpg`–`f011.jpg` + `overview.jpg`（11 个），缺 `f000`、`f001`、`caption_band.jpg` → **前 3 次删除成功、第 4 次被拒**，与 count 47→48→49→拒绝对应 |
| E5 | 进程环境 | `PYTHONPATH=C:\...\WorkBuddy\versions\5.12.3\resources\app.asar.unpacked\cli\vendor\sandbox-center-runtime-kit\shim`；`CODEBUDDY_SAFE_DELETE_BULK_STATE_DIR` / `CODEBUDDY_TOOL_CALL_ID` / `CODEBUDDY_SAFE_DELETE_BULK_THRESHOLD=50` 均已注入 |
| E6 | Shim 源码 | `sitecustomize.py:1614/1617` 包装 `os.unlink` / `pathlib.Path.unlink`；`:1007-1014` 的 `_exit_bulk_guard_control()` 写 marker 后 `raise SystemExit(1)`；`:1035` 在 `result["kind"] != "allow"` 时调用 |
| E7 | 判定规则 | `safe-delete-bulk-guard.py:59` `CONFIRM_MARKER`，`:62` `DEFAULT_THRESHOLD = 50`，`:536` `if approval["approved"] or total < threshold → allow`，否则 `confirmRequired` |
| E8 | 旁证（同秒竞态） | 00:30:23.320 同一 `tool_call_id` 下 mcode 的 `migration.lock.reclaim` 也被拒；`agent_gate/events.jsonl` 记录 16:32:44 `agent_session n=1 returncode=70 ... code=RUNTIME_SHUTDOWN_FAILED`，`001.err.txt` 亦为同款 marker |

### 3.1 代码层触发点

```python
# video_edit_capabilities/subtitle_scout.py:79-82
work_dir = ctx.resolve(args.get("frames_dir") or f".video_agent/subtitle_scout/{video_path.stem}")
work_dir.mkdir(parents=True, exist_ok=True)
for stale in work_dir.glob("*.jpg"):   # ← 跨 run 复用的固定目录，每次都先清空
    stale.unlink()                     # ← 第 4 个文件在此触发 guard → SystemExit(1)
```

```python
# nodes/node_08_add_subtitles.py::_run_subtitle_scout
try:
    ...
    result = subtitle_scout({"video_path": video_path}, ctx=ctx)
except Exception:      # ← SystemExit 是 BaseException 子类，不会命中
    return None

# nodes/prewarm_subtitle_scout.py:16-21
try:
    from nodes import node_08_add_subtitles as node_08
    report = node_08._run_subtitle_scout(state.get("video_input_path", ""))
except Exception:      # ← 同样漏接
    report = None
```

设计契约写得很清楚（`node_08_add_subtitles.py` 注释）：**“scout 失败 → 沿用 `_JIANYING_DEFAULT_STYLE`，不抛异常（主链不阻塞）”**。`SystemExit` 绕过了这条契约，直接让节点失败。

### 3.2 为什么 50 次预算会被一个「清理 11 个 jpg」的动作撞到

`scope: "turn"` 的计数键是 `CODEBUDDY_TOOL_CALL_ID`，状态存在**会话级** `state.json` 里，按 `tool_call_id` 累加、不随 run 重置。本次服务进程树（`start_production.ps1` 由一个 WorkBuddy 工具调用拉起）继承了该 `tool_call_id`，于是：

- 服务启动后的**所有**删除——工作流采样帧清理、草稿 `SNAPSHOT_KEEP` GC、剪映 `.snapshots` 清理、mcode 迁移锁回收——全部记在同一本账上；
- 累计到 49 后，下一批删除（本例为 3 个陈旧帧成功 → 第 4 个）就触顶，**此后该进程树内任何删除都会被永久拒绝**（拒绝时不写回计数，永远停在 50）；
- 长驻服务跑得越久越容易撞线，属于必现的周期性故障，不是偶发。

已有历史印证：2026-12-10 00:08–00:24 那次 `start_production.ps1 exit 1`，日志同为 `SAFE_DELETE_BULK_CONFIRM_REQUIRED {count:54,threshold:50,scope:turn}`，触发目标为剪映草稿 `.snapshots` GC。**同一个根因，第二次以不同节点形式爆发。**

---

## 4. 影响面

| 层面 | 影响 |
|---|---|
| 本节点 | `node.failed`，`subtitle_scout_report` 未写入 → 下游 `node_08` 若执行会回退默认样式（字幕排版建议丢失） |
| storyline 主链 | `storyline_group_clips` 双源屏障永不满足，整链停住 |
| 运行状态 | `agent_gate/status.json` 仍 `state=running`，`heartbeat_at` 正常刷新，库里无 `run.failed` / `run.completed` → **“假运行、真卡死”**；`console_run.json` 的 `status` 停在 `starting` |
| mcode 侧 | 同秒被同一条守卫拒掉 `migration.lock.reclaim`，16:32:44 agent session `rc=70 RUNTIME_SHUTDOWN_FAILED`；5 个 understand_clips 任务回了答案但未发出 `node.succeeded` |
| 服务本体 | 7860 / DB / API 不受影响，属工作流执行层故障 |

---

## 5. 修复方向

### P0-1 环境层（止血最快，零业务代码改动）

在 `start_production.ps1` 拉起服务前，对**服务子树**做以下任一处置并写入备份/还原数组：

1. `CODEBUDDY_SAFE_DELETE_BULK_APPROVAL_ENABLED=0`（`safe-delete-bulk-guard.py:559` 直接 allow，语义最直接）；
2. 或把 `CODEBUDDY_SAFE_DELETE_BULK_THRESHOLD` 提到远大于单轮删除量（如 100000）；
3. 同时剥离 `PYTHONPATH` 中的 shim 目录与 `NODE_OPTIONS`，避免 Python/Node 双侧继续注入。

要点：**根因是“单轮 50 次”这一预算语义被长驻服务整段生命周期继承**，该语义本就不适用于常驻进程。改动范围仅限服务进程树，可回滚，不动全局 WorkBuddy 设置。

### P0-2 代码层（治本，去掉不必要的删除）

`subtitle_scout` 不需要清理旧帧：

- `ffmpeg -y` 本身会覆盖同名文件，直接删除 `video_edit_capabilities/subtitle_scout.py:81-82` 的 stale 循环即可；
- 或给 `frames_dir` 加 run/thread 唯一后缀（`.../{stem}/{run_id}`），天然免清理；
- 同类删除点需一并排查：`draft_ops/atomic_writer.py` 的 `SNAPSHOT_KEEP=3` GC、剪映 `.snapshots` 清理、`.video_agent` 下其它 `rmtree`。

原则：**工作流节点应做到“可覆盖即幂等”，不依赖删除来维持幂等**。

### P1 防御层（恢复降级契约）

```python
except BaseException as exc:            # KeyboardInterrupt / GeneratorExit 继续抛
    if isinstance(exc, (KeyboardInterrupt, GeneratorExit, SystemExit)) is False:
        raise
    ...  # 落 prewarm_subtitle_scout_guard_blocked 到 status_log / error_log，返回 None
```

至少 `prewarm_subtitle_scout_node` 与 `_run_subtitle_scout` 两处都要改；被守卫拒绝时应按 `skipped` 降级，而不是让节点失败。

补单测：mock `pathlib.Path.unlink` 抛 `SystemExit(1)`，断言节点返回 `subtitle_scout_report=None` 且不抛异常。

### P2 可观测层

`node.failed` 的 payload 目前只有 `"SystemExit: 1"`，信息量为零。建议把 guard marker 原文 + `traceback.format_exc()` 写进 `error`，让 UI 直接定位而不必翻 `worker.log`。

---

## 6. 验证方式

1. 重跑该线程（**不要手工清 `.video_agent/subtitle_scout`——那正好再吃一次删除额度**）。
2. 硬指标：
   - `agent_gate/worker.log` 无 `SAFE_DELETE_BULK_*` marker；
   - `prewarm_subtitle_scout` 变 `node.succeeded`，`status_log` 含 `prewarm_subtitle_scout_done`；
   - state 中 `subtitle_scout_report` 非空（含 `shot_cut_count`、`band_luminance`、`font_recommendation`）；
   - `storyline_group_clips` 被触发，`storyline/group_clips.json` 落盘；
   - `start_production.ps1` 预热自检恢复打印「一键启动完成」。

---

## 7. 本次取证的局限

1. 截图未展开节点的输入/输出/参数面板，无法直接看 state diff；
2. `node.failed` payload 不含堆栈，`drive.log` 为 0 字节；
3. 因此 Python 侧完整 traceback 只能由 P2 埋点后复现；
4. 上述缺失部分已用「源码 + `worker.log` + guard 状态目录残留 + 检查点库事件」四方交叉补齐，结论可复现、可对账。

---

## 8. 相关文件索引

| 用途 | 路径 |
|---|---|
| 节点实现 | `nodes/prewarm_subtitle_scout.py` |
| 下游复用 | `nodes/node_08_add_subtitles.py::_run_subtitle_scout` |
| 触发点 | `video_edit_capabilities/subtitle_scout.py:79-82` |
| 图连线 | `graph.py:576 / 732 / 737` |
| 守卫（Python） | `WorkBuddy/5.12.3/.../shim/sitecustomize.py:1007-1035, 1614-1617` |
| 守卫（规则） | `WorkBuddy/5.12.3/.../shim/safe-delete-bulk-guard.py:59-62, 536-559` |
| 运行现场 | `outputs/console-455b2c17f0e8/agent_gate/{worker.log, events.jsonl, status.json}`、`.video_agent/subtitle_scout/0001/` |
| 同类历史 | `docs/第13期开发/视频编辑器最近一次启动失败分析与回收站文件删除溯源-20261209.md`、`.workbuddy/memory/2026-12-10.md` |
