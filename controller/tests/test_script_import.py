"""话术导入的离线回归。全部测试在隔离数据库和模拟模型上运行。"""
from contextlib import ExitStack
from http.server import ThreadingHTTPServer
import json
import os
from pathlib import Path
import sys
import tempfile
import threading
import time
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
with patch.dict(os.environ, CTL_TOKEN="import-ui-test"):
    from ctl import interaction, llm, playout, script_import as imp, store, web

SAMPLE = "大家好，给大家介绍云朵旅行箱。箱子净重6.8公斤，容量25升。标准款699元，套装799元。谢谢大家！"
FIXTURE = [
    {"field": "weight", "value": "6.8", "unit": "公斤", "quote": "箱子净重6.8公斤",
     "questions": ["箱子多重", "净重多少"]},
    {"field": "capacity", "value": "25", "unit": "升", "quote": "容量25升", "questions": ["多少升"]},
    {"field": "price", "value": "699", "quote": "标准款699元", "questions": ["标准款多少钱"]},
    {"field": "price", "value": "799", "quote": "套装799元"},
]
FAKE = {"model": "offline-test", "base_url": "https://model.invalid/v1", "api_key": "hidden-demo-key",
        "system_prompt": "hidden-demo-prompt", "enabled": False}


def fake_post(cfg, messages, **kwargs):
    body = json.loads(messages[1]["content"])
    text = "".join(row[1] for row in body["sentences"])
    if "慢请求" in text:
        time.sleep(1.8)
    if "接口异常" in text:
        raise llm.LLMError("HTTP 503 hidden-demo-key")
    if "格式异常" in text:
        return "不能解析的测试结果"
    ends = sorted({min(2, len(body["sentences"])), len(body["sentences"])})
    facts = [row for row in FIXTURE if row["quote"] in text]
    return json.dumps({"name": "云朵旅行箱", "ends": ends, "facts": facts}, ensure_ascii=False)


def sandbox(stack):
    tmp = Path(stack.enter_context(tempfile.TemporaryDirectory()))
    for obj, key, value in (
            (store, "DB_PATH", tmp/"isolated.db"), (store, "LEGACY_DB", tmp/"absent.db"),
            (store, "DATA", tmp), (web, "STATE", None), (web, "MODE", "rehearsal"),
            (web, "ROOM", "rehearsal"), (web, "CARD_MODE", "mock"), (imp, "_jobs", {})):
        stack.enter_context(patch.object(obj, key, value))
    model = stack.enter_context(patch.object(llm, "_post", side_effect=fake_post))
    store.init()
    store.set_room_card("rehearsal", "A09", "mock-A09", 1, "confirmed", "mock")
    store.config_update({"llm": FAKE, "interaction": {"scope": "simple", "revision": 7, "presets": {
        "A09": [{"questions": ["之前的话术"], "answer": "不应改变"}]}}})
    return model


class ImportTest(unittest.TestCase):
    def setUp(self):
        self.model = sandbox(self.enterContext(ExitStack()))
        self.version = store.catalog_version()
        self.original = store.scripts()

    def payload(self, source=SAMPLE, **changes):
        return {"mode": "new", "name": "云朵旅行箱", "source": source, "body": source,
                "expected_version": store.catalog_version(), **changes}

    def test_full_script_is_ordered_and_does_not_expose_other_content(self):
        raw = (SAMPLE + "\\\r\n") * 115 + "最后一个数字是123.45元。"
        result = imp.prepare(raw, cfg=FAKE)
        self.assertEqual("".join(result["texts"]), raw.replace("\\\r\n", ""))
        self.assertLessEqual(max(map(len, result["texts"])), 120)
        self.assertEqual(result["name"], "云朵旅行箱")
        self.assertGreater(self.model.call_count, 1)
        for call in self.model.call_args_list:
            self.assertEqual(call.args[0]["api_key"], "hidden-demo-key")
            user = json.loads(call.args[1][1]["content"])
            self.assertEqual(set(user), {"sentences", "name_hint"})
            self.assertNotIn("hidden-demo", str(call.args[1]))
            self.assertNotIn("之前的话术", str(call.args[1]))
        self.assertEqual(len(result["facts"]), 4)
        self.assertEqual(result["facts"][2]["value"], "标准款699元")
        self.assertEqual(result["facts"][2]["questions"], [])
        self.assertEqual(store.catalog_version(), self.version)
        self.assertEqual(store.scripts(), self.original)

    def test_local_and_bad_model_retain_every_line(self):
        source = "开头！“真的吗？”\n" + "文" * 118 + "1234.56元。" + "后" * 3750 + "重复。\n重复。"
        out = imp.start({"method": "local", "source": source})[1]["preview"]
        self.assertEqual("".join(out["texts"]), source.replace("\n", ""))
        self.assertTrue(any("1234.56" in t for t in out["texts"]))
        self.model.assert_not_called()
        for s in ["", "\r\n ", "过" * 60001, "\x00"]:
            with self.assertRaises(ValueError):
                imp.prepare(s)
        with self.assertRaisesRegex(ValueError, "分段标记"):
            imp.prepare("格式异常", cfg=FAKE)
        with self.assertRaisesRegex(ValueError, "HTTP 503") as cm:
            imp.prepare("接口异常", cfg=FAKE)
        self.assertNotIn("hidden-demo", str(cm.exception))

    def test_invalid_model_output_cannot_rewrite_script_or_add_false_claims(self):
        bad = [{"field": "load", "value": "8", "unit": "公斤", "quote": "箱子净重6.8公斤"},
               {"field": "weight", "value": "6.8", "unit": "公斤", "quote": "净重6.8公斤"},
               {"field": "weight", "value": "7", "unit": "公斤", "quote": "另外有重量7公斤"},
               {"field": "brand", "value": "未知", "quote": "不存在的描述"}, None, {"field": []}]
        raw = SAMPLE + "另外有重量7公斤。"
        self.model.side_effect = None
        self.model.return_value = json.dumps({"name": "虚构的名字", "ends": [1],
                                              "texts": ["篡改正文"], "facts": bad})
        preview = imp.prepare(raw, cfg=FAKE)
        self.assertEqual(preview["facts"], [])
        self.assertEqual(preview["name"], "")
        self.assertEqual("".join(preview["texts"]), raw)
        self.assertGreater(preview["skipped"], 0)

    def test_permanent_import_has_separate_price_expiry(self):
        payload = self.payload(facts=FIXTURE, facts_checked=True, approved=True, approved_permanent=True)
        for changes in ({}, dict(approved=False), dict(approved_until="2099-01-01"),
                        dict(fact_until="2001-01-01")):
            with self.assertRaises(ValueError):
                web._save_import({**payload, **changes})
        self.assertEqual(store.catalog_version(), self.version)
        sku = web._save_import(dict(payload, fact_until="2099-01-01"))[1]["sku"]
        self.assertTrue(store.script_review(sku)["permanent"])
        self.assertEqual(store.fact_map(sku)["price"]["valid_to"], "2099-01-01")
        with patch.object(store, "today", return_value="2099-01-02"):
            self.assertTrue(store.script_ready(sku, "live"))
            self.assertNotIn("price", store.fact_map(sku))

    def test_atomic_new_product_review_presets_expiry_and_history(self):
        cfg = store.config()
        card = store.room_card(web.ROOM)
        payload = self.payload(facts=FIXTURE, facts_checked=True, approved=True,
                               approved_until="2099-01-01", presets=True)
        result = web._save_import(payload)[1]
        sku = result["sku"]
        self.assertEqual((result["facts"], result["presets"]), (3, 2))
        self.assertTrue(store.script_ready(sku, "live"))
        self.assertEqual(store.fact_map(sku)["price"]["value"], "标准款699元，套装799元")
        self.assertEqual(store.fact_map(sku)["price"]["valid_to"], "2099-01-01")
        self.assertEqual(len(store.q("SELECT * FROM fact_history WHERE sku=?", (sku,))), 3)
        self.assertEqual(store.scripts()[:-1], self.original)
        self.assertEqual(store.room_card(web.ROOM), card)
        self.assertFalse(store.loop_flag())
        self.assertEqual(imp.original({"sku": sku})[1]["source"], SAMPLE)
        self.assertNotIn(SAMPLE, str([dict(r) for r in store.q("select * from audit")]))
        new = store.config()
        self.assertEqual(new["llm"], cfg["llm"])
        self.assertEqual(new["interaction"]["presets"]["A09"], cfg["interaction"]["presets"]["A09"])
        self.assertEqual(new["interaction"]["scope"], "simple")
        self.assertEqual(new["interaction"]["revision"], 8)
        store.set_room_card(web.ROOM, sku, "mock-card", 2, "confirmed", "mock")
        self.assertEqual(interaction.resolve("箱子多重", web.ctx_for(web.ROOM), new)["reason"], "preset")
        self.assertIn("799元", interaction.resolve("多少钱", web.ctx_for(web.ROOM), new)["spoken"])
        with patch.object(store, "today", return_value="2099-01-02"):
            self.assertFalse(store.script_ready(sku, "live"))
            self.assertNotIn("price", store.fact_map(sku))
            self.assertNotIn("799", interaction.resolve("多少钱", web.ctx_for(web.ROOM), new)["spoken"])

    def test_trash_round_trip_keeps_data_and_blocks_stale_editors(self):
        player = playout.Playout(Mock())
        self.enterContext(patch.object(web, "STATE", SimpleNamespace(playout=player)))
        sku = web._save_import(self.payload(facts=FIXTURE, facts_checked=True, approved=True,
                                           approved_until="2099-01-01", presets=True))[1]["sku"]
        old = web._catalog()[1]
        original = next(p for p in old["products"] if p["sku"] == sku)
        saved = store.config()["interaction"]["presets"][sku]
        delete = web.ROUTES_POST["/v1/catalog/products/delete"]
        restore = web.ROUTES_POST["/v1/catalog/products/restore"]
        payload = dict(sku=sku, expected_version=old["version"], confirmed=True)
        for changes in (dict(confirmed=False), dict(sku="A09"), dict(expected_version=False),
                        dict(sku="UNKNOWN"), dict(expected_version=old["version"]-1)):
            with self.assertRaises(ValueError):
                delete({**payload, **changes})
        self.assertEqual(web._catalog()[1], old)
        self.assertEqual(delete(payload)[0], 200)
        store.init()
        cat = web._catalog()[1]
        self.assertEqual([p["sku"] for p in cat["trash"]], [sku])
        self.assertEqual(store.stats()["products"], len(old["products"])-1)
        self.assertEqual(cat["scripts"], self.original)
        self.assertFalse(store.facts(sku))
        self.assertFalse(store.script_review(sku))
        self.assertEqual(imp.original({"sku": sku})[0], 404)
        self.assertNotIn(sku, web.ctx_for(web.ROOM)["facts"])
        self.assertEqual(web._check_product(sku)[0], 400)
        self.assertFalse(any(item["sku"]==sku for item in player._scripts))
        with self.assertRaises(ValueError):
            store.upsert_product(sku, "另一个商品")
        with self.assertRaises(ValueError):
            store.set_field(sku,"weight","4","kg",source_quote="净重4kg")
        with self.assertRaises(ValueError):
            store.set_scripts([dict(sku=sku, text="旧标签页提交")], sku_only=sku)
        with self.assertRaises(ValueError):
            imp.save(self.payload(mode="append", sku=sku))
        with self.assertRaises(ValueError):
            restore(payload)
        self.assertEqual(restore({**payload, "expected_version":cat["version"]})[0], 200)
        restored = web._catalog()[1]
        self.assertFalse(restored["trash"])
        product = next(p for p in restored["products"] if p["sku"] == sku)
        self.assertEqual({**product,"updated_at":original["updated_at"]},original)
        self.assertEqual(player._scripts,old["scripts"])
        self.assertEqual(imp.original({"sku":sku})[1]["source"],SAMPLE)
        self.assertEqual(store.config()["interaction"]["presets"][sku],saved)
        with patch.object(store, "today", return_value="2099-01-02"):
            self.assertFalse(store.script_ready(sku,"live"))

    def test_recycle_rejects_queued_and_switching_product(self):
        utterance = store.utterance_add("answer", "测试", sku="A11")
        with self.assertRaisesRegex(ValueError,"待播"):
            store.recycle_product("A11", self.version)
        store.utterance_state(utterance["id"], "played")
        store.switch_create(web.ROOM, "A09", "A11", "test-swap", 1)
        with self.assertRaisesRegex(ValueError,"正在切换"):
            store.recycle_product("A11", self.version)
        self.assertEqual(store.catalog_version(), self.version)
        self.assertFalse(store.deleted_products())

    def test_conflict_duplicate_and_unconfirmed_edits_no_writes(self):
        for changes in ({"expected_version": self.version-1}, {"sku": "a09"}, {"sku": "bad sku"},
                        {"mode": "replace", "sku": "A09"}, {"body": "缺少原文"},
                        {"facts": FIXTURE}, {"facts": FIXTURE, "facts_checked": True},
                        {"approved": True}, {"approved": True, "approved_until": "2000-01-01"},
                        {"facts_checked": True, "facts": [dict(FIXTURE[0], value="100")]}):
            with self.subTest(changes=changes), self.assertRaises(ValueError):
                imp.save(self.payload(**changes))
        self.assertEqual(self.version, store.catalog_version())
        self.assertEqual(self.original, store.scripts())
        self.assertEqual(len(store.products()), 3)
        first = self.payload()
        imp.save(first)
        with self.assertRaisesRegex(ValueError, "已更新"):
            imp.save(first)
        with self.assertRaisesRegex(ValueError, "同名"):
            imp.save(self.payload())
        self.assertEqual(len(store.products()), 4)

    def test_no_static_preset_can_retain_a_misclassified_offer(self):
        for text in ("套餐价格499元", "电池保修一年", "可以七天退货"):
            with self.subTest(text=text), self.assertRaises(ValueError):
                imp.save(self.payload(text, presets=True, facts_checked=True,
                                      facts=[{"field": "options", "value": text, "quote": text,
                                              "questions": ["套餐怎么选"]}]))
        self.assertEqual(store.catalog_version(), self.version)

    def test_failure_rolls_back_product_facts_settings_audit_and_scripts(self):
        before = {t: [tuple(r) for r in store.q("SELECT * FROM "+t)]
                  for t in ("product", "fact", "fact_history", "meta", "audit", "room_card")}
        with patch.object(store, "set_scripts", side_effect=ValueError("模拟中途失败")), self.assertRaises(ValueError):
            imp.save(self.payload(facts=FIXTURE, facts_checked=True, approved=True,
                                  approved_until="2099-01-01", presets=True))
        for table, rows in before.items():
            self.assertEqual([tuple(r) for r in store.q("SELECT * FROM "+table)], rows, table)

    def test_append_replace_and_previous_copy(self):
        sku = imp.save(self.payload(sku="DEMO1", approved=True, approved_until="2099-01-01"))["sku"]
        new = "追加一段。"
        imp.save(self.payload(new, mode="append", sku=sku))
        self.assertFalse(store.script_ready(sku, "live"))
        self.assertEqual(imp.original({"sku": sku})[1]["previous"], [SAMPLE])
        with self.assertRaisesRegex(ValueError, "重复追加"):
            imp.save(self.payload(new, mode="append", sku=sku))
        imp.save(self.payload("替换内容。", sku=sku, mode="replace", replace_confirmed=True))
        record = imp.original({"sku": sku})[1]
        self.assertEqual(record["previous"], [SAMPLE, new])
        self.assertEqual(record["source"], "替换内容。")
        self.assertEqual(store.scripts(), self.original + [{"sku": sku, "text": "替换内容。"}])

    def test_importing_another_product_keeps_active_long_paragraph_cursor(self):
        parts = ["原稿" * 33 + str(i) for i in range(5)]
        store.set_scripts([{"sku": "A09", "text": t} for t in parts], sku_only="A09")
        store.stage_set(sessionid="fake", state="live", epoch=1, lease_id="test")
        engine = Mock()
        engine.sessions.return_value = ["fake"]
        engine.speaking.return_value = False
        player = playout.Playout(engine)
        web.STATE = SimpleNamespace(playout=player)
        player._script_audio = Mock(return_value=(b"stub", 1))
        player._wait_speaking = Mock(return_value=True)
        player.set_loop(True)
        store.script_index_set(2)
        player._auto_fill()
        row = player._claim_next()
        self.assertEqual(row["text"], parts[2])
        def create_other(*args, **kwargs):
            web._save_import(self.payload())
            self.assertEqual(player.current["id"], row["id"])
            return True
        player._wait_quiet = create_other
        player._play(row)
        self.assertEqual(store.script_index(), 3)
        self.assertTrue(player.loop)
        player._auto_fill()
        self.assertEqual(player._claim_next()["text"], parts[3])

    def test_job_configuration_pin_cancellation_and_no_stale_write(self):
        info = web._catalog()[1]["import_model"]
        self.assertNotIn("hidden-demo", json.dumps(info))
        args = {"source": "新" * 8000, "method": "ai", "model_ref": info["ref"]}
        self.assertEqual(imp.start({**args, "model_ref": "changed"})[0], 409)
        self.model.assert_not_called()
        entered, release, finished = threading.Event(), threading.Event(), threading.Event()
        def respond(*a, **kw):
            entered.set()
            release.wait(4)
            finished.set()
            return fake_post(*a, **kw)
        self.model.side_effect = respond
        job = imp.start(args)[1]
        try:
            self.assertTrue(entered.wait(2))
            self.assertEqual(imp.start(args)[0], 409)
            self.assertEqual(imp.poll(job)[1]["state"], "working")
            self.assertEqual(imp.poll({**job, "cancel": True})[1]["state"], "canceled")
        finally:
            release.set()
        self.assertTrue(finished.wait(2))
        self.assertEqual(imp.poll(job)[0], 404)
        self.assertEqual(self.model.call_count, 1)
        self.assertEqual(store.catalog_version(), self.version)


def ui_server():
    with ExitStack() as stack:
        sandbox(stack)
        engine = Mock()
        probe = Mock()
        probe.status.return_value = {"engine_reachable": False, "engine_speaking": False, "transport": "virtualcam"}
        web.STATE = SimpleNamespace(playout=playout.Playout(engine), dashboard_probe=probe)
        web.OPERATOR_PASSWORD = "import-ui-test"
        server = stack.enter_context(ThreadingHTTPServer(("127.0.0.1", 0), web.Handler))
        worker = threading.Thread(target=server.serve_forever, daemon=True)
        worker.start()
        print(server.server_port, flush=True)
        try:
            sys.stdin.readline()
        finally:
            server.shutdown()
            worker.join(2)
        engine.speak_audio.assert_not_called()
        engine.human.assert_not_called()
        assert not store.loop_flag() and store.room_card(web.ROOM)["sku"] == "A09"


if __name__ == "__main__":
    if "--serve-ui" in sys.argv:
        ui_server()
    else:
        unittest.main()
