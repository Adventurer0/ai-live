$ErrorActionPreference = 'SilentlyContinue'
$root = Split-Path -Parent $MyInvocation.MyCommand.Path
$port = if ($env:CTL_PORT) { $env:CTL_PORT } else { '8030' }
$py = if ($env:PYTHON) { $env:PYTHON } else { 'python' }

$conn = Get-NetTCPConnection -LocalPort ([int]$port) -State Listen | Select-Object -First 1
if ($conn) { Stop-Process -Id $conn.OwningProcess -Force }
Start-Sleep -Milliseconds 700

Start-Process -WindowStyle Hidden -FilePath $py `
    -ArgumentList '-m','ctl.main','--port',$port `
    -WorkingDirectory $root
Start-Sleep -Seconds 2

$conn2 = Get-NetTCPConnection -LocalPort ([int]$port) -State Listen | Select-Object -First 1
if ($conn2) { $conn2.OwningProcess } else { 'NOT_LISTENING' }
