# 完整包只包含项目文件和指定运行时。-Plan 只预览文件清单，不创建压缩包。
param(
    [string]$RuntimeRoot,
    [string]$OutDir = 'D:\DigiLive-Pack',
    [string]$SevenZip = 'C:\Program Files\7-Zip\7z.exe',
    [switch]$Plan,
    [switch]$SourcesOnly
)
$ErrorActionPreference = 'Stop'
$project = $PSScriptRoot
if (-not (Test-Path -LiteralPath (Join-Path $project 'controller\ctl\main.py') -PathType Leaf)) {
    throw '请使用项目根目录下的 pack.ps1。此脚本不会使用父目录作为打包来源。'
}
if (-not $RuntimeRoot) {
    $RuntimeRoot = if (Test-Path -LiteralPath (Join-Path $project 'tools\LocalEngine.exe')) { $project } else { 'D:\DigiLive' }
}
$python = $null
foreach ($candidate in @(
    $env:PYTHON, (Join-Path $project 'build\local-runtime\python\python.exe'), (Join-Path $project 'controller\python\python.exe'),
    (Join-Path $env:USERPROFILE '.dsh\dsh-runtimes\dsh-primary-runtime\dependencies\python\python.exe'),
    (Join-Path $env:USERPROFILE '.cache\codex-runtimes\codex-primary-runtime\dependencies\python\python.exe'),
    'python.exe', 'py.exe'
)) {
    if (-not $candidate) { continue }
    $found = Get-Command -Name $candidate -CommandType Application -ErrorAction SilentlyContinue | Select-Object -First 1
    if ($found -and $found.Source -notmatch '\\Microsoft\\WindowsApps\\') {
        $python = $found.Source
        break
    }
}
if (-not $python) { throw '需要 Python 3.10 或更高版本，请设置 PYTHON 指向解释器。' }
$options = @('-B', '-X', 'utf8', (Join-Path $project 'controller\tools\build_release.py'),
             '--runtime', $RuntimeRoot, '--out', $OutDir, '--seven', $SevenZip)
if ($SourcesOnly) { $options += '--sources-only' }
if ($Plan) { $options += '--plan' }
& $python @options
if ($LASTEXITCODE -ne 0) { throw "打包未完成，退出码 $LASTEXITCODE" }
