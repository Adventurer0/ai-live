"""OpenAI 兼容语音合成（/audio/speech）→ 引擎可播放的 16k 单声道 16bit WAV。

只依赖标准库；格式转换用本机 ffmpeg（自动探测几个常见位置）。
"""
import io
import json
import os
import shutil
import subprocess
import tempfile
import time
import urllib.error
import urllib.request
import wave
from pathlib import Path

FFMPEG_CANDIDATES = [
    r"D:\迅雷下载\RVC1006Nvidia\RVC1006Nvidia\ffmpeg.exe",
    r"D:\ware\ffmpeg\bin\ffmpeg.exe",
    r"C:\ffmpeg\bin\ffmpeg.exe",
]


class TTSError(Exception):
    pass


def endpoint(base):
    base = str(base or "").strip().rstrip("/")
    if not base:
        raise TTSError("TTS Base URL 未配置")
    if base.endswith("/audio/speech"):
        return base
    return base + "/audio/speech"


def ffmpeg():
    for p in FFMPEG_CANDIDATES:
        if Path(p).is_file():
            return p
    found = shutil.which("ffmpeg")
    if found:
        return found
    raise TTSError("找不到 ffmpeg，无法把音频转成 16k 单声道 WAV")


def _wav_info(data):
    try:
        with wave.open(io.BytesIO(data), "rb") as w:
            return w.getnchannels(), w.getframerate(), w.getsampwidth()
    except Exception:
        return None


def normalize_wav(data):
    info = _wav_info(data)
    if info == (1, 16000, 2):
        return data
    if not data:
        raise TTSError("TTS 返回空音频")
    with tempfile.TemporaryDirectory(prefix="ctl-tts-") as td:
        src = Path(td) / "in.audio"
        dst = Path(td) / "out.wav"
        src.write_bytes(data)
        cmd = [ffmpeg(), "-hide_banner", "-loglevel", "error", "-y", "-i", str(src),
               "-ac", "1", "-ar", "16000", "-sample_fmt", "s16", str(dst)]
        p = subprocess.run(cmd, capture_output=True, timeout=60)
        if p.returncode != 0 or not dst.exists():
            raise TTSError("ffmpeg 转换失败：" + (p.stderr.decode("utf-8", "replace")[-200:]))
        return dst.read_bytes()


def synthesize(cfg, text, timeout=60):
    url = endpoint(cfg.get("base_url"))
    body = {
        "model": str(cfg.get("model") or ""),
        "input": str(text),
        "voice": str(cfg.get("voice") or "alloy"),
        "response_format": str(cfg.get("format") or "wav"),
    }
    headers = {"Content-Type": "application/json"}
    key = str(cfg.get("api_key") or "").strip()
    if key:
        headers["Authorization"] = "Bearer " + key
    req = urllib.request.Request(url, data=json.dumps(body, ensure_ascii=False).encode("utf-8"),
                                 headers=headers, method="POST")
    started = time.time()
    try:
        with urllib.request.urlopen(req, timeout=timeout) as r:
            data = r.read()
            ctype = r.headers.get("Content-Type", "")
    except urllib.error.HTTPError as e:
        detail = ""
        try:
            detail = e.read().decode("utf-8", "replace")[:300]
        except Exception:
            pass
        raise TTSError(f"HTTP {e.code} {detail}".strip())
    except Exception as e:
        raise TTSError(f"连接失败：{e}")
    if not data:
        raise TTSError("TTS 返回空音频")
    if ctype and "json" in ctype:
        raise TTSError("TTS 返回 JSON 而非音频：" + data.decode("utf-8", "replace")[:200])
    wav = normalize_wav(data)
    return {"wav": wav, "bytes": len(wav), "latency_ms": int((time.time() - started) * 1000),
            "content_type": ctype}


def test(cfg):
    out = synthesize(cfg, "你好，这是一次声音接口测试。")
    return {"ok": True, "bytes": out["bytes"], "latency_ms": out["latency_ms"],
            "format": "16kHz mono 16bit WAV", "model": cfg.get("model"), "voice": cfg.get("voice")}