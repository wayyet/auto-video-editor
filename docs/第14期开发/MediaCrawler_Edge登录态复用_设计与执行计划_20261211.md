# MediaCrawler 复用 Edge 登录状态：设计与执行计划

- 文档编号：MC-EDGE-AUTH-20261211-01
- 编写日期：2026-12-11
- 审查对象：`https://github.com/wayyet/MediaCrawler`
- 审查分支：`main`
- 审查快照：`c230b550aed7f21223e0ca1f9d15095403e44faa`
- 参考附件：`启动服务弹出浏览器打开抖音小红书根因分析与静默启动修复-20261211.md`
- 文档性质：代码审查、设计修订、实施与验收计划
- 当前状态：仅完成只读分析；尚未修改仓库、运行迁移或操作 Edge 登录数据

---

## 0. 执行摘要

### 0.1 目标

将 MediaCrawler 改造为可稳定复用 Microsoft Edge 中的小红书、抖音登录状态，避免每次运行重新扫码，同时保证：

1. 不破坏用户日常 Edge 的默认 Profile。
2. 不在日常 Edge 正在运行时直接复制、覆盖或并发读写其 Cookies 数据库。
3. 登录预检、人工登录、生产搜索使用同一套有效会话来源。
4. 小红书、抖音分别验证登录状态，不以“存在 Cookie”作为登录成功的唯一依据。
5. 迁移失败、Cookie 数量为 0、登录态失效时允许重试，不得永久标记成功。
6. 保留现有 CDP、扫码登录、`web_topic_session`、AVE login_gate 和启动静默化设计。
7. 浏览器调试端口仅绑定回环地址，不对局域网开放。
8. Cookie、Token、LocalStorage 敏感值不进入日志、迁移标记、测试快照或错误消息。

### 0.2 核心结论

当前 MediaCrawler 已经具备 CDP 管理、独立 Profile 持久化、Cookie/LocalStorage 快照迁移和登录探针能力，但没有实现“直接复用日常 Edge 默认 Profile”。

现有实现默认：

```python
ENABLE_CDP_MODE = True
CDP_CONNECT_EXISTING = False
SAVE_LOGIN_STATE = True
```

浏览器由 MediaCrawler 启动，并通过 `--user-data-dir` 使用自己的 Profile。因此日常 Edge 登录状态不会自动进入 MediaCrawler。

同时，代码中存在 Profile 不一致问题：

- `web_topic_session.py` 使用 `profile_name="web_topic"`；
- `check_login.py` 通过 `crawler.launch_browser_with_cdp()` 创建 `CDPBrowserManager()`，未传 `profile_name`，因此按 `config.PLATFORM` 使用 `cdp_xhs_user_data_dir`、`cdp_dy_user_data_dir` 等平台 Profile；
- 迁移模块只要发现 marker 就跳过，即使历史迁移记录为 0 Cookie，也会返回 `already_migrated`。

### 0.3 推荐技术路线

采用“统一 Edge 会话管理 + 明确授权的 Profile 接入 + 独立 Profile 回退”：

- **默认且推荐**：创建一个专用 Edge 自动化 Profile，使用 Edge 正常 UI 登录一次，MediaCrawler 后续通过同一 Profile 持久化复用。
- **可选增强**：支持连接用户显式启动并授权的 Edge CDP 会话；不假设日常 Edge 默认 Profile 在 Chromium 136+ 可以直接开放远程调试。
- **日常默认 Profile 迁移**：不直接复制或解密 Cookies。优先通过 Edge UI 创建/登录专用 Profile；如果产品确实需要从默认 Profile 迁移，应单独评估 Edge 官方支持的 Profile/同步机制，不能把 SQLite Cookie 文件复制作为可靠迁移。
- **回退**：现有 MediaCrawler 专用 Profile + 扫码流程继续保留。

本方案明确区分“复用日常 Edge 默认 Profile”和“复用独立 Edge 自动化 Profile”。后者能避免反复登录，但不等于前者。

---

## 1. 审查范围与依据

### 1.1 仓库代码

本次只读检查重点：

| 文件 | 审查内容 |
|---|---|
| `config/base_config.py` | CDP、登录持久化、浏览器配置 |
| `tools/cdp_browser.py` | CDP 连接、Profile 路径、浏览器清理 |
| `tools/browser_launcher.py` | Edge/Chrome 路径检测、启动参数、调试端口 |
| `tools/web_topic_profile.py` | Profile 快照导出、导入、迁移 marker |
| `web_topic_session.py` | 生产会话的 Profile 选择、启动、迁移、复用 |
| `check_login.py` | 登录预检、平台探针、浏览器启动 |
| `media_platform/xhs/login.py` | 小红书登录流程 |
| `media_platform/douyin/login.py` | 抖音登录流程 |
| `tests/test_cdp_browser.py` | CDP 连接行为测试 |
| `test/test_web_topic_profile_migration.py` | Profile 迁移测试 |
| `test/test_web_topic_session.py` | 生产会话测试 |

### 1.2 仓库快照说明

审查基于 `main` 当前快照 `c230b550aed7f21223e0ca1f9d15095403e44faa`。执行前必须重新检查 HEAD、工作区状态和本地补丁，不能把本计划中的行号视为永久定位。

相关入口：

- 仓库：<https://github.com/wayyet/MediaCrawler>
- CDP 管理：<https://github.com/wayyet/MediaCrawler/blob/main/tools/cdp_browser.py>
- 浏览器启动：<https://github.com/wayyet/MediaCrawler/blob/main/tools/browser_launcher.py>
- Profile 迁移：<https://github.com/wayyet/MediaCrawler/blob/main/tools/web_topic_profile.py>
- 持久化会话：<https://github.com/wayyet/MediaCrawler/blob/main/web_topic_session.py>
- 登录预检：<https://github.com/wayyet/MediaCrawler/blob/main/check_login.py>

### 1.3 附件内容必须保留的既有结论

附件《启动服务弹出浏览器打开抖音小红书根因分析与静默启动修复-20261211.md》包含两条独立问题线：

- §1–§8：启动时浏览器弹窗的根因与静默启动修复。
- §9：日常 Edge 登录态与 MediaCrawler 独立 Profile 隔离，以及预检 Profile 与生产 Profile 不一致。

本计划保留附件原有执行内容，不将静默启动修复与 Edge 登录态复用混为一个问题。原附件中已经实施的启动脚本变更，作为既有基线保留，不应在本轮被反向撤销。

---

## 2. 当前实现还原

### 2.1 配置现状

`config/base_config.py` 当前核心配置：

```python
SAVE_LOGIN_STATE = True
ENABLE_CDP_MODE = True
CDP_DEBUG_PORT = 9222
CDP_HEADLESS = False
CDP_CONNECT_EXISTING = False
AUTO_CLOSE_BROWSER = True
USER_DATA_DIR = "%s_user_data_dir"
```

含义：

- `SAVE_LOGIN_STATE=True`：把登录数据保存在浏览器 Profile 中。
- `ENABLE_CDP_MODE=True`：使用 CDP 管理浏览器。
- `CDP_CONNECT_EXISTING=False`：MediaCrawler 自己启动浏览器。
- `USER_DATA_DIR`：按平台生成独立 Profile 名称。
- `AUTO_CLOSE_BROWSER=True`：退出时倾向关闭浏览器。

因此，`SAVE_LOGIN_STATE=True` 只表示“保存 MediaCrawler 自己的 Profile”，并不表示“自动读取日常 Edge Profile”。

### 2.2 Profile 根目录

`tools/cdp_browser.py::_resolve_browser_data_root()` 当前优先使用：

```text
%LOCALAPPDATA%\MediaCrawler\browser_data
```

可由环境变量覆盖：

```text
MC_BROWSER_DATA_ROOT
```

如果没有 `LOCALAPPDATA`，回退到当前工作目录下的 `browser_data`。

专用 Profile 由以下逻辑生成：

```python
profile_dir = (
    f"cdp_{self.profile_name}_user_data_dir"
    if self.profile_name
    else f"cdp_{config.USER_DATA_DIR % config.PLATFORM}"
)
```

### 2.3 Profile 使用分裂

| 使用入口 | Profile | 结果 |
|---|---|---|
| `web_topic_session.py` | `cdp_web_topic_user_data_dir` | 生产检索会话 |
| `check_login.py` | `cdp_<platform>_user_data_dir` | 登录预检 |
| `main.py` 单平台启动 | 通常为 `cdp_<platform>_user_data_dir` | 单平台独立会话 |

`web_topic_session.py` 创建管理器时显式传入：

```python
CDPBrowserManager(
    launch_attempts=1,
    connect_existing=False,
    profile_name="web_topic",
    debug_address="127.0.0.1",
)
```

而 `check_login.py` 的初始化路径调用：

```python
crawler.launch_browser_with_cdp(...)
```

其默认创建的 `CDPBrowserManager()` 未指定 `profile_name="web_topic"`。因此预检与生产检索并非天然使用同一个 Profile。

### 2.4 CDP 连接行为

`tools/cdp_browser.py` 的 `connect_existing` 分支：

- 使用 `CDP_DEBUG_PORT` 等待现有浏览器端口；
- 尝试直接连接 `ws://localhost:<port>/devtools/browser`；
- 失败时回退到 `/json/version` 获取 WebSocket URL；
- 获取浏览器上下文后复用第一个 context。

自启动分支：

- 检测浏览器可执行文件；
- 选择调试端口；
- 启动浏览器；
- 通过 CDP 连接；
- 获取已有 context；
- 根据配置清理或保留浏览器进程。

**风险点：** 当前 `connect_existing` 只解决“连接已有调试浏览器”，不等于可以安全连接正在运行的日常 Edge 默认 Profile。调试端口是否存在、浏览器是否允许暴露 CDP、Profile 是否被占用，必须分别验证。

### 2.5 浏览器检测顺序

`tools/browser_launcher.py::detect_browser_paths()` 在 Windows 下先检查 Chrome，再检查 Edge。因此当前默认检测结果可能优先选中 Chrome，而不是 Edge。

如果目标是 Edge 登录状态复用，必须增加明确的浏览器选择配置，不能继续依赖“第一个检测到的浏览器”。

建议：

```python
BROWSER_TYPE = "edge"  # edge | chrome | auto
```

Edge 模式下必须优先解析 Microsoft Edge 可执行文件，并在启动后验证实际浏览器版本与进程路径。

### 2.6 当前 Profile 迁移行为

`tools/web_topic_profile.py` 目前实现：

1. 从 `cdp_<platform>_user_data_dir` 或项目内旧 `browser_data` 找源 Profile；
2. 以 Playwright persistent context 打开源 Profile；
3. 读取指定平台 URL 范围内的 Cookie；
4. 读取 LocalStorage；
5. 导入共享 `web_topic` context；
6. 写入 `.web_topic_profile_migration_v1.json`。

目前有两个关键缺陷：

- 迁移 marker 只按文件存在判断，不校验源 Profile 是否新增登录数据、目标登录态是否有效。
- `apply_migration_plan()` 在 `source_found=True` 时会写 marker；即使所有平台都没有可用 Cookie，仍可能留下“迁移完成”的错误状态。

此外，当前快照仅覆盖 Cookie 和 LocalStorage，没有覆盖 IndexedDB、SessionStorage、Service Worker、浏览器设备绑定状态等。因此它不是完整浏览器 Profile 迁移。

---

## 3. 附件 MD 文档完整性、一致性和正确性审查

### 3.1 总体评价

附件 §1–§8 对“启动时为什么弹窗”的根因链描述完整，覆盖了：

- `start_production.ps1` Phase 2 预热；
- `storyline_login_gate` 必经节点；
- `create_or_get` 先于人工判断创建会话；
- `check_login.py` 非交互预检仍启动可见浏览器；
- `STORYLINE_WEB_TOPIC_ENGINE=bing_html` 只影响搜索节点；
- supervisor 进程残留；
- `STORYLINE_LOGIN_HUMAN_GATE=off` 的预热隔离；
- `stop_production.ps1` Phase 2.5 回收；
- 语法、行为、单元测试和回滚方案。

附件 §9 对登录状态隔离问题的分析方向正确，但有若干结论需要进一步收紧，避免把经验观察当成平台保证。

### 3.2 问题清单与优先级

| 优先级 | 问题 | 影响范围 | 修正方案 |
|---|---|---|---|
| P0 | 预检和生产会话 Profile 不一致 | 小红书/抖音可能出现“已登录但预检未登录” | 统一 Profile 选择策略，禁止隐式分裂 |
| P0 | 迁移 marker 存在即跳过 | 0 Cookie 也可能被永久记录为 migrated | marker 改为逐平台状态机，必须通过登录探针验收 |
| P0 | 直接复用日常 Edge 默认 Profile 的安全边界不明确 | 可能导致 Profile 锁、浏览器损坏、登录凭据不可用 | 不直接并发访问默认 Profile；使用专用 Edge Profile 或显式 CDP |
| P0 | Edge 与 Chrome 自动检测顺序不符合 Edge 优先要求 | 可能启动 Chrome，无法复用 Edge 登录状态 | 增加 `BROWSER_TYPE=edge` 并验证实际可执行文件 |
| P1 | Cookie 数量被当作迁移成功的主要证据 | 有 Cookie 但会话失效，或没有 Cookie 但其他认证状态有效 | 使用平台登录探针作为最终判据 |
| P1 | Cookie/LocalStorage 快照不等于完整 Profile | 部分平台认证状态可能遗漏 | 明确迁移能力边界；不承诺完整克隆 |
| P1 | 迁移标记没有源/目标指纹和版本信息 | 源 Profile 后续登录后无法可靠触发补迁移 | marker 增加 source fingerprint、目标状态、版本、时间和结果 |
| P1 | `check_login.py` 独立启动与共享会话启动两条路径重复 | 浏览器重复启动、会话状态不一致 | 统一复用 `web_topic_session` 会话入口 |
| P1 | CDP 调试地址在通用管理器默认值为 `0.0.0.0` | 调试接口可能暴露到非本机网卡 | 所有自动化浏览器强制 `127.0.0.1` |
| P1 | 退出时强杀浏览器可能丢失 Session Cookie | 抖音可能需要重新登录 | 优先优雅关闭；强制结束仅用于超时后的兜底 |
| P2 | 当前迁移测试只验证 marker 跳过，不覆盖 marker 过期/补迁移 | 无法防止历史错误状态复发 | 增加 0 Cookie、失效、源变更、部分失败、重试测试 |
| P2 | 浏览器路径检测和 Edge 版本兼容性未形成验收闭环 | 不同机器表现不同 | 启动前输出脱敏诊断信息并记录 Edge 版本 |
| P2 | 迁移过程的锁与并发控制不足 | 多个 worker 同时操作 Profile | 增加跨进程锁和 Profile 独占约束 |

### 3.3 附件 §9 的结论修订

#### A. “Cookie 数量大于 0 才算迁移成功”不充分

Cookie 数量只能作为迁移过程指标，不能作为认证成功判据。

例如：

- `ttwid`、`passport_csrf_token` 等可能只是设备或安全相关 Cookie；
- Cookie 可能过期；
- Cookie 可能被服务器撤销；
- Cookie 存在但对应 LocalStorage 状态缺失；
- 平台登录探针可能出现网络异常。

正确规则：

```text
迁移快照成功
    !=
平台登录成功
```

必须区分：

- `SNAPSHOT_IMPORTED`：快照已导入；
- `AUTH_VERIFIED`：平台登录探针确认已登录；
- `AUTH_REQUIRED`：明确未登录；
- `CHECK_ERROR`：网络、页面或接口异常；
- `MIGRATION_FAILED`：迁移过程失败。

只有 `AUTH_VERIFIED` 才能作为登录闸门通过条件。

#### B. 抖音 `sessionid` 不应作为唯一判据

附件记录抖音 Cookie 中没有 `sessionid`/`sid_tt`，因此判定当时的 Profile 未发现对应登录凭据。这是有价值的现场证据。

但未来实现不应把单一 Cookie 名称作为永久的登录判定契约。平台可能改变 Cookie 名称、存储位置或探针接口。

正确方式是继续复用 MediaCrawler 当前平台 client 的 `probe_login_state()`，并以其明确成功结果作为最终判据。

#### C. Chromium 136+ 的默认 Profile 调试限制不能简化成“所有现有浏览器都不可连接”

必须区分：

1. 浏览器是否以远程调试参数启动；
2. 启动时使用的是否为默认 User Data 目录；
3. 当前 Edge/Chromium 版本；
4. 当前用户数据目录是否被其他 Edge 进程占用；
5. 当前调试端口是否真实可用；
6. CDP 是否允许连接到对应 context。

因此，不能只依据版本号直接断言所有现有 Edge 都不可连接。应以官方版本约束和本机实际启动验证为准。

#### D. 迁移 Cookie/LocalStorage 不等于迁移 Edge 登录状态

现有 `web_topic_profile.py` 只迁移部分 Web 存储。它不保证：

- Edge 加密 Cookie 可跨 Profile 直接使用；
- Session Cookie 生命周期被保留；
- IndexedDB 和其他站点存储被完整迁移；
- 设备绑定或风控状态被保留；
- 平台服务器仍接受迁移后的凭据。

因此，不应将“Cookie 导入成功”描述为“Edge 登录态完整迁移成功”。

---

## 4. 目标设计

### 4.1 设计原则

1. Edge 是明确指定的浏览器，不再由 Chrome/Edge 的检测顺序偶然决定。
2. 登录状态由持久化 Edge Profile 承载。
3. 生产会话和登录预检必须使用同一 Profile 或同一 CDP context。
4. 默认不读取、复制、覆盖正在运行的日常 Edge 默认 Profile。
5. 日常 Edge 默认 Profile 接入必须由用户显式授权，并满足浏览器版本、CDP、Profile 独占等前置条件。
6. 不提取、不打印、不上传 Cookie、Token、LocalStorage 明文。
7. 所有平台登录状态均由平台 client 的登录探针验证。
8. 迁移可以重试，部分成功不得覆盖其他平台的成功状态。
9. 原有 `web_topic_session`、login_gate 和搜索流程保持兼容。
10. 浏览器进程清理必须区分“MediaCrawler 自己启动的浏览器”和“用户已有浏览器”。

### 4.2 目标 Profile 策略

建议引入以下配置：

```python
BROWSER_TYPE = "edge"

EDGE_SESSION_MODE = "managed"
# managed: MediaCrawler 启动专用 Edge Profile
# attach: 连接用户显式启动并授权的 Edge CDP
# isolated: 使用原有独立 Profile 回退

EDGE_USER_DATA_DIR = ""
EDGE_PROFILE_DIRECTORY = "Default"

EDGE_CDP_HOST = "127.0.0.1"
EDGE_CDP_PORT = 9222

EDGE_AUTO_CLOSE_BROWSER = True
EDGE_PROFILE_LOCK_TIMEOUT = 30
```

说明：

- `managed` 为默认模式。
- `attach` 不自动读取日常 Edge 默认 Profile；只有用户已按支持方式启动调试会话时才连接。
- `isolated` 保留当前 MediaCrawler 专用 Profile 机制。
- `EDGE_USER_DATA_DIR` 应指向专用自动化 User Data 根目录，而不是未经授权的日常默认目录。
- `EDGE_PROFILE_DIRECTORY` 是 User Data 根目录内部的 Profile 名称，例如 `Default`、`Profile 1`。

专用 Profile 推荐路径：

```text
%LOCALAPPDATA%\MediaCrawler\Edge\User Data\
```

目录示意：

```text
Edge\
└── User Data\
    ├── Local State
    └── Default\
        ├── Network\
        ├── Local Storage\
        └── Preferences
```

### 4.3 为什么默认推荐 managed，而不是直接 attach 日常 Edge

`managed` 模式：

- 使用 Edge 官方可执行文件；
- 通过独立 `--user-data-dir` 启动；
- 用户在这个专用 Edge 窗口中登录小红书、抖音；
- MediaCrawler 后续复用该 Profile；
- 不占用日常 Edge 默认 Profile；
- 不需要每次重新扫码。

这能满足“登录一次，后续自动复用”的主要业务目标。

如果用户要求必须复用日常 Edge 默认 Profile 中已经存在的登录状态，则只能作为独立增强功能实现。不得通过直接复制默认 Profile 的 Cookie SQLite 文件来承诺成功。

### 4.4 统一会话结构

目标流程：

```text
AVE login_gate / MediaCrawler main.py
                  |
                  v
          EdgeBrowserManager
                  |
          +-------+--------+
          |                |
          v                v
      managed            attach
          |                |
          v                v
   专用 Edge Profile   用户授权的 CDP
          |                |
          +-------+--------+
                  |
                  v
          BrowserContext
                  |
          +-------+--------+
          |                |
          v                v
      小红书探针          抖音探针
          |                |
          v                v
      xhs client          dy client
          |                |
          +-------+--------+
                  |
                  v
          AUTH_VERIFIED / AUTH_REQUIRED / CHECK_ERROR
                  |
                  v
          生产搜索或人工登录
```

---

## 5. 代码修改设计

### 5.1 配置层

修改：

```text
config/base_config.py
```

要求：

- 保留现有 `ENABLE_CDP_MODE`。
- 保留现有 `CDP_CONNECT_EXISTING`，但增加兼容映射和弃用说明。
- 新增 `BROWSER_TYPE`、`EDGE_SESSION_MODE`、`EDGE_USER_DATA_DIR`、`EDGE_PROFILE_DIRECTORY`。
- 默认 `BROWSER_TYPE="edge"`。
- 默认 `EDGE_SESSION_MODE="managed"`。
- 默认 CDP 地址为 `127.0.0.1`。
- 不允许通过配置误把 CDP 监听地址设置为 `0.0.0.0`。
- 对非法模式、路径不存在、路径与日常默认 Profile 重合等情况进行启动前校验。

兼容要求：

旧配置未设置新变量时，必须有明确的兼容映射，不能让旧配置静默改变行为。

### 5.2 浏览器路径检测

修改：

```text
tools/browser_launcher.py
```

新增：

```python
def detect_edge_path(self) -> Optional[str]:
    ...
```

要求：

1. Windows 优先检查 Edge 稳定版标准路径。
2. 支持用户指定 `CUSTOM_BROWSER_PATH`。
3. 如果 `BROWSER_TYPE="edge"`，找不到 Edge 时明确失败，不静默回退 Chrome。
4. 如果 `BROWSER_TYPE="auto"`，才允许按检测顺序回退。
5. 启动后通过实际进程路径或浏览器版本信息验证使用的确实是 Edge。
6. 不改变现有 Chrome 模式的行为。

### 5.3 EdgeBrowserManager

建议新增：

```text
tools/edge_browser.py
```

职责：

- Edge 可执行文件解析；
- managed/attach/isolated 模式路由；
- Profile 路径解析；
- Profile 锁检查；
- CDP 端口检测；
- 启动和连接；
- 浏览器 context 管理；
- 浏览器进程所有权记录；
- 安全关闭；
- 诊断信息输出。

建议接口：

```python
class EdgeBrowserManager:
    async def launch_and_connect(self, playwright, **kwargs):
        ...

    async def connect_existing(self, playwright, endpoint):
        ...

    async def validate_profile(self):
        ...

    async def health_check(self):
        ...

    async def cleanup(self, force=False):
        ...
```

不要在新管理器中重复实现 Cookie 登录探针。登录状态仍由各平台 client 负责。

### 5.4 Profile 独占锁

新增：

```text
tools/profile_lock.py
```

要求：

- 同一个 Profile 同一时刻只能由一个 MediaCrawler 会话持有写锁。
- 使用跨进程锁，而不是仅使用 Python `asyncio.Lock`。
- 锁信息包含 PID、启动时间、Profile 路径和会话 ID。
- 发现进程仍存活时拒绝第二个写会话。
- 发现锁对应进程已退出时，允许安全回收锁。
- 不得仅因为锁文件存在就直接删除。
- 用户日常 Edge 正在使用目标 Profile 时，不得启动第二个 Edge 进程抢占该 Profile。

### 5.5 登录预检统一入口

修改：

```text
check_login.py
web_topic_session.py
```

当前 `check_login.py` 独立启动浏览器，容易与 `web_topic_session` 使用不同 Profile。

推荐调整：

- 将平台探针保留为可复用类。
- 增加可注入 `browser_context` 和 `page` 的能力。
- 登录预检优先通过统一会话管理器获得 context。
- `check_login.py` 独立 CLI 模式仍保留，但必须使用与生产相同的 Profile 解析策略。
- 禁止独立预检悄悄创建 `cdp_xhs`，而生产会话却使用 `cdp_web_topic`。
- `config.PLATFORM` 必须在启动 Profile 选择和创建平台 client 之前设置。
- 抖音探针继续传递 browser context。
- 登录后必须调用 `client.update_cookies()`，然后再次探测。
- 快手签名脚本注入顺序等现有平台特定约束继续保留。

### 5.6 Profile 迁移状态机

修改：

```text
tools/web_topic_profile.py
```

建议 marker 升级到 v2：

```json
{
  "version": 2,
  "profile_id": "edge-managed",
  "platforms": {
    "xhs": {
      "snapshot_status": "imported",
      "auth_status": "verified",
      "cookie_count": 0,
      "local_storage_origin_count": 0,
      "source_fingerprint": "...",
      "verified_at": "..."
    },
    "dy": {
      "snapshot_status": "not_started",
      "auth_status": "unknown"
    }
  }
}
```

以上只是结构示意，禁止保存 Cookie 值、Token、LocalStorage 明文。

状态定义：

| 状态 | 含义 | 是否允许跳过 |
|---|---|---|
| `not_started` | 尚未处理 | 否 |
| `snapshot_imported` | 快照导入完成 | 否，仍需探针 |
| `auth_verified` | 平台探针明确登录成功 | 是，但启动时仍需轻量复检 |
| `auth_required` | 明确未登录 | 否 |
| `check_error` | 网络或探针异常 | 否 |
| `migration_failed` | 导入过程失败 | 否 |

重要规则：

1. 不再使用“marker 文件存在就直接返回”。
2. 迁移按平台独立执行。
3. 小红书成功、抖音失败时，只重试抖音。
4. 源 Profile 指纹变化时允许补迁移。
5. `cookie_count=0` 不直接判定迁移失败，也绝不能判定认证成功。
6. 迁移之后必须调用平台探针。
7. marker 只保存脱敏元数据。
8. marker 原子写入。
9. 迁移异常不得覆盖已有有效目标登录状态。
10. 支持 `force`/`remigrate`，但必须明确说明它会重新采集和导入，不得无条件覆盖目标 Profile。

### 5.7 日常 Edge Profile 的处理边界

如果要读取用户日常 Edge 默认 Profile：

- 必须先确认 Edge 已完全退出，不能仅关闭窗口后就假定后台进程已退出。
- 必须确认没有 Edge 后台更新、扩展或其他进程占用该 Profile。
- 不允许 MediaCrawler 与日常 Edge 同时对同一 Profile 进行写操作。
- 不允许把日常 Profile 直接作为默认 `EDGE_USER_DATA_DIR`。
- 不允许把 Cookie 数据库复制到另一个 Profile 后就标记登录成功。
- 不允许通过日志输出 Cookie 值或认证 Token。

推荐操作顺序：

1. 用户在 Edge UI 中创建专用 Profile。
2. 用户在专用 Profile 中登录小红书和抖音。
3. 正常关闭该 Edge 窗口。
4. MediaCrawler 使用专用 Profile 启动并验证登录状态。
5. 之后 MediaCrawler 始终使用这一 Profile。

这属于 Edge 官方用户界面下的账号登录和 Profile 隔离，不需要应用直接处理日常默认 Profile 的加密凭据。

如果用户坚持复用默认 Profile 中已有的登录状态，作为单独的可选功能立项；先验证 Edge 版本和支持的 CDP 启动条件，不满足条件时明确拒绝并提供专用 Profile 方案。

### 5.8 小红书和抖音登录判定

不要在业务层硬编码 Cookie 数量作为最终登录标准。

统一调用：

```python
state, detail = await client.probe_login_state(...)
```

判定：

| 状态 | 处理 |
|---|---|
| `LOGGED_IN` | 允许进入搜索 |
| `NOT_LOGGED_IN` | 允许进入人工扫码流程 |
| `CHECK_ERROR` | fail-closed，不得误判成未登录并重复弹扫码 |

保留当前双探测机制：

- 第一次明确未登录后等待 3 秒；
- 第二次仍明确未登录，才进入 `NOT_LOGGED_IN`；
- 任一探测为 `CHECK_ERROR` 且没有明确成功证据，整体按错误处理；
- 登录后刷新 Cookie 快照，再执行复检。

平台探针必须与实际生产 client 使用同一底层接口，不能维护一套仅供 UI 使用的“伪登录判断”。

---

## 6. 对附件原有静默启动修复的保留与整合

本轮只增加 Edge/Profile 复用能力，不撤销附件中已经完成的启动静默化修复。

### 6.1 `start_production.ps1` 预热双覆盖必须保留

附件原有逻辑：

```powershell
$env:STORYLINE_WEB_TOPIC_ENGINE = 'bing_html'
$env:STORYLINE_LOGIN_HUMAN_GATE = 'off'
```

预热结束后清理：

```powershell
Remove-Item Env:STORYLINE_WEB_TOPIC_ENGINE -ErrorAction SilentlyContinue
Remove-Item Env:STORYLINE_LOGIN_HUMAN_GATE -ErrorAction SilentlyContinue
```

并继续保留：

- `envBackup` 对 `STORYLINE_LOGIN_HUMAN_GATE` 的备份；
- `finally` 还原；
- 预热子进程环境隔离；
- 真实任务的 `required` 行为；
- `mediacrawler` 真实登录闸门行为。

### 6.2 `stop_production.ps1` Phase 2.5 必须保留

继续回收：

```text
login_gate.session_supervisor
```

但后续必须修订浏览器清理策略：

- 只回收由本项目启动的 supervisor 和浏览器进程。
- 不得按端口盲杀。
- 不得按 `msedge.exe` 进程名整体杀死。
- 不得结束用户日常 Edge。
- 对 managed Profile 根据精确 `--user-data-dir` 或记录的进程 PID 清理。
- attach 模式只断开 CDP，不得关闭用户已有 Edge 进程。

### 6.3 附件原有未决事项继续保留

1. `auto_on_fail` 全绿仍可能先建会话的问题：本轮不擅自修改 gate 证据契约，单独评估。
2. 非交互预检仍可能启动浏览器的问题：本轮通过统一会话和复用 Profile 减少重复启动；若未来要求真正无头采证，再独立增加受控接口。
3. supervisor 残留及 registry owner PID 自愈问题：保留后续增强项。
4. 预热耗时：保留启动时间监控，不因新增 Profile 逻辑让预热恢复真实登录流程。
5. Profile 家族不一致：纳入本轮 P0 修复。
6. 迁移 marker 的 0 Cookie 错误成功：纳入本轮 P0 修复。

---

## 7. 文件改动清单

| 文件 | 计划动作 | 目的 |
|---|---|---|
| `config/base_config.py` | 修改 | 增加 Edge 模式和 Profile 配置，保留旧配置兼容 |
| `tools/browser_launcher.py` | 修改 | Edge 优先检测、版本验证、启动参数收敛 |
| `tools/edge_browser.py` | 新增 | 统一 Edge 启动、连接、生命周期 |
| `tools/profile_lock.py` | 新增 | Profile 跨进程独占锁 |
| `tools/cdp_browser.py` | 修改 | 统一配置解析、127.0.0.1、兼容旧 CDP |
| `tools/web_topic_profile.py` | 修改 | marker v2、逐平台迁移、失败补偿和验证 |
| `web_topic_session.py` | 修改 | 统一使用 EdgeBrowserManager 和共享 Profile |
| `check_login.py` | 修改 | 预检与生产 Profile 统一，避免独立错误 Profile |
| `tests/test_cdp_browser.py` | 修改 | Edge managed/attach/isolated 回归 |
| `test/test_web_topic_profile_migration.py` | 修改 | marker v2、补迁移和失败恢复 |
| `test/test_web_topic_session.py` | 修改 | 共享 context 和 Profile 一致性 |
| `tests/test_edge_browser.py` | 新增 | Edge 路径、CDP、Profile 锁、进程所有权 |
| `tests/test_edge_login_reuse.py` | 新增 | 小红书、抖音登录态复用 |
| `docs/EDGE_LOGIN_REUSE.md` | 新增 | Edge 首次登录、配置、故障处理说明 |

注意：不要直接删除 `CDPBrowserManager`。建议通过兼容层逐步收敛，避免破坏 MediaCrawler 其他平台和既有调用方。

---

## 8. 分阶段执行计划

### Phase 0：执行前基线与备份

目标：防止覆盖本地已有修改。

步骤：

1. 检查仓库 HEAD。
2. 检查 `git status --short`。
3. 检查是否有未提交补丁。
4. 记录当前配置文件和 Profile 路径。
5. 记录 Edge 版本和实际可执行文件路径。
6. 确认 `web_topic`、`xhs`、`dy` Profile 当前占用状态。
7. 备份现有迁移 marker。
8. 不复制、不上传、不打印 Cookie 内容。

验收：

- 有明确的基线 commit。
- 工作区修改已识别。
- Profile 目录和 Edge 默认 User Data 目录没有混淆。
- 未对现有登录数据做写操作。

### Phase 1：修复 Profile 一致性

目标：预检、人工登录和生产搜索使用同一 Profile。

步骤：

1. 梳理 `Crawler.launch_browser_with_cdp()` 的管理器创建路径。
2. 明确 Profile 选择由统一配置层决定。
3. `check_login.py` 不再隐式创建平台独立 Profile。
4. `web_topic_session.py` 使用统一 Edge Profile。
5. 单平台运行也使用统一 Profile 解析规则。
6. 在启动日志输出 Profile ID 和路径摘要，不输出凭据。
7. 增加测试断言：同一平台预检与搜索得到相同 Profile ID。

验收：

- xhs 预检和 xhs 搜索使用同一个 Profile。
- dy 预检和 dy 搜索使用同一个 Profile。
- 不再出现“预检显示未登录、生产会话实际已登录”的 Profile 路径分裂。

### Phase 2：实现 EdgeBrowserManager

目标：明确使用 Edge，支持 managed 模式。

步骤：

1. 增加 Edge 路径解析。
2. 增加 `BROWSER_TYPE=edge`。
3. 增加 `EDGE_SESSION_MODE=managed`。
4. 增加专用 Edge User Data 根目录。
5. 启动 Edge 时指定 `--user-data-dir`。
6. CDP 只监听 `127.0.0.1`。
7. 记录浏览器进程 PID、Profile 路径和会话 ID。
8. 增加健康检查。
9. 增加优雅关闭。
10. 兼容现有 `CDPBrowserManager` 调用。

验收：

- Windows 环境明确启动 Microsoft Edge。
- 不会因为 Chrome 路径排在前面而误启动 Chrome。
- CDP 端口只能从本机回环访问。
- 进程清理不会结束用户日常 Edge。
- 同一 Profile 不允许两个 MediaCrawler 会话并发写入。

### Phase 3：统一登录预检

目标：登录探针使用生产同一 context。

步骤：

1. 抽取/复用 `_PlatformProbe`。
2. 预检可注入 `browser_context` 和 `page`。
3. 小红书继续调用对应生产 client。
4. 抖音继续传入 browser context。
5. 保留快手签名注入顺序。
6. 登录后执行 `update_cookies()`。
7. 登录后重新执行探针。
8. 保留 `LOGGED_IN`、`NOT_LOGGED_IN`、`CHECK_ERROR` 三态。
9. 不调用 `crawler.start()`，防止预检误触发搜索。
10. 不允许 `CHECK_ERROR` 自动进入扫码分支。

验收：

- 预检与搜索共用同一个浏览器 context。
- 小红书已登录时预检为 `LOGGED_IN`。
- 抖音已登录时预检为 `LOGGED_IN`。
- 网络故障返回 `CHECK_ERROR`，不误弹二维码。

### Phase 4：修复迁移状态机

目标：历史 0 Cookie marker 可恢复，支持增量补迁移。

步骤：

1. 将 marker 升级为 v2。
2. 读取 v1 marker 时不直接认定迁移成功。
3. 按平台执行迁移。
4. 保存 source fingerprint。
5. 分离 `snapshot_status` 和 `auth_status`。
6. 导入后运行真实平台登录探针。
7. 只有 `AUTH_VERIFIED` 才记录认证成功。
8. 某个平台失败不影响其他平台。
9. 失败平台支持再次迁移。
10. 源 Profile 变化时重新评估。
11. marker 原子写入。
12. 保证 marker 不包含任何敏感凭据。
13. 迁移前后不覆盖已验证有效的目标会话。

验收：

- 历史 marker 中 Cookie 数为 0 的平台可以重新检查。
- 小红书成功、抖音失败时，只重试抖音。
- 网络错误不会被记录成未登录。
- 快照导入成功但探针失败，不会记录 `auth_verified`。
- 重复执行不会破坏有效登录状态。

### Phase 5：Edge 专用 Profile 首次登录

目标：实现一次登录、后续持续复用。

步骤：

1. 启动专用 Edge Profile。
2. 打开小红书首页。
3. 用户手动完成首次登录。
4. 关闭或保留浏览器按会话策略处理。
5. 运行小红书登录探针。
6. 打开抖音首页。
7. 用户手动完成首次登录。
8. 运行抖音登录探针。
9. 正常关闭浏览器，确保 Profile 数据落盘。
10. 重启 MediaCrawler。
11. 再次验证两平台登录状态。

验收：

- 小红书不需要重复扫码。
- 抖音在平台会话仍有效且持久化设置允许的前提下不需要重复扫码。
- Edge 进程重启后，持久化登录状态仍能通过平台探针。
- 如果抖音 Session Cookie 已失效，必须明确要求重新登录，不得伪造成功。

### Phase 6：可选 attach 模式

目标：允许连接用户显式授权的 Edge CDP 会话。

前置条件：

- 用户明确启用 `EDGE_SESSION_MODE=attach`。
- Edge 以当前版本支持的远程调试方式启动。
- CDP 端口绑定 `127.0.0.1`。
- 目标 Profile 未被其他写进程占用。
- 用户接受 MediaCrawler 可通过 CDP 控制该浏览器标签页。

步骤：

1. 检测指定 CDP 端口。
2. 获取实际 WebSocket endpoint。
3. 验证浏览器版本和连接能力。
4. 验证 context 数量。
5. 连接失败时给出明确原因。
6. attach 模式禁止执行浏览器进程清理。
7. 退出时只断开 Playwright/CDP 客户端。
8. 不允许自动回退到未经授权的日常 Profile。

验收：

- 可以连接用户明确授权的调试 Edge。
- attach 模式不会关闭 Edge 进程。
- 连接失败时不会误启动另一份 Edge 并声称复用了原会话。
- 不满足 Chromium/Edge 版本约束时明确提示改用 managed 模式。

### Phase 7：AVE login_gate 集成

目标：保留第14期人工登录关卡，同时统一登录会话。

步骤：

1. 确认 AVE 调用的 MediaCrawler 路径。
2. 确认 supervisor 只创建一个 Edge 会话。
3. `check_login.py` 与 `web_topic_session.py` 使用同一 Profile 策略。
4. 登录后复检结果传回 login_gate。
5. `LOGGED_IN` 允许通过。
6. `NOT_LOGGED_IN` 进入人工登录。
7. `CHECK_ERROR` fail-closed。
8. 保留 `required`、`auto_on_fail`、`off` 语义。
9. 预热仍使用 `STORYLINE_LOGIN_HUMAN_GATE=off`。
10. 不让启动预热意外创建用户登录窗口。

验收：

- 真实任务需要人工登录时只打开一个 Edge 会话。
- 预热过程不打开 Edge。
- 登录成功后真实搜索复用已登录会话。
- worker 重启后 supervisor 会话行为符合既有设计。

### Phase 8：停机与进程清理

目标：只清理项目拥有的浏览器进程。

步骤：

1. 保留 `stop_production.ps1` Phase 2.5。
2. 增加 Edge managed Profile 的进程所有权识别。
3. 先发出优雅关闭请求。
4. 等待浏览器正常退出并落盘。
5. 超时后仅按精确 PID/启动记录和 Profile 路径清理。
6. attach 模式只断开连接。
7. 禁止按 `msedge.exe` 名称整体结束进程。
8. 检查 registry 和锁文件。
9. 回收已失效 owner PID 对应的过期锁。
10. 保留清理结果和错误类型日志，不记录凭据。

验收：

- 停止服务不会关闭用户日常 Edge。
- managed Profile 可以正常落盘。
- attach 模式不会关闭外部 Edge。
- 异常退出后可以识别失效锁并安全恢复。

### Phase 9：回归测试和文档

执行：

```powershell
.venv\Scripts\python.exe -m pytest tests/test_cdp_browser.py -q
.venv\Scripts\python.exe -m pytest test/test_web_topic_profile_migration.py -q
.venv\Scripts\python.exe -m pytest test/test_web_topic_session.py -q
.venv\Scripts\python.exe -m pytest tests/test_edge_browser.py -q
.venv\Scripts\python.exe -m pytest tests/test_edge_login_reuse.py -q
```

再执行相关完整测试集：

```powershell
.venv\Scripts\python.exe -m pytest tests test -q
```

如果项目实际测试目录或解释器路径不同，应以当前仓库实际环境为准，不得为了通过测试而跳过既有测试。

---

## 9. 测试矩阵

| 场景 | 预期结果 |
|---|---|
| Edge 未安装，模式=edge | 明确失败，不回退 Chrome |
| Edge 已安装，managed 模式 | 启动专用 Edge Profile |
| Edge 专用 Profile 首次运行 | 用户完成首次登录 |
| 小红书已登录 | `LOGGED_IN` |
| 抖音已登录且会话有效 | `LOGGED_IN` |
| 小红书未登录 | `NOT_LOGGED_IN` |
| 抖音 Session 已失效 | `NOT_LOGGED_IN` 或平台明确的未登录状态 |
| 网络故障 | `CHECK_ERROR` |
| 迁移源目录不存在 | `missing`，不写成功 marker |
| 迁移 Cookie 为 0 | 不直接判定登录成功 |
| marker v1 存在且 0 Cookie | 允许重新验证/补迁移 |
| 小红书迁移成功、抖音失败 | 保留小红书成功状态，仅重试抖音 |
| 两个进程同时使用同一 Profile | 第二个进程被锁拒绝 |
| managed 模式停机 | 只关闭项目拥有的 Edge |
| attach 模式停机 | 只断开 CDP，不关闭 Edge |
| 用户日常 Edge 正在运行 | 不直接复制或写入默认 Profile |
| 预热执行 | `STORYLINE_LOGIN_HUMAN_GATE=off`，零浏览器窗口 |
| 真实任务需要人工登录 | 按 `required` 语义打开 Edge 人工登录 |
| supervisor 异常退出 | 能识别失效 owner 和锁，不误杀其他 Edge |

---

## 10. 日志与安全要求

允许记录：

```text
browser_type=edge
session_mode=managed
profile_id=edge-managed
profile_path=<脱敏路径>
edge_version=<version>
cdp_host=127.0.0.1
cdp_port=<port>
platform=xhs
auth_state=LOGGED_IN
```

禁止记录：

- Cookie 明文；
- `sessionid`、`web_session` 等 Cookie 值；
- Authorization Header；
- 登录 Token；
- LocalStorage 的具体值；
- 二维码登录凭据；
- 完整 CDP WebSocket URL（包含动态 browser id 时应脱敏）。

Profile 目录属于敏感数据，必须加入忽略规则，禁止提交到 Git：

```gitignore
browser_data/
**/User Data/
**/Default/Network/Cookies
**/Local Storage/
```

不得把用户 Edge Profile、Cookie 数据库或迁移快照上传到 GitHub、日志平台或普通测试产物。

---

## 11. 回滚方案

### 11.1 配置回滚

恢复：

```python
CDP_CONNECT_EXISTING = False
SAVE_LOGIN_STATE = True
```

并切换到现有 MediaCrawler 独立 Profile。

### 11.2 代码回滚

- 新增的 `EdgeBrowserManager` 可通过兼容入口停用。
- `CDPBrowserManager` 保持原实现可用。
- `web_topic_profile.py` 保留 v1 marker 只读兼容能力。
- 不删除历史 Profile。
- 不自动覆盖或清空 `cdp_web_topic_user_data_dir`。
- 不删除用户日常 Edge Profile。

### 11.3 数据回滚

- 修改 marker 前备份原文件。
- 不对原始 Edge Profile 做写入。
- 不在迁移失败时删除源 Profile。
- 不把迁移后的目标 Profile 当作唯一备份。

---

## 12. 完成标准

只有同时满足以下条件，才能认为本任务完成：

1. MediaCrawler 明确使用 Microsoft Edge。
2. 小红书与抖音共享统一的会话管理入口。
3. 预检和生产搜索使用同一个 Profile/context 策略。
4. 首次登录后，Edge 专用 Profile 可以跨 MediaCrawler 重启复用登录状态。
5. 登录状态由平台 client 探针确认，而不是 Cookie 数量确认。
6. 历史 0 Cookie marker 可以恢复。
7. 迁移失败不会永久阻止重试。
8. 进程清理不会关闭用户日常 Edge。
9. attach 模式不会擅自关闭外部浏览器。
10. 启动预热继续零浏览器窗口。
11. 真实任务仍保留第14期 `required` 人工登录关卡。
12. 全部新增测试和原有相关回归测试通过。
13. 没有 Cookie、Token 或用户 Profile 敏感数据进入 Git。
14. 文档明确区分“日常默认 Profile 直接复用”和“Edge 专用 Profile 持久复用”。

---

## 13. 建议执行顺序与范围控制

推荐顺序：

```text
Phase 0
  -> Phase 1 Profile 一致性
  -> Phase 2 EdgeBrowserManager
  -> Phase 3 登录预检统一
  -> Phase 4 迁移状态机
  -> Phase 5 Edge 专用 Profile 首次登录
  -> Phase 7 AVE 集成
  -> Phase 8 进程清理
  -> Phase 9 回归
```

Phase 6 attach 模式属于可选增强，不应阻塞 managed 模式交付。

### 最终推荐

第一阶段先交付：

- Edge 专用 Profile；
- 一次登录、持续复用；
- 小红书和抖音共享会话；
- 预检/生产 Profile 一致；
- 迁移 marker 修复；
- 启动静默化与停机安全边界不回退。

第二阶段再单独验证日常 Edge 默认 Profile 的 CDP attach 可行性。

**不建议把“直接复制日常 Edge 的 Cookies 数据库”作为交付方案。** 这既不能保证跨 Profile 解密成功，也不能保证平台服务端继续认可会话，并且会增加用户日常浏览器数据损坏和泄露风险。
