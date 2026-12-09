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
import time
import urllib.parse
import uuid
from http.cookies import SimpleCookie
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

from . import avatars, danmaku, llm, screen_ocr, store, tts
from .engine import Engine, EngineError
from .qa import analyze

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
                               actor=str(payload.get("source") or "manual"),
                               session_epoch=store.stage_get().get("session_epoch"),
                               run_epoch=store.run_state().get("run_epoch"), **base)


def answer_comment(payload):
    source = str(payload.get("source") or "manual")
    if source not in ("official", "oba", "manual", "wxlive", "screen"):
        raise ValueError("source 只能是 official/oba/manual/wxlive/screen")
    # wxlive 是用户在本机显式启动的接收器；screen 是用户框选本机画面 OCR。演练模式允许它们。
    if MODE == "rehearsal" and source not in ("manual", "wxlive", "screen"):
        raise PermissionError("演练模式只接受 manual/wxlive 来源；真实平台接入必须显式切换模式")
    room = str(payload.get("room_id") or "")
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
    rs = store.run_state()
    if rs.get("estop"):
        store.inbox_mark(rid, "silent", "estop")
        return {"state": "silent", "reason": "estop", "event_id": event_id}
    if rs.get("safe_hold"):
        store.inbox_mark(rid, "silent", "safe_hold")
        return {"state": "silent", "reason": "safe_hold", "event_id": event_id}
    ctx = ctx_for(room)
    result = analyze(text, ctx)
    card = store.room_card(room)
    action = result.get("action")
    lcfg = store.config().get("llm") or {}
    # mode: assist=只对规则转人工的问题用大模型；auto=规则答得出直接答、答不出(转人工/追问)用大模型；
        # primary=全部可答问题都先问大模型（失败回退规则）。silent（闲聊/注入/非商品）永远不调大模型。
    if action != "silent" and lcfg.get("enabled"):
        use_llm = (lcfg.get("mode") == "primary"
                   or (lcfg.get("mode") == "assist" and action == "handoff")
                   or (lcfg.get("mode") == "auto" and action in ("handoff", "ask")))
        if use_llm:
            try:
                spoken = llm.answer(text, ctx, lcfg)
                result["spoken"] = spoken
                result["action"] = "answer"
                result["evidence"] = f"llm:{lcfg.get('model')}"
                action = "answer"
            except llm.LLMError as e:
                result["llm_error"] = str(e)[:200]
                if action in ("handoff", "ask"):
                    result["evidence"] = f"llm_fallback:{type(e).__name__}"
    if action == "silent":
        store.inbox_mark(rid, "silent", result.get("reason", ""))
        return {"state": "silent", "reason": result.get("reason"), "event_id": event_id}
    # 软插播要等当前讲解句说完，回答可能在队列里等到一整组连播播完（最长约 180 秒）；
    # 仍用 30 秒寿命会让它没开口就被判 expired 丢掉，违背“不丢”。硬插播保持原值。
    bcfg = store.config().get("break_in") or {}
    soft_break = bool(bcfg.get("enabled")) and bool(bcfg.get("soft", True)) \
        and source in ("screen", "wxlive")
    base = dict(sku=result.get("subject_sku") or card["sku"], card_epoch=card["card_epoch"],
                catalog_version=store.catalog_version(),
                expires_seconds=ANSWER_TTL_SOFT if soft_break else 30,
                evidence=result.get("evidence"))
    try:
        if action == "ask":
            utt = _enqueue("answer", result["spoken"], payload, 8, base)
        elif action == "handoff":
            utt = _enqueue("handoff", result["spoken"], payload, 6, base)
        else:
            utt = _enqueue("answer", result["spoken"], payload, 8, base)
    except BufferError:
        store.inbox_mark(rid, "rejected", "queue_full")
        raise
    # 弹幕优先：来自画面字幕/视频号接收器的问题插到讲解前面；答完由 playout 恢复循环。
    # soft=True 时不掐断当前句，等它自然播完再开口（配置 break_in.soft 控制）。
    break_mode = ""
    if source in ("screen", "wxlive") and bcfg.get("enabled") and STATE is not None:
        STATE.playout.break_in_for_answer(soft=bool(bcfg.get("soft", True)))
        break_mode = "soft" if bcfg.get("soft", True) else "hard"
    if action == "ask":
        store.inbox_mark(rid, "asked", result.get("reason", ""), utterance_id=utt["id"])
        return {"state": "asked", "answer": result["spoken"], "utterance_id": utt["id"],
                "event_id": event_id, "break_in": break_mode}
    if action == "handoff":
        store.inbox_mark(rid, "handoff", result.get("reason", ""), sku=result.get("subject_sku"),
                         field=result.get("field"), utterance_id=utt["id"])
        return {"state": "handoff", "answer": result["spoken"], "reason": result.get("reason"),
                "utterance_id": utt["id"], "event_id": event_id, "break_in": break_mode}
    store.inbox_mark(rid, "answered", result.get("reason", ""), sku=result.get("subject_sku"),
                     field=result.get("field"), utterance_id=utt["id"])
    return {"state": "answered", "answer": result["spoken"], "sku": result.get("subject_sku"),
            "field": result.get("field"), "evidence": result.get("evidence"),
            "utterance_id": utt["id"], "event_id": event_id, "break_in": break_mode}


def _wxlive_comment(room, text, nickname, event_id):
    """接收器回调：把视频号弹幕送入与手动评论相同的规则/LLM/排队链路。"""
    return answer_comment({
        "source": "wxlive",
        "room_id": room,
        "text": text,
        "event_id": event_id,
        # 回调是即时的，不要用采集端可能滞后的时间戳；否则会被 30 秒寿命判过期。
        "occurred_at": "",
        "nickname": nickname,
    })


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
        if path == "/v1/avatars/generate":
            if not self._operator_ok():
                return self._send(401, {"error": "未登录或操作口令错误"})
            length = int(self.headers.get("Content-Length") or 0)
            if length <= 0 or length > 500 * 1024 * 1024:
                return self._send(400, {"error": "上传内容为空或超过 500MB"})
            raw = self.rfile.read(length)
            ctype = self.headers.get("Content-Type", "")
            try:
                code, obj = _avatar_generate(raw, ctype)
                return self._send(code, obj)
            except ValueError as e:
                return self._send(400, {"error": str(e)})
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
        kind = str(payload.get("kind") or "")
        allowed = {"mock"} if CARD_MODE == "mock" else ({"manual"} if CARD_MODE in ("manual", "local") else {"manual"})
        if kind not in allowed:
            return 422, {"error": f"当前卡模式 {CARD_MODE} 不允许这种回执：{kind or '空'}"}
        if CARD_MODE == "local":
            return 403, {"error": "local 模式不提供自动/模拟回执，只能在平台中控人工核对"}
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
                                   observed_card_id=str(payload.get("observed_card_id") or ""),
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
        res = store.switch_fail(sid, str(payload.get("reason") or "manual"))
        if res == "missing":
            return 404, {"error": "not found"}
        if res == "stale":
            return 409, {"error": "事务已不是可失败状态"}
        return 200, store.switch_get(sid)

    def _switch_reconcile(self, sid, payload):
        if CARD_MODE == "local":
            return 403, {"error": "local 模式不提供本地对账，请在平台中控核对"}
        if not payload.get("observed_card_id"):
            return 400, {"error": "必须填写 observed_card_id"}
        kind = str(payload.get("kind") or ("mock" if CARD_MODE == "mock" else "manual"))
        res = store.switch_reconcile(sid, str(payload.get("observed_card_id") or ""),
                                     room_id=str(payload.get("room_id") or ""),
                                     expected_epoch=payload.get("expected_card_epoch"),
                                     kind=kind, evidence=str(payload.get("evidence") or "local-simulation"))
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
            store.stage_set(clear_session=True, state="stopped")
            store.audit("stage.reconcile", "system", f"{sid[:8]} 引擎已无此会话，登记已清理")
    except EngineError:
        pass
    return st


def _health():
    out = {"ok": True, "engine": ENGINE_BASE, "catalog_version": store.catalog_version(),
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
            if "session not found" in str(e).lower():
                store.stage_set(clear_session=True, state="stopped")
                out["session_cleared"] = True
    return 200, out


def _state():
    _reconcile_stage()
    return 200, {"room": ROOM, "card": store.room_card(ROOM), "stage": store.stage_get(),
                 "playout": STATE.playout.snapshot(), "run": store.run_state(),
                 "stats": store.stats(), "queue": store.queue_snapshot(),
                 "switches": store.switches_recent(5), "voices": VOICES,
                 "config": _public_config(), "card_mode": CARD_MODE, "mode": MODE,
                 "lease_age": store.stage_age_seconds()}


def _catalog():
    products = []
    for p in store.products():
        products.append({**p, "facts": store.facts(p["sku"])})
    return 200, {"version": store.catalog_version(), "products": products,
                 "scripts": store.scripts()}


def _set_fact(payload):
    ver = store.set_field(str(payload["sku"]), str(payload["field"]), payload["value"],
                          str(payload.get("unit") or ""), str(payload.get("condition") or ""),
                          str(payload.get("source_quote") or ""), bool(payload.get("speakable", True)),
                          str(payload.get("valid_from") or ""), str(payload.get("valid_to") or ""))
    return 200, {"catalog_version": ver}


def _set_scripts(payload):
    sku = str(payload.get("sku") or "").strip()
    texts = [str(t).strip() for t in (payload.get("texts") or []) if str(t).strip()]
    if not sku:
        raise ValueError("sku 必填")
    if not texts:
        raise ValueError("至少保留一段脚本，不能清空")
    if not any(p["sku"] == sku for p in store.products()):
        raise ValueError("未知 sku")
    merged = [s for s in store.scripts() if s.get("sku") != sku]
    merged += [{"sku": sku, "text": t} for t in texts]
    n = store.set_scripts(merged, actor="operator")
    if STATE:
        STATE.playout.reload_scripts()
    return 200, {"ok": True, "count": n, "scripts": store.scripts()}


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
    return 200, analyze(str(payload.get("text") or ""), ctx_for(str(payload.get("room_id") or ROOM)))


def _comments(payload):
    return 202, answer_comment(payload)


def _danmaku_get():
    cfg = store.config().get("danmaku") or {}
    return 200, {"receiver": danmaku.RECEIVER.status(), "config": cfg,
                 "hint": "视频号没有公开弹幕 API。启动后用 wxlivespy 等采集器把事件 POST 到回调地址；"
                         "没有采集器时可用“模拟弹幕”验证回答链路。"}


def _danmaku_action(payload):
    action = str(payload.get("action") or "").strip().lower()
    cfg = store.config().get("danmaku") or {}
    if action in ("start", "restart"):
        host = str(payload.get("host") or cfg.get("host") or "127.0.0.1")
        port = payload.get("port", cfg.get("port") or 8040)
        room = str(payload.get("room") or cfg.get("room") or ROOM).strip()
        if not room:
            raise ValueError("room 不能为空")
        st = danmaku.RECEIVER.start(host, port, room, _wxlive_comment)
        store.config_update({"danmaku": {"enabled": True, "host": st["host"],
                                         "port": st["port"], "room": room}},
                            actor="operator")
        store.audit("danmaku.start", "operator", f"{host}:{st['port']} room={room}")
        return 200, {"ok": True, "receiver": st}
    if action == "stop":
        st = danmaku.RECEIVER.stop()
        store.config_update({"danmaku": {"enabled": False}}, actor="operator")
        store.audit("danmaku.stop", "operator", f"port={st['port']}")
        return 200, {"ok": True, "receiver": st}
    if action in ("test", "simulate"):
        text = str(payload.get("text") or "").strip()
        if not text:
            raise ValueError("text 不能为空")
        nickname = str(payload.get("nickname") or "模拟观众").strip()[:80]
        if danmaku.RECEIVER.status()["running"]:
            out = danmaku.RECEIVER.simulate(text, nickname, "comment")
            result = out.get("results", [{}])[-1] if out.get("results") else out
        else:
            # 未启动也允许单条验收，但不会计入接收器统计。
            result = _wxlive_comment(danmaku.RECEIVER.room, text, nickname,
                                     f"sim-{int(time.time() * 1000)}")
        return 200, {"ok": True, "result": result, "receiver": danmaku.RECEIVER.status()}
    raise ValueError("action 只能是 start/stop/test")


def _screen_comment(room, text):
    """屏幕 OCR 回调：与手动弹幕、视频号回调走同一条回答/排队链路。"""
    try:
        return answer_comment({
            "source": "screen", "room_id": room, "text": text,
            "event_id": f"screen-{int(time.time() * 1000)}", "occurred_at": "",
            "nickname": "画面字幕",
        })
    except BufferError as e:
        return {"state": "rejected", "reason": str(e)}


def _screen_get():
    cfg = store.config().get("screen") or {}
    return 200, {"watcher": screen_ocr.WATCHER.status(), "config": cfg,
                 "hint": "在本机视频号窗口框选评论/字幕区域，启动后每 3 秒 OCR 一次；"
                         "这是识别屏幕上已经显示的文字，不读取平台后台数据。"}


def _screen_action(payload):
    action = str(payload.get("action") or "").strip().lower()
    cfg = store.config().get("screen") or {}
    if action in ("start", "restart"):
        region = payload.get("region") or cfg.get("region")
        interval = float(payload.get("interval") or cfg.get("interval") or 3.0)
        only_q = payload.get("only_questions", cfg.get("only_questions", True))
        room = str(payload.get("room") or cfg.get("room") or ROOM).strip()
        st = screen_ocr.WATCHER.start(region, interval, bool(only_q), room, _screen_comment)
        store.config_update({"screen": {"enabled": True, "region": [st["region"]["x"], st["region"]["y"],
                                                                   st["region"]["w"], st["region"]["h"]],
                                         "interval": interval, "only_questions": bool(only_q),
                                         "room": room}}, actor="operator")
        store.audit("screen.start", "operator", json.dumps(st["region"], ensure_ascii=False))
        return 200, {"ok": True, "watcher": st}
    if action == "stop":
        st = screen_ocr.WATCHER.stop()
        store.config_update({"screen": {"enabled": False}}, actor="operator")
        store.audit("screen.stop", "operator", str(st.get("frames", 0)))
        return 200, {"ok": True, "watcher": st}
    if action == "capture":
        snap = screen_ocr.WATCHER.capture_once()
        return 200, {"ok": True, "lines": snap["lines"], "ms": snap["ms"],
                     "shot_url": "/v1/screen/shot"}
    if action in ("select", "region"):
        if action == "select":
            script = ROOT / "tools" / "select_region.py"
            if not script.is_file():
                raise ValueError(f"缺少框选脚本：{script}")
            try:
                r = subprocess.run([sys.executable, str(script)], capture_output=True,
                                   timeout=120, creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
            except subprocess.TimeoutExpired as e:
                raise ValueError("框选超时，请重试") from e
            if r.returncode != 0:
                msg = (r.stderr or r.stdout or b"").decode("utf-8", "replace").strip()
                raise ValueError(msg[-200:] or "已取消框选")
            lines = [ln for ln in (r.stdout or b"").decode("utf-8", "replace").splitlines() if ln.strip()]
            try:
                geo = json.loads(lines[-1])["region"]
            except Exception as e:
                raise ValueError("框选结果无法解析，请重试") from e
        else:
            geo = payload.get("region")
        out = screen_ocr.WATCHER.set_region(geo)
        store.config_update({"screen": {"region": [out["region"]["x"], out["region"]["y"],
                                                   out["region"]["w"], out["region"]["h"]]}},
                            actor="operator")
        store.audit("screen.region", "operator", json.dumps(out["region"], ensure_ascii=False))
        return 200, {"ok": True, "region": out["region"]}
    if action in ("test", "answer"):
        text = str(payload.get("text") or "").strip()
        if not text:
            raise ValueError("text 不能为空")
        return 200, {"ok": True, "result": _screen_comment(ROOM, text)}
    raise ValueError("action 只能是 start/stop/capture/select/region/test")


def _caps():
    card = store.room_card(ROOM)
    rs = store.run_state()
    return 200, {"room_id": ROOM, "mode": CARD_MODE,
                 "can_request": CARD_MODE in ("mock", "manual") and not (rs.get("estop") or rs.get("safe_hold")),
                 "can_verify": CARD_MODE == "mock",
                 "platform_state": card["platform_state"], "card_epoch": card["card_epoch"],
                 "sku": card["sku"]}


def _set_card(payload):
    if CARD_MODE == "local":
        raise PermissionError("local 模式不能设置演练卡")
    sku = str(payload.get("sku") or "")
    if not any(p["sku"] == sku for p in store.products()):
        raise ValueError("未知 sku")
    kind = "mock" if CARD_MODE == "mock" else "manual"
    out = store.set_room_card(ROOM, sku, str(payload.get("card_id") or f"mock-{sku}"),
                              store.room_card(ROOM)["card_epoch"] + 1, "confirmed", kind, "演练卡设置")
    return 200, out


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
    data = STATE.engine.offer(str(payload.get("sdp") or ""), avatar_id)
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
        return 200, STATE.playout.set_loop(True)
    if action == "loop_off":
        return 200, STATE.playout.set_loop(False)
    if action in ("estop", "emergency_stop", "emergency-stop"):
        return 200, STATE.playout.emergency_stop()
    if action == "skip":
        return 200, STATE.playout.skip()
    if action in ("clear_queue", "clear-queue"):
        return 200, STATE.playout.clear_queue()
    raise ValueError("未知 action")


def _switch_create(payload):
    rs = store.run_state()
    if rs.get("estop") or rs.get("safe_hold"):
        return 409, {"error": "急停/安全保持中不能发起切品"}
    room = str(payload.get("room_id") or ROOM)
    to_sku = str(payload.get("to_sku") or "")
    if not any(p["sku"] == to_sku for p in store.products()):
        raise ValueError("未知 to_sku")
    card = store.room_card(room)
    if card["platform_state"] != "confirmed":
        return 409, {"error": "当前商品卡未确认，不能切品"}
    res = store.switch_create(room, card["sku"], to_sku,
                              str(payload.get("request_id") or uuid.uuid4()),
                              payload.get("expected_card_epoch"),
                              int(payload.get("deadline_seconds") or 30))
    if res["result"] == "busy":
        return 409, {"error": "已有未完成的切品事务", "switch_id": res.get("id")}
    if res["result"] == "epoch":
        return 409, {"error": "card_epoch 已变化，请刷新后再发起"}
    if res["result"] == "conflict":
        return 409, {"error": "同一 request_id 已经用于不同的切品请求"}
    return 202, store.switch_get(res["id"])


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
    cfg["voices"] = [{"voice_id": vid, "label": label} for vid, label in VOICES]
    cfg["avatars"] = avatars.list_avatars(cfg.get("avatar_id") or avatars.current_select())
    return cfg


def _config_get():
    return 200, _public_config()


def _apply_model(part, payload):
    current = store.config().get(part) or {}
    patch = {}
    for field in ("enabled", "base_url", "model", "mode", "temperature", "system_prompt",
                  "voice", "format"):
        if field in payload:
            patch[field] = payload[field]
    key = str(payload.get("api_key") or "").strip()
    if payload.get("clear_api_key"):
        patch["api_key"] = ""
    elif key and key != "***":
        patch["api_key"] = key
    candidate = {**current, **patch}
    if candidate.get("enabled"):
        if not str(candidate.get("base_url") or "").startswith(("http://", "https://")):
            raise ValueError(f"{part} Base URL 必须以 http:// 或 https:// 开头")
        if not str(candidate.get("model") or "").strip():
            raise ValueError(f"{part} 模型名不能为空")
    if part == "llm" and candidate.get("mode") not in ("assist", "auto", "primary"):
        candidate["mode"] = "assist"
    if part == "llm":
        try:
            candidate["temperature"] = max(0.0, min(1.0, float(candidate.get("temperature") or 0.4)))
        except (TypeError, ValueError):
            raise ValueError("temperature 必须是 0–1 的数字")
    if part == "tts" and candidate.get("enabled") and not str(candidate.get("voice") or "").strip():
        raise ValueError("TTS 音色不能为空（如 alloy / zh-CN-XiaoxiaoNeural）")
    store.config_update({part: candidate})
    return candidate


def _break_in_save(payload):
    enabled = bool(payload.get("enabled"))
    patch = {"break_in": {"enabled": enabled}}
    if "soft" in payload:
        patch["break_in"]["soft"] = bool(payload.get("soft"))
    store.config_update(patch, actor="operator")
    cfg = store.config().get("break_in") or {}
    return 200, {"ok": True, "break_in": {"enabled": bool(cfg.get("enabled")),
                                          "soft": bool(cfg.get("soft", True))}}


def _llm_save(payload):
    cfg = _apply_model("llm", payload)
    return 200, {"ok": True, "llm": {**{k: v for k, v in cfg.items() if k != "api_key"},
                                     "api_key_set": bool(cfg.get("api_key"))}}


def _llm_test(_payload=None):
    cfg = store.config().get("llm") or {}
    return 200, llm.test(cfg)


def _tts_save(payload):
    cfg = _apply_model("tts", payload)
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
    store.config_update({"voice_id": vid})
    try:
        ENGINE_VOICE_FILE.parent.mkdir(parents=True, exist_ok=True)
        ENGINE_VOICE_FILE.write_text(vid, encoding="utf-8")
    except OSError:
        pass
    STATE.playout.set_voice(vid)
    store.audit("voice.select", "operator", vid)
    return 200, {"ok": True, "voice_id": vid, "applies": "from next sentence"}


def _voice_preview(payload):
    text = str(payload.get("text") or "你好，我是数字人主播，现在用这个声音和你说话。")[:120]
    cfg = store.config()
    st = store.stage_get()
    if (cfg.get("tts") or {}).get("enabled"):
        out = tts.synthesize(cfg["tts"], text)
        if st.get("sessionid") and st.get("state") == "live":
            STATE.playout.pause()
            STATE.engine.speak_audio(st["sessionid"], out["wav"])
            return 200, {"ok": True, "provider": "tts", **{k: v for k, v in out.items() if k != "wav"},
                         "played": True, "note": "已暂停排播，试听后请点“继续”"}
        return 200, {"ok": True, "provider": "tts", **{k: v for k, v in out.items() if k != "wav"},
                     "played": False, "note": "合成成功；打开舞台后可试听"}
    if not st.get("sessionid") or st.get("state") != "live":
        return 409, {"error": "舞台未连接；先打开舞台再试听"}
    STATE.playout.pause()
    STATE.engine.human(st["sessionid"], text, voice=cfg.get("voice_id") or VOICE, interrupt=True)
    return 200, {"ok": True, "provider": "engine", "played": True, "bytes": 0,
                 "note": "已暂停排播，试听后请点“继续”"}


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
    raw = avatars.list_tasks(ENGINE_BASE)
    tasks = []
    if isinstance(raw, dict):
        tasks = raw.get("tasks") or (raw.get("data") or {}).get("tasks") or []
    elif isinstance(raw, list):
        tasks = raw
    return 200, {"tasks": tasks}


def _avatar_generate(raw, content_type):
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
    "/health": _health, "/v1/state": _state, "/v1/catalog": _catalog,
    "/v1/card-capabilities": _caps, "/v1/stage": _stage,
    "/v1/audit": _audit, "/v1/utterances": _utts, "/v1/host-profiles": _profiles,
    "/v1/inbox": _inbox, "/v1/config": _config_get, "/v1/avatars": _avatars_get,
    "/v1/danmaku": _danmaku_get, "/v1/screen": _screen_get,
    "/v1/avatars/tasks": _avatar_tasks, "/v1/voices": _profiles,
    "/v1/models/llm": lambda: (200, _public_config()["llm"]),
    "/v1/models/tts": lambda: (200, _public_config()["tts"]),
}
ROUTES_POST = {
    "/v1/catalog/facts": _set_fact, "/v1/qa/preview": _preview,
    "/v1/events/comments": _comments, "/v1/danmaku": _danmaku_action,
    "/v1/screen": _screen_action,
    "/v1/catalog/rooms/set-card": _set_card,
    "/v1/stage/ticket": _stage_ticket, "/v1/stage/offer": _stage_offer,
    "/v1/stage/session": _stage_session, "/v1/stage/heartbeat": _stage_heartbeat,
    "/v1/stage/actions": _stage_actions, "/v1/stage/release": _stage_release_operator, "/v1/playout/actions": _playout,
    "/v1/catalog/switches": _switch_create,
    "/v1/catalog/scripts": _set_scripts, "/v1/catalog/products": _add_product,
    "/v1/avatars/select": _avatar_select, "/v1/engine/restart": _engine_restart,
    "/v1/models/llm/save": _llm_save, "/v1/models/llm/test": _llm_test,
    "/v1/models/tts/save": _tts_save, "/v1/models/tts/test": _tts_test,
    "/v1/voices/select": _voice_select, "/v1/voices/preview": _voice_preview,
    "/v1/break-in": _break_in_save,
}


def serve(host="127.0.0.1", port=8030):
    global STATE
    if host not in ("127.0.0.1", "localhost", "::1"):
        raise SystemExit("为防误用，控制器只允许绑定回环地址")
    store.init()
    from .playout import Playout
    STATE = type("S", (), {})()
    STATE.engine = Engine(ENGINE_BASE)
    STATE.playout = Playout(STATE.engine, room_id=ROOM,
                          voice=store.config().get("voice_id") or VOICE)
    STATE.playout.start()
    dcfg = store.config().get("danmaku") or {}
    if dcfg.get("enabled"):
        try:
            danmaku.RECEIVER.start(dcfg.get("host") or "127.0.0.1",
                                    dcfg.get("port") or 8040,
                                    dcfg.get("room") or ROOM,
                                    _wxlive_comment)
            print(f"视频号弹幕接收器已启动：{danmaku.RECEIVER.status()['url']}")
        except Exception as e:
            print(f"视频号弹幕接收器启动失败：{e}")
    httpd = ThreadingHTTPServer((host, port), Handler)
    print(f"controller listening http://{host}:{port}  engine={ENGINE_BASE}  room={ROOM}")
    print("操作口令保存在 data/operator-password.txt（首次启动自动生成）；控制台登录后使用。")
    httpd.serve_forever()