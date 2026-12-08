$ErrorActionPreference = 'Stop'
$root = Split-Path -Parent $MyInvocation.MyCommand.Path
$port = if ($env:CTL_PORT) { $env:CTL_PORT } else { '8030' }
$py = if ($env:PYTHON) { $env:PYTHON } else { 'python' }

$conn = Get-NetTCPConnection -LocalPort ([int]$port) -State Listen -ErrorAction SilentlyContinue | Select-Object -First 1
if ($conn) {
    Stop-Process -Id $conn.OwningProcess -Force
    Start-Sleep -Milliseconds 800
}

$logDir = Join-Path $root 'logs'
New-Item -ItemType Directory -Force -Path $logDir | Out-Null
Start-Process -WindowStyle Hidden -FilePath $py `
    -ArgumentList '-m','ctl.main','--port',$port `
    -WorkingDirectory $root `
    -RedirectStandardOutput (Join-Path $logDir 'controller.out') `
    -RedirectStandardError  (Join-Path $logDir 'controller.err')
Start-Sleep -Seconds 2

$conn2 = Get-NetTCPConnection -LocalPort ([int]$port) -State Listen -ErrorAction SilentlyContinue | Select-Object -First 1
if ($conn2) { Write-Output $conn2.OwningProcess } else { Write-Output 'NOT_LISTENING' }
