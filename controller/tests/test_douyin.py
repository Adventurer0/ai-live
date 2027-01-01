"""双平台回归。独立数据库、假引擎、假模型，不接触直播间。"""
import os
from pathlib import Path
import sys
import tempfile
import time
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
with patch.dict(os.environ, CTL_TOKEN="offline-only"):
    from ctl import collector, douyin, links, llm, playout, store, web


class DouyinTests(unittest.TestCase):
    def setUp(self):
        tmp = Path(self.enterContext(tempfile.TemporaryDirectory()))
        for obj, name, value in ((store, "DB_PATH", tmp / "ctl.db"), (store, "LEGACY_DB", tmp / "missing"),
                                 (web, "ROOM", "rehearsal"), (web, "MODE", "rehearsal"), (web, "CARD_MODE", "mock"),
                                 (collector, "FEED", collector.LiveFeed()),
                                 (collector, "DOUYIN", collector.LiveFeed("douyin"))):
            self.enterContext(patch.object(obj, name, value))
        self.addCleanup(collector.DOUYIN.stop)
        self.addCleanup(collector.FEED.stop)
        self.enterContext(patch.object(llm, "_post", side_effect=AssertionError("禁止联网")))
        store.init()
        store.upsert_product("D42", "演练背包", status="active")
        store.set_room_card("rehearsal", "A11", "demo", 1, "confirmed", "mock")
        store.stage_set(sessionid="0", state="live", epoch=1, lease_id="stage")
        store.config_update({"llm": {"enabled": True, "mode": "primary"},
                             "interaction": {"scope": "all", "presets": {"D42": [
                                 {"questions": ["能背吗"], "answer": "可以背着走。"},
                                 {"questions": ["怎么选"], "answer": "请拍视频号一号链接。"}]}},
                             "break_in": {"enabled": False}})
        self.p = playout.Playout(Mock())
        self.p.paused = False
        self.notify = Mock()
        self.enterContext(patch.object(web, "STATE", SimpleNamespace(playout=self.p, notify_douyin=self.notify)))
        self.row = dict(number=3, sku="D42", price="119.90", confirmed=True)
        self.data = dict(action="save", room="https://live.douyin.com/12345?share=fake", links=[self.row],
                         current=3, revision=0, catalog_version=store.catalog_version())

    def start(self):
        web._douyin_post(self.data)
        self.assertEqual(web._douyin_post(dict(action="start", revision=1, reviewed=True))[0], 200)
        token, room = self.notify.call_args.args
        self.assertEqual(room, "12345")
        self.feed, self.token = collector.DOUYIN, token
        self.send("历史评论")
        self.assertEqual(self.feed.history, 1)

    def send(self, *texts):
        self.assertTrue(self.feed.receive(self.token, dict(state="feed", live="12345",
                                                          comments=[dict(text=t) for t in texts])))
        deadline = time.monotonic() + 4
        while self.feed.pending and time.monotonic() < deadline:
            time.sleep(.01)
        self.assertEqual(self.feed.pending, 0)
        self.assertEqual(self.feed.errors, 0, self.feed.last_error)

    def test_validate_and_source_boundary(self):
        for room in ("https://live.douyin.com.evil.invalid/123", "1\nSHOP test", "abc", "http://live.douyin.com/1"):
            with self.assertRaises(ValueError):
                web._douyin_post(dict(self.data, room=room))
        for row in (dict(self.row, confirmed=False), dict(self.row, price="-1"), dict(self.row, number=True),
                    dict(self.row, price="123.000"), dict(self.row, sku="missing")):
            with self.assertRaises(ValueError):
                web._douyin_post(dict(self.data, links=[row]))
        with self.assertRaises(ValueError):
            web.answer_comment(dict(source="douyin", text="价格", room_id="rehearsal"))
        self.assertFalse(collector.DOUYIN.receive("bad", {"state": "cards"}))
        web._douyin_post(self.data)
        self.assertEqual(web._douyin_post(dict(action="start", revision=1))[0], 400)
        self.assertFalse(self.notify.called)

    def test_independent_quotes_presets_and_no_model_preview(self):
        before = links.read()
        web._douyin_post(self.data)
        self.assertEqual(before, links.read())
        for question in ("3号多少钱", "三号链接多少钱", "这个价格多少", "多少钱"):
            result = web._douyin_post(dict(action="test", question=question))[1]
            self.assertIn("抖音3号链接，核对价是119.90元", result["result"]["spoken"])
            self.assertFalse(result["model"])
        for q in ("1号多少钱", "3号和1号哪个好", "3号领券后多少钱", "3号怎么选", "视频号3号多少钱"):
            self.assertEqual(douyin.resolve(q, store.config())[2]["action"], "silent", q)
        ctx, _, preset = douyin.resolve("3号能背吗", store.config())
        self.assertEqual(preset["reason"], "preset")
        self.assertEqual(list(ctx["facts"]), ["D42"])
        self.assertNotIn("price", ctx["facts"]["D42"])
        self.assertEqual(store.utterance_recent(), [])

    def test_no_unconfirmed_or_stale_price(self):
        web._douyin_post(dict(self.data, links=[dict(self.row, price="", confirmed=False)]))
        self.assertEqual(douyin.resolve("3号多少钱", store.config())[2]["reason"], "dy_price")
        store.upsert_product("D42", "背包新款", status="active")
        self.assertEqual(douyin.resolve("3号多少钱", store.config())[2]["reason"], "dy_changed")

    def test_two_sources_one_queue_no_cross_shop_and_cancel_only_douyin(self):
        collector.FEED.shop = Mock()
        self.start()
        self.assertEqual(web._douyin_post(self.data)[0], 409)
        self.assertFalse(self.feed.receive("unexpected-token", dict(state="feed", live="12345", comments=[])))
        with patch.object(web, "_director", side_effect=AssertionError("不得读取视频号货架")):
            self.send("3号多少钱", "3号多少钱", "3号能背吗", "想看1号", "手机13800138000")
        self.assertEqual(self.feed.duplicates, 1)
        self.assertEqual(self.feed.answered, 2, self.feed.recent)
        self.assertFalse(collector.FEED.shop.on_request.called)
        self.assertEqual(store.room_card(web.ROOM)["sku"], "A11")
        wx = web._wxlive_comment(web.ROOM, "现在几点了", "观众", "channels:fixture")
        self.assertEqual(wx["state"], "answered")
        queue = [store.get_utterance(u["id"]) for u in store.utterance_recent()]
        self.assertEqual(len(queue), 3)
        self.assertTrue(all(self.p.gate(u)[0] for u in queue))
        web._douyin_post({"action": "stop"})
        for item in queue:
            self.assertEqual(self.p.gate(item)[0], item["id"] == wx["utterance_id"])
        self.assertFalse(self.feed.receive(self.token, {"state": "waiting"}))

    def test_model_no_nick_and_pause(self):
        self.start()
        with patch.object(llm, "answer_general", return_value="月亮反射太阳光。") as ask:
            self.send("月亮为什么会发光", "@测试用户 太阳在哪")
            self.assertEqual(ask.call_count, 1)
            self.assertEqual(ask.call_args.args[0], "月亮为什么会发光")
            self.assertEqual(self.feed.model_answers, 1, self.feed.recent)
            self.p.paused = True
            self.send("海水为什么咸")
            self.assertEqual(ask.call_count, 1)
            self.assertEqual(self.feed.recent[-1]["detail"], "operator_paused")

    def test_foreign_room_never_enters_queue(self):
        self.start()
        self.assertFalse(self.feed.receive(self.token, dict(state="feed", live="54321",
                                                           comments=[dict(text="3号多少钱")])))
        self.assertEqual(self.feed.status()["phase"], "offline")
        self.assertFalse(self.feed.session())
        self.assertFalse(store.queue_snapshot())

    def test_context_filters_cross_platform_quotes(self):
        web._douyin_post(self.data)
        with patch.object(store, "fact_map", return_value={
            "price": {"value": "99元"}, "color": {"value": "红色", "source_quote": "视频号价格99元"},
            "stock": {"value": "有货", "condition": "只限1号链接"}}):
            ctx, _, _ = douyin.resolve("能背吗", store.config())
        self.assertEqual(ctx["facts"]["D42"], {"color": {"value": "红色", "source_quote": ""}})
