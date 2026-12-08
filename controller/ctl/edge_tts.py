"""Edge TTS 预生成：用本地 Node + edge-tts 7.4.2 协议把整组讲解稿合成为 16k WAV。

用途：连播时在当前组播放期间预生成下一组音频，组间用 /humanaudio 上传，
避免 /human 现合成导致的 5~7 秒空档。
"""
import array
import hashlib
import os
import re
import shutil
import struct
import subprocess
import threading
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
TOOLS = ROOT / "tools"
CACHE = ROOT / "data" / "preload"


def _resolve_node():
    """定位 node 可执行文件。

    查找顺序：环境变量 DIGILIVE_NODE → PATH 里的 node → 直接返回 "node" 交给系统解析。
    不写死本机绝对路径，换机器不用改代码。
    """
    env = os.environ.get("DIGILIVE_NODE")
    if env and Path(env).exists():
        return Path(env)
    for name in ("node.exe", "node"):
        found = shutil.which(name)
        if found:
            return Path(found)
    return Path("node")


NODE = _resolve_node()
SCRIPT = TOOLS / "synth2.mjs"

_lock = threading.Lock()
_mem = {}


class EdgeTTSError(RuntimeError):
    pass


def _safe(text):
    return re.sub(r"[^0-9A-Za-z_\-]+", "_", text)[:48]


def cache_path(text, voice):
    h = hashlib.sha1((voice + "\n" + text).encode("utf-8")).hexdigest()[:16]
    CACHE.mkdir(parents=True, exist_ok=True)
    return CACHE / f"{_safe(voice)}-{h}.wav"


def available():
    # NODE 可能是解析到的绝对路径，也可能是兜底的 "node"（交给系统 PATH 解析）。
    node_ok = NODE.exists() or (not NODE.is_absolute() and shutil.which(str(NODE)) is not None)
    return node_ok and SCRIPT.exists()


def _trim(path, threshold=600, pad=800):
    """裁掉 WAV 首尾静音（保留 50ms），减少组间空档；用 wave 模块保证 chunk 完整。"""
    import wave
    try:
        with wave.open(str(path), "rb") as w:
            params = w.getparams()
            raw = w.readframes(w.getnframes())
    except (OSError, wave.Error):
        return
    if params.sampwidth != 2 or params.nchannels != 1:
        return
    samples = array.array("h")
    samples.frombytes(raw)
    if not samples:
        return
    first = 0
    while first < len(samples) and abs(samples[first]) < threshold:
        first += 1
    last = len(samples) - 1
    while last > first and abs(samples[last]) < threshold:
        last -= 1
    if first >= last:
        return
    start = max(0, first - pad)
    end = min(len(samples), last + pad + 1)
    tmp = str(path) + ".trim"
    with wave.open(tmp, "wb") as out:
        out.setparams(params)
        out.writeframes(samples[start:end].tobytes())
    os.replace(tmp, path)

def wav_duration(path):
    try:
        size = os.path.getsize(path)
    except OSError:
        return 0.0
    # 16 kHz, mono, 16-bit => 32000 bytes/s, 44-byte header
    return max(0.0, (size - 44) / 32000.0)


def synthesize(text, voice, timeout=90):
    """同步合成；命中缓存立即返回。返回 (path, duration)。"""
    text = (text or "").strip()
    if not text:
        raise EdgeTTSError("文本为空")
    voice = (voice or "zh-CN-XiaoxiaoNeural").strip()
    key = (voice, text)
    with _lock:
        if key in _mem:
            return _mem[key]
    path = cache_path(text, voice)
    if path.exists() and path.stat().st_size > 44:
        _trim(path)
        out = (str(path), wav_duration(path))
        with _lock:
            _mem[key] = out
        return out
    if not available():
        raise EdgeTTSError("缺少 Node 或 tools/synth2.mjs")
    # 输出到临时文件，成功后原子替换，避免半成品被上传。
    tmp = path.with_suffix(".tmp.wav")
    proc = subprocess.run(
        [str(NODE), str(SCRIPT), "--voice", voice, "--text", text, "--out", str(tmp)],
        cwd=str(TOOLS),
        stdin=subprocess.DEVNULL,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        timeout=timeout,
        creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
    )
    if proc.returncode != 0 or not tmp.exists() or tmp.stat().st_size <= 44:
        detail = (proc.stdout or b"").decode("utf-8", "replace")[-300:] + (proc.stderr or b"").decode("utf-8", "replace")[-300:]
        try:
            tmp.unlink()
        except OSError:
            pass
        raise EdgeTTSError(f"合成失败({proc.returncode})：{detail.strip()}")
    os.replace(tmp, path)
    _trim(path)
    out = (str(path), wav_duration(path))
    with _lock:
        _mem[key] = out
    return out
