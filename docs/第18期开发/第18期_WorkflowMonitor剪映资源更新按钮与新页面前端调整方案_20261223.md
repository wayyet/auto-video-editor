# 第18期前端调整方案：Workflow Monitor 新增「剪映资源更新」入口与独立页面

> **文档类型**：前端需求拆解与实施方案（仅文档，**本轮不修改任何代码**）  
> **依据截图**：`Clipboard_Screenshot.png`（Workflow Monitor 页面，任务 `console-3a7d66ab5c63`）  
> **编写日期**：2026-12-23  
> **源码基线**：`web/monitor.html`、`web/static/*.mjs`、`monitor_fastapi.py`（当前工作树）  
> **约束**：仅调整前端实现；**不改动任何后端实现**（不改 `monitor_fastapi.py`、`web/api_console.py`、`web/api_workflow.py`、数据库与作业逻辑）。  
> **执行状态**：待实施。本文为按截图施工的对照清单与验收标准，文中「新增/删除/迁移」均为拟执行动作。

---

## 1. 需求原文与截图解读

用户需求：在截图所示页面上方新增一个名为「剪映资源更新」的按钮；点击该按钮后弹出新的页面；将截图中红色框标出的三个按钮，以及页面左下方区域，从原页面移动到这个新页面中，并保持其原有样式、布局关系和前端交互尽量一致；原页面对应位置不再保留这些已移动元素。

### 1.1 截图中三个红框按钮

| 红框 | 截图文案 | 对应 DOM（当前位于 `web/monitor.html`） | 伴生状态元素 | 当前位置 |
|---|---|---|---|---|
| ① | 更新文字/花字/动画 | `button#btnSyncJianyingContent`（第 258 行） | `span#jianyingSyncStatus`（第 259 行，截图中红框右侧溢出的「文字 16 条 · 中文草稿部分可用…」） | `#topbar` 中 `<h1>` 之后、`#threadInput` 之前 |
| ② | 归档当前草稿资源 | `button#btnArchiveJianyingResources`（第 260 行） | `span#jianyingArchiveStatus`（第 261 行，截图「归档完成。」） | `#topbar` 中 `#jianyingSyncStatus` 之后 |
| ③ | 背景音乐收割 | `button#btnHarvestBgm`（第 267 行） | 无顶栏状态；状态在左下 `#bgmHarvestPanel` | `#topbar` 的 `.topbar-actions` 内、`创建任务 →` 之前 |

> 红框 ①、② 均以「按钮 + 紧邻的单行状态文案」为一组；迁移时按钮与状态 `span` 必须成对移动，保证摘要信息一致。红框 ③ 为独立按钮，其运行状态展示位于左下方区域。

### 1.2 截图「页面左下方区域」

截图中红色手绘大圈从左侧下方连向「背景音乐收割」按钮，指向 `#left` 中 `#history`（历史任务表）下方的四个堆叠状态面板，按当前 DOM 顺序为：

| 顺序 | 面板 ID | 面板标题 | `monitor.html` 行号 |
|---|---|---|---|
| 1 | `#bgmKeywordPanel` | 维护关键词表（截图「共 94 个关键词」及标签） | 290–297 |
| 2 | `#bgmHarvestPanel` | 背景音乐收割（截图「尚未运行」） | 298–312 |
| 3 | `#jyComputePanel` | 文字/花字/动画计算（截图「当前状态：完成（部分成功）」+ 进度条 + 分类 chips + 异常提示） | 313–328 |
| 4 | `#jyArchivePanel` | 草稿资源归档（截图「已完成（有提示）」+ 绿色进度条） | 329–343 |

四个面板整体迁移到新页面，保持**从上到下的相对顺序**、分隔线、限高滚动与折叠/紧凑态行为。

### 1.3 明确不在迁移范围内的元素

| 元素 | 位置 | 处理 |
|---|---|---|
| `#topbar` 标题 `Workflow Monitor` | 原页顶栏 | 保留 |
| `#threadInput`、`#chip`、`#counts`、`#meta` | 原页顶栏 | 保留（SSE 订阅与计数不受影响） |
| `.topbar-actions` 中的 `创建任务 →`、`节点图视图 →`、`#btnTheme` | 原页顶栏右侧 | 保留 |
| `#history` 整块（搜索、刷新、清除缓存、历史任务表） | 原页 `#left` 上部 | 保留 |
| `#nodes` 整块（含 `#jianyingContentDetails` 右侧快照详情、`#resumeBox`、节点状态表） | 原页右栏 | 保留；详见 §5.3 衔接处理 |
| 主题切换与 `localStorage.wf_monitor_theme` | 原页 | 保留，新页沿用同一 key |

---

## 2. 新页面落地方式（关键决策：零后端改动）

`monitor_fastapi.py` 中页面路由是显式枚举的（`/`、`/console`、`/node-map`、`/ai-content`，第 135–180 行），但它们**都已固定写死**；同时第 190–191 行已挂载静态目录：

```python
app.mount("/static", StaticFiles(directory=str(_STATIC_DIR)), name="static")
```

因此，在不改任何后端代码的前提下，新页面可直接作为静态 HTML 落在 `web/static/` 下：

- **新增文件**：`web/static/jianying_resource_update.html`
- **访问路径**：`/static/jianying_resource_update.html`（同源，`http://<host>:7860`，FastAPI 静态挂载自动按 `text/html` 提供）
- **入口按钮**：在 `web/monitor.html` 的 `#topbar` 中，`<h1>Workflow Monitor</h1>` 之后、原第一组按钮位置之前新增：

```html
<button class="btn" id="btnJianyingResourceUpdate" type="button" title="打开剪映资源更新页面">剪映资源更新</button>
```

- **打开方式**（推荐新标签页，便于同时观察监控页 SSE 与历史任务）：

```js
const btnJianyingResourceUpdate = $("btnJianyingResourceUpdate");
btnJianyingResourceUpdate.addEventListener("click", () => {
  const tid = currentMonitorThreadId(); // 与原 currentJianyingThreadId 同规则
  const qs = tid ? `?thread_id=${encodeURIComponent(tid)}` : "";
  window.open(`/static/jianying_resource_update.html${qs}`, "_blank", "noopener");
});
```

  如需同标签页跳转，可改为 `window.location.href = ...`，但会中断原页 SSE 订阅；默认采用新标签页。

- **新页返回入口**：新页顶栏提供 `← 返回 Workflow Monitor`（指向 `/` 或 `/?thread_id=<原 thread_id>`），并可保留同款 `#btnTheme` 主题切换按钮，视觉与交互风格和原页一致。

> **边界提示**：`/static/jianying_resource_update.html` 不是语义化路由。如果后续要求 `/jianying-resource-update` 这类短路径，则必须修改 `monitor_fastapi.py` 新增路由，与本轮「不改动任何后端实现」冲突，需另行确认。

---

## 3. 源码定位一览（改造前基线）

### 3.1 `web/monitor.html`

| 区块 | 行号 | 内容 |
|---|---|---|
| `:root` / `html[data-theme="light"]` / 基础样式 | 11–50 | 双主题 CSS 变量、body、#topbar、`.btn` |
| 第 17 期剪映同步状态与 `.jy-details` 样式 | 112–143 | `#jianyingSyncStatus`、右侧 `.jy-details` 系列 |
| `#jyComputePanel` 样式 | 144–172 | 计算状态面板、badge、进度条、分类 chips、issues、result |
| 第 18 期归档状态与面板样式 | 173–190 | `#btnArchiveJianyingResources`、`#jianyingArchiveStatus`、`#jyArchivePanel`、`#jyArchiveBadge` |
| 第 17 期 BGM 收割与关键词表样式 | 191–230 | `.topbar-actions`、`#btnHarvestBgm`、`#bgmHarvestPanel`、`.bgm-*`、`#bgmKeywordPanel`、`.bgm-kw-*` |
| 响应式断点 | 231–244 | `@media (max-width: 1200/1020/860/760px)`，含 `#jianyingSyncStatus`、`#btnSyncJianyingContent`、`#btnHarvestBgm` |
| 主题预置脚本 | 246–253 | `localStorage.wf_monitor_theme` 首帧应用 |
| `#topbar` DOM | 256–272 | 三个红框按钮、状态 span、thread 输入、右侧动作区 |
| `#left` 四个左下方面板 DOM | 290–343 | 详见 §1.2 |
| `#nodes` 右侧快照详情 DOM | 346–349 | `#jianyingContentDetails` / `#jianyingDetailsSummary` / `#jianyingDetailsBody` |
| 模块 import | 375–400 | `workflow_monitor.mjs`、`workflow_console.mjs`、`jianying_content_sync.mjs`、`jianying_resource_archive.mjs`、`bgm_harvest.mjs` |
| DOM 引用常量 | 427–466 | 三组按钮/状态/面板全部 `$()` 引用 |
| 作业状态变量 | 482–492 | `jianyingSyncState`、`archiveState`、`bgmHarvestState`、各 pollSeq/Timer、`BGM_JOB_STORAGE_KEY` |
| `currentJianyingThreadId()` | 1014–1020 | 基于 `threadInput` / `liveThreadId` / URL `?thread_id=` 解析 |
| 详情渲染函数 | 1022–1233 | `fmtUs`、`jyBadge`、`renderJyTextBranch`、`renderJyFlowers`、`renderJyAnimations`、`renderJyAssociations`、`renderJianyingDetails` |
| 计算同步渲染 + 轮询 + 点击 + `/latest` 恢复 | 1235–1434 | `renderJyComputePanel`、`renderJianyingSync`、`scheduleJianyingPoll`、`pollJianyingJob`、`btnSyncJianyingContent` 监听、初始化恢复 |
| BGM 收割渲染 + 轮询 + 关键词表 + 点击 + 恢复 | 1436–1704 | `saveBgmJobId`、`renderBgmKeywordTable`、`renderBgmHarvest`、`scheduleBgmPoll`、`pollBgmJob`、`btnHarvestBgm` 监听、`visibilitychange`、卸载清理、`/latest` 与 `/keywords` 初始化 |
| 归档渲染 + 轮询 + 点击 + `/latest` 恢复 | 1706–1884 | `renderArchivePanel`、`scheduleArchivePoll`、`pollArchiveJob`、`btnArchiveJianyingResources` 监听、卸载清理、初始化恢复 |

### 3.2 可复用的纯逻辑模块（不修改）

| 模块 | 用途 |
|---|---|
| `web/static/jianying_content_sync.mjs` | 计算作业状态机、按钮/面板视图、600ms 轮询常量、`resolveRequestedThreadId` |
| `web/static/jianying_resource_archive.mjs` | 归档作业状态机、按钮/面板/顶栏状态视图 |
| `web/static/bgm_harvest.mjs` | BGM 收割状态机、退避与轮询判定、按钮/面板视图 |
| `web/static/workflow_console.mjs` | `CONSOLE_API_PATHS`（全部 API 路径常量）、`friendlyError` |

相关后端 API（**仅调用，不改动**）：

- 计算：`POST /api/console/jianying-content/refresh`、`GET /api/console/jianying-content/refresh/{job_id}`、`GET /api/console/jianying-content/refresh/latest`
- 归档：`POST /api/console/jianying-content/archive`、`GET /api/console/jianying-content/archive/{job_id}`、`GET /api/console/jianying-content/archive/latest`
- BGM：`POST /api/console/bgm/harvest`、`GET /api/console/bgm/harvest/{job_id}`、`GET /api/console/bgm/harvest/latest`、`GET /api/console/bgm/keywords`
- CSRF：`GET /api/console/csrf`（写请求需带 `X-CSRF-Token`）

---

## 4. 改造清单

### 4.1 原页面 `web/monitor.html` 删除项

| 类别 | 删除内容 |
|---|---|
| 顶栏 DOM | `#btnSyncJianyingContent`、`#jianyingSyncStatus`、`#btnArchiveJianyingResources`、`#jianyingArchiveStatus`、`#btnHarvestBgm`；新增 `#btnJianyingResourceUpdate` 占位 |
| 左下 DOM | `#bgmKeywordPanel`、`#bgmHarvestPanel`、`#jyComputePanel`、`#jyArchivePanel` 四个 `<section>` 整块 |
| CSS | 第 112–120 行 `#jianyingSyncStatus` 系列；第 144–230 行 `#jyComputePanel`、`#btnArchiveJianyingResources`、`#jianyingArchiveStatus`、`#jyArchivePanel`、`#bgmHarvestPanel`、`#bgmKeywordPanel` 及 `.bgm-*` 系列；第 231–244 行响应式规则中针对已迁移元素的条目 |
| import | `/static/jianying_content_sync.mjs`（保留详情只读渲染时仅需 `CONSOLE_API_PATHS`；若不再使用任何导出可整体移除该 import）、`/static/jianying_resource_archive.mjs`、`/static/bgm_harvest.mjs` |
| JS 变量 | 第 427–466 行中已迁移 DOM 引用；第 482–492 行 `jianyingSyncState`、`archiveState`、`bgmHarvestState` 及全部 pollSeq/Timer/Controller、`BGM_JOB_STORAGE_KEY` |
| JS 逻辑 | 第 1235–1434 行中除「详情只读渲染」外的计算按钮/轮询逻辑；第 1436–1704 行全段；第 1706–1884 行全段；`currentJianyingThreadId()`；`@media` 中对应规则 |
| 顶栏布局 | `.topbar-actions` 保留 `margin-left:auto`，删除 `#btnHarvestBgm` 后其余链接顺序不变；`#topbar` 仍为 `52px` |

### 4.2 新页面 `web/static/jianying_resource_update.html` 新增项

#### 4.2.1 结构与样式

1. **复制公共头部**：`<!doctype html>`、中文 `lang="zh-CN"`、`<title>剪映资源更新</title>`；原样复制 `monitor.html` 第 11–50 行 `:root` / `html[data-theme="light"]` / `*` / `body` / `#topbar` / `#topbar h1` / `#topbar a` / `.btn` 系列样式，以及第 246–253 行主题预置脚本（读取 `localStorage.wf_monitor_theme`）。
2. **顶栏**：标题「剪映资源更新」+ 返回链接 `← 返回 Workflow Monitor` + 主题切换按钮 `#btnTheme`（沿用原 `applyThemeButton` 文案与 `wf_monitor_theme` 存储逻辑），并可放 `thread_id` 只读提示（来源 `?thread_id=` 或 `localStorage.wf_monitor_thread`）。
3. **主区域**：单列纵向布局（复用 `#layout` / `#left`，新页无右栏，`#left` 占满宽度即可），内部按**原样顺序**粘贴四个 `<section>`：
   - `#bgmKeywordPanel` → `#bgmHarvestPanel` → `#jyComputePanel` → `#jyArchivePanel`
   - `id`、`class`、`aria-label`、`role="progressbar"`、`aria-valuemin/max/now/valuetext`、`aria-live`、`data-active="false"`、全部子 id 与初始文案**逐字保持一致**。
4. **顶栏按钮区**（新页内保持与原页相同视觉位置关系）：把三个红框按钮按原相对顺序放在新页顶栏中：
   - 左侧组：`#btnSyncJianyingContent` + `#jianyingSyncStatus` + `#btnArchiveJianyingResources` + `#jianyingArchiveStatus`
   - 右侧 `.topbar-actions` 组：`#btnHarvestBgm`（新页无 `/console`、`/node-map` 时置于动作区首位），保持 `white-space:nowrap`、`padding`、`title` 文案一致。
   - 由此「按钮在上、对应状态面板在左下方」的布局映射与原页一致。
5. **复制迁移的 CSS**：原样复制第 112–120 行（`#jianyingSyncStatus`）、第 144–230 行（`#jyComputePanel` / 归档 / BGM / 关键词表全部样式），并保持 `.jy-details` 系列仅留在原页（若新页右侧不放快照详情则无需复制）。

#### 4.2.2 脚本接线

1. `import` 三个纯逻辑模块与 `CONSOLE_API_PATHS`、`friendlyError`：

```js
import { CONSOLE_API_PATHS, friendlyError } from "/static/workflow_console.mjs";
import {
  JIANYING_JOB_POLL_MS, applyJobSnapshot, applyRefreshStarted, applySyncFailure,
  beginSync, buildSyncPayload, createJianyingSyncState, getComputePanelView,
  getSyncButtonView, isJobTerminal, resolveRequestedThreadId, restoreJobState,
} from "/static/jianying_content_sync.mjs";
import { /* 同 monitor.html 第 389–394 行导出集合 */ } from "/static/jianying_resource_archive.mjs";
import { /* 同 monitor.html 第 395–400 行导出集合 */ } from "/static/bgm_harvest.mjs";
```

2. 复制基础工具函数：`$`、`escapeHtml`、`ensureCsrf`、`postJson`、`fmtUs`、`jyBadge`；主题切换 `applyThemeButton`。
3. **thread_id 解析**（替代原 `currentJianyingThreadId()`，不依赖 SSE 输入框与 `liveThreadId`）：

```js
function currentJianyingThreadId() {
  return resolveRequestedThreadId({
    inputValue: "",
    liveThreadId: null,
    urlThreadId: new URLSearchParams(location.search).get("thread_id"),
  }) || (() => { try { return localStorage.getItem("wf_monitor_thread") || ""; } catch (e) { return ""; } })();
}
```

4. 原样迁移三组状态变量、渲染函数、轮询函数、点击监听、`visibilitychange` / `pagehide` / `beforeunload` 清理与 `/latest`（以及 `/keywords`）初始化恢复：
   - 计算：`renderJyComputePanel`、`renderJianyingSync`（新页中只更新按钮与顶栏状态，不再调用右侧详情渲染）、`stopJianyingPoll`、`scheduleJianyingPoll`、`pollJianyingJob`、`btnSyncJianyingContent` 监听、初始化恢复。
   - BGM：`saveBgmJobId`、`clearSavedBgmJob`、`renderBgmKeywordTable`、`renderBgmHarvest`、`stopBgmPoll`、`scheduleBgmPoll`、`pollBgmJob`、`btnHarvestBgm` 监听、`visibilitychange`、`cleanupBgmPolling`、`/latest` 与 `/keywords` 初始化。
   - 归档：`renderArchivePanel`、`stopArchivePoll`、`scheduleArchivePoll`、`pollArchiveJob`、`btnArchiveJianyingResources` 监听、`cleanupArchivePolling`、`/latest` 初始化。

### 4.3 原页面右侧快照详情 `#jianyingContentDetails` 的衔接（§5.3）

`#jianyingContentDetails` 位于 `#nodes` 右侧（截图右上「剪映内容快照详情」），**不在红框、也不在左下区域**，因此保留在原页。但它原本由 `renderJianyingSync()` 随计算作业点击/轮询/`/latest` 恢复而更新；迁移后需改为**被动只读刷新**：

- 原页保留 `.jy-details` 系列 CSS 与 `fmtUs`、`jyBadge`、`renderJyTextBranch`、`renderJyFlowers`、`renderJyAnimations`、`renderJyAssociations`、`renderJianyingDetails` 函数。
- 原页在页面加载，以及 `window` 的 `pageshow` / `focus` 事件时，轻量调用 `GET /api/console/jianying-content/refresh/latest`；若响应含 `job.snapshot`，则更新 `#jianyingDetailsSummary` 与 `#jianyingDetailsBody`，不启动轮询、不显示按钮或计算面板。
- 这样用户在「剪映资源更新」页触发计算后返回原页，右侧快照详情仍可看到最新结果，且不新增任何后端接口或字段。

---

## 5. 样式、布局与交互一致性验收标准

### 5.1 DOM 与样式一致性

- [ ] 新页包含全部 3 个按钮（含 2 个顶栏状态 span）与 4 个左下面板，所有 `id` / `class` / `aria-*` / `title` / `data-active` 与原页一致。
- [ ] 原页对应位置**彻底移除**上述元素（DOM 中不存在这些 id；CSS 中不残留死规则；脚本中无对已删 id 的 `$()` 引用，避免 `null` 报错）。
- [ ] `#topbar` 高度仍为 `52px`；原页顶栏新增 `#btnJianyingResourceUpdate` 后不换行、不产生横向滚动。
- [ ] 双主题 `dark` / `light` 在新页与原页表现一致：全部颜色使用 `var(--bg)`、`var(--panel)`、`var(--text)`、`var(--muted)`、`var(--border)`、`var(--st-*)`、`var(--chip-*-text)`、`var(--err-text)`，不新增硬编码主题色；切换后 `localStorage.wf_monitor_theme` 同步。
- [ ] 四个面板限高滚动与紧凑态保持一致：`#jyComputePanel`、`#jyArchivePanel` `max-height:220px; overflow:auto`；`#bgmHarvestPanel` `max-height:200px` 且 `[data-active="false"]` 折叠为 `40px`；`#bgmKeywordPanel` `max-height:150px`。
- [ ] 窄屏断点（1200 / 1020 / 860 / 760px）不挤压按钮；新页按自身元素配置等价规则。

### 5.2 交互一致性

- [ ] 三组按钮的禁用态、动态文案（如「计算中…」）、`aria-busy`、状态色 class（`jy-syncing` / `jy-success` / `jy-partial` / `jy-error` 等）与原页一致。
- [ ] 三个面板的进度条、当前状态、分类 chips、计数、异常提示列表、最终结果、提示文案与 `hidden` 切换逻辑完全一致。
- [ ] 轮询间隔、退避、代次 `seq` 防竞态、404「状态已丢失（服务可能已重启），请重新点击」、最多 3 次重试、`visibilitychange` 后台降频与 `pagehide`/`beforeunload` 清理（含 `AbortController`）均保留。
- [ ] 服务端返回的文案全部经 `textContent` 或 `escapeHtml` 输出，无 XSS 注入面。
- [ ] 新页不建立 `EventSource`、不调用 `loadHistory()` / `subscribe()`、不执行 `location.reload()`；原页 SSE 与历史任务行为不受影响。
- [ ] 从原页点击「剪映资源更新」时，`?thread_id=` 正确传递当前任务；新页刷新后仍能恢复同一任务上下文与最近一次作业状态。
- [ ] 原页右侧 `#jianyingContentDetails` 在新页执行计算后返回仍可刷新出最新快照。

---

## 6. 测试影响与回归清单（实施阶段同步调整）

### 6.1 必然受影响的静态契约测试

| 测试文件 | 现有断言位置 | 处理方式 |
|---|---|---|
| `web/tests/jianying_content_sync.test.mjs` | 636–710 行「monitor.html 静态契约」断言 `#btnSyncJianyingContent`、`#jyComputePanel`、`#jianyingSyncStatus` 在 `monitor.html` | 迁移断言目标至 `web/static/jianying_resource_update.html`；对 `monitor.html` 增加反向断言（不含已迁移 id）；纯逻辑模块测试保持不变 |
| `web/tests/jianying_resource_archive.test.mjs` | 257–279 行「API 路径与 Monitor 静态契约」断言按钮与 `#jyArchivePanel` 在 `#left` 内 | 同上，改为新页静态契约 + 原页不含断言；`CONSOLE_API_PATHS` 与纯逻辑断言保持不变 |
| `tests/unit/test_monitor_bgm_harvest_ui.py` | 27–128 行顶栏按钮归属/顺序、左下方面板、模块接线、文案断言 | 迁移到新页契约测试；原页仅断言 `#btnHarvestBgm` 与 `#bgmHarvestPanel` 不存在；第 35–40 行顶栏顺序断言需按新顶栏重写 |
| `tests/unit/test_monitor_login_gate_ui.py` | 全文件 | 无直接冲突，回归确认仍通过 |

### 6.2 新增建议测试

- 新页面静态契约：路径 `/static/jianying_resource_update.html`、3 个按钮 + 4 个面板及其子 id、CSS 变量、模块 import、无 `EventSource`/`location.reload`。
- 原页面隔离契约：`monitor.html` 不含已迁移的 7 个 DOM id 与对应 CSS 选择器；含 `#btnJianyingResourceUpdate` 且点击打开新页 URL；保留 `#jianyingContentDetails`。

### 6.3 建议验证命令（实施阶段）

```bash
# 前端 JS 单测
node --test web/tests/*.test.mjs
# 后端受影响的 monitor UI 静态契约单测
.venv/Scripts/python.exe -m pytest tests/unit/test_monitor_bgm_harvest_ui.py tests/unit/test_monitor_login_gate_ui.py -q
# 浏览器端到端冒烟：启动服务后访问 / 与 /static/jianying_resource_update.html
```

---

## 7. 风险与注意事项

1. **静态路径 vs 语义路由**：本方案利用已挂载的 `/static` 实现零后端改动；URL 含 `/static/` 前缀。若产品要求短路由，需要后端支持，届时另开需求。
2. **同源与 CSRF**：`/static/jianying_resource_update.html` 与 API 同源，`GET /api/console/csrf` 与带 `X-CSRF-Token` 的 POST 均正常；`web/api_workflow.py::_verify_same_origin` 不受影响。
3. **共享 `/latest` 作业状态**：服务端「最近一次作业」是全局维度，两个页面同时打开时新页触发的作业会在原页右侧快照详情刷新，属预期联动，不是串扰。
4. **`localStorage` 共享键**：`wf_monitor_theme`、`wf_monitor_bgm_job_id`、`wf_monitor_thread` 由同源页面共享，保持一致即可，不要在新页另起 key 名。
5. **禁止顺手改后端**：`web/static/*.mjs` 三个纯逻辑模块、`web/api_console.py`、`monitor_fastapi.py` 均保持原样；迁移只发生在 `web/monitor.html` 与新增的 `web/static/jianying_resource_update.html`（以及实施时同步更新的前端测试文件）。
6. **本轮交付边界**：本文仅为方案文档，未修改任何源码或测试文件；后续实施按 §4 → §5 → §6 顺序推进。

---

## 8. 交付清单（文档本身）

- [x] 截图红框三按钮与左下方区域逐一映射到现有源码 DOM/CSS/JS
- [x] 明确「剪映资源更新」入口按钮与新页面零后端改动落地路径
- [x] 给出原页删除项、新页迁移项、右侧详情衔接方案
- [x] 给出样式/布局/交互一致性验收标准与测试影响清单
- [x] 未改动任何代码（仅新增本 MD 文档）
