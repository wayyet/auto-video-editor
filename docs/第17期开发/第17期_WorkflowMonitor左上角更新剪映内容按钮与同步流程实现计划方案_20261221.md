# 第17期：Workflow Monitor 左上方「更新剪映内容」按钮与同步流程实现计划方案

> **编写日期**：2026-12-21
> **文档性质**：只读分析后的实现计划方案（本轮不修改任何代码、模板与草稿）
> **对应界面**：Workflow Monitor 监控首页（`GET /`，`web/monitor.html`，由 `monitor_fastapi.py` 提供）
> **参考依据**：
> - `docs/第17期开发/第17期_剪映草稿花字与文字动画未生效及未自动选中根因分析_20261221.md`
> - `docs/第17期开发/第17期_剪映花字与文字动画修复方案重构_20261221.md`

---

## 0. 结论摘要

1. **按钮位置**：在 Workflow Monitor 顶栏 `#topbar` 左侧、`Workflow Monitor` 标题之后、`threadInput` 之前新增一个紧凑按钮 `更新剪映内容`（沿用现有 `.btn` 样式，不新增常驻面板，不改变顶栏高度与既有控件顺序）。
2. **触发方式**：点击后立即调用新的 `POST /api/console/jianying-content/sync`（同源 + CSRF；只读同步、不启动/恢复工作流、不改写草稿与模板），请求期间按钮置灰并显示「同步中…」。
3. **拉取内容**：
   - **文字内容**：读取当前任务真实草稿（`materials.texts` + 文本轨段）及 `.autovideo_draft_build_spec.json` 的 `subtitles`，返回最新字幕/标题文本内容；
   - **花字样式**：重新加载 `templates/text_flower_resource_library.json`，复用 `flower_entry_status` 的 verified + 缓存目录 + manifest SHA 三重守卫与 `compat_status("flower", …)`，返回资源池可用状态、当前可选项，以及草稿中实际已应用的花字（含 GUI 手工应用）；
   - **文字动画配置**：重新加载 `templates/text_resource_library.json`，复用 `_intro_usable` / `_pick_intro_animation` 的 verified + `Cache/effect/<effect_id>/<md5>` 守卫、池模式（auto/fixed）与配置名，返回可用状态、当前可选结果、审计摘要、草稿中实际已应用的动画，以及开场标题动画候选状态。
4. **无刷新应用**：前端收到响应后直接把快照应用到页面状态与状态摘要区（`aria-live` 文本，不调用 `location.reload()`、不重连 SSE），完整明细可通过 `title`/悬浮提示查看；失败时保留旧快照并展示可读错误，按钮恢复可点击。
5. **反馈状态**：`idle → syncing（加载中） → success / partial / error`，加载中禁用防重复提交，成功与失败有明确文案与配色，不弹阻塞式 `alert`。
6. **边界与安全**：接口只读；`thread_id` 校验、草稿路径只从服务端 checkpoint/任务目录白名单解析、响应脱敏本机缓存绝对路径；同一时刻只允许一次同步（409）；不破坏现有 7860 只读监控与 `/api/console/*` 写接口边界。

---

## 1. 需求理解与范围边界

### 1.1 需求拆解

| 编号 | 需求 | 本方案对应设计 |
|---|---|---|
| R1 | 在截图对应界面的左上方新增「更新剪映内容」按钮 | 顶栏 `#topbar` 左侧（标题后、thread 输入框前）新增 `button#btnSyncJianyingContent` |
| R2 | 点击后立即触发剪映内容更新与同步流程 | 前端 `postJson`（复用既有 CSRF 机制）调用 `POST /api/console/jianying-content/sync` |
| R3 | 拉取并应用最新文字内容、花字样式、文字动画配置到当前界面 | 服务端聚合三类快照；前端统一 `applyJianyingContentSnapshot()` 写入页面状态与状态摘要区 |
| R4 | 无需手动刷新 | 同步响应直接驱动 UI 更新；不 `location.reload()`、不清空/重连当前 SSE 订阅；如需刷新列表则局部调用 `loadHistory()` |
| R5 | 同步过程中保持现有布局与交互不变 | 仅复用 `.btn` 与同排内联状态文本；不新增侧栏/面板/弹窗，不调整历史任务表格与节点状态区 |
| R6 | 提供加载中、成功、失败状态反馈 | 按钮文案/禁用态 + `#jianyingSyncStatus[role=status][aria-live=polite]` + 颜色语义（中性/转圈或省略号/成功绿/警告黄/失败红） |
| R7 | 实现逻辑参考前文花字/文字动画更新分析 | 复用既有资源库、选择器守卫、缓存/manifest 校验、SDK 交叉表、真实草稿解析口径，不另造一套“猜资源”逻辑 |

### 1.2 明确不做的事

- 不启动、恢复、取消、重建任何工作流，不修改 `state`、草稿 `draft_content.json`、spec sidecar 或 `templates/*.json`。
- 不把本按钮实现为第二个“刷新”按钮：`刷新`仍只重新加载历史任务列表；本按钮负责剪映内容快照同步。
- 不在运行时读取或修改剪映 `rp.db`，不自动改写 `templates/sdk_resource_compatibility.json`。
- 不改变 `web/api_workflow.py` 的 GET-only 只读边界；新写操作归入 `/api/console/*` 维护入口族。

### 1.3 界面落地口径（需知悉的现状）

当前 Workflow Monitor 页面只有「历史任务」与「节点状态」两个展示区，**没有**独立的「文字内容 / 花字样式 / 文字动画」面板。为满足「保持现有布局与交互不变」：

- 不新增第三个面板；
- 同步结果写入前端模块状态 `jianyingContentSnapshot`，并通过统一应用函数更新：
  1. 顶栏按钮右侧的紧凑状态摘要（如 `文字 6 条 · 花字 1/2 可用 · 动画 0/78 可用`）；
  2. 页面上所有声明了 `data-jianying-content="text|flower|animation"` 的绑定节点（当前为空；后续新增剪映内容面板可直接消费，零接口改动）；
  3. 当前订阅任务的详情/内容数据缓存（`window` 级只读快照，供同页其他模块使用）。

---

## 2. 现状核对（代码事实）

### 2.1 前端界面

- 页面入口：`monitor_fastapi.py` 的 `GET /` → `web/monitor.html`。
- 顶栏结构（`web/monitor.html` 第 123-132 行）：
  - `<h1>Workflow Monitor</h1>`
  - `<input id="threadInput">`
  - `<span id="chip">`、`<span id="counts">`、`<span id="meta">`
  - 右侧链接「创建任务 →」「节点图视图 →」和 `#btnTheme` 主题按钮。
- 左侧历史任务区（第 135-149 行）：`h2 历史任务` + 搜索框 + `#btnHistoryRefresh`（刷新）+ `#btnCleanCache`（清除缓存）+ 表格。
- 脚本区：
  - 已具备 `ensureCsrf()` 与 `postJson(url, body)`（第 589-610 行），写请求自动携带 `X-CSRF-Token`；
  - 已具备 `loadHistory()`、SSE `subscribe()` / `disconnect()` 与 `monitor` 状态对象；
  - 目前没有「更新剪映内容」按钮，也没有任何 `/api/console/jianying-content/*` 调用。

### 2.2 后端接口与安全边界

- `web/api_workflow.py`：`/api/workflow/*` 严格只读（`/graph`、`/node-names`、`/runs/{tid}`、`/runs/{tid}/events`、`/runs/{tid}/resume-status`），`_verify_same_origin` 做同源校验。
- `web/api_console.py`：挂载前缀 `/api/console`，写接口统一 `_verify_same_origin` + `_enforce_csrf(request)`（第 137-151 行）；已有维护入口 `POST /cache/clear`（第 997-1041 行）采用冷却限流与活跃任务 409 保护；`validate_thread_id` 来自 `web.console_uploads`，限制 `[A-Za-z0-9_.:-]{1,128}`。
- 草稿路径白名单参考：`api_console.py` 的 `_allowed_open_roots()`（`CONSOLE_OUTPUTS_ROOT` 与 `JIANYING_DRAFT_ROOT`，第 669-679 行）。
- `monitor_fastapi.py` 已挂载 `console_router`，新接口放在 `api_console.py` 无需改动应用装配。

### 2.3 可复用的剪映内容数据与校验入口（前文分析结论）

| 数据类型 | 资源/解析来源 | 关键复用函数 | 可用性判定 |
|---|---|---|---|
| 文字内容 | 真实草稿 `draft_path` 指向的 `draft_content.json`；任务目录 `.autovideo_draft_build_spec.json` | 现有 checkpoint state（`web/gate_state.py::fetch_state_values`、`console_service._fetch_checkpoint_values`）、任务目录 `manifest.json` 的 `draft_path`；spec 用 `load_build_spec` | 草稿/ spec 可读即返回；单侧损坏按 partial 并告警 |
| 花字样式（花字） | `templates/text_flower_resource_library.json`（由 `scripts/import_text_flower_pool.py` 从脱敏证据导入）；本机 `Cache/artistEffect/<effect_id>/<md5>` | `nodes/_text_flower.py::flower_entry_status`、`_pick_flower`、`select_text_flower`；`jy_common/template_library.py::load_resource_libraries`；`jianying_sdk/resource_registry.py::compat_status`；`jy_common/cache_manifest.py::build_cache_manifest` | 六态：`disabled/unverified/cache_missing/cache_unverified/verification_stale/ready`；只有 `ready` 可用；编译期还需 `compat_status("flower", id)=="supported"` |
| 文字动画配置 | `templates/text_resource_library.json`（由 `scripts/build_resource_library.py` 从 vendored metadata 生成）；本机 `Cache/effect/<effect_id>/<md5>`；`jy_common/hook_title.py::HOOK_ANIMATION_CANDIDATES` | `nodes/node_10_inject_text_fx.py::_intro_usable`、`_pick_intro_animation`；`jy_common/native_fx.py::text_animation_cache_available`；`resource_registry.compat_status("text_intro", id)` | 双条件：`verified=True` 且 `Cache/effect/<effect_id>/<md5>` 目录存在；无可用项时返回 `degraded_reason`（当前本机实测：`pool_size=78, usable_count=0`） |
| 配置项 | `config.py` | `TEXT_FX_INTRO_POOL_MODE`、`TEXT_FX_INTRO_ANIMATION`、`TEXT_FLOWER_ENABLED`、`TEXT_FLOWER_POOL_MODE`、`TEXT_FLOWER_NAME`、`JIANYING_CACHE_ROOT`、`JIANYING_ARTIST_EFFECT_CACHE_ROOT`、`TEXT_BUBBLE_ENABLED` | 读取当前进程值；环境变量在进程启动时固化 |
| 草稿实际应用效果 | `draft_content.json` 的 `materials.effects`（`type="text_effect"` 含 `effectStyle`）、`materials.material_animations`、文本轨段 `extra_material_refs` | 只读 JSON 解析，沿用 `draft_ops/draft_integrity.py::_text_decoration_draft_facts` / `check_text_flowers` 的识别口径 | 仅作 UI 展示的“当前草稿已应用”事实 |

**重要口径（沿用前文分析）**：
- 本机 `templates/text_flower_resource_library.json` 当前 2 条：`互动立体`（`cache_missing`）、`火焰燃烧花字`（`ready`）；`flower` 交叉表 2 条 supported。
- 本机 `text_resource_library.json` intro 78 条中仅 2 条 verified，缓存目录均不存在 → 当前字幕动画选取为 `None`（`no_usable_verified_cache`）；开场标题动画候选「冲屏位移」缓存同样不存在。
- 真实草稿路径以 `state["draft_path"]` / `outputs/<thread_id>/manifest.json` 的 `draft_path` 为准，`outputs/<thread_id>/drafts/draft_content.json` 只是早期快照，不作为文字内容主数据源。

### 2.4 当前缺口

1. 缺少「更新剪映内容」按钮与其状态反馈区。
2. 缺少一个统一的、可被 Web 复用的「剪映内容只读快照」服务：文字内容、花字池状态、动画池状态目前只分散在 `node_10/10b` 与资源导入脚本中，没有统一的 JSON 聚合出口。
3. 没有可被前端消费的剪映内容快照数据结构与无刷新应用函数。

---

## 3. 总体方案

### 3.1 架构图

```text
Workflow Monitor (/，web/monitor.html)
  └─ [更新剪映内容] 按钮 + #jianyingSyncStatus 状态文本
       │ 点击（idle → syncing；按钮 disabled，文案「同步中…」）
       ▼
POST /api/console/jianying-content/sync   (web/api_console.py)
       │ 同源校验 _verify_same_origin
       │ CSRF 校验 _enforce_csrf
       │ 参数校验 validate_thread_id(可选 thread_id)
       │ 单飞锁/冷却（防重复点击）
       ▼
web/jianying_content_service.py  (新增，只读聚合)
  ├─ collect_text_content()     草稿 materials.texts + 文本轨段 + spec.subtitles
  ├─ collect_flower_config()    资源池重读 + flower_entry_status + compat + 选择器 + 草稿实际花字
  └─ collect_animation_config() 资源池重读 + verified/cache 守卫 + 池选 + 草稿实际动画 + hook 候选
       │
       ▼
统一响应快照 { ok, status, synced_at, thread_id, text_content, flowers, text_animations, ... }
       │
       ▼
前端 applyJianyingContentSnapshot(snapshot)
  ├─ 更新模块状态 jianyingContentSnapshot
  ├─ 更新 #jianyingSyncStatus 摘要（aria-live）
  ├─ 更新 [data-jianying-content] 绑定节点（如有）
  └─ 不刷新页面、不重连 SSE、不改变现有布局
```

### 3.2 设计原则

1. **只读同步**：不改草稿、不改 spec、不改模板、不触发工作流；重复点击幂等。
2. **同源复用**：花字/动画可用性判定直接复用现有守卫函数，绝不在 Web 层重写一套判断逻辑或按名称猜资源。
3. **无刷新**：响应即状态；SSE 连接、历史列表、节点状态保持现状；仅在成功时可选异步 `loadHistory()` 以刷新列表状态列（不重置订阅）。
4. **可测试**：前端状态机放在 `web/static/*.mjs` 纯逻辑模块（可在 Node 中单测）；后端聚合逻辑无 FastAPI 依赖依赖，便于 pytest 单测。
5. **最小 UI 侵入**：一个按钮 + 一段内联状态文本，沿用现有 CSS 变量与主题（深/浅色自动适配）。

---

## 4. 前端实现计划

### 4.1 按钮位置与样式（保持布局不变）

在 `web/monitor.html` 的 `#topbar` 内：

```html
<div id="topbar">
  <h1>Workflow Monitor</h1>
  <button class="btn" id="btnSyncJianyingContent"
          title="拉取当前任务最新的文字内容、花字样式与文字动画配置并应用到当前界面（只读同步，不触发工作流）">更新剪映内容</button>
  <span id="jianyingSyncStatus" role="status" aria-live="polite"></span>
  <input id="threadInput" ... />
  ...
</div>
```

- 位置：`h1` 之后、`#threadInput` 之前，即界面左上方；不移动任何既有元素。
- 样式：直接复用 `.btn`（padding/font-size/border-radius 与「刷新」「清除缓存」一致），新增极少量样式：
  - `#jianyingSyncStatus { font-size:11px; color:var(--muted); max-width:220px; white-space:nowrap; overflow:hidden; text-overflow:ellipsis; }`
  - 状态语义色：`.sync-ok { color: var(--chip-done-text); }`、`.sync-warn { color: var(--chip-wait-text); }`、`.sync-err { color: var(--chip-fail-text); }`。
- 响应式：顶栏为 `display:flex; gap:10px`，状态文本使用 `min-width:0` / 省略号，窄屏不换行撑高（顶栏固定 52px）。
- 无障碍：按钮 `type="button"`；状态区 `role="status" aria-live="polite"`；加载中 `aria-busy="true"`。

### 4.2 交互状态机

新增纯逻辑模块 `web/static/jianying_content_sync.mjs`（与 `workflow_monitor.mjs` 同风格：无 DOM 依赖、可 Node 单测）：

```text
idle ──click──▶ syncing（按钮 disabled，文案「同步中…」；状态区「正在更新剪映内容…」）
syncing ──200 且无 warnings──▶ success（按钮恢复「更新剪映内容」，状态区绿色摘要）
syncing ──200 且 status=partial──▶ success-with-warning（按钮恢复，状态区黄色摘要）
syncing ──HTTP 错误 / 网络异常 / 解析失败──▶ error（按钮恢复，状态区红色错误文案，保留旧快照）
syncing 中再次点击被忽略（按钮 disabled + JS 状态守卫双重保护）
```

- 请求期间禁止重复提交；失败可立即重试。
- 状态摘要示例：
  - 成功：`已更新 · 文字6条 · 花字1/2可用 · 动画0/78可用`
  - 部分成功：`部分更新 · 文字6条 · 花字1/2可用 · 动画 —（部分读取失败）`
  - 失败：`更新失败：<可读原因>`（无堆栈、无本机绝对路径）
- 完整明细写入状态区 `title` 或 `dataset.tooltip`（悬浮可看：各资源名称、可用数、降级原因等）。

### 4.3 请求与「应用到当前界面」

在 `monitor.html` 模块脚本中：

1. 点击处理：
   - 立即进入 `syncing`；调用现有 `postJson(CONSOLE_API_PATHS.syncJianyingContent, { thread_id })`；
   - `thread_id` 取值优先级：`liveThreadId`（当前 SSE 订阅）→ `threadInput.value.trim()` → URL `thread_id`；为空则不传，由服务端返回「仅同步全局资源池」的结果。
2. 成功应用 `applyJianyingContentSnapshot(snapshot)`：
   - 更新模块变量 `jianyingContentSnapshot` 与 `jianyingSyncState`；
   - 更新 `#jianyingSyncStatus` 文案/颜色/`title`；
   - 更新所有 `[data-jianying-content]` 绑定节点（当前页面无绑定节点，为后续面板预留）；
   - 派发 `window.dispatchEvent(new CustomEvent("jianying-content-synced", { detail: snapshot }))`，供同页或未来模块监听；
   - **不执行** `location.reload()`、**不执行** `subscribe()` 重连、**不重建** `monitor` 状态；如需刷新历史状态列，调用 `loadHistory(false)`（局部重拉列表，不触碰 SSE 与顶栏状态摘要）。
3. 失败处理：
   - `jianyingSyncState = "error"`，按钮恢复可用，状态区显示错误并保留上一次成功快照；
   - 复用 `friendlyError(status, detail)` 生成可读文案（已有 `workflow_console.mjs` 导入）。
4. 页面初始化：
   - 读取 `workflow_console.mjs` 新增的 `CONSOLE_API_PATHS.syncJianyingContent = "/api/console/jianying-content/sync"`；
   - 不自动发起同步（避免页面加载即产生请求）；仅按钮点击触发。

### 4.4 布局不回归措施

- 不修改 `#layout`、`#left`、`#history`、`#nodes` 的任何结构性 CSS。
- 新增元素均在同一行 `#topbar` 内，不改变 52px 高度；`#topbar` 现有 `h1 margin:0 10px 0 0` 与 `gap:10px` 即可容纳。
- 通过浏览器截图对比（深/浅主题）确认：历史任务表、节点状态表、右侧链接位置、主题按钮位置与尺寸不变。

---

## 5. 后端实现计划

### 5.1 接口定义

- 路由：`POST /api/console/jianying-content/sync`（新增于 `web/api_console.py`，复用 `/api/console` router）。
- 请求体（Pydantic `SyncJianyingContentBody`）：

```json
{
  "thread_id": "console-fe98a8d3c2f7"
}
```

- `thread_id` 可选：省略/空串表示「仅同步全局资源池配置」，`text_content.status="no_thread"`；传入则必须通过 `validate_thread_id`（非法 → 400）。
- 响应：`200 application/json`，示例：

```json
{
  "ok": true,
  "status": "ok",
  "synced_at": "2026-12-21T20:30:00+00:00",
  "thread_id": "console-fe98a8d3c2f7",
  "text_content": {
    "status": "ok",
    "source": "draft+spec",
    "language_counts": {"zh": 6, "en": 0},
    "subtitles": [
      {
        "subtitle_id": "text-zh-1",
        "language": "zh",
        "start_us": 0,
        "end_us": 2000000,
        "text": "甩镜一开，海就在脚下。",
        "wrap_content": null
      }
    ],
    "opening_title": "马六甲海上清真寺之旅",
    "applied_decorations": {
      "flowers": [{"name": "火焰燃烧花字", "effect_id": "7371391474404986150", "source": "draft"}],
      "animations": [],
      "manual_flower_detected": true
    },
    "warnings": []
  },
  "flowers": {
    "enabled": true,
    "pool_mode": "auto",
    "pool_size": 2,
    "status_counts": {"ready": 1, "cache_missing": 1},
    "usable_count": 1,
    "selected": {
      "name": "火焰燃烧花字",
      "effect_id": "7371391474404986150",
      "resource_id": "7371391474404986150",
      "md5": "d52e735b99d974586cac1d861d8c0d65",
      "verification": "cache_verified",
      "compatible": "supported"
    },
    "items": [
      {"name": "互动立体", "effect_id": "7407340226189757733", "verified": true, "cache_status": "cache_missing", "compatible": "supported", "usable": false},
      {"name": "火焰燃烧花字", "effect_id": "7371391474404986150", "verified": true, "cache_status": "ready", "compatible": "supported", "usable": true}
    ],
    "warnings": []
  },
  "text_animations": {
    "pool_mode": "auto",
    "configured_name": "新年打字机",
    "pool_size": 78,
    "usable_count": 0,
    "selected": null,
    "degraded_reason": "no_usable_verified_cache",
    "selection_audit": {"pool_size": 78, "usable_count": 0, "seed_start_index": null, "selected_index": null, "fallback_offset": null},
    "hook_title": {
      "candidates": [
        {"name": "冲屏位移", "effect_id": "1643884", "verified": true, "cache_available": false, "usable": false}
      ]
    },
    "warnings": ["[node_10] 无可用入场动画资源,动画降级不进 spec"]
  },
  "warnings": []
}
```

- 说明：
  - 响应不包含本机缓存绝对路径（`cache_root` 以 `<local_cache_root>` 脱敏，沿用 `node_10._redact_audit` 口径）；
  - `selected` 为只读复算结果，不写入任何 spec/草稿；
  - `status` 取值：`ok`（全部采集成功）、`partial`（某区采集失败但有部分数据，如草稿不可读）、失败时走 HTTP 4xx/5xx。

### 5.2 新增服务模块 `web/jianying_content_service.py`

职责：只读聚合，不依赖 FastAPI Request/Response，返回纯 dict；全部重 IO 允许调用方用 `run_in_threadpool` 包裹。

#### 5.2.1 `collect_text_content(thread_id)`

1. 解析真实草稿目录（服务端可信来源，绝不接受前端路径）：
   - 首选：`web.gate_state.fetch_state_values(thread_id)` / `console_service._fetch_checkpoint_values(thread_id)` 读取 state 的 `draft_path`（中文）与 `draft_dir_en_branch`（英文）；
   - 回退：`CONSOLE_OUTPUTS_ROOT / thread_id / manifest.json` 的 `draft_path`；
   - 路径校验：必须位于 `CONSOLE_OUTPUTS_ROOT` 或 `JIANYING_DRAFT_ROOT` 白名单根内（复用 `_allowed_open_roots` 同款逻辑），越界直接拒绝；
   - 注意优先级：真实草稿路径以 `state["draft_path"]` / manifest 为准，不使用 `outputs/<thread_id>/drafts/draft_content.json` 作为主源（早期快照）。
2. 读取 spec（若存在）：`nodes._draft_build_spec.load_build_spec(draft_dir)`（兼容 None；只读），取 `subtitles`：
   - 字段：`subtitle_id / language / start_us / end_us / text / wrap_content`；
   - 按 `(start_us, subtitle_id)` 排序；上限 500 条（沿用 `_AI_CONTENT_MAX_CUES`），单文本截断 2000 字符（沿用 `_AI_CONTENT_MAX_TEXT`）。
3. 读取真实草稿 `draft_content.json`（若存在）：
   - `materials.texts[]`：解析 `content` JSON 字符串中的 `text` 与 `styles[0].effectStyle`；
   - 文本轨（`track.type == "text"`）：按 `material_id` 关联文本素材，读取段 `target_timerange` 与 `extra_material_refs`；
   - 通过 `hook_title.HOOK_TRACK_ID` / `HOOK_TITLE_TRACK_NAME` 识别 `opening_title` 标题轨并单独返回 `opening_title`，不混入字幕列表；
   - 语言划分：`Subtitles` / `Subtitles_en` 等轨名或 `subtitle_id` 前缀（spec 优先提供 `language`）。
4. 与 spec 合并：
   - 以草稿中实际文本内容为「最新文字内容」（可包含剪映 GUI 手工改动）；
   - spec 用于补充 `subtitle_id`、语言、起止时间；若草稿缺失则 `source="spec"` 回退；若两者都缺失返回 `status="unavailable"` + warning，不让整个请求失败。
5. 顺带提取草稿实际已应用装饰（只读）：
   - 花字：`materials.effects` 中 `type=="text_effect"` 条目，关联文本段 `extra_material_refs` 与 `content.styles[0].effectStyle`，输出 `applied_decorations.flowers`；
   - 动画：`materials.material_animations` 被文本段引用的条目，输出 `applied_decorations.animations`（name/type/effect_id/duration）；
   - 手工识别沿用 QA 口径：带 `autovideo_role="text-flower"` 或 effect_id 属于 spec 计划为流水线产物；否则标记 `manual_flower_detected=true`（如真实草稿中「火焰燃烧花字」手工样本）。
6. 解析任何 JSON 失败/文件缺失：捕获异常写入 `warnings`，按可用部分返回 `partial`，绝不抛 500 裸栈。

#### 5.2.2 `collect_flower_config(job_id, draft_facts)`

1. 重新从磁盘加载资源库（每次请求新读，避免缓存）：
   `load_resource_libraries(fx_template=..., fx_resource=..., text_resource=..., text_flower_resource="templates/text_flower_resource_library.json", text_bubble_resource="templates/text_bubble_resource_library.json")` 或直接读取 `text_flower_resource_library.json`。
2. 逐条计算：
   - `status = flower_entry_status(row, config.JIANYING_ARTIST_EFFECT_CACHE_ROOT)`（内部走 `flower_effect_cache_available` + `build_cache_manifest` 校验 `verification.cache_manifest_sha256`）；
   - `compat = resource_registry.compat_status("flower", effect_id)`（交叉表 `templates/sdk_resource_compatibility.json`）；
   - `usable = (status == "ready" and compat == "supported")`；
   - 输出 `items[]` 仅含 `name/effect_id/resource_id/verified/cache_status/compatible/usable`（不含本机路径）。
3. 复算当前选择：`select_text_flower(lib, job_id=job_id, enabled=config.TEXT_FLOWER_ENABLED, tag="sync", cache_root=config.JIANYING_ARTIST_EFFECT_CACHE_ROOT)`；把 `selected` / `selection_audit`（`cache_root` 脱敏）写入响应。
4. `job_id` 来源：优先草稿 spec 的 `job_id`；否则使用 `thread_id`（与 node_10/10b `resolve_job_id` 口径一致；无 thread 时用空串并标注）。
5. 合并 `draft_facts.applied_decorations.flowers`，让界面同时看到「草稿当前实际花字」与「资源池可选项」。
6. 开关关闭（`TEXT_FLOWER_ENABLED=False`）：`enabled=false`，`selected=null`，返回库状态供诊断，不算失败。

#### 5.2.3 `collect_animation_config(job_id, draft_facts)`

1. 重新读取 `templates/text_resource_library.json`（intro/loop/outro；字幕动画仅取 intro VIP 池，与 node_10 一致）。
2. 复用判定：
   - `usable_count`：对 `intro` 行按 `verified and text_animation_cache_available(row, config.JIANYING_CACHE_ROOT)` 统计；
   - 池模式与默认名：`config.TEXT_FX_INTRO_POOL_MODE`、`config.TEXT_FX_INTRO_ANIMATION`；
   - 复算选择：调用 `_pick_intro_animation(lib, job_id)`，返回 `selected`（name/effect_id/resource_id/duration_s/md5）、`degraded_reason` 与审计（脱敏 `cache_root`）；
   - 交叉表：`resource_registry.compat_status("text_intro", effect_id)`（对可用项核对 `supported`，当前 78/78 supported）。
3. 标题动画（独立路径）：读取 `jy_common.hook_title.HOOK_ANIMATION_CANDIDATES`，逐条输出 `verified` 与 `cache_available = text_animation_cache_available(cand, config.JIANYING_CACHE_ROOT)`、`usable`。
4. 合并 `draft_facts.applied_decorations.animations`，并附带 `warnings`（如当前无可用 verified 缓存资源）。
5. 不修改 `config` 模块常量；如需展示配置值，直接读取当前进程值并在文档注明：环境变量在进程启动时已固化，修改后需重启 7860 服务才生效。

#### 5.2.4 合并与脱敏

- 返回顶层 `warnings` = 三者 warnings 汇总（去重）；任一区 `status="unavailable"` 且其他区有数据 → 顶层 `status="partial"`；全部失败 → HTTP 503 或 500（只返回可读原因，不泄露堆栈/绝对路径）。
- 统一使用递归脱敏函数清除 `cache_root`/`roles` 中出现的本机绝对路径（替换为 `<local_cache_root>`），与 `node_10._redact_audit` 保持一致。
- 响应大小保护：字幕最多 500 条、文本截断 2000 字符、资源池逐条仅保留必要字段。

### 5.3 路由与安全/并发

在 `web/api_console.py` 新增：

```python
class SyncJianyingContentBody(BaseModel):
    thread_id: Optional[str] = None

@router.post("/jianying-content/sync")
def sync_jianying_content(request: Request, body: SyncJianyingContentBody | None = None) -> JSONResponse:
    ...
```

处理顺序（与 `clear_cache` 对齐）：

1. `_verify_same_origin(request)`：拒绝跨源。
2. `_enforce_csrf(request)`：浏览器请求必须携带 `X-CSRF-Token`（前端 `postJson` 已自动处理）。
3. 参数校验：`thread_id` 非空时 `validate_thread_id` → 400。
4. 单飞互斥：模块级 `threading.Lock`（或带时间戳的运行标记）——同步中再次请求直接 409 `同步正在进行中，请稍候`；前端按钮同时禁用作为双重保护。
5. 冷却（可选）：`JIANYING_CONTENT_SYNC_COOLDOWN_SEC`（默认 0-2s，避免脚本连点风暴，不阻断正常使用）。
6. `run_in_threadpool` 调用 `jianying_content_service.sync_snapshot(thread_id)`（Windows 事件循环与同步 IO 安全）。
7. 异常处理：
   - `ValueError`（参数/路径越界）→ 400；
   - 服务不可用/文件全部不可读 → 503，`detail` 可读；
   - 未预期异常 → 500，`detail="剪映内容同步失败: <类型>"`，日志记录完整堆栈（不返回前端）。
8. 本接口**不检查**活跃任务 409（只读，不写任何运行文件）；可与运行中任务并存；读取草稿遇并发写入导致 JSON 解析失败时降级 `partial` 并附 warning，**不重试篡改**。

---

## 6. 文件改动清单（计划）

| 文件 | 类型 | 改动内容 |
|---|---|---|
| `web/jianying_content_service.py` | 新增 | 只读聚合服务：`collect_text_content` / `collect_flower_config` / `collect_animation_config` / `sync_snapshot` / 脱敏与大小限制 |
| `web/api_console.py` | 修改 | 新增 `POST /api/console/jianying-content/sync` 路由、请求体模型、单飞锁与错误映射 |
| `web/static/jianying_content_sync.mjs` | 新增 | 前端纯逻辑：`SYNC_API_PATH`、状态机 reducer、`formatSyncSummary`、`applyJianyingContentSnapshot` 纯函数、可读错误映射 |
| `web/static/workflow_console.mjs` | 修改 | `CONSOLE_API_PATHS` 增加 `syncJianyingContent: "/api/console/jianying-content/sync"` |
| `web/monitor.html` | 修改 | `#topbar` 左侧新增按钮与 `#jianyingSyncStatus`；接入状态机、`postJson`、无刷新应用逻辑、少量 CSS；不调整既有布局 |
| `web/tests/jianying_content_sync.test.mjs` | 新增 | Node 测试：按钮路径/状态机/摘要/无刷新应用/错误态 |
| `tests/unit/test_jianying_content_sync_service.py` | 新增 | 后端单测：三类采集、守卫状态、草稿解析、脱敏、路径越界、partial 语义 |
| `tests/unit/test_api_jianying_content_sync.py`（或并入现有 api_console 测试） | 新增 | 路由测试：CSRF/Origin/400/409/200/503 及响应结构 |
| `web/tests/workflow_monitor.test.mjs`（可选补充） | 修改 | 只补充 monitor 页面静态约定测试（若现有测试含 HTML 结构断言） |

**不改动**：`templates/*.json`、`nodes/node_10_inject_text_fx.py`、`nodes/_text_flower.py`、`jianying_sdk/*`、`vendor/*`、`monitor_fastapi.py`（路由已由 `console_router` 挂载）、任何草稿/spec 文件。

---

## 7. 测试计划

### 7.1 前端单测（Node，`web/tests/jianying_content_sync.test.mjs`）

1. 初始状态 `idle`，点击后进入 `syncing`，按钮 `disabled=true`、文案「同步中…」。
2. `syncing` 中再次触发被忽略（不重复发请求）。
3. 200 `ok` → 状态 `success`，摘要格式包含文字/花字/动画计数，按钮恢复、`disabled=false`。
4. 200 `status="partial"` → 状态 `success-with-warning`，黄色状态 + 摘要保留 warning 数。
5. 网络异常/HTTP 500/403 → `error`，按钮恢复，状态区显示可读错误，旧快照不被清空。
6. `applyJianyingContentSnapshot` 不触发页面重载、不重建 SSE 订阅（通过注入 mock 断言 `subscribe`/`location.reload` 未被调用）。
7. 深/浅主题下状态文本与按钮样式类名正确（纯文本/类名断言）。
8. 模块可在 Node 直接 import，无浏览器全局依赖（沿用 `workflow_monitor.mjs` 测试风格）。

### 7.2 后端单测（pytest）

1. `collect_text_content`：
   - spec + 真实草稿同时存在：返回草稿文字内容并关联 `subtitle_id/language/start/end`；`opening_title` 不混入字幕；
   - 仅 spec 存在：回退 `source="spec"`；
   - 草稿缺失/损坏：`status="unavailable"` + warning，不抛异常；整个响应 `partial`；
   - 路径越界（`draft_path` 指向白名单外）：拒绝（400/安全错误），不读取。
2. `collect_flower_config`：
   - 构造临时池与临时缓存目录：验证 `ready / cache_missing / cache_unverified / verification_stale / unverified / disabled` 六态分类；
   - `compat_status != supported` → `usable=false`；
   - 响应不含本机缓存绝对路径；
   - 当前真实池复算：2 条（1 `ready`、1 `cache_missing`），`selected` 为「火焰燃烧花字」（仅当本地缓存存在时；测试用临时池/临时根隔离，不依赖本机状态）。
3. `collect_animation_config`：
   - verified + 缓存目录存在 → usable；缺失 → `no_usable_verified_cache`；
   - `auto` 模式复现 `_pick_intro_animation` 的 seed/index 审计；`fixed` 模式使用配置名；
   - hook 候选缓存状态正确。
4. 路由/安全：
   - 缺 CSRF 的带 Origin 请求 → 403；跨源 Origin → 403；非法 `thread_id` → 400；
   - 并发第二次请求 → 409；成功响应结构与示例一致；503 时 detail 不泄露路径/堆栈。
5. 只读性：
   - 以 monkeypatch/文件哈希断言调用前后草稿、spec、`templates/*.json` 字节级不变。

### 7.3 手工/浏览器验收

1. 打开 `http://127.0.0.1:7860/`：确认左上方出现「更新剪映内容」按钮，历史任务区与节点状态区布局、宽度、高度无变化；深/浅主题均正常。
2. 选择一个已有任务（如 `console-fe98a8d3c2f7`）后点击：
   - 立即显示「同步中…」且按钮禁用；
   - 完成后无页面刷新，SSE 仍保持连接（历史行仍保留 `live-row` 订阅标记，节点状态不重连、不闪烁）；
   - 状态摘要显示最新文字条数、花字可用数（如 `1/2`）、动画可用数（如 `0/78`）；
   - 悬浮状态摘要可查看资源明细与降级原因。
3. 不选择任何任务时点击：返回全局资源池同步结果，提示「未选择任务，仅同步全局配置」。
4. 断开网络/停止 7860 服务后点击：状态区显示可读失败原因，按钮恢复可再次点击；页面其余部分保持原状。
5. 快速连点：仅一次请求，无重复请求风暴。

---

## 8. 验收标准

- [ ] 按钮位于 Workflow Monitor 左上方（顶栏标题后），复用既有 `.btn` 样式，现有布局与交互无回归。
- [ ] 点击触发 `POST /api/console/jianying-content/sync`（同源 + CSRF），带 `thread_id` 时返回该任务真实草稿最新文字内容、花字状态/选择结果、文字动画状态/选择结果；不带时仅同步全局配置。
- [ ] 加载中、成功、部分成功、失败四态均有明确反馈；加载中不可重复点击；失败保留旧快照并可重试。
- [ ] 同步成功后无需手动刷新即可看到状态摘要与绑定数据更新；页面未 reload、SSE 未中断。
- [ ] 花字/动画可用性判断与现有 `node_10/_text_flower` 守卫口径一致（包含 verified、缓存目录、manifest SHA、SDK 交叉表），无重复实现或语义漂移。
- [ ] 响应脱敏（无本机缓存绝对路径）；路径解析仅来自服务端可信来源；非法 `thread_id`/越界路径被拒绝。
- [ ] 草稿、spec、模板文件在同步前后字节不变；不触发任何工作流执行/恢复。
- [ ] 新增单测与现有前端/后端测试全部通过。

---

## 9. 风险与回退

| 风险 | 影响 | 缓解 |
|---|---|---|
| Web 进程导入 `nodes/node_10_inject_text_fx.py` 依赖 LangGraph/LangChain 等重模块 | 7860 启动/首请求变慢，耦合加重 | 优先将纯只读守卫抽到 `jy_common/text_fx_status.py`（复用函数逻辑，node_10 改为调用同一函数，行为不变）；或服务层延迟 import + `run_in_threadpool`；若测试显示启动明显变慢则执行前者 |
| 读取运行中草稿时遇到并发写入导致 JSON 半截 | 单次同步 `partial` 警告 | 草稿写入已走 `safe_write_draft` 原子替换，读取失败捕获为 warning 并返回其他区结果；不重试写入、不阻塞运行任务 |
| 用户把「更新剪映内容」误认为会重写剪映草稿/重新生成视频 | 预期偏差 | 按钮 `title` 与文档明确「只读同步，不改草稿/不触发工作流」；成功后摘要写明「已同步」而非「已写入草稿」 |
| 「最新」定义与磁盘资源池不同步（例如剪映刚下载的新花字未导入资源池） | 界面显示旧的池状态 | 同步以当前资源池 + 本机缓存实时校验为准；若检测到证据文件/缓存可能更新，响应附 `pool_stale` 提示；是否一键重建模板列为可选评估，不默认写盘 |
| 环境变量配置在 `config` import 期固化 | 修改 env 后不重启 7860 不生效 | 文档与按钮 title 注明；如需支持热读，需单独评审 config 改造，不在本期范围 |
| 响应体过大或泄露本地路径 | 性能/隐私 | 限制字幕/文本长度，路径统一脱敏，资源池逐条只返回必要字段 |
| 新接口破坏监控页只读约定 | 架构边界 | 接口归入 `/api/console/*` 维护入口（同 `cache/clear`），不改 `/api/workflow/*`；仍需同源+CSRF；只读 IO |

**回退方案**：本功能仅新增按钮、路由与只读服务，不改变任何数据与现有接口行为；若需回退，删除新增路由与前端按钮/模块即可恢复到当前 Workflow Monitor 状态，无数据迁移或草稿兼容性负担。

---

## 10. 实施顺序

1. **服务层**：新增 `web/jianying_content_service.py` 三个只读采集器 + 脱敏 + 单测（先用现有资源池与真实草稿只读验证响应结构）。
2. **接口层**：`web/api_console.py` 新增 `POST /api/console/jianying-content/sync`（CSRF/Origin/校验/单飞/错误映射）+ 路由单测。
3. **前端纯逻辑**：新增 `web/static/jianying_content_sync.mjs`（状态机/摘要/应用函数）与 `workflow_console.mjs` API 路径 + Node 单测。
4. **页面接线**：`web/monitor.html` 顶栏左侧加按钮与状态区、CSS、点击/应用逻辑。
5. **回归与验收**：前端现有测试、后端相关单测、`monitor.html` 静态检查；启动 7860 手工验收布局/四态/无刷新/只读性。
6. **文档收尾**：补充本方案落地记录与验收结果（如有需要）。

---

## 11. 假设与待确认项

1. **按钮位置口径**：按「界面左上方」取 `#topbar` 标题之后（最左上区域）；若更希望放在左侧「历史任务」标题栏（`刷新` 旁边），只需移动 DOM 两行，接口与状态机不变（待确认）。
2. **只读同步边界**：本方案默认按钮只拉取并应用快照到界面，不自动重写 `templates/*.json` 或剪映草稿；若需要「一键重建资源池/交叉表」，建议作为独立维护动作并加锁、备份与审计，不混入界面同步默认流程（待确认）。
3. **当前界面无独立剪映内容面板**：本方案通过顶栏摘要 + 前端状态快照 + `data-jianying-content` 绑定点应用数据；若后续需要完整展开文字/花字/动画列表，可基于同一响应直接扩展面板，不需要改动后端接口（待确认）。
4. **`thread_id` 来源**：优先当前订阅任务，其次输入框，最后 URL 参数；都不存在则执行全局资源池同步（不报错）。
5. **配置热更新**：沿用当前 `config.py` 进程启动期读环境变量的机制，不在本期做热加载。
