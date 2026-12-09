"""软插播与多问题排队：不打断当前句、答完续播、多个观众提问不丢不撞。

与 test_controller.py 的集成测试不同，这里直接驱动 Playout，用可控的假引擎把
“当前这句什么时候说完”变成确定事件，从而精确断言“回答等当前句播完才开口”。
"""
import os
import sys
import tempfile
import threading
import time
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

# 必须在导入 ctl.store 之前把库指到临时目录，否则会污染真实运行库。
_TMP = tempfile.mkdtemp(prefix="ailive-test-")
_SAVED_ENV = {k: os.environ.get(k) for k in ("CTL_DB", "CTL_DATA", "CTL_CATALOG")}
os.environ["CTL_DB"] = str(Path(_TMP) / "t.db")
os.environ["CTL_DATA"] = _TMP
os.environ["CTL_CATALOG"] = str(ROOT / "state" / "catalog.json")

from ctl import playout, store  # noqa: E402

# store 在导入时就把 DB_PATH 绑定了，之后还原环境变量即可；
# 否则同进程跑其他测试文件时会读到这里的临时库。
for _k, _v in _SAVED_ENV.items():
    if _v is None:
        os.environ.pop(_k, None)
    else:
        os.environ[_k] = _v

SKU = "A09"


class ScriptedEngine:
    """可控引擎：每次提交的文本占用固定时长，可观察提交顺序与打断次数。"""

    def __init__(self):
        self.lock = threading.Lock()
        self.calls = []          # 提交顺序
        self.until = 0.0         # 说到什么时候
        self.interrupts = 0

    def sessions(self):
        return [9001]

    def speaking(self, sid):
        with self.lock:
            return time.time() < self.until

    def human(self, sid, text, voice=None, interrupt=False):
        with self.lock:
            self.calls.append(text)
            self.until = time.time() + 1.2   # 每句 1.2 秒，够轮询看到“正在说”
        return {"code": 0}

    def speak_audio(self, sid, data, timeout=60):
        with self.lock:
            self.calls.append(f"<audio {len(data)}>")
            self.until = time.time() + 1.2
        return {"code": 0}

    def interrupt(self, sid):
        with self.lock:
            self.interrupts += 1
            self.until = 0.0
        return {"code": 0}

    def ping(self):
        return True


class BreakInPlayoutTest(unittest.TestCase):
    """全模块共用一个临时库，每个用例开始前清空待播与审计，互不影响。"""

    @classmethod
    def setUpClass(cls):
        store.init()

    def setUp(self):
        with store.LOCK:
            conn = store.connect()
            try:
                conn.execute("DELETE FROM utterance")
                conn.execute("DELETE FROM audit")
            finally:
                conn.close()
        store.stage_set(clear_session=True, state="stopped")
        store.set_room_card("rehearsal", SKU, f"mock-{SKU}", 1, "confirmed", "mock")
        store.set_scripts([{"sku": SKU, "text": "这是一段讲解话术。"}])
        store.config_update({"break_in": {"enabled": True, "soft": True}})
        self.engine = ScriptedEngine()

    def _playout(self):
        return playout.Playout(self.engine, room_id="rehearsal")

    def _live(self):
        """舞台置 live 并持有租约，让 gate() 有放行的前提。"""
        store.stage_set(sessionid="9001", state="live", avatar="wav2lip256_avatar1",
                        lease_id="lease-test", epoch=1)

    # ---------- 软插播 ----------
    def test_soft_break_does_not_interrupt(self):
        """软插播不打断引擎，也不清掉当前句。"""
        p = self._playout()
        self._live()
        p.current = {"id": "utt-script", "text": "讲解", "kind": "script"}
        with self.engine.lock:
            self.engine.until = time.time() + 1.6

        p.break_in_for_answer(soft=True)

        self.assertEqual(self.engine.interrupts, 0, "软插播不应调用 interrupt")
        self.assertIsNotNone(p.current, "软插播不应清掉正在播的 current")

    def test_soft_break_waits_for_sentence_end(self):
        """等当前句自然结束：_wait_idle 用回答专用长上限时能等到。"""
        p = self._playout()
        self._live()
        with self.engine.lock:
            self.engine.until = time.time() + 1.6
        started = time.time()
        ok = p._wait_idle("9001", max_wait=playout.ANSWER_WAIT_MAX)
        self.assertTrue(ok, "软插播应等到当前句自然结束")
        self.assertGreater(time.time() - started, 0.9, "必须真的等到引擎安静")

    def test_short_cap_misses_long_sentence(self):
        """反证：老的 10 秒上限之外的长句会被判超时——这就是必须加长的原因。"""
        p = self._playout()
        self._live()
        with self.engine.lock:
            self.engine.until = time.time() + 1.6
        self.assertFalse(p._wait_idle("9001", max_wait=0.5),
                         "短上限应等不到，说明分级上限是必要的")
        self.assertGreaterEqual(playout.ANSWER_WAIT_MAX, 180.0)

    def test_soft_break_keeps_script_cursor(self):
        """软插播必须保留 _auto_pending，否则当前句播完游标不推进，续播卡住。"""
        p = self._playout()
        self._live()
        p.current = {"id": "utt-script", "text": "讲解", "kind": "script"}
        p._auto_pending = {"id": "utt-script", "pos": 0, "next": 1}
        p.loop = True

        p.break_in_for_answer(soft=True)

        self.assertEqual(p._auto_pending, {"id": "utt-script", "pos": 0, "next": 1},
                         "软插播不应清掉自动补位游标")
        self.assertFalse(p.loop, "插播期间应关掉自动轮播，避免讲解叠在回答上")
        self.assertTrue(p._resume_loop_after_answer, "应记住答完要恢复循环")

    def test_hard_break_still_interrupts(self):
        """硬插播保持老行为：立刻打断当前句、取消该句、丢掉补位游标。"""
        p = self._playout()
        self._live()
        p.current = {"id": "utt-script", "text": "讲解", "kind": "script"}
        p._auto_pending = {"id": "utt-script", "pos": 0, "next": 1}
        with self.engine.lock:
            self.engine.until = time.time() + 3.0

        p.break_in_for_answer(soft=False)

        self.assertEqual(self.engine.interrupts, 1, "硬插播应调用一次 interrupt")
        self.assertIsNone(p.current, "硬插播应清掉 current")
        self.assertIsNone(p._auto_pending, "硬插播应丢掉补位游标")

    def test_soft_default_comes_from_config(self):
        """soft=None 时读配置；配置成 false 则回落到硬插播。"""
        store.config_update({"break_in": {"enabled": True, "soft": False}})
        p = self._playout()
        self._live()
        p.current = {"id": "utt-script", "text": "讲解", "kind": "script"}
        p.break_in_for_answer()
        self.assertEqual(self.engine.interrupts, 1, "配置 soft=false 时应走硬插播")

    def test_resume_script_turns_loop_back_on(self):
        """回答播完后恢复循环，画面回到讲解而不是停在黑屏。"""
        p = self._playout()
        self._live()
        p.current = {"id": "utt-script", "text": "讲解", "kind": "script"}
        p.loop = True
        p.break_in_for_answer(soft=True)
        self.assertFalse(p.loop)

        p.resume_script()
        self.assertTrue(p.loop, "答完应恢复自动轮播")
        self.assertFalse(p._resume_loop_after_answer, "恢复后标记应清掉")

    # ---------- 多问题排队 ----------
    def test_claim_utterance_is_fifo_within_same_second(self):
        """同一秒内涌入的多条问题，必须严格按入队顺序出队（rowid 兜底）。"""
        ids = [store.utterance_add("answer", f"问题{i}", priority=8, max_pending=20)["id"]
               for i in range(5)]
        got = [store.claim_utterance()["id"] for _ in range(5)]
        self.assertEqual(got, ids, "同一秒内的多条问题必须按到达顺序出队")

    def test_priority_still_wins_over_rowid(self):
        """加 rowid 兜底不能破坏优先级：高优先级的后到问题仍先播。"""
        low = store.utterance_add("script", "讲解", priority=1, max_pending=20)["id"]
        high = store.utterance_add("answer", "回答", priority=8, max_pending=20)["id"]
        self.assertEqual(store.claim_utterance()["id"], high)
        self.assertEqual(store.claim_utterance()["id"], low)

    def test_queue_full_is_reported_not_silently_dropped(self):
        """队列满必须抛 BufferError（上层据此记 rejected），不能静默丢。"""
        for i in range(3):
            store.utterance_add("answer", f"占位{i}", priority=8, max_pending=3)
        with self.assertRaises(BufferError):
            store.utterance_add("answer", "超出的问题", priority=8, max_pending=3)

    def test_many_questions_all_survive(self):
        """连续 12 个观众提问，全部留在队列里，一条都不丢。"""
        ids = [store.utterance_add("answer", f"问题{i}", priority=8, max_pending=20)["id"]
               for i in range(12)]
        self.assertEqual(store.pending_count(), 12)
        snapshot = store.queue_snapshot()
        self.assertEqual(len(snapshot), 12)
        self.assertEqual([r["id"] for r in snapshot], ids)


if __name__ == "__main__":
    unittest.main()
