# 启动预检失败诊断分析：`Python config 导入预检失败或解析值不一致`（exit 31）

> **版本**：v1.0
> **日期**：2026-12-14
> **代码基线**：`f713cb2`（feat(startup): 第15期启动预热档位化并落地登录关卡内核锁与 BAD_NONCE 修复）
> **涉及批次**：`start_20261214_001122`（00:11:22）、`start_20261214_002727`（00:27:27）
> **分析对象**：`start_production.ps1` 的 Python config 导入预检（R-03）
> **结论摘要**：两次失败均属「① 导入预检失败」，**不是**「③ 解析值不一致」；00:27 的引擎值本身合法（mediacrawler），真实触发变量未被日志记录，需按本文 §9 补齐证据。

---

## 0. 执行摘要

启动脚本在创建任何子进程之前，会用项目 venv 独立执行一次 `import config` 预检，把 Python 实际解析出的 `STORYLINE_WEB_TOPIC_ENGINE` 与 PowerShell 解析值比对。任一判定分支不通过即打印本提示并 `exit 31`，**monitor 子进程尚未创建**。

这句提示由**三个判定分支共用**（`start_production.ps1:613-620` 的三个 OR 条件），必须靠日志特征区分：

| 分支 | 触发条件 | 本次批次归属 |
|---|---|---|
| ① 导入预检失败 | Python 子进程非零退出（`import config` 抛异常） | **00:11、00:27 均属此类** |
| ② 解析失败 | exit=0 但输出中无 `{` 开头的 JSON 行 | 未出现 |
| ③ 解析值不一致 | exit=0、JSON 可解析，但 engine 值与 PowerShell 解析值不同 | 未出现 |

判别依据：两次失败日志末行均为 `程序"python.exe"以非零退出代码结束: 1 (0x00000001)。`——只要出现这一行，就必然是 ① 类，因为 ②③ 都发生在 Python 成功退出之后，不会产生非零退出码。

00:27 的关键矛盾是：`PowerShell resolved engine: mediacrawler`（合法值），但 Python 仍 exit 1。这证明失败点不在引擎值本身，而在 `config.py` 导入期**其他** fail-closed 校验变量被调用方会话残留值触发。

---

## 1. 现象与原始日志

### 1.1 失败日志原文

`logs/start_20261214_002727.log`（全文 8 行）：

```text
[00:27:27] ! STORYLINE_WEB_TOPIC_ENGINE 原值为空/纯空白;启动子进程时规范化为项目默认值 mediacrawler。调用方环境将在脚本退出时恢复。
[00:27:27] STORYLINE_WEB_TOPIC_ENGINE: mediacrawler (source=default-empty-normalized)
[00:27:27] 注入环境变量(所有子进程启动之前;脚本结束时还原): POSTGRES_URI = postgresql://postgres:***@localhost:5432/video_workflow, APP_ENV = production, AGENT_GATE_CKPT_BACKEND = postgres, CONSOLE_LLM_BACKEND = mcode-cli, TTS_BACKEND = jianying, STORYLINE_TTS_PROVIDER = jianying, THREAD_ID = video-001, PYTHONIOENCODING = utf-8, PYTHONUTF8 = 1, CONSOLE_OUTPUTS_ROOT = ...\outputs(STORYLINE_MODE 已清除:human 模式已删)
[00:27:27] Console Gate Agent: mcode
[00:27:27] Console Gate MCode lock: set(file_exists=True); require_lock=
[00:27:27] ✗ Python config 导入预检失败或解析值不一致;停止启动,尚未创建 monitor 子进程。
[00:27:27] PowerShell resolved engine: mediacrawler
    程序"python.exe"以非零退出代码结束: 1 (0x00000001)。
```

`logs/start_20261214_001122.log`（全文 7 行）：

```text
[00:11:22] STORYLINE_WEB_TOPIC_ENGINE: invalid_engine (source=process-environment)
[00:11:22] 注入环境变量(所有子进程启动之前;脚本结束时还原): ...
[00:11:22] Console Gate Agent: mcode
[00:11:22] Console Gate MCode lock: set(file_exists=True); require_lock=
[00:11:22] ✗ Python config 导入预检失败或解析值不一致;停止启动,尚未创建 monitor 子进程。
[00:11:22] PowerShell resolved engine: invalid_engine
    程序"python.exe"以非零退出代码结束: 1 (0x00000001)。
```

### 1.2 成功批次对照

| 日志 | 预检行 |
|---|---|
| `start_20261214_000832.log:5` | `[00:08:33] ✓ Python config 导入预检通过: engine=mediacrawler` |
| `start_20261214_000930.log:5` | `[00:09:31] ✓ Python config 导入预检通过: engine=mediacrawler` |
| `start_20261214_001104.log:6` | `[00:11:05] ✓ Python config 导入预检通过: engine=mediacrawler` |

同一脚本、同一台机器、同一 venv，00:11:05 能通过、00:11:22 失败，说明预检机制本身可用，失败由**调用方环境差异**引入。

> 说明：用户截图中的提示措辞为「Python config 导入失败或解析失败；停止启动，防止启动出 monitor 子进程」，与当前仓库代码 `start_production.ps1:616` 的「Python config 导入预检失败或解析值不一致；停止启动，尚未创建 monitor 子进程」略有差异。本文以**仓库代码与实际日志**为准；截图差异可能来自终端字体渲染或较早版本脚本。

---

## 2. 提示的代码来源

### 2.1 预检在脚本中的位置

`start_production.ps1:565-571`（注释原文）：

```text
# 第15期修复(R-03):Python config 导入预检(强制,失败 exit 31)
#   2026-12-13 事故里,导入期配置错误要等到 Phase 0.6 Uvicorn 子进程才暴露,
#   前面已白跑 Docker/PostgreSQL 检查。这里在创建任何子进程之前用主 .venv
#   独立进程 import config,并把 Python 实际解析出的 engine 与 PowerShell
#   解析值比对;不一致或导入失败 → 立即中止,尚未创建 monitor 子进程。
#   只做 import,不连数据库、不调模型、不起浏览器。
```

### 2.2 预检实现（`start_production.ps1:578-625`，节选）

```powershell
$configCheckPy = @'
import json
import config
print(json.dumps({"web_topic_engine": config.STORYLINE_WEB_TOPIC_ENGINE}))
'@
...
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

if ($configCheckExit -ne 0) {
    $jsonLine = $configCheckOutput |
        Where-Object { "$($_)".Trim().StartsWith('{') } |
        Select-Object -Last 1
    if ($null -ne $jsonLine) {
        try { $configCheckResult = "$jsonLine" | ConvertFrom-Json -ErrorAction Stop }
        catch { $configCheckResult = $null }
    }
}

if ($configCheckExit -ne 0 -or
    $null -eq $configCheckResult -or
    $configCheckResult.web_topic_engine -cne $ResolvedStorylineWebTopicEngine) {
    Write-PhaseErr "Python config 导入预检失败或解析值不一致;停止启动,尚未创建 monitor 子进程。"
    Write-Phase ("PowerShell resolved engine: {0}" -f $ResolvedStorylineWebTopicEngine) 'Yellow'
    Write-SubProcessOutput -Lines $configCheckOutput -Prefix '    '
    exit 31
}
```

### 2.3 三个判定分支

| # | 条件表达式 | 语义 | 典型根因 |
|---|---|---|---|
| ① | `$configCheckExit -ne 0` | Python 进程非零退出 | `config.py` 导入期 `raise ValueError`；解释器/工作目录异常 |
| ② | `$null -eq $configCheckResult` | exit=0 但无 JSON 行或 JSON 解析失败 | stdout 被额外输出污染、print 被重定向、编码问题 |
| ③ | `$configCheckResult.web_topic_engine -cne $ResolvedStorylineWebTopicEngine` | 两端口径不一致（`-cne` 为大小写敏感比较） | 环境变量传递差异、大小写/空白差异、两进程读到不同值 |

注意 ③ 使用 `-cne`（case-sensitive not equal），`mediacrawler` 与 `MediaCrawler` 也会判为不一致。

---

## 3. 两类（三类）触发条件辨析

### 3.1 ① 导入预检失败

**失败位置**：预检子进程内部，`config.py` 模块顶层执行阶段。`config.py` 在 import 期做大量 fail-closed 校验，任一命中即抛 `ValueError`，Python 以 exit 1 退出。

已确认的导入期校验点（`config.py` 行号）：

| 行号 | 变量 | 校验规则 |
|---|---|---|
| 94 | `STORYLINE_WEB_TOPIC_ENGINE` | 必须在白名单 `(mediacrawler, bing_html, google_html, duckduckgo_html, stub)` |
| 132 | `STORYLINE_WEB_TOPIC_MC_PLATFORM` | 必须在平台白名单 |
| 155/160/166/171 | `STORYLINE_WEB_TOPIC_MC_FALLBACK_PLATFORMS` | 不得含空项/未准入平台/主平台/重复项 |
| 214 | `STORYLINE_WEB_TOPIC_MC_MAX_NOTES` | 1..10 |
| 224 | `STORYLINE_WEB_TOPIC_MC_TIMEOUT` | 30..900 |
| 235 | `STORYLINE_WEB_TOPIC_MC_CHAIN_TIMEOUT` | 30..1800 |
| 261 | `STORYLINE_WEB_TOPIC_MC_LOGIN_GATE` | mediacrawler 引擎下不得为 `0/false/off/no` |
| 277 | `STORYLINE_WEB_TOPIC_MC_LOGIN_GATE_TIMEOUT` | 60..1500 |
| 290 | `STORYLINE_WEB_TOPIC_MC_LOGIN_GATE_TOTAL_TIMEOUT` | 0 或 60..7200 |
| 309 | `STORYLINE_LOGIN_HUMAN_GATE` | 必须为 `required/auto_on_fail/off` |
| 328 | `STORYLINE_LOGIN_GATE_PLATFORMS` | 必须全在平台白名单 |
| 359/368 | `STORYLINE_LOGIN_GATE_MAX_ATTEMPTS` / `REENTRY_MAX` | 1..10 / 0..5 |
| 406-432 | `STORYLINE_WEB_TOPIC_REACH_ENDPOINT` | 非空、无空白、scheme http(s)、端口/主机合法 |
| 455/465/474/484/493/504 | `STORYLINE_WEB_TOPIC_REACH_*` | 各自范围校验 |
| 588 | `STORYLINE_MODE` | 只支持 `auto`（human 模式已删除） |

**日志特征**：末行出现 `程序"python.exe"以非零退出代码结束: 1 (0x00000001)。`，且其上方通常有 `-` 前缀的 Python traceback 行（本仓库场景被异常处理吞掉，见 §6.2）。

### 3.2 ② 解析失败

**失败位置**：预检子进程已成功退出（exit=0），脚本在 stdout 中过滤以 `{` 开头的行并 `ConvertFrom-Json`。

**触发条件**：
- `config.py` 导入期向 stdout 打印了非 JSON 内容，且最后一行不是合法 JSON；
- 输出编码错乱导致 `{` 开头的行识别失败；
- `print(json.dumps(...))` 的输出被 venv 的 `sitecustomize` 等改写。

**日志特征**：**没有**非零退出码行；`PowerShell resolved engine` 后无子进程输出或输出不含 JSON。

### 3.3 ③ 解析值不一致

**失败位置**：预检子进程已成功退出且 JSON 可解析，但 `web_topic_engine` 与 `$ResolvedStorylineWebTopicEngine` 不同。

**触发条件**：
- PowerShell 注入值与 Python 读取值不同（如注入发生在子进程创建之后、或变量名拼写差异）；
- 大小写差异（`-cne` 敏感）；
- 子进程读取到另一份同名但不同值的环境块（例如父进程与子进程环境快照不一致）。

**日志特征**：**没有**非零退出码行；子进程输出能看到 `{"web_topic_engine": "..."}` 与 `PowerShell resolved engine: ...` 两个不同值。

### 3.4 判别方法（一眼定性）

```text
有「非零退出代码」行  → ① 导入预检失败
无该行 + 无 JSON 回显   → ② 解析失败
无该行 + 有 JSON 且值不同 → ③ 解析值不一致
```

本次两个批次均命中「有非零退出代码行」→ **① 类**。

---

## 4. 启动链路中的失败位置

### 4.1 链路顺序（`start_production.ps1`）

```text
参数解析
  → 路径常量推导（96-131）
  → 环境变量备份 envBackup（412-447）
  → STORYLINE_WEB_TOPIC_ENGINE 唯一解析点（449-482）
  → 统一注入环境变量（484-562）
  → 【Python config 导入预检】（565-625）   ← 本次失败点
  → MediaCrawler 安装诊断（627-680+，软依赖仅告警）
  → preflight.ps1（Postgres/容器）
  → 应用层数据库迁移（Phase 0.59）
  → 启动 monitor / Uvicorn（Phase 0.6）
  → 预热（Phase 2/3）
```

### 4.2 为何会导致启动中止

- 预检失败直接 `exit 31`，不进入后续任何 Phase；
- 设计意图是 **fail-fast**：`config.py` 的配置在 import 期固化为模块常量，进程启动后无法再纠正。若放行，monitor/worker 会带着错误配置运行，直到业务节点才暴露，甚至产生「服务在跑、功能不可用」的假象；
- 第 15 期事故（`20261213_233032`）即空串 engine 导致 Uvicorn 在 ASGI 加载阶段退出，正是该预检要杜绝的场景。

### 4.3 为何 monitor 子进程尚未创建

- 预检位于所有 `Start-Process` 之前（紧接环境注入段之后）；
- 失败路径只执行 `Write-PhaseErr` / `Write-Phase` / `Write-SubProcessOutput` 后 `exit 31`，主流程末尾 `finally` 仅做环境变量还原；
- 因此 `monitor_fastapi.py` 未启动、7860 未监听、`monitor_pids_*.json` 未生成——日志中「尚未创建 monitor 子进程」是字面事实。

验证方式：

```powershell
Get-NetTCPConnection -LocalPort 7860 -ErrorAction SilentlyContinue
Get-Process python -ErrorAction SilentlyContinue | Select-Object Id,StartTime
```

失败批次对应时间点应无 7860 监听、无 monitor 进程。

---

## 5. 配置来源与配置项差异

### 5.1 配置来源清单

| 来源 | 作用 | 本次相关性 |
|---|---|---|
| 调用方 PowerShell 会话环境变量 | 最高优先级；脚本未覆盖的变量原样传入子进程 | **高度可疑** |
| 脚本 `envBackup` + 规范化/注入（412-562） | 备份、清除、钉值 | 已覆盖一部分变量 |
| `config.py` 默认值（`os.environ.get(..., 默认)`） | 变量缺失时的兜底 | 变量被污染时不生效 |
| `config.toml.local` | 本地配置覆盖 | 需核对是否含 `STORYLINE_*` |
| 上一次运行的 `finally` 还原 | 把备份值写回会话 | 可能把非法值「还」回会话 |

### 5.2 关键差集：脚本规范化覆盖 vs `config.py` 校验覆盖

**脚本 `envBackup` 内的 STORYLINE 变量**（412-447）：仅 `STORYLINE_WEB_TOPIC_ENGINE`、`STORYLINE_LOGIN_HUMAN_GATE`、`STORYLINE_WEB_TOPIC_MC_FALLBACK_PLATFORMS`、`STORYLINE_ENABLE_WEB_TOPIC_EN`、`STORYLINE_MODE`（另有 `ASSEMBLY_QC_GATE_ENABLED`）。

**`config.py` 导入期校验但脚本未清理的变量**（差集）：

- `STORYLINE_WEB_TOPIC_MC_PLATFORM`
- `STORYLINE_WEB_TOPIC_MC_MAX_NOTES` / `MC_TIMEOUT` / `MC_CHAIN_TIMEOUT`
- `STORYLINE_WEB_TOPIC_MC_LOGIN_GATE` / `MC_LOGIN_GATE_TIMEOUT` / `MC_LOGIN_GATE_TOTAL_TIMEOUT`
- `STORYLINE_LOGIN_GATE_PLATFORMS` / `LOGIN_GATE_MAX_ATTEMPTS` / `LOGIN_GATE_REENTRY_MAX`
- `STORYLINE_WEB_TOPIC_REACH_ENDPOINT` / `REACH_SOURCES` / `REACH_TIMEOUT` / `REACH_MAX_*` / `REACH_DAYS`
- `STORYLINE_AI_TRANSITION_*`、`NODE13_*`、`ASSEMBLY_*` 等数值型变量（`float()/int()` 转换失败同样会让 import 崩）

**结构性结论**：脚本只把 `STORYLINE_WEB_TOPIC_ENGINE` 等少数变量纳入解析与注入，而 `config.py` 的 fail-closed 覆盖面远大于此。**差集中任一变量在会话里残留非法值，预检必然 exit 1，而 `resolved engine` 仍显示合法的 mediacrawler**——与 00:27 的日志形态完全吻合。

### 5.3 高风险候选变量（按可能性排序）

1. `STORYLINE_WEB_TOPIC_MC_LOGIN_GATE`（设成 `0/false/off/no` 时，mediacrawler 下直接 ValueError）
2. `STORYLINE_WEB_TOPIC_MC_PLATFORM` / `MC_FALLBACK_PLATFORMS`（测试平台回退链时最常被手改）
3. `STORYLINE_MODE`（历史 human 模式的残留；脚本虽 `Remove-Item`，但其他入口不会）
4. `STORYLINE_LOGIN_HUMAN_GATE`（非法模式值）
5. 各数值型变量（`MC_MAX_NOTES`、`MC_TIMEOUT` 等）为非数字或被设成越界值

---

## 6. 日志证据

### 6.1 批次对照表

| 批次 | 预检结果 | resolved engine | 非零退出行 | 定性 |
|---|---|---|---|---|
| 00:08:33 | ✓ 通过 engine=mediacrawler | — | 无 | 正常 |
| 00:09:31 | ✓ 通过 engine=mediacrawler | — | 无 | 正常 |
| 00:11:05 | ✓ 通过 engine=mediacrawler | — | 无 | 正常 |
| 00:11:22 | ✗ 失败 | `invalid_engine` | 有（exit 1） | ① 导入失败（engine 非法） |
| 00:27:27 | ✗ 失败 | `mediacrawler` | 有（exit 1） | ① 导入失败（非 engine 变量） |

### 6.2 为什么日志没写出 Python 异常原文

`start_production.ps1:82-83`：

```powershell
$ErrorActionPreference = 'Stop'
$PSNativeCommandUseErrorActionPreference = $true
```

在这两个偏好下，native 命令一旦产生 stderr 输出或非零退出，就会抛 terminating error，直接进入 `589-595` 的 `catch`，`$configCheckOutput` 只保留 `$_.Exception.Message` 一行（"以非零退出代码结束"），完整 `ValueError` traceback 丢失。

对照实验（同一 venv、同一命令）：

- 关闭上述两个偏好：捕获到 5–9 行完整 traceback，含 `ValueError: STORYLINE_...`；
- 保持脚本偏好：仅捕获 1 行 `Traceback (most recent call last):` 或退出码行。

这是**日志缺陷**，不是异常不存在。诊断时必须绕过该偏好设置直接取异常。

---

## 7. 复现实验

在仓库根、使用 `.venv\Scripts\python.exe`，以文件化脚本（避免 `-c` 引号转义干扰）执行 `import config`：

| 场景 | 环境变量 | 结果 |
|---|---|---|
| 基线 | `STORYLINE_WEB_TOPIC_ENGINE=mediacrawler` | exit 0，输出 `{"web_topic_engine": "mediacrawler"}` |
| 非法引擎 | `STORYLINE_WEB_TOPIC_ENGINE=invalid_engine` | exit 1，`ValueError: ... 不在白名单` |
| 引擎合法 + 闸门关闭 | `STORYLINE_WEB_TOPIC_ENGINE=mediacrawler`、`STORYLINE_WEB_TOPIC_MC_LOGIN_GATE=0` | exit 1，`ValueError: ... 在 mediacrawler 引擎下不允许关闭` |
| 引擎合法 + 旧模式残留 | `STORYLINE_WEB_TOPIC_ENGINE=mediacrawler`、`STORYLINE_MODE=human` | exit 1，`ValueError: STORYLINE_MODE 只支持 'auto'` |

结论：**只要 `config.py` 任一导入期校验变量非法，Python 就 exit 1，而 PowerShell 侧仍显示合法的 mediacrawler**。这解释了 00:27 的现象，并排除了「引擎值本身有问题」的假设。

实验脚本为临时文件，已在本次分析后删除，仓库无残留。

---

## 8. 排查结论

1. **定性**：00:11:22 与 00:27:27 两次失败均属「① 导入预检失败」，**不是**「③ 解析值不一致」。依据是两次日志都出现「非零退出代码」行，而 ③ 类不会产生该行。
2. **00:11 的直接原因**：`STORYLINE_WEB_TOPIC_ENGINE=invalid_engine` 被原样注入，`config.py:94` 白名单校验拒绝。
3. **00:27 的直接原因**：引擎已被脚本正确规范化为 `mediacrawler`，排除引擎白名单问题；失败来自**另一项导入期校验变量**被调用方会话残留的非法值触发。
4. **00:27 的具体变量**：**现有日志无法证明**。原因是脚本的 `$ErrorActionPreference='Stop'` + `$PSNativeCommandUseErrorActionPreference=$true` 吞掉了 Python traceback，只留下退出码。这是证据缺口，不是分析能力问题。
5. **机制层面**：这不是 Docker、PostgreSQL、7860 端口、管理员权限或 Uvicorn 依赖问题——预检发生在这些步骤之前，任何前置检查都尚未执行。

---

## 9. 待补充信息（锁定具体变量）

在**产生失败的那个 PowerShell 会话**中执行（顺序不可颠倒）：

```powershell
Push-Location "C:\Users\wayyet\Downloads\开发代码\kuaishou\auto-video-editor"

# 1) 列出该会话全部 STORYLINE 残留变量（脱敏看名与值）
Get-ChildItem Env:STORYLINE_* | Sort-Object Name | Format-Table Name, Value -Auto

# 2) 直接取 Python 异常原文
.\.venv\Scripts\python.exe -c "import config; print(config.STORYLINE_WEB_TOPIC_ENGINE)"

Pop-Location
```

- 第 2 条成功会打印 `mediacrawler`；失败会给出完整的 `ValueError: STORYLINE_XXX=...`，即确切变量名。
- 若报 `ModuleNotFoundError: No module named 'config'`，检查工作目录是否为仓库根，以及 `.venv\pyvenv.cfg` 的 base 路径是否有效。
- 同时建议记录 00:08–00:27 之间在该会话执行过的 `$env:` 设置命令。

---

## 10. 修复与验证建议

### 10.1 立即恢复（不需改代码）

1. 按 §9 定位到具体变量后，修正或清除：`Remove-Item Env:变量名`；
2. 重新执行 `.\start_production.ps1`；
3. 验证通过标志：日志出现 `✓ Python config 导入预检通过: engine=mediacrawler`，随后进入 Phase 0.5；
4. 复核服务：`Get-NetTCPConnection -LocalPort 7860` 有监听，`/` 与 `/console` 返回 200。

### 10.2 根治加固（建议，需改代码）

| 优先级 | 措施 | 说明 |
|---|---|---|
| P1 | 预检失败时保留 Python stderr 原文 | 在调用子进程前临时保存并关闭 `$ErrorActionPreference='Stop'`、`$PSNativeCommandUseErrorActionPreference=$true`，结束后恢复（脚本 1404-1408 已有同类写法）；确保 `ValueError` 全文落到 `start_*.log` |
| P1 | 把 `config.py` 导入期校验变量全部纳入 `envBackup` + 规范化 | 或至少在预检前对差集变量做「非法则告警并给出变量名」的检查 |
| P2 | 两端口径统一后再比较 | ③ 类改用 `-ieq`（大小写不敏感）或对两侧同时 `.Trim().ToLower()`，避免大小写差异被误判 |
| P2 | 预检输出加结构化标记 | 例如 `PRECHECK_JSON:{...}`，避免 ② 类因 stdout 杂音误判 |
| P3 | 启动测试覆盖真实会话残留场景 | 现有 `test_start_production_web_topic_engine.py` 覆盖了空串/非法引擎，建议补充「引擎合法 + 其他导入期变量非法」用例 |

---

## 附录 A：关键行号索引

| 文件 | 行号 | 内容 |
|---|---|---|
| `start_production.ps1` | 82-83 | `$ErrorActionPreference='Stop'`、`$PSNativeCommandUseErrorActionPreference=$true` |
| `start_production.ps1` | 412-447 | `envBackup` 变量清单 |
| `start_production.ps1` | 449-482 | `STORYLINE_WEB_TOPIC_ENGINE` 唯一解析点 |
| `start_production.ps1` | 484-562 | 环境变量统一注入 |
| `start_production.ps1` | 578-625 | Python config 导入预检 + 三个判定分支 + exit 31 |
| `start_production.ps1` | 1404-1408 | 临时关闭 native 命令偏好设置的既有写法（可复用） |
| `config.py` | 94 | engine 白名单校验 |
| `config.py` | 132-171 | MC 平台/回退链校验 |
| `config.py` | 214-235 | MC 数值范围校验 |
| `config.py` | 261-290 | 登录闸门校验 |
| `config.py` | 309-368 | 人工登录关卡校验 |
| `config.py` | 588 | `STORYLINE_MODE` 只允许 auto |

## 附录 B：日志与证据文件

| 文件 | 说明 |
|---|---|
| `logs/start_20261214_001122.log` | 00:11:22 失败（invalid_engine） |
| `logs/start_20261214_002727.log` | 00:27:27 失败（mediacrawler，真实根因未记录） |
| `logs/start_20261214_000832.log` / `_000930.log` / `_001104.log` | 成功基线，均显示预检通过 |
| `docs/第15期开发/启动失败修复与执行计划-STORYLINE_WEB_TOPIC_ENGINE空串-20261213.md` | 预检（R-03）的设计来源 |
| `docs/第15期开发/启动失败根因分析-STORYLINE_WEB_TOPIC_ENGINE空串-20261213.md` | 第 15 期原始事故分析 |

---

> 本文仅为诊断分析，未修改任何生产代码。所引日志与实验均为本次会话实测；临时诊断脚本已清理，仓库无新增可执行文件。
