#requires -Version 7.0
<#
.SYNOPSIS
    [已废弃/兼容转发] 转发到 scripts/install_unified_dependencies.ps1(须用 pwsh 7 执行)。

.DESCRIPTION
    2026-12-19 §10 将双 venv 合并为统一 venv 后,本脚本不再维护独立的
    "内嵌 MC 3.11 venv"安装逻辑。原来的 uv sync --python 3.11 / -Force 重建
    内嵌 .venv 分支已整体移除 —— 那些操作会重新创建已废弃的独立环境。

    现在依赖单一真相是仓库根 requirements.txt(AVE + MC 收敛后清单),安装目标
    是统一 venv(<repo>/.venv)。本文件仅作薄封装,转发到新脚本,以防外部调用
    旧路径时断裂;新调用请直接使用 install_unified_dependencies.ps1。

    2026-12-20:文件首行加 #requires -Version 7.0(转发目标同样要求 pwsh 7),
    并保存为 UTF-8 含 BOM,系统自带的 PowerShell 5.1 下会给出明确的拒绝信息。

.PARAMETER Force
    兼容旧参数:转发为 -ForceReinstall(强制重装 requirements.txt 全部包)。
    注意:不再有"删除并重建内嵌 .venv"的语义。

.EXAMPLE
    pwsh -File scripts/install_unified_dependencies.ps1
#>
[CmdletBinding()]
param(
    [switch]$Force
)

$ErrorActionPreference = 'Stop'
$Unified = Join-Path $PSScriptRoot 'install_unified_dependencies.ps1'
if (-not (Test-Path -LiteralPath $Unified -PathType Leaf)) {
    Write-Host "[install-mc] ERR 未找到统一安装脚本:$Unified" -ForegroundColor Red
    exit 1
}
Write-Host '[install-mc] 本脚本已废弃(§10 统一 venv),转发到 install_unified_dependencies.ps1' -ForegroundColor Yellow
if ($Force) {
    & $Unified -ForceReinstall
} else {
    & $Unified
}
exit $LASTEXITCODE
