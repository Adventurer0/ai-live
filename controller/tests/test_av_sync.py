"""虚拟摄像头与音频调度回归，不接触实际设备或引擎。"""
from contextlib import redirect_stdout
import io
from pathlib import Path
import sys
import tempfile
import threading
from types import ModuleType, SimpleNamespace
import unittest
from unittest.mock import patch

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
