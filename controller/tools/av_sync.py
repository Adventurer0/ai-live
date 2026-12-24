"""LocalEngine 虚拟摄像头补丁。由 tools/local_engine.py 在启动时加载。

只在已核对的形象上播放原素材中的自然待机片段。说话帧、引擎的遮罩、
训练素材和脸框均不改写。音频在单调时钟上按样本位置定时提交。
"""
from collections import deque
import inspect
import os
import sys
import threading
import time
import weakref

import numpy as np

DELAY_SEC = 0.45
SAMPLE_RATE = 16000
BLOCK_SEC = 0.04
IDLE_RESET = 0.25
QUIET_SEC = 0.32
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
        tag = os.environ.get("DIGILIVE_PRODUCT_FRAMES", "")
        if not tag or os.name != "nt" or not tag.startswith("DigiLiveFrames") or not tag.isalnum():
            return
        try:
            import mmap
            self.bus = mmap.mmap(-1, 64 + 720 * 1280 * 3, tagname=tag)
        except Exception as exc:
            _log(f"背景通道未连接 {type(exc).__name__}")

    def render(self, frame, avatar):
        import struct
        if self.bus is None or self.broken:
            return frame, None
        bus = self.bus
        try:
            for _ in range(3):
                seq, mode, scale, x, y, generation = struct.unpack_from("<6I", bus)
                if mode != 2:
                    self.previous = None
                    return frame, None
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
        import struct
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


class _Schedule:
    """按音频时间排队。输入中断只重新确定后续时间，不丢弃前一段的尾音。"""
    def __init__(self):
        self.pending = deque()
        self.next_due = None
        self.last_input = None
        self.generation = 0

    def append(self, now, samples):
        start = self.last_input is None or now - self.last_input > IDLE_RESET
        if self.next_due is None:
            self.next_due = now + DELAY_SEC
        elif start or self.next_due < now:
            self.next_due = max(self.next_due, now + DELAY_SEC)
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
    outputs = weakref.WeakValueDictionary()

    def init(self, *args, **kwargs):
        original_init(self, *args, **kwargs)
        self._av_cv = threading.Condition()
        self._av_schedule = _Schedule()
        self._av_background = _ProductVideo()
        self._av_voice = _VoiceClock()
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
        return original_start(self, *args, **kwargs)

    def stop(self, *args, **kwargs):
        clear(self, stopping=True)
        return original_stop(self, *args, **kwargs)

    def pump(self, quit_event):
        schedule = self._av_schedule
        while not quit_event.is_set():
            with self._av_cv:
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
            if quit_event.is_set() or epoch != schedule.generation:
                continue
            try:
                original_audio(self, data, *event_arg)
            except Exception as exc:
                _log(f"音频提交失败 {type(exc).__name__} {exc}")
                continue
            with self._av_cv:
                if epoch == schedule.generation:
                    self._av_sent += len(data)
                    self._av_voice.observe(time.monotonic(), data)

    def audio(self, frame, *args, **kwargs):
        if frame is None:
            return
        data = np.array(frame, copy=True).reshape(-1)
        if not len(data):
            return
        with self._av_cv:
            if self._av_quit.is_set():
                return
            if self._av_thread is None:
                self._av_thread = threading.Thread(target=pump, args=(self, self._av_quit),
                                                   daemon=True, name="virtualcam-audio")
                self._av_thread.start()
            start = self._av_schedule.append(time.monotonic(), data)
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
        mix = self._av_background
        if mix.bus is None or not isinstance(original, np.ndarray) or original.shape != (1280, 720, 3):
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
    if original_stop:
        cls.stop = stop
    if original_start:
        cls.start = start
    if original_video:
        cls.push_video_frame = video
    cls._av_sync_patched = True
    _log(f"已接管虚拟摄像头，音频延迟 {DELAY_SEC}s")
    try:
        _install_avatar(outputs)
    except Exception as exc:
        _log(f"待机画面接入失败，保留原画面 {exc}")
