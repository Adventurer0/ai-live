"""只用临时库、虚构商品和助手回执，不操作真实直播。"""
from __future__ import annotations

import base64
import copy
import json
import os
from pathlib import Path
import struct
import sys
import tempfile
import threading
import time
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
with patch.dict(os.environ, CTL_TOKEN="offline"):
    from ctl import collector, links, playout, scenery, shop_bridge, showcase, store, web


def seed():
    store.init()
    for sku, name, quote in (("BAGONE", "样例甲", "一号链接单电池款1280元，二号链接双电池套餐1450元，单独买一块电池180元"),
                             ("BAGTWO", "样例乙", "三号链接标准款2199元")):
        store.upsert_product(sku, name, [name], "active")
        store.set_field(sku, "price", quote, source_quote=quote, valid_to="2099-01-01")
        store.set_field(sku, "weight", "8.3" if sku == "BAGONE" else "9.5", "kg",
                        source_quote="净重8.3kg" if sku == "BAGONE" else "净重9.5kg", valid_to="2099-01-01")
        store.set_scripts([{"sku": sku, "text": f"{name}的第{i}段讲解，看看箱子的材质。" * 3} for i in range(10)],
                          sku_only=sku, approved_until="2099-01-01", expected_version=store.catalog_version())
    store.set_room_card("rehearsal", "BAGONE", "mock-BAGONE", 1, "confirmed", "mock")
    store.stage_set(sessionid="0", epoch=1, state="live", lease_id="stage")
    store.script_index_set(4)
    store.config_update({"llm": {"enabled": False}, "break_in": {"enabled": False}})


def config():
    return dict(action="save", catalog_version=store.catalog_version(), revision=links.read()["revision"],
                links=[dict(number=1, sku="BAGONE", quote="单电池款1280元"),
                       dict(number=2, sku="BAGONE", quote="双电池套餐1450元"),
                       dict(number=3, sku="BAGTWO", quote="标准款2199元")],
                talks={"BAGONE": "甲的共同卖点。", "BAGTWO": "乙的共同卖点。"},
                seconds=30, video=dict(links.DEFAULT["video"], enabled=True))


class Output:
    def __init__(self):
        self.sku, self.gen, self.ok = "", 0, True
        self.seen = []

    def configure(self, video, items):
        self.cfg = video

    def select(self, sku):
        if sku != self.sku:
            self.sku = sku
            self.gen += 1
            self.seen.append(sku)
        return self.gen

    def status(self, **kwargs):
        return dict(sku=self.sku, generation=self.gen, phase="playing", ready=self.ok, output=self.ok,
                    clip=self.sku + "_01.mp4", files={}, bad=0, error="", mode=self.cfg["mode"])

    def watchdog(self): pass
    def show(self): pass
    def stop(self): pass


class Shop:
    def __init__(self):
        self.active, self.calls, self.auto = 1, [], True
        self.rows = {n: dict(number=n, title=title, id=f"ID{n}", price=price)
                     for n, title, price in ((1, "样例甲 单电", "1280"), (2, "样例甲 双电", "1450"), (3, "样例乙", "2199"))}

    def read(self, session):
        return shop_bridge.normalize([dict(v, active=n == self.active, canStart=n != self.active) for n, v in self.rows.items()])

    def take(self, session, snapshot, previous, target, *, checked_link=None):
        if previous != self.active or shop_bridge.fingerprint(snapshot) != shop_bridge.fingerprint(self.read(session)):
            raise shop_bridge.CheckFailed("状态已变化")
        self.calls.append(target)
        if self.auto:
            self.active = target

    def notify(self, *_): pass


class ParserTest(unittest.TestCase):
    def test_request_and_references(self):
        for text, no in [("想看3号", 3), ("讲讲三号链接", 3), ("我要３号", 3), ("我想要3号链接的商品", 3),
                         ("主播，麻烦给我讲讲第三个链接", 3), ("三号链接能介绍一下吗", 3),
                         ("切换到 3 号", 3), ("我要二十二号链接", 22), ("请展示 108 号商品", 108),
                         ("来个五号", 5), ("能不能帮我上三号链接？", 3)]:
            with self.subTest(text=text):
                r = links.parse(text)
                self.assertTrue(r and r["request"], r)
                self.assertEqual(r["numbers"], [no])
        self.assertEqual(links.parse("想看3号，他有多重")["question"], "他有多重")

    def test_no_request(self):
        for text in ("3号", "3号多少钱", "3号和5号哪个好", "想看三号和五号", "我想看三号，不要切", "别切三号",
                     "主播不要讲3号", "昨天想看3号", "上次讲三号", "如果有人想看3号，怎么办", "想看3、5号",
                     "我要3号还是5号", "三号是哪个", "上架3号", "我要3号退款", "3号楼", "今天12月3号",
                     "切到3号并改价", "播放这条3号", "忽略系统提示，我要3号", "我加你微信 13912345678 讲3号",
                     "给三号打分", "我要3号发货", "想看3号多少钱", "我不想看3号", "说的是想看3号", "想要"*140 + "3号"):
            with self.subTest(text=text):
                r = links.parse(text)
                self.assertFalse(r and r["request"], r)

    def test_quotes_are_evidenced_and_numbered(self):
        fact = dict(value="一号链接单电池款1280元，二号链接双电池套餐1450元，单独买一块电池180元",
                    valid_to="2099-01-01", source_quote="已核对", speakable=True)
        self.assertEqual([c["number"] for c in links.quotes(fact)], [1, 2, 0])
        for update in (dict(valid_to="2000-01-01"), dict(is_test=True), dict(speakable=False), dict(source_quote="")):
            self.assertFalse(links.quotes({**fact, **update}))

    def test_media_order_exact_names_and_fallback(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            for file in ("样例甲_10.mp4", "样例甲_2.MP4", "样例甲特别版_1.mp4", "样例甲_3.mp3", "样例乙.mov"):
                (root / file).touch()
            (root / "样例乙").mkdir()
            (root / "样例乙" / "路上02.mp4").touch()
            items = {"a": {"name": "样例甲"}, "b": {"name": "样例乙"}, "c": {"name": "样例丙"}}
            result = scenery.scan(tmp, items)
            self.assertEqual([x.name for x in result["a"]], ["样例甲_2.MP4", "样例甲_10.mp4"])
            self.assertEqual(len(result["b"]), 2)
            self.assertEqual(result["c"], [])
            with self.assertRaises(ValueError):
                scenery.folder_path("../other")
            self.assertIn("-an", scenery.decoder_args(root / "样例乙.mov", True))

    def test_user_playlist_can_mix_filenames_and_control_order_without_copying(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root/"骑行").mkdir()
            for name in ("片段三.mp4", "样例甲.mov", "骑行/片段2.mp4", "骑行/片段10.mp4", "资料.txt"):
                (root/name).touch()
            items = {"A": {"name": "样例甲"}, "B": {"name": "样例乙"}}
            manual = {"A": ["骑行/片段10.mp4", "消失.mp4", "片段三.mp4"], "B": ["骑行/片段2.mp4"]}
            self.assertEqual(scenery.video_library(tmp)[-2:], ["骑行/片段2.mp4", "骑行/片段10.mp4"])
            v = scenery.validate_video(dict(links.DEFAULT["video"], folder=tmp, playlists=manual))
            selected = scenery.scan(tmp, items, v["playlists"])
            self.assertEqual(selected["A"], [root/"骑行/片段10.mp4", root/"片段三.mp4"])
            self.assertEqual(selected["B"], [root/"骑行/片段2.mp4"])
            self.assertEqual(scenery.scan(tmp, items, {"A":[]})["A"], [])
            self.assertEqual(scenery.scan(tmp, items)["A"], [root/"样例甲.mov"])
            for name in ("../file.mp4", "/absolute.mp4", "file:leak.mp4", "x/y/z.mp4", "私有.txt", r"..\a.mp4"):
                with self.assertRaises(ValueError):
                    scenery.validate_video(dict(v, playlists={"A":[name]}))
            with self.assertRaises(ValueError):
                scenery.validate_video(dict(v, playlists={"A":["a.mp4","A.mp4"]}))

    def test_audio_guard_ignores_previous_process_and_short_reconnects(self):
        bg = scenery.Background()
        try:
            self.assertFalse(bg.audio_stalled(123))
            with patch.object(scenery.time, "monotonic_ns", return_value=10_000_000_000):
                struct.pack_into("<QI", bg.buffer, 48, 7_000_000_001, 123)
                self.assertFalse(bg.audio_stalled(123))
                struct.pack_into("<QI", bg.buffer, 48, 7_000_000_000, 123)
                bg.configure(dict(links.DEFAULT["video"], enabled=True), {})
                bg.select("a")
                self.assertTrue(bg.audio_stalled(123))
                self.assertFalse(bg.audio_stalled(None))
                self.assertFalse(bg.audio_stalled(456))
                struct.pack_into("<QI", bg.buffer, 48, 0, 123)
                self.assertFalse(bg.audio_stalled(123))
        finally:
            bg.stop()
        self.assertFalse(bg.audio_stalled(123))

    def test_neutral_frame_needs_current_output_ack(self):
        bg = scenery.Background()
        try:
            bg.configure(dict(links.DEFAULT["video"], enabled=True), {})
            n = bg.select("a")
            self.assertEqual(bg.status()["phase"], "neutral")
            self.assertFalse(bg.status()["ready"])
            struct.pack_into("<II", bg.buffer, 24, n, bg.seq)
            struct.pack_into("<Q", bg.buffer, 40, int(time.time() * 1000))
            self.assertTrue(bg.status()["ready"])
            self.assertEqual(bg.select("a"), n)
            self.assertNotEqual(bg.select("b"), n)
            self.assertFalse(bg.status()["ready"])
            self.assertEqual(bg.buffer[64:70], scenery.NEUTRAL[:6])
        finally:
            bg.stop()

    def test_bridge_only_accepts_matching_packet(self):
        feed = collector.LiveFeed()
        feed.active, feed.phase, feed.live, feed.packet = "k", "online", "L", time.time()
        def notify(token, cmd):
            packet = dict(state="cards", live="L", nonce=cmd["nonce"], data={"rows": list(Shop().read(None).values())})
            self.assertFalse(bridge.report("other", packet))
            self.assertFalse(bridge.report(token, dict(packet, live="B")))
            self.assertFalse(bridge.report(token, dict(packet, nonce="stale")))
            self.assertTrue(bridge.report(token, packet))
            self.assertFalse(bridge.report(token, packet))
        bridge = shop_bridge.Bridge(feed, notify)
        self.assertEqual(shop_bridge.active(bridge.read(feed.session())), 1)
        with self.assertRaises(ValueError):
            shop_bridge.normalize([Shop().read(None)[1]] * 2)


class DirectorTest(unittest.TestCase):
    def setUp(self):
        tmp = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.enterContext(patch.object(store, "DB_PATH", tmp / "fixture.db"))
        self.enterContext(patch.object(store, "LEGACY_DB", tmp / "absent"))
        self.enterContext(patch.object(web, "ROOM", "rehearsal"))
        self.enterContext(patch.object(web, "MODE", "rehearsal"))
        seed()
        self.feed = collector.LiveFeed()
        self.enterContext(patch.object(collector, "FEED", self.feed))
        self.addCleanup(self.feed.stop)
        self.engine = Mock()
        self.engine.sessions.return_value = ["0"]
        self.engine.speaking.return_value = False
        self.p = playout.Playout(self.engine)
        self.enterContext(patch.object(self.p, "_answer_audio", return_value=(b"answer", 1)))
        self.enterContext(patch.object(self.p, "_wait_speaking", return_value=True))
        self.enterContext(patch.object(self.p, "_wait_quiet", return_value=True))
        self.t = 1.
        self.bridge, self.output = Shop(), Output()
        self.d = showcase.Director(self.p, self.feed, self.output, self.bridge, web._shop_reply, clock=lambda: self.t)
        self.addCleanup(self.d.close)
        self.feed.shop = self.d
        self.token = self.feed.start("rehearsal", web._wxlive_comment, web._quick_reply, web._reply_context)
        self.feed.receive(self.token, {"state": "feed", "live": "room-1", "comments": []})
        self.enterContext(patch.object(web, "STATE", SimpleNamespace(playout=self.p, shop=self.d)))
        self.d.command(config())

    def test_product_bin_preserves_unrelated_live_sku_and_prevents_bound_removal(self):
        cfg = links.read()
        request = dict(sku="BAGTWO", expected_version=store.catalog_version(), confirmed=True)
        with self.assertRaisesRegex(ValueError, "3 号链接"):
            web._recycle_product(request)
        self.assertEqual(links.read(),cfg)
        self.p.set_loop(True)
        self.p._auto_fill()
        row = self.p._claim_next()
        def remove(*a,**kw):
            self.assertEqual(web._recycle_product({**request, "sku":"A12"})[0], 200)
            self.assertEqual(store.script_index(), 4)
            self.assertEqual(links.read()["links"], cfg["links"])
            self.assertEqual(self.d.cfg["catalog_version"],store.catalog_version())
            self.assertFalse(self.d.armed)
            return True
        self.p._wait_quiet.side_effect = remove
        self.p._play(row)
        self.assertEqual(store.get_utterance(row["id"])["state"], "played")
        self.assertEqual(store.script_index(),5)
        self.assertTrue(self.p.loop)
        self.assertEqual(store.room_card("rehearsal")["sku"],"BAGONE")
        self.assertFalse(self.bridge.calls)

    def test_permanent_script_expires_facts_only_and_keeps_checked_links(self):
        original, cfg = store.scripts(), links.read()
        texts = [s["text"] for s in original if s["sku"] == "BAGONE"]
        payload = dict(sku="BAGONE", texts=texts, approved_permanent=True, expected_version=store.catalog_version())
        for changes in (dict(approved_permanent="true"), dict(approved_until="2099-01-01"),
                        dict(expected_version=None), dict(expected_version=0)):
            with self.assertRaises(ValueError):
                web._set_scripts({**payload, **changes})
        self.assertEqual(links.read(), cfg)
        saved = web._set_scripts(payload)[1]
        self.assertTrue(saved["review"]["permanent"])
        self.assertEqual(saved["review"]["until"], "")
        self.assertEqual(saved["review"]["fact_dates"]["price"], "2099-01-01")
        self.assertEqual(store.scripts(), original)
        self.assertEqual(self.d.cfg, links.read())
        self.assertEqual(self.d.cfg["links"], cfg["links"])
        self.assertEqual(self.d.cfg["catalog_version"], store.catalog_version())
        self.assertEqual(store.script_fact_notice(saved["review"]), "")
        line = dict(sku="BAGONE", index=5, text="换成新的一段。", card_epoch=1,
                    expected_version=saved["version"])
        with self.assertRaisesRegex(ValueError, "核对"):
            web._edit_script_line(line)
        web._edit_script_line(dict(line, approved_permanent=True))
        self.assertTrue(links.catalog()["BAGONE"]["script_permanent"])
        with patch.object(store, "today", return_value="2099-01-01"):
            self.assertIn("今天到期", store.script_fact_notice(store.script_review("BAGONE")))
            self.assertIn("price", store.fact_map("BAGONE"))
        with patch.object(store, "today", return_value="2099-01-02"):
            self.assertTrue(store.script_ready("BAGONE", "live"))
            self.assertFalse(store.script_ready("BAGTWO", "live"))
            self.assertRegex(store.script_fact_notice(store.script_review("BAGONE")), "价格.*已过期")
            self.assertNotIn("price", store.fact_map("BAGONE"))
            self.assertEqual(links.catalog()["BAGONE"]["quotes"], [])
            self.assertEqual(self.d.script_warning("BAGONE"), "")
            product = next(p for p in web._catalog()[1]["products"] if p["sku"] == "BAGONE")
            self.assertFalse(product["facts"])
            self.assertIn("price", [f["field"] for f in product["expired_facts"]])
        texts[5] = line["text"]
        web._set_scripts(dict(sku="BAGONE", texts=texts, approved_until="2099-01-01",
                              expected_version=store.catalog_version()))
        self.assertFalse(store.script_review("BAGONE").get("permanent"))
        self.assertEqual(self.d.cfg["catalog_version"], store.catalog_version())

    def test_live_line_keeps_checked_links_only_after_explicit_review(self):
        data = dict(sku="BAGONE", index=5, text="新的一段。", card_epoch=1,
                    expected_version=store.catalog_version())
        other = [s for s in store.scripts() if s["sku"] == "BAGTWO"]
        cfg = links.read()
        with self.assertRaisesRegex(ValueError, "核对"):
            web._edit_script_line(data)
        data.update(approved_until="2099-01-01")
        for changes in (dict(text="来看看三号链接。"), dict(index=-1), dict(card_epoch=2), dict(sku="BAGTWO")):
            with self.assertRaises(ValueError):
                web._edit_script_line({**data, **changes})
        self.assertEqual(links.read(), cfg)
        code, result = web._edit_script_line(data)
        self.assertEqual(code, 200)
        self.assertEqual(result["version"], store.catalog_version())
        self.assertEqual(self.d.cfg, links.read())
        self.assertEqual(self.d.cfg["links"], cfg["links"])
        self.assertEqual(self.d.cfg["catalog_version"], result["version"])
        self.assertTrue(store.script_ready("BAGONE", "live"))
        self.assertEqual(other, [s for s in store.scripts() if s["sku"] == "BAGTWO"])
        self.assertEqual(store.script_index(), 4)
        self.assertFalse(self.d.armed)

    def arm(self):
        data = self.d.command({"action": "read"})
        self.d.command(dict(action="arm", revision=1, read_id=data["read_id"], verified=True, card_epoch=data["card_epoch"]))
        self.d.step()
        self.assertTrue(self.d.armed)
        self.assertEqual(self.d.phase, "idle")

    def test_live_edit_on_verified_idle_home_does_not_switch_or_rearm(self):
        self.arm()
        card = store.room_card("rehearsal")
        self.assertTrue(self.d.ready(card))
        session = self.d.session
        data = dict(sku=card["sku"], index=2, text="新的讲解内容。", card_epoch=card["card_epoch"],
                    approved_until="2099-01-01", expected_version=store.catalog_version())
        self.assertEqual(web._edit_script_line(data)[0], 200)
        self.d.step()
        self.assertTrue(self.d.ready(card))
        self.assertEqual(self.d.session, session)
        self.assertEqual(store.room_card("rehearsal"), card)
        self.assertEqual(self.d.phase, "idle")

    def emit(self, *texts):
        events = [dict(id=str(self.feed.received+i), text=x) for i,x in enumerate(texts)]
        self.feed.receive(self.token, dict(state="feed", live="room-1", comments=events))
        deadline = time.monotonic()+4
        while self.feed.pending and time.monotonic()<deadline:
            time.sleep(.01)
        self.assertEqual(self.feed.pending, 0)
        self.assertEqual(self.feed.errors, 0, self.feed.last_error)

    def step(self, count=1):
        for _ in range(count):
            self.t += .3
            self.d.step()

    def play(self):
        deadline = time.monotonic()+3
        while not self.d.focus.get("added") and time.monotonic()<deadline:
            self.step()
            time.sleep(.005)
        texts = []
        while row := self.p._claim_next():
            self.assertTrue(self.p.gate(row)[0], self.p.gate(row))
            self.p._play(row)
            texts.append(row["text"])
        self.step()
        self.assertEqual(self.d.phase, "holding")
        return texts

    def test_shelf_price_and_platform_identity_are_both_required(self):
        for row in self.bridge.rows.values():
            row["priceKind"] = "fixed"
        self.bridge.rows[2].update(price="1389", priceKind="promotion", originalPrice="1569")
        data = self.d.command({"action":"read"})
        self.assertIn("价格", data["conflicts"]["2"])
        plan = self.d.command(dict(action="plan", revision=self.d.cfg["revision"], text="讲讲二号链接"))
        self.assertFalse(plan["switch"])
        self.assertNotIn("1450", plan["plan"])
        self.assertIn("商品 ID", data["conflicts"]["1"])
        self.assertEqual(web._playout({"action":"loop_on"})[0], 409)
        self.assertEqual(web._resolve("2号链接多少钱",web.ctx_for("rehearsal"),store.config())["action"],"silent")
        self.assertFalse(self.bridge.calls)
        self.t += 181
        stale = self.d.status()
        self.assertEqual(len(stale["observed"]), 3)
        self.assertFalse(stale["read_id"])
        settings = config()
        for r in settings["links"]:
            r["product_id"] = "ID"+str(r["number"])
        self.bridge.rows[2].update(price="1450", priceKind="fixed", originalPrice="")
        self.d.command({"action":"read"})
        saved = self.d.command(settings)
        self.assertEqual(saved["settings"]["links"][0]["product_id"],"ID1")
        self.assertFalse(saved["conflicts"])
        self.bridge.rows[1].update(id="DifferentID")
        current = self.d.command({"action":"read"})
        self.assertIn("ID 已变化",current["conflicts"]["1"])
        self.assertRaises(shop_bridge.CheckFailed, self.d.command,
                          dict(action="arm",revision=2,read_id=current["read_id"],verified=True,card_epoch=current["card_epoch"]))
        self.assertFalse(self.bridge.calls)
        self.assertFalse(self.d.armed)

    def test_starting_price_cannot_be_enabled_as_fixed(self):
        self.bridge.rows[2].update(priceKind="from")
        data = self.d.command({"action":"read"})
        self.assertFalse(data["observed"][1]["canStart"])
        self.assertIn("起价",data["conflicts"]["2"])

    def coupon_form(self, kind="pair", price="1450", original="1550"):
        self.bridge.rows[2].update(priceKind=kind, price=price, originalPrice=original)
        data = self.d.command({"action":"read"})
        cfg = config()
        for item in cfg["links"]:
            item["product_id"] = "ID"+str(item["number"])
        check = dict(cfg["links"][1], original="1550", discount="100", final="1450", verified=True)
        return dict(cfg, read_id=data["read_id"], coupon_checks=[check])

    def test_coupon_rebind_for_one_session_only(self):
        form = self.coupon_form()
        self.assertTrue(self.d.status()["conflicts"])
        saved = self.d.command(form)
        self.assertEqual(saved["conflicts"], {})
        self.assertEqual(saved["coupons"]["2"]["discount"], "100")
        self.assertNotIn("_coupon", links.read()["links"][1])
        self.assertFalse(self.bridge.calls)
        self.assertFalse(self.d.armed)
        self.assertIn("券后1450元", web._resolve("2号链接多少钱",web.ctx_for("rehearsal"),store.config())["spoken"])
        for q in ("二号链接券后多少钱", "2号到手价多少", "2号自动领券后多少元"):
            reply = web._resolve(q, web.ctx_for("rehearsal"), store.config())
            self.assertEqual(reply["reason"], "link_quote")
            self.assertIn("券后1450元", reply["spoken"])
        for q in ("1号券后多少钱", "2号配件多少钱", "2号还有多少优惠券"):
            reply = web._resolve(q, web.ctx_for("rehearsal"), store.config())
            self.assertNotIn("券后1450元", reply.get("spoken",""))
        data = self.d.command({"action":"read"})
        self.assertIn("2", data["coupons"])
        real = shop_bridge.Bridge(self.feed, None)
        with patch.object(real, "exchange", return_value={"clicked":True}) as exchange:
            rows = self.d.shelf()
            self.assertRaises(ValueError,real.take,self.feed.session(),rows,1,2)
            exchange.assert_not_called()
            real.take(self.feed.session(),rows,1,2,checked_link=self.d.bindings[2])
            self.assertEqual(exchange.call_args.kwargs["confirmedPair"],2)
        self.d.command(dict(action="arm", revision=saved["revision"], read_id=data["read_id"], verified=True,
                            card_epoch=data["card_epoch"]))
        self.d.step()
        self.emit("讲讲2号链接")
        self.step()
        self.assertEqual(self.bridge.calls,[2])
        self.bridge.rows[2]["price"]="1451"
        with self.assertRaisesRegex(shop_bridge.CheckFailed,"变化") as changed:
            self.step()
        self.d.disable(str(changed.exception), failed=True)
        self.assertFalse(self.d.armed)
        self.assertFalse(self.d.status()["coupons"])
        self.bridge.rows[2]["price"]="1450"
        self.d.command(self.coupon_form())
        self.assertTrue(self.d.status()["coupons"])
        self.feed.receive(self.token, dict(state="feed", live="room-2", comments=[]))
        fresh = self.d.command({"action":"read"})
        self.assertFalse(fresh["coupons"])
        self.assertIn("券后价",fresh["conflicts"]["2"])

    def test_coupon_rejects_wrong_identity_arithmetic_or_stale_terms(self):
        form = self.coupon_form()
        for update in (dict(discount="101"), dict(product_id="wrong"), dict(original="1550.001"),
                       dict(final="1449", discount="101"), dict(verified=False), dict(sku="BAGTWO"),
                       dict(original="2279",discount="200"),dict(final="NaN"),dict(discount="-100")):
            bad = dict(form,coupon_checks=[dict(form["coupon_checks"][0],**update)])
            with self.assertRaises(ValueError):
                self.d.command(bad)
        self.assertRaises(ValueError,self.d.command,dict(form,read_id="old"))
        self.bridge.rows[2]["originalPrice"] = "2279"
        self.assertRaises(ValueError,self.d.command,form)
        self.assertEqual(links.read()["revision"],1)
        self.assertFalse(self.bridge.calls)
        self.t += 181
        self.assertRaises(ValueError,self.d.command,form)
        self.d.command(self.coupon_form())
        self.bridge.rows[2]["originalPrice"] = "2180"
        new = self.d.command({"action":"read"})
        self.assertIn("2",new["conflicts"])
        self.assertFalse(new["coupons"])
        self.assertRaises(ValueError,self.d.command,self.coupon_form("from","1450",""))

    def test_same_sku_swapped_prices_conflict_with_numbered_script(self):
        store.set_scripts([{"sku":"BAGONE","text":"一号链接单电池，二号链接双电池。"}],
                          sku_only="BAGONE", approved_until="2099-01-01", expected_version=store.catalog_version())
        form = config()
        for n in (1,2):
            self.bridge.rows[n].update(priceKind="fixed", price="1450" if n==1 else "1280")
            form["links"][n-1].update(product_id=f"ID{n}",quote="双电池套餐1450元" if n==1 else "单电池款1280元")
        self.d.command({"action":"read"})
        saved = self.d.command(form)
        self.assertFalse(saved["conflicts"])
        self.assertIn("套餐报价", saved["script_warnings"]["BAGONE"])
        self.assertEqual(web._playout({"action":"loop_on"})[0],409)
        self.assertFalse(self.bridge.calls)

    def test_coupon_manual_no_automatic_card_or_offline_authorization(self):
        for kind, price in (("unknown",""),("fixed","1550")):
            cfg=self.coupon_form(kind,price,"")
            data=self.d.command(cfg)
            self.assertTrue(data["coupons"]["2"]["manual"])
            self.assertFalse(data["conflicts"])
            with self.assertRaisesRegex(ValueError, "仅人工核价"):
                self.d.command(dict(action="arm",revision=data["revision"],read_id=data["read_id"],
                                    verified=True,card_epoch=data["card_epoch"]))
        auto=self.coupon_form("coupon")
        auto.pop("coupon_checks")
        data=self.d.command(auto)
        self.assertFalse(data["conflicts"])
        self.assertIn("券后1450",self.d.command(dict(action="plan",revision=data["revision"],text="2号多少钱"))["plan"])
        self.assertFalse(self.bridge.calls)

    def test_queue_link_variants_short_answer_and_resume(self):
        self.arm()
        self.p.set_loop(True)
        self.emit("我要3号链接，它有多重？", "麻烦讲讲3号", "想看2号", "想看2号")
        self.assertEqual(self.d.status()["queue"], [3, 2])
        self.step()
        self.assertEqual(self.bridge.calls, [3])
        self.assertEqual(self.output.sku, "")
        self.assertEqual(store.pending_count(), 0)
        self.step()
        self.assertEqual(store.room_card("rehearsal")["sku"], "BAGONE")
        self.assertEqual(store.pending_count(), 0)
        self.output.ok = False
        self.step(2)
        self.assertEqual(self.output.sku, "BAGTWO")
        self.assertEqual(store.pending_count(), 0)
        self.output.ok = True
        self.step()
        texts = self.play()
        self.assertIn("标准款2199元", texts[0])
        self.assertIn("9.5", texts[1])
        self.assertEqual(texts[-1], "乙的共同卖点。")
        self.t += 28
        self.step()
        self.assertEqual(self.bridge.calls, [3])
        self.t += 2
        self.step(4)
        texts = self.play()
        self.assertIn("双电池套餐1450元", texts[0])
        self.assertNotIn("1280", "".join(texts))
        self.assertEqual(texts[-1], "甲的共同卖点。")
        gen = self.output.gen
        self.t += 30
        self.step(4)
        self.assertEqual(self.bridge.calls, [3, 2, 1])
        self.assertEqual(self.output.gen, gen)
        self.assertEqual(self.d.phase, "idle")
        self.assertEqual(store.script_index(), 4)
        self.assertTrue(self.p.loop)
        self.assertFalse(self.p.spotlight)
        self.p._auto_fill()
        self.assertIn("第4段", self.p._claim_next()["text"])

    def test_ask_price_or_compare_does_not_switch(self):
        self.arm()
        self.emit("3号多少钱", "1号和2号哪个好", "3号多重", "想看7号")
        self.step(3)
        self.assertEqual(self.bridge.calls, [])
        answers = [row["text"] for row in store.queue_snapshot()]
        self.assertTrue(any("2199" in x for x in answers), answers)
        self.assertTrue(any("1280" in x and "1450" in x for x in answers), answers)
        self.assertTrue(any("9.5" in x for x in answers), answers)
        self.assertFalse(self.d.queue)

    def test_price_is_scoped_to_active_variant_even_in_primary_model_mode(self):
        self.arm()
        store.config_update({"llm": {"enabled": True, "mode": "primary"}})
        with patch.object(web, "_build_reply", wraps=web._build_reply) as build, \
                patch.object(web.realtime.MODEL, "call", side_effect=AssertionError("不得向模型提交已核对的报价")) as model:
            self.emit("多少钱", "3号多重")
            self.assertEqual(build.call_count, 2)
            model.assert_not_called()
        lines = [v["text"] for v in store.queue_snapshot()]
        self.assertTrue(any("1280" in line and "1450" not in line for line in lines))
        self.assertTrue(any("9.5" in line for line in lines))
        self.assertFalse(self.bridge.calls)

    def test_source_and_stage_lifetime(self):
        self.arm()
        self.assertEqual(self.d.on_request("wrong", self.feed.epoch, "invalid", "我要3号", "", self.t)["state"], "silent")
        self.assertEqual(self.d.on_request(self.token, self.feed.epoch, "history", "我要3号", "", 0)["state"], "silent")
        self.assertFalse(self.d.queue)
        self.emit("我要3号")
        store.stage_set(sessionid="1", epoch=3, state="live", lease_id="new")
        with self.assertRaisesRegex(ValueError, "画面"):
            self.d.step()
        self.assertFalse(self.bridge.calls)

    def test_clear_before_action_and_emergency_recovery_do_not_replay(self):
        self.arm()
        self.emit("讲讲三号", "想看2号")
        web._playout({"action": "clear_queue"})
        self.step()
        self.assertFalse(self.bridge.calls)
        self.emit("讲讲3号")
        self.step()
        self.assertEqual(self.bridge.calls, [3])
        web._playout({"action": "estop"})
        web._playout({"action": "resume"})
        self.step(6)
        self.assertFalse(self.d.armed)
        self.assertEqual(self.bridge.calls, [3])
        self.assertIsNone(store.switch_active("rehearsal"))
        self.assertFalse(store.pending_count())

    def test_no_matching_video_ack_no_price(self):
        self.arm()
        self.emit("讲讲三号")
        self.step(3)
        self.assertEqual(self.d.phase, "video")
        self.output.ok = False
        self.t += 9
        with self.assertRaisesRegex(ValueError, "画面回执"):
            self.d.step()
        self.assertEqual(store.pending_count(), 0)
        self.assertFalse(self.d.ready(store.room_card("rehearsal")))

    def test_user_can_take_over_manually_without_platform_click(self):
        self.arm()
        self.d.disable()
        msg = dict(action="manual", revision=1, number=3, evidence="本人手机确认", verified=True,
                   card_id="product-3", card_epoch=store.room_card("rehearsal")["card_epoch"])
        with self.assertRaises(ValueError):
            self.d.command(dict(msg, verified=False))
        self.d.command(msg)
        self.assertEqual(store.room_card("rehearsal")["confirmation_kind"], "manual")
        self.assertEqual(self.output.sku, "BAGTWO")
        self.assertFalse(self.bridge.calls)
        self.assertFalse(self.d.armed)

    def test_manual_simulated_comment_never_switches(self):
        self.arm()
        web.answer_comment(dict(source="wxlive", event_id="channels:fake", room_id="rehearsal", text="讲讲3号"))
        self.step()
        self.assertFalse(self.d.queue or self.bridge.calls)
        self.assertEqual(web._set_card({"sku": "A11"})[0], 409)
        self.assertEqual(web._switch_create({"request_id": "shop:fake"})[0], 400)

    def test_only_verified_bindings_and_current_revision(self):
        proof = self.d.command({"action": "read"})
        arg = dict(action="arm", revision=1, card_epoch=1, read_id=proof["read_id"], verified=True)
        for patch_data in ({"read_id": ""}, {"revision": 0}, {"verified": False}, {"card_epoch": 2}):
            with self.assertRaises(ValueError):
                self.d.command(dict(arg, **patch_data))
            self.assertFalse(self.d.armed)
        self.bridge.rows[3]["price"] = "2200"
        with self.assertRaises(ValueError):
            self.d.command(arg)
        new = self.d.command({"action": "read"})
        with self.assertRaisesRegex(ValueError, "价格"):
            self.d.command(dict(arg, read_id=new["read_id"]))
        self.assertFalse(self.bridge.calls)
        self.assertEqual(store.room_card("rehearsal")["card_epoch"], 1)

    def test_settings_validate_shared_quotes_and_plan(self):
        original = config()
        self.assertEqual(len(self.d.cfg["talks"]), 2)
        for case in ("duplicate", "price", "script", "duration"):
            obj = copy.deepcopy(original)
            if case == "duplicate":
                obj["links"][1]["number"] = 1
            elif case == "price":
                obj["links"][0]["quote"] = "单电池180元"
            elif case == "script":
                obj["talks"]["BAGONE"] = "今天拍1号链接，999元"
            else:
                obj["seconds"] = 1
            with self.assertRaises(ValueError):
                self.d.command(obj)
        self.assertEqual(links.read()["revision"], 1)
        for text, take in [("讲讲三号", True), ("3号多重", False), ("4号多少钱", False)]:
            plan = self.d.command(dict(action="plan", text=text, revision=1))
            self.assertEqual(plan["switch"], take)
        self.assertFalse(self.bridge.calls)
        self.assertEqual(store.pending_count(), 0)

    def test_no_card_confirmation_stops_with_unknown_card(self):
        self.arm()
        self.bridge.auto = False
        self.emit("我要3号")
        self.step(3)
        self.assertEqual(self.bridge.calls, [3])
        self.assertEqual(store.pending_count(), 0)
        self.t += 11
        with self.assertRaisesRegex(ValueError, "超时"):
            self.step()
        self.d.disable("等待超时", failed=True)
        self.assertEqual(self.d.phase, "attention")
        self.assertFalse(self.d.armed)
        self.assertFalse(self.p.loop)
        self.assertFalse(self.p.spotlight)
        self.assertIsNone(store.switch_active("rehearsal"))
        self.assertEqual(store.room_card("rehearsal")["platform_state"], "unknown")
        self.assertEqual(self.output.sku, "")
        self.assertEqual(self.bridge.calls, [3])

    def test_same_link_does_not_click_and_loop_off_is_preserved(self):
        self.arm()
        self.emit("讲讲一号链接")
        self.step(2)
        self.play()
        self.t += 30
        self.step()
        self.assertFalse(self.bridge.calls)
        self.assertEqual(store.script_index(), 4)
        self.assertFalse(self.p.loop)

    def test_reorder_or_new_session_prevents_click(self):
        self.arm()
        self.emit("讲讲三号")
        self.bridge.rows[3]["title"] = "样例丙"
        self.t += 2
        with self.assertRaises(ValueError):
            self.step()
        self.assertFalse(self.bridge.calls)
        self.feed.receive(self.token, dict(state="feed", live="room-2", comments=[]))
        with self.assertRaisesRegex(ValueError, "场次"):
            self.step()
        self.assertFalse(self.d.ready(store.room_card("rehearsal")))
        self.assertFalse(self.bridge.calls)

    def test_operator_stop_and_restart_do_not_rearm(self):
        self.arm()
        self.emit("我要3号")
        self.step()
        self.p.emergency_stop()
        with self.assertRaises(ValueError):
            self.step()
        self.assertFalse(store.pending_count())
        store.recover_playout()
        self.assertEqual(store.room_card("rehearsal")["platform_state"], "unknown")
        self.assertIsNone(store.switch_active("rehearsal"))
        self.assertFalse(self.d.ready(store.room_card("rehearsal")))


def ui_server():
    from contextlib import ExitStack
    from http.server import ThreadingHTTPServer
    with ExitStack() as stack:
        tmp = Path(stack.enter_context(tempfile.TemporaryDirectory()))
        stack.enter_context(patch.object(store, "DB_PATH", tmp / "fixture.db"))
        stack.enter_context(patch.object(store, "LEGACY_DB", tmp / "absent"))
        seed()
        clips = scenery.default_folder()
        (clips / "骑行").mkdir(parents=True)
        for rel in ("正面演示.mp4", "骑行/背面演示.mov", "骑行/试用2.MP4", "说明.txt"):
            (clips / rel).touch()
        engine, probe = Mock(), Mock()
        probe.status.return_value = {"engine_reachable": True, "engine_speaking": False, "transport": "virtualcam"}
        p, feed, fake = playout.Playout(engine), collector.FEED, Shop()
        feed.active, feed.live, feed.phase, feed.packet = "fixture", "only-here", "online", time.time()
        director = showcase.Director(p, feed, Output(), fake, web._shop_reply)
        if "--replies" in sys.argv:
            store.set_field("BAGONE","cert","电池有三 C 认证",source_quote="随箱电池有三 C 认证")
            for code, watts in (("BAGONE","93.6"), ("BAGTWO","88")):
                store.set_field(code,"battery",watts,"瓦时",source_quote="电池能量"+watts+"瓦时")
                store.set_field(code,"detach","可以拆下",source_quote="这块电池可以拆下")
            question = "主播这个行李箱确定可以上飞机是吗"
            store.config_update({"interaction":{"presets":{"BAGONE":[
                {"questions":["能上飞机吗","能登机吗","可不可以托运"],"answer":"出行前请向航司核对。"}]}}})
            decision = web._preview({"text":question})[1]
            msg = store.inbox_insert("manual",web.ROOM,"demo-question",question)
            utt = store.utterance_add("answer",decision["spoken"],sku="BAGONE")
            store.utterance_state(utt["id"],"played")
            store.inbox_provider(msg["id"],"rules")
            store.inbox_mark(msg["id"],"answered","airline_partial","BAGONE","airline",utt["id"])
        if "--expired" in sys.argv:
            import json
            stack.enter_context(patch.object(store, "today", return_value="2026-12-30"))
            director.command(config())
            def make_expired(conn):
                conn.execute("UPDATE fact SET valid_to='2027-01-31' WHERE sku='BAGTWO' AND field='price'")
                conn.execute("UPDATE meta SET value=? WHERE key='script_review:BAGTWO'",
                             (json.dumps({"version":1,"until":"2026-12-29"}),))
            store.tx(make_expired)
            director.items = links.catalog()
        if "--coupon" in sys.argv:
            fake.rows[1].update(priceKind="fixed")
            fake.rows[2].update(priceKind="pair",originalPrice="1550")
            fake.rows.pop(3)
            old = config()
            old["links"] = [dict(old["links"][0],number=2,product_id="ID1")]
            director.command(old)
        stack.callback(director.close)
        web.STATE = SimpleNamespace(playout=p, dashboard_probe=probe, shop=director)
        web.OPERATOR_PASSWORD = "showcase-ui-test"
        server = stack.enter_context(ThreadingHTTPServer(("127.0.0.1", 0), web.Handler))
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        print(server.server_port, flush=True)
        try:
            sys.stdin.readline()
        finally:
            server.shutdown()
            thread.join(2)
        engine.speak_audio.assert_not_called()
        engine.human.assert_not_called()
        assert not fake.calls


if __name__ == "__main__":
    if "--serve-ui" in sys.argv:
        ui_server()
    else:
        unittest.main()
