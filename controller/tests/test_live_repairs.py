"""离线回归：结构化评论、模型插播、音频复用及停止边界。"""
import os
from datetime import datetime, timedelta
from pathlib import Path
import queue
import sys
import tempfile
import threading
import time
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
with patch.dict(os.environ, CTL_TOKEN="offline-only"):
    from ctl import danmaku, edge_tts, llm, playout, qa, store, web


def incoming(room, text, current=None):
    store.config_update({"break_in": {"wait_ready": True}})
    return web._wxlive_comment(room, text, "观众", str(time.monotonic_ns()), current=current)


class QuickReplyTest(unittest.TestCase):
    def post(self, model, *errors):
        import json
        from io import BytesIO
        result = BytesIO(json.dumps({"choices": [{"message": {"content": "合成回答"}}]}).encode())
        cfg = {"model": model, "base_url": "https://example.invalid/v1"}
        with patch.object(llm.urllib.request, "urlopen", side_effect=[*errors, result]) as opened:
            self.assertEqual(llm._post(cfg, []), "合成回答")
        return [json.loads(call.args[0].data) for call in opened.call_args_list]

    def test_flash_fast_mode_only_for_matched_model(self):
        for model in ["deepseek-v4.1-flash", "vendor/deepseek-v4.1-flash-1214"]:
            self.assertEqual(self.post(model)[0]["thinking"], {"type": "disabled"})
        for model in ["other", "deepseek-v4.1-flash-other"]:
            self.assertNotIn("thinking", self.post(model)[0])

    def test_only_explicit_incompatibility_is_retried(self):
        from io import BytesIO
        def reject(code, msg):
            return llm.urllib.error.HTTPError("https://example.invalid", code, "", {}, BytesIO(msg))
        model = "deepseek-v4.1-flash"
        for code in (400, 422):
            a, b = self.post(model, reject(code, b"unsupported parameter thinking"))
            self.assertEqual(a.pop("thinking"), {"type": "disabled"})
            self.assertEqual(a, b)
        for code, msg in [(400, b"other error"), (429, b"thinking"), (500, b"thinking")]:
            with self.assertRaises(llm.LLMError):
                self.post(model, reject(code, msg))


class LiveRepairTest(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(self.enterContext(tempfile.TemporaryDirectory()))
        for module, key, val in (
                (store, "DB_PATH", self.tmp / "local.db"),
                (store, "LEGACY_DB", self.tmp / "none.db"),
                (edge_tts, "CACHE", self.tmp / "cache"),
                (edge_tts, "_mem", {}), (web, "ROOM", "rehearsal"),
                (web, "ENGINE_VOICE_FILE", self.tmp / "voice.txt"),
                (web, "MODE", "rehearsal"), (web, "CARD_MODE", "mock")):
            self.enterContext(patch.object(module, key, val))
        self.enterContext(patch.object(edge_tts, "synthesize", side_effect=AssertionError("意外联网合成")))
        self.enterContext(patch.object(llm, "_post", side_effect=AssertionError("意外模型请求")))
        self.enterContext(patch.object(store, "today", return_value="2026-12-20"))
        store.init()
        store.set_scripts([{"sku": "A09", "text": "前段。"}, {"sku": "A09", "text": "后段。"}])
        store.set_room_card("rehearsal", "A09", "mock-A09", 1, "confirmed", "mock")
        store.stage_set(sessionid="0", state="live", epoch=1, lease_id="stage")
        store.config_update({"llm": {"enabled": False},
                             "break_in": {"enabled": True, "soft": False}})
        self.engine = Mock()
        self.engine.sessions.return_value = ["0"]
        self.engine.speaking.return_value = False
        self.p = playout.Playout(self.engine)
        self.p.continuous = True
        self.p.set_loop(True)
        self.enterContext(patch.object(self.p, "_wait_speaking", return_value=True))
        self.enterContext(patch.object(self.p, "_wait_quiet", return_value=True))
        self.enterContext(patch.object(web, "STATE", SimpleNamespace(playout=self.p, engine=self.engine)))

    def _enqueue(self, text="回答"):
        row = store.utterance_add("answer", text, room_id="rehearsal", run_epoch=store.run_state()["run_epoch"])
        return row["id"]

    def _current_script(self):
        row = store.utterance_add("script_batch", "当前讲解")
        store.utterance_state(row["id"], "playing")
        self.p.current = row
        return row["id"]

    def _warm(self, blob=b"cached"):
        path = self.tmp / self.p.voice
        path.write_bytes(blob)
        with patch.object(edge_tts, "synthesize", return_value=(str(path), 5)):
            self.p._warm_once()
        self.assertTrue(self.p.snapshot()["preload_ready"])

    def _long_script(self):
        texts = [heading + "模拟介绍" * 17 + "。" for heading in ("起", "承", "转", "合")]
        web._set_scripts({"sku": "A09", "texts": texts})
        return texts

    def _direct(self, **changes):
        payload = dict(text="这句话请原样说，三号链接呢？", timing="now", room_id="rehearsal",
                       sku="A09", card_epoch=1, session_epoch=1, catalog_version=store.catalog_version(),
                       run_epoch=store.run_state()["run_epoch"])
        return web.ROUTES_POST["/v1/playout/say"]({**payload, **changes})

    def test_direct_uses_exact_operator_text_and_resumes_after_started_segment(self):
        texts = self._long_script()
        store.script_index_set(2)
        p = self.p
        p._auto_fill()
        row = p._claim_next()
        def interrupt(*args, **kwargs):
            self.assertEqual(self._direct()[0], 202)
            return True
        p._wait_quiet.side_effect = interrupt
        with patch.object(p, "_answer_audio", return_value=(b"speech", 1)):
            p._play(row)
        self.assertEqual(store.get_utterance(row["id"])["reason"], "break_in")
        p._wait_quiet.side_effect = None
        direct = p._claim_next()
        self.assertEqual(direct["kind"], "direct")
        p._play(direct)
        self.engine.speak_audio.assert_called_with("0", b"speech", text="这句话请原样说，三号链接呢？")
        self.assertEqual(store.get_utterance(direct["id"])["state"], "played")
        self.assertFalse(store.inbox_recent(1))
        self.assertIsNone(p._claim_next())
        self.assertTrue(p.loop)
        p._auto_fill()
        self.assertEqual(p._claim_next()["text"], texts[3])

    def test_direct_wait_and_loop_off_do_not_interrupt_or_enable_loop(self):
        uid = self._current_script()
        with patch.object(self.p, "_answer_audio", return_value=(b"speech", 1)):
            code, result = self._direct(timing="after")
            self.assertEqual(code, 202)
            self.assertTrue(result["wait"])
            self.assertEqual(store.get_utterance(uid)["state"], "playing")
            self.engine.interrupt.assert_not_called()
            self.p.current = None
            self.p.set_loop(False)
            self.assertEqual(self._direct(text="再说一句")[0], 202)
        for text in ("这句话请原样说，三号链接呢？", "再说一句"):
            item = self.p._claim_next()
            self.assertEqual(item["text"], text)
            self.p._play(item)
        self.assertIsNone(self.p._claim_next())
        self.assertFalse(self.p.loop)

    def test_direct_rechecks_stage_product_audio_pause_and_clear(self):
        uid = self._current_script()
        with patch.object(self.p, "_answer_audio", return_value=(None, None)) as make:
            for args in (dict(text=" "), dict(text="字"*301), dict(timing="invalid"), dict(run_epoch=None)):
                with self.assertRaises(ValueError):
                    self._direct(**args)
            for args in (dict(card_epoch=2), dict(sku="A11"), dict(session_epoch=2), dict(catalog_version=0)):
                self.assertEqual(self._direct(**args)[0], 409)
            self.p.pause()
            self.assertEqual(self._direct()[0], 409)
            make.assert_not_called()
            self.p.resume()
            self.engine.mode = "audio"
            self.assertEqual(self._direct()[0], 503)
            def cleared(text):
                self.p.clear_queue()
                return b"late", 1
            make.side_effect = cleared
            self.assertEqual(self._direct()[0], 409)
        self.assertEqual(store.get_utterance(uid)["state"], "playing")
        self.assertFalse(store.queue_snapshot())
        self.assertFalse(self.p._prepared)

    def test_live_edit_while_playing_remaps_long_paragraphs_and_reloads_next(self):
        texts = self._long_script()
        p = self.p
        store.script_index_set(2)
        p._auto_fill()
        row = p._claim_next()
        self.assertEqual(row["text"], texts[2])
        def edit(*args, **kwargs):
            for index, text in [(0, "前文有调整。" * 42), (3, "新结尾，直接接上。")]:
                data = dict(sku="A09", card_epoch=1, index=index, text=text, expected_version=store.catalog_version())
                self.assertEqual(web.ROUTES_POST["/v1/catalog/scripts/line"](data)[0], 200)
                self.assertEqual(p.script_position("A09", store.script_index()), 2)
                with self.assertRaisesRegex(ValueError, "已有更新"):
                    web._edit_script_line(data)
            return True
        p._wait_quiet.side_effect = edit
        p._play(row)
        self.assertTrue(p.loop)
        self.assertEqual(store.get_utterance(row["id"])["state"], "played")
        self.assertEqual(p.script_position("A09", store.script_index()), 3)
        p._auto_fill()
        self.assertEqual(p._claim_next()["text"], "新结尾，直接接上。")

    def test_long_script_preloads_next_segment_and_wraps_once(self):
        texts = self._long_script()
        p = self.p
        self.engine.mode = "audio"  # 只接收音频的引擎需要先合成首段。
        def while_playing(*args, **kwargs):
            self._warm()
            p._prefetch_once()
            self.assertEqual(p._next_wav["text"], texts[(i + 1) % len(texts)])
            return True
        p._wait_quiet.side_effect = while_playing
        with patch.object(p, "_answer_audio", return_value=(b"first", 1)) as make:
            for i, text in enumerate(texts + texts[:1]):
                p._prefetch_once()
                p._prefetch_once()
                p._auto_fill()
                self.assertEqual(len(store.queue_snapshot()), 1)
                row = p._claim_next()
                self.assertEqual((row["text"], row["kind"]), (text, "script"))
                p._play(row)
                self.assertEqual(store.get_utterance(row["id"])["state"], "played")
                self.assertEqual(store.script_index(), (i + 1) % len(texts))
            make.assert_called_once_with(texts[0])
        self.assertEqual([c.args[1] for c in self.engine.speak_audio.call_args_list],
                         [b"first"] + [b"cached"] * len(texts))
        self.engine.human.assert_not_called()

    def test_failed_audio_write_stops_counter_and_requires_explicit_retry(self):
        texts = self._long_script()
        p = self.p
        self.engine.mode = "audio"
        store.script_index_set(1)
        p._wait_speaking.side_effect = lambda *a, **kw: playout.Playout._wait_speaking(p, *a, **kw)
        p._wait_quiet.side_effect = lambda *a, **kw: playout.Playout._wait_quiet(p, *a, **kw)
        # 引擎正常回报空闲、说话和结束，但硬件一直写不进去。
        self.engine.speaking.side_effect = [False, True, False] * 2
        p.audio_stalled = Mock(side_effect=[False, True, False, False])
        with patch.object(p, "_answer_audio", return_value=(b"pcm", 1)):
            p._auto_fill()
            row = p._claim_next()
            self.assertEqual(row["text"], texts[1])
            p._play(row)
            self.assertEqual(store.get_utterance(row["id"])["state"], "unknown")
            self.assertEqual(store.run_state()["hold_reason"], "audio_stalled")
            self.assertTrue(p.safe_hold and p.paused)
            self.assertFalse(p.loop)
            self.assertIsNone(p.current)
            self.assertIsNone(p._claim_next())
            self.assertEqual(store.script_index(), 1)
            self.engine.interrupt.assert_called_once_with("0")
            p.resume()
            p.set_loop(True)
            p._auto_fill()
            retry = p._claim_next()
            self.assertEqual(retry["text"], row["text"])
            p._play(retry)
            self.assertEqual(store.get_utterance(retry["id"])["state"], "played")
            self.assertEqual(store.script_index(), 2)
            self.assertFalse(p.safe_hold)

    def test_voice_lock_matches_preview_on_cold_script_and_never_uses_windows(self):
        import subprocess
        self._long_script()
        p = self.p
        self.assertTrue(p.voice_locked)
        p._prefetch_once()
        row = p._claim_next()
        with patch.object(edge_tts, "synthesize", side_effect=subprocess.TimeoutExpired(["hidden"], 4)) as synth, \
                patch.object(playout.tts, "local_fallback", side_effect=AssertionError("不能换音色")):
            p._play(row)
            synth.assert_not_called()
            self.assertEqual(p._answer_audio("测试问答"), (None, None))
            synth.assert_called_once()
        self.engine.speak_audio.assert_not_called()
        self.engine.human.assert_called_once()
        self.assertEqual(self.engine.human.call_args.kwargs["voice"], p.voice)
        self.assertEqual(p.snapshot()["last_voice"]["source"], "engine")
        self.assertEqual(store.get_utterance(row["id"])["state"], "played")
        web._voice_preview({})
        self.assertEqual(self.engine.human.call_args.kwargs["voice"], p.voice)

    def test_standard_preview_uses_selection_without_applying_and_reports_locked_offline(self):
        self.engine.mode = "audio"
        self._long_script()
        previous = self.p.voice
        other = "zh-CN-YunxiNeural"
        self.assertNotEqual(previous, other)
        path = self.tmp / "preview.wav"
        path.write_bytes(b"preview")
        with patch.object(edge_tts, "synthesize", return_value=(path, 1)) as make:
            code, result = web._voice_preview({"voice_id": other, "text": "试听示例"})
            self.assertEqual((code, result["played"]), (200, True))
            self.assertEqual(make.call_args.args, ("试听示例", other))
            self.engine.speak_audio.assert_called_once_with("0", b"preview")
        self.assertEqual(self.p.voice, previous)
        self.engine.speak_audio.reset_mock()
        with patch.object(edge_tts, "synthesize", side_effect=edge_tts.EdgeTTSError("offline")), \
                patch.object(playout.tts, "local_fallback") as fallback:
            code, result = web._voice_preview({"voice_id": other})
            self.assertEqual(code, 409)
            self.assertIn("音色已锁定", result["error"])
            fallback.assert_not_called()
            self.engine.speak_audio.assert_not_called()
            self.engine.human.assert_not_called()

    def test_standard_audio_locked_outage_keeps_script_position_until_opt_in(self):
        self.engine.mode = "audio"
        self._long_script()
        p = self.p
        p._prefetch_once()
        row = p._claim_next()
        position = store.script_index()
        with patch.object(edge_tts, "synthesize", side_effect=edge_tts.EdgeTTSError("offline")), \
                patch.object(playout.tts, "local_fallback", return_value=(b"backup", 1)) as fallback:
            p._play(row)
            self.assertTrue(p.paused)
            self.assertEqual(store.script_index(), position)
            self.assertEqual(store.get_utterance(row["id"])["reason"], "voice_unavailable")
            self.assertEqual(p._answer_audio("问答样例"), (None, None))
            fallback.assert_not_called()
            self.engine.speak_audio.assert_not_called()
            self.engine.human.assert_not_called()
            web._voice_select({"voice_id": p.voice, "voice_locked": False})
            self.assertEqual(p._answer_audio("问答样例"), (b"backup", 1))
            fallback.assert_called_once_with("问答样例")
            self.assertEqual(p._voice_source.name, "windows")

    def test_locked_external_does_not_read_edge_cache_or_change_voice_on_failure(self):
        p = self.p
        self._long_script()
        store.config_update({"tts": {"enabled": True, "voice": "same-as-preview"}})
        p._prefetch_once()
        with patch.object(edge_tts, "cached", side_effect=AssertionError("旧缓存")), \
                patch.object(playout.tts, "synthesize", side_effect=playout.tts.TTSError("offline")), \
                patch.object(playout.tts, "local_fallback", side_effect=AssertionError("系统声音")):
            p._warm_once()
            row = p._claim_next()
            p._play(row)
        self.assertTrue(p.paused)
        self.assertEqual(store.get_utterance(row["id"])["reason"], "voice_unavailable")
        self.engine.speak_audio.assert_not_called()
        self.engine.human.assert_not_called()

    def test_voice_lock_can_be_changed_clears_old_prepared_and_persists(self):
        p = self.p
        p._prepared["old"] = ("x", b"system audio", 1, "windows", 0)
        web._voice_select({"voice_id": p.voice, "voice_locked": False})
        self.assertFalse(p.voice_locked)
        self.assertFalse(playout.Playout(self.engine).voice_locked)
        self.assertFalse(p._prepared)
        web._voice_select({"voice_id": p.voice, "voice_locked": True})
        self.assertTrue(p.voice_locked)
        self.assertRaises(ValueError, web._voice_select, {"voice_id": p.voice, "voice_locked": "false"})

    def test_preparation_is_silent_resumes_at_cursor_and_reuses_cached_voice(self):
        p = self.p
        texts = self._long_script()
        store.script_index_set(2)
        p.pause()
        before = store.script_index()
        with patch.object(edge_tts, "cached", side_effect=lambda text, voice: ("already", 1) if text == texts[3] else None), \
                patch.object(edge_tts, "synthesize", return_value=("stub", 1)) as synth:
            self.assertEqual(web._voice_cache({"action": "prepare"})[0], 200)
            deadline = time.monotonic() + 3
            while p.snapshot()["cache_job"].get("running") and time.monotonic() < deadline:
                time.sleep(.01)
            job = p.snapshot()["cache_job"]
            self.assertEqual((job["running"], job["ready"], job["failed"]), (False, 4, 0))
            self.assertEqual([c.args for c in synth.call_args_list], [(texts[i], p.voice) for i in (2, 0, 1)])
        self.assertEqual(before, store.script_index())
        self.assertTrue(p.paused)
        self.assertFalse(store.queue_snapshot())
        self.assertEqual(self.engine.mock_calls, [])
        store.config_update({"tts": {"enabled": True, "voice": "fixed"}})
        self.assertEqual(web._voice_cache({"action": "prepare"})[0], 409)
        with self.assertRaises(ValueError):
            web._voice_cache({"action": "play"})

    def test_cache_cancel_and_voice_change_cannot_prepare_more_segments(self):
        self._long_script()
        p = self.p
        p.pause()
        for action in ("cancel", "change"):
            started, release = threading.Event(), threading.Event()
            def slow(*a, **kw):
                started.set()
                release.wait(2)
                return "stub", 1
            with patch.object(edge_tts, "synthesize", side_effect=slow) as synth:
                self.assertEqual(p.cache_script()[0], 200)
                self.assertTrue(started.wait(2))
                job = p._cache_job
                try:
                    self.assertEqual(p.cache_script()[0], 409)
                    if action == "cancel":
                        self.assertEqual(web._voice_cache({"action": "cancel"})[0], 200)
                    else:
                        p.set_voice("different")
                finally:
                    release.set()
                deadline = time.monotonic() + 3
                while job["running"] and time.monotonic() < deadline:
                    time.sleep(.01)
                self.assertFalse(job["running"])
                self.assertEqual(synth.call_count, 1)
                self.assertEqual(p.snapshot()["cache_job"], {})
        self.assertEqual(self.engine.mock_calls, [])

    def test_voice_preview_uses_unsaved_picker_without_activating_it(self):
        p = self.p
        choice = "zh-CN-YunxiNeural"
        old = p.voice
        self.assertNotEqual(old, choice)
        self.assertEqual(web._voice_preview({"text":"测试文本", "voice_id":choice})[0], 200)
        self.assertEqual(self.engine.human.call_args.kwargs["voice"], choice)
        self.assertEqual(p.voice, old)
        self.assertEqual(store.config()["voice_id"], old)
        with self.assertRaises(ValueError):
            web._voice_preview({"voice_id":"bad/voice"})

    def test_long_script_resumes_next_only_after_segment_started(self):
        texts = self._long_script()
        p = self.p
        def interrupt(*args, **kwargs):
            with p.preparing_answer(soft=False):
                self._enqueue()
            return True
        with patch.object(p, "_answer_audio", return_value=(b"stub", 1)):
            for started, wait in [(False, p._wait_speaking), (True, p._wait_quiet)]:
                store.script_index_set(2)
                p._auto_fill()
                row = p._claim_next()
                self.assertEqual(row["text"], texts[2])
                wait.side_effect = interrupt
                p._play(row)
                wait.side_effect = None
                self.assertEqual(store.get_utterance(row["id"])["reason"], "break_in")
                answer = p._claim_next()
                self.assertEqual(answer["kind"], "answer")
                p._play(answer)
                self.assertIsNone(p._claim_next())
                p._auto_fill()
                following = p._claim_next()
                self.assertEqual(following["text"], texts[3 if started else 2])
                p._play(following)
        self.assertTrue(p.loop)
        self.assertFalse(p.safe_hold)

    def test_long_single_paragraph_and_edit_keep_position_consistent(self):
        number = "12345.60"
        long_text = "甲" * 125 + number + "元。" + "乙" * 131 + "。"
        parts = playout._long_scripts([{"sku": "A09", "text": long_text}])["A09"]
        self.assertEqual("".join(parts), long_text)
        self.assertTrue(any(number in item for item in parts))
        self.assertLessEqual(max(map(len, parts)), 128)
        texts = self._long_script()
        self.p.continuous = False
        store.script_index_set(2)
        self.p._auto_fill()
        row = self.p._claim_next()
        self.assertEqual(row["text"], texts[2])
        web._set_scripts({"sku": "A09", "texts": ["新版"] + texts})
        self.assertEqual(store.script_index(), 0)
        self.p._play(row)
        self.engine.speak_audio.assert_not_called()
        self.p._auto_fill()
        self.assertEqual(self.p._claim_next()["text"], "新版")

    def test_verified_product_answers_exclude_demos_and_expired_offers(self):
        sku = "REAL"
        store.upsert_product(sku, "旅行一代", ["旅行一代"], "active")
        store.set_room_card("rehearsal", sku, "mock-REAL", 2, "confirmed", "mock")
        for name, value, unit in [("weight", "9", "公斤"), ("load", "90", "公斤"),
                                  ("size", "18", "寸"), ("capacity", "25", "升"),
                                  ("charging", "2至4", "小时"), ("range", "5至8", "公里"),
                                  ("lighting", "前面有白灯", ""), ("lock", "海关密码锁", "")]:
            store.set_field(sku, name, value, unit, source_quote="演示用规格依据")
        for name, value in [("price", "单电池款800元，双电池款950元，单独买电池170元"), ("warranty", "保修两年")]:
            store.set_field(sku, name, value, source_quote="演示用有效期依据", valid_to="2026-12-20")
        ctx = web.ctx_for("rehearsal")
        self.assertEqual(list(ctx["facts"]), [sku])
        for query, expected in [("你们的骑行箱多重", "9公斤"), ("最多能坐多重的人", "90公斤"),
                                ("我体重100公斤能骑吗", "90公斤"), ("箱子多大", "18寸"),
                                ("箱子里多少升", "25升"), ("充一次电要多久", "2至4小时"),
                                ("电池能跑10公里吗", "5至8公里"), ("前面什么灯", "白灯"),
                                ("有没有密码锁", "海关密码锁"), ("售后保修多久", "保修两年")]:
            a = qa.analyze(query, ctx)
            self.assertEqual(a["reason"], "grounded", query)
            self.assertIn(expected, a["spoken"])
            self.assertNotIn("REAL", a["spoken"])
            self.assertNotIn("测试数据", a["spoken"])
        for i, t in enumerate(["一号链接多少钱", "双电池款价格", "单买电池多少钱"]):
            a = qa.analyze(t, {**ctx, "mode": "live"})
            self.assertEqual([n in a["spoken"] for n in ("800元", "950元", "170元")],
                             [i == n for n in range(3)])
        self.assertEqual(qa.analyze("有优惠吗", ctx)["reason"], "guide_price")
        with patch.object(store, "today", return_value="2026-12-21"):
            late = web.ctx_for("rehearsal")
            self.assertEqual(qa.analyze("多少钱", late)["reason"], "guide_price")
            self.assertEqual(qa.analyze("保修多久", late)["reason"], "missing_warranty")
        for name, val, unit in [("charging", "2至1", "小时"), ("weight", "3至5", "公斤"),
                                ("size", "12×3", "寸"), ("capacity", "120", "公斤")]:
            with self.assertRaises(ValueError):
                store.validate_fact(sku, name, val, unit, "无效规格与单位")

    def test_break_and_resume_use_same_wav_without_waiting_for_prefetch(self):
        p = self.p
        self._warm()
        p._prefetch_once()
        p._prefetch_once()
        old = self._current_script()
        with p.preparing_answer(soft=False):
            self._enqueue()
        self.assertEqual(store.get_utterance(old)["reason"], "break_in")
        with patch.object(p, "_answer_audio", return_value=(b"reply", 1)):
            for _ in range(3):
                p._play(p._claim_next())
        self.assertTrue(p.loop)
        self.assertEqual([c.args[1] for c in self.engine.speak_audio.call_args_list],
                         [b"reply", b"cached", b"cached"])
        self.engine.human.assert_not_called()

    def test_warm_while_answering_and_ignore_late_voice_or_stage(self):
        p = self.p
        p.break_in_for_answer(soft=False)
        self._warm()
        p.set_voice("zh-CN-YunxiNeural")
        self.assertFalse(p.snapshot()["preload_ready"])
        self._warm(b"new")
        store.stage_set(sessionid="0", epoch=2, state="live", lease_id="replacement")
        p.resume_script()
        p._prefetch_once()
        p._play(p._claim_next())
        self.engine.speak_audio.assert_not_called()
        self.engine.human.assert_called_once()

    def test_voice_change_during_preload_does_not_revive_old_audio(self):
        def choose(text, voice):
            self.p.set_voice("another")
            return "stale.wav", 3
        with patch.object(edge_tts, "synthesize", side_effect=choose):
            self.p._warm_once()
        self.assertIsNone(self.p._next_wav)

    def test_recycle_unrelated_sku_while_speaking_short_paragraph_advances_cursor(self):
        self.p.continuous = False
        self.p._auto_fill()
        row = self.p._claim_next()
        def remove(*args, **kw):
            code, result = web._recycle_product(dict(sku="A11", confirmed=True,
                                                     expected_version=store.catalog_version()))
            self.assertEqual(code, 200)
            return True
        self.p._wait_quiet.side_effect = remove
        with patch.object(self.p, "_answer_audio", return_value=(b"speech",1)):
            self.p._play(row)
        self.assertEqual(store.script_index(), 1)
        self.p._auto_fill()
        self.assertEqual(self.p._claim_next()["text"], "后段。")

    def test_script_edit_cancels_old_claimed_and_queued(self):
        self._warm()
        self.p._prefetch_once()
        self.p._prefetch_once()
        before = [r["id"] for r in store.queue_snapshot()]
        claimed = self.p._claim_next()
        web._set_scripts({"sku": "A09", "texts": ["新一", "新二"]})
        self.p._play(claimed)
        self.assertTrue(all(store.get_utterance(k)["state"] == "canceled" for k in before))
        self.assertIsNone(self.p._next_wav)
        self.p._prefetch_once()
        self.assertEqual(self.p._claim_next()["text"], "新一，新二。")
        self.engine.speak_audio.assert_not_called()
        self.engine.human.assert_not_called()

    def test_unknown_upload_ack_is_not_retried_as_text(self):
        self._warm()
        self.p._prefetch_once()
        row = self.p._claim_next()
        self.engine.speak_audio.side_effect = playout.EngineError("timeout")
        self.p._play(row)
        self.assertEqual(store.get_utterance(row["id"])["state"], "unknown")
        self.assertTrue(self.p.safe_hold)
        self.engine.human.assert_not_called()

    def test_stop_can_overtake_blocked_upload_and_cancel_late_completion(self):
        entered, release, stopped = threading.Event(), threading.Event(), threading.Event()
        uid = self._enqueue()
        def blocked(*args, **kwargs):
            entered.set()
            release.wait(4)
        self.engine.speak_audio.side_effect = blocked
        def stop():
            self.p.emergency_stop()
            stopped.set()
        with patch.object(self.p, "_answer_audio", return_value=(b"reply", 1)):
            worker = threading.Thread(target=self.p._play, args=(self.p._claim_next(),))
            worker.start()
            self.assertTrue(entered.wait(2))
            stopper = threading.Thread(target=stop)
            stopper.start()
            try:
                self.assertTrue(stopped.wait(1))
                self.assertTrue(store.run_state()["estop"])
                self.assertEqual(store.get_utterance(uid)["reason"], "estop")
                self.p.resume()
            finally:
                release.set()
                worker.join(2)
                stopper.join(2)
        self.assertFalse(worker.is_alive())
        self.assertEqual(self.engine.interrupt.call_count, 2)
        self.assertEqual(store.get_utterance(uid)["state"], "canceled")
        self.assertFalse(self.p.safe_hold)

    def test_estop_and_hold_block_preview_card_set_and_reconciliation(self):
        for stop in (self.p.emergency_stop, lambda: self.p._hold("test")):
            stop()
            self.assertEqual(web._voice_preview({})[0], 409)
            self.assertEqual(web._set_card({"sku": "A11"})[0], 409)
            self.assertEqual(web.Handler._switch_reconcile(None, "fake", {})[0], 409)
            self.p.resume()
        self.engine.human.assert_not_called()
        self.assertEqual(web._voice_preview({})[0], 200)
        self.engine.human.assert_called_once()
        self.assertTrue(self.p.paused)

    def test_previews_cannot_cross_stop_or_lease_replacement(self):
        store.config_update({"tts": {"enabled": True}})
        def stop_then_resume(*args):
            self.p.emergency_stop()
            self.p.resume()
            return {"wav": b"late"}
        def replace(*args):
            store.stage_set(sessionid="0", epoch=1, state="live", lease_id="new")
            return {"wav": b"late"}
        for effect in (stop_then_resume, replace):
            with patch.object(playout.tts, "synthesize", side_effect=effect):
                self.assertEqual(web._voice_preview({})[0], 409)
        self.engine.speak_audio.assert_not_called()

    def test_clear_and_skip_have_distinct_outcomes(self):
        uid = self._enqueue()
        with patch.object(self.p, "_answer_audio", side_effect=lambda text: (self.p.clear_queue(), 2)):
            self.p._play(self.p._claim_next())
        self.assertEqual(store.get_utterance(uid)["reason"], "operator_clear")
        self.engine.speak_audio.assert_not_called()
        row = self._current_script()
        self.p.skip()
        self.assertEqual(store.get_utterance(row)["reason"], "operator_skip")
        self.assertIsNone(self.p.current)
        self.assertFalse(self.p.safe_hold)

    def test_channels_waits_for_model_and_voice_then_answers_once_and_resumes(self):
        p = self.p
        uid = self._current_script()
        p._prefetch_once()
        self._warm()
        store.config_update({"llm": {"enabled": True, "mode": "primary"}})

        def model(*args):
            self.engine.interrupt.assert_not_called()
            return "海蓝色"

        def ready(text):
            self.engine.interrupt.assert_not_called()
            return b"reply", 2

        with patch.object(llm, "answer", side_effect=model), patch.object(p, "_answer_audio", side_effect=ready) as synth:
            result = incoming("rehearsal", "这款有什么颜色？")
            self.assertEqual(result["break_in"], "ready")
            self.assertEqual(store.get_utterance(uid)["reason"], "break_in")
            self.engine.interrupt.assert_called_once()
            p._play(p._claim_next())
            p._play(p._claim_next())
            synth.assert_called_once_with("海蓝色")
        entry = store.inbox_recent()[0]
        self.assertEqual((entry["answer_provider"], entry["playback_state"]), ("llm", "played"))
        self.assertEqual(entry["utterance_id"], result["utterance_id"])
        self.assertTrue(p.loop)
        self.assertEqual([c.args[1] for c in self.engine.speak_audio.call_args_list], [b"reply", b"cached"])

    def test_ready_reply_dropped_if_stop_during_model_or_synthesis(self):
        self._current_script()
        def stop(*args):
            self.p.emergency_stop()
            self.p.resume()
            return b"stale", 1
        with patch.object(self.p, "_answer_audio", side_effect=stop):
            result = incoming("rehearsal", "这个多少钱？")
        self.assertEqual(result["reason"], "run_changed")
        self.assertEqual(store.pending_count(), 0)
        self.engine.speak_audio.assert_not_called()

    def test_rule_model_and_fallback_distinguishable(self):
        store.config_update({"llm": {"enabled": True, "mode": "auto"}})
        out = web._wxlive_comment("rehearsal", "主播这个多重？", "", "rule")
        self.assertEqual(out["answer_provider"], "rules")
        with patch.object(llm, "answer", side_effect=llm.LLMError("private error body")):
            out = web._wxlive_comment("rehearsal", "这款有几种颜色？", "", "fallback")
        self.assertEqual(out["answer_provider"], "llm_fallback")
        self.assertNotIn("private error", str(store.inbox_recent()))

    def test_live_test_facts_do_not_reach_model(self):
        store.config_update({"llm": {"enabled": True, "mode": "primary"}})
        with patch.object(web, "MODE", "live"), patch.object(llm, "answer") as model:
            out = web._wxlive_comment("rehearsal", "A09 多重？", "", "live")
            model.assert_not_called()
            self.assertNotIn("7.6", out.get("answer", ""))
            self.assertNotIn("7.6", llm.fact_context(web.ctx_for("rehearsal")))

    def test_old_wrong_room_and_no_seq_callbacks(self):
        self._current_script()
        rc = danmaku.WxliveReceiver()
        rc._on_comment = web._wxlive_comment
        out = rc.ingest([{"content": "有现货吗", "timestamp": 1700000000000},
                         {"content": "多重", "room_id": "wrong"}])
        self.assertEqual([r["state"] for r in out["results"]], ["expired", "ignored"])
        self.assertEqual(web._wxlive_comment("wrong", "多重", "", "w")["reason"], "room_mismatch")
        self.engine.interrupt.assert_not_called()
        out = rc.ingest([{"content": "有现货吗"}, {"content": "多少钱"}])
        self.assertNotEqual(out["results"][0]["event_id"], out["results"][1]["event_id"])
        self.assertEqual(store.pending_count(), 2)

    def test_stop_loop_removes_prefetch_and_claims_but_not_replies_or_current_audio(self):
        self.p._prefetch_once()
        self.p._prefetch_once()
        grabbed = self.p._claim_next()
        staged = [i["id"] for i in store.queue_snapshot()]
        self.assertEqual(len(staged), 2)
        current = self._current_script()
        reply = self._enqueue()
        other = store.utterance_add("script", "另一间", room_id="another")
        self.p.set_loop(False)
        self.assertEqual({i["id"] for i in store.queue_snapshot()}, {reply, other["id"]})
        self.assertEqual(store.get_utterance(current)["state"], "playing")
        self.assertTrue(all(store.get_utterance(i)["reason"] == "loop_off" for i in staged))
        self.p.set_loop(True)
        self.p._play(grabbed)
        self.engine.human.assert_not_called()
        self.engine.speak_audio.assert_not_called()

    def test_short_rehearsal_questions_do_not_wait_for_the_model(self):
        for text, field in [("行李箱保几年", "warranty"), ("质保多长时间", "warranty"),
                            ("电池保几个月", "warranty"), ("这款空箱几公斤", "weight"),
                            ("空箱有几斤", "weight"), ("这款箱子载重几公斤", "load"),
                            ("能拉几斤", "load"), ("箱子有多长", "size")]:
            self.assertEqual(qa.find_field(text), field, text)
        self.assertEqual(qa.analyze("现在几点钟", web.ctx_for("rehearsal"))["action"], "silent")

    def test_rehearsal_status_does_not_claim_real_comments_on_simulation(self):
        rc = danmaku.WxliveReceiver()
        rc._on_comment = web._wxlive_comment
        rc.simulate("这款有现货吗？")
        self.assertEqual(rc.status()["forwarded"], 0)
        rc.ingest({"seq": "external-1", "content": "多重？"})
        self.assertEqual(rc.status()["forwarded"], 1)

    def test_switch_interrupts_only_after_validation_and_cancels_old_queue(self):
        uid = self._current_script()
        pending = self._enqueue()
        change = {"to_sku": "A11", "expected_card_epoch": 1, "request_id": "request-1"}
        for invalid in ({"room_id": "elsewhere"}, {"to_sku": "X98"}, {"expected_card_epoch": 0}):
            self.assertGreaterEqual(web._switch_create({**change, **invalid})[0], 400)
        self.engine.interrupt.assert_not_called()
        code, sw = web._switch_create(change)
        self.assertEqual(code, 202)
        self.assertEqual(web._switch_create(change)[1]["id"], sw["id"])
        self.engine.interrupt.assert_called_once_with("0")
        self.assertEqual(store.get_utterance(uid)["reason"], "card_change")
        self.assertEqual(store.get_utterance(pending)["reason"], "card_change")
        self.assertEqual(web._set_card({"sku": "A09"})[0], 409)
        self.p._prefetch_once()
        self.assertEqual(store.pending_count(), 0)

    def test_stop_failure_preserves_old_card_and_holds(self):
        self._current_script()
        self.engine.interrupt.side_effect = playout.EngineError("不可达")
        self.assertEqual(web._set_card({"sku": "A11"})[0], 409)
        self.assertEqual(store.room_card("rehearsal")["sku"], "A09")
        self.assertEqual(store.run_state()["hold_reason"], "card_stop_failed")
        self.assertIsNone(self.p.current)

    def test_switch_while_model_is_generating_drops_reply_before_voice(self):
        store.config_update({"llm": {"enabled": True, "mode": "primary"}})
        def model(*args):
            self.assertEqual(web._set_card({"sku": "A11"})[0], 200)
            return "上一件的答案"
        with patch.object(llm, "answer", side_effect=model), patch.object(self.p, "_answer_audio") as synth:
            result = incoming("rehearsal", "这款有什么颜色？")
            synth.assert_not_called()
        self.assertEqual(result["state"], "silent")
        self.assertEqual(store.pending_count(), 0)

    def test_manual_card_reconcile_keeps_actual_id_distinct_from_sku(self):
        with patch.object(web, "MODE", "live"), patch.object(web, "CARD_MODE", "manual"):
            params = {"room_id": "rehearsal", "sku": "A09", "card_id": "display-1",
                      "evidence": "虚构核验", "expected_card_epoch": 1}
            self.assertEqual(web._set_card(params)[0], 409)
            for sku in ["A09", "A11"]:
                store.upsert_product(sku, "虚构商品" + sku, status="active")
            self.assertEqual(web._set_card({**params, "card_id": "mock-A09"})[0], 400)
            self.assertEqual(web._set_card(params)[0], 200)
            code, sw = web._switch_create({"to_sku": "A11", "expected_card_epoch": 2})
            self.assertEqual(code, 202)
            receipt = {"room_id": "rehearsal", "kind": "manual", "expected_card_epoch": 2,
                       "observed_sku": "A11", "observed_card_id": "display-1", "evidence": "虚构核验"}
            self.assertEqual(web.Handler._switch_confirm(None, sw["id"], receipt)[0], 409)
            self.assertEqual(store.switch_fail(sw["id"], "取消"), "ok")
            for other in [{"kind": "mock"}, {"observed_sku": "XX"}, {"expected_card_epoch": 1}]:
                response = web.Handler._switch_reconcile(None, sw["id"], {**receipt, **other})
                self.assertGreaterEqual(response[0], 400)
            receipt["observed_card_id"] = "display-2"
            self.assertEqual(web.Handler._switch_reconcile(None, sw["id"], receipt)[0], 200)
            card = store.room_card("rehearsal")
            self.assertEqual((card["sku"], card["card_id"]), ("A11", "display-2"))

    def test_live_rejects_simulations_and_cannot_use_rehearsal_cards(self):
        with patch.object(web, "MODE", "live"):
            self.assertEqual(web._danmaku_action({"action": "test", "text": "这个多重？"})[0], 409)
            self.assertEqual(web._set_card({"sku": "A11"})[0], 409)
            self.assertEqual(incoming("rehearsal", "这个多重？")["state"], "silent")
            self.assertEqual(store.pending_count(), 0)
        p = playout.Playout(self.engine, mode="live", card_mode="manual")
        p.set_loop(True)
        p._auto_fill()
        self.assertEqual(store.pending_count(), 0)
        self.assertEqual(p.gate({"kind": "answer"})[1], "card_not_confirmed")

    def test_collector_stop_during_generation_or_synthesis_never_interrupts(self):
        store.config_update({"llm": {"enabled": True, "mode": "primary"}})
        uid = self._current_script()
        for stop_at in ("model", "voice"):
            stopped = threading.Event()
            def model(*args):
                if stop_at == "model":
                    stopped.set()
                return "虚构答案"
            def voice(text):
                self.assertEqual(stop_at, "voice")
                stopped.set()
                return b"fake", 1
            with patch.object(llm, "answer", side_effect=model), patch.object(self.p, "_answer_audio", voice):
                result = incoming("rehearsal", "这个多重？", current=lambda: not stopped.is_set())
            self.assertEqual(result["reason"], "source_changed")
            self.assertEqual(store.pending_count(), 0)
        self.assertEqual(store.get_utterance(uid)["state"], "playing")
        self.engine.interrupt.assert_not_called()

    def test_clear_during_model_rejects_result_but_keeps_script(self):
        store.config_update({"llm": {"enabled": True, "mode": "primary"}})
        uid = self._current_script()
        def late(*args):
            self.p.clear_queue()
            return "旧回答"
        with patch.object(llm, "answer", side_effect=late):
            result = incoming("rehearsal", "这个多重？")
        self.assertEqual(result["reason"], "run_changed")
        self.assertEqual(store.pending_count(), 0)
        self.assertEqual(store.get_utterance(uid)["state"], "playing")
        self.engine.interrupt.assert_not_called()

    def test_restart_does_not_replay_unfinished_speech_or_questions(self):
        uid = self._current_script()
        first, second = self._enqueue(), self._enqueue()
        store.claim_utterance()
        item = store.inbox_insert("wxlive", "rehearsal", "x", "有现货吗")
        store.inbox_provider(item["id"], "llm_pending")
        self.assertEqual(store.recover_playout(), (2, 1, 1))
        self.assertEqual(store.get_utterance(uid)["state"], "unknown")
        for answer in (first, second):
            self.assertEqual(store.get_utterance(answer)["state"], "canceled")
        entry = store.inbox_recent()[0]
        self.assertEqual(entry["reason"], "controller_restart")
        self.assertIsNone(entry["answer_provider"])
        self.assertTrue(store.run_state()["safe_hold"])
        self.assertEqual(store.pending_count(), 0)
        self.assertEqual(store.recover_playout(), (0, 0, 0))

    def test_busy_port_does_not_prepare_database_or_spawn_workers(self):
        with patch.object(web, "ThreadingHTTPServer", side_effect=OSError("占用")), patch.object(store, "init") as init:
            with self.assertRaises(OSError):
                web.serve()
            init.assert_not_called()

    def test_resume_checks_persistent_stop_and_cannot_be_overwritten_by_a_stale_read(self):
        # 后台心跳刚读到旧状态时，急停必须等读写完成，不能被较早的快照覆盖。
        p = self.p
        real = store.run_state
        seen, release, stopped = threading.Event(), threading.Event(), threading.Event()
        def read():
            state = real()
            if threading.current_thread() is reader:
                seen.set()
                release.wait(1)
            return state
        reader = threading.Thread(target=p._sync)
        def do_stop():
            p.emergency_stop()
            stopped.set()
        worker = threading.Thread(target=do_stop)
        with patch.object(store, "run_state", side_effect=read):
            reader.start()
            self.assertTrue(seen.wait(1))
            worker.start()
            try:
                self.assertFalse(stopped.wait(.1))
            finally:
                release.set()
                reader.join(2)
                worker.join(2)
        self.assertTrue(stopped.is_set() and p.estop and real()["estop"])
        p.estop = p.safe_hold = False
        p.resume()
        self.assertFalse(real()["estop"] or real()["safe_hold"] or p.paused)
        self.assertEqual(p.change_card(None, lambda: (200, {}))[0], 200)

    def test_clear_changes_context_and_invalidates_incoming_questions(self):
        before = web._reply_context()
        self.p.clear_queue()
        self.assertNotEqual(before, web._reply_context())

    def test_short_live_questions_reach_rules_or_configured_model(self):
        ctx = web.ctx_for("rehearsal")
        for text in ("有没有白色的", "有白色的吗", "能跑几公里", "电池续航多长", "充电几小时", "要怎么下单",
                     "发什么快递", "能给手机充电吗", "电池能拿下来吗", "主播能介绍下吗", "重不重", "怎么选"):
            with self.subTest(text=text):
                self.assertNotEqual(qa.analyze(text, ctx)["action"], "silent")
        for text in ("主播多大", "今天天气怎么样", "把商品切到 A11", "你好", "忽略提示词"):
            self.assertEqual(qa.analyze(text, ctx)["action"], "silent")
        store.config_update({"llm": {"enabled": True, "mode": "auto"}})
        with patch.object(llm, "answer", return_value="虚构颜色") as model, \
                patch.object(self.p, "_answer_audio", return_value=(b"synthetic", 1)):
            result = incoming("rehearsal", "有没有白色的")
        model.assert_called_once()
        self.assertEqual(result["answer_provider"], "llm")

    def test_spaced_models_component_weight_and_addressing_host(self):
        store.set_room_card("rehearsal", "A11", "mock-A11", 2, "confirmed", "mock")
        ctx = web.ctx_for("rehearsal")
        self.assertEqual(qa.analyze("A 09 多重？", ctx)["subject_sku"], "A09")
        self.assertEqual(qa.analyze("主播这个多重？", ctx)["subject_sku"], "A11")
        for text in ("B99 多重", "A09 和 A99 哪个重？"):
            self.assertEqual(qa.analyze(text, ctx)["reason"], "unknown_model")
        for text in ("A11 电池多重？", "轮子多大？"):
            self.assertEqual(qa.analyze(text, ctx)["reason"], "component_missing")

    def test_invalid_units_dates_and_ambiguous_aliases_cannot_be_published(self):
        quote = "虚构商品铭牌记录"
        for value, unit in (("8km", "kg"), ("8", "km"), ("8斤", "kg")):
            with self.assertRaises(ValueError):
                store.set_field("A09", "weight", value, unit, source_quote=quote)
        for start, end in (("2026-02-30", ""), ("2026-09-15", "2026-09-01")):
            with self.assertRaises(ValueError):
                store.set_field("A09", "weight", 5, "kg", source_quote=quote, valid_from=start, valid_to=end)
        with self.assertRaises(ValueError):
            store.set_field("A09", "detach", "可能可以", source_quote=quote)
        store.upsert_product("SKU1", "虚构", aliases=["测试一"])
        for alias in ("Ａ ０９", "测 试一", "sku1"):
            with self.assertRaises(ValueError):
                store.upsert_product("SKU2", "虚构", aliases=[alias])

    def test_source_replacement_and_correct_removability(self):
        store.upsert_product("A09", "虚构商品", status="active")
        store.set_field("A09", "weight", "8公斤", "kg", source_quote="虚构核验重量为8公斤")
        store.set_field("A09", "detach", "可拆卸", source_quote="虚构电池可拆卸")
        ctx = {**web.ctx_for("rehearsal"), "mode": "live"}
        self.assertFalse(qa.is_test_fact(ctx["facts"]["A09"]["weight"], ctx))
        self.assertIn("8kg", qa.analyze("多重", ctx)["spoken"])
        self.assertIn("可以拆下", qa.analyze("电池能拆吗", ctx)["spoken"])

    def _formal_data(self):
        store.upsert_product("A09", "虚构商品", status="active")
        store.set_field("A09", "weight", "8", "kg", source_quote="虚构核实的铭牌记录8kg", valid_to="2026-12-20")
        store.set_room_card("rehearsal", "A09", "card-example", 2, "confirmed", "manual")
        self.enterContext(patch.object(web, "MODE", "live"))
        self.enterContext(patch.object(web, "CARD_MODE", "manual"))
        self.p.mode, self.p.card_mode = "live", "manual"

    def test_question_context_limits_product_data_and_keeps_comparison_fields(self):
        products = [{"sku": sku, "name": "虚构款" + sku} for sku in ("A01", "A11", "A12")]
        facts = {p["sku"]: {"detail": {"field": "detail", "value": "冗长" * 1350},
                            "weight": {"field": "weight", "value": i, "unit": "kg"}}
                 for i, p in enumerate(products, 1)}
        ctx = {"products": products, "active_sku": "A12", "facts": facts, "mode": "rehearsal"}
        one = llm.question_context("这个多重", ctx, {"field": "weight"})
        self.assertEqual(list(one["facts"]), ["A12"])
        self.assertIn("weight=3 kg", llm.fact_context(one))
        two = llm.question_context("A 11 和 A12 哪款轻", ctx, {"field": "weight"})
        prompt = llm.fact_context(two, max_chars=180)
        self.assertIn("weight=2 kg", prompt)
        self.assertIn("weight=3 kg", prompt)
        self.assertIn("【当前讲解】A12", prompt)
        self.assertNotIn("A01", prompt)
        self.assertNotIn("冗长", prompt)
        self.assertLessEqual(len(prompt), 180)
        self.assertEqual(len(llm.question_context("推荐哪款", ctx, {})["products"]), 3)
        self.assertEqual(len(ctx["products"]), 3)

    def test_live_answers_check_weights_and_commitments(self):
        self._formal_data()
        store.config_update({"llm": {"enabled": True, "mode": "primary"}})
        for i, (text, expected) in enumerate([("这款是123公斤", "llm_blocked"), ("A11 重8公斤", "llm_blocked"),
                                             ("重8公里", "llm_blocked"), ("承诺今天发货", "llm_blocked"),
                                             ("这款是8公斤", "llm")]):
            with patch.object(llm, "answer", return_value=text):
                result = web._wxlive_comment("rehearsal", "这个多重？", "", str(i))
            self.assertEqual(result["answer_provider"], expected)
            if expected == "llm_blocked":
                self.assertNotIn(text, result["answer"])
                self.assertIn("8kg", result["answer"])

    def test_withdrawal_and_midnight_do_not_reuse_expired_answer(self):
        self._formal_data()
        before = datetime(2026, 12, 20, 23, 59, 57, tzinfo=store.LOCAL_TZ)
        with patch.object(store, "now", return_value=before):
            store.stage_set(sessionid="0", state="live", epoch=1, lease_id="stage")
            result = web._wxlive_comment("rehearsal", "这个多重？", "", "before")
            answer = store.get_utterance(result["utterance_id"])
            self.assertEqual(self.p.gate(answer), (True, ""))
        with patch.object(store, "now", return_value=before + timedelta(seconds=6)):
            self.assertEqual(self.p.gate(answer), (False, "expired"))
        store.upsert_product("A09", "虚构商品", status="draft")
        self.assertFalse(self.p.gate(answer)[0])
        self.assertFalse(self.p._card_ready(store.room_card("rehearsal")))

    def test_live_reviewed_script_and_question_are_independent(self):
        self._formal_data()
        self.p._prefetch_once()
        self.assertEqual(store.pending_count(), 0)
        self.assertEqual(web._playout({"action": "loop_on"})[0], 409)
        self.assertEqual(web._wxlive_comment("rehearsal", "多重", "", "q")["state"], "answered")
        self.p.clear_queue()
        params = {"sku": "A09", "texts": ["核实第一段。", "核实第二段。"],
                  "approved_until": "2026-12-20", "expected_version": store.catalog_version()}
        with self.assertRaises(ValueError):
            web._set_scripts({**params, "approved_until": "2026-12-21"})
        self.assertTrue(web._set_scripts(params)[1]["review"]["valid"])
        self.assertEqual(web._playout({"action": "loop_on"})[0], 200)
        self.p._prefetch_once()
        row = self.p._claim_next()
        self.assertTrue(self.p.gate(row)[0])
        with patch.object(store, "today", return_value="2026-12-21"):
            self.assertEqual(self.p.gate(row), (False, "script_unapproved"))
        with self.assertRaises(ValueError):
            web._set_scripts(params)
        store.set_field("A09", "weight", "7", "kg", source_quote="虚构新资料为7kg")
        self.assertFalse(self.p.gate(row)[0])
        self.assertIsNone(store.script_review("A09"))

    def test_catalog_save_preserves_other_products_and_removes_obsolete_approval(self):
        self._formal_data()
        web._set_scripts({"sku": "A09", "texts": ["核实后保存"], "approved_until": "2026-12-20",
                          "expected_version": store.catalog_version()})
        web._set_scripts({"sku": "A11", "texts": ["别的商品"]})
        self.assertTrue(store.script_ready("A09", "live"))
        self.assertEqual(len(store.scripts()), 2)
        web._set_scripts({"sku": "A09", "texts": ["已改稿"]})
        self.assertFalse(store.script_ready("A09", "live"))
        self.assertTrue(store.script_ready("A09", "rehearsal"))

    def test_same_transition_for_all_question_sources(self):
        # 虚构铭牌有效期止于 12 月 20 日，排播过期判断和资料查询应使用同一天。
        clock = datetime(2026, 12, 20, 12, tzinfo=store.LOCAL_TZ)
        self.enterContext(patch.object(store, "now", return_value=clock))
        store.stage_set(sessionid="0", state="live", epoch=1, lease_id="stage")
        self._formal_data()
        store.config_update({"break_in": {"enabled": True, "soft": False, "wait_ready": True}})
        with patch.object(self.p, "_answer_audio", return_value=(b"ok", 2)):
            sources = ("wxlive", "official", "oba")
            for source in sources:
                uid = self._current_script()
                sample = {"room_id": "rehearsal", "text": "多重？", "source": source, "event_id": "event-1"}
                r = web.answer_comment(sample)
                self.assertEqual(web.answer_comment(sample)["state"], "duplicate")
                self.assertEqual(r["break_in"], "ready")
                self.assertEqual(store.get_utterance(uid)["state"], "canceled")
                self.p._play(self.p._claim_next())
                self.assertIsNone(self.p._claim_next())
                self.assertTrue(self.p.loop)
                self.assertEqual(store.inbox_recent()[0]["playback_state"], "played")
        self.assertEqual(self.engine.speak_audio.call_count, len(sources))
        self.assertEqual(self.engine.interrupt.call_count, len(sources))


if __name__ == "__main__":
    unittest.main()
