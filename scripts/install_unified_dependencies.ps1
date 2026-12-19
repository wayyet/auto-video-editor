<#
.SYNOPSIS
    向仓库根统一 venv(.venv,Python 3.13)安装/校验 AVE + MediaCrawler 全部依赖。

.DESCRIPTION
    2026-12-19 §10 统一虚拟环境:MC 从原独立 3.11 venv 迁入仓库根 .venv,
    不再保留 vendor/MediaCrawler/.venv。本脚本是唯一的依赖安装入口:

    - 安装目标:<repo>/.venv(主 venv,sys.executable 即子进程统一解释器);
    - 依赖单一真相:<repo>/requirements.txt(AVE 钉版 + MC 独有依赖收敛后清单);
    - 安装后强制 pip check(无 broken)与导入冒烟(config/httpx/playwright +
      MC 关键依赖),与 mediacrawler_client._PY_SMOKE_CODE 口径一致;
    - 冒烟在 MC 根目录下执行(cwd=MC 根),确保 ``import config`` 解析到 MC 的
      config/ 而非 AVE 根 config.py —— sys.path 隔离由 vendor 子目录保证。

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

    # 3) 导入冒烟:cwd=MC 根,统一解释器下 import config/httpx/playwright +
    #    MC 关键依赖,口径与 mediacrawler_client._PY_SMOKE_CODE 一致。
    $smoke = @'
import json, sys
info = {"version": list(sys.version_info[:2])}
try:
    import config, httpx, playwright
    info["deps_ok"] = True
except Exception as exc:
    info["deps_ok"] = False
    info["deps_error"] = (type(exc).__name__ + ": " + str(exc))[:200]
sys.stdout.write(json.dumps(info) + chr(10))
'@
    Write-Step '导入冒烟(config / httpx / playwright,cwd=MC 根)'
    Push-Location -LiteralPath $McRoot
    try {
        $smokeOut = & $VenvPy -c $smoke 2>&1
        $smokeRc = $LASTEXITCODE
    } finally {
        Pop-Location
    }
    if ($smokeRc -ne 0) {
        throw "导入冒烟失败(exit=$smokeRc):$smokeOut"
    }
    $payload = $smokeOut | ConvertFrom-Json
    if (-not $payload.deps_ok) {
        throw "导入冒烟 deps_ok=False:$($payload.deps_error)"
    }
    Write-Ok ("统一 venv 冒烟通过:Python {0}.{1},config/httpx/playwright 可导入" -f $payload.version[0], $payload.version[1])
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
