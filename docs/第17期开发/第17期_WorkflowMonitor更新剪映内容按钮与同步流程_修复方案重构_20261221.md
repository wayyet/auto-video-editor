# 第17期修复方案重构：Workflow Monitor「更新剪映内容」按钮与只读同步流程

> **文档类型**：原方案审查、源码交叉核验、根因分析、设计与执行计划  
> **重构日期**：2026-12-21  
> **仓库**：[`wayyet/auto-video-editor`](https://github.com/wayyet/auto-video-editor)  
> **审查分支**：`main`  
> **审查基线**：`23878603245613c5d4057e484cb1ac70f4775b21`  
> **原始方案**：`docs/第17期开发/第17期_WorkflowMonitor左上角更新剪映内容按钮与同步流程实现计划方案_20261221.md`  
> **关联报告**：`docs/第17期开发/第17期_剪映草稿花字与文字动画未生效及未自动选中根因分析_20261221.md`、`docs/第17期开发/第17期_剪映花字与文字动画修复方案重构_20261221.md`  
> **本次审查性质**：只读读取 GitHub `main` 分支文档与源码；未修改仓库、未执行项目测试、未访问运行中的 Windows/剪映机器、未读取其本机缓存或真实草稿。  
> **追加修订（2026-12-21，已实施）**：按钮显示文案由「更新剪映内容」改为「更新文字/花字/动画」；在页面左下方新增「文字/花字/动画计算状态」面板，展示进度、当前状态、成功/失败数量、异常提示与最终结果；计算改走可轮询的分阶段作业接口。完整方案、数据来源、文件筛选与去重、异常处理、结果展示、验证要点与改动清单见 §14；元素 ID 与旧 `/sync` 接口保留兼容。

---

## 0. 执行摘要

### 0.1 总体结论

原方案的产品目标与技术方向基本成立：在 Workflow Monitor 左上角增加「更新剪映内容」按钮，点击后读取任务真实草稿、DraftBuildSpec 和资源配置，计算文字/花字/动画的只读快照，再由前端局部更新，不重载页面、不重连 SSE、不触发工作流，也不写入剪映草稿和资源模板。

但**原方案不宜原样交给开发直接实施**。源码核验发现，至少有以下设计必须修订：

1. **存在重复建设风险**：当前已有 `GET /api/console/runs/{thread_id}/content-details` 和 `console_service.get_ai_content_details()`，已经承担任务存在性验证、任务目录解析、checkpoint 读取和部分文字/字幕内容归一化。新服务应复用其底层能力，不能再建一套平行的任务目录与 checkpoint 读取流程。
2. **当前页面没有真正的剪映内容展示区**：原方案提出把完整快照放进 JS 变量、`window` 缓存和 `CustomEvent`，但当前页面没有对应的消费者。这样只能更新一行状态摘要，不能证明“最新文字内容、花字样式、动画配置已应用到当前界面”。必须明确 MVP 展示范围，或增加一个可访问的展开详情区域；不能把内存赋值描述为用户可见的完整更新。
3. **草稿文本与 spec 字幕的关联不能按数组顺序或 `subtitle_id` 猜测**：`SubtitleSpec.subtitle_id` 是构建计划身份；编译器创建 `TextSegment` 时并没有在当前可见的构造调用中把该 ID 直接传成剪映素材 ID。实际草稿通过 track segment 的 `material_id` 连接 `materials.texts[].id`。需要通过轨道、时间范围和规范化文本建立关联；无法唯一匹配必须报告 `unmatched/ambiguous`，不得按数组索引强行拼接。
4. **“当前任务”优先级原设计有歧义**：原方案优先 `liveThreadId`，但用户可能已经改动 `threadInput` 而没有再次按 Enter 订阅。按钮应以输入框中明确的 thread_id 为优先，再回退当前 SSE 订阅任务/URL；并在响应返回时防止把旧任务快照应用到新选择。
5. **花字和动画的“可用”必须拆成不同层级**：花字 `ready` 是资源池/缓存/manifest 状态，SDK `supported` 是兼容表状态，编译器 `applied` 是本次草稿实际写入事实，剪映 GUI `verified` 是客户端验证结果。动画选择守卫与编译器兼容性也不是同一件事。不能将这些状态合并成一个 `usable` 后对外宣称最终生效。
6. **服务层导入节点模块有启动与耦合风险**：`nodes/node_10_inject_text_fx.py` 会导入节点依赖与配置。原方案虽提到延迟 import/抽取纯逻辑，但未规定优先次序。应先确认是否能无副作用复用；服务层采用延迟导入，若实测导入耗时/耦合不可接受，再抽取共享纯状态函数，并让节点与 Web 共用同一函数，避免两套逻辑漂移。
7. **单进程 `threading.Lock` 不能保证多 worker 全局互斥**：本功能是只读快照，没有必要承诺跨进程全局 409。前端 in-flight 防重复请求应为基础保障；后端如需限流，只能明确说明是进程内保护，或使用有共享存储的协调机制。不要把普通模块锁写成分布式锁。
8. **资源池统计需要按本次审查基线更新**：当前 `main` 花字池为 2 条、2 条 `verified`，兼容表为 2/2 `supported`；intro 动画池为 78 条、2 条 `verified`，兼容表为 78/78 `supported`。这只能证明仓库资源元数据，不证明运行机器缓存目录实时存在。

### 0.2 推荐实施方案

采用“**现有任务详情能力复用 + 新增只读聚合服务 + 只读同步 API + 顶栏状态摘要与可展开详情 + 明确关联置信度**”的方案：

```text
Workflow Monitor
  └─ 更新剪映内容
       ├─ 捕获点击时的 thread_id
       ├─ 前端单飞与状态反馈
       └─ POST /api/console/jianying-content/sync
            ├─ 同源 + CSRF + thread_id 校验
            ├─ 复用任务目录/checkpoint 获取层
            └─ web/jianying_content_service.py（新增，只读）
                 ├─ 文字：真实草稿 + spec + 安全关联
                 ├─ 花字：资源池状态 + 兼容状态 + 实际草稿引用
                 └─ 动画：资源池状态 + 兼容状态 + 实际草稿引用 + Hook 独立信息
                      ↓
                 标准化 JSON 快照（不含本机路径）
                      ↓
                 当前页面局部状态更新（不 reload、不重连 SSE）
```

**实施范围保持只读**：不生成/重建模板，不写剪映缓存，不改 `draft_content.json`、`draft_info.json`、DraftBuildSpec，不修改 checkpoint，不启动/恢复/取消/重试工作流，不运行 `rp.db` 采集。

### 0.3 完成定义

必须同时满足以下条件，才可标记完成：

- 按钮和状态区在 52px 顶栏中正常显示，窄屏、深色/浅色主题均无布局回归。
- 点击按钮只触发一次快照请求；任务选择正确；失败可重试，失败不覆盖上一次成功快照。
- 任务文字内容以真实草稿为优先，spec 仅补充计划元信息；中文、英文与开场标题明确区分。
- 无法确定草稿文本与 spec 字幕对应关系时，明确显示未匹配/歧义，而不是编造 `subtitle_id`。
- 花字、动画分别展示资源池状态、SDK 兼容状态、草稿实际引用状态；人工 GUI 资源不冒充流水线产物。
- 响应 DTO 不含本机绝对路径、缓存文件清单中的敏感字段、堆栈和完整异常对象。
- 同步前后草稿、spec、模板文件字节级不变；工作流状态、事件数、SSE 游标不变。
- 单测、路由测试、前端状态机测试、浏览器手工验收均通过。
- （2026-12-21 追加）左下方计算状态面板实时展示文字/花字/动画的进度、当前状态、成功/失败数量、异常提示与最终结果；按钮显示文案为「更新文字/花字/动画」，仍只读计算、不写草稿、不触发工作流（详见 §14）。

---

## 1. 原方案目标、范围与现有执行内容梳理

### 1.1 原方案要实现的用户行为

| 编号 | 原方案需求 | 目标行为 | 本重构结论 |
|---|---|---|---|
| R1 | 左上方增加「更新剪映内容」按钮 | 放在 `#topbar` 的 `h1` 之后、`threadInput` 之前 | 保留；2026-12-21 追加：显示文案改为「更新文字/花字/动画」，位置/元素 ID 不变（§14） |
| R2 | 点击后更新剪映相关内容 | 读取当前任务与全局资源配置，返回 JSON 快照 | 保留；修订任务选择优先级 |
| R3 | 更新文字、花字、动画 | 同时返回真实草稿事实和资源池可用性 | 保留；拆分数据层级和来源 |
| R4 | 不刷新页面 | 局部更新 JS 状态与状态区，不重载页面、不重连 SSE | 保留 |
| R5 | 不改变原布局 | 不改历史任务区、节点区结构 | 保留；增加窄屏测试 |
| R6 | 反馈同步状态 | `idle/syncing/success/partial/error` | 保留；统一按钮文案和状态摘要 |
| R7 | 沿用前文修复方案 | 复用资源选择器、缓存与兼容性守卫 | 保留；需防止节点模块重型导入 |

### 1.2 明确不做的事项（必须继续保持）

- 不启动、恢复、取消、重试或重建工作流；不触发 LangGraph 节点。
- 不修改 LangGraph state、checkpoint、事件流或任务运行记录。
- 不改写 `draft_content.json`、`draft_info.json`、`.autovideo_draft_build_spec.json`、`.autovideo_draft_mutations.jsonl`。
- 不修改 `templates/*.json`，不自动执行 `scripts/import_text_flower_pool.py` 或 `scripts/build_sdk_compatibility.py`。
- 不读取或修改剪映 `rp.db`，不下载或删除剪映缓存。
- 不把「更新剪映内容」混同历史任务区的「刷新」按钮；历史刷新继续只更新任务列表。
- 不改变 `web/api_workflow.py` 的只读接口职责；新 API 仍放在 `web/api_console.py` 的 `/api/console` router 下。

### 1.3 原方案规划的改动文件与步骤

原方案明确规划了以下新增/修改文件，均应保留在最终执行范围内：

| 文件 | 原定改动 | 重构后处理 |
|---|---|---|
| `web/jianying_content_service.py` | 新增聚合服务：文字、花字、动画、脱敏、大小限制 | 保留；必须复用现有任务上下文能力 |
| `web/api_console.py` | 新增同步 API、请求体、互斥及错误映射 | 保留；校准同步 API 的只读语义和锁范围 |
| `web/static/jianying_content_sync.mjs` | 新增状态机、摘要、快照应用纯逻辑 | 保留；不得依赖 `window`/DOM 才能被 Node 测试 |
| `web/static/workflow_console.mjs` | 增加 `syncJianyingContent` API 路径 | 保留 |
| `web/monitor.html` | 顶栏按钮、状态文本、点击处理、局部更新 | 保留；同时实现真正可见的详情承载方式 |
| `web/tests/jianying_content_sync.test.mjs` | 前端 Node 单测 | 保留 |
| `tests/unit/test_jianying_content_sync_service.py` | 聚合服务测试 | 保留 |
| `tests/unit/test_api_jianying_content_sync.py` | API、安全/状态码测试 | 保留，或合并到现有 `api_console` 测试文件 |
| `web/tests/workflow_monitor.test.mjs` | 可选静态 UI 合约测试 | 建议补充 |

`monitor_fastapi.py` 无需改动的判断成立：当前应用已挂载 `console_router`。但实施前仍应在当前分支复核 router 挂载位置，不应无依据增加第二次 include。

---

## 2. 审查基线与源码现状

### 2.1 Git 基线

- 审查分支：`main`
- 审查 commit：`23878603245613c5d4057e484cb1ac70f4775b21`
- 本次没有在用户本地仓库执行 `git status`，也没有访问运行中的服务。
- 原方案中的代码行号仅作为编写时线索；开发时应以该 commit 中的函数和接口名称定位，不应机械依赖旧行号。

### 2.2 Workflow Monitor 前端

核验文件：`web/monitor.html`、`web/static/workflow_console.mjs`、`web/static/workflow_monitor.mjs`。

已确认：

1. `web/monitor.html` 当前 `#topbar` 高度为 `52px`，采用 `display:flex` 和 `gap:10px`；`#layout` 高度按 `calc(100vh - 53px)` 计算。原方案“保持顶栏 52px”与 CSS 相符。
2. 顶栏现有顺序为 `h1`、`threadInput`、`chip`、`counts`、`meta`、创建台链接、节点图链接、主题按钮。将按钮插在标题后符合原始 UI 要求。
3. 页面已有 `ensureCsrf()`、`postJson()`；`postJson()` 会获取并携带 `X-CSRF-Token`。新接口不应另写一套 CSRF 客户端。
4. 页面已有历史列表 `loadHistory()`、SSE `subscribe()`/`disconnect()`、`monitor` 状态以及 `liveThreadId`。新功能不应触碰这些状态或重建 EventSource。
5. 页面当前没有 `text|flower|animation` 的数据绑定节点，也没有剪映内容详情面板。仅赋值给一个全局变量或派发一个没有消费者的事件，不构成用户实际看到内容被更新。
6. `threadInput` 可在不重新订阅 SSE 的情况下被用户修改。`liveThreadId` 仍可能指向上一任务，因此“当前输入任务”和“当前 SSE 订阅任务”必须区分。

建议：

- 按钮仍放在 `h1` 后、`threadInput` 前。
- 将当前输入框视为用户显式选择；仅输入为空时才回退 `liveThreadId`，再回退 URL 参数。
- 点击时冻结 `requestedThreadId`；响应回来时比较当前选择是否变化，变化则不把旧响应覆盖当前任务的摘要。可以按 thread_id 缓存快照，但页面必须明确显示该快照对应的任务 ID。
- 不调用 `loadHistory(false)`；它与剪映内容无关。同步后刷新历史表不是本功能的必要步骤。
- 保留一个轻量摘要，并通过可访问的 `<details>`/popover 展示文字、花字、动画详情，或明确把详细内容交给独立详情页。推荐先用不改变主布局的可展开区域，避免将大量文字塞进 `title` 悬浮提示。

### 2.3 后端 API、安全和任务上下文

核验文件：`web/api_console.py`、`web/api_workflow.py`、`web/console_uploads.py`、`web/gate_state.py`、`web/console_service.py`。

已确认：

1. `api_console.py` 的 router 前缀为 `/api/console`。
2. 写请求常规使用 `_verify_same_origin(request)` 和 `_enforce_csrf(request)`；浏览器带 `Origin` 时必须有有效 `X-CSRF-Token`，缺失/失效返回 403。
3. `validate_thread_id()` 在 `web/console_uploads.py`，实际正则为 `CONSOLE_THREAD_ID_RE = re.compile(r"^console-[0-9a-f]{12}$")`（即仅接受 `console-` 前缀加 12 位十六进制；早于本期已存在，本期新路由仅复用，未新增校验问题），非法值应返回 400。
4. `web/api_console.py` 已有 `GET /runs/{thread_id}/content-details`，经 `run_in_threadpool()` 调用 `console_service.get_ai_content_details()`。
5. `console_service.get_ai_content_details()` 已负责：任务存在性判断、查询历史库任务目录、读取 checkpoint state values、读取若干 storyline 内容产物、归一化中英文字幕信息，并对 checkpoint/文件局部失败做降级处理。
6. `console_service._fetch_checkpoint_values()` 复用 `web.gate_state.fetch_state_values()`；后者使用独立事件循环读取 checkpoint，Windows 下采取 Selector loop 规避主循环差异。新功能不应在请求链中再自行构建 graph 或重复读取同一个 checkpoint。
7. `api_console.py` 已有 `_allowed_open_roots()` 和 `_resolve_open_target_sync()`，其原则是草稿路径只从服务端 checkpoint 得出，并在 `CONSOLE_OUTPUTS_ROOT`/`JIANYING_DRAFT_ROOT` 白名单内做 `Path.resolve()` 与目录归属校验。
8. `_resolve_open_target_sync()` 能处理 `draft_path` 是 `.json` 文件或目录两种情况；新服务也必须统一处理，不可假定 state 中永远存目录。
9. 当前 `get_ai_content_details()` 走 `history_service.get_run_detail(thread_id)` 取得任务 `task_dir`，不能一律拼接 `CONSOLE_OUTPUTS_ROOT / thread_id`，因为任务存储目录可能经 history catalog 管理。

因此，建议抽取一个共享的任务上下文解析函数，统一返回：

```python
TaskReadContext(
    thread_id=...,       # 已验证
    task_dir=...,        # 由历史库/服务端记录得到
    state_values=...,    # 一次 checkpoint 读取结果
    zh_draft_dir=...,    # 由 draft_path 安全解析
    en_draft_dir=...,    # 由 draft_dir_en_branch 安全解析（可空）
    task_status=...,     # 服务端调和状态
)
```

这个 helper 应被 `get_ai_content_details()` 和新 `jianying_content_service` 复用，或通过稳定的既有函数组合实现。若不打算重构公共 helper，新服务可调用 `get_ai_content_details()` 获取任务目录之外的已归一化信息，再以既有服务接口取得草稿上下文；但不得重复调用多个独立 checkpoint 读操作。

### 2.4 现有剪映内容详情接口的复用边界

当前 `GET /api/console/runs/{thread_id}/content-details` 是**可复用数据源，但不是新功能的完整替代**：

- 它已有脚本、话题检索、模板、中英文字幕等五区块的归一化结果。
- 它通过 checkpoint 读字幕数据，并不等同于解析真实 Jianying `draft_content.json` 的素材、轨道和引用。
- 它没有完整提供资源池每条资源的本机缓存状态、当前选取审计，也没有把草稿中的手工花字与流水线花字完整分层。
- 因此，新服务应复用任务存在性/任务目录/state 读取逻辑，同时新增草稿 JSON 和资源池只读检查；不应再创建一套独立任务详情 API。

建议内部直接调用服务函数/共享 context，不要让服务端通过 HTTP 再请求本机自己的 `/content-details` 路由，以免引入自调用、端口、认证和错误包装耦合。

### 2.5 资源选择、缓存与编译状态

核验文件：

- `nodes/_text_flower.py`
- `nodes/node_10_inject_text_fx.py`
- `jy_common/template_library.py`
- `jy_common/cache_manifest.py`
- `jy_common/native_fx.py`
- `jianying_sdk/resource_registry.py`
- `jianying_sdk/compiler.py`
- `jianying_sdk/spec.py`
- `draft_ops/draft_integrity.py`

#### 资源状态实际契约

| 资源类型 | 资源池文件 | 本机缓存根 | 当前选择守卫 | 编译阶段还要检查 |
|---|---|---|---|---|
| 字幕入场动画 | `templates/text_resource_library.json` 的 `intro` VIP 项 | `Cache/effect/<effect_id>/<md5>` | `_intro_usable()`：`verified=True` 且缓存目录存在；`_pick_intro_animation()` 按 auto/fixed 选取 | `resolve_text_animation(..., require_supported=True)`；动画 kind、重复类型、时长、SDK 调用结果 |
| 花字 | `templates/text_flower_resource_library.json` | `Cache/artistEffect/<effect_id>/<md5>` | `flower_entry_status()`：enabled、verified、缓存目录、manifest SHA 一致；`_pick_flower()`/`select_text_flower()` 选择 ready 项 | `effect_id == resource_id`、`verification` 合法、`compat_status("flower", id) == "supported"`、原生素材 metadata 正确 |
| 开场标题动画 | `jy_common/hook_title.py::HOOK_ANIMATION_CANDIDATES` | `Cache/effect/<effect_id>/<md5>` | Hook 独立候选守卫，不属于普通字幕池 | 标题轨单独写入/编译后 hook 语义；不得计入普通字幕装饰数 |

**特别注意：**

- 花字 `ready`、SDK `supported`、本次草稿 `applied`、客户端 `gui_verified` 是不同状态，必须分字段表达。
- 动画 `_intro_usable()` 目前只有 `verified + 目录存在`，不具备花字那样的 manifest SHA 完整性验证。不能把花字三重守卫直接套给动画。
- `resource_registry.compat_status()` 会读取兼容表；SDK enum 索引另有 `lru_cache`。服务层如果声称“每次请求完全热重读所有 SDK 能力”，是不准确的。兼容表文件读取与 SDK 枚举索引的刷新语义应分开写。
- `apply_text_fx()` 的真实选择顺序是动画 → 文字气泡 → 花字；气泡选中时通过 `enabled=TEXT_FLOWER_ENABLED and not bubble_selected` 禁用花字。新服务不能单独调用 `select_text_flower()` 后就将其结果当作工作流实际可选结果。
- `select_text_flower()`、`select_text_bubble()` 和 `_pick_intro_animation()` 是选择逻辑，不应改写 spec/草稿；但它们所在模块可能引入较重的依赖，不应在模块 import 顶层直接挂到 Web 应用启动路径。
- `config.py` 相关值在模块导入时形成进程内配置；仅修改环境变量而不重启 7860 服务，不会自动改变当前进程配置。

#### 当前仓库资源元数据统计（审查 commit）

| 资源 | 总数 | `verified` 数 | 当前兼容表状态 | 说明 |
|---|---:|---:|---:|---|
| intro 动画 | 78 | 2 | `text_intro` 78/78 `supported` | 选择器只使用 VIP intro；verified 不代表当前机器缓存存在 |
| loop 动画 | 52 | 0 | 52/52 `supported` | 本按钮可展示统计，但不能计入 intro 选择数 |
| outro 动画 | 46 | 0 | 46/46 `supported` | 同上 |
| 花字 | 2 | 2 | `flower` 2/2 `supported` | 当前池含「互动立体」「火焰燃烧花字」 |

花字两条资源身份（仅说明仓库数据，不代表运行机器实时可用）：

| 名称 | `effect_id` | `resource_id` | `md5` |
|---|---|---|---|
| 互动立体 | `7407340226189757733` | `7407340226189757733` | `c093f229a5b9529beab4d27c00bc0c4f` |
| 火焰燃烧花字 | `7371391474404986150` | `7371391474404986150` | `d52e735b99d974586cac1d861d8c0d65` |

历史根因报告记录某台机器的缓存缺失/手工 GUI 样本情况，但本次不能通过 GitHub 仓库重新验证其本机目录。所以本功能每次同步都必须在执行服务所在机器实时计算缓存状态，并在 UI 中明确标记“仓库元数据”与“本机缓存状态”。

### 2.6 文字、spec 与真实草稿的关联约束

核验文件：`jianying_sdk/spec.py`、`jianying_sdk/compiler.py`、vendor SDK 文本段实现。

1. `SubtitleSpec` 具有 `subtitle_id/text/start_us/end_us/language/style/wrap_content` 等字段；时间在 spec 中为微秒。
2. 编译器 `_build_subtitles()` 遍历 spec，创建 `TextSegment`，文本使用 `wrap_content or text`，时间使用 `start_us` 和 `end_us-start_us`。
3. 从当前编译器构造调用看，`subtitle_id` 用于编译器内部映射/装饰计划，不应假设它自动成为草稿 `materials.texts[].id` 或 `track.segments[].material_id`。
4. Jianying 草稿的引用路径是：`track.segments[].material_id` → `materials.texts[].id`。花字/动画的引用则通过文本段 `extra_material_refs` 指向素材对象的 `id`，再由素材对象内部的 `effect_id/resource_id` 确认资源身份。
5. 因此，spec 字幕与草稿文本必须采用明确的关联算法。可用条件包括轨道语言、文本规范化值、目标时间范围（单位转换需先由真实草稿样本确认）；若重复文本、同一时刻多条字幕或轨道信息不足导致无法唯一对应，应返回 `ambiguous` 或 `unmatched`，不能按数组索引硬配。
6. 对真实草稿的“最新文字内容”，应以 `materials.texts[].content` 中的文本为准；spec 仅作为 AI 计划内容与字幕 ID/语言等元信息来源。草稿与 spec 不一致时应同时保留两边事实，并标注差异，不能用 spec 覆盖手工修改后的草稿文字。

---

## 3. 原方案完整性、一致性与正确性审查

### 3.1 问题清单与优先级

| 编号 | 优先级 | 原方案问题 | 影响范围 | 根因 | 修订方案 |
|---|---|---|---|---|---|
| WFS-01 | P0 | JS 快照放在变量/`window`/事件里，页面没有消费者 | 用户点击后看不到完整文字、花字和动画明细 | 当前页面只有历史任务与节点状态区，没有剪映内容 UI | 明确最小可见摘要，并提供可访问详情展开区；不能把“内存有数据”算作 UI 完成 |
| WFS-02 | P0 | `draft_path`/manifest 路径解析没有统一的任务上下文边界 | 可能读错历史任务目录、早期快照或越界路径 | 原方案优先拼接 `CONSOLE_OUTPUTS_ROOT/thread_id`，未充分复用 history catalog / open-draft 解析逻辑 | 复用 `history_service.get_run_detail()` 的 `task_dir`、checkpoint state、现有白名单根校验；只接受服务端推导路径 |
| WFS-03 | P0 | spec 与草稿文本的关联方式没有可证实的稳定 ID 依据 | 错配语言/时间/字幕文本，造成错误显示 | `SubtitleSpec.subtitle_id` 不是已证实的剪映 `material_id` | 采用轨道 + material_id + 时间 + 文本关联；关联不唯一就明确标记，禁止按数组顺序猜 |
| WFS-04 | P0 | 只读“同步”在语义上却可能被误解为“应用/写入剪映草稿” | 用户误认为已自动修改剪映 | 按钮名“更新剪映内容”容易暗示写草稿 | 所有反馈使用“读取/同步快照”，副标题明确“不改草稿、不触发工作流”；禁止使用“已写入/已应用到剪映” |
| WFS-05 | P1 | 原方案把 `flower ready` + compat + `usable` 混成单一可用结论 | UI 误报“可用/已生效” | 资源池状态、SDK 兼容和实际草稿引用处于不同生命周期阶段 | 分别返回 `cache_status`、`sdk_compatibility`、`selected_preview`、`draft_applied`、`gui_verified` |
| WFS-06 | P1 | 原方案声称动画守卫与花字守卫等价 | 动画资源状态会被错误计算 | `_intro_usable()` 只检查 verified 与目录；花字还校验 manifest SHA | 动画与花字分别复用真实现有守卫，不复制花字 manifest 条件；标注检查能力差异 |
| WFS-07 | P1 | 前端优先 `liveThreadId`，忽略用户刚修改的输入框 | 可能同步到旧任务 | 输入框修改不自动改变 SSE 订阅；两个变量可能不同 | `threadInput` 非空优先；其次 `liveThreadId`；最后 URL 参数。点击时冻结目标并处理过期响应 |
| WFS-08 | P1 | 只用 `title`/悬浮提示展示大量明细 | 触屏和键盘用户无法可靠访问长内容，文字被截断 | `title` 是短提示而不是详情 UI | 摘要放顶栏；详情用 `<details>`/滚动 popover 或明确链接；不在 `title` 塞完整内容 |
| WFS-09 | P1 | 模块级 `threading.Lock` 被描述为请求全局单飞/409 | 多 worker 或多进程时锁不生效；不必要地串行化只读请求 | 普通锁仅在当前 Python 进程内有效 | 前端 in-flight 为必需；后端按需使用进程内 semaphore/按 thread 单飞，并在文档标注进程范围；不宣称分布式锁 |
| WFS-10 | P1 | 新服务可能重复读取 checkpoint 或重复实现任务查找 | 请求变慢、Windows async 事件循环问题、错误语义漂移 | 未把 `content-details`、`gate_state` 和 `history_service` 当作现有基础层 | 抽取/复用一次性 TaskReadContext，checkpoint values 每次请求最多读取一次 |
| WFS-11 | P1 | 递归替换绝对路径容易误伤业务文本或漏掉其它路径字段 | 响应含敏感路径或误改普通字符串 | 以通用递归字符串替换代替 schema 控制 | 使用白名单 DTO；不向响应写绝对路径，审计摘要仅保留相对状态/脱敏标签 |
| WFS-12 | P1 | “手工花字”判定使用简单布尔值 | 人工花字可能被误判为流水线花字 | `draft_integrity` 仅识别带 `autovideo_role` 或 spec 计划 ID 的流水线条目；没有标记不等于一定是人工添加 | 采用 `pipeline_owned/manual_or_unattributed/unknown` 三态；只有拥有充分时间序列证据时才称“手工” |
| WFS-13 | P1 | 响应 `status`/warnings 和各区状态契约不完整 | 部分失败被误报成功，或全失败语义混乱 | 只给一个顶层 `ok/status`，没有定义每区状态和状态汇总规则 | 每区独立状态；顶层 `ok/partial/error` 只聚合区块结果；任务不存在/权限路径越界为硬错误 |
| WFS-14 | P2 | `loadHistory(false)` 被列为成功后的可选动作 | 无关网络请求、历史表闪烁，混淆两种“刷新” | 把历史刷新视为同步的附带动作 | 删除该步骤；本功能不刷新历史任务列表 |
| WFS-15 | P2 | 资源“每次请求重新加载”未处理兼容表/模块缓存差异 | UI 的“实时”语义过度承诺 | 资源 JSON reload 与 SDK enum 索引并非同一种缓存 | 分开标记 `resource_file_read_at`、compat table version/hash（如实现）、SDK enum registry process cache；不承诺热刷新 SDK 库 |
| WFS-16 | P2 | 新 API 方法/接口形态只定义了一个请求示例，缺少无任务/双草稿/区块失败契约 | 前后端协议难以稳定 | 原方案主要列出成功响应 | 固化 request/response schema、HTTP 状态码、各区 status、字段上限和脱敏规则 |
| WFS-17 | P2 | 配置显示项没有区分进程启动配置和资源文件重新读 | 用户可能误以为修改环境变量后即时生效 | config 导入期固化 | 响应提供 `config_loaded_at`/说明文案；环境变量修改需重启 Web 进程 |
| WFS-18 | P2 | 52px 顶栏插入控件但缺少窄屏真实验证 | 控件挤压、meta 被隐藏或横向溢出 | 只凭 flex/min-width 声明推断不换行 | 使用 Playwright/浏览器截图覆盖宽度；明确允许 meta 省略而不改变顶栏高度 |
| WFS-19 | P1 | 花字预览未遵循气泡优先的互斥选择顺序 | 当气泡被选中时 UI 仍可能显示花字“selected”，与节点实际行为不一致 | 当前 `apply_text_fx()` 先执行 `select_text_bubble()`；仅当气泡未选中时才启用 `select_text_flower()` | 新服务应按节点同一顺序先计算气泡选择，再将 `enabled=False` 传给花字选择器；在响应中返回互斥原因，或一并返回气泡预览状态 |

### 3.2 原方案中正确、应保留的内容

- 按钮位置 `h1` 后、`threadInput` 前正确。
- `#topbar` 52px 高度为当前 CSS 事实，保持该高度是合理要求。
- 复用 `.btn`、ARIA `role="status"`、`aria-live="polite"`、加载中禁用按钮的方向正确。
- 使用同源校验 + CSRF、thread_id 服务端校验、白名单目录检查，方向正确。
- 将新路由放在 `web/api_console.py`、而不是修改 GET-only 的 `web/api_workflow.py`，边界正确。
- 前端无 `location.reload()`、无 SSE 重连、保留旧快照直到新快照成功，正确。
- 未选择任务时只展示全局资源池快照、`text_content.status=no_thread`，可以保留，但 UI 必须明确这一行为。
- 花字用 `flower_entry_status()`、`build_cache_manifest()` 和兼容表；动画用 `_intro_usable()`/`_pick_intro_animation()`；Hook 作为独立类别，方向正确。
- 响应字段限制、文本长度限制、资源项只返回必要字段，方向正确。
- 对运行中草稿读取失败采取局部 `partial`，不阻断工作流，也不重试修改草稿，方向正确。
- 配置环境变量当前进程固化、需要重启服务，说明正确。

### 3.3 原方案中需要直接删除/更正的语句

| 原文表述/做法 | 处理 | 原因 |
|---|---|---|
| `liveThreadId → threadInput → URL` 作为唯一优先级 | 改成输入框优先，SSE/URL 只作回退 | 用户修改输入但未订阅时，liveThreadId 可能是旧任务 |
| “手工花字”以 `manual_flower_detected=true` 直接表达 | 改为归属三态 | 无流水线标记只能说明“未识别为我方产物”，不能断言一定人工添加 |
| `window` 全局缓存完整快照 | 默认不使用 | 没有必要扩大全局状态暴露；当前页面模块脚本可持有模块级快照 |
| 用 `title`/悬浮提示存所有资源明细 | 改为真正可访问的详情容器 | `title` 不适合长列表、键盘/触屏访问 |
| 成功后 `loadHistory(false)` | 删除 | 历史任务状态与剪映快照同步无关 |
| “模块级锁确保同一时刻只允许一次同步” | 限定为进程内，或仅前端去重 | 多 worker 不共享普通 Python 锁 |
| `CONSOLE_OUTPUTS_ROOT / thread_id / manifest.json` 作为固定回退 | 先用 history catalog 的 `task_dir`，再在任务目录内找 manifest | 避免硬编码存储布局 |
| 以文本数组顺序合并草稿和 spec | 禁止 | 可能错配字幕，且 `subtitle_id` 不等于已证明的 Jianying material id |
| 将 `ready && supported` 直接显示为“草稿已应用” | 禁止 | 资源可用不代表草稿中存在对应素材引用 |

---

## 4. 根因分析与修复依据

### 4.1 根因一：数据采集层重复建设

**现象**：原方案另建服务，同时从 checkpoint、任务目录、manifest、DraftBuildSpec 和草稿 JSON 拉取数据。

**根因**：原方案没有充分区分“任务定位/状态查询”与“剪映草稿特有解析”。现有 `get_ai_content_details()` 已解决任务查找、checkpoint 读取和部分内容归一化，新服务若重新实现，会形成两套路径和异常语义。

**修复依据**：

- `web/api_console.py::run_content_details`
- `web/console_service.py::get_ai_content_details`
- `web/console_service.py::_fetch_checkpoint_values`
- `web/gate_state.py::fetch_state_values`
- `web/api_console.py::_allowed_open_roots`
- `web/api_console.py::_resolve_open_target_sync`

**修复要求**：统一任务上下文解析，只读取一次 checkpoint；复用现有任务目录和路径白名单。对新服务独有的真实草稿 JSON 解析再单独实现。

### 4.2 根因二：没有完整的用户可见内容承载区

**现象**：前端在接收到响应后把整个快照写入 JS 变量，但页面实际只显示一段短状态文字。

**根因**：把“前端收到数据”与“用户在页面看到数据”混为一谈。当前 `monitor.html` 没有剪映内容面板，`data-jianying-content` 绑定点为空。

**修复依据**：`web/monitor.html` 当前 DOM 只有顶栏、历史任务区、节点状态区；没有文字内容/花字/动画详情区。

**修复要求**：

- 顶栏展示短摘要，例如“已同步 · 文字 6 条 · 花字 ready 1/2 · intro 动画可用 1/78”。
- 另设一个不改变主布局的 `<details>`/popover 详情容器，或为完整详情提供明确跳转；推荐详情容器能查看文本列表、草稿已应用装饰、资源池状态、warnings。
- 若产品只要求短摘要，则在验收中明确“页面只展示摘要，完整数据仅供后续模块消费”，不能声称完整文字内容已展示。

### 4.3 根因三：草稿素材 ID 与 spec 字幕 ID 的身份模型不同

**现象**：原方案提出从 `materials.texts` 与文本轨段解析文本，再与 spec `subtitles` 合并，但没有说明如何唯一匹配。

**根因**：`SubtitleSpec.subtitle_id` 是业务侧稳定 ID；Jianying 草稿通过 `track.segments[].material_id` 连接 `materials.texts[].id`。当前 `_build_subtitles()` 构造 `TextSegment` 时没有把 `subtitle_id` 明确作为草稿素材 `id` 传入。

**修复依据**：

- `jianying_sdk/spec.py::SubtitleSpec`
- `jianying_sdk/compiler.py::_build_subtitles`
- `draft_content.json` 的 track/material 引用结构

**修复要求**：先按 `track.segments[].material_id` 关联素材文本；再按轨道语言、时间范围、规范化文本与 spec 做匹配。任何时间单位换算必须有真实草稿样本与测试锁定。匹配不唯一或时间范围无法解释时，标 `ambiguous/unmatched`，不把 spec_id 虚构成草稿 material_id。

### 4.4 根因四：资源状态和实际应用状态混淆

**现象**：资源池中有 `verified` 项，UI 就可能显示为“可用/已应用”。

**根因**：资源元数据、机器缓存、SDK 兼容、资源选择、编译写入、草稿引用、GUI 预览分别属于不同阶段。

**修复依据**：

- `nodes/_text_flower.py::flower_entry_status`
- `nodes/node_10_inject_text_fx.py::_intro_usable` / `_pick_intro_animation`
- `jianying_sdk/resource_registry.py::compat_status`
- `jianying_sdk/compiler.py::_apply_text_decorations`
- `draft_ops/draft_integrity.py::_text_decoration_draft_facts`

**修复要求**：资源信息与草稿事实分别展示。草稿中“实际已应用”的定义必须是：文本段引用能解析到对应素材对象，且素材对象类别/资源身份与预期相符。孤立素材不算应用成功。

### 4.5 根因五：手工内容归属判断证据不足

**现象**：原方案拟用 `manual_flower_detected` 布尔字段识别手工 GUI 花字。

**根因**：`draft_integrity._text_decoration_draft_facts()` 将带 `autovideo_role="text-flower"` 或 spec 计划 ID 的素材视为流水线归属。没有这些标记只能说明“当前无法归属为流水线素材”，不等于可以证明素材由人手工添加。

**修复要求**：返回 `ownership`：

- `pipeline_owned`：有 role 标记或与本次 spec 计划明确匹配；
- `manual_or_unattributed`：没有流水线标记/计划依据，且数据只证明其在草稿中存在；
- `unknown`：素材或引用结构不完整，无法确定归属。

面向用户的文案应为“非流水线归属/未归属素材”，不要未经证据断言“人工手工添加”。

### 4.6 根因六：读操作并发边界与一致性未定义

**现象**：接口需要读真实草稿、spec 和资源 JSON；工作流可能同时写草稿。

**根因**：原方案将“文件解析失败 partial”作为唯一并发处理，没有校验多文件快照是否来自一致时间点。

**修复要求**：

- 读取单个 JSON 时捕获 `OSError/JSONDecodeError`，不得向客户端抛出裸堆栈。
- 读取前后可检查 `stat` 的 `mtime_ns/size`；若读期间文件发生变化，标注 `draft_changed_during_sync` 并将草稿区设为 `partial`，不要静默把混合版本当成稳定快照。
- 不在同步接口中等待任务停止；也不要求剪映关闭，因为该功能只读。
- 不要盲目自动重试多次读取，避免请求时间不可控；可在 UI 提示“任务仍运行，稍后重新同步”。

---

## 5. 修复目标与设计原则

### 5.1 修复目标

1. 单一可信任务上下文：任务存在性、任务目录、state 值、草稿目录由服务端统一解析。
2. 只读快照：所有采集函数不产生写副作用，不能调用 `reap_now`、`start_run`、`resume_run` 或 workflow 节点。
3. 真实文字优先：真实草稿中的文本内容优先于 spec；spec 用于补充/对账，不覆盖 GUI 修改。
4. 身份关联安全：轨道 segment → text material → spec subtitle 使用稳定且可验证的关联；不唯一则报告歧义。
5. 资源状态透明：缓存状态、SDK 兼容、选择预览、草稿引用和 GUI 验收分字段。
6. UI 可见且不扰动：主界面增加摘要与可访问详情，不更改历史任务表/节点区/SSE 生命周期。
7. 可测试：纯逻辑模块无 DOM 依赖；服务模块可以通过临时目录和 monkeypatch 注入。
8. 默认安全：不输出本机路径、不信任前端 draft path、不把未知字段原样透传。
9. 部分可用：一个区块失败不抹掉其他已成功区块；任务不存在/路径越界等硬错误按 HTTP 状态返回。
10. 与现有逻辑同源：复用选择器/守卫；如果抽取共享函数，节点与 Web 都必须依赖同一函数。

### 5.2 不可违反的约束

- 不把 `Cache/effect` 与 `Cache/artistEffect` 混用。
- 花字不得绕过 verified、缓存目录、manifest SHA 和 SDK compatibility 守卫。
- 动画不得把不存在的 manifest 守卫描述成已经实现；当前 `_intro_usable()` 的守卫是 verified + 目录存在。
- `resource_id/effect_id` 不得在所有资源类型中套用相同长度/相等规则。
- `extra_material_refs` 引用素材对象 ID，不是资源 `effect_id`。
- 不把 `selected_preview` 解释成已经写入草稿。
- 不把草稿中的零引用素材计为已应用效果。
- Hook 标题动画与普通字幕动画分开统计。
- 不把缺失 role 标记直接解释为人工 GUI 手工添加。

### 5.3 推荐状态模型

各区块的 `status`：

| 状态 | 含义 |
|---|---|
| `ok` | 本区采集完成，数据可信 |
| `partial` | 本区部分来源不可读/存在关联歧义，但仍有可用数据 |
| `unavailable` | 本区关键来源无法读取，无法提供可信快照 |
| `no_thread` | 没有选中任务；仅返回全局资源池数据 |
| `not_present` | 对应文件/分支/草稿本身不存在（不是解析错误） |

装饰资源状态：

| 字段 | 状态示例 | 说明 |
|---|---|---|
| `cache_status` | `ready/cache_missing/cache_unverified/verification_stale/unverified/disabled` | 花字状态沿用 `flower_entry_status`；动画使用其真实双条件结果 |
| `sdk_compatibility` | `supported/unsupported/unknown` | 来自资源交叉表，不能替代缓存状态 |
| `selection_status` | `selected/not_selected/degraded/disabled` | 当前配置和 job_id 下纯选择器预览结果，不写 spec |
| `draft_applied` | `true/false/unknown` | 草稿中存在真实素材且被文本段引用才为 true |
| `ownership` | `pipeline_owned/manual_or_unattributed/unknown` | 流水线归属证据，不直接断言手工行为 |
| `gui_verified` | `true/false/unknown` | 只有已有 GUI 验收证据才为 true；不能从 JSON 推导 |

顶层 `status`：

- `ok`：所有必需区块均 `ok`，没有影响结果正确性的 warning；
- `partial`：一个或多个区块 `partial/unavailable/no_thread`，但至少有一个区块成功；
- HTTP 硬错误：任务不存在 404、thread_id 非法 400、跨源/CSRF 403、存储服务不可用 503；未预期错误 500。

---

## 6. 详细设计与执行步骤

> 严格按阶段推进。阶段 0 完成前，不得将新接口接入真实 7860 页面；阶段 1/2 的数据契约和路径边界未固定前，不得写入生产 API。

### 阶段 0：基线冻结与只读验证

**目标**：冻结代码、任务和目录边界；确保之后可判断是否有意外写入。

执行步骤：

1. 在本地记录 `git rev-parse HEAD`、`git status --short`、当前分支和未提交差异；不要覆盖用户本地未提交修改。
2. 记录当前 7860 进程使用的项目根目录、Python 解释器和运行配置。`config.py` 配置在进程启动时加载，不能只看当前 PowerShell 环境变量。
3. 选择一个已完成任务和一个运行中任务作为只读验证样本；记录 thread_id 和任务状态。
4. 通过 history catalog 取得任务目录，确认 `manifest.json`、中文草稿路径、英文分支草稿路径和 spec sidecar 的真实位置。
5. 为验证记录文件 SHA-256：中文/英文 `draft_content.json`、`draft_info.json`、spec sidecar、模板 JSON。这里只记录哈希，不修改文件。
6. 记录缓存根配置：`JIANYING_CACHE_ROOT`、`JIANYING_ARTIST_EFFECT_CACHE_ROOT`；只核验路径，不输出公开文档中的用户目录。
7. 备份不是本功能的常规运行步骤；如果后续为了人工 GUI 样本修改草稿，必须在独立副本中进行，并按剪映花字修复重构文档的备份标准执行。

**验收**：有可复核的 commit、任务 ID、服务配置与文件哈希基线；所有路径来自服务端可信记录，不由浏览器传入。

### 阶段 1：建立共享任务读取上下文

**目标**：复用任务目录/state 读取能力，防止重复查询。

推荐新增内部 helper（命名可以按项目风格调整）：

```python
@dataclass(frozen=True)
class TaskReadContext:
    thread_id: str
    task_dir: Path
    task_status: str
    state_values: dict[str, Any]
    zh_draft_dir: Path | None
    en_draft_dir: Path | None
```

执行要求：

1. 首先 `validate_thread_id(thread_id)`。
2. 通过 `history_service.get_run_detail(thread_id)` 获取任务目录与服务端任务记录；数据库不可用映射为 503，任务不存在映射为 404。
3. checkpoint state values 最多读取一次，优先复用 `console_service._fetch_checkpoint_values()` / `gate_state.fetch_state_values()`；不要在聚合服务的每个 collector 内重复读取。
4. 中文草稿路径优先从 `state_values["draft_path"]` 解析；如为空，再从 `task_dir/manifest.json` 的 `draft_path` 回退。不能固定拼接 `CONSOLE_OUTPUTS_ROOT/thread_id`。
5. 英文草稿路径从 `state_values["draft_dir_en_branch"]` 获取；缺失属于 `not_present`，不应误报全局同步失败。
6. 路径支持两种形式：`draft_content.json` 文件路径或草稿目录。若输入是文件，使用其 parent；最终目标目录必须存在。
7. 复用/抽取 `_allowed_open_roots()` 的 root containment 规则。每次 `Path.resolve()` 后确认目标目录仍位于 `CONSOLE_OUTPUTS_ROOT` 或 `JIANYING_DRAFT_ROOT` 允许根内；拒绝路径穿越、越界 symlink 或根配置缺失的未知路径。
8. `manifest.json` 只作为服务端任务目录下的 fallback 证据，不允许浏览器提交 manifest 路径。
9. 将任务状态、任务目录和 checkpoint values 以只读对象传入各 collector；不要在每个 collector 中重新构建 graph。

**待确认**：如果 history catalog 的 `task_dir` 对旧任务不存在，需要为旧任务定义兼容读取策略；不得无条件回退到任意目录扫描 `outputs/`。

**验收**：单测覆盖 checkpoint path、manifest fallback、`draft_path` 是文件/目录、英文目录缺失、路径越界、history DB 503 和任务 404。

### 阶段 2：实现文字内容与草稿实际效果采集

**目标**：从实际 Jianying 草稿取当前文本和实际装饰，spec 作为补充数据源。

建议模块内部拆分：

- `read_draft_payload(draft_dir)`：只读打开 `draft_content.json` 并做结构类型检查；
- `collect_text_tracks(payload)`：遍历 tracks，按 `track.segments[].material_id` 关联 `materials.texts[].id`；
- `collect_spec_subtitles(draft_dir)`：读取 `.autovideo_draft_build_spec.json`；
- `match_draft_text_to_spec(...)`：按语言、时间和规范化文本匹配；
- `collect_applied_decorations(payload, spec)`：解析花字/动画素材与文本段 refs。

#### 2.1 文本采集规则

1. `materials.texts[]` 的 `content` 可能是 JSON 字符串；先严格 JSON parse，再校验 `text`、`styles`、`effectStyle` 类型。
2. 遍历 `track.type == "text"` 的轨道及 segments；先用 `material_id` 找到 `materials.texts[]` 对应条目。
3. 若 material 缺失、重复 ID、segment 引用无法解析，返回局部 warning，不应直接抛 500。
4. `target_timerange` 的时间字段单位需要通过真实 draft 样本/SDK exporter 单测确认，再转换为 spec 的微秒字段。单位未经证实前，字段名应标为 draft-native，不输出假定的 `start_us/end_us`。
5. 用 spec 的 `subtitle_id/language/start_us/end_us/text/wrap_content` 补充信息；匹配顺序建议：语言轨道约束 → 时间范围容差 → 规范化文本相等/相似性。匹配必须可复算，并保存匹配规则与置信状态。
6. 匹配结果：`matched`、`unmatched_draft_text`、`unmatched_spec_subtitle`、`ambiguous`。一对多、多对一均不得自动合并。
7. 实际文本以草稿 `materials.texts[].content.text` 为主；当草稿不可读但 spec 可读，允许 `source="spec_fallback"`，并在 UI 明确它不是草稿当前内容。
8. 语言优先使用确切 spec match；否则使用经过确认的轨道名映射（如 `Subtitles` / `Subtitles_en`）或稳定 track metadata；无法确定时 `language="unknown"`。
9. `HOOK_TRACK_ID` / `HOOK_TITLE_TRACK_NAME` 只用于独立识别开场标题轨；开场标题不进入普通字幕计数。
10. 每个分支字幕条目上限 500，文本长度上限 2000 字符；超出时设置 `truncated=true`，不可静默截断。

#### 2.2 花字/动画实际应用解析

1. 对每个文本 segment，读取 `extra_material_refs`。
2. 将 refs 与所有 materials bucket 的素材 ID 建立唯一索引，检测重复 ID、缺失 ID 和一个 segment 内重复 refs。
3. 花字：找到 `materials.effects[]` 中 `type="text_effect"` 的素材对象；只有其素材 ID 被当前文本 segment 引用，才算该字幕实际应用花字。
4. 同时解析文本 material 的 `content.styles[0].effectStyle`，将其 ID/path 与 effect 素材对象核对；两者不一致时返回 `inconsistent`，不能算成功应用。
5. 动画：找到 `materials.material_animations[]` 中被该文本 segment refs 引用的素材对象，再读取其内部 `animations[]` 的名称、kind、effect/resource ID 和时长（字段类型须按实际 payload 验证）。
6. 资源 identity（effect_id/resource_id）与草稿素材 UUID (`id`) 分开返回，禁止混用。
7. 孤立素材（存在于 materials 但没有任何文本 segment 引用）只列入 `orphan_materials`，不计为 applied。
8. 流水线归属以 `autovideo_role="text-flower"` 或 spec 计划匹配为凭据；没有凭据标为 `manual_or_unattributed`，不要断言为人工创建。
9. Hook 标题动画作为 `opening_title_animation` 单独采集，不计入 `text_animations.applied`。

#### 2.3 局部失败策略

- Draft JSON 缺失：`draft.status="not_present"` 或 `unavailable`，根据任务实际阶段判断；不能将不存在等同于 JSON 损坏。
- JSON 无法解析：标 `invalid_json`，该草稿区 `unavailable`。
- spec 缺失：允许草稿文字独立展示，`spec.status="not_present"`。
- spec JSON/schema 损坏：保留草稿文字，标记 spec invalid，不要用空 spec 覆盖任何文件。
- checkpoint 不可读：如仍可从 task dir/manifest 取路径，允许草稿部分成功；否则草稿区 unavailable。
- 中文和英文区块分别处理；英文分支不存在不影响中文区块。
- 读取期间文件 stat 变化：设置 `partial` 与 `draft_changed_during_sync` warning。

**验收**：测试真实结构、文本引用、重复素材 ID、悬空 refs、style-effect 不一致、孤立资源、spec mismatch、时间单位、zh/en 轨道映射和 Hook 隔离。

### 阶段 3：实现花字资源池快照

**目标**：展示资源池实际状态与当前任务的只读选择预览，不改写 spec。

修改/复用对象：

- `templates/text_flower_resource_library.json`
- `nodes/_text_flower.py::flower_entry_status`
- `nodes/_text_flower.py::select_text_flower`
- `jy_common/cache_manifest.py::build_cache_manifest`
- `jianying_sdk/resource_registry.py::compat_status`

执行步骤：

1. 每次同步从仓库配置路径读取花字 JSON，确认 top-level `flowers` 是数组、条目结构有效；不要假定数量固定为 2。
2. 按 `apply_text_fx()` 的顺序先调用 `select_text_bubble()`，读取 `TEXT_BUBBLE_ENABLED` 与气泡库状态；气泡状态为 `selected` 时，花字选择必须按真实节点逻辑禁用，并返回 `selection_blocked_by="text_bubble_selected"`。原始花字资源池缓存状态仍可独立展示。
3. 对每条记录调用 `flower_entry_status(row, config.JIANYING_ARTIST_EFFECT_CACHE_ROOT)`，保留六态：`disabled/unverified/cache_missing/cache_unverified/verification_stale/ready`。
4. 单独读取 `compat_status("flower", effect_id)`；兼容表状态为 `supported` 才表示 SDK 类别可接受。`ready` 但不 `supported` 应显示为缓存就绪但无法编译。
5. 计算 `cache_ready` 与 `compiler_eligible` 两个布尔值：
   - `cache_ready = (cache_status == "ready")`
   - `compiler_eligible = cache_ready and sdk_compatibility == "supported" and effect_id == resource_id`
6. 使用现有 `select_text_flower()` 做当前任务的选取预览，传入与实际节点相同的 `job_id`、功能开关、气泡是否已选中和缓存根。若气泡被选中，应显示花字因互斥而跳过，而不是资源不可用。若模块导入产生明显重型依赖，采用阶段 7 所述延迟 import/共享纯 helper。
7. `job_id` 取值顺序：优先有效 spec 的 `job_id`；其次当前 `thread_id`；没有任务时不伪造 job_id，返回 `selection_status="not_evaluated_no_job"`。
8. 不把预览选中的资源写进 spec 或草稿；对外字段命名为 `selection_preview`，不可命名为 `applied`。
9. 返回每条资源必要元数据：`name/effect_id/resource_id/md5/enabled/verified/cache_status/sdk_compatibility/cache_ready/compiler_eligible`。不返回文件清单内容、绝对缓存路径或私人请求信息。
10. 功能开关关闭时，资源状态仍可显示，但 `selection_status="disabled"`、`selected=null`，不记为同步失败。
11. 与草稿实际应用项 merge 时通过资源身份字段匹配；匹配不到保持 unmatched，不用 name 猜。

**验收**：使用 `tmp_path` 构造缓存目录和 manifest；覆盖六态、compat 状态、双 ID 不匹配、资源文件缺失/损坏、开关关闭、auto/fixed 选择确定性。

### 阶段 4：实现文字动画资源池与 Hook 状态快照

**目标**：区分普通字幕入场动画池与开场标题动画候选。

修改/复用对象：

- `templates/text_resource_library.json`
- `nodes/node_10_inject_text_fx.py::_intro_usable` / `_pick_intro_animation`
- `jy_common/native_fx.py::text_animation_cache_available`
- `jy_common/hook_title.py::HOOK_ANIMATION_CANDIDATES`
- `jianying_sdk/resource_registry.py::compat_status`

执行步骤：

1. 从 `text_resource_library.json` 读取 `intro/loop/outro` 数组并校验结构；普通字幕选择预览只统计 intro VIP rows，与 node_10 一致。
2. 对 intro VIP row 复用 `_intro_usable()` 的真实守卫：`verified=True` 且 `Cache/effect/<effect_id>/<md5>` 目录存在。
3. 不擅自增加 manifest 检查，也不把目录存在描述为缓存内容完整/客户端可渲染；如未来要新增动画 manifest，应作为独立兼容改动实施。
4. 对 SDK compatibility 单独调用 `compat_status("text_intro", effect_id)`；缓存目录满足不代表 SDK 枚举必然支持。
5. 复用 `_pick_intro_animation()` 计算 `selection_preview` 和审计信息，返回池模式、配置名、pool_size、verified_count、cache_available_count、compatibility、selected/degraded_reason。审计数据不得包含本机路径。
6. loop/outro 资源可在全局资源统计中展示，但不要把它们算进 intro 的可选数或 node_10 的选择结果。
7. Hook 候选由 `HOOK_ANIMATION_CANDIDATES` 独立读取，展示 `verified/cache_available/usable`；它们是开场标题轨路径，不能混入普通字幕动画的 selected/applied。
8. 环境变量/config 值来自当前运行进程；UI 提示“配置按服务启动时加载，修改后需重启服务”。
9. 统计“仓库 verified”与“本机 cache available”分开；不得把本次 GitHub metadata 统计当作本机实时状态。

**验收**：使用临时目录替换缓存根；验证 verified 缺失、cache 缺失、目录存在、SDK unsupported、auto/fixed、Hook 独立计数和脱敏。

### 阶段 5：实现只读聚合服务

新增：`web/jianying_content_service.py`。

建议职责：

```python
read_task_context(thread_id) -> TaskReadContext
collect_text_content(context) -> dict
collect_flower_config(context, draft_facts) -> dict
collect_animation_config(context, draft_facts) -> dict
build_snapshot(context_or_none) -> dict
```

执行要求：

1. 服务函数不依赖 FastAPI `Request/Response`，只返回经 DTO 归一化的 dict。
2. 所有文件 IO、manifest hash 计算、checkpoint 读取都应在同步服务函数内完成，由 route 侧统一 `run_in_threadpool()`；不要把 blocking file IO 放在 async event loop。
3. 通过共享 TaskReadContext 一次性加载任务 metadata/state；无 thread 时仅运行全局资源池采集，文字区返回 `no_thread`。
4. 中文/英文草稿分开采集；英文目录缺失返回 `not_present`，不阻断中文。
5. 各 collector 采用独立异常捕获和状态，不能以一个资源文件损坏导致文字区丢失。
6. 对路径、任务 ID、绝对目录、堆栈和个人目录进行 DTO 白名单控制，不做无差别递归字符串替换。
7. 对响应限制：文本最多 500 条/语言、单条最多 2000 字符；资源池项仅必要字段；warnings 最多 100 条并做截断。
8. 为快照增加 `snapshot_id`（随机 UUID 或基于内容摘要）与 `synced_at`，但不得把其解释为工作流 run id。
9. 顶层 status 以区块聚合，任何 partial 原因均能在 warnings 中复核。
10. 服务函数只读：必要时加文件哈希前后对照单测，确保输入文件不变。

### 阶段 6：新增 API 与错误/并发契约

修改：`web/api_console.py`。

#### 6.1 API 契约

建议继续沿用原方案 POST：

`POST /api/console/jianying-content/sync`

请求体：

```json
{
  "thread_id": "console-example-id"
}
```

`thread_id` 可空/省略：表示只采集全局资源池；非空必须先 `validate_thread_id()`。浏览器不得提交 `draft_path`、task_dir、cache_root 或 manifest 路径。

响应结构建议：

```json
{
  "ok": true,
  "status": "partial",
  "snapshot_id": "<opaque-id>",
  "synced_at": "2026-12-21T20:30:00+08:00",
  "thread_id": "console-example-id",
  "task_status": "completed",
  "text_content": {
    "status": "ok",
    "source": "draft+spec",
    "zh": {"status": "ok", "items": [], "unmatched": [], "warnings": []},
    "en": {"status": "not_present", "items": [], "warnings": []},
    "opening_title": {"status": "ok", "text": ""},
    "warnings": []
  },
  "flowers": {
    "status": "ok",
    "enabled": true,
    "pool_mode": "auto",
    "pool_size": 2,
    "status_counts": {},
    "items": [],
    "selection_preview": {"status": "selected", "selected": null},
    "draft_applied": [],
    "warnings": []
  },
  "text_animations": {
    "status": "partial",
    "pool_mode": "auto",
    "configured_name": "",
    "intro_pool_size": 78,
    "verified_count": 2,
    "cache_available_count": 0,
    "sdk_compatible_count": 78,
    "selection_preview": {"status": "degraded", "selected": null},
    "draft_applied": [],
    "opening_title_animation": {"status": "ok", "candidates": []},
    "warnings": []
  },
  "warnings": []
}
```

> 上述 JSON 是结构示意，不是任务真实数据。字段值由服务端实际采集填写；空数组、空字符串只能在对应状态允许时使用，不能用默认值掩盖读取失败。

#### 6.2 路由处理顺序

1. `_verify_same_origin(request)`。
2. `_enforce_csrf(request)`。
3. Pydantic 请求体验证；非空 thread_id 经过 `validate_thread_id()`。
4. `await run_in_threadpool(jianying_content_service.build_snapshot, thread_id)`。
5. 将错误映射为稳定 HTTP 状态，不返回堆栈和敏感路径。
6. 成功/部分成功返回 200；任务不存在 404；输入非法/路径白名单失败 400；Origin/CSRF 403；checkpoint/history store 不可用 503；未预期内部错误 500。

建议用 `async def` route + `await run_in_threadpool()`，不要在同步 `def` 里又嵌套手动线程池调用。

#### 6.3 单飞与冷却策略

- 前端按钮状态机必须阻止当前页面的重复提交。
- 新 API 为只读聚合，不会写运行记录；默认不需要“活跃任务 409”。
- 后端可增加进程内 semaphore 限制昂贵 manifest hash 并发，但必须说明仅限单进程。
- 如业务明确需要“相同 thread 同一时刻仅执行一次”，可以实现 keyed in-flight future；若要跨 Uvicorn worker 生效，必须引入共享协调存储。当前不建议为只读接口引入 DB 锁。
- 冷却时间默认不启用；若实测有频繁请求压力，再经配置增加轻量限流并返回 `429`，不能用固定 `2s` 影响正常点击。

### 阶段 7：前端状态机、摘要和详情区

新增：`web/static/jianying_content_sync.mjs`。修改：`web/static/workflow_console.mjs`、`web/monitor.html`。

#### 7.1 纯逻辑模块

模块不得引用 `document/window/location`，只负责：

- 初始状态与状态迁移；
- 生成请求 payload；
- 归一化 API 错误；
- 计算摘要字符串；
- 保存当前快照与上一次成功快照；
- 根据快照 status 生成 `success/partial/error` 显示模型。

状态机：

```text
idle
  └─ click → syncing
       ├─ 200 + status=ok → success
       ├─ 200 + status=partial → partial
       ├─ HTTP/network/JSON error → error（旧快照保留）
       └─ syncing 再次 click → ignored
```

建议摘要：

- 成功：`已同步 · 中文 6 条 · 花字 ready 1/2 · intro 缓存 1/78`
- 部分成功：`部分同步 · 文字 6 条 · 英文草稿未生成 · 动画状态不完整`
- 失败：`同步失败：PostgreSQL 暂不可用`
- 无 thread：`仅更新全局资源池 · 花字 1/2 · intro 缓存 1/78`

摘要中“缓存可用”不能简化成“动画已应用”。

#### 7.2 任务选择与竞态处理

点击时计算一次：

1. `threadInput.value.trim()` 非空 → 用它；
2. 否则 `liveThreadId` 非空 → 用当前订阅任务；
3. 否则 URL `thread_id` 非空 → 用 URL；
4. 都为空 → `thread_id=null`，仅全局资源池。

请求发出后不可在异步响应回来时重新从输入框取 thread_id。响应返回时：

- 若页面当前选择仍是 `requestedThreadId`，更新该任务展示；
- 若用户已切换选择，不能把旧快照显示为新任务。可按 thread_id 缓存旧快照，并提示“任务 A 同步完成；当前已选择任务 B”，或直接不应用到当前展示。

#### 7.3 页面接线

1. `CONSOLE_API_PATHS` 增加 `syncJianyingContent`。
2. 在 `#topbar` 中 `h1` 后、`threadInput` 前加入 `button#btnSyncJianyingContent` 和 `span#jianyingSyncStatus`。
3. 复用 `.btn`、现有 `postJson()` 与 CSRF 获取逻辑。
4. 增加 `aria-live="polite"`、`aria-busy`、`disabled` 状态。
5. 成功只更新快照、摘要和详情内容，不调用 `location.reload()`、`subscribe()`、`disconnect()`、`createMonitorState()`。
6. **删除原方案“成功后可选调用 `loadHistory(false)`”**，历史列表不是剪映同步的依赖。
7. 不把全量内容写入 `window` 全局变量；若需要模块间消费，使用模块级状态或显式的只读事件，但事件应只暴露确实需要的 DTO，不附带服务端路径/异常。

> **2026-12-21 追加修订**：页面实际实现改走 `POST /api/console/jianying-content/refresh` 启动作业 + `GET /api/console/jianying-content/refresh/{job_id}` 轮询进度 + `GET .../refresh/latest` 页面初始化恢复；旧 `POST /api/console/jianying-content/sync` 与 `syncJianyingContent` 路径保留兼容。按钮文案为「更新文字/花字/动画」，加载中文案为「计算中…」。左下方新增 `#jyComputePanel` 常驻状态面板，右侧 `#jianyingContentDetails` 可展开详情保留。详见 §14。

#### 7.4 完整内容如何被用户看到

原方案的“顶栏摘要 + `title` 详情 + 未来 `data-jianying-content` 节点”无法满足“当前界面看到最新文字内容”的完整含义。推荐 MVP：

- 顶栏保留短摘要；
- 在状态区下方使用一个可展开、限高可滚动的详情 popover/`<details>`；
- 详情分三个 tab/区段：文字（中/英/标题）、草稿已应用花字/动画、资源池状态/选择预览；
- 大量文字按语言分组，最多显示 500 条并支持折叠；
- 不新增永久侧栏，不改变历史/节点主布局；关闭详情不清空快照。

若产品决定只显示摘要，必须把验收范围降级成“摘要已更新”，不能描述成“完整文字内容已显示”。

#### 7.5 顶栏尺寸回归

- 保持 `#topbar` 52px，不动 `#layout`、`#left`、`#history`、`#nodes`。
- 新增 status span 使用 `min-width:0`、`max-width`、ellipsis；允许 `meta` 省略，但不得挤出主题按钮或触发横向页面滚动。
- 不得把完整文本放顶栏。
- 至少覆盖 1440px、1280px、1024px、768px 宽度；若小于某阈值无法同时放下所有控件，允许隐藏/折叠 `meta`，不移动现有主控件顺序。
- 深色/浅色主题分别截图比对；状态色必须使用现有 CSS 变量。

### 阶段 8：测试、浏览器与只读性验收

#### 8.1 前端 Node 单测

建议文件：`web/tests/jianying_content_sync.test.mjs`。

测试项：

1. 初始状态为 `idle`。
2. 点击进入 `syncing`，按钮禁用、文案变为「计算中…」（原方案为「同步中…」，2026-12-21 追加修订）。
3. syncing 再点击被忽略，不产生第二次 fetch。
4. 200 + `status=ok` → success，摘要包含文字/花字/动画分项。
5. 200 + `status=partial` → partial，warnings 数与具体失败区可见。
6. HTTP 403/400/404/503/500、网络错误、无效 JSON → error，按钮恢复，上一次成功快照保留。
7. thread_id 选择顺序：input → liveThreadId → URL → null。
8. 请求期间切换 thread_id，旧响应不覆盖当前任务显示。
9. 状态机纯模块能在 Node import，不依赖 DOM/browser global。
10. 应用快照时没有 `location.reload()`、没有重建 EventSource 或调用 `subscribe()`。
11. tooltip 不承载全量内容；详情容器展示有上限且支持滚动。
12. 深浅主题类名/语义颜色正确。

#### 8.2 后端服务单测

建议文件：`tests/unit/test_jianying_content_sync_service.py`。

**任务上下文/路径：**

- checkpoint 有 draft_path；draft_path 指 JSON 文件；draft_path 指目录；manifest fallback；task 不存在；history DB unavailable；英文分支不存在；越界路径；symlink 越界。
- checkpoint values 只读取一次（用 mock 断言）。
- 不通过扫描任意 `outputs/` 目录猜任务。

**文字/草稿解析：**

- 材料 ID 唯一、重复、缺失；轨段引用缺失；content JSON 有效/损坏。
- spec 有效/缺失/损坏/schema 不兼容。
- 中文/英文轨道与语言识别；同文本重复字幕造成 ambiguous。
- spec 与 draft 文本不一致；草稿文本优先，spec 单独保留。
- target_timerange 单位通过真实 fixture 锁定；时间不能唯一匹配时不猜。
- Hook 标题单独返回。
- 花字 refs/`effectStyle` 一致、错配、孤立素材；动画 refs 一致、悬空 refs。
- role 标记、计划匹配、未归属素材三个状态。

**资源池：**

- 花字六态全部覆盖；manifest SHA 缺失/不一致；compat 不支持；双 ID 不一致。
- intro 动画 verified/cache 缺失与存在；SDK compatibility 不支持；auto/fixed seed 可复算。
- loop/outro 不计入 intro 选择数；Hook 与正文动画统计隔离。
- 临时模板和缓存目录注入，不依赖用户电脑真实 cache。

**只读性/脱敏：**

- 调用前后草稿/spec/template 的 SHA-256 完全相同。
- 输出 JSON 中不存在用户目录、drive 根路径、完整堆栈、cache_root、原始缓存文件路径。
- 返回对象只包含白名单字段。
- 读取期间替换文件或修改 mtime，返回 `partial`/warning。

#### 8.3 路由测试

建议文件：`tests/unit/test_api_jianying_content_sync.py` 或并入现有 `api_console` API 测试。

- 带 Origin 且 CSRF 缺失/失效 → 403。
- 跨源 Origin → 403。
- 非法 thread_id → 400。
- task 不存在 → 404。
- history/checkpoint 完全不可用 → 503。
- 正常采集 → 200/status ok。
- 区块局部损坏 → 200/status partial。
- 响应不包含绝对路径/堆栈。
- 并发行为符合实际实现；若仅进程内锁，测试和文档明确限定，不测试成跨 worker 保证。
- 不触发 `start_run/resume_run/cancel_run/qa_recheck_run`。

#### 8.4 推荐执行命令

在项目根目录 Windows PowerShell：

```powershell
$Python = ".\.venv\Scripts\python.exe"

# 新增的服务与 API 定向测试
& $Python -m pytest `
  tests/unit/test_jianying_content_sync_service.py `
  tests/unit/test_api_jianying_content_sync.py `
  -q

# 如 API 测试并入现有文件，按实际文件替换上面的 API 测试路径。

# 前端纯逻辑单测
node --test web/tests/jianying_content_sync.test.mjs

# 相关既有回归
& $Python -m pytest tests/unit/test_draft_integrity.py tests/unit/test_node_10_inject_text_fx.py tests/unit/test_node_text_flower.py -q

# 语法/导入检查
& $Python -m compileall -q web
```

> 具体 Node 版本/包脚本需按项目当前 `package.json`/CI 约束复核；若项目没有 Node test runner，则沿用仓库既有测试执行方式，不要为了本功能另装测试框架。

#### 8.5 浏览器手工验收

1. 启动当前正式使用的 7860 服务，打开 `http://127.0.0.1:7860/`。
2. 验证按钮位置、状态文本、深/浅主题、顶栏 52px 高度、四种屏幕宽度。
3. 选择一个已有任务并点击；显示 syncing、按钮禁用。
4. 完成后页面无 reload，SSE EventSource 仍为原实例，节点状态不闪烁，历史任务表不被无关刷新。
5. 文字详情明确标注数据来源：真实草稿/仅 spec fallback/未匹配；标题与普通字幕分开。
6. 花字详情同时显示资源池状态和草稿实际应用项；没有引用的孤立素材不计入 applied。
7. 动画详情显示 verified/cache/compat 与实际引用分项；Hook 单独列出。
8. 不选择任务点击：显示全局资源池结果，不伪造任务文字数据。
9. 在一次同步过程中切换输入框任务，确保旧响应不会覆盖新任务。
10. 停止网络或让 API 返回 503，确认失败文案可读、旧快照保留、按钮恢复。
11. 快速连点，只发出一个在途请求。
12. 选运行中的任务同步；若草稿正在写入，显示 partial/warning，不阻塞工作流、不修改文件。

#### 8.6 只读性最终验证

对同一任务执行同步前后对照：

- 草稿 `draft_content.json` / `draft_info.json` SHA-256 不变；
- spec sidecar SHA-256 不变；
- 模板 JSON SHA-256 不变；
- checkpoint state values（忽略读取时动态时间字段）不变；
- workflow event count 与 SSE Last-Event-ID 不变；
- `console_run.json` 不发生修改；
- 进程表没有因同步请求新建 Worker/Agent 子进程。

---

## 7. 文件改动清单与职责边界

| 文件 | 类型 | 具体改动 | 禁止事项 |
|---|---|---|---|
| `web/jianying_content_service.py` | 新增 | TaskReadContext、文字/草稿解析、花字/动画采集、DTO 脱敏、聚合 | 不写任何输入文件、不触发 workflow |
| `web/api_console.py` | 修改 | Sync request model、POST route、CSRF/Origin/参数/错误映射 | 不把新 API 放进 `api_workflow.py` |
| `web/static/jianying_content_sync.mjs` | 新增 | 状态机、摘要、快照状态、请求竞态纯函数 | 不依赖 DOM/window |
| `web/static/workflow_console.mjs` | 修改 | 新增 API path 常量 | 不变更既有 API 契约 |
| `web/monitor.html` | 修改 | 顶栏按钮、status、详情容器、事件绑定和响应式 CSS | 不修改 history/node 主区和 SSE 生命周期 |
| `web/tests/jianying_content_sync.test.mjs` | 新增 | 前端状态机与请求行为测试 | 不使用真实 7860 服务 |
| `tests/unit/test_jianying_content_sync_service.py` | 新增 | 聚合服务与只读性测试 | 不依赖真实用户缓存路径 |
| `tests/unit/test_api_jianying_content_sync.py` | 新增/合并 | API 安全与状态码测试 | 不启动真实 workflow |
| `web/tests/workflow_monitor.test.mjs` | 可选修改 | 顶栏和静态 UI 约定回归 | 不固定不必要的 CSS 文案细节 |

**不应修改（本次功能范围）：**

- `nodes/node_10_inject_text_fx.py`、`nodes/_text_flower.py`、`nodes/_text_bubble.py`：仅当确需抽取纯共享逻辑才允许独立评审修改；不能改变节点输出行为。
- `jianying_sdk/*`、`vendor/pyJianYingDraft/*`：不属于快照同步功能。
- `templates/*.json`、资源导入脚本：不属于只读同步功能。
- 任何生产任务的草稿、spec、manifest、checkpoint 和历史记录。
- `monitor_fastapi.py`：除非代码复核发现当前 console router 未挂载，否则不改。

---

## 8. 风险与回退方案

### 8.1 风险及缓解

| 风险 | 影响 | 缓解方式 |
|---|---|---|
| Web 服务导入节点模块导致启动变慢/循环依赖 | 7860 启动/首请求变慢、Web 耦合 LangGraph | 延迟导入；测量冷启动；需要时抽取共享纯 helper，节点和 Web 共用 |
| 运行中的工作流同时写草稿 | JSON 半写/快照不同步 | 文件 stat 前后检测；局部 partial；不阻塞任务、不重试写入 |
| 草稿与 spec 无稳定关联 | 文字/字幕 ID 错配 | 关联算法带置信状态；不唯一即 ambiguous，不猜测 |
| 本机缓存与仓库资源数据不同步 | 资源池统计和选择预览变化 | 缓存状态每次在服务机实时探测；仓库 metadata 与本机 cache 分开显示 |
| 用户误认为按钮会自动重建剪映草稿 | 预期错误，误操作 | 文案明确“只读同步/不写入草稿/不生成视频” |
| 本机路径泄露 | 隐私/安全问题 | 响应 DTO 白名单；错误只返回简短 detail；日志限制访问与脱敏 |
| 只读接口引入过度锁定 | 多请求等待、UI 卡顿 | 前端单飞；后端仅做必要资源 IO 限流；不检查活跃工作流 409 |
| 多 worker 下单进程锁无效 | 错误宣称全局互斥 | 不要求跨 worker 锁；若要求必须用共享协调机制 |
| 当前页面详情过多 | 顶栏拥挤、DOM 卡顿 | 顶栏只显示摘要；详情区限高、滚动、文本截断和数量上限 |
| SDK compatibility 或资源 JSON 被运行时缓存 | 更新后 UI 仍显示旧能力 | 明确文件重读与进程缓存差异；不宣称自动刷新 SDK enum |
| 配置环境变量变化未反映 | 用户认为同步没有生效 | 显示当前进程值；修改 env 后重启服务 |

### 8.2 回退原则

1. 本功能只新增 API、只读服务和前端控件，回退不需要数据迁移。
2. 优先单独 revert 新增文件和相关接线 commit；不要用 `git reset --hard` 覆盖工作区其他改动。
3. 回退后确认 `web/api_console.py` 无新 route/model/import 残留，`workflow_console.mjs` 无 dangling API path，`monitor.html` 无 dangling event handler。
4. 不需要也不允许因本功能回退剪映资源池、SDK、草稿或 spec；这些均不应被本功能修改。
5. 如果新服务的共享 TaskReadContext 被其他接口复用，回退时必须保留既有 API 所需的公共 helper，或先恢复原调用实现再删除新服务。

### 8.3 回退后复验

- 访问 `/`，确认原顶栏控件与 52px 高度恢复。
- 历史任务加载、SSE 订阅/断开、恢复/取消/清缓存等原有流程正常。
- `/api/console/runs/{thread_id}/content-details` 仍可用。
- `web/api_workflow.py` GET-only 契约未被改动。
- 草稿/spec/templates 文件哈希没有变化。

---

## 9. 待确认事项（不得臆造）

| 编号 | 待确认信息 | 为什么不能直接假设 | 确认方式/默认处理 |
|---|---|---|---|
| TBC-01 | 当前运行机器两类缓存根实际路径与缓存现状 | GitHub 无法读取本机缓存；仓库 metadata 不等于 cache existence | 在 7860 执行环境只读探测；服务返回当前 cache status |
| TBC-02 | Jianying 草稿 `target_timerange` 的准确单位与精度 | spec 使用微秒，但 draft schema 要以实际导出样本确认 | 建真实 draft fixture，用 SDK 导出时间范围做往返测试；确认前不映射到 `start_us` |
| TBC-03 | `SubtitleSpec.subtitle_id` 是否有额外 metadata 被写入文本素材 JSON | 当前 `_build_subtitles()` 的构造代码未见直接映射 ID | 查看完整 `TextSegment.export_json()`/编译产物；若确无 ID，则按时间/文本/轨道关联 |
| TBC-04 | 轨道名称是否在所有任务中稳定标识 zh/en | 旧任务可能使用不同 track name | 采样历史 zh/en 草稿；未知轨道标记 `unknown` |
| TBC-05 | 当前 7860 是否多 worker 部署 | 普通 `threading.Lock` 不能跨进程 | 查看正式启动参数；默认只保证页面单飞，后端锁标注进程内 |
| TBC-06 | 用户希望完整内容怎样呈现 | 当前页面没有内容详情区域，原方案只做内存快照和 tooltip | 推荐 `<details>`/popover；若仅摘要，调整功能验收口径 |
| TBC-07 | 是否需要在 UI 中显示英文草稿缺失和 Hook 候选 | 任务可能只生成中文草稿，Hook 不属于普通字幕 | 默认显示状态，但缺失不算错误；Hook 单独分组 |
| TBC-08 | 资源池文件更新是否要求无需重启服务即时显示 | JSON 可重新读取，但 config 与 SDK enum index 有进程缓存 | 默认资源 JSON 实时读取、config 使用当前进程值、SDK registry 以当前进程加载状态为准 |
| TBC-09 | `manual_or_unattributed` 是否需要进一步区分“确认手工” | 无流水线标记并不能证明人工操作来源 | 默认不使用“手工”绝对措辞，除非有编辑操作审计数据 |
| TBC-10 | 是否保留 POST 或改为 GET | 原方案明确 POST；本质为只读查询聚合 | 默认保留 POST，继续套用 CSRF；如改 GET，需重新评估浏览器缓存、查询参数与响应缓存策略 |
| TBC-11 | 资源库快照要不要展示 loop/outro 的完整条目 | 普通字幕节点只选 intro VIP，loop/outro 不参与当前选择 | 默认只展示 intro 详情，loop/outro 仅计数，避免误导 |
| TBC-12 | 详情区是否需要长期保留快照/跨页面持久化 | 当前需求只要求当前界面更新，没有历史快照存储需求 | 默认仅当前页面内存；刷新后重新点击读取，不写 DB/localStorage |

---

## 10. 建议实施顺序与阶段门

| 顺序 | 阶段 | 交付物 | 进入下一阶段条件 |
|---:|---|---|---|
| 0 | 基线冻结 | commit、任务上下文、哈希清单 | 任务目录路径可信、只读基线存在 |
| 1 | 任务上下文复用 | TaskReadContext/路径安全测试 | checkpoint 只读一次，路径校验通过 |
| 2 | 草稿与 spec 解析 | 中文/英文文本、Hook、实际 refs 解析器 | ID/时间关联规则有测试；歧义可见 |
| 3 | 花字状态快照 | 花字资源逐条状态和选择预览 | 六态、compat、manifest 测试全过 |
| 4 | 动画与 Hook 快照 | intro 资源状态、选择预览、Hook 独立状态 | 不混算 intro/loop/outro/Hook |
| 5 | 聚合服务 | `jianying_content_service.py` + DTO | 只读、部分失败、脱敏、大小限制通过 |
| 6 | API | `POST /api/console/jianying-content/sync` | CSRF/Origin/thread/path/status 测试通过 |
| 7 | 前端 | mjs 状态机、按钮、摘要、详情区 | 无 reload、无 SSE 变化、任务竞态测试通过 |
| 8 | 集成回归 | 新增测试、浏览器验收、只读哈希复核 | 本文 §0.3 全部达标 |
| 9 | 文档收尾 | 更新开发记录、源码索引、实测结论 | 文档不把待确认事项写成事实 |

**不得跳过的顺序约束：**

- 不要先接 UI 再决定服务端任务目录解析。
- 不要先输出应用状态再完成 refs 与素材对象的关联检查。
- 不要先把选取预览命名为 applied。
- 不要为通过 UI 验收去修改资源模板或真实剪映草稿。
- 不要先增加跨进程锁；先证明只读请求需要该能力。
- 不要把历史样本中的缓存统计直接写成线上固定值。

---

## 11. 原方案关键内容保留与重构映射

| 原方案章节/关键内容 | 本重构落点 | 处理说明 |
|---|---|---|
| §0 按钮位置、POST 同步、三类内容采集、无刷新和状态反馈 | §0、§1、§6、§7 | 全部保留；修订实际 UI 展示语义 |
| §1 R1-R7、只读边界、不新增永久面板 | §1、§5、§7 | 全部保留；增加详情可访问性要求 |
| §2 前端 DOM、CSRF、SSE、history 现状 | §2.2 | 保留并按 main 复核 |
| §2 后端 Origin/CSRF、thread_id 校验、白名单根 | §2.3、§6 | 保留，增加复用 TaskReadContext |
| §2 文字、花字、动画、配置、草稿数据源 | §2.4-2.6、阶段 2-4 | 保留并区分来源和状态层级 |
| §3 架构图与只读聚合服务 | §0.2、阶段 5-6 | 保留 |
| §3 同源复用、无刷新、可测试、最小 UI 侵入 | §5、§7 | 保留并加状态竞态及可访问性约束 |
| §4 按钮 DOM/CSS/aria | 阶段 7 | 保留；增加 52px 顶栏宽度回归 |
| §4 idle/syncing/success/partial/error 状态机 | 阶段 7 | 保留；失败快照保留 |
| §4 thread_id 来源和应用函数 | §7.2 | 保留但调整优先级，处理 response stale |
| §5 新 API、请求体、响应结构、status | 阶段 6 | 保留字段意图；扩充区块 status 和归属状态，示例数据改为示意 |
| §5.2.1 草稿/spec/文字/Hook/装饰采集 | 阶段 2 | 全部保留；修正字幕 ID 与草稿素材 ID 关系 |
| §5.2.2 花字库、守卫、选择器、job_id | 阶段 3 | 全部保留；拆分 ready/compat/applied |
| §5.2.3 动画库、intro、Hook、配置值 | 阶段 4 | 全部保留；纠正动画守卫并分开 Hook |
| §5.2.4 聚合/脱敏/大小限制 | 阶段 5 | 保留；改用 DTO 白名单而非递归替换路径 |
| §5.3 路由安全、单飞、冷却、错误码 | 阶段 6 | 保留 CSRF/Origin/错误语义；修正进程锁范围和冷却必要性 |
| §6 文件变更表 | §7 文件清单 | 全部保留，明确不改模板/节点/SDK/草稿 |
| §7 前端/后端/API/手工测试 | 阶段 8 | 全部保留并补充 path/竞态/refs/只读哈希 |
| §8 验收标准 | §0.3、阶段 8 | 全部保留并细化应用状态定义 |
| §9 风险、回退 | §8 | 全部保留并加多 worker、路径、snapshot race 风险 |
| §10 实施顺序 | §10 | 保留并加阶段门 |
| §11 假设与待确认项 | §9 | 全部保留；增加明确默认处理 |

---

## 12. 源码与验证索引

以下链接固定到本次审查 commit `23878603245613c5d4057e484cb1ac70f4775b21`，用于复核。本地实现时如 `main` 已前进，应先重新核对目标文件。

### UI 与 API

- [`web/monitor.html`](https://github.com/wayyet/auto-video-editor/blob/23878603245613c5d4057e484cb1ac70f4775b21/web/monitor.html)：顶栏、52px 高度、threadInput、SSE、CSRF、history 刷新。
- [`web/static/workflow_console.mjs`](https://github.com/wayyet/auto-video-editor/blob/23878603245613c5d4057e484cb1ac70f4775b21/web/static/workflow_console.mjs)：`CONSOLE_API_PATHS`、friendlyError、历史/恢复纯逻辑。
- [`web/static/workflow_monitor.mjs`](https://github.com/wayyet/auto-video-editor/blob/23878603245613c5d4057e484cb1ac70f4775b21/web/static/workflow_monitor.mjs)：监控事件与状态投影。
- [`web/api_console.py`](https://github.com/wayyet/auto-video-editor/blob/23878603245613c5d4057e484cb1ac70f4775b21/web/api_console.py)：console router、CSRF、content-details、草稿目录解析、白名单根。
- [`web/api_workflow.py`](https://github.com/wayyet/auto-video-editor/blob/23878603245613c5d4057e484cb1ac70f4775b21/web/api_workflow.py)：同源校验与 `/api/workflow/*` 只读边界。
- [`web/console_service.py`](https://github.com/wayyet/auto-video-editor/blob/23878603245613c5d4057e484cb1ac70f4775b21/web/console_service.py)：任务详情、checkpoint state 读取、AI content details。
- [`web/gate_state.py`](https://github.com/wayyet/auto-video-editor/blob/23878603245613c5d4057e484cb1ac70f4775b21/web/gate_state.py)：只读 checkpoint snapshot/state values。
- [`web/console_uploads.py`](https://github.com/wayyet/auto-video-editor/blob/23878603245613c5d4057e484cb1ac70f4775b21/web/console_uploads.py)：`validate_thread_id()` 与路径 containment 辅助。

### 草稿、资源与编译

- [`nodes/_text_flower.py`](https://github.com/wayyet/auto-video-editor/blob/23878603245613c5d4057e484cb1ac70f4775b21/nodes/_text_flower.py)：花字状态机、manifest SHA、选择预览。
- [`nodes/_text_bubble.py`](https://github.com/wayyet/auto-video-editor/blob/23878603245613c5d4057e484cb1ac70f4775b21/nodes/_text_bubble.py)：气泡选择与花字互斥时的预览依据。
- [`nodes/node_10_inject_text_fx.py`](https://github.com/wayyet/auto-video-editor/blob/23878603245613c5d4057e484cb1ac70f4775b21/nodes/node_10_inject_text_fx.py)：intro 动画池守卫、选择逻辑与节点调用。
- [`nodes/_draft_build_spec.py`](https://github.com/wayyet/auto-video-editor/blob/23878603245613c5d4057e484cb1ac70f4775b21/nodes/_draft_build_spec.py)：spec 严格读取/兼容读取。
- [`jianying_sdk/spec.py`](https://github.com/wayyet/auto-video-editor/blob/23878603245613c5d4057e484cb1ac70f4775b21/jianying_sdk/spec.py)：SubtitleSpec/TextDecorationSpec 等 schema。
- [`jianying_sdk/compiler.py`](https://github.com/wayyet/auto-video-editor/blob/23878603245613c5d4057e484cb1ac70f4775b21/jianying_sdk/compiler.py)：`_build_subtitles()`、`_apply_text_decorations()`、compile 语义。
- [`jianying_sdk/resource_registry.py`](https://github.com/wayyet/auto-video-editor/blob/23878603245613c5d4057e484cb1ac70f4775b21/jianying_sdk/resource_registry.py)：SDK enum lookup、compat table 和 registry cache。
- [`draft_ops/draft_integrity.py`](https://github.com/wayyet/auto-video-editor/blob/23878603245613c5d4057e484cb1ac70f4775b21/draft_ops/draft_integrity.py)：花字事实统计和流水线归属标记。
- [`jy_common/cache_manifest.py`](https://github.com/wayyet/auto-video-editor/blob/23878603245613c5d4057e484cb1ac70f4775b21/jy_common/cache_manifest.py)：花字缓存 manifest 构建。
- [`jy_common/native_fx.py`](https://github.com/wayyet/auto-video-editor/blob/23878603245613c5d4057e484cb1ac70f4775b21/jy_common/native_fx.py)：动画/花字缓存检查。
- [`jy_common/hook_title.py`](https://github.com/wayyet/auto-video-editor/blob/23878603245613c5d4057e484cb1ac70f4775b21/jy_common/hook_title.py)：Hook 标题轨与候选动画常量。

### 资源与测试

- [`templates/text_flower_resource_library.json`](https://github.com/wayyet/auto-video-editor/blob/23878603245613c5d4057e484cb1ac70f4775b21/templates/text_flower_resource_library.json)
- [`templates/text_resource_library.json`](https://github.com/wayyet/auto-video-editor/blob/23878603245613c5d4057e484cb1ac70f4775b21/templates/text_resource_library.json)
- [`templates/sdk_resource_compatibility.json`](https://github.com/wayyet/auto-video-editor/blob/23878603245613c5d4057e484cb1ac70f4775b21/templates/sdk_resource_compatibility.json)
- [`tests/unit/test_node_10_inject_text_fx.py`](https://github.com/wayyet/auto-video-editor/blob/23878603245613c5d4057e484cb1ac70f4775b21/tests/unit/test_node_10_inject_text_fx.py)
- [`tests/unit/test_node_text_flower.py`](https://github.com/wayyet/auto-video-editor/blob/23878603245613c5d4057e484cb1ac70f4775b21/tests/unit/test_node_text_flower.py)
- [`tests/unit/test_text_flower_resource_library.py`](https://github.com/wayyet/auto-video-editor/blob/23878603245613c5d4057e484cb1ac70f4775b21/tests/unit/test_text_flower_resource_library.py)
- [`tests/unit/test_draft_integrity.py`](https://github.com/wayyet/auto-video-editor/blob/23878603245613c5d4057e484cb1ac70f4775b21/tests/unit/test_draft_integrity.py)
- [`tests/unit/test_jianying_sdk_phase4.py`](https://github.com/wayyet/auto-video-editor/blob/23878603245613c5d4057e484cb1ac70f4775b21/tests/unit/test_jianying_sdk_phase4.py)

---

## 13. 当前审查完成状态

- [x] 已读取原始第17期 Workflow Monitor 同步方案全文。
- [x] 已核对 `main` 分支审查 commit 和相关 UI/API/服务/资源/SDK 源码。
- [x] 已梳理原方案按钮、状态机、聚合服务、API、文件清单、测试、风险、实施顺序与待确认项。
- [x] 已确认顶栏 52px 高度与原方案描述一致。
- [x] 已确认现有 content-details API 与 checkpoint/任务目录读取能力，提出复用方案。
- [x] 已核对花字/动画资源守卫与当前仓库资源元数据数量。
- [x] 已识别草稿 text material ID 与 spec subtitle_id 关联风险。
- [x] 已明确本机缓存、实际剪映草稿、运行时 worker 数和时间单位等无法通过 GitHub 核实的信息。
- [x] 已将原方案全部关键执行步骤映射到本重构文档。
- [ ] 尚未修改项目代码、模板或任务草稿。（审查阶段状态；2026-12-21 追加需求实施见下方）
- [ ] 尚未在项目 Python 环境执行 pytest/Node 测试。（审查阶段状态；追加需求已执行相关测试，但不覆盖真实剪映现场）
- [ ] 尚未在浏览器启动 7860 验证 UI。（追加需求仍待真实浏览器手工验收）
- [ ] 尚未访问真实 Windows 剪映缓存与实际草稿现场。
- [x] （2026-12-21 追加）已完成按钮改名、左下方计算状态面板、分阶段作业接口与文件/资源去重代码实现（§14）。
- [x] （2026-12-21 追加）已在本地夹具执行后端服务/API 单测与前端 Node 单测，全部通过（§14.7）。
- [ ] （2026-12-21 追加）尚未在浏览器 7860 对真实任务做手工验收与深浅主题截图比对。

**最终结论**：原方案可以作为需求起点，但应按本重构版修订后再实施。最高优先级是先复用任务上下文、确认真实草稿解析与 spec 关联模型，并明确页面上实际展示哪些数据；否则即使接口返回 200、按钮显示“同步成功”，也可能只是把资源池统计写入 JS 内存，无法证明当前任务文字与剪映实际装饰已正确同步。整个功能应始终保持只读，不与第17期花字/动画底层修复混为一项开发任务。

---

## 14. 追加需求（2026-12-21，已实施）：按钮改名与左下方「文字/花字/动画」计算进度面板

> 本节为新追加需求及实际落地口径；与 §1–§13 冲突处，以本节为准。  
> 追加需求原文：① 在截图左下方区域展示计算文字/花字/动画的进度、当前状态、成功/失败数量、异常提示和最终结果，方案需包含功能范围、交互流程、数据来源、文件筛选与去重、异常处理、结果展示和验证要点；② 按钮名字改名为「更新文字/花字/动画」；③ 更新到本文档；④ 按方案修改代码。  
> 兼容约定：按钮元素 `id="btnSyncJianyingContent"`、状态区 `id="jianyingSyncStatus"`、右侧详情 `id="jianyingContentDetails"`、旧接口 `POST /api/console/jianying-content/sync` 与既有快照 DTO 白名单均保持不变；新增能力采用增量方式接入。

### 14.0 落地结论对照表

| 需求 | 落地实现 |
|---|---|
| 截图左下方区域展示进度/当前状态/成功失败数量/异常提示/最终结果 | 在 `#left` 列 `#history` 下方新增 `section#jyComputePanel`（左下方），通过 `getComputePanelView()` 渲染 10 个固定 DOM 节点；计算期间每 `600ms` 轮询作业进度，阶段推进时实时更新 |
| 显示计算文字/花字/动画的进度 | 后端 `build_snapshot(..., progress_cb=...)` 在阶段边界上报 `stage_started`/`category_done`/`done`；进度 5%→10%→40%→45%→70%→75%→95%→100% 单调递增，三分类各自维护 `pending/running/ok/partial/failed/skipped` |
| 当前状态 | 面板徽标（尚未计算/准备中/计算中/已完成/部分成功/失败）+ 阶段文案（如「计算花字 · 45%」）+ `#jyComputeCurrent` 当前状态行 |
| 成功/失败数量 | 分类 chip 显示「成功 X / 失败 Y」+ 汇总行「成功 X · 失败 Y · 异常提示 Z 条」；计数口径见 §14.4.3 |
| 异常提示 | 后端把 collectors 的 warning/status 转为结构化 `issues[{level,category,code,message}]`（固定中文文案、去重、不含路径），面板以 `[错误]/[警告]` 列表展示；无异常时显示「异常提示：无」 |
| 最终结果 | 终态 `result_summary`（如「已完成 · 文字 N 条 · 花字 就绪 x/y · 动画 缓存可用 a/b」）显示在 `#jyComputeResult`；失败显示「计算失败：…」 |
| 按钮改名为「更新文字/花字/动画」 | `JIANYING_SYNC_BUTTON_LABEL = "更新文字/花字/动画"`；`monitor.html` 按钮初始文案与 `title` 同步更新；计算中禁用并显示「计算中…」；`title` 仍明确「只读计算…不改草稿、不触发工作流」 |
| 更新文档并保存 | 本节写入 `docs/第17期开发/第17期_WorkflowMonitor更新剪映内容按钮与同步流程_修复方案重构_20261221.md`，并在元信息、§0.3、§1.1 R1、§7.3、§8.1、§13 追加修订索引 |
| 按方案修改代码 | 见 §14.8 文件改动清单；已补充后端/API/前端单测并通过（§14.7） |

### 14.1 功能范围

#### 14.1.1 本次范围（In Scope）

1. **按钮显示文案改名**：顶栏 `h1` 后、`#threadInput` 前的按钮初始显示为「更新文字/花字/动画」；计算中禁用并显示「计算中…」；结束后恢复原文案。位置、尺寸、`.btn` 样式、`id` 不变，顶栏高度保持 `52px`。
2. **左下方常驻计算状态面板**：位于左侧栏 `#left` 内、历史任务列表 `#history` 之下（对应截图左下方区域），不占用右侧节点区、不遮挡历史列表、不新增页级滚动。面板展示：
   - 进度条（`role="progressbar"`，百分比 + `aria-valuetext`）；
   - 当前状态与当前阶段（如「正在计算花字（资源池与缓存）…」）；
   - 三个分类（文字/花字/动画）各自状态与成功/失败数量；
   - 成功/失败汇总数量与异常提示条数；
   - 异常提示列表（错误/警告分级）；
   - 最终结果摘要与计算所属任务标识。
3. **可观测的分阶段进度**：新增进程内后台作业表与轮询接口；点击按钮启动只读计算作业，前端每 `600ms` 轮询一次，阶段完成后实时刷新面板；页面刷新后通过 `latest` 接口恢复最近一次作业（运行中则接管轮询）。
4. **计算口径结构化**：在服务层新增三分类汇总（`build_compute_view`）与进度回调（`progress_cb`），把原有一揽子快照拆成可观测的「准备 → 文字 → 花字 → 动画 → 完成」阶段；分类汇总只在进度事件与作业响应中暴露，不改变 `/sync` 快照 DTO。
5. **文件筛选与去重**：显式落实草稿目录同路径去重、资源库行按身份去重、草稿已应用事实去重、警告去重（详见 §14.4）。
6. **异常与降级展示**：任务不存在、存储不可用、草稿/资源库损坏、缓存未就绪、轮询失败、作业丢失等均转换为固定中文提示与面板状态；部分失败不覆盖上一次成功快照，按钮恢复可重试。
7. **兼容与回归**：旧 `POST /api/console/jianying-content/sync`、`CONSOLE_API_PATHS.syncJianyingContent`、`applySyncResult` 保留；右侧可展开 `#jianyingContentDetails` 详情、顶栏 `#jianyingSyncStatus` 摘要继续工作；不重载页面、不重连 SSE、不调用 `loadHistory()`、不触发工作流。

#### 14.1.2 明确不做（Out of Scope / 保持只读）

- 不写入 `draft_content.json` / `draft_info.json` / `.autovideo_draft_build_spec.json` / `.autovideo_draft_mutations.jsonl`，不改动任何任务目录、manifest、checkpoint、事件流或运行记录。
- 不修改 `templates/*.json`，不生成/重建资源库或兼容表，不读写剪映 `rp.db`，不下载/删除缓存。
- 不启动、恢复、取消、重试、删除工作流；不调用 `console_service` 的写方法。
- 不把「更新文字/花字/动画」与历史任务区的「刷新」混同；历史刷新仍只刷新任务列表。
- 不改变顶栏 52px 高度、不重排现有控件顺序（`h1 → 按钮 → 状态区 → threadInput → chip → counts → meta → 链接 → 主题按钮`）、不改变右侧 `#nodes` 结构。
- 不承诺跨进程作业互斥：作业表与单飞锁为**单 Python 进程内存口径**（与 CSRF token、活跃进程表一致）；多 worker 部署时每个 worker 各自持有作业表，需 sticky 或单 worker 才能命中同一作业（与当前 7860 单进程运行方式一致）。

### 14.2 交互流程

#### 14.2.1 状态机

```text
面板空闲(idle: 尚未计算)
   │ 点击「更新文字/花字/动画」
   ▼
前端 phase=syncing / inFlight=true，按钮禁用显示「计算中…」，面板徽标「准备中」
   │ POST /api/console/jianying-content/refresh   (同源+CSRF; body={"thread_id": ...})
   ├─ 202 → 记录 job_id，进入轮询(600ms)
   │        │ GET /refresh/{job_id}
   │        │ ├─ running/queued → 更新面板：徽标「计算中」、百分比、阶段、当前状态、分类状态/计数
   │        │ ├─ completed → 徽标「已完成」、100%、三分类结果、成功/失败汇总、异常提示、最终结果
   │        │ ├─ partial   → 徽标「部分成功」、同上 + 未生成/不完整原因
   │        │ └─ failed    → 徽标「失败」、保留上一次成功快照、显示异常与「计算失败：原因」，按钮恢复可重试
   │        └─ 终态返回时若当前选择已变化 → 不覆盖当前显示，按 thread_id 缓存并提示
   ├─ 400/403/409/500/网络错误 → phase=error，面板显示失败原因，按钮恢复
   └─ 轮询失败：连续 3 次内按 1.5s 退避重试，显示「进度查询失败，正在重试…」；超限转 error
```

- **前端单飞**：`beginSync()` 在 `phase==="syncing"` 或 `inFlight` 时返回 `shouldFetch=false`，重复点击不产生第二次请求。
- **后端同任务幂等接管**：同一 `thread_id` 已有运行中作业时，`POST /refresh` 返回 `202` 且复用现有 `job_id`，字段 `already_running=true`；不同 `thread_id` 返回 `409 {"detail":"已有其它任务的计算正在进行，请稍后再试"}`。
- **轮询代次**：页面维护 `jianyingPollSeq`；重新点击、页面恢复或发现作业丢失时旧 `setTimeout` 回调因代次不匹配自动失效，避免旧响应写回。
- **任务选择**：沿用 §7.2 的优先级（输入框 trim → `liveThreadId` → URL `thread_id` → `null` 全局资源池）；点击时冻结 `requestedThreadId`，响应/终态返回时与当前选择比较。
- **页面初始化恢复**：加载页面后异步请求 `GET /refresh/latest`；有运行中作业则恢复禁用态与轮询；终态且任务与当前选择一致则恢复快照、摘要与面板结果；任务不一致只在面板显示上次结果并提示「上次计算属于任务 A；当前选择任务 B，未覆盖当前显示」；请求失败静默保持空闲，不阻塞页面。
- **完成后**：更新 `jianyingSyncState.snapshot`（右侧详情可见）、顶栏摘要、按钮恢复；不调用 `loadHistory()`、不重连 SSE、不刷新页面。

#### 14.2.2 阶段与进度模型

| 顺序 | stage | 进度百分比 | 阶段文案 | 触发点 | 分类状态更新 |
|---|---|---|---|---|---|
| 1 | `prepare` | 5% | 准备中 | 作业启动，读取任务上下文（history/console record → checkpoint → manifest 回退） | 三分类保持 `pending`（等待中） |
| 2 | `text` | 10% → 40% | 计算文字 | 解析中/英草稿与 spec、匹配字幕、开场标题 | 文字 `running` → 输出 `category_done` → `ok/partial/failed/skipped` |
| 3 | `flowers` | 45% → 70% | 计算花字 | 读取花字/气泡资源库、缓存与兼容表、草稿引用事实 | 花字 `running` → `category_done` |
| 4 | `animations` | 75% → 95% | 计算动画 | 读取动画资源库 intro/loop/outro、缓存与兼容表、Hook 候选、草稿引用 | 动画 `running` → `category_done` |
| 5 | `done` | 100% | 完成 | 汇总 `build_compute_view()`，写入终态 | 作业 `completed` 或 `partial` |

- 进度**单调不减**（服务层上报 + 作业层 `max` 保护）；失败时保留失败时所处阶段的百分比（不回退、不强拉 100%），徽标与最终结果明确显示「失败/计算失败：原因」。
- 阶段失败分类规则：正在运行的分类置 `failed`；尚未开始的 `pending` 分类统一置 `skipped`（已跳过），不伪装成进行中；已完成分类保留结果；系统级失败（如任务不存在发生在准备阶段）追加 `category="system"` 的错误 issue，且失败数量至少记 1。

#### 14.2.3 作业与接口契约

| 方法 | 路径 | 门禁 | 请求体 | 成功响应 | 主要错误 |
|---|---|---|---|---|---|
| POST | `/api/console/jianying-content/refresh` | 同源 + CSRF + `thread_id` 形状校验 | `{"thread_id": string|null}`（可省略；空/空白/null → 全局资源池） | `202` 作业快照（含 `ok/job_id/thread_id/status/stage/stage_label/percent/current_text/categories/success_count/failure_count/issues/issue_count/result_summary/snapshot/error/started_at/finished_at/already_running`） | `400` 请求体非法 / `403` 跨源或 CSRF / `409` 其它任务作业进行中 / `500` 内部错误 |
| GET | `/api/console/jianying-content/refresh/{job_id}` | 同源 | — | `200` 作业快照（同上，含 `ok=true`） | `404` `{"detail":"计算任务不存在或已过期"}` |
| GET | `/api/console/jianying-content/refresh/latest` | 同源 | — | `200` `{"ok":true,"job": 作业快照或 null}` | — |
| POST | `/api/console/jianying-content/sync`（保留兼容） | 同源 + CSRF | 同左 | `200` 原快照 DTO（键集合保持不变，不含 `compute`） | 原契约不变：`400/403/404/503/500` |

作业对象关键字段：

| 字段 | 类型 | 说明 |
|---|---|---|
| `job_id` | string(32 hex) | 进程内唯一作业 ID |
| `thread_id` | string\|null | 本次计算任务；null 表示仅全局资源池 |
| `status` | `queued/running/completed/partial/failed` | 业务终态为 `completed/partial/failed` |
| `stage` / `stage_label` | string | 当前阶段键 / 中文名（准备中/计算文字/计算花字/计算动画/完成/失败） |
| `percent` | int 0..100 | 进度百分比，单调不减 |
| `current_text` | string | 当前状态文案（面板 `#jyComputeCurrent` 数据源） |
| `categories` | object（键顺序 `text/flowers/animations`） | 每个分类含 `key,label,status,raw_status,success_count,failure_count,issue_count,issues,summary` |
| `success_count` / `failure_count` | int | 三分类成功/失败计数之和；失败作业无分类运行时至少为 1 |
| `issues` / `issue_count` | list / int | 顶层去重后的异常提示（`level=error/warning`、`category`、`code`、`message`） |
| `result_summary` | string | 最终结果摘要；失败为 `计算失败：固定中文原因` |
| `snapshot` | object\|null | 终态成功/部分成功时为原只读快照；失败或运行中为 null |
| `error` | object\|null | 失败时 `{"status_code": 400/403/404/409/503/500, "message": 固定中文文案}` |
| `started_at` / `finished_at` | ISO 时间字符串 | 作业起止时间 |
| `already_running` | bool | 仅 POST `/refresh` 响应携带；同任务接管时为 true |

- 作业保留最近 `MAX_JOBS=20` 个（运行中作业不淘汰）；进程重启或淘汰后轮询返回 404，前端提示「计算状态已丢失（服务可能已重启），请重新点击」。
- 错误响应只暴露固定中文文案，不回显原始异常、堆栈、SQL、路径或服务端 `detail`。

### 14.3 数据来源

> 所有数据均为**只读读取**；计算结果仅存在于内存与 HTTP 响应，不写回任何文件。

| 分类/环节 | 数据来源 | 具体文件/接口 | 说明 |
|---|---|---|---|
| 任务上下文 | 任务记录 + checkpoint + manifest 回退 | `outputs/<thread_id>/console_run.json`；history catalog（启用时）；`console_service._fetch_checkpoint_values()`（每次快照只调用一次）；`outputs/<thread_id>/manifest.json`（仅 checkpoint 不可读时回退）；`draft_path` / `draft_dir_en_branch` | 不扫描 `outputs/` 猜任务；路径必须位于允许的草稿根内，越界/符号链接逃逸拒绝并转 400；`manifest_fallback_used` / `checkpoint_unreadable` 进入异常提示 |
| 文字 | 真实草稿优先，spec 补充计划元信息 | 中/英分支 `draft_content.json`、`.autovideo_draft_build_spec.json`；开场标题轨（`opening_title`） | 逐轨/逐段解析文本素材，按「轨道 + 时间范围 + 规范化文本」建立关联；无法唯一匹配报 unmatched/ambiguous，不按索引猜测；草稿损坏时按 §3/§5 规则回退 spec 文本；截断上限 `MAX_TEXT_CHARS/MAX_TEXT_ITEMS_PER_BRANCH` |
| 花字 | 资源库 + 本机缓存 + 兼容表 + 草稿实际引用 | `templates/text_flower_resource_library.json`、`templates/text_bubble_resource_library.json`；`JIANYING_ARTIST_EFFECT_CACHE_ROOT/<effect_id>/<md5>` 及缓存清单 SHA-256；`templates/sdk_resource_compatibility.json`；草稿 `materials.effects` + segment `extra_material_refs` + spec `text_decorations` | 状态层级拆分：`cache_ready`（缓存就绪）/`compiler_eligible`（SDK 可编译）/`draft_applied`（本次草稿实际应用）/`consistency`（effectStyle 一致性）；`ready` 不等同于「已生效」 |
| 动画 | 资源库 + 本机缓存 + 兼容表 + 草稿实际引用 + Hook 候选 | `templates/text_resource_library.json`（`intro/loop/outro`）；`JIANYING_CACHE_ROOT/<effect_id>/<md5>`；`templates/sdk_resource_compatibility.json`；草稿 `materials.material_animations` + `extra_material_refs`；`jy_common/hook_title.py` 的 `HOOK_ANIMATION_CANDIDATES` | intro 池选择仅 VIP；`verified` 与 `sdk_compatible` 分列；Hook 标题轨单独输出 `opening_title_animation`，不混入 intro 池 |
| 配置 | 进程启动加载 | `config.*`（`JIANYING_DRAFT_ROOT`、`CONSOLE_OUTPUTS_ROOT`、缓存根、花字开关/池模式、动画池模式等） | 与既有快照一致：修改环境变量后需重启服务（`meta.config_note`）；作业不重新加载配置 |
| 汇总 | 纯函数派生 | `web/jianying_content_service.py::build_compute_view(snapshot)` | 输入为最终快照，输出三分类块、成功/失败总数、去重 issues、最终结果摘要；不包含本机路径；`progress_cb` 事件中的分类块是独立 JSON 副本 |
| 日志/脱敏 | 固定映射 | `web/jianying_content_jobs.py::_ERROR_MESSAGES` / `_map_error()` | 异常仅映射为 `400/403/404/409/503/500` 固定中文；不以日志或响应暴露原始异常文本/绝对路径/堆栈 |

### 14.4 文件筛选与去重

#### 14.4.1 文件筛选规则（白名单）

| 范围 | 读取的文件（白名单） | 明确忽略/不读取 |
|---|---|---|
| 任务定位 | `outputs/<thread_id>/console_run.json`、history catalog 记录、checkpoint `draft_path`/`draft_dir_en_branch`、任务目录下 `manifest.json`（仅回退） | 不遍历 `outputs/` 根目录猜任务；不读取其它任务目录；不读取任务目录其余文件 |
| 文字（每分支） | 草稿目录下 `draft_content.json`、`.autovideo_draft_build_spec.json` | `draft_info.json`（旧格式）、`.autovideo_draft_mutations.jsonl`、备份文件、日志、临时文件、缩略图/媒体资源、任何其它文件 |
| 花字 | `templates/text_flower_resource_library.json`、`templates/text_bubble_resource_library.json`、`templates/sdk_resource_compatibility.json`、草稿内 `materials.effects` 与 text segment 引用 | 不读取模板目录下其它 JSON；不枚举缓存目录内文件清单（仅按 `effect_id+md5` 检查目录存在性与 manifest SHA-256）；不读 `rp.db` |
| 动画 | `templates/text_resource_library.json`（`intro/loop/outro`）、`templates/sdk_resource_compatibility.json`、草稿内 `material_animations` 与引用、`HOOK_ANIMATION_CANDIDATES` 常量 | 同上；不枚举缓存目录其它文件；不读 `rp.db` |

- 资源库 JSON 读取带**稳定读取**策略（同一次快照内对同一路径最多读取一次：先读文件状态/内容，再校验未在读取期间发生变化；发生变化记录 `draft_changed_during_sync`/`spec_changed_during_sync` 警告）。
- 资源库不可读/结构异常时只降级对应分类（`unavailable`/`partial`），不阻断其它分类；异常提示中给出固定原因。

#### 14.4.2 去重规则（已实现）

| 编号 | 场景 | 去重/处理规则 | 告警/计数影响 |
|---|---|---|---|
| D1 | 同一草稿目录同时被 `draft_path`（zh）与 `draft_dir_en_branch`（en）指向 | `Path.resolve()` 相同 → 只解析一次（以 zh 为准）；en 置 `status=not_present`、`source=none`、`items=[]` | 追加 `en:draft_dir_duplicate_of_zh`；文字成功/失败数量、花字/动画草稿应用事实均不重复累计 |
| D2 | 花字资源库重复行 | 按 `(effect_id, md5)` 去重，保留首次出现行 | `flower_library_duplicate_row`（warning） |
| D3 | 气泡资源库重复行 | 按 `(effect_id, resource_id)` 去重，保留首次出现行 | `bubble_library_duplicate_row`（warning） |
| D4 | 动画资源库 `intro/loop/outro` 重复行 | 各分区按 `(effect_id, md5)` 去重，保留首次出现行 | `text_animation_library_duplicate_row`（warning） |
| D5 | Hook 候选动画重复 | 按 `effect_id` 去重 | 仅保留首个候选，不重复计入候选总数 |
| D6 | 草稿已应用花字事实（zh+en 合并） | 按 `(language, material_id, effect_id, resource_id, md5, draft_applied)` 去重 | 已应用计数与一致性告警不重复 |
| D7 | 草稿已应用动画事实（zh+en 合并） | 按 `(language, material_id, entry_id, effect_id, resource_id, md5, type, draft_applied)` 去重 | 同上 |
| D8 | 草稿已应用开场标题动画（zh+en 合并） | 按 `(language, material_id, entry_id, effect_id, resource_id, md5)` 去重 | 同上 |
| D9 | 孤立素材 `orphan_materials`（花字/气泡/动画） | 花字/气泡按 `(language, material_id, effect_id, resource_id)`；动画按 `(language, material_id, entry_id, effect_id, resource_id)` 去重 | 孤立素材告警计数去重 |
| D10 | `warnings` 去重 | `_dedupe()` 保持首次出现顺序；顶层超过 `MAX_WARNINGS` 截断并追加 `warnings_truncated` | 异常提示 issue 亦按 `(category, code, message)` 去重 |
| D11 | 重复文本条目 | **不丢弃**：同一轨内重复文本/同时间重复字幕是草稿事实，匹配歧义必须显式报告，不能静默合并或按索引猜测 | 匹配状态 `ambiguous` 计入失败数与异常提示 |
| D12 | 作业表淘汰 | 仅保留最近 `MAX_JOBS=20` 个终态作业；运行中作业永不淘汰；前端轮询代次使旧轮询失效 | 被淘汰或进程重启后 `GET /refresh/{id}` 返回 404 |
| D13 | 缓存清单 | 每个资源按 `effect_id+md5` 只检查一次；不重复读取同一缓存目录 | 结果写入该资源条目状态，不产生重复 issue（同 code 去重） |

#### 14.4.3 成功/失败计数口径（与面板和 `result_summary` 一致）

> 说明：面板中的「失败」是**计算/可用性口径**（解析失败、歧义、缓存未就绪、资源库不可读等），不等同于程序抛出异常；程序级失败由作业 `status=failed` 与 `error` 表达。

| 分类 | 成功数 `success_count` | 失败数 `failure_count` | 分类 `summary` 展示项 |
|---|---|---|---|
| 文字 | 成功解析且非歧义的文本条目数（`content_status=="ok"` 或 `source=="spec_fallback"` 且 `match_status!="ambiguous"`） | 解析失败条目数（内容不可解析/非法）+ 歧义条目数；`unavailable` 且无条目的分支额外 +1 | 共 N 条 · 中文 a 条 · 英文 b 条 · 未匹配 k 条 · 来源 source；无任务时「未选择任务（仅全局资源池）」 |
| 花字 | `cache_ready=true` 的资源条目数 | 启用但未就绪条目数（`pool_size - ready - disabled`）；资源库不可读时 `failure_count=max(1,pool_size)`、`success_count=0` | 资源池 N 条 · 就绪 r · 可编译 c · 草稿已应用 a · 停用 d（有停用才显示） |
| 动画 | `cache_available_count`（intro 池本机缓存可用条数） | `intro_pool_size - cache_available_count`；资源库不可读时 `failure_count=max(1,intro_pool_size)`、`success_count=0` | intro 池 N 条 · 缓存可用 a · verified v · SDK 兼容 s · 草稿已应用 p · Hook 候选可用 h/H |
| 作业汇总 | 三分类 `success_count` 之和 | 三分类 `failure_count` 之和；作业失败且为系统级失败（无运行中分类）时至少为 1 | `result_summary`：已完成/部分成功/仅更新全局资源池/计算失败：原因 |

`issues` 生成规则：每个分类从 collector `warnings`、分支 `draft_status/spec_status`、歧义/未匹配、缓存未就绪、孤立素材、草稿引用不一致、选择预览降级等生成固定中文；`error` 级用于资源库/草稿不可读、结构异常、collector 异常、作业失败；其余为 `warning` 级。示例：`flowers_cache_unavailable`（N 条启用花字本机缓存未就绪）、`animation_cache_unavailable`（N 条 intro 动画本机缓存不可用）、`flower_library_duplicate_row`、`en:draft_dir_duplicate_of_zh`、`compute_failed` 等。

### 14.5 异常处理

| 场景 | 后端行为 | 前端表现 |
|---|---|---|
| 跨源 / 缺少或错误 CSRF（POST） | `403`；不启动作业 | 面板失败：`来源或 CSRF 校验失败，请刷新页面后重试`；按钮恢复可重试 |
| 请求体非 JSON 对象 / 多余字段 / `thread_id` 形状非法 | `400`，不启动作业，不回显原始输入 | 面板失败：`请求参数不合法` |
| 不同 `thread_id` 已有运行中作业 | `409 {"detail":"已有其它任务的计算正在进行，请稍后再试"}` | 面板失败并显示该提示；按钮恢复 |
| 同一 `thread_id` 已有运行中作业 | `202` 复用现有 `job_id`，`already_running=true` | 接管轮询继续展示进度 |
| 任务不存在（准备阶段 `ConsoleLaunchError 404`） | 作业 `failed`，`error={404,"任务不存在"}`，三分类 `skipped`，系统级错误 issue，`failure_count>=1`，`result_summary="计算失败：任务不存在"` | 徽标「失败」、当前状态「计算失败：任务不存在」、异常提示 `[错误] 任务不存在`、最终结果「计算失败：任务不存在」；旧的详情快照保留 |
| history 存储不可用 / checkpoint 不可读且无 manifest 回退（503） | 作业 `failed`，固定文案「服务暂不可用（数据库/存储不可读）」；不泄露 DB/路径信息 | 同上，显示固定文案 |
| 单分类 collector 异常 / 资源库不可读 / 结构异常 | 该分类独立降级（`unavailable`/`partial`），其它分类继续；异常 issue 为 `error/warning`；作业终态 `partial`（快照部分可用） | 面板徽标「部分成功」、对应分类 chip「失败/部分成功」、异常提示列出原因、最终结果以「部分成功」开头 |
| 草稿 JSON 损坏 / spec 损坏 / 语言不匹配 / 读取期间变更 | 按既有规则回退 spec 或部分降级；分支级 warning/error issue | 异常提示列出中文原因；文字分类状态「部分成功/失败」 |
| 缓存未就绪 / 草稿引用不一致 / 孤立素材 | 不阻断计算，汇总为 warning issue（同 code 去重） | 异常提示列表展示（如「N 条 intro 动画本机缓存不可用」） |
| 前轮询网络错误/非 404 失败 | 后端作业继续运行不受影响 | 面板当前状态显示「进度查询失败，正在重试…」，1.5s 退避重试，连续 3 次失败转 `error`；期间保持已有进度/快照 |
| 轮询 404（作业被淘汰/服务重启） | `404 {"detail":"计算任务不存在或已过期"}` | 前端提示「计算状态已丢失（服务可能已重启），请重新点击」；按钮恢复 |
| 响应不是 JSON / 缺少 `job_id` / 快照非法 | — | 归一化为失败「响应格式异常」，不覆盖旧快照 |
| 终态返回时已切换任务 | 作业仍按请求线程计算完成 | 不覆盖当前显示；按 `thread_id` 缓存快照，面板提示「任务 A 计算完成；当前已选择任务 B，未覆盖当前显示」；面板回到空闲但保留提示 |
| 页面初始化 `latest` 请求失败 | — | 静默保持空闲态，不阻塞页面；用户仍可点击按钮重新计算 |
| 作业失败/请求失败后重试 | 新作业使用新 `job_id`；旧作业终态保留供 `latest` 查询 | 按钮恢复「更新文字/花字/动画」；保留上一次成功快照与右侧详情，不把失败结果写成新快照 |
| 前端注入安全 | DTO 仅返回固定文案与受控字段 | 面板全部动态文本经 `escapeHtml()` 输出，不拼接未转义 HTML；不把全量内容写入 `window` |

### 14.6 结果展示（左下方计算状态面板）

#### 14.6.1 位置与布局

- DOM 位置：`<div id="left">` 内、`<div id="history">…</div>` 之后、`</div>`（`#left` 结束）之前，即截图左下方区域。
- 布局：`#left` 保持纵向 flex；`#history` 继续 `flex:1 1 auto; min-height:0`；`#jyComputePanel` 为 `flex:0 0 auto; border-top:1px solid var(--border); padding:8px 10px; max-height:220px; overflow:auto`，不改变顶栏 `52px` 与右侧 `#nodes`。
- 默认空闲态只显示标题 + 徽标「尚未计算」+ 一行引导提示，占用高度小；计算开始后展开进度条与结果区；终态保留结果直至下一次计算或页面刷新恢复。

#### 14.6.2 DOM 契约

| 元素 ID / 选择器 | 角色/属性 | 用途 |
|---|---|---|
| `section#jyComputePanel` | `aria-label="文字/花字/动画计算状态"` | 左下方计算状态面板容器 |
| `h2` | 面板标题 | 「文字/花字/动画计算」 |
| `#jyComputeBadge.st` | `role="status" aria-live="polite"` | 状态徽标：尚未计算 / 准备中 / 计算中 / 已完成 / 部分成功 / 失败（类 `jy-run/jy-ok/jy-warn/jy-err`） |
| `#jyComputeStage.hint` | 文本 | 阶段与百分比（如「计算花字 · 45%」）；终态清空 |
| `#jyComputeProgress.jy-progress` | `role="progressbar" aria-valuemin="0" aria-valuemax="100" aria-valuenow aria-valuetext`，初始 `hidden` | 进度条轨道；`#jyComputeBar.jy-bar` 宽度按百分比更新 |
| `#jyComputeCurrent.jy-line` | 文本，初始 `hidden` | 当前状态：如「当前状态：正在计算文字（草稿与 spec）…」 |
| `#jyComputeCategories.jy-cats` | 文本/HTML，初始 `hidden` | 三分类 chip：`文字 成功 · 成功 X / 失败 Y` 等，`title` 展示分类摘要与异常条数 |
| `#jyComputeCounts.jy-line` | 文本，初始 `hidden` | 「成功 X · 失败 Y · 异常提示 Z 条 · 任务 xxx / 仅全局资源池」 |
| `#jyComputeIssues.jy-issues` | `ul`，初始 `hidden` | 异常提示列表：`[错误]/[警告] 文案`；无异常显示「异常提示：无」 |
| `#jyComputeResult.jy-result` | 文本，初始 `hidden` | 「最终结果：<result_summary>」 |
| `#jyComputeHint.hint` | 文本 | 空闲引导；终态任务不一致或旧响应未覆盖时展示提示文案 |

#### 14.6.3 展示状态与文案示例

| 阶段 | 徽标 | 进度条 | 当前状态 | 分类 chips | 计数行 | 异常提示 | 最终结果 |
|---|---|---|---|---|---|---|---|
| 空闲 | 尚未计算（灰） | 隐藏 | 隐藏 | 隐藏 | 隐藏 | 隐藏 | 隐藏；提示「点击顶部「更新文字/花字/动画」只读计算当前任务的文字、花字与动画状态。」 |
| 准备中 | 准备中（蓝） | 5% | 正在读取任务上下文… | 文字 等待中 · 成功 0 / 失败 0；花字 等待中；动画 等待中 | 成功 0 · 失败 0 · 异常提示 0 条 · 任务 A | 隐藏（无） | — |
| 计算中（文字完成/花字进行） | 计算中（蓝） | 45% | 当前状态：正在计算花字（资源池与缓存）… | 文字 成功 · 成功 2 / 失败 0；花字 计算中；动画 等待中 | 成功 2 · 失败 0 · 异常提示 0 条 · 任务 A | 已有条数实时显示 | — |
| 已完成 | 已完成（绿） | 100% | 计算完成 | 三分类「成功」及各自成功/失败数量 | 成功 X · 失败 Y · 异常提示 Z 条 · 任务 A | 列出 warning/error 或「异常提示：无」 | 最终结果：已完成 · 文字 N 条 · 花字 就绪 x/y · 动画 缓存可用 a/b |
| 部分成功 | 部分成功（黄） | 100% | 计算完成（部分成功） | 部分分类「部分成功/失败」 | 同上有计数 | 列出原因（如英文草稿未生成、资源库不可读） | 最终结果：部分成功 · 文字 N 条 · … · 异常/警告 Z 条 |
| 失败 | 失败（红） | 保留失败时百分比（失败条红色） | 计算失败：任务不存在 | 当前运行分类「失败」，未开始「已跳过」，已完成保留 | 成功 0 · 失败 1 · 异常提示 1 条 · 任务 A | `[错误] 任务不存在` 等 | 最终结果：计算失败：任务不存在；上次成功快照仍在右侧详情/顶栏保留 |
| 无任务（全局资源池） | 已完成/部分成功 | 100% | 计算完成 | 文字 已跳过；花字/动画 成功/部分成功 | 计数 · 仅全局资源池 | 如有 | 最终结果：仅更新全局资源池 · 花字 就绪 x/y · 动画 缓存可用 a/b |

#### 14.6.4 视觉语义与主题

| 语义 | 类名 | 颜色变量（双主题） |
|---|---|---|
| 进行中/等待 | `jy-run` / `jy-cat-running` | `--st-run`、`--chip-run-text` |
| 成功/完成 | `jy-ok` / `jy-cat-ok` | `--st-done`、`--chip-done-text` |
| 部分成功/警告 | `jy-warn` / `jy-cat-partial` | `--st-wait`、`--chip-wait-text` |
| 失败/错误 | `jy-err` / `jy-cat-failed` | `--st-fail`、`--chip-fail-text`、`--err-text` |
| 弱化文本/轨道 | `.jy-line` / `.jy-progress` | `--muted`、`--border`、`--chip-bg` |

- 不新增写死色值；进度条高度 6px、圆角 999px；分类 chips 横向 wrap；异常列表 `max-height:72px` 内部滚动；面板整体 `max-height:220px` 内部滚动，不挤压历史列表到不可用。
- 与既有信息分工：顶栏 `#jianyingSyncStatus` 保持**单行摘要**（计算中为「当前状态 · 百分比」，终态为 `computeSummary` 摘要或失败文案）；左下方 `#jyComputePanel` 展示**结构化进度、成功/失败数量、异常提示与最终结果**；右侧 `#jianyingContentDetails`（默认折叠、限高滚动）保留完整快照明细（文字/花字/动画分项）。三者共享同一 `jianyingSyncState`，不重复发请求。
- 无障碍：徽标 `role="status" aria-live="polite"`；进度条 `role="progressbar"` 附带数值文本；按钮 `aria-busy` 反映是否计算中；异常提示用列表项文本（非仅颜色区分）。
- 前端纯逻辑（可 Node 单测，`web/static/jianying_content_sync.mjs`）：`applyRefreshStarted`、`applyJobSnapshot`、`applySyncFailure`、`restoreJobState`、`isJobTerminal`、`getComputePanelView`、`getSyncButtonView`、`JIANYING_JOB_POLL_MS/JIANYING_JOB_TERMINAL_STATUSES/JIANYING_CATEGORY_ORDER` 等；页面只负责请求、轮询 `setTimeout` 与 DOM 渲染。

### 14.7 验证要点

#### 14.7.1 自动化测试（本地夹具，已执行通过）

命令（仓库根）：

```powershell
.\.venv\Scripts\python.exe -m pytest tests/unit/test_jianying_content_sync_service.py tests/unit/test_api_jianying_content_sync.py -q
node --test web/tests/jianying_content_sync.test.mjs
```

覆盖要点：

1. **服务层新增（`TestComputeProgressAndDedupe`，5 项）**：
   - 进度回调事件顺序 `prepare → text → flowers → animations → done`；百分比单调递增（5→40→70→95→100）；三分类 block 含 `key/label/status/success_count/failure_count/issues/summary`；事件与汇总不含本机路径；`build_snapshot` 返回键集合不变（无 `compute` 键）；
   - 进度回调抛异常不影响快照计算；
   - zh/en 指向同一草稿目录只读一次：en 置 `not_present`、仅中文 1 条、`en:draft_dir_duplicate_of_zh` 进入 warnings 与 issues；
   - 花字/动画资源库重复行去重：池大小不膨胀、`flower_library_duplicate_row` / `text_animation_library_duplicate_row` 告警；
   - 花字资源库不可读：分类 `failed`、`success=0/failure=1`、`flower_library_unavailable` 为 error issue、无任务总结果为「仅更新全局资源池…」。
2. **API 层新增（`TestRefreshJobApi`，7 项）**：
   - 门禁：跨源 403、缺 CSRF 403、坏 JSON/非对象/多余字段/非法 `thread_id` 400（不回显输入）；
   - 正常任务：`POST /refresh` 202 → 轮询到 `completed`（`percent=100`、`stage=done`、三分类字段完整、成功/失败总数一致、`completed` 终态含快照）；响应无绝对路径/堆栈/盘符；`latest` 返回最近作业；未知 `job_id` 404；
   - 任务不存在：作业 `failed`、固定 `error={404,"任务不存在"}`、三分类 `skipped`、`failure_count=1`、系统级 error issue、`result_summary="计算失败：任务不存在"`、不泄露路径；
   - 无 `thread_id`：全局资源池作业 `partial`、文字 `skipped`、花字/动画可评估、结果以「仅更新全局资源池」开头；
   - 单飞：同 `thread_id` 第二次 POST 返回同一 `job_id` 且 `already_running=true`；不同 `thread_id` 返回 409；释放后作业正常完成；
   - 无作业时 `latest` 返回 `{"ok":true,"job":null}`；
   - 作业全程不调用任何 `console_service` 工作流写方法（`start_run/resume_run/cancel_run/attach_run/delete_run/prepare_run/qa_recheck_run` 被 monkeypatch 为断言失败）。
3. **前端 Node 单测（18 项，全部通过）**：
   - 按钮初始文案「更新文字/花字/动画」；计算中文案「计算中…」且禁用；重复点击不重复请求；
   - `thread_id` 优先级、`buildSyncPayload` 契约；
   - 旧单次 `/sync` 的 `applySyncResult` 成功/部分成功/无任务摘要/失败保留旧快照/切换任务不覆盖/响应非法归一化全部保留；
   - 作业流程：`applyRefreshStarted` → `applyJobSnapshot` 运行中更新百分比/阶段/分类状态/当前状态；完成写入快照与摘要、面板展示成功/失败数量/异常提示/最终结果；部分成功 → `partial`；失败作业 → `error` 且保留旧快照、面板徽标失败并显示异常；终态切换任务不覆盖并缓存；`restoreJobState` 运行中恢复轮询/终态匹配恢复/不匹配仅面板展示；空闲与请求失败态面板视图；
   - `CONSOLE_API_PATHS` 含 `refreshJianyingContent`/`refreshJianyingContentLatest`/`refreshJianyingContentStatus(jobId)`；
   - 纯逻辑模块无 `EventSource`/`location.reload` 依赖；
   - `monitor.html` 静态契约：按钮位于 `h1` 后、`threadInput` 前且无旧文案；`#jyComputePanel` 位于 `#left` 内、`#history` 后、`#nodes` 前；徽标/进度条/当前状态/分类/计数/异常/结果/提示节点齐全；面板限高滚动、复用主题变量；右侧详情默认隐藏且限高滚动；窄屏规则与顶栏 52px 保持；计算逻辑块不包含 `location.reload`/`EventSource`/`loadHistory(`/`subscribe(`，并调用新作业接口与 `getComputePanelView`/`scheduleJianyingPoll`/`isJobTerminal`/`restoreJobState`。

#### 14.7.2 手工验收要点（待在 7860 服务与真实任务现场执行）

1. 打开 `http://127.0.0.1:7860/`：顶栏按钮显示「更新文字/花字/动画」、位置/尺寸不变；左下方历史列表下出现计算状态面板（空闲态占位紧凑）；深/浅主题均正常。
2. 点击按钮：按钮立即禁用并显示「计算中…」；左下方徽标从「准备中」→「计算中」推进，进度条与阶段/当前状态更新，三分类依次「等待中」→「计算中」→「成功/部分成功/失败」；成功后显示成功/失败数量、异常提示与最终结果；右侧详情展开内容与旧版一致。
3. 连续快速点击/同一任务双开：只发一次启动请求（或接管已有 job）；不同任务同时点击第二个页面出现 409 提示且可重试。
4. 切换 `threadInput` 后等待旧作业终态返回：当前任务详情/摘要不被旧结果覆盖，面板提示未覆盖；重新点击计算新任务正常。
5. 刷新页面：若最近作业运行中则恢复禁用与轮询；若终态且任务一致则恢复面板与详情；若任务不一致则只在面板显示上次结果与提示。
6. 异常路径：输入不存在任务 → 面板失败「任务不存在」且旧详情保留；断网/停服务轮询 → 先显示重试后失败；重启服务后轮询 → 提示状态已丢失可重新点击；临时把花字/动画资源库改坏（测试环境）→ 对应分类失败/部分成功并展示异常提示，另一分类仍正常。
7. 回归：历史刷新/订阅/断开/创建任务/节点图/主题切换不回归；计算前后对草稿目录、spec、`templates/*.json` 做 SHA-256 或修改时间对比无变化；SSE 事件数/游标不变；页面无 reload。
8. 响应式：1440/1280/1024/768 宽度下顶栏无溢出、面板无横向滚动、异常/结果文本换行正常；异常提示超长时内部滚动。
9. 真实缓存样本：选择含「火焰燃烧花字」与已缓存动画的任务，核对花字就绪数、动画缓存可用数、草稿已应用数与实际本机缓存一致。

#### 14.7.3 已知边界

- 真实 Windows 剪映缓存与任务草稿现场未在本次自动化验证中访问；`tests` 使用 `tmp_path` 夹具模拟输出目录、模板、缓存与兼容表。
- 浏览器 7860 的视觉/交互验收、深浅主题截图比对尚待执行。
- 作业表为进程内内存；多 worker 部署、服务重启后进度丢失（已按 404 可重试处理）。
- 缓存未就绪等「失败」计数代表资源本机不可用，不代表服务异常。

### 14.8 文件改动清单（2026-12-21 追加）

| 文件 | 改动类型 | 说明 |
|---|---|---|
| `web/jianying_content_service.py` | 修改 | 新增 `_dedupe_rows/_dedupe_fact_rows`、D1–D13 去重逻辑；新增 `_text_category_block/_flower_category_block/_animation_category_block/build_compute_view`；`build_snapshot(..., progress_cb=None)` 分阶段上报事件；保持快照 DTO 键集合不变 |
| `web/jianying_content_jobs.py` | 新增 | 进程内计算作业表（单飞、同任务接管、保留 20 个、后台线程执行、固定中文错误映射、失败分类状态处理、`reset_jobs` 测试清理） |
| `web/api_console.py` | 修改 | 抽取 `_parse_jianying_thread_id()`；新增 `POST /jianying-content/refresh`、`GET /jianying-content/refresh/latest`、`GET /jianying-content/refresh/{job_id}`；保留旧 `/sync` 路由 |
| `web/static/jianying_content_sync.mjs` | 修改 | 按钮文案与「计算中…」；新增作业状态机/恢复/面板视图函数（`applyRefreshStarted/applyJobSnapshot/restoreJobState/isJobTerminal/getComputePanelView` 等）；兼容旧 `applySyncResult` |
| `web/static/workflow_console.mjs` | 修改 | `CONSOLE_API_PATHS` 增加 `refreshJianyingContent`、`refreshJianyingContentLatest`、`refreshJianyingContentStatus(jobId)`；保留 `syncJianyingContent` |
| `web/monitor.html` | 修改 | 按钮改名；左下方新增 `#jyComputePanel` DOM 与双主题 CSS；新增 `renderJyComputePanel()`、`scheduleJianyingPoll/pollJianyingJob/stopJianyingPoll` 轮询、页面初始化 `latest` 恢复；点击处理改走 `/refresh`；保留右侧详情与旧状态区 |
| `web/tests/jianying_content_sync.test.mjs` | 修改 | 更新按钮/文案/静态契约期望；新增作业进度、面板视图、失败/切换/恢复、API 路径等测试（共 18 项） |
| `tests/unit/test_jianying_content_sync_service.py` | 修改 | 新增 `TestComputeProgressAndDedupe`（5 项）；既有测试保持通过 |
| `tests/unit/test_api_jianying_content_sync.py` | 修改 | 新增 `TestRefreshJobApi`（7 项）与作业表自动清理 fixture；既有 API 测试保持通过 |
| `docs/第17期开发/第17期_WorkflowMonitor更新剪映内容按钮与同步流程_修复方案重构_20261221.md` | 修改 | 元信息/§0.3/R1/§7.3/§8.1/§13 追加修订索引；新增本节 §14 完整方案与实施口径 |

### 14.9 与既有章节的映射与修订说明

- **§0.2 推荐实施方案 / §7.1 请求与状态机 / §7.3 页面接线**：原「单次 `POST /jianying-content/sync`」修订为「`POST /refresh` 启动作业 + `GET /refresh/{job_id}` 轮询 + `GET /refresh/latest` 初始化恢复」；旧 `/sync` 与 `syncJianyingContent` 保留兼容，旧 `applySyncResult` 路径与测试继续有效。
- **§1.1 R1 / §7.3 按钮**：显示文案由「更新剪映内容」改为「更新文字/花字/动画」，加载文案由「同步中…」改为「计算中…」；DOM 位置、元素 ID、`.btn` 样式、顶栏 52px 不变。
- **§7.4 展示承载**：右侧可展开 `#jianyingContentDetails` 继续保留完整快照明细；新增左下方 `#jyComputePanel` 承担进度/当前状态/成功失败数量/异常提示/最终结果的结构化展示，两者不重复请求。
- **§5/§6 读取与安全**：仍复用任务上下文读取链与只读/脱敏约束；新增作业线程异常映射为固定文案，不泄露原始异常；作业只读调用 `build_snapshot`，不新增任何写路径。
- **WFS-04 语义提示**：按钮改名后仍需避免「已写入/已应用到剪映」等误导文案；`title`、面板文案与 `result_summary` 均使用「计算/只读/缓存可用/就绪」口径，明确不改草稿、不触发工作流。
- **§8 测试方案**：原测试项已合并进当前两大测试文件并扩展作业流程与面板断言；§14.7 为最终执行口径。
