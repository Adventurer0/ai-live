# DigiLive 数字人直播工作台

DigiLive 是一套 Windows 本地直播控制台。它管理商品资料和话术，从已登录的视频号助手接收结构化评论，安排数字人讲解、回答和续播。操作员在视频号直播伴侣中管理开播、推流和结束。

**[下载 Windows 独立工作台](https://github.com/Adventurer0/ai-live/releases)** · [独立版使用说明](controller/docs/独立工作台.txt)

在 Releases 的 Assets 下下载 `DigiLive-Standard-Setup-…-x64.exe`，双击安装。Windows 10/11 x64 需 .NET Framework 4.8。安装包自带 Python、Node.js、FFmpeg 和 WebView2 离线安装组件。GitHub 自动提供的 Source code 压缩包仅供开发使用。

独立版启动后即可编辑话术、做无声试答、用 Windows 默认音频设备播放讲解。先到「商品切换」将 A11 设为演练卡，再到「弹幕接入」试问“这款箱子充满电需要多久”。试听可使用在线服务或本机已安装的中文音色。接收真实评论需登录内置助手，模型接口与密钥需自行配置。

**需要数字人画面时**，请准备自己的兼容 LiveTalking 引擎和形象。完全退出独立工作台，启动自己的本机引擎（端口 `8010`），再从 Windows 开始菜单打开「DigiLive 连接本机引擎」。独立版不包含真人形象、模型权重、数字人引擎、个人资料或登录信息。

[工作台指南](controller/docs/桌面工作台.md) · [商品点播与背景](controller/docs/商品点播与背景.txt) · [控制器与 API](controller/README.md) · [安装包构建](controller/docs/安装包构建.md)

## 工作台能做什么

| 场景 | 操作与结果 |
|---|---|
| 管理直播 | 一键启动和退出，最小化到托盘。编辑内容自动保留为本机草稿，保存或审核后生效。 |
| 导入讲稿 | 粘贴全文或导入 TXT、MD。可选本地分段或由已配置的模型整理。核对预览后新建、追加或替换。 |
| 处理弹幕 | 内置助手接收本场新评论，无需截图识别。回答范围可选只答商品、增加简单互动或也答普通问题。支持预设、已核实资料和模型补充。 |
| 插播回答 | 可在回答语音准备好后打断，回答结束后恢复讲解。收件、生成、排队、开口和播完分别记录。 |
| 微信小店点播 | 每场核对商品并授权后才可操作「讲解」。同一款可绑定不同链接和价格。明确点播按链接排队，重复请求合并，短讲后返回原商品和原稿。 |
| 背景视频 | 按商品名匹配文件，静音顺序循环。可使用单独背景窗口配合伴侣抠像，也可在工作台合成。缺少可播放素材时显示中性底。 |

## 先做离线验证

在 Windows x64 的项目根目录运行。建议使用 Python 3.11 或 3.12、NumPy、Pillow、支持原生 WebSocket 的 Node.js 和 7-Zip。缺少可选依赖时请查看跳过的测试。测试会检查本机端口 `18030` 是否空闲，并在临时目录中使用模拟引擎、测试商品和独立数据库。

```powershell
python -B -X utf8 controller/tests/run_offline.py --node (Get-Command node.exe).Source
```

界面测试另需 `playwright-core` 和本机 Chromium 或 Chrome。若未自动找到浏览器，可设置 `CHROME_EXE`。`DIGILIVE_TEST_PYTHON` 可指定测试用的 Python 解释器。

```powershell
node controller/tests/ui_dashboard.cjs
node controller/tests/ui_workspace.cjs
node controller/tests/ui_import.cjs
node controller/tests/ui_showcase.cjs
```

## 从源码启动带数字人引擎的桌面端

1. 准备 Windows x64、.NET Framework 4.8、WebView2 Runtime、Python 3.10 以上、Node.js 和 FFmpeg。首次构建会获取并校验指定版本的 WebView2 SDK。离线构建可用 `python controller/tools/build_desktop.py --package <SDK文件>`。
2. 另行准备授权的 DigiLive 兼容引擎目录及形象。需要 `tools/LocalEngine.exe`、相应的 Python 适配文件和 `runtime/livetalking-v2.0.1` 下的运行时与模型。虚拟摄像头和声音线路分别配置。以下目录仅为示例。
3. 在项目根目录设置依赖路径并检查。桌面入口也能使用项目内的 `build/local-runtime`。

```powershell
$env:PYTHON = (Get-Command python.exe).Source
$env:DIGILIVE_NODE = (Get-Command node.exe).Source
$env:CTL_ENGINE_EXE = 'D:\DigiLive\tools\LocalEngine.exe'
$env:DIGILIVE_FFMPEG = 'C:\ffmpeg\bin\ffmpeg.exe'
.\Start-DigiLive-Controller.cmd --check
```

如果提示引擎补丁或控制台路径不一致，先核对选用的引擎目录。更换源码目录后，旧适配文件可能仍指向之前的 `controller/data`。只有在**确认要将这套引擎绑定到当前项目、已停播并退出引擎**后才执行下列命令。脚本会备份并更新引擎目录的 `local_engine.py` 和 `av_sync.py`，请保留备份。不要用仓库根目录的旧版 `local_engine.py` 覆盖现有适配文件。

```powershell
python -B -X utf8 controller/tools/install_engine_patch.py --tools (Split-Path -Parent $env:CTL_ENGINE_EXE) --apply
.\Start-DigiLive-Controller.cmd --check
```

检查通过后运行 `.\Start-DigiLive-Controller.cmd`。工作台使用本机端口 `8030`，引擎使用 `8010`。浏览器模式的初始口令位于 `controller/data/operator-password.txt`。接收视频号消息需要桌面端。退出可用托盘菜单或 `.\Stop-DigiLive-Controller.cmd`。

## 第一次彩排

1. 在「商品与脚本」核实商品、价格、来源、有效期和讲稿。演示资料仅用于测试。在「声音与大模型」配置服务，先用「无声试答」核对结果。
2. 在伴侣中选择彩排并核对计时。在「弹幕接入」登录本场账号，等到「直播消息已接通」。用手机核对声音、口型和插播后的续讲。
3. 在「商品切换」绑定本场链接和报价，填写共用短讲。背景视频可命名为 `示例行李箱_01.mp4`、`示例行李箱_02.mp4`，或放在同名子文件夹内。默认伴侣抠像时，背景窗口需保持可采集。
4. 在内置助手手动讲解主商品，读取列表并逐项核对，再决定是否启用本场自动切卡。**授权后会操作已登录助手的真实「讲解」控件**。本机演练模式本身无法隔离平台操作。

| 手机测试示例 | 预期结果 |
|---|---|
| 「2 号多少钱」 | 按 2 号已核实的报价回答，保持原卡。 |
| 「想看二号链接，充满电要多久」 | 确认目标卡后，报套餐价、回答问题、讲共用卖点。队列结束后回到原卡及中断处。 |
| 「1 号和 2 号哪个好」 | 在有资料时比较，不触发切卡。 |

自动切卡依赖账号权限和助手页面的实际控件。程序会复核助手页面的讲解状态，无法直接验证手机端的显示和听感。**该功能已做本机模拟联测，真实微信小店切卡与回切仍待彩排验证。** 遇到列表不符、连接中断或状态不明时，请转人工核对。每场重新授权。

## 数据与分发

- 使用远程模型时，问题及必要资料可能发往配置的服务。整篇 AI 导入会发送原文，本地分段可离线处理。在线语音服务可能收到口播文字。启用前请核对数据范围。
- 请保护 `controller/data`、登录目录、模型密钥、直播评论、日志和个人素材。分享代码前请核对文件清单，不要打包整个运行目录。
- [独立版使用说明](controller/docs/独立工作台.txt) 和 [完整版首次使用](controller/docs/首次使用.txt) 分别对应两种安装包。[构建说明](controller/docs/安装包构建.md) 记录了外部依赖与验证步骤。`.\pack.ps1 -Plan -SourcesOnly` 可预览源码包清单。
- 本仓库未附开源许可证。引擎、形象、音视频和第三方组件需按各自授权使用和分发。
