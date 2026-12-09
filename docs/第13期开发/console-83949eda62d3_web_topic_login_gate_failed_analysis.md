# 网页话题检索（01 节点）执行失败分析：为什么没有弹出小红书 / 抖音等平台的登录窗口

- **分析对象**：`console-83949eda62d3`（任务 `storyline_search_web_topic` 执行失败）
- **分析时间**：2026-12-09
- **证据来源**：控制台截图（Clipboard_Screenshot，生成时间快照 16:20:41）、任务产物 `outputs/console-83949eda62d3/storyline/search_web_topic.json`、`agent_gate/status.json`、`agent_gate/events.jsonl`、`drive.log`、服务日志 `logs/monitor_20261209_131605.log`、共享浏览器 profile（`C:\Users\wayyet\AppData\Local\MediaCrawler\browser_data\cdp_web_topic_user_data_dir`）的 Cookies / History / Preferences，以及代码 `storyline_capabilities/mediacrawler_client.py`、`storyline_capabilities/search_web_topic.py`、MediaCrawler `check_login.py` / `web_topic_session.py` / `tools/cdp_browser.py` / `tools/browser_launcher.py`。
- **一句话结论**：这不是"登录窗口该弹却没弹"的漏弹问题，而是**共享浏览器会话在登录检查真正开始之前就中断**了。

---

## 一、结论

小红书阶段跑了 **62.2 秒**后抛出 `TargetClosedError`，共享浏览器随即被判定为不可用；抖音、快手、B 站**直接短路（0 ms）**，登录闸门按 fail-closed 策略阻断了平台链与 Bing 回退。

代码中只有"连续两次探测都明确未登录（`NOT_LOGGED_IN`）"才会弹二维码，`CHECK_ERROR` 一律不弹 —— 所以全程没有登录窗口是**设计行为的结果**，不是漏弹。

---

## 二、截图与产物能确认的事实

| 证据 | 实际值 | 含义 |
|---|---|---|
| 01 节点 | 执行失败，检索器 `MediaCrawler(小红书)` | 中文线走 MC；英文线 01B 走 ReachMCP，已成功 |
| 页面说明文案 | 登录预检未通过 xhs/dy/ks/bili；预检未完成（锁占用/超时/运行时异常，**不是登录过期**） | 文案是"runtime 类"的通用提示，不是精确结论 |
| 平台链 | `xhs → dy → ks → bili` | 与 `start_production.ps1:434` 注入的 fallback 配置一致 |
| xhs 结果 | `CHECK_ERROR` / **62234 ms** / `TargetClosedError` / `login_attempted=false` | 检查被中断，**没有进入登录流程** |
| dy / ks / bili 结果 | `CHECK_ERROR` / **0 ms** / `RuntimeError` | 会话已失效，连页面都没建 |
| 浏览器会话 | `launch_count=1`、`startup_error=false`、`browser_pid=6020`、CDP 端口 9222 | **浏览器确实启动过**，可排除"根本没启动" |
| 登录闸门预算 | 单平台 750 s、整链 3000 s | 62 s 远未触顶，**不是闸门超时杀的** |
| `migration.cookies=0` | 来自 12-07 的迁移标记文件 | 是**旧快照**，不代表当前 Cookie 状态，不能据此判定"全都没登录" |
| 实际 profile Cookie | xhs 12 条（含 `web_session` / `id_token`，最后写入 12-07 14:54）；B 站 `SESSDATA` 写入 12-09 16:07:44 | xhs 有登录痕迹；B 站是**故障之后**才登录的 |
| 浏览历史 | 12-09 只有 16:07:24 的 bilibili，**没有 xhs** | xhs 导航从未提交成功，页面在加载完成前就消失了 |
| 崩溃迹象 | Application 日志无 msedge 事件、Crashpad 无 dump、`exit_type=Normal` | **基本排除浏览器崩溃** |

> 说明：`browser_session.closed=true` 是 `finally` 中 `mc_session.close()` 之后覆盖写入的快照，只能说明"落盘时已关闭"，不能说明故障瞬间已关闭；但 `launch_count=1` 证明它启动成功过。

---

## 三、为什么没有弹登录窗口

登录闸门的判定链路（简化）：

```
verify_login(platform)
  └─ _platform_probe: context.new_page() → page.goto(平台首页)
       ├─ 两次探测都 NOT_LOGGED_IN → interactive_login() → 二维码窗口   ← 唯一会弹窗的路径
       ├─ 任一 CHECK_ERROR → 直接失败，不弹码（fail-closed）
       └─ 抛异常 → 归为 CHECK_ERROR，login_attempted=false
```

- **小红书**：异常发生在 Playwright 建页/导航阶段，没有走到 `NOT_LOGGED_IN` 分支，所以不弹。
- **抖音 / 快手 / B 站**：`_healthy()` 已为 false，`_platform_probe` 直接抛 `RuntimeError("browser session is not healthy")`，0 ms 返回，**从未尝试登录**。

因此"四个平台都没弹窗"实际上是**一个共享浏览器会话故障**，而不是四个账号各自掉线。

---

## 四、按可能性排序的原因及判断依据

| 可能性 | 原因 | 判断依据 | 反证 / 缺口 |
|---|---|---|---|
| **高** | **浏览器窗口/页面在 xhs 检查期间被关闭或终止**（人工关窗、远程桌面/锁屏、安全软件拦截、上层进程清理） | `TargetClosedError` 的语义就是页面或上下文被关闭；浏览器启动成功但 62 s 后目标消失；12-09 无 xhs 浏览历史，说明导航未提交；无崩溃记录 | 现有产物无法区分"人工关闭"与"进程被外部杀掉"；16:05:47 恰有一次 mcode 会话 `RUNTIME_SHUTDOWN_FAILED`，时间重合，但架构上 Edge 不在其 Job Object 内，可能性较低 |
| **中** | **Edge 启动交接异常**：launcher 退出后真正的浏览器进程未正常接管，或 CDP 连到了即将退出的实例 | 代码注释明确 Chromium 会"launcher exit 0、真浏览器接管"；共享 profile 在 16:07:15 又启动过一次 | `browser_ws_id` 存在说明 CDP 曾连上；需 Edge 退出码与启动时间才能定论 |
| **中低** | **xhs 直连被网络挂起**，窗口在等待期间被关闭 | MC 固定加 `--no-proxy-server`，xhs 走直连；62 s 接近 60 s 量级；无 xhs 历史提交 | Playwright 默认 30 s 导航超时应先抛 `TimeoutError`，与 `TargetClosed` 不符；只能作为叠加因素 |
| **低** | **渲染进程/浏览器崩溃** | — | 无 WER 记录、无 Crashpad dump、`exit_type=Normal`，基本排除 |
| **排除** | 账号未登录 / Cookie 失效 | xhs 仍有 `web_session` / `id_token`；真未登录会返回 `NOT_LOGGED_IN`、`login_attempted=true` 并弹出二维码 | 本次是 `CHECK_ERROR` + `login_attempted=false`；dy/ks/bili 从未探测 |
| **排除** | 闸门被关闭 / 无头模式 / 配置禁止弹窗 | `enabled=true`、`interactive=true`、`headless` 默认 False、窗口参数 `--start-maximized` | 生产脚本未设 headless，配置层没有禁止弹窗的逻辑 |

---

## 五、还需要确认的关键信息

1. **16:05:45–16:06:48 是否看到过一个 Edge 空白窗口？是否手动关过？**
   这是区分"外部关闭"与"静默退出"的关键。
2. **16:07:15 那次 Edge 启动、16:07:44 B 站登录是谁做的？**
   是手动打开，还是另一个任务/脚本触发？这决定 16:07 之后的 Cookie 变化是否与本次故障无关。
3. **MC 会话的 stderr 与 Edge 退出码。**
   当前 `results[]` 把 `stderr_tail` 丢了，只留下异常类名。建议停服后单跑一次抓完整堆栈：
   ```powershell
   MediaCrawler\.venv\Scripts\python.exe check_login.py --platform xhs --no-interactive
   ```
4. **当时的会话环境**：是否 RDP、锁屏、切换用户，是否有安全软件拦截 GUI 进程。
5. **xhs 直连可达性**（MC 浏览器绕过系统代理）：
   ```bash
   curl -I --max-time 10 https://www.xiaohongshu.com
   ```

---

## 六、建议的加固（按优先级）

1. **诊断分类修正**
   `TargetClosedError` / `browser session is not healthy` 应归为 `failure_scope=session`，UI 不应显示成"4 个平台登录失败"。当前 `_is_shared_session_failure()` 只认配置类与启动类错误码，漏掉了"会话中途死亡"这类情形。
2. **补足留痕**
   - `login_preflight.results[]` 落盘 `stderr_tail`、浏览器启动/就绪/关闭时间、Edge 退出码；
   - `migration.cookies` 改名为 `migration_snapshot`，避免被误读为实时 Cookie 状态。
3. **降低放大效应**
   首次验收把平台链收窄到 `xhs`（或 `xhs,dy`），避免 4 平台串行把一次会话故障放大成 4 条红字。
4. **临时验证手段**
   若只想先验证检索链路本身，可临时设置 `STORYLINE_WEB_TOPIC_MC_LOGIN_GATE=0`（不建议长期关闭闸门）。

---

## 附：其他相关信息

- 本次任务最终在 18:27 叠加了 `generate_script` 的"narration 全空"错误，与检索失败**无直接因果**。
- 页面顶部"任务正在执行"是 16:20:41 的旧快照，16:20:58 实际已取消。
- 英文线 01B（ReachMCP）在同一任务内成功，说明问题**局限在 MediaCrawler 共享浏览器会话**，不涉及网络出口或整体任务编排。
