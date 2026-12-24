"""视频号直播弹幕接收器（控制器自带，不依赖 LiveStream 的 8020）。

视频号没有公开的弹幕 API，官方客户端也不会把弹幕推给第三方。因此本模块做的是
「标准接收端」：兼容 LiveStream/wxlivespy 的事件结构，在本机监听一个 HTTP 端口。
外部采集器（wxlivespy 等）把事件 POST 到 /wxlive（或 /forward）即可；也可以先在
控制台用“模拟弹幕”验证问答链路。

事件格式（与 LiveStream app.services.danmaku.wxlive 一致）::

    {"events": [
      {"seq": "123", "decoded_type": "comment", "nickname": "观众A",
       "content": "这个能上飞机吗？"},
      {"seq": "124", "decoded_type": "enter", "nickname": "观众B"},
      {"seq": "125", "decoded_type": "gift", "nickname": "观众C",
       "gift_name": "小心心"}
    ]}

只有 comment/danmaku 会进入问答；enter/gift 仅记录。seq 用于去重。
"""
from __future__ import annotations

import json
import threading
import time
import uuid
from collections import deque
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Callable
from urllib.parse import urlparse

MAX_BODY = 1 * 1024 * 1024
RECENT_MAX = 60


class ReceiverError(ValueError):
    pass


def _text(value, default="", limit=500):
    s = str(value if value is not None else default)
    return s[:limit]


class _Handler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"

    def log_message(self, fmt, *args):  # 静默，避免污染控制器日志
        pass

    def _send(self, code, obj):
        body = json.dumps(obj, ensure_ascii=False).encode("utf-8")
        self.send_response(code)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self):
        path = urlparse(self.path).path
        if path in ("/health", "/wxlive/health"):
            return self._send(200, self.server.receiver.status())
        return self._send(405, {"code": -1, "message": "use POST /wxlive"})

    def do_POST(self):
        path = urlparse(self.path).path
        if path not in ("/", "/wxlive", "/forward"):
            return self._send(404, {"code": -1, "message": "not found"})
        try:
            length = int(self.headers.get("Content-Length") or 0)
            if length <= 0 or length > MAX_BODY:
                return self._send(400, {"code": -1, "message": "empty or too large"})
            raw = self.rfile.read(length)
            payload = json.loads(raw.decode("utf-8"))
        except (ValueError, UnicodeDecodeError):
            return self._send(400, {"code": -1, "message": "invalid json"})
        try:
            result = self.server.receiver.ingest(payload)
        except ReceiverError as exc:
            return self._send(400, {"code": -1, "message": str(exc)})
        return self._send(200, result)


class WxliveReceiver:
    def __init__(self):
        self._lock = threading.RLock()
        self._httpd: ThreadingHTTPServer | None = None
        self._thread: threading.Thread | None = None
        self._seqs: deque[str] = deque(maxlen=300)
        self._recent: deque[dict] = deque(maxlen=RECENT_MAX)
        self.host = "127.0.0.1"
        self.port = 8040
        self.room = "rehearsal"
        self.started_at = 0.0
        self.forwarded = 0
        self.received = 0
        self.answered = 0
        self.ignored = 0
        self.duplicates = 0
        self.errors = 0
        self.last_error = ""

    # ---------- lifecycle ----------
    def start(self, host="127.0.0.1", port=8040, room="rehearsal",
              on_comment: Callable[[str, str, str, str], dict] | None = None):
        host = str(host or "127.0.0.1").strip()
        room = str(room or "rehearsal").strip()
        if host not in ("127.0.0.1", "localhost", "0.0.0.0", "::1"):
            raise ReceiverError("监听地址只能是 127.0.0.1/localhost/0.0.0.0")
        try:
            port = int(port)
        except (TypeError, ValueError):
            raise ReceiverError("端口必须是整数")
        if port < 0 or port > 65535:
            raise ReceiverError("端口范围 0-65535")
        if not on_comment:
            raise ReceiverError("缺少评论处理回调")
        with self._lock:
            self.stop()
            self.host, self.port, self.room = host, port, room
            self._on_comment = on_comment
            self._seqs.clear()
            self.forwarded = self.received = self.answered = self.ignored = 0
            self._recent.clear()
            self.duplicates = self.errors = 0
            self.last_error = ""
            try:
                httpd = ThreadingHTTPServer((host, port), _Handler)
                httpd.daemon_threads = True
                httpd.allow_reuse_address = True
                httpd.receiver = self
            except OSError as e:
                raise ReceiverError(f"监听 {host}:{port} 失败：{e}")
            self._httpd = httpd
            self.port = int(httpd.server_address[1])
            self._thread = threading.Thread(target=httpd.serve_forever,
                                            kwargs={"poll_interval": 0.2},
                                            daemon=True, name="wxlive-receiver")
            self._thread.start()
            self.started_at = time.time()
        return self.status()

    def stop(self):
        with self._lock:
            httpd, self._httpd = self._httpd, None
            self._thread = None
            if httpd:
                try:
                    httpd.shutdown()
                except Exception:
                    pass
                try:
                    httpd.server_close()
                except Exception:
                    pass
        return self.status()

    def status(self):
        running = bool(self._httpd)
        host = self.host
        if host in ("0.0.0.0", "::1"):
            host = "127.0.0.1"
        return {
            "running": running,
            "host": self.host,
            "port": self.port,
            "room": self.room,
            "url": f"http://{host}:{self.port}/wxlive" if running else "",
            "forward_url": f"http://{host}:{self.port}/forward" if running else "",
            "started_at": self.started_at,
            "uptime": round(time.time() - self.started_at, 1) if running else 0,
            "received": self.received,
            "forwarded": self.forwarded,
            "answered": self.answered,
            "ignored": self.ignored,
            "duplicates": self.duplicates,
            "errors": self.errors,
            "last_error": self.last_error,
            "recent": list(self._recent)[-30:],
        }

    # ---------- ingestion ----------
    def _record(self, typ, nickname, content, state, detail=""):
        self._recent.append({
            "at": time.strftime("%H:%M:%S"),
            "type": typ,
            "nickname": nickname,
            "content": content[:120],
            "state": state,
            "detail": detail[:200],
        })

    def _deliver_comment(self, text, nickname, seq="", event_id="", occurred_at=""):
        event_id = event_id or (f"wxlive:{seq}" if seq else f"wxlive:{uuid.uuid4().hex}")
        try:
            timing = {"occurred_at": occurred_at} if occurred_at else {}
            result = self._on_comment(self.room, text, nickname, event_id, **timing)
        except Exception as e:  # 单条失败不能拖垮接收器
            self.errors += 1
            self.last_error = f"{type(e).__name__}: {e}"[:300]
            self._record("comment", nickname, text, "error", self.last_error)
            return {"state": "error", "error": self.last_error, "event_id": event_id}
        state = str((result or {}).get("state") or "unknown")
        if state in ("answered", "asked", "handoff"):
            self.answered += 1
        elif state in ("duplicate",):
            self.duplicates += 1
        else:
            self.ignored += 1
        self._record("comment", nickname, text, state,
                     str(result.get("answer") or result.get("reason") or ""))
        return result

    def ingest(self, payload, *, simulated=False):
        """接收一次回调；返回聚合结果。payload 可为 {'events':[...]} 或单事件。"""
        if not isinstance(payload, (dict, list)):
            raise ReceiverError("请求体必须是 JSON 对象")
        if isinstance(payload, dict):
            events = payload.get("events")
            if events is None and any(k in payload for k in ("content", "text", "type", "decoded_type")):
                events = [payload]
        else:
            events = payload
        if not isinstance(events, list):
            raise ReceiverError("events 必须是数组")
        if not events:
            return {"code": -1, "message": "no events", "accepted": 0}
        accepted = comments = 0
        results = []
        for raw in events:
            if not isinstance(raw, dict):
                continue
            outer_room = payload.get("room_id") if isinstance(payload, dict) else ""
            origin = str(raw.get("room_id") or outer_room or "").strip()
            if origin and origin != self.room:
                self.ignored += 1
                results.append({"state": "ignored", "reason": "room_mismatch"})
                continue
            seq = _text(raw.get("seq") if raw.get("seq") is not None else raw.get("event_id"), limit=80)
            if seq and seq in self._seqs:
                self.duplicates += 1
                results.append({"seq": seq, "state": "duplicate"})
                continue
            if seq:
                self._seqs.append(seq)
            typ = _text(raw.get("decoded_type") or raw.get("type") or "comment", limit=20).lower()
            nickname = _text(raw.get("nickname") or raw.get("sender") or raw.get("user") or "观众", limit=80)
            content = _text(raw.get("content") or raw.get("text") or raw.get("msg"), limit=500)
            gift = _text(raw.get("gift_name") or raw.get("gift"), limit=80)
            self.received += 1
            accepted += 1
            if typ in ("comment", "danmaku", "chat"):
                if not content.strip():
                    self.ignored += 1
                    results.append({"seq": seq, "state": "ignored", "reason": "empty"})
                    continue
                comments += 1
                if not simulated:
                    self.forwarded += 1
                occurred = raw.get("occurred_at") or raw.get("timestamp") or raw.get("create_time")
                results.append(self._deliver_comment(content.strip(), nickname, seq,
                                                     _text(raw.get("event_id"), limit=80),
                                                     _text(occurred, limit=48)))
            elif typ == "enter":
                self.ignored += 1
                self._record("enter", nickname, "进入直播间", "ignored")
                results.append({"seq": seq, "state": "ignored", "reason": "enter"})
            elif typ == "gift":
                self.ignored += 1
                self._record("gift", nickname, gift or "礼物", "ignored")
                results.append({"seq": seq, "state": "ignored", "reason": "gift"})
            else:
                self.ignored += 1
                self._record(typ or "unknown", nickname, content, "ignored")
                results.append({"seq": seq, "state": "ignored", "reason": f"type:{typ}"})
        return {"code": 0, "message": "ok", "accepted": accepted,
                "comments": comments, "results": results[-20:]}

    def simulate(self, text, nickname="模拟观众", typ="comment", seq=""):
        """控制台“模拟弹幕”：走与真实回调相同的处理函数。"""
        if typ not in ("comment", "enter", "gift"):
            raise ReceiverError("type 只能是 comment/enter/gift")
        if typ == "comment" and not str(text or "").strip():
            raise ReceiverError("text 不能为空")
        if not getattr(self, "_on_comment", None):
            raise ReceiverError("接收器尚未启动；请先启动或使用“测试回答”")
        seq = str(seq or f"sim-{uuid.uuid4().hex}")
        return self.ingest({"events": [{
            "seq": seq, "decoded_type": typ, "nickname": nickname,
            "content": text, "gift_name": text if typ == "gift" else "",
        }]}, simulated=True)


RECEIVER = WxliveReceiver()
