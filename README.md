# AI直播

一套运行在本机的 **AI 数字人直播控制台**：数字人主播循环讲解商品话术，识别观众弹幕提问，先打断讲解、回答完再恢复；答得上的用商品资料规则直答并给出溯源，答不上的转 LLM；配 OBS 用的干净舞台页、切品卡护栏和可审计的操作记录。

> 本仓库是**控制台源码**（Python 标准库实现，零第三方依赖）+ 开发与验收文档。数字人引擎、模型权重、数字人形象属于外部依赖，不含在本仓库内。

## 它长什么样

```
观众弹幕 ──► 弹幕接收器 / 画面 OCR / 控制台手动
                    │
                    ▼
           ┌──────────────────┐
           │  控制器 :8030    │  规则问答 → LLM 兜底
           │  单线程排播器    │  打断 → 回答 → 恢复
           │  SQLite 状态     │  切品门禁 / 审计
           └────────┬─────────┘
                    │ /human /humanaudio /offer
                    ▼
           ┌──────────────────┐        ┌──────────┐
           │  数字人引擎 :8010 │──WebRTC──►│  OBS 推流 │
           └──────────────────┘        └──────────┘
```

三个本机进程：数字人引擎（LiveTalking）、直播控制器（本项目）、浏览器舞台页（OBS 窗口采集推流）。

## 核心特性

- **有据问答**：回答必须能溯源到商品资料，或明确标注为 LLM 生成。资料改版本、卡改代际都留痕。
- **真的会打断**：检测到观众提问先静音、回答完再恢复讲解，不是插一句就接着念。
- **唯一排播器**：单线程串行提交，播前复核、急停、循环补位。切品要平台回执或具名人工核验，正式模式拒绝演练数据。
- **只绑回环**：控制器只监听 `127.0.0.1`，不在代码或页面里存 Key 与口令。
- **可审计**：所有操作、切卡、配置变更进 SQLite，重启不丢。

## 目录结构

```
.
├─ controller/                  直播控制器（主体）
│  ├─ ctl/                      服务端，仅标准库
│  │  ├─ store.py               SQLite 持久化、资料版本、卡代际、审计
│  │  ├─ qa.py                  意图/型号/证据规则；静默、追问、转人工
│  │  ├─ llm.py                 LLM 客户端（auto / assist / primary 三种模式）
│  │  ├─ engine.py              LiveTalking 引擎客户端
│  │  ├─ playout.py             单线程排播器：播前复核、串行提交、急停、循环补位
│  │  ├─ tts.py / edge_tts.py   TTS 与 Edge TTS 预生成
│  │  ├─ danmaku.py             弹幕接收器
│  │  ├─ screen_ocr.py          画面 OCR 识别弹幕
│  │  ├─ avatars.py             数字人形象管理
│  │  ├─ web.py                 HTTP API + 控制台/舞台静态页
│  │  └─ main.py                入口
│  ├─ static/                   控制台 control.html/js、舞台 stage.html、样式
│  ├─ state/catalog.json        首次启动的演示资料（全部标注「测试数据」）
│  ├─ tests/                    37 个单元与端到端测试（假引擎 + 真控制器进程）
│  ├─ tools/                    Edge TTS 令牌、合成脚本、OCR 辅助
│  └─ docs/                     开发文档、验收规范、验收报告与复验记录
├─ local_engine.py              引擎适配器（形象/音色选择、edge-tts 修复）
├─ Start-DigiLive-Controller.ps1  一键启动：起引擎 + 起控制器 + 开页面
├─ pack.ps1                     重新打包脚本
├─ 使用说明.md                  操作员使用说明
├─ 本机改动说明.md              对厂商原包做过的改动清单
└─ 商品资料与话术模板.md        商品资料与话术的填写模板
```

## 环境要求

- **Windows**（引擎与 OBS 采集均为 Windows 环境）
- **Python 3.10+**，需在 `PATH` 中，或用环境变量 `PYTHON` 指定解释器。控制台**零 pip 依赖**，只用标准库。
- **Node.js**（可选，仅 Edge TTS 预生成需要；可用 `DIGILIVE_NODE` 指定）
- **ffmpeg**（可选，仅 MP3 转 WAV 需要；可用 `DIGILIVE_FFMPEG` 指定）
- **数字人引擎**（LiveTalking）与数字人形象：不在本仓库内，需另行部署。

## 快速开始

```powershell
# 1. 跑测试（不需要引擎，用假引擎 + 临时数据库）
cd controller
python -m unittest discover -s tests -v      # 期望 Ran 37 tests ... OK

# 2. 启动控制器（单独起 8030，不依赖引擎）
.\run.ps1                                     # 或双击 run.bat

# 3. 一键启动整套（引擎 8010 + 控制器 8030 + 打开页面）
..\Start-DigiLive-Controller.ps1              # 加 -NoBrowser 只起服务
```

启动后打开 `http://127.0.0.1:8030/control.html`，登录口令在首次启动时随机生成到 `controller/data/operator-password.txt`。

进阶：`controller/docs/开发文档.md` 是完整的接手文档——架构、数据模型、核心机制、API 全表、测试、路线图、常见坑。**要改代码先读它。**

## 环境变量

| 变量 | 作用 | 默认 |
|---|---|---|
| `PYTHON` | Python 解释器路径 | `python` |
| `CTL_PORT` | 控制器端口 | `8030` |
| `CTL_ENGINE` | 引擎地址 | `http://127.0.0.1:8010` |
| `CTL_OPERATOR_PASSWORD` | 操作员登录口令 | 首次启动随机生成 |
| `DIGILIVE_NODE` | node 可执行文件 | `PATH` 中的 `node` |
| `DIGILIVE_FFMPEG` | ffmpeg 可执行文件 | `PATH` 中的 `ffmpeg` |
| `DIGILIVE_ROOT` | 部署根目录 | 脚本所在目录 |

## 安全约定

- 控制器只绑定回环地址，不对外暴露。
- 仓库内**不含**任何 API Key、登录口令、运行数据库；首次启动自动生成。
- 测试脚本从环境变量读取口令，不写死在代码里。
- 若你在自己的部署里曾把 Key 写进代码或提交进 git，请立刻去服务商后台轮换。

## 代码规模

Python 约 6200 行（`ctl/` 主逻辑）、前端约 1500 行原生 HTML/JS、37 个测试用例。

## 状态与边界

本地演练（M1）功能完整、可演示。**正式直播**还需要接入真实的弹幕采集器与平台商品卡回执——代码里留了可替换的适配器位置，没有假装已打通。详细路线图见 `controller/docs/开发文档.md` §9。

## 文档索引

| 文档 | 内容 |
|---|---|
| [开发文档.md](controller/docs/开发文档.md) | 接手开发必读：架构、数据模型、机制、API、测试、路线图 |
| [controller/README.md](controller/README.md) | 控制器用户操作与 API 速查 |
| [使用说明.md](使用说明.md) | 操作员使用说明 |
| [本机改动说明.md](本机改动说明.md) | 对厂商原包做过的改动 |
| [商品资料与话术模板.md](商品资料与话术模板.md) | 商品资料填写模板 |
| [验收规范](controller/docs/视频号数字人商品直播开发计划与验收规范_v1.0.docx) | 开发计划与验收规范 v1.0 |
| [项目验收报告](controller/docs/acceptance/项目验收报告.md) | 验收结论 |
| [整改后复验记录](controller/docs/acceptance/整改后复验记录_20261203.md) | 六项验收失败的整改与复验 |

## 许可

当前未附带开源许可证。如需他人使用、修改或分发，请先补充 LICENSE 文件。
