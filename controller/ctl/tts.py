"""OpenAI 兼容语音合成（/audio/speech）→ 引擎可播放的 16k 单声道 16bit WAV。

只依赖标准库；格式转换用本机 ffmpeg（自动探测几个常见位置）。
"""
import base64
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

from .model_settings import PCM_RATES

FFMPEG_CANDIDATES = [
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
    # 与 Edge 语音保持相同优先级，安装版不依赖开发电脑的目录或系统 PATH。
    bundled = Path(__file__).resolve().parent.parent / "tools" / "ffmpeg.exe"
    for p in (os.environ.get("DIGILIVE_FFMPEG", ""), str(bundled), *FFMPEG_CANDIDATES):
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


def normalize_wav(data, timeout=60):
    info = _wav_info(data)
    if info == (1, 16000, 2):
        return data
    if not data:
        raise TTSError("TTS 返回空音频")
    with tempfile.TemporaryDirectory(prefix="ctl-tts-") as td:
        src = Path(td) / "in.audio"
        dst = Path(td) / "out.wav"
        src.write_bytes(data)
        cmd = [ffmpeg(), "-nostdin", "-hide_banner", "-loglevel", "error", "-y", "-i", str(src),
               "-ac", "1", "-ar", "16000", "-sample_fmt", "s16", str(dst)]
        p = subprocess.run(cmd, stdin=subprocess.DEVNULL, capture_output=True, timeout=timeout,
                           creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
        if p.returncode != 0 or not dst.exists():
            raise TTSError("ffmpeg 转换失败：" + (p.stderr.decode("utf-8", "replace")[-200:]))
        return dst.read_bytes()


def local_fallback(text):
    """网络超时时从已安装的中文 Windows 音色获取 WAV，绝不直接播放到声卡。"""
    if os.name != "nt" or not text.strip() or len(text) > 500:
        return None
    script = Path(__file__).resolve().parents[1] / "tools" / "offline_voice.ps1"
    if not script.is_file():
        return None
    powershell = Path(os.environ.get("SystemRoot", r"C:\Windows")) / "System32/WindowsPowerShell/v1.0/powershell.exe"
    try:
        p = subprocess.run([str(powershell), "-NoProfile", "-NonInteractive", "-ExecutionPolicy", "RemoteSigned", "-File", str(script)],
                           input=base64.b64encode(text.encode("utf-8")) + b"\n",
                           capture_output=True, timeout=4, creationflags=subprocess.CREATE_NO_WINDOW)
        data = p.stdout
        if p.returncode or _wav_info(data) != (1, 16000, 2):
            return None
        with wave.open(io.BytesIO(data), "rb") as stream:
            length = stream.getnframes() / stream.getframerate()
            if length < .1 or length > 120:
                return None
            frames = stream.readframes(stream.getnframes())
            if len(frames) != 2 * stream.getnframes() or not any(frames):
                return None
        return data, length
    except (OSError, subprocess.TimeoutExpired, TTSError, wave.Error, ValueError):
        return None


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
    if body["response_format"] == "pcm" and not _wav_info(data):
        # 无文件头的单声道 s16le 不能靠 ffmpeg 猜采样率。先包装为 WAV，再统一转码。
        rate = cfg.get("pcm_rate", 24000)
        if type(rate) is not int or rate not in PCM_RATES or len(data) % 2:
            raise TTSError("请检查 PCM 采样率及单声道 16 位音频格式")
        if data.startswith((b"RIFF", b"ID3", b"OggS", b"fLaC")) or ctype.lower().startswith("text/"):
            raise TTSError("返回内容与所选的 PCM 格式不符，请核对语音服务设置")
        buf = io.BytesIO()
        with wave.open(buf, "wb") as writer:
            writer.setparams((1, 2, rate, 0, "NONE", ""))
            writer.writeframes(data)
        data = buf.getvalue()
    wav = normalize_wav(data, timeout=timeout)
    return {"wav": wav, "bytes": len(wav), "latency_ms": int((time.time() - started) * 1000),
            "content_type": ctype}


def test(cfg):
    out = synthesize(cfg, "你好，这是一次声音接口测试。")
    return {"ok": True, "bytes": out["bytes"], "latency_ms": out["latency_ms"],
            "format": "16kHz mono 16bit WAV", "model": cfg.get("model"), "voice": cfg.get("voice")}
