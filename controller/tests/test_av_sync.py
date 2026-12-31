"""虚拟摄像头与音频调度回归，不接触实际设备或引擎。"""
from contextlib import redirect_stdout
import io
import os
from pathlib import Path
import queue
import struct
import sys
import tempfile
import threading
import time
from types import ModuleType, SimpleNamespace
import unittest
from unittest.mock import Mock, patch

TOOLS = Path(__file__).resolve().parents[1] / "tools"
sys.path.insert(0, str(TOOLS))
import install_engine_patch as installer

try:
    import numpy as np
except ImportError:
    np = None
else:
    import av_sync as av


@unittest.skipIf(np is None, "引擎补丁测试需要 numpy")
class TimingTest(unittest.TestCase):
    def test_picture_tracks_elapsed_time_and_copies_reused_frame(self):
        delay = av._PictureDelay()
        src = np.zeros((2, 3, 3), dtype=np.uint8)
        for i in range(100):
            src.fill(i)
            frame = delay.push(i / 25, src)
            self.assertEqual(int(frame[0, 0, 0]), max(0, i - 8))
        # 进入下一段时不会把断流前的画面重新送出。
        src.fill(127)
        self.assertTrue(np.all(delay.push(6, src) == 127))
        self.assertEqual(delay.push(6.04, src[:1]).shape, (1, 3, 3))
        # Windows 时钟同一刻度到达的两帧也应先保留较早的一帧。
        self.assertTrue(np.all(delay.push(6.5, src) == 127))
        src.fill(42)
        self.assertTrue(np.all(delay.push(6.5, src) == 127))
        for i in range(400):
            delay.push(7 + i * .001, src)
        self.assertLessEqual(len(delay.pending), 12)

    def test_picture_handles_irregular_cadence_and_audio_keeps_sample_spacing(self):
        delay = av._PictureDelay()
        for i, t in enumerate((0., .039, .08, .16, .24, .279, .32, .36, .4)):
            frame = delay.push(t, np.full((2, 3, 3), i))
        self.assertTrue(np.all(frame == 2))
        schedule = av._Schedule(av.DIRECT_AUDIO_SEC)
        for i in range(40):
            schedule.append(i * .02 + (i % 3) * .003, np.zeros(320))
        self.assertAlmostEqual(schedule.pending[-1][0], .05 + .78)
        self.assertAlmostEqual(av.DELAY_SEC - schedule.delay + av.DIRECT_VIDEO_SEC, .72)

    def test_one_second_audio_uses_sample_clock_and_keeps_tail(self):
        s = av._Schedule()
        signal = np.arange(16003, dtype=np.int16)
        self.assertTrue(s.append(2.0, signal))
        self.assertEqual(len(s.pending), 26)
        self.assertAlmostEqual(s.pending[0][0], 2 + av.DELAY_SEC)
        self.assertAlmostEqual(s.pending[-1][0], 3 + av.DELAY_SEC)
        self.assertEqual(len(s.pending[-1][1]), 3)
        self.assertAlmostEqual(s.next_due, 2 + av.DELAY_SEC + len(signal) / 16000)
        self.assertTrue(np.array_equal(np.concatenate([x for _, x in s.pending]), signal))

    def test_marker_after_warmup_is_still_delayed(self):
        s = av._Schedule()
        block = np.zeros(320, dtype=np.int16)
        for i in range(90):
            s.append(i / 50, block)
            self.assertAlmostEqual(s.pending[i][0], i / 50 + av.DELAY_SEC)

    def test_input_stall_keeps_both_batches_in_order(self):
        for gap in (0.2, 0.3):
            s = av._Schedule()
            s.append(0.0, np.ones(3200))
            s.append(gap, np.full(3200, 2))
            output = np.concatenate([data for _, data in s.pending])
            self.assertTrue(np.array_equal(output, np.repeat([1, 2], 3200)))
            self.assertAlmostEqual(s.pending[5][0], av.DELAY_SEC + gap)
            s.clear()
            self.assertFalse(s.pending)
            self.assertIsNone(s.next_due)
            self.assertEqual(s.generation, 1)

    def test_short_idle_does_not_repeat_lip_motion_between_blinks(self):
        _, sway, rest = av._idle_clips("model_1207")
        self.assertNotIn(157, sway)
        self.assertEqual(sway[::2], sway[1::2])
        closed = [i for i, frame in enumerate(rest) if frame == 92]
        self.assertGreaterEqual(len(closed), 2)
        for a, b in zip(closed, closed[1:] + [closed[0] + len(rest)]):
            self.assertTrue(60 <= b - a <= 125)
            self.assertEqual(rest[a-3:a+4], (89, 90, 91, 92, 91, 90, 89))
            between = (rest * 2)[a + 4:b - 3]
            self.assertTrue(set(between) <= {87, 88})
            self.assertLessEqual(sum(i != j for i, j in zip(between, between[1:])), 2)

    def test_pause_silence_and_speech_are_distinct(self):
        c = av._VoiceClock()
        self.assertFalse(c.quiet(42))
        c.observe(3, np.zeros(320))
        self.assertFalse(c.quiet(3.15))
        self.assertTrue(c.quiet(3.35))
        c.observe(4, np.full(640, -0.0001))
        c.observe(4.1, np.zeros(640))
        self.assertFalse(c.quiet(4.25))
        self.assertTrue(c.quiet(4.40))


@unittest.skipIf(np is None, "引擎补丁测试需要 numpy")
class OutputTest(unittest.TestCase):
    def setUp(self):
        class Actor:
            def __init__(self, name="", frames=None, *, avatar=None):
                self.source = avatar
                self.opt = SimpleNamespace(avatar_id=name)
                self.frame_list_cycle = frames
                self.speaking = False

            def flush_talk(self):
                return "stopped"

        class Output:
            def __init__(self, parent):
                self.parent = parent
                self.samples = []
                self.delivered = threading.Event()

            def push_audio_frame(self, frame, event):
                self.samples.append(frame)
                self.delivered.set()

            def push_video_frame(self, frame):
                return frame

            def start(self):
                return "started"

            def stop(self):
                return "stopped"

        package, avatars = ModuleType("streamout"), ModuleType("avatars")
        package.virtualcam = ModuleType("streamout.virtualcam")
        package.virtualcam.VirtualCamOutput = Output
        avatars.wav2lip_avatar = ModuleType("avatars.wav2lip_avatar")
        avatars.wav2lip_avatar.LipReal = Actor
        self.enterContext(patch.dict(sys.modules, {
            "streamout": package, "streamout.virtualcam": package.virtualcam,
            "avatars": avatars, "avatars.wav2lip_avatar": avatars.wav2lip_avatar,
        }))
        self.enterContext(patch.object(av, "_log"))
        self.enterContext(patch.object(av, "DELAY_SEC", 0.05))
        av.install()
        av.install()
        self.Actor, self.Output = Actor, Output

    def output(self, avatar):
        vc = self.Output(avatar)
        def close():
            vc.stop()
            if vc._av_thread:
                vc._av_thread.join(1)
                self.assertFalse(vc._av_thread.is_alive())
        self.addCleanup(close)
        return vc

    @staticmethod
    def frames(name):
        first = np.zeros((1280, 720, 3), dtype=np.uint8)
        first[[360, 456, 520, 620], [356, 356, 368, 504]] = av._REFERENCE[name]
        # 用广播只读帧，检查输出不会修改共享素材。
        return [first] + [np.broadcast_to(np.uint8(i), first.shape) for i in range(1, 241)]

    def test_engine_forwards_avatar_keyword(self):
        source = object()
        actor = self.Actor("model_1206", self.frames("model_1206"), avatar=source)
        self.assertIs(actor.source, source)
        self.assertIsNotNone(actor._av_idle)

    def test_solid_green_in_standby_speech_and_companion_window(self):
        try:
            import cv2
        except ImportError:
            self.skipTest("测试真实色键需要引擎的 OpenCV")
        for name, base in (("model_1206", (108, 136, 103)), ("model_1207", (108, 171, 99))):
            with self.subTest(name=name):
                bg = np.full((1280, 720, 3), base, dtype=np.uint8)
                bg[::2, ::2] += 5
                bg[480:700, 290:430] = (193, 145, 120)
                bg[700:, 260:460] = (33, 28, 37)
                bg[800:802, 350:352] = (206, 213, 205)
                bg[500:510, 288:290] = (85, 92, 82)
                frames = self.frames(name)
                idle = bg.copy()
                idle[510, 350] = (163, 130, 104)
                for clip in av._idle_clips(name):
                    for index in clip:
                        frames[index] = idle
                actor = self.Actor(name, frames)
                out = self.output(actor)
                idle.setflags(write=False)
                bg.setflags(write=False)
                for mode in (None, 0, 1):
                    bus = bytearray(64) if mode is not None else None
                    if bus is not None:
                        struct.pack_into("<I", bus, 4, mode)
                    out._av_background.bus = bus
                    for speaking in (True, False):
                        actor.speaking = speaking
                        src = bg if speaking else idle
                        result = out.push_video_frame(frame=bg)
                        self.assertTrue(np.all(result[32:105] == (0, 255, 0)))
                        self.assertTrue(np.all(result[:, -22:] == (0, 255, 0)))
                        self.assertTrue(np.array_equal(result[500:1000, 310:410], src[500:1000, 310:410]))
                        self.assertTrue(92 < result[505, 289, 1] < 255)
                        self.assertFalse(np.shares_memory(result, src))
                self.assertEqual(tuple(bg[33, 33]), base)
                self.assertFalse(out._av_background.green_broken)

    def test_solid_green_bypasses_unrecognized_sources_and_preserves_composite(self):
        frame = np.full((1280, 720, 3), (103, 132, 102), np.uint8)
        actor = self.Actor("unknown")
        output = self.output(actor)
        self.assertIs(output.push_video_frame(frame), frame)
        actor = self.Actor("model_1206", self.frames("model_1206"))
        actor.speaking = True
        output = self.output(actor)
        gray = np.full_like(frame, 70)
        self.assertIs(output.push_video_frame(gray), gray)
        bus = output._av_background.bus = bytearray(64 + frame.nbytes)
        struct.pack_into("<6I", bus, 0, 12, 2, 55, 100, 100, 7)
        struct.pack_into("<Q", bus, 32, int(time.time() * 1000))
        with patch.object(av, "_solid_green") as green, patch.object(av, "_composite", return_value=gray) as mix:
            self.assertIs(output.push_video_frame(frame), gray)
            self.assertIs(mix.call_args.args[0], frame)
            green.assert_not_called()
            self.assertEqual(struct.unpack_from("<II", bus, 24), (7, 12))
            struct.pack_into("<I", bus, 4, 1)
            green.return_value = frame
            output.push_video_frame(frame)
            green.assert_called_once()
            self.assertIsNone(output._av_background.previous)

    def test_keyer_failure_preserves_output_and_only_logs_once(self):
        actor = self.Actor("model_1206", self.frames("model_1206"))
        actor.speaking = True
        out = self.output(actor)
        frame = np.zeros((1280, 720, 3), np.uint8)
        with patch.object(av, "_solid_green", side_effect=RuntimeError("unavailable")) as green:
            for _ in range(3):
                self.assertIs(out.push_video_frame(frame), frame)
            green.assert_called_once()
            self.assertTrue(out._av_background.green_broken)

    def test_rest_uses_whole_original_frames_and_nearest_pose(self):
        for name in av._REFERENCE:
            frames = self.frames(name)
            actor = self.Actor(name, frames)
            output = self.output(actor)
            for clip in av._idle_clips(name):
                steps = [abs(a - b) for a, b in zip(clip, clip[1:] + clip[:1])]
                self.assertEqual(max(steps), 1)
                if name == "model_1206" or min(clip) == 228:
                    self.assertEqual(min(steps), 1)
                actor.speaking = True
                self.assertIs(output.push_video_frame(frames[clip[0]]), frames[clip[0]])
                actor.speaking = np.bool_(False)
                for index in clip[:3]:
                    shown = output.push_video_frame(frame=frames[137])
                    self.assertTrue(np.all(shown == index))
                    shown[0, 0, 0] = 0
                    self.assertEqual(frames[index][0, 0, 0], index)
            actor.speaking = None
            self.assertIs(output.push_video_frame(frames[137]), frames[137])

    def test_zero_output_overrides_stuck_speaking_flag_but_not_a_breath(self):
        frames = self.frames("model_1206")
        actor = self.Actor("model_1206", frames)
        actor.speaking = True
        output = self.output(actor)
        clock = output._av_voice
        with patch.object(av.time, "monotonic", return_value=2.0):
            clock.observe(1.8, np.zeros(320))
            self.assertIs(output.push_video_frame(frames[137]), frames[137])
        with patch.object(av.time, "monotonic", return_value=2.3):
            self.assertIsNot(output.push_video_frame(frames[137]), frames[137])
            clock.observe(2.3, np.ones(320))
            self.assertIs(output.push_video_frame(frames[137]), frames[137])

    def test_unknown_or_retrained_avatar_is_untouched(self):
        frames = self.frames("model_1207")
        for name in ("wav2lip256_avatar1", "model_1206", "test_avatar"):
            output = self.output(self.Actor(name, frames))
            self.assertIs(output.push_video_frame(frames[137]), frames[137])
        frames[0][360, 356, 0] = 0
        self.assertIsNone(av._idle_frames(SimpleNamespace(frame_list_cycle=frames), "model_1207"))

    def test_flush_is_scoped_and_late_audio_after_stop_is_ignored(self):
        a, b = self.Actor(), self.Actor()
        first, second = self.output(a), self.output(b)
        data = np.ones(320, dtype=np.int16)
        first.push_audio_frame(data)
        second.push_audio_frame(data)
        self.assertEqual(a.flush_talk(), "stopped")
        data.fill(5)
        self.assertTrue(second.delivered.wait(1))
        self.assertTrue(np.all(second.samples[0] == 1))
        self.assertFalse(first.samples)
        first.stop()
        worker = first._av_thread
        first.push_audio_frame(data)
        self.assertIs(first._av_thread, worker)
        self.assertFalse(first._av_schedule.pending)
        self.assertEqual(first.start(), "started")
        first.push_audio_frame(data)
        self.assertTrue(first.delivered.wait(1))
        self.assertEqual(len(first.samples), 1)


@unittest.skipIf(np is None, "引擎补丁测试需要 numpy")
class DeviceTest(unittest.TestCase):
    """模拟与本机引擎相同的输出接口，不打开真实设备。"""
    def setUp(self):
        class Output:
            def __init__(self, device=None):
                self.audio_output_device = device
                self.parent = Mock()
                self._audio_queue = self._audio_thread = self._quit_event = None

            def start(self):
                self._audio_queue = queue.Queue(maxsize=1)
                self._quit_event = threading.Event()
                self._audio_thread = threading.Thread(target=self._play_audio_loop, daemon=True)
                self._audio_thread.start()

            def stop(self):
                self._quit_event.set()
                self._audio_thread.join(1)

            def push_audio_frame(self, frame, event):
                self._audio_queue.put_nowait(frame.tobytes())
                self.parent.notify(event)

            def push_video_frame(self, frame):
                return frame

            def _play_audio_loop(self):
                raise AssertionError("不应启动旧的阻塞消费线程")

        pkg, avatars = ModuleType("streamout"), ModuleType("avatars")
        pkg.virtualcam = ModuleType("streamout.virtualcam")
        pkg.virtualcam.VirtualCamOutput = Output
        avatars.wav2lip_avatar = ModuleType("avatars.wav2lip_avatar")
        self.pa = SimpleNamespace(PyAudio=Mock(), paInt16=8)
        self.enterContext(patch.dict(sys.modules, {
            "streamout": pkg, "streamout.virtualcam": pkg.virtualcam,
            "avatars": avatars, "avatars.wav2lip_avatar": avatars.wav2lip_avatar,
            "pyaudio": self.pa,
        }))
        self.log = self.enterContext(patch.object(av, "_log"))
        self.enterContext(patch.object(av, "DELAY_SEC", .01))
        av.install()
        self.log.reset_mock()
        self.Output = Output
        self.bus = bytearray(64)
        self.signal = np.full(320, 1234, dtype=np.int16)

    def output(self, device=None):
        out = self.Output(device)
        out._av_background.bus = self.bus
        out.start()
        def stop():
            out.stop()
            self.assertFalse(out._audio_thread.is_alive())
        self.addCleanup(stop)
        return out

    def test_host_error_recovers_in_same_thread_on_new_default_without_replay(self):
        failed, ready = threading.Event(), threading.Event()
        first, second = Mock(), Mock()
        first.get_default_output_device_info.return_value = {"index": 4}
        second.get_default_output_device_info.return_value = {"index": 7}
        first.open.return_value.write.side_effect = (None, OSError(-9999, "Unanticipated host error"))
        first.open.return_value.close.side_effect = OSError("设备已移除")
        first.terminate.side_effect = failed.set
        self.pa.PyAudio.side_effect = (first, second)
        out = self.output()
        out.parent.notify.side_effect = lambda _: ready.set()
        out.push_audio_frame(self.signal)
        self.assertTrue(failed.wait(1))
        self.assertTrue(out._av_voice.quiet(time.monotonic()))
        self.assertEqual(out._av_sent, 0)
        since, pid = struct.unpack_from("<QI", self.bus, 48)
        self.assertEqual(pid, os.getpid())
        self.assertGreater(since, 0)
        time.sleep(.12)
        out.push_audio_frame(self.signal + 1)
        self.assertTrue(ready.wait(1))
        self.assertTrue(out._audio_thread.is_alive())
        self.assertTrue(out._audio_queue.empty())
        self.assertIsNone(out._av_thread)
        self.assertFalse(out._av_voice.quiet(time.monotonic()))
        self.assertEqual(out._av_sent, 320)
        self.assertEqual(struct.unpack_from("<Q", self.bus, 48)[0], 0)
        first.open.assert_called_once_with(rate=16000, channels=1, format=8, output=True, output_device_index=4)
        second.open.assert_called_once_with(rate=16000, channels=1, format=8, output=True, output_device_index=7)
        self.assertEqual(first.open.return_value.write.call_args_list[0].args[0], bytes(320))
        self.assertEqual(first.open.return_value.write.call_args_list[1].args[0], self.signal.tobytes())
        self.assertEqual([c.args[0] for c in second.open.return_value.write.call_args_list if any(c.args[0])],
                         [(self.signal + 1).tobytes()])
        self.assertIn("-9999", str(self.log.call_args_list))
        self.assertIn("已恢复", str(self.log.call_args_list))
        out.stop()
        second.open.return_value.close.assert_called_once()
        second.terminate.assert_called_once()

    def test_direct_camera_buffers_non_portrait_frames_and_flush_discards_them(self):
        out = self.output()
        self.assertEqual(out._av_schedule.delay, av.DIRECT_AUDIO_SEC)
        self.assertTrue(out._av_direct)
        old = np.zeros((960, 720, 3), dtype=np.uint8)
        new = np.ones_like(old)
        out.push_video_frame(old)
        self.assertFalse(out.push_video_frame(frame=new).any())
        out._av_clear()
        self.assertTrue(out.push_video_frame(new).all())
        out.stop()
        self.assertFalse(out._av_picture.pending)

    def test_open_failure_backoff_releases_handles_and_preserves_explicit_device_zero(self):
        manager = self.pa.PyAudio.return_value
        manager.open.side_effect = OSError(-9996, "invalid output")
        writer = av._DeviceWriter(0, self.bus)
        self.addCleanup(writer.close)
        with patch.object(av.time, "monotonic", return_value=2) as now:
            for _ in range(5000):
                self.assertFalse(writer.write(self.signal, lambda: True))
            self.assertEqual(self.pa.PyAudio.call_count, 1)
            first = writer.pending_since
            for t in (2.11, 2.32, 2.73, 3.54, 5.15, 7.16):
                now.return_value = t
                self.assertFalse(writer.write(self.signal, lambda: True))
                self.assertEqual(first, writer.pending_since)
            self.assertEqual(manager.terminate.call_count, 7)
            self.assertEqual(self.log.call_count, 1)
            manager.open.side_effect = None
            now.return_value = 9.17
            self.assertTrue(writer.write(self.signal, lambda: True))
            self.assertEqual(writer.failures, 0)
            self.assertEqual(writer.pending_since, 0)
            self.assertEqual(manager.open.call_args.kwargs["output_device_index"], 0)
            manager.get_default_output_device_info.assert_not_called()

    def test_flush_while_opening_never_writes_old_audio_and_restart_is_clean(self):
        entered, release, ready = threading.Event(), threading.Event(), threading.Event()
        stream = Mock()
        def slow_open(**kw):
            entered.set()
            release.wait(2)
            return stream
        self.pa.PyAudio.return_value.open.side_effect = slow_open
        out = self.output(2)
        self.addCleanup(release.set)
        out.parent.notify.side_effect = lambda _: ready.set()
        out.push_audio_frame(self.signal)
        self.assertTrue(entered.wait(1))
        out._av_clear()
        release.set()
        out.push_audio_frame(self.signal + 2)
        self.assertTrue(ready.wait(1))
        self.assertEqual([c.args[0] for c in stream.write.call_args_list], [bytes(320), (self.signal + 2).tobytes()])
        out.stop()
        self.assertFalse(out._audio_thread.is_alive())
        self.assertFalse(out._av_schedule.pending)
        out.push_audio_frame(self.signal)
        out.start()
        ready.clear()
        self.assertTrue(out._av_voice.quiet(time.monotonic()))
        out.push_audio_frame(self.signal + 3)
        self.assertTrue(ready.wait(1))
        self.assertEqual(stream.write.call_count, 4)
        stream.write.assert_called_with((self.signal + 3).tobytes())

    def test_retry_while_paused_probes_only_silence_and_never_moves_mouth(self):
        first, second = Mock(), Mock()
        first.open.side_effect = OSError(-9999, "offline")
        self.pa.PyAudio.side_effect = (first, second)
        ready = threading.Event()
        second.open.return_value.write.side_effect = lambda data: ready.set()
        out = self.output(1)
        self.assertTrue(ready.wait(2))
        out.stop()
        second.open.return_value.write.assert_called_once_with(bytes(320))
        self.assertEqual(out._av_sent, 0)
        self.assertTrue(out._av_voice.quiet(time.monotonic()))
        out.parent.notify.assert_not_called()
        self.assertEqual(struct.unpack_from("<Q", self.bus, 48)[0], 0)

    def test_blocked_device_only_retains_recent_audio(self):
        s = av._Schedule()
        for i in range(10000):
            s.discard_late(i / 50)
            s.append(i / 50, self.signal)
        self.assertLessEqual(len(s.pending), 15)
        s.discard_late(201)
        self.assertFalse(s.pending)


class InstallerTest(unittest.TestCase):
    def test_check_apply_backup_and_idempotence(self):
        root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        tools, data, backup = root / "tools", root / "中文目录" / "data", root / "backup"
        tools.mkdir()
        (tools / "LocalEngine.exe").touch()
        entry = tools / "local_engine.py"
        bootstrap = ("def _choice(*args): pass\n" + installer.ANCHOR + "\n'--transport', 'virtualcam']\n"
                     "install_av_sync()\n")
        entry.write_bytes(bootstrap.replace("\n", "\r\n").encode())
        original = entry.read_bytes()
        target = tools / "av_sync.py"
        target.write_bytes(b"# previous")
        with redirect_stdout(io.StringIO()):
            installer.install(tools, data, backup)
            with self.assertRaisesRegex(ValueError, "不一致"):
                installer.install(tools, data, backup, check=True)
            self.assertEqual(entry.read_bytes(), original)
            self.assertFalse(backup.exists())
            saved = installer.install(tools, data, backup, apply=True)
            self.assertEqual((saved / target.name).read_bytes(), b"# previous")
            self.assertEqual((saved / entry.name).read_bytes(), original)
            self.assertEqual(target.read_bytes(), (TOOLS / "av_sync.py").read_bytes())
            self.assertIn(repr(str(data.resolve())), entry.read_text(encoding="utf-8"))
            self.assertEqual(entry.read_bytes().count(b"\r\n"), entry.read_bytes().count(b"\n"))
            self.assertIsNone(installer.install(tools, data, backup, apply=True))
            self.assertIsNone(installer.install(tools, data, backup, check=True))
            portable = ("avatar_path = ('controller', 'data', 'engine-avatar.txt')\n"
                        "voice_path = ('controller', 'data', 'engine-voice.txt')\n" + bootstrap)
            entry.write_bytes(portable.encode())
            self.assertIsNone(installer.install(tools, root / "controller/data", backup, check=True))
            self.assertEqual(entry.read_bytes(), portable.encode())
            with self.assertRaisesRegex(ValueError, "不一致"):
                installer.install(tools, data, backup, check=True)
            entry.write_bytes(b"custom launcher\n")
            with self.assertRaises(ValueError):
                installer.install(tools, data, backup, apply=True)
            self.assertEqual(entry.read_bytes(), b"custom launcher\n")


if __name__ == "__main__":
    unittest.main()
