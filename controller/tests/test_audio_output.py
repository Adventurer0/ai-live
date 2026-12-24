"""独立工作台音频、引擎隔离与启动检查。使用静音 WAV 和模拟播放器。"""
from copy import deepcopy
import io
import os
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import Mock, patch
import wave

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from ctl import audio_output, dashboard, headless, installed, scenery, store
from ctl.engine import EngineError


def silence():
    out = io.BytesIO()
    with wave.open(out, "wb") as w:
        w.setparams((1, 2, 16000, 0, "NONE", ""))
        w.writeframes(bytes(6400))
    return out.getvalue()


class AudioOutputTest(unittest.TestCase):
    def setUp(self):
        self.player = Mock()
        self.player.speaking.return_value = False
        self.local = audio_output.LocalOutput("audio", self.player)
        self.local.start()
        self.sid = self.local.sid

    def test_new_session_is_local_only(self):
        self.assertTrue(self.local.ping())
        self.assertEqual(self.local.sessions(), [self.sid])
        self.assertEqual(headless.HeadlessStage(self.local)._virtualcam_session(), self.sid)
        self.assertEqual(dashboard.EngineProbe(self.local)._query(self.sid), (True, False, "audio"))
        self.assertEqual(self.local.status()["output"], "audio")
        self.assertEqual(self.local.restart()[0], 409)
        with self.assertRaises(EngineError):
            self.local.offer("sdp")
        with self.assertRaises(EngineError):
            self.local.human(self.sid, "测试")

    def test_play_stop_close_and_identity(self):
        wav = silence()
        with self.assertRaises(EngineError):
            self.local.speak_audio("other", wav)
        self.player.play.assert_not_called()
        self.local.speak_audio(self.sid, wav)
        self.player.play.assert_called_once_with(wav)
        self.player.speaking.return_value = True
        self.assertTrue(self.local.speaking(self.sid))
        with self.assertRaises(EngineError):
            self.local.interrupt("other")
        self.player.stop.assert_not_called()
        self.local.interrupt(self.sid)
        self.player.stop.assert_called_once()
        self.local.stop()
        self.assertFalse(self.local.ping())
        self.assertEqual(self.local.session_info(), [])
        with self.assertRaises(EngineError):
            self.local.speak_audio(self.sid, wav)

    def test_external_mode_never_runs_another_program(self):
        remote = audio_output.LocalOutput("external")
        remote.start()
        self.assertEqual(remote.status()["output"], "external")
        self.assertFalse(remote.status()["running"])
        self.assertEqual(remote.sessions(), [])
        self.assertEqual(remote.restart()[0], 409)
        remote.stop()

    def test_bad_wave_never_opens_device(self):
        obj = object.__new__(audio_output.WaveOutput)
        for b in (b"bad", silence()[:-300]):
            with self.assertRaises(EngineError):
                obj.play(b)

    def test_only_the_builtin_player_can_register_audio(self):
        engine = Mock()
        engine.session_info.return_value = [{"transport":"audio", "sessionid":"elsewhere"}]
        self.assertEqual(headless.HeadlessStage(engine)._virtualcam_session(), "")

    def test_no_composition_without_managed_engine(self):
        for value in ("audio", "external"):
            with patch.dict(os.environ, DIGILIVE_WORKBENCH_OUTPUT=value):
                with self.assertRaisesRegex(ValueError, "单独背景窗口"):
                    scenery.validate_video({"mode":"mix"})

    def test_default_output_cannot_inherit_other_configuration(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "DigiLive.install").touch()
            (root / "DigiLive.standard").touch()
            for arg in (False, True):
                with patch.object(installed, "ROOT", root), patch.object(installed, "AVATARS", root / "none"), \
                        patch.dict(os.environ, CTL_ENGINE="other", DIGILIVE_WORKBENCH_OUTPUT="external"), \
                        patch.object(store, "DEFAULT_CONFIG", deepcopy(store.DEFAULT_CONFIG)):
                    installed.configure(external=arg)
                    self.assertNotIn("CTL_ENGINE", os.environ)
                    self.assertEqual(os.environ["DIGILIVE_WORKBENCH_OUTPUT"], "external" if arg else "audio")
                    self.assertEqual(store.DEFAULT_CONFIG["avatar_id"], "")
                    self.assertFalse((root / "controller/data/engine-avatar.txt").exists())
                    self.assertEqual(store.DEFAULT_CONFIG["interaction"]["scope"], "product")
                    self.assertFalse(store.DEFAULT_CONFIG["interaction"]["auto_start"])
                    self.assertTrue((root / "controller/data/DigiLive.standard-profile").is_file())
                    self.assertFalse((root / "controller/data/DigiLive.profile").exists())
