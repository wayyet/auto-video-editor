# console-5a2e9347f59a「网页话题检索」登录闸门失败根因分析

> 分析日期：2026-12-07
> 对象：Thread ID `console-5a2e9347f59a`，run_id `run-7f13d59664cf`
> 现象：`01 · 网页话题检索` 红标「执行失败」，说明为「MediaCrawler 登录预检未通过: 小红书(xhs), 抖音(dy), 快手(ks), B站(bili); 预检未完成(锁占用/超时/运行时异常,不是登录过期;见 failure_category/failure_code)；已阻断平台链与 Bing 回退」，且**全程没有任何可供扫码的桌面浏览器窗口弹出**。
> 仓库：`C:\Users\wayyet\Downloads\开发代码\kuaishou\auto-video-editor`，HEAD `76a4c09`

---

## 0. 结论摘要（TL;DR）

**MediaCrawler 的 `.venv\Scripts\python.exe` 是一个 uv 生成的「trampoline（跳板）可执行文件」，它指向的基础解释器 `C:\Users\wayyet\AppData\Roaming\uv\python\cpython-3.11-windows-x86_64-none` 已经不存在（整个 `%APPDATA%\uv` 目录都被删除，本机也没有任何 Python 3.11）。因此登录闸门启动单浏览器会话子进程时，子进程 0 秒内就以 exit 1 退出、stdout 立刻 EOF，会话握手拿不到 `ready` 消息，闸门直接判定 `CHECK_ERROR / runtime / LOGIN_CHECK_FAILED`，四个平台全部失败，并在启动浏览器之前的最后一米被阻断 —— 这就是「没有弹窗」的原因。**

一句话区分：**不是登录态问题，不是桌面/权限问题，也不是 MediaCrawler 路径配置问题；是「MediaCrawler 运行环境里的 Python 解释器已经坏了」的运行时问题。**

- 决定性证据 1：产物 `diagnostics.login_preflight.results[*].elapsed_ms = 0`、`login_attempted = false`、`browser_session.launch_count = 0`、`startup_error = true`。
- 决定性证据 2：手工按同样命令启动子进程，stderr 逐字报 `error: uv trampoline failed to spawn Python child process` / `Caused by: entity not found (os error 2)`，退出码 1，stdout 为空。
- 决定性证据 3：`MediaCrawler\.venv\pyvenv.cfg` 的 `home` 指向 `C:\Users\wayyet\AppData\Roaming\uv\python\cpython-3.11-windows-x86_64-none`，该目录不存在；`where uv` 也找不到 uv。
- 闸门行为正确：fail-closed，不跑平台链、不回退 Bing。红标是如实反映故障，不是误报。
- 上一次（`console-1f75368d8732`）的「安装根目录不存在」已经被 12-07 的 `76a4c09` 修好（本次 `mc_revision` 能读出 `09ed1ec62d88`、`preflight_install` 返回 `(True, '', '')`），本次暴露的是**下一层故障**：解释器文件在、但跑不起来。

---

## 1. 现场证据

### 1.1 任务事实

| 字段 | 值 |
| --- | --- |
| `console_run.json` 创建时间 | `2026-12-07T13:11:52Z`（北京 21:11:52） |
| `run_id` | `run-7f13d59664cf` |
| 输入 | `media_0004.mov`（28.7 MB）、`media_0003.mov`（30.9 MB） |
| 终态 | `status = cancelled`（13:17:17 用户请求取消，13:17:28 收敛） |
| 检索节点落盘时间 | `searched_at = 2026-12-07T13:16:23Z` |

### 1.2 检索产物（`outputs/console-5a2e9347f59a/storyline/search_web_topic.json`）

| 字段 | 值 |
| --- | --- |
| `status` | `failed` |
| `error_code` | `LOGIN_GATE_FAILED` |
| `engine` | `MediaCrawler(小红书)` |
| `searched_at` | `2026-12-07T13:16:23+00:00` |
| `diagnostics.login_preflight.verdict` | `failed` |
| `diagnostics.login_preflight.elapsed_ms` | **5** |
| `platform_chain` | `["xhs","dy","ks","bili"]` |

逐平台结果：

| platform | state | login_attempted | elapsed_ms | failure_category | failure_code | message |
| --- | --- | --- | --- | --- | --- | --- |
| xhs | `CHECK_ERROR` | false | 0 | `runtime` | `LOGIN_CHECK_FAILED` | MediaCrawler single-browser session startup failed: MediaCrawler session stdout closed |
| dy | `CHECK_ERROR` | false | 0 | `runtime` | `LOGIN_CHECK_FAILED` | 同上 |
| ks | `CHECK_ERROR` | false | 0 | `runtime` | `LOGIN_CHECK_FAILED` | 同上 |
| bili | `CHECK_ERROR` | false | 0 | `runtime` | `LOGIN_CHECK_FAILED` | 同上 |

`browser_session`：

```json
{
  "mode": "single",
  "session_id": "bb4378cb7f784f4eaf6039b9265051b8",
  "launch_count": 0,
  "closed": true,
  "startup_error": true,
  "cleanup_ms": 1015,
  "mc_revision": "09ed1ec62d88",
  "failure_category": "runtime",
  "failure_code": "LOGIN_CHECK_FAILED"
}
```

**读法**：`elapsed_ms=0` + `login_attempted=false` + `launch_count=0` ⇒ 浏览器连「启动」这一步都没进入；四平台共用同一个会话，所以四行错误完全相同，不是四个独立故障。

### 1.3 对照线（英文检索）

`search_web_topic_en.json`：`status=no_results`、`engine=ReachMCP(海外检索)`、`message="reach-mcp returned no items"`（13:16:33Z）。与截图 `01B 检索完成·未找到结果` 一致，说明海外检索链路本身没坏，**故障只在 MediaCrawler 这条中文线**。

---

## 2. 执行链路逐节点核对

```
节点 storyline_search_web_topic（中文线，production 平台链 xhs→dy→ks→bili）
 │
 ├─ 1. 缓存检查            ✅ 通过（mc_revision 可读=09ed1ec62d88，缓存未命中，进入真实调用）
 ├─ 2. 安装预检            ✅ 通过（preflight_install 只校验"文件是否存在"）
 │      mediacrawler_client.py:270-320  root.is_dir / main.py / .venv python / 两个脚本
 ├─ 3. 获取会话锁          ✅ 未触发（无锁文件；若锁忙会是 category=lock + SESSION_LOCK_BUSY）
 ├─ 4. 获取 CDP 锁(9222)   ✅ 未触发（同上）
 ├─ 5. Popen 子进程        ✅ 启动成功（exe 文件存在，OSError 分支未命中）
 │      mediacrawler_client.py:1225  .venv\Scripts\python.exe web_topic_session.py --parent-pid <pid>
 ├─ 6. 子进程握手 ready    ❌ 失败 ← 断点在这里
 │      web_topic_session.py 进程 0 秒内 exit 1，stdout 立刻 EOF
 │      _read_stdout 立即 put(None) → _wait_message 返回 "session stdout closed"
 ├─ 7. 启动浏览器 + 打开二维码页面   ⛔ 从未执行（launch_count=0）
 ├─ 8. 逐平台扫码复检      ⛔ 从未执行（login_attempted=false）
 └─ 9. 平台检索链 / Bing 回退        ⛔ 按 fail-closed 主动阻断
```

关键代码位置：

| 环节 | 文件:行 | 行为 |
| --- | --- | --- |
| 放弃子进程启动 | `storyline_capabilities/mediacrawler_client.py:1225-1234` | `subprocess.Popen(...)`：exe 存在即成功，不检测能否运行 |
| stdout EOF → 失败 | `mediacrawler_client.py:1080-1094`、`1141` | 读线程遇到 EOF 放入 `None` 哨兵；`_wait_message` 返回 `"MediaCrawler session stdout closed"` |
| 记录为 runtime | `mediacrawler_client.py:1265-1272` | `MC_FAILURE_CATEGORY_RUNTIME` + `LOGIN_CHECK_FAILED` |
| 闸门立即短路 | `mediacrawler_client.py:1333-1343` | 会话已启动失败 → 直接返回 `CHECK_ERROR`，**不发送任何 command** |
| 闸门逐平台循环 | `storyline_capabilities/search_web_topic.py:1578-1640` | 四平台全部非 `LOGGED_IN` → `failed_platforms` 四项 |
| fail-closed | `search_web_topic.py:1641-1660` | `verdict != pass` → `LOGIN_GATE_FAILED`，不跑链、不回退 Bing |
| 浏览器启动点 | `MediaCrawler/web_topic_session.py:269-293` | `launch_and_connect()` → `launch_count=1` → 发 `ready`；**这些都发生在子进程活下来的前提下** |

---

## 3. 四类假设逐一排除

| 假设 | 判定 | 依据 |
| --- | --- | --- |
| **A. 登录弹窗未触发（逻辑分支没走到）** | ✅ **现象成立，但是结果不是原因** | `login_attempted=false`、`launch_count=0`。`verify_login` 在 `_startup_error` 非空时直接返回（`mediacrawler_client.py:1333`），连 `verify_login` 命令都没发出去，不存在"该弹窗却没弹"的分支问题 |
| **B. 桌面环境 / 权限限制（无法显示窗口）** | ❌ 排除 | 窗口根本没被请求创建（`launch_count=0`）。若真是会话隔离/权限问题，进程会活着但浏览器拉不起来，表现为 `launch_count=0` + `startup_error` 的**超时**（`startup_timeout_seconds=420`）而不是 5ms 内 EOF |
| **C. 会话状态异常（cookie 失效 / 会话崩）** | ⚠️ 部分成立：崩在**子进程启动**，不是登录态 | 子进程 exit 1，stdout 立刻关闭。若是"未登录"，应出现 `state=NOT_LOGGED_IN` + `login_attempted=true`（会弹二维码），与本次 `CHECK_ERROR/elapsed_ms=0` 明确不同 |
| **D. 连接配置问题（MC 安装路径 / CDP 端口 / 锁）** | ❌ 排除 | 路径已修好：`root` 存在、`preflight_install=(True,'','')`、`mc_revision=09ed1ec62d88`（能读 `.git` 说明目录真实可用）。锁类失败会给出 `category=lock` + `SESSION_LOCK_BUSY/CDP_LOCK_BUSY`，本次是 `category=runtime` |

---

## 4. 根因：MediaCrawler 的 Python 解释器已失效（uv trampoline 断链）

### 4.1 现场复现（逐字输出）

在 MediaCrawler 根目录，用闸门完全相同的命令启动子进程（把 parent-pid 换成一个不存在的值，stdin 喂空）：

```bash
cd "C:\Users\wayyet\Downloads\开发代码\kuaishou\MediaCrawler"
.venv/Scripts/python.exe web_topic_session.py --parent-pid 999999 < /dev/null
```

实测：

```text
EXIT=1
STDOUT: （空）
STDERR:
error: uv trampoline failed to spawn Python child process
  Caused by: entity not found (os error 2)
```

连 `python.exe -V` 都是同样的报错：

```text
$ .venv/Scripts/python.exe -V
error: uv trampoline failed to spawn Python child process
  Caused by: entity not found (os error 2)
```

### 4.2 断链的位置

`MediaCrawler\.venv\pyvenv.cfg`：

```ini
home = C:\Users\wayyet\AppData\Roaming\uv\python\cpython-3.11-windows-x86_64-none
implementation = CPython
uv = 0.13.9
version_info = 3.11
include-system-site-packages = false
prompt = mediacrawler
```

核对结果：

| 检查项 | 结果 |
| --- | --- |
| `C:\Users\wayyet\AppData\Roaming\uv\python\cpython-3.11-windows-x86_64-none` | ❌ 不存在（`AppData\Roaming\uv` 整个目录都没有） |
| `where uv` | ❌ 找不到 uv（机器上已无 uv 命令） |
| 其他 Python 3.11 | ❌ 无（`C:\Users\wayyet\AppData\Local\Programs\Python` 不存在；`where python` 只有 `.workbuddy` 的 3.13.12 与 WindowsApps 商店占位） |
| `MediaCrawler\.venv\Scripts\python.exe` | ✅ 文件在（46,592 字节的 uv trampoline），但跳板目标已消失 |
| `.venv\Lib\site-packages` | ✅ 依赖完好（cp311 二进制、playwright 1.61.0 都在） |

**所以：venv 的"壳"还在，里面的"发动机"被卸载了。** 这是典型的 uv 托管解释器被清理后的残留 venv。

### 4.3 为什么命中 `LOGIN_CHECK_FAILED` 而不是"启动失败"

`Popen` 只负责"把 exe 拉起来"，exe 存在即成功（`OSError` 分支未命中），所以不会走到 `LAUNCH_FAILED`；真正的死亡发生在子进程内部并立刻关闭 stdout，于是唯一可观测信号就是 `stdout closed`，被归类为 `runtime / LOGIN_CHECK_FAILED`。**这也是为什么提示文字里看不出「uv trampoline」——真实 stderr 被丢弃了**（见 §6）。

---

## 5. 为什么"应该弹窗"的地方一片安静

MediaCrawler 的浏览器配置决定了：**只要解释器活着，就一定会弹出一个真实的桌面窗口**（不是无头）：

```text
MediaCrawler\config\base_config.py:59   ENABLE_CDP_MODE = True
MediaCrawler\config\base_config.py:73   CDP_HEADLESS = False
MediaCrawler\config\base_config.py:69   CUSTOM_BROWSER_PATH = ""
MediaCrawler\config\base_config.py:63   CDP_DEBUG_PORT = 9222
```

- 本机没有 Chrome，但有 Edge：`C:\Program Files (x86)\Microsoft\Edge\Application\msedge.exe`；`tools/browser_launcher.py:57-70` 的探测列表包含该路径，会以独立 profile 启动 Edge 并占用 9222 端口。
- 该窗口由 `web_topic_session.py:269 launch_and_connect()` 创建，随后才 `ready=True` 并发 `ready`（`:291-293`）。
- 本次 `launch_count=0` ⇒ 这行代码没被执行 ⇒ 窗口不存在是**必然**，不是"弹窗失败"。

结论：用户看到的"没弹窗"与"登录预检未通过"是同一件事的两面，**不是两个待查问题**。

---

## 6. 诊断缺口（为什么错误提示不够"可行动"）

| 缺口 | 位置 | 影响 | 建议 |
| --- | --- | --- | --- |
| 安装预检只验"文件存在" | `mediacrawler_client.py:300-305`（`_resolve_python_exe` 只做 `is_file()`） | 解释器坏了也能"预检通过"，把错误推到更靠后的会话启动阶段，用户看到的是"预检未完成"这种模糊措辞 | 加 5s 超时的解释器冒烟：`python.exe -V`，失败映射 `VENV_PYTHON_BROKEN` + `category=configuration`，提示"请修复 MediaCrawler venv" |
| 启动失败丢弃 stderr | `mediacrawler_client.py:1333-1343`（只返回 `_startup_error[1]`，未带 `_stderr_tail()`） | 真正原因（`uv trampoline failed...`）不进产物、不进前端，排障只能靠手工复现 | 该分支补 `diagnostics["stderr_tail"] = self._stderr_tail()` |
| 顶层错误码不区分 | `search_web_topic.py:1641` 统一 `LOGIN_GATE_FAILED` | 配置/环境/锁/超时/登录全挤在一个出口 | 可选：会话启动失败单独出 `MC_SESSION_START_FAILED`，前端提示改为"运行环境故障" |

---

## 7. 与上一次失败（console-1f75368d8732）的关系

| 维度 | console-1f75368d8732（12-06） | console-5a2e9347f59a（本次，12-07） |
| --- | --- | --- |
| 报错文案 | 「安装根目录不存在: `C:\Users\wayyet\OneDrive\...\MediaCrawler`」 | 「session stdout closed」 |
| `failure_category` | 旧产物无该字段（配置类） | `runtime` |
| `mc_revision` | `unknown`（读不到 `.git`） | `09ed1ec62d88`（能读到） |
| `preflight_install` | 失败（根目录不存在） | `(True, '', '')` 通过 |
| 结论 | 路径配置错误 | **路径已修好**，故障下沉到解释器层 |

⇒ `76a4c09`（默认路径按仓库相对推导）**已生效且有效**；本次不是同一个 bug 复发，不要再去改路径。

---

## 8. 修复方案

### 8.1 方案 A（推荐，确定性）：装回 uv + Python 3.11，重建 MediaCrawler venv

依赖不变（`uv.lock` 在，`pyproject.toml` 在），所以重建是安全的：

```powershell
# 0) 需要外网时先走本机代理
$env:HTTPS_PROXY = "http://127.0.0.1:3067"
$env:HTTP_PROXY  = "http://127.0.0.1:3067"

# 1) 用本机已有的 3.13 解释器安装 uv
& "C:\Users\wayyet\.workbuddy\binaries\python\versions\3.13.12\python.exe" -m pip install -U uv

# 2) 装回 uv 托管的 CPython 3.11（MediaCrawler\.python-version = 3.11）
& "C:\Users\wayyet\.workbuddy\binaries\python\versions\3.13.12\Scripts\uv.exe" python install 3.11

# 3) 在 MediaCrawler 根目录重建 venv 并同步依赖（严格按 uv.lock）
cd "C:\Users\wayyet\Downloads\开发代码\kuaishou\MediaCrawler"
& "C:\Users\wayyet\.workbuddy\binaries\python\versions\3.13.12\Scripts\uv.exe" sync --frozen

# 4) 冒烟
& ".\.venv\Scripts\python.exe" -V
& ".\.venv\Scripts\python.exe" -c "import playwright, httpx, config; print('imports ok')"
```

> 说明：第 1 步若 `Scripts\uv.exe` 未出现，改用 `python -m uv` 调用同一条命令。第 3 步若担心锁文件漂移，可去掉 `--frozen`（会按 `pyproject.toml` 重新解析）。
> **不建议只改 `pyvenv.cfg` 的 `home`**：uv trampoline 的目标解释器不是仅由该文件决定，改完可能仍然报同样的 `os error 2`，白折腾一轮。

### 8.2 方案 B（可选加固，需评审后改代码）

1. `preflight_install()` 增加解释器可执行性探测（见 §6），把"文件在但跑不起来"提前暴露成配置类错误。
2. `verify_login()` 启动失败分支补 `stderr_tail`，让前端/产物直接看到 `uv trampoline failed to spawn Python child process`。
3. 可选新增顶层错误码 `MC_SESSION_START_FAILED`，把"环境坏"与"要扫码"彻底分开。

### 8.3 生效前提

`STORYLINE_WEB_TOPIC_MC_*` 是 import 期常量，改完必须按 `restart-video-editor` 的 6 步流程重启服务，新任务才会读到新环境。**不要**用 `-CleanState` / `-CleanHeartbeat` / `-RemoveContainers`。

---

## 9. 验证清单

1. `.venv\Scripts\python.exe -V` → 输出 `Python 3.11.x`（不再报 trampoline）。
2. `.venv\Scripts\python.exe -c "import playwright, httpx, config; print('ok')"` → `ok`。
3. `preflight_install(root, require_login_script=True, require_session_script=True)` → `(True, '', '')`，且解释器冒烟通过。
4. 新建任务（**不要**覆盖 `console-5a2e9347f59a`），观察新产物：
   - `login_preflight.results[*].state` 不再是 `CHECK_ERROR`；
   - `browser_session.launch_count >= 1`；
   - 桌面上出现 Edge 窗口；若未登录，应出现 `state=NOT_LOGGED_IN` + `login_attempted=true`。
5. 平台链是 `xhs→dy→ks→bili` 四个平台，最坏情况要在同一个窗口里依次扫码 4 次；首次验收建议只关注 `xhs` 是否走通，成功后再补齐其余平台。
6. 回归：`pytest tests/unit/test_mediacrawler_client.py tests/unit/test_mediacrawler_install_preflight.py tests/unit/test_storyline_search_web_topic_mc.py tests/unit/nodes/test_node_search_web_topic.py`。

---

## 10. 顺带说明：本次任务为什么停在 `03 等待生成`

`console_run.json` 显示 `status=cancelled`：`cancel_requested_at=13:17:17`、`attempts[0].exit_code=130`。`events.jsonl` 里两次 `agent_session` 均为 `returncode=70 / RUNTIME_SHUTDOWN_FAILED`（13:14:31 与 13:16:50），与检索失败**不是同一件事**（该缺陷在 `console-1f75368d8732` 已记录，属独立线）。本次检索失败是**软失败**：英文线继续跑完，`02 文案模板推荐` 正常完成。

---

## 11. 附录：复现命令

```bash
# 1) 查看失败现场
cd "C:\Users\wayyet\Downloads\开发代码\kuaishou\auto-video-editor"
.venv/Scripts/python.exe -c "import json;d=json.load(open('outputs/console-5a2e9347f59a/storyline/search_web_topic.json',encoding='utf-8'));print(d['error_code']);print(d['diagnostics']['login_preflight']['browser_session']);[print(r['platform'],r['state'],r['elapsed_ms'],r['failure_category'],r['failure_code']) for r in d['diagnostics']['login_preflight']['results']]"

# 2) 复现解释器故障（关键）
cd "C:\Users\wayyet\Downloads\开发代码\kuaishou\MediaCrawler"
.venv/Scripts/python.exe -V

# 3) 复现安装预检（会返回 True，说明预检有盲区）
cd "C:\Users\wayyet\Downloads\开发代码\kuaishou\auto-video-editor"
.venv/Scripts/python.exe -c "import config;from storyline_capabilities import mediacrawler_client as mc;r=config.STORYLINE_WEB_TOPIC_MC_PROJECT_ROOT;print(mc.preflight_install(r,require_login_script=True,require_session_script=True))"
```
