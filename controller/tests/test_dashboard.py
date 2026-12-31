"""离线验证控制台只读快照、引擎探测和旧舞台对账。"""
import json
import os
import sys
import tempfile
import threading
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, patch

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from ctl.engine import EngineError  # noqa: E402


class DashboardTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        # 独立运行时也不读写实际口令。
        with patch.dict(os.environ, CTL_TOKEN="dashboard-test"):
            from ctl import dashboard, store, web
        cls.web, cls.store, cls.dashboard = web, store, dashboard

    def setUp(self):
        tmp = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.enterContext(patch.object(self.store, "DB_PATH", tmp / "test.db"))
        self.enterContext(patch.object(self.store, "LEGACY_DB", tmp / "unused.db"))
        self.store.init()
        self.engine = Mock(base="http://127.0.0.1:8010")
        self.engine.session_info.return_value = [{"sessionid": 0, "transport": "virtualcam", "speaking": True}]
        self.probe = self.dashboard.EngineProbe(self.engine)
        self.runtime = SimpleNamespace(engine=self.engine, dashboard_probe=self.probe,
                                       playout=SimpleNamespace(snapshot=lambda: {"loop": False},
                                                               script_position=lambda sku, cursor: None))
        self.enterContext(patch.object(self.web, "STATE", self.runtime))
        self.enterContext(patch.object(self.web, "OPERATOR_PASSWORD", "dashboard-test"))
        self.addCleanup(self.wait_probe)
        self.store.stage_set(sessionid="0", epoch=1, state="live", lease_id="private-lease")

    def wait_probe(self):
        if self.probe._worker:
            self.probe._worker.join(timeout=2)
            self.assertFalse(self.probe._worker.is_alive())

    def get_dashboard(self, logged_in=True):
        handler = object.__new__(self.web.Handler)
        handler.path = "/v1/dashboard"
        handler.headers = {"X-Operator": "dashboard-test"} if logged_in else {}
        handler._send = Mock()
        handler.do_GET()
        handler._send.assert_called_once()
        return handler._send.call_args.args

    def test_auth_and_one_connection_for_entire_dashboard(self):
        self.assertEqual(self.get_dashboard(False)[0], 401)
        self.assertIsNone(self.probe._worker)
        self.store.set_room_card(self.web.ROOM, "A09", "mock-A09", 2, "confirmed", "mock")
        self.store.utterance_add("answer", "回答")
        self.store.inbox_insert("manual", self.web.ROOM, "evt", "问题")
        self.store.config_update({"llm": {"api_key": "hidden-key", "system_prompt": "hidden-prompt"},
                             "break_in": {"enabled": True, "soft": False}})
        with patch.object(self.store, "connect", wraps=self.store.connect) as connect, \
                patch.object(self.web.avatars, "list_avatars", side_effect=AssertionError("不应扫描形象")):
            code, data = self.get_dashboard()
            self.assertEqual(connect.call_count, 1)
        self.assertEqual(code, 200, data)
        self.assertEqual(set(data), {"state", "health", "inbox", "caps", "dm", "draft_scope"})
        self.assertRegex(data["draft_scope"], "^[0-9a-f]{32}$")
        self.assertEqual(data["caps"], self.web._caps()[1])
        self.assertEqual(data["inbox"], self.web._inbox()[1])
        state = data["state"]
        self.assertEqual(state["stats"], self.store.stats())
        self.assertEqual(state["queue"], self.store.queue_snapshot())
        self.assertEqual(set(state["config"]), {"voice_id", "avatar_id", "break_in", "interaction"})
        self.assertFalse(state["config"]["break_in"]["soft"])
        self.assertTrue(state["stage"]["leased"])
        for secret in ("private-lease", "hidden-key", "hidden-prompt"):
            self.assertNotIn(secret, json.dumps(data))

    def test_consistent_snapshot_during_card_change(self):
        self.store.set_room_card(self.web.ROOM, "A09", "mock-A09", 1, "confirmed", "mock")
        original = self.store.room_card

        def change_then_read(room):
            self.store.tx(lambda conn: conn.execute("UPDATE room_card SET sku='A11' WHERE room_id=?", (room,)))
            return original(room)

        with patch.object(self.store, "room_card", change_then_read):
            code, data = self.get_dashboard()
        self.assertEqual(code, 200, data)
        self.assertEqual(data["state"]["card"]["sku"], "A09")
        self.assertEqual(data["caps"]["sku"], "A09")
        self.assertEqual(self.store.room_card(self.web.ROOM)["sku"], "A11")

    def test_slow_probe_does_not_block_or_duplicate(self):
        entered, release = threading.Event(), threading.Event()

        def slow():
            entered.set()
            release.wait(2)
            return [{"sessionid": 0, "transport": "virtualcam", "speaking": True}]

        self.engine.session_info.side_effect = slow
        try:
            code, data = self.get_dashboard()
            self.assertEqual(code, 200, data)
            self.assertIsNone(data["health"]["engine_reachable"])
            self.assertTrue(entered.wait(1))
            for _ in range(3):
                self.assertIsNone(self.get_dashboard()[1]["health"]["age_seconds"])
            self.engine.session_info.assert_called_once()
        finally:
            release.set()
        self.wait_probe()
        health = self.get_dashboard()[1]["health"]
        self.assertTrue(health["engine_reachable"])
        self.assertTrue(health["engine_speaking"])
        self.assertEqual(health["transport"], "virtualcam")
        self.engine.speaking.assert_not_called()
        self.engine.ping.assert_not_called()

    def test_change_epoch_and_stale_probe_hide_old_speaking_state(self):
        clock = Mock()
        clock.monotonic.return_value = 10
        with patch.object(self.dashboard, "time", clock):
            stage = self.store.stage_get()
            self.probe.status(stage)
            self.wait_probe()
            self.assertTrue(self.probe.status(stage)["engine_speaking"])
            self.assertIsNone(self.probe.status(dict(stage, session_epoch=2))["engine_speaking"])
            self.wait_probe()
            clock.monotonic.return_value = 20
            health = self.probe.status(dict(stage, session_epoch=2))
            self.assertEqual(health["age_seconds"], 10)
            self.assertIsNone(health["engine_reachable"])
            self.assertIsNone(health["engine_speaking"])
            self.wait_probe()

    def test_virtualcam_before_stage_registration(self):
        self.store.stage_set(clear_session=True, state="stopped")
        self.get_dashboard()
        self.wait_probe()
        _, data = self.get_dashboard()
        self.assertEqual(data["health"]["transport"], "virtualcam")
        self.assertIsNone(data["health"]["engine_speaking"])
        self.assertFalse(data["state"]["stage"]["leased"])

    def test_late_playout_probe_preserves_replacement_session(self):
        from ctl.playout import Playout

        def replace_during_query():
            self.store.stage_set(sessionid="1", epoch=2, state="live", lease_id="next")
            return ["1"]

        self.store.set_room_card(self.web.ROOM, "A09", "mock-A09", 2, "confirmed", "mock")
        self.engine.sessions.side_effect = replace_during_query
        playout = Playout(self.engine, room_id=self.web.ROOM)
        row = self.store.utterance_add("answer", "回答")
        playout._play(self.store.claim_utterance())
        self.assertEqual(self.store.get_utterance(row["id"])["reason"], "stage_gone")
        self.assertEqual(self.store.stage_get()["lease_id"], "next")
        self.engine.human.assert_not_called()

    def test_engine_error_does_not_release_stage(self):
        self.engine.session_info.side_effect = EngineError("超时")
        self.engine.ping.side_effect = EngineError("不可达")
        before = self.store.stage_get()
        self.get_dashboard()
        self.wait_probe()
        _, data = self.get_dashboard()
        self.assertFalse(data["health"]["engine_reachable"])
        self.assertIsNone(data["health"]["engine_speaking"])
        self.assertEqual(self.store.stage_get(), before)

    def test_slow_old_reconciliation_cannot_release_new_stage(self):
        def replace_during_query():
            self.store.stage_set(sessionid="0", epoch=2, state="live", lease_id="new-lease")
            return []

        self.engine.sessions.side_effect = replace_during_query
        self.assertEqual(self.web._reconcile_stage()["lease_id"], "new-lease")
        self.assertEqual(self.store.stage_get()["session_epoch"], 2)
        self.engine.sessions.side_effect = None
        self.engine.sessions.return_value = []
        self.assertIsNone(self.web._reconcile_stage()["sessionid"])

    def test_old_health_cannot_release_replaced_lease(self):
        def gone(sid):
            self.store.stage_lease_new(2)
            raise EngineError("session not found")

        self.engine.sessions.return_value = ["0"]
        self.engine.speaking.side_effect = gone
        _, health = self.web._health()
        self.assertNotIn("session_cleared", health)
        self.assertEqual(self.store.stage_get()["session_epoch"], 2)
        self.assertEqual(self.store.stage_get()["sessionid"], "0")


if __name__ == "__main__":
    unittest.main()
