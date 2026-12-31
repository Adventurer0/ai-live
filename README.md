# DigiLive 数字人直播工作台

DigiLive 是一套 Windows 本地直播控制台。它管理商品资料和话术，从已登录的视频号助手接收结构化评论，安排数字人讲解、回答和续播。操作员在视频号直播伴侣中管理开播、推流和结束。

**[下载 Windows 独立工作台](https://github.com/Adventurer0/ai-live/releases)** · [独立版使用说明](controller/docs/独立工作台.txt)

在 Releases 的 Assets 下下载 `DigiLive-Standard-Setup-…-x64.exe`，双击安装。Windows 10/11 x64 需 .NET Framework 4.8。安装包自带 Python、Node.js、FFmpeg 和 WebView2 离线安装组件。GitHub 自动提供的 Source code 压缩包仅供开发使用。

独立版启动后即可编辑话术、做无声试答、用 Windows 默认音频设备播放讲解。先到「商品切换」将 A11 设为演练卡，再到「弹幕接入」试问“这款箱子充满电需要多久”。默认锁定在线试听音色。需要使用本机 Windows 中文备用音色时，在「声音与大模型」取消锁定，再点「应用音色」。接收真实评论需登录内置助手，模型接口与密钥需自行配置。

**需要数字人画面时**，请准备自己的兼容 LiveTalking 引擎和形象。完全退出独立工作台，启动自己的本机引擎（端口 `8010`），再从 Windows 开始菜单打开「DigiLive 连接本机引擎」。独立版不包含真人形象、模型权重、数字人引擎、个人资料或登录信息。

[工作台指南](controller/docs/桌面工作台.md) · [商品点播与背景](controller/docs/商品点播与背景.txt) · [控制器与 API](controller/README.md) · [安装包构建](controller/docs/安装包构建.md)

## 当前源码更新

- **口型模型试验**　在「数字人形象 → 试用三种模型」用本机视频比较 FeatherTalk、MuseTalk 1.5 和 Ultralight。支持进度、换声音重试、静音预览与导出。需要单独[安装模型环境](controller/docs/桌面工作台.md#模型试验安装说明)，不会切换直播人物。
- **形象训练进度**　使用配套引擎时，在「数字人形象 → 查看训练任务」可查看上传、排队、人脸检测和生成进度。任务完成会刷新列表，当前人物保持不变。独立工作台的外部形象由自己的引擎管理。
- **直播中改稿**　在「直播总控」修改单段讲稿或输入临时播报。在「商品与脚本」核对正式稿时可勾选长期有效，商品资料到期仍会提醒。
- **弹幕与商品**　在「规则回答」按商品编辑话术和适用范围。商品列表可移入回收站。支持在读取货架后核对券后价。
- **排播与画面**　增加音频输出故障检测和恢复、待机画面及绿幕处理。实际功能取决于引擎及形象配置。

以上为当前分支源码的功能。已发布的安装包以各自的版本说明为准。

## v1.2.0 使用要点

- **讲解音色**　在「声音与大模型」先试听，再点「应用音色」。锁定后，网络故障时工作台会保留选定的音色。独立版无法合成讲稿时会暂停，恢复网络后点「继续」。开播前可点「提前准备本商品讲稿」，确认后按段发送至 Edge 在线语音服务，在本机缓存，不会播放。
- **手动绑定商品卡**　接通内置助手并展开商品列表，在「商品切换 → 链接与报价」读取货架。核对商品 ID 和活动价，逐行选择本机商品及已核实的套餐报价。起价、缺失价格和冲突报价会阻止自动切卡。保存绑定、导入参考清单都不会点击「讲解」。
- **按商品轮播**　点商品行的「视频」，选择素材目录，点「读取视频」。勾选片段、排序，再保存点播配置。支持恢复按商品名匹配。同一款的多个链接共用一份短讲和视频列表。
- **从旧版升级**　先全部退出独立工作台，备份安装目录下的 **controller/data**，再安装到原目录。旧的链接配置需在本场重新核对商品和报价。已有登录和商品资料保存在本机。

## 工作台能做什么

| 场景 | 操作与结果 |
|---|---|
| 管理直播 | 一键启动和退出，最小化到托盘。编辑内容自动保留为本机草稿，保存或审核后生效。 |
| 导入讲稿 | 粘贴全文或导入 TXT、MD。可选本地分段或由已配置的模型整理。核对预览后新建、追加或替换。 |
| 处理弹幕 | 内置助手接收本场新评论，无需截图识别。回答范围可选只答商品、增加简单互动或也答普通问题。支持预设、已核实资料和模型补充。 |
| 插播回答 | 可在回答语音准备好后打断，回答结束后恢复讲解。收件、生成、排队、开口和播完分别记录。 |
| 微信小店点播 | 每场核对商品并授权后才可操作「讲解」。同一款可绑定不同链接和价格。明确点播按链接排队，重复请求合并，短讲后返回原商品和原稿。 |
| 背景视频 | 按商品名匹配或自选片段排序，静音循环。独立版提供单独背景窗口，包含受管数字人引擎的完整版另支持工作台合成。缺少可播放素材时显示中性底。 |

## 先做离线验证

在 Windows x64 的项目根目录运行。建议使用 Python 3.11 或 3.12、NumPy、Pillow、支持原生 WebSocket 的 Node.js 和 7-Zip。缺少可选依赖时请查看跳过的测试。测试会检查本机端口 `18030` 是否空闲，并在临时目录中使用模拟引擎、测试商品和独立数据库。

```powershell
python -B -X utf8 controller/tests/run_offline.py --node (Get-Command node.exe).Source
```

测试视频解码与轮播可运行 `python -B -X utf8 controller/tests/check_video_playlists.py`，需要设置环境变量 `DIGILIVE_FFMPEG` 或将 FFmpeg 放入 `controller/tools/ffmpeg.exe`。测试会在临时目录内生成无声纯色片段。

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
3. 在「商品切换」读取本场货架，核对商品 ID、绑定链接和报价，填写共用短讲。可手选视频排序。按名称匹配时，背景视频可命名为 `示例行李箱_01.mp4`、`示例行李箱_02.mp4`，或放在同名子文件夹内。默认伴侣抠像时，背景窗口需保持可采集。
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
