# `storyline_search_web_topic` 登录态强制预检闸门：设计与修复执行计划

> 文档类型：问题复核、设计方案与分阶段修复计划  
> 日期：2026-12-09  
> 目标节点：`storyline_search_web_topic`  
> 原始分析文档：`console-83949eda62d3_web_topic_login_gate_failed_analysis.md`  
> 项目复核基线：`wayyet/auto-video-editor`，`main`，提交 `f7bde0d26815b4a4f6fca968877ad77dd2e3bdf8`  
> 核心要求：**每次 LangGraph 执行进入 `storyline_search_web_topic` 节点时，只要网页话题引擎配置为 `mediacrawler`，必须先检查当前有效平台链中的每个平台均处于登录正常状态；全部通过后才允许执行节点业务逻辑、读取并返回缓存结果或发起检索。任一平台未登录、检查异常或共享浏览器会话失效，都必须阻断本次节点执行。**

---

## 0. 修复目标与不可妥协的验收条件

### 0.1 最终行为

以生产启动脚本当前配置为例，实际平台链为：

```text
xhs → dy → ks → bili
```

每次节点被执行时，必须依次检查：

1. 小红书（`xhs`）已登录；
2. 抖音（`dy`）已登录；
3. 快手（`ks`）已登录；
4. B 站（`bili`）已登录。

只有四个平台都得到当前运行时产生的 `LOGGED_IN` 结果，才能继续。

平台链不是永久硬编码为四个平台，而是读取运行时的有效配置链：

```python
platform_chain = (STORYLINE_WEB_TOPIC_MC_PLATFORM, *STORYLINE_WEB_TOPIC_MC_FALLBACK_PLATFORMS)
```

因此，未来在完成平台准入、适配器支持和真机验收后，新增微博、知乎等平台时，也会自动纳入同一强制检查流程。**不得把“上游支持某平台”直接等同于“该平台已获准进入生产链”。**

### 0.2 必须满足的硬性规则

| 编号 | 验收规则 | 不满足时的行为 |
|---|---|---|
| G-01 | 每次进入 `storyline_search_web_topic`，都重新执行本次运行的登录预检 | 不允许复用上一次任务的登录结果 |
| G-02 | `mediacrawler` 有效平台链中的每个平台都必须检查，不只检查首选平台 | 任一平台未通过，整个节点阻断 |
| G-03 | 检查必须发生在缓存读取/缓存返回之前 | 缓存命中也必须先完成全部平台登录检查 |
| G-04 | `LOGGED_IN` 才是通过状态 | Cookie 存在、浏览器窗口打开、CDP 连通均不能替代登录态证明 |
| G-05 | `NOT_LOGGED_IN` 才进入该平台交互登录/扫码流程 | 扫码后必须重新验证；复验未通过则阻断 |
| G-06 | `CHECK_ERROR` 不得误判为未登录，也不得弹出无意义二维码 | 标记为检查/运行时故障并阻断 |
| G-07 | 浏览器、Context、CDP 或共享会话中途关闭时，按 `failure_scope=session` 处理 | 立即终止平台检查循环，不再把后续平台标为独立账号掉线 |
| G-08 | 登录闸门失败时，不执行任何 MC 搜索，也不回退 Bing | 返回 `LOGIN_GATE_FAILED` 或兼容的节点失败结果 |
| G-09 | 预检与实际检索使用同一个受锁保护的浏览器会话 | 不在预检与检索之间释放锁或另起无关联浏览器 |
| G-10 | 生产环境不能关闭登录闸门 | `STORYLINE_WEB_TOPIC_MC_LOGIN_GATE=false` 必须被启动校验拒绝或强制 fail-closed |
| G-11 | 每次预检产生新的时间戳、会话 ID 和逐平台结果 | 任何历史 `login_preflight` 均不得作为本次通过依据 |
| G-12 | 预检失败的产物不可被下一次运行当作成功缓存 | 下一次节点执行必须重新打开会话并重新检查 |

### 0.3 适用边界

- 当引擎为 `mediacrawler` 时，执行上述全链登录检查。
- 当引擎明确切换为 `bing_html` 等非 MediaCrawler 引擎时，不需要检查小红书、抖音等平台的账号登录态；该路径不调用 MediaCrawler 平台链。
- 本计划按用户要求采用严格解释：**即使节点最终会命中缓存，或检索词为空、功能开关导致节点软跳过，只要 LangGraph 已调度该节点且当前引擎为 `mediacrawler`，仍先完成登录态预检，再决定后续是否走缓存或软跳过。**这样不会出现“节点被执行但跳过登录检查”的例外。
- 如果节点根本没有被 LangGraph 调度（例如上游图路由没有走到该节点），本节点无法执行预检；验收范围是每一次实际 dispatch 到该节点的运行。

---

## 1. 复核范围与依据

### 1.1 原始分析文档中提供的证据

原始文档记录了 `console-83949eda62d3` 任务的下列证据，本计划保留这些事实作为本次故障基线：

| 证据 | 原文记录 | 本计划采用的结论 |
|---|---|---|
| 小红书预检 | `CHECK_ERROR`，约 `62234 ms`，异常为 `TargetClosedError`，`login_attempted=false` | 小红书探测流程已经启动，但在页面/目标操作期间被中断；不能归类为已确认未登录 |
| 抖音、快手、B 站预检 | `CHECK_ERROR`，耗时 `0 ms`，`RuntimeError` | 共享会话健康状态已经失效，后续平台探测直接短路 |
| 浏览器启动 | `launch_count=1`、`startup_error=false`、`browser_pid=6020`、CDP 端口 `9222` | 可以确认浏览器曾成功启动，不能据此证明故障发生时仍然健康 |
| 闸门预算 | 单平台 `750 s`、整链 `3000 s` | 小红书约 62 秒失败，不是所述闸门预算耗尽 |
| 平台链 | `xhs → dy → ks → bili` | 与附件记录的生产平台链一致 |
| xhs Cookie | 有 `web_session`、`id_token` 等登录痕迹，最后写入时间为 12-07 | 仅说明 profile 中存在历史 Cookie 痕迹，不足以证明故障发生时认证仍有效 |
| B 站 Cookie | `SESSDATA` 写入时间为 12-09 16:07:44 | 写入时间晚于附件记录的本次故障阶段，不能用来证明故障发生时已经登录 |
| 浏览历史 | 12-09 未发现 xhs 成功导航记录 | 支持 xhs 导航未能成功完成的判断，但单独不足以证明具体是谁关闭了浏览器 |
| 崩溃迹象 | 未见 Edge Application 事件、Crashpad dump，`exit_type=Normal` | 降低常规浏览器崩溃的可能性，但不能排除人工关闭、外部进程终止或未留下 dump 的异常退出 |
| 英文线 01B | ReachMCP 成功 | 说明本次可见故障集中于 MediaCrawler 共享浏览器路径，不代表所有网络路径都正常 |

### 1.2 对当前 `main` 分支的代码复核

本计划复核了以下代码和测试，基线为提交 `f7bde0d26815b4a4f6fca968877ad77dd2e3bdf8`：

| 文件 | 重点复核内容 | 发现 |
|---|---|---|
| [`nodes/storyline/node_search_web_topic.py`](https://github.com/wayyet/auto-video-editor/blob/f7bde0d26815b4a4f6fca968877ad77dd2e3bdf8/nodes/storyline/node_search_web_topic.py) | 节点入口、软跳过、缓存读取、能力层调用顺序 | 缓存命中分支位于 `cap_topic()` 调用之前，因而会绕过能力层内部的登录闸门 |
| [`storyline_capabilities/search_web_topic.py`](https://github.com/wayyet/auto-video-editor/blob/f7bde0d26815b4a4f6fca968877ad77dd2e3bdf8/storyline_capabilities/search_web_topic.py) | `login_gate_enabled`、平台链循环、失败处理、Bing 回退 | 能力层在实际进入 MC 路径时逐平台检查；闸门失败会阻断 MC 搜索和 Bing 回退，但它无法覆盖节点在调用能力层前的缓存返回 |
| [`storyline_capabilities/mediacrawler_client.py`](https://github.com/wayyet/auto-video-editor/blob/f7bde0d26815b4a4f6fca968877ad77dd2e3bdf8/storyline_capabilities/mediacrawler_client.py) | `MCWebTopicSession.verify_login()`、`_command()`、会话启动/关闭、诊断信息 | 会话命令异常可被归为一般 runtime/login-check 错误；现有诊断不总能将运行中途的共享会话失效识别为 session 级故障 |
| [`config.py`](https://github.com/wayyet/auto-video-editor/blob/f7bde0d26815b4a4f6fca968877ad77dd2e3bdf8/config.py) | 平台白名单、实际平台链、登录闸门配置 | 白名单为 `xhs/dy/ks/bili`；默认主平台 `xhs`、默认 fallback 为 `dy`；登录闸门可由环境变量关闭，且注释明确记录 cache hit 不预检 |
| [`start_production.ps1`](https://github.com/wayyet/auto-video-editor/blob/f7bde0d26815b4a4f6fca968877ad77dd2e3bdf8/start_production.ps1) | 生产启动时注入平台链 | 当前脚本在未显式设置时将 fallback 注入为 `dy,ks,bili`，与主平台 `xhs` 组合后形成四平台链 |
| [`tests/unit/test_storyline_search_web_topic_mc.py`](https://github.com/wayyet/auto-video-editor/blob/f7bde0d26815b4a4f6fca968877ad77dd2e3bdf8/tests/unit/test_storyline_search_web_topic_mc.py) | 登录闸门、共享会话、失败分类 | 已覆盖能力层逐平台检查、闸门失败 fail-closed、单浏览器复用和部分共享会话分类；尚未覆盖“节点缓存命中仍先预检”及运行中 `TargetClosedError` 的完整分类链 |
| [`tests/unit/nodes/test_node_search_web_topic.py`](https://github.com/wayyet/auto-video-editor/blob/f7bde0d26815b4a4f6fca968877ad77dd2e3bdf8/tests/unit/nodes/test_node_search_web_topic.py) | 节点缓存命中、节点级错误映射 | 当前测试将 `cache_hit` 设计为不再调用能力层；这正是必须改变的行为契约 |

> 注：代码复核基于上述 GitHub `main` 快照。附件中记录的本机日志、浏览器 profile、Cookie 数据和截图没有在本次环境重新读取；对它们的描述属于“原始文档提供的证据”，而非本计划重新采集的现场数据。

---

## 2. 原分析文档的完整性、一致性与正确性审查

### 2.1 正确且应保留的分析

1. `TargetClosedError` 与 `NOT_LOGGED_IN` 是不同语义。前者属于页面/浏览器/会话操作异常，不能直接触发扫码，也不能作为账号掉线证据。
2. 后续平台在共享会话失效后以 `0 ms` 返回，支持“共享会话问题被放大成多平台失败提示”的判断。
3. 只有明确的 `NOT_LOGGED_IN` 才应进入交互登录；`CHECK_ERROR` 应 fail-closed，不应误导用户反复扫码。
4. 登录闸门失败时不执行平台链搜索，也不回退 Bing，避免通过另一条搜索通道绕过登录前置条件。
5. `browser_session.closed=true` 若来自 `finally` 关闭后的最终快照，只能证明落盘时会话已关闭，不能证明故障发生瞬间会话已经关闭。
6. `migration.cookies=0` 是旧迁移快照，不能当作实时 Cookie 数量；故障后写入的 B 站 Cookie 也不能倒推故障时的登录状态。
7. 原文建议补充 stderr、退出码、浏览器生命周期和会话阶段，是正确的可观测性改进方向。
8. 用 `curl -I --max-time 10 https://www.xiaohongshu.com` 对直连网络进行独立验证具有价值，但它只能验证目标站点的 HTTP 可达性，不能证明 Playwright 页面导航、登录态或平台接口正常。

### 2.2 必须修正的表述与推断

| 优先级 | 原文问题 | 为什么不严谨 | 修正后的结论 |
|---|---|---|---|
| P0 | 一句话结论称“共享浏览器会话在登录检查真正开始之前就中断” | xhs 已运行约 62.2 秒并返回 `TargetClosedError`，说明该平台探测流程已经启动；只是导航/页面目标操作没有完成 | 应表述为“共享会话在 xhs 探测过程中失效；后续 dy/ks/bili 因会话不健康而短路” |
| P1 | 将“账号未登录 / Cookie 失效”写为绝对排除 | Cookie 存在不等于 Cookie 尚未过期、未被服务端撤销或当前账号仍有访问权限 | 只能确认本次日志没有给出 `NOT_LOGGED_IN` 结果；账号实际登录态需要用平台探针重新确认 |
| P1 | 将人工关窗/外部进程清理排为高概率根因 | `TargetClosedError` 只能说明 Playwright 目标关闭，无法区分人工关闭、浏览器退出、上下文关闭、远程桌面影响或外部进程终止 | 保留为待验证假设；修复前增加 PID、进程退出码、CDP 状态、页面/Context 生命周期证据 |
| P1 | 认为后续 0 ms 错误只是 UI 分类问题 | 当前代码的 `_is_shared_session_failure()` 只识别部分配置/启动错误码；运行中会话断开若只落为一般 `LOGIN_CHECK_FAILED`，就不能被正确归为 session 级故障 | 必须同时修复适配器错误结构、会话健康判定和能力层中止循环逻辑 |
| P0 | 原文没有识别节点缓存对登录闸门的绕过 | 当前 `node_search_web_topic.py` 在缓存读取成功时直接返回，不会调用含登录闸门的 `cap_topic()`；已有成功缓存可让本轮完全不检查平台账号 | 登录预检必须前移至节点入口，并且在任何 cache lookup/cache return 之前执行 |
| P0 | 原文没有识别生产配置可关闭闸门 | `config.py` 允许 `STORYLINE_WEB_TOPIC_MC_LOGIN_GATE=0/false/off/no`；一旦关闭，能力层不执行登录检查 | 生产 `mediacrawler` 路径必须强制启用；显式关闭应启动失败或运行 fail-closed |
| P1 | 原文未要求共享会话失败后立即停止平台循环 | 当前能力层可能把同一个已经失效的会话错误重复记录到后续平台，产生多条假象似的平台独立失败 | 第一次确认 session 级故障后立即停止，不继续执行剩余平台探测 |
| P1 | 原文未区分“平台账号失败”和“会话健康失败”的恢复方式 | 两者恢复步骤不同；账号未登录应扫码，会话失效则应恢复浏览器/进程/锁 | 统一结果结构中必须包含 `failure_scope=platform|session|configuration` |
| P2 | 将 `curl` 可达性测试可能误读成完整登录链路测试 | curl 不经过 Playwright 页面、浏览器 profile、CDP、Cookie 和页面脚本 | 将其限定为网络辅助诊断，不作为登录通过条件 |

### 2.3 当前实现中的关键行为缺口

#### 缺口 A：缓存命中绕过预检（最高优先级）

当前节点主流程大致为：

```text
storyline_search_web_topic_node
  ├─ 检查功能开关 / 检索词
  ├─ 计算 query_hash / request_hash
  ├─ 读取可复用缓存
  │    └─ cache_hit → 直接写产物并 return
  └─ cache miss
       └─ cap_topic(...)
            └─ MediaCrawler 登录闸门
                 └─ 逐平台检查登录态
```

因此，能力层即使实现了完整的四平台预检，也无法覆盖节点缓存提前返回的路径。当前配置注释明确写有“cache hit 不触 MC，不预检”，与本次硬性要求直接冲突。

**修复要求：登录预检必须位于缓存查找之前；缓存只能复用检索数据，不得复用登录态。**

#### 缺口 B：闸门可被环境变量关闭

当前 `config.py` 将 `STORYLINE_WEB_TOPIC_MC_LOGIN_GATE` 解析为布尔值，关闭值会使能力层跳过 `verify_login()`。这对于本次要求不再可接受。

**修复要求：生产环境引擎为 `mediacrawler` 时，登录闸门不可关闭。**测试应通过注入 fake session / fake verifier 模拟登录状态，不应通过关闭闸门绕过测试。

#### 缺口 C：运行中会话失效分类不完整

当前 `MCWebTopicSession._command()` 在发送失败、等待结果超时、子进程退出或 stdout 关闭时，会将错误保存到 `_startup_error` 一类状态；`verify_login()` 在命令错误时可返回 `CHECK_ERROR`，并可能使用通用 `LOGIN_CHECK_FAILED`。但能力层 `_is_shared_session_failure()` 当前主要识别配置类错误和少数启动错误码，没有完整识别“浏览器已经启动、登录检查过程中途关闭”的状态。

**修复要求：会话健康必须成为结构化协议字段，不能只靠异常字符串推断。**`TargetClosedError` 可作为诊断证据，但只有当其伴随 browser/context/CDP/session 不可用时，才归类为共享会话故障。

#### 缺口 D：会话已失效仍继续探测后续平台

若 xhs 检查过程中浏览器会话已经失效，继续调用 dy/ks/bili 的 `verify_login()` 只会重复得到 0 ms runtime 错误，并将一个共享故障显示成多个平台故障。

**修复要求：**首次确认 `failure_scope=session` 后立即停止整个平台预检循环；只生成一份会话级根因记录，后续平台标记为 `not_checked_due_to_session_failure`，不得标为账号未登录。

---

## 3. 优先级、影响范围与推荐方案

| 优先级 | 问题 | 影响范围 | 推荐方案 | 验收条件 |
|---|---|---|---|---|
| **P0** | 节点缓存命中绕过登录预检 | 所有同线程、同 query、同 request hash 的缓存路径；可能在账号已掉线时仍返回旧数据 | 将强制预检放到节点入口，且置于功能跳过、缓存读取和缓存返回之前 | 每次节点执行都有本次 `login_preflight.run_id`；缓存命中也能证明所有平台均重新检查 |
| **P0** | 生产可关闭登录闸门 | 环境变量误配、脚本覆盖或配置回滚均可能绕过登录要求 | 生产 `mediacrawler` 强制 gate；`false` 配置直接 fail-fast，或由运行时守卫 fail-closed | 自动化测试证明关闭设置无法启动 MC 生产任务，且 `search_notes` 调用次数为 0 |
| **P0** | 预检必须覆盖完整有效平台链 | xhs 通过但 dy/ks/bili 登录失效时仍可能继续进入节点 | 根据运行时最终平台链逐平台检查；不硬编码四个平台，不遗漏链成员 | 当前生产链 `xhs,dy,ks,bili` 每个平台均有一次本轮 `LOGGED_IN` 证据 |
| **P1** | `TargetClosedError` / CDP 断开未充分归类为 session 故障 | 一个浏览器问题被错误显示成账号问题，恢复指导错误 | 适配器与 MC 子进程协议增加会话健康字段和稳定 failure code | 注入目标关闭/子进程退出/断连时得到 `failure_scope=session` |
| **P1** | session 故障后还继续循环检查平台 | 生成多条 0 ms 假故障；浪费预算并误导操作者 | session 级失败立即 break；剩余平台记录为未检查 | xhs 会话故障时 dy/ks/bili verifier 调用次数为 0 |
| **P1** | 预检、缓存和检索之间会话所有权不清晰 | 若拆成两个独立浏览器会话，可能产生重复窗口、Profile 竞争或状态变化窗口 | 引入一次性 `MCWebTopicRunContext`，将锁、会话、全链预检、缓存决策、搜索绑定到同一上下文 | 一次节点调用最多启动一个 MC 浏览器会话，预检与搜索 `session_id` 相同 |
| **P1** | 诊断缺少中途关闭的直接证据 | 无法区分人工关窗、浏览器退出、CDP 断开或进程树退出 | 保留 `stderr_tail`、退出码、PID、ready/closed 时间、最后阶段、CDP 状态和锁信息 | 失败产物可追溯到具体 session 阶段，并且所有敏感凭据已脱敏 |
| **P2** | Cookie 迁移快照字段命名容易误导 | 操作者可能误把旧快照当实时登录检查 | `migration.cookies` 改名为 `migration_snapshot.cookies_count`，旧字段读取兼容 | UI 明确标注快照时间；登录状态只显示本轮 probe 结果 |
| **P2** | 生产平台链一次开启过多可能放大诊断噪音 | 平台联调阶段较难定位单个平台问题 | 允许在隔离验收阶段临时缩短链；生产链仍需全链检查，不能因此删掉用户要求的平台 | 临时配置不进入生产默认值，验收后恢复全链 |

---

## 4. 目标架构与执行顺序

### 4.1 节点级强制流程

目标流程如下：

```text
LangGraph dispatch: storyline_search_web_topic
  │
  ├─ 1. 读取当前运行配置并解析有效平台链
  │      xhs → dy → ks → bili
  │
  ├─ 2. 创建本轮 MCWebTopicRunContext
  │      ├─ 获取 MediaCrawler session lock
  │      ├─ 获取 CDP/profile lock
  │      ├─ 启动专用浏览器 / session 子进程
  │      └─ 等待 session ready + CDP health check
  │
  ├─ 3. 对有效平台链逐个平台执行登录检查
  │      ├─ LOGGED_IN      → 该平台通过
  │      ├─ NOT_LOGGED_IN  → 打开可见交互登录窗口
  │      │                    → 用户扫码/登录
  │      │                    → 再次探测
  │      │                    → 只有 LOGGED_IN 才通过
  │      ├─ CHECK_ERROR    → 不弹码，整体阻断
  │      └─ session lost   → 立即停止，不再检查后续平台
  │
  ├─ 4. 汇总 login_preflight
  │      └─ 所有有效平台均为 LOGGED_IN 才 verdict=pass
  │
  ├─ 5. 登录全部通过后，才进入节点后续逻辑
  │      ├─ 判断节点是否需要软跳过
  │      ├─ 读取/验证 request cache
  │      │    └─ cache hit → 返回缓存检索数据 + 本轮新登录检查记录
  │      └─ cache miss → 使用同一个 MC session 执行检索
  │
  └─ 6. 关闭会话、释放锁、写入最终诊断
```

**禁止出现以下顺序：**

```text
cache lookup → cache_hit return → 不检查登录态
```

### 4.2 推荐的会话上下文抽象

不要在节点入口调用一次独立预检函数、关闭浏览器后，再让能力层重新启动另一套浏览器做检索。这会造成重复启动、状态变化窗口和 Profile 争用。

推荐在 `storyline_capabilities/mediacrawler_client.py` 或相邻能力模块内提供统一的运行上下文，例如：

```python
class MCWebTopicRunContext:
    """一次节点执行内唯一的 MC 浏览器会话与锁所有权。"""

    def open(self) -> None: ...

    def check_session_health(self) -> SessionHealth: ...

    def verify_platform_login(self, platform: str, *, interactive: bool) -> LoginProbeResult: ...

    def verify_platform_chain(self, platform_chain: tuple[str, ...]) -> LoginPreflightResult: ...

    def search_notes(self, *, query: str, platform: str, max_results: int, timeout_seconds: int): ...

    def close(self) -> None: ...
```

以上为接口设计示意，不要求照抄类名；必须落实的架构约束是：

- 一次节点执行只创建一个 MC run context；
- run context 持有 `session_lock` 和 `cdp_lock`，直到本次节点结束；
- 全平台预检和 cache miss 后的检索使用同一 `session_id`、同一浏览器和同一 Profile；
- cache hit 不执行检索，但仍在该 context 下完成本轮登录检查；
- 节点退出、异常和取消时都在 `finally` 中清理子进程树、浏览器资源和锁；
- 任何会话断连都必须先将 context 标记为不可用，禁止继续发送平台命令。

### 4.3 节点函数的推荐顺序

`nodes/storyline/node_search_web_topic.py` 应调整为以下逻辑顺序：

1. 读取引擎类型；
2. 若引擎是 `mediacrawler`，解析有效平台链；
3. 创建本轮运行上下文并完成全链登录预检；
4. 若预检未通过，写入新的 `LOGIN_GATE_FAILED` 诊断产物、状态标签和 `error_log`，然后返回；
5. 只有预检通过后，才执行功能开关/检索词软跳过判断；
6. 计算/校验缓存键并尝试读取缓存；
7. 缓存命中时，使用本轮 fresh preflight 元数据更新缓存产物后返回；
8. 缓存未命中时，在同一运行上下文内发起 MediaCrawler 检索；
9. 对检索失败进行既有平台回退策略处理；但 session 级故障不得继续尝试后续平台或 Bing；
10. 统一清理运行上下文。

对于非 `mediacrawler` 引擎，保留现有非 MC 分支的缓存/检索逻辑。

### 4.4 平台登录状态机

每个平台都必须输出以下三态之一：

| 状态 | 含义 | 是否可以继续 |
|---|---|---|
| `LOGGED_IN` | 平台专用探针取得明确的已登录证据 | 可以；继续检查下一个平台 |
| `NOT_LOGGED_IN` | 平台专用探针明确确认未登录 | 不可以；触发交互登录并重新验证 |
| `CHECK_ERROR` | 网络、页面导航、接口、协议、超时、浏览器或运行时错误，无法确认登录态 | 不可以；不弹码，阻断本轮 |

交互流程：

```text
probe(platform)
  ├─ LOGGED_IN → pass
  ├─ NOT_LOGGED_IN
  │    └─ interactive_login(platform)
  │         └─ post_login_probe(platform)
  │              ├─ LOGGED_IN → pass
  │              └─ NOT_LOGGED_IN / CHECK_ERROR → fail closed
  └─ CHECK_ERROR → fail closed; no QR
```

额外规则：

- Cookie 存在只是辅助诊断，不是 `LOGGED_IN` 的判定依据。
- 必须由该平台的探针使用当前浏览器上下文完成登录态验证；不能拿小红书的 Cookie 判断抖音登录，也不能用 B 站登录态代表其他平台。
- 扫码事件必须有 `login_waiting`、`login_finished` 等可观测事件；不要把二维码图像内容、Cookie 或 Token 写入普通日志。
- 用户完成扫码后必须重新探测；不能因为扫码窗口关闭或出现 Cookie 就直接判定成功。
- 若任何阶段出现 session lost，优先按会话故障处理，不得继续把问题归为平台认证失败。

### 4.5 错误分类与中止规则

顶层错误码可保持兼容，但诊断结构应明确作用范围：

```json
{
  "error_code": "LOGIN_GATE_FAILED",
  "diagnostics": {
    "login_preflight": {
      "verdict": "failed",
      "failure_scope": "session",
      "session": {
        "state": "lost",
        "failure_code": "BROWSER_TARGET_CLOSED",
        "phase": "verify_login:xhs"
      },
      "results": [
        {
          "platform": "xhs",
          "state": "CHECK_ERROR",
          "failure_scope": "session",
          "failure_code": "BROWSER_TARGET_CLOSED",
          "login_attempted": false
        },
        {
          "platform": "dy",
          "state": "NOT_CHECKED",
          "reason": "session_unavailable"
        }
      ]
    }
  }
}
```

字段示例只描述目标 schema。实际实现应遵循项目已有的结构化错误格式，并保持旧产物读取兼容。

建议错误码：

| `failure_scope` | 推荐 `failure_code` | 含义 | 处理 |
|---|---|---|---|
| `platform` | `AUTH_REQUIRED` | 某平台明确未登录，交互登录后仍未通过 | 阻断整条链；用户重新登录后重跑 |
| `platform` | `LOGIN_PROBE_REJECTED` | 平台探针明确拒绝当前会话但不属于共享浏览器关闭 | 阻断；保留平台诊断 |
| `session` | `BROWSER_TARGET_CLOSED` | Playwright 目标关闭，且确认对应页面/Context/Browser 不可用 | 立即终止全链 |
| `session` | `CDP_DISCONNECTED` | CDP WebSocket/端口连接中断 | 立即终止全链 |
| `session` | `SESSION_PROCESS_EXITED` | `web_topic_session.py` 子进程意外退出 | 立即终止全链 |
| `session` | `SESSION_HEALTH_CHECK_FAILED` | ready 后健康探测失败 | 立即终止全链 |
| `configuration` | `ROOT_NOT_FOUND` / `LOGIN_SCRIPT_MISSING` / `SESSION_SCRIPT_MISSING` | MC 安装路径或脚本配置错误 | 不弹码，阻断 |
| `lock` | `SESSION_LOCK_BUSY` / `CDP_LOCK_BUSY` | 另一个任务持有会话/浏览器锁 | 不开第二个浏览器，不弹码，阻断或等待受控排队 |
| `timeout` | `LOGIN_CHECK_TIMEOUT` / `GATE_BUDGET_EXHAUSTED` | 单平台或整链预算耗尽 | 不推断未登录，不弹码，阻断 |
| `runtime` | `LOGIN_CHECK_FAILED` / `PROTOCOL_INVALID` | 非会话级的探测执行/协议异常 | 不弹码，阻断并留痕 |

规则：

- 首次出现 `failure_scope=session` 后立即停止平台循环。
- 对尚未执行的后续平台写入 `NOT_CHECKED`，而不是 `CHECK_ERROR` 或 `NOT_LOGGED_IN`。
- `LOGIN_GATE_FAILED` 不允许进入 MC 搜索和 Bing fallback。
- 全链登录预检通过后，若检索阶段发生平台级业务错误且 session 仍健康，可按现有策略继续平台回退。
- 全链登录预检通过后，若检索阶段发生 session 级故障，立即终止，不再尝试下一个 MC 平台，也不回退 Bing，以免把共享浏览器失效伪装成可正常回退的普通平台故障。

---

## 5. 具体代码修复范围

### 5.1 `nodes/storyline/node_search_web_topic.py`

**必须修改：**

1. 把 MC run context / `login_preflight` 放在任何 `_skip()`、`_load_reusable_cache()` 和缓存 return 之前。
2. 缓存命中时仍应写入本次运行的登录检查信息，至少包括：
   - `run_id`；
   - `checked_at`（UTC ISO 8601）；
   - `platform_chain`；
   - 每个平台的 `state`、`failure_scope`、`failure_code`、`elapsed_ms`；
   - `session_id`（不包含敏感令牌）；
   - `verdict`。
3. 不得复用缓存中上次任务的 `login_preflight` 作为本轮凭据。
4. 新一轮预检失败时，不能返回此前成功缓存；应返回本轮 `LOGIN_GATE_FAILED`。
5. 保留原有 `query_hash`、`request_hash`、`status`、fallback tags 和旧产物兼容规则。
6. `STORYLINE_ENABLE_WEB_TOPIC=false` 或 query 空的软跳过判断，应移到 MC 登录预检之后，满足本次“每次节点执行先验证”的严格要求。
7. 对非 MC 引擎，保持原有节点行为，不应无故启动 MediaCrawler 浏览器。

**需要修改的注释：**

- 删除或改写“cache hit 不触 MC，不预检”的旧注释。
- 明确“检索缓存可复用，但登录态每次运行重新检查”。
- 明确“节点每次被调度时执行 MC 登录态预检，预检通过后才允许 cache-hit return”。

### 5.2 `storyline_capabilities/search_web_topic.py`

**必须修改：**

1. 把能力层现有全链预检逻辑抽取为可由节点入口调用的公共运行上下文/服务接口。
2. 能力层不得在节点已完成预检后无意中再启动第二个浏览器实例。
3. `cap_topic()` 应支持复用节点传入的当前 run context，或者由统一 run context 直接提供搜索操作。
4. 如果出于兼容需要保留独立调用路径，独立调用本身也必须执行同样的全链预检；不得出现绕过入口。
5. 扩展 `_is_shared_session_failure()`：优先使用结构化字段和健康探测结果；不得只匹配有限的启动错误码。
6. session 级故障发生时，立即停止 `for gate_platform in platform_chain` 循环。
7. `login_preflight.failure_scope`、`session`、`results[]` 应清楚区分“已检查失败”与“因 session 失效未检查”。
8. session 级错误不得继续走 Bing 回退；普通平台级检索失败仍保留原平台回退矩阵。
9. 预检失败诊断保留 `stderr_tail`，并且字段经过脱敏、限长处理；避免只保存异常类名而丢失关键错误上下文。

### 5.3 `storyline_capabilities/mediacrawler_client.py`

**必须修改：**

1. 为 `MCWebTopicSession` 添加运行时健康状态，至少区分：
   - MC session 子进程是否存活；
   - session IPC 是否正常；
   - CDP 是否仍连接；
   - Browser / Context 是否仍可用；
   - 当前是否处于 closing / closed 状态。
2. `summary()` 或独立 `health()` 返回稳定结构，不把 `finally` 之后的 `closed=true` 误当作故障瞬间状态。
3. `_command()` 发生 pipe EOF、fatal 消息、进程退出、CDP 断连等情况时，将 session 标记为不可用，并将结构化错误传给调用层。
4. 不要只将所有中途错误统一转成 `NETWORK_ERROR`；保留 `failure_scope`、`failure_code`、`phase` 和进程信息。
5. `verify_login()` 在进入每个平台探测前、探测后都执行 session health check；失效则返回 session 级错误。
6. `search_notes()` 在真正发起 MC 搜索前再做一次健康检查；检索期间若会话死亡，不能继续复用当前 session。
7. `close()` 必须确保仅清理本次 MC session 创建/拥有的子进程和 Profile 资源；不能按进程名误杀用户日常 Edge。
8. 进程树终止后验证相关子进程已退出，锁被释放；若清理失败需记录 `cleanup_failed`，不能假定成功。

### 5.4 MediaCrawler 本地副本：`check_login.py` / `web_topic_session.py`

项目主仓库依赖本地 MediaCrawler 安装副本，属于外部运行依赖。修复前必须核对其固定版本与项目适配器协议，不能假设主仓库文件已覆盖本地副本。

需要检查：

1. `check_login.py` 是否按协议返回 `LOGGED_IN / NOT_LOGGED_IN / CHECK_ERROR`，并确保只在明确未登录时启动交互登录。
2. `interactive_login()` 完成后是否执行独立的 post-login probe；不能只依据扫码窗口关闭或 Cookie 写入认定成功。
3. 页面/Context/Browser 关闭时是否输出结构化 session 错误，而不是只输出普通异常字符串。
4. `web_topic_session.py` 是否能报告浏览器启动时间、ready 时间、Browser PID、CDP 端口/连接状态、退出码和关闭原因。
5. `TargetClosedError` 的上下文：页面关闭、Context 关闭、Browser 关闭还是 session 子进程退出；按实际范围返回 `failure_scope`。
6. stdout 使用 NDJSON 协议；诊断信息走 stderr 或专门字段，不能把非 JSON 日志混入协议终态。
7. 继续执行 Cookie/Token 脱敏，不将完整登录凭据放入诊断文件或 Web API。
8. 固定上游 revision、`MC_LOGIN_PROTOCOL_VERSION`、`MC_WEB_TOPIC_PROTOCOL_VERSION` 必须保持兼容；升级任一端时要有协议测试。

### 5.5 `config.py` 与 `start_production.ps1`

**必须修改：**

1. `STORYLINE_WEB_TOPIC_MC_LOGIN_GATE` 对生产 `mediacrawler` 路径变为强制项。
2. 环境变量明确设置 `false/0/off/no` 时，启动校验直接报错，不得静默跳过。
3. `start_production.ps1` 启动日志打印脱敏后的有效平台链和登录闸门状态。
4. 生产环境必须明确确认：

```text
engine = mediacrawler
gate = enabled (mandatory)
platform_chain = xhs → dy → ks → bili
headless = false (interactive login required)
```

5. 平台链继续由实际配置生成，不在节点代码中硬编码四个平台。
6. 新增平台前继续执行白名单、上游源码核查、字段映射、测试 fixture、真机登录与检索冒烟准入流程。

### 5.6 UI / 监控事件

需要让操作员明确知道当前检查的是哪个平台，以及失败是账号还是会话问题：

- `login_preflight_started`：本轮预检开始，附 `run_id` 和平台链；
- `login_platform_check_started`：开始检查某个平台；
- `login_waiting`：该平台需要扫码；
- `login_finished`：交互登录阶段结束，仍需等待复验结论；
- `login_platform_verified`：该平台已确认 `LOGGED_IN`；
- `login_preflight_passed`：全部平台通过；
- `login_preflight_failed`：本轮预检失败，携带 `failure_scope` 和稳定错误码；
- `browser_session_lost`：共享会话中途失效。

页面提示建议：

| 类型 | 展示文案示例 |
|---|---|
| 平台未登录 | `抖音（dy）未登录，请在弹出的窗口完成扫码；扫码后系统会自动复验。` |
| 检查异常 | `小红书（xhs）登录状态无法确认，当前不是已确认的账号掉线；请检查浏览器/网络/页面后重试。` |
| 会话失效 | `MediaCrawler 浏览器会话已中断，本轮后续平台检查已停止；请恢复浏览器会话后重试。` |
| 全部通过 | `登录预检通过：xhs、dy、ks、bili 均已确认登录，开始执行节点。` |
| 闸门配置被关闭 | `生产 MediaCrawler 模式不允许关闭登录预检闸门，工作流已阻断。` |

UI 不应将一个 session 级失败展示为“四个平台都登录失败”。

---

## 6. 超时、锁与恢复策略

### 6.1 超时预算

以现有生产参数为基准，不在本次修复中无依据缩短超时：

- `STORYLINE_WEB_TOPIC_MC_LOGIN_GATE_TIMEOUT`：初始值 `750 s`；
- `STORYLINE_WEB_TOPIC_MC_LOGIN_GATE_TOTAL_TIMEOUT`：初始值 `3000 s`；
- 平台链当前 4 个平台；
- 总预算与 MC 搜索链预算独立，不能将搜索的 `MC_CHAIN_TIMEOUT` 当作登录闸门预算。

代码应在每个平台开始前重新计算剩余总预算。剩余预算不足以完成下一次有效检查时，按 `GATE_BUDGET_EXHAUSTED` 阻断，不能把未检查平台记录成已登录。

实际数值以运行时 config 为准；需要通过真机扫码耗时标定再调整。

### 6.2 锁与并发

- 预检开始前获取 session lock 和 CDP/profile lock。
- 锁必须覆盖：浏览器启动、逐平台登录检查、缓存决策和实际检索。
- 不能在预检通过后提前释放锁，再单独调用搜索。
- 第二个任务遇到锁占用时，返回 `LOCK` 类状态；不能再启动一个浏览器争用同一个 Profile/9222 端口。
- 锁陈旧回收必须核实 owner PID、创建时间、会话进程状态和租约；不能仅因锁文件存在时间久就直接终止未知进程。

### 6.3 会话失效后的恢复

建议采用“最多一次受控恢复，不盲目重试”的策略：

1. 将本轮 run context 标记为 lost；
2. 停止向 session 发送新命令；
3. 仅清理由本次 run context 明确创建的子进程树；
4. 核验相关进程已退出、CDP 端口释放、锁已释放；
5. 若清理和环境检查成功，可重新创建一个全新的 run context；
6. 从平台链第一个平台开始重新执行全链登录检查；
7. 第二次仍失败则阻断，并保留前后两次 session 诊断；
8. 不得只重试当前 xhs 或从 dy 接着查，因为前面的账号登录状态和共享会话上下文已经不再可信。

若不能确认进程归属，不允许自动杀未知 Edge 进程；直接阻断并要求人工检查。

---

## 7. 原故障复现与补充取证

本节保留原分析文档提出的待确认事项，并补上与新设计直接相关的取证步骤。

### 7.1 原始时间线待确认

请结合原始截图、浏览器进程时间和服务日志核查：

1. 2026-12-09 16:05:45–16:06:48 是否出现 Edge 空白窗口，是否被人工关闭；
2. 2026-12-09 16:07:15 的 Edge 启动由谁或哪个任务触发；
3. 2026-12-09 16:07:44 B 站 `SESSDATA` 写入是否来自人工登录或其他任务；
4. 当时是否处于 RDP、锁屏、切换 Windows 用户或安全软件拦截场景；
5. `16:05:47` 附近的 mcode `RUNTIME_SHUTDOWN_FAILED` 与 Edge 会话是否存在实际进程树关系。仅有时间重合不能证明因果关系。

### 7.2 获取 MediaCrawler 实际安装根目录

在仓库根目录运行：

```powershell
$mcRoot = & .\.venv\Scripts\python.exe -c "import config; print(config.STORYLINE_WEB_TOPIC_MC_PROJECT_ROOT)"
if ($LASTEXITCODE -ne 0 -or [string]::IsNullOrWhiteSpace($mcRoot)) {
    throw "无法从 config.py 获取 MediaCrawler 根目录"
}
$mcRoot = $mcRoot.Trim()
Write-Host "MediaCrawler root: $mcRoot"
if (-not (Test-Path (Join-Path $mcRoot 'main.py'))) { throw "MediaCrawler main.py 不存在" }
if (-not (Test-Path (Join-Path $mcRoot 'check_login.py'))) { throw "check_login.py 不存在" }
if (-not (Test-Path (Join-Path $mcRoot 'web_topic_session.py'))) { throw "web_topic_session.py 不存在" }
```

### 7.3 单平台非交互探测

在 MediaCrawler 根目录执行，先检查依赖与探针能否运行：

```powershell
Push-Location $mcRoot
try {
    & .\.venv\Scripts\python.exe .\check_login.py --platform xhs --no-interactive
    $xhsExit = $LASTEXITCODE
    & .\.venv\Scripts\python.exe .\check_login.py --platform dy --no-interactive
    $dyExit = $LASTEXITCODE
    & .\.venv\Scripts\python.exe .\check_login.py --platform ks --no-interactive
    $ksExit = $LASTEXITCODE
    & .\.venv\Scripts\python.exe .\check_login.py --platform bili --no-interactive
    $biliExit = $LASTEXITCODE
    [pscustomobject]@{
        xhs = $xhsExit
        dy = $dyExit
        ks = $ksExit
        bili = $biliExit
    } | Format-List
}
finally {
    Pop-Location
}
```

说明：

- 该命令仅用于诊断每个平台探针，不等于工作流节点的最终验收。
- 必须按 `check_login.py` 实际协议读取 JSON 状态；不能只依据进程退出码判断登录成功。
- 如果 `check_login.py` 当前协议只输出一行或多行 NDJSON，应保留原始 stdout/stderr 供排障。
- `--no-interactive` 只用于诊断，不允许用它替代生产交互登录闸门。

### 7.4 检查 xhs 直连网络

MediaCrawler 当前启动浏览器的配置会影响代理使用；附件记录 MC 浏览器使用 `--no-proxy-server`。因此单独检查直连可达性：

```powershell
curl.exe -I --max-time 10 https://www.xiaohongshu.com
```

该命令仅判断 HTTP 连接是否可达，不代表 Playwright 导航、前端脚本、登录态接口或二维码流程正常。

### 7.5 需要保留的原始现场文件

故障复现或修复验收时保留以下文件的脱敏副本：

```text
outputs/<thread_id>/storyline/search_web_topic.json
agent_gate/status.json
agent_gate/events.jsonl
drive.log
logs/monitor_<timestamp>.log
MediaCrawler session stderr / stdout
Edge 启动时间、进程 PID、退出码
CDP 连接状态和 Profile 目录标识
```

严禁把 Cookie、Token、账号密码、二维码原始内容写入普通日志、提交到 Git 或放入共享诊断产物。

---

## 8. 分阶段执行计划

### 阶段 0：基线冻结与当前行为复核

**目标：** 锁定当前代码和配置，避免在未确认行为时直接修改生产登录数据。

执行步骤：

1. 记录当前 `main` 分支提交 SHA、工作区状态和依赖版本。
2. 备份相关文件及当前 MC 环境配置：
   - `nodes/storyline/node_search_web_topic.py`
   - `storyline_capabilities/search_web_topic.py`
   - `storyline_capabilities/mediacrawler_client.py`
   - `config.py`
   - `start_production.ps1`
   - 对应两组测试文件。
3. 记录当前有效平台链、登录闸门开关、单平台/总预算、headless、CDP 端口和 MC revision。
4. 复核 MediaCrawler 安装目录的 `main.py`、`.venv`、`check_login.py`、`web_topic_session.py`。
5. 复现并记录当前 cache hit 是否绕过 `verify_login()`；复现时使用 fake verifier，不要通过真实账号退出/登录制造不必要的生产影响。
6. 将原始故障文档及其提到的日志、截图索引归档，记录哪些数据是旧快照。

**阶段验收：** 基线可重现；有效平台链和配置来源明确；没有触碰或清理用户现有浏览器 Cookie/Profile。

### 阶段 1：定义并锁定登录预检协议

**目标：** 先固定状态/错误契约，避免节点、能力层和 MediaCrawler 子进程各自解释异常。

执行步骤：

1. 定义 `LOGGED_IN / NOT_LOGGED_IN / CHECK_ERROR` 三态。
2. 定义 `failure_scope=platform|session|configuration|lock|timeout|runtime`。
3. 定义稳定 `failure_code`，至少覆盖第 4.5 节列出的错误。
4. 在 `web_topic_session.py` 与父进程适配器之间定义协议版本和字段。
5. 明确 `TargetClosedError` 只有在页面/Context/Browser/CDP/session 实际不可用时才归为 session 级；若只是某个独立页面意外关闭而 Browser/Context 仍健康，应按平台探测异常进一步诊断。
6. 确认扫码后的 post-login probe 必须返回 `LOGGED_IN` 才算成功。
7. 编写协议单测和 JSON fixture，再进入代码改造。

**阶段验收：** 协议有明确 schema、版本和异常语义；Cookie 存在不能直接映射成 `LOGGED_IN`。

### 阶段 2：修复 MediaCrawler 会话健康检测与错误分类

**目标：** 将浏览器启动后的中途关闭从普通平台登录失败中分离。

执行步骤：

1. 修改 `storyline_capabilities/mediacrawler_client.py` 的 session 状态记录。
2. `ready` 后持续维护 Browser/CDP/Context/session 子进程的健康信息。
3. 在每次 `verify_login()` 前后调用健康检测。
4. `_command()` 遇到 EOF、子进程退出、fatal、CDP 断开、目标关闭时保存结构化错误。
5. 对 session lost 设置不可恢复的当前上下文状态，后续 `verify_login/search_notes` 直接拒绝执行。
6. 扩展 `_is_shared_session_failure()` 或改为显式判断 `failure_scope`，避免维护一份不完整的错误码白名单。
7. `stderr_tail`、退出码、PID、phase、最后一个成功事件写入诊断；脱敏和长度上限继续生效。
8. 对 session lost 之后的剩余平台统一记录 `NOT_CHECKED`。
9. `close()` 清理本次 session 的进程树、资源和锁，并校验清理结果。

**阶段验收：** 模拟 Browser 关闭、Context 关闭、CDP 断开、session 子进程退出时，均得到正确的 session 级错误；不生成多个“平台未登录”错误。

### 阶段 3：把强制全链预检前移到节点入口

**目标：** 从根本上消除缓存命中绕过登录预检的问题。

执行步骤：

1. 在 `nodes/storyline/node_search_web_topic.py` 中创建或调用统一的 `MCWebTopicRunContext`。
2. 读取主平台和 fallback 配置，得到实际完整平台链。
3. 在 `_skip()`、空 query return、`_load_reusable_cache()`、cache hit return 之前执行全链预检。
4. 每个平台都必须本轮检查；不能以历史 `login_preflight`、Cookie 数量、旧缓存状态代替。
5. `NOT_LOGGED_IN` 时打开交互登录；复验 `LOGGED_IN` 后继续下一个平台。
6. 任一平台 `CHECK_ERROR`、扫码后仍未登录、锁忙、预算耗尽或 session lost，都返回 `LOGIN_GATE_FAILED`，不进入缓存返回和检索。
7. 全链通过后再允许检查功能开关/空 query，并执行缓存判断。
8. cache hit 返回的检索数据可以来自旧产物，但 `login_preflight` 必须覆盖为本轮的新检查结果。
9. cache miss 直接使用同一个 run context 执行 `search_notes()`，不能再次启动第二个浏览器。
10. 能力层的独立公共调用入口也必须保留登录门禁，避免其他调用者绕过节点入口。

**阶段验收：** 同一 thread 同一 query 连续进入节点两次，会发生两次完整预检；第二次即使 cache hit 也不能省略任何有效平台检查。

### 阶段 4：生产配置 fail-closed

**目标：** 不允许生产环境通过配置意外关闭登录检查。

执行步骤：

1. 修改 `config.py`：当引擎为 `mediacrawler` 时，`STORYLINE_WEB_TOPIC_MC_LOGIN_GATE` 必须为 true。
2. 显式设置 `0/false/off/no` 时，启动配置校验失败并给出明确错误；不静默将其当作正常配置。
3. 若保留环境开关，只允许测试注入或非生产模式使用，生产 `--production` 路径不可关闭。
4. 修改 `start_production.ps1`，启动日志输出有效平台链和 gate 状态。
5. 默认 fallback 仍按当前用户已配置的生产链执行；不为了通过验收而偷偷删掉 `dy/ks/bili`。
6. 新平台必须经过 whitelist 和真机准入流程，不允许仅因上游 `PlatformEnum` 支持就直接写入生产链。

**阶段验收：** 生产模式 gate=false 测试必须启动失败；gate=true 时所有平台都预检。

### 阶段 5：预检结果持久化、UI 与诊断完善

**目标：** 让用户能分辨平台登录问题和共享会话故障。

执行步骤：

1. `login_preflight` 添加 `run_id`、`checked_at`、平台链、session ID、总耗时、逐平台结果和最终 verdict。
2. 缓存命中时附加当前预检数据，旧预检数据不能覆盖本轮结果。
3. 补充 `session` 级对象，仅保存一份公共会话故障。
4. 记录浏览器启动/ready/关闭时间、进程 PID/退出码、CDP 状态、最后命令阶段、锁状态。
5. 继续对 stderr、异常文本和路径执行脱敏；公共任务产物不写完整本机绝对路径。
6. `migration.cookies` 更名为 `migration_snapshot` 并保留旧字段读取兼容；UI 明确展示快照时间。
7. UI 区分扫码等待、复验、平台通过、预检失败、会话失效和未检查平台。
8. 缓存命中状态仍展示为 `cache_hit`，但登录预检应显示“本轮已重新检查”，不可混为一谈。

**阶段验收：** 操作者可从任务详情还原每个平台是否检查、何时检查、结果如何，以及失败属于账号、会话、锁还是配置。

### 阶段 6：自动化测试与回归

详见第 9 节测试矩阵。需要同时通过节点层、能力层、会话协议层和生产配置层测试。

**阶段验收：** 所有新增用例通过；现有缓存、平台回退、Bing 回退、状态标签、请求 hash 和诊断兼容测试无意外回归。

### 阶段 7：真机端到端验收

**目标：** 验证真实 Windows Edge/Chromium、MediaCrawler 和各平台登录状态。

执行步骤：

1. 确认 MC 使用项目专用 Profile，不与用户日常 Edge Profile 混用。
2. 启动生产服务，确认 gate 强制开启、headless=false、有效平台链正确。
3. 先让 xhs、dy、ks、bili 全部处于已登录状态，运行一次节点，确认四个平台全部出现本轮 `LOGGED_IN`，之后才进入 cache/search。
4. 使用第二次相同 query 触发缓存命中，确认四个平台仍全部重新检查，然后才显示 `cache_hit`。
5. 逐个平台退出登录后重跑：必须只对明确未登录的平台弹窗；扫码后重新验证；全部通过才放行。
6. 在 xhs 检查阶段关闭专用浏览器，确认结果为 session 级故障，dy/ks/bili 标记 `NOT_CHECKED`，不出现三条额外账号掉线，也不执行 MC 搜索和 Bing fallback。
7. 模拟 CDP 端口占用/锁占用，确认不启动第二个浏览器。
8. 模拟预检超时，确认按 timeout 阻断，不伪装成未登录。
9. 在 RDP、锁屏、切换用户等环境下分别进行受控验证，记录是否会导致 GUI 生命周期问题。
10. 保留日志、任务产物、事件流和进程时间线，作为最终验收证据。

**阶段验收：** 当前生产链四个平台均通过；cache hit 不绕过；任何 session lost 都能阻断；所有平台登录检查均有可追溯本轮记录。

### 阶段 8：发布、观察与回滚

发布步骤：

1. 先在独立分支完成代码和测试，不直接在生产环境热改。
2. 运行格式检查、静态检查、节点单测、能力层单测和集成测试。
3. 合并前复核配置默认值和 `start_production.ps1` 注入结果。
4. 发布后先使用一条测试任务观察所有平台登录预检事件。
5. 观察连续多次任务：首次执行、cache miss、cache hit、QA retry、恢复后重跑。
6. 确认没有重复启动浏览器、锁残留、旧登录结果复用或 session 错误伪装成多平台掉线。

回滚原则：

- 不允许通过 `STORYLINE_WEB_TOPIC_MC_LOGIN_GATE=0` 回滚。
- 若 MediaCrawler 登录门禁暂时不可用，可将引擎显式切换为 `bing_html` 并重启服务；这会停止使用 MC 平台链，而不是在 MC 模式下绕过强制门禁。
- 回滚后 UI/日志必须清楚显示当前引擎已切换，不得把 Bing 成功伪装成已完成 MC 登录预检。
- 保留修复前的代码备份与诊断数据，不删除原有 MC Profile、Cookies 或用户数据。

---

## 9. 自动化测试矩阵

### 9.1 节点入口与缓存

| 测试编号 | 测试场景 | 必须断言 |
|---|---|---|
| N-01 | MC 节点首次执行、全链都已登录 | 按链顺序检查全部平台后才调用搜索 |
| N-02 | 第二次执行同一 thread/query，命中成功缓存 | `verify_login` 对全部平台再次调用；`cap_topic/search_notes` 不重复搜索；返回 `cache_hit` 并附本轮新 `login_preflight` |
| N-03 | 缓存有效，但本轮 dy 返回 `NOT_LOGGED_IN` | 不返回缓存；交互登录和复验未通过时返回 `LOGIN_GATE_FAILED` |
| N-04 | 缓存有效，但本轮 xhs 返回 `CHECK_ERROR` | 不返回缓存、不弹二维码、不搜索、不 Bing fallback |
| N-05 | 节点被调度，但功能开关关闭或 query 为空，当前引擎为 MC | 按本计划严格契约先完成全链登录检查，再执行软跳过 |
| N-06 | 当前引擎为 `bing_html` | 不启动 MC 浏览器、不调用平台登录探针，原有非 MC 行为保持不变 |
| N-07 | 同一个 `LOGIN_GATE_FAILED` 产物被下一轮带回 state | 下一轮重新执行全链检查，不复用旧失败或旧通过状态 |
| N-08 | cache_hit 产物中存在旧 `login_preflight` | 产物只保留/展示本轮新 preflight，旧信息不能充当本轮通过证据 |

### 9.2 平台链与登录状态机

| 测试编号 | 测试场景 | 必须断言 |
|---|---|---|
| P-01 | `xhs/dy/ks/bili` 全部 `LOGGED_IN` | 四个平台全部被检查，顺序与配置链一致，最终 pass |
| P-02 | xhs 已登录、dy 未登录 | dy 触发交互登录；扫码后复验；没得到 LOGGED_IN 不允许继续 ks/bili 或搜索 |
| P-03 | ks 未登录、其他已登录 | ks 触发扫码与复验；复验通过后才能继续 bili 和后续逻辑 |
| P-04 | bili 未登录 | bili 触发交互登录；复验未通过时全节点阻断 |
| P-05 | 任一平台 `CHECK_ERROR` | 不弹扫码；`failure_scope` 正确；阻断 |
| P-06 | 扫码后探针仍返回 `NOT_LOGGED_IN` | `login_attempted=true`，最终失败，不得假通过 |
| P-07 | Cookie 有值但平台探针返回 `NOT_LOGGED_IN` | 仍判未登录，不允许以 Cookie 存在覆盖探针结果 |
| P-08 | fallback 配置变为 `xhs→dy` | 只检查当前有效链 xhs/dy；不因白名单包含 ks/bili 就强制检查未配置平台 |
| P-09 | 将未来已准入平台加入链 | 自动纳入全链检查，hash 和诊断平台链同步更新 |

### 9.3 会话故障、进程和锁

| 测试编号 | 测试场景 | 必须断言 |
|---|---|---|
| S-01 | xhs 检查时抛 `TargetClosedError` 且 Browser/Context 已不可用 | `failure_scope=session`；session lost；dy/ks/bili 不调用，标 `NOT_CHECKED` |
| S-02 | CDP WebSocket 断开 | 归为 session 故障，终止预检，不冒充账号掉线 |
| S-03 | `web_topic_session.py` 子进程退出 | 保存 return code/stderr/phase；后续平台不再发送命令 |
| S-04 | MC session ready 后健康探测失败 | 不进入平台探测和搜索 |
| S-05 | 页面单独关闭但 Browser/Context 仍健康 | 按实际平台/页面探测异常处理，不误判整个 Browser 已死亡；能否恢复需按协议定义 |
| S-06 | 第二个任务同时请求同一 MC Profile/CDP | 第二个任务得到 lock busy，不启动第二个浏览器 |
| S-07 | 登录闸门总预算耗尽 | 记录哪些平台已检查、哪些未检查；未检查平台不标为成功 |
| S-08 | 清理阶段进程树终止失败 | `cleanup_failed=true`，保留现场；不能宣布锁和浏览器已经清理 |
| S-09 | 一次受控 session 重建后再次全链检查 | 新 session_id；从链首重查，不沿用旧 session 的通过结果 |

### 9.4 配置、错误语义和回退

| 测试编号 | 测试场景 | 必须断言 |
|---|---|---|
| C-01 | 生产模式 `STORYLINE_WEB_TOPIC_MC_LOGIN_GATE=false` | 启动配置失败或任务 fail-closed；绝不执行 MC search |
| C-02 | MC 根目录缺失 | configuration 类错误，不弹扫码，不执行搜索 |
| C-03 | `check_login.py` 或 `web_topic_session.py` 缺失 | configuration 类错误，明确提示修复依赖 |
| C-04 | CDP lock/session lock 忙碌 | lock 类错误，不创建额外浏览器 |
| C-05 | 全链预检失败 | 0 次 `search_notes`，0 次 Bing fallback |
| C-06 | 全链预检通过，某平台搜索业务失败但 session 仍健康 | 保持既有平台回退策略 |
| C-07 | 全链预检通过，但搜索阶段 session lost | 停止剩余平台和 Bing fallback |
| C-08 | 普通平台级搜索错误 | 不应误报为 session failure |

### 9.5 必须调整的现有测试期望

现有测试 `test_node_mc_cache_hit_when_everything_unchanged` 和其他 cache-hit 测试中“cache hit 不调用能力层/不触发 MC”是当前实现契约；完成修复后必须拆分断言：

- 不再进行重复搜索：仍应成立；
- 仍须重新进行全链登录预检：新增强制断言；
- 返回 `cache_hit`：仍应成立；
- cache hit 的登录诊断：必须是本轮最新结果。

现有 `test_gate_disabled_skips_verify_login` 应调整为：

- 单纯的非生产单元测试，不应通过关闭生产 gate 验证功能；
- 生产配置 gate=false 必须被拒绝；
- 需要测试不登录状态时，使用 fake verifier 注入 `NOT_LOGGED_IN/CHECK_ERROR`。

---

## 10. 最终验收清单

发布前必须逐项勾选，任何 P0/P1 项未通过都不得宣告修复完成。

### 10.1 功能验收

- [ ] 每次 LangGraph 调度到 `storyline_search_web_topic`，MC 模式都先执行本轮登录预检。
- [ ] 当前生产有效平台链为 `xhs → dy → ks → bili`，四个平台都必须得到本轮 `LOGGED_IN`。
- [ ] 未来平台链变更后，预检覆盖实际有效链，不硬编码旧链。
- [ ] cache hit 前已经完成全链检查。
- [ ] cache hit 不重复搜索，但不能绕过登录预检。
- [ ] 任一平台未登录，扫码和复验必须完成；复验不通过则阻断。
- [ ] `CHECK_ERROR` 不弹无意义二维码，且不允许继续节点。
- [ ] `TargetClosedError` / CDP 断连 / session 子进程退出能正确识别为 session 级故障。
- [ ] session 级故障后立即停止后续平台检查，不出现多平台假掉线。
- [ ] 登录闸门失败时没有 MC 搜索，也没有 Bing fallback。
- [ ] 生产环境不能通过环境变量关闭登录闸门。
- [ ] 预检与搜索在 cache miss 时复用同一 run context、同一会话和同一锁。

### 10.2 可观测性验收

- [ ] 每次运行有独立 `login_preflight.run_id` 和 `checked_at`。
- [ ] 每个平台都有明确状态、耗时、错误类别和阶段。
- [ ] 未检查平台显示 `NOT_CHECKED`，不伪装成 `CHECK_ERROR` 或 `NOT_LOGGED_IN`。
- [ ] 会话故障保留 stderr、退出码、PID、CDP、session phase 和清理结果。
- [ ] Cookie/Token/密码/二维码内容均未泄露。
- [ ] UI 能区分平台登录失败、检查异常、锁占用和共享会话失效。

### 10.3 回归验收

- [ ] 节点缓存、query hash、request hash 和 artifact schema 测试通过。
- [ ] 平台回退和 Bing fallback 的既有合法路径未被破坏。
- [ ] 英文线 01B / ReachMCP 不受本次 MC 登录闸门改动影响。
- [ ] 其他图节点、LangGraph checkpoint、状态标签和 `error_log` 无回归。
- [ ] 真机连续运行至少两次：第二次即使命中缓存，也重新检查所有有效平台。

---

## 11. 原分析文档内容保留与整合对照

以下列明原文关键内容在本计划中的去向，防止修订时遗漏：

| 原分析文档内容 | 新计划位置 | 处理方式 |
|---|---|---|
| 任务标识、分析时间、证据文件列表 | 文档元信息、1.1、7.5 | 保留并结构化 |
| xhs `TargetClosedError`、dy/ks/bili 0 ms | 1.1、2.1、2.3、4.5 | 保留；修正“检查开始前中断”的表述 |
| 浏览器 launch_count/PID/CDP 端口 | 1.1、5.3、7.5 | 保留并纳入正式诊断字段 |
| 单平台 750 秒、整链 3000 秒 | 6.1 | 保留并要求以运行时配置为准 |
| `migration.cookies=0` 为旧快照 | 1.1、5.6 | 保留；改名为 `migration_snapshot` |
| Cookie 与浏览历史证据 | 1.1、2.1 | 保留但不把 Cookie 痕迹当成登录正常证明 |
| 无 WER/Crashpad、`exit_type=Normal` | 1.1、2.2、7.1 | 保留为概率证据，不作绝对排除 |
| 只有 `NOT_LOGGED_IN` 才弹窗、`CHECK_ERROR` 不弹窗 | 4.4 | 保留为状态机硬规则 |
| 共享会话故障不是四个账号同时掉线 | 2.1、2.3、4.5 | 保留并要求 session 级错误分类 |
| 外部关闭、启动交接、直连网络等原因排序 | 2.2、7.1、7.4 | 保留为待验证假设，不当作最终根因 |
| 人工是否看到空白 Edge 窗口 | 7.1 | 保留为取证问题 |
| 16:07 Edge 启动及 B 站 Cookie 来源 | 7.1 | 保留为时间线核查项 |
| 单跑 `check_login.py` | 7.2、7.3 | 保留并补充安全的 PowerShell 执行步骤 |
| xhs `curl` 直连测试 | 7.4 | 保留并明确测试边界 |
| 修正 `_is_shared_session_failure()` | 2.3、5.2、5.3 | 扩展为结构化 session health，不再只做字符串/错误码补丁 |
| 留存 stderr、生命周期和退出码 | 5.3、5.6、7.5 | 保留并明确脱敏要求 |
| 临时缩短平台链 | 3、8 阶段 0/7 | 仅允许隔离诊断，不允许永久绕过其他平台登录检查 |
| 临时设置 `STORYLINE_WEB_TOPIC_MC_LOGIN_GATE=0` | 3、5.5、8 阶段 4、8 阶段 8 | 保留其“仅用于隔离验证”的历史背景，但生产修复后明确禁止这种绕过 |
| narration 全空错误与网页检索无直接因果 | 1.1 之外的附加说明 | 作为独立故障，不纳入本次修复范围 |
| 16:20:41 页面截图为旧快照，16:20:58 已取消 | 1.1 的证据限制 | 保留为时间线解释，不把旧 UI 状态当任务终态 |
| 英文线 ReachMCP 成功 | 1.1 | 保留为故障范围界定 |

---

## 12. 不在本次范围内的事项

1. 不修改 `generate_script` 的 narration 生成逻辑；原文已指出其后续“narration 全空”错误与本次登录闸门故障无直接因果。
2. 不改变 01B 英文线 ReachMCP 的供应商、网络或缓存行为。
3. 不删除、重建或批量迁移 MediaCrawler 的浏览器 Profile、Cookies、History。
4. 不通过关闭登录闸门、跳过某些生产平台或把 Bing 成功伪装成 MC 成功来规避本次验收。
5. 不将 Cookie 数量、浏览器启动成功、CDP 端口开放或缓存命中直接视为平台账号已登录。
6. 不因为 Edge 没有 WER/Crashpad 记录，就认定人工关闭或外部终止已经得到证实。

---

## 13. 修复完成的定义

只有同时满足以下条件，才能将本问题标记为“已修复”：

1. 节点每次被调度，MediaCrawler 模式均先执行本轮平台链全量登录检查；
2. 检查结果覆盖运行时所有有效平台，当前生产链必须覆盖小红书、抖音、快手、B 站；
3. 登录检查发生在节点任何缓存返回、软跳过和实际检索之前；
4. 只有所有平台都取得 `LOGGED_IN` 才允许节点继续；
5. 未登录平台扫码后必须经过独立复验；
6. 任一检查异常、锁异常或 session lost 都 fail-closed；
7. session lost 会中止整条预检循环，并且不把剩余平台报告为账号掉线；
8. 登录闸门不能在生产 MC 路径被关闭；
9. cache hit 仍然执行全链登录检查，但不重复发起搜索；
10. 真机至少连续两次运行通过，其中第二次必须命中缓存并证明四个平台仍被重新检查；
11. 全部 P0/P1 自动化测试和真机验收通过，诊断证据完整且敏感信息已脱敏。

**最终业务不变量：**

```text
MC 节点本轮可继续
    ⇔ 本轮有效平台链中的每个平台
       都经过当前浏览器会话的实际登录探测
       且每个平台最终状态均为 LOGGED_IN
       且共享 Browser / Context / CDP session 在预检结束时仍健康。
```

任何缓存、历史 Cookie、旧的登录检查结果、浏览器曾经启动成功或某一个平台登录成功，都不能替代这个条件。
