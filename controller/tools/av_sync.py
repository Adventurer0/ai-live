"""LocalEngine 虚拟摄像头补丁。由 tools/local_engine.py 在启动时加载。

只在已核对的形象上播放自然待机片段并统一输出绿幕。保留引擎生成的
人物和原始训练素材。音频在单调时钟上按样本位置定时提交。
"""
from collections import deque
import inspect
import os
import struct
import sys
import threading
import time
import weakref

import numpy as np

# 旧引擎自己维护声卡队列。直写模式只留少量抖动余量，另用画面缓冲补偿输出延迟。
DELAY_SEC = 0.45
DIRECT_AUDIO_SEC = 0.05
DIRECT_VIDEO_SEC = 0.32
SAMPLE_RATE = 16000
BLOCK_SEC = 0.04
IDLE_RESET = 0.25
QUIET_SEC = 0.32
MAX_LATE_SEC = 0.25
LOG_PATH = os.environ.get("DIGILIVE_AV_LOG", "")


def _log(text):
    try:
        print("[AVSync]", text, flush=True)
    except (OSError, ValueError):
        pass
    if LOG_PATH:
        try:
            with open(LOG_PATH, "a", encoding="utf-8") as f:
                f.write(f"{time.strftime('%H:%M:%S')} [AVSync] {text}\n")
        except OSError:
            pass


def _round_trip(first, last):
    # 端点只出现一次，反向时不重复停顿。
    return list(range(first, last)) + list(range(last, first, -1))


def _idle_clips(name):
    """每个片段只使用连续的闭口原帧，独立往返，不跨机位跳切。"""
    if name == "model_1206":
        rest = _round_trip(163, 178)
        blink = _round_trip(163, 183)
        still = _round_trip(163, 175)
        return (tuple(rest + still + blink + rest + blink + still * 3 + blink),
                tuple(_round_trip(212, 240) + _round_trip(212, 233)))
    if name == "model_1207":
        # 157→158 帧的收唇幅度较大。去掉端点，短片段用两拍一帧避免反复抿嘴。
        sway = _round_trip(158, 165) + _round_trip(158, 164) + _round_trip(158, 163)
        # 87–92 只有一次眨眼。睁眼时短暂停留，眨眼按原速播放。
        # 原先 87→89 往返每 4 帧上下抖动一次，25fps 下会让嘴唇连续颤动。
        blink = _round_trip(88, 92)
        rest = ([87] * 16 + [88] * 20 + blink + [88] * 28 +
                [87] * 32 + [88] * 34 + blink + [88] * 22)
        return (tuple(_round_trip(228, 240) + _round_trip(228, 236)),
                tuple(i for i in sway for _ in range(2)), tuple(rest))
    return ()


def _pose(frame):
    # 抽取额头、眼睛、头发和肩部的稀疏亮度样本。避开模型重绘的嘴和下巴。
    head = frame[174:455:8, 220:503:8, 1]
    body = frame[538:1150:16, 50:670:16, 1]
    return np.concatenate((head.ravel(), body.ravel())).astype(np.int16)


class _Idle:
    """每次说完只选一次最接近最后姿势的起点，停声期间保持同一段原片。"""
    def __init__(self, frames, name):
        clips = _idle_clips(name)
        self.clips = tuple(tuple(frames[i] for i in clip) for clip in clips)
        positions = {}
        for n, clip in enumerate(clips):
            for t, index in enumerate(clip):
                positions.setdefault(index, (n, t))
        self.positions = tuple(positions.values())
        self.poses = np.stack([_pose(frames[i]) for i in positions])

    def closest(self, pose):
        distance = np.abs(self.poses - pose).sum(axis=1)
        return self.positions[int(distance.argmin())]


# 同名素材被重建后不沿用旧帧号。原图是 PNG，读入时可能为 RGB 或 BGR。
_REFERENCE = {
    "model_1206": [[197, 161, 153], [185, 140, 133], [208, 168, 163], [47, 46, 51]],
    "model_1207": [[192, 152, 147], [152, 76, 81], [187, 144, 138], [45, 43, 51]],
}


def _idle_frames(avatar, name):
    frames = getattr(avatar, "frame_list_cycle", None)
    if name not in _REFERENCE or frames is None or len(frames) != 241:
        return None
    first = np.asarray(frames[0])
    if first.shape != (1280, 720, 3):
        return None
    sample = first[[360, 456, 520, 620], [356, 356, 368, 504]]
    ref = _REFERENCE[name]
    if not (np.array_equal(sample, ref) or np.array_equal(sample[:, ::-1], ref)):
        return None
    idle = _Idle(frames, name)
    idle.rgb = np.array_equal(sample, ref)
    return idle


def _avatar_id(avatar):
    selected = getattr(getattr(avatar, "opt", None), "avatar_id", None)
    if selected:
        return str(selected)
    if "--avatar_id" in sys.argv:
        return next(iter(sys.argv[sys.argv.index("--avatar_id") + 1:]), "")
    return ""


def _ramp(low, high):
    t = np.clip((np.arange(256) - low) / (high - low), 0, 1)
    return np.rint(255 * t * t * (3 - 2 * t)).astype(np.uint8)


# 两套原片的幕布饱和度不同。色差确定背景，亮度保护发丝和西装暗边。
_GREEN_SCREEN = {
    "model_1206": (_ramp(0, 7), _ramp(12, 17), _ramp(34, 124), _ramp(1, 24), 13),
    "model_1207": (_ramp(2, 17), _ramp(27, 36), _ramp(36, 150), _ramp(2, 57), 28),
}
_NEIGHBORS = np.ones((11, 11), np.uint8)


def _solid_green(frame, name):
    """只对已确认的原片做输出处理，RGB / BGR 通用。背景为纯绿，边缘保留半透明覆盖。"""
    if name not in _GREEN_SCREEN or frame.dtype != np.uint8 or frame.shape != (1280, 720, 3):
        return frame
    # 若输入已切换为其他画面，跳过整帧。两侧和顶部必须仍然是绿幕。
    border = frame[32:480:32, (32, 687), :].astype(np.int16)
    if np.count_nonzero(border[..., 1] - np.maximum(border[..., 0], border[..., 2]) >= 12) < 24:
        return frame
    import cv2
    chroma, solid, light, lettering, minimum = _GREEN_SCREEN[name]
    a, g, b = cv2.split(frame)
    green = cv2.subtract(g, cv2.max(a, b))
    # 原片的色度只有半分辨率。弱绿色区域用逐像素亮度区分发丝和发丝间的底色。
    coverage = cv2.max(cv2.LUT(green, solid), cv2.LUT(g, light))
    key = cv2.min(cv2.LUT(green, chroma), coverage)
    # 眼睛和白衬衫上孤立的色度噪声没有相邻幕布，保留其原始像素。
    nearby = cv2.dilate(cv2.compare(green, minimum, cv2.CMP_GE), _NEIGHBORS)
    key = cv2.bitwise_and(key, nearby)
    key = cv2.GaussianBlur(key, (3, 3), .5)
    # 左上角有原片自带的半透明字标，按当地幕布色差保留细笔画。
    key[10:25, 6:55] = cv2.LUT(green[10:25, 6:55], lettering)
    keep = cv2.bitwise_not(key)
    return cv2.merge([cv2.multiply(a, keep, scale=1 / 255),
                      cv2.add(cv2.multiply(g, keep, scale=1 / 255), key),
                      cv2.multiply(b, keep, scale=1 / 255)])


def _composite(frame, background, scale, x, y, *, rgb=False, name=""):
    """已知两套素材的绿幕色差相差一倍。按 G - max(R, B) 计算软边，再抑制残绿。"""
    import cv2
    h, w = background.shape[:2]
    fw, fh = max(1, w * scale // 100), max(1, h * scale // 100)
    left, top = (w - fw) * x // 100, (h - fh) * y // 100
    person = cv2.resize(frame, (fw, fh), interpolation=cv2.INTER_AREA)
    if rgb:
        background = cv2.cvtColor(background, cv2.COLOR_BGR2RGB)
    region = background[top:top + fh, left:left + fw]
    c1, g, c2 = cv2.split(person)
    maximum = cv2.max(c1, c2)
    green = cv2.subtract(g, maximum)
    if name == "model_1207":
        lo, hi = 7, 46
    elif name == "model_1206":
        lo, hi = 3, 19
    else:
        # 其他素材只在两侧确有绿幕时启用色键，避免挖掉非绿背景中的衣服。
        border = int(np.median(green[:max(1, fh // 16), ::4]))
        lo, hi = (3, max(10, int(border * .75))) if border >= 12 else (256, 257)
    matte = np.clip((hi - green.astype(np.float32)) / (hi - lo), 0, 1)
    matte = cv2.GaussianBlur(matte, (3, 3), .65)
    if lo < 256:
        g = cv2.min(g, cv2.add(maximum, 2))
        person = cv2.merge([c1, g, c2])
    region[:] = cv2.blendLinear(person, region, matte, 1 - matte)
    return background


class _ProductVideo:
    """宿主分配随机命名内存。单帧不完整时沿用同一代画面，换品时绝不沿用旧背景。"""
    def __init__(self):
        self.bus = None
        self.previous = None
        self.broken = False
        self.green_broken = False
        self.green_confirmed = False
        tag = os.environ.get("DIGILIVE_PRODUCT_FRAMES", "")
        if not tag or os.name != "nt" or not tag.startswith("DigiLiveFrames") or not tag.isalnum():
            return
        try:
            import mmap
            self.bus = mmap.mmap(-1, 64 + 720 * 1280 * 3, tagname=tag)
        except Exception as exc:
            _log(f"背景通道未连接 {type(exc).__name__}")

    def _green(self, frame, avatar):
        if not self.green_broken and getattr(avatar, "_av_idle", None) is not None:
            try:
                name = _avatar_id(avatar)
                output = _solid_green(frame, name)
                if output is not frame and not self.green_confirmed:
                    self.green_confirmed = True
                    _log(f"{name} 虚拟摄像头纯绿背景已启用 #00FF00")
                return output, None
            except Exception as exc:
                self.green_broken = True
                _log(f"纯绿背景处理失败，保留原画面 {type(exc).__name__}")
        return frame, None

    def render(self, frame, avatar):
        if self.bus is None or self.broken:
            return self._green(frame, avatar)
        bus = self.bus
        try:
            for _ in range(3):
                seq, mode, scale, x, y, generation = struct.unpack_from("<6I", bus)
                if mode != 2:
                    self.previous = None
                    return self._green(frame, avatar)
                if seq % 2:
                    time.sleep(.0004)
                    continue
                if not (20 <= scale <= 100 and x <= 100 and y <= 100):
                    return frame, None
                stamp = struct.unpack_from("<Q", bus, 32)[0]
                data = bus[64:]
                if struct.unpack_from("<I", bus)[0] == seq:
                    self.previous = generation, data, stamp, seq
                    break
            current = self.previous
            fresh = current and generation == current[0] and abs(time.time() * 1000 - current[2]) < 3000
            if fresh:
                bg = np.frombuffer(current[1], dtype=np.uint8).reshape(1280, 720, 3).copy()
            else:
                bg = np.empty((1280, 720, 3), np.uint8)
                bg[:] = (51, 44, 36)
            if not (20 <= scale <= 100 and x <= 100 and y <= 100):
                return frame, None
            result = _composite(frame, bg, scale, x, y,
                                rgb=getattr(getattr(avatar, "_av_idle", None), "rgb", False),
                                name=_avatar_id(avatar))
            return result, (generation, current[3]) if fresh else None
        except Exception as exc:
            self.broken = True
            _log(f"商品背景合成失败，保留数字人原画面 {type(exc).__name__}")
            return frame, None

    def presented(self, frame_id):
        if frame_id is not None and struct.unpack_from("<I", self.bus, 20)[0] == frame_id[0]:
            generation, seq = frame_id
            struct.pack_into("<I", self.bus, 28, seq)
            struct.pack_into("<Q", self.bus, 40, int(time.time() * 1000))
            struct.pack_into("<I", self.bus, 24, generation)


class _VoiceClock:
    """以交给声卡的样本补充引擎状态。短促换气不切画面，持续全零时停止动嘴。"""
    def __init__(self):
        # 尚未观察到音频时以引擎为准，不因未知音频格式或其他输出路径挡住口型。
        self.last_sound = None

    def observe(self, now, data):
        if np.any(data):
            self.last_sound = now + len(data) / SAMPLE_RATE
        elif self.last_sound is None:
            self.last_sound = now

    def quiet(self, now):
        last = self.last_sound
        return last is not None and now - last >= QUIET_SEC


class _PictureDelay:
    """按采集时间取人物帧，不阻塞送帧线程。背景在取帧后按当前商品合成。"""
    def __init__(self):
        self.pending = deque(maxlen=12)

    def clear(self):
        self.pending.clear()

    def push(self, now, frame):
        q = self.pending
        if q and (now - q[-1][0] > IDLE_RESET or frame.shape != q[-1][1].shape):
            q.clear()
        # 引擎可能反复使用同一块图像内存。
        q.append((now, frame.copy()))
        target = now - DIRECT_VIDEO_SEC
        while len(q) > 1 and (q[0][0] + q[1][0]) * .5 <= target:
            q.popleft()
        return q[0][1]


class _Schedule:
    """按音频时间排队。输入中断只重新确定后续时间，不丢弃前一段的尾音。"""
    def __init__(self, delay=None):
        self.delay = DELAY_SEC if delay is None else delay
        self.pending = deque()
        self.next_due = None
        self.last_input = None
        self.generation = 0

    def append(self, now, samples):
        start = self.last_input is None or now - self.last_input > IDLE_RESET
        if self.next_due is None:
            self.next_due = now + self.delay
        elif start or self.next_due < now:
            self.next_due = max(self.next_due, now + self.delay)
        due = self.next_due
        block = int(SAMPLE_RATE * BLOCK_SEC)
        for i in range(0, len(samples), block):
            self.pending.append((due + i / SAMPLE_RATE, samples[i:i + block]))
        self.next_due = due + len(samples) / SAMPLE_RATE
        self.last_input = now
        return start

    def clear(self):
        self.pending.clear()
        self.next_due = self.last_input = None
        self.generation += 1

    def discard_late(self, now):
        # 设备重开可能耗时数秒。恢复后只跟随当前画面，不赶播旧声音。
        while self.pending and self.pending[0][0] < now - MAX_LATE_SEC:
            self.pending.popleft()


class _DeviceWriter:
    """只由引擎自己的 pyaudio_stream 线程持有。失败时重新枚举设备，限速重试。"""
    def __init__(self, device, bus):
        self.device = device
        self.bus = bus
        self.manager = self.stream = None
        self.retry_at = self.log_at = self.failures = 0
        self.confirmed = False
        self._report(0)

    def _report(self, since):
        # 帧通道预留区。0 表示未阻塞，否则为首个未成功写入的单调时间。
        # 工作台只认自己管理的进程。没有共享内存时不影响独立引擎播放。
        self.pending_since = since
        if self.bus is not None:
            try:
                struct.pack_into("<QI", self.bus, 48, since, os.getpid())
            except (BufferError, ValueError, OSError, struct.error):
                self.bus = None

    def close(self):
        stream, manager = self.stream, self.manager
        self.stream = self.manager = None
        try:
            if stream is not None:
                stream.close()
        except Exception:
            pass
        try:
            if manager is not None:
                manager.terminate()
        except Exception:
            pass

    def write(self, data, valid):
        if time.monotonic() < self.retry_at:
            return False
        if not self.pending_since:
            self._report(time.monotonic_ns())
        try:
            if self.stream is None:
                import pyaudio
                self.manager = pyaudio.PyAudio()
                index = self.device
                if index is None:
                    index = self.manager.get_default_output_device_info()["index"]
                self.stream = self.manager.open(rate=SAMPLE_RATE, channels=1, format=pyaudio.paInt16,
                                                output=True, output_device_index=index)
                self.index = index
            # 打开声卡期间可能发生了打断、停止或换品。
            if not valid():
                if not self.failures:
                    self._report(0)
                return False
            self.stream.write(data.tobytes())
        except Exception as exc:
            self.failures += 1
            delay = min(2.0, .1 * 2 ** min(self.failures - 1, 5))
            if time.monotonic() >= self.log_at:
                _log(f"声卡输出失败 {type(exc).__name__} errno={getattr(exc, 'errno', None)}，将自动重连")
                self.log_at = time.monotonic() + 30
            self.close()
            self.retry_at = time.monotonic() + delay
            return False
        self._report(0)
        if self.failures:
            _log(f"声卡输出已恢复，设备 {self.index}，先前连续失败 {self.failures} 次")
            self.failures = self.retry_at = self.log_at = 0
        elif not self.confirmed:
            _log(f"声卡首次写入成功，设备 {self.index}，{SAMPLE_RATE} Hz 单声道")
        self.confirmed = True
        return True


def _install_avatar(outputs):
    import avatars.wav2lip_avatar as w2l

    cls = getattr(w2l, "LipReal", None)
    if cls is None or getattr(cls, "_av_idle_patched", False):
        return
    original_init = cls.__init__
    original_flush = getattr(cls, "flush_talk", None)

    def init(self, *args, **kwargs):
        original_init(self, *args, **kwargs)
        name = _avatar_id(self)
        self._av_idle = None
        try:
            self._av_idle = _idle_frames(self, name)
            mode = "自然待机" if self._av_idle else "沿用原始画面"
            count = len(self._av_idle.positions) if self._av_idle else 0
            _log(f"{name} {mode}，原始待机帧数 {count}")
        except Exception as exc:
            _log(f"待机片段不可用，保留原画面 {exc}")

    if original_flush:
        def flush(self, *args, **kwargs):
            try:
                return original_flush(self, *args, **kwargs)
            finally:
                for output in list(outputs.values()):
                    if getattr(output, "parent", None) is self:
                        output._av_clear()
        cls.flush_talk = flush
    cls.__init__ = init
    cls._av_idle_patched = True
    _log(f"自然待机已接入，支持清理未交付音频 {bool(original_flush)}")


def install():
    import streamout.virtualcam as vc

    cls = vc.VirtualCamOutput
    if getattr(cls, "_av_sync_patched", False):
        return
    original_init = cls.__init__
    original_audio = cls.push_audio_frame
    # 有的打包版多一个必填的事件参数。先判断签名，避免捕获内部 TypeError 后重复交付。
    event_arg = ()
    try:
        inspect.signature(original_audio).bind(None, None)
    except TypeError:
        event_arg = (None,)
    except ValueError:
        pass
    original_video = getattr(cls, "push_video_frame", None)
    original_stop = getattr(cls, "stop", None)
    original_start = getattr(cls, "start", None)
    original_loop = getattr(cls, "_play_audio_loop", None)
    outputs = weakref.WeakValueDictionary()

    def init(self, *args, **kwargs):
        original_init(self, *args, **kwargs)
        self._av_cv = threading.Condition()
        self._av_background = _ProductVideo()
        self._av_voice = _VoiceClock()
        self._av_direct = (callable(original_loop) and callable(original_start)
                           and callable(original_stop) and all(hasattr(self, attr) for attr in
                           ("audio_output_device", "_audio_queue", "_audio_thread", "_quit_event")))
        calibrated = self._av_direct and callable(original_video)
        self._av_schedule = _Schedule(DIRECT_AUDIO_SEC if calibrated else None)
        self._av_picture = _PictureDelay() if calibrated else None
        if calibrated:
            _log(f"直写音画同步：音频缓冲 {DIRECT_AUDIO_SEC:.3f}s，人物缓冲 {DIRECT_VIDEO_SEC:.3f}s")
        if self._av_direct:
            self._av_voice.last_sound = float("-inf")
        self._av_quit = threading.Event()
        self._av_sent = self._av_total = self._av_count = 0
        self._av_index = self._av_clip = 0
        self._av_last_pose = None
        self._av_thread = None
        outputs[id(self)] = self

    def clear(self, stopping=False):
        with self._av_cv:
            if stopping:
                self._av_quit.set()
            self._av_schedule.clear()
            if self._av_picture is not None:
                self._av_picture.clear()
            self._av_voice.last_sound = float("-inf")
            self._av_sent = self._av_total = 0
            self._av_cv.notify_all()

    def start(self, *args, **kwargs):
        if not hasattr(self, "_av_cv"):
            return original_start(self, *args, **kwargs)
        with self._av_cv:
            if self._av_quit.is_set():
                self._av_quit = threading.Event()
                self._av_thread = None
                self._av_voice = _VoiceClock()
                if self._av_direct:
                    self._av_voice.last_sound = float("-inf")
        return original_start(self, *args, **kwargs)

    def stop(self, *args, **kwargs):
        clear(self, stopping=True)
        return original_stop(self, *args, **kwargs)

    def device_loop(self):
        if not getattr(self, "_av_direct", False):
            return original_loop(self)
        # 原版有第二个阻塞队列，write 异常会让唯一的消费者退出。
        # 直接消费已定时的样本，写成功后才推进口型时钟。
        writer = _DeviceWriter(self.audio_output_device, self._av_background.bus)
        _log("声卡自动重连已启用")
        try:
            pump(self, self._av_quit, writer, self._quit_event)
        finally:
            writer.close()

    def pump(self, quit_event, writer=None, engine_quit=None):
        schedule = self._av_schedule
        silence = np.zeros(SAMPLE_RATE // 100, dtype=np.int16) if writer else None
        notify_error = False

        def stopping():
            return quit_event.is_set() or (engine_quit is not None and engine_quit.is_set())

        while not stopping():
            # 启动或断线后用 10 毫秒静音预热。在暂停期间也能重连，不动嘴、不计入讲稿。
            if (writer and writer.stream is None and time.monotonic() >= writer.retry_at
                    and (not writer.failures or not schedule.pending)):
                writer.write(silence, lambda: not stopping())
            with self._av_cv:
                if stopping():
                    break
                if writer:
                    schedule.discard_late(time.monotonic())
                if not schedule.pending:
                    self._av_cv.wait(0.25)
                    continue
                due, data = schedule.pending[0]
                wait = due - time.monotonic()
                if wait > 0:
                    self._av_cv.wait(min(wait, 0.25))
                    continue
                schedule.pending.popleft()
                epoch = schedule.generation
            # 不在持锁时调用声卡。清理只影响尚未交付的块，不能召回设备已收到的音频。
            if stopping() or epoch != schedule.generation:
                continue
            if writer:
                def valid():
                    return (not stopping() and epoch == schedule.generation
                            and time.monotonic() - due <= MAX_LATE_SEC)
                if not writer.write(data, valid):
                    continue
            else:
                try:
                    original_audio(self, data, *event_arg)
                except Exception as exc:
                    _log(f"音频提交失败 {type(exc).__name__} {exc}")
                    continue
            with self._av_cv:
                if stopping() or epoch != schedule.generation:
                    continue
                self._av_sent += len(data)
                delivered = time.monotonic()
                if not writer or delivered - due <= MAX_LATE_SEC:
                    self._av_voice.observe(delivered, data)
            if writer:
                try:
                    self.parent.notify(None)
                except Exception as exc:
                    if not notify_error:
                        _log(f"音频事件通知失败 {type(exc).__name__}")
                        notify_error = True

    def audio(self, frame, *args, **kwargs):
        if frame is None:
            return
        data = np.array(frame, copy=True).reshape(-1)
        if not len(data):
            return
        with self._av_cv:
            if self._av_quit.is_set():
                return
            if not self._av_direct and self._av_thread is None:
                self._av_thread = threading.Thread(target=pump, args=(self, self._av_quit),
                                                   daemon=True, name="virtualcam-audio")
                self._av_thread.start()
            now = time.monotonic()
            if self._av_direct:
                self._av_schedule.discard_late(now)
            start = self._av_schedule.append(now, data)
            self._av_total += len(data)
            if start:
                self._av_count += 1
            if start or len(self._av_schedule.pending) == 1:
                self._av_cv.notify()

    def video(self, *args, **kwargs):
        avatar = getattr(self, "parent", None)
        idle = getattr(avatar, "_av_idle", None)
        original = args[0] if args else kwargs.get("frame")
        speaking = getattr(avatar, "speaking", None)
        if (idle and isinstance(speaking, (bool, np.bool_)) and isinstance(original, np.ndarray)
                and original.shape == (1280, 720, 3)):
            if speaking and not self._av_voice.quiet(time.monotonic()):
                self._av_last_pose = _pose(original)
            else:
                if self._av_last_pose is not None:
                    self._av_clip, self._av_index = idle.closest(self._av_last_pose)
                    self._av_last_pose = None
                sequence = idle.clips[self._av_clip % len(idle.clips)]
                selected = sequence[self._av_index % len(sequence)]
                self._av_index += 1
                # 整帧复制，不在输出或输入素材上贴嘴，也不改变正常说话的视频帧。
                if args:
                    args = (selected.copy(), *args[1:])
                else:
                    kwargs["frame"] = selected.copy()
        if self._av_picture is not None and isinstance(original, np.ndarray) and original.ndim == 3:
            with self._av_cv:
                if self._av_quit.is_set():
                    return
                buffered = self._av_picture.push(time.monotonic(), args[0] if args else kwargs["frame"])
            if args:
                args = (buffered, *args[1:])
            else:
                kwargs["frame"] = buffered
        mix = self._av_background
        if not isinstance(original, np.ndarray) or original.shape != (1280, 720, 3):
            return original_video(self, *args, **kwargs)
        rendered, generation = mix.render(args[0] if args else kwargs["frame"], avatar)
        if args:
            args = (rendered, *args[1:])
        else:
            kwargs["frame"] = rendered
        outcome = original_video(self, *args, **kwargs)
        mix.presented(generation)
        return outcome

    cls.__init__ = init
    cls._av_clear = clear
    cls.push_audio_frame = audio
    if callable(original_loop):
        cls._play_audio_loop = device_loop
    if original_stop:
        cls.stop = stop
    if original_start:
        cls.start = start
    if original_video:
        cls.push_video_frame = video
    cls._av_sync_patched = True
    _log("已接管虚拟摄像头")
    try:
        _install_avatar(outputs)
    except Exception as exc:
        _log(f"待机画面接入失败，保留原画面 {exc}")
