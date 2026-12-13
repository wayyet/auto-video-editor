# `start_production.ps1` 启动失败根因分析（2026-12-13 23:30 批次）

> **分析对象**：用户截图 + 仓库 `logs/` 中同批次日志（`20261213_233032`）
> **结论等级**：直接根因已由日志**确证**；空串的首次写入者无法从现有材料 100% 定位，见第 7 节。
> **结论一句话**：Phase 0.6 启动的 uvicorn 子进程继承了 **空字符串** 环境变量 `STORYLINE_WEB_TOPIC_ENGINE=''`，`config.py:94` 导入期 fail-closed 抛 `ValueError`，导致监控进程启动即退出，Phase 0.7 健康检查失败。**与 Docker / PostgreSQL / 端口 / 管理员权限无关**——这些前置阶段全部通过。

---

## 1. 截图关键信息提取

| 截图可见内容 | 仓库日志对应证据 | 说明 |
|---|---|---|
| `Phase 0.7: 校验监控服务健康` | `logs/start_20261213_233032.log:89` | 失败发生在监控服务健康检查阶段 |
| `❌ 监控进程 (PID=25416) 已退出，日志尾:` | 同日志 `:90` 为 `PID=24516`；`monitor_pids_20261213_233032.json` 中 `web_pid=24516`, `web_cmd_pid=22708` | 截图 PID 与日志有 1 位数字差异，以 PID 文件为权威，判定为截图显示/转录差异，不影响根因 |
| `uvicorn\__main__.py` → `click/core.py` → `uvicorn/main.py` → `config.py:434/import_from_string` | 同日志 `:94-123` | 标准 uvicorn 加载 `monitor_fastapi:app` 的调用链，非 uvicorn 自身故障 |
| `monitor_fastapi.py", line 42, in <module>` → `import config` | 同日志 `:133-134` | 失败点在模块导入期，尚未进入 FastAPI lifespan / 路由注册 |
| `config.py", line 94, in <module>` → `raise ValueError(` | 同日志 `:135-138`；`config.py:94` 源码 | 截图在此处**截断**，缺失最终异常行 |
| 顶部 `...logs\monitor.pids_20261213_233032.json` | 实际文件名 `logs\monitor_pids_20261213_233032.json` | 同上，下划线显示差异 |

**截图缺失的关键信息**：最后一行异常消息。已从 `logs/monitor_20261213_233032.log:49` 补全：

```text
ValueError: STORYLINE_WEB_TOPIC_ENGINE='' 不在白名单
('mediacrawler', 'bing_html', 'google_html', 'duckduckgo_html', 'stub')
(可选: mediacrawler / bing_html / google_html / duckduckgo_html / stub)
```

---

## 2. 失败链路还原

启动脚本 `start_20261213_233032.log` 的时间线：

| 时间 | 阶段 | 结果 |
|---|---|---|
| 23:30:32 | 环境变量注入、管理员自检、MediaCrawler 诊断 | 通过；回显 `engine=mediacrawler, gate=enabled` |
| 23:30:33 | Phase 0.5 Docker daemon | 通过 |
| 23:30:33–23:31:29 | Phase 0.58 pre-flight 六步（含 Postgres healthy、连通性、checkpoint schema） | **全部通过** |
| 23:31:29 | Phase 0.59 应用层迁移 | `schema is up to date` |
| 23:31:31 | Phase 0.6 启动 uvicorn：`python -m uvicorn monitor_fastapi:app --host 0.0.0.0 --port 7860` | cmd PID=22708 → python PID=24516，写入 PID 文件 |
| 23:31:38 | Phase 0.7 校验健康 | **进程已退出**，脚本中止 |

调用栈（从底向上归因为一条直线）：

```text
uvicorn.main → config.load_app → import_from_string("monitor_fastapi:app")
  → importlib.import_module → monitor_fastapi.py:42  import config
    → config.py:94  raise ValueError(...)     ← 唯一故障点
```

`config.py:83-99` 的实际代码（fail-closed 是设计行为）：

```python
_WEB_TOPIC_ENGINE_WHITELIST = (
    "mediacrawler", "bing_html", "google_html", "duckduckgo_html", "stub",
)
_raw_web_topic_engine = os.environ.get(
    "STORYLINE_WEB_TOPIC_ENGINE", "mediacrawler"
).strip()
if _raw_web_topic_engine not in _WEB_TOPIC_ENGINE_WHITELIST:
    raise ValueError(
        "STORYLINE_WEB_TOPIC_ENGINE="
        f"{_raw_web_topic_engine!r} 不在白名单 {_WEB_TOPIC_ENGINE_WHITELIST}"
        "(可选: mediacrawler / bing_html / google_html / duckduckgo_html / stub)"
    )
STORYLINE_WEB_TOPIC_ENGINE: str = _raw_web_topic_engine
```

注意：环境变量**存在但为空串**时，`os.environ.get()` 返回 `''` 而不是默认值 `'mediacrawler'`——这正是本次故障的核心机制。

---

## 3. 原因分析（按可能性排序）

### 3.1 【高】调用方 PowerShell 会话中存在空串环境变量

**判断依据**：

1. 异常值精确为 `''`，说明变量在子进程环境块中**存在且为空**，不是"未设置"（未设置会走默认值 `mediacrawler`）。
2. 启动日志第 1 行的"注入环境变量"清单里**没有** `STORYLINE_WEB_TOPIC_ENGINE`——脚本没有主动注入或改动它，它是从父会话继承的。
3. 脚本 `start_production.ps1:604` 的回显逻辑存在**校验盲区**：

   ```powershell
   $wtEngine = if ($env:STORYLINE_WEB_TOPIC_ENGINE) { $env:STORYLINE_WEB_TOPIC_ENGINE } else { 'mediacrawler' }
   ```

   PowerShell 中空串被判为 false，于是日志第 5 行打印 `engine=mediacrawler`，与子进程实际拿到的 `''` 矛盾。**这个假象是本次问题最难察觉的地方**——操作者看回显会以为配置正常。
4. 当前 `Process` / `User` / `Machine` 三级环境变量均为 `<null>`，排除了系统级/用户级持久化配置；空串只可能来自**当时那个 pwsh 会话（PID=27648）的进程级临时状态**。
5. PowerShell 经典陷阱：`$env:VAR = $null` 或 `$env:VAR = ""` 会**创建空串变量**，而不是删除变量；正确做法是 `Remove-Item Env:VAR`。

**最可能的触发场景**：在同一 pwsh 会话中，为了"恢复默认"或"清空测试值"，执行过 `$env:STORYLINE_WEB_TOPIC_ENGINE = $null`（或 `=""`），自以为清掉了变量，实际写入了空串。

**排查/修复**：见第 5、6 节。

---

### 3.2 【中】`envBackup` / `finally` 还原逻辑把空串固化到会话

**判断依据**：

- `start_production.ps1:403-439` 备份名单包含该变量，`finally`（`:1367-1376`）按备份值还原：

  ```powershell
  $old = $envBackup[$name]
  if ($null -eq $old) {
      [Environment]::SetEnvironmentVariable($name, $null, 'Process')   # 删除
  } else {
      [Environment]::SetEnvironmentVariable($name, $old, 'Process')   # 还原
  }
  ```

- 若某次备份拿到的就是 `''`（因为父会话当时已是空串），`finally` 会**原样还原为空串**，使污染在该会话内持续存在，重启脚本也甩不掉。
- 当前 `start_production.ps1` 处于**未提交修改状态**（第15期 `-WarmupProfile` 改造），本次 diff 新增了 `STORYLINE_ENABLE_WEB_TOPIC_EN`、`ASSEMBLY_QC_GATE_ENABLED` 两个变量的备份/还原和 `Remove-Item` 清理，但**没有**发现对 `STORYLINE_WEB_TOPIC_ENGINE` 的空串赋值（该变量仅有 `:1203` 设 `bing_html`、`:1237` 删除）。因此代码引入空串的可能性低于会话手工注入，但"还原固化"链条无法完全排除。

**排查**：若第 5 步检查确认变量为空串，执行 `Remove-Item` 后再启动一次；若启动成功且后续会话不再出现空串，即可确认是 3.1 的一次性污染；若每次启动后都重新变回空串，则重点审查 `finally` 与任何会话级 profile。

---

### 3.3 【低】配置文件 / `.env` 注入空值

**判断依据**：

- 全仓检索 `STORYLINE_WEB_TOPIC_ENGINE`：`config.py`、`start_production.ps1`、`runtime/linux_env.py`、`nodes/...`、若干单测与文档。**没有** `.env` 或 `config.toml.local` 命中。
- `runtime/linux_env.py:505` 显式设 `bing_html`（合法值），且属于 Linux 路径，与本次 Windows 启动无关。
- 启动脚本注入清单（`logs/start_20261213_233032.log:1`）也不含该变量的空值。

**排查**：如仍怀疑，执行 `grep -R "STORYLINE_WEB_TOPIC_ENGINE" -n .env* config.toml.local 2>/dev/null`（本机无命中）。

---

### 3.4 【已排除】基础设施类故障

| 怀疑项 | 排除依据 |
|---|---|
| Docker / PostgreSQL 未启动 | Phase 0.5、0.58 Step 1–5 全绿，`edb-postgres16` healthy，`current_database()=video_workflow` |
| 7860 端口占用 / 服务复用冲突 | PID 文件中 `reused=false`，是本次新起进程；进程因导入异常退出，而非端口绑定失败（traceback 未到 bind 阶段） |
| 管理员权限不足 | 日志 `:15` 明确 `✓ 已是管理员` |
| Python / 依赖损坏 | traceback 中 uvicorn / click / importlib 均正常加载，异常是业务层主动 `raise` |
| 应用层数据库迁移缺失 | Phase 0.59 `schema is up to date; no migration required` |

---

## 4. 故障定性

- **性质**：配置校验 fail-closed 的**预期行为**被非法配置触发，不是程序逻辑 bug；真正的问题是"空串从哪来"以及"回显掩盖了真实值"。
- **影响面**：仅阻断监控服务（7860）及其后续所有阶段；启动脚本在 Phase 0.7 中止，Phase 2/3 未执行。数据库未被写入脏数据。
- **可恢复性**：高——清除空串变量后按既定 6 步流程重启即可，无需改库或清理产物。

---

## 5. 立即排查步骤（在**启动脚本所在的同一个** PowerShell 会话执行）

```powershell
# 1) 查看变量的真实状态（注意区分 <null> 与 <EMPTY STRING>）
$v = [Environment]::GetEnvironmentVariable('STORYLINE_WEB_TOPIC_ENGINE', 'Process')
if ($null -eq $v) { '<null>：未设置，正常' }
elseif ($v -eq '') { '<EMPTY STRING>：这就是本次故障源' }
else { "值='$v'，检查是否在白名单内" }

# 2) 清除污染（务必用 Remove-Item；不要用 $env:VAR = $null，那会造出空串）
Remove-Item Env:STORYLINE_WEB_TOPIC_ENGINE -ErrorAction SilentlyContinue

# 3) 冒烟验证：在仓库根目录用主 venv 直接导入 config，应打印 mediacrawler
cd 'C:\Users\wayyet\Downloads\开发代码\kuaishou\auto-video-editor'
.\.venv\Scripts\python.exe -c "import config; print('engine =', config.STORYLINE_WEB_TOPIC_ENGINE)"

# 4) 再按项目约定：调用 restart-video-editor skill 的固定 6 步流程重启服务
#    （不要手工绕道起 monitor_fastapi.py / uvicorn）
```

若第 3 步报错或打印空值，重复第 2 步并检查是否有父进程（如 VS Code 集成终端、计划任务）重新注入。若第 1 步显示 `<null>` 但日志仍报 `''`，说明空串来自脚本启动的更上游包装器，需检查调用 `start_production.ps1` 的那条命令。

---

## 6. 修复建议

### 6.1 立即恢复（无需改代码）

1. 新开**管理员** PowerShell 会话（避免继承旧会话的空串）。
2. 执行第 5 节的 `Remove-Item` 与冒烟验证。
3. 按 `restart-video-editor` skill 固定 6 步流程重启，核对 5 项硬指标。
4. 启动后核对日志第 5 行的 `engine=` 回显，并额外用 HTTP 确认 `/api/console/runs` 返回 `ok:true` 而非 503。

### 6.2 代码加固（建议，实施前需评审）

| 位置 | 问题 | 建议 |
|---|---|---|
| `start_production.ps1:604` | 用 `if ($env:VAR)` 判断，空串被静默回退为 `mediacrawler`，产生**假阳性回显** | 改用 `[Environment]::GetEnvironmentVariable(...,'Process')` 取原始值；显式区分 `<null>`（用默认）、`''`/空白（抛错并提示 `Remove-Item Env:...`）、非法值（按白名单 fail-fast），与 `config.py` 口径一致 |
| `start_production.ps1:1371` `finally` | 备份值为 `''` 时会原样还原空串，污染可持续 | `if ($null -eq $old -or $old -eq '')` 时一律删除变量 |
| Phase 0.6 之前 | 配置错误要等到 Phase 0.7 才暴露，浪费 ~60s preflight | 增加一条低成本冒烟：`& $VenvPy -c "import config"`；非零退出码立即中止并打印修复提示 |
| `config.py:94`（可选） | 错误信息已列出可选值，但未提示"变量存在且为空"的修复方式 | 在消息中追加：`环境变量存在但为空时请用 Remove-Item Env:STORYLINE_WEB_TOPIC_ENGINE 清除，切勿设为 $null` |

> 不建议放宽 `config.py` 的白名单校验来"容忍"空串——那会把错误配置静默变成默认引擎，掩盖真实问题。

---

## 7. 无法确定的部分与需要补充的信息

1. **空串的首次写入者无法定位**：PSReadLine 历史（当前用户 `ConsoleHost_history.txt`）只有两条 `./start_production.ps1`，没有设置该变量的记录；通过工具调用（非交互式控制台）执行的命令不会进入该历史。若需精确追责，需要：
   - 截图中的 pwsh 窗口（PID=27648）是否仍存活？若存活，直接查询其进程环境块；
   - 用户提供该窗口从启动到失败前执行的完整命令序列；
   - 是否通过 WorkBuddy / VS Code 任务 / 其他脚本间接启动过。
2. **截图与日志的读数差异**：截图中 PID 读作 `25416`、时间戳 `23:31:52`，日志/PID 文件为 `24516`、`23:31:38~39`。推断为截图分辨率或转录差异，但**若截图确实来自另一个批次**，请补充那次运行的 `logs/start_*.log`（当前 `logs/` 中 23:30:32 之后直接是 23:35:45 的 `stop_*.log`，无第二次 start）。
3. **未能验证的最终状态**：本次分析只读取代码与日志，**没有**执行重启、没有修改环境变量、没有改动代码。修复是否生效需按第 5、6 节实际执行后复验。

---

## 8. 证据清单

| 文件 | 关键位置 | 内容 |
|---|---|---|
| `logs/monitor_20261213_233032.log` | `:49` | 完整异常：`ValueError: STORYLINE_WEB_TOPIC_ENGINE='' 不在白名单 ...` |
| `logs/start_20261213_233032.log` | `:1,5,84-90,94-139` | 注入清单缺该变量、假阳性回显、Phase 0.6/0.7 流程、完整 traceback |
| `logs/monitor_pids_20261213_233032.json` | `web_pid=24516`, `reused=false` | 监控进程身份，排除复用冲突 |
| `config.py` | `:83-99` | 白名单校验与 `raise ValueError` |
| `start_production.ps1` | `:403-439,604,1203,1237,1367-1376` | envBackup 备份/还原、回显逻辑、预热覆盖与清理、finally |
| `.workbuddy` / `runtime/linux_env.py` | `linux_env.py:505` | 排除 skill 与 Linux 路径的空串注入 |
