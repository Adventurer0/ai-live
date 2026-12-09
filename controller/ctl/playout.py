"""排播调度：单线程串行提交；任何一次“没起播/没结束/会话变了”都进入安全保持。

安全保持（safe_hold）语义：
- 立即停止派发、清空待播队列、打断当前句、关闭自动轮播；
- 只有操作员显式“恢复播放”才解除；
- 解除前不会再向引擎提交任何文本。
"""
import os
import threading
import time

from . import store, tts, edge_tts
from .engine import EngineError

LEASE_MAX_AGE = 45  # 舞台超过该秒数没有心跳，视为页面失联
# 回答插播时等“当前这句”说完的上限：连播一组最长可到 180 秒，等不到就丢会违背“不丢”约定。
ANSWER_WAIT_MAX = 200.0


class Playout:
    def __init__(self, engine, room_id="rehearsal", voice="zh-CN-XiaoxiaoNeural"):
        self.engine = engine
        self.room_id = room_id
        self.voice = voice
        self.paused = False
        self.estop = False
        self.safe_hold = False
        self.hold_reason = ""
        self.loop = False
        # 连播模式：一次把当前 SKU 的整组讲解稿拼成一段提交，避免逐段 TTS 之间的停顿。
        # 设为 0/false 可退回逐段模式（评论可在段间插话）。
        self.continuous = os.environ.get("CTL_CONTINUOUS_SCRIPTS", "1").lower() not in ("0", "false", "no")
        self.current = None
        self.last_error = ""
        self._scripts = store.scripts()
        self._submit_lock = threading.Lock()
        self._stop = threading.Event()
        self._thread = threading.Thread(target=self._run, daemon=True)
        self._prefetch_stop = threading.Event()
        self._prefetch = threading.Thread(target=self._prefetch_loop, daemon=True)
        self._last_sweep = 0.0
        self._auto_pending = None  # 自动补位句；播完才推进脚本游标
        self._next_wav = None  # 下一整组预生成音频 {text,path,duration}
        self._resume_loop_after_answer = False  # 弹幕打断期间记住“答完要恢复循环”
        self._sync()

    def set_voice(self, voice):
        """切换实时 TTS 音色；正在播的句子不变，下一句起生效。"""
        voice = str(voice or "").strip()
        if not voice:
            raise ValueError("音色不能为空")
        self.voice = voice
        return self.voice

    def break_in_for_answer(self, soft=None):
        """弹幕优先：让回答插到讲解前面，回答播完由 resume_script 恢复循环。

        soft=True（默认，按配置 break_in.soft 决定）：**不掐断**正在播的这一句，
        让回答等它自然说完再开口（_play 里的 _wait_idle 会等到引擎安静）。
        soft=False：老行为，立即打断当前句，观众最快听到回答但话术被切。
        """
        if soft is None:
            soft = bool((store.config().get("break_in") or {}).get("soft", True))
        with self._submit_lock:
            if self.current and self.current.get("kind") in ("script", "script_batch"):
                if not soft:
                    self._interrupt_current()
                    store.utterance_state(self.current["id"], "canceled", "break_in")
                    store.audit("playout.break_in", "system", f"{self.current['id'][:8]} script interrupted")
                    self.current = None
                else:
                    # 软插播：当前句留着播完。保留 _auto_pending，让这一句播完照常推进
                    # 脚本游标——否则续播会从同一段重来，等于卡在原地。
                    store.audit("playout.break_in_soft", "system",
                                f"{self.current['id'][:8]} wait for sentence end")
            if not soft:
                self._auto_pending = None
            self._next_wav = None
            if self.loop:
                self._resume_loop_after_answer = True
                self.loop = False
                store.loop_flag(False)
        return True

    def resume_script(self):
        """弹幕回答结束后恢复讲解循环。"""
        want_loop = getattr(self, "_resume_loop_after_answer", False)
        self._resume_loop_after_answer = False
        self._auto_pending = None
        if want_loop and not (self.estop or self.safe_hold or self.paused):
            self.loop = True
            store.loop_flag(True)
            store.audit("playout.resume_script", "system", "loop back on")
        return self.snapshot()

    def clear_queue(self):
        """只取消待播句，不打断正在说的这一句（与急停区分）。"""
        n = store.cancel_queued("operator_clear")
        return {"cancelled": n, **self.snapshot()}

    def reload_scripts(self):
        self._scripts = store.scripts()
        self._auto_pending = None
        self._next_wav = None
        return len(self._scripts)

    # ---------- 状态 ----------
    def _sync(self):
        st = store.run_state()
        self.estop = bool(st.get("estop"))
        self.safe_hold = bool(st.get("safe_hold"))
        self.hold_reason = st.get("hold_reason") or ""
        if self.estop or self.safe_hold:
            self.paused = True
            self.loop = False
        return st

    def start(self):
        self._thread.start()
        self._prefetch.start()

    def stop(self):
        self._stop.set()
        self._prefetch_stop.set()

    def pause(self):
        self.paused = True
        store.audit("playout.pause", "operator")
        return self.snapshot()

    def resume(self):
        """显式恢复：清除急停与安全保持，并重新读取脚本游标。"""
        self.estop = False
        self.safe_hold = False
        self.hold_reason = ""
        self.paused = False
        store.set_run_state(estop=False, hold=False, reason="operator_resume")
        store.audit("playout.resume", "operator")
        return self.snapshot()

    def set_loop(self, on):
        if (self.estop or self.safe_hold) and on:
            return self.snapshot()
        self.loop = bool(on)
        store.loop_flag(self.loop)
        store.audit("playout.loop", "operator", str(self.loop))
        return self.snapshot()

    def emergency_stop(self):
        # 与派发共用一把锁：保证急停之后不再向引擎提交新句。
        with self._submit_lock:
            self.estop = True
            self.paused = True
            self.loop = False
            self._next_wav = None
            store.loop_flag(False)
            store.set_run_state(estop=True, hold=True, reason="estop")
            store.cancel_queued("estop")
            self._interrupt_current()
            self._sync()
        store.audit("playout.estop", "operator")
        return self.snapshot()

    def skip(self):
        self._interrupt_current()
        return self.snapshot()

    def _hold(self, reason):
        """未起播/未结束/引擎异常：停派发、清队列、锁自动补位。"""
        self.safe_hold = True
        self.paused = True
        self.loop = False
        self.hold_reason = reason
        self._next_wav = None
        store.loop_flag(False)
        store.set_run_state(hold=True, reason=reason, actor="system")
        store.cancel_queued(f"safe_hold:{reason}")
        self._interrupt_current()
        store.audit("playout.safe_hold", "system", reason)

    def _interrupt_current(self):
        sid = store.stage_get().get("sessionid")
        if sid:
            try:
                self.engine.interrupt(sid)
            except EngineError as e:
                self.last_error = str(e)

    def snapshot(self):
        return {"paused": self.paused, "estop": self.estop, "safe_hold": self.safe_hold,
                "hold_reason": self.hold_reason, "loop": self.loop,
                "current": self.current, "last_error": self.last_error,
                "continuous": self.continuous, "scripts": len(self._scripts),
                "prefetch_alive": self._prefetch.is_alive(),
                "preload_ready": bool(self._next_wav),
                "preload_seconds": round((self._next_wav or {}).get("duration", 0.0), 2)}

    # ---------- 门禁 ----------
    def gate(self, utt):
        st = self._sync()
        if st.get("estop"):
            return False, "estop"
        if st.get("safe_hold"):
            return False, "safe_hold"
        stage = store.stage_get()
        if not stage.get("sessionid") or stage.get("state") != "live":
            return False, "stage_not_live"
        if not stage.get("lease_id"):
            return False, "stage_lease_missing"
        age = store.stage_age_seconds()
        if age is None or age > LEASE_MAX_AGE:
            return False, "stage_lease_stale"
        if store.switch_active(self.room_id):
            # 切品等待/待对账/失败期间停商品内容，避免旧款答案或新款承诺提前上屏。
            return False, "switch_pending"
        card = store.room_card(self.room_id)
        if card["platform_state"] != "confirmed":
            return False, "card_not_confirmed"
        if utt.get("card_epoch") is not None and int(utt["card_epoch"]) != int(card["card_epoch"]):
            return False, "card_epoch_changed"
        if utt.get("catalog_version") is not None and int(utt["catalog_version"]) != store.catalog_version():
            return False, "catalog_changed"
        if utt.get("session_epoch") is not None and stage.get("session_epoch") is not None \
                and int(utt["session_epoch"]) != int(stage["session_epoch"]):
            return False, "session_changed"
        if utt.get("expires_at") and utt["expires_at"] < store.iso():
            return False, "expired"
        if utt["kind"] in ("script", "script_batch") and card.get("sku") and utt.get("sku") and utt["sku"] != card["sku"]:
            return False, "script_wrong_sku"
        return True, ""

    # ---------- 主循环 ----------
    def _run(self):
        while not self._stop.is_set():
            try:
                now = time.time()
                if now - self._last_sweep > 2.0:
                    self._last_sweep = now
                    try:
                        store.sweep_switches()
                    except Exception as e:
                        self.last_error = f"sweep: {type(e).__name__}: {e}"
                if self._sync().get("estop") or self.safe_hold or self.paused:
                    time.sleep(0.2)
                    continue
                utt = store.claim_utterance()
                if not utt:
                    self._auto_fill()
                    time.sleep(0.25)
                    continue
                self._play(utt)
            except Exception as e:  # 任何异常都不能让调度线程死掉
                self.last_error = f"{type(e).__name__}: {e}"
                store.audit("playout.error", "system", self.last_error)
                time.sleep(0.5)

    def _batch_text(self, card):
        """当前 SKU 的整组讲解稿：段间用逗号衔接，尽量缩短自然停顿。"""
        candidates = [s for s in self._scripts if s.get("sku") == card["sku"]]
        parts = []
        for item in candidates:
            t = (item.get("text") or "").strip().rstrip("。！？；!?;")
            if t:
                parts.append(t)
        if not parts:
            return ""
        # 句号会让 Edge TTS 在段间停顿约 0.6~0.7 秒；逗号通常只有 0.3~0.4 秒。
        return "，".join(parts) + "。"

    def _prefetch_loop(self):
        """提前排队下一整组，让引擎在当前组还没播完时就把下一组 TTS 合成好。"""
        while not self._prefetch_stop.is_set():
            try:
                self._prefetch_once()
                self._warm_once()
            except Exception as e:
                self.last_error = f"prefetch: {type(e).__name__}: {e}"
            self._prefetch_stop.wait(0.8)

    def _prefetch_once(self):
        if not self.continuous or not self.loop or self.paused:
            return
        st = self._sync()
        if st.get("estop") or st.get("safe_hold"):
            return
        if store.switch_active(self.room_id):
            return
        card = store.room_card(self.room_id)
        if card.get("platform_state") != "confirmed" or not card.get("sku"):
            return
        stage = store.stage_get()
        if not stage.get("sessionid") or stage.get("state") != "live":
            return
        queue = store.queue_snapshot()
        # 评论/回答优先；只有队列里全是讲解时才提前补下一组。
        if any(row.get("kind") not in ("script", "script_batch") for row in queue):
            return
        if len(queue) >= 2:
            return
        text = self._batch_text(card)
        if not text:
            return
        row = store.utterance_add("script_batch", text, sku=card["sku"],
                                  card_epoch=card["card_epoch"], catalog_version=store.catalog_version(),
                                  priority=1, expires_seconds=300, actor="prefetch_batch",
                                  session_epoch=stage.get("session_epoch"), run_epoch=st.get("run_epoch"))
        if self._auto_pending is None:
            self._auto_pending = {"id": row["id"], "batch": True, "next": 0}
        store.audit("playout.prefetch", "system", f"{row['id'][:8]} depth={len(queue) + 1}")

    def _warm_once(self):
        """当前组播放期间预生成下一组 WAV；生成一次约 3~6 秒。"""
        if not self.continuous or not self.loop or self.paused:
            return
        st = self._sync()
        if st.get("estop") or st.get("safe_hold"):
            return
        if store.switch_active(self.room_id):
            return
        card = store.room_card(self.room_id)
        if card.get("platform_state") != "confirmed" or not card.get("sku"):
            return
        stage = store.stage_get()
        if not stage.get("sessionid") or stage.get("state") != "live":
            return
        text = self._batch_text(card)
        if not text:
            return
        if self._next_wav and self._next_wav.get("text") == text:
            return
        try:
            path, duration = edge_tts.synthesize(text, self.voice)
        except edge_tts.EdgeTTSError as e:
            self.last_error = f"preload: {e}"
            return
        self._next_wav = {"text": text, "path": path, "duration": duration}
        store.audit("playout.preload_ready", "system", f"{duration:.1f}s")

    def _auto_fill(self):
        st = self._sync()
        if not self.loop or self.paused or st.get("estop") or st.get("safe_hold"):
            return
        if store.switch_active(self.room_id):
            return
        card = store.room_card(self.room_id)
        if card["platform_state"] != "confirmed" or not card.get("sku"):
            return
        if store.pending_count():
            return
        candidates = [i for i, s in enumerate(self._scripts) if s.get("sku") == card["sku"]]
        if not candidates:
            return
        if self.continuous and len(candidates) > 1:
            # 连播时由 _prefetch_loop 提前排队；这里不再重复入队。
            return
        stage = store.stage_get()
        pos = store.script_index() % len(candidates)
        idx = candidates[pos]
        item = self._scripts[idx]
        row = store.utterance_add("script", item["text"], sku=item["sku"], card_epoch=card["card_epoch"],
                                  catalog_version=store.catalog_version(), priority=1, expires_seconds=120,
                                  actor="auto_fill", session_epoch=stage.get("session_epoch"),
                                  run_epoch=st.get("run_epoch"))
        self._auto_pending = {"id": row["id"], "pos": pos, "next": (pos + 1) % len(candidates)}

    def _wait_idle(self, sid, max_wait=10.0):
        """等当前句子收尾；超过上限返回 False，绝不半句抢话。"""
        deadline = time.time() + max_wait
        while time.time() < deadline:
            if self._sync().get("estop"):
                return False
            try:
                if not self.engine.speaking(sid):
                    return True
            except EngineError:
                raise
            time.sleep(0.3)
        return False

    def _same_stage(self, sessionid, epoch):
        stage = store.stage_get()
        return stage.get("sessionid") == sessionid and (epoch is None or int(stage.get("session_epoch") or 0) == int(epoch))

    def _play(self, utt):
        ok, reason = self.gate(utt)
        if not ok:
            store.utterance_state(utt["id"], "canceled", reason)
            store.audit("utterance.canceled", "system", f"{utt['id'][:8]} {reason}")
            return
        stage = store.stage_get()
        sid = stage.get("sessionid")
        epoch = stage.get("session_epoch")
        try:
            try:
                if sid not in self.engine.sessions():
                    store.stage_set(clear_session=True, state="stopped")
                    store.utterance_state(utt["id"], "canceled", "stage_gone")
                    store.audit("utterance.canceled", "system", f"{utt['id'][:8]} stage_gone")
                    return
            except EngineError:
                pass  # 引擎未提供会话列表时以 /is_speaking 为准
            # 回答/转人工要等讲解句自然说完（软插播）；连播一组最长可到 180 秒，
            # 用短上限会把它判成 engine_busy 丢掉。讲解句自身仍用短上限防止卡死。
            wait_cap = ANSWER_WAIT_MAX if utt["kind"] in ("answer", "handoff") else 10.0
            if not self._wait_idle(sid, max_wait=wait_cap):
                store.utterance_state(utt["id"], "canceled", "engine_busy" if not self.estop else "estop")
                store.audit("utterance.canceled", "system", f"{utt['id'][:8]} engine_busy")
                return
        except EngineError as e:
            store.utterance_state(utt["id"], "canceled", "engine_unreachable")
            self.last_error = str(e)
            return
        # 提交闸门：拿锁后重新核验急停、门禁与会话代际，此刻起急停要等这次提交结束。
        with self._submit_lock:
            if not self._same_stage(sid, epoch):
                store.utterance_state(utt["id"], "canceled", "session_changed")
                store.audit("utterance.canceled", "system", f"{utt['id'][:8]} session_changed")
                return
            ok, reason = self.gate(utt)
            if not ok:
                store.utterance_state(utt["id"], "canceled", reason)
                store.audit("utterance.canceled", "system", f"{utt['id'][:8]} {reason}")
                return
            self.current = {"id": utt["id"], "text": utt["text"], "kind": utt["kind"]}
            try:
                store.utterance_state(utt["id"], "playing", fields={"dispatched_at": store.iso(), "sessionid": sid})
                tcfg = store.config().get("tts") or {}
                used_tts = False
                preload = self._next_wav if utt["kind"] in ("script", "script_batch") else None
                if preload and preload.get("text", "").strip() == (utt.get("text") or "").strip():
                    try:
                        data = open(preload["path"], "rb").read()
                        self.engine.speak_audio(sid, data)
                        used_tts = True
                        self._next_wav = None
                        store.audit("playout.preload_play", "system", f"{preload['duration']:.1f}s")
                    except (OSError, EngineError) as e:
                        self.last_error = f"preload_play: {e}"
                        store.audit("playout.preload_fallback", "system", str(e)[:200])
                if not used_tts and tcfg.get("enabled") and utt["kind"] in ("answer", "handoff"):
                    try:
                        out = tts.synthesize(tcfg, utt["text"])
                        self.engine.speak_audio(sid, out["wav"])
                        used_tts = True
                    except tts.TTSError as e:
                        self.last_error = f"tts_fallback: {e}"
                        store.audit("tts.fallback", "system", str(e)[:200])
                if not used_tts:
                    self.engine.human(sid, utt["text"], voice=self.voice, interrupt=False)
            except EngineError as e:
                store.utterance_state(utt["id"], "failed", f"engine:{e}")
                self.last_error = str(e)
                self.current = None
                self._hold("engine_submit_failed")
                return
        try:
            spoke = self._wait_speaking(sid, start_timeout=15.0)
            if self.estop:
                store.utterance_state(utt["id"], "canceled", "estop")
                return
            if not spoke:
                store.utterance_state(utt["id"], "unknown", "no_start")
                store.audit("utterance.unknown", "system", f"{utt['id'][:8]} no_start")
                self._hold("no_start")
                return
            store.utterance_state(utt["id"], "playing", fields={"spoke_at": store.iso()})
            ended = self._wait_quiet(sid, 180.0 if utt["kind"] == "script_batch" else 90.0,
                                     required=1 if used_tts else 3)
            if self._sync().get("estop"):
                store.utterance_state(utt["id"], "canceled", "estop")
                store.audit("utterance.canceled", "system", f"{utt['id'][:8]} estop")
            elif not ended:
                store.utterance_state(utt["id"], "unknown", "no_end")
                store.audit("utterance.unknown", "system", f"{utt['id'][:8]} no_end")
                self._hold("no_end")
            else:
                store.utterance_state(utt["id"], "played", fields={"ended_at": store.iso()})
                store.audit("utterance.played", "system", utt["id"][:8])
                if self._auto_pending and self._auto_pending.get("id") == utt["id"]:
                    # 自动补位句播完才推进游标；失败/取消时下次重试同一段。
                    # 整组连播一次播完 6 段，游标归零，下一轮从第一段重新开始。
                    store.script_index_set(0 if self._auto_pending.get("batch") else self._auto_pending["next"])
                    self._auto_pending = None
                # 弹幕优先：回答/转人工播完，且没有后续弹幕回答排队，则恢复讲解循环。
                if utt["kind"] in ("answer", "handoff") and getattr(self, "_resume_loop_after_answer", False):
                    queue = store.queue_snapshot()
                    if not any(r.get("kind") in ("answer", "handoff") for r in queue):
                        self.resume_script()
        except EngineError as e:
            store.utterance_state(utt["id"], "unknown", f"engine:{e}")
            self.last_error = str(e)
            self._hold("engine_lost")
        finally:
            self.current = None

    def _wait_speaking(self, sid, start_timeout):
        deadline = time.time() + start_timeout
        while time.time() < deadline:
            if self._sync().get("estop"):
                return False
            if self.engine.speaking(sid):
                return True
            time.sleep(0.25)
        return False

    def _wait_quiet(self, sid, max_wait, required=3):
        deadline = time.time() + max_wait
        quiet = 0
        while time.time() < deadline:
            if self._sync().get("estop"):
                return False
            if self.engine.speaking(sid):
                quiet = 0
            else:
                quiet += 1
                if quiet >= required:
                    return True
            time.sleep(0.3)
        return False