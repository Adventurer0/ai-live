"""虚拟摄像头舞台租约测试。使用独立的临时库和可控的引擎会话。"""
import gc
import sys
import tempfile
import unittest
from datetime import timedelta
from pathlib import Path
from unittest.mock import Mock, patch

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from ctl import store
from ctl.engine import EngineError
from ctl.headless import HeadlessStage
from ctl.playout import LEASE_MAX_AGE


class HeadlessStageTest(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        # sqlite3 的只读连接有循环引用，Windows 上删除临时库前先回收。
        self.addCleanup(gc.collect)
        tmp = Path(directory.name)
        db = patch.multiple(store, DB_PATH=tmp / "stage.db", DATA=tmp,
                            CATALOG_SEED=ROOT / "state" / "catalog.json", LEGACY_DB=tmp / "absent.db")
        db.start()
        self.addCleanup(db.stop)
        store.init()
        self.engine = Mock()
        self.engine.session_info.return_value = [{"transport": "virtualcam", "sessionid": "0"}]
        self.stage = HeadlessStage(self.engine)

    def test_numeric_zero_registers_and_renews_without_changing_epoch(self):
        self.engine.session_info.return_value[0]["sessionid"] = 0
        self.stage._tick()
        before = store.stage_get()
        self.assertEqual(before["sessionid"], "0")
        self.assertTrue(before["lease_id"])
        with patch.object(store, "now", return_value=store.now() + timedelta(seconds=10)):
            self.stage._tick()
        after = store.stage_get()
        self.assertEqual(after["session_epoch"], before["session_epoch"])
        self.assertEqual(after["lease_id"], before["lease_id"])
        self.assertGreater(after["updated_at"], before["updated_at"])

    def test_transient_engine_error_neither_renews_nor_releases(self):
        self.stage._tick()
        before = store.stage_get()
        self.engine.session_info.side_effect = EngineError("timeout")
        with patch.object(store, "now", return_value=store.now() + timedelta(seconds=LEASE_MAX_AGE + 1)):
            self.stage._tick()
            self.assertEqual(store.stage_get(), before)
            self.assertTrue(self.stage.status()["leased"])
            self.assertGreater(store.stage_age_seconds(), LEASE_MAX_AGE)
            self.engine.session_info.side_effect = None
            self.stage._tick()
            self.assertLess(store.stage_age_seconds(), 1)
            self.assertEqual(store.stage_get()["lease_id"], before["lease_id"])

    def test_confirmed_disappearance_releases_own_lease_and_reregisters(self):
        self.stage._tick()
        before = store.stage_get()
        self.engine.session_info.return_value = []
        self.stage._tick()
        self.assertIsNone(store.stage_get()["sessionid"])
        self.assertFalse(self.stage.status()["leased"])
        self.engine.session_info.return_value = [{"transport": "virtualcam", "sessionid": "0"}]
        self.stage._tick()
        after = store.stage_get()
        self.assertNotEqual(after["lease_id"], before["lease_id"])
        self.assertEqual(after["session_epoch"], before["session_epoch"] + 1)

    def test_cannot_release_other_lease_for_same_session(self):
        self.stage._tick()
        store.stage_lease_new(22)
        browser = store.stage_get()
        self.engine.session_info.return_value = [{"transport": "webrtc", "sessionid": "0"}]
        self.stage._tick()
        self.assertEqual(store.stage_get(), browser)
        self.assertFalse(self.stage.status()["leased"])

    def test_cannot_overwrite_replaced_lease_even_on_later_ticks(self):
        self.stage._tick()
        store.stage_lease_new(22)
        browser = store.stage_get()
        for _ in range(3):
            self.stage._tick()
        self.assertEqual(store.stage_get(), browser)
        self.assertFalse(self.stage.status()["leased"])
        store.stage_release(browser["lease_id"])
        self.stage._tick()
        self.assertTrue(self.stage.status()["leased"])

    def test_restart_reclaims_expired_lease_for_confirmed_virtualcam(self):
        store.stage_set(sessionid="0", lease_id="previous", state="live", epoch=5)
        self.stage._tick()
        self.assertEqual(store.stage_get()["lease_id"], "previous")
        with patch.object(store, "now", return_value=store.now() + timedelta(seconds=LEASE_MAX_AGE + 1)):
            self.stage._tick()
        after = store.stage_get()
        self.assertNotEqual(after["lease_id"], "previous")
        self.assertEqual(after["session_epoch"], 6)

    def test_distinct_browser_stage_wins(self):
        self.stage._tick()
        browser = store.stage_set(sessionid="123", state="live", epoch=7)
        self.engine.session_info.return_value = []
        self.stage._tick()
        self.assertEqual(store.stage_get(), browser)
        self.engine.session_info.return_value = [{"transport": "virtualcam", "sessionid": "0"}]
        browser = store.stage_set(sessionid="123", lease_id="browser", state="live", epoch=7)
        self.stage._tick()
        self.assertEqual(store.stage_get(), browser)
        self.assertFalse(self.stage.status()["leased"])
