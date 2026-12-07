# Console「网页话题检索」登录闸门失败：完整审查与设计执行计划

> **文档日期：** 2026-12-07  
> **审查对象：** `wayyet/auto-video-editor`，`main` 分支  
> **问题任务：** `console-1f75368d8732`  
> **Run ID：** `run-160c09d035d6`  
> **原始分析文档：** [`console-1f75368d8732_web_topic_login_gate_failed_analysis.md`](https://github.com/wayyet/auto-video-editor/blob/main/docs/%E7%AC%AC13%E6%9C%9F%E5%BC%80%E5%8F%91/console-1f75368d8732_web_topic_login_gate_failed_analysis.md)  
> **审查状态：** 静态代码审查已完成；修复尚未执行；真机扫码、进程重启和端到端验收待执行。

---

## 0. 执行摘要

### 0.1 最终结论

本次 `01 · 网页话题检索` 的失败，按原始现场证据和当前仓库实现判断，**最可能的直接原因是 MediaCrawler 安装根目录仍配置为仓库搬迁前的 OneDrive 绝对路径**，而实际安装目录已迁移到非 OneDrive 位置。

原文的核心因果判断成立：

1. `config.py` 的 `STORYLINE_WEB_TOPIC_MC_PROJECT_ROOT` 默认值仍指向旧 OneDrive 路径。
2. `mediacrawler_client.preflight()` 首先检查安装根目录是否存在；路径不存在时直接返回失败。
3. 登录检查子进程不会启动，浏览器不会启动，Cookie/登录态也没有机会被检查。
4. 登录闸门将 `CHECK_ERROR` 聚合为 `LOGIN_GATE_FAILED`，阻止 MediaCrawler 平台链和 Bing 回退。
5. 这属于**配置/环境预检失败**，不能直接解释为用户登录过期。

**fail-closed 的业务行为应保留。** 登录闸门失败时不应静默跳过闸门，也不应伪装成普通无结果后自动回退 Bing。否则用户无法区分真实平台内容与替代搜索引擎结果。

但原方案有几处需要修订：

- 不应在 `config.py` 和 `start_production.ps1` 中重复维护两套默认路径规则。推荐由 `config.py` 作为默认路径唯一来源，按仓库位置动态推导。
- 若启动脚本确实需要注入路径，必须保留显式环境变量覆盖；原文提出的无条件赋值会覆盖自定义安装目录。
- 路径检查不能只验证根目录、`main.py` 和虚拟环境，还必须验证实际运行模式所需的 `check_login.py` 和 `web_topic_session.py`。
- 应明确区分 `NOT_LOGGED_IN` 与 `CHECK_ERROR`，避免配置错误继续显示为“请扫码登录”。
- Drive 进程异常退出是另一条独立故障线，不能混入 MediaCrawler 路径修复中。

### 0.2 修复优先级

| 优先级 | 工作项 | 影响范围 | 处理原则 |
|---|---|---|---|
| P1 | 修复 MediaCrawler 默认安装路径 | 所有实际调用 MediaCrawler 的新任务；中文网页话题检索可能持续失败 | 优先修复，不能通过反复重试解决 |
| P1 | 保证生产服务进程获得正确配置 | Monitor、创建台任务、Worker/Drive 子进程 | 配置必须在创建任何子进程之前确定 |
| P1 | 完整验证 MediaCrawler 安装与脚本版本 | 登录预检、单浏览器会话、后续平台检索 | 不能仅凭目录存在就判定安装可用 |
| P1 | 单独调查 Drive `RUNTIME_SHUTDOWN_FAILED` | 当前任务 04/05 后续节点及同类任务 | 独立建线，不能假定路径修复会解决 |
| P2 | 改善登录错误分类和前端提示 | 创建台结果、错误信息、诊断产物 | 保留 fail-closed，同时准确说明失败原因 |
| P2 | 增加配置和启动脚本回归测试 | 后续仓库搬迁、生产重启、环境变量覆盖 | 防止同类问题再次发生 |
| P2 | 收紧诊断信息中的绝对路径暴露 | 任务产物、日志、监控详情 | 对路径脱敏或采用稳定错误码 |

### 0.3 本次审查边界

本次通过 GitHub 读取了 `main` 分支的原分析文档、配置文件、生产启动脚本、MediaCrawler 适配器、检索能力层、节点和相关测试。**没有访问用户 Windows 主机，也没有执行实际扫码、启动/停止进程或运行 pytest。**

因此：

- 仓库代码中仍存在旧绝对路径、启动脚本未管理该变量、登录预检调用顺序等，属于已核对的代码事实。
- `outputs/console-1f75368d8732/...`、用户机器上两个目录是否存在、Windows 用户级/机器级环境变量是否为空、当前 PID 是否存活等，属于原始文档提供的现场记录，本次无法从 GitHub 独立复核。
- 对运行现场的判断以原文记录为输入；后续执行阶段必须在目标 Windows 主机重新采集证据。

---

## 1. 审查基准与代码版本

### 1.1 本次读取的关键文件

| 文件 | 本次读取的版本标识 | 审查用途 |
|---|---|---|
| `docs/第13期开发/console-1f75368d8732_web_topic_login_gate_failed_analysis.md` | `808dbfedff0923d134258c948a049bebc064802d` | 原始分析、现场数据、原修复建议 |
| `config.py` | `00ce674e0bdfaa0f5ea4cce319e433cca73fd924` | MediaCrawler 路径默认值、平台链、登录闸门配置 |
| `start_production.ps1` | `175461c2fa1c4ca7fd974f95d0ce49055382fb39` | 生产环境变量备份、注入顺序、平台回退链 |
| `storyline_capabilities/mediacrawler_client.py` | `26c531bef80da63fdb21e14667326134204eade8` | 路径预检、登录检查、单浏览器会话启动 |
| `storyline_capabilities/search_web_topic.py` | `dbb4aaa06564cd7976ff02c255638f4e9a70e811` | 登录闸门、平台链、Bing 回退边界 |
| `.env.example` | `c95ecef405dbed21d64b8aff4fe33e41f7e2ed4c` | 配置示例完整性 |
| `tests/unit/test_mediacrawler_client.py` | `f0133887b46fc5fc9cf3b6e4dd73508a38b516d7` | MediaCrawler 预检及登录验证测试 |
| `tests/unit/test_storyline_search_web_topic_mc.py` | `621d21d7749460145914ea9f7eed28236b7ad7b5` | 平台链、登录闸门和 fail-closed 测试 |

### 1.2 代码事实与运行现场证据的区分

| 项目 | 审查结论 | 证据等级 |
|---|---|---|
| `config.py` 默认值仍是旧 OneDrive 绝对路径 | 是 | 已从 `main` 分支源代码确认 |
| `start_production.ps1` 当前未备份或注入 `STORYLINE_WEB_TOPIC_MC_PROJECT_ROOT` | 是 | 已从 `main` 分支源代码确认 |
| `.env.example` 当前没有列出该变量 | 是 | 已读取完整示例文件确认 |
| 生产启动脚本默认将平台回退链配置为 `dy,ks,bili` | 是 | 已从源代码确认 |
| 当前任务的 `search_web_topic.json` 4 个平台均 `CHECK_ERROR` | 原文报告如此 | 本次未访问用户机器上的 outputs |
| 用户机器上的旧路径不存在、新路径存在 | 原文报告如此 | 本次未访问用户机器文件系统 |
| Windows User/Machine/Process 环境变量均为空 | 原文报告如此 | 本次未读取用户机器环境变量 |
| Drive PID 28440 已退出、Worker 仍显示 running | 原文报告如此 | 本次未读取目标主机进程表和 API |

---

## 2. 原始故障现场（完整保留）

### 2.1 任务背景

原文提供的任务数据：

- Thread ID：`console-1f75368d8732`
- Run ID：`run-160c09d035d6`
- 创建时间：`2026-12-06T18:52:15+00:00`
- 导入视频：2 个 MOV，分别约 37.5 MB、76.7 MB
- 中文网页话题检索产物时间：`2026-12-06T18:56:31+00:00`
- 英文网页话题检索产物时间：`2026-12-06T18:56:38+00:00`

中文线结果：

- `status=failed`
- `error_code=LOGIN_GATE_FAILED`
- `search_web_topic=[]`
- `preview_urls=[]`

英文线结果：

- `status=ok`
- ReachMCP 返回 6 条资料，其中 web 5 条、YouTube 1 条
- Reddit 为 `no_results`
- `partial_success=true`

原文报告称：02「文案模板推荐」和 03「生成文案」使用英文线素材完成；04/05 字幕节点仍显示等待生成。中文检索失败与英文检索成功是两条独立分支，不能将英文分支成功误认为中文 MediaCrawler 已恢复。

### 2.2 中文检索产物的关键字段

文件：`outputs/console-1f75368d8732/storyline/search_web_topic.json`

| 字段 | 原文记录值 | 说明 |
|---|---|---|
| `status` | `failed` | 检索节点失败 |
| `error_code` | `LOGIN_GATE_FAILED` | 登录预检闸门聚合错误 |
| `engine` | `MediaCrawler(小红书)` | 请求的主平台 |
| `provider` | `mediacrawler` | 实际请求 Provider |
| `requested_provider` | `mediacrawler` | 原始请求 Provider |
| `searched_at` | `2026-12-06T18:56:31+00:00` | 产物时间 |
| `diagnostics.login_preflight.verdict` | `failed` | 闸门未通过 |
| `diagnostics.login_preflight.elapsed_ms` | `4` | 原文报告的整体闸门耗时 |
| `browser_session.launch_count` | `0` | 没有启动浏览器会话 |
| `browser_session.startup_error` | `true` | 会话启动预检失败 |
| `browser_session.closed` | `true` | 会话对象已关闭 |

逐平台结果：

| platform | state | login_attempted | elapsed_ms | message |
|---|---|---:|---:|---|
| `xhs` | `CHECK_ERROR` | `false` | `0` | MediaCrawler 安装根目录不存在：旧 OneDrive 路径 |
| `dy` | `CHECK_ERROR` | `false` | `0` | 同上 |
| `ks` | `CHECK_ERROR` | `false` | `0` | 同上 |
| `bili` | `CHECK_ERROR` | `false` | `0` | 同上 |

**关键解释：** `CHECK_ERROR + login_attempted=false + elapsed_ms=0 + launch_count=0` 与路径预检失败相吻合。它说明系统尚未执行真正的登录态检查，不应将其解释成“用户 Cookie 过期”或“用户需要重新扫码”。

### 2.3 路径迁移情况

原文记录的目标主机目录：

| 路径 | 原文记录状态 | 说明 |
|---|---|---|
| `C:\Users\wayyet\OneDrive\Downloads\开发代码\kuaishou\MediaCrawler` | 不存在 | 旧目录；原文称 OneDrive 下只剩 `desktop.ini`，Downloads 子树已不存在 |
| `C:\Users\wayyet\Downloads\开发代码\kuaishou\MediaCrawler` | 存在 | 原文称 `main.py` 与 `.venv\Scripts\python.exe` 均存在 |

原文还记录 `.venv/Scripts/automation.py` 第一行 shebang 仍引用旧 OneDrive Python 解释器路径，属于仓库/依赖搬迁遗留线索。该 shebang 不等同于当前适配器实际选用的 Python 可执行文件；适配器通过 `._resolve_python_exe()` 查找 MediaCrawler 根目录中的 `.venv/Scripts/python.exe` 或 `.venv/bin/python`。因此应将 shebang 作为清理项，而不是本次故障的直接证据。

### 2.4 配置解析与平台链

当前 `config.py` 的路径定义仍为：

```python
STORYLINE_WEB_TOPIC_MC_PROJECT_ROOT: str = os.environ.get(
    "STORYLINE_WEB_TOPIC_MC_PROJECT_ROOT",
    r"C:\Users\wayyet\OneDrive\Downloads\开发代码\kuaishou\MediaCrawler",
).strip()
```

该变量在导入 `config.py` 时读取，属于进程启动期配置。进程运行期间修改 Windows 环境变量，不会刷新已经加载的模块常量。

平台链的静态配置关系：

- `config.py` 主平台默认值：`xhs`
- `config.py` 的平台回退链默认值：`dy`
- `start_production.ps1` 在调用者未设置该变量时，将生产回退链补成 `dy,ks,bili`
- 实际生产链因此是：`xhs → dy → ks → bili`
- 当前生产脚本在环境变量为显式空串时会保留空串；空串语义为关闭平台回退，不应使用 `-not` 将其覆盖成默认链。

原文根据任务产物中的 `platform_chain` 反向确认生产链为 `[xhs,dy,ks,bili]`，与当前脚本逻辑一致。

### 2.5 代码级失败链路

```text
storyline_search_web_topic 节点
  └─ 节点从 config 读取：
       STORYLINE_WEB_TOPIC_MC_PROJECT_ROOT
       STORYLINE_WEB_TOPIC_MC_PLATFORM
       STORYLINE_WEB_TOPIC_MC_FALLBACK_PLATFORMS
       STORYLINE_WEB_TOPIC_MC_LOGIN_GATE
       登录超时和总预算
      │
      ├─ 生成完整平台链：xhs → dy → ks → bili
      ├─ detect_revision(project_root)
      │    └─ 根目录或 .git 不可读取时返回 unknown
      ├─ 生成 request_hash
      ├─ 检查当前任务是否有可复用缓存
      │    ├─ 可复用：cache_hit，跳过 MediaCrawler 及登录预检
      │    └─ 未命中：继续
      └─ search_web_topic(provider="mediacrawler")
           ├─ 创建单浏览器会话对象（browser_session_mode="single"）
           │    └─ MCWebTopicSession._start()
           │         ├─ preflight(project_root)
           │         │    ├─ 根目录是否存在
           │         │    ├─ main.py 是否存在
           │         │    └─ venv Python 是否存在
           │         ├─ 检查 web_topic_session.py
           │         └─ 通过后才启动 MediaCrawler 会话子进程
           │
           └─ 登录闸门逐个平台执行 verify_login()
                ├─ 检查根目录和 main.py/venv
                ├─ 检查 check_login.py
                ├─ 获取 CDP 锁
                ├─ 执行登录探针，必要时显示扫码流程
                └─ 只有全部平台通过，才执行 MediaCrawler 检索链
                     │
                     ├─ 任一平台 CHECK_ERROR / NOT_LOGGED_IN
                     │    └─ 返回 LOGIN_GATE_FAILED
                     │         ├─ 不执行 search_notes
                     │         └─ 不执行 Bing 回退
                     │
                     └─ 全部通过
                          └─ 执行平台链检索
                               ├─ 平台链全部失败或结果无效
                               │    └─ 按既有设计回退 bing_html
                               └─ 平台检索成功
                                    └─ 返回 MediaCrawler 结果
```

代码定位：

- `storyline_capabilities/mediacrawler_client.py`：`preflight()`、`verify_login()`、`MCWebTopicSession._start()`。
- `storyline_capabilities/search_web_topic.py`：登录闸门聚合逻辑及 `LOGIN_GATE_FAILED` 返回分支。
- `nodes/storyline/node_search_web_topic.py`：从 `config` 读取路径、计算版本与缓存键、调用能力层。

### 2.6 历史任务影响记录

以下表格完整保留原文的历史任务盘点：

| Thread | status | error_code | platform_chain | searched_at |
|---|---|---|---|---|
| `console-654141c9890e` | `ok` | — | — | `2026-11-20T18:58:42Z` |
| `console-1d98fe3a7bec` | `ok` | — | `[xhs, dy]` | `2026-11-21T14:33:46Z` |
| `console-3e866b87d5d6` | `cache_hit` | — | `[xhs, dy, ks, bili]` | `2026-11-21T19:14:46Z` |
| `console-4f97c7818e4c` | `cache_hit` | — | `[xhs, dy, ks, bili]` | `2026-11-23T08:43:38Z` |
| `console-8956e4f14bf1` | `failed` | `IRRELEVANT_RESULTS` | — | `2026-11-29T04:58:25Z` |
| `console-cf2d5d005d6a` | `failed` | `LOGIN_GATE_FAILED` | `[xhs, dy, ks, bili]` | `2026-12-06T18:02:25Z` |
| `console-1f75368d8732` | `failed` | `LOGIN_GATE_FAILED` | `[xhs, dy, ks, bili]` | `2026-12-06T18:56:31Z` |

解读和限定：

1. 原文记录的最后一次 MediaCrawler 实际成功调用为 `2026-11-21T14:33:46Z`；之后两次 `cache_hit` 不代表当时 MediaCrawler 仍可启动，因为缓存命中按设计不触发登录闸门。
2. `LOGIN_GATE_FAILED` 已被节点列入 `_NON_REUSABLE_ERROR_CODES`，失败产物不可直接复用；操作者修复配置后重新进入节点，应重新执行登录闸门。
3. `detect_revision()` 在安装目录不可用时会得到 `unknown`，该值会参与 MediaCrawler 请求键计算，通常会与搬迁前使用真实 revision 的缓存键不同。但不能仅凭这一点断言“所有后续请求必然缓存未命中”；必须同时核对对应任务的 `query_hash`、`request_hash`、缓存产物及 `web_topic_force_refresh`。
4. 原文称对 `outputs/*/storyline/search_web_topic.json` 做过全量盘点，但该 outputs 目录属于用户运行现场，本次未从 GitHub 仓库取到其文件集合。执行阶段应重新扫描目标机器，并记录扫描根目录、文件数、JSON 解析失败数和统计时间，避免将样本盘点表述为永久全量事实。

### 2.7 独立故障：Drive 子进程退出、Worker 任务滞留

原文同时记录了当前任务的另一项故障，必须单独处理：

- `outputs/console-1f75368d8732/agent_gate/events.jsonl` 末条事件时间：`2026-12-06T18:57:08Z`
- `agent_session n=2`
- `returncode=70`
- `status=failed`
- `error.category=internal`
- `error.code=RUNTIME_SHUTDOWN_FAILED`
- `error.message=Runtime shutdown did not complete cleanly.`
- `error.retryable=false`
- `durationMs=122642`
- 原文报告 Drive PID `28440` 已不存活
- Worker 仍报告 `running`，`pending_tasks=2`
- `pending_task_ids`：`t_9870246aa0c4e237`、`t_f8e5776af33b8f7c`
- 原文将这两个任务对应到 `storyline_recommend_text` 和 `storyline_generate_voiceover`
- `next_action=answer_tasks`
- `agent_gate/status.json` 仍在刷新 Worker 心跳
- `console_run.json` 状态仍是 `starting`
- 此后未再记录新的 agent events

**结论：** 中文话题检索失败与 Drive 进程退出是两个独立故障。中文检索失败使中文线没有参考素材，但英文线仍成功返回结果；04/05 停滞的直接调查对象应是 Drive/Worker/任务状态收敛链路。

本计划不会把 `RUNTIME_SHUTDOWN_FAILED` 归因于 MediaCrawler，也不会在缺少 Drive 根因证据时直接重放两个 pending task。必须先判断任务是否可恢复、是否幂等、是否已有部分副作用，以及是否存在旧 Drive/Worker 与新进程重复执行的风险。

---

## 3. 原始文档的问题与修订意见

### P1-01：默认路径硬编码导致搬迁后持续失效

**原文判断：正确。** 当前 `config.py` 仍把默认值写成旧 OneDrive 路径。只要进程没有收到有效的 `STORYLINE_WEB_TOPIC_MC_PROJECT_ROOT` 覆盖值，就会继续使用失效路径。

影响：

- MediaCrawler 单浏览器会话启动预检失败。
- 登录预检所有平台都可能返回 `CHECK_ERROR`。
- 中文网页话题检索持续失败；任务重试不能修复一个不变的配置值。
- 若节点缓存未命中，每次实际调用仍可能重复走相同失败路径。

**更优方案：** 默认路径由 `config.py` 根据自身文件位置推导到仓库同级的 `MediaCrawler` 目录，保留显式环境变量覆盖。这样仓库整体搬迁时不需要修改绝对路径。

### P1-02：原文的启动脚本无条件注入，与环境变量覆盖机制冲突

原文建议：

```powershell
$env:STORYLINE_WEB_TOPIC_MC_PROJECT_ROOT = Join-Path (Split-Path $RepoRoot -Parent) 'MediaCrawler'
```

这段代码无条件覆盖已有环境变量。如果用户已经把 MediaCrawler 安装在其他目录，生产脚本仍会把它改写为仓库同级目录，导致“环境变量可覆盖”的设计失效。

**更优方案：** 推荐不在 PowerShell 中重复实现默认路径，保持 `config.py` 为默认路径唯一来源。若部署策略确实要求启动脚本注入，则只在环境变量未配置时注入默认值，并且必须将变量加入 `$envBackup`，保证 `finally` 能还原原值。

### P1-03：安装目录预检覆盖范围不完整

原文只用 `main.py` 和 `.venv\Scripts\python.exe` 证明目标目录可用。当前代码中，真正完成登录检查和单浏览器模式还依赖：

- `check_login.py`：由 `verify_login()` 使用。
- `web_topic_session.py`：由 `MCWebTopicSession._start()` 使用。

因此，`preflight()` 返回 `(True, "")` 仅代表根目录、`main.py` 和虚拟环境这三项基础检查通过，不能单独证明登录闸门和单浏览器会话一定可执行。

**更优方案：** 验证时额外检查上述两个脚本，并核对 MediaCrawler 固定版本。将“目录基础预检”和“适配器运行时依赖完整性”作为两个独立结果输出。

### P1-04：错误码把环境错误和登录错误混在一起

目前登录闸门对非 `LOGGED_IN` 状态统一失败，并聚合为 `LOGIN_GATE_FAILED`。这保留了阻断语义，但会把：

- `NOT_LOGGED_IN`：真实未登录，需要用户登录/扫码；
- `CHECK_ERROR`：安装路径、脚本、锁、网络、协议、子进程或浏览器预检异常；

统一显示为“登录预检未通过”，容易引导用户做无效扫码。

**更优方案：** 第一阶段先增加结构化诊断类别，例如 `failure_category=configuration|authentication|runtime|timeout|lock`，并根据状态生成不同用户提示。继续保留登录闸门失败时不执行检索链、不回退 Bing 的行为。待前后端契约和历史产物兼容评估完成后，再考虑拆分顶层 `error_code`。

若新增错误码，必须同步更新：

- `nodes/storyline/node_search_web_topic.py` 的 `_ERROR_STATUS_TAGS`；
- `_NON_REUSABLE_ERROR_CODES`，防止失败产物被缓存复用；
- 前端状态映射和用户提示；
- `tests/unit/test_storyline_search_web_topic_mc.py` 及节点测试。

### P1-05：Drive 故障只有现象，没有独立执行计划

原文已经识别 Drive 退出与 MediaCrawler 无关，但没有提出可执行的故障调查、任务状态收敛、恢复安全边界和回归测试。

**更优方案：** 将 Drive 故障列为独立工作流，先固化事件日志、PID、Worker 心跳、pending task 和数据库状态，再定位 runtime shutdown 的失败原因。修复目标至少包括：Drive 已退出且无有效执行租约时，运行状态不能无限保持 `starting`；pending task 必须有明确的恢复、失败或人工处置状态；不能让旧任务被新 Drive 和旧 Worker 重复执行。

### P2-01：原文将缓存结论表述得过于绝对

`detect_revision()` 返回 `unknown` 会影响 request hash，历史缓存可能因此失配；节点也明确将 `LOGIN_GATE_FAILED` 和 `LOGIN_CHECK_ERROR` 设为不可复用错误。但“未来每次运行都一定会真实执行闸门”仍取决于任务缓存、请求键和是否强制刷新。

**更优方案：** 对具体 Thread 输出 `query_hash`、`request_hash`、`mc_revision`、缓存命中与否及 `web_topic_force_refresh`，再判断该次运行是否绕过闸门。

### P2-02：验证没有覆盖登录探针和单浏览器会话脚本

如 P1-03 所述，仅验证根目录、`main.py` 和 venv 不足以验收当前运行模式。

**更优方案：** 增加 `check_login.py`、`web_topic_session.py` 的存在性检查，以及 MediaCrawler revision 检查；对路径错误场景断言浏览器未启动、检索子进程未启动、Bing 未被调用。

### P2-03：`.env.example` 缺少配置说明，但不能加入有效占位值

当前 `.env.example` 没有 `STORYLINE_WEB_TOPIC_MC_PROJECT_ROOT`。补充说明是合理的，但不应写入一个会被 dotenv 当成真实配置读取的占位路径，例如 `C:/path/to/kuaishou/MediaCrawler`。

**更优方案：** 使用注释形式说明：默认使用仓库同级目录；仅在安装位置不同的部署中取消注释并配置真实路径。

### P2-04：绝对路径进入诊断产物可能泄露本机目录信息

当前预检错误消息可能包含完整 Windows 绝对路径，并被登录闸门记录到 `diagnostics.login_preflight.results[*].message`。如果任务详情或产物通过监控接口对局域网开放，会暴露用户名和本机目录布局。

**更优方案：** 面向产物输出稳定错误码和经脱敏的路径；完整路径只保留在受限本机日志中。至少不要将访问令牌、Cookie、浏览器 profile 内容或环境变量全集写入诊断文件。

### P2-05：`restart-video-editor` 六步流程无法从当前仓库确认

原文引用了 `restart-video-editor` 的六步重启流程，但当前读取的仓库文件中没有找到同名脚本或入口。仓库可确认的生产服务脚本是根目录的 `stop_production.ps1` 和 `start_production.ps1`。

**更优方案：** 若 `restart-video-editor` 是本机 PowerShell 函数或仓库外脚本，应先检查其具体实现，确认它是否正确停止 `run_workflow.py`、`agent_gate worker`、`agent_gate drive` 和 `monitor_fastapi`，再执行重启。不要根据名称臆造其执行步骤。

---

## 4. 目标设计与修复原则

### 4.1 配置的唯一真相

路径配置优先级：

1. 有效的 `STORYLINE_WEB_TOPIC_MC_PROJECT_ROOT` 环境变量：使用显式配置。
2. 环境变量未设置或仅包含空白：使用 `config.py` 根据仓库位置推导的默认目录。
3. 显式配置的目录不存在或结构错误：保留该配置并让预检明确失败，不要静默改用另一个目录。

当前实际目录约定是：

```text
<kuaishou-workspace>/
├── auto-video-editor/
│   ├── config.py
│   └── ...
└── MediaCrawler/
    ├── main.py
    ├── check_login.py
    ├── web_topic_session.py
    └── .venv/
        └── Scripts/python.exe
```

### 4.2 `config.py` 推荐实现

当前 `config.py` 已导入 `Path`，建议将旧绝对路径替换为：

```python
# MediaCrawler 与 auto-video-editor 默认同级；部署在其他位置时可用环境变量覆盖。
_REPO_ROOT = Path(__file__).resolve().parent
_DEFAULT_MC_PROJECT_ROOT = (_REPO_ROOT.parent / "MediaCrawler").resolve()
_raw_mc_project_root = os.environ.get("STORYLINE_WEB_TOPIC_MC_PROJECT_ROOT", "").strip()

STORYLINE_WEB_TOPIC_MC_PROJECT_ROOT: str = str(
    Path(_raw_mc_project_root).expanduser().resolve()
    if _raw_mc_project_root
    else _DEFAULT_MC_PROJECT_ROOT
)
```

实现要求：

- 不再出现用户目录或 OneDrive 的硬编码绝对路径。
- 默认目录由 `config.py` 文件位置推导，不依赖当前工作目录。
- 显式环境变量优先级高于默认目录。
- 将最终配置规范化为绝对路径，方便日志和诊断一致性核对。
- 显式配置了错误目录时应保留错误路径并由预检报告错误，不得静默回退到默认目录。

### 4.3 `start_production.ps1` 的处理原则

**推荐方案：默认路径只在 `config.py` 实现，生产脚本不再重复赋值默认路径。**

理由：

- Python 服务进程通过 `config.py` 的 `__file__` 位置即可得到稳定路径，不需要依赖 `cwd`。
- Monitor、Worker、Drive 只要从正确仓库启动，就会读取同一默认值。
- 不需要在 PowerShell 再维护第二套目录计算逻辑。
- 调用者显式设置的环境变量自然会由启动脚本启动的服务进程继承。

启动脚本仍应增加配置可观测性：在任何 `Start-Process` 之前，通过主 `.venv` 导入 `config`，输出最终解析后的 MediaCrawler 路径及存在性（不输出环境变量全集），并将其纳入启动日志。若目录不可用，建议给出明确警告；是否阻断整个生产服务需遵循既有“网页话题检索是软依赖”的策略，不应因可选检索组件失效而无条件阻断主视频工作流。

**仅当部署决定必须由 PowerShell 显式注入时，才采用以下兼容方案：**

1. 在 `$envBackup` 数组中增加 `STORYLINE_WEB_TOPIC_MC_PROJECT_ROOT`。
2. 只有调用者没有设置有效值时才设置默认值。
3. 在所有 `Start-Process` 前完成注入。
4. 由脚本现有 `finally` 机制恢复原环境变量。

示例（可选，不与 `config.py` 的默认推导同时作为两个独立真相来源）：

```powershell
if ([string]::IsNullOrWhiteSpace($env:STORYLINE_WEB_TOPIC_MC_PROJECT_ROOT)) {
    $env:STORYLINE_WEB_TOPIC_MC_PROJECT_ROOT = Join-Path (Split-Path $RepoRoot -Parent) 'MediaCrawler'
}
```

如果采用此可选方案，必须同时在 `$envBackup` 数组中添加：

```powershell
'STORYLINE_WEB_TOPIC_MC_PROJECT_ROOT' # MediaCrawler 安装根；finally 中恢复调用者原值
```

不得使用无条件赋值覆盖有效自定义路径。

### 4.4 `.env.example` 推荐变更

在网页话题检索配置区增加注释，不提供有效占位值：

```dotenv
# MediaCrawler 安装根：默认由 config.py 推导为 auto-video-editor 同级的 MediaCrawler。
# 只有 MediaCrawler 实际安装在其他位置时，才取消下一行注释并填写真实绝对路径。
# STORYLINE_WEB_TOPIC_MC_PROJECT_ROOT=C:/your-workspace/MediaCrawler
```

不能把上述示例行作为启用状态写入 `.env.example`，否则用户复制为 `.env` 后会覆盖自动推导结果。

### 4.5 登录闸门错误分类

保持以下业务语义：

| 登录探针状态 | 实际含义 | 是否执行扫码 | 是否执行 MediaCrawler 搜索 | 是否允许自动 Bing 回退 |
|---|---|---:|---:|---:|
| `LOGGED_IN` | 平台登录状态已确认 | 否 | 是（所有闸门平台通过后） | 仅检索链失败时按既有规则 |
| `NOT_LOGGED_IN` | 明确未登录 | 按既有交互流程 | 闸门未通过时否 | 否 |
| `CHECK_ERROR` | 路径、脚本、网络、锁、协议、超时或运行时检查错误 | 不应把它提示成扫码问题 | 否 | 否 |

建议第一阶段在 `diagnostics.login_preflight.results[]` 中增加：

```json
{
  "platform": "xhs",
  "state": "CHECK_ERROR",
  "failure_category": "configuration",
  "failure_code": "MC_PROJECT_ROOT_NOT_FOUND",
  "login_attempted": false
}
```

该示例只定义数据结构，不要求把内部绝对路径写入公共产物。

前端提示应至少区分：

- 配置/路径错误：提示检查 MediaCrawler 安装位置，不提示扫码。
- 真实未登录：提示在专用浏览器中完成登录。
- 网络/锁/超时/协议错误：提示对应预检失败类别。

顶层状态第一阶段可继续兼容 `LOGIN_GATE_FAILED`，避免一次性改变历史产物和节点状态契约。只有完成前后端映射和测试后，才拆分顶层错误码。

### 4.6 缓存规则

- `LOGIN_GATE_FAILED` 和登录检查错误产物必须继续不可复用。
- 修改 MediaCrawler 路径本身不应被当作唯一缓存失效机制；请求 hash 仍应包含平台链、revision、query 和已有参数。
- 首次修复验收应使用新任务或显式强制刷新，不能只观察旧任务的 `cache_hit`。
- 诊断中记录 `mc_revision`、`request_hash`、缓存命中情况和 force-refresh 状态。
- 不要为让任务“显示成功”而手工修改旧 JSON 状态或复用不匹配的旧缓存。

### 4.7 Drive/Worker 状态收敛原则

这是独立修复线，至少遵循：

1. Drive PID 已退出不能仅凭 Worker 心跳仍在就判定整个任务正常。
2. 有 pending task 时必须识别其执行租约、执行者和是否已有外部副作用。
3. 不允许旧 Drive/Worker 与新 Drive/Worker 同时处理同一任务。
4. 任务不能无限保持 `starting` 且没有恢复入口。
5. 只有确认任务可安全重放、执行具备幂等保护后，才允许自动恢复 pending task。
6. 无法安全恢复时，应收敛为明确的 `failed`/`interrupted`/`orphaned` 状态并提供人工处置路径。

---

## 5. 设计与执行计划

### 阶段 0：现场保护、基线采集

**目标：** 在更改配置或重启服务前，保存证据并确认没有正在执行的任务。

执行步骤：

1. 记录仓库分支、当前 commit、工作区状态；确保修改前没有覆盖用户未提交的改动。
2. 保存当前 `config.py`、`start_production.ps1`、`.env`（若存在）的只读备份；备份文件不得提交到仓库。
3. 记录下列值：
   - `STORYLINE_WEB_TOPIC_MC_PROJECT_ROOT` 的 Process/User/Machine 值；
   - `STORYLINE_WEB_TOPIC_MC_PLATFORM`；
   - `STORYLINE_WEB_TOPIC_MC_FALLBACK_PLATFORMS`；
   - `STORYLINE_WEB_TOPIC_MC_LOGIN_GATE`；
   - `STORYLINE_WEB_TOPIC_MC_LOGIN_GATE_TIMEOUT`；
   - `STORYLINE_WEB_TOPIC_MC_LOGIN_GATE_TOTAL_TIMEOUT`。
4. 在目标机器检查实际目录：旧路径与新路径是否存在；新路径是否有 `main.py`、`.venv`、`check_login.py`、`web_topic_session.py`。
5. 检查是否有正在执行的工作流、agent_gate drive/worker、Monitor 服务；记录 PID、Thread ID、pending task 数量。
6. 对 `console-1f75368d8732` 保存 `console_run.json`、`search_web_topic.json`、`agent_gate/events.jsonl`、`agent_gate/status.json` 以及 API 响应快照。
7. 对 outputs 历史扫描记录实际扫描目录、匹配文件数、解析失败数和扫描时间。

**阶段门禁：** 若存在正在运行且不能中断的任务，不进入服务停止/重启步骤。必须先明确运行任务的恢复与保全策略。

### 阶段 1：修复 MediaCrawler 默认路径

**目标：** 消除 OneDrive 绝对路径依赖，同时保留可配置覆盖能力。

执行步骤：

1. 修改 `config.py`，按 §4.2 使用 `Path(__file__).resolve().parent.parent / "MediaCrawler"` 推导默认目录。
2. 保留 `STORYLINE_WEB_TOPIC_MC_PROJECT_ROOT` 环境变量作为自定义安装位置覆盖。
3. 将最终路径规范化为绝对路径。
4. 增加配置解析测试：
   - 未设置环境变量时，默认路径等于仓库同级 `MediaCrawler`；
   - 设置有效自定义路径时，显式路径优先；
   - 设置一个不存在的显式路径时，不静默回退到默认路径；
   - 路径中包含空格、中文字符时能正确解析。
5. 检查仓库中是否仍存在旧 OneDrive 路径硬编码；本次至少覆盖 `config.py` 和启动脚本、环境示例、相关测试与文档。

**阶段验收：** 从仓库根目录导入 `config` 后，默认路径应自动指向真实的同级 MediaCrawler 安装目录；更换仓库父目录后不需要改 Python 源码。

### 阶段 2：完善生产启动配置与环境示例

**目标：** 确保 Monitor、创建台任务及其子进程读到一致配置，且不覆盖用户显式配置。

执行步骤：

1. 按 §4.3 决定是否需要 PowerShell 显式注入。默认推荐只由 `config.py` 推导路径。
2. 在 `start_production.ps1` 的任何 `Start-Process` 之前增加 MediaCrawler 配置诊断：输出最终解析路径、目录存在性和必要脚本存在性，不输出完整环境变量全集。
3. 若确实需要启动脚本设置环境变量：
   - 把 `STORYLINE_WEB_TOPIC_MC_PROJECT_ROOT` 加入 `$envBackup`；
   - 仅在调用者未提供有效值时设置默认值；
   - 结束时由现有 `finally` 逻辑还原。
4. `.env.example` 按 §4.4 增加注释式可选配置；不要启用假路径占位值。
5. 对照生产脚本的环境变量注入顺序，确认变量设置/诊断发生在 Monitor、Worker、Drive 等所有子进程创建之前。
6. 检查启动日志中能区分“默认推导路径”和“显式覆盖路径”，但不得输出密钥、Cookie、令牌或用户环境变量全集。
7. 如脚本增加环境变量写入，增加脚本测试，验证显式值保留、未配置时采用默认值、脚本结束后环境值被还原。

**阶段验收：** 生产启动后的服务使用与独立 Python 配置解析一致的 MediaCrawler 根目录；自定义安装目录不会被启动脚本覆盖。

### 阶段 3：补齐安装与适配器预检

**目标：** 在真实启动浏览器前发现安装目录结构不完整或版本不匹配。

执行步骤：

1. 保留当前 `preflight()` 三项基础检查：
   - MediaCrawler 根目录存在；
   - `main.py` 存在；
   - `.venv/Scripts/python.exe` 或 `.venv/bin/python` 存在。
2. 增加适配器脚本完整性检查：
   - `MC_CHECK_LOGIN_SCRIPT` 指向的 `check_login.py` 存在；
   - `MC_WEB_TOPIC_SESSION_SCRIPT` 指向的 `web_topic_session.py` 存在。
3. 核对 MediaCrawler 工作副本 revision 与项目预期固定版本一致；当前仓库测试及配置注释提到的固定版本前缀为 `09ed1ec6`，需以项目锁定记录中的完整 commit 为准。
4. 不要在预检失败时启动浏览器或 MediaCrawler 子进程。
5. 对错误原因分类：`ROOT_NOT_FOUND`、`MAIN_SCRIPT_MISSING`、`VENV_PYTHON_MISSING`、`LOGIN_SCRIPT_MISSING`、`SESSION_SCRIPT_MISSING`、`REVISION_MISMATCH`。
6. 更新 `tests/unit/test_mediacrawler_client.py`：每一类缺失场景都应断言明确错误，并断言子进程没有启动。
7. 增加单浏览器会话测试：根目录错误时 `launch_count=0`、`startup_error=true`、会话关闭完成且没有遗留锁。

**阶段验收：** 只有安装目录、Python 环境、适配器脚本和版本均符合预期时，才进入真正登录探针。

### 阶段 4：修复错误诊断与前端提示

**目标：** 保留失败即阻断，同时准确区分“未登录”和“无法检查登录”。

执行步骤：

1. 在登录预检结果中增加 `failure_category` 和 `failure_code`。
2. `NOT_LOGGED_IN` 继续保留扫码/登录引导。
3. `CHECK_ERROR` 按路径、脚本、锁、网络、超时、协议等类别提示，不再统一提示扫码。
4. 登录闸门失败仍然：
   - 不执行 MediaCrawler 平台搜索；
   - 不执行 Bing 自动回退；
   - 不把该错误伪装成 `NO_RESULTS` 或普通 `NETWORK_ERROR`。
5. 若增加顶层错误码，必须同步更新节点标签映射、不可缓存错误码集合、前端状态映射和测试；第一阶段优先采用向后兼容的 diagnostics 扩展。
6. 对绝对路径进行诊断脱敏：公共任务产物保留错误类别和简化路径标识，本机受限日志可保留完整路径供管理员排障。
7. 回归历史产物：没有新增诊断字段的旧 JSON 仍可正常被前端读取。

**阶段验收：** 故意配置不存在的根目录时，页面提示“MediaCrawler 安装目录不存在/配置错误”，而不提示“请扫码”；真实未登录时仍显示扫码引导。

### 阶段 5：单元测试与静态回归

**目标：** 确保路径修复不会破坏平台链、Bing 回退、登录闸门和节点缓存语义。

目标测试文件：

```text
tests/unit/test_mediacrawler_client.py
tests/unit/test_storyline_search_web_topic_mc.py
tests/unit/test_storyline_capabilities_search_web_topic.py
tests/unit/nodes/test_node_search_web_topic.py
```

必须覆盖：

1. 默认路径动态推导正确。
2. 显式环境变量覆盖正确。
3. 根目录不存在时 `CHECK_ERROR`，不启动登录子进程。
4. 缺少 `check_login.py` 或 `web_topic_session.py` 时明确失败。
5. `CHECK_ERROR` 不触发扫码，不调用 `search_notes`，不调用 Bing。
6. `NOT_LOGGED_IN` 继续保留真实扫码/登录失败语义。
7. 所有平台通过后才调用搜索链。
8. 普通 MediaCrawler 搜索失败或无结果时，平台回退链及最终 Bing 回退行为仍符合既有规则。
9. `LOGIN_GATE_FAILED` 产物不被缓存复用。
10. 显式自定义路径在生产启动脚本中不会被默认目录覆盖。
11. PowerShell 启动脚本对环境变量的备份与还原行为正确。
12. 旧产物缺少新增诊断字段时，节点和前端兼容。

执行命令（在仓库根目录的 Windows PowerShell 中）：

```powershell
& .\.venv\Scripts\python.exe -m pytest -q `
  tests/unit/test_mediacrawler_client.py `
  tests/unit/test_storyline_search_web_topic_mc.py `
  tests/unit/test_storyline_capabilities_search_web_topic.py `
  tests/unit/nodes/test_node_search_web_topic.py
```

定向测试全部通过后，再运行项目既定的完整 unit test 命令。不得仅凭某一个测试文件通过就宣称全量回归完成。

**阶段验收：** 上述定向测试全部通过；没有改变既有 fail-closed、平台链顺序、Bing 回退与缓存契约。

### 阶段 6：目标主机配置验证

**目标：** 验证生产使用的真实路径，而不是只验证一个临时测试目录。

先执行只读检查，不触发扫码：

```powershell
& .\.venv\Scripts\python.exe -c "import config; from pathlib import Path; from storyline_capabilities import mediacrawler_client as mc; root=Path(config.STORYLINE_WEB_TOPIC_MC_PROJECT_ROOT); print('root=', root); print('root_preflight=', mc.preflight(str(root))); print('check_login.py=', (root / mc.MC_CHECK_LOGIN_SCRIPT).is_file()); print('web_topic_session.py=', (root / mc.MC_WEB_TOPIC_SESSION_SCRIPT).is_file()); print('mc_revision=', mc.detect_revision(str(root)))"
```

核对：

- `root` 指向目标机器真实的 MediaCrawler 目录。
- `root_preflight` 返回 `(True, "")`。
- `check_login.py=True`。
- `web_topic_session.py=True`。
- `mc_revision` 与预期固定 revision 一致。

如果任一项不满足，停止进入真机扫码测试；先修复安装副本或自定义路径。

### 阶段 7：重启生产服务

**目标：** 确保已导入旧 `config.py` 的 Python 进程全部退出，新的 Monitor、Worker 和 Drive 使用新配置。

执行前提：

- 没有正在执行且不能中断的工作流。
- 已保存当前任务事件、pending task、进程 PID 和数据库状态。
- 明确当前 `console-1f75368d8732` 的处理方式；不要因重启而丢失调查证据。

当前仓库提供的停止/启动入口：

```powershell
# 先预览停止影响，不执行操作
.\stop_production.ps1 -WhatIf

# 确认没有不可中断的任务后，执行停止
.\stop_production.ps1

# 以管理员 PowerShell 启动生产全栈
.\start_production.ps1
```

操作纪律：

- 默认停止脚本会处理 `run_workflow.py`、`agent_gate worker/drive` 和只读 Monitor 服务。
- 不传 `-CleanState`、`-CleanHeartbeat`，避免删除 initial state 或 heartbeat 证据。
- 不传 `-RemoveContainers`，本次路径修复不需要删除 PostgreSQL 容器。
- `start_production.ps1` 是完整生产启动入口，包含预检、Monitor 生命周期处理和 Phase 2 预热；应阅读其日志并核对 Phase 2 预热行为。
- 若实际部署使用本机 `restart-video-editor` 六步函数/脚本，先检查其内容，确认它确实停止 Drive 和 Worker，而不是只重启 Monitor。当前 GitHub 仓库快照不能证明该外部入口的实现。

**阶段验收：** 旧进程全部退出；新 Monitor 健康；日志中解析的 MediaCrawler 根目录正确；新创建的 Worker/Drive 从正确的父进程环境继承配置。

### 阶段 8：MediaCrawler 真机登录闸门与检索验收

**目标：** 验证浏览器启动、平台登录、平台链检索和任务产物。

执行步骤：

1. 创建一个新的测试任务，避免覆盖原始故障任务目录。
2. 使用新任务或显式强制刷新，确保不会只观察到旧缓存。
3. 默认保持生产当前平台链：`xhs → dy → ks → bili`。不要在本次路径修复中同时擅自更改平台准入策略。
4. 保持登录闸门开启，检查每个平台的 `state`、`login_attempted`、`elapsed_ms` 和 `message`。
5. 如果平台真实未登录，按 UI 提示在专用浏览器窗口完成扫码；不要把根目录或脚本错误当成扫码问题处理。
6. 确认所有闸门平台通过后，MediaCrawler 才开始平台检索。
7. 检查产物：
   - `status` 为 `ok` 或既有可解释状态；
   - `provider` 为实际结果来源；
   - `diagnostics.login_preflight.verdict=pass`；
   - `platform_chain` 与生产配置一致；
   - `browser_session.launch_count` 大于等于 1（单浏览器会话成功启动时）；
   - 检索结果包含有效 URL、标题和内容摘要；
   - 没有因路径错误产生 `CHECK_ERROR`。
8. 检查登录闸门失败路径：人为构造一个未通过的测试场景，确认没有调用 `search_notes` 和 Bing；不要通过修改生产任务数据制造假成功。
9. 检查正常检索链失败时，原有平台回退链及最终 Bing 回退仍然可用。

平台扫码预算：当前单平台预检超时默认 750 秒，平台链登录预检总预算默认 3000 秒；四个平台全部需要交互时，最坏等待成本较高。**本次建议先保持既有生产链不变，以免路径修复与平台策略调整同时发生。** 若后续决定缩短扫码成本，应另行评估是否将生产链收窄至 `xhs` 或 `xhs,dy`，并通过配置变更和真机验收完成，不要在本次修复中隐式改变。

临时禁用 `STORYLINE_WEB_TOPIC_MC_LOGIN_GATE=0` 只能用于受控诊断，不能作为生产最终验收。尤其在 `browser_session_mode="single"` 下，会话启动仍有自己的安装目录预检；关闭登录闸门并不能修复错误的 MediaCrawler 路径。

### 阶段 9：Drive 故障独立调查与修复

**目标：** 解决 `RUNTIME_SHUTDOWN_FAILED` 后 Drive 退出、Worker pending task 长期滞留和任务状态不收敛的问题。

执行步骤：

1. 归档当前任务的 `agent_gate/events.jsonl`、`status.json`、`console_run.json`、`drive.log`（若存在）、Monitor 日志和 `/api/console/runs/{thread_id}` 响应。
2. 核对 Drive、Worker 的 PID、命令行、父子进程关系、启动时间和退出时间。
3. 获取 `RUNTIME_SHUTDOWN_FAILED` 前后的完整 agent runtime 日志，重点查 shutdown、stdio、MCP server、子进程回收和 session teardown。
4. 核对两个 pending task 的数据库记录、租约、执行状态、输入输出和是否已经产生外部副作用。
5. 核对 `console_run.json`、数据库主记录、Drive 状态和 Worker 心跳的状态优先级，明确为什么 Drive 已死但任务仍显示 `starting`。
6. 设计 Drive 死亡检测和任务状态收敛：
   - Drive 已死、Worker 无有效执行租约：将 run 转入可解释的异常终态或可恢复态；
   - Drive 已死、Worker 仍持有效租约：先确认执行是否仍可完成，不允许第二个 Drive 抢占；
   - pending task 可恢复：通过幂等机制和唯一执行租约恢复；
   - pending task 不可安全重放：标记失败并提供人工处理说明。
7. 明确 `orphaned`、`starting`、`running`、`failed`、`interrupted` 等状态的转换规则，避免 UI 长期显示无事件的 `starting`。
8. 增加回归测试：Drive 异常退出、Worker 心跳仍存活、pending task 未处理、恢复时重复启动、已完成任务重复提交等场景。
9. 验证修复后，任何任务都不会因为 Drive 消失而永久停留在无恢复路径的中间态。

**阶段验收：** Drive/Worker 的 owner、lease、pending task 和 run status 能形成一致状态；任务恢复不会重复执行已完成或有外部副作用的动作。

### 阶段 10：历史任务处理与发布

1. 保留 `console-1f75368d8732` 的原始失败产物和 Drive 事件，不要直接修改旧 JSON 为成功。
2. 对已完成的旧任务，保持历史结果不变；新代码只影响新运行或明确发起的重试。
3. 依据产品现有恢复能力，决定原任务是可恢复、标记失败后重新创建，还是仅保留为故障记录。不要在未核验 pending task 幂等性的情况下自动重放。
4. 更新第十三期开发文档：记录实际改动文件、测试命令、测试结果、目标主机路径验证、平台扫码结果、MediaCrawler revision、重启日志和 Drive 独立修复结果。
5. 提交前核对 Git diff，确认没有提交 `.env`、真实 API Key、Cookie、浏览器 profile、任务私有视频或本机运行日志。
6. 先提交代码和测试，再单独记录真机验收；不能用“单测通过”代替“MediaCrawler 真机通过”。

---

## 6. 验收标准

### 6.1 MediaCrawler 配置与路径

- [ ] `config.py` 不再包含旧 OneDrive MediaCrawler 绝对路径。
- [ ] 默认路径按仓库位置动态推导，不依赖当前工作目录。
- [ ] 自定义 `STORYLINE_WEB_TOPIC_MC_PROJECT_ROOT` 能覆盖默认路径。
- [ ] 显式无效目录不会静默回退到默认值。
- [ ] `main.py`、虚拟环境 Python、`check_login.py`、`web_topic_session.py` 均存在。
- [ ] MediaCrawler revision 与项目固定版本一致。

### 6.2 登录闸门与检索语义

- [ ] 路径/脚本错误显示为配置或运行时预检错误，不显示为扫码失败。
- [ ] `NOT_LOGGED_IN` 保留登录/扫码引导。
- [ ] `CHECK_ERROR` 不触发虚假扫码提示。
- [ ] 登录闸门未通过时不执行 `search_notes`。
- [ ] 登录闸门未通过时不执行 Bing 回退。
- [ ] 所有平台闸门通过后才执行平台检索链。
- [ ] MediaCrawler 搜索本身失败时，既有平台回退和 Bing 回退语义不回归。
- [ ] `LOGIN_GATE_FAILED` 产物不可复用。
- [ ] 正常任务产物准确记录实际 Provider、平台链、revision 和诊断信息。

### 6.3 生产启动

- [ ] 配置在任何 Monitor/Worker/Drive 子进程启动前确定。
- [ ] 自定义路径不会被启动脚本覆盖。
- [ ] 如启动脚本修改环境变量，则成功和异常退出路径均能恢复原值。
- [ ] 生产启动日志能显示有效 MediaCrawler 路径和预检摘要。
- [ ] 重启后不存在旧配置进程继续处理新任务的情况。

### 6.4 Drive 独立故障

- [ ] Drive PID 退出后，系统不会仅凭 Worker 心跳继续把整个 run 视为正常运行。
- [ ] pending task 的租约和执行者可被核对。
- [ ] 任务状态有明确收敛路径，不会无限停留在 `starting`。
- [ ] 恢复过程不会产生双 Drive、双 Worker 或任务重复副作用。
- [ ] 不可恢复任务能明确失败，并可由用户重新创建或人工处理。

---

## 7. 回滚与故障处置

### 7.1 MediaCrawler 路径修复回滚

若动态路径推导或目标安装目录出现问题：

1. 保留修复前 `config.py` 和启动脚本备份。
2. 不要恢复到已知不存在的 OneDrive 路径作为长期方案。
3. 如果有另一个经过验证的 MediaCrawler 安装副本，通过 `STORYLINE_WEB_TOPIC_MC_PROJECT_ROOT` 显式配置真实路径。
4. 若需要临时停用 MediaCrawler 中文检索，可由操作员显式将 `STORYLINE_WEB_TOPIC_ENGINE=bing_html` 作为降级模式启动并记录；这是明确切换检索引擎，不是登录闸门失败后的静默回退。
5. 恢复 MediaCrawler 时，移除临时引擎覆盖并重启读取配置的进程。

### 7.2 不允许的处置方式

- 不允许把 `LOGIN_GATE_FAILED` 产物手动改成 `ok`。
- 不允许在路径预检仍失败时通过反复扫码解决问题。
- 不允许将 `CHECK_ERROR` 当作 `NOT_LOGGED_IN`。
- 不允许在闸门失败时偷偷跳过检查并回退 Bing。
- 不允许未经验证就把生产链从 `xhs → dy → ks → bili` 改为其他顺序。
- 不允许为了消除 `starting` 显示而直接删除 pending task 或数据库记录。
- 不允许在 Drive/Worker 状态未确认前同时启动第二个 Drive 处理同一 run。
- 不允许为了重启服务使用 `-CleanState`、`-CleanHeartbeat` 或 `-RemoveContainers` 等与本次路径修复无关的清理选项。

---

## 8. 原始复现命令（保留）

以下保留原文中的主要调查命令。第 4 条是 Bash 风格 heredoc；在 Windows PowerShell 中执行时，应使用 PowerShell here-string 或 Git Bash/WSL。

### 8.1 复现配置解析结果

```powershell
.\.venv\Scripts\python.exe -c "import config,os;r=config.STORYLINE_WEB_TOPIC_MC_PROJECT_ROOT;print(r, os.path.isdir(r))"
```

### 8.2 查看失败现场

```powershell
python -c "import json;d=json.load(open('outputs/console-1f75368d8732/storyline/search_web_topic.json',encoding='utf-8'));print(d['error_code']);[print(r['platform'],r['state'],r['elapsed_ms'],r['message']) for r in d['diagnostics']['login_preflight']['results']]"
```

### 8.3 查看 Drive 存活与滞留任务

```powershell
curl.exe -s --noproxy "*" http://127.0.0.1:7860/api/console/runs/console-1f75368d8732 | .\.venv\Scripts\python.exe -c "import json,sys;d=json.load(sys.stdin);print(d['gate'])"
```

### 8.4 全量任务检索状态盘点（Bash / Git Bash / WSL）

```bash
python - <<'PY'
import json, glob, os

for path in sorted(glob.glob('outputs/console-*/storyline/search_web_topic.json')):
    try:
        with open(path, encoding='utf-8') as f:
            data = json.load(f)
    except (OSError, json.JSONDecodeError) as exc:
        print(path, 'UNREADABLE', repr(exc))
        continue
    print(
        path.split(os.sep)[0],
        data.get('status'),
        data.get('error_code'),
        data.get('searched_at'),
        data.get('request_hash'),
    )
PY
```

### 8.5 额外检查脚本完整性和 MediaCrawler revision

```powershell
& .\.venv\Scripts\python.exe -c "import config; from pathlib import Path; from storyline_capabilities import mediacrawler_client as mc; root=Path(config.STORYLINE_WEB_TOPIC_MC_PROJECT_ROOT); print('root=', root); print('preflight=', mc.preflight(str(root))); print('check_login=', (root / mc.MC_CHECK_LOGIN_SCRIPT).is_file()); print('web_topic_session=', (root / mc.MC_WEB_TOPIC_SESSION_SCRIPT).is_file()); print('revision=', mc.detect_revision(str(root)))"
```

---

## 9. 待决策事项

| 决策项 | 当前建议 | 影响与约束 |
|---|---|---|
| 生产平台链是否保留 4 平台 | 本次路径修复先保持 `xhs → dy → ks → bili` | 避免同时改路径和平台准入策略；四个平台登录预检总预算为 3000 秒 |
| 是否关闭登录闸门 | 不建议作为生产方案 | 关闭闸门不修复 MediaCrawler 安装路径；单浏览器会话启动仍会预检安装目录 |
| 是否拆分顶层登录错误码 | 先加结构化 diagnostics，后续评估拆分 | 拆分时需同步节点标签、缓存不可复用集合、前端状态和历史产物兼容 |
| 是否由生产脚本注入默认路径 | 默认不重复注入，由 `config.py` 唯一推导 | 如果部署规范必须注入，则只在环境变量未设置时注入，并备份/还原 |
| Drive 异常是否与检索失败合并修复 | 必须独立立项、独立验收 | 故障链不同；避免路径修复掩盖 pending task 与进程所有权问题 |
| 是否把本机 `restart-video-editor` 写入仓库文档 | 先核对本机入口实现 | 当前仓库快照无法证明该外部函数/脚本的实际行为 |

---

## 10. 原文内容保留对照表

| 原文章节/执行内容 | 本文位置 | 处理方式 |
|---|---|---|
| 结论摘要：旧路径而非登录过期 | §0、§2、§3 | 保留并补充代码边界 |
| 背景与现象、视频输入与任务时间 | §2.1 | 保留 |
| 检索产物字段与四个平台诊断 | §2.2 | 保留 |
| OneDrive 旧路径与新路径比较 | §2.3 | 保留 |
| 配置解析和平台链推导 | §2.4 | 保留并核对当前源码 |
| `search_web_topic` → `preflight` → 闸门失败调用链 | §2.5 | 保留并补齐单浏览器会话启动检查 |
| 历史任务状态盘点 | §2.6 | 保留并增加缓存结论限定 |
| Drive 子进程退出与两个 pending task | §2.7、§5 阶段 9 | 保留并扩展为独立执行计划 |
| 方案 A：默认路径按仓库相对推导 | §4.1、§4.2 | 保留，作为推荐主方案 |
| 方案 B：生产脚本注入与备份还原 | §4.3 | 保留为可选方案，修正覆盖冲突 |
| `.env.example` 增加路径配置 | §4.4 | 保留，改为注释式可选覆盖 |
| 配置修改后重启服务 | §5 阶段 7 | 保留并补充任务保护与停止范围 |
| 5 项验证清单 | §5 阶段 3、5、6、8、§6 | 全部保留并扩充 |
| 四平台扫码成本与平台链待决策 | §5 阶段 8、§9 | 保留并建议本次不同时调整 |
| `MC_ROOT_UNRESOLVED` 类错误区分 | §4.5、§5 阶段 4 | 保留并设计向后兼容实施顺序 |
| Drive `RUNTIME_SHUTDOWN_FAILED` 待独立处理 | §2.7、§5 阶段 9 | 保留并形成执行步骤、测试和验收 |
| 原始复现命令 | §8 | 保留并补充 PowerShell 兼容写法 |

---

## 11. 相关源码与测试索引

- [`config.py`](https://github.com/wayyet/auto-video-editor/blob/main/config.py#L175-L260)：MediaCrawler 平台、默认路径、登录闸门和超时配置。
- [`start_production.ps1`](https://github.com/wayyet/auto-video-editor/blob/main/start_production.ps1#L347-L454)：生产环境变量备份、注入顺序、回退平台链。
- [`.env.example`](https://github.com/wayyet/auto-video-editor/blob/main/.env.example)：当前环境变量示例。
- [`mediacrawler_client.py`](https://github.com/wayyet/auto-video-editor/blob/main/storyline_capabilities/mediacrawler_client.py)：`preflight()`、`verify_login()`、单浏览器会话启动和关闭。
- [`search_web_topic.py`](https://github.com/wayyet/auto-video-editor/blob/main/storyline_capabilities/search_web_topic.py#L1476-L1614)：完整平台链、登录闸门和失败返回。
- [`node_search_web_topic.py`](https://github.com/wayyet/auto-video-editor/blob/main/nodes/storyline/node_search_web_topic.py)：配置读取、缓存键、缓存可复用状态及节点错误标签。
- [`test_mediacrawler_client.py`](https://github.com/wayyet/auto-video-editor/blob/main/tests/unit/test_mediacrawler_client.py)：安装目录预检、登录探针和会话行为测试。
- [`test_storyline_search_web_topic_mc.py`](https://github.com/wayyet/auto-video-editor/blob/main/tests/unit/test_storyline_search_web_topic_mc.py)：登录闸门 fail-closed、平台链及 Bing 不回退测试。
- [`stop_production.ps1`](https://github.com/wayyet/auto-video-editor/blob/main/stop_production.ps1)：停止 `run_workflow.py`、agent_gate worker/drive 和 Monitor 的生产脚本。

---

## 12. 当前执行状态

> **2026-12-07 执行更新（as-built）：** 代码与测试部分已按 §5 阶段 1–6 落地，Drive 取证见
> [`evidence-console-1f75368d8732-drive-failure.md`](evidence-console-1f75368d8732-drive-failure.md)，
> 改动清单/测试命令/实测输出见
> [`console-web-topic-login-gate-execution-record-20261207.md`](console-web-topic-login-gate-execution-record-20261207.md)。
> 下表为**原始计划的静态审查状态**，保留不改；§5 阶段 7/8 的真机重启与扫码验收仍待执行。

| 项目 | 状态 |
|---|---|
| 原始 MD 读取 | 已完成 |
| `config.py` 默认路径核对 | 已完成，确认仍为旧 OneDrive 路径（**已修复**：改为仓库同级动态推导） |
| `start_production.ps1` 环境变量核对 | 已完成，确认未管理 `STORYLINE_WEB_TOPIC_MC_PROJECT_ROOT`（**已加只读诊断，仍不赋值**） |
| `.env.example` 核对 | 已完成，确认缺少该变量的配置说明（**已补注释式说明**） |
| 登录闸门与 MediaCrawler 适配器调用链核对 | 已完成 |
| 相关单元测试源码核对 | 已完成 |
| Drive 故障现场独立性分析 | 已完成，根因锁定为 mcode `safe-delete` 批量确认闸（见取证文档） |
| 实际修改代码 | 已执行（6 个文件 + 4 个新测试 + 2 个文档） |
| 实际运行 pytest | 已执行（定向集 241 passed） |
| Windows 主机路径及脚本完整性检查 | 已执行（root/preflight/两脚本/revision 全绿） |
| 生产服务重启 | 待执行（需管理员 + `restart-video-editor` 六步流程） |
| 真机扫码和 MediaCrawler 检索 | 待执行 |
| Drive 故障修复与端到端验收 | 部分：收敛回归测试已补；PG 交叉核对与 pending task 处置待 Postgres 在线后执行 |

**最终完成标准：** 不以“配置文件改完”或“单元测试通过”作为任务结束。必须同时完成目标主机路径预检、生产进程配置验证、真实登录闸门验证、MediaCrawler 检索产物验收，以及 Drive 故障独立调查与状态收敛验收。
