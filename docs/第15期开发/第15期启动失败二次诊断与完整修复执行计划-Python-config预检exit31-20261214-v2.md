# 第 15 期启动失败二次诊断与完整修复执行计划

> **文档版本**：v2.0  
> **日期**：2026-12-14（Asia/Singapore）  
> **项目**：`wayyet/auto-video-editor`  
> **目标分支**：`main`（修复实施建议先使用独立分支）  
> **当前代码基线**：`7d10da71282eb887013bf41ba82680dfaf39a4a9`  
> **前一代码基线**：`f713cb2db56df93041cd225d582e859cab8c8b9b`  
> **诊断批次**：`20261213_233032`、`20261214_001122`、`20261214_002727`  
> **核心问题**：第一轮修复已解决 `STORYLINE_WEB_TOPIC_ENGINE` 空字符串被 monitor 继承的问题，并加入了 `config.py` 导入预检；但第二轮启动仍在预检阶段以 exit 31 失败。现有预检捕获逻辑在 PowerShell 原生命令错误偏好设置下可能丢失 Python traceback，导致无法从日志确认 00:27 批次具体是哪一个配置项触发导入异常。  
> **处理边界**：本文完成代码级只读审查、诊断和可执行修复设计。尚未向 GitHub 写入源代码、尚未执行用户 Windows 主机上的 PowerShell 集成测试、尚未启动或停止生产服务、尚未操作数据库。

---

## 0. 执行摘要

### 0.1 最终结论

当前启动失败已经从“monitor 启动后才发现 `STORYLINE_WEB_TOPIC_ENGINE=''`”演变为“monitor 创建之前，Python `config.py` 导入预检检测到配置错误并主动阻断启动”。这意味着第一轮修复中的 fail-fast（快速失败）机制已经生效，但第二轮故障尚未被完整诊断。

当前可以确认的事实：

1. **2026-12-13 23:30:32**：Uvicorn 子进程继承 `STORYLINE_WEB_TOPIC_ENGINE=''`，`config.py` 导入期白名单校验抛出 `ValueError`，monitor 在 Phase 0.7 健康检查前退出。
2. **2026-12-14 00:11:22**：Python config 预检进程以 exit 1 退出，PowerShell 侧解析值为 `invalid_engine`。该批次可归类为引擎白名单校验失败。
3. **2026-12-14 00:27:27**：PowerShell 侧解析值已经是合法的 `mediacrawler`，但 Python config 预检仍以 exit 1 退出。该批次属于**其他导入期配置异常或导入运行时异常**，不再能归因于 engine 本身。
4. 00:27 批次日志没有记录 Python 的最终 `ValueError` / `TypeError` / `ModuleNotFoundError` 等异常原文，因此**目前不能证明具体是哪个环境变量**。`STORYLINE_WEB_TOPIC_MC_LOGIN_GATE`、平台回退配置、数值型配置等是候选项，不是已确认根因。
5. 当前 `main` 代码在 `7d10da7` 已包含第一轮 R-01～R-05 修复；但 `start_production.ps1` 的 Python 预检仍使用 `$PSNativeCommandUseErrorActionPreference = $true` 时的原生命令调用路径，异常进入 `catch` 后仅记录 `Exception.Message`，可能丢失 Python 完整 stderr / traceback。
6. `config.py` 导入期会解析大量环境变量。engine 合法只代表 engine 校验通过，不代表整个 `config.py` 可以成功导入。

**本轮最优先修复项：让预检可靠捕获 Python stdout、stderr、退出码，并将异常类型、具体配置变量名和修复指引完整写入启动日志。** 在确认实际异常前，不应清空所有环境变量、不应放宽配置校验，也不应修改数据库或删除任何历史数据。

### 0.2 当前 `main` 已经完成的第一轮修复（必须保留）

当前提交 `7d10da7` 的提交说明包含第 15 期 R-01～R-05。源码核对确认以下逻辑已经存在：

| 编号 | 已有实现 | 当前状态 | 本轮处理 |
|---|---|---|---|
| R-01 | 对 `STORYLINE_WEB_TOPIC_ENGINE` 区分未设置、空串/空白、合法非空值、非法非空值 | 已实现 | 保留，不重复实现 |
| R-02 | 使用 `$ResolvedStorylineWebTopicEngine` 统一注入和日志回显，移除旧 truthy 回退 | 已实现 | 保留 |
| R-03 | 在 Docker / PostgreSQL / Uvicorn 创建前执行 `import config` 预检，失败 exit 31 | 已实现，但错误输出捕获有缺陷 | 修复预检输出和错误分类 |
| R-04 | 将 engine、登录闸门和平台设置纳入 monitor 配置指纹 | 已实现 | 保留并回归验证 |
| R-05 | 将主 `try/finally` 前移，覆盖环境变量备份、注入、预检和启动流程 | 已实现 | 保留精确恢复语义 |

### 0.3 本轮修复目标

- [ ] 失败时完整记录 Python stderr / traceback，不再只显示“python.exe 退出代码 1”。
- [ ] 通过固定 JSON 标记区分导入失败、输出协议失败、引擎解析不一致、解释器启动失败。
- [ ] 00:27 一类“engine 合法、其他 config 项非法”的问题能够在日志中定位具体变量名。
- [ ] 保持 `config.py` 当前 fail-closed 行为，不将非法值静默改成默认值。
- [ ] 环境变量只按明确的配置契约处理，不批量清除用户自定义配置。
- [ ] 对 Python 预检测试环境进行隔离，避免测试机自身环境变量污染单测。
- [ ] 保持 monitor 指纹、进程归属、端口冲突和 `finally` 环境恢复行为。
- [ ] 保持 `WarmupProfile=none` 为默认值，且仍然启动 monitor、执行数据库预检/迁移和 readiness。
- [ ] 通过单元测试、PowerShell 语法检查、Windows 集成测试和真实创建台任务验收。

### 0.4 本轮不做的事情

- 不修改 `config.py` 白名单以容忍空串或非法值。
- 不把所有 `STORYLINE_*`、`CONSOLE_*`、`ASSEMBLY_*` 环境变量全部清除。
- 不改变合法的显式空字符串语义，例如 `STORYLINE_WEB_TOPIC_MC_FALLBACK_PLATFORMS=''` 表示禁用该平台回退链的既有约定。
- 不删除或重建 PostgreSQL 数据库、LangGraph checkpoint、历史任务、视频输出和剪映草稿。
- 不改变 LangGraph 工作流、MediaCrawler 登录关卡业务逻辑或 RAG/LLM 业务逻辑。
- 不将 `WarmupProfile=none` 改成跳过 monitor 的模式。
- 不绕过 `start_production.ps1` 直接启动 `monitor_fastapi.py` 或 Uvicorn。

---

## 1. 审查范围、源码基线与证据等级

### 1.1 已核对的文件

| 文件 | 当前路径 | 核对范围 |
|---|---|---|
| 2026-12-13 原因分析 | `docs/第15期开发/启动失败根因分析-STORYLINE_WEB_TOPIC_ENGINE空串-20261213.md` | 事故日志、调用链、空串来源分析、恢复建议 |
| 2026-12-14 预检诊断 | `docs/第15期开发/启动预检失败诊断分析-Python-config导入预检exit31-20261214.md` | exit 31 分类、失败批次、config 导入校验点、日志缺陷 |
| 原第一轮修复计划 | `docs/第15期开发/启动失败修复与执行计划-STORYLINE_WEB_TOPIC_ENGINE空串-20261213.md` | R-01～R-05、测试矩阵、WarmupProfile、部署/回滚步骤 |
| 启动脚本 | `start_production.ps1` | 环境变量备份/注入、预检、monitor 指纹、Phase 0.6/0.7、最终 finally |
| Python 配置 | `config.py` | import-time（模块导入期）环境变量读取、类型转换、白名单与范围校验 |
| Monitor 入口 | `monitor_fastapi.py` | `import config` 的模块加载顺序 |
| 第一轮测试 | `tests/unit/test_start_production_web_topic_engine.py` | engine 解析、预检顺序、指纹、环境恢复和 config fail-closed 静态/子进程测试 |
| 预热档位测试 | `tests/unit/test_start_production_warmup_profile.py` | none/smoke/full 分支、预热节点跳过、环境变量恢复 |

### 1.2 当前 `main` 与诊断文档版本差异

2026-12-14 预检诊断文档记录的代码基线是 `f713cb2`。当前 GitHub `main` 已前进到：

```text
7d10da71282eb887013bf41ba82680dfaf39a4a9
```

该提交的父提交为：

```text
f713cb2db56df93041cd225d582e859cab8c8b9b
```

因此，第二份诊断文档中的行号和代码描述必须与当前 `main` 重新对照。本计划以 `7d10da7` 的源码结构为准，不将 `f713cb2` 当成当前最新代码。

当前 `main` 已经有：

- `$ResolvedStorylineWebTopicEngine` 唯一解析点；
- 空串/空白规范化并告警；
- Python config 导入预检（exit 31）；
- Web Topic / 登录闸门配置指纹；
- 主 `try/finally` 提前包围环境变量快照和注入；
- `tests/unit/test_start_production_web_topic_engine.py`。

### 1.3 证据等级

| 证据等级 | 当前结论 | 说明 |
|---|---|---|
| 已确证 | 2026-12-13 monitor 子进程曾收到 `STORYLINE_WEB_TOPIC_ENGINE=''` | 原始日志摘录中的完整 `ValueError` 明确记录了空值 |
| 已确证 | 2026-12-14 00:11 的 engine 值为 `invalid_engine`，Python 预检非零退出 | 诊断文档的失败日志明确记录该值和 exit 1 |
| 已确证 | 2026-12-14 00:27 的 PowerShell resolved engine 为 `mediacrawler`，Python 预检仍 exit 1 | 该批次日志明确记录合法 engine 和非零退出码 |
| 已确证 | 当前 `config.py` 除 engine 外还有多个 import-time 配置校验/类型转换 | 当前源码可直接核对 |
| 高概率 | 00:27 是另一项继承环境变量触发 `config.py` 导入异常 | 与 engine 合法但 import 退出码为 1 的现象相符 |
| 未确证 | 00:27 的具体变量名和实际非法值 | 该批次没有完整 traceback |
| 未确证 | 空串首次由用户命令、PowerShell profile、IDE、WorkBuddy 或包装脚本中的哪一个写入 | 缺少失败进程的完整环境块/命令历史 |

### 1.4 日志证据边界

两份诊断文档列出了本地 `logs/` 中的日志路径，但本次 GitHub 远端仓库内容没有提供这些实际日志文件作为可独立读取的受跟踪文件。因此：

- 对 2026-12-13 和 2026-12-14 两批次的事实判断，依据是诊断文档中完整摘录的日志行。
- 没有证据表明本次读取的 GitHub 仓库包含 00:27 之后最新一次失败启动的完整日志。
- 若用户实际所说的“还是失败”指 00:27 之后的另一个启动批次，需要按新批次日志重新核对；不能直接把该次失败认定为 00:27 的同一异常。
- 代码修复后必须归档新的 `start_*.log`、monitor 日志、PID JSON 和提交 SHA。

---

## 2. 故障批次与调用链还原

### 2.1 批次时间线

| 日期时间（新加坡时间） | 批次 | 现象 | 可确认的失败类别 | 后续影响 |
|---|---|---|---|---|
| 2026-12-13 23:30:32 | `20261213_233032` | `STORYLINE_WEB_TOPIC_ENGINE=''` | `config.py` import-time engine 白名单校验失败 | Uvicorn 已创建，monitor 导入应用失败，Phase 0.7 检测到进程退出 |
| 2026-12-14 00:08:32 | `20261214_000832` | config 预检通过 | 正常 | 继续启动 |
| 2026-12-14 00:09:30 | `20261214_000930` | config 预检通过 | 正常 | 继续启动 |
| 2026-12-14 00:11:04 | `20261214_001104` | config 预检通过 | 正常 | 继续启动 |
| 2026-12-14 00:11:22 | `20261214_001122` | resolved engine=`invalid_engine`，Python exit 1 | engine 导入校验失败 | 预检 exit 31，monitor 尚未创建 |
| 2026-12-14 00:27:27 | `20261214_002727` | resolved engine=`mediacrawler`，Python exit 1 | 其他 config import-time 错误或导入异常；具体异常未知 | 预检 exit 31，monitor 尚未创建 |

### 2.2 第一次故障：空字符串传入 monitor

原始调用链：

```text
父 PowerShell Process 环境
  STORYLINE_WEB_TOPIC_ENGINE=''
        │
        ▼
start_production.ps1
  旧版 if ($env:STORYLINE_WEB_TOPIC_ENGINE) 假值回退
  日志错误地显示 mediacrawler
        │
        ▼
Start-Process cmd.exe
        │
        ▼
.venv\Scripts\python.exe -m uvicorn monitor_fastapi:app
        │
        ▼
monitor_fastapi.py import config
        │
        ▼
config.py:90-99
  os.environ.get() 返回真实空字符串
  engine 白名单校验 raise ValueError
        │
        ▼
Uvicorn 导入应用失败，Phase 0.7 检测进程退出
```

关键 Python 语义：

- 环境变量未设置时，`os.environ.get("NAME", "default")` 返回默认值。
- 环境变量存在但值为 `""` 时，返回空字符串，不会回退默认值。
- `.strip()` 后的空白字符串仍为空字符串。
- 白名单校验因此按设计抛出异常。

### 2.3 第一轮修复后：预检提前阻断

当前 `start_production.ps1` 已将配置导入预检放在 Docker / PostgreSQL / monitor 子进程创建之前。当前流程：

```text
PowerShell 调用方环境
        │
        ▼
start_production.ps1
  参数与路径解析
        │
        ▼
envBackup 快照（保留调用方原始 Process 值）
        │
        ▼
STORYLINE_WEB_TOPIC_ENGINE 唯一解析
  未设置 / 空串 / 空白 → mediacrawler
  合法值 → trim 后保留
  非空非法值 → 不静默回退
        │
        ▼
统一注入生产环境变量
        │
        ▼
Python config 导入预检（当前问题点）
  ├─ 成功 → MediaCrawler 诊断 → Docker / Postgres preflight
  │          → 应用迁移 → monitor → readiness
  └─ 失败 → exit 31，尚未创建 monitor 子进程
```

这是正确的架构方向。当前第二轮问题在于：预检虽然发现 Python 非零退出，但不能可靠展示失败原因。

### 2.4 为什么 00:27 不能再归因于 engine

00:27 日志中已经出现：

```text
STORYLINE_WEB_TOPIC_ENGINE: mediacrawler (source=default-empty-normalized)
PowerShell resolved engine: mediacrawler
程序 "python.exe" 以非零退出代码结束: 1 (0x00000001)
```

这意味着：

- PowerShell 端 engine 解析结果是合法值。
- engine 的空值规范化逻辑至少在该批次已生效。
- Python `import config` 仍然失败，说明必须检查 `config.py` 中其他 import-time 执行语句，或者检查模块导入链中的其他异常。
- 当前日志不含异常原文，所以只能确定失败类别，不能点名某个环境变量。

**禁止把 `STORYLINE_WEB_TOPIC_MC_LOGIN_GATE=0` 直接写成已确认根因。** 它只是文档中给出的一个可复现实例。

---

## 3. 对两份诊断文档和原修复计划的完整性、一致性、正确性审查

### 3.1 第一份文档：`STORYLINE_WEB_TOPIC_ENGINE` 空串分析

| 原结论 | 审查结果 | 修订要求 |
|---|---|---|
| Python 子进程读取到空字符串，而非变量未设置 | 正确 | 保留为 2026-12-13 事故直接证据 |
| `config.py` import-time 白名单校验抛出 `ValueError` | 正确 | 保留 fail-closed 设计 |
| Docker / PostgreSQL / 7860 端口不是该批次直接根因 | 与该批次时间线一致 | 保留，不泛化到之后的批次 |
| 旧 PowerShell truthy 判断把空串伪装成默认值 | 正确 | 当前代码已修复，列为已完成项 |
| 父 PowerShell 会话很可能保存了空字符串 | 合理推测 | 保持“高概率”，不能推定首次写入者 |
| `finally` 将空串恢复会导致会话持续保留空串 | 正确描述现象，但恢复行为本身是正确的 | 不得把“清空空串”写进 finally；保留原始值精确恢复 |
| Phase 0.6 前加 Python config 预检 | 正确 | 当前已实现，但要补足 stderr 捕获和错误分类 |

### 3.2 第二份文档：Python config 导入预检 exit 31 分析

| 原结论 | 审查结果 | 修订要求 |
|---|---|---|
| 00:11:22 为 engine 非法导致导入失败 | 正确 | 保留 |
| 00:27:27 的 engine 值合法但 import 失败 | 正确 | 保留，标注具体配置项未知 |
| `config.py` 的 import-time 校验远大于 engine 白名单 | 正确 | 扩充配置清单，覆盖数值转换及其他配置类别 |
| `$ErrorActionPreference='Stop'` 和 `$PSNativeCommandUseErrorActionPreference=$true` 可能使 stderr 被 catch 简化 | 与当前调用结构一致，且源码存在可复用的 native command preference 关闭模式 | 定为 P0 修复项 |
| 预检只输出 engine JSON | 作为 engine 对比足够，但不足以提供可诊断的错误协议 | 增加稳定 marker、异常类型、异常消息、Python 路径和 config 路径 |
| 建议把所有 config import-time 环境变量纳入 envBackup | 不应直接采纳 | 只备份脚本会改写的变量；只读继承变量由预检验证，不要扩大脚本副作用 |
| 建议将比较逻辑改为大小写不敏感 | 不建议 | 当前 engine 白名单为小写精确值，`-cne` 与 Python 白名单口径一致，应保留大小写敏感比较 |
| 仅靠静态合同测试验证预检 | 不充分 | 增加可控环境的 Python 子进程测试和真实 PowerShell 集成测试 |

### 3.3 原第一轮修复计划中正确且必须保留的执行内容

以下内容在当前版本继续有效，合并到本计划后不得删减：

1. `envBackup` 必须先快照再改写环境变量。
2. `STORYLINE_WEB_TOPIC_ENGINE` 单点解析：未设置/空串/空白按项目默认值 `mediacrawler` 处理；合法值保留；非空非法值 fail-fast。
3. 注入、日志、Python 预检与 monitor 指纹使用统一解析结果。
4. `config.py` 白名单和 mediacrawler 登录闸门 fail-closed 行为不变。
5. 配置预检必须先于任何 Docker / PostgreSQL / Uvicorn 子进程创建。
6. monitor 配置指纹包含 engine 和影响 Web Topic / 登录关卡的关键运行配置。
7. 只有 PID 文件、命令行和进程身份共同确认属于本项目的 monitor 才允许受控停止/重启；未知 PID 不得杀。
8. `finally` 必须精确恢复调用方原始 Process 环境值，包括 `$null`、空串和合法值。
9. `WarmupProfile=none` 是默认档位；不准备演示视频、不运行 `run_workflow.py`、不触发 LangGraph 预热或 LLM，但仍必须运行数据库预检、应用迁移、monitor 和 readiness。
10. `smoke` 保持隔离 thread、stub 授权与临时环境变量；`full` 保留显式全链预热能力。
11. 保留 Phase 0.58 checkpoint schema preflight、Phase 0.59 应用层迁移和 Phase 0.7b 创建台 readiness。
12. 保留完整测试命令、Windows PowerShell 语法检查、HTTP 接口验收、隔离任务验收、提交和日志归档。
13. 回滚时不删除数据库表、checkpoint、历史记录、outputs、输入视频和剪映草稿。

### 3.4 原计划必须修订的部分

| 优先级 | 原方案不足 | 影响 | 本计划修订 |
|---|---|---|---|
| P0 | 预检 catch 可能只保留 NativeCommand 错误消息 | 00:27 的真实错误变量无法定位 | 在预检调用期间临时关闭原生命令错误偏好，完整捕获 stdout/stderr/exit code，并恢复原偏好 |
| P0 | 预检只依赖“最后一条 `{` 开头的 JSON” | stdout 里出现额外 JSON 时可能解析错对象 | 使用固定前缀 `CONFIG_PRECHECK_RESULT:`，只解析该协议行 |
| P0 | 预检只对比 engine，没有统一报告失败类别 | import、输出格式、engine 不一致混为一条提示 | 引入 `category` 字段和明确状态分类 |
| P1 | 未明确证明预检环境与 monitor 环境一致 | 预检通过后仍可能因为脚本后续改写配置而产生偏差 | 增加静态合同测试，断言预检到 monitor 创建前不再改写 config 相关环境变量 |
| P1 | 子进程测试只删除 engine 环境变量，继承其他主机变量 | 测试受开发机环境污染、结果不可重复 | 使用清洁且可控的 config 测试环境，再逐个注入测试值 |
| P1 | 缺少“engine 合法、其他配置非法”的自动化回归 | 不能覆盖 00:27 故障形态 | 增加 `MC_LOGIN_GATE=0`、非法整数等测试 |
| P1 | 缺少对完整 traceback 是否进入启动日志的集成验收 | 静态测试不能证明 PowerShell 真实捕获 | Windows PowerShell 7 实机验收，并检查日志包含异常名称及变量名 |
| P2 | 文档基线停留在 `f713cb2` | 计划行号和代码描述可能过时 | 本计划固定 `7d10da7` 为审查基线；实施前重新确认 HEAD |
| P2 | 没有把“最新失败批次日志不在远端”列为验收限制 | 容易把不同失败批次混为一谈 | 每次复验按 timestamp 归档全部日志和 PID JSON |

---

## 4. 当前源码问题与候选异常配置项

### 4.1 `start_production.ps1` 当前关键代码位置

以下行号按本次读取的 `main` / `7d10da7` 文件版本记录；后续提交可能改变行号，实施时以函数/代码标记重新定位。

| 文件位置 | 当前职责 | 核查结果 |
|---|---|---|
| `start_production.ps1:82-83` | 设置 `$ErrorActionPreference='Stop'` 和 `$PSNativeCommandUseErrorActionPreference=$true` | 导致原生 Python 命令的非零退出/标准错误可能进入 PowerShell 错误流 |
| `start_production.ps1:403-447` | 初始化 `$envBackup` 并快照脚本会修改的 Process 环境变量 | 当前 engine 等变量已被备份，正确 |
| `start_production.ps1:449-482` | engine 唯一解析和规范化 | 当前已解决空串被 truthy 逻辑掩盖的问题 |
| `start_production.ps1:484-562` | 生产变量注入及回显 | 当前在预检前注入，正确 |
| `start_production.ps1:565-625` | Python `config` 导入预检 | **本轮核心修复区** |
| `start_production.ps1:627` 之后 | MediaCrawler 安装诊断 | 诊断失败与总配置导入预检应保持不同职责 |
| `start_production.ps1:965` 之后 | Phase 0.6 monitor 生命周期 | 必须位于预检通过之后 |
| `start_production.ps1:1107` 附近 | `Start-Process` 创建 monitor | 必须保证预检成功才可能到达 |
| `start_production.ps1:1404-1448` | 关闭 `$PSNativeCommandUseErrorActionPreference` 执行原生命令，再恢复 | 项目内已有可复用模式 |
| `start_production.ps1:1496` 附近 | 唯一顶层 `finally` | 必须继续恢复 `$envBackup` |

源码核查还发现：从配置预检结束到 monitor 的 `Start-Process` 之前，脚本目前只有 `PYTHONUNBUFFERED='1'` 这一项环境变量赋值；没有观察到 engine / login gate 等 config 业务变量被再次改写。这有利于保持预检环境与 monitor 启动环境一致，但应增加测试防止以后引入新改写。

### 4.2 `config.py` 的 import-time 校验范围

`config.py` 是在模块顶层读取并解析配置。任何在模块导入时执行的类型转换或主动校验失败，都会导致 `import config` 非零退出；这与 `monitor_fastapi.py` 是否已经建立 HTTP 端口无关。

当前源码中可见的高风险项包括：

| 配置类别 | 代表变量 | 当前源码位置 | 典型失败方式 |
|---|---|---:|---|
| Web Topic engine | `STORYLINE_WEB_TOPIC_ENGINE` | 90-99 | 不在 engine 白名单 |
| MediaCrawler 主平台 | `STORYLINE_WEB_TOPIC_MC_PLATFORM` | 128-137 | 平台不在白名单 |
| 平台回退链 | `STORYLINE_WEB_TOPIC_MC_FALLBACK_PLATFORMS` | 145-186 | 空项、未准入平台、与主平台重复、重复项 |
| MediaCrawler 数值参数 | `STORYLINE_WEB_TOPIC_MC_MAX_NOTES`、`MC_TIMEOUT`、`MC_CHAIN_TIMEOUT` | 209-239 | 非整数、超范围 |
| MediaCrawler 登录闸门 | `STORYLINE_WEB_TOPIC_MC_LOGIN_GATE` | 256-268 | mediacrawler 下关闭技术登录闸门 |
| 登录闸门超时 | `STORYLINE_WEB_TOPIC_MC_LOGIN_GATE_TIMEOUT`、`...TOTAL_TIMEOUT` | 273-294 | 非整数、超范围 |
| 人工登录关卡 | `STORYLINE_LOGIN_HUMAN_GATE` | 301-330 | 模式值非法、平台列表非法 |
| 登录关卡参数 | `STORYLINE_LOGIN_GATE_WINDOW_TTL_MIN`、`FRESH_MIN`、`REMIND_MIN`、`MAX_ATTEMPTS`、`REENTRY_MAX` | 335-369 | 非整数或不符合范围 |
| Reach MCP Endpoint | `STORYLINE_WEB_TOPIC_REACH_ENDPOINT` | 401-437 | URL、scheme、hostname、port、fragment 或空值不合法 |
| Reach MCP 参数 | `STORYLINE_WEB_TOPIC_REACH_SOURCES`、`TIMEOUT`、`MAX_PER_SOURCE`、`DAYS`、`MAX_RESULTS`、`MAX_CHARS_PER_ITEM` | 442-508 | source 列表非法、非整数、越界 |
| AI 转场参数 | `STORYLINE_AI_TRANSITION_MAX_PAIRS`、`MAX_TOTAL_MS`、`DURATION_MS`、`TIMEOUT_S` | 541-552 | `int()` 转换失败 |
| 旧模式保护 | `STORYLINE_MODE` | 587-590 | 当前模式不是 `auto` |
| 音量/淡入淡出 | `NODE13_VOLUME_MAIN`、`NODE13_VOLUME_BGM`、`NODE13_VOLUME_VOICEOVER`、`NODE13_FADE_IN_SECONDS`、`NODE13_FADE_OUT_SECONDS` | 702-706 | `float()` 转换失败 |
| 剪辑速度 | `STORYLINE_MIN_CLIP_SPEED`、`CONSOLE_SPEED_MULTIPLIER_MAX` | 785、797 附近 | `float()` 转换失败 |
| Assembly QC / Repair | `ASSEMBLY_QC_MAX_RETRY`、`ASSEMBLY_REPAIR_MAX_WINDOWS`、`ASSEMBLY_REPAIR_WATCH_FPS`、`ASSEMBLY_PROBE_CONCURRENCY`、`ASSEMBLY_PROBE_TIMEOUT_S`、`ASSEMBLY_MAX_FRAMES_PER_CANDIDATE` | 874-908 | 整数/浮点转换失败 |
| 草稿比例容差 | `DRAFT_SOURCE_ASPECT_TOLERANCE` | 925 附近 | `float()` 转换失败 |
| Console 数值参数 | `CONSOLE_MAX_VIDEOS`、`CONSOLE_MAX_VIDEO_BYTES`、`CONSOLE_PROMPT_MAX_CHARS`、`CONSOLE_FFPROBE_TIMEOUT_SEC`、`CONSOLE_TARGET_DURATION_MS_*` | 1062-1075 | helper 类型转换失败或边界错误 |
| Agent Gate 参数 | `CONSOLE_AGENT_GATE_BATCH`、`MAX_SESSIONS`、`MAX_WALL_S`、`SESSION_TIMEOUT_S`、`CANCEL_GRACE_SEC`、`LOG_TAIL_BYTES` | 1100-1113 | 数值解析失败或范围问题 |
| Console 运行限制 | `CONSOLE_MAX_CONCURRENT_RUNS`、`CONSOLE_RUN_TIMEOUT_SEC`、`CONSOLE_CACHE_CLEAR_COOLDOWN_SEC` | 1118-1125 | 数值解析失败 |
| Final Export | `AUTO_VIDEO_EDITOR_FINAL_EXPORT_CRF`、`...FPS`、`...AUDIO_RATE`、`...DURATION_TOLERANCE` | 1212-1228 | 整数/浮点转换失败 |

> 上表是源码中可见的主要类型转换/显式校验分类，不代表 `config.py` 所有环境变量的穷举清单。实施时应继续扫描全文件顶层赋值，确认没有遗漏其他会在 import-time 抛异常的调用。

### 4.3 候选项优先级

以下只用于人工排查排序，不能代替 traceback：

1. `STORYLINE_WEB_TOPIC_MC_LOGIN_GATE`：mediacrawler 下若显式设为 `0/false/off/no`，会主动抛 `ValueError`。
2. `STORYLINE_WEB_TOPIC_MC_PLATFORM` / `STORYLINE_WEB_TOPIC_MC_FALLBACK_PLATFORMS`：平台名、空项、重复项或主平台重复可能触发白名单校验。
3. `STORYLINE_MODE`：旧的 `human` 值会触发只允许 `auto` 的校验；当前启动脚本会清除它，但其他启动入口或环境副本仍可能存在。
4. `STORYLINE_LOGIN_HUMAN_GATE` / `STORYLINE_LOGIN_GATE_PLATFORMS`：模式或平台列表非法。
5. 所有 `int()` / `float()` 转换配置：非数字文本可直接触发 `ValueError`。
6. Reach MCP endpoint / source：URL 或 source 格式不符合校验规则。
7. 其他模块导入链异常：如缺少依赖、模块路径错误或导入期间发生文件系统错误。

### 4.4 为什么不能把所有变量加入 `envBackup` 后清除

`envBackup` 的职责是保存**脚本会主动修改的环境变量**，并在脚本结束时恢复调用方原始值，不是用于重置整个 Python 配置环境。

如果把所有配置项都加入清除/默认注入：

- 会破坏用户显式设置的合法选项；
- 可能改变原本有意义的空字符串语义；
- 会让启动脚本与 `config.py` 的配置优先级脱节；
- 可能引入新默认值与 Python 配置默认值不一致的问题；
- 即使启动成功，也可能启动在错误业务配置上。

正确策略是：只规范化脚本拥有的变量；其他变量保持原始继承值，由同一个 Python 预检进行校验；发现非法值时明确报告，不静默覆盖。

---

## 5. 根因分级与影响范围

| ID | 优先级 | 问题 | 是否确认 | 影响范围 | 解决方向 |
|---|---|---|---|---|---|
| F-01 | **P0** | Python stderr / traceback 捕获不可靠 | 源码确认，且诊断文档记录日志丢失 | 所有 Python config 导入预检失败 | 临时关闭原生命令错误偏好，完整捕获 stdout/stderr/exit code |
| F-02 | **P0** | 00:27 预检失败的具体异常被隐藏 | 日志证据确认 | 无法定位真实非法变量，可能重复启动失败 | 输出异常类型、消息、脱敏 traceback、预检分类 |
| F-03 | **P0** | 预检的 JSON 输出采用宽松 `{` 行匹配 | 当前实现确认 | 可能把其他输出误认为结果 JSON | 使用唯一 marker `CONFIG_PRECHECK_RESULT:` |
| F-04 | **P1** | config 子进程测试继承宿主机大量环境变量 | 当前测试代码确认 | 单测结果可能依赖开发机环境 | 清洁环境构造函数 + 显式场景变量注入 |
| F-05 | **P1** | 缺少合法 engine + 其他配置非法的回归测试 | 当前测试覆盖不足 | 00:27 类问题容易复发 | 增加 login gate 和数值参数失败用例 |
| F-06 | **P1** | 没有测试预检到 monitor 创建之前配置不被再次改写 | 当前主要依赖代码阅读 | 新增环境变量赋值可能破坏预检一致性 | 静态合同断言 + Windows 运行时验证 |
| F-07 | **P1** | 预检失败的日志没有稳定错误分类 | 当前实现确认 | 运维无法快速区分 import/JSON/mismatch/process 错误 | 定义类别和退出契约 |
| F-08 | **P2** | 最新一次失败启动日志未提供在仓库 | 当前材料边界确认 | 无法核实 00:27 后是否产生新错误 | 每批次归档日志和 PID JSON |
| F-09 | **P2** | 00:27 具体配置变量尚未锁定 | 证据缺失 | 不能写死某个变量修复 | 先恢复诊断，再根据异常做最小改动 |

### 5.1 影响边界

在预检失败路径：

- 预期没有创建新的 monitor Uvicorn 子进程；
- 不应进入 Docker / PostgreSQL Phase 0.5 / 0.58；
- 不应执行应用层迁移 Phase 0.59；
- 不应创建新的 monitor PID JSON；
- 不应由该次预检直接写入 checkpoint 或工作流历史记录。

在 2026-12-13 第一次失败路径：

- Docker、PostgreSQL、checkpoint schema 和应用迁移已经先行通过；
- monitor Uvicorn 已创建后才在 `import config` 时退出；
- 7860 服务、首页、创建台、Console API 和后续 Agent/Worker 派生流程不可用；
- 不代表 PostgreSQL 数据已损坏。

---

## 6. 目标设计与必须保持的不变量

### 6.1 单一配置事实源

`STORYLINE_WEB_TOPIC_ENGINE` 的值由当前 `$ResolvedStorylineWebTopicEngine` 决定，并在以下位置使用同一解析结果：

- 环境变量注入；
- 启动日志；
- Python config 预检对比；
- monitor 配置指纹；
- 失败提示与诊断信息。

不得重新引入 `if ($env:STORYLINE_WEB_TOPIC_ENGINE)` 的 truthy 默认值判断。

### 6.2 engine 解析规则保持不变

| Process 环境原始值 | PowerShell 解析行为 | 注入给 Python 的值 |
|---|---|---|
| `$null` / 未设置 | 记录 `default-unset` | `mediacrawler` |
| `''` | warning，记录 `default-empty-normalized` | `mediacrawler` |
| 纯空白 | warning，记录 `default-empty-normalized` | `mediacrawler` |
| `bing_html` 等合法值 | trim 后保留 | 同一合法值 |
| 非空非法值 | 不静默回退；Python 预检拒绝 | 原非法值，预检失败 |

### 6.3 Python config 继续 fail-closed

必须继续保持：

- engine 仅允许当前白名单；
- `mediacrawler` 下的技术登录闸门不可通过非法环境值关闭；
- 登录关卡平台、超时、回退链范围校验继续有效；
- Reach endpoint 校验继续有效；
- 数值转换失败继续在启动预检阶段被发现；
- 不通过 try/except 吞掉校验异常后继续运行。

### 6.4 预检与 monitor 使用相同配置环境

预检必须在统一生产变量注入后运行；monitor 创建前不得再修改任何会影响 `config.py` 的环境变量。当前源码从预检到 monitor 创建前只再次设置 `PYTHONUNBUFFERED`，本轮应将这个事实加入静态测试约束。

如果未来确实需要在预检之后调整 `config.py` 使用的变量，则必须把预检移到该调整之后，或对最终 monitor 环境重新执行预检；禁止预检通过后再注入不同业务配置。

### 6.5 预检只导入配置，不执行外部业务

预检代码只允许：

- 导入标准库；
- 导入 `config`；
- 读取安全的配置字段；
- 输出固定 JSON 结果；
- 返回退出码。

预检不得：

- 连接 PostgreSQL；
- 调用模型或 LLM；
- 请求 MediaCrawler / ReachMCP；
- 启动 Edge / Chrome / 浏览器；
- 启动 Uvicorn / Worker；
- 修改数据库或任务产物。

### 6.6 finally 保持精确恢复

调用方环境变量原始状态必须精确恢复：

- 原始 `$null` → 删除当前 Process 环境变量；
- 原始空字符串 `''` → 恢复空字符串；
- 原始合法值/非法值 → 原样恢复。

不要为了清理污染，把 `finally` 改成“空串也删除”。启动脚本临时注入规范化值，脚本退出后恢复原始环境，是当前设计的正确责任边界。

### 6.7 WarmupProfile 不变

- `WarmupProfile` 允许 `none`、`smoke`、`full`；
- 默认值继续为 `none`；
- `none` 跳过演示素材准备、Phase 2 工作流预热和 Phase 3 预热产物验收；
- `none` 仍运行 Docker / PostgreSQL preflight、checkpoint schema、应用迁移、monitor、readiness；
- smoke 使用隔离 thread 和临时配置；
- full 保留显式完整预热；
- monitor 在预热阶段前创建，预热变量不得污染 monitor 和真实创建台任务。

---

## 7. 代码修复设计

> 本节是面向当前 `7d10da7` 源码的精确实施方案。实施前必须重新读取最新 `main` 的文件，不能以旧行号盲目覆盖。

### 7.1 P0：修复 Python 原生子进程输出捕获

**修改文件**：`start_production.ps1`  
**修改区域**：当前第 578-598 行附近的 config preflight 子进程调用。  
**目标**：保留 Python 的所有标准输出、标准错误和真实 `$LASTEXITCODE`，而不是让 `$ErrorActionPreference='Stop'` 把非零退出转成只含退出码的异常。

当前文件第 1404-1448 行附近已经有一段执行原生 Python 命令时临时设置：

```powershell
$prevNativePref = $PSNativeCommandUseErrorActionPreference
$PSNativeCommandUseErrorActionPreference = $false
try {
    # 原生命令
} finally {
    $PSNativeCommandUseErrorActionPreference = $prevNativePref
}
```

配置预检应复用同一原则，并且同时保护 `$ErrorActionPreference`：

```powershell
$previousErrorActionPreference = $ErrorActionPreference
$previousNativeCommandPreference = $PSNativeCommandUseErrorActionPreference
$configCheckOutput = @()
$configCheckExit = 1

Push-Location $RepoRoot
try {
    # 预检是有意检查子进程退出码，不能让 native non-zero 变成提前终止异常。
    $ErrorActionPreference = 'Continue'
    $PSNativeCommandUseErrorActionPreference = $false

    # 2>&1 合并 stdout/stderr，保留 traceback；随后立即读取 LASTEXITCODE。
    $configCheckOutput = @(& $VenvPy -X utf8 -c $configCheckPy 2>&1)
    $configCheckExit = $LASTEXITCODE
} catch {
    $configCheckOutput += $_.Exception.Message
    $configCheckExit = 1
} finally {
    # 先恢复原生命令偏好，再恢复错误偏好，最后恢复工作目录。
    $PSNativeCommandUseErrorActionPreference = $previousNativeCommandPreference
    $ErrorActionPreference = $previousErrorActionPreference
    Pop-Location
}
```

实施要点：

1. `$PSNativeCommandUseErrorActionPreference` 和 `$ErrorActionPreference` 都必须恢复原值。
2. `Pop-Location` 必须在 finally 执行，不能因 Python 返回非零退出码而跳过。
3. 必须在原生 Python 调用后立即保存 `$LASTEXITCODE`，中间不能插入其他原生命令。
4. 不允许通过全局关闭 `$ErrorActionPreference` 解决问题，只在预检调用的局部范围内关闭。
5. 捕获异常时要同时保存 PowerShell 自身启动失败消息和 Python 输出，二者属于不同失败来源。
6. `-X utf8` 用于确保预检输出编码稳定；现有 `PYTHONUTF8=1` 仍保留。
7. 如果目标 PowerShell 版本不支持上述原生命令偏好变量，必须在实施时明确最低 PowerShell 版本；当前脚本顶部已直接设置该变量，实际运行环境应以项目现有 PS7 约束为准。

### 7.2 P0：为 Python 预检定义稳定的 JSON 协议

**当前问题**：现有代码通过查找以 `{` 开头的输出行再 `ConvertFrom-Json`。这无法保证该 JSON 一定来自预检程序本身。

**推荐协议**：Python 预检只输出一条固定前缀行：

```text
CONFIG_PRECHECK_RESULT:{...JSON...}
```

建议将 `$configCheckPy` 改为以下结构（具体实现可按 PowerShell here-string 适配，但字段契约必须保持）：

```python
import json
import os
import sys
import traceback


def _redact(text: str) -> str:
    """从异常文本中遮蔽已知敏感环境变量值，不打印完整环境块。"""
    secret_tokens = (
        "PASSWORD", "SECRET", "TOKEN", "API_KEY", "APIKEY",
        "POSTGRES_URI", "DATABASE_URL", "DSN", "AUTH",
    )
    result = text
    for name, value in os.environ.items():
        upper_name = name.upper()
        if value and any(token in upper_name for token in secret_tokens):
            result = result.replace(value, "<REDACTED>")
    return result


def _emit(payload: dict) -> None:
    print(
        "CONFIG_PRECHECK_RESULT:" + json.dumps(
            payload, ensure_ascii=False, separators=(",", ":")
        ),
        flush=True,
    )


try:
    import config
except Exception as exc:
    formatted = "".join(
        traceback.format_exception(type(exc), exc, exc.__traceback__)
    )
    _emit({
        "schema": 1,
        "ok": False,
        "category": "config_import_failed",
        "exception_type": type(exc).__name__,
        "message": _redact(str(exc)),
    })
    print(_redact(formatted), file=sys.stderr, end="", flush=True)
    raise SystemExit(31)

_emit({
    "schema": 1,
    "ok": True,
    "category": "ok",
    "python": sys.executable,
    "cwd": os.getcwd(),
    "config_file": str(config.__file__),
    "web_topic_engine": config.STORYLINE_WEB_TOPIC_ENGINE,
})
```

协议要求：

| 字段 | 成功时 | 失败时 |
|---|---|---|
| `schema` | `1` | `1` |
| `ok` | `true` | `false` |
| `category` | `ok` | `config_import_failed` |
| `exception_type` | 可省略 | `ValueError`、`TypeError`、`ModuleNotFoundError` 等 |
| `message` | 可省略 | 已脱敏的异常消息 |
| `python` | 实际解释器绝对路径 | 可省略 |
| `cwd` | 仓库根目录 | 可省略 |
| `config_file` | 实际导入的 `config.py` | 可省略 |
| `web_topic_engine` | Python 端实际解析值 | 可省略 |

安全要求：

- 不输出 `os.environ` 全量内容。
- 不输出 DSN、密码、API Key、Token 或 lock 配置文件全文。
- traceback 必须脱敏后写入日志。
- 异常消息和 traceback 均不能被 `catch` 静默丢弃。
- JSON marker 必须只有一个，PowerShell 只解析以 `CONFIG_PRECHECK_RESULT:` 开头的行。

### 7.3 P0：拆分预检失败类别，但保持脚本退出码兼容

PowerShell 解析 marker 后，分成四类：

| 类别 | 条件 | 处理方式 | 脚本退出码 |
|---|---|---|---:|
| `config_import_failed` | Python exit 非 0，且存在失败 JSON marker | 输出异常类型、异常消息和完整脱敏 traceback | 31 |
| `process_launch_failed` | Python 解释器无法启动、路径无效或 PowerShell 本身抛异常 | 输出 PowerShell 异常信息、Python 路径 | 31 |
| `protocol_invalid` | Python exit 0 但没有 marker、JSON 损坏或字段缺失 | 输出所有预检输出，指出 marker 协议异常 | 31 |
| `engine_mismatch` | Python 导入成功且 JSON 正确，但 engine 与 PowerShell resolved 值不同 | 输出两端值，阻断启动 | 31 |

仍使用当前 `exit 31`，避免变更既有启动脚本退出码语义。日志必须记录具体 `category`，不能仅用一条总括提示。

### 7.4 P0：严格解析预检 marker

建议 PowerShell 使用固定 marker 而不是 `{` 开头的宽松匹配：

```powershell
$markerPrefix = 'CONFIG_PRECHECK_RESULT:'
$markerLine = $configCheckOutput |
    ForEach-Object { [string]$_ } |
    Where-Object { $_.StartsWith($markerPrefix, [StringComparison]::Ordinal) } |
    Select-Object -Last 1

$configCheckResult = $null
if ($null -ne $markerLine) {
    $jsonText = $markerLine.Substring($markerPrefix.Length)
    try {
        $configCheckResult = $jsonText | ConvertFrom-Json -ErrorAction Stop
    } catch {
        $configCheckResult = $null
    }
}
```

失败判定至少覆盖：

```powershell
$configCheckExit -ne 0
$configCheckResult -eq $null
$configCheckResult.schema -ne 1
-not $configCheckResult.ok
$configCheckResult.category -cne 'ok'
$configCheckResult.web_topic_engine -cne $ResolvedStorylineWebTopicEngine
```

注意：只有字段存在且 schema 正确时才访问字段；应先检查对象结构，防止 `$null` 属性访问造成新的诊断异常。

### 7.5 P1：增强日志，但禁止打印全部环境变量

预检前日志至少记录：

```text
[PRECHECK] python_path=<仓库主 .venv 解释器路径>
[PRECHECK] cwd=<仓库根目录>
[PRECHECK] expected_engine=mediacrawler
[PRECHECK] engine_source=default-empty-normalized
```

预检成功：

```text
[PRECHECK] category=ok
[PRECHECK] python=<实际 Python 路径>
[PRECHECK] config_file=<实际 config.py 路径>
[PRECHECK] engine=mediacrawler
[PRECHECK] result=passed
```

预检失败：

```text
[PRECHECK] category=config_import_failed
[PRECHECK] exit_code=31
[PRECHECK] exception_type=ValueError
[PRECHECK] message=<脱敏异常消息>
[PRECHECK] traceback_begin
    Traceback (most recent call last):
    ...
[PRECHECK] traceback_end
[PRECHECK] result=blocked
```

实际输出需复用当前 `Write-SubProcessOutput` 的日志写入机制，并为 traceback 每行添加前缀。失败后明确写出：

```text
Python config 导入预检失败；停止启动，尚未创建 monitor 子进程。
```

同时输出下一步提示：

```text
请根据上方 exception_type/message 定位环境变量；不要清空全部 STORYLINE_* 配置。
```

### 7.6 P1：测试环境清洁化

**修改文件**：`tests/unit/test_start_production_web_topic_engine.py`。  
**当前问题**：`TestConfigPyFailClosed._run_import()` 仅从继承环境中删除 `STORYLINE_WEB_TOPIC_ENGINE`，其余 `STORYLINE_*`、`NODE13_*`、`ASSEMBLY_*`、`CONSOLE_*` 等变量仍可能来自开发机。这会使测试在不同机器上得到不同结果。

增加统一测试环境构造 helper：

```python
CONFIG_ENV_PREFIXES = (
    "STORYLINE_",
    "NODE13_",
    "ASSEMBLY_",
    "CONSOLE_",
    "AUTO_VIDEO_EDITOR_",
    "AGENT_GATE_",
    "TTS_",
    "JY_",
)

CONFIG_ENV_EXACT_NAMES = {
    "APP_ENV",
    "HISTORY_CATALOG_ENABLED",
    "FINAL_EXPORT_ENABLED",
    "OPENING_HOOK_ENABLED",
}


def _clean_config_env() -> dict[str, str]:
    env = os.environ.copy()
    for name in list(env):
        if name in CONFIG_ENV_EXACT_NAMES or name.startswith(CONFIG_ENV_PREFIXES):
            env.pop(name, None)
    env.setdefault("HISTORY_CATALOG_ENABLED", "0")
    return env
```

实施时应按当前 `config.py` 的实际读取变量检查 prefix/exact 列表，避免清除测试运行必需的系统变量，例如 `PATH`、`SYSTEMROOT`、`WINDIR`、`TEMP`、`TMP`、`USERPROFILE`、`LOCALAPPDATA`。

### 7.7 P1：新增“engine 合法、其他变量非法”回归测试

在 `TestConfigPyFailClosed` 中新增场景：

| 测试 ID | engine | 其他变量 | 预期 |
|---|---|---|---|
| CFG-01 | 未设置 | 清洁默认环境 | exit 0，解析为 `mediacrawler` |
| CFG-02 | `bing_html` | 其余清洁 | exit 0，解析为 `bing_html` |
| CFG-03 | `mediacrawler` | `STORYLINE_WEB_TOPIC_MC_LOGIN_GATE=0` | exit 非 0，输出提到该变量及登录闸门限制 |
| CFG-04 | `mediacrawler` | `STORYLINE_WEB_TOPIC_MC_TIMEOUT=not-a-number` | exit 非 0，输出 `ValueError`，定位整数转换变量 |
| CFG-05 | `mediacrawler` | `STORYLINE_LOGIN_HUMAN_GATE=invalid` | exit 非 0，输出具体变量名 |
| CFG-06 | `mediacrawler` | `STORYLINE_WEB_TOPIC_REACH_ENDPOINT=invalid-url` | exit 非 0，输出 endpoint 校验错误 |
| CFG-07 | 合法配置 | 环境中显式空字符串 `STORYLINE_WEB_TOPIC_MC_FALLBACK_PLATFORMS=''` | 按当前 config 契约成功导入，不应被清理逻辑错误覆盖 |
| CFG-08 | `invalid_engine` | 其余清洁 | exit 非 0，输出 engine 白名单错误 |

测试需检查异常**具体变量名**，不能只断言 `returncode != 0`。

### 7.8 P1：静态合同测试增强

在现有 `tests/unit/test_start_production_web_topic_engine.py` 增加断言：

- 预检调用之前保存 `$ErrorActionPreference` 和 `$PSNativeCommandUseErrorActionPreference`。
- 调用期间 `$PSNativeCommandUseErrorActionPreference = $false`。
- 调用期间将 `$ErrorActionPreference` 设置为 `Continue`。
- finally 恢复两个原始偏好变量。
- `$LASTEXITCODE` 在 Python 调用后立即保存。
- Python 输出按固定 `CONFIG_PRECHECK_RESULT:` marker 解析。
- marker 的 JSON 解析失败属于 `protocol_invalid`，不得误判为 import 成功。
- `config_import_failed` 路径输出异常类型和脱敏 traceback。
- 预检仍位于所有 `Start-Process` 之前。
- 预检失败仍在 Phase 0.5 之前 `exit 31`。
- 预检之后到 monitor 创建之前不得修改 `STORYLINE_*`、`NODE13_*`、`ASSEMBLY_*`、`CONSOLE_*` 等会影响 `config.py` 的配置变量。
- engine 的比较仍使用大小写敏感的 `-cne`，与 Python 白名单匹配规则一致。
- `$envBackup` 和唯一顶层 finally 的精确恢复语义不变。
- `WarmupProfile=none` 仍跳过工作流预热但不跳过 monitor。

### 7.9 P1：错误消息脱敏和诊断边界

预检允许输出：

- 环境变量名称；
- 异常类型；
- 经过敏感值脱敏的异常消息；
- Python 解释器路径；
- `config.py` 文件路径；
- traceback 的文件名、行号和调用栈。

预检禁止输出：

- 全量环境变量清单；
- `POSTGRES_URI` 原文；
- API Key、Token、密码；
- `config.locked.yaml` 等 lock 文件正文；
- 环境变量中可能包含的访问凭据。

日志脱敏必须在打印 traceback 前执行。不能只脱敏 JSON 摘要，却原样输出 stderr traceback。

### 7.10 本轮不建议修改 `config.py`

当前 `config.py` 的 fail-closed 机制正是将错误配置提前暴露的保护层。除非 traceback 证明某个默认值/校验逻辑本身与产品契约不一致，否则：

- 不修改 engine 白名单；
- 不把异常改为 warning；
- 不在 import 失败时继续初始化其他配置；
- 不对所有非法数值做隐式 fallback；
- 不把用户显式空字符串一律解释为“未配置”。

如果真实 traceback 证明某个配置解析逻辑本身有 bug，应在本轮诊断捕获修复后，针对该变量建立独立测试并作最小改动。

---

## 8. 测试设计与完整验收矩阵

### 8.1 Python 配置导入基础矩阵

| ID | 变量场景 | 预期行为 | 目的 |
|---|---|---|---|
| PY-01 | engine 未设置 | 导入成功，engine=`mediacrawler` | 默认值 |
| PY-02 | engine=`''` | 直接 Python 导入失败 | 证明 Python fail-closed 保留 |
| PY-03 | engine=纯空白 | 直接 Python 导入失败 | 证明 `.strip()` 后空值仍拒绝 |
| PY-04 | engine=`bing_html` | 导入成功 | 合法配置保留 |
| PY-05 | engine=`invalid_engine` | 导入失败且提示白名单 | 非法值拒绝 |
| PY-06 | engine=`mediacrawler` + login gate=`0` | 导入失败并指向 login gate | 非 engine 校验 |
| PY-07 | 合法 engine + MC timeout=`abc` | 导入失败并指向 timeout | 数值类型转换 |
| PY-08 | 合法 engine + login gate mode 非法 | 导入失败并指向 mode | 登录配置校验 |
| PY-09 | 合法 engine + 合法显式空回退链 | 按配置契约导入成功 | 保护空字符串业务语义 |

### 8.2 PowerShell 预检捕获矩阵

| ID | 子进程行为 | 预期脚本日志 | 预期退出 |
|---|---|---|---:|
| PS-01 | Python import 成功并输出 marker | `category=ok`、engine、python、config_file | 继续启动 |
| PS-02 | Python import 抛 `ValueError` | 完整异常类型、变量名、脱敏 traceback | 31 |
| PS-03 | Python 输出无 marker 但 exit 0 | `category=protocol_invalid` | 31 |
| PS-04 | marker JSON 损坏 | `category=protocol_invalid`，包含解析失败原因 | 31 |
| PS-05 | Python 解释器路径不存在 | `category=process_launch_failed` | 31 或既有 venv 缺失退出码 18 |
| PS-06 | engine JSON 与 PowerShell 不一致 | expected / actual 值都被记录 | 31 |
| PS-07 | 子进程 exit 1 | Python stderr 和 `$LASTEXITCODE` 都被保留 | 31 |
| PS-08 | 子进程 stderr 有 traceback | 不被 `$ErrorActionPreference='Stop'` 吞掉 | 31 |
| PS-09 | 预检结束 | 两个 PowerShell preference 恢复原值 | 按预检结果 |
| PS-10 | 预检失败 | `finally` 仍恢复调用方环境变量 | 31 |

### 8.3 Windows 启动脚本集成矩阵

以下必须在用户实际 Windows 环境执行，至少覆盖当前使用的 PowerShell 7。若仍使用 Windows PowerShell 5.1 启动，也要单独验证 5.1 兼容性。

| ID | 初始环境 | 执行 | 预期结果 |
|---|---|---|---|
| IT-01 | engine 未设置、其余配置合法 | `-WarmupProfile none` | engine=`mediacrawler`，预检通过 |
| IT-02 | engine=`''` | `-WarmupProfile none` | warning + 默认规范化，预检通过，finally 恢复原始空串 |
| IT-03 | engine=`'   '` | 同上 | 与 IT-02 一致 |
| IT-04 | engine=`bing_html` | 同上 | 保留 bing_html，日志与 Python 一致 |
| IT-05 | engine=`invalid_engine` | 同上 | 预检 exit 31，且无 monitor 新进程 |
| IT-06 | engine=`mediacrawler`，`STORYLINE_WEB_TOPIC_MC_LOGIN_GATE=0` | 同上 | 日志必须指出该变量，预检 exit 31，无 monitor |
| IT-07 | engine=`mediacrawler`，MC timeout=`not-a-number` | 同上 | 日志完整显示 int 转换错误和变量名 |
| IT-08 | 预检 Python stderr 输出多行 traceback | 同上 | `start_*.log` 包含 traceback 全文（敏感值已脱敏） |
| IT-09 | monitor 已运行且指纹一致 | 再次启动 | 复用既有项目 monitor，不重复起服务 |
| IT-10 | monitor 已运行但指纹不同 | 再次启动 | 只对 PID 文件证明归属的 monitor 做受控重启 |
| IT-11 | 7860 被未知进程占用 | 启动 | 沿用现有冲突退出码，不 kill 未知 PID |
| IT-12 | 原始 engine 是空串，预检失败 | 启动后检查父环境 | 原始空串被 finally 精确恢复 |
| IT-13 | 原始 engine 未设置，预检失败 | 启动后检查父环境 | Process 环境仍未设置，不被写成空串 |
| IT-14 | `WarmupProfile=none` | 正常启动 | 不执行 run_workflow / LangGraph / LLM 预热；monitor/readiness 正常 |
| IT-15 | `WarmupProfile=smoke` | 显式 smoke | 使用隔离 thread，stub/英文检索/QC 临时配置仍按既有方案工作，结束后恢复 |
| IT-16 | `WarmupProfile=full` | 显式 full | 全链预热可运行，monitor 环境不受预热 engine/human gate 覆盖污染 |

### 8.4 PowerShell 语法检查

仓库根目录执行：

```powershell
pwsh -NoProfile -Command "[ScriptBlock]::Create((Get-Content .\start_production.ps1 -Raw)) | Out-Null"
```

如实际启动环境仍使用 Windows PowerShell 5.1，再执行：

```powershell
powershell.exe -NoProfile -Command "[ScriptBlock]::Create((Get-Content .\start_production.ps1 -Raw)) | Out-Null"
```

语法检查成功不代表 native stderr 捕获正确，必须继续执行 IT-06～IT-08。

### 8.5 Pytest 测试命令

先执行本轮新增/修改测试：

```powershell
.\.venv\Scripts\python.exe -m pytest tests\unit\test_start_production_web_topic_engine.py -q
```

再执行原有启动和 readiness 相关测试：

```powershell
.\.venv\Scripts\python.exe -m pytest tests\unit\test_start_production_warmup_profile.py tests\unit\test_start_production_llm_backend.py -q
.\.venv\Scripts\python.exe -m pytest tests\unit\test_check_console_readiness.py tests\unit\test_apply_app_migrations.py tests\unit\test_monitor_lifespan.py -q
```

允许且时间充足时，再执行：

```powershell
.\.venv\Scripts\python.exe -m pytest tests\unit -q
```

pytest 未全部通过时，不得标记为修复完成。对与本次无关的既有失败，必须记录完整失败用例、基线是否已有失败以及是否由本次 diff 引入。

### 8.6 启动前人工排查命令

在**发生失败的同一个 PowerShell 会话**中执行：

```powershell
# 1. 查看当前进程中所有 STORYLINE 环境变量的名称和值。
#    注意：输出可能包含敏感信息；对外发送前应脱敏。
Get-ChildItem Env:STORYLINE_* | Sort-Object Name | Format-Table Name, Value -Auto

# 2. 直接运行 config 导入，获取 Python 原始异常。
Push-Location (Resolve-Path .).Path
try {
    .\.venv\Scripts\python.exe -X utf8 -c "import config; print('engine =', config.STORYLINE_WEB_TOPIC_ENGINE)"
    $rc = $LASTEXITCODE
    Write-Host "config import exit code = $rc"
} finally {
    Pop-Location
}
```

如直接导入成功，但 `start_production.ps1` 预检失败，应比较两者是否使用相同 Python 路径、cwd、环境变量和解释器位数；以新增预检日志中的 `python`、`cwd`、`config_file` 为准。

### 8.7 故障模拟命令（必须在隔离子 PowerShell 进程执行）

`start_production.ps1` 的失败分支使用 `exit 31`，可能结束执行它的 PowerShell host。因此，不要在当前交互式 PowerShell 进程中临时设置测试环境后直接调用脚本，再依赖同一进程中的 `finally` 恢复。应启动一个独立的 `pwsh.exe` 子进程：测试变量只存在于子进程，子进程退出后父会话环境不受影响。

先确保当前目录是仓库根目录，再执行下面的模拟。

**模拟 engine 合法、登录闸门非法：**

```powershell
pwsh.exe -NoProfile -Command {
    $env:STORYLINE_WEB_TOPIC_ENGINE = 'mediacrawler'
    $env:STORYLINE_WEB_TOPIC_MC_LOGIN_GATE = '0'
    & .\start_production.ps1 -WarmupProfile none
    exit $LASTEXITCODE
}
$rc = $LASTEXITCODE
Write-Host "expected preflight failure; child pwsh exit=$rc"
```

预期：子 PowerShell 以 31 退出；日志明确出现 `STORYLINE_WEB_TOPIC_MC_LOGIN_GATE`、`ValueError` 和登录闸门错误；不创建 monitor 子进程。父 PowerShell 中原有变量不被改变。

**模拟 engine 合法、数值变量非法：**

```powershell
pwsh.exe -NoProfile -Command {
    $env:STORYLINE_WEB_TOPIC_ENGINE = 'mediacrawler'
    $env:STORYLINE_WEB_TOPIC_MC_TIMEOUT = 'not-a-number'
    & .\start_production.ps1 -WarmupProfile none
    exit $LASTEXITCODE
}
$rc = $LASTEXITCODE
Write-Host "expected preflight failure; child pwsh exit=$rc"
```

预期：子 PowerShell 以 31 退出；日志明确记录 `ValueError` / `invalid literal for int()` 和 `STORYLINE_WEB_TOPIC_MC_TIMEOUT`，并在 Phase 0.5 前退出。

**重要**：这两组命令是故意制造启动失败的回归测试，只能在隔离测试窗口执行。每次会生成失败启动日志；测试前后应通过日志时间戳区分真实生产启动批次。不要在实际生产启动终端中设置这些非法值。

### 8.8 生产服务验收

配置修复后以默认档位启动：

```powershell
.\start_production.ps1 -WarmupProfile none
```

检查首页和创建台：

```powershell
Invoke-WebRequest http://127.0.0.1:7860/ -UseBasicParsing
Invoke-WebRequest http://127.0.0.1:7860/console -UseBasicParsing
```

检查 Console 配置：

```powershell
$config = Invoke-RestMethod http://127.0.0.1:7860/api/console/config
$config | ConvertTo-Json -Depth 8
```

检查运行记录：

```powershell
$runs = Invoke-RestMethod http://127.0.0.1:7860/api/console/runs
$runs | ConvertTo-Json -Depth 8
```

至少满足：

```text
GET /                         -> HTTP 200
GET /console                  -> HTTP 200
/api/console/config.ok        -> true
config_error                  -> 不存在或为空
Agent Gate 默认 agent         -> 非空
history_catalog_ready         -> 若 HISTORY_CATALOG_ENABLED=true，则必须为 true
/api/console/runs             -> HTTP 200 且符合当前 API schema
```

然后从创建台发起一条**隔离测试任务**，不能把已有生产 `video-001` 当成破坏性测试线程。确认任务创建、Agent Gate 初始化、Worker 派生和至少一个 LangGraph 节点推进成功。

### 8.9 日志和进程验收

对每次启动保存：

- `logs/start_YYYYMMDD_HHMMSS.log`；
- `logs/monitor_YYYYMMDD_HHMMSS.log`；
- `logs/monitor_pids_YYYYMMDD_HHMMSS.json`；
- 实际 Git commit SHA；
- pytest 完整输出；
- PowerShell 版本；
- 启动命令及 `WarmupProfile`。

确认：

- Python config 预检 `category=ok`；
- `python` 和 `config_file` 指向项目主 venv/仓库；
- monitor PID 存活；
- 7860 监听属于本项目进程；
- PID JSON 的 `reused`、`web_pid` 和配置指纹符合本次启动预期；
- 没有误杀未知进程；
- 没有重复启动第二个 monitor。

---

## 9. 保留原有 WarmupProfile 与生产启动语义

### 9.1 `none` 默认值必须保留

```powershell
.\start_production.ps1
# 等价于
.\start_production.ps1 -WarmupProfile none
```

必须继续满足：

- 不要求 `inputs/30s.mp4`；
- 不复制演示视频；
- 不生成预热 `initial_state`；
- 不读取或写入预热 thread 的 checkpoint / state / outputs；
- 不调用 `scripts/run_workflow.py`；
- 不执行任何 LangGraph 预热节点；
- 不触发 LLM 预热调用；
- Phase 3 预热产物审计标记为 N/A；
- 仍执行 PostgreSQL / checkpoint schema preflight；
- 仍执行应用层数据库迁移；
- 仍启动 monitor 和创建台 readiness。

### 9.2 `smoke` 隔离行为必须保留

```powershell
.\start_production.ps1 -WarmupProfile smoke
```

必须继续满足：

- 每次生成独立 smoke thread；
- 不覆盖正式 `video-001`；
- Stub 仍需显式授权；
- `STORYLINE_WEB_TOPIC_ENGINE=bing_html`、`STORYLINE_LOGIN_HUMAN_GATE=off` 仅用于预热子进程；
- `STORYLINE_ENABLE_WEB_TOPIC_EN=0`、`ASSEMBLY_QC_GATE_ENABLED=0` 仅用于 smoke；
- 执行完成后恢复调用方原始环境变量；
- smoke 结果不得冒充正式生产交付。

### 9.3 `full` 兼容性必须保留

```powershell
.\start_production.ps1 -WarmupProfile full
```

必须继续保留显式全链预热能力。预热专用 engine / human gate 临时覆盖不得影响先于 Phase 2 启动的 monitor 进程，也不得污染 monitor 派生的真实创建台任务。

### 9.4 必须保留的 Phase

| Phase | 当前职责 | 是否允许本轮跳过 |
|---|---|---|
| Phase 0 | 预热素材准备 | `none` 跳过 |
| Phase 0.5 | Docker daemon 检查 | 不允许因本轮修复而跳过 |
| Phase 0.58 | PostgreSQL / checkpoint preflight | 不允许 |
| Phase 0.59 | 应用层数据库迁移 | 所有档位必须执行 |
| Phase 0.6 | monitor Uvicorn 生命周期 | 所有档位必须执行 |
| Phase 0.7 | monitor HTTP 健康检查 | 所有档位必须执行 |
| Phase 0.7b | Console readiness | 所有档位必须执行 |
| Phase 2 | 端到端工作流预热 | `none` 跳过 |
| Phase 3 | 预热产物审计 | `none` 为 N/A |

不得通过关闭 history catalog、Agent Gate、登录闸门或绕开创建台 readiness 来“让启动变绿”。

---

## 10. 实施阶段与执行顺序

### 阶段 A：修复前基线固定

1. 重新获取最新 `main`，记录 HEAD SHA。
2. 确认 `main` 是否仍为 `7d10da7`；若已前进，重新读取修改文件，不直接使用旧行号。
3. 检查工作区干净状态；保留用户已有本地未提交修改，不覆盖。
4. 固定 `start_production.ps1`、`config.py`、`test_start_production_web_topic_engine.py` 的当前 blob SHA。
5. 保存当前启动失败批次的完整 `start_*.log`、monitor log（若存在）和 PID JSON。
6. 确认当前 monitor PID、命令行、父子进程关系和端口归属；不停止未知进程。
7. 不删除数据库、checkpoint、历史记录、outputs、输入视频和剪映草稿。
8. 建议在独立分支实施，例如：`fix/startup-config-preflight-diagnostics-20261214`。

**通过条件**：修复基线、当前失败批次、服务状态和文件 SHA 均可追踪。

### 阶段 B：修复原生 Python 子进程错误捕获

1. 定位 `start_production.ps1` 当前 config preflight block。
2. 保存并临时覆盖 `$ErrorActionPreference` 和 `$PSNativeCommandUseErrorActionPreference`。
3. 执行 Python 时合并 stdout/stderr，并立刻保存 `$LASTEXITCODE`。
4. 在 finally 中恢复两个 preference 变量与工作目录。
5. 检查成功、失败、Python 无法启动三种路径。
6. 确认完整 Python traceback 被 `Write-SubProcessOutput` 写入日志。

**通过条件**：使用合法 engine + 非法其他配置项复现时，日志中能看到对应 `ValueError` / `TypeError` 和变量名，不再只有退出码 1。

### 阶段 C：稳定预检输出协议

1. 修改 Python here-string 输出固定 `CONFIG_PRECHECK_RESULT:` JSON marker。
2. 成功 JSON 输出解释器路径、cwd、`config.py` 路径和 resolved engine。
3. 失败 JSON 输出异常类型、脱敏异常消息和 `config_import_failed` 类别。
4. traceback 单独格式化并脱敏后写入 stderr。
5. PowerShell 仅按 marker 前缀解析结果。
6. JSON 缺失/损坏、schema 不符、engine mismatch 和 Python import failure 分开处理。
7. 保持整体脚本退出码 31，不改变现有外部调用契约。

**通过条件**：四种错误类别均能给出不同日志标签，所有预检失败都在 Phase 0.5 前退出。

### 阶段 D：完善测试隔离与回归覆盖

1. 修改 `tests/unit/test_start_production_web_topic_engine.py` 中的子进程 env helper。
2. 对 `config.py` 使用的环境变量前缀/明确变量构造清洁测试环境。
3. 新增合法 engine + MC login gate 非法测试。
4. 新增合法 engine + MC timeout 非数字测试。
5. 新增 login human gate 非法测试。
6. 新增 endpoint 非法测试。
7. 保留 engine unset/empty/whitespace/valid/invalid 现有测试。
8. 增加 marker 协议、异常输出捕获、偏好变量恢复、预检顺序和 exit 31 的静态合同测试。
9. 执行本轮和原有启动相关 pytest。

**通过条件**：不依赖开发机环境变量；测试在干净环境和受控非法环境下结果稳定。

### 阶段 E：保持 monitor 指纹与进程控制不回归

1. 不删除 `$ResolvedStorylineWebTopicEngine`。
2. 保留 Web Topic / login gate runtime fingerprint。
3. 验证配置未变时可复用现有 monitor。
4. 验证配置变化时生成不同 fingerprint。
5. 仅允许对 PID JSON 和命令行都确认归属本项目的 monitor 执行受控重启。
6. 未知进程占用 7860 时仍然 fail-closed。
7. PID JSON 不新增明文敏感配置，仅保留已有 fingerprint/hash 机制。

**通过条件**：预检修复不改变现有 monitor 复用、受控重启和端口冲突保护逻辑。

### 阶段 F：保持环境恢复与 WarmupProfile 行为

1. 确认主 `try/finally` 仍位于 envBackup 快照前。
2. 正常退出时恢复调用方全部原始 Process 环境值。
3. exit 31 等早期失败路径仍执行 finally。
4. 原始空串在 finally 后恢复为空串，不将其永久删除。
5. `none` 不执行 Phase 0 / Phase 2 / Phase 3 预热部分。
6. `smoke` 保持独立 thread、临时 stub/检索/QC 配置和结束恢复。
7. `full` 保留完整预热功能。
8. Phase 0.58、0.59、0.6、0.7、0.7b 继续执行。

**通过条件**：原有 `test_start_production_warmup_profile.py` 和新增环境恢复测试通过。

### 阶段 G：部署与真实启动验收

1. 在实际 Windows PowerShell 环境验证预检正常配置。
2. 用隔离环境变量模拟 login gate / 数值参数错误，确认具体异常可见。
3. 使用 `-WarmupProfile none` 执行一次生产启动。
4. 检查 `config.py` 预检结果、monitor PID 和启动日志。
5. 检查 `/`、`/console`、`/api/console/config`、`/api/console/runs`。
6. 从创建台创建隔离任务。
7. 确认 Agent Gate / Worker 正常启动并推进节点。
8. 确认没有预热 LangGraph 节点事件、没有 LLM 预热调用。
9. 保存所有日志、PID JSON、pytest 报告和 commit SHA。

**通过条件**：配置导入级、monitor 存活级、Console readiness 级和真实任务执行级四层全部通过。

---

## 11. 立即恢复方案（尚未修改代码时）

> 本节用于先确定本机真实配置问题。命令只读取/临时操作当前 PowerShell Process 环境，不涉及数据库清理。

### 11.1 检查 engine 的 Process 状态

```powershell
$v = [Environment]::GetEnvironmentVariable(
    'STORYLINE_WEB_TOPIC_ENGINE',
    [EnvironmentVariableTarget]::Process
)

if ($null -eq $v) {
    '<null>：未设置，Python 会使用 mediacrawler 默认值'
} elseif ($v -eq '') {
    '<EMPTY STRING>：当前进程存在空串'
} elseif ([string]::IsNullOrWhiteSpace($v)) {
    '<WHITESPACE>：当前进程只有空白字符'
} else {
    "当前值='$v'"
}
```

### 11.2 只清除明确确认的 engine 空值

```powershell
Remove-Item Env:STORYLINE_WEB_TOPIC_ENGINE -ErrorAction SilentlyContinue
```

不要执行：

```powershell
$env:STORYLINE_WEB_TOPIC_ENGINE = $null
$env:STORYLINE_WEB_TOPIC_ENGINE = ''
```

这两种写法不能代替明确删除环境变量。

### 11.3 查看继承的 STORYLINE 配置

```powershell
Get-ChildItem Env:STORYLINE_* | Sort-Object Name | Format-Table Name, Value -Auto
```

必须先根据异常变量名判断，再修复单个配置项。不要将输出直接粘贴到公开 issue；先检查并脱敏 token、密码、endpoint 凭据等信息。

### 11.4 直接执行 Python 导入，获取当前异常

```powershell
Push-Location (Resolve-Path .).Path
try {
    .\.venv\Scripts\python.exe -X utf8 -c "import config; print('engine =', config.STORYLINE_WEB_TOPIC_ENGINE)"
    $rc = $LASTEXITCODE
    Write-Host "config import exit code = $rc"
} finally {
    Pop-Location
}
```

这一步比当前旧版 PowerShell 预检日志更直接。若这里也失败，Python 应显示真实异常。若直接导入成功而启动脚本预检失败，应进一步核对启动脚本的解释器路径、cwd 和实际环境块。

### 11.5 按项目既有 restart 流程启动

使用项目既有 `restart-video-editor` skill 的固定流程，不要绕过 `start_production.ps1` 直接启动 Uvicorn。启动后检查实际 engine、预检结果、monitor PID、HTTP readiness 和 Console API。

---

## 12. 回滚策略

### 12.1 代码回滚

如果预检改造造成 PowerShell 兼容或启动回归：

1. 保存失败批次日志、当前 commit SHA 和完整 `git diff`。
2. 回滚本轮新增的预检捕获/marker/诊断逻辑。
3. 保留第一轮已经验证的 engine 规范化、engine 日志一致性、主 `try/finally` 和 monitor fingerprint 修复，除非回归证据明确指向这些改动。
4. 不回滚 `WarmupProfile=none` 默认值。
5. 不回滚 Phase 0.59 应用层迁移。
6. 不删除数据库表、checkpoint、任务历史、输出视频、输入素材或剪映草稿。
7. `config.py` 仍保持 fail-closed。
8. 临时恢复时，仅修正已确认的非法环境变量；不清空所有配置变量。

### 12.2 配置回滚

显式切换到 Bing HTML（仅在业务允许且经过确认时）：

```powershell
$env:STORYLINE_WEB_TOPIC_ENGINE = 'bing_html'
.\start_production.ps1 -WarmupProfile none
```

恢复项目默认 engine：

```powershell
Remove-Item Env:STORYLINE_WEB_TOPIC_ENGINE -ErrorAction SilentlyContinue
.\start_production.ps1 -WarmupProfile none
```

如果真实异常是其他配置变量，不要仅切换 engine 试图绕开错误；应按 traceback 对应配置项的定义、范围和业务语义修复。

### 12.3 服务进程回滚

- 仅依据 `monitor_pids_*.json`、实际命令行和进程身份确认属于本项目的 monitor 执行受控停止/重启。
- 不使用无筛选的 `Stop-Process -Name python`。
- 不使用无归属确认的 `taskkill /IM python.exe /F`。
- 不因端口不通就删除 PID 文件。
- 不因本次 config import 失败就重建 PostgreSQL 容器或删除数据。

---

## 13. 交付物清单

代码修复完成后应交付：

| 交付物 | 预期内容 |
|---|---|
| `start_production.ps1` | 可靠捕获预检 stdout/stderr/exit code、固定 marker 协议、错误分类、偏好变量恢复 |
| `tests/unit/test_start_production_web_topic_engine.py` | 现有 R-01～R-05 回归测试 + 预检错误输出与多配置变量测试 |
| 可能新增的测试文件 | 如现有测试文件过大，可新增专门的 config preflight 测试；避免重复定义同一测试职责 |
| 本修复计划 MD | 本文档及实际实施结果附录 |
| 启动日志 | `start_*.log`、monitor log、PID JSON |
| 测试报告 | pytest 输出、PowerShell 语法检查、IT 矩阵记录 |
| Git 记录 | 修复分支、commit SHA、PR 或合并记录 |

本轮原则上只需要修改：

1. `start_production.ps1`；
2. `tests/unit/test_start_production_web_topic_engine.py`（或按职责拆分的新增测试文件）；
3. 本轮修复记录文档。

除非新日志证明 `config.py` 本身有缺陷，否则不改 `config.py`、`monitor_fastapi.py`、数据库 schema 和 LangGraph 业务节点。

---

## 14. 最终验收门槛

以下全部满足后，才可将本次问题标记为修复完成：

### 14.1 导入和诊断

- [ ] 未设置 engine 时预检成功，Python 解析为 `mediacrawler`。
- [ ] engine 空串/纯空白经 PowerShell 规范化后预检成功。
- [ ] engine 合法值不会被默认值覆盖。
- [ ] engine 非法值被预检拒绝。
- [ ] engine 合法、其他配置非法时，预检能定位其他变量。
- [ ] Python 非零退出时完整 stderr / traceback 写入日志。
- [ ] traceback 和异常消息中的敏感值已脱敏。
- [ ] 固定 marker JSON 能稳定解析，缺失/损坏 marker 被识别为协议错误。
- [ ] 预检失败仍在 Phase 0.5 和任何 monitor 子进程创建前退出 31。
- [ ] PowerShell preference 和工作目录在预检结束后恢复。

### 14.2 环境与进程

- [ ] `$envBackup` 只覆盖脚本主动管理的环境变量。
- [ ] 调用方原始 `$null`、空串和合法值在 finally 后被精确恢复。
- [ ] 预检环境与 monitor 创建环境中所有 config 相关值一致。
- [ ] monitor fingerprint 包含当前 engine / login gate 关键配置。
- [ ] 指纹不一致时仅受控重启已确认属于本项目的进程。
- [ ] 7860 未知进程占用时不杀进程。
- [ ] 不启动重复的 monitor。

### 14.3 生产功能

- [ ] 默认 `WarmupProfile=none` 不执行工作流预热和 LLM 调用。
- [ ] Phase 0.58 checkpoint schema preflight 保留。
- [ ] Phase 0.59 应用层迁移保留。
- [ ] Phase 0.6 / 0.7 monitor 启动与健康检查通过。
- [ ] Phase 0.7b Console readiness 通过。
- [ ] `/`、`/console` 返回 HTTP 200。
- [ ] `/api/console/config` 的 `ok=true`，无配置错误。
- [ ] `/api/console/runs` 返回正常 API 结构，不因 monitor 不可用而 503。
- [ ] 创建台能创建隔离任务，Agent Gate / Worker 能启动并推进节点。
- [ ] `smoke` 和 `full` 的既有行为没有回归。

### 14.4 工程质量

- [ ] 新增与修改的相关 pytest 全部通过。
- [ ] `tests/unit` 全量测试执行并记录结果；如有既有失败，逐项说明是否与本次改动有关。
- [ ] PowerShell 7 语法检查通过。
- [ ] 如仍支持 PowerShell 5.1，该环境语法和集成检查通过。
- [ ] 本轮日志、PID JSON、PowerShell 版本、commit SHA 和测试输出已归档。
- [ ] 没有清库、清 checkpoint、删历史任务或删草稿等非必要操作。

**最终判定原则**：

“Python `import config` 成功”只代表配置导入级验证；“monitor PID 存活且 HTTP 200”只代表服务存活级验证；“Console readiness 通过”只代表创建台配置级验证。必须进一步确认创建台能够创建隔离任务、Agent Gate / Worker 正常运行并推进 LangGraph 节点，才能认定生产启动恢复完成。

---

## 15. 本次审查执行状态与后续操作边界

### 15.1 已完成的只读工作

- [x] 读取 2026-12-13 `STORYLINE_WEB_TOPIC_ENGINE` 空串诊断文档。
- [x] 读取 2026-12-14 Python config 预检 exit 31 诊断文档。
- [x] 读取原第一轮 1128 行启动失败修复计划并提取其阶段、测试、恢复、回滚和验收要求。
- [x] 核对 GitHub `main` 最新 HEAD 为 `7d10da71282eb887013bf41ba82680dfaf39a4a9`。
- [x] 对照前一提交 `f713cb2db56df93041cd225d582e859cab8c8b9b`，确认第一轮 R-01～R-05 已进入当前 main。
- [x] 核对 `start_production.ps1` 当前环境变量备份/注入、config 预检、monitor 指纹、Phase 0.6 和 finally。
- [x] 确认当前脚本顶部打开原生命令错误偏好，且预检代码 catch 可能丢失 Python 原始异常。
- [x] 找到脚本其他区域已有关闭 `$PSNativeCommandUseErrorActionPreference` 的实现，可供复用。
- [x] 核对 `config.py` 中多组 import-time 校验和 int/float 转换。
- [x] 核对现有 engine 测试，确认尚缺少合法 engine + 其他配置非法的覆盖，且子进程测试可能继承宿主环境变量。
- [x] 形成 P0/P1/P2 问题清单、代码修改设计、测试矩阵、生产验收和回滚方案。

### 15.2 尚未执行的操作

- [ ] 尚未修改 GitHub `main`。
- [ ] 尚未创建修复分支。
- [ ] 尚未写入或更新仓库源代码文件。
- [ ] 尚未创建 commit 或 push。
- [ ] 尚未在用户 Windows 主机执行 PowerShell 7 / 5.1 集成测试。
- [ ] 尚未执行生产重启、停止服务或终止进程。
- [ ] 尚未运行数据库迁移或修改 PostgreSQL / checkpoint 数据。
- [ ] 尚未确认 00:27 之后是否存在新的失败启动批次。
- [ ] 尚未获得 00:27 的完整 Python traceback，因此尚未确定触发异常的具体环境变量。

### 15.3 实施顺序建议

拿到实施授权后，按以下顺序执行：

1. 对 `main` 最新 HEAD 重新核对并创建修复分支。
2. 只修改 `start_production.ps1` 的预检捕获与 marker 诊断部分。
3. 扩展启动测试，覆盖合法 engine + 其他非法配置变量。
4. 运行相关 pytest 和 PowerShell 静态解析。
5. 生成 diff 供审查，不直接覆盖 `main`。
6. 在用户 Windows 环境完成预检错误模拟和 `WarmupProfile=none` 生产启动验收。
7. 验收通过后再提交并推送修复分支，按仓库流程创建 PR 或合并。

> **当前建议**：先修复预检诊断能力并在同一轮启动中准确抓出 00:27 类异常；只有拿到实际异常变量后，才决定是否需要额外修改该项配置默认值或校验逻辑。不要通过大范围清除环境变量来追求“启动成功”。
