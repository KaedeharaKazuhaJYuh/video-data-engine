param(
    [string]$Token = "",
    [string]$Owner = "",
    [string]$Repo = "",
    [string]$Visibility = ""
)

# 一键把本仓库发布到 Gitee（Windows）
# 用法：双击 一键提交到Gitee.cmd；或
#   powershell -ExecutionPolicy Bypass -File scripts/push-to-gitee.ps1
# 非交互：-Token <令牌> [-Repo 名称] [-Visibility private|public]

$ErrorActionPreference = "Stop"
[Console]::OutputEncoding = [System.Text.Encoding]::UTF8

$repoRoot = Split-Path -Parent $PSScriptRoot
$publisher = Join-Path $PSScriptRoot "gitee_publish.mjs"

function Find-Node {
    $cmd = Get-Command node -ErrorAction SilentlyContinue
    if ($cmd) { return $cmd.Source }
    $candidates = @(
        "C:\Users\harri\.dsh\dsh-runtimes\dsh-primary-runtime\dependencies\node\bin\node.exe",
        "$env:LOCALAPPDATA\Programs\nodejs\node.exe",
        "C:\Program Files\nodejs\node.exe"
    )
    foreach ($c in $candidates) { if (Test-Path $c) { return $c } }
    return $null
}

$node = Find-Node
if (-not $node) {
    Write-Host "未找到 Node.js。请先安装 Node.js（https://nodejs.org），或使用网页上传方式（见 docs/05-交付说明.md）。" -ForegroundColor Red
    exit 1
}

Write-Host ""
Write-Host "==============================================" -ForegroundColor Cyan
Write-Host "  将课题成果一键发布到 Gitee" -ForegroundColor Cyan
Write-Host "==============================================" -ForegroundColor Cyan
Write-Host ""
Write-Host "准备工作（只需一次）：" -ForegroundColor Yellow
Write-Host "  1. 打开 https://gitee.com 并登录"
Write-Host "  2. 右上角头像 → 设置 → 安全设置 → 私人令牌 → 生成新令牌"
Write-Host "  3. 勾选 projects（仓库读写）和 user_info，提交后复制令牌"
Write-Host ""

$plain = $Token
if ([string]::IsNullOrWhiteSpace($plain)) {
    $secure = Read-Host "请粘贴私人令牌（输入不显示）" -AsSecureString
    $bstr = [Runtime.InteropServices.Marshal]::SecureStringToBSTR($secure)
    try {
        $plain = [Runtime.InteropServices.Marshal]::PtrToStringBSTR($bstr)
    } finally {
        [Runtime.InteropServices.Marshal]::ZeroFreeBSTR($bstr)
    }
}
if ([string]::IsNullOrWhiteSpace($plain)) {
    Write-Host "令牌为空，已取消。" -ForegroundColor Red
    exit 1
}

if ([string]::IsNullOrWhiteSpace($Repo)) {
    $Repo = Read-Host "仓库名（回车使用 video-data-engine）"
    if ([string]::IsNullOrWhiteSpace($Repo)) { $Repo = "video-data-engine" }
}

$privateFlag = "true"
if ([string]::IsNullOrWhiteSpace($Visibility)) {
    $choice = Read-Host "仓库可见性：1=私有（默认）  2=公开"
    if ($choice -eq "2") { $privateFlag = "false" }
} elseif ($Visibility -eq "2" -or $Visibility -eq "public") {
    $privateFlag = "false"
}

Write-Host ""
Write-Host "开始上传，请稍候…" -ForegroundColor Green
Write-Host ""

$nodeArgs = @($publisher, "--token", $plain, "--repo", $Repo, "--private", $privateFlag, "--dir", $repoRoot)
if (-not [string]::IsNullOrWhiteSpace($Owner)) { $nodeArgs += @("--owner", $Owner) }
& $node @nodeArgs
$code = $LASTEXITCODE

if ($code -eq 0) {
    $urlFile = Join-Path $env:TEMP "vde_gitee_url.txt"
    if (Test-Path $urlFile) {
        $url = (Get-Content $urlFile -Raw).Trim()
        Write-Host ""
        Write-Host "发布成功：$url" -ForegroundColor Green
        Start-Process $url
    } else {
        Write-Host ""
        Write-Host "发布成功。请到 Gitee 个人主页查看仓库。" -ForegroundColor Green
    }
} else {
    Write-Host ""
    Write-Host "发布失败，请检查网络、令牌权限，或改用网页上传方式（docs/05-交付说明.md）。" -ForegroundColor Red
}
exit $code
