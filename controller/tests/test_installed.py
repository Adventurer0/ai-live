"""安装版入口只在临时目录下初始化，不启动工作台、引擎或网络服务。"""
from copy import deepcopy
import os
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from ctl import installed, store


class InstalledDefaultsTest(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory())) / "DigiLive 试装"
        self.root.mkdir()
        self.data = self.root / "controller/data"
        self.avatars = self.root / "runtime/livetalking-v2.0.1/data/avatars"
        self.marker = self.root / "DigiLive.install"
        self.enterContext(patch.dict(os.environ, CTL_TOKEN="old-session", CTL_DB="other.db",
                                     DIGILIVE_PYTHON="wrong", DIGILIVE_NODE="wrong"))
        self.enterContext(patch.multiple(installed, ROOT=self.root, AVATARS=self.avatars))
        self.enterContext(patch.multiple(store, DEFAULT_CONFIG=deepcopy(store.DEFAULT_CONFIG),
                                         DATA=self.data, DB_PATH=self.data / "controller.db"))

    def test_no_install_marker_cannot_write_to_source_tree(self):
        with self.assertRaises(RuntimeError):
            installed.configure()
        self.assertFalse(self.data.exists())

    def test_clean_session_is_local_and_does_not_start_llm_or_camera_feed(self):
        self.marker.touch()
        installed.configure()
        self.assertNotIn("CTL_TOKEN", os.environ)
        self.assertNotIn("CTL_DB", os.environ)
        self.assertEqual(Path(os.environ["CTL_LEGACY_DB"]), self.data)
        self.assertEqual(Path(os.environ["CTL_ENGINE_EXE"]), self.root / "tools/LocalEngine.exe")
        self.assertEqual(Path(os.environ["DIGILIVE_NODE"]), self.root / "build/local-runtime/node/node.exe")
        self.assertEqual(Path(os.environ["DIGILIVE_FFMPEG"]), self.root / "controller/tools/ffmpeg.exe")
        self.assertEqual((self.data / "engine-avatar.txt").read_text(), "model_1206")
        self.assertFalse(store.DEFAULT_CONFIG["llm"]["enabled"])
        self.assertFalse(store.DEFAULT_CONFIG["interaction"]["auto_start"])
        self.assertFalse(store.DEFAULT_CONFIG["llm"]["api_key"])

    def test_repair_preserves_selection_and_can_restore_a_missing_selection_file(self):
        self.marker.touch()
        self.data.mkdir(parents=True)
        choice = self.data / "engine-avatar.txt"
        choice.write_text("model_1207", encoding="utf-8")
        installed.configure()
        self.assertEqual(store.DEFAULT_CONFIG["avatar_id"], "model_1207")
        self.assertEqual(choice.read_text(), "model_1207")
        choice.unlink()
        (self.avatars / "model_1207").mkdir(parents=True)
        (self.avatars / "model_1207/coords.pkl").touch()
        store.DB_PATH.touch()
        with patch.object(store, "q1", return_value=True), patch.object(store, "config", return_value={"avatar_id":"model_1207"}):
            installed.configure()
        self.assertEqual(choice.read_text(), "model_1207")
