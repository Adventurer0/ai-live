param([switch]$NoBrowser)

$ErrorActionPreference = "Continue"

# 部署根目录：默认取本脚本所在目录，可用环境变量 DIGILIVE_ROOT 覆盖。
$root = if ($env:DIGILIVE_ROOT) { $env:DIGILIVE_ROOT } else { $PSScriptRoot }
$controller = Join-Path $root "controller"
$logs = Join-Path $root "logs"

# Python 解释器：优先环境变量 $env:PYTHON，未设置则用 PATH 里的 python。
$python = if ($env:PYTHON) { $env:PYTHON } else { "python" }
if (-not (Test-Path $python) -and -not (Get-Command $python -ErrorAction SilentlyContinue)) {
    Write-Host "未找到 Python。请安装 Python 3 并加入 PATH，或设置环境变量 PYTHON 指向解释器。" -ForegroundColor Red
    exit 1
}
New-Item -ItemType Directory -Force -Path $logs | Out-Null

function Test-Port([int]$Port) {
    try {
        $c = Get-NetTCPConnection -LocalPort $Port -State Listen -ErrorAction Stop
        return ($null -ne $c)
    } catch {
        $line = netstat -ano | Select-String ":$Port\s+.*LISTENING"
        return ($null -ne $line)
    }
}

function Wait-Port([int]$Port, [int]$Seconds) {
    for ($i = 0; $i -lt $Seconds; $i++) {
        if (Test-Port $Port) { return $true }
        Start-Sleep -Seconds 1
    }
    return $false
}

Write-Host "DigiLive 启动检查..."
if (-not (Test-Port 8010)) {
    Write-Host "启动数字人引擎（8010，首次加载约 30-60 秒）..."
    $engineExe = Join-Path $root "tools\LocalEngine.exe"
    if (-not (Test-Path $engineExe)) {
        Write-Host "未找到引擎 $engineExe —— 本仓库只含控制台源码，引擎需另行部署。" -ForegroundColor Yellow
    } else {
        Start-Process -WindowStyle Normal -FilePath $engineExe -ArgumentList "2" -WorkingDirectory $root
        if (-not (Wait-Port 8010 120)) {
            Write-Host "引擎 8010 未在 120 秒内就绪，请查看引擎窗口里的报错。"
        }
    }
} else {
    Write-Host "引擎 8010 已在运行。"
}

if (-not (Test-Port 8030)) {
    Write-Host "启动直播控制器（8030）..."
    Start-Process -WindowStyle Hidden -FilePath $python `
        -ArgumentList "-m", "ctl.main", "--port", "8030" `
        -WorkingDirectory $controller `
        -RedirectStandardOutput (Join-Path $logs "controller-start.out") `
        -RedirectStandardError (Join-Path $logs "controller-start.err")
    if (-not (Wait-Port 8030 30)) {
        Write-Host "控制器 8030 启动失败，查看 logs\controller-start.err。"
        exit 1
    }
} else {
    Write-Host "控制器 8030 已在运行。"
}

$url = "http://127.0.0.1:8030/control.html"
Write-Host ""
Write-Host "控制台：$url"
Write-Host "登录口令：$controller\data\operator-password.txt"
Write-Host "首次登录后点“打开舞台（给 OBS）”，再点“开始播放”。"

if (-not $NoBrowser) {
    Start-Process $url
}
