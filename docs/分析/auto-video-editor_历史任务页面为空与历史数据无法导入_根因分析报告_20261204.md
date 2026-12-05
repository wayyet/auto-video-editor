# auto-video-editor 历史任务页面为空与历史数据无法导入 · 根因分析报告

> 仓库：`wayyet/auto-video-editor`
> 代码基线：`a546982b3a46a562706a4f84ea2cc7913ec1133f`（2026-12-04，分支 `main`）
> 分析时间：2026-12-04 13:00（GMT+8）
> 运行实例：`http://127.0.0.1:7860`（PID 3300，`start_20261204_124848.log`）
> 分析方式：**只读**。未修改任何代码、未写入任何数据、未执行任何导入/删除操作。
> 结论性质：现象可复现、根因有代码与实测双重证据；不含推测性结论（推测项已显式标注）。

---

## 1. 结论摘要

两个现象**不是同一个故障，但共享同一个架构前提**：历史记录的唯一权威数据源是**本地文件系统**（`outputs/console-<12hex>/console_run.json`），PostgreSQL 中的历史数据**没有任何读取接口**。

| 现象 | 直接结论 | 根因层级 |
|---|---|---|
| 监控页「历史任务」无记录 | 扫描条件不满足 + 输出根随代码副本漂移 | 设计层（文件系统为唯一数据源） |
| 无法导入历史数据 | **不是导入失败，是系统不存在导入能力** | 能力缺失（无接口、无工具、无重定位） |

一句话概括：**历史数据不缺，缺的是读取路径；导入失败不是执行错误，而是这个动作在系统里没有落点。**

---

## 2. 现象描述

### 2.1 现象一：页面无历史记录

监控首页（`/`）左栏「历史任务」区域显示 `暂无任务`；顶栏状态 chip 显示 `未连接`；右侧节点状态显示 `—（订阅后显示）`。

### 2.2 现象二：历史数据无法导入

期望把旧任务（旧仓库 `outputs/` 下的任务目录、旧 PostgreSQL 数据）恢复到当前实例，使其出现在历史列表中并可查看。实际操作无入口、无有效结果。

### 2.3 与 2026-12-04 12:04 首次诊断的差异（重要）

首次诊断时 `GET /api/console/runs?limit=50` 返回 `{"ok":true,"runs":[]}`；本次复测（12:48 重启之后）返回 **10 条**。差异原因见 §4.2：`CONSOLE_OUTPUTS_ROOT` 解析为「当前运行代码副本下的 `outputs`」，12:04 实例与 12:48 实例不是同一份代码副本。

因此本报告区分两个层次：

- **机制性根因**（为什么「可能」为空）——长期有效，任何一次迁移都会复发；
- **现场状态**（为什么「这一次」为空）——已随重启变化，需以 §6 实测为准。

---

## 3. 数据链路

```
【链路一】页面历史列表（唯一生效的链路）
  浏览器 /  ──GET /api/console/runs──▶  list_console_runs()
                                          │  web/console_service.py:862
                                          ▼
                              config.CONSOLE_OUTPUTS_ROOT
                              （默认 <repo>/outputs，config.py:920）
                                          │
                                          ▼
                    目录名 ^console-[0-9a-f]{12}$ 且含 console_run.json
                                          │
                                          ▼
                              10 条记录 → 渲染表格

【链路二】PostgreSQL 历史数据（页面完全不消费）
  edb-postgres16:5432 / video_workflow
      ├─ workflow_runs        1 行
      ├─ checkpoints          8020 行 / 463 个 thread_id
      └─ workflow_run_events  5882 行 / 12 个 thread
                                          │
                                          ✕  无任何接口读取
                                          ▼
                                     页面（无连接）
```

`list_console_runs()` 函数体内**没有一条 SQL**；`web/api_console.py` 的全部路由中**没有任何一个**读取 `workflow_runs` / `checkpoints` / `workflow_run_events` 作为列表数据源。

---

## 4. 根因 A：页面无历史记录

按「从外到内」四层拆解，四层**同时成立**才导致「必然为空」，缺一层就只是「条数变少」。

### 4.1 第一层：列表数据源不是数据库

`web/console_service.py:862-908`：

```python
def list_console_runs(*, limit: int = 50, outputs_root: Path | None = None) -> list[dict[str, Any]]:
    """扫描任务目录生成历史列表(阶段 5;只读,不修改任何记录)。

    - 目录名必须匹配 ``console-<12hex>`` 且含 console_run.json,其余跳过;
    - 单条记录损坏只跳过该条,不影响整体列表;
    - 按 created_at 降序,``limit`` 截断。
    """
    root = (
        Path(outputs_root) if outputs_root is not None else Path(config.CONSOLE_OUTPUTS_ROOT)
    )
    try:
        entries = sorted(root.iterdir(), key=lambda p: p.name)
    except OSError:
        return []          # ← 根目录不存在时静默返回空列表
    runs: list[dict[str, Any]] = []
    for child in entries:
        if not child.is_dir() or not CONSOLE_THREAD_ID_RE.match(child.name):
            continue       # ← 目录名不匹配直接跳过
        record_path = console_run_json_path(child)
        if not record_path.exists():
            continue       # ← 缺 console_run.json 直接跳过
        ...
```

关键判定是**双重与条件**：目录名合法 **且** 存在 `console_run.json`。任一不满足即从列表中消失，且不产生任何日志。

### 4.2 第二层：输出根绑定「当前运行的这份代码副本」

`config.py:920-921`：

```python
CONSOLE_OUTPUTS_ROOT: Path = Path(
    _console_env("CONSOLE_OUTPUTS_ROOT", str(Path(__file__).resolve().parent / "outputs"))
)
```

默认值以 `config.py` 自身位置为基准（`Path(__file__).resolve().parent`），**不是**全局绝对路径、**不是**用户级数据目录。

推论：该仓库历史上经历 `OneDrive → E: → C:` 多次迁移，每换一份代码副本，`outputs/` 就换一份，旧任务立即不可见。本次两次启动的对比即为实证：

| 时间 | 实例 | 历史列表 |
|---|---|---|
| 12:04（首次诊断） | 旧代码副本（E 盘，该目录现已不存在） | `runs: []` |
| 12:48（重启后） | `C:\Users\wayyet\Downloads\开发代码\kuaishou\auto-video-editor` | `runs: 10 条` |

同时 `logs/` 下只剩 `start_20261204_124848.log`，07:14 那次启动日志已随旧副本消失，佐证两次实例的代码根不同。

> 环境变量 `CONSOLE_OUTPUTS_ROOT` 可覆盖此默认值。当前 `.env` 未设置该项，故走默认路径。

### 4.3 第三层：`outputs/` 不入版本控制

`.gitignore:42`：

```
outputs/
```

实测：

```bash
$ git ls-files outputs | wc -l
0
$ git check-ignore -v outputs/console-654141c9890e/console_run.json
.gitignore:42:outputs/	outputs/console-654141c9890e/console_run.json
```

含义：**历史记录从不进入 Git**，`git clone` 得到的是空 `outputs/`。当前 71 个 `console-*` 目录全部来自 2026-12-04 02:43 的本地拷贝（目录 mtime 一致），不是版本库内容。换机器、重装、清盘 = 历史必然全丢，且无远端副本可恢复。

### 4.4 第四层：目录与记录不成对，实测仅 10/71

```bash
$ ls -d outputs/console-* | wc -l
71
$ find outputs -maxdepth 2 -name console_run.json | wc -l
10
```

缺记录的目录只残留一个子目录，例如：

```
outputs/console-00dcb13277c7/   → 仅 storyline/
outputs/console-0c4d68a268a1/   → 仅 storyline/
outputs/console-1b98ea118a25/   → 仅 agent_gate/
```

这 61 个目录**永远进不了列表**，因为系统没有「按目录反推记录」的能力（见 §5.2）。

可展示的 10 条（按 `created_at` 降序）：

| thread_id | created_at | record_status |
|---|---|---|
| console-8956e4f14bf1 | 2026-11-29T04:53:45+00:00 | starting |
| console-055cdfd3c714 | 2026-11-29T04:18:27+00:00 | prepared |
| console-838ee8f23754 | 2026-11-29T04:17:36+00:00 | prepared |
| console-c357f02a8aba | 2026-11-28T20:26:49+00:00 | stalled |
| console-4f97c7818e4c | 2026-11-23T08:37:26+00:00 | starting |
| console-3e866b87d5d6 | 2026-11-21T19:10:28+00:00 | starting |
| console-1d98fe3a7bec | 2026-11-21T14:28:32+00:00 | starting |
| console-49264340fa60 | 2026-11-21T07:52:56+00:00 | starting |
| console-654141c9890e | 2026-11-20T18:53:38+00:00 | cancelled |
| console-011419d9ceec | 2026-11-19T17:41:25+00:00 | starting |

### 4.5 可观测性缺陷：失败被渲染成「暂无任务」

`web/monitor.html:370-378`：

```javascript
async function loadHistory() {
  try {
    const r = await fetch(`${CONSOLE_API_PATHS.listRuns}?limit=50`, { headers: { Accept: "application/json" } });
    if (!r.ok) return;          // ← 500/403 静默返回
    const data = await r.json();
    historyRows = Array.isArray(data.runs) ? data.runs : [];
  } catch (e) { return; }       // ← 网络异常静默返回
  renderHistory();
}
```

`historyRows` 初始为空数组，因此任何失败路径最终都落到 `renderHistory()` 的 `historyRows.length ? "无匹配任务" : "暂无任务"` → 显示 `暂无任务`。

后果：**「真的没有记录」「服务端 500」「鉴权失败」「网络断开」四种完全不同的状态，UI 上不可区分**。这是本次排查成本高的直接原因之一。

### 4.6 排除项（已验证不成立）

| 怀疑方向 | 验证结论 |
|---|---|
| 搜索框过滤导致为空 | 不成立。`filterHistoryRows` 在 query 为空时返回全部；且空态文案是「暂无任务」而非「无匹配任务」，说明 `historyRows` 本身为空 |
| 接口报错 / 权限 | 不成立。`curl` 返回 200，无 401/403 |
| 前端未渲染 | 不成立。DOM 由初始 `—` 变为 `暂无任务`，说明 `renderHistory()` 已执行 |
| 顶栏「未连接」导致 | 不成立。该 chip 是 SSE 订阅状态，与历史列表独立；页面加载即无条件调用 `loadHistory()` |
| 服务未启动 | 不成立。`0.0.0.0:7860 LISTENING`（PID 3300），`/`、`/console` 均 200 |

---

## 5. 根因 B：无法导入历史数据

**核心结论：这不是一次「执行失败的导入」，而是系统中不存在「导入历史数据」这个能力。** 以下五条各自独立成立，任意一条都足以让导入无法完成。

### 5.1 没有导入入口（无接口、无按钮）

`web/api_console.py` 全部路由清单（实测 grep `@router.(get|post|delete)`）：

```
GET  /config
GET  /csrf
POST /runs                          ← 唯一的创建入口
GET  /runs
GET  /runs/{thread_id}
GET  /runs/{thread_id}/logs
GET  /runs/{thread_id}/delivery
POST /runs/{thread_id}/qa-recheck
GET  /runs/{thread_id}/gates
GET  /runs/{thread_id}/content-details
POST /runs/{thread_id}/open-draft-dir
POST /runs/{thread_id}/resume
POST /runs/{thread_id}/attach
POST /runs/{thread_id}/cancel
POST /runs/{thread_id}/delete
POST /cache/clear
```

**没有** `import` / `backfill` / `migrate` / `restore` 任何一类接口。前端（`web/monitor.html`、`web/console.html`、`web/static/*.mjs`）也没有导入按钮或隐藏入口。

注：`console.html` 中的「导入」仅指**导入视频素材**（`02 · 导入视频` → `POST /api/console/runs` 创建新任务），与导入历史任务无关。

### 5.2 没有「目录 → 记录」的反向重建

`console_run.json` 的生命周期只有两条：`prepare_run()` 创建任务时写入一次，之后由更新函数改写状态。全仓不存在扫描孤儿目录、按产物时间补建记录的工具或脚本。

因此 §4.4 中那 61 个只有 `storyline/` 或 `agent_gate/` 的目录，**在当前代码下没有任何途径进入列表**——它们缺的不是数据，而是「身份文件」。

### 5.3 记录中的绝对路径写死，且无重定位逻辑

实测 `outputs/console-654141c9890e/console_run.json` 中记录的路径与真实文件位置：

| 字段 | 记录值 | 实际是否存在 |
|---|---|---|
| `files[0].path` | `C:\Users\wayyet\OneDrive\Downloads\开发代码\kuaishou\auto-video-editor\outputs\console-654141c9890e\inputs\0001.mov` | **False** |
| `files[1].path` | 同上 `\inputs\0002.mov` | **False** |
| `initial_state_path` | `C:\Users\wayyet\OneDrive\...\console-654141c9890e\initial_state.json` | **False** |
| `log_path` | `C:\Users\wayyet\OneDrive\...\console-654141c9890e\console_run.log` | **False** |

而这些文件**物理上就存在于**当前仓库同名路径下：

```
outputs/console-654141c9890e/inputs/0001.mov   57,877,717 B
outputs/console-654141c9890e/inputs/0002.mov   28,735,673 B
outputs/console-654141c9890e/inputs/0003.mov   30,899,479 B
```

全仓检索 `rebase` / `relocat` / `rewrite_path` / `_resolve_path`，**无任何路径重定位实现**。

唯一侥幸可用的是 `initial_state.json`：`console_service.py::_read_initial_state()` 的实现是「先试任务目录，再回退 record 中的绝对路径」：

```python
candidates = [Path(task_dir) / "initial_state.json"]
raw = str(record.get("initial_state_path") or "")
if raw:
    candidates.append(Path(raw))
```

即它**碰巧**先走相对定位才没坏，属于个案而非通用机制。视频、日志、交付产物全部依赖 record 内的绝对路径，一律失效。

**这就是「历史数据导不进来」最容易被感知到的形态**：列表里有这一行，点「查看」进去，视频、日志、初始状态全部找不到。

### 5.4 唯一的数据库备份文件已灭失

历史恢复阶段曾导出 `recovered_pg/full_dump.sql`（`pg_dumpall` 全库备份，约 193MB），原位于 E 盘仓库目录。

本次实测：该文件**已不存在**。

```bash
$ ls C:/Users/wayyet/Downloads/开发代码/kuaishou/auto-video-editor/recovered_pg
→ 不存在
$ find <常见位置> -name "*.sql" -size +1M
→ 无结果
```

检索范围包括：当前仓库、`C:/Users/wayyet/Downloads`、用户主目录、`D:/`、`E:/` 对应路径。结论：**想用 `pg_restore` 回填，也没有数据源文件了。**

### 5.5 即使把 PG 数据导进来，页面也不会变

当前 `edb-postgres16`（PG 16.11，端口 5432，卷 `edb_pgdata`）中 `video_workflow` 库的实际内容：

| 对象 | 实测行数 | 性质 | 能否支撑历史列表 |
|---|---|---|---|
| `workflow_runs` | **1** | 「每线程当前状态」表，非历史表 | 不能 |
| `checkpoints` | 8020（463 个 thread_id） | LangGraph 检查点 | 不能（页面不查） |
| `workflow_run_events` | 5882（12 个 thread） | 运行事件流 | 不能（页面不查） |
| `chat_sessions` | 16 | 聊天会话 | 不能（页面不查） |
| `checkpoint_writes` / `checkpoint_blobs` | 存在 | 检查点附属 | 不能 |

`workflow_runs` 的唯一一行：

```
thread_id     = video-wiring-001
video_name    = x
current_checkpoint = (NULL)
status        = running
updated_at    = 2026-10-29 15:16:26.152532+00
```

即一条从 2026-10-29 起一直停留在 `running` 的残留记录，不具备历史列表语义。

**关键认知修正**：`edb_pgdata` 这个卷**本身就是从旧盘恢复出来的旧卷**（checkpoints 8020 > 恢复时的 7976，说明恢复后仍在增长）。也就是说，**旧数据一直在库里，缺的从来不是数据，而是读取路径**。任何「再导入一次数据库」的努力，方向都是错的。

---

## 6. 现场核对结果

| 检查项 | 命令 | 结果 |
|---|---|---|
| 服务端口 | `netstat -ano \| grep :7860` | `0.0.0.0:7860 LISTENING`，PID 3300 |
| 历史接口 | `curl http://127.0.0.1:7860/api/console/runs?limit=50` | `200`，`ok:true`，**`runs = 10`** |
| 详情接口 | `curl .../api/console/runs/console-654141c9890e` | `200`，record 内路径均为失效绝对路径 |
| 任务目录 | `ls -d outputs/console-*` | 71 个 |
| 记录文件 | `find outputs -maxdepth 2 -name console_run.json` | 10 个 |
| 版本控制 | `git ls-files outputs` | 0 个文件 |
| 忽略规则 | `git check-ignore -v ...console_run.json` | `.gitignore:42` 命中 |
| PG 容器 | `docker ps` | `edb-postgres16` Up (healthy) |
| PG 库 | `psql -Atc "select datname from pg_database"` | `video_workflow`、`video_workflow_test`、2 个 agent_gate 库 |
| 备份文件 | `find ... -name "*.sql" -size +1M` | 无 |

### 6.1 若页面仍显示「暂无任务」

按以下顺序确认，二者都排除后才是新问题：

1. **强刷页面**（Ctrl + F5）。接口已返回 10 条，旧标签页仍持有 12:48 重启前的渲染结果。
2. **确认访问路径**。历史任务区在监控首页 `/`；`web/console.html:209` 明确写明「历史任务与清除缓存已移至监控首页」，`/console` 页不再有历史区。

---

## 7. 影响面评估

| 影响 | 说明 | 严重度 |
|---|---|---|
| 历史不可跨机器 | `outputs/` 不入库，无远端副本 | 高（数据丢失风险） |
| 历史不可跨代码副本 | 输出根随 `config.py` 位置漂移 | 高（迁移即复发） |
| 记录与文件可能脱钩 | 61/71 目录无记录文件，无重建手段 | 中（信息不可见） |
| 记录内路径不可移植 | 绝对路径写死，无重定位 | 中（可见但不可用） |
| 失败不可观测 | 静默 `return` 统一渲染为「暂无任务」 | 中（排查成本高） |
| 数据库历史无出口 | 5882 条事件 / 8020 条检查点无列表接口 | 低（当前无业务诉求） |

---

## 8. 修复选项

本次仅出报告，未实施任何改动。后续可选路径：

| 选项 | 做法 | 效果 | 改动量 | 风险 |
|---|---|---|---|---|
| **A（推荐）** | 读取 record 时将旧绝对路径前缀映射到当前 `CONSOLE_OUTPUTS_ROOT` | 现有 10 条立即完整可用（视频 / 日志 / 初始状态） | 小，集中在 `console_service.py` 一个读取函数 | 低；纯读路径改写，不触碰历史文件 |
| B | A + 扫描 61 个孤儿目录，按产物 mtime 补建最小 `console_run.json` | 历史从 10 条扩到 71 条 | 中，需新增脚本并定义最小字段契约 | 中；补建字段（created_at / status）属推断值，需标注来源 |
| C | 新增 PG 历史列表接口，聚合 `checkpoints` / `workflow_run_events` | 与文件列表并存 | 大 | 高；`workflow_runs` 仅 1 行，两套数据源语义冲突，易出现「同一任务两个状态」 |
| D | 仅出本报告，不改代码 | 无功能变化 | 最小 | 无 |

**推荐 A，视需要叠加 B。** 不建议 C：当前 PG 侧不构成历史列表的数据基础，强行接入会引入双数据源一致性问题。

另外，无论选哪项，建议补充两条低成本改进：

1. `loadHistory()` 区分「空」与「失败」，失败时给出可读错误（消除 §4.5 的可观测性缺陷）；
2. 在启动脚本或健康检查中打印 `CONSOLE_OUTPUTS_ROOT` 的实际解析值，避免「换了副本但没人发现」。

---

## 9. 附录 A：证据清单（可直接复跑）

```bash
# 1. 历史接口返回条数
curl -s "http://127.0.0.1:7860/api/console/runs?limit=50" \
  | python -c "import json,sys;d=json.load(sys.stdin);print('runs =',len(d['runs']))"

# 2. 目录与记录配对情况
ls -d outputs/console-* | wc -l
find outputs -maxdepth 2 -name console_run.json | wc -l

# 3. 孤儿目录样例（缺记录）
for d in outputs/console-*; do [ -f "$d/console_run.json" ] || echo "$d"; done | head

# 4. outputs 是否入库
git ls-files outputs | wc -l
git check-ignore -v outputs/console-654141c9890e/console_run.json

# 5. 记录内绝对路径是否有效
python - <<'PY'
import json, pathlib
d = json.loads(pathlib.Path("outputs/console-654141c9890e/console_run.json").read_text(encoding="utf-8"))
for k in ("initial_state_path", "log_path"):
    print(k, "exists:", pathlib.Path(d.get(k) or "").exists())
for f in (d.get("files") or [])[:2]:
    print("file exists:", pathlib.Path(f.get("path") or "").exists())
PY

# 6. PG 侧数据分布
docker exec edb-postgres16 psql -U postgres -d video_workflow -Atc \
  "select 'workflow_runs',count(*) from workflow_runs
   union all select 'checkpoints',count(*) from checkpoints
   union all select 'workflow_run_events',count(*) from workflow_run_events
   union all select 'chat_sessions',count(*) from chat_sessions"

# 7. 备份文件是否还在
find . -maxdepth 3 -name "*.sql" -size +1M
```

---

## 10. 附录 B：关键代码位置索引

| 位置 | 作用 | 与本报告的关系 |
|---|---|---|
| `web/console_service.py:862` | `list_console_runs()` | 历史列表唯一实现，纯文件系统扫描 |
| `web/console_service.py:880` | `CONSOLE_THREAD_ID_RE.match(child.name)` | 目录名白名单判定 |
| `web/console_service.py:883` | `if not record_path.exists(): continue` | 缺记录即跳过 |
| `web/console_service.py:876` | `except OSError: return []` | 根目录不可读静默为空 |
| `web/console_service.py:911` | `_read_initial_state()` | 唯一带「相对定位优先」的读取路径 |
| `config.py:920-921` | `CONSOLE_OUTPUTS_ROOT` | 输出根随代码副本漂移的源头 |
| `web/monitor.html:370-378` | `loadHistory()` | 失败静默，统一渲染「暂无任务」 |
| `web/monitor.html:382-384` | `renderHistory()` 空态 | 「暂无任务」/「无匹配任务」文案来源 |
| `web/api_console.py` | 全部 REST 路由 | 无 import / backfill / migrate |
| `.gitignore:42` | `outputs/` | 历史不入库 |
| `web/console.html:209` | 提示文案 | 历史区已迁至监控首页 |

---

## 11. 待确认项（需业务侧决策，非技术推断）

1. 那 61 个只有产物的孤儿目录，是否需要恢复为可见历史？（决定是否做选项 B）
2. 历史记录是否需要跨机器保留？（若是，需把 `outputs/` 的元数据部分单独落库或另存，文件系统不能继续做唯一真相源）
3. 旧 `video_workflow` 库中 5882 条事件、8020 条检查点是否还有业务价值？（决定是否值得为 PG 补列表接口）

---

*报告结束。本报告为只读分析产物，未对代码、数据、容器做任何修改。*
