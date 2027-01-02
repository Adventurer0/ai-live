"""本机 HTTP 服务：控制面 API + 操作台 + OBS 舞台页。

安全模型（仅回环部署）：
- 操作员用口令登录，服务端下发 HttpOnly + SameSite=Strict 会话 Cookie；口令不再写进页面或日志。
- 舞台页凭一次性 ticket（操作台生成，默认 15 分钟）连接；连接成功后拿到租约 lease，
  后续心跳/释放都必须携带该租约。旧页面迟到的释放不会影响新会话。
- 舞台超过 45 秒无心跳即被视为失联，排播闸门停止派发，避免“对着空舞台说话”。
"""
import json
import os
import re
import secrets
import subprocess
import sys
import threading
import time
import urllib.parse
import urllib.request
import uuid
from contextlib import nullcontext
from http.cookies import SimpleCookie
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

from . import avatars, collector, danmaku, dashboard, edge_tts, interaction, live_http, llm, realtime, script_import, store, tts, reply_rules
from .engine import Engine, EngineError
from . import avatar_lab
from .qa import analyze
from . import douyin, dualshelf, links, model_settings, scenery, shop_bridge, showcase

ROOT = Path(__file__).resolve().parent.parent
STATIC = ROOT / "static"
ROOM = os.environ.get("CTL_ROOM", "rehearsal")
CARD_MODE = os.environ.get("CTL_CARD_MODE", "mock")  # mock | manual | local
MODE = os.environ.get("CTL_MODE", "rehearsal")       # rehearsal | live
VOICE = os.environ.get("CTL_VOICE", "zh-CN-XiaoxiaoNeural")
ENGINE_BASE = os.environ.get("CTL_ENGINE", "http://127.0.0.1:8010")
ENGINE_EXE = Path(os.environ.get("CTL_ENGINE_EXE", r"D:\DigiLive\tools\LocalEngine.exe"))
ENGINE_VOICE_FILE = store.DATA / "engine-voice.txt"
MAX_QUEUE = int(os.environ.get("CTL_MAX_QUEUE", "20"))
# 软插播下回答要排在当前讲解句之后，寿命必须覆盖“等一整组连播播完”的最坏情况。
ANSWER_TTL_SOFT = int(os.environ.get("CTL_ANSWER_TTL_SOFT", "240"))

VOICES = [
    ("zh-CN-XiaoxiaoNeural", "晓晓 · 女声 · 自然"),
    ("zh-CN-XiaoyiNeural", "晓伊 · 女声 · 活泼"),
    ("zh-CN-XiaobeiNeural", "晓北 · 女声 · 东北"),
    ("zh-CN-XiaoniNeural", "晓妮 · 女声 · 陕西"),
    ("zh-CN-YunxiNeural", "云希 · 男声 · 年轻"),
    ("zh-CN-YunjianNeural", "云健 · 男声 · 沉稳"),
    ("zh-CN-YunyangNeural", "云扬 · 男声 · 新闻"),
    ("zh-CN-YunxiaNeural", "云夏 · 男声 · 少年"),
]
SESSION_TTL = 12 * 3600
TICKET_TTL = 900
LEASE_MAX_AGE = 45
STATE = None
SESSIONS = {}
LOGIN_FAILS = []


def _load_or_create_password():
    env = os.environ.get("CTL_OPERATOR_PASSWORD") or os.environ.get("CTL_TOKEN")
    if env:
        return env
    path = store.DATA / "operator-password.txt"
    path.parent.mkdir(parents=True, exist_ok=True)
    if path.exists():
        return path.read_text(encoding="utf-8").strip()
    pwd = secrets.token_urlsafe(9)
    path.write_text(pwd + "\n", encoding="utf-8")
    return pwd


OPERATOR_PASSWORD = _load_or_create_password()


def ctx_for(room):
    card = store.room_card(room)
    products = store.products()
    # 正式商品即便在本机彩排，也不混入演示款的通用别名、示例售价或规格。
    if any(p["sku"] == card["sku"] and p["status"] == "active" for p in products):
        products = [p for p in products if p["status"] == "active"]
    facts = {p["sku"]: store.fact_map(p["sku"]) for p in products}
    return {"active_sku": card["sku"], "confirmed": card["platform_state"] == "confirmed",
            "products": products, "facts": facts, "mode": MODE}


def _reject(message, code=400):
    return code, {"error": message}


# ---------- 操作员会话 ----------
def _session_new():
    sid = secrets.token_urlsafe(24)
    SESSIONS[sid] = time.time() + SESSION_TTL
    return sid


def _session_valid(sid):
    exp = SESSIONS.get(sid)
    if not exp:
        return False
    if exp < time.time():
        SESSIONS.pop(sid, None)
        return False
    return True


def _login_throttled():
    now = time.time()
    while LOGIN_FAILS and now - LOGIN_FAILS[0] > 60:
        LOGIN_FAILS.pop(0)
    return len(LOGIN_FAILS) >= 5


# ---------- 入站评论 ----------
def _enqueue(kind, text, payload, priority, base):
    """队列容量与入队在同一事务内判断；满则抛 BufferError。"""
    return store.utterance_add(kind, text, priority=priority, max_pending=MAX_QUEUE,
                               actor=str(payload.get("source") or "manual"), **base)


def _build_reply(text, ctx, cfg, result, source, *, rid=None, session=None, canceled=None):
    """真实回答和无声试答使用同一模型、超时与校验流程。试答不写入收件箱或回答缓存。"""
    lcfg = cfg.get("llm") or {}
    if source in ("wxlive", "douyin"):
        lcfg = {**lcfg, "_live": True}
    provider = result["reason"] if result.get("reason") in ("preset", "simple") else "rules"
    model_ms = None
    model_ctx = ctx
    if interaction.use_model(result, lcfg):
        cache_key = None
        cached = None
        if session is not None:
            cache_key = interaction.REPLIES.signature(text, ctx, result, cfg, session)
            cached = interaction.REPLIES.get(cache_key)
        if not cached and rid is not None:
            store.inbox_provider(rid, "llm_pending")
        started = time.monotonic()
        try:
            if result.get("reason") == "general":
                model_ctx = {}
                generate, args = llm.answer_general, (text, lcfg)
            else:
                model_ctx = llm.question_context(text, ctx, result)
                generate, args = llm.answer, (text, model_ctx, lcfg)
            spoken = cached or (realtime.MODEL.call(generate, *args) if source in ("wxlive", "douyin")
                                else generate(*args))
            if (interaction.private(spoken) or ((MODE == "live" or source == "douyin") and not llm.live_answer_supported(spoken, ctx, result))):
                provider = "llm_blocked"
                if rid is not None:
                    store.audit("llm.unverified", "system", str(rid))
            else:
                result["spoken"] = spoken
                result["action"] = "answer"
                result["evidence"] = f"llm:{lcfg.get('model')}"
                provider = "llm_cached" if cached else "llm"
                if cache_key and not cached and canceled is not None and not canceled():
                    interaction.REPLIES.put(cache_key, spoken)
        except realtime.ReplyTimeout:
            provider = "llm_timeout"
        except llm.LLMError:
            # 不在收件箱或审计中回显上游原始响应，保留规则的原始依据。
            provider = "llm_fallback"
        if provider in ("llm_fallback", "llm_blocked", "llm_timeout"):
            result = interaction.fallback(text, ctx, result, cfg)
        model_ms = None if cached else round((time.monotonic() - started) * 1000)
    return result, provider, model_ms, model_ctx


def _director():
    return getattr(STATE, "shop", None)


def _resolve(text, ctx, cfg):
    director = _director()
    if director and not director.armed and director.shelf():
        parsed = links.parse(text)
        if parsed:
            rows = director.shelf()
            bound = director.bindings
            # 未授权切卡时也不能把新货架上的编号当作上一次的套餐。
            if any(n not in bound or shop_bridge.mismatch(rows.get(n), bound[n])
                   for n in parsed["numbers"]):
                return {"action": "silent", "reason": "shelf_mismatch"}
            result = links.resolve(parsed, bound, ctx, cfg)
            if result is not None:
                return result
        if director.script_warning(ctx.get("active_sku")) and links._PRICE.search(text):
            return {"action": "silent", "reason": "shelf_mismatch"}
    if director and director.armed:
        if director.phase in ("switching", "returning", "video"):
            return {"action": "silent", "reason": "switch_pending"}
        parsed = links.parse(text)
        if not parsed and director.current and links._NET_PRICE.fullmatch(text.strip()):
            parsed = {"numbers": [director.current], "question": text.strip(), "text": text}
        if not parsed and director.current and re.fullmatch(
                r"(?:主播|请问|现在|这款|这件|这个|这台|这个箱子|箱子|商品|的|卖|这条链接|[，, ])*"
                r"(?:多少钱|什么价|啥价|卖多少|价格|怎么卖|报价|几块钱|多少元)(?:啊|呢|呀|吗|[?？。！! ])*", text):
            parsed = {"numbers": [director.current], "question": "多少钱", "text": text}
        if parsed:
            result = links.resolve(parsed, director.bindings, ctx, cfg)
            if result is not None:
                return result
    return interaction.resolve(text, ctx, cfg)


def _shop_reply(question, link):
    """开口前先取目标商品资料。价格已由对应链接单独播报，不允许模型改价。"""
    with store.read_snapshot():
        sku = link["sku"]
        ctx = ctx_for(ROOM)
        products = [x for x in ctx["products"] if x["sku"] == sku and x["status"] == "active"]
        if not products:
            return ""
        ctx.update(products=products, active_sku=sku, confirmed=True, mode="live",
                   facts={sku: ctx["facts"][sku]})
        cfg = store.config()
        text = re.sub(r"^(?:这个|这款|这台|它|他|的|那个|那个商品)[，, ]*", "", question)
        text = "这款" + text
        rule = interaction.resolve(question, ctx, cfg)
        if rule.get("reason") not in ("preset", "rule_disabled") and not rule.get("custom_rule"):
            rule = interaction.resolve(text, ctx, cfg)
    if rule["action"] == "silent" or rule.get("reason") in ("general", "simple"):
        return ""
    if rule["action"] == "answer":
        return rule["spoken"]
    answer, source, _, _ = _build_reply(text, ctx, cfg, rule, "wxlive")
    if source.startswith("llm") and not llm.live_answer_supported(answer["spoken"], ctx, rule):
        return rule.get("spoken", "")
    return answer.get("spoken", "")


def _shop_get():
    return (200, _director().status(detail=True)) if _director() else _reject("工作台尚未就绪", 409)


def _shop_post(payload):
    if not _director():
        return _reject("工作台尚未就绪", 409)
    try:
        return 200, _director().command(payload)
    except shop_bridge.CheckFailed as exc:
        return _reject(str(exc), 409)


def _douyin_get():
    with store.read_snapshot():
        return 200, {"settings": douyin.read(), "products": douyin.products(),
                     "catalog_version": store.catalog_version(), "receiver": collector.DOUYIN.status(),
                     "desktop": callable(getattr(STATE, "notify_douyin", None))}


def _douyin_comment(room, text, nickname, event_id, occurred_at="", *, current=None):
    text = interaction.without_nickname(text, nickname)
    if not text or interaction.private(text) or "@" in text or "＠" in text:
        return {"state": "silent", "reason": "private"}
    return answer_comment(dict(source="douyin", room_id=room, text=text, event_id=event_id,
                               occurred_at=occurred_at), current=current, internal_douyin=True)


def _douyin_lane(text):
    with store.read_snapshot():
        _, cfg, result = douyin.resolve(text, store.config(), live=True)
        if interaction.use_model(result, cfg.get("llm") or {}):
            return "general" if result.get("reason") == "general" else False
        return True


def _douyin_post(payload):
    feed = collector.DOUYIN
    action = payload.get("action")
    notify = getattr(STATE, "notify_douyin", None)
    with douyin.LOCK:
        if action == "stop":
            feed.stop()
            if callable(notify):
                notify(None, None)
        elif action == "save":
            if feed.active:
                return _reject("请先停止抖音接收，再修改房间或商品绑定", 409)
            douyin.save(payload)
        elif action == "test":
            question = str(payload.get("question") or "").strip()
            if not 1 <= len(question) <= 300:
                raise ValueError("请输入 1 至 300 字的模拟问题")
            with store.read_snapshot():
                _, cfg, result = douyin.resolve(question, store.config())
                return 200, {"result": result, "model": interaction.use_model(result, cfg.get("llm") or {})}
        elif action in ("start", "show"):
            if not callable(notify):
                return _reject("请在新版桌面工作台内开启抖音接收", 409)
            state = douyin.read()
            if action == "show":
                if not feed.active:
                    return _reject("请先开启抖音接收", 409)
                notify(feed.active, state["room"])
            else:
                if feed.active:
                    return _reject("抖音已开启，如要换房请先停止接收", 409)
                douyin.validate(state)
                if payload.get("revision") != state["revision"] or (
                        state["links"] and state.get("catalog_version") != store.catalog_version()):
                    return _reject("配置或商品资料已变化，请重新读取并核对后保存", 409)
                if payload.get("reviewed") is not True:
                    return _reject("请核对本场抖音房间、商品和报价，确认后再开启")
                token = feed.start(ROOM, _douyin_comment, _douyin_lane, _reply_context, expected_live=state["room"])
                try:
                    notify(token, state["room"])
                except Exception:
                    feed.stop()
                    raise
        else:
            raise ValueError("未知抖音接收操作")
        return _douyin_get()


def answer_comment(payload, *, current=None, internal_douyin=False):
    source = str(payload.get("source") or "manual")
    dy = source == "douyin" and internal_douyin and current is not None
    dy_stamp = douyin.stamp() if dy else None
    if not dy and source not in ("official", "oba", "manual", "wxlive"):
        raise ValueError("source 只能是 official/oba/manual/wxlive")
    # wxlive 只处理来自宿主管道或已开启的结构化转发。
    if not dy and MODE == "rehearsal" and source not in ("manual", "wxlive"):
        raise PermissionError("演练模式只接受 manual 和 wxlive 来源，官方或 OBA 接入需切换模式")
    room = str(payload.get("room_id") or "").strip()
    text = str(payload.get("text") or "").strip()
    event_id = str(payload.get("event_id") or "").strip()
    if not room or not text:
        raise ValueError("room_id 和 text 必填")
    if not event_id:
        event_id = str(uuid.uuid4())
    if len(text) > 300:
        raise ValueError("text 过长")
    store.ensure_room(room)
    ins = store.inbox_insert(source, room, event_id, text, str(payload.get("occurred_at") or ""))
    if ins is None:
        return {"state": "duplicate", "reason": "already_seen", "event_id": event_id}
    rid = ins["id"]
    if ins["state"] == "expired":
        return {"state": "expired", "reason": ins.get("reason") or "source_time_too_old",
                "event_id": event_id}
    expected_room = getattr(getattr(STATE, "playout", None), "room_id", ROOM)
    if room != expected_room:
        store.inbox_mark(rid, "rejected", "room_mismatch")
        return {"state": "rejected", "reason": "room_mismatch", "event_id": event_id}
    rs = store.run_state()
    if rs.get("estop"):
        store.inbox_mark(rid, "silent", "estop")
        return {"state": "silent", "reason": "estop", "event_id": event_id}
    if rs.get("safe_hold"):
        store.inbox_mark(rid, "silent", "safe_hold")
        return {"state": "silent", "reason": "safe_hold", "event_id": event_id}
    def canceled():
        return (current is not None and not current()) or (dy and (not dy_stamp or douyin.stamp() != dy_stamp))

    def discard(reason):
        if reason == "source_changed" and getattr(current, "expired", lambda: False)():
            reason = "reply_expired"
        store.inbox_mark(rid, "silent", reason)
        return {"state": "silent", "reason": reason, "event_id": event_id}

    if canceled():
        return discard("source_changed")
    if source in ("wxlive", "douyin") and STATE.playout.paused:
        return discard("operator_paused")
    # 固定提问时的商品、资料和舞台版本，延迟返回的模型答案仍须通过原版本门禁。
    card = store.room_card(room)
    if MODE == "live" and not store.card_ready(card, MODE, CARD_MODE):
        store.inbox_mark(rid, "silent", "card_not_confirmed")
        return {"state": "silent", "reason": "card_not_confirmed", "event_id": event_id}
    catalog_version = store.catalog_version()
    session_epoch = store.stage_get().get("session_epoch")
    cfg = store.config()
    if dy:
        with store.read_snapshot():
            ctx, cfg, result = douyin.resolve(text, cfg, live=True)
    else:
        ctx = ctx_for(room)
        result = _resolve(text, ctx, cfg)
    action = result.get("action")
    if action == "silent":
        store.inbox_mark(rid, "silent", result.get("reason", ""), sku=result.get("rule_sku"),
                         field=result.get("rule_key"))
        return {"state": "silent", "reason": result.get("reason"), "event_id": event_id}
    bcfg = cfg.get("break_in") or {}
    # 在请求模型前预留插播位置。慢请求、队列满、异常退出都要释放。
    slot = nullcontext("")
    ready = False
    if source in ("wxlive", "douyin", "official", "oba") and bcfg.get("enabled") and STATE is not None:
        soft = bool(bcfg.get("soft", True))
        ready = not soft and bool(bcfg.get("wait_ready", False))
        slot = nullcontext("ready") if ready else STATE.playout.preparing_answer(soft=soft)
    with slot as break_mode:
        if canceled():
            return discard("source_changed")
        session = None
        if source == "wxlive" and event_id.startswith("channels:") and current is not None:
            session = (room, card["card_epoch"], catalog_version, session_epoch, rs["run_epoch"],
                       collector.FEED.active, collector.FEED.epoch)
        result, provider, model_ms, model_ctx = _build_reply(
            text, ctx, cfg, result, source, rid=rid, session=session, canceled=canceled)
        action = result["action"]
        store.inbox_provider(rid, provider, model_ms, result.get("rule_key"),
                             result.get("rule_sku") or result.get("subject_sku") or card["sku"])
        if canceled():
            return discard("source_changed")
        if dy and result.get("reason") != "link_quote":
            if douyin.unsafe_offer(result.get("spoken", "")):
                return discard("dy_price")
            if (link := links.parse(text)) and result.get("spoken"):
                result["spoken"] = f"抖音{link['numbers'][0]}号链接，" + result["spoken"]
        # 规则只受引用事实的日期限制。模型看过整份上下文，不能在其任何依据过期后播出。
        evidence = result.get("evidence") or []
        deadlines = [f["valid_to"] for facts in (model_ctx.get("facts") or {}).values() for f in facts.values()
                     if f.get("valid_to") and f.get("speakable", True)
                     and (provider in ("llm", "llm_cached") or (isinstance(evidence, list) and f.get("id") in evidence))]
        # 软插播要等整组讲解结束，寿命需覆盖这段等待。
        base = dict(room_id=room, sku=result.get("subject_sku") or card["sku"], card_epoch=card["card_epoch"],
                    catalog_version=catalog_version, session_epoch=session_epoch, run_epoch=rs["run_epoch"],
                    expires_seconds=ANSWER_TTL_SOFT if break_mode == "soft" else 30,
                    evidence=result.get("evidence"), valid_until=min(deadlines, default=""))
        if dy:
            base["evidence"] = {"douyin_session": dy_stamp, "facts": evidence}

        def enqueue():
            if canceled():
                return None
            if action == "handoff":
                return _enqueue("handoff", result["spoken"], payload, 6, base)
            return _enqueue("answer", result["spoken"], payload, 8, base)

        try:
            if ready:
                utt = STATE.playout.enqueue_ready(enqueue, result["spoken"], rs["run_epoch"])
            else:
                utt = enqueue()
        except BufferError:
            store.inbox_mark(rid, "rejected", "queue_full")
            raise
        if utt is None:
            return discard("source_changed" if canceled() else "run_changed")
    meta = {"answer_provider": provider, "model_ms": model_ms}
    if action == "ask":
        store.inbox_mark(rid, "asked", result.get("reason", ""), utterance_id=utt["id"])
        return {"state": "asked", "answer": result["spoken"], "utterance_id": utt["id"],
                "event_id": event_id, "break_in": break_mode, **meta}
    if action == "handoff":
        store.inbox_mark(rid, "handoff", result.get("reason", ""), sku=result.get("subject_sku"),
                         field=result.get("field"), utterance_id=utt["id"])
        return {"state": "handoff", "answer": result["spoken"], "reason": result.get("reason"),
                "utterance_id": utt["id"], "event_id": event_id, "break_in": break_mode, **meta}
    store.inbox_mark(rid, "answered", result.get("reason", ""), sku=result.get("subject_sku"),
                     field=result.get("field"), utterance_id=utt["id"])
    return {"state": "answered", "answer": result["spoken"], "sku": result.get("subject_sku"),
            "field": result.get("field"), "evidence": result.get("evidence"),
            "utterance_id": utt["id"], "event_id": event_id, "break_in": break_mode, **meta}


def _wxlive_comment(room, text, nickname, event_id, occurred_at="", *, current=None):
    """去掉事件的展示昵称和明确的昵称前缀，仅将问题正文交给问答。"""
    text = interaction.without_nickname(text, nickname)
    if not text or interaction.private(text):
        return {"state": "silent", "reason": "private" if text else "empty"}
    return answer_comment({
        "source": "wxlive",
        "room_id": room,
        "text": text,
        "event_id": event_id,
        "occurred_at": occurred_at,
    }, current=current)


class Handler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"
    server_version = "DigiLiveController/1.2"

    def log_message(self, fmt, *args):
        pass

    def handle_one_request(self):
        try:
            super().handle_one_request()
        except (ConnectionResetError, ConnectionAbortedError):
            self.close_connection = True

    # ---------- 输出 ----------
    def _send(self, code, obj, ctype="application/json; charset=utf-8", cookie=None):
        body = obj.encode("utf-8") if isinstance(obj, str) else json.dumps(obj, ensure_ascii=False).encode("utf-8")
        self.send_response(code)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        if cookie:
            self.send_header("Set-Cookie", cookie)
        self.end_headers()
        self.wfile.write(body)

    def _file(self, path, ctype):
        try:
            data = path.read_bytes()
        except FileNotFoundError:
            return self._send(404, {"error": "not found"})
        self.send_response(200)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(data)))
        self.send_header("Cache-Control", "no-cache")
        self.end_headers()
        self.wfile.write(data)

    def _trial_video(self, ident):
        try:
            movie=avatar_lab.preview(ident)
            size=movie.stat().st_size
        except (ValueError,OSError):
            return self._send(404, {"error":"未找到试验视频"})
        start,end=0,size-1
        requested=self.headers.get("Range")
        if requested:
            match=re.fullmatch(r"bytes=(\d{1,16})-(\d{0,16})",requested)
            if not match:
                return self._send(416, {"error":"无效的播放范围"})
            start=int(match[1])
            end=min(end, int(match[2] or end))
            if start>end:
                return self._send(416, {"error":"播放范围超出视频"})
        with movie.open("rb") as f:
            self.send_response(206 if requested else 200)
            self.send_header("Content-Type", "video/mp4")
            self.send_header("Cache-Control","private, no-store")
            self.send_header("Accept-Ranges","bytes")
            if requested:
                self.send_header("Content-Range",f"bytes {start}-{end}/{size}")
            self.send_header("Content-Length",str(end-start+1))
            self.end_headers()
            f.seek(start)
            remaining=end-start+1
            try:
                while remaining>0:
                    block=f.read(min(remaining,262144))
                    if not block:
                        break
                    self.wfile.write(block)
                    remaining-=len(block)
            except (ConnectionError,TimeoutError):
                pass

    def _page(self, name):
        text = (STATIC / name).read_text(encoding="utf-8")
        self._send(200, text, "text/html; charset=utf-8")

    def _body(self):
        n = int(self.headers.get("Content-Length") or 0)
        raw = self.rfile.read(n) if n else b"{}"
        try:
            data = json.loads(raw or b"{}")
        except ValueError:
            raise ValueError("请求不是合法 JSON")
        if not isinstance(data, dict):
            raise ValueError("请求体必须是 JSON 对象")
        return data

    def _same_origin(self):
        if self.headers.get("Sec-Fetch-Site") == "cross-site":
            return False
        origin = self.headers.get("Origin")
        if not origin:
            return True
        host = self.headers.get("Host", "")
        return origin in (f"http://{host}", f"https://{host}")

    def _cookie_session(self):
        raw = self.headers.get("Cookie") or ""
        try:
            jar = SimpleCookie(raw)
        except Exception:
            return None
        morsel = jar.get("ctl_session")
        if morsel and _session_valid(morsel.value):
            return morsel.value
        return None

    def _operator_ok(self):
        if self._cookie_session():
            return True
        token = self.headers.get("X-Operator", "")
        return bool(token) and secrets.compare_digest(token, OPERATOR_PASSWORD)

    def _stage_lease(self, payload=None):
        lease = self.headers.get("X-Stage-Lease") or ""
        if not lease:
            q = urllib.parse.parse_qs(urllib.parse.urlparse(self.path).query)
            lease = (q.get("lease") or [""])[0]
        if not lease and payload:
            lease = str(payload.get("lease") or "")
        if not lease:
            return None
        return lease if secrets.compare_digest(lease, str(store.stage_get().get("lease_id") or "")) else None

    def _guard_operator(self):
        if not self._same_origin():
            return _reject("跨站请求被拒绝", 403)
        if not self._operator_ok():
            return _reject("未登录或操作口令错误", 401)
        return None

    # ---------- GET ----------
    def do_GET(self):
        parsed = urllib.parse.urlparse(self.path)
        path = parsed.path
        if path in ("/", "/control", "/control.html"):
            return self._page("control.html")
        if path in ("/stage", "/stage.html"):
            return self._page("stage.html")
        if path.startswith("/static/"):
            f = STATIC / path[len("/static/"):]
            if f.suffix not in (".css", ".js") or f.parent != STATIC:
                return self._send(404, {"error": "not found"})
            ctype = {"css": "text/css", "js": "application/javascript"}.get(f.suffix.lstrip("."), "application/octet-stream")
            return self._file(f, ctype + "; charset=utf-8")
        trial=re.fullmatch(r"/v1/avatars/trial/([0-9a-f]{32})\.mp4",path)
        if trial:
            if not self._operator_ok():
                return self._send(401, {"error":"请先登录"})
            return self._trial_video(trial[1])
        if path == "/v1/avatars/thumb":
            if not self._operator_ok():
                return self._send(401, {"error": "未登录或操作口令错误"})
            aid = (urllib.parse.parse_qs(parsed.query).get("id") or [""])[0]
            try:
                f = avatars.thumb_path(aid)
            except ValueError as e:
                return self._send(404, {"error": str(e)})
            if not f or not f.is_file():
                return self._send(404, {"error": "该形象没有缩略图"})
            ctype = "image/png" if f.suffix.lower() == ".png" else "image/jpeg"
            return self._file(f, ctype)
        if path == "/v1/stage/state":
            lease = self._stage_lease()
            if not lease and not self._operator_ok():
                return self._send(401, {"error": "需要舞台租约或操作员登录"})
            p = STATE.playout.snapshot()
            st = store.stage_get()
            return self._send(200, {"stage": st, "playout": p, "run": store.run_state(),
                                    "lease_age": store.stage_age_seconds(),
                                    "queue": store.queue_snapshot()[:10]})
        if not self._operator_ok():
            return self._send(401, {"error": "未登录或操作口令错误"})
        try:
            m = re.match(r"^/v1/catalog/switches/([0-9a-f-]{36})$", path)
            if m:
                code, obj = self._switch_get(m.group(1))
            else:
                fn = ROUTES_GET.get(path)
                if not fn:
                    return self._send(404, {"error": "not found"})
                code, obj = fn()
            self._send(code, obj)
        except Exception as e:
            self._send(500, {"error": f"{type(e).__name__}: {e}"})

    # ---------- POST ----------
    def do_POST(self):
        path = urllib.parse.urlparse(self.path).path
        if not self._same_origin():
            return self._send(403, {"error": "跨站请求被拒绝"})
        if path == "/v1/login":
            return self._login()
        if path == "/v1/logout":
            sid = self._cookie_session()
            if sid:
                SESSIONS.pop(sid, None)
            return self._send(200, {"ok": True},
                              cookie="ctl_session=; HttpOnly; SameSite=Strict; Path=/; Max-Age=0")
        if path in ("/v1/avatars/generate","/v1/avatars/trial"):
            if not self._operator_ok():
                return self._send(401, {"error": "未登录或操作口令错误"})
            length = int(self.headers.get("Content-Length") or 0)
            if length <= 0 or length > 500 * 1024 * 1024:
                return self._send(400, {"error": "上传内容为空或超过 500MB"})
            raw = self.rfile.read(length)
            ctype = self.headers.get("Content-Type", "")
            try:
                if path.endswith("/trial"):
                    return self._send(202,avatar_lab.submit(avatar_lab.parts(raw,ctype)))
                code, obj = _avatar_generate(raw, ctype)
                return self._send(code, obj)
            except ValueError as e:
                return self._send(400, {"error": str(e)})
            except OSError:
                return self._send(500, {"error":"保存失败，请检查磁盘空间和目录权限。"})
        m = re.match(r"^/v1/catalog/switches/([0-9a-f-]{36})/(confirmations|fail|reconcile)$", path)
        try:
            payload = self._body()
            if path == "/v1/stage/offer":
                if not store.ticket_valid(self.headers.get("X-Stage-Ticket", ""), ROOM):
                    return self._send(403, {"error": "舞台 ticket 无效、过期或房间不匹配；请从控制台重新打开舞台"})
                code, obj = _stage_offer(payload)
                return self._send(code, obj)
            if path in ("/v1/stage/heartbeat", "/v1/stage/actions"):
                lease = self._stage_lease(payload)
                if not lease:
                    return self._send(409, {"error": "舞台租约无效或已过期；请重新打开舞台"})
                fn = ROUTES_POST[path]
                code, obj = fn(payload, lease)
                return self._send(code, obj)
            if not self._operator_ok():
                return self._send(401, {"error": "未登录或操作口令错误"})
            if m:
                sid, op = m.group(1), m.group(2)
                if op == "confirmations":
                    code, obj = self._switch_confirm(sid, payload)
                elif op == "fail":
                    code, obj = self._switch_fail(sid, payload)
                else:
                    code, obj = self._switch_reconcile(sid, payload)
            else:
                fn = ROUTES_POST.get(path)
                if not fn:
                    return self._send(404, {"error": "not found"})
                code, obj = fn(payload)
            self._send(code, obj)
        except PermissionError as e:
            self._send(403, {"error": str(e)})
        except BufferError as e:
            self._send(429, {"error": str(e)})
        except reply_rules.RuleError as e:
            self._send(400, {"error": str(e), "issues": e.issues})
        except ValueError as e:
            self._send(400, {"error": str(e)})
        except EngineError as e:
            self._send(502, {"error": str(e)})
        except (llm.LLMError, tts.TTSError) as e:
            self._send(502, {"error": str(e)})
        except KeyError as e:
            self._send(400, {"error": f"字段缺失：{e}"})
        except Exception as e:
            self._send(500, {"error": f"{type(e).__name__}: {e}"})

    def _login(self):
        if _login_throttled():
            return self._send(429, {"error": "口令错误次数过多，请一分钟后再试"})
        try:
            payload = self._body()
        except ValueError as e:
            return self._send(400, {"error": str(e)})
        if not secrets.compare_digest(str(payload.get("password") or ""), OPERATOR_PASSWORD):
            LOGIN_FAILS.append(time.time())
            return self._send(401, {"error": "口令错误"})
        sid = _session_new()
        cookie = f"ctl_session={sid}; HttpOnly; SameSite=Strict; Path=/; Max-Age={SESSION_TTL}"
        return self._send(200, {"ok": True, "expires_in": SESSION_TTL}, cookie=cookie)

    def _switch_get(self, sid):
        s = store.switch_get(sid)
        if not s:
            return 404, {"error": "not found"}
        return 200, s

    def _switch_confirm(self, sid, payload):
        return STATE.playout.change_card(None, lambda: Handler._commit_confirm(sid, payload))

    @staticmethod
    def _commit_confirm(sid, payload):
        if error := _card_mode_error():
            return error
        kind = str(payload.get("kind") or "")
        if kind != CARD_MODE:
            return 422, {"error": f"当前卡模式 {CARD_MODE} 不允许这种回执：{kind or '空'}"}
        if payload.get("room_id") and payload["room_id"] != ROOM:
            return 409, {"error": "回执房间不一致"}
        sw = store.switch_get(sid)
        if sw and (error := _check_product(sw["to_sku"])):
            return error
        if kind == "manual" and (not str(payload.get("evidence") or "").strip()
                                 or not sw or sw["to_sku"] != payload.get("observed_sku")):
            return 400, {"error": "请核对实际 SKU 并填写核对依据"}
        rs = store.run_state()
        if rs.get("estop") or rs.get("safe_hold"):
            return 409, {"error": "急停/安全保持中不能提交切卡回执；请先恢复播出"}
        if not payload.get("observed_card_id"):
            return 400, {"error": "必须填写 observed_card_id（实际看到的卡）"}
        if payload.get("expected_card_epoch") is None:
            return 400, {"error": "必须填写 expected_card_epoch（确认时看到的卡代际）"}
        if not payload.get("room_id"):
            return 400, {"error": "必须填写 room_id"}
        res = store.switch_confirm(sid, kind,
                                   observed_card_id=str(payload.get("observed_card_id") or "").strip(),
                                   room_id=str(payload.get("room_id") or ""),
                                   evidence=str(payload.get("evidence") or ""),
                                   expected_epoch=payload.get("expected_card_epoch"))
        if res == "missing":
            return 404, {"error": "not found"}
        if res in ("stale", "epoch_mismatch"):
            return 409, {"error": "事务状态或卡代际已变化"}
        if res in ("expired", "card_mismatch", "observed_missing", "room_mismatch", "room_unknown"):
            return 409, {"error": f"回执未通过核验：{res}；请先对账"}
        return 200, store.switch_get(sid)

    def _switch_fail(self, sid, payload):
        if _director() and _director().armed:
            return _reject("请先转人工", 409)
        res = store.switch_fail(sid, str(payload.get("reason") or "manual"))
        if res == "missing":
            return 404, {"error": "not found"}
        if res == "stale":
            return 409, {"error": "事务已不是可失败状态"}
        return 200, store.switch_get(sid)

    def _switch_reconcile(self, sid, payload):
        return STATE.playout.change_card(None, lambda: Handler._commit_reconcile(sid, payload))

    @staticmethod
    def _commit_reconcile(sid, payload):
        if error := _card_mode_error():
            return error
        kind = str(payload.get("kind") or CARD_MODE)
        observed = str(payload.get("observed_card_id") or "").strip()
        sku = str(payload.get("observed_sku") or "").strip()
        evidence = str(payload.get("evidence") or "").strip()
        if kind != CARD_MODE:
            return 422, {"error": "对账方式与当前卡模式不一致"}
        if not observed or payload.get("room_id") != ROOM or payload.get("expected_card_epoch") is None:
            return 400, {"error": "必须提供当前房间、商品卡代际和实际卡 ID"}
        if kind == "manual":
            if not evidence or not sku:
                return 400, {"error": "请核对实际 SKU 并填写核对依据"}
            if error := _check_product(sku):
                return error
        res = store.switch_reconcile(sid, observed, room_id=ROOM, observed_sku=sku,
                                     expected_epoch=payload["expected_card_epoch"],
                                     kind=kind, evidence=evidence or "local-simulation")
        if res == "missing":
            return 404, {"error": "not found"}
        if res == "stale":
            return 409, {"error": "事务已完成或不可对账"}
        if res in ("room_mismatch", "observed_missing", "card_mismatch", "room_unknown", "epoch_mismatch"):
            return 409, {"error": f"对账未通过核验：{res}"}
        return 200, store.switch_get(sid)


# ---------- 路由表 ----------
def _reconcile_stage():
    """浏览器异常退出时引擎已无该会话，控制器登记不应继续挡新舞台。"""
    st = store.stage_get()
    sid = st.get("sessionid")
    if not sid:
        return st
    try:
        if sid not in STATE.engine.sessions():
            if store.stage_release_observed(st):
                store.audit("stage.reconcile", "system", f"{sid[:8]} 引擎已无此会话，登记已清理")
            return store.stage_get()
    except EngineError:
        pass
    return st


def _health():
    out = {"ok": True, "engine": getattr(STATE.engine, "base", ENGINE_BASE), "catalog_version": store.catalog_version(),
           "mode": MODE, "card_mode": CARD_MODE, "run": store.run_state()}
    try:
        out["engine_reachable"] = STATE.engine.ping()
    except EngineError:
        out["engine_reachable"] = False
    st = _reconcile_stage()
    if st.get("sessionid"):
        try:
            out["engine_speaking"] = STATE.engine.speaking(st["sessionid"])
        except EngineError as e:
            if "session not found" in str(e).lower() and store.stage_release_observed(st):
                out["session_cleared"] = True
    return 200, out


def _dashboard():
    data = dashboard.snapshot(STATE, ROOM, MODE, CARD_MODE)
    if _director():
        data["shop"] = _director().status()
    if collector.DOUYIN.active:
        data["douyin"] = {k: v for k, v in collector.DOUYIN.status().items() if k != "recent"}
    data["draft_scope"] = uuid.uuid5(uuid.NAMESPACE_URL, str(store.DB_PATH.resolve())).hex
    host = getattr(STATE, "desktop", None)
    if host is not None:
        data["desktop"] = host.status()
    return 200, data


def _state():
    _reconcile_stage()
    return 200, {"room": ROOM, "card": store.room_card(ROOM), "stage": store.stage_get(),
                 "playout": STATE.playout.snapshot(), "run": store.run_state(),
                 "stats": store.stats(), "queue": store.queue_snapshot(),
                 "switches": store.switches_recent(5, room=ROOM), "voices": VOICES,
                 "config": _public_config(), "card_mode": CARD_MODE, "mode": MODE,
                 "lease_age": store.stage_age_seconds()}


def _catalog():
    with store.read_snapshot():
        bound = {}
        for link in links.read().get("links", []):
            bound.setdefault(link["sku"], []).append(link["number"])
        imported = {row["key"].split(":", 1)[1] for row in store.q(
            "SELECT key FROM meta WHERE key GLOB 'script_import:*'")}
        products = []
        today = store.today()
        for p in store.products():
            sku = p["sku"]
            active, expired = [], []
            for fact in store.facts(sku, include_expired=True):
                (expired if fact["valid_to"] and fact["valid_to"] < today else active).append(fact)
            products.append({**p, "facts": active, "expired_facts": expired,
                             "script_review": store.script_review(sku), "has_import": sku in imported})
        return 200, {"version": store.catalog_version(), "products": products,
                     "trash": store.deleted_products(), "product_links": bound,
                     "scripts": store.scripts(), "today": today, "supports_permanent": True,
                     "import_model": script_import.model_info(store.config()["llm"])}


def _save_import(payload):
    result = script_import.save(payload)
    if STATE:
        STATE.playout.reload_scripts()
    return 200, result


def _set_fact(payload):
    ver = store.set_field(str(payload["sku"]), str(payload["field"]), payload["value"],
                          str(payload.get("unit") or ""), str(payload.get("condition") or ""),
                          str(payload.get("source_quote") or ""), bool(payload.get("speakable", True)),
                          str(payload.get("valid_from") or ""), str(payload.get("valid_to") or ""))
    return 200, {"catalog_version": ver}


def _operator_text(payload, limit):
    text = payload.get("text")
    if not isinstance(text, str) or not 1 <= len(text.strip()) <= limit or "\x00" in text:
        raise ValueError(f"请输入 1 到 {limit} 字的播报内容")
    return text.strip()


def _say(payload):
    text = _operator_text(payload, 300)
    timing = payload.get("timing")
    if timing not in ("now", "after"):
        raise ValueError("请选择立即插播或接着播")
    keys = ("card_epoch", "catalog_version", "session_epoch", "run_epoch")
    if (any(type(payload.get(k)) is not int for k in keys) or payload.get("room_id") != ROOM
            or not isinstance(payload.get("sku"), str) or not payload["sku"]):
        raise ValueError("请刷新总控，核对当前商品和舞台")
    context = {k: payload[k] for k in (*keys, "room_id", "sku")}
    return STATE.playout.enqueue_direct(text, context, immediate=timing == "now", max_pending=MAX_QUEUE)


def _edit_script_line(payload):
    """只替换当前商品的一个段落。核对、保存、游标换算之间不能并发切品。"""
    text = _operator_text(payload, 600)
    sku, index, version = (payload.get(k) for k in ("sku", "index", "expected_version"))
    if (not isinstance(sku, str) or not sku or type(index) is not int or type(version) is not int
            or type(payload.get("card_epoch")) is not int or len(text.splitlines()) != 1):
        raise ValueError("请选择原稿中的一段，分段调整请使用完整讲稿编辑器")
    director, player = _director(), STATE.playout
    with (director.transition if director else nullcontext()), player._submit_lock, store.LOCK:
        card = store.room_card(ROOM)
        if (sku != card.get("sku") or payload["card_epoch"] != card["card_epoch"]
                or store.switch_active(ROOM) or player.spotlight):
            raise ValueError("当前商品已变化或正在切换，请重新载入")
        if director and (director.activating or (director.armed and
                (director.phase != "idle" or not director.ready(card)))):
            raise ValueError("请等自动切卡核对完成、恢复主商品后再改稿")
        if version != store.catalog_version():
            raise ValueError("讲稿或商品资料已有更新，请先重新载入")
        lines = [s["text"] for s in store.scripts() if s["sku"] == sku]
        if not 0 <= index < len(lines) or text == lines[index]:
            raise ValueError("请选中一段并修改内容后保存")
        review = store.script_review(sku) or {}
        until = review["until"] if review.get("valid") else ""
        permanent = review.get("permanent") is True
        if ((not review.get("valid") and player.mode == "live") or payload.get("approved_until", "") != until
                or payload.get("approved_permanent", False) is not permanent):
            raise ValueError("请核对本段内容、报价和正式稿有效期")
        cfg = links.read()
        if cfg["revision"]:
            if (cfg["catalog_version"] != version or (director and director.cfg != cfg)
                    or links.references([text]) != links.references([lines[index]])):
                raise ValueError("商品绑定已变化或涉及链接变更，请在完整编辑器修改并重新核对商品卡")
            links.validate(cfg, links.catalog(), complete=False)
            if director and (issue := director.script_warning(sku)):
                raise ValueError(issue)
        lines[index] = text

        def save(conn):
            store.set_scripts([{"sku": sku, "text": line} for line in lines], sku_only=sku,
                              approved_until=until, permanent=permanent, expected_version=version, _conn=conn)
            if cfg["revision"]:
                # 只延续本次重新核对过的原绑定，不变更映射、报价或自动切卡授权。
                cfg.update(catalog_version=version + 1, revision=cfg["revision"] + 1)
                script_import._write_meta(conn, "showcase", cfg)

        store.tx(save)
        if director:
            director.cfg = cfg
            director.items = links.catalog()
        player.reload_scripts(edited_line=index)
        player._wake.set()
        return 200, {"ok": True, "version": version + 1, "text": text, "index": index}


def _set_scripts(payload):
    sku = str(payload.get("sku") or "").strip()
    texts = [str(t).strip() for t in (payload.get("texts") or []) if str(t).strip()]
    if not sku:
        raise ValueError("sku 必填")
    if not texts:
        raise ValueError("至少保留一段脚本，不能清空")
    if not any(p["sku"] == sku for p in store.products()):
        raise ValueError("未知 sku")
    until = str(payload.get("approved_until") or "").strip()
    permanent = payload.get("approved_permanent", False)
    version = payload.get("expected_version")
    director = _director()
    with (director.transition if director else nullcontext()), store.LOCK:
        previous = store.script_review(sku) or {}
        # 仅改变已核对原稿的期限时，沿用同版本的链接、报价及短讲。过期绑定不在这里恢复。
        period_only = (previous.get("valid") and (permanent or until)
                       and bool(previous.get("permanent")) != bool(permanent)
                       and texts == [s["text"] for s in store.scripts() if s["sku"] == sku])
        cfg = links.read() if period_only else None
        keep = bool(cfg and cfg["revision"] and cfg["catalog_version"] == version and
                    (not director or (director.cfg == cfg and not director.armed and not director.activating)))

        def save(conn):
            n = store.set_scripts([{"sku": sku, "text": t} for t in texts], sku_only=sku,
                                  approved_until=until, permanent=permanent, expected_version=version, _conn=conn)
            if keep:
                cfg.update(catalog_version=version + 1, revision=cfg["revision"] + 1)
                script_import._write_meta(conn, "showcase", cfg)
            return n

        n = store.tx(save)
        if keep and director:
            director.cfg = cfg
            director.items = links.catalog()
    if STATE:
        STATE.playout.reload_scripts()
    return 200, {"ok": True, "count": n, "scripts": store.scripts(), "review": store.script_review(sku),
                 "version": store.catalog_version()}


def _recycle_product(payload, *, restore=False):
    sku = payload.get("sku")
    if not isinstance(sku, str) or not re.fullmatch(r"[A-Z0-9_-]{1,24}", sku):
        raise ValueError("请选择有效商品")
    if payload.get("confirmed") is not True:
        raise ValueError("请先确认商品操作")
    director, player = _director(), STATE.playout
    with (director.transition if director else nullcontext()), player._submit_lock, store.LOCK:
        if director and (director.armed or director.activating):
            return _reject("已启用自动切卡，请先转人工再管理回收站", 409)
        if director and director.cfg != links.read():
            return _reject("商品绑定已变化，请刷新后重试", 409)
        result = store.recycle_product(sku, payload.get("expected_version"), restore=restore)
        if director:
            director.cfg = links.read()
            director.items = links.catalog()
        player.reload_scripts()
        player._wake.set()
        return 200, result


def _add_product(payload):
    sku = str(payload.get("sku") or "").strip().upper()
    name = str(payload.get("name") or "").strip()
    aliases = payload.get("aliases") or []
    if isinstance(aliases, str):
        aliases = [a.strip() for a in aliases.replace("，", ",").split(",") if a.strip()]
    if not re.fullmatch(r"[A-Z0-9_-]{1,24}", sku):
        raise ValueError("sku 只能使用字母、数字、下划线或短横线，最长 24 位")
    out = store.upsert_product(sku, name, aliases, str(payload.get("status") or "draft"), actor="operator")
    return 200, out


def _inbox():
    return 200, {"inbox": store.inbox_recent(30), "counts": store.comment_counts()}


def _preview(payload):
    return 200, _resolve(str(payload.get("text") or ""),
                                    ctx_for(str(payload.get("room_id") or ROOM)), store.config())


def _trial(payload):
    """操作员主动试答。没有收件、入队、相机、声音或打断动作。"""
    text = interaction.without_nickname(payload.get("text"), payload.get("nickname"))
    if not text or len(text) > 300:
        raise ValueError("请输入 1 到 300 字的虚构问题")
    if interaction.private(text):
        return 200, {"state": "silent", "reason": "private"}
    version = _reply_context()
    with store.read_snapshot():
        if MODE == "live" and not store.card_ready(store.room_card(ROOM), MODE, CARD_MODE):
            return 200, {"state": "silent", "reason": "card_not_confirmed"}
        ctx, cfg = ctx_for(ROOM), store.config()
        decision = _resolve(text, ctx, cfg)
    if decision.get("action") == "silent":
        return 200, {"state": "silent", "reason": decision.get("reason")}
    result, provider, model_ms, _ = _build_reply(text, ctx, cfg, decision, "wxlive")
    if version != _reply_context():
        return 409, {"error": "回答设置、商品资料或场次已变化，请重新试答"}
    return 200, {"state": {"answer": "answered", "ask": "asked"}.get(result["action"], result["action"]),
                 "reason": result.get("reason"), "answer": result["spoken"],
                 "answer_provider": provider, "model_ms": model_ms}


def _comments(payload):
    return 202, answer_comment(payload)


def _danmaku_get():
    cfg = store.config().get("danmaku") or {}
    return 200, dashboard.danmaku_status(cfg, desktop=callable(getattr(STATE, "notify_feed", None)))


_capture_lock = threading.RLock()


def _danmaku_action(payload):
    # 模拟问答也可能需要等待模型和联网语音，不能在这段时间阻塞停止接收。
    if str(payload.get("action") or "").strip().lower() in ("test", "simulate"):
        return _change_receiver(payload)
    with _capture_lock:
        return _change_receiver(payload)


def _change_receiver(payload):
    action = str(payload.get("action") or "").strip().lower()
    cfg = store.config().get("danmaku") or {}
    notify = getattr(STATE, "notify_feed", None)
    if action in ("auto", "show"):
        if not callable(notify):
            return 409, {"error": "内置视频号助手需要从 DigiLive 桌面工作台启动。"}
        if action == "show" and not collector.FEED.active:
            return 409, {"error": "请先开启自动接收"}
        if danmaku.RECEIVER.status()["running"]:
            return 409, {"error": "请先停止第三方转发接收，避免同一问题回答两次。"}
        token = collector.FEED.start(ROOM, _wxlive_comment, _quick_reply, _reply_context,
                                     getattr(STATE, "warm_replies", None))
        try:
            notify(token)
        except (OSError, ValueError):
            collector.FEED.stop()
            return 503, {"error": "桌面助手未就绪，请重启工作台。"}
        return 200, {"ok": True, "receiver": collector.FEED.status()}
    if action in ("start", "restart"):
        if collector.FEED.active:
            return 409, {"error": "请先停止内置接收，避免接入两份相同的评论。"}
        host = str(payload.get("host") or cfg.get("host") or "127.0.0.1")
        port = payload.get("port", cfg.get("port") or 8040)
        room = str(payload.get("room") or cfg.get("room") or ROOM).strip()
        if not room:
            raise ValueError("room 不能为空")
        if room != ROOM:
            raise ValueError("接收器房间与当前排播房间不一致")
        st = danmaku.RECEIVER.start(host, port, room, _wxlive_comment)
        store.config_update({"danmaku": {"enabled": True, "host": st["host"],
                                         "port": st["port"], "room": room}},
                            actor="operator")
        store.audit("danmaku.start", "operator", f"{host}:{st['port']} room={room}")
        return 200, {"ok": True, "receiver": st}
    if action == "stop":
        if _director():
            _director().disable("已停止接收助手弹幕")
        live_http.CHAT.close()
        if collector.FEED.active:
            collector.FEED.stop()
            if callable(notify):
                notify(None)
            return 200, {"ok": True, "receiver": collector.FEED.status()}
        st = danmaku.RECEIVER.stop()
        store.config_update({"danmaku": {"enabled": False}}, actor="operator")
        store.audit("danmaku.stop", "operator", f"port={st['port']}")
        return 200, {"ok": True, "receiver": st}
    if action in ("test", "simulate"):
        if MODE == "live":
            return 409, {"error": "直播模式已关闭模拟弹幕，请用预览检查规则"}
        text = str(payload.get("text") or "").strip()
        if not text:
            raise ValueError("text 不能为空")
        nickname = str(payload.get("nickname") or "模拟观众").strip()[:80]
        if danmaku.RECEIVER.status()["running"]:
            out = danmaku.RECEIVER.simulate(text, nickname, "comment")
            result = out.get("results", [{}])[-1] if out.get("results") else out
        else:
            # 未启动也允许单条验收，但不会计入接收器统计。
            result = _wxlive_comment(ROOM, text, nickname,
                                     f"sim-{int(time.time() * 1000)}")
        return 200, {"ok": True, "result": result, "receiver": danmaku.RECEIVER.status()}
    raise ValueError("action 只能是 auto/show/start/stop/test")


def _reply_context():
    # 不含心跳时间等高频变化字段，只有导致回答失效的变化才丢弃等待中的问题。
    with store.read_snapshot():
        state = store.run_state()
        stage = store.stage_get()
        return (state["run_epoch"], store.room_card(ROOM)["card_epoch"], store.catalog_version(),
                stage["session_epoch"], stage.get("lease_id"), live_http.CHAT.revision,
                (store.config().get("interaction") or {}).get("revision", 0))


def _warm_replies(token):
    """为已接通的视频号助手逐句预热当前商品回答。不中断排播，也不合成观众原话。"""
    feed = collector.FEED
    previous, retry = None, 0
    while token == feed.active:
        time.sleep(2)
        try:
            if token != feed.active or feed.pending or feed.status()["phase"] != "online":
                continue
            state = STATE.playout
            if state.paused or state.estop or state.safe_hold or state._external_locked():
                continue
            with store.read_snapshot():
                key = (_reply_context(), state.voice)
                if previous == key and time.monotonic() < retry:
                    continue
                texts = interaction.warmable(ctx_for(ROOM), store.config())
            previous, retry = key, time.monotonic() + 180
            for text in texts:
                if token != feed.active or feed.pending or feed.status()["phase"] != "online":
                    retry = 0
                    break
                if not edge_tts.cached(text, key[1]):
                    if state.paused or state._external_locked() or key != (_reply_context(), state.voice):
                        break
                    edge_tts.synthesize(text, key[1], timeout=12)
        except Exception:
            # 网络故障不应拖住接收线程或不断重试。
            retry = time.monotonic() + 45


def _quick_reply(text):
    with store.read_snapshot():
        cfg, ctx = store.config(), ctx_for(ROOM)
        result = _resolve(text, ctx, cfg)
        if result.get("action") == "silent":
            return None
        if interaction.use_model(result, cfg.get("llm") or {}):
            if result.get("reason") == "general":
                return "general"
            session = (ROOM, store.room_card(ROOM)["card_epoch"], store.catalog_version(),
                       store.stage_get()["session_epoch"], store.run_state()["run_epoch"],
                       collector.FEED.active, collector.FEED.epoch)
            cached = interaction.REPLIES.get(interaction.REPLIES.signature(text, ctx, result, cfg, session))
            return "cached" if cached else False
    voice = getattr(getattr(STATE, "playout", None), "voice", None)
    if voice and edge_tts.cached(result["spoken"], voice):
        return "cached"
    return True


def _interaction_status(room, settings=None, sku=None):
    options = (store.config() if settings is None else settings).get("interaction") or {}
    sku = sku if sku is not None else store.room_card(room).get("sku")
    return {"scope": options.get("scope", "product"), "auto_start": bool(options.get("auto_start")),
            "sku": sku, "presets": interaction.preset_text(options, sku),
            "revision": options.get("revision", 0)}


def _interaction_save(payload):
    scope = str(payload.get("scope") or "")
    if scope not in interaction.SCOPES:
        raise ValueError("请选择只答商品、简单互动或其他问题")
    with _capture_lock, store.LOCK:
        current = _interaction_status(ROOM)
        if payload.get("revision") is not None and payload["revision"] != current["revision"]:
            return 409, {"error": "回答设置已更新，请刷新后重新核对"}
        patch = {"scope": scope, "revision": current["revision"] + 1}
        if "auto_start" in payload:
            if not isinstance(payload["auto_start"], bool):
                raise ValueError("启动选项格式错误")
            patch["auto_start"] = payload["auto_start"]
        if "presets" in payload:
            sku = current["sku"]
            if not sku or payload.get("sku") != sku:
                return 409, {"error": "当前商品已变化，请重新核对预设问答"}
            patch["presets"] = {sku: interaction.parse_presets(payload["presets"])}
        store.config_update({"interaction": patch}, actor="operator")
    return 200, {"ok": True, "interaction": _interaction_status(ROOM)}


def _caps():
    card = store.room_card(ROOM)
    rs = store.run_state()
    return 200, dashboard.card_capabilities(ROOM, CARD_MODE, card, rs, MODE)


def _card_mode_error():
    if _director() and (_director().armed or _director().activating):
        return 409, {"error": "自动切卡正在接管讲解卡，请先转人工"}
    if CARD_MODE not in ("mock", "manual"):
        return 403, {"error": "请在平台中控核实商品卡，本地不能修改"}
    if MODE == "live" and CARD_MODE == "mock":
        return 409, {"error": "直播模式不能使用演练卡，请切换到人工核卡模式"}
    return None


def _check_product(sku):
    product = next((p for p in store.products() if p["sku"] == sku), None)
    if not product:
        return 400, {"error": "未知 SKU"}
    if MODE == "live" and product["status"] != "active":
        return 409, {"error": "请先核实商品资料并启用该商品"}
    return None


def _set_card(payload):
    sku = str(payload.get("sku") or "").strip()
    manual = CARD_MODE == "manual"
    card_id = str(payload.get("card_id") or ("" if manual else f"mock-{sku}")).strip()
    evidence = str(payload.get("evidence") or "").strip() if manual else "演练卡设置"
    expected = payload.get("expected_card_epoch")

    def validate():
        error = _card_mode_error() or _check_product(sku)
        if error:
            return error
        card = store.room_card(ROOM)
        if store.switch_active(ROOM):
            return 409, {"error": "有未完成的切品事务，请先核对实际商品卡"}
        if expected is not None and int(expected) != card["card_epoch"]:
            return 409, {"error": "商品卡已变化，请刷新"}
        if manual:
            if (payload.get("room_id") != ROOM or expected is None or not evidence or not card_id
                    or card_id.lower().startswith("mock-")):
                return 400, {"error": "请核对房间和商品，并填入实际卡 ID 及核对依据"}
            if card["confirmation_kind"] == "manual" and card["platform_state"] == "confirmed" and card["sku"] != sku:
                return 409, {"error": "已有人工确认的商品，请使用切品流程"}
        elif card_id != f"mock-{sku}":
            return 400, {"error": "演练卡必须与所选 SKU 相符"}
        return None

    def commit():
        error = validate()
        if error:
            return error
        card = store.set_room_card(ROOM, sku, card_id, store.room_card(ROOM)["card_epoch"] + 1,
                                   "confirmed", CARD_MODE, evidence)
        return 200, card

    return STATE.playout.change_card(validate, commit, stop_old=True)


def _stage():
    return 200, {"stage": store.stage_get(), "playout": STATE.playout.snapshot(), "run": store.run_state()}


def _stage_ticket(_payload=None):
    # ticket 只是建连凭证；安全保持/急停时仍需允许打开舞台，否则 engine_lost
    # 的现场无法重连，形成“必须先恢复才能开舞台、但恢复又依赖舞台”的死锁。
    return 200, store.ticket_create(ROOM, TICKET_TTL)


def _stage_offer(payload):
    _reconcile_stage()
    current = store.stage_get()
    if current.get("sessionid") and current.get("state") == "live":
        age = store.stage_age_seconds()
        if age is None or age <= LEASE_MAX_AGE:
            return 409, {"error": "已有活动舞台会话（旧舞台窗口仍在连接）。请先关闭旧舞台标签/窗口，等待约 45 秒心跳释放后重试；不要在旧舞台未关闭时打开新窗口。"}
        store.stage_release(current.get("lease_id") or "")
        store.audit("stage.takeover", "operator", f"旧舞台 {str(current.get('sessionid'))[:8]} 心跳超时，被新连接替换")
    avatar_id = str(payload.get("avatar") or store.config().get("avatar_id") or "wav2lip256_avatar1")
    sdp = str(payload.get("sdp") or "")
    try:
        data = STATE.engine.offer(sdp, avatar_id)
    except EngineError as e:
        # 引擎 max_session=1。舞台窗口被强杀/浏览器崩溃/系统休眠时，引擎侧会话
        # 不会自行释放，控制器登记却已是 stopped —— 两侧脱节后新舞台永远报
        # "Maximum session limit reached"，且引擎没有单独关闭会话的接口，
        # 只能重启引擎清空。这里只在“控制器无登记”时判定为孤儿会话才自动重启，
        # 有登记说明是真实的另一个窗口，仍按 409 让用户先关旧窗口。
        if "Maximum session limit" not in str(e):
            raise
        if store.stage_get().get("sessionid"):
            raise
        orphans = []
        try:
            orphans = [str(x) for x in STATE.engine.sessions()]
        except EngineError:
            pass
        store.audit("stage.orphan", "system",
                    f"引擎残留会话 {[s[:8] for s in orphans]} 占满名额，自动重启引擎清理")
        code, obj = _engine_restart()
        if code != 200:
            raise EngineError(f"舞台名额被引擎残留会话占满，且自动重启引擎失败：{obj.get('error') or obj}")
        data = STATE.engine.offer(sdp, avatar_id)
    sid = data.get("sessionid")
    if sid is None:
        raise ValueError("引擎没有返回 sessionid")
    st = store.stage_get()
    epoch = int(st.get("session_epoch") or 0) + 1
    store.stage_set(sessionid=str(sid), epoch=epoch, state="live", avatar=avatar_id)
    lease = store.stage_lease_new(epoch)
    data["lease"] = lease
    data["epoch"] = epoch
    store.audit("stage.offer", "system", f"session={str(sid)[:8]} epoch={epoch}")
    return 200, data


def _stage_session(payload):
    """运维直连登记（不带 ticket）；只在无活动会话时可用。"""
    sid = str(payload.get("sessionid") or "")
    if not sid:
        raise ValueError("sessionid 必填")
    current = store.stage_get()
    if current.get("sessionid") and current.get("state") == "live":
        return 409, {"error": "已有活动舞台会话"}
    st = store.stage_get()
    epoch = int(st.get("session_epoch") or 0) + 1
    avatar = str(payload.get("avatar_id") or st.get("avatar_id") or "wav2lip256_avatar1")
    stage = store.stage_set(sessionid=sid, epoch=epoch, state="live", avatar=avatar)
    lease = store.stage_lease_new(epoch)
    return 200, {"stage": stage, "lease": lease, "epoch": epoch}


def _stage_release_operator(_payload=None):
    """控制台强制释放舞台登记；用于旧页面已关闭但心跳还没超时的场景。"""
    st = store.stage_get()
    if not st.get("sessionid"):
        return 200, {"ok": True, "released": False, "stage": st}
    old = str(st.get("sessionid"))
    store.stage_set(clear_session=True, state="stopped")
    store.audit("stage.release", "operator", f"控制台强制释放 {old[:8]}")
    return 200, {"ok": True, "released": True, "old_sessionid": old,
                 "stage": store.stage_get()}


def _stage_heartbeat(payload, lease):
    ok = store.stage_touch(lease)
    if not ok:
        return 409, {"error": "舞台租约失效，请重新打开舞台"}
    return 200, {"ok": True, "playout": STATE.playout.snapshot(), "run": store.run_state()}


def _stage_actions(payload, lease):
    action = str(payload.get("action") or "")
    if action == "stop":
        STATE.playout.emergency_stop()
        store.stage_release(lease)
    elif action == "release":
        store.stage_release(lease)
        store.audit("stage.release", "stage", "页面主动释放")
    elif action == "reconnect":
        store.stage_state("recovering")
    else:
        raise ValueError("未知 action")
    return 200, {"stage": store.stage_get(), "playout": STATE.playout.snapshot(), "run": store.run_state()}


def _playout(payload):
    action = str(payload.get("action") or "")
    if action == "pause":
        return 200, STATE.playout.pause()
    if action == "resume":
        return 200, STATE.playout.resume()
    if action == "loop_on":
        if _director() and (issue := _director().script_warning(store.room_card(ROOM).get("sku"))):
            return 409, {"error": issue}
        if MODE == "live":
            card = store.room_card(ROOM)
            if not store.card_ready(card, MODE, CARD_MODE) or not store.script_ready(card["sku"], MODE):
                return 409, {"error": "请先确认正式商品卡，并在商品与脚本中核对讲稿有效期"}
        return 200, STATE.playout.set_loop(True)
    if action == "loop_off":
        return 200, STATE.playout.set_loop(False)
    if action in ("estop", "emergency_stop", "emergency-stop"):
        stopped = STATE.playout.emergency_stop()
        if _director() and (_director().armed or _director().activating):
            _director().disable("已急停，重新启用前请核对本场商品")
        return 200, stopped
    if action == "skip":
        return 200, STATE.playout.skip()
    if action in ("clear_queue", "clear-queue"):
        director = _director()
        if director and director.armed:
            director.clear_requests()
        return 200, STATE.playout.clear_queue()
    raise ValueError("未知 action")


def _switch_create(payload):
    room = str(payload.get("room_id") or ROOM)
    target = str(payload.get("to_sku") or "").strip()
    request_id = str(payload.get("request_id") or uuid.uuid4())
    if request_id.lower().startswith("shop:"):
        return _reject("该切换标识由桌面助手保留")
    expected = payload.get("expected_card_epoch")
    seconds = int(payload.get("deadline_seconds") or 30)

    def validate():
        error = _card_mode_error() or _check_product(target)
        if error:
            return error
        if room != ROOM:
            return 409, {"error": "切品请求与当前房间不一致"}
        card = store.room_card(room)
        prior = store.switch_by_request(room, request_id)
        if prior:
            if prior["to_sku"] == target:
                return 202, prior
            return 409, {"error": "同一 request_id 已经用于不同的切品请求"}
        if not store.card_ready(card, MODE, CARD_MODE):
            return 409, {"error": "当前商品卡未确认，不能切品"}
        if expected is None or int(expected) != card["card_epoch"]:
            return 409, {"error": "商品卡已变化，请刷新后再发起"}
        if target == card["sku"]:
            return 409, {"error": "已在讲解这件商品"}
        pending = store.switch_active(room)
        if pending:
            return 409, {"error": "已有未完成的切品事务", "switch_id": pending["id"]}
        return None

    def commit():
        res = store.switch_create(room, store.room_card(room)["sku"], target, request_id, expected, seconds)
        if res["result"] not in ("new", "existing"):
            return 409, {"error": "切品状态已变化，请刷新后重试"}
        return 202, store.switch_get(res["id"])

    return STATE.playout.change_card(validate, commit, stop_old=True)


def _audit():
    return 200, {"audit": store.audit_tail(40)}


def _utts():
    return 200, {"utterances": store.utterance_recent(30)}


def _profiles():
    current = store.config().get("voice_id") or VOICE
    return 200, {"profiles": [
        {"voice_id": vid, "label": label, "online": True, "current": vid == current,
         "note": "Edge 在线音色；需要网络，语速不可控"} for vid, label in VOICES
    ], "current": current}


def _public_config():
    cfg = json.loads(json.dumps(store.config(), ensure_ascii=False))
    for part in ("llm", "tts"):
        item = cfg.get(part) or {}
        item["api_key_set"] = bool(item.get("api_key"))
        item["api_key"] = ""
        cfg[part] = item
    cfg.pop("screen", None)
    cfg["voices"] = [{"voice_id": vid, "label": label} for vid, label in VOICES]
    cfg["avatars"] = avatars.list_avatars(cfg.get("avatar_id") or avatars.current_select())
    cfg["avatar_limits"] = avatars.generation_limits(ENGINE_BASE)
    return cfg


def _config_get():
    return 200, _public_config()


def _apply_model(part, payload):
    return model_settings.save(part, payload)


def _break_in_save(payload):
    enabled = bool(payload.get("enabled"))
    patch = {"break_in": {"enabled": enabled}}
    if "soft" in payload:
        patch["break_in"]["soft"] = bool(payload.get("soft"))
    if "wait_ready" in payload:
        patch["break_in"]["wait_ready"] = bool(payload["wait_ready"])
    store.config_update(patch, actor="operator")
    cfg = store.config().get("break_in") or {}
    return 200, {"ok": True, "break_in": {"enabled": bool(cfg.get("enabled")),
                                          "soft": bool(cfg.get("soft", True)), "wait_ready": cfg.get("wait_ready")}}


def _llm_save(payload):
    cfg = _apply_model("llm", payload)
    live_http.CHAT.close()
    interaction.REPLIES.clear()
    return 200, {"ok": True, "llm": {**{k: v for k, v in cfg.items() if k != "api_key"},
                                     "api_key_set": bool(cfg.get("api_key"))}}


def _llm_test(_payload=None):
    cfg = store.config().get("llm") or {}
    return 200, llm.test(cfg)


def _tts_save(payload):
    cfg = _apply_model("tts", payload)
    if STATE and getattr(STATE, "playout", None):
        STATE.playout.set_voice(STATE.playout.voice, provider_changed=True)
    return 200, {"ok": True, "tts": {**{k: v for k, v in cfg.items() if k != "api_key"},
                                     "api_key_set": bool(cfg.get("api_key"))}}


def _tts_test(_payload=None):
    cfg = store.config().get("tts") or {}
    return 200, tts.test(cfg)


def _voice_select(payload):
    vid = str(payload.get("voice_id") or "").strip()
    known = {v for v, _ in VOICES}
    if not re.match(r"^[A-Za-z0-9_.:-]{1,80}$", vid):
        raise ValueError("音色 ID 不合法")
    if vid not in known and not payload.get("custom"):
        raise ValueError("未知音色；如需自定义请勾选 custom")
    locked = payload.get("voice_locked", store.config().get("voice_locked", True))
    if type(locked) is not bool:
        raise ValueError("请选择是否锁定试听音色")
    store.config_update({"voice_id": vid, "voice_locked": locked})
    try:
        ENGINE_VOICE_FILE.parent.mkdir(parents=True, exist_ok=True)
        ENGINE_VOICE_FILE.write_text(vid, encoding="utf-8")
    except OSError:
        pass
    STATE.playout.set_voice(vid, locked=locked)
    store.audit("voice.select", "operator", vid)
    return 200, {"ok": True, "voice_id": vid, "voice_locked": locked, "applies": "from next sentence"}


def _voice_cache(payload):
    if payload.get("action") not in ("prepare", "cancel"):
        raise ValueError("请选择准备或取消讲稿缓存")
    return STATE.playout.cache_script(cancel=payload.get("action") == "cancel")


def _voice_preview(payload):
    text = str(payload.get("text") or "你好，我是数字人主播，现在用这个声音和你说话。")[:120]
    cfg = store.config()
    requested = payload.get("voice_id")
    if requested is not None:
        if not isinstance(requested, str) or not re.fullmatch(r"[A-Za-z0-9_.:-]{1,80}", requested):
            raise ValueError("音色 ID 不合法")
        cfg["voice_id"] = requested
    return STATE.playout.preview(text, cfg)


def _avatars_get():
    cfg = store.config()
    return 200, {"avatars": avatars.list_avatars(cfg.get("avatar_id") or avatars.current_select()),
                 "current": cfg.get("avatar_id") or avatars.current_select(),
                 "root": str(avatars.AVATAR_ROOT)}


def _avatar_select(payload):
    aid = avatars.select(str(payload.get("avatar_id") or ""))
    store.config_update({"avatar_id": aid})
    store.audit("avatar.select", "operator", aid)
    return 200, {"ok": True, "avatar_id": aid, "needs_restart": True,
                 "note": "引擎在启动时加载形象；点“重启引擎应用形象”，然后重新打开舞台"}


def _avatar_tasks():
    if getattr(getattr(STATE, "desktop", None), "mode", None) in ("audio", "external"):
        return 200, {"tasks": []}
    return 200, {"tasks": avatars.list_tasks(ENGINE_BASE)}


def _avatar_generate(raw, content_type):
    if getattr(getattr(STATE, "desktop", None), "mode", None) in ("audio", "external"):
        return 409, {"error": "独立工作台请在自己的数字人引擎中管理形象"}
    out = avatars.generate(ENGINE_BASE, raw, content_type)
    return 202, out


def _engine_pid():
    try:
        out = subprocess.check_output(["netstat", "-ano", "-p", "tcp"], text=True,
                                      encoding="mbcs", errors="replace", timeout=10)
    except Exception:
        return None
    for line in out.splitlines():
        if ":8010" in line and "LISTENING" in line.upper():
            parts = line.split()
            if parts:
                try:
                    return int(parts[-1])
                except ValueError:
                    return None
    return None


def _engine_restart(_payload=None):
    desktop = getattr(STATE, "desktop", None)
    if desktop is not None:
        return desktop.restart()
    # 测试/托管环境可用 CTL_ENGINE_RESTART_URL 指向引擎自带的重启端点，
    # 免去 taskkill + 拉起 exe；生产环境不设该变量，走下面的进程重启。
    hook = os.environ.get("CTL_ENGINE_RESTART_URL")
    if hook:
        req = urllib.request.Request(hook, data=b"{}", method="POST",
                                     headers={"Content-Type": "application/json"})
        with urllib.request.urlopen(req, timeout=30) as r:
            r.read()
        deadline = time.time() + 30
        while time.time() < deadline:
            try:
                if STATE.engine.ping():
                    return 200, {"ok": True, "pid": None, "note": "引擎已重启；请重新打开舞台"}
            except EngineError:
                pass
            time.sleep(0.5)
        return 504, {"error": "引擎重启后未就绪"}
    pid = _engine_pid()
    if pid:
        subprocess.run(["taskkill", "/PID", str(pid), "/F"], capture_output=True, timeout=15)
    deadline = time.time() + 20
    while time.time() < deadline and _engine_pid():
        time.sleep(0.5)
    if not ENGINE_EXE.is_file():
        raise ValueError(f"找不到引擎程序：{ENGINE_EXE}")
    subprocess.Popen([str(ENGINE_EXE), "2"], cwd=str(ENGINE_EXE.parent.parent),
                     creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
    deadline = time.time() + 60
    last = ""
    while time.time() < deadline:
        try:
            if STATE.engine.ping():
                return 200, {"ok": True, "pid": _engine_pid(), "note": "引擎已重启；请重新打开舞台"}
        except EngineError as e:
            last = str(e)
        time.sleep(1)
    return 504, {"error": f"引擎重启后未就绪：{last}"}


ROUTES_GET = {
    "/v1/avatars/trial": lambda: (200, avatar_lab.history()),
    "/health": _health, "/v1/state": _state, "/v1/dashboard": _dashboard, "/v1/catalog": _catalog,
    "/v1/card-capabilities": _caps, "/v1/stage": _stage,
    "/v1/audit": _audit, "/v1/utterances": _utts, "/v1/host-profiles": _profiles,
    "/v1/inbox": _inbox, "/v1/config": _config_get, "/v1/avatars": _avatars_get,
    "/v1/douyin": _douyin_get,
    "/v1/danmaku": _danmaku_get, "/v1/showcase": _shop_get,
    "/v1/avatars/tasks": _avatar_tasks, "/v1/voices": _profiles,
    "/v1/models/llm": lambda: (200, _public_config()["llm"]),
    "/v1/models/tts": lambda: (200, _public_config()["tts"]),
}
ROUTES_POST = {
    "/v1/avatars/trial/actions": avatar_lab.change,
    "/v1/catalog/facts": _set_fact, "/v1/qa/preview": _preview, "/v1/qa/trial": _trial,
    "/v1/events/comments": _comments, "/v1/danmaku": _danmaku_action,
    "/v1/douyin": _douyin_post,
    "/v1/qa/rules": reply_rules.manage, "/v1/interaction": _interaction_save, "/v1/showcase": _shop_post,
    "/v1/catalog/rooms/set-card": _set_card,
    "/v1/stage/ticket": _stage_ticket, "/v1/stage/offer": _stage_offer,
    "/v1/stage/session": _stage_session, "/v1/stage/heartbeat": _stage_heartbeat,
    "/v1/stage/actions": _stage_actions, "/v1/stage/release": _stage_release_operator, "/v1/playout/actions": _playout,
    "/v1/catalog/switches": _switch_create,
    "/v1/catalog/scripts": _set_scripts, "/v1/catalog/products": _add_product,
    "/v1/catalog/products/delete": _recycle_product,
    "/v1/catalog/products/restore": lambda data: _recycle_product(data, restore=True),
    "/v1/catalog/scripts/line": _edit_script_line, "/v1/playout/say": _say,
    "/v1/catalog/import/prepare": script_import.start, "/v1/catalog/import/status": script_import.poll,
    "/v1/catalog/import/save": _save_import, "/v1/catalog/import/original": script_import.original,
    "/v1/avatars/select": _avatar_select, "/v1/engine/restart": _engine_restart,
    "/v1/models/llm/save": _llm_save, "/v1/models/llm/test": _llm_test,
    "/v1/models/tts/save": _tts_save, "/v1/models/tts/test": _tts_test,
    "/v1/voices/cache": _voice_cache, "/v1/voices/select": _voice_select, "/v1/voices/preview": _voice_preview,
    "/v1/break-in": _break_in_save,
}


def serve(host="127.0.0.1", port=8030):
    if host not in ("127.0.0.1", "localhost", "::1"):
        raise SystemExit("为防误用，控制器只允许绑定回环地址")
    # 端口已被占用时先退出，不能让第二个控制器启动排播或重置正在使用的数据库。
    with ThreadingHTTPServer((host, port), Handler) as httpd:
        _run_controller(httpd)


def _run_controller(httpd):
    global STATE
    store.init()
    store.recover_playout()
    from .playout import Playout
    STATE = type("S", (), {})()
    STATE.desktop = getattr(httpd, "desktop", None)
    STATE.notify_douyin = getattr(httpd, "notify_douyin", None)
    STATE.notify_feed = getattr(httpd, "notify_feed", None)
    STATE.warm_replies = _warm_replies
    if getattr(STATE.desktop, "mode", None) == "audio":
        STATE.engine = STATE.desktop
        # 该安装有自己的数据库。异常退出后不能继承旧播放器的租约。
        stale = store.stage_get()
        if stale.get("sessionid"):
            store.stage_release_observed(stale)
    else:
        STATE.engine = Engine(ENGINE_BASE)
    STATE.dashboard_probe = dashboard.EngineProbe(STATE.engine)
    STATE.playout = Playout(STATE.engine, room_id=ROOM,
                          voice=store.config().get("voice_id") or VOICE, mode=MODE, card_mode=CARD_MODE)
    tag = getattr(STATE.desktop, "frame_tag", None)
    STATE.scene = scenery.Background(getattr(httpd, "notify_video", None), tag=tag if isinstance(tag, str) else None)
    if isinstance(tag, str) and tag:
        # 每次都取当前进程，重启时不继承上一台引擎残留的声卡故障。
        def audio_stalled():
            child = getattr(STATE.desktop, "process", None)
            return STATE.scene.audio_stalled(getattr(child, "pid", None))
        STATE.playout.audio_stalled = audio_stalled
    bridge = shop_bridge.Bridge(collector.FEED, getattr(httpd, "notify_shop", None))
    STATE.shop = showcase.Director(STATE.playout, collector.FEED, STATE.scene, bridge, _shop_reply)
    dualshelf.Pairing(STATE.shop, collector.DOUYIN,
                      shop_bridge.Bridge(collector.DOUYIN, getattr(httpd, "notify_shop", None)))
    if os.environ.get("DIGILIVE_START_PAUSED") == "1":
        STATE.playout.pause("silent_start")
    STATE.shop.start()
    STATE.playout.start()
    from .headless import HeadlessStage
    STATE.headless = HeadlessStage(STATE.engine)
    if getattr(STATE.desktop, "mode", None) == "audio":
        STATE.headless._tick()
    STATE.headless.start()
    print("无浏览器舞台守护已启动：引擎 virtualcam 直出时自动登记舞台并续租")
    dcfg = store.config().get("danmaku") or {}
    if dcfg.get("enabled") and not getattr(httpd, "managed", False):
        try:
            danmaku.RECEIVER.start(dcfg.get("host") or "127.0.0.1",
                                    dcfg.get("port") or 8040,
                                    dcfg.get("room") or ROOM,
                                    _wxlive_comment)
            print(f"视频号弹幕接收器已启动：{danmaku.RECEIVER.status()['url']}")
        except Exception as e:
            print(f"视频号弹幕接收器启动失败：{e}")
    if callable(STATE.notify_feed) and (store.config().get("interaction") or {}).get("auto_start"):
        _danmaku_action({"action": "auto"})
    host, port = httpd.server_address[:2]
    print(f"controller listening http://{host}:{port}  engine={ENGINE_BASE}  room={ROOM}")
    print("操作口令保存在 data/operator-password.txt（首次启动自动生成）；控制台登录后使用。")
    try:
        httpd.serve_forever()
    finally:
        collector.DOUYIN.stop()
        STATE.shop.close()
        collector.FEED.stop()
        live_http.CHAT.close()
        danmaku.RECEIVER.stop()
        STATE.headless.stop()
        STATE.playout.stop()
        if STATE.desktop is not None:
            STATE.playout.finish_session()
            STATE.headless.release_own()
