"""视频号窗口字幕/弹幕 OCR 识别。

思路：用户框选视频号窗口里的评论/字幕区域，后台按固定间隔截图，
调用 Windows 自带的 OCR（zh-Hans-CN）识别文字行，过滤系统消息与重复行，
把疑似提问的行送进现有 answer_comment 链路。

不依赖任何视频号私有接口；识别的是本机屏幕上已经显示出来的文字。
"""
from __future__ import annotations

import hashlib
import json
import os
import re
import subprocess
import tempfile
import threading
import time
import uuid
from datetime import datetime
from pathlib import Path

try:
    from PIL import ImageGrab
except Exception:  # pragma: no cover
    ImageGrab = None

ROOT = Path(__file__).resolve().parent.parent
TOOLS = ROOT / "tools"
OCR_PS1 = TOOLS / "ocr-image.ps1"
POWERSHELL = Path(os.environ.get("SystemRoot", r"C:\Windows")) / "System32" / "WindowsPowerShell" / "v1.0" / "powershell.exe"
SHOT_DIR = ROOT / "data" / "screen"
SHOT_DIR.mkdir(parents=True, exist_ok=True)

CREATE_NO_WINDOW = 0x08000000
_SYSTEM = re.compile(r"(进入直播间|点赞|关注了主播|送出|购买了|正在直播|人观看|分享直播间|直播间公告|商品讲解中)")
_QUESTION = re.compile(r"(\?|？|多少|多重|多大|多久|多长|能|可以|怎么|为什么|哪|是否|吗|价格|多少钱|电池|重量|续航|尺寸|发货|质保|颜色)")
_TIME_PREFIX = re.compile(r"^\s*\d{1,2}:\d{2}(?::\d{2})?\s*")


class ScreenOCRError(RuntimeError):
    pass


def _norm(text: str) -> str:
    return re.sub(r"[\s\W_]+", "", text or "", flags=re.UNICODE)


def _clean(line: str) -> str:
    text = _TIME_PREFIX.sub("", str(line or ""))
    text = re.sub(r"\s+", "", text).strip()
    # OCR 常把用户名和内容连在一起；去掉常见的“昵称：”前缀
    text = re.sub(r"^(观众|用户|粉丝|网友)[:：]", "", text)
    return text[:120]


def _is_question(text: str) -> bool:
    return bool(_QUESTION.search(text))


def ocr_image(path: str, timeout: float = 20.0) -> list[dict]:
    if not OCR_PS1.exists():
        raise ScreenOCRError(f"缺少 OCR 脚本：{OCR_PS1}")
    cmd = [str(POWERSHELL), "-NoProfile", "-ExecutionPolicy", "Bypass", "-File", str(OCR_PS1), "-Path", path]
    try:
        r = subprocess.run(cmd, capture_output=True, timeout=timeout, creationflags=CREATE_NO_WINDOW)
    except subprocess.TimeoutExpired as e:
        raise ScreenOCRError(f"OCR 超时（{timeout:.0f}s）") from e
    if r.returncode != 0:
        err = (r.stderr or r.stdout or b"").decode("utf-8", "replace")[-300:]
        raise ScreenOCRError(f"OCR 失败：{err.strip() or 'unknown'}")
    raw = (r.stdout or b"").decode("utf-8", "replace").strip()
    if not raw:
        return []
    try:
        data = json.loads(raw)
    except json.JSONDecodeError as e:
        raise ScreenOCRError(f"OCR 输出不是 JSON：{raw[:120]}") from e
    if isinstance(data, dict):
        data = [data]
    out = []
    for line in data or []:
        text = _clean(line.get("text", "")) if isinstance(line, dict) else ""
        if text:
            out.append({"text": text, "y": float((line.get("words") or [{}])[0].get("y", 0)) if isinstance(line, dict) else 0})
    return out


class ScreenWatcher:
    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None
        self._region: tuple[int, int, int, int] | None = None
        self._interval = 3.0
        self._only_questions = True
        self._room = "rehearsal"
        self._callback = None
        self._seen: dict[str, float] = {}
        self._frames = 0
        self._ocr_ms = 0
        self._errors = 0
        self._last_error = ""
        self._last_shot = ""
        self._recent: list[dict] = []
        self._started_at = 0.0
        self._running = False

    # ---------- 区域 ----------
    def _validate_region(self, region) -> tuple[int, int, int, int]:
        try:
            x, y, w, h = [int(v) for v in region]
        except Exception as e:
            raise ScreenOCRError("region 必须是 [x, y, w, h] 四个整数") from e
        if w < 40 or h < 20:
            raise ScreenOCRError("识别区域太小（至少 40×20）")
        if w > 1920 or h > 1080:
            raise ScreenOCRError("识别区域超过 1920×1080，请重新框选")
        if x < 0 or y < 0:
            raise ScreenOCRError("识别区域坐标不能为负")
        return x, y, w, h

    def set_region(self, region) -> dict:
        x, y, w, h = self._validate_region(region)
        self._region = (x, y, w, h)
        return {"region": {"x": x, "y": y, "w": w, "h": h}}

    # ---------- 截图/OCR ----------
    def _grab(self) -> str:
        if ImageGrab is None:
            raise ScreenOCRError("Pillow 不可用，无法截图")
        if not self._region:
            raise ScreenOCRError("尚未框选识别区域")
        x, y, w, h = self._region
        im = ImageGrab.grab(bbox=(x, y, x + w, y + h), all_screens=True)
        path = SHOT_DIR / f"shot-{int(time.time() * 1000)}-{uuid.uuid4().hex[:6]}.png"
        im.save(path)
        self._last_shot = str(path)
        return str(path)

    def capture_once(self) -> dict:
        t0 = time.time()
        path = self._grab()
        lines = ocr_image(path)
        return {"lines": lines, "image": path, "ms": round((time.time() - t0) * 1000)}

    # ---------- 运行 ----------
    def start(self, region, interval: float, only_questions: bool, room: str, callback) -> dict:
        self.stop()
        self.set_region(region)
        if interval < 1.0 or interval > 60:
            raise ScreenOCRError("interval 必须在 1–60 秒")
        self._interval = float(interval)
        self._only_questions = bool(only_questions)
        self._room = str(room or "rehearsal")
        self._callback = callback
        self._seen.clear()
        self._recent.clear()
        self._frames = 0
        self._errors = 0
        self._last_error = ""
        self._stop.clear()
        self._thread = threading.Thread(target=self._loop, daemon=True, name="screen-ocr")
        self._running = True
        self._started_at = time.time()
        self._thread.start()
        return self.status()

    def stop(self) -> dict:
        self._stop.set()
        th = self._thread
        if th and th.is_alive() and th is not threading.current_thread():
            th.join(timeout=2)
        self._thread = None
        self._running = False
        return self.status()

    def _loop(self) -> None:
        while not self._stop.is_set():
            t0 = time.time()
            try:
                snap = self.capture_once()
                self._frames += 1
                self._ocr_ms = snap["ms"]
                self._consume(snap["lines"])
            except Exception as e:
                self._errors += 1
                self._last_error = f"{type(e).__name__}: {e}"[:300]
            wait = max(0.2, self._interval - (time.time() - t0))
            self._stop.wait(wait)

    def _consume(self, lines: list[dict]) -> None:
        now = time.time()
        for key, ts in list(self._seen.items()):
            if now - ts > 180:
                self._seen.pop(key, None)
        for line in lines:
            text = line["text"]
            if not text or len(text) < 2 or _SYSTEM.search(text):
                continue
            if self._only_questions and not _is_question(text):
                continue
            h = hashlib.sha1(_norm(text).encode("utf-8")).hexdigest()[:16]
            if h in self._seen:
                continue
            self._seen[h] = now
            try:
                result = self._callback(self._room, text) if self._callback else {"state": "ignored"}
                state = str((result or {}).get("state") or "ignored")
                detail = str((result or {}).get("answer") or (result or {}).get("reason") or "")[:120]
            except Exception as e:
                self._errors += 1
                self._last_error = f"回调失败：{type(e).__name__}: {e}"[:300]
                state, detail = "error", str(e)[:120]
            self._recent.insert(0, {"at": datetime.now().strftime("%H:%M:%S"), "text": text,
                                    "state": state, "detail": detail})
            del self._recent[40:]

    def status(self) -> dict:
        region = None
        if self._region:
            x, y, w, h = self._region
            region = {"x": x, "y": y, "w": w, "h": h}
        return {"running": self._running, "region": region, "interval": self._interval,
                "only_questions": self._only_questions, "room": self._room,
                "frames": self._frames, "ocr_ms": self._ocr_ms, "errors": self._errors,
                "last_error": self._last_error, "last_shot": self._last_shot,
                "uptime": round(time.time() - self._started_at, 1) if self._started_at else 0,
                "recent": list(self._recent),
                "shot_url": "/v1/screen/shot" if self._last_shot else ""}


WATCHER = ScreenWatcher()
