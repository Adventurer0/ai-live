# DigiLive 商品直播控制器

本机控制器管理商品资料、问答、视频号评论接入和数字人排播，通过 LiveTalking 输出虚拟摄像头或 WebRTC 舞台画面。桌面版支持按本场授权执行微信小店讲解卡切换、按链接报价、排队短讲和返回原稿。自动切卡依赖内置助手实际提供的讲解控件。手机端的显示和声音需在彩排核对。

从 [Releases](https://github.com/Adventurer0/ai-live/releases) 下载 Windows 安装程序的用户请先看 [独立工作台](docs/独立工作台.txt)。独立版默认通过 Windows 音频设备播放，连接已有的本机引擎时才需要单独准备数字人环境。

**日常操作请看 [桌面工作台](docs/桌面工作台.md)**。待机画面和观众问答的复验方法见 [彩排指南](docs/修复与复验-20261220.md)。架构、旧版接口和开发背景见 [开发文档](docs/开发文档.md)。

## 1. 目录

```
controller/
├─ ctl/            # 服务端（仅标准库：http.server + sqlite3）
│  ├─ store.py     # SQLite 持久化、资料版本、卡代际、审计
│  ├─ qa.py        # 意图/型号/证据规则；静默、追问、转人工
│  ├─ collector.py # 内置助手消息筛选、去重及排队
│  ├─ interaction.py # 回答范围、每款预设和本机互动
│  ├─ realtime.py  # 限制模型与备用语音请求的等待时间
│  ├─ engine.py    # LiveTalking 客户端（/human /is_speaking /interrupt_talk /offer）
│  ├─ audio_output.py # 独立工作台的 Windows 播放与打断
│  ├─ playout.py   # 单线程排播器：播前复核、串行提交、急停、循环补位
│  ├─ web.py       # HTTP API + 控制台/舞台静态页
│  └─ main.py      # 入口
├─ desktop/        # Windows 工作台、内置视频号助手、托盘和退出
├─ static/         # 控制台 control.html/js、舞台 stage.html、样式
├─ state/          # 首次启动的演示资料（全部标注“测试数据”）
├─ tests/          # 离线单元和端到端测试、界面回归
└─ run.ps1 / run.bat
```

## 2. 依赖与启动

Windows 上需要 Python 3.10 以上。内置视频号助手使用独立的 WebView2 配置目录。合成和预热讲解用到 Node.js。可用 `PYTHON`、`DIGILIVE_NODE` 指定解释器。

在项目根目录运行 `.\Start-DigiLive-Controller.cmd --check` 只做文件与依赖检查。停播并正常退出旧控制器和引擎后，双击 [项目启动器](../Start-DigiLive-Controller.cmd)。脚本从项目加载控制器，优先使用同一目录下的引擎，必要时使用 `D:\DigiLive\tools\LocalEngine.exe`。已占用的 8010 和 8030 端口不会触发自动重启。`Start-DigiLive-Controller.ps1 -NoBrowser` 可用于不打开页面的启动方式。

- 桌面端需要 Windows x64、.NET Framework 4.8 和 WebView2 Runtime。默认启动工作台并自动建立本机会话。重复打开会恢复已有窗口，最小化到托盘。退出请点「全部退出」或双击 [关闭入口](../Stop-DigiLive-Controller.cmd)。这不会操作视频号直播伴侣。
- 可用 `Start-DigiLive-Controller.cmd --shortcuts` 创建或修复桌面快捷方式。`Start-DigiLive-Controller.cmd --browser` 打开浏览器模式。浏览器控制台地址为 `http://127.0.0.1:8030/control.html`。在本机使用 `controller/data/operator-password.txt` 中的口令登录。
- 虚拟摄像头在「输出与系统」核对连接，在伴侣中预览。无需另开舞台。
- 使用 WebRTC 时才需要在控制台生成舞台链接。OBS 浏览器源应使用签发的带 ticket 地址，刷新或重开请重新获取。舞台只包含画面和音频。首次播放或解除安全保持后，需手动允许声音。

## 3. 三分钟演练

1. 在本机演练模式登录，确认输出、形象、声音及演练卡。正式模式需核实当前商品卡、真实资料和待播讲解稿，不能使用演练卡。
2. 用「弹幕问答」的预览检查规则判定。需要测试打断时开启循环讲解，通过「弹幕接入」发送一条虚构的模拟弹幕。开启模型或在线合成后，测试文字会交给所配置的服务。
3. 到「最近收件」及「播报队列」核对来源、答复方式、播报结果和讲解恢复。真实评论接入见第 11 节。
4. 演练切品时核对 SKU 和卡 ID。待确认期间停止商品内容，切换完成后旧回答作废。超时后需按实际显示的卡对账。
5. 急停会中断引擎、取消待播内容并进入保持。确认画面和商品无误后再手动继续排播。使用浏览器舞台时，还需在舞台手动恢复声音。

## 4. HTTP API（全部为本机自建，非上游接口）

| 方法 | 路径 | 说明 |
|---|---|---|
| POST | `/v1/login` / `/v1/logout` | 操作员口令换 HttpOnly 会话 Cookie；失败限流 |
| GET | `/health` | 服务与引擎可达性、当前资料版本（需登录） |
| GET | `/v1/state` | 房间卡、舞台会话、排播、队列、最近切品（需登录） |
| GET | `/v1/catalog` | 商品与逐条事实（含出处原文、有效期、speakable） |
| POST | `/v1/catalog/facts` | 新增/更新事实，catalog_version+1；数值字段拒绝“待核实”等文本 |
| POST | `/v1/catalog/products` | 新增/更新商品（SKU、名称、别名、draft/active），供控制台管理 |
| POST | `/v1/catalog/scripts` | 按 SKU 整表替换讲解稿；保存后排播器立即重载 |
| POST | `/v1/qa/preview` | 只判定不播（静默/追问/回答/转人工） |
| POST | `/v1/events/comments` | 弹幕收件箱按来源、房间及事件 ID 去重，入站寿命 30 秒。支持 manual、wxlive、official、oba |
| GET | `/v1/dashboard` | 控制台状态、健康、能力、收件箱和评论接入摘要 |
| POST | `/v1/qa/trial` | 无声试答，按已保存的配置选择模型或资料，返回文案与耗时，不写入收件箱或排播队列 |
| GET/POST | `/v1/danmaku` | 查询状态或执行 auto、show、stop、start、test。auto 和 show 需要桌面宿主，start 仅用于第三方转发 |
| POST | `/v1/interaction` | 设置 scope（product、simple、all）、auto_start、当前 sku 的 presets 及 revision |
| POST | `/v1/break-in` | 设置 enabled、soft、wait_ready |
| GET | `/v1/card-capabilities` | 当前卡模式 mock/manual/local，能否请求/核验 |
| POST | `/v1/catalog/rooms/set-card` | 设置已确认演练卡（会递增 card_epoch） |
| POST | `/v1/catalog/switches` | 发起切品事务；同房间阻塞事务/重复 request_id 有明确结果，409 表示不能发起 |
| GET | `/v1/catalog/switches/{id}` | 事务状态 |
| POST | `/v1/catalog/switches/{id}/confirmations` | 回执确认：必须带 `observed_card_id`、`room_id`、`expected_card_epoch`；mock 只接受与目标 SKU 对应的卡，过期/错卡/急停/安全保持一律 409 |
| POST | `/v1/catalog/switches/{id}/fail` | 运营标记切品失败；房间卡立即 unknown，阻止继续播旧品 |
| POST | `/v1/catalog/switches/{id}/reconcile` | 超时/失败后对账实际卡；只接受观测值，成功后递增代际 |
| POST | `/v1/stage/ticket` | 操作员签发一次性舞台 ticket（15 分钟） |
| GET | `/v1/stage/state?lease=` | 舞台最小状态（急停/保持），租约即可读，用于本地静音 |
| GET | `/v1/stage` | 舞台快照（需登录） |
| POST | `/v1/stage/offer` | 带 `X-Stage-Ticket` 的 WebRTC offer 代理；成功后登记会话并下发租约 |
| POST | `/v1/stage/heartbeat` | 带 `X-Stage-Lease` 的心跳；45 秒无心跳可被新舞台接管 |
| POST | `/v1/stage/actions` | 带租约的 release/stop（只能操作自己的会话） |
| POST | `/v1/stage/session` | 运维直连登记（无 ticket；仅无活动会话时） |
| POST | `/v1/playout/actions` | pause/resume/loop_on/loop_off/estop/skip/clear_queue |
| GET | `/v1/inbox` | 最近收件箱（时间/来源/事件/内容/状态/原因） |
| GET | `/v1/utterances` / `/v1/audit` | 最近播报与操作记录 |
| GET | `/v1/config` | 头像/音色/LLM/TTS 配置；API Key 永远置空，只返回 `api_key_set` |
| GET | `/v1/avatars` | 扫描 `data/avatars` 的形象列表（帧数、coords、缩略图 URL） |
| GET | `/v1/avatars/thumb?id=` | 形象首帧缩略图（需登录，二进制 JPEG/PNG） |
| POST | `/v1/avatars/select` | 选中形象并写 `data/engine-avatar.txt`；需重启引擎生效 |
| POST | `/v1/avatars/generate` | 转发 multipart 到引擎 `POST /api/avatar/task`（wav2lip/musetalk） |
| GET | `/v1/avatars/tasks` | 代理引擎形象生成任务列表 |
| POST | `/v1/engine/restart` | 重启 8010 引擎（应用新形象/音色），等待 ping 成功 |
| GET | `/v1/voices` | Edge 中文音色清单（晓晓/晓伊/云希等）与当前值 |
| POST | `/v1/voices/select` | 应用 `voice_id` 和布尔值 `voice_locked`，清除未提交的旧音色缓存，下一句生效 |
| POST | `/v1/voices/cache` | `action` 取 `prepare` 或 `cancel`。用当前 Edge 音色预合成本机商品讲稿，不播音、不推进游标 |
| GET | `/v1/showcase` | 查看本场货架、商品 ID、报价冲突、素材匹配和手动配置 |
| POST | `/v1/showcase` | `read` 只读本场货架，`list_video` 只列本机目录，`plan` 无声预览，`save` 保存本机设置。真实切卡另需逐场核对与启用 |
| POST | `/v1/voices/preview` | 试听；舞台 live 时暂停排播，外部 TTS 或引擎 Edge 播放 |
| GET/POST | `/v1/models/llm` / `/v1/models/llm/save` | 读取/保存 OpenAI 兼容 LLM 配置（地址、模型、key、auto/assist/primary） |
| POST | `/v1/models/llm/test` | 真实调用一次 LLM，返回延迟/模型/回复 |
| GET/POST | `/v1/models/tts` / `/v1/models/tts/save` | 读取/保存 OpenAI `/audio/speech` TTS 配置 |
| POST | `/v1/models/tts/test` | 合成一句测试音并校验格式/字节数 |

示例（先登录拿 Cookie；控制台页面由登录表单完成同一件事，不在 HTML 里注入令牌）：

```bash
curl -s -c /tmp/ctl.cookie -X POST http://127.0.0.1:8030/v1/login \
  -H "Content-Type: application/json" -d '{"password":"<data/operator-password.txt>"}'
curl -s -b /tmp/ctl.cookie http://127.0.0.1:8030/v1/events/comments \
  -H "Content-Type: application/json" \
  -d '{"source":"manual","room_id":"rehearsal","text":"A11 多重？"}'
```

外部弹幕程序（官方授权适配器或 OBA）只需要 POST 这个入口；**不要绕过收件箱直接调 `/human`**，
否则会丢掉去重、证据、卡代际和审计。

## 5. 功能与验证范围

以下功能有离线测试覆盖。实际平台效果需在彩排中核实。

- 商品资料分层：每 SKU 独立事实、单位/条件/出处原文、有效期、`speakable`；资料更新递增版本。
- 有据问答：型号显式/“这个”/“另一款”解析、比较题（同单位同条件才比较）、缺证转人工、已核实链接按套餐报价、无依据的价格或库存只引导、跨型号回答不切卡、
  过滤控制指令，按范围处理闲聊、未知型号不回落当前款、全角归一化、复合问句按语义字段选择；缺出处/空值/单位不符拒绝发布；
  演练数据只能在演练模式播出，正式模式一律转人工。
- 弹幕收件箱：幂等去重、长度限制、返回判定和任务 ID，实际播出状态需查询收件箱、真实队列上限（默认 20，超出 429）、急停期间静默。
- 排播：单线程串行、播前复核（舞台 live/会话仍存在/卡已确认/卡代际/资料版本/寿命/讲解 SKU）、
  先等可信句尾再提交（超时取消而不是半句抢话）、`is_speaking` 起止跟踪、整组连播（`script_batch`，默认开启）、下一组 WAV 预生成/裁静音/预上传、暂停/继续/跳过/急停。等待模式会等整组结束。需要尽快插话时可开启备好语音后插播，或设 `CTL_CONTINUOUS_SCRIPTS=0` 使用逐段模式。
- 切品事务：`awaiting_confirmation → committed/failed/uncertain`，必须核对房间、目标卡、代际和截止时间；
  确认原子更新 SKU 与卡 ID；等待期间停商品内容；重启后未决事务转“待对账”并暂停商品内容。
- 舞台与急停：急停先本地静音舞台再中断引擎，提交路径带锁复核；关闭/刷新释放登记，引擎已无该会话时自动清理残留登记；

### 部署条件与尚待接入的能力

- 通过桌面内置视频号助手接收结构化评论，或选择兼容转发。账号权限、直播数据和观众端效果需在彩排中核实。
- 「商品切换」提供[点播和两种背景输出](docs/商品点播与背景.txt)。仅匹配时可以先读取货架。若需启用本场自动切卡，再由本人在助手中手动讲解主商品，重新读取并核对。后台演练卡、模拟弹幕和第三方回调不能触发助手点击。
- 自动点播通过 WebView2 读取已登录直播管理页的商品行，只点本场已核对的讲解控件。执行后需两次独立读到目标行处于讲解中，再等待背景呈现。若助手版本、账号权限或页面布局不支持读取，请人工切换并核对。控件回读仅代表助手页面所示状态。
- **形象生成**：已接入引擎 `POST /api/avatar/task`（wav2lip/musetalk），可在控制台上传一段正脸说话视频生成；
  生成质量取决于原视频，训练失败会在任务表里显示错误。生成后仍需“重启引擎”才会被加载。
- **声音来源** 讲解和回答默认锁定试听音色。只有取消锁定后才允许切换备用声音。未接入本地声音克隆。
- **OBS 录制** 请在目标电脑单独核对画面、声音输入、长时间运行情况及观看端效果。
- **打开舞台一直显示“舞台未连接”**：旧页面缓存或 ticket 已失效。关掉旧标签，从控制台重新点
  “打开舞台（给 OBS）”；页面会自动连接，连上后出现“点击开始以允许播放音频”。仍不行就 Ctrl+F5
  强刷，并确认控制台没有“安全保持”（有就先点“继续”）。
- **提示“已有活动舞台会话 / 舞台已在另一个窗口连接”**：引擎同时只允许 1 个舞台会话。先关掉旧舞台
  标签或窗口，再回控制台点“打开舞台”；新版本会等你关闭旧窗口并确认旧会话释放后再打开。
  若旧窗口已找不到，点控制台“强制释放舞台会话”，等约 45 秒心跳超时后重试。
- **舞台无声排查**：若点“开始”后仍没有声音，看控制台是否显示“浏览器阻止了自动播放”，
  再点一次“开始”或在地址栏允许本站播放声音；OBS 侧确认“桌面音频”未静音、监视器输出正确。
- **自动开播/推流、登录、价格修改**：明确不做。

## 6. 配置项（环境变量）

| 变量 | 默认 | 说明 |
|---|---|---|
| `CTL_PORT` | 8030 | 控制器端口；与 8010/8020 分开 |
| `CTL_ENGINE` | http://127.0.0.1:8010 | 引擎地址 |
| `CTL_DB` | `data/controller.db` | SQLite 路径 |
| `CTL_MODE` | rehearsal | 演练接受 manual 和 wxlive。正式模式要求核实资料、有效商品卡和已审核讲解稿 |
| `CTL_CARD_MODE` | mock | mock/manual/local；local 不提供模拟回执、不能设置演练卡 |
| `CTL_MAX_QUEUE` | 20 | 待播上限，超出 429 |
| `CTL_OPERATOR_PASSWORD` | 随机生成 | 控制台登录口令；生成在 `data/operator-password.txt`。不再通过页面注入或启动日志打印 |
| `CTL_SESSION_TTL` | 43200 | 登录会话有效期（秒） |
| `CTL_ROOM` | rehearsal | 房间别名；生产填真实房间的内部别名，不存平台 ID 明文 |
| `CTL_VOICE` | zh-CN-XiaoxiaoNeural | 实时合成音色（逐句 tts.ref_file） |
| `CTL_TOKEN` | 空 | 兼容旧脚本的 `X-Operator` 口令；设置后等价于操作员口令，优先级低于 `CTL_OPERATOR_PASSWORD` |

## 7. 测试

在项目根目录执行。建议 Python 3.11 以上，完整覆盖还需 NumPy、Pillow、Node.js 和 7-Zip。

```powershell
python -B controller/tests/run_offline.py
node controller/tests/ui_dashboard.cjs
node controller/tests/ui_workspace.cjs
.\pack.ps1 -Plan -SourcesOnly
```

两个前端回归脚本需要 `playwright-core` 和 Chromium，支持 `CHROME_EXE` 指定浏览器。所有前端请求都由合成数据响应。Python 测试入口会创建临时数据库、模拟引擎和合成音频，覆盖评论事件、模型回退、插播、切品、急停、会话、待机帧、音频时序和打包边界。测试时本机 18030 需空闲。`--node` 可显式指定 Node.js。`-Plan` 只预览打包清单，省略 `-SourcesOnly` 可检查完整运行时清单。完整包包含授权范围内的数字人素材，分发前需要复核。

## 8. 安全与合规提醒

- 仅监听 `127.0.0.1`；不要为了联调改成 `0.0.0.0` 或关防火墙。
- 请勿上传本机数据库、模型密钥、登录凭据、评论或操作日志。若密钥意外泄露，请立即撤销并更换。
- 示例商品数值全部是**演示数据**（每条 `source_quote` 带“【测试】”），上线前必须按实物铭牌、
  说明书、商品页逐条替换并复核；不能拿演示数值对外播报。
- 视频号弹幕与商品卡操作需账号方授权。工作台不逆向平台私有接口，不修改微信客户端，不自动登录。用户在自己的内置助手中确认本场权限后，软件才能操作讲解控件。

## 9. 控制台

- 「直播总控」可核对引擎、画面、接收器、当前卡、排播和收件箱。页面可见时约每两秒刷新。检测到虚拟摄像头时会隐藏不适用的舞台操作。
- 「商品与脚本」按 SKU 编辑讲解。正式播出前核实有效期和资料版本，修改依据后重新审核。「商品资料」记录条件、单位、原文和是否可播。
- 「商品切换」处理发起、核验和对账。「输出与系统」查看引擎会话和连接。「操作记录」查看排播、切品和保持记录。

## 10. 数字人、音色与模型

- 在「数字人形象」选定形象，停播后重启引擎应用。现有两套素材的自然待机适用于虚拟摄像头路径。更换原始素材后须重新评估闭口片段。
- 实时音色保存到 `data/engine-voice.txt`，下一句生效。`voice_locked` 默认为真。使用本机数字人时，未缓存的长稿段落直接经试听通道提交。回答预合成超时时仍使用同一声音。锁定外部服务后，试听、讲解和回答统一使用已保存的外部服务。关闭锁定后才可能切换到 Windows 中文音色。
- 提前准备讲稿会把当前商品的口播内容送交 Edge 在线语音服务。工作台只在点击并确认后开始这项批量任务。用 `playout.cache_job` 查看进度，用 `playout.last_voice` 查看上次成功提交的来源与音色。状态仅反映引擎提交，需在手机端检查实际出声与同步。
- 「声音与大模型」可保存和测试兼容 OpenAI 的 API。密钥留空表示不修改。`auto` 优先规则，`assist` 处理转人工问题，`primary` 让符合条件的问题优先走模型。生成内容仍需通过播前检查。连接测试会请求真实服务。

### 只读货架和视频自检

- `DigiLive.exe --read-shelf` 在使用者已经登录内置助手的情况下只读本场商品。此命令不启动引擎、不转发评论、不执行切卡。退出码 0 时，标准输出包含 `DigiLive-shelf-1` 格式的商品清单，`available` 和 `active` 仅为控件统计。需要登录时退出，请回到内置助手由本人登录。实时核对只能取自当前连接，导出的清单仅供编辑。
- 接口中的 `links[].product_id` 保存已核对的微信商品 ID。`priceKind` 区分 `fixed`、`promotion`、`from`、`unknown`。起价或没有唯一明确金额的行不能作为固定价自动点播。改价、换序或重新上架后应再次读取。三分钟后仍可查看同场读取结果，授权需要更新的核对凭据。
- `video.playlists` 按本机 SKU 存放相对于素材目录的有序文件名，支持一级子目录。未设置的 SKU 按名称自动匹配，显式空列表使用中性底。`python tests/check_video_playlists.py` 使用临时无声片段检查实际解码、轮播、切品和缺片行为，需可用的 FFmpeg。测试不接触直播输出。

## 11. 视频号弹幕接入

1. 从桌面启动工作台，在「弹幕接入」开启自动回答并在内置视频号助手扫码登录。状态显示「直播消息已接通」后发送新评论。可以选择下次启动自动接收。具体操作见 [桌面工作台](docs/桌面工作台.md)。
2. `desktop/Channels.cs` 在内置 WebView2 中监听视频号助手返回的直播消息。它过滤事件类型、昵称和无关字段，经父子进程匿名管道传给 `ctl/collector.py`。控制器过滤历史与重复消息，分开处理已备好语音、本地回答、商品模型和普通问题。无需截屏、前台窗口或其他采集程序。
3. `ctl/interaction.py` 支持每个商品独立预设。默认只回答商品问题。简单互动在本机生成，其他普通问题仅在手动选择相应范围后才会交给模型。实际模型地址由工作台配置，可以是外部服务。已接通时在后台为当前商品提前合成少量常用口播。
4. 第三方转发是独立备选项。只能与内置助手二选一。本机回调 `http://127.0.0.1:8040/wxlive` 或 `/forward` 接收 `{"events":[{"seq":"1","decoded_type":"comment","content":"这个多重？"}]}`。
5. 「语音备好再打断」允许等待模型和合成期间继续讲解，准备好后插播。手动提问只排队。收件记录区分已收到、已生成、转人工、规则回退、已播完和已取消。立即停声使用总控急停。
