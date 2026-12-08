# console-5a2e9347f59a「网页话题检索」登录闸门失败：复核报告与设计执行计划

> 文档版本：v2.0  
> 编写日期：2026-12-07  
> 对应故障任务：`console-5a2e9347f59a`  
> 对应 `run_id`：`run-7f13d59664cf`  
> 项目仓库：`wayyet/auto-video-editor`  
> 源码核对基线：`76a4c09`（附件所记录的 HEAD）  
> 当前状态：**根因有充分证据支持；环境修复尚待执行；代码加固尚待实施**

---

## 0. 执行摘要

### 0.1 最终判断

本次 `01 · 网页话题检索` 失败的直接原因是：**MediaCrawler 虚拟环境中的 `.venv\Scripts\python.exe` 文件虽然存在，但它所依赖的 uv 托管 CPython 3.11 解释器目录已经不存在，导致 uv trampoline 无法启动 Python 子进程。**

本机记录的直接证据是：

```text
error: uv trampoline failed to spawn Python child process
  Caused by: entity not found (os error 2)
```

该故障发生在 MediaCrawler 单浏览器会话子进程启动阶段，早于浏览器创建和登录态检查。因此，本次没有弹出 Edge/浏览器窗口是上述启动故障的结果，不是独立的扫码 UI 故障。

### 0.2 关键链路

```text
storyline_search_web_topic
  └─ MediaCrawler 安装预检
       └─ 只检查 python.exe 文件存在 → 误判通过
            └─ Popen 创建 uv trampoline 进程 → OS 层进程创建成功
                 └─ trampoline 找不到其基础 CPython 3.11 → 立即退出，exit 1
                      └─ stdout EOF，未收到 ready
                           └─ launch_count = 0
                                └─ verify_login 返回 CHECK_ERROR
                                     └─ 登录闸门返回 LOGIN_GATE_FAILED
                                          └─ 不执行平台检索链，不回退 Bing
```

### 0.3 修复决策

| 项目 | 决策 | 说明 |
|---|---|---|
| 现场恢复 | **优先执行** | 恢复 Python 3.11，备份并隔离旧 `.venv`，按锁文件重建环境 |
| 安装预检 | **必须加固** | 从“文件存在检查”升级为“可执行性、版本、关键依赖冒烟检查” |
| 启动错误诊断 | **必须加固** | 启动失败分支必须记录脱敏 stderr、returncode 和进程状态 |
| 错误分类 | **必须完善** | 将环境损坏、会话启动失败、登录未通过分开表达；保留既有顶层接口兼容性 |
| fail-closed | **保留** | 登录闸门未通过时不执行平台链、不回退 Bing，避免绕过登录前置约束 |
| 历史任务 | **不覆盖** | 使用新任务验收，不重写 `console-5a2e9347f59a` 旧产物 |
| 其他故障 | **独立跟踪** | `RUNTIME_SHUTDOWN_FAILED` / Worker 退出码 130 不并入本次 Python 根因 |

### 0.4 本文执行边界

本文提供可执行步骤和代码修改要求，**不代表已在用户机器上执行修复**。执行前应确认没有正在使用 MediaCrawler 的任务；禁止删除旧 `.venv`，先重命名保留。禁止使用 `-CleanState`、`-CleanHeartbeat`、`-RemoveContainers` 等会扩大影响面的清理参数。

---

## 1. 审查范围、证据分级与限制

### 1.1 审查对象

| 对象 | 版本或路径 | 用途 |
|---|---|---|
| 原始分析文档 | `console-5a2e9347f59a_web_topic_login_gate_failed_analysis.md` | 现场事实、命令、根因和原方案 |
| 项目仓库 | `wayyet/auto-video-editor` | 核对适配器、登录闸门和单测实现 |
| 项目源码基线 | `76a4c09` | 避免把移动分支的后续改动误当成故障当时的代码 |
| MediaCrawler 安装目录 | `C:\Users\wayyet\Downloads\开发代码\kuaishou\MediaCrawler` | 外部安装副本，不等同于项目仓库内代码 |
| 本次任务产物 | `outputs/console-5a2e9347f59a/storyline/search_web_topic.json` | 核对失败分类、计时和浏览器会话诊断 |
| 本次控制台运行记录 | `console_run.json`、`events.jsonl` | 核对任务取消和 Agent/Worker 独立异常 |

### 1.2 证据等级

本文使用以下标识，避免把现场陈述、仓库代码和推断混为一谈：

- **A：源码已核对**：在 `wayyet/auto-video-editor` 的 `76a4c09` 版本中核对了相应函数或测试。
- **B：附件记录的本机实测**：原分析文档提供了命令输出、文件内容或任务产物字段；本文未在用户机器上重新运行。
- **C：逻辑推导**：由 A/B 级证据推导出的结论。
- **D：待现场复验**：当前材料不足以确定，必须在修复或重新运行时验证。

### 1.3 已核对的项目源码

| 文件 | 核对结论 | 参考位置 |
|---|---|---|
| `storyline_capabilities/mediacrawler_client.py` | `preflight_install()` 只检查目录、脚本和解释器文件是否存在；`MCWebTopicSession._start()` 启动子进程并等待 `ready`；启动失败提前返回；`verify_login()` 的启动失败早退分支没有写入 `stderr_tail` | [76a4c09 源码](https://github.com/wayyet/auto-video-editor/blob/76a4c09/storyline_capabilities/mediacrawler_client.py) |
| `storyline_capabilities/search_web_topic.py` | 登录闸门逐平台检查；任一平台不是 `LOGGED_IN` 就返回 `LOGIN_GATE_FAILED`；该分支在平台检索循环之前返回 | [76a4c09 源码](https://github.com/wayyet/auto-video-editor/blob/76a4c09/storyline_capabilities/search_web_topic.py) |
| `tests/unit/test_mediacrawler_install_preflight.py` | 测试桩把 `python.exe` 创建为空文件；当前预检测试只证明“路径存在”即可通过，没有覆盖解释器不可运行 | [76a4c09 测试](https://github.com/wayyet/auto-video-editor/blob/76a4c09/tests/unit/test_mediacrawler_install_preflight.py) |
| `tests/unit/test_mediacrawler_client.py` | 已覆盖基本预检、路径缺失、锁、输出脱敏等行为；尚需补充解释器可执行性相关测试 | [76a4c09 测试](https://github.com/wayyet/auto-video-editor/blob/76a4c09/tests/unit/test_mediacrawler_client.py) |

### 1.4 外部目录的核验限制

MediaCrawler 安装目录是项目仓库以外的本机副本。当前可访问的 `auto-video-editor` 仓库没有包含附件所述的整个 `MediaCrawler` 外部目录。因此，下列项目只能视为附件提供的本机证据，不能声称已通过仓库源码独立复核：

- `MediaCrawler/web_topic_session.py` 的实际内容和行号；
- `MediaCrawler/config/base_config.py` 中 `ENABLE_CDP_MODE`、`CDP_HEADLESS`、`CUSTOM_BROWSER_PATH`、`CDP_DEBUG_PORT` 的当前值；
- `MediaCrawler/tools/browser_launcher.py` 的 Edge 探测列表；
- 外部目录中的 `.python-version`、`pyproject.toml`、`uv.lock` 是否仍与附件一致；
- 本机 `%APPDATA%\uv`、Python 安装路径、Edge 安装路径的当前状态。

**执行前必须在本机再次检查上述文件和路径。**不要把外部 MediaCrawler 目录的历史状态当成当前实时状态。

---

## 2. 现场事实与根因证据

### 2.1 任务信息

| 字段 | 值 |
|---|---|
| `console_run.json` 创建时间 | `2026-12-07T13:11:52Z`（UTC+8：2026-12-07 21:11:52） |
| `run_id` | `run-7f13d59664cf` |
| 输入视频 | `media_0004.mov`（28.7 MB）、`media_0003.mov`（30.9 MB） |
| 最终状态 | `cancelled` |
| 用户取消时间 | `2026-12-07T13:17:17Z` |
| 任务收敛时间 | `2026-12-07T13:17:28Z` |
| 检索产物写入时间 | `2026-12-07T13:16:23Z` |

注意：任务最终为 `cancelled`，不等于所有前序节点都因取消失败。网页话题检索在用户取消前已经产生了独立的失败产物。

### 2.2 中文网页检索产物

文件：

```text
outputs/console-5a2e9347f59a/storyline/search_web_topic.json
```

核心字段：

| 字段 | 记录值 |
|---|---|
| `status` | `failed` |
| `error_code` | `LOGIN_GATE_FAILED` |
| `engine` | `MediaCrawler(小红书)` |
| `diagnostics.login_preflight.verdict` | `failed` |
| `diagnostics.login_preflight.elapsed_ms` | `5` |
| `platform_chain` | `xhs → dy → ks → bili` |

逐平台记录：

| platform | state | login_attempted | elapsed_ms | failure_category | failure_code |
|---|---|---:|---:|---|---|
| `xhs` | `CHECK_ERROR` | `false` | `0` | `runtime` | `LOGIN_CHECK_FAILED` |
| `dy` | `CHECK_ERROR` | `false` | `0` | `runtime` | `LOGIN_CHECK_FAILED` |
| `ks` | `CHECK_ERROR` | `false` | `0` | `runtime` | `LOGIN_CHECK_FAILED` |
| `bili` | `CHECK_ERROR` | `false` | `0` | `runtime` | `LOGIN_CHECK_FAILED` |

共用浏览器会话诊断：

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

解释：`login_attempted=false` 表示没有进入实际登录检查；`launch_count=0` 表示浏览器启动流程没有完成或没有被调用；四个平台共享一个会话启动过程，因此四行相同的错误不能解释为四个独立账号都掉线。`elapsed_ms=0` 是毫秒整数记录值，可能代表耗时不足 1 毫秒或被整数截断，不应把它理解为物理时间绝对为零。

### 2.3 解释器失效的本机证据

附件记录的复现结果：

```text
EXIT=1
STDOUT: （空）
STDERR:
error: uv trampoline failed to spawn Python child process
  Caused by: entity not found (os error 2)
```

连下面的命令也无法正常运行：

```powershell
& ".\.venv\Scripts\python.exe" -V
```

附件记录的 `MediaCrawler\.venv\pyvenv.cfg`：

```ini
home = C:\Users\wayyet\AppData\Roaming\uv\python\cpython-3.11-windows-x86_64-none
implementation = CPython
uv = 0.13.9
version_info = 3.11
include-system-site-packages = false
prompt = mediacrawler
```

附件记录的环境检查：

| 检查项 | 记录结果 |
|---|---|
| `C:\Users\wayyet\AppData\Roaming\uv\python\cpython-3.11-windows-x86_64-none` | 不存在 |
| `%APPDATA%\uv` | 整个目录不存在 |
| `where uv` | 找不到 uv 命令 |
| 其他 Python 3.11 | 未找到 |
| `MediaCrawler\.venv\Scripts\python.exe` | 文件存在，46,592 字节 |
| `.venv\Lib\site-packages` | 目录和 CPython 3.11 依赖文件仍在 |
| Python 3.13.12 | 附件记录为本机可用解释器 |

由此可得：虚拟环境中的启动器仍然存在，但它引用的基础解释器目录已经消失。这不是简单的 `pyvenv.cfg` 文本错误，不能只把 `home` 字段改成另一个 Python 路径来修复。

### 2.4 仓库源码核对结果

在 `76a4c09` 中核对到以下实现事实：

1. `_resolve_python_exe()` 只通过 `Path.is_file()` 查找 `.venv/Scripts/python.exe` 或 `.venv/bin/python`。
2. `preflight_install()` 检查根目录、`main.py`、虚拟环境 Python 文件和按需脚本是否存在；没有启动解释器验证其可执行性。
3. `MCWebTopicSession._start()` 在安装预检和锁检查通过后调用 `subprocess.Popen(...)`。`Popen` 不抛异常，只说明操作系统成功创建了该启动器进程，不代表启动器内部依赖的 Python 子解释器也能成功启动。
4. 会话启动后，父进程等待协议消息 `ready`。stdout 读线程遇到 EOF 会放入结束哨兵，等待函数返回 `MediaCrawler session stdout closed`。
5. `_start()` 将该失败归为 `runtime / LOGIN_CHECK_FAILED`，设置 `startup_error=true`。
6. `verify_login()` 在 `_startup_error` 非空时直接返回 `CHECK_ERROR`，`login_attempted` 保持 `false`。此早退分支没有附加 `stderr_tail`。
7. `search_web_topic.py` 将登录闸门失败构造为 `LOGIN_GATE_FAILED` 并直接返回，平台搜索循环和后续 Bing 回退不会执行。

这与附件中记录的 `launch_count=0`、`login_attempted=false`、`stdout closed` 和 `LOGIN_GATE_FAILED` 相互吻合。

---

## 3. 故障链路与假设排除

### 3.1 逐节点故障链路

| 步骤 | 环节 | 现场表现 | 判断 |
|---:|---|---|---|
| 1 | 缓存检查 | `mc_revision=09ed1ec62d88`，缓存未命中 | 通过，进入真实调用 |
| 2 | 安装预检 | 根目录、`main.py`、`.venv\Scripts\python.exe` 和会话脚本存在 | 预检通过，但检查不充分 |
| 3 | 会话锁 | 附件未记录锁占用错误 | 没有锁冲突证据 |
| 4 | CDP 锁 | 附件未记录锁占用错误 | 没有 CDP 锁冲突证据 |
| 5 | `Popen` | 没有进入 `OSError` 启动失败分支 | OS 层创建了启动器进程 |
| 6 | 会话握手 | 子进程快速退出，stdout EOF，未收到 `ready` | **直接故障点** |
| 7 | 浏览器创建 | `launch_count=0` | 未进入浏览器创建阶段 |
| 8 | 登录检查 | `login_attempted=false` | 没有发出登录检查命令 |
| 9 | 平台搜索/Bing | 登录闸门失败后提前返回 | 按 fail-closed 设计主动阻断 |

### 3.2 原文四类假设的修订结论

| 原假设 | 本次判断 | 更严谨的解释 |
|---|---|---|
| A. 登录弹窗逻辑没有走到 | **成立，但它是结果，不是根因** | 会话启动失败时，`verify_login()` 提前返回，未向会话进程发送 `verify_login` 命令；所以没有扫码窗口 |
| B. 桌面环境/权限无法显示窗口 | **本次没有证据表明它是直接原因；不能全面排除** | 本次在浏览器创建前已失败，因此桌面权限不是本次最早断点。但修复解释器后，仍需验证浏览器能否在当前交互桌面启动。原文关于“桌面问题必然表现为 420 秒超时”的说法过于绝对，外部 `web_topic_session.py` 未纳入仓库源码核验 |
| C. Cookie 失效/账号未登录 | **不是本次直接原因** | 真正未登录应发生在会话已就绪后的 `NOT_LOGGED_IN` 路径，并且通常会设置 `login_attempted=true`。本次没有进入该阶段 |
| D. MediaCrawler 路径/CDP/锁配置错误 | **路径问题已有修复证据；本次未见锁冲突证据** | `mc_revision` 可读且安装预检通过，支持根目录已恢复；但 CDP 端口、Edge 路径和外部配置仍需在现场复验，不能仅凭本次产物宣称永久排除 |

### 3.3 为什么四个平台会同时失败

四个平台共享同一个 `MCWebTopicSession`。会话进程在 `ready` 前失败，登录闸门后续的每个平台调用都会读取同一个 `_startup_error`，因此形成四条相同的 `CHECK_ERROR`。

这属于**一个公共会话启动故障，被逐平台结果重复呈现**，不是四次相互独立的账号认证失败。后续前端提示应把“会话级故障”和“平台级登录状态”分开显示。

### 3.4 为什么不执行 Bing 回退

当前源码在登录闸门 verdict 不是 `pass` 时直接返回 `LOGIN_GATE_FAILED`，该返回点位于平台检索循环之前。因此：

- 不执行 `xhs → dy → ks → bili` 平台搜索；
- 不把登录预检失败当成普通网络错误；
- 不触发 Bing 回退。

这符合原有 fail-closed 约束，应继续保留。环境坏了不能通过跳过登录闸门继续抓取。

---

## 4. 原文完整性、一致性和正确性审查

### 4.1 完整性

原文已经包含任务事实、核心产物、运行链路、故障假设、根因、修复方案、验收项和复现命令，主体方向完整。但作为可以直接交付执行的计划，还缺少以下内容：

1. 修复前的文件备份、进程占用确认和锁文件检查；
2. 对旧 `.venv` 的安全隔离步骤；
3. 对 `uv.lock` 与 `pyproject.toml` 一致性的验证；
4. uv 和 Python 安装成功后的路径、版本检查；
5. 代码加固的具体契约、兼容策略和新增测试要求；
6. 失败后的停止条件、回滚步骤和产物保留策略；
7. 对外部 MediaCrawler 安装副本未纳入仓库的限制说明；
8. 对 `Popen` 成功含义、桌面故障排除边界和 `elapsed_ms=0` 的解释修订。

### 4.2 一致性

| 检查项 | 原文问题 | 修订方式 |
|---|---|---|
| `preflight_install` 通过与解释器失效 | 原文准确指出盲区，但修复方案没有明确要求单测覆盖该盲区 | 加入可执行性、版本和依赖冒烟测试，并替换“空文件也算可用”的测试桩 |
| `Popen` 成功与子进程失败 | “exe 文件存在即成功”容易被理解成 Popen 只检查文件 | 改为“操作系统创建了启动器进程，但启动器内部创建 Python 子进程失败” |
| 桌面权限排除 | 将本次未进入浏览器创建阶段，扩大成一般性排除桌面权限问题 | 仅判定桌面权限不是本次最先发生的故障；恢复后仍做 Edge/CDP 实测 |
| 四个平台失败 | 平台表容易被误读为四个平台都未登录 | 增加 session-level failure 字段，并在 UI 标识“平台登录检查未实际执行” |
| 错误分类 | `runtime / LOGIN_CHECK_FAILED` 仍将会话启动和登录检查混在一起 | 增加 `SESSION_START_FAILED` / `VENV_PYTHON_BROKEN` 等细分码，旧字段保持兼容 |
| 修复命令 | 直接 `uv sync --frozen` 未验证 lock 与 `pyproject.toml` 是否同步 | 推荐先检查项目文件，再 `uv sync --locked`；不允许为绕过错误直接去掉锁约束 |
| 虚拟环境修复 | 没有先处理已损坏 `.venv` | 先将旧 `.venv` 重命名备份，再由 uv 创建新环境 |
| 任务取消和 Agent 错误 | 说明与检索失败无关，但未纳入独立问题跟踪 | 单独保留为另一条问题，不计入本次修复验收 |

### 4.3 正确性复核

**已经得到源码和附件双重支持的判断：**

- 安装预检未验证解释器能否运行；
- 会话启动需要收到 `ready` 才能进入浏览器会话流程；
- 会话启动失败会导致 `verify_login()` 返回 `CHECK_ERROR`；
- 登录闸门失败时不执行平台搜索和 Bing 回退；
- 启动失败早退分支没有写入 `stderr_tail`；
- 当前安装预检单测用空文件模拟 `python.exe`，没有执行该文件。

**需要降级表述或现场复验的判断：**

- “桌面权限完全排除”改为“本次故障断点早于浏览器创建”；
- “Edge 一定会弹窗”改为“在解释器正常、配置有效、交互桌面可用、端口不冲突等前提下，预期启动可见浏览器；必须现场验收”；
- “`uv.lock` 存在，所以 `uv sync` 一定安全”改为“需先确认锁文件存在且与项目配置一致，再在全新环境同步”；
- “没有 CDP/锁问题”改为“本次产物未提供锁冲突证据，恢复后仍需检查 9222 端口和锁状态”。

---

## 5. 问题清单与优先级

优先级定义：

- **P0**：当前功能无法恢复或存在数据/安全风险，必须先处理。
- **P1**：会造成故障不可诊断、恢复不确定或功能持续不可用，必须纳入本轮。
- **P2**：会引发误导性提示、排障成本或边界风险，应随本轮完成；若范围受限，需明确延期。
- **P3**：与本次直接根因无关，但应保留独立跟踪。

| 优先级 | 问题 | 影响范围 | 证据/原因 | 更优解决方案 |
|---|---|---|---|---|
| P0 | MediaCrawler 基础 Python 3.11 解释器丢失 | 所有依赖该 venv 的 MediaCrawler 登录预检和检索任务 | `.venv` 启动器报告 uv trampoline 无法启动子解释器 | 恢复 Python 3.11；隔离旧 `.venv`；从锁文件重建；完成真实启动验证 |
| P1 | 预检只检查 `python.exe.is_file()` | 环境损坏时仍显示安装预检通过，故障被推迟到会话启动 | `preflight_install()` 实现和单测均未执行 Python | 增加限时解释器冒烟，验证 Python 版本和关键模块；失败映射为配置类故障 |
| P1 | 会话启动失败丢失 stderr | 产物只显示 `stdout closed`，无法定位 trampoline、DLL、依赖缺失等原因 | `verify_login()` 的 startup-error 早退路径未写 `stderr_tail` | 等待 stderr reader 有界排空后，记录脱敏 stderr、returncode、进程状态 |
| P1 | 损坏 `.venv` 没有备份/隔离步骤 | 直接同步可能继续依赖坏环境，且失去回溯点 | 原方案没有旧环境快照与回滚过程 | 先重命名 `.venv`，不删除；新环境验收完成前保留旧目录 |
| P1 | lock 同步策略不够严谨 | 可能使用与项目声明不一致的锁文件，或绕过应发现的配置变更 | `--frozen` 不检查 lock 是否需要更新 | 默认 `uv sync --locked`；若报锁不一致，停止并审查，不直接改 lock |
| P2 | `LOGIN_CHECK_FAILED` 语义过宽 | 前端和运维容易把会话启动失败当成账号登录失败 | 当前启动失败也写入该 code | 增加内部细分码 `VENV_PYTHON_BROKEN`、`SESSION_START_FAILED`，保留旧顶层错误码兼容 |
| P2 | 四个平台都被列为 failed platform | 用户可能误以为四个平台账号均失效 | 一个共享 session 启动失败被逐平台重复记录 | 增加 `session_start` 级状态；平台条目标记未执行，不把公共错误伪装成平台认证失败 |
| P2 | 桌面环境和 Edge 启动结论过于绝对 | 修复解释器后若仍不开窗，缺少后续排查路径 | 本次没有运行浏览器创建代码，无法证明其后续成功 | 验证 Edge 路径、CDP 端口、可见模式、当前交互会话和实际窗口 |
| P2 | Python/uv 安装位置没有持久性策略 | 清理 `%APPDATA%\uv` 可能再次破坏 venv | 本次基础解释器位于可被清理的用户目录 | 将 uv 托管 Python 放到经确认不会被清理的固定目录，记录 `UV_PYTHON_INSTALL_DIR` |
| P2 | 复现命令混用 Bash 与 PowerShell | Windows 用户可能执行失败或得到不同 stdin 行为 | `/dev/null` 是 Unix 路径，不是 PowerShell 通用语法 | 标注命令运行 shell；主恢复步骤统一使用 PowerShell |
| P3 | Agent session `RUNTIME_SHUTDOWN_FAILED` | 影响 Worker/Agent 生命周期及任务取消收敛 | `events.jsonl` 中两次 returncode 70，与检索失败不同 | 建立独立故障单，不与 Python 解释器修复合并验收 |

---

## 6. 目标设计与错误处理契约

### 6.1 设计原则

1. **先验证运行能力，再进入浏览器启动。** `python.exe` 文件存在不代表解释器可执行。
2. **启动阶段错误与登录态错误严格分离。** 环境损坏不是账号掉线，不应提示用户反复扫码。
3. **保留 fail-closed。** 登录闸门未通过时，不执行平台检索，不回退 Bing。
4. **会话级错误只表达一次。** 一个共享会话启动失败不能伪装成四个平台各自认证失败。
5. **诊断信息可行动且最小化。** 提供脱敏 stderr、稳定错误码、退出码和阶段，不暴露 token、Cookie、完整用户路径。
6. **失败不复用为成功缓存。** `LOGIN_GATE_FAILED` 和启动类失败产物不得成为可复用成功缓存。
7. **环境可恢复。** 保留 `uv.lock`、项目 Python 版本约束和旧 venv 备份，避免人工修改 `pyvenv.cfg`。

### 6.2 建议错误码

建议保留现有顶层 `error_code=LOGIN_GATE_FAILED`，以免破坏调用方依赖；在 `diagnostics` 内增加可区分的稳定错误码。若未来要新增顶层 `MC_SESSION_START_FAILED`，必须先盘点所有消费者并做兼容迁移，不应在本次修复中直接破坏现有契约。

| 故障阶段 | `failure_category` | 建议 `failure_code` | UI 应表达的含义 |
|---|---|---|---|
| MediaCrawler 根目录不存在 | `configuration` | `ROOT_NOT_FOUND` | 安装路径不存在 |
| 会话脚本缺失 | `configuration` | `SESSION_SCRIPT_MISSING` | 安装副本不完整 |
| Python 文件不存在 | `configuration` | `VENV_PYTHON_MISSING` | 虚拟环境解释器文件缺失 |
| Python 文件存在但无法运行 | `configuration` | `VENV_PYTHON_BROKEN` | Python 运行环境损坏，请修复 venv |
| Python 版本不符合项目约束 | `configuration` | `VENV_PYTHON_VERSION_MISMATCH` | Python 版本不匹配 |
| 子进程启动器无法创建 | `runtime` | `LAUNCH_FAILED` | 会话进程创建失败 |
| 会话启动后未收到 ready | `runtime` | `SESSION_START_FAILED` | 会话进程启动失败，查看 stderr |
| 会话启动超时 | `timeout` | `SESSION_START_TIMEOUT` | 会话启动超时 |
| 单个平台确实未登录 | `authentication` | `AUTH_REQUIRED` | 需要在浏览器中扫码/登录 |
| 登录态检查协议异常 | `runtime` | `PROTOCOL_INVALID` | 登录检查协议不匹配 |
| Session 锁占用 | `lock` | `SESSION_LOCK_BUSY` | 另一个会话正在使用 |
| CDP 锁占用 | `lock` | `CDP_LOCK_BUSY` | 浏览器调试端口被占用 |

### 6.3 建议诊断结构

```json
{
  "session_start": {
    "state": "failed",
    "failure_category": "configuration",
    "failure_code": "VENV_PYTHON_BROKEN",
    "phase": "interpreter_smoke_test",
    "returncode": 1,
    "stderr_tail": "error: uv trampoline failed to spawn Python child process",
    "browser_launch_attempted": false,
    "launch_count": 0
  },
  "login_preflight": {
    "enabled": true,
    "verdict": "failed",
    "platform_chain": ["xhs", "dy", "ks", "bili"],
    "results": [],
    "failed_platforms": [],
    "failure_categories": ["configuration"]
  }
}
```

说明：这是目标结构示例，不要求一次性修改所有历史产物格式。读侧必须对新增字段使用 `.get()`，旧产物继续兼容。

### 6.4 `stderr` 采集要求

当前 `_read_stderr()` 在独立线程中读取数据。新增启动失败诊断时，需要避免在 stderr 线程尚未读完时立即读取空尾部。建议流程：

1. 检测到 startup error 后，读取子进程 `poll()` 状态；
2. 若进程已结束，对 stderr reader 执行有限等待（例如 0.5～1 秒），不得无限阻塞；
3. 读取并脱敏 `_stderr_tail()`；
4. 记录 `returncode`、`stderr_tail` 和启动失败阶段；
5. 继续沿用现有脱敏、长度限制和日志最小化策略。

不得将原始 stderr 未脱敏地写入公共任务产物。若需保存完整失败证据，只允许写入已有受 TTL 管控的本地诊断目录，并确保先脱敏、限制大小。

---

## 7. 设计与执行计划

## 阶段 0：修复前保护与只读确认

**目标：** 确认操作对象、锁文件、进程状态和项目文件，不修改任何环境。

### 7.0.1 PowerShell 变量与路径检查

在新的 PowerShell 窗口执行：

```powershell
$ErrorActionPreference = 'Stop'

$mcRoot = 'C:\Users\wayyet\Downloads\开发代码\kuaishou\MediaCrawler'
$py313 = 'C:\Users\wayyet\.workbuddy\binaries\python\versions\3.13.12\python.exe'
$uvExe = 'C:\Users\wayyet\.workbuddy\binaries\python\versions\3.13.12\Scripts\uv.exe'

$requiredPaths = @(
    $mcRoot,
    (Join-Path $mcRoot 'main.py'),
    (Join-Path $mcRoot 'pyproject.toml'),
    (Join-Path $mcRoot 'uv.lock'),
    (Join-Path $mcRoot '.python-version'),
    $py313
)

$requiredPaths | ForEach-Object {
    [pscustomobject]@{
        Path   = $_
        Exists = Test-Path -LiteralPath $_
    }
} | Format-Table -AutoSize
```

**停止条件：** `MediaCrawler` 根目录、`main.py`、`pyproject.toml`、`uv.lock`、`.python-version` 或 Python 3.13.12 中任一关键路径与现场不符时，先核实路径，不得继续执行重建命令。

### 7.0.2 记录损坏环境的现场信息

```powershell
$venvPython = Join-Path $mcRoot '.venv\Scripts\python.exe'
$pyvenvCfg = Join-Path $mcRoot '.venv\pyvenv.cfg'

if (Test-Path -LiteralPath $pyvenvCfg) {
    Get-Content -LiteralPath $pyvenvCfg
}

if (Test-Path -LiteralPath $venvPython) {
    Get-Item -LiteralPath $venvPython |
        Select-Object FullName, Length, LastWriteTime

    & $venvPython -V
    "venv_python_exit_code=$LASTEXITCODE"
}

where.exe uv 2>$null
where.exe python 2>$null
```

保留上述输出，作为修复前基线。原文中的 `uv trampoline failed...` 必须能够与修复后的输出对照。

### 7.0.3 确认没有正在运行的 MediaCrawler 任务

- 在控制台确认没有正在执行的网页话题检索任务。
- 检查对应 Python 子进程和 MediaCrawler 会话是否仍在运行。
- 不要直接终止所有 `python.exe`；必须先根据命令行和进程路径确认是否属于本项目。
- 不要手工删除 session lock 或 CDP lock；先确认锁持有进程和锁的陈旧回收规则。
- 确认服务仍在运行时，不要直接替换其正在使用的 venv。

### 7.0.4 检查锁文件一致性

```powershell
Get-Item (Join-Path $mcRoot 'pyproject.toml'), (Join-Path $mcRoot 'uv.lock') |
    Select-Object FullName, Length, LastWriteTime

Get-Content (Join-Path $mcRoot '.python-version')
```

附件记录 `.python-version=3.11`、`uv=0.13.9`，但外部安装目录不在当前项目仓库中，执行前必须以本机文件为准。

**阶段 0 验收：** 路径已核实、现场信息已留存、没有正在使用该 venv 的任务、锁文件和 Python 版本约束可读取。

---

## 阶段 1：恢复 uv 工具链和 Python 3.11

**目标：** 恢复一个真实可执行的 Python 3.11 基础解释器。优先使用附件中已经存在的 Python 3.13.12 安装 uv。

### 7.1.1 检查 Python 3.13.12 的 pip

```powershell
& $py313 --version
if ($LASTEXITCODE -ne 0) {
    throw 'Python 3.13.12 无法启动，停止修复。'
}

& $py313 -m pip --version
if ($LASTEXITCODE -ne 0) {
    throw 'Python 3.13.12 的 pip 不可用；先单独修复 pip，不要继续安装 uv。'
}
```

### 7.1.2 设置本次 PowerShell 会话的代理（仅在本机代理确实运行时使用）

```powershell
$env:HTTPS_PROXY = 'http://127.0.0.1:3067'
$env:HTTP_PROXY  = 'http://127.0.0.1:3067'
```

若本机代理端口不是 `3067`，必须先确认实际代理端口再修改。代理不可用时不要把网络错误误判为 uv/Python 安装故障。

### 7.1.3 安装 uv

附件中的 `pyvenv.cfg` 记录 uv 版本为 `0.13.9`。为尽量复现原环境，优先安装该版本；如项目外部目录的工具链配置明确要求其他版本，以实际配置为准。

```powershell
& $py313 -m pip install 'uv==0.13.9'
if ($LASTEXITCODE -ne 0) {
    throw 'uv 安装失败，停止后续步骤。'
}

if (Test-Path -LiteralPath $uvExe) {
    & $uvExe --version
    if ($LASTEXITCODE -ne 0) {
        throw 'uv.exe 存在但不能运行。'
    }
} else {
    & $py313 -m uv --version
    if ($LASTEXITCODE -ne 0) {
        throw 'uv.exe 和 python -m uv 均不可用。'
    }
}
```

原文中的 `pip install -U uv` 可以恢复工具，但会安装当前可解析到的最新版本，不如显式记录并固定版本可复现。不要在排障时同时升级 Python、uv 和项目依赖。

### 7.1.4 固定 uv 托管 Python 的存放位置（推荐加固）

本次故障发生在 `%APPDATA%\uv\python` 被清理后。应选择一个明确不会被清理工具自动删除的固定目录。下面以用户目录下的 `DevTools` 为例；执行前确认该目录符合本机维护规则：

```powershell
$uvPythonDir = 'C:\Users\wayyet\DevTools\uv-python'
New-Item -ItemType Directory -Force -Path $uvPythonDir | Out-Null

# 写入当前 PowerShell 会话，并持久化到当前用户环境变量。
$env:UV_PYTHON_INSTALL_DIR = $uvPythonDir
[Environment]::SetEnvironmentVariable(
    'UV_PYTHON_INSTALL_DIR',
    $uvPythonDir,
    'User'
)
```

注意：第二条 `SetEnvironmentVariable` 会修改当前 Windows 用户的环境变量。若不希望改变用户级环境配置，可仅保留 `$env:UV_PYTHON_INSTALL_DIR`，但后续通过其他终端运行 uv 时必须重新设置同一变量。

### 7.1.5 统一 uv 调用入口并安装 Python 3.11

后续步骤需要多次调用 uv。为避免只安装了 `python -m uv`、却没有 `Scripts\uv.exe` 时后续命令失效，先定义统一入口：

```powershell
function Invoke-Uv {
    param(
        [Parameter(ValueFromRemainingArguments = $true)]
        [string[]]$UvArgs
    )

    if (Test-Path -LiteralPath $uvExe) {
        & $uvExe @UvArgs
    } else {
        & $py313 -m uv @UvArgs
    }

    $uvExitCode = $LASTEXITCODE
    if ($uvExitCode -ne 0) {
        throw "uv 命令失败，exit_code=$uvExitCode，args=$($UvArgs -join ' ')"
    }
}
```

安装 Python 3.11，并列出 uv 当前识别到的已安装 Python：

```powershell
Invoke-Uv python install 3.11
Invoke-Uv python list --only-installed
```

此时旧 `.venv` 仍存在且已知损坏，因此这里只查看已安装版本及其路径；不要在旧 venv 尚未隔离时，依赖 `uv python find` 判断最终选择的解释器。阶段 2 隔离旧 venv 后，再执行 `uv python find 3.11` 做最终解释器选择验证。

**停止条件：** Python 3.11 未安装成功、`uv python find 3.11` 无结果、或 uv 使用的 Python 存放目录不符合预期时，不得重建 `.venv`。

---

## 阶段 2：备份并重建 MediaCrawler 虚拟环境

**目标：** 不在损坏环境上原地修补，保留旧 venv 以便回溯，并根据项目锁文件创建新 venv。

### 7.2.1 重命名旧 `.venv`，不删除

先确认阶段 0 已证明没有任务使用旧 venv，然后执行：

```powershell
$venvPath = Join-Path $mcRoot '.venv'
$stamp = Get-Date -Format 'yyyyMMdd-HHmmss'
$venvBackupName = ".venv.broken.$stamp"

if (Test-Path -LiteralPath $venvPath) {
    Rename-Item -LiteralPath $venvPath -NewName $venvBackupName
}

Get-ChildItem -LiteralPath $mcRoot -Directory -Force |
    Where-Object { $_.Name -like '.venv*' } |
    Select-Object Name, FullName, LastWriteTime
```

该操作只重命名目录，不清理旧文件。**禁止使用 `Remove-Item -Recurse` 删除旧 venv。**

旧 `.venv` 隔离后，再验证 uv 找到的是刚安装的基础 Python 3.11：

```powershell
Invoke-Uv python find 3.11
```

检查输出路径必须位于 `$uvPythonDir`（或你明确选择的托管 Python 目录）下。若仍指向旧 `.venv`、错误路径或找不到解释器，立即停止，不执行同步。

### 7.2.2 使用锁文件创建全新 venv 并同步依赖

```powershell
Set-Location -LiteralPath $mcRoot

Invoke-Uv sync --locked
```

选择 `--locked` 的原因：它要求 `uv.lock` 保持不变，并在锁文件需要更新时失败退出；`--frozen` 则不检查锁文件是否与当前项目声明同步。若锁文件过期，应单独审查 `pyproject.toml` 的变更和锁文件差异，不要在本次恢复中静默更新依赖。

`uv sync` 对环境执行精确同步，会移除项目未声明的额外包。因此本阶段必须在**全新 `.venv`** 中运行，而不是在原有环境上直接做不明来源的清理。

### 7.2.3 重建失败时的处理

- 保留 `.venv.broken.<timestamp>`；
- 保留当前 `uv.lock`、`pyproject.toml` 和 `.python-version`；
- 不执行 `uv lock`、不删锁文件、不手工改 `pyvenv.cfg`；
- 记录完整退出码和脱敏日志，定位是 Python 下载、包索引、编译依赖还是锁文件一致性问题；
- 未确认失败原因前，不启动新的控制台任务。

---

## 阶段 3：解释器、依赖和浏览器运行环境冒烟测试

**目标：** 在进入控制台之前证明 venv 本身可启动、版本正确、关键模块可导入，并检查浏览器配置的前置条件。

### 7.3.1 Python 可执行性与版本检查

```powershell
$venvPython = Join-Path $mcRoot '.venv\Scripts\python.exe'

& $venvPython -V
if ($LASTEXITCODE -ne 0) {
    throw '新 venv 的 Python 无法启动。'
}

& $venvPython -c "import sys; assert sys.version_info[:2] == (3, 11), sys.version; print(sys.version); print(sys.executable)"
if ($LASTEXITCODE -ne 0) {
    throw '新 venv 的 Python 版本不是预期的 3.11，或解释器运行异常。'
}
```

### 7.3.2 关键依赖导入测试

```powershell
Set-Location -LiteralPath $mcRoot

& $venvPython -c "import playwright, httpx, config; print('imports ok')"
if ($LASTEXITCODE -ne 0) {
    throw 'playwright/httpx/config 导入失败。'
}
```

这保留了原文的导入冒烟步骤，并增加 Python 主次版本校验。若 MediaCrawler 实际配置声明的版本不是 3.11，应先核对 `.python-version` 和 `requires-python`，不能盲目执行断言。

### 7.3.3 浏览器和 CDP 前置检查

附件记录本机 Edge 路径为：

```text
C:\Program Files (x86)\Microsoft\Edge\Application\msedge.exe
```

现场复验：

```powershell
$edgePath = 'C:\Program Files (x86)\Microsoft\Edge\Application\msedge.exe'
Test-Path -LiteralPath $edgePath
```

检查外部 MediaCrawler 实际配置：

```powershell
Select-String -Path (Join-Path $mcRoot 'config\base_config.py') `
    -Pattern 'ENABLE_CDP_MODE|CDP_HEADLESS|CUSTOM_BROWSER_PATH|CDP_DEBUG_PORT'

Select-String -Path (Join-Path $mcRoot 'tools\browser_launcher.py') `
    -Pattern 'msedge.exe|chrome.exe|CUSTOM_BROWSER_PATH'
```

检查 9222 监听端口：

```powershell
Get-NetTCPConnection -LocalPort 9222 -State Listen -ErrorAction SilentlyContinue |
    Select-Object LocalAddress, LocalPort, State, OwningProcess
```

如果 9222 已被占用，先根据 `OwningProcess` 查明进程用途，不要直接结束进程。当前设计使用 CDP 锁，并不意味着操作系统端口永远不会被其他程序占用。

### 7.3.4 解释器层验收门槛

| 检查 | 通过条件 |
|---|---|
| `.venv\Scripts\python.exe -V` | 正常返回 `Python 3.11.x` |
| Python 次版本 | `sys.version_info[:2] == (3, 11)` |
| 关键依赖 | `import playwright, httpx, config` 成功 |
| venv 路径 | `sys.executable` 指向当前 MediaCrawler 的 `.venv` |
| uv 配置 | Python 3.11 的基础安装目录存在且符合既定保留策略 |
| Edge | 当前配置所指向的浏览器可执行文件存在 |
| CDP | 9222 无非预期占用，或已明确解决占用问题 |

任何一项失败，均不得进入控制台端到端验收。

---

## 阶段 4：项目代码加固

**目标：** 让同类解释器断链在预检阶段即可被发现，并将真实错误传递给产物和前端。

### 7.4.1 加固 `preflight_install()`

修改文件：

```text
storyline_capabilities/mediacrawler_client.py
```

当前行为：

- 检查 MediaCrawler 根目录；
- 检查 `main.py`；
- 检查 `.venv` Python 文件是否存在；
- 按需要检查 `check_login.py` 和 `web_topic_session.py`；
- 不验证 Python 进程是否能够成功启动。

目标行为：

1. 保留现有目录、脚本和解释器文件检查顺序；
2. 文件检查通过后，以 `subprocess.run()` 调用解释器做冒烟；
3. 设置短超时（建议 5 秒），使用参数数组，不使用 `shell=True`；
4. `cwd` 设为 MediaCrawler 根目录，确保 `config` 等脚本目录导入语义一致；
5. capture stdout/stderr，UTF-8 解码，`errors='replace'`；
6. 核对 Python 主次版本是否符合 `.python-version` / `requires-python`；
7. 解释器启动失败或超时映射到配置类错误，不再延迟到浏览器会话握手阶段；
8. 错误消息不包含完整本机绝对路径。

建议的稳定错误码：

```python
MC_FAILURE_VENV_PYTHON_BROKEN = "VENV_PYTHON_BROKEN"
MC_FAILURE_VENV_PYTHON_VERSION_MISMATCH = "VENV_PYTHON_VERSION_MISMATCH"
```

建议超时与错误处理：

| 情况 | 返回类别 | 返回码 |
|---|---|---|
| 解释器文件不存在 | `configuration` | `VENV_PYTHON_MISSING`（保持现有） |
| 解释器进程非零退出 | `configuration` | `VENV_PYTHON_BROKEN` |
| 解释器启动超时 | `configuration` | `VENV_PYTHON_BROKEN` 或单独的 `VENV_PYTHON_TIMEOUT` |
| 解释器版本不符合项目要求 | `configuration` | `VENV_PYTHON_VERSION_MISMATCH` |
| 关键依赖导入失败 | `configuration` | `VENV_DEPENDENCY_BROKEN`（可选细分） |

实现注意：当前 `preflight_install()` 的返回结构是 `(ok, failure_code, message)`，不要为了此次改造破坏该调用契约。由 `_start()` 调用方继续把预检失败归为 `configuration`。

### 7.4.2 修复启动失败时 stderr 丢失

修改位置：

```text
storyline_capabilities/mediacrawler_client.py
```

当前 `verify_login()` 在 `_startup_error` 非空时提前返回，未调用 `_stderr_tail()`。应在不改变登录状态三态语义的前提下，补充：

- `stderr_tail`；
- 子进程 `returncode`（进程仍运行时允许为 `None`）；
- `browser_session.startup_error`；
- `failure_category` / `failure_code`；
- `phase`（例如 `interpreter_smoke_test`、`session_spawn`、`wait_ready`）。

在读取 stderr 前，最多等待 stderr 读取线程 0.5～1 秒，不能无限 join。所有输出仍须通过现有 `_redact()`，并限制诊断长度。

### 7.4.3 会话启动错误码与登录态错误码分离

当前会话启动错误被记录为 `LOGIN_CHECK_FAILED`，命名不够精确。建议：

- 环境解释器错误：`configuration / VENV_PYTHON_BROKEN`；
- 会话启动错误：`runtime / SESSION_START_FAILED`；
- 会话等待超时：`timeout / SESSION_START_TIMEOUT`；
- 真正未登录：`authentication / AUTH_REQUIRED`；
- 登录协议或检查逻辑异常：`runtime / LOGIN_CHECK_FAILED` 或 `PROTOCOL_INVALID`。

顶层 `error_code=LOGIN_GATE_FAILED` 暂时保留，以兼容节点和前端现有处理；前端根据 `failure_category` 与 `failure_code` 选择不同提示。

### 7.4.4 修正共享会话错误的展示方式

修改文件：

```text
storyline_capabilities/search_web_topic.py
```

建议行为：

- 会话启动失败时，记录一份 session-level failure；
- `login_preflight.verdict=failed` 保持不变；
- 不把所有平台均标记成“未登录”；
- 可保留原有 `results` 结构，但将未执行的平台状态标记为 `NOT_ATTEMPTED` 或保留 `CHECK_ERROR` 并明确添加 `phase=session_start` / `shared_session_failure=true`；
- `failed_platforms` 不应把公共会话启动故障伪装成平台认证失败列表；如因兼容原因暂时保留旧列表，必须同时提供 `failure_scope=session`。

前端建议文案：

```text
MediaCrawler 运行环境异常：Python 解释器无法启动，登录检查尚未执行。
请修复 MediaCrawler 虚拟环境后重试；当前无需重新扫码。
```

真实未登录时才显示扫码/登录提示。

### 7.4.5 缓存与 fail-closed 行为

必须维持以下规则：

- `LOGIN_GATE_FAILED` 不得被当作成功缓存复用；
- 环境错误修复后，新任务应重新执行登录预检；
- 闸门失败不运行平台检索链；
- 闸门失败不回退 Bing；
- 登录全部通过后才允许执行 `xhs → dy → ks → bili`（以实际生产配置为准）。

---

## 阶段 5：单元测试与回归

### 7.5.1 必须修改的测试文件

```text
tests/unit/test_mediacrawler_install_preflight.py
tests/unit/test_mediacrawler_client.py
tests/unit/test_storyline_search_web_topic_mc.py
tests/unit/nodes/test_node_search_web_topic.py
```

### 7.5.2 解释器预检新增测试

至少增加以下用例：

| 用例 | 模拟方式 | 断言 |
|---|---|---|
| Python 文件存在但不可执行 | mock `subprocess.run` 返回非零退出码，stderr 含 trampoline 错误 | 预检失败，类别为 configuration，错误码为 `VENV_PYTHON_BROKEN` |
| Python 启动超时 | mock `subprocess.run` 抛 `TimeoutExpired` | 预检失败，不启动浏览器或登录子进程 |
| Python 版本不匹配 | mock 解释器返回 3.13，而项目要求 3.11 | 预检返回版本不匹配错误 |
| 关键依赖导入失败 | 模拟导入错误 | 预检失败，错误消息可诊断且不泄露绝对路径 |
| Python 正常 | mock 返回正确版本和依赖导入成功 | 预检通过 |
| 旧接口兼容 | 继续调用 `preflight()` | 仍返回 `(ok, message)` |

**必须修正现有测试桩：** `test_mediacrawler_install_preflight.py` 中 `_make_mc_root()` 将 `python.exe` 创建为空文件。增加冒烟检测后，不能继续让这个空文件代表“可执行的 Python”。应通过 monkeypatch 模拟子进程结果，或在可运行平台上使用真实 Python fixture；不能把“文件存在”再次当作“解释器可用”。

### 7.5.3 stderr 与会话启动测试

至少增加：

- 启动失败 stderr 能进入 `diagnostics.stderr_tail`；
- stderr 中 token、Cookie、Authorization 等敏感值被脱敏；
- stderr 超过上限时只保留尾部；
- reader 尚未读完时不会无限等待；
- `returncode` 能正确记录，未退出时允许 `None`；
- `launch_count=0`、`login_attempted=false` 时 UI 文案不会提示用户重复扫码；
- 会话启动错误不被误分类为 `AUTH_REQUIRED`。

### 7.5.4 登录闸门和缓存测试

至少增加：

- `VENV_PYTHON_BROKEN` 返回 `LOGIN_GATE_FAILED`，同时保留细分诊断；
- 登录闸门失败时不调用平台检索；
- 登录闸门失败时不调用 Bing fallback；
- 失败产物不作为成功缓存复用；
- 新字段缺失的历史产物仍可读取；
- 共享 session 启动失败不会展示成四个平台分别未登录。

### 7.5.5 执行回归测试

在 `auto-video-editor` 仓库根目录执行：

```powershell
pytest tests/unit/test_mediacrawler_client.py tests/unit/test_mediacrawler_install_preflight.py tests/unit/test_storyline_search_web_topic_mc.py tests/unit/nodes/test_node_search_web_topic.py
```

**通过条件：** 命令退出码为 `0`，所有新增用例通过，现有登录闸门、缓存、平台链、Bing 回退测试不回归。

---

## 阶段 6：服务重启与端到端验收

### 7.6.1 重启要求

`STORYLINE_WEB_TOPIC_MC_*` 在 import 阶段读取为模块常量。恢复环境或调整环境变量后，必须按照项目现有 `restart-video-editor` 的六步流程重启相关服务，使新进程重新读取环境变量。

- 本文不重新定义该六步流程，执行时沿用仓库现有 runbook；
- 不使用 `-CleanState`；
- 不使用 `-CleanHeartbeat`；
- 不使用 `-RemoveContainers`；
- 只重启实际需要重读环境的服务，不进行无关容器或状态清理。

### 7.6.2 新建任务验收

必须新建任务，不覆盖：

```text
console-5a2e9347f59a
```

检查新任务的 `outputs/<new-console-id>/storyline/search_web_topic.json`。

### 7.6.3 第一层验收：会话成功启动

| 检查项 | 预期结果 |
|---|---|
| `login_preflight.results[*].state` | 不再因为解释器错误出现 `CHECK_ERROR` |
| `browser_session.launch_count` | `>= 1` |
| `browser_session.startup_error` | `false` |
| `browser_session.failure_code` | 不再是 `VENV_PYTHON_BROKEN` / `SESSION_START_FAILED` |
| 桌面窗口 | 在当前交互桌面出现可见 Edge 窗口（前提是配置为非 headless 且 Edge 路径有效） |
| stderr | 不再出现 `uv trampoline failed to spawn Python child process` |

若上述条件未通过，停止验收，不要继续把问题归为账号登录状态。

### 7.6.4 第二层验收：登录态检查

- 如果平台已登录，预期该平台为 `LOGGED_IN`；
- 如果平台未登录，预期为 `NOT_LOGGED_IN` 且 `login_attempted=true`，并进入实际交互扫码/登录流程；
- 若仍为 `CHECK_ERROR`，应查看 `failure_category`、`failure_code`、`stderr_tail` 和 `returncode`，不得让用户盲目重复扫码。

### 7.6.5 第三层验收：平台链和检索

原始生产链记录为：

```text
xhs → dy → ks → bili
```

首次验收应优先观察 xhs 是否成功完成登录检查和检索。若项目已有配置入口可临时将链限定为 `xhs`，可先进行单平台验收；**不要自行猜测或新增未经确认的环境变量名**。如果没有单平台配置入口，则按当前生产链运行，并在同一个浏览器会话中观察各平台登录检查结果。

登录闸门全部通过后，才验收平台检索和平台回退逻辑。平台链配置必须与实际产物中的 `platform_chain` 一致。

### 7.6.6 第四层验收：Bing 与海外检索对照

- 登录闸门失败时：不执行 MediaCrawler 平台链，不回退 Bing；
- 登录闸门通过但平台检索普通网络失败时：按原有平台回退和 Bing 回退策略执行；
- 海外检索 `ReachMCP` 与中文 MediaCrawler 路径分开观测，不得将英文线 `no_results` 误判为本次 Python 故障。

### 7.6.7 最终验收标准

全部满足才可关闭本次故障：

- [ ] Python 3.11 基础解释器存在且可运行；
- [ ] MediaCrawler venv 使用正确 Python 版本；
- [ ] 关键依赖导入通过；
- [ ] 解释器预检能识别损坏启动器；
- [ ] 解释器损坏时不会启动浏览器；
- [ ] 启动失败时 stderr、returncode 和 failure code 可在产物中看到；
- [ ] 修复后会话 `ready` 握手通过；
- [ ] `launch_count >= 1`；
- [ ] Edge 可见窗口按配置正常出现；
- [ ] 登录状态被正确区分为 `LOGGED_IN` / `NOT_LOGGED_IN` / `CHECK_ERROR`；
- [ ] 登录闸门未通过时仍 fail-closed；
- [ ] 相关四组单元测试通过；
- [ ] 使用新任务验收，旧任务产物完整保留。

---

## 阶段 7：失败处理、回滚与恢复边界

### 7.7.1 回滚原则

1. 旧 `.venv.broken.<timestamp>` 在完整验收前不得删除。
2. 不回滚或修改 `uv.lock` 来掩盖安装失败。
3. 不手工修改旧 `pyvenv.cfg` 的 `home` 指向。
4. 不删除 MediaCrawler 原始数据目录和任务产物。
5. 不执行项目级清理参数。

### 7.7.2 新 venv 重建失败

若 `uv sync --locked` 失败：

- 保留 `.venv.broken.<timestamp>`；
- 若新 `.venv` 已生成但不完整，先记录日志，再将新目录重命名为 `.venv.failed.<timestamp>`；
- 不删除任何环境目录；
- 根据失败输出判断是索引网络、Python 下载、锁文件不一致、构建依赖还是包安装失败；
- 恢复到重新审查过的依赖安装计划后再继续。

### 7.7.3 新 venv 通过，但仍没有浏览器窗口

按顺序检查：

1. `web_topic_session.py` 是否成功运行并发出 `ready`；
2. `stderr_tail` 和 `returncode`；
3. `ENABLE_CDP_MODE`、`CDP_HEADLESS`、`CUSTOM_BROWSER_PATH`、`CDP_DEBUG_PORT`；
4. Edge 可执行文件是否存在；
5. 9222 端口是否被其他进程占用；
6. 当前服务是否运行在可交互桌面会话；
7. 服务重启是否生效、是否仍在使用旧环境路径。

只有此阶段才将桌面、权限、浏览器路径和 CDP 问题作为主要排查方向。

### 7.7.4 代码发布回滚

若代码加固导致回归：

- 优先回滚本次新增预检和诊断改动；
- 保留既有 fail-closed 登录闸门逻辑；
- 保留 `preflight()` 旧签名；
- 保留 `LOGIN_GATE_FAILED` 顶层兼容码；
- 不回滚现场 Python 环境恢复，环境恢复和代码发布是两个独立变更面。

---

## 8. 与历史故障和其他异常的关系

### 8.1 与 `console-1f75368d8732` 的关系

| 维度 | `console-1f75368d8732`（2026-12-06） | `console-5a2e9347f59a`（2026-12-07） |
|---|---|---|
| 报错 | 安装根目录不存在 | `session stdout closed` |
| `mc_revision` | `unknown` | `09ed1ec62d88` |
| `preflight_install` | 失败 | 附件记录为 `(True, '', '')` |
| 直接原因 | MediaCrawler 根路径错误 | venv Python 启动器引用的基础解释器丢失 |
| 关系 | 已修复的上一层问题 | 路径修好后暴露的下一层问题 |

原文记录的 `76a4c09` 将默认 MediaCrawler 路径按仓库相对位置推导，并使本次 `mc_revision` 可读，支持“上一次路径故障已解决”的判断。本次不要重复修改路径配置来替代解释器修复。

### 8.2 海外检索对照

`search_web_topic_en.json` 记录：

| 字段 | 值 |
|---|---|
| `status` | `no_results` |
| `engine` | `ReachMCP(海外检索)` |
| `message` | `reach-mcp returned no items` |
| 时间 | `2026-12-07T13:16:33Z` |

它与截图中的 `01B 检索完成·未找到结果` 一致。该结果不能证明海外检索返回了有效数据，但说明本次明确失败的是中文 MediaCrawler 登录闸门路径，不应将 ReachMCP 的空结果归入同一 Python 故障。

### 8.3 本次任务停在 `03 等待生成` 的原因

附件记录：

- `console_run.json` 的最终状态为 `cancelled`；
- `cancel_requested_at=13:17:17`；
- `attempts[0].exit_code=130`；
- `events.jsonl` 两次 `agent_session` 返回 `returncode=70 / RUNTIME_SHUTDOWN_FAILED`，时间分别为 `13:14:31` 和 `13:16:50`。

这些 Agent/Worker shutdown 异常与 MediaCrawler Python 启动器断链不是同一根因。本次计划只保留该信息作为独立问题线索，不把其修复混入本次验收范围。

---

## 9. 原文内容保留清单

以下原有执行内容均已整合到本计划，未因重写而删除：

| 原文内容 | 新文档位置 |
|---|---|
| 任务 ID、run_id、仓库 HEAD、故障现象 | 文档元数据、§2 |
| 四个平台相同的 `CHECK_ERROR` 证据 | §2.2、§3 |
| `browser_session` JSON 证据 | §2.2 |
| 英文检索 ReachMCP 对照 | §2.2、§8.2 |
| 九步执行链路 | §3.1 |
| `Popen`、stdout EOF、闸门短路位置 | §1.3、§2.4、§3 |
| 四类假设逐一排除 | §3.2 |
| uv trampoline 断链根因 | §2.3 |
| 无弹窗的解释 | §2.4、§3 |
| 预检、stderr、错误码三个诊断缺口 | §5、§6、§7.4 |
| 与上一次路径故障的关系 | §8.1 |
| 安装 uv、安装 Python 3.11、重建 venv | §7 阶段 1、阶段 2 |
| `python -V` 和关键 import 冒烟 | §7 阶段 3 |
| 环境变量变更后重启六步流程 | §7 阶段 6 |
| 新建任务验收、浏览器窗口、四平台链 | §7 阶段 6 |
| 原有四组 pytest 回归命令 | §7 阶段 5 |
| 任务取消和 Agent shutdown 独立问题 | §8.3 |
| 旧任务现场 JSON 读取命令和解释器故障复现 | §10 |

---

## 10. 附录：现场复现与诊断命令

### 10.1 查看旧任务失败产物

在 `auto-video-editor` 仓库根目录执行：

```powershell
$projectRoot = 'C:\Users\wayyet\Downloads\开发代码\kuaishou\auto-video-editor'
Set-Location -LiteralPath $projectRoot

& .\.venv\Scripts\python.exe -c "import json; p='outputs/console-5a2e9347f59a/storyline/search_web_topic.json'; d=json.load(open(p,encoding='utf-8')); print(d['error_code']); print(d['diagnostics']['login_preflight']['browser_session']); [print(r['platform'],r['state'],r['elapsed_ms'],r['failure_category'],r['failure_code']) for r in d['diagnostics']['login_preflight']['results']]"
```

### 10.2 复现 MediaCrawler 解释器故障

PowerShell：

```powershell
$mcRoot = 'C:\Users\wayyet\Downloads\开发代码\kuaishou\MediaCrawler'
$venvPython = Join-Path $mcRoot '.venv\Scripts\python.exe'

& $venvPython -V
"exit_code=$LASTEXITCODE"
```

如果复现的是原文记录的 trampoline 错误，则应看到类似：

```text
error: uv trampoline failed to spawn Python child process
  Caused by: entity not found (os error 2)
```

### 10.3 复现原安装预检的盲区

在 `auto-video-editor` 仓库根目录执行：

```powershell
$projectRoot = 'C:\Users\wayyet\Downloads\开发代码\kuaishou\auto-video-editor'
Set-Location -LiteralPath $projectRoot

& .\.venv\Scripts\python.exe -c "import config; from storyline_capabilities import mediacrawler_client as mc; r=config.STORYLINE_WEB_TOPIC_MC_PROJECT_ROOT; print(mc.preflight_install(r, require_login_script=True, require_session_script=True))"
```

本命令只有在 `auto-video-editor` 自身的 Python 环境正常时才能运行。附件记录的结果为 `(True, '', '')`，但这只代表文件存在检查通过，不代表 MediaCrawler 自己的 `.venv` Python 可执行。

### 10.4 原文中的 Bash stdin 复现命令

原分析文档还记录了以下命令：

```bash
cd "C:\Users\wayyet\Downloads\开发代码\kuaishou\MediaCrawler"
.venv/Scripts/python.exe web_topic_session.py --parent-pid 999999 < /dev/null
```

该写法属于 Bash/Git Bash 风格，`/dev/null` 不是 PowerShell 通用路径。Windows PowerShell 验收优先使用 `python.exe -V` 和关键依赖 import 测试；如需复现带 stdin 的会话协议，应明确在 Git Bash 中执行，并记录 shell 类型，避免把 shell 语法错误混入解释器诊断。

---

## 11. 外部参考

1. 项目源码基线：[`mediacrawler_client.py @ 76a4c09`](https://github.com/wayyet/auto-video-editor/blob/76a4c09/storyline_capabilities/mediacrawler_client.py)
2. 登录闸门实现：[`search_web_topic.py @ 76a4c09`](https://github.com/wayyet/auto-video-editor/blob/76a4c09/storyline_capabilities/search_web_topic.py)
3. 安装预检测试：[`test_mediacrawler_install_preflight.py @ 76a4c09`](https://github.com/wayyet/auto-video-editor/blob/76a4c09/tests/unit/test_mediacrawler_install_preflight.py)
4. uv Python 版本管理：[uv - Python versions](https://docs.astral.sh/uv/concepts/python-versions/)
5. uv 同步行为和锁文件参数：[uv - CLI Reference / `uv sync`](https://docs.astral.sh/uv/reference/cli/#uv-sync)

uv 官方文档明确说明：`uv sync` 在 `.venv` 不存在时会创建环境；默认执行精确同步，移除项目未声明的额外包；`--locked` 要求锁文件保持不变，`--frozen` 则不检查锁文件是否需要更新。因此，本计划采用“备份旧 venv → 新建干净环境 → `uv sync --locked`”的顺序。

---

## 12. 执行完成记录

> 本节在真实执行后填写，不得预先勾选。

| 项目 | 执行记录 |
|---|---|
| 实际执行日期 | 2026-12-07 |
| `auto-video-editor` 实际 HEAD | `76a4c095a789851d4188e232f49508d64c33b172`（本次代码改动尚未提交） |
| MediaCrawler `.python-version` | `3.11`；`pyproject.toml` 声明 `requires-python = ">=3.11"` |
| 实际 uv 版本 | `0.13.9` |
| Python 3.11 实际路径 | 基础解释器 `C:\Users\wayyet\DevTools\uv-python\cpython-3.11-windows-x86_64-none\python.exe`（`UV_PYTHON_INSTALL_DIR` 已持久化到用户环境变量）；venv 解释器 `C:\Users\wayyet\Downloads\开发代码\kuaishou\MediaCrawler\.venv\Scripts\python.exe` |
| 旧 `.venv` 备份目录 | `.venv.broken.20261207-223118`；另保留两次失败快照 `.venv.failed.20261207-223154`、`.venv.failed.20261207-223231`，均未删除 |
| 新 `.venv` Python 版本检查 | `Python 3.11.18`；`sys.version_info[:2] == (3, 11)` 断言通过；`pyvenv.cfg` home 指向固定目录 |
| 关键依赖导入检查 | `import playwright, httpx, config` 通过；`jieba 0.42.1` 通过 |
| 锁文件同步 | `uv sync --locked` 最终通过；jieba 0.42.1 从锁文件 URL 下载并校验 SHA-256 后构建；`uv.lock`、`pyproject.toml` 未改动 |
| 四组单测结果 | `174 passed in 4.16s`（`-m "not postgres and not admin and not slow"`），含解释器冒烟、stderr 脱敏/阶段标记、共享会话故障分离等新增用例 |
| 新控制台任务 ID / run_id | `console-f776f6d05667` / `run-1fbe53db33ac`（验收取证后已 cancel，未覆盖 `console-5a2e9347f59a`） |
| 浏览器 `launch_count` | `1`；`startup_error=false`；无 `VENV_PYTHON_BROKEN`/`SESSION_START_FAILED`；stderr 无 trampoline 错误 |
| 登录闸门结果 | `LOGIN_GATE_FAILED`；xhs/dy `LOGGED_IN`，ks/bili `CHECK_ERROR`（平台级未登录）；`failure_scope=platform`、`session_start=null`、`shared_session_failure=false` |
| 平台检索结果 | 未执行 MediaCrawler 平台链，未回退 Bing；`search_web_topic=[]`，fail-closed 符合预期 |
| 是否回滚 | 否 |
| 最终结论 | 环境恢复（Python 3.11 + 锁文件同步）与代码加固均通过；会话级启动故障与平台认证失败已分离，`failure_code`/`phase`/`returncode`/`stderr_tail` 可诊断；新任务会话成功启动、登录态区分正确、闸门仍 fail-closed；旧任务产物完整保留 |

