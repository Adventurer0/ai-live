"""独立临时库与假进程，覆盖桌面工作台的进程归属、关闭清理与登录。"""
from contextlib import contextmanager
import gc
import io
from http.client import HTTPConnection
import os
from pathlib import Path
import socket
import sys
import tempfile
import threading
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from ctl import avatars, desktop, store, web
from ctl.headless import HeadlessStage
from ctl.playout import Playout


@contextmanager
def pipe_pair():
    rd, wr = os.pipe()
    with os.fdopen(rd, "r") as source, os.fdopen(wr, "w") as sink:
        yield source, sink


class ProcessTest(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.exe = self.root / "tools" / "LocalEngine.exe"
        self.exe.parent.mkdir()
        self.exe.touch()
        self.host = desktop.ManagedEngine(self.exe, self.root / "logs")

    def test_static_portrait_is_for_the_verified_asset_only(self):
        import hashlib
        folder = self.root / "avatars" / "model_1206" / "full_imgs"
        folder.mkdir(parents=True)
        first = folder / "00000000.png"
        pose = folder / "00000169.png"
        first.write_bytes(b"first")
        pose.write_bytes(b"verified")
        signature = hashlib.sha256(pose.read_bytes()).hexdigest()
        with patch.object(avatars, "AVATAR_ROOT", self.root / "avatars"), \
                patch.dict(avatars._PORTRAITS, {"model_1206":(pose.name, signature)}):
            self.assertEqual(avatars.thumb_path("model_1206"), pose)
            pose.write_bytes(b"replacement")
            self.assertEqual(avatars.thumb_path("model_1206"), first)
            pose.unlink()
            self.assertEqual(avatars.thumb_path("model_1206"), first)

    def test_listener_and_missing_executable_are_not_taken_over(self):
        with socket.socket() as sock:
            sock.bind(("127.0.0.1", 0))
            sock.listen()
            self.assertTrue(desktop.port_busy(sock.getsockname()[1]))
        with patch.object(desktop, "port_busy", return_value=True), patch.object(desktop.subprocess, "Popen") as create:
            with self.assertRaisesRegex(RuntimeError, "8010"):
                self.host.start()
            create.assert_not_called()
            self.assertIsNone(self.host.process)
        self.exe.unlink()
        with patch.object(desktop, "port_busy", return_value=False):
            with self.assertRaisesRegex(RuntimeError, "未找到"):
                self.host.start()

    def test_scope_only_stops_its_child_on_exception(self):
        with patch.object(desktop, "port_busy", return_value=False), patch.object(desktop.subprocess, "Popen") as create:
            child = create.return_value
            child.poll.return_value = None
            with self.assertRaisesRegex(ValueError, "controller"):
                with desktop._owned_engine(self.host):
                    self.assertTrue(self.host.status()["running"])
                    with self.assertRaisesRegex(RuntimeError, "已在运行"):
                        self.host.start()
                    raise ValueError("controller")
            create.assert_called_once()
            self.assertEqual(create.call_args.args[0], [str(self.exe), "2"])
            self.assertTrue(create.call_args.kwargs["env"]["NO_PROXY"].startswith("127.0.0.1,localhost,"))
            self.assertIsNot(create.call_args.kwargs["env"], os.environ)
            child.terminate.assert_called_once_with()
            child.kill.assert_not_called()
            self.assertFalse(self.host.status()["running"])
            self.assertEqual(self.host.restart()[0], 409)
            with self.assertRaisesRegex(RuntimeError, "正在退出"):
                self.host.start()

    def test_dead_child_never_terminates_another_listener(self):
        child = Mock()
        child.poll.return_value = 1
        self.host.process = child
        self.host.stop()
        child.terminate.assert_not_called()
        child.kill.assert_not_called()
        self.assertFalse(self.host.status()["running"])

    def test_controller_bind_failure_precedes_engine_launch(self):
        with patch.object(web, "ENGINE_BASE", "http://127.0.0.1:8010"), \
                patch.object(desktop, "DesktopServer", side_effect=OSError()), \
                patch.object(desktop.ManagedEngine, "start") as start:
            with self.assertRaisesRegex(RuntimeError, "8030"):
                desktop.run(io.StringIO(), io.StringIO())
            start.assert_not_called()

    def test_existing_controller_keeps_its_listener(self):
        with desktop.DesktopServer(("127.0.0.1", 0), web.Handler) as owner:
            with self.assertRaises(OSError):
                with desktop.DesktopServer(owner.server_address, web.Handler):
                    self.fail("不应接管已经监听的控制器")
            self.assertTrue(desktop.port_busy(owner.server_port))

    def test_desktop_rejects_remote_engine(self):
        with patch.object(web, "ENGINE_BASE", "http://example.invalid:8010"), \
                patch.object(desktop, "DesktopServer") as server:
            with self.assertRaisesRegex(RuntimeError, "本机"):
                desktop.run(io.StringIO(), io.StringIO())
            server.assert_not_called()

    def test_session_only_on_private_channel_and_parent_lifetime(self):
        for signal in ("EXIT\n", ""):
            with self.subTest(signal=signal), patch.dict(web.SESSIONS, {}, clear=True), \
                    desktop.DesktopServer(("127.0.0.1", 0), web.Handler) as server, \
                    pipe_pair() as control:
                server.control, sender = control
                server.desktop = self.host
                self.host.closing.clear()
                server.channel = io.StringIO()
                ready = threading.Event()
                server.channel.flush = ready.set
                work = threading.Thread(target=server.serve_forever, args=(.02,), daemon=True)
                work.start()
                try:
                    self.assertTrue(ready.wait(2))
                    prefix, sid = server.channel.getvalue().strip().split()
                    self.assertEqual(prefix, "READY")
                    self.assertNotEqual(sid, web.OPERATOR_PASSWORD)
                    self.assertTrue(web._session_valid(sid))
                    for cookie, status in (("", 401), ("ctl_session=" + sid, 200)):
                        http = HTTPConnection(*server.server_address[:2], timeout=2)
                        try:
                            http.request("GET", "/v1/config", headers={"Cookie": cookie})
                            response = http.getresponse()
                            self.assertEqual(response.status, status)
                            self.assertNotIn(sid.encode(), response.read())
                        finally:
                            http.close()
                finally:
                    sender.write(signal)
                    sender.close()
                    work.join(2)
                self.assertTrue(self.host.closing.is_set())
                self.assertFalse(work.is_alive())


class DesktopStateTest(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.addCleanup(gc.collect)
        root = Path(temp.name)
        db = patch.multiple(store, DB_PATH=root / "test.db", DATA=root, LEGACY_DB=root / "absent",
                            CATALOG_SEED=ROOT / "state" / "catalog.json")
        db.start()
        self.addCleanup(db.stop)
        store.init()
        self.engine = Mock()

    def test_exit_cancels_old_queue_and_preserves_holds(self):
        p = Playout(self.engine)
        entry = store.utterance_add("answer", "本机临时测试")
        before = store.set_run_state(estop=True, hold=True, reason="operator")
        p.loop = True
        store.loop_flag(True)
        p.finish_session()
        after = store.run_state()
        self.assertTrue(after["safe_hold"] and after["estop"])
        self.assertEqual(after["hold_reason"], "operator")
        self.assertGreater(after["run_epoch"], before["run_epoch"])
        self.assertFalse(p.loop or store.loop_flag())
        self.assertTrue(p.paused)
        self.assertEqual(store.get_utterance(entry["id"])["reason"], "session_closed")
        self.assertEqual(store.queue_snapshot(), [])
        self.engine.interrupt.assert_not_called()

    def test_release_cannot_take_over_browser_lease(self):
        stage = HeadlessStage(self.engine)
        self.engine.session_info.return_value = [{"transport": "virtualcam", "sessionid": "0"}]
        stage._tick()
        stage.release_own()
        self.assertEqual(store.stage_get()["state"], "stopped")
        stage._tick()
        store.stage_set(sessionid="other", epoch=13, state="live", lease_id="other-lease")
        stage.release_own()
        self.assertEqual(store.stage_get()["lease_id"], "other-lease")

    def test_changed_session_stays_registered_even_before_lease_renewal(self):
        stage = HeadlessStage(self.engine)
        self.engine.session_info.return_value = [{"transport": "virtualcam", "sessionid": "0"}]
        stage._tick()
        old = store.stage_get()["lease_id"]
        store.stage_set(sessionid="browser", epoch=14, state="live", lease_id=old)
        stage.release_own()
        self.assertEqual(store.stage_get()["sessionid"], "browser")

    def test_managed_start_does_not_enable_receiver_or_replay(self):
        store.loop_flag(True)
        server = SimpleNamespace(server_address=("127.0.0.1", 0), desktop=Mock(), managed=True,
                                 serve_forever=Mock())
        with patch.object(web, "STATE", None), patch.object(store, "config", return_value={"danmaku":{"enabled":True}}), \
                patch.object(web.danmaku.RECEIVER, "start") as start, patch.object(web.danmaku.RECEIVER, "stop"), \
                patch.object(web.collector.FEED, "stop"), patch.object(Playout, "start"), \
                patch.object(HeadlessStage, "start"):
            web._run_controller(server)
            server.serve_forever.assert_called_once()
            start.assert_not_called()
            self.assertIs(web.STATE.desktop, server.desktop)
            self.assertFalse(store.loop_flag())
            self.assertFalse(web.STATE.playout.loop)
            self.assertFalse(store.run_state()["estop"])

    def test_status_exposes_only_opaque_scope(self):
        with patch.object(web, "STATE", SimpleNamespace(desktop=Mock())), \
                patch.object(web.dashboard, "snapshot", side_effect=lambda *args: {}):
            web.STATE.desktop.status.return_value = {"running":True, "uptime":10, "restarting":False}
            data = web._dashboard()[1]
            self.assertEqual(data["desktop"]["uptime"], 10)
            self.assertRegex(data["draft_scope"], "^[0-9a-f]{32}$")
            self.assertEqual(data["draft_scope"], web._dashboard()[1]["draft_scope"])
            with patch.object(store, "DB_PATH", store.DB_PATH.with_name("other.db")):
                self.assertNotEqual(data["draft_scope"], web._dashboard()[1]["draft_scope"])


if __name__ == "__main__":
    unittest.main()
