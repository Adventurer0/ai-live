# 启动 DigiLive 商品直播控制器（仅标准库，无需 pip）
# Python 解释器优先取环境变量 $env:PYTHON，未设置则用 PATH 里的 python。
$ErrorActionPreference = 'Stop'
$root = Split-Path -Parent $MyInvocation.MyCommand.Path
$py = if ($env:PYTHON) { $env:PYTHON } else { 'python' }
Set-Location $root
$port = if ($env:CTL_PORT) { $env:CTL_PORT } else { '8030' }
$engine = if ($env:CTL_ENGINE) { $env:CTL_ENGINE } else { 'http://127.0.0.1:8010' }
$busy = Get-NetTCPConnection -LocalPort ([int]$port) -State Listen -ErrorAction SilentlyContinue
if ($busy) {
    Write-Host "端口 $port 已被占用（PID $($busy.OwningProcess)）。请先关闭旧控制器，脚本不会结束其他程序。" -ForegroundColor Yellow
    exit 1
}
Write-Host "controller: http://127.0.0.1:$port/   stage: http://127.0.0.1:$port/stage"
Write-Host "engine: $engine"
& $py -m ctl.main --port $port
