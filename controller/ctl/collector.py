"""视频号助手事件入口。仅接收桌面宿主在匿名管道上送来的最小字段集。"""
from __future__ import annotations

import base64
from collections import deque
import hashlib
import json
import queue
import threading
import time
import uuid

from . import interaction, store

STATES = {"opening", "login", "waiting", "loading", "network", "format", "error", "offline"}
MAX_LINE = 1024 * 1024
FRESH = 30


def _digest(*fields):
    return hashlib.sha256(json.dumps(fields, ensure_ascii=True).encode()).hexdigest()[:36]


def _time_text(value):
    return time.strftime("%H:%M:%S", time.localtime(value)) if value else ""


def _id(value):
    if isinstance(value, (str, int)) and not isinstance(value, bool):
        value = str(value).strip()
        if value not in ("0", "-1", "") and len(value) <= 160:
            return value
    return ""


class LiveFeed:
    """不启动额外 HTTP 端口。快答、模型分队处理，迟到的回答不能跨场次播出。"""
    def __init__(self, source="channels"):
        self.source = source
        self.lock = threading.RLock()
        self.active = None
        self.epoch = 0
        self.jobs = ()
        self.shop = None
        self.room = ""
        self._reset()

    def _reset(self):
        self.phase = "opening"
        self.live = ""
        self.since = self.packet = self.last_comment = self.last_start = 0
        self.seen = deque(maxlen=4096)
        self.recent = deque(maxlen=30)
        self.errors = self.received = self.answered = self.duplicates = self.ignored = 0
        self.history = self.pending = self.packets = 0
        self.notices = self.model_answers = self.model_timeouts = 0
        self.last_error = ""

    def start(self, room, on_comment, classify, context, warm=None, *, expected_live=None):
        with self.lock:
            if self.active:
                return self.active
            self._reset()
            self.room = room
            self.expected_live = expected_live
            self.since = time.time()
            self.active = token = uuid.uuid4().hex
            self.context = context
            # 入口只排队，分类和合成均不占用桌面管道。
            self.jobs = tuple(queue.Queue(limit) for limit in (80, 20, 6, 24, 4))
            for i, name in enumerate(("dispatch", "local", "model", "cached", "general")):
                threading.Thread(target=self._worker, args=(token, i, self.jobs, classify, on_comment),
                                 daemon=True, name=self.source + "-" + name).start()
            if warm is not None:
                threading.Thread(target=warm, args=(token,), daemon=True, name="channels-voice-cache").start()
            return token

    def stop(self):
        with self.lock:
            self.active = None
            self.epoch += 1
            self.pending = 0
            self.jobs = ()
            self.phase = "off"

    def status(self):
        with self.lock:
            now = time.time()
            phase = self.phase
            age = round(now - self.packet, 1) if self.packet else None
            if phase == "online" and age is not None and age > FRESH:
                phase = "stale"
            return dict(running=bool(self.active), source=self.source, phase=phase,
                        room=self.room, host="", port=0, url="", forward_url="",
                        uptime=int(now - self.since) if self.active else 0, started_at=self.since,
                        last_packet=_time_text(self.packet), age=age, last_comment=_time_text(self.last_comment),
                        packets=self.packets, history=self.history, pending=self.pending,
                        received=self.received, forwarded=self.received, answered=self.answered,
                        notices=self.notices, model_answers=self.model_answers, model_timeouts=self.model_timeouts,
                        ignored=self.ignored, duplicates=self.duplicates, errors=self.errors,
                        last_error=self.last_error, recent=list(self.recent))

    def _record(self, text, state, detail):
        self.recent.append(dict(at=_time_text(time.time()), type="comment", nickname="观众",
                                content=text[:120], state=state, detail=str(detail or "")[:200]))

    def read_line(self, line):
        # 管道明文协议只含 ASCII 命令及 UTF-8 JSON 的 base64，避免 Windows 代码页破坏中文。
        if not line.startswith("FEED ") or len(line) > MAX_LINE:
            return False
        try:
            _, token, body = line.rstrip().split(" ", 2)
            obj = json.loads(base64.b64decode(body, validate=True).decode("utf-8"))
            return self.receive(token, obj)
        except (ValueError, TypeError, RecursionError, OverflowError):
            return False

    def session(self):
        with self.lock:
            if self.active and self.live and self.phase == "online" and time.time() - self.packet < 25:
                return self.active, self.epoch, self.live
            return None

    def receive(self, token, obj):
        if isinstance(obj, dict) and obj.get("state") == "cards":
            shop = self.shop
            return bool(shop and shop.report(token, obj))
        with self.lock:
            if not self.active or self.active != token or not isinstance(obj, dict):
                return False
            state = obj.get("state")
            if isinstance(state, str) and state in STATES:
                if state in ("login", "offline", "loading") or (self.source == "douyin" and self.live):
                    self._invalidate()
                self.phase = state
                return True
            events = obj.get("comments")
            live = _id(obj.get("live"))
            if self.expected_live and live != self.expected_live:
                self._invalidate()
                self.phase = "offline"
                return False
            if state != "feed" or not live or not isinstance(events, list) or len(events) > 256:
                self.phase = "format"
                return False
            now = time.time()
            first = self.live != live
            if first:
                self._invalidate()
                self.live = live
                self.last_start = now
            self.phase, self.packet = "online", now
            self.packets += 1
            for event in events:
                if not isinstance(event, dict) or not isinstance(event.get("text"), str):
                    continue
                text = event["text"].strip()
                if not text or len(text) > 300:
                    self.ignored += 1
                    continue
                when = str(event.get("time") or "")[:48]
                stamp = store._parse_time(when)
                at = stamp.timestamp() if stamp else None
                mid = _id(event.get("id")) or _id(event.get("seq"))
                if not mid and not at:
                    # 无编号的消息按短时间窗口去重，重复回包不会重复朗读。
                    mid = "text:" + _digest(text)
                eid = self.source + ":" + _digest(live, mid or (text, when))
                if any(key == eid and (not mid.startswith("text:") or now - t < FRESH) for key, t in self.seen):
                    self.duplicates += 1
                    continue
                self.seen.append((eid, now))
                if mid.startswith("text:"):
                    eid += ":" + str(int(now))
                # 入场首包经常含有历史评论。时间可信且是本次接入后的新问题才例外。
                if (first and (not at or at < self.since - 1 or now - at > 3)) or (
                        at and (now - at > FRESH or at < self.since - 1 or at - now > 30)):
                    self.history += 1
                    continue
                self.received += 1
                self.last_comment = now
                if interaction.private(text):
                    self.ignored += 1
                    self._record("含联系方式，已隐藏", "silent", "private")
                    continue
                item = (self.epoch, eid, text, when if stamp else "", time.monotonic(), None)
                if self._offer(self.jobs[0], item):
                    self.pending += 1
            return True

    def _invalidate(self):
        self.epoch += 1
        self.live = ""

    def _offer(self, dest, item):
        try:
            dest.put_nowait(item)
            return True
        except queue.Full:
            self.ignored += 1
            self._record(item[2], "rejected", "queue_full")
            return False

    def _worker(self, token, lane, jobs, classify, on_comment):
        # 模型请求可以在后台慢慢完成，预设和商品卡无需排在模型请求后。
        while token == self.active:
            try:
                item = jobs[lane].get(timeout=.4)
            except queue.Empty:
                continue
            epoch, eid, text, occurred, birth, context = item
            forwarded = False
            try:
                def expired():
                    return time.monotonic() - birth >= FRESH

                def current():
                    return (token == self.active and epoch == self.epoch and not expired()
                            and (context is None or self.context() == context))

                current.expired = expired
                if not current():
                    result = {"state": "silent", "reason": "reply_expired" if expired() else "source_changed"}
                elif lane == 0 and self.shop is not None and (response := self.shop.on_request(
                        token, epoch, eid, text, occurred, birth)) is not None:
                    result = response
                elif lane == 0:
                    context = self.context()
                    quick = classify(text)
                    with self.lock:
                        if token == self.active and epoch == self.epoch:
                            # 已备好的回答不应被另一条正在联网合成的快答阻塞。
                            if quick is False:
                                channel = 2
                            elif quick == "general":
                                channel = 4
                            elif quick == "cached" or quick is None:
                                channel = 3
                            else:
                                channel = 1
                            forwarded = self._offer(jobs[channel], (*item[:-1], context))
                        else:
                            self.ignored += 1
                    continue
                else:
                    result = on_comment(self.room, text, "观众", eid, occurred_at=occurred, current=current)
                with self.lock:
                    if token != self.active:
                        return
                    state = result.get("state", "unknown")
                    provider = result.get("answer_provider")
                    if provider == "llm_timeout":
                        self.model_timeouts += 1
                    if state == "answered":
                        self.answered += 1
                        if provider in ("llm", "llm_cached"):
                            self.model_answers += 1
                    elif state in ("asked", "handoff", "requested", "merged"):
                        self.notices += 1
                    elif state == "duplicate":
                        self.duplicates += 1
                    else:
                        self.ignored += 1
                    self._record(text, state, result.get("answer") or result.get("reason"))
            except Exception as exc:
                with self.lock:
                    if token == self.active:
                        self.errors += 1
                        self.last_error = "处理评论失败，已跳过此条（" + type(exc).__name__ + "）"
                        self._record(text, "error", self.last_error)
            finally:
                if not forwarded:
                    with self.lock:
                        if token == self.active:
                            self.pending = max(0, self.pending - 1)


FEED = LiveFeed()
DOUYIN = LiveFeed("douyin")
