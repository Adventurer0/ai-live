"""仅用临时库和内存音频验证配置、按线程读库及队列抢占。"""
import io
import json
import os
from pathlib import Path
import sqlite3
import sys
import tempfile
import threading
import unittest
from unittest.mock import patch
import wave

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
with patch.dict(os.environ, CTL_TOKEN="offline"):
    from ctl import llm, model_settings, store, tts


class SettingsTest(unittest.TestCase):
    def setUp(self):
        root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.enterContext(patch.object(store, "DB_PATH", root / "fake.db"))
        self.enterContext(patch.object(store, "LEGACY_DB", root / "none"))
        store.init()

    def test_zero_reaches_model_and_thinking_is_explicit(self):
        for mode, expected in (("auto", "disabled"), ("enabled", "enabled"), ("disabled", "disabled"), ("default", None)):
            cfg = model_settings.save("llm", dict(model="deepseek-v4.1-flash", base_url="https://example.invalid/v1",
                                                  thinking=mode, temperature=0))
            self.assertEqual(store.config()["llm"]["temperature"], 0)
            response = io.BytesIO(b'{"choices":[{"message":{"content":"ok"}}]}')
            with patch.object(llm.urllib.request, "urlopen", return_value=response) as post:
                self.assertEqual(llm._post(cfg, []), "ok")
            body = json.loads(post.call_args.args[0].data)
            self.assertEqual(body["temperature"], 0)
            self.assertEqual(body.get("thinking", {}).get("type"), expected)
        for bad in (True, "NaN", 1.1, -0.1, "invalid", None):
            self.assertRaises(ValueError, model_settings.save, "llm", {"temperature": bad})
        self.assertRaises(ValueError, model_settings.save, "llm", {"thinking":"invalid"})

    def test_key_change_is_explicit_and_scoped(self):
        for part in ("llm", "tts"):
            original = model_settings.save(part, dict(base_url="https://a.invalid/v1", api_key="fixture"))
            changed = {"base_url":"https://b.invalid/v1"}
            self.assertRaises(ValueError, model_settings.save, part, changed)
            self.assertEqual(store.config()[part], original)
            self.assertRaises(ValueError, model_settings.save, part, dict(clear_api_key=True, api_key="new"))
            self.assertEqual(model_settings.save(part, dict(changed, clear_api_key=True))["api_key"], "")
            self.assertEqual(model_settings.save(part, dict(api_key="new"))["api_key"], "new")
            self.assertEqual(model_settings.save(part, dict(api_key=""))["api_key"], "new")

    def test_pcm_is_decoded_as_mono_signed_16_bit_and_malformed_data_fails(self):
        cfg = model_settings.save("tts", dict(base_url="https://voice.invalid", format="pcm", pcm_rate=16000))
        def request(data):
            response = io.BytesIO(data)
            response.headers = {"Content-Type":"application/octet-stream"}
            with patch.object(tts.urllib.request, "urlopen", return_value=response):
                return tts.synthesize(cfg, "测试")["wav"]
        data = b"\0\0" * 320
        with wave.open(io.BytesIO(request(data))) as sound:
            self.assertEqual((sound.getnchannels(), sound.getframerate(), sound.getsampwidth()), (1,16000,2))
            self.assertEqual(sound.readframes(320), data)
        with patch.object(tts, "normalize_wav", side_effect=lambda data, **kw: data):
            cfg["pcm_rate"] = 24000
            with wave.open(io.BytesIO(request(data))) as sound:
                self.assertEqual(sound.getframerate(), 24000)
        self.assertRaises(tts.TTSError, request, b"\0")
        self.assertRaises(ValueError, model_settings.save, "tts", dict(pcm_rate=0))

    def test_idle_reads_do_not_hold_transactions_or_write_locks(self):
        with store.worker_reads():
            with patch.object(store, "connect", wraps=store.connect) as open_db:
                for _ in range(5):
                    self.assertIsNone(store.claim_utterance())
            open_db.assert_not_called()
            self.assertFalse(store._reader.get().in_transaction)
            with self.assertRaises(sqlite3.OperationalError):
                store.q("DELETE FROM utterance")
            before = store.run_state()["run_epoch"]
            with store.read_snapshot():
                self.assertEqual(store.run_state()["run_epoch"], before)
                store.set_run_state()
                self.assertEqual(store.run_state()["run_epoch"], before)
            self.assertGreater(store.run_state()["run_epoch"], before)
            plan = store.q("EXPLAIN QUERY PLAN SELECT * FROM utterance WHERE state='queued' "
                           "ORDER BY priority DESC, created_at, rowid LIMIT 1")
            self.assertTrue(any("idx_utterance_ready" in row["detail"] for row in plan))
        self.assertIsNone(store._reader.get())

    def test_claims_stay_atomic_across_threads(self):
        store.utterance_add("script","第一条")
        barrier = threading.Barrier(3, timeout=5)
        results = []
        def poll():
            with store.worker_reads():
                self.assertIsNone(store.claim_utterance(answers_only=True))
                barrier.wait()
                results.append(store.claim_utterance())
        workers = [threading.Thread(target=poll) for _ in range(2)]
        for worker in workers:
            worker.start()
        barrier.wait()
        for worker in workers:
            worker.join(5)
        self.assertEqual(len(results), 2)
        self.assertEqual([item["text"] for item in results if item], ["第一条"])


if __name__ == "__main__":
    unittest.main()
