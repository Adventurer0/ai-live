param([Parameter(Mandatory=$true)][string]$Root)
$ErrorActionPreference = 'Stop'
$shortcutRoot = (Resolve-Path -LiteralPath $Root).Path
$entry = Join-Path $shortcutRoot 'Start-DigiLive-Controller.ps1'
$desktopDir = [Environment]::GetFolderPath('Desktop')
$shell = New-Object -ComObject WScript.Shell
$shellExe = Join-Path $env:SystemRoot 'System32\WindowsPowerShell\v1.0\powershell.exe'
$backup = Join-Path $shortcutRoot ('.tmp\shortcut-backup\' + (Get-Date -Format 'yyyyMMdd-HHmmss-fff'))
$links = @(
    @{Name='DigiLive 直播控制台'; Icon='DigiLive.ico'; Mode='Desktop'; Description='启动或恢复 DigiLive 工作台、控制器和数字人引擎'},
    @{Name='DigiLive 全部退出'; Icon='Exit.ico'; Mode='StopDesktop'; Description='保存草稿并关闭本机工作台，不结束视频号直播伴侣'}
)
if (-not (Test-Path -LiteralPath $entry -PathType Leaf)) { throw "未找到 $entry" }
foreach ($link in $links) {
    $icon = Join-Path $shortcutRoot ('controller\desktop\' + $link.Icon)
    if (-not (Test-Path -LiteralPath $icon -PathType Leaf)) { throw "未找到 $icon" }
    $path = Join-Path $desktopDir ($link.Name + '.lnk')
    $wanted = '-NoProfile -NonInteractive -WindowStyle Hidden -ExecutionPolicy RemoteSigned -File "{0}" -{1}' -f $entry, $link.Mode
    $shortcut = $shell.CreateShortcut($path)
    if (Test-Path -LiteralPath $path -PathType Leaf) {
        if ($shortcut.TargetPath -eq $shellExe -and $shortcut.Arguments -eq $wanted -and
                $shortcut.WorkingDirectory -eq $shortcutRoot -and $shortcut.IconLocation -eq ($icon + ',0')) {
            Write-Host "入口已就绪  $path"
            continue
        }
        New-Item -Path $backup -ItemType Directory -Force | Out-Null
        Copy-Item -LiteralPath $path -Destination $backup
        Write-Host "已备份原入口  $backup"
    }
    $shortcut.TargetPath = $shellExe
    $shortcut.Arguments = $wanted
    $shortcut.WorkingDirectory = $shortcutRoot
    $shortcut.IconLocation = $icon + ',0'
    $shortcut.Description = $link.Description
    $shortcut.Save()
    Write-Host "入口已创建  $path"
}
