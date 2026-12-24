"""独立工作台的本机播放出口。直接播放排播器已准备好的 PCM，不占用引擎端口。"""
import ctypes as c
import io
import threading
import time
import uuid
import wave

from .engine import EngineError


class _Format(c.Structure):
    _pack_ = 1
    _fields_ = [("tag", c.c_uint16), ("channels", c.c_uint16), ("rate", c.c_uint32),
                ("bytes_per_sec", c.c_uint32), ("align", c.c_uint16),
                ("bits", c.c_uint16), ("extra", c.c_uint16)]


class _Header(c.Structure):
    _fields_ = [("data", c.c_void_p), ("length", c.c_uint32), ("recorded", c.c_uint32),
                ("user", c.c_size_t), ("flags", c.c_uint32), ("loops", c.c_uint32),
                ("next", c.c_void_p), ("reserved", c.c_size_t)]


class WaveOutput:
    """按声卡的完成标记报告播放状态。提交后一直持有缓冲区，直至解锁。"""
    def __init__(self):
        self.handle = c.c_void_p()
        self.buffer = None
        self.header = _Header()
        self.mm = c.WinDLL("winmm.dll", winmode=0x800)
        for name in ("waveOutPrepareHeader", "waveOutWrite", "waveOutUnprepareHeader"):
            getattr(self.mm, name).argtypes = [c.c_void_p, c.POINTER(_Header), c.c_uint]
        self.mm.waveOutOpen.argtypes = [c.POINTER(c.c_void_p), c.c_uint, c.POINTER(_Format),
                                        c.c_size_t, c.c_size_t, c.c_uint]
        self.mm.waveOutReset.argtypes = [c.c_void_p]
        self.mm.waveOutClose.argtypes = [c.c_void_p]

    @staticmethod
    def check(rc):
        if rc:
            raise EngineError(f"本机音频输出失败（{rc}），请检查 Windows 默认播放设备")

    def stop(self):
        if self.handle.value:
            if self.buffer is not None:
                if not self.header.flags & 1:
                    self.check(self.mm.waveOutReset(self.handle))
                self.check(self.mm.waveOutUnprepareHeader(self.handle, c.byref(self.header), c.sizeof(self.header)))
                self.buffer = None
            self.check(self.mm.waveOutClose(self.handle))
            self.handle = c.c_void_p()

    def speaking(self):
        if self.buffer is None:
            return False
        if self.header.flags & 1:
            self.stop()
            return False
        return True

    def play(self, data):
        try:
            with wave.open(io.BytesIO(data), "rb") as stream:
                rate = stream.getframerate()
                frames = stream.getnframes()
                if (stream.getnchannels() != 1 or stream.getsampwidth() != 2 or
                        not 8000 <= rate <= 48000 or not 0 < frames <= rate * 1800):
                    raise EngineError("需要有效的单声道 16 位 PCM 语音")
                pcm = stream.readframes(frames)
                if len(pcm) != frames * 2:
                    raise EngineError("语音数据不完整")
        except (ValueError, EOFError, TypeError, wave.Error) as exc:
            raise EngineError("语音格式无法播放") from exc
        self.stop()
        fmt = _Format(1, 1, rate, rate * 2, 2, 16, 0)
        payload = c.create_string_buffer(pcm)
        self.header = _Header(c.addressof(payload), len(pcm))
        self.check(self.mm.waveOutOpen(c.byref(self.handle), 0xffffffff, c.byref(fmt), 0, 0, 0))
        try:
            self.check(self.mm.waveOutPrepareHeader(self.handle, c.byref(self.header), c.sizeof(self.header)))
            self.buffer = payload
            self.check(self.mm.waveOutWrite(self.handle, c.byref(self.header), c.sizeof(self.header)))
        except EngineError:
            self.stop()
            raise


class LocalOutput:
    """标准版不启动、探测或结束其他应用的数字人引擎。"""
    def __init__(self, mode, player=None):
        if mode not in ("audio", "external"):
            raise ValueError("无效输出模式")
        self.mode = mode
        self.closing = threading.Event()
        self.frame_tag = "DigiLiveFrames" + uuid.uuid4().hex
        self.sid = "audio-" + uuid.uuid4().hex
        self.started_at = 0
        self.lock = threading.RLock()
        self.player = player
        self.base = "本机默认播放设备"

    def start(self):
        self.started_at = time.monotonic()

    def stop(self):
        self.closing.set()
        with self.lock:
            if self.player:
                self.player.stop()

    def status(self):
        return {"running": self.mode == "audio" and not self.closing.is_set(), "restarting": False,
                "output": self.mode, "uptime": int(time.monotonic() - self.started_at)}

    def restart(self):
        return 409, {"error": "当前版本不管理外部引擎，请在引擎端重启。"}

    def ping(self):
        return self.mode == "audio" and not self.closing.is_set()

    def sessions(self):
        return [self.sid] if self.ping() else []

    def session_info(self):
        return [{"sessionid": self.sid, "transport": "audio",
                 "speaking": self.speaking(self.sid)}] if self.ping() else []

    def _check(self, sid):
        if sid != self.sid or not self.ping():
            raise EngineError("本机播放会话已结束")

    def speaking(self, sessionid):
        with self.lock:
            self._check(sessionid)
            return bool(self.player and self.player.speaking())

    def interrupt(self, sessionid):
        with self.lock:
            if sessionid != self.sid:
                raise EngineError("会话已变化")
            if self.player:
                self.player.stop()

    def speak_audio(self, sessionid, wav_bytes, timeout=60, text=None):
        with self.lock:
            self._check(sessionid)
            if not self.player:
                try:
                    self.player = WaveOutput()
                except OSError as exc:
                    raise EngineError("无法打开 Windows 音频设备") from exc
            self.player.play(wav_bytes)

    def human(self, *args, **kwargs):
        raise EngineError("语音合成未成功，请检查网络或安装 Windows 中文语音")

    def offer(self, *args, **kwargs):
        raise EngineError("本机语音模式不提供数字人画面")
