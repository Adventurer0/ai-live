"""两个离线助手各自有编号和价格，不访问外部平台。"""
import time
import unittest
from unittest.mock import patch

import test_showcase as fixture
from ctl import collector, douyin, dualshelf, shop_bridge, store, web


class DualShelfTest(unittest.TestCase):
    step = fixture.DirectorTest.step

    def setUp(self):
        fixture.DirectorTest.setUp(self)
        data = fixture.config()
        data["video"]["enabled"] = False
        for row in data["links"]:
            row["product_id"] = "ID" + str(row["number"])
        self.d.command(data)
        self.dy = fixture.Shop()
        self.dy.rows = {10-n: dict(r, number=10-n, id=f"item{n}") for n, r in self.dy.rows.items()}
        self.dy.active = 9
        self.other = collector.LiveFeed("douyin")
        self.enterContext(patch.object(collector, "DOUYIN", self.other))
        self.addCleanup(self.other.stop)
        self.pair = dualshelf.Pairing(self.d, self.other, self.dy)
        items = [dict(number=10-r["number"], sku=r["sku"], confirmed=True,
                      price=self.dy.rows[10-r["number"]]["price"]) for r in data["links"]]
        douyin.save(dict(revision=0, room="shop", current=9, facts_only=False, catalog_version=store.catalog_version(), links=items))
        self.other_id = self.other.start("rehearsal", web._douyin_comment, web._douyin_lane,
                                         web._reply_context, expected_live="shop")
        self.other.receive(self.other_id, dict(state="feed", live="shop", comments=[]))

    def prepare(self, op="dual_switch", n=2):
        result = self.d.command(dict(action="dual_read"))
        pairs = [dict(wx=r["wx"], dy=r["dy"]) for r in result["pairs"]]
        return dict(action=op, proof=result["proof"], number=n, verified=True, pairs=pairs)

    def test_empty_to_pair_and_live_default(self):
        self.bridge.active = self.dy.active = None
        cmd = self.prepare()
        self.assertEqual(len(cmd["pairs"]), 3)
        self.assertFalse(self.bridge.calls or self.dy.calls)
        self.d.command(cmd)
        self.assertEqual((self.bridge.calls, self.dy.calls), ([2], [8]))
        self.assertIn(self.dy.rows[8]["price"], douyin.resolve("多少钱", store.config(), live=True)[2]["spoken"])
        self.assertIn(self.dy.rows[9]["price"], douyin.resolve("多少钱", store.config())[2]["spoken"])
        with self.assertRaises(shop_bridge.CheckFailed):
            self.d.command(cmd)

    def test_unconfirmed_or_mismatched(self):
        self.dy.rows[9]["title"] = "样例甲 双电池"
        self.dy.rows[8]["price"] = "2999"
        self.dy.rows[7]["price"] = ""
        read = self.d.command(dict(action="dual_read"))
        self.assertFalse(read["pairs"])
        errors = {r["number"]: r["issue"] for r in read["dy"]}
        self.assertIn("套餐冲突", errors[9])
        self.assertIn("不一致", errors[8])
        with self.assertRaises(shop_bridge.CheckFailed):
            self.d.command(dict(self.prepare(), pairs=[dict(wx=1, dy=9)]))
        self.assertFalse(self.bridge.calls or self.dy.calls)

    def test_stale_duplicate_changed_and_unauthorized(self):
        cmd = self.prepare()
        for item in [dict(cmd, verified=False), dict(cmd, proof="old"),
                     dict(cmd, pairs=cmd["pairs"]*2), dict(cmd, pairs=[dict(wx=1, dy=1)])]:
            with self.assertRaises(shop_bridge.CheckFailed):
                self.d.command(item)
        self.pair.proof["at"] -= 181
        with self.assertRaises(shop_bridge.CheckFailed):
            self.d.command(cmd)
        cmd = self.prepare()
        self.dy.rows[8]["id"] = "other"
        with self.assertRaises(shop_bridge.CheckFailed):
            self.d.command(cmd)
        cmd = self.prepare()
        self.other.receive(self.other_id, dict(state="login"))
        with self.assertRaises(shop_bridge.CheckFailed):
            self.d.command(cmd)
        self.assertFalse(self.bridge.calls or self.dy.calls)

    def test_partial_failure_pauses_without_adoption_or_retry(self):
        cmd = self.prepare()
        before = store.room_card(self.d.room)["card_epoch"]
        with patch.object(self.bridge, "take", side_effect=shop_bridge.CheckFailed("目标消失")):
            with self.assertRaisesRegex(shop_bridge.CheckFailed, "只切了一边"):
                self.d.command(cmd)
        self.assertTrue(self.p.paused)
        self.assertEqual(self.dy.calls, [8])
        self.assertEqual(store.room_card(self.d.room)["card_epoch"], before)

    def test_merchant_comment_reaches_shared_answer_queue_once(self):
        question = dict(text="8号多少钱")
        packet = dict(state="feed", live="shop", comments=[question, question])
        self.assertTrue(self.other.receive(self.other_id, packet))
        deadline = time.monotonic()+4
        while self.other.pending and time.monotonic() < deadline:
            time.sleep(.01)
        self.assertFalse(self.other.errors, self.other.last_error)
        texts = [row["text"] for row in store.queue_snapshot()]
        self.assertEqual(len(texts), 1)
        self.assertIn("抖音8号链接", texts[0])
        self.assertIn(self.dy.rows[8]["price"], texts[0])
        self.assertFalse(self.bridge.calls or self.dy.calls)

    def test_arm_needs_same_home(self):
        self.dy.active = 8
        with self.assertRaises(shop_bridge.CheckFailed):
            self.d.command(self.prepare("dual_follow"))
        self.assertFalse(self.d.armed)

    def test_manual_change_only_other_side_and_no_echo(self):
        self.d.command(self.prepare("dual_follow"))
        self.assertTrue(self.pair.status()["armed"])
        self.assertIsNone(self.pair.on_request(self.other_id, self.other.epoch, "x", "想看7号", "", time.monotonic()))
        self.assertIsNone(self.d.on_request(self.token, self.feed.epoch, "y", "想看3号", "", time.monotonic()))
        self.step(5)
        self.assertFalse(self.bridge.calls or self.dy.calls)
        self.dy.active = 7
        self.step(9)
        self.assertEqual((self.bridge.calls, self.dy.calls), ([3], []))
        self.assertEqual(self.pair.current_number(), 7)
        self.assertEqual(store.room_card(self.d.room)["sku"], "BAGTWO")
        self.bridge.active = 2
        self.step(10)
        self.assertEqual((self.bridge.calls, self.dy.calls), ([3], [8]))
        self.assertEqual(self.pair.current_number(), 8)
        self.d.command(dict(action="dual_stop"))
        self.dy.active = 9
        self.step(8)
        self.assertFalse(self.pair.status()["armed"])
        self.assertEqual(self.bridge.calls, [3])
        self.assertFalse(self.p.paused)

    def test_both_empty_transient_change_and_conflict(self):
        self.dy.active = self.bridge.active = None
        self.d.command(self.prepare("dual_follow"))
        self.step(3)
        self.dy.active = 7
        self.step(1)
        self.dy.active = None
        self.step(5)
        self.assertFalse(self.bridge.calls or self.dy.calls)
        self.bridge.active = 1
        self.step(8)
        self.assertEqual(self.dy.calls, [9])
        self.dy.active = 7
        self.bridge.active = 2
        self.step(8)
        self.assertFalse(self.pair.active)
        self.assertTrue("不同套餐" in self.pair.message, self.pair.message)
        self.assertEqual((self.bridge.calls, self.dy.calls), ([], [9]))

    def test_disconnect_and_unapproved(self):
        cmd = self.prepare("dual_follow")
        self.d.command(dict(cmd, pairs=[dict(wx=1, dy=9)]))
        with self.assertRaises(shop_bridge.CheckFailed):
            self.d.command(dict(action="arm"))
        self.dy.active = 7
        self.step(6)
        self.assertFalse(self.pair.active)
        self.dy.active = 9
        self.d.command(self.prepare("dual_follow"))
        self.other.receive(self.other_id, dict(state="offline"))
        self.step(4)
        self.assertFalse(self.pair.active)
        self.assertFalse(self.bridge.calls or self.dy.calls)

    def test_verified_questions_only(self):
        store.set_field("BAGONE", "weight", "8.3", "kg", source_quote="净重8.3kg", valid_to="")
        douyin.save(dict(douyin.read(), facts_only=True, catalog_version=store.catalog_version()))
        cfg = {**store.config(), "llm": {"enabled": True, "mode": "primary"}}
        for q in ("现在几点了", "9号多少钱", "8号优惠多少", "月亮为什么会发光", "@昵称 想看7号"):
            self.assertEqual(douyin.resolve(q, cfg, live=True)[2]["action"], "silent", q)
        _, opts, answer = douyin.resolve("9号多重", cfg, live=True)
        self.assertEqual(answer["action"], "answer", answer)
        self.assertFalse(opts["llm"]["enabled"])
        self.assertIn("8.3", answer["spoken"])
        store.set_field("BAGONE", "weight", "8.3", "kg", source_quote="净重8.3kg", valid_to="2000-01-01")
        douyin.save(dict(douyin.read(), facts_only=True, catalog_version=store.catalog_version()))
        self.assertEqual(douyin.resolve("9号多重", cfg)[2]["action"], "silent")

    def test_missing_session_and_forged_receipt(self):
        with patch.object(self.pair, "bridge", shop_bridge.Bridge(self.other, None)):
            self.assertFalse(self.other.receive("wrong", dict(state="cards")))
        self.other.receive(self.other_id, dict(state="offline"))
        with self.assertRaises(shop_bridge.CheckFailed):
            self.prepare()
