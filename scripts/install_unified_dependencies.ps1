#requires -Version 7.0
<#
.SYNOPSIS
    向仓库根统一 venv(.venv,Python 3.13)安装/校验 AVE + MediaCrawler 全部依赖。

.DESCRIPTION
    2026-12-19 §10 统一虚拟环境:MC 从原独立 3.11 venv 迁入仓库根 .venv,
    不再保留 vendor/MediaCrawler/.venv。本脚本是唯一的依赖安装入口:

    - 安装目标:<repo>/.venv(主 venv,sys.executable 即子进程统一解释器);
    - 依赖单一真相:<repo>/requirements.txt(AVE 钉版 + MC 独有依赖收敛后清单;
      MC 独有依赖钉到实测版本且仅 Windows 安装,pyproject.toml dependencies
      同步声明同一组版本);
    - 解释器版本校验:须落在 pyproject.toml 的 requires-python 范围内,且不低于
      mediacrawler_client.MC_MIN_UNIFIED_PYTHON;
    - 安装后强制 pip check(无新增 broken)与安装预检冒烟:直接调用生产同一份
      mediacrawler_client.preflight_install()(统一解释器冒烟 = MC 入口脚本 import
      闭包依赖导入 + JS 运行时),与任务运行期、start_production.ps1 启动诊断同口径,
      不在本脚本内联第二份 import 清单(2026-12-20 之前内联的 config/httpx/playwright
      只覆盖闭包里的 1 个依赖,已经漂移);
    - 冒烟在 MC 根目录下执行(cwd=MC 根),确保 ``import config`` 解析到 MC 的
      config/ 而非 AVE 根 config.py —— sys.path 隔离由 vendor 子目录保证。

    运行环境:须用 pwsh 7(文件首行 #requires -Version 7.0)。本文件为 UTF-8 含 BOM,
    系统自带的 Windows PowerShell 5.1 能正确解析并给出明确的 "#requires" 拒绝信息,
    不要用 powershell.exe 执行。

    本脚本只装依赖,不修改数据库、不启停服务。

.PARAMETER IndexUrl
    PyPI 镜像源,默认清华源。国内源无需代理。

.PARAMETER ForceReinstall
    对 requirements.txt 全部包强制重装(默认仅补齐缺失/版本不符者)。

.EXAMPLE
    pwsh -File scripts/install_unified_dependencies.ps1

.NOTES
    禁止引入 torch / torchaudio / moviepy(ADR-001 进程隔离,不入主环境)。
#>
[CmdletBinding()]
param(
    [string]$IndexUrl = 'https://pypi.tuna.tsinghua.edu.cn/simple',
    [switch]$ForceReinstall
)

$ErrorActionPreference = 'Stop'
# 原生命令写 stderr 不应被当作 terminating error(需读取 pip 输出与退出码)。
if (Get-Variable -Name PSNativeCommandUseErrorActionPreference -Scope Global -ErrorAction SilentlyContinue) {
    $PrevNativePref = $PSNativeCommandUseErrorActionPreference
    $PSNativeCommandUseErrorActionPreference = $false
}

function Write-Step { param([string]$Msg) Write-Host "[install-unified] $Msg" -ForegroundColor Cyan }
function Write-Ok   { param([string]$Msg) Write-Host "[install-unified] OK  $Msg" -ForegroundColor Green }
function Write-Err  { param([string]$Msg) Write-Host "[install-unified] ERR $Msg" -ForegroundColor Red }

try {
    $RepoRoot = (Resolve-Path -LiteralPath (Join-Path $PSScriptRoot '..')).Path
    $VenvPy = Join-Path $RepoRoot '.venv\Scripts\python.exe'
    $McRoot = Join-Path $RepoRoot 'vendor' 'MediaCrawler'
    $Requirements = Join-Path $RepoRoot 'requirements.txt'

    if (-not (Test-Path -LiteralPath $VenvPy -PathType Leaf)) {
        throw "统一 venv 不存在:$VenvPy(先执行 python -m venv .venv)"
    }
    if (-not (Test-Path -LiteralPath $Requirements -PathType Leaf)) {
        throw "依赖清单不存在:$Requirements"
    }
    if (-not (Test-Path -LiteralPath (Join-Path $McRoot 'main.py') -PathType Leaf)) {
        throw "内嵌 MC 源码不完整:$McRoot(缺 main.py)"
    }
    Write-Step "统一解释器:$VenvPy"
    Write-Step "依赖清单:$Requirements"
    Write-Step "MC 根目录:$McRoot"

    # 0) 解释器版本校验(2026-12-20):统一 venv 同时承载 AVE 与 MC,版本必须落在
    #    pyproject.toml 的 requires-python 范围内,且不低于 MC 的下限
    #    (mediacrawler_client.MC_MIN_UNIFIED_PYTHON)。两处都是单一真相,这里不另写版本号。
    $verPy = @'
import json, re, sys, tomllib
from pathlib import Path
repo = Path(sys.argv[1])
sys.path.insert(0, str(repo))
from storyline_capabilities import mediacrawler_client as mc
version = "%d.%d.%d" % sys.version_info[:3]
major_minor = (sys.version_info.major, sys.version_info.minor)
spec = tomllib.loads((repo / "pyproject.toml").read_text(encoding="utf-8"))["project"]["requires-python"]
problems = []
low = re.search(r">=\s*(\d+)\.(\d+)", spec)
high = re.search(r"<\s*(\d+)\.(\d+)", spec)
if low and major_minor < (int(low.group(1)), int(low.group(2))):
    problems.append("below project minimum in pyproject.toml (%s)" % spec)
if high and major_minor >= (int(high.group(1)), int(high.group(2))):
    problems.append("outside project range in pyproject.toml (%s)" % spec)
if major_minor < mc.MC_MIN_UNIFIED_PYTHON:
    problems.append("below MediaCrawler minimum %d.%d" % mc.MC_MIN_UNIFIED_PYTHON)
sys.stdout.write(json.dumps({"version": version, "project_spec": spec, "problems": problems}))
'@
    Write-Step '解释器版本校验(pyproject.toml requires-python + MediaCrawler 下限)'
    $verOut = @(& $VenvPy -c $verPy $RepoRoot 2>&1 | ForEach-Object { "$_" })
    if ($LASTEXITCODE -ne 0) {
        throw "统一 venv 解释器不可用或源码不完整(exit=$LASTEXITCODE):$($verOut -join ' ')"
    }
    $ver = (($verOut | Where-Object { $_.Trim() } | Select-Object -Last 1) | ConvertFrom-Json)
    if (@($ver.problems).Count -gt 0) {
        throw ("统一 venv 的 Python 版本不符合要求:当前 {0};{1}" -f $ver.version, (@($ver.problems) -join '; '))
    }
    Write-Ok ("统一解释器可用:Python {0}(项目要求 {1})" -f $ver.version, $ver.project_spec)

    # 1) 安装依赖(单一真相 requirements.txt)。
    $pipArgs = @('-m', 'pip', 'install', '-i', $IndexUrl, '-r', $Requirements)
    if ($ForceReinstall) { $pipArgs += '--force-reinstall' }
    Write-Step ("pip install -r requirements.txt" + $(if ($ForceReinstall) { ' --force-reinstall' } else { '' }))
    & $VenvPy @pipArgs 2>&1 | ForEach-Object { Write-Host ("  " + $_) }
    $installRc = $LASTEXITCODE
    if ($installRc -ne 0) {
        throw "pip install 失败(exit=$installRc)。若为删除保护/构建清理拦截,请在无 safe-delete 守卫的终端重试。"
    }
    Write-Ok 'pip install 完成'

    # 2) pip check:无"新增" broken 依赖。
    #    项目存在任务前遗留的传递依赖告警(scenedetect 缺 platformdirs / 用 headless
    #    发行版、langchain 1.2.18 要求 langgraph<1.2.0 但主链钉 1.2.9),均非 MC 依赖
    #    合并引入,且按 ADR-001(禁 torch 系)与主链版本决策不改。对这些已知项放行,
    #    只对任何"新" broken 阻断。
    Write-Step 'pip check'
    $checkLines = @(& $VenvPy -m pip check 2>&1)
    $checkRc = $LASTEXITCODE
    $newBroken = @(
        $checkLines | Where-Object {
            $line = [string]$_
            if ($line -match 'Ignoring invalid distribution') { return $false }
            if ($line -match 'scenedetect') { return $false }
            if ($line -match 'langchain' -and $line -match 'langgraph') { return $false }
            return ($line.Trim().Length -gt 0)
        }
    )
    if ($checkLines.Count -gt 0) {
        $checkLines | ForEach-Object { Write-Host ("  " + $_) }
    }
    if ($checkRc -ne 0 -and $newBroken.Count -gt 0) {
        throw "pip check 报新增 broken 依赖(exit=$checkRc):$($newBroken -join ' | ')"
    }
    if ($newBroken.Count -eq 0 -and $checkLines.Count -gt 0) {
        Write-Host '  (上述均为任务前已知遗留告警,与 MC 依赖合并无关,已放行)' -ForegroundColor DarkGray
    }
    Write-Ok 'pip check 通过(无新增 broken)'

    # 3) 安装预检冒烟(2026-12-20):直接调用生产同一份 mc.preflight_install() ——
    #    根目录/main.py/两条入口脚本 + 统一解释器冒烟(版本下限 + MC 入口脚本 import
    #    闭包依赖导入 + JS 运行时),与任务运行期、start_production.ps1 启动诊断同口径。
    #    cwd 由函数自己设为 MC 根,保证 import config 解析到 MC 的 config/。
    $preflightPy = @'
import json, sys
from pathlib import Path
repo = Path(sys.argv[1])
sys.path.insert(0, str(repo))
from storyline_capabilities import mediacrawler_client as mc
root = repo / "vendor" / "MediaCrawler"
ok, code, message = mc.preflight_install(str(root), require_login_script=True, require_session_script=True)
sys.stdout.write(json.dumps({"ok": ok, "failure_code": code, "message": message, "smoke_imports": len(mc.MC_SMOKE_IMPORTS)}))
'@
    Write-Step '安装预检冒烟(mc.preflight_install:入口闭包依赖导入 + JS 运行时,cwd=MC 根)'
    $pfOut = @(& $VenvPy -c $preflightPy $RepoRoot 2>&1 | ForEach-Object { "$_" })
    if ($LASTEXITCODE -ne 0) {
        throw "安装预检冒烟执行失败(exit=$LASTEXITCODE):$($pfOut -join ' ')"
    }
    $pf = (($pfOut | Where-Object { $_.Trim() } | Select-Object -Last 1) | ConvertFrom-Json)
    if (-not $pf.ok) {
        throw "安装预检冒烟未通过[$($pf.failure_code)]:$($pf.message)"
    }
    Write-Ok ("统一 venv 冒烟通过:{0} 个模块可导入(config + MC 入口闭包依赖),JS 运行时可用" -f $pf.smoke_imports)
    Write-Host '子进程解释器已统一为 sys.executable;vendor/MediaCrawler/.venv 不再需要。' -ForegroundColor DarkGray
}
catch {
    Write-Err $_.Exception.Message
    exit 1
}
finally {
    if (Get-Variable -Name PrevNativePref -Scope Local -ErrorAction SilentlyContinue) {
        $PSNativeCommandUseErrorActionPreference = $PrevNativePref
    }
}
