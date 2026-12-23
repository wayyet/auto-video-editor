# =============================================================================
#  OpenStoryline · Windows 资源下载脚本（替代官方仅限 Linux/Mac 的 download.sh）
#  作用：下载并解压 models.zip 与 resource.zip 到正确目录。
#  用法（2026-11-01 扁平化后，在仓库根目录）：
#        powershell -ExecutionPolicy Bypass -File .\scripts\download_resources.ps1
#  资源解压到仓库根 resource/，模型解压到仓库根 .storyline\models\；
#  仓库根由 $PSScriptRoot 推导（脚本并入根 scripts/ 后不再依赖调用方 CWD）。
# =============================================================================

param(
    [string]$PrecheckZip = "",
    [string]$RepoRoot = ""
)

$ErrorActionPreference = "Stop"
if (-not $RepoRoot) { $RepoRoot = Split-Path -Parent $PSScriptRoot }

# 第18期:OpenStoryline resource.zip 解压冲突保护。
# 项目 resource/ 同时承载剪映资源归档(artistEffect/effect/注册表/事务目录),
# 下载脚本解压前必须检查 zip 清单,发现受保护路径时拒绝使用 -Force 覆盖。
function Get-ResourceZipProtectedConflicts {
    param([Parameter(Mandatory = $true)][string]$ZipPath)
    Add-Type -AssemblyName System.IO.Compression.FileSystem
    $protectedPrefixes = @(
        "artistEffect/", "effect/", "bgms/", "fonts/",
        ".staging/", ".transactions/"
    )
    $protectedFiles = @(
        "resource_registry.json", "resource_registry.md", ".sync.lock"
    )
    $conflicts = New-Object System.Collections.Generic.List[string]
    $resolved = (Resolve-Path -LiteralPath $ZipPath).Path
    $archive = [System.IO.Compression.ZipFile]::OpenRead($resolved)
    try {
        foreach ($entry in $archive.Entries) {
            $rel = ($entry.FullName -replace '\\', '/').TrimStart('./')
            if (-not $rel -or $rel.EndsWith('/')) { continue }
            $variants = @($rel)
            if ($rel.StartsWith('resource/')) { $variants += $rel.Substring(9) }
            foreach ($v in $variants) {
                $hit = $false
                foreach ($prefix in $protectedPrefixes) {
                    if ($v.StartsWith($prefix, [System.StringComparison]::OrdinalIgnoreCase)) {
                        $hit = $true
                        break
                    }
                }
                if (-not $hit) {
                    foreach ($file in $protectedFiles) {
                        if ($v -ieq $file) { $hit = $true; break }
                    }
                }
                if ($hit) { $conflicts.Add($rel); break }
            }
        }
    } finally {
        $archive.Dispose()
    }
    return @($conflicts | Sort-Object -Unique)
}

if ($PrecheckZip) {
    $conflicts = @(Get-ResourceZipProtectedConflicts -ZipPath $PrecheckZip)
    if ($conflicts.Count -gt 0) {
        Write-Host "[!] 资源包包含受保护的剪映归档路径，拒绝解压覆盖：" -ForegroundColor Red
        $conflicts | ForEach-Object { Write-Host "    $_" -ForegroundColor Red }
        exit 2
    }
    Write-Host "[OK] 资源包前置检查通过：未包含剪映归档保护路径" -ForegroundColor Green
    exit 0
}

Set-Location $RepoRoot
$base = "https://image-url-2-feature-1251524319.cos.ap-shanghai.myqcloud.com/openstoryline"

Write-Host "[i] 准备目录 .storyline / resource ..." -ForegroundColor Blue
New-Item -ItemType Directory -Force -Path ".storyline" | Out-Null
New-Item -ItemType Directory -Force -Path ".storyline\models" | Out-Null
New-Item -ItemType Directory -Force -Path "resource" | Out-Null

function Get-Zip($url, $out) {
    if (Test-Path $out) { Write-Host "[i] 已存在，跳过下载: $out" -ForegroundColor Yellow; return }
    Write-Host "[i] 下载 $url" -ForegroundColor Blue
    # 用 Windows 自带 curl.exe（比 Invoke-WebRequest 快很多，适合大文件）
    curl.exe -L --fail -o $out $url
    if ($LASTEXITCODE -ne 0) { throw "下载失败: $url" }
}

# 1) 模型 → .storyline\models\
Get-Zip "$base/models.zip" ".storyline\models.zip"
Write-Host "[i] 解压 models.zip → .storyline\models\" -ForegroundColor Blue
Expand-Archive -Path ".storyline\models.zip" -DestinationPath ".storyline\models" -Force
Remove-Item ".storyline\models.zip" -Force

# 2) 资源 → resource\
Get-Zip "$base/resource.zip" ".storyline\resource.zip"
$zipConflicts = @(Get-ResourceZipProtectedConflicts -ZipPath ".storyline\resource.zip")
if ($zipConflicts.Count -gt 0) {
    throw "resource.zip 包含受保护的剪映资源归档路径，已中止解压（不覆盖 project resource）：$($zipConflicts -join ', ')"
}
Write-Host "[i] 解压 resource.zip → resource\" -ForegroundColor Blue
Expand-Archive -Path ".storyline\resource.zip" -DestinationPath "resource" -Force
Remove-Item ".storyline\resource.zip" -Force

# 3) Web UI 图标（非必需，失败不影响主流程）
$webBase = "https://image-url-2-feature-1251524319.cos.ap-shanghai.myqcloud.com/zailin/datasets/open_storyline"
$files = @("brand_black.png","brand_white.png","logo.png","dice.png","github.png","node_map.png","user_guide.png")
if (Test-Path "web\static") {
    foreach ($f in $files) {
        try { curl.exe -L --fail -s -o "web\static\$f" "$webBase/$f" } catch { Write-Host "[!] 跳过 $f" -ForegroundColor Yellow }
    }
}

# 4) 自检关键模型文件是否就位
$weights = ".storyline\models\transnetv2-pytorch-weights.pth"
if (Test-Path $weights) {
    Write-Host "[OK] 镜头分割模型已就位: $weights" -ForegroundColor Green
    Write-Host "[i] TransNetV2 已接入运行时（2026-11-08 选项C）：storyline_capabilities/split_shots.py" -ForegroundColor Blue
    Write-Host "    主 venv 进程内推理，需 torch（仅 CPU 轮即可）；STORYLINE_SPLIT_SHOTS_DETECTOR 控制检测器。" -ForegroundColor Blue
} else {
    Write-Host "[!] 未找到 $weights —— 解压目录可能多套了一层，请到 .storyline\models 下确认实际路径，" -ForegroundColor Yellow
    Write-Host "    必要时把 .pth 文件移到 .storyline\models\ 下（仓库约定模型目录；config.toml 已于 2026-11-04 作废删除，" -ForegroundColor Yellow
    Write-Host "    缺权重时切镜自动回退帧差版，原因见监控事件流 TRANSNET_FALLBACK）。" -ForegroundColor Yellow
}
Write-Host ""
Write-Host "[✓] 资源下载完成。下一步: pip install -r requirements.txt" -ForegroundColor Green
