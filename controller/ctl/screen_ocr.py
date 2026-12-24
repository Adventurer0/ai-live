"""从用户框选的伴侣评论区读取新问题。截图仅在本机做 OCR，回复走统一排播。"""
from __future__ import annotations

import ctypes
from ctypes import wintypes
from datetime import datetime
import io
import json
import math
import os
from pathlib import Path
import queue
import re
import subprocess
import tempfile
import threading
import time
import unicodedata

from .qa import PRODUCTISH, PRODUCT_REQUEST, UNKNOWN_MODEL, find_field

try:
    from PIL import ImageGrab
except ImportError:
    ImageGrab = None

ROOT = Path(__file__).resolve().parent.parent
OCR_PS1 = ROOT / "tools" / "ocr-image.ps1"
POWERSHELL = Path(os.environ.get("SystemRoot", r"C:\Windows")) / "System32/WindowsPowerShell/v1.0/powershell.exe"
_SYSTEM = re.compile(r"进入直播间|点赞|关注了主播|送出|购买了|正在直播|人观看|分享直播间|直播间公告|商品讲解中|说点什么|暂无评论|已禁言")
_QUESTION = re.compile(r"[?？]|多少|多重|多大|多久|多远|多长|几[斤个天款种]|能|可以|怎么|为什么|哪|是否|吗|么|价格|钱|电池|重量|续航|尺寸|发货|质保|颜色|有货|现货|库存|优惠|保修|适合|区别|承重|推荐|链接|材质|型号|介绍")
_TIME_PREFIX = re.compile(r"^\s*\d{1,2}:\d{2}(?::\d{2})?\s*")


class ScreenOCRError(ValueError):
    pass


def _norm(text):
    return re.sub(r"[\s\W_]+", "", text or "").lower()


def _clean(line):
    text = unicodedata.normalize("NFKC", str(line or ""))
    text = _TIME_PREFIX.sub("", text)
    return re.sub(r"\s+", "", text).strip()[:160]


def _comment(line):
    text = _clean(line)
    # 保留前缀用于本机去重，昵称不进模型。
    prefix, colon, body = text.partition(":")
    if colon and len(prefix) <= 32:
        if UNKNOWN_MODEL.fullmatch(prefix):
            return text
        return body.strip()
    # 小字号 OCR 偶尔把昵称分隔符认成句号或逗号。
    match = re.match(r"^(.{1,18}?)[.,。](?=\D)(.+)$", text)
    if match and _possible_separator(*match.groups()):
        return match.group(2)
    return text


def _is_question(text):
    # 口语短问句常没有问号，比如“重不重”“充电几小时”“有没有白色的”。
    return bool(_QUESTION.search(text) or PRODUCT_REQUEST.search(text) or find_field(text))


def _possible_separator(prefix, body):
    # 不吞掉提问中明确指定的款型、参数或颜色。
    return (0 < len(prefix) <= 18 and len(body) >= 2 and _is_question(body)
            and not (UNKNOWN_MODEL.search(prefix) or PRODUCTISH.search(prefix)
                     or _is_question(prefix) or re.search(r"色|\d+(?:kg|寸|斤)$", prefix, re.I)))


def _line_text(line):
    text = _clean(line.get("text", ""))
    words = line.get("words") or []
    if ":" in text or len(words) < 2:
        return text
    # Windows 有时漏读冒号。只有出现接近一个全角字的空隙，且右侧像问题时才补分隔符。
    for i in range(1, min(19, len(words))):
        a, b = words[i - 1], words[i]
        gap = b.get("x", 0) - a.get("x", 0) - a.get("w", 0)
        height = max(a.get("h", 0), b.get("h", 0))
        if not height or gap < height * .75:
            continue
        prefix = _clean("".join(w.get("text", "") for w in words[:i]))
        body = _clean("".join(w.get("text", "") for w in words[i:]))
        if _possible_separator(prefix, body):
            return f"{prefix}:{body}"
    return text


def ocr_image(path, timeout=8.0):
    if not OCR_PS1.exists():
        raise ScreenOCRError("缺少 tools/ocr-image.ps1")
    cmd = [str(POWERSHELL), "-NoProfile", "-NonInteractive", "-ExecutionPolicy",
           "Bypass", "-File", str(OCR_PS1), "-Path", str(path)]
    try:
        r = subprocess.run(cmd, capture_output=True, timeout=timeout,
                           creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
    except subprocess.TimeoutExpired as exc:
        raise ScreenOCRError("中文 OCR 超时，请缩小评论区") from exc
    if r.returncode:
        raise ScreenOCRError("Windows 文字识别失败，请检查简体中文 OCR 语言包及识别区域")
    raw = r.stdout.decode("utf-8-sig", "replace").strip()
    try:
        data = json.loads(raw) if raw else []
    except json.JSONDecodeError as exc:
        raise ScreenOCRError("中文 OCR 返回格式异常") from exc
    if isinstance(data, dict):
        data = [data]
    lines = []
    for line in data or []:
        text = _line_text(line) if isinstance(line, dict) else ""
        if text:
            lines.append({"text": text, "y": float((line.get("words") or [{}])[0].get("y", 0))})
    return lines


def _check_window(region):
    """按屏幕物理坐标检查窗口，在最小化、移走或被其他应用覆盖时停止采集。"""
    if os.name != "nt":
        raise ScreenOCRError("视频号评论区识别需要 Windows")
    user32 = ctypes.WinDLL("user32", use_last_error=True)
    user32.WindowFromPoint.argtypes = [wintypes.POINT]
    user32.WindowFromPoint.restype = wintypes.HWND
    user32.GetAncestor.argtypes = [wintypes.HWND, wintypes.UINT]
    user32.GetAncestor.restype = wintypes.HWND
    user32.GetWindowTextW.argtypes = [wintypes.HWND, wintypes.LPWSTR, ctypes.c_int]
    x, y, w, h = region
    handles = {user32.GetAncestor(user32.WindowFromPoint(wintypes.POINT(i, j)), 2)
               for i in (x, x + w // 2, x + w - 1)
               for j in (y, y + h // 2, y + h - 1)}
    title = ctypes.create_unicode_buffer(256)
    if len(handles) == 1 and None not in handles:
        user32.GetWindowTextW(handles.pop(), title, len(title))
    if "视频号直播伴侣" not in title.value:
        raise ScreenOCRError("未看到完整的伴侣评论区，请移开遮挡、还原窗口或重新框选")


def _grab(region):
    if ImageGrab is None:
        raise ScreenOCRError("当前 Python 缺少 Pillow，无法读取评论区")
    x, y, w, h = region
    # 和框选程序一致，避免不同 DPI 下偏移。只改变本次截图线程。
    dpi = getattr(getattr(ctypes, "windll", None), "user32", None)
    set_dpi = getattr(dpi, "SetThreadDpiAwarenessContext", None)
    previous = set_dpi(-4) if set_dpi else None
    try:
        _check_window(region)
        image = ImageGrab.grab(bbox=(x, y, x + w, y + h), all_screens=True)
        _check_window(region)
    finally:
        if previous:
            set_dpi(previous)
    return image


def _recognize(image):
    # 小号评论先放大以改善 Windows OCR。只保存临时输入，识别成功或失败均清理。
    scale = min(2, 2400 / max(image.size))
    if scale > 1:
        image = image.resize(tuple(int(k * scale) for k in image.size))
    with tempfile.TemporaryDirectory(prefix="digilive-ocr-") as tmp:
        path = Path(tmp) / "region.png"
        image.save(path)
        return ocr_image(path)


class ScreenWatcher:
    def __init__(self):
        self._lock = threading.RLock()
        self._stop = threading.Event()
        self._region = None
        self._interval = 1.0
        self._only_questions = True
        self._room = "rehearsal"
        self._callback = self._context = None
        self._seen = {}
        self._frames = self._ocr_ms = self._errors = 0
        self._last_error = ""
        self._preview = None
        self._recent = []
        self._started_at = 0.0
        self._running = False

    def set_region(self, region):
        try:
            x, y, w, h = map(int, region)
        except (TypeError, ValueError, OverflowError) as exc:
            raise ScreenOCRError("请先框选伴侣的评论区") from exc
        if not 40 <= w <= 1920 or not 20 <= h <= 1080:
            raise ScreenOCRError("请框选 40×20 至 1920×1080 之间的评论区域")
        with self._lock:
            if self._running:
                raise ScreenOCRError("调整范围前请先停止识别")
            self._region = (x, y, w, h)
            self._preview = None
            return {"region": dict(zip(("x", "y", "w", "h"), self._region))}

    def preview(self):
        with self._lock:
            return self._preview

    def capture_once(self, preview=True):
        with self._lock:
            region = self._region
            token = self._stop
            if preview:
                self._preview = None
        if not region:
            raise ScreenOCRError("请先框选伴侣的评论区")
        start = time.monotonic()
        image = _grab(region)
        lines = _recognize(image)
        if preview:
            data = io.BytesIO()
            image.save(data, format="PNG")
            with self._lock:
                if self._region == region and self._stop is token:
                    self._preview = data.getvalue()
        return {"lines": lines, "ms": round((time.monotonic() - start) * 1000)}

    def start(self, region, interval, only_questions, room, callback, context=None):
        if not math.isfinite(interval) or not 1 <= interval <= 60:
            raise ScreenOCRError("识别间隔应为 1 到 60 秒")
        with self._lock:
            self.stop()
            self.set_region(region)
            self._interval, self._only_questions = float(interval), bool(only_questions)
            self._room, self._callback, self._context = room, callback, context
            self._seen.clear()
            self._recent.clear()
            self._frames = self._errors = self._ocr_ms = 0
            self._last_error = ""
            self._stop = token = threading.Event()
            self._started_at = time.monotonic()
            self._running = True
            # 慢模型请求不阻塞下一次识别，每个会话使用独立的队列和停止信号。
            pending = queue.Queue(maxsize=20)
            for name, target in (("screen-ocr", self._loop), ("screen-questions", self._deliver)):
                threading.Thread(target=target, args=(token, pending), name=name, daemon=True).start()
            return self.status()

    def stop(self):
        with self._lock:
            self._stop.set()
            self._stop = threading.Event()
            self._stop.set()
            self._running = False
            self._started_at = 0
            self._preview = None
            return self.status()

    def _loop(self, token, pending):
        baseline = True
        context = self._context
        while not token.is_set():
            started = time.monotonic()
            try:
                # 标记读屏时的运行周期。前一条模型调用未返回时，新问题仍按原商品归属。
                observed = context() if context else None
                snap = self.capture_once(preview=False)
                with self._lock:
                    if token.is_set():
                        return
                    self._frames += 1
                    self._ocr_ms = snap["ms"]
                    self._last_error = ""
                    self._consume(snap["lines"], pending, baseline, observed, started)
                    baseline = False
            except Exception as exc:
                with self._lock:
                    if token.is_set():
                        return
                    self._errors += 1
                    self._last_error = str(exc)[:180]
                    # 伴侣窗口被遮挡或移动后，恢复时先重新认识整屏，避免重放旧消息。
                    baseline = True
            token.wait(max(0.1, self._interval - (time.monotonic() - started)))

    def _consume(self, lines, pending, baseline=False, observed=None, captured_at=None):
        now = time.monotonic()
        self._seen = {k: t for k, t in self._seen.items() if now - t < 30}
        for line in lines:
            raw = line["text"]
            text = _comment(raw)
            if len(text) < 2 or _SYSTEM.search(text):
                continue
            if self._only_questions and not _is_question(text):
                continue
            key = _norm(raw)
            old = key in self._seen
            self._seen[key] = now
            if old or baseline:
                continue
            try:
                pending.put_nowait((captured_at if captured_at is not None else now, text, observed))
            except queue.Full:
                self._errors += 1
                self._last_error = "待处理的问题过多，已跳过本条"

    def _deliver(self, token, pending):
        callback, room, context = self._callback, self._room, self._context
        while not token.is_set():
            try:
                started, text, observed = pending.get(timeout=0.2)
            except queue.Empty:
                continue
            if token.is_set():
                return
            try:
                if time.monotonic() - started > 30:
                    result = {"state": "expired", "reason": "识别后等待超过 30 秒"}
                elif context:
                    def current():
                        return not token.is_set() and observed == context() and time.monotonic() - started <= 30
                    if current():
                        result = callback(room, text, current=current) or {}
                    else:
                        result = {"state": "silent", "reason": "画面或商品信息已更新"}
                else:
                    result = callback(room, text) or {}
                state = result.get("state", "ignored")
                detail = str(result.get("answer") or result.get("reason") or "")[:120]
            except Exception as exc:
                state, detail = "error", str(exc)[:120]
            with self._lock:
                if token.is_set():
                    return
                if state == "error":
                    self._errors += 1
                    self._last_error = detail
                self._recent.insert(0, {"at": datetime.now().strftime("%H:%M:%S"), "text": text,
                                        "state": state, "detail": detail})
                del self._recent[40:]

    def status(self):
        with self._lock:
            return {"running": self._running,
                    "region": dict(zip(("x", "y", "w", "h"), self._region)) if self._region else None,
                    "interval": self._interval, "only_questions": self._only_questions,
                    "room": self._room, "frames": self._frames, "ocr_ms": self._ocr_ms,
                    "errors": self._errors, "last_error": self._last_error,
                    "uptime": round(time.monotonic() - self._started_at, 1) if self._started_at else 0,
                    "recent": list(self._recent),
                    "shot_url": "/v1/screen/shot" if self._preview else ""}


WATCHER = ScreenWatcher()
