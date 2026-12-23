# 第18期修复方案重构：Workflow Monitor「剪映资源更新」独立页面

> **文档类型**：前端设计、迁移与验收执行计划  
> **文档日期**：2026-12-23  
> **原始依据**：`第18期_WorkflowMonitor剪映资源更新按钮与新页面前端调整方案_20261223.md`  
> **源码基线**：`wayyet/auto-video-editor` 仓库 `main` 分支；本次核验时最新提交 `2d78bbe718839bc39182bfe8d02f358ed7b7a0cc`（2026-12-22）  
> **实施边界**：仅规划前端改造；本轮不修改项目源码、测试、后端 API 或数据库。  
> **执行状态**：待实施；以下步骤为后续施工依据，不代表代码已经变更或测试已经通过。

---

## 0. 结论摘要

原方案的总体方向可行：利用现有 `/static` 静态目录新增独立 HTML 页面，不增加 FastAPI 路由、不修改后端；将三个操作按钮、两个顶栏状态文案和四个状态面板迁移到新页面；原监控页保留历史任务、SSE、节点状态和右侧剪映快照详情。

但原方案不能直接照文档逐项施工。当前源码核验发现以下必须修正的事项：

1. **入口示例调用了不存在的 `currentMonitorThreadId()`**。原页面已有 `currentJianyingThreadId()`，它按“输入框 → 当前 SSE 订阅 → URL 参数”的优先级解析任务。入口必须调用原 helper，不能依赖未定义函数。
2. **任务上下文传递不能只依赖 `localStorage`**。监控页的输入框值只有在 `subscribe()` 时才写入 `wf_monitor_thread`；用户填入新 `thread_id` 但尚未订阅时，localStorage 仍可能是旧任务。新页入口必须把原页 helper 的实时结果编码到 URL。
3. **三个 `/latest` 都是全局最近作业，不是按 `thread_id` 查询**。计算作业恢复函数对运行中作业不做任务归属校验；若直接恢复，可能接管另一任务的运行状态。归档恢复函数也存在“当前 thread 为空时不判定不匹配”的边界。页面必须在调用恢复函数前做精确任务匹配。
4. **归档必须有非空 `thread_id`**。`POST /api/console/jianying-content/archive` 明确拒绝缺失或空白 `thread_id`；计算刷新接口允许空值（代表只计算全局资源池），BGM 收割不需要 `thread_id`。三种操作不能共用同一套可空参数规则。
5. **右侧快照详情需要跨标签页同步设计**。原页面的 `renderJianyingSync()` 直接消费计算作业的 `job.snapshot` 并更新 `#jianyingContentDetails`。迁移后原页不再拥有计算作业状态，必须通过 `BroadcastChannel` 接收新页的完成快照，并以 `/latest` 做加载/焦点恢复兜底；同时校验任务归属。
6. **轮询策略不能合并描述**。计算、归档、BGM 的轮询间隔、重试上限、后台降频、取消请求能力并不相同。必须按当前实现分别迁移，不得将 BGM 的 `AbortController` 或后台降频描述成三个作业共有的行为。
7. **CSS 删除范围需要按选择器而不是连续行号执行**。原方案提出删除第 191–230 行附近整段样式，但其中包含原页仍需使用的 `.topbar-actions`。删除整段会破坏原页右侧「创建任务」「节点图视图」和主题按钮的排列。
8. **原页面仍需要保留 `currentJianyingThreadId()` 和右侧详情渲染代码**。原方案将 helper 列入删除项，与新页入口参数传递、原页右侧详情按任务过滤相矛盾。
9. **DOM ID 数量存在文档内部不一致**。实际迁移对象的顶层 ID 是 9 个：3 个按钮、2 个状态 `span`、4 个面板；原文 §6.2 却称“7 个 DOM id”。测试应按 9 个顶层迁移 ID 和各面板全部子 ID 建立契约。
10. **原文测试行号已过时**。本次核验时，`web/tests/jianying_content_sync.test.mjs` 的监控页静态契约从约第 573 行开始；`web/tests/jianying_resource_archive.test.mjs` 对应契约位于约第 184–206 行，而不是原文所列的 636–710、257–279 行。

**推荐实施方式**：保留零后端改动和静态 HTML 入口；将新页的操作区从 52px 导航顶栏中拆出，放在导航栏下方的独立工具栏，以减少窄屏溢出；保留原页 `currentJianyingThreadId()`、右侧详情 renderer 和原页历史/SSE 代码；新页只负责三个作业的按钮、状态、轮询与恢复；使用任务 ID 过滤 `/latest`；用 `BroadcastChannel` 将计算结果快照传回原页。

---

## 1. 需求目标与范围

### 1.1 用户需求

在现有 Workflow Monitor 页面顶部增加「剪映资源更新」入口。点击入口后打开独立页面，将原页面上方的三个剪映操作按钮，以及页面左下方的四个状态面板迁移到新页面，并尽量保持原有视觉样式、顺序、状态展示和前端交互。迁移后，原页面不再保留这些已迁移控件。

原始需求对应关系如下：

| 项目 | 原始控件 / 区块 | 当前 DOM ID | 迁移要求 |
|---|---|---|---|
| 操作 1 | 更新文字/花字/动画 | `btnSyncJianyingContent` | 按钮迁移；状态 `jianyingSyncStatus` 与按钮成组迁移 |
| 操作 2 | 归档当前草稿资源 | `btnArchiveJianyingResources` | 按钮迁移；状态 `jianyingArchiveStatus` 与按钮成组迁移 |
| 操作 3 | 背景音乐收割 | `btnHarvestBgm` | 按钮迁移；状态由 `bgmHarvestPanel` 展示 |
| 面板 1 | 维护关键词表 | `bgmKeywordPanel` | 整块迁移 |
| 面板 2 | 背景音乐收割状态 | `bgmHarvestPanel` | 整块迁移 |
| 面板 3 | 文字/花字/动画计算状态 | `jyComputePanel` | 整块迁移 |
| 面板 4 | 草稿资源归档状态 | `jyArchivePanel` | 整块迁移 |

迁移对象共 **9 个顶层 DOM ID**：

```text
btnSyncJianyingContent
jianyingSyncStatus
btnArchiveJianyingResources
jianyingArchiveStatus
btnHarvestBgm
bgmKeywordPanel
bgmHarvestPanel
jyComputePanel
jyArchivePanel
```

除上述 9 个 ID 外，还必须迁移四个面板内部的全部子 ID、`class`、`aria-*`、`role`、`data-active`、初始文案及脚本依赖。顶层 ID 数量不能代替子元素完整性检查。

### 1.2 四个面板的顺序

新页面必须保持当前源码 DOM 顺序：

1. `#bgmKeywordPanel`：维护关键词表。
2. `#bgmHarvestPanel`：背景音乐收割。
3. `#jyComputePanel`：文字/花字/动画计算。
4. `#jyArchivePanel`：草稿资源归档。

保持现有面板间隔、边框、限高滚动和折叠状态。

### 1.3 明确保留在原页面的内容

以下元素不属于迁移范围：

| 元素 | 原页面处理 |
|---|---|
| `#topbar` 的 `Workflow Monitor` 标题 | 保留 |
| `#threadInput`、`#chip`、`#counts`、`#meta` | 保留；SSE 订阅与计数逻辑不迁移 |
| `.topbar-actions` 中的「创建任务 →」「节点图视图 →」和 `#btnTheme` | 保留 |
| `#history` 整块 | 保留；包含搜索、刷新、清除缓存和历史任务表 |
| `#nodes` 整块 | 保留；包含 `#jianyingContentDetails`、`#resumeBox`、节点状态表 |
| `.jy-details`、`renderJianyingDetails()` 等只读快照详情渲染逻辑 | 保留在原页 |
| `currentJianyingThreadId()` | 保留在原页；入口传参和详情任务匹配还需要它 |
| `localStorage.wf_monitor_theme` | 两页继续共用 |
| `localStorage.wf_monitor_thread` | 两页继续共用；仅作为新页直接访问时的回退值 |
| `localStorage.wf_monitor_bgm_job_id` | BGM 作业原有恢复辅助键，迁移后继续使用同一个 key |

**不得迁移或破坏**原页的 `EventSource`、`subscribe()`、`disconnect()`、`loadHistory()`、历史任务恢复/删除/取消逻辑和人工关卡 UI。

### 1.4 非目标与边界

- 不修改 `monitor_fastapi.py`、`web/api_console.py`、`web/api_workflow.py`。
- 不修改 `web/jianying_content_jobs.py`、`web/jianying_resource_archive_jobs.py`、`web/bgm_harvest_service.py`。
- 不修改 `web/static/*.mjs` 三个纯逻辑模块和 `web/static/workflow_console.mjs`。
- 不修改数据库、作业服务、资源归档核心和工作流逻辑。
- 不增加新的后端路由、数据库字段或作业持久化能力。
- 不把「资源归档」扩展成修改剪映草稿、自动授予 `verified` 或调用剪映客户端的功能。

---

## 2. 源码基线与核验依据

### 2.1 仓库基线

本次通过 GitHub `main` 分支核验到的最近提交：

- Commit：`2d78bbe718839bc39182bfe8d02f358ed7b7a0cc`
- 日期：2026-12-22
- 提交主题：第18期补齐字幕出场动画选取并落地当前草稿资源归档。

本次关键文件当前状态：

| 文件 | 本次核验结果 |
|---|---|
| `web/monitor.html` | 三个按钮、两个顶栏状态文案、四个面板都仍位于原监控页，尚未迁移 |
| `web/static/jianying_resource_update.html` | 当前 `main` 分支不存在（GitHub 文件读取返回 404），可作为新文件新增 |
| `monitor_fastapi.py` | 已挂载 `/static` 目录，可通过静态路径访问新增 HTML |
| `web/static/jianying_content_sync.mjs` | 已实现计算作业状态机、任务 ID 解析、按钮和面板视图、恢复函数 |
| `web/static/jianying_resource_archive.mjs` | 已实现归档作业状态机、按钮/状态/面板视图和恢复函数 |
| `web/static/bgm_harvest.mjs` | 已实现 BGM 作业状态机、退避、隐藏页轮询判定和恢复函数 |
| `web/static/workflow_console.mjs` | 已定义三个作业的 API 路径常量及 `friendlyError` |
| `web/api_console.py` | 已有计算、归档、BGM 作业接口；本方案只调用，不修改 |

### 2.2 关键源码位置

> 下列行号是本次读取 `main` 分支时的定位参考。实施前应再次以本地检出的最新提交运行 `rg -n`，不要把行号当作稳定接口。

| 文件 | 关键位置 | 用途 |
|---|---:|---|
| `monitor_fastapi.py` | 页面路由及静态挂载区，约 130–205 行 | 已有 `/`、`/console`、`/node-map`、`/ai-content`；末尾 `app.mount("/static", StaticFiles(...))` |
| `web/monitor.html` | 11–50 行 | 主题变量、基础页面和顶栏公共 CSS |
| `web/monitor.html` | 112–143 行 | `#jianyingSyncStatus` 与 `.jy-details` 样式；迁移时必须拆分处理 |
| `web/monitor.html` | 144–230 行 | 计算面板、归档、BGM 和关键词表样式；其中 `.topbar-actions` 必须留在原页 |
| `web/monitor.html` | 231–244 行 | 1200/1020/860/760px 响应式规则 |
| `web/monitor.html` | 246–253 行 | `wf_monitor_theme` 首帧主题预置 |
| `web/monitor.html` | 256–272 行附近 | 顶栏按钮、状态 span、`threadInput` 和 `.topbar-actions` |
| `web/monitor.html` | 290–343 行附近 | 四个状态面板 DOM |
| `web/monitor.html` | 346–349 行附近 | `#jianyingContentDetails` |
| `web/monitor.html` | 375–400 行附近 | ES module imports |
| `web/monitor.html` | 427–466 行附近 | DOM 引用常量 |
| `web/monitor.html` | 482–492 行附近 | 三组作业状态、轮询代次、Timer 和 BGM storage key |
| `web/monitor.html` | 608–634 行附近 | `subscribe()` 写入 `wf_monitor_thread`，以及 `liveThreadId` 设置 |
| `web/monitor.html` | 635–647 行附近 | 主题按钮和 `wf_monitor_theme` 存储逻辑 |
| `web/monitor.html` | 1014–1020 行 | `currentJianyingThreadId()`，实际优先级为输入框 → SSE → URL |
| `web/monitor.html` | 1146–1230 行附近 | `renderJianyingDetails()` 及计算面板 renderer |
| `web/monitor.html` | 1232–1253 行 | `renderJianyingSync()` 同时更新按钮状态和右侧快照详情 |
| `web/monitor.html` | 1255–1380 行 | 计算作业轮询、按钮监听、`/latest` 恢复 |
| `web/monitor.html` | 1382–1639 行附近 | BGM 收割、关键词表、轮询、生命周期和初始化恢复 |
| `web/monitor.html` | 1660–1825 行附近 | 归档 renderer、轮询、按钮和 `/latest` 恢复 |
| `web/api_console.py` | 约 1100–1240 行 | 计算和归档 API；归档要求非空 `thread_id` |
| `web/api_console.py` | 约 1240–1320 行 | BGM 收割与关键词表 API |
| `web/jianying_content_jobs.py` | `_new_job`、`_run_job`、`latest_job` | 计算作业在进程内存维护；完成后将快照写入 `job.snapshot`；`latest_job()` 返回全局最近作业 |
| `web/jianying_resource_archive_jobs.py` | `_new_job`、`start_or_attach`、`latest_job` | 归档作业在进程内存维护；`latest_job()` 返回全局最近作业 |
| `web/bgm_harvest_service.py` | 模块说明、`latest_job()` | BGM 作业状态在当前 Python 进程内存；`latest_job()` 返回全局最近作业 |
| `web/tests/jianying_content_sync.test.mjs` | 约 573 行开始的静态契约测试 | 当前仍断言按钮、面板和详情容器存在于 `monitor.html` |
| `web/tests/jianying_resource_archive.test.mjs` | 约 184–206 行 | 当前仍断言归档按钮、面板属于 `monitor.html` 的 `#left` |
| `tests/unit/test_monitor_bgm_harvest_ui.py` | 27–128 行 | 当前仍断言 BGM 按钮、面板、CSS 和 JS 逻辑位于 `monitor.html` |
| `tests/unit/test_monitor_login_gate_ui.py` | 全文件 | 监控页登录关卡 UI 静态契约；本次不预期需要改断言，但必须回归运行 |

### 2.3 关键实现事实

#### A. 新页面可以走静态目录

`monitor_fastapi.py` 末尾已有：

```python
if _STATIC_DIR.is_dir():
    app.mount("/static", StaticFiles(directory=str(_STATIC_DIR)), name="static")
```

因此建议新增：

```text
web/static/jianying_resource_update.html
```

访问地址：

```text
/static/jianying_resource_update.html
```

这是静态文件路径，不是语义化 API 路由。实际部署仍需通过 HTTP 冒烟验证状态码和 `Content-Type`。若未来要求 `/jianying-resource-update` 之类短路径，必须新增后端路由，属于另一个需求。

#### B. 原页任务 ID 解析优先级

当前 helper：

```js
function currentJianyingThreadId() {
  return resolveRequestedThreadId({
    inputValue: threadInput.value,
    liveThreadId,
    urlThreadId: new URLSearchParams(location.search).get("thread_id"),
  });
}
```

`resolveRequestedThreadId()` 的真实优先级是：

```text
输入框(trim 后非空) → 当前 SSE 订阅 liveThreadId → URL thread_id → null
```

当前 `subscribe()` 成功进入订阅流程时才执行：

```js
localStorage.setItem("wf_monitor_thread", tid);
```

所以 `wf_monitor_thread` 代表最近一次订阅保存的任务，不等同于实时输入框值。打开新页的 URL 必须由原页 helper 产生，不能直接读取 localStorage 代替。

#### C. 三种 API 对 thread_id 的规则不同

| 作业 | POST 请求 | `thread_id` 规则 | 说明 |
|---|---|---|---|
| 文字/花字/动画计算 | `POST /api/console/jianying-content/refresh` | 可缺省、`null` 或空串 | 空值表示只读取全局资源池快照 |
| 草稿资源归档 | `POST /api/console/jianying-content/archive` | 必须存在且非空，且需通过 `validate_thread_id` | 缺失/空白请求会被拒绝；页面应提前提示并阻止提交 |
| BGM 收割 | `POST /api/console/bgm/harvest` | 不需要传入 | 操作按服务端当前草稿扫描范围执行，不依赖页面当前任务 ID |

三个 POST 都应保留原来的 CSRF 流程；写请求经 `GET /api/console/csrf` 获取 token，并使用 `X-CSRF-Token`。

#### D. `/latest` 是全局最近作业

当前三个 latest 接口分别调用各自服务的 `latest_job()`：

- `GET /api/console/jianying-content/refresh/latest`
- `GET /api/console/jianying-content/archive/latest`
- `GET /api/console/bgm/harvest/latest`

它们不接收 `thread_id` 参数，也不提供按 thread 过滤的结果。计算和归档作业服务的 `latest_job()` 遍历各自进程内作业顺序，返回最近一个仍保留的作业。

由此得到两个实施规则：

1. 计算和归档恢复前必须比较 `job.thread_id` 与页面当前 `thread_id`；只有严格匹配才允许恢复轮询。
2. BGM 是全局收割作业，没有按当前 thread 过滤的必要，保持原有 latest 恢复语义。

计算模块的 `restoreJobState()` 对终态任务会检查 thread 是否一致，但对运行中任务会直接进入 `SYNCING` 并接管轮询。因此页面层必须先校验，不能依赖该 reducer 单独完成隔离。

归档模块 `restoreArchiveJob()` 只在 `jobTid` 和 `currentTid` 都非空时判断不匹配。页面当前 ID 为空、而 latest 作业有 thread 时，模块不会自动判定为 stale。因此归档恢复也必须先做页面层的严格匹配。

#### E. `job.snapshot` 可以用于原页详情

`web/jianying_content_jobs.py` 的 `_new_job()` 初始化 `snapshot: None`；后台 `_run_job()` 完成 `build_snapshot()` 后会把 `copy.deepcopy(snapshot)` 写入 `job["snapshot"]`。因此 `GET .../refresh/latest` 或按 job ID 查询的响应，在成功/部分成功时可以包含 `job.snapshot`。

原页面当前 `renderJianyingSync()` 会在 snapshot 存在时显示 `#jianyingContentDetails` 并调用 `renderJianyingDetails(snapshot)`。迁移后必须另建跨标签页通知链路，否则新页计算完成不会自动更新原页详情。

#### F. 作业状态是进程内存，不是持久化状态

计算作业、归档作业和 BGM 作业服务均在当前 Python 进程内保存作业状态；服务进程重启后，历史 `job_id` 可能不存在或 `/latest` 返回空。页面需要保留现有 404 文案、陈旧 ID 清理和可重新点击的恢复路径。不得在新文档中把这些作业描述为数据库持久化。

---

## 3. 原方案完整性、一致性和正确性审查

### 3.1 已确认正确、建议保留的设计

| 原方案内容 | 核验结论 | 处理意见 |
|---|---|---|
| 使用 `/static/jianying_resource_update.html`，不新增 FastAPI 路由 | 与当前 `/static` mount 一致 | 保留 |
| 原页面通过新标签页打开新页面 | 可以避免原页 SSE 因同标签页跳转而中断 | 保留为默认方案 |
| 三个按钮及两个状态 span 成组迁移 | 符合当前 DOM 状态关系 | 保留 |
| 四个面板按关键词表、BGM、计算、归档顺序迁移 | 与当前 HTML DOM 顺序一致 | 保留 |
| 保留历史任务 `#history`、节点区 `#nodes`、右侧详情、主题和原页 SSE | 符合迁移边界 | 保留 |
| 三个纯逻辑模块、后端 API 和数据库不修改 | 符合零后端改动要求 | 保留 |
| 新页继续使用 `wf_monitor_theme`、`wf_monitor_bgm_job_id`、`wf_monitor_thread` | 与同源 localStorage 共享机制一致 | 保留，但明确每个 key 的职责 |
| 新页初始化恢复作业并读取 BGM 关键词表 | 与现有页面行为一致 | 保留 |
| 通过静态契约测试验证 DOM 归属变化 | 是此次迁移的必要测试 | 保留并补全 |
| 原页右侧快照详情继续显示 | 是合理的兼容要求 | 保留，但改进跨标签页同步机制 |

### 3.2 必须修正的问题（按优先级）

#### P0-01：新页入口调用未定义函数

- **原方案位置**：§2 的入口按钮脚本。
- **原方案问题**：示例使用 `currentMonitorThreadId()`，但当前 `web/monitor.html` 不存在该函数。当前实际函数名为 `currentJianyingThreadId()`。
- **影响**：点击「剪映资源更新」可能立即抛出 `ReferenceError`，新页面 URL 无法生成，功能入口失效。
- **根因**：方案以语义名称重新命名了 helper，却没有把它作为一个必须实现的代码改动，也没有与源代码核对函数符号。
- **修复方案**：直接调用原有 `currentJianyingThreadId()`；不得再引入 `currentMonitorThreadId()` 作为隐式依赖。
- **验收依据**：静态测试应检查入口 handler 调用 `currentJianyingThreadId()`；并验证不存在未声明的 `currentMonitorThreadId`。

推荐入口实现：

```js
const btnJianyingResourceUpdate = $("btnJianyingResourceUpdate");
btnJianyingResourceUpdate.addEventListener("click", () => {
  const threadId = currentJianyingThreadId();
  const url = new URL("/static/jianying_resource_update.html", location.origin);
  if (threadId) url.searchParams.set("thread_id", threadId);
  window.open(url.href, "_blank", "noopener,noreferrer");
});
```

> `currentJianyingThreadId()` 是原页面模块作用域中的函数，应在同一个 `type="module"` 脚本作用域内接线。新页不要依赖访问原页的 JS 变量。

#### P0-02：只从 localStorage 读取 thread_id 会丢失当前输入

- **原方案位置**：§4.2.2 的 `currentJianyingThreadId()` 替代实现。
- **原方案问题**：新页函数在 URL 没有 thread_id 时才读取 `wf_monitor_thread`。原页面当前任务选择还可能来自 `threadInput.value` 或 `liveThreadId`；其中输入框可以在未按 Enter、未调用 `subscribe()` 时已经改变。
- **影响**：用户当前选择任务 A，但最近一次订阅保存的是任务 B；新页可能错误使用 B。
- **根因**：将“最近一次已订阅 thread”误当成“原页面当前选择 thread”。
- **修复方案**：打开新页时必须从原页面调用 `currentJianyingThreadId()`，把值写入 URL；新页刷新时优先使用 URL。仅在用户直接打开新页、URL 没有 thread_id 时，才用 `wf_monitor_thread` 作为回退值。
- **验收依据**：分别测试“输入框有值但未订阅”“liveThreadId 有值”“URL 有值”“三者均无值”四种情形，核对解析优先级和最终 URL。

新页直接访问时可使用：

```js
function resolveResourcePageThreadId() {
  const urlThreadId = new URLSearchParams(location.search).get("thread_id");
  const fromUrl = resolveRequestedThreadId({
    inputValue: "",
    liveThreadId: null,
    urlThreadId,
  });
  if (fromUrl) return fromUrl;

  try {
    return resolveRequestedThreadId({
      inputValue: localStorage.getItem("wf_monitor_thread") || "",
      liveThreadId: null,
      urlThreadId: null,
    });
  } catch {
    return null;
  }
}
```

该函数只是新页的 URL/localStorage 解析，不得替代原页面的 `currentJianyingThreadId()`。

#### P0-03：`/latest` 作业恢复可能串任务

- **原方案位置**：§4.2.2 所有 `/latest` 初始化恢复；§5.2 的恢复验收。
- **原方案问题**：原方案知道 `/latest` 是“最近一次作业”，但没有把“全局最近作业”与“当前页面任务”之间的匹配规则落实到计算和归档恢复流程。
- **源码依据**：
  - `web/jianying_content_jobs.py::latest_job()` 返回全局最近计算作业。
  - `web/jianying_resource_archive_jobs.py::latest_job()` 返回全局最近归档作业。
  - `restoreJobState()` 对运行中计算作业不做 thread 匹配，直接接管。
  - `restoreArchiveJob()` 仅在 job 和 current thread 均非空时检测不匹配。
- **影响**：新页可能显示另一任务的进度、禁用当前按钮、轮询其他 job，甚至把不属于当前任务的结果展示在页面中。
- **根因**：API `/latest` 是进程级 latest，而 UI 把它当作当前 thread 的 latest。
- **修复方案**：在页面层定义统一的精确匹配规则：

```text
normalize(job.thread_id) === normalize(pageThreadId)
```

只有严格相等时，才调用对应 `restore...` 并启动轮询。两边都为空时，计算作业可按全局资源池模式匹配；一边为空、一边非空，视为不匹配。归档作业必须要求页面 thread 非空。

- **不匹配处理**：不接管轮询、不禁用当前页面按钮；显示“最近一次作业属于其他任务，未恢复到当前页面”的说明。不得把不匹配的 job.snapshot 写入右侧详情。
- **验收依据**：构造 job A 和 job B，分别以 URL A 打开页面；latest 返回 B 时必须不恢复 B；latest 返回 A 时才恢复 A。

#### P0-04：归档按钮缺少 thread_id 时必须阻止提交

- **原方案位置**：§4.2.2 的 thread 解析与归档点击处理。
- **源码依据**：`web/api_console.py` 的 `_parse_jianying_archive_thread_id()` 明确要求请求体中有 `thread_id`，且内容不能是空串；校验失败会返回 400。`beginArchive()` 也会在 thread 为空时进入错误状态。
- **影响**：用户直接访问无参数的新页面时，点击归档必然失败，产生误导性错误状态。
- **根因**：原方案把计算接口和归档接口都当成允许空 thread 的操作。
- **修复方案**：新页初始化后根据 thread 状态处理：
  - thread 非空：归档按钮正常启用。
  - thread 为空：归档按钮禁用或明确显示需要先从 Workflow Monitor 选择任务；不发 POST。
  - 计算按钮：允许空 thread，但提示“当前未选择任务，将只更新全局资源池”。
  - BGM 按钮：不依赖 thread，正常使用原请求体 `{}`。
- **验收依据**：无 thread 打开新页，Network 中不得出现归档 POST；有合法 thread 时 POST body 必须携带对应 `thread_id`。

#### P1-01：原页右侧详情没有完整的跨标签页更新路径

- **原方案位置**：§4.3。
- **原方案问题**：原方案建议原页面在加载、`pageshow`、`focus` 时调用计算 `/latest`，并在 `job.snapshot` 存在时渲染详情，但没有处理全局 latest 被其他任务覆盖的问题，也没有解决原页与新页之间的即时通知。
- **源码依据**：目前 `renderJianyingSync()` 在计算状态变化时同步调用 `renderJianyingDetails(snapshot)`；`job.snapshot` 在后台计算完成后写入 job。latest API 不是按 thread 查询。
- **影响**：原页可能读取到另一个任务的快照；或者当新页计算完成后，原页未能及时更新；如果 latest 后续被其他任务覆盖，单靠 GET latest 也无法保证拿到原任务快照。
- **根因**：把原来同一个页面中的直接函数调用拆成两个页面，却没有建立跨文档状态通道。
- **修复方案**：
  1. 新页创建同名 `BroadcastChannel`，计算任务完成且 `job.snapshot` 存在时，发布 `{type, thread_id, snapshot}` 消息。
  2. 原页监听该 channel；仅当消息 `thread_id` 与原页当前 `currentJianyingThreadId()` 完全一致时，调用现有 `renderJianyingDetails(snapshot)` 更新 `#jianyingContentDetails`。
  3. 原页仍在初始加载时主动调用一次 `GET /api/console/jianying-content/refresh/latest`；之后在 `pageshow` 和 `focus` 触发轻量刷新。
  4. GET latest 返回后同样严格校验 `job.thread_id`；只有精确匹配且存在 `job.snapshot` 才更新详情。
  5. 对重复的 `pageshow`/`focus` 请求使用 in-flight 标记或序号，防止较旧响应覆盖新响应。
  6. `pagehide` 时移除监听并关闭 channel；如请求支持 AbortController，则取消尚未完成的只读请求。
- **边界**：BroadcastChannel 能保证当前仍打开的原页收到新页的计算结果；如果原页已关闭，且服务端全局 latest 已被另一任务覆盖，则在不增加后端按 thread 查询接口、不持久化快照的前提下，无法保证恢复更早的某个任务快照。此限制必须在验收/风险中明确。
- **验收依据**：原页与新页同时打开，任务 A 计算完成后原页右侧更新为 A；再让任务 B 成为 latest，A 的详情不能被 B 覆盖。

#### P1-02：轮询策略在原方案中被错误合并

- **原方案位置**：§5.2。
- **原方案问题**：原方案将“退避、代次 seq、404、最多 3 次重试、visibilitychange 后台降频、pagehide/beforeunload 清理、AbortController”描述成所有作业通用行为。当前源码并非如此。
- **当前实现差异**：

| 作业 | 正常间隔 | 失败处理 | 后台标签页降频 | 请求取消 | 生命周期清理 |
|---|---:|---|---|---|---|
| 文字/花字/动画计算 | `JIANYING_JOB_POLL_MS = 600ms` | 非 404 错误最多累计 3 次失败（首次 + 最多 2 次重试），重试延时 1500ms；404 立即停止并提示重新点击 | 当前未实现 `visibilitychange` 降频 | 当前轮询 fetch 未使用 `AbortController` | 代次 `jianyingPollSeq` 防止旧结果覆盖；当前代码未注册独立的 `pagehide`/`beforeunload` 清理 handler |
| 草稿资源归档 | `JIANYING_ARCHIVE_POLL_MS = 1200ms` | 非 404 错误最多累计 3 次失败（首次 + 最多 2 次重试），重试延时 1500ms；404 立即停止 | 当前未实现 `visibilitychange` 降频 | 当前轮询 fetch 未使用 `AbortController` | `pagehide`、`beforeunload` 递增 `archivePollSeq` 并清理 Timer |
| BGM 收割 | `800ms` | 采用 `1500/3000/5000ms` 退避；当前没有 3 次失败上限，非 404 错误会继续按封顶延时重试；404 清理陈旧 job ID | 已实现；隐藏时至少 2000ms，恢复可见后尽快轮询 | 已使用 `AbortController` | `visibilitychange`、`pagehide`、`beforeunload`；清理时递增 `bgmPollSeq` 并 abort 当前请求 |

- **影响**：若照原方案统一添加/删除重试和清理逻辑，会改变现有用户可见行为，或引入错误的测试预期。
- **根因**：方案按“作业能力清单”归纳，而非逐一核对每个作业的具体实现。
- **修复方案**：迁移现有函数时逐段保留各自策略，不做跨作业抽象合并。任何新增 AbortController、重试限制或后台降频均属于行为变更，应另行说明并补测试；本次不建议顺手改造。
- **验收依据**：分别模拟网络错误和 404，核对三类作业的轮询次数、间隔、按钮状态、存储 key 和卸载行为。

#### P1-03：删除 CSS 连续区间会误删原页面仍需的样式

- **原方案位置**：§4.1 CSS 删除项。
- **原方案问题**：第 191–230 行附近除了 BGM 相关样式，还包含：

```css
.topbar-actions{ display:flex; align-items:center; gap:10px; margin-left:auto; }
```

原页面仍保留创建台、节点图和主题按钮，因此仍需要 `.topbar-actions`。
- **影响**：误删后原页顶部右侧按钮组不再靠右排列，布局与响应式样式可能变化。
- **根因**：按连续行号描述删除范围，未按 selector 所有权拆分。
- **修复方案**：按 CSS selector 删除迁移样式；`.topbar-actions` 必须保留在原页。新页如果有自己的操作栏，应使用独立 class，不复用或覆盖原页顶栏布局规则。
- **验收依据**：原页 CSS 中仍存在 `.topbar-actions`，并验证创建任务、节点图、主题按钮的顺序与右对齐。

#### P1-04：删除 `currentJianyingThreadId()` 与右侧详情逻辑相冲突

- **原方案位置**：§4.1 JS 删除项。
- **问题**：原方案把 `currentJianyingThreadId()` 列入删除项，但 §2 入口按钮又需要获取当前 thread，§4.3 又需要按当前 thread 过滤右侧详情。
- **影响**：入口传参和原页详情更新均失去统一任务上下文来源。
- **修复方案**：保留原页 helper；迁移出去的是三个作业的按钮/面板状态和轮询逻辑，不是任务上下文解析。新页实现独立的 URL/localStorage 解析函数。
- **验收依据**：原页入口和右侧详情刷新仍能调用 `currentJianyingThreadId()`；新页不得访问原页面 DOM。

#### P1-05：迁移 ID 数量与测试说明不一致

- **原方案位置**：§5.1、§6.2。
- **问题**：§5.1 涉及 3 个按钮、2 个状态 span 和 4 个面板，共 9 个顶层 ID；§6.2 写成“7 个 DOM id”。
- **影响**：测试可能漏验两个状态 span 或某个按钮/面板，造成 DOM 迁移不完整。
- **修复方案**：以本计划 §1.1 的 9 个顶层 ID 为准，并针对每个面板验证全部子 ID、ARIA 属性和初始文案。不要仅通过 ID 数量断言通过。
- **验收依据**：测试逐个断言 9 个顶层 ID 在新页存在、原页不存在，并检查所有子 ID 的父子归属。

#### P1-06：静态契约测试位置和断言范围已变化

- **原方案位置**：§6.1。
- **核验结果**：
  - `web/tests/jianying_content_sync.test.mjs` 的监控页静态契约当前约从第 573 行开始，仍检查 `monitor.html` 中按钮、计算面板、详情容器和响应式规则。
  - `web/tests/jianying_resource_archive.test.mjs` 的归档静态契约当前约在第 184–206 行。
  - `tests/unit/test_monitor_bgm_harvest_ui.py` 第 27–128 行仍检查原页的 BGM 按钮和面板。
- **影响**：按原文行号修改测试容易定位错误；若只迁移按钮断言而未迁移对应的 JS block 边界断言，测试仍会失败或覆盖不足。
- **修复方案**：实施前用 `rg` 搜索全部 ID、注释锚点、API 常量和作业函数，逐条修改引用；测试按“新页正向契约 + 原页反向隔离契约”重写。
- **验收依据**：迁移后所有静态测试不再错误要求这些控件位于 `monitor.html`，同时保证历史/SSE/登录关卡 UI 合约仍存在。

#### P1-07：新页工具区放入单行 52px 顶栏存在窄屏溢出风险

- **原方案位置**：§4.2.1、§5.1。
- **问题**：新页顶栏若同时承载页面标题、返回链接、主题按钮、3 个操作按钮和 2 个状态文本，固定 `height:52px`、`white-space:nowrap` 与现有响应式规则未必能同时成立。
- **影响**：1020/860/760px 断点下可能挤压控件、溢出或出现横向滚动。
- **修复方案**：新页保留 52px 导航顶栏，只放标题、返回链接、主题按钮；三个操作按钮及其状态 span 放在其下方的 `#resourceToolbar` 操作栏，按原相对顺序排列。操作栏允许换行或在窄屏堆叠；四个状态面板仍按原顺序纵向排列。原页只增加入口按钮，且应在各断点验证顶栏不溢出。
- **验收依据**：至少在 1920px、1200px、1020px、860px、760px 和窄手机宽度检查，无横向滚动、按钮不重叠、状态文案可读。

#### P2-01：截图映射无法独立复核

- **原方案位置**：§1 截图解读。
- **问题**：原 MD 提及 `Clipboard_Screenshot.png`，但本次附件只包含 MD 文档，没有截图文件。
- **影响**：本次能够根据文档描述和当前 DOM 验证按钮、面板存在及 DOM 顺序，但不能独立验证红色手绘圈是否只覆盖四个面板、是否包含其他左下方内容。
- **修复方案**：本计划按原 MD 映射执行，即迁移四个面板，不迁移 `#history`。如验收必须逐像素对照截图，实施前将原始截图补入任务附件。
- **状态**：截图具体圈选范围待确认；不得据此擅自把历史任务表也迁移。

#### P2-02：原文“自动按 text/html 提供”仍需 HTTP 验证

- **原方案位置**：§2。
- **问题**：静态挂载存在，目标文件目前不存在；实际新文件部署后的 HTTP 状态码、Content-Type 和缓存行为还没有运行验证。
- **修复方案**：新增文件后访问 `/static/jianying_resource_update.html`，检查 HTTP 200 和 `Content-Type: text/html`；不新增后端路由。
- **状态**：代码结构支持该落地方式，实际部署行为待冒烟验证。

### 3.3 需要从原方案中澄清的用语

1. 原文“最多 3 次重试”对计算和归档不精确：当前代码是最多 3 次连续失败（首次失败 + 最多 2 次重试），不是首次请求失败后再重试 3 次。
2. 原文“AbortController、visibilitychange 后台降频”只适用于 BGM 当前实现；计算与归档没有同样的 AbortController/后台降频行为。
3. 原文“保留所有 7 个 DOM id”应改为“9 个顶层迁移 ID + 全部子 ID”。
4. 原文中 `/latest`“服务端为权威”只能表示服务端作业表是状态来源，不能表示该结果属于当前 URL 的任务。
5. 原文“状态同步”应区分同源 localStorage 的持久共享、BroadcastChannel 的跨标签即时消息，以及 GET latest 的服务端恢复；三者不是同一种机制。

---

## 4. 根因分析

### 4.1 页面结构与作业逻辑耦合在同一 HTML

当前 `monitor.html` 同时承载：

- 页面导航、历史任务、SSE 订阅和节点状态；
- 剪映计算作业按钮、状态、面板和轮询；
- 资源归档按钮、状态、面板和轮询；
- BGM 收割按钮、面板、关键词表和轮询；
- 右侧快照详情渲染。

相关 DOM 引用、状态变量和逻辑函数在一个 `type="module"` 中。简单移动 HTML 会造成 `document.getElementById()` 返回 null；简单删除 JS 又会丢失原页面右侧详情更新。

**根因**：UI 控件归属与状态机归属没有独立页面边界。此次必须同时迁移 DOM、CSS、imports、变量、render、轮询和恢复逻辑，而非仅移动标签。

### 4.2 页面选择的任务上下文存在多个来源

原页面当前选择 thread 可能来自输入框、live SSE 订阅或 URL；`localStorage` 只在订阅时写入。新页只有 URL 和 localStorage，没有原页的输入框和 liveThreadId。

**根因**：原页上下文和新页上下文的数据来源不同，不能直接复制同一个 helper 的空参数调用。

### 4.3 `/latest` 接口是全局作业状态

当前作业服务采用进程内作业表及全局作业顺序；latest 没有 thread 查询参数。UI 若忽略任务归属，就会把其他任务的最新状态恢复到当前页面。

**根因**：作业查询 API 的范围是“最近一次”，UI 需求却是“当前 thread 对应作业”。在不改后端的限制下，只能通过前端精确校验过滤，不能把 latest 当成 thread-scoped endpoint。

### 4.4 快照详情由同页函数调用隐式联动

现有 `renderJianyingSync()` 一边更新顶栏按钮与状态，一边把 `jianyingSyncState.snapshot` 渲染到右侧详情。拆页后两个职责分离，若没有跨页消息，原页不会知道新页已经产生了快照。

**根因**：现有联动依赖同一 JS 模块中的共享状态，并没有显式的跨标签页通信协议。

### 4.5 CSS 和静态测试依赖原页面位置

原有 CSS 既包含迁移控件样式，也包含仍需留在原页的公共顶栏样式；静态测试直接搜索 `monitor.html` 的 DOM 与脚本注释区间。

**根因**：CSS/测试以原文件的物理位置作为契约，而不是以“控件属于哪个页面”的功能契约作为验证目标。

---

## 5. 修复目标与设计决策

### 5.1 修复目标

- 在 Workflow Monitor 顶栏新增「剪映资源更新」入口。
- 新页面通过现有 `/static` 静态挂载访问，不改后端。
- 三个操作按钮、两个对应状态文案和四个面板完整迁移。
- 新页保留原有状态机、API 路径、文案、安全渲染、轮询和恢复规则。
- 原页保留历史任务、SSE、节点状态、人工关卡、主题和右侧详情。
- 新页运行期间不启动 SSE，不读取或修改历史任务列表，不触发工作流。
- 原页能够接收新页产生的当前任务快照，并在重新聚焦时做只读恢复。
- 测试断言从“元素在 monitor.html”升级为“元素在新页且不在原页”。

### 5.2 页面与文件边界

本次计划修改范围：

```text
web/monitor.html                                  # 原页增加入口；移除剪映操作 UI/作业逻辑；保留右侧详情
web/static/jianying_resource_update.html          # 新增剪映资源更新页面
web/tests/jianying_content_sync.test.mjs          # 更新计算静态契约
web/tests/jianying_resource_archive.test.mjs      # 更新归档静态契约
web/tests/bgm_harvest.test.mjs                    # 如存在页面级契约，按 rg 搜索结果更新；纯逻辑测试保留
 tests/unit/test_monitor_bgm_harvest_ui.py         # 更新 BGM 页面归属契约
 tests/unit/test_monitor_login_gate_ui.py          # 原则上不改，只回归验证
```

> 测试文件列表以实施前 `rg` 全仓搜索为准；不得仅依据本表漏掉其他引用迁移 ID 的测试。

不修改：

```text
monitor_fastapi.py
web/api_console.py
web/api_workflow.py
web/static/workflow_console.mjs
web/static/jianying_content_sync.mjs
web/static/jianying_resource_archive.mjs
web/static/bgm_harvest.mjs
web/jianying_content_jobs.py
web/jianying_resource_archive_jobs.py
web/bgm_harvest_service.py
数据库与作业逻辑
```

### 5.3 页面结构设计

#### 原页面

- `#topbar` 保留 `Workflow Monitor`、线程输入框、连接状态、counts/meta、创建台、节点图和主题按钮。
- 增加 `#btnJianyingResourceUpdate`，建议放在标题之后；若桌面宽度布局更合适，也可以放在右侧动作组，但必须保持明显、可见且可键盘操作。
- 删除三组剪映操作控件及四个状态面板。
- 保留 `#history`、`#nodes`、`#jianyingContentDetails`。
- 保留 `.topbar-actions` CSS；只删除明确属于迁移控件的 CSS selector。

#### 新页面

建议采用两层顶部结构，解决 52px 顶栏空间不足：

1. **导航顶栏**：标题「剪映资源更新」、返回 Workflow Monitor 链接、主题按钮；保持约 52px 高度和原双主题视觉。
2. **操作工具栏 `#resourceToolbar`**：三个按钮及状态文案，保持原按钮相对顺序：
   - `#btnSyncJianyingContent` + `#jianyingSyncStatus`
   - `#btnArchiveJianyingResources` + `#jianyingArchiveStatus`
   - `#btnHarvestBgm`
3. **主内容区域**：四个 section 按原 DOM 顺序纵向排列。
4. **任务上下文提示**：显示新页 URL 解析出的 `thread_id`；无值时显示“未选择任务”。不在新页创建 SSE 输入框。

工具栏允许在窄屏换行或堆叠，不能为了维持 52px 高度而裁切状态文案。

### 5.4 主题与 CSS 约束

- 新页复制 `:root`、`html[data-theme="light"]`、基础字体和必要顶栏样式。
- 保留原有 `localStorage.wf_monitor_theme` key；不另建 theme key。
- 迁移 `#jianyingSyncStatus`、计算面板、归档按钮/状态/面板、BGM 按钮/面板、关键词表及其子 class 样式。
- 原页 `.jy-details`、`.jy-details-body`、`.jy-section`、`.jy-kv`、`.jy-list`、`.jy-branch`、`.jy-table`、`.jy-badge` 继续保留。
- 原页 `.topbar-actions` 必须保留，不能按大段连续行号删除。
- 所有新增颜色使用现有 CSS 变量：`--bg`、`--panel`、`--text`、`--muted`、`--border`、`--st-*`、`--chip-*-text`、`--err-text`。
- 原有面板约束必须保持：

| 面板 | 原有约束 | 新页要求 |
|---|---|---|
| `#bgmKeywordPanel` | `max-height:150px; overflow:auto` | 保留 |
| `#bgmHarvestPanel` | `max-height:200px; overflow:auto` | 保留 |
| `#bgmHarvestPanel[data-active="false"]` | `max-height:40px; overflow:hidden` | 保留 |
| `#jyComputePanel` | `max-height:220px; overflow:auto` | 保留 |
| `#jyArchivePanel` | `max-height:220px; overflow:auto` | 保留 |

- 保留 1200/1020/860/760px 的响应式覆盖思路；新页按导航栏、工具栏和面板自身布局制定对应规则。

### 5.5 页面间任务上下文规则

原页入口必须调用原有 `currentJianyingThreadId()` 并将结果放入 URL：

```text
/static/jianying_resource_update.html?thread_id=<encodeURIComponent(threadId)>
```

新页解析顺序：

1. URL `thread_id`；
2. URL 缺失时，回退 `localStorage.wf_monitor_thread`；
3. 两者均无时为 `null`。

新页不得读取原页 DOM，也不得尝试直接访问原页的 `threadInput` 或 `liveThreadId`。

各操作 thread 规则：

| 操作 | 页面无 thread_id 时 |
|---|---|
| 更新文字/花字/动画 | 可继续，按现有 API 语义只读取全局资源池；必须向用户显示明确提示 |
| 归档当前草稿资源 | 禁止提交，显示需要从监控页选择/订阅任务的提示 |
| 背景音乐收割 | 正常执行，不传 thread_id |

### 5.6 作业恢复与跨任务隔离

初始化时分别调用三个 latest API，但恢复规则不同：

- **计算**：仅在 `job.thread_id` 与新页当前 thread 严格相等时调用 `restoreJobState()`；不匹配时显示陈旧作业提示，不启动轮询。
- **归档**：仅在 job 和页面 thread 均存在且相等时调用 `restoreArchiveJob()`；不匹配或页面 thread 为空时不接管、不轮询。
- **BGM**：保持 `restoreFromLatest()` 的全局恢复语义；继续保存/清理 `wf_monitor_bgm_job_id`。

匹配规则必须覆盖：

| job.thread_id | 页面 thread_id | 结果 |
|---|---|---|
| `A` | `A` | 匹配，可恢复 |
| `A` | `B` | 不匹配，不恢复、不轮询 |
| `A` | `null` | 不匹配，不恢复、不轮询 |
| `null` | `A` | 不匹配，不恢复、不轮询 |
| `null` | `null` | 计算作业属于全局资源池，可恢复；归档不应出现此组合 |

### 5.7 原页面右侧快照详情桥接

原页保留以下逻辑：

- `#jianyingContentDetails`、`#jianyingDetailsSummary`、`#jianyingDetailsBody`。
- `.jy-details` 系列 CSS。
- `escapeHtml()`、`fmtUs()`、`jyBadge()`、`renderJyTextBranch()`、`renderJyFlowers()`、`renderJyAnimations()`、`renderJyAssociations()`、`renderJianyingDetails()`。
- `currentJianyingThreadId()`。

新增跨标签页消息机制（前端实现，不增加后端接口）：

```js
const JIANYING_SNAPSHOT_CHANNEL = "wf-monitor-jianying-snapshot";
```

新页计算完成：

```js
channel.postMessage({
  type: "jianying_snapshot_updated",
  thread_id: job.thread_id ?? null,
  snapshot: job.snapshot,
});
```

原页接收时：

1. 校验 `type`、`snapshot` 对象结构和 `thread_id`。
2. 比较消息 thread 与 `currentJianyingThreadId()`，不一致时丢弃，不覆盖右侧详情。
3. 一致时显示 `#jianyingContentDetails`，更新 summary，调用现有 `renderJianyingDetails(snapshot)`。
4. 页面 `pagehide` 时释放 channel。

原页初始化和聚焦恢复：

- 页面模块初始化后主动执行一次只读 latest 查询。
- 监听 `window.pageshow` 和 `window.focus`；回到原页时重新执行轻量 latest 查询。
- 只有 `job.snapshot` 存在且 `job.thread_id` 与当前 thread 精确匹配才渲染。
- GET latest 失败、job 为空或任务不匹配时，不清除现有可用快照。
- 用 in-flight guard 或 request sequence 防止初始请求、pageshow 和 focus 重叠返回时旧响应覆盖新响应。

不得让原页重新接管计算按钮、计算面板或计算轮询；原页只接收快照并展示。

---

## 6. 详细执行步骤

### 阶段 0：实施前基线确认

1. 更新本地 `main` 并记录实际 HEAD SHA；确保与本文源码基线一致或已重新核验差异。
2. 确认 `web/static/jianying_resource_update.html` 不存在；若已被其他提交新增，先审查并合并，不得覆盖。
3. 在本地执行以下搜索，列出所有会受迁移影响的代码与测试引用：

```bash
rg -n 'btnSyncJianyingContent|jianyingSyncStatus|btnArchiveJianyingResources|jianyingArchiveStatus|btnHarvestBgm|bgmKeywordPanel|bgmHarvestPanel|jyComputePanel|jyArchivePanel|currentJianyingThreadId|renderJianyingSync|renderArchivePanel|renderBgmHarvest' web tests
```

4. 记录以下块的完整起止位置：HTML DOM、CSS selector、module imports、DOM references、状态变量、点击 handler、轮询函数、初始化恢复函数、unload/visibility handlers。
5. 保存实施前 `monitor.html` 与受影响测试文件的 diff 基线，确保可回退。
6. 确认本轮没有任何后端需求；如发现需要修改后端才能满足的新要求，标记为待另行决策，不在本次实施中扩大范围。

### 阶段 1：新增静态页面骨架

新增文件：

```text
web/static/jianying_resource_update.html
```

实施要求：

1. 使用 `<!doctype html>`、`<html lang="zh-CN">`、UTF-8 和 viewport meta。
2. 标题设为「剪映资源更新」。
3. 复制双主题变量和必要公共样式；保留首帧主题预置逻辑：读取 `localStorage.wf_monitor_theme`。
4. 导航顶栏提供「剪映资源更新」、`← 返回 Workflow Monitor`、`#btnTheme`。
5. 返回链接按页面 thread_id 构造：有值时跳转 `/?thread_id=<encoded>`，无值时跳转 `/`。
6. 创建 `#resourceToolbar`，按原顺序放入三个按钮及两个状态 span。
7. 按原顺序复制四个面板 DOM，完整保留子 ID、初始文案、`aria-*`、`role`、`data-active` 和 `hidden` 属性。
8. 增加任务上下文提示区域；不要复制原页 `#threadInput`、`#chip`、`#counts`、`#meta`、`#history` 或 `#nodes`。
9. 不在新页增加 EventSource、历史任务和节点状态相关代码。

### 阶段 2：迁移 CSS

1. 将 `#jianyingSyncStatus` 及状态 class 样式迁移到新页。
2. 将计算面板 `#jyComputePanel`、badge、progress、categories、issues、result 等样式迁移到新页。
3. 将归档按钮、`#jianyingArchiveStatus`、`#jyArchivePanel` 及 badge 样式迁移到新页。
4. 将 BGM 按钮、`#bgmHarvestPanel`、关键词表及 `.bgm-*` 样式迁移到新页。
5. 将相关响应式规则迁移并按新页面结构重写；不能机械复制包含 `#threadInput`、`#counts`、原页 `.topbar-actions` 的整段媒体查询。
6. 原页保留 `.jy-details` 系列样式和 `.topbar-actions`。
7. 删除原页中只属于迁移控件的 selector；禁止按完整行号区间删除。
8. 对比两页 dark/light 主题，确保四个面板无硬编码新主题色。

### 阶段 3：迁移 JavaScript imports、DOM 引用与状态

新页使用与当前 `monitor.html` 对应的纯逻辑模块：

```js
import { CONSOLE_API_PATHS, friendlyError } from "/static/workflow_console.mjs";
import {
  JIANYING_JOB_POLL_MS, applyJobSnapshot, applyRefreshStarted, applySyncFailure,
  beginSync, buildSyncPayload, createJianyingSyncState, getComputePanelView,
  getSyncButtonView, isJobTerminal, resolveRequestedThreadId, restoreJobState,
} from "/static/jianying_content_sync.mjs";
import {
  JIANYING_ARCHIVE_POLL_MS, applyArchiveFailure, applyArchiveJobSnapshot,
  applyArchiveStarted, beginArchive, buildArchivePayload, createArchiveState,
  getArchiveButtonView, getArchivePanelView, getArchiveStatusView,
  isArchiveJobTerminal, restoreArchiveJob,
} from "/static/jianying_resource_archive.mjs";
import {
  applyHarvestFailure, applyHarvestStarted, applyJobSnapshot as applyBgmJobSnapshot,
  applyPollError, beginHarvest, createBgmHarvestState, getBgmHarvestButtonView,
  getBgmHarvestPanelView, getPollDelayMs, isHarvestBusy, markPollStarted,
  restoreFromLatest, shouldSchedulePoll,
} from "/static/bgm_harvest.mjs";
```

具体导入以当前源文件实际使用为准；不得保留无用导出，也不得漏掉任何在迁移代码中使用的 symbol。

新页按原逻辑迁移：

- `$()`、必要的 `escapeHtml()`、`ensureCsrf()`、`postJson()`。
- `jianyingSyncState`、`archiveState`、`bgmHarvestState`。
- `jianyingPollSeq`/`Timer`、`archivePollSeq`/`Timer`、`bgmPollSeq`/`Timer`/`Controller`。
- `BGM_JOB_STORAGE_KEY = "wf_monitor_bgm_job_id"`，不得改名。
- 计算的 `renderJyComputePanel()`、`renderJianyingSync()`（新页版本只负责新页按钮/状态/面板，不更新原页 DOM）。
- BGM 的 `saveBgmJobId()`、`clearSavedBgmJob()`、`renderBgmKeywordTable()`、`renderBgmHarvest()`。
- 归档的 `renderArchivePanel()`。

注意：`fmtUs()`、`jyBadge()` 和右侧详情渲染函数留在原页，不必复制到新页，除非新页实际也展示快照详情。

### 阶段 4：迁移三组作业请求、轮询和恢复

#### 4.1 计算作业

保留当前流程：

1. 点击按钮时调用 `beginSync(state, pageThreadId)`，防止重复提交。
2. 用 `buildSyncPayload(pageThreadId)` POST 到 `CONSOLE_API_PATHS.refreshJianyingContent`。
3. 使用 `applyRefreshStarted()` 更新状态。
4. 非终态 job 按 600ms 正常间隔轮询。
5. 每次 fetch 后检查 `seq`，避免旧请求覆盖新状态。
6. 404 立即显示“计算状态已丢失（服务可能已重启），请重新点击”。
7. 其他错误累计最多 3 次连续失败（首次 + 最多 2 次重试），后续重试间隔 1500ms。
8. 终态调用 `applyJobSnapshot()`，渲染按钮、状态、分类、issues、结果。
9. `job.snapshot` 存在时通过 BroadcastChannel 发布给原页。
10. 初始化 GET `/latest` 时先做 thread 严格匹配，再调用 `restoreJobState()`；只有匹配且非终态时启动轮询。
11. 空 thread 允许运行全局资源池计算，按钮提示必须说明其行为。

#### 4.2 BGM 收割与关键词表

保留当前流程：

1. 点击按钮调用 `beginHarvest()`；BGM POST body 仍为 `{}`。
2. 使用 `postJson(CONSOLE_API_PATHS.harvestBgm, {})` 发起作业。
3. 收到 job_id 后保存到 `wf_monitor_bgm_job_id`。
4. 使用 `getPollDelayMs(state, { hidden })` 决定轮询间隔。
5. 维持正常 800ms、退避 1500/3000/5000ms、隐藏时至少 2000ms 的策略。
6. 继续使用 `AbortController`；保留 `visibilitychange`、`pagehide`、`beforeunload` 清理。
7. 404 或 job 状态无效时清除陈旧 ID；网络错误沿用当前封顶退避策略，不擅自增加 3 次重试上限。
8. 初始化 GET `/api/console/bgm/harvest/latest`，调用 `restoreFromLatest()`，按原代码决定是否接管轮询和保存 job ID。
9. 初始化 GET `/api/console/bgm/keywords`，调用 `renderBgmKeywordTable()`。
10. 作业结果包含 `keyword_table` 和 `added_keywords` 时，立即刷新关键词表。
11. 异常列表继续使用 DOM 节点 + `textContent`，不能将服务端文案拼入未转义 HTML。

#### 4.3 资源归档

保留当前流程：

1. 点击按钮前检查 `pageThreadId` 非空；为空时不发请求并显示引导文案。
2. 使用 `beginArchive(state, pageThreadId)`。
3. 用 `buildArchivePayload(pageThreadId)` POST 到 `CONSOLE_API_PATHS.archiveJianyingResources`。
4. 继续使用 `applyArchiveStarted()`、`applyArchiveJobSnapshot()`、`applyArchiveFailure()`。
5. 正常轮询 1200ms；失败重试间隔 1500ms；最多 3 次连续失败（首次 + 最多 2 次重试）；404 立即停止。
6. 保留 `archivePollSeq`、Timer 和 `pagehide`/`beforeunload` 清理；当前实现没有 AbortController 或 visibilitychange 降频，本次不要虚构或要求必须保留不存在的能力。
7. 初始化 GET `/api/console/jianying-content/archive/latest` 后，只有 job.thread_id 与当前 thread 精确匹配才调用 `restoreArchiveJob()` 并接管轮询。
8. 对不匹配的 latest 作业显示 stale notice，不接管、不禁用当前任务操作。
9. 归档结果继续显示候选数、新增、更新、未变化、跳过、失败和 issues。
10. 保留归档语义提示：只写项目 `resource/`；不修改剪映草稿；不自动授予 `verified`；归档成功不代表剪映能够渲染该资源。

### 阶段 5：原页面拆除与详情桥接

#### 5.1 原页面新增入口

1. 在原页顶部新增 `#btnJianyingResourceUpdate`。
2. 点击时调用现有 `currentJianyingThreadId()`。
3. 使用 `new URL()` 和 `searchParams.set()` 构造安全 URL；不要手工拼接未经编码的 thread_id。
4. 使用 `window.open(..., "_blank", "noopener,noreferrer")` 新标签页打开。
5. 原页面不因点击入口而关闭 SSE、刷新页面或重新订阅。

#### 5.2 原页面删除项

从 `web/monitor.html` 移除：

- DOM：`#btnSyncJianyingContent`、`#jianyingSyncStatus`、`#btnArchiveJianyingResources`、`#jianyingArchiveStatus`、`#btnHarvestBgm`。
- DOM：`#bgmKeywordPanel`、`#bgmHarvestPanel`、`#jyComputePanel`、`#jyArchivePanel` 四个 section 整块。
- 这些被迁移控件的 DOM 引用常量和作业状态变量。
- 计算、BGM、归档的 render、poll、click handler、latest/keywords 初始化代码。
- 只服务于迁移面板的 CSS selector。

必须保留：

- `currentJianyingThreadId()`。
- `resolveRequestedThreadId` 的 import（如果 helper 继续使用该函数）。
- `#jianyingContentDetails` DOM、`.jy-details` CSS、快照 renderer。
- `CONSOLE_API_PATHS` 中原页其他业务仍需使用的 import。
- `.topbar-actions`、主题切换、历史任务和 SSE 代码。

#### 5.3 原页右侧详情更新

1. 删除原页旧 `renderJianyingSync()` 中对按钮和计算面板的更新职责；右侧详情 renderer 独立保留。
2. 建立 BroadcastChannel 消息监听，校验任务 ID 后渲染快照。
3. 建立 `refreshMonitorJianyingDetails()`，GET 计算 `/latest` 并仅渲染任务 ID 匹配的 `job.snapshot`。
4. 在模块初始化后主动执行一次；监听 `pageshow` 和 `focus`。
5. 加入并发保护，避免同时 focus/pageshow 触发的旧响应覆盖新结果。
6. 如果 latest job 归属其他任务，不覆盖现有详情；如需显示提醒，使用独立轻量状态文案，不污染快照正文。
7. 不在原页恢复计算按钮、计算面板或开始计算轮询。

### 阶段 6：更新静态契约测试

实施前先用 `rg` 搜索所有迁移 ID。至少处理以下测试：

#### `web/tests/jianying_content_sync.test.mjs`

- 原断言：按钮、`#jianyingSyncStatus`、`#jyComputePanel` 属于 `monitor.html`。
- 新断言：上述 DOM 属于 `web/static/jianying_resource_update.html`。
- 原页反向断言：不再包含已迁移 ID。
- 原页正向断言：保留 `#jianyingContentDetails`、`.jy-details`、`currentJianyingThreadId()` 和新的入口按钮。
- 模块纯逻辑测试不变。
- 增加 latest 任务不匹配时不恢复运行中作业的页面层契约测试。

#### `web/tests/jianying_resource_archive.test.mjs`

- 原断言：归档按钮和 `#jyArchivePanel` 在 `monitor.html` 的 `#left`。
- 新断言：按钮、状态、面板在新页面。
- 增加原页不含归档按钮/状态/面板 ID 的反向断言。
- 保留 API 路径、状态机、`restoreArchiveJob()` 纯逻辑测试。
- 增加 current thread 为空、latest job 有 thread 的页面层隔离测试。

#### `tests/unit/test_monitor_bgm_harvest_ui.py`

- `_topbar_block()` 不再要求 `btnHarvestBgm` 在原页。
- `_bgm_block()` 应读取新页面中的 BGM 逻辑区块；不要依赖旧页面的注释边界。
- BGM 面板所有 DOM ID、`role="progressbar"`、`aria-valuenow`、`data-active="false"` 应在新页验证。
- 新页仍应包含 `wf_monitor_bgm_job_id`、`GET /latest`、`GET /keywords`、`AbortController`、visibilitychange 和 unload 清理。
- 原页只增加 `#btnJianyingResourceUpdate`；不得再包含 `#btnHarvestBgm` 或 `#bgmHarvestPanel`。

#### `tests/unit/test_monitor_login_gate_ui.py`

- 原则上不改。
- 回归确认 `#resumeBox`、登录关卡拒绝提交、创建台引导、关卡读取失败保守状态等行为仍在原页。

#### 新增建议契约

- 新页路径和文件存在。
- 新页 9 个顶层迁移 ID 全部存在；四个面板子 ID 全部存在。
- 原页 9 个迁移 ID 全部不存在。
- 原页 `#history`、`#nodes`、`#jianyingContentDetails`、`#btnJianyingResourceUpdate` 存在。
- 原页 `.topbar-actions` 样式仍存在。
- 新页不包含 `EventSource`、`subscribe()`、`loadHistory()`、`location.reload()`。
- 原页仍包含 EventSource/历史任务逻辑；不能因为检查新页隔离而误删原页 SSE。
- 新页 POST 使用 CSRF helper；归档无 thread 时不发送请求。
- 原页与新页的 BroadcastChannel 按 thread_id 过滤消息。

### 阶段 7：本地验证与人工验收

完成测试后再执行浏览器验证。测试命令见 §7。

---

## 7. 验证方案与验收标准

### 7.1 静态结构验收

| 编号 | 验收项 | 通过条件 |
|---|---|---|
| DOM-01 | 新页按钮 | 三个按钮 ID 全部存在，文案与 title 保持原意 |
| DOM-02 | 顶栏状态 | `jianyingSyncStatus`、`jianyingArchiveStatus` 与对应按钮同组 |
| DOM-03 | 面板顺序 | 关键词 → BGM → 计算 → 归档 |
| DOM-04 | 子 ID | 每个面板内部全部子 ID、class、aria、role、初始文案完整 |
| DOM-05 | 原页隔离 | 原页不存在 9 个迁移顶层 ID |
| DOM-06 | 原页保留 | history、nodes、resume、details、theme、SSE 均仍存在 |
| DOM-07 | 页面入口 | 原页存在 `btnJianyingResourceUpdate` 且 URL 传递当前 thread |
| CSS-01 | 主题 | 两页均支持 dark/light，使用同一个 localStorage key |
| CSS-02 | 面板 | 限高、overflow、折叠和 progress 样式一致 |
| CSS-03 | 原页顶栏 | `.topbar-actions` 保留；创建台、节点图和主题按钮仍排列正确 |
| CSS-04 | 响应式 | 各指定断点不横向溢出、不遮挡、状态文案不覆盖按钮 |

### 7.2 作业行为验收

| 编号 | 场景 | 预期结果 |
|---|---|---|
| JOB-01 | 计算按钮正常提交 | POST refresh 成功，状态/进度/分类/异常/结果完整更新 |
| JOB-02 | 计算 thread 为空 | 可运行全局资源池计算，并明确提示用户 |
| JOB-03 | 归档 thread 为空 | 不发送 POST，显示需先选择任务的提示 |
| JOB-04 | 归档 thread 有效 | POST body 包含正确 thread_id，状态和结果正常展示 |
| JOB-05 | BGM 收割 | POST body 保持 `{}`，不要求 thread_id |
| JOB-06 | BGM 关键词 | 首次 GET keywords 可展示；收割结果有 keyword_table 时刷新 |
| JOB-07 | 运行中恢复 | latest job 与页面 thread 匹配时接管；不匹配时不接管 |
| JOB-08 | 作业 404 | 显示服务可能重启/状态丢失提示；按原逻辑清理或重试 |
| JOB-09 | 网络错误 | 三类作业分别遵循原有轮询/退避策略 |
| JOB-10 | 页面卸载 | 轮询 Timer 正确清理；BGM abort 当前请求；无重复后台轮询 |
| JOB-11 | CSRF | 所有 POST 带有效 `X-CSRF-Token`；403 有明确错误提示 |
| JOB-12 | 安全渲染 | 服务端 issue/message/name 不能作为未转义 HTML 注入 |

### 7.3 任务隔离验收

1. 建立任务 A、B。
2. 让 A 的计算作业进入运行状态，再用 `?thread_id=B` 打开新页。
3. 若 `/latest` 返回 A，B 页面不得恢复 A 的进度、不得禁用 B 页面按钮、不得轮询 A 的 job_id。
4. 若 `/latest` 返回 B，则 B 页面可以恢复 B。
5. 对归档重复上述测试；当新页 thread 为空时，即使 latest 有归档任务，也不能接管。
6. BGM latest 不按 thread 过滤，仍按全局收割作业恢复。

### 7.4 跨标签页快照验收

1. 原页面打开任务 A 的 Monitor。
2. 从原页面点击「剪映资源更新」，确认新标签 URL 包含 A 的 thread_id。
3. 在新页完成计算。
4. 原页收到 BroadcastChannel 消息后，右侧 `#jianyingContentDetails` 更新为 A 的 snapshot。
5. 使用任务 B 新开页面并完成计算；A 的原页不能因为 B 成为全局 latest 而被 B 覆盖。
6. 原页重新 focus 时 GET latest：只有 `job.thread_id === currentJianyingThreadId()` 且 `job.snapshot` 存在才更新。
7. 原页不出现额外 EventSource，不重复订阅、不刷新页面。

### 7.5 HTTP 冒烟与浏览器验收

服务启动后验证：

```text
GET /                                      -> 200，Workflow Monitor 正常
GET /static/jianying_resource_update.html  -> 200，Content-Type: text/html
GET /api/console/csrf                      -> 200，同源 token 可读取
GET /api/console/jianying-content/refresh/latest -> 200
GET /api/console/jianying-content/archive/latest -> 200
GET /api/console/bgm/harvest/latest        -> 200
GET /api/console/bgm/keywords              -> 200
```

浏览器控制台不得有：

- `ReferenceError: currentMonitorThreadId is not defined`；
- `Cannot read properties of null`；
- 模块 404、DOM ID 缺失或事件监听重复；
- `EventSource` 在新页面被意外创建；
- 未处理的 POST 400/403；
- 快照任务 ID 不匹配仍被渲染的情况。

### 7.6 测试命令

Node.js 前端测试：

```bash
node --test web/tests/*.test.mjs
```

Windows PowerShell 后端静态契约测试：

```powershell
& .\.venv\Scripts\python.exe -m pytest tests/unit/test_monitor_bgm_harvest_ui.py tests/unit/test_monitor_login_gate_ui.py -q
```

Linux/macOS 对应命令：

```bash
.venv/bin/python -m pytest tests/unit/test_monitor_bgm_harvest_ui.py tests/unit/test_monitor_login_gate_ui.py -q
```

建议额外运行完整 unit 测试：

Windows PowerShell：

```powershell
& .\.venv\Scripts\python.exe -m pytest tests/unit -q
```

Linux/macOS：

```bash
.venv/bin/python -m pytest tests/unit -q
```

提交前检查：

```bash
git diff --check
git status --short
```

> 本次只完成源码核验与文档重构，未在仓库本地运行上述命令，也未执行真实浏览器测试；所有运行结果必须由后续实施阶段记录。

---

## 8. 风险与缓解措施

| 风险 | 影响 | 缓解措施 |
|---|---|---|
| 静态 HTML 路径拼写错误或文件未进入 static 目录 | 新页 404 | 新增路径测试和 HTTP 200 冒烟 |
| thread_id 丢失或使用旧 localStorage | 计算/归档针对错误任务 | 原页 helper 生成 URL；新页 URL 优先；localStorage 只作为直接访问回退 |
| `/latest` 返回其他任务 | 状态串任务、结果覆盖 | 计算/归档页面层严格 thread 匹配；不匹配不恢复、不轮询 |
| 归档 thread 为空 | 400 错误 | 页面禁用归档或显示明确提示，不发 POST |
| 原页误删 `.topbar-actions` | 原导航布局损坏 | 按 selector 删除 CSS，不按连续行号删区间 |
| 新页工具区过宽 | 窄屏溢出 | 导航栏与操作栏分离；在 1200/1020/860/760px 和窄屏检查 |
| 迁移后右侧详情不更新 | 原页体验退化 | BroadcastChannel 即时通知 + latest 只读兜底 + thread 校验 |
| 服务重启导致 job_id 丢失 | 面板无法恢复作业 | 保留 404 提示、清理陈旧状态、允许重新点击；不宣称持久化 |
| 多标签页重复轮询 | API 读取量增加 | 仅当前新页负责作业轮询；原页只读 latest/接收 BroadcastChannel，不接管轮询 |
| 状态文案注入 HTML | XSS | BGM 使用 textContent；归档 issue 使用 escapeHtml 或 DOM textContent；保持白名单 DTO |
| 纯逻辑模块被顺手修改 | 测试面扩大、行为漂移 | 本轮冻结 `.mjs` 模块，只有页面接线迁移 |
| 静态测试只改一部分 | CI 断言错误或漏测 | 先全仓 `rg`，再按新页正向/原页反向契约更新 |

### 8.1 特别说明：作业状态不持久化

三个作业服务的状态当前保存在 Python 进程内存。服务重启后，`/latest` 可能为空，旧 job_id 可能返回 404。新页面不能把 localStorage 中的 job_id 当作作业事实来源；继续以服务端 latest/status API 返回为准，localStorage key 只保留当前 BGM 流程已有的辅助用途。

### 8.2 特别说明：全局 latest 的限制

在不修改后端 API 的约束下，前端无法从 `/latest` 查询任意指定 thread 的历史作业。BroadcastChannel 可以保障原页仍打开时收到新页刚完成的快照；如果原页关闭，且全局 latest 被其他任务替换，恢复较早任务的快照不在本次保证范围内。如后续要求“按 thread 查询历史快照”，必须另立后端 API/持久化需求。

---

## 9. 回退方案

### 9.1 回退触发条件

出现以下任意情况时停止继续扩展并回退到原页面结构：

- 新页面无法通过 `/static/jianying_resource_update.html` 稳定访问。
- 原页面历史任务、SSE、节点状态或人工关卡功能异常。
- 计算/归档/BGM 的状态机或轮询行为与迁移前不一致。
- 任务 ID 串扰或原页右侧详情显示错误任务。
- 主题、响应式或四面板布局无法达到验收条件。
- 关键静态契约/单元测试无法在不改后端的前提下修复。

### 9.2 回退步骤

1. 暂停继续合并迁移相关改动。
2. 恢复 `web/monitor.html` 到迁移前版本，恢复三个按钮、两个状态 span、四个面板 DOM/CSS/JS 和原有 imports/状态变量。
3. 删除新增的 `web/static/jianying_resource_update.html`。
4. 恢复因迁移修改的静态契约测试文件。
5. 确认 `monitor_fastapi.py`、`web/api_console.py`、`web/api_workflow.py`、三个作业模块和数据库没有产生额外修改。
6. 重新执行 Node.js 前端测试和两项 Python 静态契约测试。
7. 浏览器验证 `/` 恢复三按钮/四面板，右侧详情、SSE、历史任务和登录关卡正常。

### 9.3 回退安全性

本次设计不迁移作业服务，不修改后端数据结构和数据库，因此回退只涉及前端 HTML/CSS/JS 与测试文件。已经启动的后台作业仍由原后端作业服务管理；回退后原页面重新拥有原按钮与轮询代码即可继续查看对应服务端作业（但服务重启造成的内存状态丢失不属于前端回退可恢复范围）。

---

## 10. 交付清单与完成定义

### 10.1 代码交付清单（待实施）

- [ ] 原页面新增「剪映资源更新」入口。
- [ ] 新增 `web/static/jianying_resource_update.html`。
- [ ] 迁移三个按钮、两个状态 span、四个面板及全部子 DOM。
- [ ] 迁移计算、归档、BGM 三组作业页面逻辑，保持各自轮询差异。
- [ ] 迁移双主题 CSS 和响应式布局。
- [ ] 原页面移除迁移 DOM、引用、变量、作业逻辑和专属 CSS。
- [ ] 原页面保留 `currentJianyingThreadId()`、`.topbar-actions`、`#jianyingContentDetails` 与快照 renderer。
- [ ] 增加 BroadcastChannel 快照同步及原页 latest 兜底。
- [ ] 计算/归档 latest 恢复增加严格 thread 隔离。
- [ ] 无 thread 时归档不提交；计算和 BGM 按各自 API 语义处理。
- [ ] 更新所有静态契约测试和受影响引用。
- [ ] Node.js 测试通过。
- [ ] Python 静态契约测试通过。
- [ ] HTTP 和浏览器双标签页冒烟通过。

### 10.2 文档/需求交付清单（已完成本次重构）

- [x] 梳理原文档需求、执行范围和四面板迁移顺序。
- [x] 对照当前 `main` 分支核验页面路由、静态目录、DOM、imports、状态机、作业 API 和测试。
- [x] 标出原方案中的未定义函数、thread_id 丢失、latest 串任务、归档空 thread、CSS 误删和快照桥接问题。
- [x] 对照源码拆分三类作业的轮询、退避、降频、AbortController 和 unload 行为。
- [x] 明确保留原页面历史任务、SSE、节点状态、人工关卡和右侧详情。
- [x] 保留零后端改动的静态 HTML 页面方案。
- [x] 给出新增页面、原页迁移、测试更新、HTTP/浏览器验证步骤。
- [x] 补充风险、回退方案和待确认事项。
- [x] 未修改项目代码和测试文件。

### 10.3 待确认事项

| 项目 | 当前状态 | 说明 |
|---|---|---|
| 原始 `Clipboard_Screenshot.png` | 待确认 | 当前附件未包含截图；四面板映射依据原 MD 文字和源码 DOM，未能重新目视核验红圈范围 |
| 新页面打开方式 | 推荐新标签页 | 原方案推荐新标签页；本计划保留该决策，避免原页 SSE 中断 |
| 新页面无 thread 时计算行为 | 已有源码依据 | 计算 API 接受空 thread，按全局资源池语义执行；需在 UI 显示提示 |
| 新页面无 thread 时归档行为 | 已有源码依据 | API 明确拒绝空 thread；页面必须阻止提交 |
| 跨标签页快照恢复范围 | 有明确边界 | 当前打开的原页可通过 BroadcastChannel 收到；服务端 latest 被其他任务覆盖后，无法查询旧 thread 快照 |
| 实际部署下静态 HTML 的 Content-Type | 待 HTTP 验证 | 静态挂载存在，但新文件尚未创建，必须实施后验证 |
| 目标浏览器与最低宽度 | 待确认 | 本计划按当前 Chromium/Edge 环境和 1200/1020/860/760px 断点设计；若需支持更窄窗口，需补充实际验收尺寸 |

---

## 11. 参考源码

以下链接指向本次核验的仓库文件；查看时应优先切换到实际实施分支的最新提交。

- [当前 Workflow Monitor 页面](https://github.com/wayyet/auto-video-editor/blob/main/web/monitor.html)
- [FastAPI 页面路由与 `/static` 挂载](https://github.com/wayyet/auto-video-editor/blob/main/monitor_fastapi.py)
- [Console API 路由](https://github.com/wayyet/auto-video-editor/blob/main/web/api_console.py)
- [计算作业服务](https://github.com/wayyet/auto-video-editor/blob/main/web/jianying_content_jobs.py)
- [归档作业服务](https://github.com/wayyet/auto-video-editor/blob/main/web/jianying_resource_archive_jobs.py)
- [BGM 收割服务](https://github.com/wayyet/auto-video-editor/blob/main/web/bgm_harvest_service.py)
- [计算纯逻辑模块](https://github.com/wayyet/auto-video-editor/blob/main/web/static/jianying_content_sync.mjs)
- [归档纯逻辑模块](https://github.com/wayyet/auto-video-editor/blob/main/web/static/jianying_resource_archive.mjs)
- [BGM 纯逻辑模块](https://github.com/wayyet/auto-video-editor/blob/main/web/static/bgm_harvest.mjs)
- [Console API 路径模块](https://github.com/wayyet/auto-video-editor/blob/main/web/static/workflow_console.mjs)
- [计算模块前端测试](https://github.com/wayyet/auto-video-editor/blob/main/web/tests/jianying_content_sync.test.mjs)
- [归档模块前端测试](https://github.com/wayyet/auto-video-editor/blob/main/web/tests/jianying_resource_archive.test.mjs)
- [BGM 监控页静态契约测试](https://github.com/wayyet/auto-video-editor/blob/main/tests/unit/test_monitor_bgm_harvest_ui.py)
- [监控页登录关卡 UI 测试](https://github.com/wayyet/auto-video-editor/blob/main/tests/unit/test_monitor_login_gate_ui.py)

