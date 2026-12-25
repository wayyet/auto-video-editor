# ============================================================
# auto-video-editor 一键启动(生产全栈)—— 唯一完整工作流启动入口
#
# 2026-11-04 单流水线架构收敛(阶段5):OpenStoryline Web 生命周期
# (Phase 0.6/0.7 的 agent_fastapi:app)退役,7860 端口改为承载**只读监控服务**
# monitor_fastapi.py;human 模式参数(STORYLINE_MODE)随 human 模式链删除。
#
# 2026-12-13 第15期:新增 -WarmupProfile(none/smoke/full,默认 none)。
#   none 只跳过"启动时自动执行的预热工作流",不关闭 7860 监控/创建台、
#   PostgreSQL、历史目录、Agent Gate 或正常任务执行能力。
#
# 该脚本封装的 Phase(WarmupProfile 决定 Phase 0/2/3 是否执行):
#   Phase -1  参数校验 / profile 解析 / WhatIf 计划(零副作用)
#   Phase -0  备份+注入生产环境变量(早于所有 Start-Process)
#   Phase 0   仅 smoke/full:准备视频输入 + 生成 initial-state.json(none 跳过)
#   Phase 0.5  Docker Desktop daemon 就绪(所有档位必跑)
#   Phase 0.58 scripts\preflight.ps1(6 步自检,**只跑一次**,所有档位必跑)
#              —— 排在监控服务启动之前:preflight Step 4-6 负责拉起 Postgres
#              容器 + 连通性 + checkpoint schema(2026-11-01 故障教训:数据库
#              必须先于 7860 服务在线)。
#   Phase 0.59 scripts\apply_app_migrations.py 应用层 DB 迁移(所有档位必跑,
#              —— 第15期新增:原来隐含依赖 Phase 2,none 跳过 Phase 2 后必须独立执行)
#   Phase 0.6/0.7 监控服务(monitor_fastapi:app,主 .venv)生命周期 + 就绪检查
#              —— 0.7 含 /console、/api/console/config、历史 schema、Agent 配置
#              (mandatory,-SkipPhase3 不得关闭)
#   Phase 2   仅 smoke/full:run_workflow.py --production --skip-preflight
#              (预热链临时覆盖 engine=bing_html + STORYLINE_LOGIN_HUMAN_GATE=off
#               —— 有头检索、人工登录关卡两处浏览器入口全部关闭,启动零弹窗)
#              none 完全不调用 run_workflow.py,不执行任何 LangGraph 节点
#   Phase 3   仅 smoke/full:预热产物验收(checkpoints / heartbeat / drafts / outputs)
#              none 标记不适用,不拿旧 video-001 产物冒充本轮结果
#
# 关键设计:
#   - 本脚本是**唯一**完整入口(scripts\start_local.ps1 已删除,勿再引用)
#   - Step 1(Docker 服务)需管理员权限;脚本开头自检,非管理员直接退出
#   - Phase 0.6/0.7 只起**一个** uvicorn;7860 已被健康服务占用时,仅当 PID 文件
#     证明归属且配置指纹一致才复用;本项目所有但指纹不一致 → 受控重启;
#     归属不明 → fail-closed exit 23(监控只读,绝不杀未知进程)
#   - 默认 thread-id = video-001;默认源视频来自 jianying-editor skill 演示素材
#     仅 full 档使用;smoke 生成隔离 thread;none 不读写任何预热 thread 产物
#   - 全程 UTF-8,避免中文/符号乱码
#   - 每一步写日志到 logs\start_<时间戳>.log;失败保留现场不退
#   - 工作流关卡行为(2026-11-20 条件挂起后):预热链 QC pass → 关卡① 自动
#     通过,node_05 自动铺 BGM → 关卡② 也无需人工,整链无人干预跑完;预热
#     initial-state 的 required_features 全 False,交付 QA 不当闸门。真实
#     任务的关卡挂起(仅 QC 降级① / BGM 缺失②)仍是预期行为,退出码 0,
#     用 agent_gate status 或 scripts/resume_workflow.py --dry-run 查看挂起关卡
#   - 预热链 web_topic 引擎临时覆盖为 bing_html(2026-11-21 改法B,弹浏览器根因
#     处置):启动期间不触发 MC 登录预检闸门、不弹浏览器;覆盖仅存在于预热子进程
#     环境(监控服务先启动继承不到,创建台真实任务不受影响,仍默认 mediacrawler)
#   - 日志文件**单写者**:子进程输出顺序 Add-Content,禁止 Tee-Object
#   - -WhatIf 严格零副作用:不建目录、不建日志文件、不起进程
#
# 用法(管理员 Windows PowerShell):
#   .\start_production.ps1                                # 默认 none:只起服务,不跑预热
#   .\start_production.ps1 -WarmupProfile smoke            # 隔离 smoke 预热(显式 opt-in)
#   .\start_production.ps1 -WarmupProfile full             # 真实全链预热(显式 opt-in)
#   .\start_production.ps1 -ThreadId video-002             # full 档自定义 thread-id
#   .\start_production.ps1 -PostgresUri postgresql://u:p@host:5432/db
#   .\start_production.ps1 -SkipPhase3                     # 不跑预热产物验收(不影响服务 readiness)
#   .\start_production.ps1 -WhatIf                         # 仅打印计划(零副作用)
# ============================================================

[CmdletBinding()]
param(
    # 启动预热档位(第15期)。none=默认,只起生产服务不跑任何 LangGraph 预热节点;
    # smoke=隔离 thread + Stub 受控连通性验证;full=保留当前真实全链预热。
    [ValidateSet('none', 'smoke', 'full')]
    [string]$WarmupProfile  = 'none',
    [string]$ThreadId       = 'video-001',
    # 默认素材/输入目录改为仓库内 inputs\(2026-11-04 单流水线收敛后不再指向 FireRed-OpenStoryline)
    [string]$SourceVideo    = (Join-Path $PSScriptRoot 'inputs\30s.mp4'),
    [string]$InputsDir      = (Join-Path $PSScriptRoot 'inputs'),
    [string]$InputsFileName = '30s.mp4',
    # Postgres 连接串(唯一真相)。localhost:5432 → 本地托管(起容器 + 对齐角色/库);
    # 其它 host/端口 → 外部模式(不碰本地容器)。
    [string]$PostgresUri    = 'postgresql://postgres:devpass@localhost:5432/video_workflow',
    [switch]$SkipPhase3,
    [switch]$WhatIf
)

$ErrorActionPreference = 'Stop'
$PSNativeCommandUseErrorActionPreference = $true

# UTF-8 控制台(避免中文乱码,与 preflight.ps1 保持一致)
try {
    [Console]::OutputEncoding = [System.Text.Encoding]::UTF8
    [Console]::InputEncoding  = [System.Text.Encoding]::UTF8
    $OutputEncoding           = [System.Text.Encoding]::UTF8
    $PSDefaultParameterValues['*:Encoding'] = 'utf8'
} catch { }

# ---------------------------------------------------------------
# 路径常量
# ---------------------------------------------------------------
$RepoRoot = (Resolve-Path (Join-Path $PSScriptRoot '.')).Path
$LogsDir  = Join-Path $RepoRoot 'logs'
$Timestamp  = Get-Date -Format 'yyyyMMdd_HHmmss'
$LogFile    = Join-Path $LogsDir ("start_${Timestamp}.log")
$Preflight  = Join-Path $RepoRoot 'scripts\preflight.ps1'
$VenvPy     = Join-Path $RepoRoot '.venv\Scripts\python.exe'
$RunScript  = Join-Path $RepoRoot 'scripts\run_workflow.py'
$AppMigrationScript = Join-Path $RepoRoot 'scripts\apply_app_migrations.py'
$ReadinessScript    = Join-Path $RepoRoot 'scripts\check_console_readiness.py'
$VenvActivate = Join-Path $RepoRoot '.venv\Scripts\Activate.ps1'

# 有效预热 thread(第15期 §5.4):
#   none  —— 不使用(不读写任何预热 thread 的 state/checkpoint/产物),仅日志记 ThreadId 供诊断
#   full  —— 用现有 ThreadId 参数(默认 video-001)
#   smoke —— 生成隔离 id smoke-<时间戳>-<随机短标识>,避免覆盖正式产物
# 纯计算,无副作用 —— 必须在 WhatIf 之前完成(WhatIf 只展示,不建目录)。
$EffectiveThreadId = $ThreadId
if ($WarmupProfile -eq 'smoke') {
    $suffix = [guid]::NewGuid().ToString('N').Substring(0, 8)
    $EffectiveThreadId = "smoke-$Timestamp-$suffix"
}
$StateJson  = Join-Path $RepoRoot ("runtime\initial_state_{0}.json" -f $EffectiveThreadId)

# 只读监控服务(Phase 0.6 / 0.7 用;2026-11-04 阶段5 起接管 7860)
# 依赖主 .venv(fastapi/uvicorn 已声明于 requirements.txt + pyproject.toml);
# .venv-openstoryline/ 已随旧聊天运行时退役,本脚本不再引用。
$MonitorScript = Join-Path $RepoRoot 'monitor_fastapi.py'
$MonitorPort   = 7860
# 绑 0.0.0.0:局域网设备可访问 7860 上的所有页面(/、/console、/node-map);
# 本机 127.0.0.1 照常可用。配套防火墙入站规则在「前置自检」之后幂等创建。
$MonitorHost   = '0.0.0.0'
$MonitorLog    = Join-Path $LogsDir ("monitor_${Timestamp}.log")
$MonitorPidFile = Join-Path $LogsDir ("monitor_pids_${Timestamp}.json")

# 派生路径
$InputsFull = Join-Path $InputsDir $InputsFileName

# ---------------------------------------------------------------
# 局域网 IPv4 枚举(打印访问地址用;纯计算,无副作用)
# ---------------------------------------------------------------
function Get-LanIPv4Addresses {
    $ips = @()
    try {
        $ips = Get-NetIPAddress -AddressFamily IPv4 -ErrorAction SilentlyContinue |
            Where-Object { $_.IPAddress -ne '127.0.0.1' -and $_.IPAddress -notlike '169.254.*' } |
            Select-Object -ExpandProperty IPAddress -Unique
    } catch { }
    return @($ips)
}

# ---------------------------------------------------------------
# URI 脱敏 / 分类(纯计算,无副作用 —— 必须在 WhatIf 之前完成)
# ---------------------------------------------------------------
function Get-MaskedUri {
    # 把 URI 里的密码替换成 ***,避免明文进日志
    param([string]$Uri)

    if ([string]::IsNullOrWhiteSpace($Uri)) { return '<空>' }
    try {
        $u = [System.Uri]$Uri
        if (-not $u.IsAbsoluteUri) { return '<无法解析的 URI>' }
        if ([string]::IsNullOrEmpty($u.UserInfo)) { return $Uri }
        $user = $u.UserInfo.Split(':')[0]
        $builder = New-Object System.Text.StringBuilder
        [void]$builder.Append("$($u.Scheme)://$user`:***@")
        [void]$builder.Append($u.Host)
        if ($u.Port -gt 0) { [void]$builder.Append(":$($u.Port)") }
        [void]$builder.Append($u.AbsolutePath)
        return $builder.ToString()
    } catch {
        return '<无法解析的 URI>'
    }
}

function Get-PostgresTarget {
    # 解析 URI,返回 @{ Kind; Host; Port; Database; User }
    # Kind = 'local-managed'(localhost + 5432) | 'external'(其它)
    # 解析失败(非法 URI / 相对 URI) → 返回 $null
    param([string]$Uri)

    $u = $null
    try {
        $u = [System.Uri]$Uri
        if (-not $u.IsAbsoluteUri) { return $null }
        if ($u.Scheme -ne 'postgresql' -and $u.Scheme -ne 'postgres') { return $null }
        $null = $u.Port
    } catch {
        return $null
    }

    $port = $u.Port
    if ($port -le 0) { $port = 5432 }
    $info = @{
        Kind     = 'external'
        Host     = $u.Host
        Port     = $port
        Database = $u.AbsolutePath.TrimStart('/')
        User     = ($u.UserInfo.Split(':')[0])
    }
    if ([string]::IsNullOrWhiteSpace($info['Database'])) { return $null }
    if ([string]::IsNullOrWhiteSpace($info['User']))     { return $null }

    $localHosts = @('localhost', '127.0.0.1', '::1', '[::1]')
    if ($localHosts -contains $u.Host -and $port -eq 5432) {
        $info['Kind'] = 'local-managed'
    }
    return $info
}

$target = Get-PostgresTarget $PostgresUri
if ($null -eq $target) {
    Write-Host "✗ -PostgresUri 非法:$(Get-MaskedUri $PostgresUri)" -ForegroundColor Red
    Write-Host '  期望格式:postgresql://<user>:<password>@<host>:<port>/<database>' -ForegroundColor Yellow
    exit 19
}
$maskedUri = Get-MaskedUri $PostgresUri

# ---------------------------------------------------------------
# Web 健康探测(纯读,无副作用)
# ---------------------------------------------------------------
function Test-WebHealthy {
    # GET <url>,200 即健康
    param([string]$Url, [int]$TimeoutSec = 3)
    try {
        $r = Invoke-WebRequest -Uri $Url -TimeoutSec $TimeoutSec -UseBasicParsing -ErrorAction Stop
        return ($r.StatusCode -eq 200)
    } catch {
        return $false
    }
}

function Test-PortOpen {
    # 端口是否在听
    param([int]$Port)
    $prev = $ErrorActionPreference
    $ErrorActionPreference = 'SilentlyContinue'
    $open = (Test-NetConnection -ComputerName '127.0.0.1' -Port $Port -InformationLevel Quiet -WarningAction SilentlyContinue) -eq $true
    $ErrorActionPreference = $prev
    return $open
}

function Test-TcpPortOpen {
    # 快速 TCP 探测(TcpClient 异步连接 + 显式超时)。
    # 比 Test-NetConnection 快;SYN 被丢弃(防火墙/代理)时也能在超时内返回 $false。
    param([string]$Hostname, [int]$Port, [int]$TimeoutMs = 1500)
    $client = New-Object System.Net.Sockets.TcpClient
    try {
        $task = $client.ConnectAsync($Hostname, $Port)
        if ($task.Wait($TimeoutMs) -and $client.Connected) { return $true }
        return $false
    } catch {
        return $false
    } finally {
        $client.Dispose()
    }
}

function Get-WebConfigFingerprint {
    # C-T2(执行设计 §6.6.C 第一阶段):本次启动期望的服务配置指纹。
    # sha256("<PostgresUri>|<LlmBackend>|<MonitorHost>|<GateConfig>") 前 16 位十六进制。
    # 创建台 legacy 后端与链路 B 操作员/模型/预算配置随本脚本注入监控服务进程环境，
    # 必须与 Postgres DSN 一并纳入指纹 —— 否则改了后端仍被「指纹一致→复用」
    # 误放行,旧进程带着缺失/过期的后端配置继续跑。
    # 绑定地址(MonitorHost,2026-11-07 起绑 0.0.0.0)同样纳入:否则从旧版
    # 127.0.0.1 绑定升级时,旧进程会被「指纹一致→复用」误放行,局域网永远
    # 访问不到(绑定地址改了但服务从不重启)。
    # 单向哈希 —— 不泄密码;只用于比对「上次启动服务的配置」与「这次想用的配置」
    # 是否一致,解决「HTTP 200 健康证明不了配置正确」的复用误判(§4.2 P0)。
    param([string]$Uri, [string]$LlmBackend, [string]$BindHost = '0.0.0.0', [string]$GateConfig = '')

    $sha = [System.Security.Cryptography.SHA256]::Create()
    try {
        $bytes = [System.Text.Encoding]::UTF8.GetBytes("$Uri|$LlmBackend|$BindHost|$GateConfig")
        return ([System.BitConverter]::ToString($sha.ComputeHash($bytes)) -replace '-', '').ToLower().Substring(0, 16)
    } finally {
        $sha.Dispose()
    }
}

function Find-OwningWebRecord {
    # C-T2:在本仓库 logs\ 的历史 PID 文件里,找「仍存活的、由本项目启动的
    # 监控服务」的最新一条记录。归属口径:reused=false 且 monitor_pid>0 且该
    # PID 仍存活 —— reused=true 的记录本来就不记 PID(复用没有进程所有权),
    # 不能作归属证据。找不到归属记录返回 $null(调用方按未知进程 fail-closed)。
    $candidates = Get-ChildItem -Path $LogsDir -Filter 'monitor_pids_*.json' -ErrorAction SilentlyContinue |
        Where-Object { $_.FullName -ne $MonitorPidFile } |
        Sort-Object LastWriteTime -Descending
    foreach ($f in $candidates) {
        try {
            $prev = Get-Content -Path $f.FullName -Raw -ErrorAction SilentlyContinue | ConvertFrom-Json -ErrorAction SilentlyContinue
        } catch { continue }
        if ($null -eq $prev -or $prev.reused -eq $true) { continue }
        $pidVal = $prev.web_pid
        if ($null -eq $pidVal -or [int]$pidVal -le 0) { continue }
        if ($null -eq (Get-Process -Id $pidVal -ErrorAction SilentlyContinue)) { continue }
        # PID 复用防御:进程活着 ≠ 还是当初那个监控服务。命令行里没有
        # monitor_fastapi 的(PID 已被其它进程复用)不算归属证据 ——
        # 宁可 fail-closed 也不误杀。
        try {
            $proc = Get-CimInstance Win32_Process -Filter "ProcessId=$pidVal" -ErrorAction SilentlyContinue
            if ($null -ne $proc -and $proc.CommandLine -and $proc.CommandLine -notmatch 'monitor_fastapi') { continue }
        } catch { }   # 命令行查不到(权限等)→ 维持 PID 文件归属口径
        return @{
            web_pid            = [int]$pidVal
            web_cmd_pid        = $prev.web_cmd_pid
            config_fingerprint = $prev.config_fingerprint
            source_file        = Split-Path $f.FullName -Leaf
        }
    }
    return $null
}

# ---------------------------------------------------------------
# WhatIf:仅打印计划,**零副作用**
#   必须在"建 logs/ 目录 / 建日志文件 / banner / 生成 initial_state JSON"之前。
# ---------------------------------------------------------------
if ($WhatIf) {
    Write-Host '[WhatIf] 不会执行任何修改,以下为计划:' -ForegroundColor Yellow
    Write-Host ''
    Write-Host "  WarmupProfile : $WarmupProfile$(if ($WarmupProfile -eq 'none') { ' (default)' })" -ForegroundColor Cyan
    Write-Host "  WarmupThread  : $(if ($WarmupProfile -eq 'none') { '<none> —— 不读写任何预热 thread 产物' } else { $EffectiveThreadId })" -ForegroundColor Cyan
    Write-Host "  ThreadId      : $ThreadId" -ForegroundColor DarkCyan
    Write-Host "  Postgres URI  : $maskedUri" -ForegroundColor Cyan
    Write-Host "  URI 分类      : $(if ($target.Kind -eq 'local-managed') { '本地托管(起 edb-postgres16 容器 + 对齐角色/库)' } else { "外部(host=$($target.Host):$($target.Port),不碰本地容器)" })" -ForegroundColor Cyan
    Write-Host ''
    if ($WarmupProfile -eq 'none') {
        Write-Host '  Phase 0   : SKIP —— none 不准备演示素材、不生成 initial state' -ForegroundColor Yellow
    } elseif ($WarmupProfile -eq 'smoke') {
        Write-Host "  Phase 0   : RUN  —— 准备演示素材 + 生成隔离 initial state($EffectiveThreadId);启动前检查 outputs/$EffectiveThreadId 不存在(存在即停止,不覆盖)" -ForegroundColor Cyan
    } else {
        Write-Host "  Phase 0   : RUN  —— 复制视频 + 生成 initial_state JSON($EffectiveThreadId);outputs/$EffectiveThreadId 可能已有正式产物,注意覆盖风险" -ForegroundColor Cyan
    }
    Write-Host '  Phase 0.5 : RUN  —— 确保 Docker Desktop daemon 在线(只服务 Postgres)' -ForegroundColor Cyan
    Write-Host "  Phase 0.58: RUN  —— $Preflight(完整预检,先拉起 Postgres 再起监控服务;**本次运行只执行一次**)" -ForegroundColor Cyan
    Write-Host "  Phase 0.59: RUN  —— $AppMigrationScript(应用层 DB 迁移,所有档位必跑;失败 exit 28,不启动 monitor)" -ForegroundColor Cyan
    Write-Host "  Phase 0.6/0.7: RUN  —— 监控服务 monitor_fastapi(:$MonitorPort,主 .venv)生命周期 + 服务 readiness(/、/console、/api/console/config、history schema、Agent 配置;失败 exit 29)" -ForegroundColor Cyan
    Write-Host "              写 PID 文件:$MonitorPidFile" -ForegroundColor Cyan
    if ($WarmupProfile -eq 'none') {
        Write-Host '  Phase 2   : SKIP —— none 不调用 run_workflow.py,不执行任何 LangGraph 预热节点,不触发 LLM' -ForegroundColor Yellow
        Write-Host '              预热专用变量(engine=bing_html / login_gate=off / CONSOLE_ALLOW_STUB)完全不设置' -ForegroundColor DarkCyan
        Write-Host '  Phase 3   : N/A  —— none 没有预热 run,不查询旧 checkpoint/heartbeat/drafts 冒充本轮结果' -ForegroundColor Yellow
    } elseif ($WarmupProfile -eq 'smoke') {
        Write-Host "  Phase 2   : RUN  —— $VenvPy $RunScript --production --skip-preflight --thread-id $EffectiveThreadId --initial-state-json $StateJson --llm-backend stub" -ForegroundColor Cyan
        Write-Host '              仅子进程设置 CONSOLE_ALLOW_STUB=1 / STORYLINE_ENABLE_WEB_TOPIC_EN=0 / ASSEMBLY_QC_GATE_ENABLED=0 / engine=bing_html / login_gate=off;结束后恢复' -ForegroundColor DarkCyan
        if ($SkipPhase3) {
            Write-Host '  Phase 3   : SKIP —— -SkipPhase3(仅跳过隔离 smoke 产物审计,不影响服务 readiness)' -ForegroundColor Cyan
        } else {
            Write-Host "  Phase 3   : RUN  —— 审计隔离 smoke thread $EffectiveThreadId 的 checkpoint/heartbeat/outputs/drafts" -ForegroundColor Cyan
        }
    } else {
        Write-Host "  Phase 2   : RUN  —— $VenvPy $RunScript --production --skip-preflight --thread-id $EffectiveThreadId --initial-state-json $StateJson --llm-backend <mcode-cli>" -ForegroundColor Cyan
        Write-Host '              预热链 web_topic 引擎临时覆盖 bing_html + login_gate=off —— 不触MC/不弹浏览器;真实任务仍 mediacrawler' -ForegroundColor DarkCyan
        if ($SkipPhase3) {
            Write-Host '  Phase 3   : SKIP —— -SkipPhase3(仅跳过预热产物审计,不影响服务 readiness)' -ForegroundColor Cyan
        } else {
            Write-Host "  Phase 3   : RUN  —— checkpoints SQL(带 $EffectiveThreadId)+ heartbeat + outputs/drafts 列目录" -ForegroundColor Cyan
        }
    }
    exit 0
}

# ---------------------------------------------------------------
# 从这里开始才允许有副作用
# ---------------------------------------------------------------
if (-not (Test-Path $LogsDir)) {
    New-Item -ItemType Directory -Force -Path $LogsDir | Out-Null
}

# ---------------------------------------------------------------
# 日志函数:同时写控制台 + 日志文件
#   日志文件**单写者**:子进程输出也走 Add-Content 顺序写,
#   禁止 Tee-Object(会与 Add-Content 抢同一文件句柄 → Windows 文件锁 → 脚本崩)。
# ---------------------------------------------------------------
function Write-Phase {
    param([string]$Text, [string]$Color = 'Cyan')
    $line = "[$(Get-Date -Format 'HH:mm:ss')] $Text"
    Write-Host $line -ForegroundColor $Color
    Add-Content -Path $LogFile -Value $line -Encoding UTF8 -ErrorAction SilentlyContinue
}

function Write-PhaseOk   { param([string]$Text) Write-Phase "✓ $Text" 'Green' }
function Write-PhaseWarn { param([string]$Text) Write-Phase "! $Text" 'Yellow' }
function Write-PhaseErr  { param([string]$Text) Write-Phase "✗ $Text" 'Red' }

# 子进程输出:顺序转发到控制台 + 日志文件(单写者,不与 Tee-Object 并发)
function Write-SubProcessOutput {
    param([object[]]$Lines, [string]$Prefix = '  ')
    if ($null -eq $Lines) { return }
    foreach ($l in $Lines) {
        $t = "$l"
        Write-Host "$Prefix$t" -ForegroundColor DarkGray
        Add-Content -Path $LogFile -Value "$Prefix$t" -Encoding UTF8 -ErrorAction SilentlyContinue
    }
}

# ---------------------------------------------------------------
# 环境变量注入 + 还原
#   POSTGRES_URI / THREAD_ID 由本脚本显式注入给子进程,
#   不受调用方 shell 残留污染;脚本结束(finally)时还原原值。
#   (STORYLINE_MODE 已随 human 模式链删除,阶段5 起不再注入。)
#   ⚠️ 注入必须发生在任何 Start-Process 之前(含 Phase 0.5 的 Docker Desktop
#   与 Phase 0.6 的 Uvicorn):子进程只在创建瞬间复制父进程的环境快照,
#   父进程之后补设的变量不会到达已运行的子进程 —— 2026-10-31 worker
#   "no password supplied" 故障的 P0 根因,就是注入被放在 Phase 0.7 之后,
#   先起的 Uvicorn → MCode → MCP → Worker 整条进程链都拿不到本次
#   POSTGRES_URI。
# ---------------------------------------------------------------
$envBackup = @{}

# ---------------------------------------------------------------
# 第15期修复(R-05):主 try 从这里开始,覆盖 envBackup 快照、环境注入、
# 配置预检与全部 Phase —— 此后任何 throw/exit 都会经过脚本末尾的 finally
# 还原调用方环境变量。旧结构 try 起点在 banner 之后,注入段若出错则不恢复。
# ---------------------------------------------------------------
try {

foreach ($name in @(
    'POSTGRES_URI',
    'AGENT_GATE_POSTGRES_URI',   # agent_gate 测试隔离变量,优先级高于 POSTGRES_URI;生产启动前备份并清除,防遗留值覆盖生产 DSN
    'APP_ENV',                   # 统一环境标识(B-T4);本脚本钉 production,resolver 据此拒绝测试库变量
    'AGENT_GATE_CKPT_BACKEND',   # agent_gate checkpoint 后端;本脚本钉 postgres(显式声明,防残留非法值)
    'CONSOLE_LLM_BACKEND',       # legacy A / B 默认操作员映射;未设时下方默认钉 mcode-cli
    'CONSOLE_OUTPUTS_ROOT',      # 第十一期历史目录权威根:生产钉为仓库内 outputs(用户 2026-12-06 确认),显式注入避免隐式默认漂移
    'CONSOLE_AGENT_GATE_AGENT',  # 创建台链路 B 操作员(claude/mcode/qoder)
    'CONSOLE_AGENT_GATE_MODEL',
    'CONSOLE_AGENT_GATE_GRAPH_FACTORY',
    'CONSOLE_AGENT_GATE_MCODE_CONFIG',
    'CONSOLE_AGENT_GATE_REQUIRE_MCODE_LOCK',
    'CONSOLE_AGENT_GATE_PERMISSION',
    'CONSOLE_AGENT_GATE_BATCH',
    'CONSOLE_AGENT_GATE_MAX_SESSIONS',
    'CONSOLE_AGENT_GATE_MAX_WALL_S',
    'CONSOLE_AGENT_GATE_SESSION_TIMEOUT_S',
    'CONSOLE_AGENT_GATE_CANCEL_GRACE_SEC',
    'CONSOLE_AGENT_GATE_LOG_TAIL_BYTES',
    'TTS_BACKEND',               # 中文配音后端门禁(2026-11-09 阶段2:production + 非真实后端时 node_generate_voiceover fail-closed);2026-11-14 起默认钉 jianying(剪映朗读音色 SAMI),firered 可显式回滚
    'STORYLINE_TTS_PROVIDER',    # storyline tts_ref.yaml 供应商名(必须与 yaml 块名一致,否则 generate_voiceover 把 provider 折叠成 stub → QA 误判 degraded);未设时下方默认钉 jianying
    'CONSOLE_ALLOW_STUB',        # stub 后端放行开关(仅开发/测试);备份/还原,生产不注入
    'STORYLINE_MODE',            # legacy:human 模式已删;仍备份+清除,防调用方残留值触发 config import 期 fail-fast
    'THREAD_ID',
    'PYTHONUNBUFFERED',
    'PYTHONIOENCODING',
    'PYTHONUTF8',                # §6.6 中文路径标准处置:UTF-8 模式,subprocess text=True 按 UTF-8 解码(2026-11-06 ffprobe 空输出根因)
    'AUTO_VIDEO_EDITOR_PREFLIGHT_SKIP_POSTGRES_START',
    'STORYLINE_WEB_TOPIC_ENGINE',# 预热期临时切 bing_html(仅预热子进程,Phase 2 设/删);备份+还原防污染调用方会话
    'STORYLINE_LOGIN_HUMAN_GATE',# 第14期人工登录关卡模式(required/auto_on_fail/off);预热期临时 off(仅预热子进程),防启动即弹浏览器;备份+还原
    'STORYLINE_WEB_TOPIC_MC_FALLBACK_PLATFORMS', # 第19期:唯一解析点统一默认 dy(与 config.py 一致);显式配置才扩展/关闭
    'STORYLINE_ENABLE_WEB_TOPIC_EN', # 英文检索开关(空串在下方规范化→1;smoke 档临时关闭仅预热子进程;备份+还原防污染)
    'ASSEMBLY_QC_GATE_ENABLED',      # Assembly QC 开关(空串在下方规范化→1;smoke 档临时关闭仅预热子进程;备份+还原防污染)
    'AVE_WEB_TOPIC_FALLBACK_SOURCE', # 第19期:平台回退链来源标签(供 run artifact/启动日志同源回显)
    'AVE_RUNTIME_BUILD_FINGERPRINT', # 第19期:配置+代码统一构建指纹(启动日志/PID/环境/run artifact 同值)
    'AVE_GIT_SHA',                   # 第19期:代码版本指纹(Git SHA)
    'AVE_GIT_DIRTY',                 # 第19期:工作区 dirty 状态
    'AVE_CODE_FINGERPRINT'           # 第19期:关键模块文件 hash 清单
)) {
    $envBackup[$name] = [Environment]::GetEnvironmentVariable($name, 'Process')
}

# ---------------------------------------------------------------
# 第15期修复(R-01/R-02):STORYLINE_WEB_TOPIC_ENGINE 唯一解析点。
#   2026-12-13 事故根因:调用方进程环境存在空串,config.py 导入期白名单
#   校验 fail-closed(ValueError),monitor 尚未完成 ASGI 加载即退出。
#   旧代码用 truthy 判断(`if ($env:...)`)做回显回退,空串被当 false,
#   形成日志正常、子进程配置错误的假象。
#   解析规则(与 config.py 默认值一致,不削弱白名单):
#     未设置            → mediacrawler(source=default-unset)
#     空串 / 纯空白     → mediacrawler(source=default-empty-normalized,告警)
#     合法非空值        → trim 后保留(source=process-environment)
#     非空非法值        → 不静默回退,交给下方 Python config 导入预检 fail-closed
#   必须在 $envBackup 快照之后、任何子进程创建之前执行。
# ---------------------------------------------------------------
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
    Write-PhaseWarn 'STORYLINE_WEB_TOPIC_ENGINE 原值为空/纯空白;启动子进程时规范化为项目默认值 mediacrawler。调用方环境将在脚本退出时恢复。'
} else {
    $ResolvedStorylineWebTopicEngine = $rawStorylineWebTopicEngine.Trim()
    $StorylineWebTopicEngineSource = 'process-environment'
}

# 显式注入有效值:之后创建的 cmd.exe / Python / Uvicorn / Worker 继承同一个
# 非空配置值;调用方原值(含空串)由 finally 精确恢复,不做永久删除。
$env:STORYLINE_WEB_TOPIC_ENGINE = $ResolvedStorylineWebTopicEngine
Write-Phase ("STORYLINE_WEB_TOPIC_ENGINE: {0} (source={1})" -f $ResolvedStorylineWebTopicEngine, $StorylineWebTopicEngineSource)

# ---------------------------------------------------------------
# 第19期修复:STORYLINE_WEB_TOPIC_MC_FALLBACK_PLATFORMS 唯一解析点。
#   事故根因:config.py 默认仅 dy,而本脚本旧默认 dy,ks,bili 且用
#   `$null -eq` 就地赋默认值;调用方继承环境后,直接启动与生产脚本获得不同
#   回退链,且启动日志无法区分来源。第19期按分阶段准入统一默认 = dy。
#   解析规则(与 config.py 默认值一致,不削弱显式配置语义):
#     未设置            → dy(source=default-unset)
#     空串 / 纯空白     → ''(source=explicit-empty-disabled,醒目告警)
#                         显式空串是合法「关闭平台回退」,不得静默改成默认值
#     合法非空值        → trim 后保留(source=process-environment)
#   必须在 $envBackup 快照之后、任何子进程创建之前执行。
# ---------------------------------------------------------------
$rawStorylineWebTopicMcFallback = [Environment]::GetEnvironmentVariable(
    'STORYLINE_WEB_TOPIC_MC_FALLBACK_PLATFORMS',
    [EnvironmentVariableTarget]::Process
)

if ($null -eq $rawStorylineWebTopicMcFallback) {
    $ResolvedStorylineWebTopicMcFallback = 'dy'
    $StorylineWebTopicMcFallbackSource = 'default-unset'
} elseif ([string]::IsNullOrWhiteSpace($rawStorylineWebTopicMcFallback)) {
    $ResolvedStorylineWebTopicMcFallback = ''
    $StorylineWebTopicMcFallbackSource = 'explicit-empty-disabled'
    Write-PhaseWarn 'FALLBACK_CHAIN_DISABLED_EXPLICITLY: STORYLINE_WEB_TOPIC_MC_FALLBACK_PLATFORMS 原值为空/纯空白(兼容旧部署),平台回退已显式关闭(平台链仅主平台,检索失败直接回退 Bing)。推荐改用 none 明确表达关闭。调用方环境将在脚本退出时恢复。'
} elseif ($rawStorylineWebTopicMcFallback.Trim().ToLowerInvariant() -eq 'none') {
    $ResolvedStorylineWebTopicMcFallback = ''
    $StorylineWebTopicMcFallbackSource = 'explicit-none-disabled'
    Write-PhaseWarn 'FALLBACK_CHAIN_DISABLED_EXPLICITLY: STORYLINE_WEB_TOPIC_MC_FALLBACK_PLATFORMS=none,平台回退已显式关闭(平台链仅主平台,检索失败直接回退 Bing)。调用方环境将在脚本退出时恢复。'
} else {
    $ResolvedStorylineWebTopicMcFallback = $rawStorylineWebTopicMcFallback.Trim()
    $StorylineWebTopicMcFallbackSource = 'process-environment'
}

$env:STORYLINE_WEB_TOPIC_MC_FALLBACK_PLATFORMS = $ResolvedStorylineWebTopicMcFallback
$env:AVE_WEB_TOPIC_FALLBACK_SOURCE = $StorylineWebTopicMcFallbackSource
Write-Phase ("STORYLINE_WEB_TOPIC_MC_FALLBACK_PLATFORMS: {0} (source={1})" -f $ResolvedStorylineWebTopicMcFallback, $StorylineWebTopicMcFallbackSource)

# ---------------------------------------------------------------
# 2026-12-22 修复:STORYLINE_LOGIN_HUMAN_GATE 唯一解析点。
#   00:54 事故根因:调用方进程环境存在空串,config.py 导入期模式校验
#   fail-closed(ValueError),Python config 预检失败(exit 31),monitor
#   尚未创建即被阻断。本脚本此前只规范化了 STORYLINE_WEB_TOPIC_ENGINE,
#   但指纹/注释已按「未设/空白 = required」口径处理,实际注入值却仍是空串。
#   解析规则(与引擎一致,不削弱 config.py 白名单):
#     未设置            → required(source=default-unset)
#     空串 / 纯空白     → required(source=default-empty-normalized,告警)
#     合法非空值        → trim 后保留(source=process-environment)
#     非空非法值        → 不静默回退,交给下方 Python config 导入预检 fail-closed
#   必须在 $envBackup 快照之后、任何子进程创建之前执行。
# ---------------------------------------------------------------
$rawStorylineLoginHumanGate = [Environment]::GetEnvironmentVariable(
    'STORYLINE_LOGIN_HUMAN_GATE',
    [EnvironmentVariableTarget]::Process
)

if ($null -eq $rawStorylineLoginHumanGate) {
    $ResolvedStorylineLoginHumanGate = 'required'
    $StorylineLoginHumanGateSource = 'default-unset'
} elseif ([string]::IsNullOrWhiteSpace($rawStorylineLoginHumanGate)) {
    $ResolvedStorylineLoginHumanGate = 'required'
    $StorylineLoginHumanGateSource = 'default-empty-normalized'
    Write-PhaseWarn 'STORYLINE_LOGIN_HUMAN_GATE 原值为空/纯空白;启动子进程时规范化为项目默认值 required。调用方环境将在脚本退出时恢复。'
} else {
    $ResolvedStorylineLoginHumanGate = $rawStorylineLoginHumanGate.Trim()
    $StorylineLoginHumanGateSource = 'process-environment'
}

# 显式注入有效值:预检、monitor 及其派生 worker 继承同一个非空模式值;
# 调用方原值(含空串)由 finally 精确恢复,不做永久删除。
$env:STORYLINE_LOGIN_HUMAN_GATE = $ResolvedStorylineLoginHumanGate
Write-Phase ("STORYLINE_LOGIN_HUMAN_GATE: {0} (source={1})" -f $ResolvedStorylineLoginHumanGate, $StorylineLoginHumanGateSource)

# ---------------------------------------------------------------
# 2026-12-22 修复:布尔开关空串规范化(STORYLINE_ENABLE_WEB_TOPIC_EN / ASSEMBLY_QC_GATE_ENABLED)。
#   本次事故(console-a3a93eaa3ede):调用方进程环境带空串,config.py 对这两个
#   开关只按 in ('1','true','yes') 判定,空串被静默解析为 False → 英文线每轮
#   写完 skipped、Assembly QC 通道关闭;而脚本此前只规范化了 engine 与 login_gate,
#   这两个变量被原样传给 monitor 及其派生 worker。
#   解析规则(与 config.py 默认 true 一致):
#     未设置            → 1(source=default-unset)
#     空串 / 纯空白     → 1(source=default-empty-normalized,告警)
#     非空值            → trim 后保留(source=process-environment;显式 0/false 仍生效)
#   必须在 $envBackup 快照之后、任何子进程创建之前执行。
# ---------------------------------------------------------------
$rawStorylineEnableWebTopicEn = [Environment]::GetEnvironmentVariable(
    'STORYLINE_ENABLE_WEB_TOPIC_EN',
    [EnvironmentVariableTarget]::Process
)

if ($null -eq $rawStorylineEnableWebTopicEn) {
    $ResolvedStorylineEnableWebTopicEn = '1'
    $StorylineEnableWebTopicEnSource = 'default-unset'
} elseif ([string]::IsNullOrWhiteSpace($rawStorylineEnableWebTopicEn)) {
    $ResolvedStorylineEnableWebTopicEn = '1'
    $StorylineEnableWebTopicEnSource = 'default-empty-normalized'
    Write-PhaseWarn 'STORYLINE_ENABLE_WEB_TOPIC_EN 原值为空/纯空白;启动子进程时规范化为项目默认值 1(true)。调用方环境将在脚本退出时恢复。'
} else {
    $ResolvedStorylineEnableWebTopicEn = $rawStorylineEnableWebTopicEn.Trim()
    $StorylineEnableWebTopicEnSource = 'process-environment'
}

$env:STORYLINE_ENABLE_WEB_TOPIC_EN = $ResolvedStorylineEnableWebTopicEn
Write-Phase ("STORYLINE_ENABLE_WEB_TOPIC_EN: {0} (source={1})" -f $ResolvedStorylineEnableWebTopicEn, $StorylineEnableWebTopicEnSource)

$rawAssemblyQcGateEnabled = [Environment]::GetEnvironmentVariable(
    'ASSEMBLY_QC_GATE_ENABLED',
    [EnvironmentVariableTarget]::Process
)

if ($null -eq $rawAssemblyQcGateEnabled) {
    $ResolvedAssemblyQcGateEnabled = '1'
    $AssemblyQcGateEnabledSource = 'default-unset'
} elseif ([string]::IsNullOrWhiteSpace($rawAssemblyQcGateEnabled)) {
    $ResolvedAssemblyQcGateEnabled = '1'
    $AssemblyQcGateEnabledSource = 'default-empty-normalized'
    Write-PhaseWarn 'ASSEMBLY_QC_GATE_ENABLED 原值为空/纯空白;启动子进程时规范化为项目默认值 1(true)。调用方环境将在脚本退出时恢复。'
} else {
    $ResolvedAssemblyQcGateEnabled = $rawAssemblyQcGateEnabled.Trim()
    $AssemblyQcGateEnabledSource = 'process-environment'
}

$env:ASSEMBLY_QC_GATE_ENABLED = $ResolvedAssemblyQcGateEnabled
Write-Phase ("ASSEMBLY_QC_GATE_ENABLED: {0} (source={1})" -f $ResolvedAssemblyQcGateEnabled, $AssemblyQcGateEnabledSource)

# 统一注入(早于所有子进程创建):监控服务 → run_workflow 整条进程链
# 都从这里继承本次启动的 DSN。
$env:POSTGRES_URI  = $PostgresUri
Remove-Item Env:AGENT_GATE_POSTGRES_URI -ErrorAction SilentlyContinue
# B-T4/C-T1:生产标记。统一解析层(db.postgres_config)在 APP_ENV=production
# 且存在 AGENT_GATE_POSTGRES_URI 时会直接抛配置错误 —— 上一行已清除该变量,
# 这里钉上标记做双保险:万一后续链路再混入测试库变量,Worker 连接前就 fail-fast。
$env:APP_ENV = 'production'
# C-T1:钉住 checkpoint 后端为 postgres(显式声明,防残留的空值/非法值)。
$env:AGENT_GATE_CKPT_BACKEND = 'postgres'
# 第十一期历史目录权威根(用户 2026-12-06 确认:任务文件就在本仓库 outputs,不搬仓库外):
# 显式钉为 $RepoRoot\outputs,与 config.py 默认及导入批次 1/2/3 的 console_primary
# fingerprint 完全一致。调用方残留的外部路径会覆盖 config 默认导致历史文件错位,
# 故生产启动时无条件钉死,结束时由 finally(envBackup)还原。动态推导随仓库搬迁自动跟随。
$env:CONSOLE_OUTPUTS_ROOT = Join-Path $RepoRoot 'outputs'

# 创建台新运行固定走链路 B。CONSOLE_LLM_BACKEND 仅保留 legacy A 与默认操作员映射；
# 显式 CONSOLE_AGENT_GATE_AGENT 优先，否则按 *-cli 映射到 claude/mcode/qoder。
if (-not $env:CONSOLE_LLM_BACKEND) { $env:CONSOLE_LLM_BACKEND = 'mcode-cli' }
if (-not $env:CONSOLE_AGENT_GATE_AGENT) {
    $gateAgentMap = @{ 'claude-cli' = 'claude'; 'mcode-cli' = 'mcode'; 'qoder-cli' = 'qoder' }
    if ($gateAgentMap.ContainsKey($env:CONSOLE_LLM_BACKEND)) {
        $env:CONSOLE_AGENT_GATE_AGENT = $gateAgentMap[$env:CONSOLE_LLM_BACKEND]
    }
}
# 第十三期 Phase 1:mcode 操作员必须使用加锁配置,否则 _validate_launcher 直接 503
# (console-cf2d5d005d6a 卡在 prepared 的直接原因)。默认指向用户目录里由
# `python -m agent_gate mcode-lock --base ... --out ...` 生成的 config.locked.yaml
# —— 含 base 配置的 API key,绝不入库。调用方显式指定则尊重;文件不存在时保持
# 空值,由启动预检 fail-closed 给出明确配置错误,不静音降级。
if (-not $env:CONSOLE_AGENT_GATE_MCODE_CONFIG) {
    $defaultMcodeLock = Join-Path $env:USERPROFILE '.minimax\config.locked.yaml'
    if (Test-Path -LiteralPath $defaultMcodeLock -PathType Leaf) {
        $env:CONSOLE_AGENT_GATE_MCODE_CONFIG = $defaultMcodeLock
    }
}
# 中文配音后端门禁(2026-11-09 阶段2,效果缺失修复计划):生产下静音 Stub 不得
# 冒充配音 —— node_generate_voiceover 在 APP_ENV=production 且 TTS_BACKEND
# ∉ {firered, jianying} 时 fail-closed 拒绝合成。2026-11-14 起缺省钉 jianying
# (剪映朗读音色,字节 SAMI 云端,无需本地服务;FireRed :8010 本机从未部署,
# console-50cd4c6af941 交付阻断根因);firered 保留可显式回滚。调用方显式设过
# 则尊重其值(生产显式给非真实后端会被门禁拒绝,属配置错误)。
if (-not $env:TTS_BACKEND) { $env:TTS_BACKEND = 'jianying' }
# storyline tts_ref.yaml 供应商名:必须与 yaml 里的 jianying 块名一致 ——
# generate_voiceover 按 provider_name 取 params_schema 让 LLM 推断音色,
# 取不到块名时 provider 折叠成 "stub",QA 会把配音误判 degraded。
if (-not $env:STORYLINE_TTS_PROVIDER) { $env:STORYLINE_TTS_PROVIDER = 'jianying' }
# MC 平台回退链(第19期):已在唯一解析点(见上方 STORYLINE_WEB_TOPIC_MC_FALLBACK_PLATFORMS)
# 统一默认值为 dy(与 config.py 一致,分阶段准入)并注入子进程;显式空串保留为
# 「关闭平台回退」合法操作,不再在此就地覆盖。

# STORYLINE_MODE 显式清除(human 模式已删;防调用方残留值让 config import 即报错)
Remove-Item Env:STORYLINE_MODE -ErrorAction SilentlyContinue
$env:THREAD_ID      = $ThreadId
# Windows 下 python stdout 默认 GBK,PowerShell 按 UTF-8 解码 → 中文乱码。
# 显式钉 UTF-8,让 Phase 2/Phase 3 的 Python 子进程输出在控制台和日志里都可读。
$env:PYTHONIOENCODING = 'utf-8'
# §6.6 中文路径乱码标准处置:UTF-8 模式。仓库路径含中文(…\开发代码\…),
# ffprobe/fc-list 等子进程会把含中文的路径原样打进 stdout(UTF-8);不开
# PYTHONUTF8 时 text=True 按 GBK 解码 → 读线程 UnicodeDecodeError → stdout
# 变 None → 探针拿不到媒体信息(2026-11-06 assembly 空时间线根因)。
# 与 agent_gate runner/cli_client 给 worker 注入的 PYTHONUTF8=1 保持一致。
$env:PYTHONUTF8 = '1'
# 强制 Python 不缓冲(便于 Web 日志实时落盘)
$env:PYTHONUNBUFFERED = '1'
# 外部 URI 模式:Python 侧预检也不该去起本地容器
if ($target.Kind -ne 'local-managed') {
    $env:AUTO_VIDEO_EDITOR_PREFLIGHT_SKIP_POSTGRES_START = '1'
    Write-Phase "  AUTO_VIDEO_EDITOR_PREFLIGHT_SKIP_POSTGRES_START=1(外部 Postgres 模式)"
}
Write-Phase ("注入环境变量(所有子进程启动之前;脚本结束时还原): POSTGRES_URI = {0}, APP_ENV = {1}, AGENT_GATE_CKPT_BACKEND = {2}, CONSOLE_LLM_BACKEND = {3}, TTS_BACKEND = {4}, STORYLINE_TTS_PROVIDER = {8}, THREAD_ID = {5}, PYTHONIOENCODING = {6}, PYTHONUTF8 = {7}, CONSOLE_OUTPUTS_ROOT = {9}(STORYLINE_MODE 已清除:human 模式已删)" -f $maskedUri, $env:APP_ENV, $env:AGENT_GATE_CKPT_BACKEND, $env:CONSOLE_LLM_BACKEND, $env:TTS_BACKEND, $ThreadId, $env:PYTHONIOENCODING, $env:PYTHONUTF8, $env:STORYLINE_TTS_PROVIDER, $env:CONSOLE_OUTPUTS_ROOT)
Write-Phase ("Console Gate Agent: {0}" -f $env:CONSOLE_AGENT_GATE_AGENT)
# 只记录是否配置 + 路径存在性,不输出 lock 文件全文(里面有 API key)。
$mcodeLockState = if ($env:CONSOLE_AGENT_GATE_MCODE_CONFIG) {
    "set(file_exists=$(Test-Path -LiteralPath $env:CONSOLE_AGENT_GATE_MCODE_CONFIG -PathType Leaf))"
} else { "unset" }
Write-Phase ("Console Gate MCode lock: {0}; require_lock={1}" -f $mcodeLockState, $env:CONSOLE_AGENT_GATE_REQUIRE_MCODE_LOCK)

# ---------------------------------------------------------------
# 第15期修复(R-03):Python config 导入预检(强制,失败 exit 31)
#   2026-12-13 事故里,导入期配置错误要等到 Phase 0.6 Uvicorn 子进程才暴露,
#   前面已白跑 Docker/PostgreSQL 检查。这里在创建任何子进程之前用主 .venv
#   独立进程 import config,并把 Python 实际解析出的 engine 与 PowerShell
#   解析值比对;不一致或导入失败 → 立即中止,尚未创建 monitor 子进程。
#   只做 import,不连数据库、不调模型、不起浏览器。
#   MediaCrawler 安装诊断(下方)仍保持"软依赖只告警"语义,不再兜底总配置。
# ---------------------------------------------------------------
if (-not (Test-Path -LiteralPath $VenvPy -PathType Leaf)) {
    Write-PhaseErr "找不到主虚拟环境 Python: $VenvPy;请先完成项目依赖安装。"
    exit 18
}

# 预检输出协议(第15期第二轮修复,2026-12-14):
#   旧实现有两个缺陷(2026-12-14 00:27 批次 exit 31 但无异常原文的直接原因):
#     F-01 Python stderr/traceback 被 $ErrorActionPreference='Stop' +
#          $PSNativeCommandUseErrorActionPreference=$true 转成
#          NativeCommandExitException,catch 里只剩 "程序 python.exe 以非零退出代码结束";
#     F-03 用「以 { 开头的最后一行」宽松匹配 JSON,stdout 出现其他 JSON 时会解析错对象。
#   现在:① 预检调用局部关闭两个偏好,完整保留 stdout/stderr 后再恢复;
#         ② Python 只输出唯一 marker 行 CONFIG_PRECHECK_RESULT:<json>;
#         ③ 失败时 JSON 给 category/exception_type/message,stderr 给脱敏 traceback;
#         ④ PowerShell 按 marker 前缀严格解析,并分成四类错误(P0 F-07)。
#   退出码仍保持 31,不改变既有外部调用契约。
$configCheckMarker = 'CONFIG_PRECHECK_RESULT:'
$configCheckPy = @'
import json
import os
import sys
import traceback

_MARKER = "CONFIG_PRECHECK_RESULT:"
_SECRET_TOKENS = (
    "PASSWORD", "SECRET", "TOKEN", "API_KEY", "APIKEY",
    "POSTGRES_URI", "DATABASE_URL", "DSN", "AUTH",
)


def _redact(text):
    out = str(text)
    for name, value in os.environ.items():
        if not value or len(value) < 6:
            continue
        if any(token in name.upper() for token in _SECRET_TOKENS):
            out = out.replace(value, "<REDACTED>")
    return out


def _emit(payload):
    print(_MARKER + json.dumps(payload, ensure_ascii=False, separators=(",", ":")), flush=True)


try:
    import config
except BaseException as exc:
    formatted = "".join(traceback.format_exception(type(exc), exc, exc.__traceback__))
    # 先写 stderr 再写 marker:2>&1 按到达顺序合并,traceback 才能连续成块。
    print(_redact(formatted), file=sys.stderr, end="", flush=True)
    _emit({
        "schema": 1,
        "ok": False,
        "category": "config_import_failed",
        "exception_type": type(exc).__name__,
        "message": _redact(str(exc)),
    })
    raise SystemExit(31)

_emit({
    "schema": 1,
    "ok": True,
    "category": "ok",
    "python": sys.executable,
    "cwd": os.getcwd(),
    "config_file": str(getattr(config, "__file__", "")),
    "web_topic_engine": getattr(config, "STORYLINE_WEB_TOPIC_ENGINE", ""),
})
'@

$previousErrorActionPreference = $ErrorActionPreference
$previousNativeCommandPreference = $PSNativeCommandUseErrorActionPreference
$configCheckOutput      = @()
$configCheckExit        = -1
$configCheckLaunchError = $null
$configCheckResult      = $null
$configCheckCategory    = $null

Write-Phase ("[PRECHECK] python_path={0}" -f $VenvPy)
Write-Phase ("[PRECHECK] cwd={0}" -f $RepoRoot)
Write-Phase ("[PRECHECK] expected_engine={0} (source={1})" -f $ResolvedStorylineWebTopicEngine, $StorylineWebTopicEngineSource)

Push-Location $RepoRoot
try {
    # 预检是**有意**检查子进程退出码:必须临时把两个偏好调成不提前终止,
    # 否则 native 非零退出会让 Python 的 stderr / traceback 只留一句退出码。
    $ErrorActionPreference = 'Continue'
    $PSNativeCommandUseErrorActionPreference = $false
    try {
        # 2>&1 合并 stdout/stderr;调用后**立即**读取 $LASTEXITCODE(中间不得插入其他原生命令)。
        $configCheckOutput = @(& $VenvPy -X utf8 -c $configCheckPy 2>&1)
        $configCheckExit = $LASTEXITCODE
    } catch {
        $configCheckLaunchError = $_.Exception.Message
        $configCheckOutput += $configCheckLaunchError
        $configCheckExit = -1
    }
} finally {
    # 先还原原生命令偏好,再还原错误偏好,最后还原工作目录(失败路径同样必须执行)。
    $PSNativeCommandUseErrorActionPreference = $previousNativeCommandPreference
    $ErrorActionPreference = $previousErrorActionPreference
    Pop-Location
}

$markerLine = $configCheckOutput |
    ForEach-Object { [string]$_ } |
    Where-Object { $_.StartsWith($configCheckMarker, [StringComparison]::Ordinal) } |
    Select-Object -Last 1

$markerParseError = $null
if ($null -ne $markerLine) {
    try {
        $configCheckResult = $markerLine.Substring($configCheckMarker.Length) |
            ConvertFrom-Json -ErrorAction Stop
    } catch {
        $markerParseError = $_.Exception.Message
        $configCheckResult = $null
    }
}

# 四类错误分类(P0 F-07):config_import_failed / process_launch_failed /
# protocol_invalid / engine_mismatch。只有全绿才算 ok。
if ($configCheckExit -lt 0) {
    $configCheckCategory = 'process_launch_failed'
} elseif ($null -eq $configCheckResult) {
    $configCheckCategory = 'protocol_invalid'
} elseif (-not ($configCheckResult.PSObject.Properties.Name -contains 'schema') -or
    $configCheckResult.schema -ne 1) {
    $configCheckCategory = 'protocol_invalid'
} elseif (-not $configCheckResult.ok) {
    $configCheckCategory = 'config_import_failed'
} elseif ($configCheckExit -ne 0) {
    # ok=true 却非零退出:结果自相矛盾,按协议错误处理,不放行。
    $configCheckCategory = 'protocol_invalid'
} elseif ($configCheckResult.web_topic_engine -cne $ResolvedStorylineWebTopicEngine) {
    $configCheckCategory = 'engine_mismatch'
} else {
    $configCheckCategory = 'ok'
}

if ($configCheckCategory -ne 'ok') {
    $categoryHint = switch ($configCheckCategory) {
        'config_import_failed' {
            'Python import config 抛异常:按上方 exception_type / message / traceback 定位具体环境变量。'
        }
        'process_launch_failed' {
            'Python 解释器未能启动:检查上方 python_path 是否存在、位数与权限是否正确。'
        }
        'protocol_invalid' {
            '预检输出协议异常(缺少/损坏 CONFIG_PRECHECK_RESULT: marker 或 schema 不符):完整输出见下方。'
        }
        'engine_mismatch' { 'PowerShell 解析值与 Python 实际解析值不一致,阻断启动。' }
        default { '' }
    }

    if ($configCheckCategory -eq 'engine_mismatch') {
        Write-PhaseErr "Python config 导入预检失败或解析值不一致;停止启动,尚未创建 monitor 子进程。"
    } else {
        Write-PhaseErr "Python config 导入预检失败;停止启动,尚未创建 monitor 子进程。"
    }
    Write-Phase ("[PRECHECK] category={0}" -f $configCheckCategory) 'Red'
    Write-Phase ("[PRECHECK] exit_code={0}" -f $configCheckExit) 'Red'
    if ($null -ne $configCheckResult) {
        if ($configCheckResult.PSObject.Properties.Name -contains 'exception_type' -and $configCheckResult.exception_type) {
            Write-Phase ("[PRECHECK] exception_type={0}" -f $configCheckResult.exception_type) 'Red'
        }
        if ($configCheckResult.PSObject.Properties.Name -contains 'message' -and $configCheckResult.message) {
            Write-Phase ("[PRECHECK] message={0}" -f $configCheckResult.message) 'Red'
        }
        if ($configCheckResult.PSObject.Properties.Name -contains 'web_topic_engine') {
            Write-Phase ("[PRECHECK] engine_expected={0} engine_actual={1}" -f $ResolvedStorylineWebTopicEngine, $configCheckResult.web_topic_engine) 'Red'
        }
    }
    if ($markerParseError) {
        Write-Phase ("[PRECHECK] marker_parse_error={0}" -f $markerParseError) 'Red'
    }
    if ($null -eq $markerLine) {
        Write-Phase '[PRECHECK] marker=missing' 'Red'
    }
    Write-Phase ("[PRECHECK] {0}" -f $categoryHint) 'Yellow'
    Write-Phase '[PRECHECK] traceback_begin'
    Write-SubProcessOutput -Lines $configCheckOutput -Prefix '    '
    Write-Phase '[PRECHECK] traceback_end'
    Write-Phase ("[PRECHECK] PowerShell resolved engine: {0}" -f $ResolvedStorylineWebTopicEngine) 'Yellow'
    Write-Phase '[PRECHECK] result=blocked'
    Write-Phase '请根据上方 exception_type/message 定位环境变量;不要清空全部 STORYLINE_* 配置。' 'Yellow'
    exit 31
}

Write-Phase '[PRECHECK] category=ok'
Write-Phase ("[PRECHECK] python={0}" -f $configCheckResult.python)
Write-Phase ("[PRECHECK] config_file={0}" -f $configCheckResult.config_file)
Write-Phase ("[PRECHECK] engine={0}" -f $configCheckResult.web_topic_engine)
Write-Phase '[PRECHECK] result=passed'
Write-PhaseOk (
    "Python config 导入预检通过: engine={0}" -f `
    $configCheckResult.web_topic_engine
)

# ---------------------------------------------------------------
# MediaCrawler 安装诊断(第13期 P1-02/P1-03,2026-12-07)
#   console-1f75368d8732 根因:config.py 默认值仍是搬迁前的 OneDrive 绝对路径,
#   而实际安装副本已迁到非 OneDrive 目录 → 四个平台全部 CHECK_ERROR →
#   LOGIN_GATE_FAILED(看起来像"没登录",实际是配置错)。修法有两层:
#     1) 默认路径唯一真相在 config.py(按 __file__ 位置推导为仓库内嵌 vendor/MediaCrawler);
#     2) 本脚本**不再给 STORYLINE_WEB_TOPIC_MC_PROJECT_ROOT 赋默认值** ——
#        否则会形成第二套默认规则,并无条件覆盖操作员显式配置的自定义安装位置。
#   这里只做只读诊断:用主 .venv 导入同一份 config,把"本次进程实际会用哪个
#   MediaCrawler"写进启动日志,供重启后核对。目录/脚本不可用时只告警:网页话题
#   检索是软依赖,不能因为它失效就阻断主视频工作流。
#   2026-12-20:诊断改调 mc.preflight_install() —— 与运行期同一份安装预检(根目录/
#   脚本 + 统一解释器冒烟 + 入口闭包依赖导入),统一 venv 缺 MC 依赖时启动日志直接
#   给出失败码,不必等到任务预检才以 VENV_DEPENDENCY_BROKEN 暴露。
#   必须在所有 Start-Process 之前(子进程只继承创建瞬间的环境快照)。
# ---------------------------------------------------------------
if (Test-Path -LiteralPath $VenvPy -PathType Leaf) {
    $mcDiagFile = Join-Path ([System.IO.Path]::GetTempPath()) ("mc_diag_{0}.json" -f $PID)
    $mcDiagPy = @'
import json
import sys
from pathlib import Path

sys.path.insert(0, sys.argv[2])
import config
from storyline_capabilities import mediacrawler_client as mc

root = Path(config.STORYLINE_WEB_TOPIC_MC_PROJECT_ROOT)
default_root = (Path(config.__file__).resolve().parent / "vendor" / "MediaCrawler").resolve()
# 2026-12-20:统一解释器(sys.executable)恒存在,旧口径"解释器文件是否存在"恒 True,
# 查不出"统一 venv 缺 MC 依赖"这类问题。改为调用与运行期完全相同的安装预检
# mc.preflight_install():根目录/main.py/两条入口脚本 + 统一解释器冒烟(版本下限 +
# 入口闭包依赖导入 + JS 运行时),把失败码与原因写进启动日志。该冒烟只读:
# 不启动浏览器、不触网,统一 venv 实测约 3 秒。
install_ok, install_failure_code, install_message = mc.preflight_install(
    str(root), require_login_script=True, require_session_script=True
)
detected = mc.detect_revision(str(root))
# detect_revision 返回 12 位短 hash;固定版本是完整 40 位 SHA,按前缀比对。
# 2026-12-19 合并方案A:内嵌副本无 .git,由根目录 MC_REVISION 标记文件提供基线 →
# 正常应返回内嵌短 hash 并命中 match。unknown 仅当 .git 与标记文件都缺失
# (空目录/非法安装)时出现,此时仍不算不匹配,只告警安装不完整。
if detected in ("", "unknown"):
    revision_status = "unknown"
elif mc.MC_EXPECTED_REVISION.startswith(detected):
    revision_status = "match"
else:
    revision_status = "mismatch"
payload = {
    "root": str(root),
    "source": "env-override" if root != default_root else "default-derived",
    "root_exists": root.is_dir(),
    "main_py": (root / "main.py").is_file(),
    "check_login_py": (root / mc.MC_CHECK_LOGIN_SCRIPT).is_file(),
    "web_topic_session_py": (root / mc.MC_WEB_TOPIC_SESSION_SCRIPT).is_file(),
    "python_version": "%d.%d.%d" % sys.version_info[:3],
    "install_ok": install_ok,
    "install_failure_code": install_failure_code,
    "install_message": install_message,
    "revision": detected,
    "expected_revision": mc.MC_EXPECTED_REVISION,
    "revision_status": revision_status,
}
Path(sys.argv[1]).write_text(json.dumps(payload, ensure_ascii=False), encoding="utf-8")
'@
    try {
        & $VenvPy -c $mcDiagPy $mcDiagFile $RepoRoot 2>&1 | Out-Null
        $mcDiag = Get-Content -LiteralPath $mcDiagFile -Raw -Encoding UTF8 | ConvertFrom-Json
        Write-Phase ("MediaCrawler 安装诊断(网页话题检索软依赖;配置源: {0})" -f $mcDiag.source)
        Write-Phase ("    root                : {0}" -f $mcDiag.root)
        Write-Phase ("    根目录/main.py      : {0}/{1}" -f $mcDiag.root_exists, $mcDiag.main_py)
        Write-Phase ("    check_login.py/web_topic_session.py : {0}/{1}" -f $mcDiag.check_login_py, $mcDiag.web_topic_session_py)
        Write-Phase ("    统一解释器+依赖冒烟 : Python {0} / 通过={1}(failure_code={2})" -f $mcDiag.python_version, $mcDiag.install_ok, $mcDiag.install_failure_code)
        Write-Phase ("    revision            : {0}/{1}(项目固定 {2})" -f $mcDiag.revision, $mcDiag.revision_status, $mcDiag.expected_revision)
        if (-not $mcDiag.install_ok) {
            Write-PhaseWarn ("MediaCrawler 安装预检失败[{0}]:{1}" -f $mcDiag.install_failure_code, $mcDiag.install_message)
            Write-PhaseWarn "MediaCrawler 安装不完整:网页话题检索(mediacrawler)会 fail-closed 返回 LOGIN_GATE_FAILED(配置类,不是扫码问题);主视频工作流不受影响。请检查 STORYLINE_WEB_TOPIC_MC_PROJECT_ROOT,或确保内嵌副本 vendor/MediaCrawler 源码/脚本完整,并已执行 pwsh -File scripts/install_unified_dependencies.ps1 安装统一 venv 依赖。"
        } elseif ($mcDiag.revision_status -eq 'mismatch') {
            Write-PhaseWarn ("MediaCrawler revision 与固定版本不一致:{0} 不是 {1} 的前缀(本次只告警;适配器按固定版本脚本契约实现,升级前须先核对 check_login.py/web_topic_session.py 协议版本)" -f $mcDiag.revision, $mcDiag.expected_revision)
        } elseif ($mcDiag.revision_status -eq 'unknown') {
            Write-Phase "    revision 未知(安装副本无 .git,按压缩副本处理;不影响运行)"
        } else {
            Write-PhaseOk "MediaCrawler 安装预检通过(根目录/脚本/统一解释器+依赖冒烟/revision 均符合)"
        }
    } catch {
        Write-PhaseWarn ("MediaCrawler 安装诊断失败(不阻断):{0}" -f $_.Exception.Message)
    } finally {
        Remove-Item -LiteralPath $mcDiagFile -Force -ErrorAction SilentlyContinue
    }
} else {
    Write-PhaseWarn ("主 .venv 未就绪,跳过 MediaCrawler 安装诊断:{0}" -f $VenvPy)
}

# ---------------------------------------------------------------
# 第13期 G-10:生产 mediacrawler 登录闸门 fail-closed + 有效配置回显
#   config.py 已在导入期拒绝 gate=false;这里再做一次启动期显式校验,双保险,
#   并打印脱敏后的 engine/gate/platform_chain/headless 供重启后核对。
# ---------------------------------------------------------------
# 第15期修复(R-02):日志值与实际注入值绑定同一变量($ResolvedStorylineWebTopicEngine),
#   禁止再用 truthy 判断(`if ($env:...)`)做默认值解析 —— 空串会被当 false 产生假回显。
$wtEngine = $ResolvedStorylineWebTopicEngine
$mcGateRaw = if ($null -ne $env:STORYLINE_WEB_TOPIC_MC_LOGIN_GATE) { $env:STORYLINE_WEB_TOPIC_MC_LOGIN_GATE } else { 'true' }
$mcGateOff = @('0', 'false', 'off', 'no') -contains $mcGateRaw.Trim().ToLowerInvariant()
Write-PhaseOk ("网页话题检索引擎: engine={0}, source={1}" -f $ResolvedStorylineWebTopicEngine, $StorylineWebTopicEngineSource)
if ($wtEngine -eq 'mediacrawler' -and $mcGateOff) {
    throw "STORYLINE_WEB_TOPIC_MC_LOGIN_GATE=$mcGateRaw 在 mediacrawler 引擎下不允许关闭(第13期 G-10;回退请显式切 STORYLINE_WEB_TOPIC_ENGINE=bing_html)"
}
if ($wtEngine -eq 'mediacrawler') {
    $mcPrimary = if ($env:STORYLINE_WEB_TOPIC_MC_PLATFORM) { $env:STORYLINE_WEB_TOPIC_MC_PLATFORM } else { 'xhs' }
    $mcFallback = $ResolvedStorylineWebTopicMcFallback
    $mcHeadless = if ($env:STORYLINE_WEB_TOPIC_MC_HEADLESS) { $env:STORYLINE_WEB_TOPIC_MC_HEADLESS } else { '0' }
    Write-PhaseOk ("网页话题登录闸门: engine={0}, gate=enabled(mandatory), platform_chain={1}→{2}, fallback_source={3}, headless={4}" -f $wtEngine, $mcPrimary, $mcFallback, $StorylineWebTopicMcFallbackSource, $mcHeadless)
    if ([string]::IsNullOrEmpty($mcFallback)) {
        Write-PhaseWarn ("FALLBACK_CHAIN_DISABLED_EXPLICITLY: STORYLINE_WEB_TOPIC_MC_FALLBACK_PLATFORMS 为空/已显式设 none(source={0}):平台回退已关闭,platform_chain 仅 {1}(检索失败将直接回退 Bing)" -f $StorylineWebTopicMcFallbackSource, $mcPrimary)
    }
}

# ---------------------------------------------------------------
# 顶部 banner
# ---------------------------------------------------------------
Write-Phase ('=' * 60) 'Magenta'
Write-Phase "auto-video-editor 一键启动(生产全栈;auto-only 单流水线)" 'Magenta'
Write-Phase ("WarmupProfile : {0}" -f $WarmupProfile) 'Magenta'
Write-Phase ("WarmupThreadId: {0}" -f $(if ($WarmupProfile -eq 'none') { 'N/A' } else { $EffectiveThreadId })) 'Magenta'
Write-Phase ("ThreadId      : {0}" -f $ThreadId) 'Magenta'
Write-Phase ("Postgres URI  : {0}" -f $maskedUri) 'Magenta'
Write-Phase ("日志路径      : {0}" -f $LogFile) 'Magenta'
Write-Phase ('=' * 60) 'Magenta'

# (第15期修复 R-05:主 try 已前移至 envBackup 快照之前,此处不再新开 try,
#   全部 Phase 都处于脚本末尾唯一 finally 的恢复作用域内。)
    # ===============================================================
    # 前置:管理员权限自检
    # ===============================================================
    Write-Phase "前置:管理员权限自检"
    $isAdmin = ([Security.Principal.WindowsPrincipal][Security.Principal.WindowsIdentity]::GetCurrent()).IsInRole([Security.Principal.WindowsBuiltInRole]::Administrator)
    if (-not $isAdmin) {
        Write-PhaseErr "当前 PowerShell 不是管理员,Step 1(Start-Service com.docker.service)无法执行"
        Write-Phase "    请用「以管理员身份运行」打开 Windows PowerShell 后重跑本脚本" 'Yellow'
        Write-Phase "    或在 README §2.4 手动从「服务」面板启动 Docker Desktop Service" 'Yellow'
        exit 11
    }
    Write-PhaseOk "已是管理员"

    # ---------------------------------------------------------------
    # 防火墙入站规则(幂等):7860 绑 0.0.0.0 后,没有这条规则局域网设备
    # 会被 Windows Defender 防火墙拦下。每次运行都确认存在(规则持久化,
    # 重复创建无害,故只在缺失时 New)。
    # ---------------------------------------------------------------
    $fwRuleName = "auto-video-editor monitor $MonitorPort"
    $fwExisting = Get-NetFirewallRule -DisplayName $fwRuleName -ErrorAction SilentlyContinue
    if ($null -eq $fwExisting) {
        Write-Phase "防火墙:创建入站放行规则(TCP $MonitorPort,供局域网访问)..."
        New-NetFirewallRule -DisplayName $fwRuleName `
            -Description "auto-video-editor 监控/创建台页面(7860)局域网入站放行" `
            -Direction Inbound -Protocol TCP -LocalPort $MonitorPort `
            -Action Allow -Profile Any | Out-Null
        Write-PhaseOk ("防火墙规则已创建: {0}" -f $fwRuleName)
    } else {
        Write-PhaseOk ("防火墙规则已存在: {0}" -f $fwRuleName)
    }

    # ===============================================================
    # Phase 0 — 仅 smoke/full:准备视频输入 + 生成 initial-state.json
    #   none 跳过:不检查演示视频、不复制素材、不建 inputs/runtime 目录、
    #             不写 runtime/initial_state_<ThreadId>.json(第15期 F-02)。
    # ===============================================================
    Write-Phase ''
    if ($WarmupProfile -eq 'none') {
        Write-Phase "Phase 0: SKIP —— WarmupProfile=none,不准备演示素材/初始 state(不依赖 inputs/30s.mp4)" 'Yellow'
    } else {
    Write-Phase "Phase 0:准备视频输入(profile=$WarmupProfile,thread=$EffectiveThreadId)" 'Cyan'

    if (-not (Test-Path $SourceVideo)) {
        Write-PhaseErr "源视频不存在: $SourceVideo"
        Write-Phase "    请把 -SourceVideo 指向一个真实 mp4 文件,或手动放进 inputs 目录后重跑" 'Yellow'
        exit 12
    }
    if (-not (Test-Path $InputsDir)) {
        New-Item -ItemType Directory -Force -Path $InputsDir | Out-Null
    }
    $dstLeaf = Split-Path $InputsFull -Leaf
    if (-not (Test-Path $InputsFull)) {
        Copy-Item -Path $SourceVideo -Destination $InputsFull -Force
        Write-PhaseOk "已复制源视频 -> $InputsFull"
    } else {
        Write-Phase "  视频文件已存在,跳过复制: $dstLeaf"
    }
    $dstInfo = Get-Item $InputsFull
    Write-Phase ("  视频大小: {0:N1} MB" -f ($dstInfo.Length / 1MB))

    # smoke 隔离检查(第15期 §5.4):输出目录已存在则停止,绝不删除/覆盖。
    $smokeOutDir = Join-Path $RepoRoot ("outputs\{0}" -f $EffectiveThreadId)
    if (($WarmupProfile -eq 'smoke') -and (Test-Path $smokeOutDir)) {
        Write-PhaseErr "smoke 隔离目录已存在,为防止覆盖正式/既有产物而停止: $smokeOutDir"
        Write-Phase "    正常不会发生(smoke thread 含时间戳+随机后缀);请重跑以生成新 thread,不要删除该目录后复用。" 'Yellow'
        exit 30
    }

    # 2) 生成 initial-state.json
    # 2026-11-20 关卡①条件挂起后,预热线程(QC pass → ① 自动通过;node_05
    # 自动铺 BGM → ② 无需人工)会首次**无人干预跑完全链**直到交付 QA。配音
    # (jianying SAMI)需要剪映客户端在线,无人值守的预热必然产不出 → 若不
    # 显式声明必需功能,交付 QA 会 fail-closed 把每次启动都打成 run.failed。
    # 预热的职责是链路健康检查(与整图测试同口径):required_features 全
    # False,QA 照常检查并留痕,但不在预热里当交付闸门。
    $state = [ordered]@{
        session_id       = $EffectiveThreadId
        video_input_path = $InputsFull
        required_features = [ordered]@{
            subtitles_zh   = $false
            subtitles_en   = $false
            voiceover_zh   = $false
            voiceover_en   = $false
            bgm            = $false
            transitions    = $false
            text_animation = $false
            stickers       = $false
            volume_fades   = $false
        }
        error_log        = @()
    }
    $stateJsonText = $state | ConvertTo-Json -Depth 4
    $runtimeDir = Split-Path $StateJson -Parent
    if (-not (Test-Path $runtimeDir)) {
        New-Item -ItemType Directory -Force -Path $runtimeDir | Out-Null
    }
    $utf8NoBom = New-Object System.Text.UTF8Encoding($false)
    [System.IO.File]::WriteAllText($StateJson, $stateJsonText, $utf8NoBom)
    Write-PhaseOk "生成 initial-state.json -> $StateJson"
    } # end Phase 0 smoke/full

    # ===============================================================
    # Phase 0.5 — 启动 Docker Desktop(如 daemon 不可达)
    # ===============================================================
    Write-Phase ''
    Write-Phase "Phase 0.5:确保 Docker Desktop daemon 在线" 'Cyan'

    $dockerExe = (Get-Command docker -ErrorAction SilentlyContinue).Source
    $prevErrorAction2 = $ErrorActionPreference
    $ErrorActionPreference = 'SilentlyContinue'
    $null = & docker info 2>&1
    $daemonReady = ($LASTEXITCODE -eq 0)
    $ErrorActionPreference = $prevErrorAction2

    if ($daemonReady) {
        Write-PhaseOk "Docker daemon 已在线(无需启动 Desktop)"
    } else {
        $ddPath = 'C:\Program Files\Docker\Docker\Docker Desktop.exe'
        if (-not (Test-Path $ddPath)) {
            Write-PhaseErr "找不到 Docker Desktop: $ddPath"
            exit 17
        }
        Write-Phase "  daemon 不可达,启动 Docker Desktop ..."
        Start-Process -FilePath $ddPath | Out-Null

        # 轮询 daemon 就绪(最多 90s)
        $deadline = (Get-Date).AddSeconds(90)
        while ((Get-Date) -lt $deadline) {
            if ($dockerExe) {
                $ErrorActionPreference = 'SilentlyContinue'
                $null = & docker info 2>&1
                $ok = ($LASTEXITCODE -eq 0)
                $ErrorActionPreference = $prevErrorAction2
                if ($ok) { $daemonReady = $true; break }
            }
            Start-Sleep -Seconds 2
        }
        if (-not $daemonReady) {
            Write-PhaseErr "Docker Desktop 启动后 90s 内 daemon 未就绪"
            Write-Phase "    请手动打开 Docker Desktop GUI,等待 'Docker Desktop is running' 后重跑" 'Yellow'
            exit 17
        }
        Write-PhaseOk "Docker Desktop daemon 已就绪"
    }

    # (Phase 0.55 已删除 —— 2026-11-04 阶段5,R-16:仓库根 resource/ 与
    #   .storyline/models 只有旧聊天运行时/vendored ASR 消费,阶段2/3 已删;
    #   auto 链资源 storyline_capabilities/resource/*.yaml 已入库,无需下载校验。)

    # ===============================================================
    # Phase 0.58 — preflight.ps1(本次运行**唯一一次**完整预检)
    #   2026-11-01 前移到 7860 服务启动之前(原 Phase 1,排在 Phase 0.7 之后):
    #   preflight Step 4-6 负责拉起 Postgres 容器 + 连通性 + checkpoint schema。
    #   旧顺序下容器一旦未运行,7860 服务永远不健康 → 在 Phase 0.7 exit 22,本块
    #   永远执行不到(2026-11-01 01:16 线上故障根因)。前移后:数据库先于
    #   7860 服务在线;preflight 失败也会带着精确的 Step 退出码(10-16/20)直接中止。
    #   注:POSTGRES_URI 等环境变量已在脚本头部(envBackup 段)、任何
    #   Start-Process 之前注入,preflight 与 Phase 2/3 子进程直接继承本次值。
    # ===============================================================
    Write-Phase ''
    Write-Phase "Phase 0.58:Pre-flight 自检(6 步:先拉起 Postgres,再起监控服务;本次运行只执行一次)" 'Cyan'

    if (-not (Test-Path $Preflight)) {
        Write-PhaseErr "找不到 $Preflight"
        exit 13
    }

    # 用 & 直接调用,exit code 经 $LASTEXITCODE 回传。
    # 顺序写日志(不用 Tee-Object):见 Write-Phase 的「单写者」说明。
    # 同时保持**实时**输出(preflight 里的 docker pull 可能耗时较久)。
    & $Preflight -PostgresUri $PostgresUri *>&1 | ForEach-Object {
        $t = "$_"
        Write-Host "  $t" -ForegroundColor DarkGray
        Add-Content -Path $LogFile -Value "  $t" -Encoding UTF8 -ErrorAction SilentlyContinue
    }
    $preflightExit = $LASTEXITCODE
    if ($preflightExit -ne 0) {
        Write-PhaseErr "preflight.ps1 退出码 $preflightExit"
        Write-Phase "    请查看上方日志或 README 「失败与恢复」表处理后重跑" 'Yellow'
        exit $preflightExit
    }
    Write-PhaseOk "preflight.ps1 全部通过(Postgres 已在线,checkpoint schema 已就绪)"

    # ===============================================================
    # Phase 0.59 — 应用层数据库迁移(第15期 F-01,所有档位必跑)
    #   应用层 schema(workflow_runs / workflow_run_events / workflow_history_*)
    #   原来隐含依赖 Phase 2 的 run_workflow.py 执行。none 跳过 Phase 2 后,
    #   必须独立、幂等地迁移,否则 /console 能打开但创建任务登记返回 503。
    #   位置:preflight(Postgres 在线)成功之后、monitor 启动之前;失败 exit 28。
    # ===============================================================
    Write-Phase ''
    Write-Phase "Phase 0.59:应用层数据库迁移(所有档位必跑)" 'Cyan'
    if (-not (Test-Path -LiteralPath $AppMigrationScript -PathType Leaf)) {
        Write-PhaseErr "找不到应用层数据库迁移入口: $AppMigrationScript"
        exit 28
    }
    & $VenvPy $AppMigrationScript 2>&1 | ForEach-Object {
        $t = "$_"
        Write-Host "  $t" -ForegroundColor DarkGray
        Add-Content -Path $LogFile -Value "  $t" -Encoding UTF8 -ErrorAction SilentlyContinue
    }
    $appMigrationExit = $LASTEXITCODE
    if ($appMigrationExit -ne 0) {
        Write-PhaseErr "应用层数据库迁移失败(exit=$appMigrationExit),停止启动,不能启动半可用服务"
        exit 28
    }
    Write-PhaseOk "应用层数据库迁移已就绪(所有 profile 共用,不依赖预热)"

    # ===============================================================
    # Phase 0.6 / 0.7 — 只读监控服务生命周期(monitor_fastapi,主 .venv)
    #   2026-11-04 阶段5:7860 从 OpenStoryline Web(agent_fastapi:app +
    #   .venv-openstoryline)切换为**只读**监控(monitor_fastapi:app,主 .venv)。
    #   四分支(沿用 C-T2 归属+指纹纪律,不因迁移放松):
    #     复用     —— 7860 在听 + HTTP 200 + PID 文件证明归属 + 配置指纹一致
    #     受控重启 —— 归本项目所有,但指纹不一致 → 停本项目进程后重起
    #     端口冲突 —— 7860 在听 但 HTTP != 200,或健康但归属不明 → exit 23(不杀未知进程)
    #     端口空闲 —— 起一次 uvicorn,等 PID 存活 + 端口在听 + HTTP 200
    #   监控只读:不启动/恢复/修改任何工作流状态;触发只走 run_workflow CLI
    #   与 agent_gate(MCP / drive)。
    # ===============================================================
    $monPidReused = $false
    $webPyPid     = $null
    $webProc      = $null

    Write-Phase ''
    Write-Phase "Phase 0.6:只读监控服务 monitor_fastapi(:$MonitorPort,主 .venv)" 'Cyan'

    # 路径校验(主 venv 与入口文件)
    if (-not (Test-Path $VenvPy)) {
        Write-PhaseErr "找不到 $VenvPy"
        Write-Phase "    请先建主 .venv 并装依赖: python -m venv .venv; .\.venv\Scripts\python.exe -m pip install -r requirements.txt(含 fastapi/uvicorn)" 'Yellow'
        exit 18
    }
    if (-not (Test-Path $MonitorScript)) {
        Write-PhaseErr "找不到 $MonitorScript(阶段1 监控拆分产物,请确认代码完整)" 'Yellow'
        exit 18
    }

    $webUrl      = "http://127.0.0.1:$MonitorPort/"
    $webPortOpen = Test-PortOpen $MonitorPort
    # C-T2:本次启动期望的配置指纹(启动/复用/重启时都写进 PID 文件,供下次比对)
    $gateConfigFingerprint = "{0}|{1}|{2}|{3}|{4}|{5}|{6}|{7}|{8}|{9}" -f $env:CONSOLE_AGENT_GATE_AGENT, $env:CONSOLE_AGENT_GATE_MODEL, $env:CONSOLE_AGENT_GATE_GRAPH_FACTORY, $env:CONSOLE_AGENT_GATE_MCODE_CONFIG, $env:CONSOLE_AGENT_GATE_REQUIRE_MCODE_LOCK, $env:CONSOLE_AGENT_GATE_PERMISSION, $env:CONSOLE_AGENT_GATE_BATCH, $env:CONSOLE_AGENT_GATE_MAX_SESSIONS, $env:CONSOLE_AGENT_GATE_MAX_WALL_S, $env:CONSOLE_AGENT_GATE_SESSION_TIMEOUT_S
    # 第15期修复(R-04):把网页话题引擎与登录关卡运行时配置纳入指纹 ——
    #   否则引擎变更后,旧 monitor 进程仍会被误判"配置一致"而复用,继续带着旧
    #   engine 环境服务。默认值与 config.py 保持一致:
    #     mc_login_gate 未设 = true;mc_platform 未设 = xhs;
    #     mc_fallback_platforms 与 config.py 默认一致 = dy;唯一解析点已把未设/显式
    #     空串/外部值统一注入 $ResolvedStorylineWebTopicMcFallback(日志/注入/指纹同口径),
    #     显式空串 = 关闭平台回退,与默认 dy 在指纹中天然可区分;
    #     login_human_gate 已在上方唯一解析点把未设/空白规范化为 required 并注入,
    #     这里直接复用 $ResolvedStorylineLoginHumanGate(日志/注入/指纹同一口径);
    #     login_gate_platforms 未设/空白 = 完整检索平台链(与 config.py 空值语义一致)。
    #   第19期:四项检索词配置(字符预算/关键词数/LLM 提炼开关)纳入指纹,避免修改后
    #     复用仍在旧常量上的 monitor 进程。
    #   注意:STORYLINE_LOGIN_GATE_PLATFORMS / STORYLINE_WEB_TOPIC_MC_PLATFORM
    #   不在 envBackup 名单内(本脚本不注入),这里只读不写,不影响 finally 恢复。
    $webTopicQueryMaxChars = if ([string]::IsNullOrWhiteSpace($env:STORYLINE_WEB_TOPIC_QUERY_MAX_CHARS)) { '120' } else { $env:STORYLINE_WEB_TOPIC_QUERY_MAX_CHARS.Trim() }
    $webTopicQueryEnMaxChars = if ([string]::IsNullOrWhiteSpace($env:STORYLINE_WEB_TOPIC_QUERY_EN_MAX_CHARS)) { '160' } else { $env:STORYLINE_WEB_TOPIC_QUERY_EN_MAX_CHARS.Trim() }
    $webTopicQueryMaxKeywords = if ([string]::IsNullOrWhiteSpace($env:STORYLINE_WEB_TOPIC_QUERY_MAX_KEYWORDS)) { '12' } else { $env:STORYLINE_WEB_TOPIC_QUERY_MAX_KEYWORDS.Trim() }
    $webTopicQueryLlmRefine = if ($null -eq $env:STORYLINE_WEB_TOPIC_QUERY_LLM_REFINE) { 'true' } elseif ([string]::IsNullOrWhiteSpace($env:STORYLINE_WEB_TOPIC_QUERY_LLM_REFINE)) { 'false' } else { $env:STORYLINE_WEB_TOPIC_QUERY_LLM_REFINE.Trim().ToLowerInvariant() }
    # 第19期 P1-4:代码版本指纹(Git SHA + dirty + 关键模块文件 hash),
    # 与运行时配置指纹一起纳入 expectedFp,启动日志/PID 记录/进程环境
    # (AVE_RUNTIME_BUILD_FINGERPRINT)回显同一值,避免"改了代码但复用旧进程"。
    $codeFingerprintFiles = @(
        'config.py',
        'start_production.ps1',
        'storyline_capabilities/duration_policy.py',
        'storyline_capabilities/group_clips.py',
        'storyline_capabilities/generate_script.py',
        'storyline_capabilities/duration_budget.py',
        'storyline_capabilities/timeline_planner.py',
        'storyline_capabilities/plan_timeline_pro.py',
        'storyline_capabilities/search_web_topic.py',
        'storyline_capabilities/bgm_directory_rotation.py',
        'nodes/storyline/qa_gate.py',
        'nodes/storyline/node_group_clips.py',
        'nodes/storyline/node_generate_script.py',
        'draft_ops/draft_integrity.py',
        'draft_ops/duration_invariant.py',
        'nodes/node_05_generate_draft.py',
        'nodes/node_join_before_delivery.py'
    )
    $codeFileHashes = @()
    foreach ($relPath in $codeFingerprintFiles) {
        $fullCodePath = Join-Path $RepoRoot $relPath
        if (Test-Path -LiteralPath $fullCodePath) {
            $fileHash = (Get-FileHash -LiteralPath $fullCodePath -Algorithm SHA256).Hash.ToLowerInvariant().Substring(0, 16)
            $codeFileHashes += "${relPath}:$fileHash"
        } else {
            $codeFileHashes += "${relPath}:missing"
        }
    }
    $gitSha = 'unknown'
    $gitDirty = 'unknown'
    try {
        $gitCmd = Get-Command git -ErrorAction SilentlyContinue | Select-Object -First 1
        if ($null -ne $gitCmd) {
            $shaOutput = & $gitCmd.Source -C $RepoRoot rev-parse HEAD 2>$null
            if ($LASTEXITCODE -eq 0 -and $shaOutput) {
                $gitSha = ([string]($shaOutput | Select-Object -First 1)).Trim()
            }
            $dirtyOutput = & $gitCmd.Source -C $RepoRoot status --porcelain 2>$null
            if ($LASTEXITCODE -eq 0) {
                $gitDirty = if ([string]::IsNullOrWhiteSpace(($dirtyOutput -join "`n"))) { 'clean' } else { 'dirty' }
            }
        }
    } catch {
        $gitSha = 'unknown'
        $gitDirty = 'unknown'
    }
    $webTopicCodeFingerprint = "git=$gitSha;dirty=$gitDirty;files=" + ($codeFileHashes -join ',')
    $env:AVE_GIT_SHA = $gitSha
    $env:AVE_GIT_DIRTY = $gitDirty
    $env:AVE_CODE_FINGERPRINT = $webTopicCodeFingerprint
    Write-Phase ("运行代码指纹: git={0} dirty={1} files_count={2}" -f $gitSha, $gitDirty, $codeFingerprintFiles.Count)
    $webTopicRuntimeFingerprint = @(
        "engine=$ResolvedStorylineWebTopicEngine",
        "mc_login_gate=$(if ($null -eq $env:STORYLINE_WEB_TOPIC_MC_LOGIN_GATE) { 'true' } else { $env:STORYLINE_WEB_TOPIC_MC_LOGIN_GATE.Trim() })",
        "mc_platform=$(if ([string]::IsNullOrWhiteSpace($env:STORYLINE_WEB_TOPIC_MC_PLATFORM)) { 'xhs' } else { $env:STORYLINE_WEB_TOPIC_MC_PLATFORM.Trim() })",
        "mc_fallback_platforms=$ResolvedStorylineWebTopicMcFallback",
        "login_human_gate=$ResolvedStorylineLoginHumanGate",
        "login_gate_platforms=$(if ($null -eq $env:STORYLINE_LOGIN_GATE_PLATFORMS) { '' } else { $env:STORYLINE_LOGIN_GATE_PLATFORMS.Trim() })",
        "enable_web_topic_en=$ResolvedStorylineEnableWebTopicEn",
        "assembly_qc_gate_enabled=$ResolvedAssemblyQcGateEnabled",
        "web_topic_query_max_chars=$webTopicQueryMaxChars",
        "web_topic_query_en_max_chars=$webTopicQueryEnMaxChars",
        "web_topic_query_max_keywords=$webTopicQueryMaxKeywords",
        "web_topic_query_llm_refine=$webTopicQueryLlmRefine",
        "code_fingerprint=$webTopicCodeFingerprint"
    ) -join ';'
    $gateConfigFingerprint = "$gateConfigFingerprint|web_topic=$webTopicRuntimeFingerprint"
    $expectedFp = Get-WebConfigFingerprint -Uri $PostgresUri -LlmBackend $env:CONSOLE_LLM_BACKEND -BindHost $MonitorHost -GateConfig $gateConfigFingerprint
    $env:AVE_RUNTIME_BUILD_FINGERPRINT = $expectedFp
    Write-PhaseOk ("运行时构建指纹(config+code): {0}" -f $expectedFp)

    if ($webPortOpen) {
        if (-not (Test-WebHealthy -Url $webUrl -TimeoutSec 5)) {
            # 分支 2:端口冲突 —— fail-closed,不杀未知进程
            Write-PhaseErr "端口 $MonitorPort 已被占用,但 GET $webUrl 不返回 200(端口冲突)"
            Write-Phase "    本脚本不会杀任何未确认归属的进程。请手动处理占用该端口的进程后重跑。" 'Yellow'
            exit 23
        }

        # 服务健康 → 先验「归属 + 配置指纹」(C-T2):
        # HTTP 200 证明不了这个进程由本仓库、以本次 -PostgresUri 启动。
        $owner = Find-OwningWebRecord
        if ($null -eq $owner) {
            # 分支 2b:健康但归属不明 → fail-closed(不杀未知进程)
            Write-PhaseErr "端口 $MonitorPort 上有健康服务,但找不到 PID 文件能证明它由本项目启动 → 按未知进程处理(fail-closed)"
            $listener = Get-NetTCPConnection -LocalPort $MonitorPort -State Listen -ErrorAction SilentlyContinue |
                Select-Object -First 1
            if ($null -ne $listener) {
                $op = Get-Process -Id $listener.OwningProcess -ErrorAction SilentlyContinue
                if ($null -ne $op) {
                    Write-Phase ("    占用进程:PID={0}({1})。请确认归属后手动停止再重跑。" -f $op.Id, $op.ProcessName) 'Yellow'
                }
            }
            Write-Phase "    本脚本只复用/重启 PID 文件明确归本项目所有的监控服务,不自动杀未知进程。" 'Yellow'
            exit 23
        }

        if ($owner.config_fingerprint -and ($owner.config_fingerprint -eq $expectedFp)) {
            # 分支 1:归属 + 配置指纹双确认 → 复用
            $monPidReused = $true
            Write-PhaseOk ("监控服务已在运行且健康,配置指纹一致({0}),复用现有进程" -f $expectedFp)
            $pidObj = [ordered]@{
                timestamp   = $Timestamp
                reused      = $true
                os_dir      = $RepoRoot
                web_pid     = $null
                web_cmd_pid = $null
                web_log     = $null
                config_fingerprint = $expectedFp
                runtime_build_fingerprint = $expectedFp
                reused_from = $owner.source_file
            }
            $pidObj | ConvertTo-Json | Set-Content -Path $MonitorPidFile -Encoding UTF8
            Write-PhaseOk ("PID 文件(reused): {0}" -f $MonitorPidFile)
        } else {
            # 分支 1b:归本项目所有,但配置无法证明一致(指纹不同)
            # → 受控重启:只杀 PID 文件明确归属的进程,再以本次注入的环境重启。
            $curFp = '<无指纹>'
            if ($owner.config_fingerprint) { $curFp = $owner.config_fingerprint }
            Write-PhaseWarn ("现有监控服务归本项目所有(PID={0},来自 {1}),但配置指纹不一致(现有 {2},期望 {3})→ 受控重启" -f $owner.web_pid, $owner.source_file, $curFp, $expectedFp)
            foreach ($killPid in @($owner.web_pid, $owner.web_cmd_pid)) {
                if ($null -ne $killPid -and [int]$killPid -gt 0) {
                    Stop-Process -Id $killPid -Force -ErrorAction SilentlyContinue
                }
            }
            $portFreeDeadline = (Get-Date).AddSeconds(15)
            while ((Get-Date) -lt $portFreeDeadline -and (Test-PortOpen $MonitorPort)) {
                Start-Sleep -Milliseconds 500
            }
            if (Test-PortOpen $MonitorPort) {
                Write-PhaseErr "受控重启失败:停止本项目监控服务后端口 $MonitorPort 仍被占用(可能另有进程抢占)"
                Write-Phase "    本脚本不会杀未知进程。请手动处理后重跑。" 'Yellow'
                exit 23
            }
            Write-PhaseOk "旧监控服务已停止、端口已释放;按本次配置重新启动"
        }
    }

    if (-not $monPidReused) {
        # 分支 3:端口空闲(或刚受控重启释放)—— 起一次 uvicorn
        # 孤儿清理:扫本仓库之前的 PID 文件,把仍活着的 monitor python 进程 kill
        Get-ChildItem -Path $LogsDir -Filter 'monitor_pids_*.json' -ErrorAction SilentlyContinue |
            Where-Object { $_.FullName -ne $MonitorPidFile } |
            Sort-Object LastWriteTime -Descending |
            ForEach-Object {
                try {
                    $prev = Get-Content -Path $_.FullName -Raw -ErrorAction SilentlyContinue | ConvertFrom-Json -ErrorAction SilentlyContinue
                    if ($null -ne $prev -and $prev.reused -eq $true) { return }
                    $pidVal = $prev.web_pid
                    if ($null -ne $pidVal -and $pidVal -gt 0) {
                        $alive = Get-Process -Id $pidVal -ErrorAction SilentlyContinue
                        if ($null -ne $alive) {
                            Write-Phase ("  杀孤儿 monitor PID={0}" -f $pidVal)
                            Stop-Process -Id $pidVal -Force -ErrorAction SilentlyContinue
                        }
                    }
                } catch { }
            }

        # 强制 Python 不缓冲(便于日志实时落盘)
        $env:PYTHONUNBUFFERED = '1'

        Write-Phase "  启动监控服务(uvicorn monitor_fastapi:app --host $MonitorHost --port $MonitorPort)..."
        $monBatPath = Join-Path $env:TEMP "monitor_${Timestamp}.bat"
        # bat 以纯 ASCII 落盘(规避 cmd 代码页差异),因此内容里不能出现任何非
        # ASCII 字符:仓库路径含中文(如 "…\开发代码\…")时,绝对路径会被编码成
        # "???",cmd 解析不了 → python 起不来(2026-11-03 启动失败根因)。
        # bat 由下方 -WorkingDirectory $RepoRoot 启动,故 python 与日志一律写相对路径。
        $monVenvPyRel = $VenvPy.Substring($RepoRoot.Length).TrimStart('\')
        $monLogRel    = $MonitorLog.Substring($RepoRoot.Length).TrimStart('\')
        $monBatContent = @"
@echo off
set PYTHONUNBUFFERED=1
"$monVenvPyRel" -m uvicorn monitor_fastapi:app --host $MonitorHost --port $MonitorPort 1> "$monLogRel" 2>&1
"@
        [System.IO.File]::WriteAllText($monBatPath, $monBatContent, [System.Text.Encoding]::ASCII)
        $webProc = Start-Process `
            -FilePath 'cmd.exe' `
            -ArgumentList "/c `"$monBatPath`"" `
            -WorkingDirectory $RepoRoot `
            -WindowStyle Hidden `
            -PassThru
        $webPyPid = $null
        $webDeadline = (Get-Date).AddSeconds(8)
        while ((Get-Date) -lt $webDeadline -and $null -eq $webPyPid) {
            Start-Sleep -Milliseconds 500
            try {
                $child = Get-CimInstance Win32_Process -Filter "ParentProcessId=$($webProc.Id)" -ErrorAction SilentlyContinue |
                    Where-Object { $_.Name -eq 'python.exe' -and $_.CommandLine -match 'monitor_fastapi:app' } |
                    Select-Object -First 1
                if ($null -ne $child) { $webPyPid = [int]$child.ProcessId }
            } catch { }
        }
        if ($null -eq $webPyPid) {
            Write-PhaseWarn ("未在 8s 内抓到 python.exe 子进程,先用 cmd.exe PID={0} 兜底" -f $webProc.Id)
            $webPyPid = $webProc.Id
        }
        Write-Phase ("  monitor cmd PID={0} -> python PID={1}" -f $webProc.Id, $webPyPid)

        # 写 PID 文件(供 stop_production.ps1 读;config_fingerprint 供下次启动的复用判定)
        $pidObj = [ordered]@{
            timestamp   = $Timestamp
            reused      = $false
            os_dir      = $RepoRoot
            web_pid     = $webPyPid
            web_cmd_pid = $webProc.Id
            web_log     = $MonitorLog
            config_fingerprint = $expectedFp
            runtime_build_fingerprint = $expectedFp
        }
        $pidObj | ConvertTo-Json | Set-Content -Path $MonitorPidFile -Encoding UTF8
        Write-PhaseOk ("PID 文件: {0}" -f $MonitorPidFile)
    }

    # -----------------------------------------------------------
    # Phase 0.7:健康检查(本次启动:PID 存活 + 端口在听 + HTTP 200;复用:端口 + HTTP 200)
    # -----------------------------------------------------------
    Write-Phase ''
    Write-Phase "Phase 0.7:校验监控服务健康" 'Cyan'

    $healthyDeadline = (Get-Date).AddSeconds(60)
    $monHealthy = $false
    while ((Get-Date) -lt $healthyDeadline) {
        if (-not $monPidReused) {
            $webAlive = ($null -ne (Get-Process -Id $webPyPid -ErrorAction SilentlyContinue))
            if (-not $webAlive) {
                Write-PhaseErr ("监控服务进程 (PID={0}) 已退出,日志尾:" -f $webPyPid)
                if (Test-Path $MonitorLog) {
                    Get-Content $MonitorLog -Tail 80 -ErrorAction SilentlyContinue |
                        ForEach-Object { Write-Phase ("    $_") }
                }
                exit 21
            }
        }

        $portsOk = Test-PortOpen $MonitorPort
        $httpOk  = Test-WebHealthy -Url $webUrl -TimeoutSec 3
        if ($portsOk -and $httpOk) {
            $monHealthy = $true
            break
        }
        Start-Sleep -Seconds 2
    }

    if (-not $monHealthy) {
        Write-PhaseErr "60s 内监控服务未就绪"
        Write-Phase ("    端口 : {0} 在听 = {1}" -f $MonitorPort, (Test-PortOpen $MonitorPort)) 'Yellow'
        Write-Phase ("    URL  : {0}" -f $webUrl) 'Yellow'
        Write-Phase ("    复用 : {0}" -f $monPidReused) 'Yellow'

        # 精确根因提示:先探测 Postgres 端口,把「数据库未在线」这个最常见
        # 根因从笼统的超时里摘出来再报错。
        $pgTcpOk = Test-TcpPortOpen -Hostname $target.Host -Port $target.Port
        if (-not $pgTcpOk) {
            Write-Phase ("    Postgres : {0}:{1} 不可达(TCP 探测 {2}ms 超时)" -f $target.Host, $target.Port, 1500) 'Yellow'
            if ($target.Kind -eq 'local-managed') {
                Write-Phase '    → 根因大概率:本地 Postgres 容器(edb-postgres16)未运行。' 'Yellow'
                Write-Phase '      先 docker start edb-postgres16(或 scripts\start_postgres.ps1)再重跑。' 'Yellow'
            } else {
                Write-Phase "    → 外部 Postgres(host=$($target.Host):$($target.Port))不可达,请检查实例与网络后重跑。" 'Yellow'
            }
        } else {
            Write-Phase ("    Postgres : {0}:{1} 端口可达(数据库在线;监控服务未就绪是应用自身问题,见下方日志尾)" -f $target.Host, $target.Port) 'Yellow'
        }

        if (-not $monPidReused) {
            Write-Phase ("    进程 : PID={0} 存活 = {1}" -f $webPyPid, ($null -ne (Get-Process -Id $webPyPid -ErrorAction SilentlyContinue))) 'Yellow'
            if (Test-Path $MonitorLog) {
                Write-Phase '    最近日志尾:' 'Yellow'
                Get-Content $MonitorLog -Tail 40 -ErrorAction SilentlyContinue |
                    ForEach-Object { Write-Phase ("    $_") }
            }
        }
        Write-Phase '    不启动工作流(未就绪的服务不参与生产)。' 'Yellow'
        exit 22
    }
    Write-PhaseOk "监控服务健康(:$MonitorPort 就绪;只读,不触发工作流)"

    # -----------------------------------------------------------
    # Phase 0.7b:创建台 readiness(mandatory 闸门,-SkipPhase3 不得关闭)
    #   第15期 F-03/D:根路径 HTTP 200 证明不了创建台可用。这里分层检查
    #   /console、/api/console/config、history schema 与 Agent 配置,任一
    #   失败即 exit 29,不允许宣告启动成功。只输出允许展示的字段(不泄路径/凭据)。
    # -----------------------------------------------------------
    Write-Phase ''
    Write-Phase "Phase 0.7:创建台 readiness 检查(/console + config API + history schema + Agent 配置)" 'Cyan'

    $consoleUrl = "http://127.0.0.1:$MonitorPort/console"
    $configUrl  = "http://127.0.0.1:$MonitorPort/api/console/config"
    if (-not (Test-WebHealthy -Url $consoleUrl -TimeoutSec 5)) {
        Write-PhaseErr "创建台页面 GET /console 未返回 200 —— 不能宣告启动成功(readiness 失败)"
        exit 29
    }
    Write-PhaseOk "创建台页面 /console 200"

    $configPayload = $null
    try {
        $configResp = Invoke-WebRequest -Uri $configUrl -TimeoutSec 5 -UseBasicParsing -ErrorAction Stop
        if ($configResp.StatusCode -ne 200) { throw "HTTP $($configResp.StatusCode)" }
        $configPayload = $configResp.Content | ConvertFrom-Json
    } catch {
        Write-PhaseErr "创建台配置 API GET /api/console/config 不可用:$($_.Exception.Message)(readiness 失败)"
        exit 29
    }
    if ($null -eq $configPayload -or $configPayload.ok -ne $true) {
        Write-PhaseErr "创建台配置 API 返回 ok != true(readiness 失败)"
        exit 29
    }

    # 历史目录 schema:仅当本环境启用 HISTORY_CATALOG_ENABLED 时才要求 ready。
    # 生产默认启用(config.py=True);显式关闭时不检查,符合"历史目录启用时必须 true"契约。
    $historyEnabled = $true
    if ($null -ne $env:HISTORY_CATALOG_ENABLED) {
        $historyEnabled = @('1', 'true', 'yes', 'on') -contains $env:HISTORY_CATALOG_ENABLED.Trim().ToLowerInvariant()
    }
    if ($historyEnabled -and $configPayload.history_catalog_ready -ne $true) {
        Write-PhaseErr "历史目录 schema 未就绪(history_catalog_ready=$($configPayload.history_catalog_ready));请检查 Phase 0.59 迁移是否完成、DB 是否可用。不要关闭 HISTORY_CATALOG_ENABLED 绕过(readiness 失败)"
        exit 29
    }

    $gateCfg = $configPayload.gate
    $gateErr = if ($null -ne $gateCfg) { $gateCfg.config_error } else { $null }
    $gateAgent = if ($null -ne $gateCfg) { $gateCfg.default_agent } else { $null }
    if ($gateErr -or [string]::IsNullOrWhiteSpace([string]$gateAgent)) {
        Write-PhaseErr "创建台 Agent 配置不可用(default_agent=$gateAgent, config_error=$gateErr)(readiness 失败)"
        exit 29
    }
    Write-PhaseOk ("创建台配置就绪(default_agent={0}, history_catalog_ready={1})" -f $gateAgent, $configPayload.history_catalog_ready)

    # Agent launcher/MCode lock/CLI 可执行文件无模型预检(§5.8 推荐项,失败阻断)。
    if (-not (Test-Path -LiteralPath $ReadinessScript -PathType Leaf)) {
        Write-PhaseErr "找不到创建台就绪预检入口: $ReadinessScript(readiness 失败)"
        exit 29
    }
    & $VenvPy $ReadinessScript 2>&1 | ForEach-Object {
        $t = "$_"
        Write-Host "  $t" -ForegroundColor DarkGray
        Add-Content -Path $LogFile -Value "  $t" -Encoding UTF8 -ErrorAction SilentlyContinue
    }
    $readinessExit = $LASTEXITCODE
    if ($readinessExit -ne 0) {
        Write-PhaseErr "Agent/launcher 就绪预检失败(exit=$readinessExit);创建台可能能打开但无法真正创建任务(readiness 失败)"
        exit 29
    }
    Write-PhaseOk "Agent CLI/MCode lock 配置预检通过(无模型调用;不代表账号额度/真实推理已验证)"

    # 局域网访问提示(绑 0.0.0.0 后,同网段设备可直接打开)
    $lanIps = Get-LanIPv4Addresses
    if ($lanIps.Count -gt 0) {
        Write-Phase '' 'Cyan'
        Write-Phase "局域网访问(同一 Wi-Fi/网段内的其它设备):" 'Cyan'
        foreach ($ip in $lanIps) {
            Write-Phase ("    http://{0}:{1}/          (监控首页)" -f $ip, $MonitorPort) 'Cyan'
            Write-Phase ("    http://{0}:{1}/console  (创建台)" -f $ip, $MonitorPort) 'Cyan'
        }
    }

    # ===============================================================
    # Phase 2 — 按 WarmupProfile 分流(第15期)
    #   --skip-preflight:预检已在 Phase 0.58 做过,这里不能再跑第二遍。
    #   none:完全不调用 run_workflow.py、不构造命令、不设预热专用变量。
    # ===============================================================
    Write-Phase ''
    if ($WarmupProfile -eq 'none') {
        Write-Phase "Phase 2: SKIP —— WarmupProfile=none,不启动 run_workflow.py,不执行任何 LangGraph 预热节点,不触发 LLM" 'Yellow'
    } else {
    Write-Phase "Phase 2:端到端 invoke(run_workflow.py --production --skip-preflight,profile=$WarmupProfile)" 'Cyan'

    if (-not (Test-Path $VenvPy)) {
        Write-PhaseErr "找不到 .venv\Scripts\python.exe,请确认虚拟环境已就绪"
        exit 14
    }
    if (-not (Test-Path $RunScript)) {
        Write-PhaseErr "找不到 scripts\run_workflow.py"
        exit 15
    }

    # 注意:停在人工关卡(①/②/③)时 run_workflow.py **正常返回退出码 0**
    # (run_with_events 先落 run.interrupted 事件,恢复经 agent_gate resume 或
    # scripts\resume_workflow.py --checkpoint ① --value true 放行)。
    # 顺序写日志(单写者)+ 实时输出 + 保留全部行用于诊断。
    #
    # 2026-11-17 核验报告 P0:工作流 LLM 后端必须显式传递。run_workflow.py
    # 不读 CONSOLE_LLM_BACKEND(那是创建台 web 层的配置),不传 --llm-backend
    # 会静默使用 stub 假答案。full 走真实后端(mcode-cli);smoke 显式 stub,
    # 由子进程 CONSOLE_ALLOW_STUB=1 授权(run_workflow production 门禁 F-07)。
    $WorkflowLlmBackend = $env:CONSOLE_LLM_BACKEND
    if ([string]::IsNullOrWhiteSpace($WorkflowLlmBackend)) { $WorkflowLlmBackend = 'mcode-cli' }
    if ($WarmupProfile -eq 'smoke') { $WorkflowLlmBackend = 'stub' }
    Write-Phase ("    工作流 LLM 后端: {0}" -f $WorkflowLlmBackend) 'Cyan'

    # 预热专用引擎/关卡覆盖(2026-11-21 首修 + 2026-12-11 二次根因处置):
    #   预热 = 每次启动自动跑一条链。链上**两处**会启动浏览器:
    #     ① storyline_search_web_topic:mediacrawler 引擎 → MC 子进程带 --headless 0;
    #     ② storyline_login_gate(第14期新增,GC→login_gate→search_web_topic 强制入边):
    #        create_or_get 直接拉起 supervisor + 有头浏览器,再 open_platform_tabs
    #        打开 xhs/dy/ks/bili 首页 → 用户看到"启动就弹浏览器并打开抖音小红书"。
    #   处置:预热子进程同时设 engine=bing_html + STORYLINE_LOGIN_HUMAN_GATE=off,
    #   在 create_or_get 之前 no-op,不建 supervisor/Edge/标签页、不挂 interrupt。
    #   真实任务由 monitor 服务(Phase 0.6/0.7 早于此处启动)派生的 worker 发起,
    #   继承不到这些临时值 → 仍按 required + mediacrawler 走人工登录关卡。
    #   执行完立即删除(见下),exit 27 分支之前必已删除;finally(envBackup)再兜底一层。
    $env:STORYLINE_WEB_TOPIC_ENGINE = 'bing_html'
    $env:STORYLINE_LOGIN_HUMAN_GATE = 'off'
    Write-Phase "    预热覆盖: STORYLINE_WEB_TOPIC_ENGINE=bing_html, STORYLINE_LOGIN_HUMAN_GATE=off(仅预热子进程,零浏览器)" 'Cyan'

    # smoke 附加隔离变量(第15期 §4.4):只作用于本次 run_workflow 子进程。
    #   CONSOLE_ALLOW_STUB=1  显式授权 production 入口使用 Stub(受控 smoke)
    #   STORYLINE_ENABLE_WEB_TOPIC_EN=0  关闭英文检索(省时且少外部依赖)
    #   ASSEMBLY_QC_GATE_ENABLED=0       关闭 Assembly QC
    # 这些变量均已纳入 $envBackup,调用结束后恢复调用方原值。
    if ($WarmupProfile -eq 'smoke') {
        $env:CONSOLE_ALLOW_STUB = '1'
        $env:STORYLINE_ENABLE_WEB_TOPIC_EN = '0'
        $env:ASSEMBLY_QC_GATE_ENABLED = '0'
        Write-Phase "    smoke 隔离覆盖: CONSOLE_ALLOW_STUB=1, STORYLINE_ENABLE_WEB_TOPIC_EN=0, ASSEMBLY_QC_GATE_ENABLED=0(仅本次 smoke 子进程)" 'Cyan'
    }

    $pyOutput = @()
    & $VenvPy $RunScript `
        --production `
        --skip-preflight `
        --thread-id $EffectiveThreadId `
        --initial-state-json $StateJson `
        --llm-backend $WorkflowLlmBackend `
        2>&1 | ForEach-Object {
        $t = "$_"
        $pyOutput += $t
        Write-Host "  $t" -ForegroundColor DarkGray
        Add-Content -Path $LogFile -Value "  $t" -Encoding UTF8 -ErrorAction SilentlyContinue
    }
    $pyExit = $LASTEXITCODE

    # 无论成功/失败立即清除预热专用覆盖(必须在 exit 27 之前),防残留污染
    # 调用方会话里后续手动启动的任何 python 进程;异常中断由 finally(envBackup
    # 名单含本变量)兜底还原。
    Remove-Item Env:STORYLINE_WEB_TOPIC_ENGINE -ErrorAction SilentlyContinue
    Remove-Item Env:STORYLINE_LOGIN_HUMAN_GATE -ErrorAction SilentlyContinue
    Remove-Item Env:CONSOLE_ALLOW_STUB -ErrorAction SilentlyContinue
    Remove-Item Env:STORYLINE_ENABLE_WEB_TOPIC_EN -ErrorAction SilentlyContinue
    Remove-Item Env:ASSEMBLY_QC_GATE_ENABLED -ErrorAction SilentlyContinue

    if ($pyExit -eq 0) {
        Write-PhaseOk "run_workflow.py 退出码 0(跑完,或停在人工关卡等待放行 —— 用 agent_gate status 查看挂起关卡)"
    } else {
        Write-PhaseErr "run_workflow.py 退出码 $pyExit,日志最后 20 行:"
        Write-Phase ($pyOutput | Select-Object -Last 20) 'Yellow'
        exit 27
    }
    } # end Phase 2 smoke/full

    # ===============================================================
    # Phase 3 — 预热产物验收(仅 smoke/full,可 -SkipPhase3 跳过)
    #   none:无预热 run,不查旧 checkpoint/heartbeat/drafts 冒充本轮结果。
    # ===============================================================
    if ($WarmupProfile -eq 'none') {
        Write-Phase ''
        Write-Phase "Phase 3: N/A —— none 模式没有预热 run,不执行预热产物查询" 'Yellow'
    } elseif ($SkipPhase3) {
        Write-Phase ''
        Write-Phase "Phase 3 已跳过(-SkipPhase3;仅跳过预热产物验收,服务 readiness 不受影响)" 'Yellow'
        Write-Phase "启动完成。日志: $LogFile"
        exit 0
    }

    Write-Phase ''
    Write-Phase "Phase 3:验收记录(本次预热 thread=$EffectiveThreadId)" 'Cyan'

    # 验收只查本次有效预热 thread(smoke 为隔离 id,full 为 ThreadId)。
    # Python 片段读 THREAD_ID 环境变量,这里临时对齐到有效 thread(原值由 finally 还原)。
    $env:THREAD_ID = $EffectiveThreadId

    # 1) Postgres checkpoints 按 thread_id 计数
    Write-Phase "  [3.1] checkpoints 表 $EffectiveThreadId 记录数:"
    # 原生命令非零退出码不要当场抛异常 —— 关掉 PSNativeCommandUseErrorActionPreference,
    # 让下面的 $countExit 分支给出友好提示(否则此处直接 NativeCommandExitException)。
    $prevNativePref = $PSNativeCommandUseErrorActionPreference
    $PSNativeCommandUseErrorActionPreference = $false
    try {
        # 同步 psycopg:Windows 下 psycopg 异步只支持 Selector 事件循环,asyncio.run 默认是
        # ProactorEventLoop 会直接报错(2026-09 提交 8b42830f 引入,2026-10-29 修复)。
        $pyCount = & $VenvPy -c @"
import os, sys
try:
    import psycopg
except ImportError:
    print('psycopg 未安装,未验收(可选依赖)')
    sys.exit(0)
try:
    tid = os.environ['THREAD_ID']
    # 续跑的 checkpoint 可能落在 psycopg 把 bytes 写进 TEXT 列产生的 '\x<hex>' thread_id 下,
    # 两套都要数,否则只查文本 thread_id 会漏掉续跑数据。
    tid_hex = '\\x' + tid.encode('utf-8').hex()
    def label(v):
        # 本机 Postgres 容器是 SQL_ASCII 编码,psycopg 会把 TEXT 列返回成 bytes
        s = v.decode('utf-8', 'replace') if isinstance(v, bytes) else str(v)
        if s.startswith('\\x'):
            try:
                return bytes.fromhex(s[2:]).decode('utf-8') + ' (hex)'
            except Exception:
                pass
        return s
    with psycopg.connect(os.environ['POSTGRES_URI']) as c:
        with c.cursor() as cur:
            cur.execute("SELECT COUNT(*) FROM checkpoints WHERE thread_id = %s", (tid,))
            (n_text,) = cur.fetchone()
            cur.execute("SELECT COUNT(*) FROM checkpoints WHERE thread_id = %s", (tid_hex,))
            (n_hex,) = cur.fetchone()
            print(f'checkpoints: {n_text + n_hex}  (文本 thread_id={n_text}, 续跑 hex thread_id={n_hex})')
            cur.execute("SELECT thread_id, COUNT(*) FROM checkpoints GROUP BY thread_id ORDER BY 2 DESC")
            for r in cur.fetchall():
                print(f'  - thread {label(r[0])}: {r[1]}')
except Exception as e:
    print(f'查询失败: {e}', file=sys.stderr)
    sys.exit(1)
"@ 2>&1
        $countExit = $LASTEXITCODE
    } finally {
        $PSNativeCommandUseErrorActionPreference = $prevNativePref
    }
    Write-SubProcessOutput -Lines $pyCount -Prefix '    '
    if ($countExit -ne 0) {
        Write-PhaseErr "验收未完成:checkpoint 查询失败(退出码 $countExit)"
        Write-Phase "    请检查 Postgres 连通性与 $env:POSTGRES_URI(脱敏: $maskedUri)" 'Yellow'
        exit 25
    }

    # 2) heartbeat.txt 时间戳
    $hbPath = 'C:\ProgramData\VideoWorkflow\heartbeat.txt'
    if (Test-Path $hbPath) {
        $hb = Get-Content $hbPath -Raw
        Write-Phase ("  [3.2] heartbeat.txt: {0}" -f $hb.Trim())
    } else {
        Write-Phase "  [3.2] heartbeat.txt 不存在(可能 invoke 未跑到 node_05)" 'Red'
    }

    # 3) outputs\{effective_thread_id}\
    $outDir = Join-Path $RepoRoot ("outputs\{0}" -f $EffectiveThreadId)
    if (Test-Path $outDir) {
        Write-Phase ("  [3.3] outputs\{0}\ 内容:" -f $EffectiveThreadId)
        Get-ChildItem $outDir -Force | Select-Object Name, Length | Format-Table | Out-String -Width 200 | ForEach-Object { Write-Phase ("    $_") }
    } else {
        Write-Phase ("  [3.3] outputs\{0}\ 未创建" -f $EffectiveThreadId) 'Yellow'
    }

    # 4) drafts\default\ 与 drafts\snapshots\snapshot2\
    $defaultDraft = Join-Path $RepoRoot 'drafts\default'
    $snap2         = Join-Path $RepoRoot 'drafts\snapshots\snapshot2'
    Write-Phase ('  [3.4] drafts\default\ : ' + ($(if (Test-Path (Join-Path $defaultDraft 'draft_content.json')) { 'draft_content.json 存在' } else { '缺失' })))
    Write-Phase ('  [3.4] drafts\snapshots\snapshot2\ : ' + ($(if (Test-Path $snap2) { '存在' } else { '缺失' })))

    # ===============================================================
    # 收尾
    # ===============================================================
    Write-Phase ''
    Write-Phase ('=' * 60) 'Magenta'
    Write-Phase "一键启动完成" 'Green'
    Write-Phase ("完整日志: {0}" -f $LogFile) 'Cyan'
    $lanIps = Get-LanIPv4Addresses
    if ($lanIps.Count -gt 0) {
        $lanUrls = ($lanIps | ForEach-Object { "http://$($_):$MonitorPort/console" }) -join '   '
        Write-Phase ("局域网访问(创建台): {0}" -f $lanUrls) 'Cyan'
    }
    Write-Phase ('=' * 60) 'Magenta'
    exit 0
}
finally {
    # 还原环境变量(不污染调用方 PowerShell 会话)
    foreach ($name in $envBackup.Keys) {
        $old = $envBackup[$name]
        if ($null -eq $old) {
            [Environment]::SetEnvironmentVariable($name, $null, 'Process')
        } else {
            [Environment]::SetEnvironmentVariable($name, $old, 'Process')
        }
    }
}
