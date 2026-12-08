# DigiLive 完整打包脚本（PowerShell 5.1 兼容，UTF-8 BOM）
# 产物：D:\DigiLive-Pack\DigiLive-Full-<日期>.7z（含依赖、源代码、素材与模型）
# 排除：数据库/口令/令牌/日志/缓存/截图/__pycache__，避免泄露 API Key 与口令。
$ErrorActionPreference = 'Stop'
$root = Split-Path -Parent $PSScriptRoot
$out  = 'D:\DigiLive-Pack'
$stamp = Get-Date -Format 'yyyyMMdd-HHmm'
$archive = Join-Path $out "DigiLive-Full-$stamp.7z"
$seven = 'C:\Program Files\7-Zip\7z.exe'
New-Item -ItemType Directory -Force -Path $out | Out-Null

# 1) 安装说明
$install = Join-Path $root '安装说明.md'
$installText = @"
# DigiLive 完整包安装说明

打包时间：$stamp
打包内容：数字人引擎（LiveTalking 2.0.1，含 wav2lip 模型与 4 个形象）、直播控制台（本项目源代码）、旧 LiveStream 后台（含 LLM/TTS 设置库，不含密钥）、运行时依赖（python312、torch/CUDA 等）、备份与文档。

## 一、环境要求
- Windows 10/11 x64，NVIDIA 显卡（建议 RTX 3060 及以上，8 GB 显存；本机 RTX 4060 8 GB 实测可用）
- 显卡驱动 550 以上；Edge TTS 需要联网
- 可选：OBS Studio 32.x（窗口采集“DigiLive 舞台”窗口）

## 二、安装
1. 把整个压缩包解压到 **D:\DigiLive**（路径不要含中文/空格；解压后约 5.8 GB）。
2. 启动前先关闭酷狗音乐等占用 **8020** 端口的程序（旧后台需要 8020；只用新控制台时可忽略）。
3. 双击 **D:\DigiLive\Start-DigiLive-Controller.ps1**（或桌面快捷方式“DigiLive 直播控制台”）。脚本会自动启动引擎（8010）与控制台（8030），并打开浏览器。
   - 若 PowerShell 提示执行策略，用：powershell -NoProfile -ExecutionPolicy Bypass -File "D:\DigiLive\Start-DigiLive-Controller.ps1"
4. 首次启动会在 **D:\DigiLive\controller\data\operator-password.txt** 生成随机登录口令，打开该文件复制后登录控制台。
5. 点“打开舞台（给 OBS）”→ 点“开始”解锁声音 → 选商品卡 → 开启循环讲解。

## 三、首次使用顺序
1. 控制台右上角“使用说明”有完整操作手册（开机、换形象、换声音、LLM、TTS、弹幕接入、弹幕优先、常见问题）。
2. **数字人形象**：默认 model_1207。换形象：控制台“数字人形象”→ 选择 → “重启引擎应用形象” → 重新打开舞台。生成新形象：上传 5–60 秒正脸说话视频。
3. **声音**：默认晓晓（Edge，联网）。可切换其他 Edge 音色；接入外部 TTS（OpenAI 兼容 /audio/speech）后在“声音与大模型”填写地址/模型/Key。
4. **大模型**：控制台“声音与大模型”→ LLM：填 Base URL（OpenAI 兼容，带 /v1）、模型名、API Key → 测试连接 → 保存。模式建议“自动”：规则资料能答的直接答，答不上来的交给 LLM。
5. **弹幕优先**：控制台“弹幕与问答”底部勾选“视频号弹幕 / 画面字幕的问题优先回答”。开启后弹幕问题会打断讲解、答完自动恢复循环。
6. **视频号弹幕**：控制台“视频号弹幕”接收器（默认 127.0.0.1:8040），把回调地址填到采集器（如 wxlivespy）；或在“视频号字幕识别”框选直播间评论区域做画面 OCR。两者都不是本地模拟，但真实采集需账号方授权。

## 四、目录结构
- Start-DigiLive-Controller.ps1  一键启动（引擎 + 控制台 + 浏览器）
- Start-DigiLive.exe              旧启动器（引擎 + 旧后台 8020 + 旧试播页）
- runtime\livetalking-v2.0.1      数字人引擎；data\avatars 为形象；models\wav2lip.pth 为口型模型
- runtime\livestream-v1.0.4       旧直播后台（LLM/知识库/队列，可选）
- runtime\*\_internal\           运行时依赖（Python 3.12、torch 2.9.1+cu128、CUDA 等，随各引擎自带，无需单独安装）
- tools\LocalEngine.exe           引擎适配器；local_engine.py 为其源码（已注入 edge-tts 7.4.2、可选形象/音色文件）
- controller\                     直播控制台源代码（ctl\、static\、tests\、tools\、state\catalog.json、README.md）
- backup\                         原始页面/音频备份
- *.md                            使用说明、商品资料与话术模板、本机改动说明

## 五、常见问题
- 控制台登录口令：controller\data\operator-password.txt（也可用环境变量 CTL_OPERATOR_PASSWORD 指定）。
- “已有活动舞台会话”：关闭旧舞台窗口，等约 45 秒，或点“强制释放舞台会话”。
- 舞台黑屏/无声：确认点了“开始”；地址栏允许声音；OBS 抓的是舞台窗口。
- 换形象没变化：必须点“重启引擎应用形象”并重新打开舞台。
- 接口测试失败：Base URL 带 /v1、模型名正确、Key 有权限；本机服务先启动。
- 实时 TTS 语速固定 +0%，讲解连播由控制器预生成下一组实现无停顿；可用 CTL_CONTINUOUS_SCRIPTS=0 回退逐段。
- 本包不含任何 API Key、登录口令或运行数据库；这些在首次启动时生成，请勿外传。
"@
[IO.File]::WriteAllText($install, $installText, (New-Object Text.UTF8Encoding $true))

# 2) 7z 打包（排除敏感/临时文件）
$exclude = @(
  '-xr!controller\data\controller.db*',
  '-xr!controller\data\operator-password.txt',
  '-xr!controller\data\operator-token.txt',
  '-xr!controller\data\stage-token.txt',
  '-xr!controller\data\preload\*',
  '-xr!controller\data\screen\*',
  '-xr!controller\logs-controller.*',
  '-xr!controller\data\controller.err',
  '-xr!controller\data\controller.out',
  '-xr!controller\data\*.db*',
  '-xr!controller\ctl\__pycache__\*',
  '-xr!controller\tools\__pycache__\*',
  '-xr!logs\*',
  '-xr!runtime\livetalking-v2.0.1\data\tmp\*',
  '-xr!runtime\livestream-v1.0.4\data\*.db',
  '-xr!*.pyc',
  '-xr!*.log'
)
$args = @('a','-t7z','-mx=1','-ms=off',$archive) + $exclude + @("$root\*")
Write-Host "打包中 -> $archive"
& $seven @args
if ($LASTEXITCODE -ne 0) { throw "7z 失败，退出码 $LASTEXITCODE" }

# 3) 校验
& $seven 't' $archive | Select-Object -Last 3
$size = (Get-Item $archive).Length
Write-Host ("完成：{0}  {1:N2} GB" -f $archive, ($size/1GB))
