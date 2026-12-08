# DigiLive 商品直播控制器

视频号带货数字人的**本机控制面**：商品资料 → 有据问答 → 弹幕收件箱 → 唯一排播器 → LiveTalking 引擎；
另附 OBS 用干净舞台页、切品卡护栏和可审计的操作记录。

配套规格见上一版的《视频号数字人商品直播开发计划与验收规范》。本仓库实现的是其中**本地可演示 M1**
与自建 M2 接口骨架；视频号真实弹幕、观众端商品卡、OBS 安装、授权人像/声音属于外部依赖，代码里保留
了可替换适配器位置，未假装已打通。

> **接手开发请先读 [docs/开发文档.md](docs/开发文档.md)**：架构、数据模型、核心机制、API 全表、测试、路线图、常见坑。

## 1. 目录

```
controller/
├─ ctl/            # 服务端（仅标准库：http.server + sqlite3）
│  ├─ store.py     # SQLite 持久化、资料版本、卡代际、审计
│  ├─ qa.py        # 意图/型号/证据规则；静默、追问、转人工
│  ├─ engine.py    # LiveTalking 客户端（/human /is_speaking /interrupt_talk /offer）
│  ├─ playout.py   # 单线程排播器：播前复核、串行提交、急停、循环补位
│  ├─ web.py       # HTTP API + 控制台/舞台静态页
│  └─ main.py      # 入口
├─ static/         # 控制台 control.html/js、舞台 stage.html、样式
├─ state/          # 首次启动的演示资料（全部标注“测试数据”）
├─ tests/          # 36 个单元 + 端到端测试（假引擎 + 真控制器进程）
└─ run.ps1 / run.bat
```

## 2. 依赖与启动

- Windows，Python 3.10+（在 PATH 中，或用环境变量 `PYTHON` 指定），**不需要 pip 安装任何包**。
- 数字人引擎：`D:\DigiLive\tools\LocalEngine.exe 2`（只起 8010 引擎）；
  或直接双击 `Start-DigiLive.exe`（会同时起 8020 后台，注意酷狗音乐占用 8020 时启动器会拒绝）。
  本控制器不依赖 8020。
- **一键启动（推荐）**：双击桌面 **“DigiLive 直播控制台”**，脚本会自动检查并启动
  引擎 8010、控制器 8030，然后打开控制台页面。首次启动引擎要等 30–60 秒加载模型。
  对应脚本为 `D:\DigiLive\Start-DigiLive-Controller.ps1`（可加 `-NoBrowser` 只起服务）。

- 手动启动：

```powershell
D:\DigiLive\tools\LocalEngine.exe 2
cd D:\DigiLive\controller
.\run.ps1                  # 或 python -m ctl.main --port 8030
```

- 打开：
  - 控制台 `http://127.0.0.1:8030/control.html`（本机操作，需口令登录）
  - 舞台链接**不是固定 URL**：登录后点控制台右上角 **“打开舞台（给 OBS）”**，会签发一次性 ticket
    并打开 `/stage?ticket=...`；舞台只含画面和声音，不含后台。页面会自动连接，连上后点
    **“开始”**允许播放声音。
  - OBS 用“浏览器源”填这个带 ticket 的地址；ticket 15 分钟有效，刷新/重开请从控制台重新获取。

## 3. 三分钟演练

1. 打开控制台，输入 `data/operator-password.txt` 里的口令登录（也可用环境变量
   `CTL_OPERATOR_PASSWORD` 指定；页面源码不会显示口令）。登录后点 **“设为演练卡 A09”**。
2. 点 **“打开舞台（给 OBS）”**，允许播放；视频出现即表示控制器已通过服务端代理完成 WebRTC
   协商、登记会话并下发只属于该页的租约。舞台不能控制排播，只能心跳/释放自己。
3. 控制台“弹幕测试”输入 `这个电池能拆下来吗？` → 发送；右侧应出现有据回答，数字人开始说。
4. 点 **开启循环讲解** → 当前 SKU 的整组讲解稿合并成一段一次提交，段与段之间不停顿；整组播放期间后台生成下一组的 WAV 并裁掉首尾静音，下一组用 `/humanaudio` 预上传，组与组之间实测约 0.68 秒（<1 秒）。设环境变量 `CTL_CONTINUOUS_SCRIPTS=0` 可退回逐段模式，便于评论在段间插入。
5. 切品：选 `A09 → A11` → 发起切品 → 排队中的 A09 旧回答会在确认后作废，等待期间不再派发任何商品内容；点 **模拟平台回执**（会校验 `observed_card_id` 必须是 `mock-A11`）。超时未回执会转“待对账”，旧卡立即置 unknown，需用 **对账** 选定实际卡。
6. **急停**：舞台先本地静音，控制器再中断引擎、取消排队并进入安全保持；恢复需人工点“继续”。
   急停/保持期间新评论静默、不能发起或确认切品；恢复后可重新打开舞台（ticket 始终可签发，避免“保持中取不到链接”的死锁）。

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
| POST | `/v1/events/comments` | 弹幕收件箱；source=manual/official/oba，按 (source, room, event_id) 去重；入站寿命 30 秒 |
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
| GET | `/v1/danmaku` | 视频号本机接收器状态、回调地址、计数、最近事件 |
| POST | `/v1/danmaku` | `start`/`stop`/`test`：启停接收器、模拟一条弹幕 |
| GET | `/v1/utterances` / `/v1/audit` | 最近播报与操作记录 |
| GET | `/v1/config` | 头像/音色/LLM/TTS 配置；API Key 永远置空，只返回 `api_key_set` |
| GET | `/v1/avatars` | 扫描 `data/avatars` 的形象列表（帧数、coords、缩略图 URL） |
| GET | `/v1/avatars/thumb?id=` | 形象首帧缩略图（需登录，二进制 JPEG/PNG） |
| POST | `/v1/avatars/select` | 选中形象并写 `data/engine-avatar.txt`；需重启引擎生效 |
| POST | `/v1/avatars/generate` | 转发 multipart 到引擎 `POST /api/avatar/task`（wav2lip/musetalk） |
| GET | `/v1/avatars/tasks` | 代理引擎形象生成任务列表 |
| POST | `/v1/engine/restart` | 重启 8010 引擎（应用新形象/音色），等待 ping 成功 |
| GET | `/v1/voices` | Edge 中文音色清单（晓晓/晓伊/云希等）与当前值 |
| POST | `/v1/voices/select` | 换实时音色；写 `data/engine-voice.txt`，下一句生效 |
| POST | `/v1/voices/preview` | 试听；舞台 live 时暂停排播，外部 TTS 或引擎 Edge 播放 |
| GET/POST | `/v1/models/llm` / `/v1/models/llm/save` | 读取/保存 OpenAI 兼容 LLM 配置（地址、模型、key、assist/primary） |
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

## 5. 已实现 / 未实现

已实现并自动验证：

- 商品资料分层：每 SKU 独立事实、单位/条件/出处原文、有效期、`speakable`；资料更新递增版本。
- 有据问答：型号显式/“这个”/“另一款”解析、比较题（同单位同条件才比较）、缺证转人工、价格/库存只引导、跨型号回答不切卡、
  注入与闲聊静默、未知型号不回落当前款、全角归一化、复合问句按语义字段选择；缺出处/空值/单位不符拒绝发布；
  演练数据只能在演练模式播出，正式模式一律转人工。
- 弹幕收件箱：幂等去重、长度限制、异步（HTTP 只回 202）、真实队列上限（默认 20，超出 429）、急停期间静默。
- 排播：单线程串行、播前复核（舞台 live/会话仍存在/卡已确认/卡代际/资料版本/寿命/讲解 SKU）、
  先等可信句尾再提交（超时取消而不是半句抢话）、`is_speaking` 起止跟踪、整组连播（`script_batch`，默认开启）、下一组 WAV 预生成/裁静音/预上传、暂停/继续/跳过/急停。整组连播时，评论要等整组播完才插入；需要段间插话请设 `CTL_CONTINUOUS_SCRIPTS=0`。
- 切品事务：`awaiting_confirmation → committed/failed/uncertain`，必须核对房间、目标卡、代际和截止时间；
  确认原子更新 SKU 与卡 ID；等待期间停商品内容；重启后未决事务转“待对账”并暂停商品内容。
- 舞台与急停：急停先本地静音舞台再中断引擎，提交路径带锁复核；关闭/刷新释放登记，引擎已无该会话时自动清理残留登记；

未实现（需要外部条件或另立任务，代码已留位）：

- **视频号真实弹幕**：需要账号权限与合法来源。目前只能 `source=manual`（控制台/测试工具）或
  自建适配器转发到 `/v1/events/comments`。OBA 未接入、未实机验证。
- **视频号商品卡真实切换/回读**：`CTL_CARD_MODE=mock` 只有演练卡；真实回执接口刻意未实现，
  以免把“本地按钮”误当平台成功。
- **形象生成**：已接入引擎 `POST /api/avatar/task`（wav2lip/musetalk），可在控制台上传一段正脸说话视频生成；
  生成质量取决于原视频，训练失败会在任务表里显示错误。生成后仍需“重启引擎”才会被加载。
- **离线声音克隆**：未接入 GPT-SoVITS/CosyVoice；实时音色仍是 Edge 在线音色。外部 OpenAI 兼容
  `/audio/speech` 声音大模型只用于评论回答和试听（失败自动回退 Edge），讲解稿连播仍走引擎 Edge。
- **OBS 录制**：OBS 32.1.2 已装在 `D:\ware\obs-studio\bin\64bit`。已验证 1080×1320@30fps、
  窗口采集 + 桌面音频能录到舞台画面和人声（`digilive-acceptance/OBS舞台竖屏_带声音_1080x1320.mp4`）；
  两小时长稳与正式推流仍需人工按规格 §5.6 实测。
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
| `CTL_MODE` | rehearsal | rehearsal 只收 manual 来源、回答加“（测试数据）”；live 只收核实资料（演练资料转人工） |
| `CTL_CARD_MODE` | mock | mock/manual/local；local 不提供模拟回执、不能设置演练卡 |
| `CTL_MAX_QUEUE` | 20 | 待播上限，超出 429 |
| `CTL_OPERATOR_PASSWORD` | 随机生成 | 控制台登录口令；生成在 `data/operator-password.txt`。不再通过页面注入或启动日志打印 |
| `CTL_SESSION_TTL` | 43200 | 登录会话有效期（秒） |
| `CTL_ROOM` | rehearsal | 房间别名；生产填真实房间的内部别名，不存平台 ID 明文 |
| `CTL_VOICE` | zh-CN-XiaoxiaoNeural | 实时合成音色（逐句 tts.ref_file） |
| `CTL_TOKEN` | 空 | 兼容旧脚本的 `X-Operator` 口令；设置后等价于操作员口令，优先级低于 `CTL_OPERATOR_PASSWORD` |

## 7. 测试

```powershell
cd D:\DigiLive\controller
python -m unittest discover -s tests -v
```

覆盖：无卡追问、有据回答与引擎参数、跨型号不切卡、价格不报价、闲聊/注入静默、事件去重、
暂停不派发、切品作废旧答、资料版本作废旧答、急停取消队列、审计留痕；另含全角/复合问句/未知型号/演练隔离规则、
未授权写入 401、错卡/过期回执 409、失败标记、释放会话、登录页可匿名打开、舞台 offer 必须带 ticket；
以及商品/脚本接口、收件箱、清队列、急停中仍可签发舞台 ticket 用于恢复、配置 Key 掩码、
LLM 保存 URL 校验、形象列表/非法选择、未知音色拒绝、视频号接收器回调/去重/模拟，共 **37 项**。

交付前复验：`python ../digilive-acceptance/check_acceptance.py`（60 条问答 + 业务边界）；
真机端到端可用 `tests/e2e_remedy.mjs`（需引擎、控制器、无头 Edge 就绪）。

## 8. 安全与合规提醒

- 仅监听 `127.0.0.1`；不要为了联调改成 `0.0.0.0` 或关防火墙。
- 本机数据库含测试资料与操作记录；不要连同密钥、账号 Cookie 一起外发。实践中出现过未遮盖的
  LLM Key，交接前请撤销轮换。
- 示例商品数值全部是**演示数据**（每条 `source_quote` 带“【测试】”），上线前必须按实物铭牌、
  说明书、商品页逐条替换并复核；不能拿演示数值对外播报。
- 视频号弹幕与商品卡操作需账号方书面授权；不逆向私有接口、不注入客户端、不自动登录。

## 9. 控制台 UI（2026-12-04）

- 页面默认展开全部十二个区块（无折叠）：直播总控、切品事务、弹幕与问答、视频号弹幕、商品资料、商品与脚本、播报队列、最近播报、操作记录、数字人形象、声音与大模型、系统与功能清单。
- 顶部可生成/复制舞台 ticket、强制释放舞台、刷新、退出；状态条显示引擎/舞台/商品卡/排播/运行/资料版本。
- 弹幕区可发评论、按判定过滤、查看最近收件箱（时间/来源/事件/内容/状态/原因）；队列可单条跳转或“取消全部待播句”。
- 商品与脚本区可新增/更新商品（SKU、名称、别名、状态），按 SKU 编辑讲解稿并整表保存；A12 六段循环按顺序播放，弹幕问答优先插入当前句结束后。
- 商品资料区可直接增改字段（值/单位/条件/出处/有效期/可播报），保存即递增资料版本并留历史。
- 系统区列出接口能力：运行模式、卡模式、可发起/可核验切品、平台卡状态、引擎说话状态、回环绑定、舞台 ticket+租约。
- 登录口令保存在 `data/operator-password.txt`；页面不注入令牌，登录后使用 HttpOnly Cookie。
- 页面 POST 必须已登录；若提示“未登录或操作口令错误”，重新登录即可，不要用多个旧标签共用一次会话。
- 数字人形象区：缩略图列表、当前形象、刷新、上传视频生成新形象、任务进度、“重启引擎应用形象”。选择或生成后必须重启引擎并重开舞台。
- 声音与大模型区：实时音色下拉/自定义、试听；LLM 开关、assist/primary、Base URL/模型/Key/温度/系统提示；TTS 开关、地址/模型/音色/格式。Key 输入框不回显，留空表示不修改。
- 视频号弹幕区：本机 HTTP 接收器（默认 `127.0.0.1:8040`），显示回调地址、运行状态、收到/回答/忽略/重复计数、最近事件；可启动/停止、复制回调、发模拟弹幕。真实接入需要 wxlivespy 等采集器把事件 POST 到该地址；视频号没有公开弹幕 API，不要相信“免采集器直接读取”的说法。
- 顶部“使用说明”打开七章帮助（开机、换形象、换声音、LLM、TTS、视频号弹幕、常见问题），不需要看文档即可操作。

## 10. 数字人、音色与模型使用要点

- **换形象**：上传 3–10 秒正脸说话视频（光线稳定、无遮挡）→ 填形象 ID（如 `host02`）→ 提交 → 在任务表看进度 → 完成后点“选择此形象” → 点“重启引擎应用形象” → 重新打开舞台。首次生成约 30 秒到数分钟，取决于视频长度与显卡。
- **换音色**：实时音色走 Edge，选中即写入 `data/engine-voice.txt` 并对下一句生效；已经开着的引擎会按每句 `tts.ref_file` 覆盖，所以不用重启也能换。外部 TTS 开启后，评论回答/试听走外部接口，失败自动回退 Edge。
- **LLM**：默认关闭。`assist` 只接管规则判为“转人工”的问题；`primary` 优先让 LLM 依据当前商品资料回答所有可答问题，失败回退规则。开启前先点“测试连接”。价格/库存仍由提示词约束为引导商品页，不直接报价。
- **TTS**：兼容 OpenAI `/audio/speech`（`{model,input,voice,response_format}`）。填地址、模型、音色后点“测试合成”；本机 index-tts 未启动时 8080 会连接失败，这是预期错误。
- **安全**：Key 只保存在本机 SQLite，页面只显示“已保存”；换机器或交接前轮换暴露过的 Key。

## 11. 视频号弹幕接入（2026-12-06）

1. 登录控制台，进入“视频号弹幕”，监听地址保持 `127.0.0.1`，端口默认 `8040`，房间填演练房间（如 `rehearsal`），点“启动接收”。
2. 页面会给出回调地址 `http://127.0.0.1:8040/wxlive`（`/forward` 也兼容）。把它填进 wxlivespy 或兼容采集器的上报地址。
3. 没有采集器时，用“模拟一条弹幕”验证：输入“A12 多重？”点发送，下方会出现判定/回答，`最近事件` 与 `/v1/inbox` 同步出现 `source=wxlive`。
4. 事件格式：`{"events":[{"seq":"1","decoded_type":"comment","nickname":"观众","content":"能上飞机吗？"}]}`；`enter`/`gift` 只记录，不回答；相同 `seq` 去重。
5. 接收器只监听本机回环，不对外网开放；停止后端口释放。真实视频号采集需要账号方授权，第三方抓取有合规风险。
6. 评论回答仍遵循资料证据、价格引导、急停/保持静默。
7. **弹幕优先（2026-12-08）**：控制台“弹幕与问答”底部勾选“视频号弹幕 / 画面字幕的问题优先回答”（默认开，`POST /v1/break-in {"enabled":true}`）。
   开启后，`source=screen`（画面字幕识别）或 `source=wxlive`（弹幕接收器）的问题会：打断正在播的讲解 → 立即回答 → 回答结束后自动恢复循环讲解（审计 `playout.break_in` / `playout.resume_script`）。
   多条问题按顺序答完再恢复；手动输入（manual）评论不打断。
8. **规则直答、答不上用大模型**：LLM 模式选“自动”（`mode=auto`）——规则资料里有就直接答（`evidence` 为资料 ID）；规则转人工/追问的交给 LLM 依据商品资料回答（`evidence` 为 `llm:<模型>`，回答带“（测试数据）”前缀与资料边界提示）；LLM 未启用或失败回退规则话术。
   已实测：`A12电池能拆下来吗？` → 规则直答；`这个箱子雨天能骑吗？` → LLM 回答并恢复讲解。
