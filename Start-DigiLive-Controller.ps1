param([switch]$NoBrowser, [switch]$CheckOnly, [switch]$Browser, [switch]$Desktop, [switch]$StopDesktop, [switch]$HideDesktop, [switch]$Shortcuts)

$ErrorActionPreference = "Stop"
trap {
    if ($Desktop) {
        Add-Type -AssemblyName System.Windows.Forms
        [void][System.Windows.Forms.MessageBox]::Show($_.Exception.Message, "DigiLive 启动失败")
    } else { Write-Host $_.Exception.Message -ForegroundColor Red }
    exit 1
}

if ($StopDesktop -or $HideDesktop) {
    $command = if ($StopDesktop) { 'Stop' } else { 'Hide' }
    try { $event = [Threading.EventWaitHandle]::OpenExisting("Local\DigiLive.Workspace.8030.$command") }
    catch [Threading.WaitHandleCannotBeOpenedException] {
        Write-Host '没有正在运行的桌面工作台。'
        return
    }
    try {
        if (-not $event.Set()) { throw '工作台没有收到指令，请在托盘菜单中操作。' }
    } finally { $event.Dispose() }
    return
}

# 部署根目录：默认取本脚本所在目录，可用环境变量 DIGILIVE_ROOT 覆盖。
$root = if ($env:DIGILIVE_ROOT) { $env:DIGILIVE_ROOT } else { $PSScriptRoot }
$controller = Join-Path $root "controller"
$logs = Join-Path $root "logs"

if ($Shortcuts) {
    & (Join-Path $controller 'tools\install_shortcuts.ps1') -Root $root
    return
}

# 源码与引擎可以分开安装。只使用本项目的控制台、配置和前端。
$engineExe = if ($env:CTL_ENGINE_EXE) { $env:CTL_ENGINE_EXE } else { Join-Path $root "tools\LocalEngine.exe" }
if (-not $env:CTL_ENGINE_EXE -and -not (Test-Path -LiteralPath $engineExe -PathType Leaf)) {
    $engineExe = "D:\DigiLive\tools\LocalEngine.exe"
}
$engineRoot = Split-Path -Parent (Split-Path -Parent $engineExe)
$env:CTL_ENGINE_EXE = $engineExe
if (-not $env:CTL_AVATAR_ROOT) {
    $env:CTL_AVATAR_ROOT = Join-Path $engineRoot "runtime\livetalking-v2.0.1\data\avatars"
}
if (-not (Test-Path -LiteralPath (Join-Path $controller 'ctl\main.py') -PathType Leaf)) {
    throw "找不到控制器，请核对项目根目录 $root"
}
$runtimePaths = @(
    (Join-Path $env:USERPROFILE ".dsh\dsh-runtimes\dsh-primary-runtime\dependencies"),
    (Join-Path $env:USERPROFILE ".cache\codex-runtimes\codex-primary-runtime\dependencies")
)
function Find-ControllerPython {
    $candidates = @($env:PYTHON, (Join-Path $root 'build\local-runtime\python\python.exe'), (Join-Path $controller 'python\python.exe'), 'python.exe', 'py.exe')
    foreach ($runtime in $runtimePaths) { $candidates += Join-Path $runtime 'python\python.exe' }
    foreach ($candidate in $candidates) {
        if (-not $candidate) { continue }
        $cmd = Get-Command -Name $candidate -CommandType Application -ErrorAction SilentlyContinue | Select-Object -First 1
        if (-not $cmd -or $cmd.Source -match '\\Microsoft\\WindowsApps\\') { continue }
        $details = & $cmd.Source -B -c "import sys,sqlite3,ssl; print(sys.executable); print(int(sys.version_info >= (3,10)))" 2>$null
        if ($LASTEXITCODE -ne 0 -or $details.Count -ne 2 -or $details[1] -ne '1') { continue }
        return [pscustomobject]@{Path=$details[0]}
    }
    return $null
}
$runtimeInfo = Find-ControllerPython
if (-not $runtimeInfo) { throw '未找到可用的 Python 3.10 或更高版本，请设置 PYTHON 指向解释器。' }
$python = $runtimeInfo.Path
if (-not $env:DIGILIVE_PYTHON) { $env:DIGILIVE_PYTHON = $python }
if (-not $env:DIGILIVE_NODE) {
    $localNode = Join-Path $root 'build\local-runtime\node\node.exe'
    if (Test-Path -LiteralPath $localNode -PathType Leaf) { $env:DIGILIVE_NODE = $localNode }
}
if (-not $env:DIGILIVE_NODE) {
    foreach ($runtime in $runtimePaths) {
        $node = Join-Path $runtime 'node\bin\node.exe'
        if (Test-Path -LiteralPath $node -PathType Leaf) { $env:DIGILIVE_NODE = $node; break }
    }
}

if ($CheckOnly) {
    Write-Host "控制器 $controller"
    Write-Host "解释器 $python"
    Write-Host "引擎 $engineExe"
    if ($env:DIGILIVE_NODE) { Write-Host "语音合成 $env:DIGILIVE_NODE" }
    if (-not (Test-Path -LiteralPath $engineExe -PathType Leaf)) { throw '缺少 LocalEngine.exe' }
    & $python -B -c "import sqlite3, ssl; print('SQLite, TLS OK')"
    if ($LASTEXITCODE -ne 0) { throw '控制器运行依赖不可用' }
    $compiler = Join-Path $env:SystemRoot 'Microsoft.NET\Framework64\v4.0.30319\csc.exe'
    if (-not (Test-Path -LiteralPath $compiler -PathType Leaf)) { throw '缺少 64 位 .NET Framework 编译器' }
    $webView = @([Environment]::GetFolderPath('ProgramFilesX86'), $env:ProgramFiles, $env:LOCALAPPDATA) |
        Where-Object { $_ } |
        ForEach-Object { Get-Item -Path (Join-Path $_ 'Microsoft\EdgeWebView\Application\*\msedgewebview2.exe') -ErrorAction SilentlyContinue } |
        Select-Object -First 1
    if ($webView) { Write-Host "WebView2 $($webView.Directory.Name)" }
    else { Write-Warning '默认路径未检测到 WebView2 Runtime，请检查是否安装。' }
    foreach ($file in @('desktop\Studio.cs','desktop\Channels.cs','desktop\Background.cs','desktop\DualCast.cs','desktop\Douyin.cs','desktop\Douyin.js','desktop\DouyinShop.js','ctl\douyin.py','ctl\dualshelf.py','desktop\Shop.js','ctl\showcase.py','ctl\links.py','ctl\scenery.py','ctl\shop_bridge.py','static\showcase.js','ctl\collector.py','ctl\interaction.py','ctl\realtime.py','ctl\live_http.py','tools\offline_voice.ps1','desktop\Studio.manifest','desktop\DigiLive.ico','desktop\Exit.ico','tools\build_desktop.py','static\workspace.js')) {
        if (-not (Test-Path -LiteralPath (Join-Path $controller $file) -PathType Leaf)) { throw "桌面组件不完整，缺少 $file" }
    }
    $selection = Join-Path $controller "data\engine-avatar.txt"
    if (Test-Path -LiteralPath $selection -PathType Leaf) {
        $avatar = (Get-Content -LiteralPath $selection -Encoding UTF8 -Raw).Trim()
        if ($avatar -notmatch '^[a-zA-Z0-9_.-]{1,64}$' -or $avatar -in @('.', '..')) { throw '形象名称无效' }
        $frames = Join-Path $env:CTL_AVATAR_ROOT "$avatar\full_imgs"
        if (-not (Test-Path -LiteralPath $frames -PathType Container)) { throw "形象 $avatar 缺少原始帧目录" }
        Write-Host "控制台所选形象 $avatar"
    }
    $checker = Join-Path $controller "tools\install_engine_patch.py"
    if (Test-Path -LiteralPath $checker -PathType Leaf) {
        & $python -B -X utf8 $checker --tools (Split-Path -Parent $engineExe) --check
        if ($LASTEXITCODE -ne 0) { throw '引擎适配文件检查失败' }
    }
    Write-Host '只完成文件和依赖检查，未启动、重启或关闭程序。'
    return
}

New-Item -ItemType Directory -Force -Path $logs | Out-Null
if (-not $Browser -and -not $NoBrowser) {
    $builder = Join-Path $controller "tools\build_desktop.py"
    $env:PYTHONUTF8 = '1'
    $env:PYTHONIOENCODING = 'utf-8'
    $buildErr = Join-Path $logs 'desktop-build.err'
    $exe = & $python -B -X utf8 $builder 2>$buildErr
    if ($LASTEXITCODE -ne 0 -or -not $exe -or -not (Test-Path -LiteralPath $exe -PathType Leaf)) {
        throw "桌面组件准备失败。请检查 $buildErr 或使用 Start-DigiLive-Controller.cmd --browser。"
    }
    $argsList = '"{0}" "{1}"' -f $root.TrimEnd('\'), $python
    Start-Process -FilePath $exe -WorkingDirectory $root -ArgumentList $argsList
    return
}
function Test-DigiLivePort([int]$Port) {
    $props = [System.Net.NetworkInformation.IPGlobalProperties]::GetIPGlobalProperties()
    return $Port -in $props.GetActiveTcpListeners().Port
}

function Wait-DigiLivePort([int]$Port, [int]$Seconds) {
    for ($i = 0; $i -lt $Seconds; $i++) {
        if (Test-DigiLivePort $Port) { return $true }
        Start-Sleep -Seconds 1
    }
    return $false
}

Write-Host "DigiLive 启动检查..."
if (-not (Test-DigiLivePort 8010)) {
    Write-Host "启动数字人引擎（8010，首次加载约 30-60 秒）..."
    if (-not (Test-Path $engineExe)) {
        Write-Host "未找到引擎 $engineExe —— 本仓库只含控制台源码，引擎需另行部署。" -ForegroundColor Yellow
    } else {
        Start-Process -WindowStyle Hidden -FilePath $engineExe -ArgumentList "2" -WorkingDirectory $engineRoot
        if (-not (Wait-DigiLivePort 8010 120)) {
            Write-Host "引擎未在 120 秒内就绪，请在输出与系统中检查连接。"
        }
    }
} else {
    Write-Warning "端口 8010 已占用。未重启引擎，新补丁和形象需在停播后退出旧引擎再启动才能生效。"
}

$startedController = $null
if (-not (Test-DigiLivePort 8030)) {
    Write-Host "启动直播控制器（8030）..."
    $startedController = Start-Process -PassThru -WindowStyle Hidden -FilePath $python `
        -ArgumentList "-m", "ctl.main", "--port", "8030" `
        -WorkingDirectory $controller `
        -RedirectStandardOutput (Join-Path $logs "controller-start.out") `
        -RedirectStandardError (Join-Path $logs "controller-start.err")
    if (-not (Wait-DigiLivePort 8030 30)) {
        Write-Host "控制器 8030 启动失败，查看 logs\controller-start.err。"
        exit 1
    }
} else {
    Write-Warning "端口 8030 已占用。未重启控制器，如需加载更新请在停播后先退出旧控制器。"
}

$url = "http://127.0.0.1:8030/control.html"
Write-Host ""
Write-Host "控制台：$url"
# 只提示本次启动的控制器所使用的口令来源。其他实例可能使用独立的彩排目录。
if (-not $startedController -or $startedController.HasExited) {
    Write-Warning '正在打开已有的控制器。请使用该实例启动时的口令，临时彩排和项目版的口令可能不同。'
} elseif ($env:CTL_OPERATOR_PASSWORD -or $env:CTL_TOKEN) {
    Write-Host '登录口令由启动环境指定，文件中的口令不生效。'
} else {
    $dataDir = if ($env:CTL_DATA) { $env:CTL_DATA } else { 'data' }
    if (-not [System.IO.Path]::IsPathRooted($dataDir)) { $dataDir = Join-Path $controller $dataDir }
    Write-Host "登录口令文件 $(Join-Path $dataDir 'operator-password.txt')"
}
Write-Host "虚拟摄像头模式无需另开舞台。请先核对画面与声音，再在弹幕接入页预览评论。"

if (-not $NoBrowser) {
    Start-Process $url
}
