# `start_production.ps1` 启动失败修复与执行计划

> **版本**：v1.0  
> **日期**：2026-12-13（Asia/Singapore）  
> **适用仓库**：`https://github.com/wayyet/auto-video-editor`  
> **目标分支**：`main`  
> **核对基线**：`f713cb2db56df93041cd225d582e859cab8c8b9b`  
> **原始事故批次**：`20261213_233032`  
> **核心故障**：`STORYLINE_WEB_TOPIC_ENGINE=''` 导致监控服务在导入 `config.py` 时抛出 `ValueError`，随后 Phase 0.7 判定监控进程已退出。  
> **处理状态**：完成只读代码审查、原分析文档复核和修复方案设计；本文件中的仓库代码修改尚未写入 `main`，也未执行生产重启或数据库操作。

---

## 0. 执行摘要

### 0.1 核心结论

本次事故的**直接根因已经由原始日志确证**：启动脚本创建的监控服务子进程继承了空字符串环境变量：

```text
STORYLINE_WEB_TOPIC_ENGINE=''
```

`monitor_fastapi.py` 在模块导入阶段执行 `import config`。`config.py` 读取该环境变量时，发现变量存在但值为空，不会使用 `os.environ.get(..., "mediacrawler")` 的默认值，而是得到 `''`。随后白名单校验主动抛出 `ValueError`，导致 Uvicorn 尚未完成 ASGI 应用加载就退出。启动脚本在 Phase 0.7 检测到进程已退出，最终启动失败。

**这不是 Docker、PostgreSQL、7860 端口、管理员权限或 Uvicorn 依赖损坏导致的故障。** 原始启动日志显示这些前置步骤均已通过。

### 0.2 为什么之前的分析和人工清理仍不足以防止复发

当前 `main` 分支的 `start_production.ps1` 仍存在以下问题：

1. 启动脚本没有在创建 Uvicorn 子进程前，把 `STORYLINE_WEB_TOPIC_ENGINE` 的原始状态规范化为有效值。
2. PowerShell 使用 `if ($env:STORYLINE_WEB_TOPIC_ENGINE)` 做真假判断，空字符串会被当成 false，日志于是打印默认值 `mediacrawler`，形成**日志正常、子进程配置错误**的假象。
3. `envBackup` 会保存原始空字符串，`finally` 再将它恢复，因此同一个 PowerShell 会话中再次启动时，空字符串仍然存在。这种恢复行为本身是在保护调用方环境，不应简单改成“所有空串都删除”。
4. 当前 `Get-WebConfigFingerprint` 没有纳入 `STORYLINE_WEB_TOPIC_ENGINE`。已有监控服务可能在检索引擎发生变化后仍被误判为配置一致而复用。
5. MediaCrawler 安装诊断脚本会导入 `config`，但该段异常被捕获后仅告警、不阻断；它没有承担真正的 Python 应用配置预检职责。
6. 当前环境变量备份/注入与部分校验逻辑位于主 `try/finally` 作用域之前。若这部分发生 `throw` 或 `exit`，不能保证最终恢复环境变量。
7. 现有启动测试没有覆盖“调用方环境变量为空字符串”的实际场景，也没有验证 Uvicorn 子进程获得的配置。

### 0.3 推荐修复策略

**保留 `config.py` 的 fail-closed 白名单校验；修复 PowerShell 启动边界。**

建议采用以下行为：

| 调用方环境变量原始状态 | 启动脚本行为 | 子进程最终值 |
|---|---|---|
| 未设置（`$null`） | 使用项目现有默认值，并明确记录来源 | `mediacrawler` |
| 空字符串（`''`） | 告警，按项目默认值显式规范化 | `mediacrawler` |
| 纯空白字符串 | 告警，按项目默认值显式规范化 | `mediacrawler` |
| 合法非空值 | 去除首尾空白，保留调用方选择 | 原值（去除首尾空白后） |
| 非空非法值 | 不静默回退；在启动 Docker / PostgreSQL / Uvicorn 前执行配置预检并明确失败 | 不创建监控子进程 |

同时增加 Python 配置导入预检、将检索引擎配置纳入监控服务指纹，并把环境变量备份、规范化、注入、预检和启动流程统一置于同一个 `try/finally` 作用域内。

> 不建议修改 `config.py`，将空字符串自动转换为默认值。这样会把非法配置静默掩盖，使其他启动入口也可能在错误配置下继续运行。

---

## 1. 审查范围与证据基线

### 1.1 核对对象

| 对象 | 仓库路径 / 地址 | 本次核对内容 |
|---|---|---|
| 原因分析文档 | [`docs/第15期开发/启动失败根因分析-STORYLINE_WEB_TOPIC_ENGINE空串-20261213.md`](https://github.com/wayyet/auto-video-editor/blob/main/docs/%E7%AC%AC15%E6%9C%9F%E5%BC%80%E5%8F%91/%E5%90%AF%E5%8A%A8%E5%A4%B1%E8%B4%A5%E6%A0%B9%E5%9B%A0%E5%88%86%E6%9E%90-STORYLINE_WEB_TOPIC_ENGINE%E7%A9%BA%E4%B8%B2-20261213.md) | 事故证据、时间线、原因排序、立即恢复办法、建议修复 |
| 启动脚本 | [`start_production.ps1`](https://github.com/wayyet/auto-video-editor/blob/main/start_production.ps1) | 环境变量备份/注入、配置回显、监控服务启动、PID 文件、指纹、`finally` |
| Python 配置 | [`config.py`](https://github.com/wayyet/auto-video-editor/blob/main/config.py) | 网页话题引擎白名单及导入期校验 |
| 监控服务 | [`monitor_fastapi.py`](https://github.com/wayyet/auto-video-editor/blob/main/monitor_fastapi.py) | 模块导入顺序、`import config` |
| Linux 启动封装 | [`runtime/linux_env.py`](https://github.com/wayyet/auto-video-editor/blob/main/runtime/linux_env.py) | 生产环境变量构造，排除 Windows 故障路径 |
| 启动档位测试 | [`tests/unit/test_start_production_warmup_profile.py`](https://github.com/wayyet/auto-video-editor/blob/main/tests/unit/test_start_production_warmup_profile.py) | `none/smoke/full` 分支、环境变量恢复、readiness 静态断言 |
| LLM 启动参数测试 | [`tests/unit/test_start_production_llm_backend.py`](https://github.com/wayyet/auto-video-editor/blob/main/tests/unit/test_start_production_llm_backend.py) | Phase 2 显式传递 LLM 后端 |
| 服务生命周期测试 | [`tests/unit/test_monitor_lifespan.py`](https://github.com/wayyet/auto-video-editor/blob/main/tests/unit/test_monitor_lifespan.py) | FastAPI lifespan 与过期运行记录对账 |
| 创建台 readiness | [`scripts/check_console_readiness.py`](https://github.com/wayyet/auto-video-editor/blob/main/scripts/check_console_readiness.py) | Agent / launcher 静态就绪检查 |
| 监控 API | [`web/api_console.py`](https://github.com/wayyet/auto-video-editor/blob/main/web/api_console.py) | `/api/console/config`、`/api/console/runs` 路由 |

### 1.2 版本基线

通过 GitHub 分支接口核对：

```text
branch: main
head:   f713cb2db56df93041cd225d582e859cab8c8b9b
commit: feat(startup): 第15期启动预热档位化并落地登录关卡内核锁与 BAD_NONCE 修复
```

同一分支还包含第15期启动档位相关文档：

- `docs/第15期开发/启动全链路执行与可跳过性核查-20261213.md`
- `docs/第15期开发/启动全链路预热跳过与生产启动修复计划-20261213.md`
- `docs/第15期开发/启动失败根因分析-STORYLINE_WEB_TOPIC_ENGINE空串-20261213.md`

本计划保留 `WarmupProfile=none` 的既有设计，不把本次环境变量故障修复扩大成预热工作流重构。

### 1.3 证据边界

原始分析文档引用了本地 `logs/` 中的事故日志和 PID 文件；当前 GitHub 仓库树没有跟踪这些 `logs/` 文件。因此，本次对原始事故的判断以原分析文档已摘录的日志内容为依据，并对仓库当前代码进行了独立核对。

**无法据此确认 23:30:32 之后用户是否又执行了另一轮启动、以及新一轮失败是否仍是同一异常。** 如后续失败发生在其他 Phase，需要以那一轮的 `start_*.log`、`monitor_*.log` 和 PID JSON 重新判断，不能把不同批次的错误混为一谈。

---

## 2. 事故证据与失败链路

### 2.1 原始日志已确认的事实

原分析文档记录的异常为：

```text
ValueError: STORYLINE_WEB_TOPIC_ENGINE='' 不在白名单
('mediacrawler', 'bing_html', 'google_html', 'duckduckgo_html', 'stub')
(可选: mediacrawler / bing_html / google_html / duckduckgo_html / stub)
```

原文档还记录了以下启动时间线：

| 时间 | Phase / 动作 | 原始结果 |
|---|---|---|
| 23:30:32 | 环境变量注入、管理员检查、MediaCrawler 诊断 | 管理员检查通过；日志显示 `engine=mediacrawler, gate=enabled` |
| 23:30:33 | Phase 0.5：Docker daemon | 通过 |
| 23:30:33–23:31:29 | Phase 0.58：Pre-flight 六步 | 全部通过，包括 PostgreSQL 健康、连通性和 checkpoint schema |
| 23:31:29 | Phase 0.59：应用层数据库迁移 | `schema is up to date` |
| 23:31:31 | Phase 0.6：启动 Uvicorn | `cmd.exe` PID 22708，Python PID 24516 |
| 23:31:38 | Phase 0.7：监控服务健康检查 | Python 子进程已退出，启动停止 |

原始文档报告 PID 文件 `monitor_pids_20261213_233032.json` 中：

```json
{
  "web_pid": 24516,
  "web_cmd_pid": 22708,
  "reused": false
}
```

截图中 PID 被读作 `25416`，与日志/PID 文件中的 `24516` 不一致。原分析文档选择 PID 文件作为权威来源，这一处理合理，但应保留“截图数字可能存在识别误差”的说明，不要把它当成已经证实的同一 PID。

### 2.2 源码加载顺序

当前 `monitor_fastapi.py` 顶层有：

```python
import config
from web.api_console import router as console_router
from web.api_workflow import _REPO_ROOT, router
```

这段代码在 Uvicorn 完成 `monitor_fastapi:app` 导入之前执行。当前 `config.py` 中的核心逻辑是：

```python
_WEB_TOPIC_ENGINE_WHITELIST = (
    "mediacrawler",
    "bing_html",
    "google_html",
    "duckduckgo_html",
    "stub",
)

_raw_web_topic_engine = os.environ.get(
    "STORYLINE_WEB_TOPIC_ENGINE", "mediacrawler"
).strip()

if _raw_web_topic_engine not in _WEB_TOPIC_ENGINE_WHITELIST:
    raise ValueError(...)

STORYLINE_WEB_TOPIC_ENGINE: str = _raw_web_topic_engine
```

Python 字典式环境变量读取的关键语义：

- 环境变量不存在：`os.environ.get(name, default)` 返回默认值 `mediacrawler`。
- 环境变量存在且值为空：返回空字符串 `''`，不会使用默认值。
- 环境变量存在且值只有空格：`.strip()` 后也是空字符串。
- 环境变量存在且值不在白名单：导入期抛出 `ValueError`。

因此，`config.py` 的严格校验按设计工作；出错的是它收到的启动环境。

### 2.3 完整进程链

```text
启动 PowerShell 会话
  │
  ├─ Process 环境中 STORYLINE_WEB_TOPIC_ENGINE = ''
  │
  ▼
start_production.ps1
  │
  ├─ envBackup 保存原始空字符串
  │
  ├─ 其他生产环境变量注入
  │   └─ 当前代码没有把 STORYLINE_WEB_TOPIC_ENGINE 规范化为默认值
  │
  ├─ MediaCrawler 诊断子进程尝试 import config
  │   └─ 异常被 catch，只输出诊断警告，不阻断启动
  │
  ├─ $wtEngine = if ($env:STORYLINE_WEB_TOPIC_ENGINE) { ... } else { 'mediacrawler' }
  │   └─ 空字符串在 PowerShell 条件判断中为 false，回显为 mediacrawler
  │
  ▼
Phase 0.5 / 0.58 / 0.59
  └─ Docker、PostgreSQL、checkpoint schema、应用迁移均通过
  │
  ▼
Phase 0.6
  └─ Start-Process cmd.exe
      └─ cmd.exe 执行临时 .bat
          └─ .venv\Scripts\python.exe -m uvicorn monitor_fastapi:app ...
              └─ monitor_fastapi.py import config
                  └─ config.py 收到继承来的空字符串
                      └─ ValueError，Python 进程退出
  │
  ▼
Phase 0.7
  └─ 检查到 PID 已退出，启动脚本 exit 21
```

### 2.4 与 `WarmupProfile=none` 的关系

当前 `start_production.ps1` 的默认参数是：

```powershell
[ValidateSet('none', 'smoke', 'full')]
[string]$WarmupProfile = 'none'
```

`none` 只跳过 Phase 0 预热素材准备、Phase 2 `run_workflow.py` 和 Phase 3 预热产物验收。它**不会跳过**：

- Phase 0.5 Docker 检查；
- Phase 0.58 PostgreSQL / checkpoint preflight；
- Phase 0.59 应用层数据库迁移；
- Phase 0.6 / 0.7 监控服务启动和创建台 readiness。

所以 `WarmupProfile=none` 依旧必须启动 `monitor_fastapi`，仍然会继承父 PowerShell 的环境变量。`none` 不是绕过本次故障的办法。

---

## 3. 原分析文档的正确性、完整性和一致性审查

### 3.1 已经正确且应保留的内容

| 原文档结论 | 审查结果 | 处理方式 |
|---|---|---|
| 异常值为 `''`，不是环境变量缺失 | 正确 | 保留，作为直接根因证据 |
| `config.py` 导入期 fail-closed | 正确 | 保留，不放宽白名单 |
| `monitor_fastapi.py` 导入 `config` 时失败 | 与代码一致 | 保留完整导入链 |
| Docker / PostgreSQL / checkpoint schema 已通过 | 与原始日志摘录一致 | 保留为已排除项 |
| PowerShell 真假判断导致假阳性日志 | 正确 | 升级为 P0 修复项 |
| `envBackup` 保存空字符串会令其在后续运行中继续存在 | 方向正确 | 补充生命周期和 `finally` 作用域分析 |
| `Remove-Item Env:STORYLINE_WEB_TOPIC_ENGINE` 可清除当前进程环境变量 | 正确 | 保留为立即恢复命令 |
| 不建议放宽 `config.py` 白名单 | 正确 | 作为设计约束保留 |
| Phase 0.6 前增加 Python 配置导入预检 | 正确 | 细化为先完成环境规范化，再执行预检 |

### 3.2 原文档缺失或需要修订的问题

| 优先级 | 原文档问题 | 影响范围 | 更优解决方案 |
|---|---|---|---|
| **P0** | 只定位了“子进程拿到空串”，没有把启动脚本缺少默认值规范化明确列为代码层直接缺陷 | 所有 Windows 生产启动，尤其调用方 shell 曾设置空值的情况 | `envBackup` 完成后立即读取原始 Process 值；未设置/空串/空白统一显式解析为 `mediacrawler`，非空非法值仍交由 `config.py` 拒绝 |
| **P0** | 仅指出 `$wtEngine` 回显存在盲区，没有要求把日志值和实际注入值绑定为同一个变量 | 启动诊断可能误导运维，导致错误定位到其他服务 | 新增 `$ResolvedStorylineWebTopicEngine`，注入、日志、Python 预检和 PID 指纹统一使用它 |
| **P1** | 建议 `finally` 遇到空串就删除环境变量 | 调用方环境被启动脚本擅自改写；无法恢复调用前状态 | 不改“精确恢复”语义；临时将有效值注入子进程，`finally` 原样恢复 `$null`、空串或有效值 |
| **P1** | 没有说明当前主 `try/finally` 开始位置太晚 | 环境注入之后、主 `try` 之前发生 `throw/exit` 时，恢复逻辑可能不执行 | 将主 `try` 起点前移到环境变量备份/注入之前，确保所有变更和提前退出都经过 `finally` |
| **P1** | 未检查 MediaCrawler 诊断的异常处理方式 | `import config` 失败会在诊断中被捕获并降级为 warning，主流程随后仍创建 Uvicorn 子进程 | 增加独立的强制配置导入预检；诊断模块只承担 MediaCrawler 安装诊断，不替代配置预检 |
| **P1** | 未检查监控服务配置指纹是否包含网页话题引擎 | 修改引擎后可能复用旧 monitor，继续使用旧 Python 进程环境 | 将 engine 和关键登录检索配置纳入哈希指纹；指纹不一致时沿用现有“仅重启已确认归属进程”的规则 |
| **P1** | 未验证 `WarmupProfile=none` 与本故障的关系 | 容易误以为 none 跳过 Uvicorn 或不加载 `config.py` | 明确 none 只跳过工作流预热，不跳过监控服务和 readiness |
| **P1** | 没有检查现有测试的覆盖范围 | 静态断言无法覆盖真实 PowerShell 环境变量语义、`Start-Process` 环境快照和子进程导入失败 | 增加启动脚本文本契约测试和 Windows PowerShell 集成验收 |
| **P2** | 对空串首次写入者的推断略显确定 | 不能据此认定一定是用户执行 `$env:VAR=$null` | 只将“父进程中存在空串”定为高概率；首次写入者保持未知，排查 profile、IDE、包装脚本和工具进程 |
| **P2** | 对 Process/User/Machine 环境查询结果的时点和进程身份说明不足 | 在另一个 PowerShell 会话查到 `$null`，不能反证原失败会话曾经为空串 | 记录查询进程 PID、时间、作用域；只有同一 PID、同一时点的结果才能相互印证 |
| **P2** | 缺少本次异常的自动化回归测试 | 同类问题可能在后续改动中复发 | 新增 unset / empty / whitespace / valid / invalid 五类场景 |
| **P2** | 没有列明本地事故日志不在 GitHub 跟踪树中 | 无法从远端复核新一轮启动的日志 | 每次复验保存 start log、monitor log、PID JSON 和提交 SHA |

### 3.3 关于原文档“空串来源”的证据等级

需要严格区分三个层次：

1. **已确证**：失败的 Python 进程读取到 `STORYLINE_WEB_TOPIC_ENGINE=''`。
2. **高概率**：空字符串来自启动脚本父 PowerShell 进程环境，并由 `Start-Process` 的环境快照传递给 `cmd.exe` 和 Python。
3. **未确证**：究竟是用户手工命令、PowerShell profile、VS Code 集成终端、WorkBuddy、计划任务还是其他包装脚本首次设置了空字符串。

原文档提出 `$env:STORYLINE_WEB_TOPIC_ENGINE = $null` 或 `""` 是可能触发方式，但没有当前失败 PowerShell 进程完整命令历史或环境块取证，不能认定首次写入者。

如果所谓“Process/User/Machine 都为 null”是在**另一个新开的 PowerShell 会话**中检查，不能证明 PID 27648 在失败时的进程级值为 null。如果确实在 PID 27648 同一进程、同一时间读取到 Process 为 null，则它与 Python 子进程收到空字符串之间存在证据矛盾，需要检查是否存在包装器在两次查询之间注入环境变量。

### 3.4 为什么不能直接改 `finally` 删除空串

原文档建议将：

```powershell
if ($null -eq $old) {
    [Environment]::SetEnvironmentVariable($name, $null, 'Process')
} else {
    [Environment]::SetEnvironmentVariable($name, $old, 'Process')
}
```

改成空串也删除。**不推荐。**

原因：

- `$envBackup` 的职责是保存调用方启动脚本前的环境快照；
- 生产启动过程只应临时调整自己的子进程环境；
- 脚本结束后应恢复调用方原值，不能擅自修改交互式 PowerShell 会话；
- 即使把原值 `''` 改成删除，也只是清理当前会话污染，没有建立启动入口的默认配置契约；
- 对其他合法支持“空字符串具有特殊含义”的变量，统一删除还可能破坏既有语义。

更合理的方式是：**启动期间子进程拿到规范化值，父进程结束后恢复调用前原值。** 用户也可以主动使用 `Remove-Item Env:STORYLINE_WEB_TOPIC_ENGINE` 永久清理当前交互式会话。

---

## 4. 根因分级与影响评估

| ID | 优先级 | 问题 | 是否由当前代码确认 | 影响 |
|---|---|---|---|---|
| R-01 | **P0** | 启动脚本没有将缺失/空白 engine 值规范化后再启动 monitor | 是 | Uvicorn 导入 `config.py` 失败，7860 服务无法启动 |
| R-02 | **P0** | PowerShell 使用真假判断输出 engine，空串显示为默认值 | 是 | 诊断回显与 Python 子进程实际配置不一致，定位困难 |
| R-03 | **P1** | MediaCrawler 诊断的 `import config` 异常被捕获且不阻断 | 是 | 配置错误延迟到 Uvicorn 子进程启动阶段才暴露 |
| R-04 | **P1** | 监控配置指纹不包括 `STORYLINE_WEB_TOPIC_ENGINE` | 是 | 变更引擎后可能复用带旧环境的服务进程 |
| R-05 | **P1** | envBackup/注入和部分配置校验在主 `try/finally` 之前 | 是 | 某些早期异常退出路径可能不恢复已变更环境变量 |
| R-06 | **P1** | 缺少空串环境场景和子进程配置测试 | 是 | 修复后容易回归，静态检查无法证明启动成功 |
| R-07 | P2 | 空字符串首次来源未知 | 是，证据缺失 | 无法准确定位外部注入源，但不阻止通过启动脚本修复防复发 |
| R-08 | P2 | 最新复现批次的日志未纳入仓库 | 是，远端 tree 未包含 `logs/` | 无法确认用户最后一次启动是否仍为同一故障 |

### 4.1 影响边界

- **直接受影响**：`monitor_fastapi` / Uvicorn（7860）、`/`、`/console`、`/api/console/*`、后续由 monitor 派生的 Agent Gate / Worker 任务。
- **不会由该异常直接造成**：PostgreSQL 数据损坏、checkpoint schema 损坏、应用层迁移回滚、旧视频或草稿文件被删除。
- **Phase 2 / Phase 3**：由于 Phase 0.7 之前退出，通常不会执行；`WarmupProfile=none` 下本来就不执行 Phase 2/3 预热部分。
- **恢复成本**：清理或规范化环境变量、重新启动监控服务并通过 readiness；不需要清库、重建 checkpoint 表或删除任务产物。

---

## 5. 目标设计与不变量

### 5.1 环境变量唯一解析规则

启动脚本应形成单一解析变量：

```powershell
$ResolvedStorylineWebTopicEngine
```

后续所有用途必须引用这一解析结果或已注入环境变量：

- 父进程对子进程的配置注入；
- PowerShell 启动日志；
- Python `config.py` 导入预检；
- monitor 服务 PID 文件配置指纹；
- 启动后排错信息。

禁止继续使用 `if ($env:STORYLINE_WEB_TOPIC_ENGINE)` 作为默认值解析逻辑。

### 5.2 默认值策略

项目 `config.py` 已定义默认 engine 为 `mediacrawler`。PowerShell 启动脚本必须与它保持一致：

```text
未设置             → mediacrawler
空字符串           → mediacrawler（记录 warning）
纯空白             → mediacrawler（记录 warning）
合法非空值         → trim 后保留
非空非法值         → Python 配置预检失败，阻止启动
```

不能把任意非法值都回退到 `mediacrawler`，否则会掩盖拼写错误或过期的配置值。

### 5.3 保留 `config.py` fail-closed

本次不修改以下行为：

- 白名单仍为 `mediacrawler`、`bing_html`、`google_html`、`duckduckgo_html`、`stub`；
- 非空非法值依旧在 Python 导入期失败；
- mediacrawler 下强制登录闸门的限制依旧有效；
- 正常检索、人工登录关卡和平台回退链逻辑不变。

### 5.4 `finally` 必须精确恢复

调用方环境变量在启动前的状态可能为：未设置、空字符串、合法值或非法值。启动脚本只在运行期间临时设置解析后的值，退出后必须恢复调用前的原始状态。

### 5.5 `WarmupProfile=none` 不变

- 默认继续为 `none`；
- 不调用 `scripts/run_workflow.py`；
- 不执行 LangGraph 预热节点；
- 不触发预热 LLM；
- 保留 Docker / PostgreSQL / checkpoint schema / 应用层迁移 / monitor / readiness；
- 创建台真实任务必须由已就绪的 monitor 正常发起，不依赖 `video-001` 预热状态。

---

## 6. 推荐代码修复方案

> 以下是基于当前 `main` 代码结构编写的精确实施设计。实施时应先从最新 `main` 拉取代码，检查基线 SHA 是否仍为本文件记录的提交；若分支已前进，必须重新定位上下文，不要盲目覆盖文件。

### 6.1 P0：把环境变量解析放到所有子进程启动之前

**修改文件**：`start_production.ps1`  
**位置**：当前 `$envBackup` 备份列表和 foreach 备份逻辑之后、统一生产变量注入之前。

当前脚本已经把 `STORYLINE_WEB_TOPIC_ENGINE` 纳入 `$envBackup`，因此应在备份完成后解析并规范化。

建议逻辑：

```powershell
# 必须在 $envBackup 已完成原值快照后运行。
# 未设置/空值/纯空白均按 config.py 的项目默认值处理；非空非法值留给
# 后续 Python config 导入预检 fail-closed，不能静默回退。
$rawStorylineWebTopicEngine = [Environment]::GetEnvironmentVariable(
    'STORYLINE_WEB_TOPIC_ENGINE',
    [EnvironmentVariableTarget]::Process
)

if ($null -eq $rawStorylineWebTopicEngine) {
    $ResolvedStorylineWebTopicEngine = 'mediacrawler'
    $StorylineWebTopicEngineSource = 'default-unset'
} elseif ([string]::IsNullOrWhiteSpace($rawStorylineWebTopicEngine)) {
    $ResolvedStorylineWebTopicEngine = 'mediacrawler'
    $StorylineWebTopicEngineSource = 'default-empty-normalized'
    Write-PhaseWarn 'STORYLINE_WEB_TOPIC_ENGINE 原值为空/纯空白；启动子进程时规范化为项目默认值 mediacrawler。调用方环境将在脚本退出时恢复。'
} else {
    $ResolvedStorylineWebTopicEngine = $rawStorylineWebTopicEngine.Trim()
    $StorylineWebTopicEngineSource = 'process-environment'
}

# 显式注入有效值，确保之后创建的 cmd.exe / Python / Uvicorn / Worker
# 都继承同一个非空配置值。
$env:STORYLINE_WEB_TOPIC_ENGINE = $ResolvedStorylineWebTopicEngine
Write-Phase ("STORYLINE_WEB_TOPIC_ENGINE: {0} (source={1})" -f `
    $ResolvedStorylineWebTopicEngine, $StorylineWebTopicEngineSource)
```

实施注意：

1. 必须先完成 `$envBackup` 快照，再修改 `$env:STORYLINE_WEB_TOPIC_ENGINE`。
2. `$null`、`''`、`'   '` 必须明确区分并写入不同 source 标签；不要用简单 truthy 判断。
3. 不要自动把 `Mediacrawler` 转成小写，除非产品配置契约决定大小写不敏感。当前 `config.py` 白名单是小写精确匹配，应保持同一规则。
4. 合法值如 `bing_html` 必须保留，不能被默认值覆盖。
5. 非空非法值必须留到 Python 预检报出明确错误，不能在 PowerShell 中静默改写。
6. `finally` 应恢复原始空串，而不是永久删除；需要永久清理时由操作员显式 `Remove-Item`。

### 6.2 P0：配置日志必须使用解析后的实际值

当前存在以下逻辑：

```powershell
$wtEngine = if ($env:STORYLINE_WEB_TOPIC_ENGINE) {
    $env:STORYLINE_WEB_TOPIC_ENGINE
} else {
    'mediacrawler'
}
```

替换为：

```powershell
$wtEngine = $ResolvedStorylineWebTopicEngine
```

并建议无论引擎类型都回显一次：

```powershell
Write-PhaseOk (
    "网页话题检索引擎: engine={0}, source={1}" -f `
    $ResolvedStorylineWebTopicEngine, $StorylineWebTopicEngineSource
)
```

原有 mediacrawler 专属登录闸门检查保留：

```powershell
$mcGateRaw = if ($null -ne $env:STORYLINE_WEB_TOPIC_MC_LOGIN_GATE) {
    $env:STORYLINE_WEB_TOPIC_MC_LOGIN_GATE
} else {
    'true'
}
$mcGateOff = @('0', 'false', 'off', 'no') -contains $mcGateRaw.Trim().ToLowerInvariant()

if ($wtEngine -eq 'mediacrawler' -and $mcGateOff) {
    throw "STORYLINE_WEB_TOPIC_MC_LOGIN_GATE=$mcGateRaw 在 mediacrawler 引擎下不允许关闭(第13期 G-10;回退请显式切 STORYLINE_WEB_TOPIC_ENGINE=bing_html)"
}
```

该检查应位于主 `try/finally` 作用域内部，以便 `throw` 时执行环境恢复。

### 6.3 P1：在 MediaCrawler 诊断之前增加强制 Python 配置预检

**目标**：把导入期配置错误从 Phase 0.6 提前到启动脚本早期，避免先启动 Docker、PostgreSQL 或 Uvicorn 后才暴露。

**建议位置**：完成生产环境变量注入后、MediaCrawler 安装诊断之前；必须处于覆盖环境恢复的主 `try/finally` 中。

建议流程：

1. 确认主 `.venv` 的 Python 可执行文件存在；
2. 将当前目录切到仓库根目录，确保 `import config` 使用本仓库代码；
3. 执行一次独立 Python 进程导入 `config`；
4. 输出 JSON 形式的实际 engine；
5. 非零退出、无 JSON 输出或 Python 解析出来的 engine 与 PowerShell 解析值不一致时，立即中止启动；
6. 输出脱敏后的诊断尾部，不打印 DB DSN、API key 或配置文件全文。

建议代码：

```powershell
if (-not (Test-Path -LiteralPath $VenvPy -PathType Leaf)) {
    Write-PhaseErr "找不到主虚拟环境 Python: $VenvPy；请先完成项目依赖安装。"
    exit 18
}

$configCheckPy = @'
import json
import config
print(json.dumps({"web_topic_engine": config.STORYLINE_WEB_TOPIC_ENGINE}))
'@
$configCheckOutput = @()
$configCheckExit = 1
$configCheckResult = $null

Push-Location $RepoRoot
try {
    try {
        $configCheckOutput = @(& $VenvPy -c $configCheckPy 2>&1)
        $configCheckExit = $LASTEXITCODE
    } catch {
        $configCheckOutput += $_.Exception.Message
        $configCheckExit = 1
    }
} finally {
    Pop-Location
}

if ($configCheckExit -eq 0) {
    $jsonLine = $configCheckOutput |
        Where-Object { "$($_)".Trim().StartsWith('{') } |
        Select-Object -Last 1
    if ($null -ne $jsonLine) {
        try {
            $configCheckResult = "$jsonLine" | ConvertFrom-Json -ErrorAction Stop
        } catch {
            $configCheckResult = $null
        }
    }
}

if ($configCheckExit -ne 0 -or
    $null -eq $configCheckResult -or
    $configCheckResult.web_topic_engine -cne $ResolvedStorylineWebTopicEngine) {
    Write-PhaseErr "Python config 导入预检失败或解析值不一致；停止启动，尚未创建 monitor 子进程。"
    Write-Phase ("PowerShell resolved engine: {0}" -f $ResolvedStorylineWebTopicEngine) 'Yellow'
    Write-SubProcessOutput -Lines $configCheckOutput -Prefix '    '
    exit 31
}

Write-PhaseOk (
    "Python config 导入预检通过: engine={0}" -f `
    $configCheckResult.web_topic_engine
)
```

说明：

- `exit 31` 是建议新增的“应用配置导入预检失败”专用退出码；实施前应再次检查最新脚本退出码表，避免与新提交冲突。
- 这里执行的是 `import config`，不应建立数据库连接，也不应调用模型、MediaCrawler 搜索或启动浏览器。
- 必须保证上述预检发生在创建 Uvicorn 子进程前。
- 当前 MediaCrawler 诊断块里的 `try/catch` 仍可保持“软依赖安装诊断失败只告警”的语义；它不再负责兜底 Python 总配置校验。

### 6.4 P1：将 engine 纳入 monitor 配置指纹

当前 `Get-WebConfigFingerprint` 的哈希输入是：

```text
<PostgresUri>|<LlmBackend>|<MonitorHost>|<GateConfig>
```

其中 `$gateConfigFingerprint` 当前主要包含 Agent / MCode launcher 配置，不包含网页话题引擎。这个设计存在配置漂移风险：同一个健康的 monitor 可能带着旧 engine 环境继续运行。

建议在计算 `$expectedFp` 前添加运行时配置摘要：

```powershell
$webTopicRuntimeFingerprint = @(
    "engine=$ResolvedStorylineWebTopicEngine",
    "mc_login_gate=$(if ($null -eq $env:STORYLINE_WEB_TOPIC_MC_LOGIN_GATE) { 'true' } else { $env:STORYLINE_WEB_TOPIC_MC_LOGIN_GATE.Trim() })",
    "mc_platform=$(if ([string]::IsNullOrWhiteSpace($env:STORYLINE_WEB_TOPIC_MC_PLATFORM)) { 'xhs' } else { $env:STORYLINE_WEB_TOPIC_MC_PLATFORM.Trim() })",
    "mc_fallback_platforms=$(if ($null -eq $env:STORYLINE_WEB_TOPIC_MC_FALLBACK_PLATFORMS) { 'dy,ks,bili' } else { $env:STORYLINE_WEB_TOPIC_MC_FALLBACK_PLATFORMS.Trim() })",
    "login_human_gate=$(if ([string]::IsNullOrWhiteSpace($env:STORYLINE_LOGIN_HUMAN_GATE)) { 'required' } else { $env:STORYLINE_LOGIN_HUMAN_GATE.Trim() })",
    "login_gate_platforms=$(if ([string]::IsNullOrWhiteSpace($env:STORYLINE_LOGIN_GATE_PLATFORMS)) { 'xhs,dy' } else { $env:STORYLINE_LOGIN_GATE_PLATFORMS.Trim() })"
) -join ';'

$gateConfigFingerprint = "$gateConfigFingerprint|web_topic=$webTopicRuntimeFingerprint"
```

然后沿用当前调用：

```powershell
$expectedFp = Get-WebConfigFingerprint `
    -Uri $PostgresUri `
    -LlmBackend $env:CONSOLE_LLM_BACKEND `
    -BindHost $MonitorHost `
    -GateConfig $gateConfigFingerprint
```

注意：

- `STORYLINE_WEB_TOPIC_MC_FALLBACK_PLATFORMS` 的空字符串表示显式关闭平台回退，不能像 engine 一样强制规范化为默认值；指纹必须区分“未设置”和“显式空串”。
- `STORYLINE_LOGIN_GATE_PLATFORMS` 和人工关卡模式的默认值应与 `config.py` 当前语义保持一致。若配置默认值已变化，必须同步更新指纹默认值。
- 只把摘要输入 SHA-256，不把完整配置直接写到 PID JSON；PID 文件继续只保存短哈希。
- 首次上线该改动后，旧 PID 文件的指纹与新指纹不同，应该触发已有“确认归属后受控重启”分支。不能因此放宽“未知进程不杀”的纪律。

### 6.5 P1：扩大 `try/finally` 覆盖范围

当前 `start_production.ps1` 在环境变量备份、注入、MediaCrawler 诊断和 engine/login gate 检查之后才开始主 `try { ... } finally { ... }`。因此，某些在这个位置之前发生的 `throw` 或 `exit` 不会经过末尾 `finally`。

建议调整结构：

```powershell
# WhatIf 仍在这里之前处理；WhatIf 必须零副作用。

$envBackup = @{}

try {
    # 1. 捕获全部待修改环境变量的 Process 原始值
    foreach ($name in $namesToBackup) {
        $envBackup[$name] = [Environment]::GetEnvironmentVariable($name, 'Process')
    }

    # 2. 解析并规范化 STORYLINE_WEB_TOPIC_ENGINE
    # 3. 注入生产环境变量
    # 4. Python config 导入预检
    # 5. MediaCrawler 安装诊断 / login gate 配置校验
    # 6. 原有 Phase 0.5 / 0.58 / 0.59 / 0.6 / 0.7 / 2 / 3
}
finally {
    foreach ($name in $envBackup.Keys) {
        $old = $envBackup[$name]
        if ($null -eq $old) {
            [Environment]::SetEnvironmentVariable($name, $null, 'Process')
        } else {
            [Environment]::SetEnvironmentVariable($name, $old, 'Process')
        }
    }
}
```

具体实施时：

1. `$envBackup = @{}` 必须位于 `try` 之外，以便 `finally` 总能访问；
2. 将当前较晚的主 `try {` 起点移动到备份/注入之前；
3. 保留脚本现有唯一 `finally`，不要再嵌套第二套互相覆盖的恢复逻辑；
4. 确认 `-WhatIf` 路径仍在日志目录创建、环境变量修改、进程启动之前退出；
5. 检查所有 `exit` 路径是否仍会执行 `finally`；
6. Phase 2 临时覆盖及其 `Remove-Item` 清理保留，最后再由 `finally` 恢复调用方原值。

### 6.6 P1：保留 Phase 0.6 / 0.7 和 `WarmupProfile=none` 现有语义

以下步骤不得因本次修复而删除或降级：

| Phase | 要求 | 本次变更 |
|---|---|---|
| Phase -1 | 参数校验、profile 解析、WhatIf 计划 | 不变 |
| Phase -0 | 环境快照和生产环境变量注入 | 加入 engine 规范化并扩大 try/finally 保护 |
| Phase 0 | 预热输入素材及 initial state | none 继续跳过；smoke/full 保留 |
| Phase 0.5 | Docker daemon | 保留 |
| Phase 0.58 | Pre-flight 六步：PostgreSQL、连接性、checkpoint schema | 保留，只执行一次 |
| Phase 0.59 | 应用层数据库迁移 | 保留，所有 profile 必跑 |
| Phase 0.6 | `monitor_fastapi:app` 启动/复用 | 加入有效 engine 环境，并扩展配置指纹 |
| Phase 0.7 | monitor PID / 端口 / HTTP 健康检查 | 保留 |
| Phase 0.7b | `/console`、config API、history schema、Agent readiness | 保留，不允许 `-SkipPhase3` 绕过 |
| Phase 2 | `run_workflow.py` 预热 | none 跳过；smoke/full 保留现有隔离行为 |
| Phase 3 | 预热产物验收 | none 标记 N/A；smoke/full 保留 |

---

## 7. 测试设计与验收矩阵

### 7.1 新增单元测试

建议新增：

```text
tests/unit/test_start_production_web_topic_engine.py
```

现有 `tests/unit/test_start_production_warmup_profile.py` 是纯文本静态断言，不执行 PowerShell；新测试可沿用静态合同检查，但必须增加 Windows 运行验收。

必须覆盖以下静态合同：

| ID | 用例 | 断言 |
|---|---|---|
| UT-01 | 原始环境变量未设置 | 解析代码明确将有效值设为 `mediacrawler` |
| UT-02 | 原始环境变量为空串 | 解析代码明确识别空串，并记录 warning / source |
| UT-03 | 原始环境变量全空白 | 按空串策略处理 |
| UT-04 | 合法 engine | 使用 `.Trim()`，不强制覆盖为默认值 |
| UT-05 | 非空非法 engine | 不能静默回退；由 Python 导入预检失败阻断 |
| UT-06 | 日志一致性 | 不再使用 `if ($env:STORYLINE_WEB_TOPIC_ENGINE)` 作为实际配置解析 |
| UT-07 | Python 预检 | 在 Uvicorn `Start-Process` 之前执行 `import config` |
| UT-08 | 配置一致性 | Python 输出 engine 必须等于 `$ResolvedStorylineWebTopicEngine` |
| UT-09 | 指纹 | engine 必须进入 `Get-WebConfigFingerprint` 的哈希输入 |
| UT-10 | 环境恢复 | `finally` 仍按原始值恢复，不把空串一律删除 |
| UT-11 | try/finally | 环境变量写入之后的 `throw/exit` 都在恢复作用域内 |
| UT-12 | none 行为 | 不调用 `run_workflow.py`，但继续运行 monitor 和 readiness |

### 7.2 Windows PowerShell 实际集成测试

这些测试必须在项目实际生产 Windows 环境中执行。至少覆盖 PowerShell 7；如果日常操作仍使用 Windows PowerShell 5.1，还必须在 5.1 中补测。

| ID | 初始条件 | 执行 | 预期结果 |
|---|---|---|---|
| IT-01 | `STORYLINE_WEB_TOPIC_ENGINE` 未设置 | 默认启动或 `-WarmupProfile none` | 解析成 `mediacrawler`，Python config 预检通过 |
| IT-02 | 环境变量为 `''` | `-WarmupProfile none` | warning 明确指出空值已规范化；monitor 不再因 engine 空串退出 |
| IT-03 | 环境变量为 `'   '` | `-WarmupProfile none` | 与 IT-02 一致 |
| IT-04 | 环境变量为 `bing_html` | 启动 | 保留 `bing_html`，日志和 Python 预检一致 |
| IT-05 | 环境变量为 `invalid_engine` | 启动 | Python config 预检失败，不能进入 Phase 0.6，不应启动 Uvicorn |
| IT-06 | 环境变量为 `mediacrawler` 且登录闸门关闭 | 启动 | 原 G-10 fail-closed 生效，不得静默放行 |
| IT-07 | monitor 已运行，engine 指纹不同 | 再次启动 | 仅对 PID 文件证明归属的项目进程执行受控重启 |
| IT-08 | 7860 被未知进程占用 | 启动 | 保持 exit 23，不杀未知进程 |
| IT-09 | 空串父环境，启动成功 | 脚本退出后检查父环境 | 父 PowerShell 恢复成启动前空串；monitor 子进程使用有效 `mediacrawler` |
| IT-10 | 空串父环境，配置预检失败（可通过临时注入无效其他配置模拟） | 脚本退出后检查父环境 | `finally` 仍恢复原始值 |
| IT-11 | `WarmupProfile=none` | 启动 | monitor / readiness 正常；无 Phase 2 run、无 node.started 事件、无 LLM 调用 |
| IT-12 | `WarmupProfile=full` | 启动 | Phase 2 临时 `bing_html` 和 human gate off 仅影响预热子进程；monitor 真实任务配置不受污染 |
| IT-13 | `WarmupProfile=smoke` | 启动 | Stub、EN 和 Assembly 临时变量仍按 smoke 设计隔离，退出后完整恢复 |

### 7.3 Python 单元和导入验证

仓库根目录执行：

```powershell
.\.venv\Scripts\python.exe -c "import config; print(config.STORYLINE_WEB_TOPIC_ENGINE)"
```

分别测试：

```powershell
# 未设置：预期 mediacrawler
Remove-Item Env:STORYLINE_WEB_TOPIC_ENGINE -ErrorAction SilentlyContinue
.\.venv\Scripts\python.exe -c "import config; print(config.STORYLINE_WEB_TOPIC_ENGINE)"

# 显式空串：直接 Python 导入仍应 fail-closed；由 start_production.ps1 规范化
$env:STORYLINE_WEB_TOPIC_ENGINE = ''
.\.venv\Scripts\python.exe -c "import config"
# 预期：ValueError，证明 config.py 严格校验没有被削弱

# 合法值：预期 bing_html
$env:STORYLINE_WEB_TOPIC_ENGINE = 'bing_html'
.\.venv\Scripts\python.exe -c "import config; print(config.STORYLINE_WEB_TOPIC_ENGINE)"

# 非法值：预期 ValueError
$env:STORYLINE_WEB_TOPIC_ENGINE = 'invalid_engine'
.\.venv\Scripts\python.exe -c "import config"
```

注意：这是验证 `config.py` 的独立行为，不代表启动脚本已修复。启动脚本修复后的空串测试应通过其 PowerShell 规范化路径执行。

### 7.4 完整测试命令

先执行新增测试和相关已有测试：

```powershell
.\.venv\Scripts\python.exe -m pytest tests\unit\test_start_production_web_topic_engine.py tests\unit\test_start_production_warmup_profile.py tests\unit\test_start_production_llm_backend.py -q
.\.venv\Scripts\python.exe -m pytest tests\unit\test_check_console_readiness.py tests\unit\test_apply_app_migrations.py tests\unit\test_monitor_lifespan.py -q
```

项目允许的情况下再执行全量单元测试：

```powershell
.\.venv\Scripts\python.exe -m pytest tests\unit -q
```

PowerShell 语法解析：

```powershell
pwsh -NoProfile -Command "[ScriptBlock]::Create((Get-Content .\start_production.ps1 -Raw)) | Out-Null"
```

Windows PowerShell 5.1 环境也执行同样的解析检查：

```powershell
powershell.exe -NoProfile -Command "[ScriptBlock]::Create((Get-Content .\start_production.ps1 -Raw)) | Out-Null"
```

### 7.5 最终服务验收

启动：

```powershell
.\start_production.ps1 -WarmupProfile none
```

检查首页和创建台：

```powershell
Invoke-WebRequest http://127.0.0.1:7860/ -UseBasicParsing
Invoke-WebRequest http://127.0.0.1:7860/console -UseBasicParsing
```

检查创建台配置：

```powershell
$config = Invoke-RestMethod http://127.0.0.1:7860/api/console/config
$config | ConvertTo-Json -Depth 8
```

至少满足：

```text
HTTP /                     = 200
HTTP /console               = 200
/api/console/config.ok      = true
history_catalog_ready       = true（当 HISTORY_CATALOG_ENABLED=true）
gate.default_agent          = 非空
config_error                = 不存在或为空
```

检查运行记录 API：

```powershell
$runs = Invoke-RestMethod http://127.0.0.1:7860/api/console/runs
$runs | ConvertTo-Json -Depth 8
```

`/api/console/runs` 是 `web/api_console.py` 中声明的 GET 路由。其返回结构应按当前 API 实际 schema 检查，不应仅因 HTTP 200 就宣称真实工作流已完成。

最后通过创建台提交一条隔离测试任务，确认 Agent Gate / Worker 能正常启动。不要使用已有生产 `video-001` 作为破坏性测试线程。

---

## 8. 立即恢复步骤（代码合并前可执行）

> 本节仅清理当前 PowerShell 会话的空值并执行只读导入检查。它不修改 GitHub 文件、不清库、不删除任务产物。

### 8.1 在启动脚本所在的同一 PowerShell 会话检查

```powershell
$v = [Environment]::GetEnvironmentVariable(
    'STORYLINE_WEB_TOPIC_ENGINE',
    [EnvironmentVariableTarget]::Process
)

if ($null -eq $v) {
    '<null>：当前 Process 环境未设置，Python 会使用 mediacrawler 默认值'
} elseif ($v -eq '') {
    '<EMPTY STRING>：当前 Process 环境存在空串，会触发 config.py 白名单异常'
} elseif ([string]::IsNullOrWhiteSpace($v)) {
    '<WHITESPACE>：当前 Process 环境只有空白，strip 后同样会触发异常'
} else {
    "当前值='$v'；应为合法白名单值"
}
```

### 8.2 清理当前 PowerShell 会话

```powershell
Remove-Item Env:STORYLINE_WEB_TOPIC_ENGINE -ErrorAction SilentlyContinue
```

不要用下面的方式表示“删除”：

```powershell
$env:STORYLINE_WEB_TOPIC_ENGINE = ''
```

推荐使用 `Remove-Item Env:STORYLINE_WEB_TOPIC_ENGINE` 明确删除当前进程环境变量。

### 8.3 独立验证主虚拟环境配置

在仓库根目录执行：

```powershell
.\.venv\Scripts\python.exe -c "import config; print('engine =', config.STORYLINE_WEB_TOPIC_ENGINE)"
```

预期：

```text
engine = mediacrawler
```

如果仍报错：

1. 确认终端当前目录是仓库根目录；
2. 确认调用的是仓库主 `.venv\Scripts\python.exe`；
3. 检查 PowerShell profile、VS Code 集成终端、WorkBuddy、任务计划或包装脚本是否重新设置环境变量；
4. 再检查 `config.py` 报错是否已变成另一个配置项。

### 8.4 按项目流程重新启动

按项目现有 `restart-video-editor` skill 的固定六步流程执行，不要自行绕过启动脚本直接起 `monitor_fastapi.py` 或 Uvicorn。

启动后应检查：

- start 日志的实际 engine 值；
- monitor PID JSON 中 `reused` / `web_pid` / `config_fingerprint`；
- monitor 日志不再出现 `STORYLINE_WEB_TOPIC_ENGINE=''`；
- `/`、`/console`、`/api/console/config` 正常；
- `/api/console/runs` 不返回由 monitor 不可用导致的 503。

---

## 9. 对原始启动档位设计的保留要求

本次只修复启动环境配置，不得回退第15期已完成的启动档位改造。

### 9.1 保留 `none` 默认值

```powershell
.\start_production.ps1
# 等价于
.\start_production.ps1 -WarmupProfile none
```

必须继续满足：

- 不要求 `inputs/30s.mp4`；
- 不复制演示视频；
- 不生成预热 `initial_state`；
- 不使用 `video-001` 的历史 checkpoint 作为新启动结果；
- 不调用 `scripts/run_workflow.py`；
- 不执行 LangGraph 节点；
- 不调用 LLM；
- Phase 3 的预热产物审计标记 N/A；
- 仍运行 PostgreSQL、checkpoint schema、应用层迁移、monitor 和 readiness。

### 9.2 保留 `smoke` 隔离行为

```powershell
.\start_production.ps1 -WarmupProfile smoke
```

必须继续满足：

- 每次生成独立 smoke thread；
- 不覆盖正式 `video-001`；
- Stub 必须显式授权；
- `STORYLINE_WEB_TOPIC_ENGINE=bing_html` 和 `STORYLINE_LOGIN_HUMAN_GATE=off` 仅用于预热子进程；
- `STORYLINE_ENABLE_WEB_TOPIC_EN=0`、`ASSEMBLY_QC_GATE_ENABLED=0` 仅用于 smoke；
- 执行完成后恢复调用方原始环境变量；
- smoke 产物不得冒充正式用户交付结果。

### 9.3 保留 `full` 兼容性

```powershell
.\start_production.ps1 -WarmupProfile full
```

应继续保留显式全链预热能力。预热专用 engine / human gate 临时覆盖不得影响先于 Phase 2 启动的 monitor 进程，也不得污染 monitor 派生的真实创建台任务。

### 9.4 保留数据库迁移与 readiness

- Phase 0.58 的 checkpoint schema preflight 不得删除；
- Phase 0.59 的应用层迁移必须对所有 profile 执行；
- Phase 0.7b 的创建台 readiness 不能被 `-SkipPhase3` 关闭；
- 不允许通过关闭 history catalog 或绕开 Agent 配置来“让启动变绿”。

---

## 10. 实施阶段与执行顺序

### 阶段 A：变更前基线固定

1. 获取最新 `main` 并记录 HEAD SHA；
2. 确认工作区无未提交改动；
3. 保存当前 `start_production.ps1`、`config.py`、相关测试的基线副本或 SHA；
4. 保存本轮用户启动失败的完整日志和 PID JSON；
5. 确认当前 monitor 进程 PID、命令行和归属，不终止未知进程；
6. 不执行数据库删除、checkpoint 清理、历史产物清理。

**通过条件**：变更基线、日志批次、当前服务 PID 和配置都能追溯。

### 阶段 B：修复 PowerShell 配置解析

1. 将主 `try/finally` 起点前移到环境变量快照和注入之前；
2. `$envBackup` 捕获调用方原始 Process 值；
3. 新增 `$ResolvedStorylineWebTopicEngine`；
4. 未设置/空串/纯空白统一规范化为 `mediacrawler`；
5. 合法值 trim 后保留；
6. 非空非法值不静默回退；
7. 删除旧 `$wtEngine` truthy fallback；
8. 启动日志输出实际解析值和 source；
9. 确保异常退出也经过 `finally` 恢复环境。

**通过条件**：静态检查中不存在以 `if ($env:STORYLINE_WEB_TOPIC_ENGINE)` 解析默认值的旧逻辑；环境恢复测试通过。

### 阶段 C：增加 Python 配置预检

1. 检查主 venv Python 文件存在；
2. 在仓库根目录执行 `import config`；
3. 输出 engine JSON；
4. 与 PowerShell 解析值比较；
5. 失败时输出清晰错误并退出 31；
6. 确认失败时不会执行 Docker start、Pre-flight、Uvicorn Start-Process。

**通过条件**：非法配置在 Phase 0.5 前退出，正常默认值和合法引擎预检通过。

### 阶段 D：修复 monitor 指纹

1. 将 resolved engine 纳入 runtime config fingerprint；
2. 将影响 web-topic/login gate 的关键设置纳入指纹；
3. 继续只保存 SHA-256 截断值；
4. 旧指纹不一致时沿用受控重启；
5. 未知归属进程仍按 exit 23 阻断，不自动 kill。

**通过条件**：引擎改变会产生不同 fingerprint；环境无变化时可复用；进程归属不明时不杀进程。

### 阶段 E：补测试

1. 新增 `test_start_production_web_topic_engine.py`；
2. 扩展 `test_start_production_warmup_profile.py`；
3. 覆盖 unset/empty/whitespace/valid/invalid；
4. 覆盖 config import preflight；
5. 覆盖 fingerprint；
6. 覆盖 finally 恢复和早期退出；
7. 执行相关 pytest；
8. 在 Windows PowerShell 7 和实际使用的 5.1 版本运行语法与集成验证。

**通过条件**：新增单元测试全部通过，Windows 集成验收矩阵通过。

### 阶段 F：部署与真实启动验证

1. 使用修复后的代码启动 `-WarmupProfile none`；
2. 检查 `config.py` 实际 engine；
3. 检查 monitor PID 和日志；
4. 检查 `/`、`/console`、`/api/console/config`、`/api/console/runs`；
5. 从创建台创建隔离任务，确认 Agent Gate / Worker 可启动；
6. 确认没有预热 LangGraph 节点事件；
7. 保存启动日志、monitor 日志、PID JSON、测试报告和 commit SHA。

**通过条件**：监控服务和创建台功能正常，空串不会再传给 Python monitor，`none` 不会执行预热工作流。

---

## 11. 回滚策略

### 11.1 代码回滚

若新逻辑造成 PowerShell 兼容问题：

1. 保存失败日志、当前 commit SHA 和 `git diff`；
2. 回滚本次新增的 engine 解析 / 配置预检 / fingerprint 变更；
3. 不回滚已有 `WarmupProfile=none` 默认值；
4. 不回滚 Phase 0.59 应用层迁移；
5. 不删除数据库表、checkpoint、任务历史、输出视频或剪映草稿；
6. 保持原 `config.py` fail-closed 逻辑，临时用 `Remove-Item Env:STORYLINE_WEB_TOPIC_ENGINE` 恢复启动。

### 11.2 配置回滚

若操作员需要显式切换回 Bing HTML：

```powershell
$env:STORYLINE_WEB_TOPIC_ENGINE = 'bing_html'
.\start_production.ps1 -WarmupProfile none
```

这属于合法配置变更，不需要修改白名单或源码。要恢复项目默认值，可执行：

```powershell
Remove-Item Env:STORYLINE_WEB_TOPIC_ENGINE -ErrorAction SilentlyContinue
.\start_production.ps1 -WarmupProfile none
```

### 11.3 服务进程回滚

- 只允许根据 `monitor_pids_*.json` 和进程命令行确认本项目拥有的 monitor 进程后，执行已有受控停止/重启流程；
- 不允许 `Stop-Process` 或 `taskkill` 清理归属不明的 PID；
- 不因为端口不通就删除 PID 文件；
- 不删除数据库或历史输出目录。

---

## 12. 交付物清单

代码修复完成后应交付：

| 交付物 | 预期内容 |
|---|---|
| `start_production.ps1` | 环境变量规范化、统一日志值、Python config 预检、engine 指纹、try/finally 生命周期修复 |
| `tests/unit/test_start_production_web_topic_engine.py` | 新增 engine 环境解析静态合同测试 |
| `tests/unit/test_start_production_warmup_profile.py` | 补充 none / smoke / full 与环境恢复回归断言 |
| 第15期修复记录 MD | 实际改动文件、diff 摘要、测试结果、运行批次和证据路径 |
| 启动验证日志 | `start_*.log`、`monitor_*.log`、`monitor_pids_*.json` |
| 测试报告 | pytest 输出、PowerShell 5.1/7 解析结果和实际启动结果 |

---

## 13. 最终验收门槛

以下全部完成后，才允许标记本次问题已修复：

- [ ] `STORYLINE_WEB_TOPIC_ENGINE` 未设置时，启动子进程得到 `mediacrawler`。
- [ ] 调用方值为 `''` 时，启动脚本告警并规范化为 `mediacrawler`，而不是让 monitor 继承空串。
- [ ] 调用方值为纯空白时，同样规范化。
- [ ] 合法 `bing_html` 等配置不会被默认值覆盖。
- [ ] 非空非法配置在启动 Docker / PostgreSQL / monitor 之前被 Python 预检拒绝。
- [ ] PowerShell 日志和 Python 预检输出的 engine 一致。
- [ ] `config.py` 的白名单 fail-closed 行为未被削弱。
- [ ] MediaCrawler 登录闸门 G-10 不被绕过。
- [ ] engine 变化会改变 monitor 配置指纹。
- [ ] 指纹不一致时只受控重启项目已确认归属的进程。
- [ ] 未知进程占用 7860 时仍 fail-closed，不杀未知进程。
- [ ] 正常退出和提前失败都会恢复调用方原始环境变量。
- [ ] `-WarmupProfile none` 仍不运行 LangGraph 预热和 LLM 调用。
- [ ] Phase 0.58、0.59、0.6、0.7、0.7b 保持必需运行。
- [ ] `/`、`/console`、`/api/console/config` 返回预期状态。
- [ ] 创建台可以创建隔离任务并正常进入 Agent Gate / Worker。
- [ ] 新增测试、原有相关单元测试和 Windows 集成测试通过。
- [ ] 本轮完整日志和 PID JSON 已归档，可追踪到代码提交。

**最终判定原则：**“Python 直接 `import config` 成功”只是配置导入级验证；“Uvicorn PID 存活且 HTTP 200”只是服务存活级验证；“创建台 API readiness 通过”只是创建台配置级验证。只有在这三层均通过，并且创建台真实任务能够创建、Worker 能推进节点时，才可以认定启动恢复完成。

---

## 14. 本次只读审查结论与尚未执行事项

### 已完成

- [x] 读取并复核原始第15期事故分析文档。
- [x] 核对 `main` 分支当前代码与提交基线。
- [x] 核对 `config.py` 白名单和导入期异常机制。
- [x] 核对 `monitor_fastapi.py` 导入链。
- [x] 核对 `start_production.ps1` 环境变量备份、注入、日志、Phase 0.6、Phase 0.7、指纹和 `finally`。
- [x] 核对现有 WarmupProfile、readiness、monitor lifespan 测试。
- [x] 标记原文档中 `finally` 删除空串建议的副作用风险。
- [x] 形成 P0/P1/P2 问题清单、代码修复设计和验收矩阵。

### 尚未执行

- [ ] 尚未向 GitHub `main` 写入代码修改。
- [ ] 尚未创建分支、提交或推送修复。
- [ ] 尚未在用户 Windows 主机执行 PowerShell 集成测试。
- [ ] 尚未启动或停止任何生产进程。
- [ ] 尚未修改 PostgreSQL 数据或运行数据库迁移。
- [ ] 尚未验证 23:30:32 之后是否存在另一轮不同错误，因为新一轮 `logs/` 未出现在远端仓库跟踪文件中。

**下一步实施范围建议**：仅修改 `start_production.ps1` 和新增/扩展启动测试；不改 `config.py` 白名单、不调整 LangGraph 图、不修改数据库 schema、不清理任何历史数据或草稿。
