"""排播调度：单线程串行提交；任何一次“没起播/没结束/会话变了”都进入安全保持。

安全保持（safe_hold）语义：
- 立即停止派发、清空待播队列、打断当前句、关闭自动轮播；
- 只有操作员显式“恢复播放”才解除；
- 解除前不会再向引擎提交任何文本。
"""
import os
import re
import subprocess
import threading
import time
from contextlib import contextmanager
from pathlib import Path

from . import douyin, store, tts, edge_tts, realtime
from .engine import EngineError

LEASE_MAX_AGE = 45  # 舞台超过该秒数没有心跳，视为页面失联
# 回答插播时等“当前这句”说完的上限：连播一组最长可到 180 秒，等不到就丢会违背“不丢”约定。
ANSWER_WAIT_MAX = 200.0


class _AudioStalled(EngineError):
    """推理仍在运行，但本地声卡已持续无法写入。"""


def _long_scripts(items, *, limit=128, origins=None):
    """长稿按编辑器的段落顺序播，超长段落优先在语句末尾切分。"""
    grouped = {}
    for item in items:
        line = (item.get("text") or "").strip()
        if line:
            grouped.setdefault(item["sku"], []).append(line)
    blocks = {}
    for sku, paragraphs in grouped.items():
        if len("，".join(paragraphs)) <= 240:
            continue
        parts = []
        indexes = []
        for index, line in enumerate(paragraphs):
            start = len(parts)
            while len(line) > limit:
                for marks in ("。！？!?；;", "，、, \n"):
                    cut = max(line.rfind(mark, 0, limit) for mark in marks) + 1
                    if cut >= limit // 3:
                        break
                if cut < limit // 3:
                    cut = limit
                    # 避免切在价格、型号、小数或单位中间。
                    token = re.search(r"[A-Za-z0-9.]+$", line[:cut])
                    if token and token.start() and re.match(r"[A-Za-z0-9.]", line[cut]):
                        cut = token.start()
                parts.append(line[:cut].strip())
                line = line[cut:].lstrip()
            if line:
                parts.append(line)
            indexes.extend([index] * (len(parts) - start))
        if origins is not None:
            origins[sku] = tuple(indexes)
        blocks[sku] = tuple(parts)
    return blocks


class Playout:
    def __init__(self, engine, room_id="rehearsal", voice="zh-CN-XiaoxiaoNeural",
                 mode="rehearsal", card_mode="mock"):
        self.engine = engine
        self.room_id = room_id
        self.mode, self.card_mode = mode, card_mode
        self._preview_session = None
        self.voice = voice
        self.voice_locked = store.config().get("voice_locked", True) is not False
        self._voice_epoch = 0
        self._voice_source = threading.local()
        self._cache_job, self.last_voice = {}, {}
        self.paused = False
        self.estop = False
        self.safe_hold = False
        self.hold_reason = ""
        self.loop = False
        # 点播期间保留操作员的循环选择，只临时阻止长稿填队和预取。
        self.spotlight = False
        self.shop_ready = None
        self.shelf_warning = None
        self.audio_stalled = None
        # 连播模式：一次把当前 SKU 的整组讲解稿拼成一段提交，避免逐段 TTS 之间的停顿。
        # 设为 0/false 可退回逐段模式（评论可在段间插话）。
        self.continuous = os.environ.get("CTL_CONTINUOUS_SCRIPTS", "1").lower() not in ("0", "false", "no")
        self.current = None
        self.last_error = ""
        self._voice_retry = ("", 0.0)  # 只有本机语音可用时才会短暂跳过慢网络
        self._scripts = store.scripts()
        self._origins = {}
        self._segments = _long_scripts(self._scripts, origins=self._origins)
        self._submit_lock = threading.RLock()  # 只保护状态切换，不在此锁内上传音频
        self._send_lock = threading.Lock()
        self._stopping = 0
        self._prepared = {}  # 已入队的备好再打断回答，领取时取走
        self._preparing_answers = 0  # 已打断但尚未完成问答/入队的回调数
        self._estop_count = 0  # 识别等待引擎/合成期间发生的急停，即使已经手动恢复
        self._interrupted = threading.Event()  # 唤醒正在等讲解起播/结束的线程
        self._wake = threading.Event()  # 回答入队后不等下一次空闲轮询
        self._stop = threading.Event()
        self._thread = threading.Thread(target=self._run, daemon=True)
        self._prefetch_stop = threading.Event()
        self._prefetch = threading.Thread(target=self._prefetch_loop, daemon=True)
        self._last_sweep = 0.0
        self._auto_pending = None  # 自动补位句；播完才推进脚本游标
        self._next_wav = None  # 下一整组预生成音频 {text,path,duration}
        self._resume_loop_after_answer = False  # 弹幕打断期间记住“答完要恢复循环”
        self._sync()

    def set_voice(self, voice, *, locked=None, provider_changed=False):
        """同一轮试听、讲解、问答共用一套配置。变更时丢弃未提交的旧音频。"""
        voice = str(voice or "").strip()
        if not voice:
            raise ValueError("音色不能为空")
        with self._submit_lock:
            lock = self.voice_locked if locked is None else locked
            if voice != self.voice or lock != self.voice_locked or provider_changed:
                self._next_wav = None
                self._prepared.clear()
                self._voice_retry = ("", 0.0)
                self._voice_epoch += 1
                self._cache_job = {}
                self.last_voice = {}
            self.voice, self.voice_locked = voice, lock
            return self.voice

    def _external_locked(self):
        return self.voice_locked and (store.config().get("tts") or {}).get("enabled") is True

    def _prepare_list(self, sku):
        texts = self._segments.get(sku)
        if texts:
            cursor = store.script_index() % len(texts)
            return list(texts[cursor:] + texts[:cursor])
        parts = [s["text"] for s in self._scripts if s["sku"] == sku and s["text"].strip()]
        if self.continuous and len(parts) > 1:
            return [self._batch_text({"sku": sku})]
        return parts

    def cache_script(self, cancel=False):
        """只生成已选择的本机讲稿缓存，不进排播队列，不访问舞台。"""
        with self._submit_lock:
            if cancel:
                self._cache_job = {}
                return 200, {"ok": True, "stopped": True}
            if self._cache_job.get("running"):
                return 409, {"error": "正在准备讲稿，请等待或取消"}
            if self._external_locked():
                return 409, {"error": "已锁定外部合成服务，不会将讲稿发送给其他服务"}
            if self.estop or self.safe_hold or self._stop.is_set():
                return 409, {"error": "当前已停止，请先核对排播状态"}
            card = store.room_card(self.room_id)
            sku = card.get("sku")
            texts = list(dict.fromkeys(self._prepare_list(sku)))
            if not texts or not store.script_ready(sku, self.mode):
                return 409, {"error": "请先选择有可用讲稿的商品"}
            version = store.catalog_version()
            voice = self.voice
            job = self._cache_job = dict(running=True, sku=sku, voice=voice, total=len(texts),
                                         ready=0, failed=0, status="正在准备")
            epoch = self._estop_count

        def valid():
            return (not self._stop.is_set() and self._cache_job is job and self._estop_count == epoch
                    and not self.estop and not self.safe_hold and store.catalog_version() == version
                    and store.room_card(self.room_id).get("sku") == sku and not self._external_locked())

        def work():
            try:
                for text in texts:
                    if not valid():
                        job["status"] = "商品或排播状态有变，已停止准备"
                        return
                    try:
                        if not edge_tts.cached(text, voice):
                            edge_tts.synthesize(text, voice, timeout=35)
                        job["ready"] += 1
                    except (OSError, subprocess.TimeoutExpired, edge_tts.EdgeTTSError):
                        job["failed"] += 1
                        if job["failed"] >= 3:
                            job["status"] = "网络不稳定，稍后可继续准备"
                            return
                job["status"] = "已准备完成" if not job["failed"] else "部分未就绪，稍后可继续准备"
            except Exception:
                job["status"] = "讲稿准备中断，请重试"
            finally:
                job["running"] = False
        threading.Thread(target=work, name="script-cache", daemon=True).start()
        return 200, {"ok": True, "job": dict(job)}

    @contextmanager
    def preparing_answer(self, soft):
        """从打断到入队占住插播位置。等待模型时放开锁，允许其他回答和急停。"""
        with self._submit_lock:
            hard_ok = self.break_in_for_answer(soft=soft)
            self._preparing_answers += 1
        try:
            yield "soft" if soft or not hard_ok else "hard"
        finally:
            with self._submit_lock:
                self._preparing_answers -= 1
            self._wake.set()

    def break_in_for_answer(self, soft=None):
        """弹幕优先：让回答插到讲解前面，回答播完由 resume_script 恢复循环。

        soft=True（默认，按配置 break_in.soft 决定）：**不掐断**正在播的这一句，
        让回答等它自然说完再开口（_play 里的 _wait_idle 会等到引擎安静）。
        soft=False：立即打断当前讲解。引擎拒绝打断时返回 False，改为等待原句结束。
        """
        if soft is None:
            soft = bool((store.config().get("break_in") or {}).get("soft", True))
        hard_failed = False
        with self._submit_lock:
            if self.current and self.current.get("kind") in ("script", "script_batch"):
                if not soft and not self._interrupt_current():
                    # 请求失败时保留原句和游标，沿用软插播的等待与过期策略。
                    hard_failed = soft = True
                    store.audit("playout.break_in_failed", "system", self.current["id"][:8])
                if not soft:
                    pending = self._auto_pending or {}
                    if (pending.get("segment_started") and pending.get("id") == self.current["id"]
                            and pending["version"] == store.catalog_version()):
                        # 已经开口的短段被打断，回答后从下一段衔接。未起播仍重试原段。
                        store.script_index_set(pending["next"])
                    self._interrupted.set()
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
            if self.loop:
                self._resume_loop_after_answer = True
                self.loop = False
                store.loop_flag(False)
        return not hard_failed

    def resume_script(self):
        """弹幕回答结束后恢复讲解循环。"""
        want_loop = self._resume_loop_after_answer
        self._resume_loop_after_answer = False
        self._auto_pending = None
        if want_loop and not (self.estop or self.safe_hold or self.paused):
            self.loop = True
            store.loop_flag(True)
            store.audit("playout.resume_script", "system", "loop back on")
        return self.snapshot()

    def clear_queue(self):
        """只取消待播句，不打断正在说的这一句（与急停区分）。"""
        with self._submit_lock:
            self._prepared.clear()
            # 模型和语音合成可能还在路上；仅清数据库中的队列会让旧回答又进来。
            store.set_run_state()
            n = store.cancel_queued("operator_clear")
        return {"cancelled": n, **self.snapshot()}

    def script_position(self, sku, cursor):
        indexes = self._origins.get(sku)
        return indexes[cursor % len(indexes)] if indexes else None

    def reload_scripts(self, *, edited_line=None):
        with self._submit_lock:
            previous = self._segments
            previous_scripts = self._scripts
            old_origins = self._origins
            with store.read_snapshot():
                self._scripts = store.scripts()
                active = store.room_card(self.room_id).get("sku")
                version = store.catalog_version()
                cursor = store.script_index()
            origins = {}
            self._segments = _long_scripts(self._scripts, origins=origins)
            self._origins = origins
            same_parts = self._segments.get(active) == previous.get(active)
            pending = self._auto_pending or {}
            if (edited_line is not None and active in old_origins and active in origins
                    and old_origins[active][-1] == origins[active][-1]):
                # 同一段可能拆成多句。前面的段落变长也不能移走当前进度。
                old, new = old_origins[active], origins[active]
                def remap(pos):
                    index = old[pos % len(old)]
                    offset = 0 if index == edited_line else pos % len(old) - old.index(index)
                    return new.index(index) + offset
                store.script_index_set(remap(cursor))
                if pending.get("segment") == active:
                    pos = pending["pos"]
                    pending["pos"] = remap(pos)
                    # 已开口的段落改稿后，不拼接两版后半句，直接接下一段。
                    if old[pos] == edited_line:
                        pending["next"] = new.index((edited_line + 1) % (new[-1] + 1))
                    else:
                        pending["next"] = remap(pending["next"])
                same_parts = True
            if not same_parts:
                store.script_index_set(0)
            # 短稿逐段播时没有 segment 字段。回收其他商品也要保留本段的结束回执。
            same_short = (pending and not pending.get("segment") and
                          (edited_line is not None or
                           [x for x in previous_scripts if x["sku"] == active] ==
                           [x for x in self._scripts if x["sku"] == active]))
            if (same_parts and active and (pending.get("segment") == active or same_short)
                    and (self.current or {}).get("id") == pending["id"]):
                # 导入另一件商品时，已经开口的原稿保持游标，避免这一段从头再来。
                # 只保留播放进度，排队中的回答仍需通过资料版本校验。
                pending["version"] = version
            else:
                self._auto_pending = None
            self._next_wav = None
            return len(self._scripts)

    # ---------- 状态 ----------
    def _sync(self):
        # 读取与覆盖内存状态必须和急停、恢复串行，否则慢读会把急停前的标志写回。
        with self._submit_lock:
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
        self._interrupted.set()
        self._prefetch_stop.set()
        self._wake.set()

    def finish_session(self):
        """桌面程序正常关闭时作废在途工作，保留已有急停和安全保持状态。"""
        with self._submit_lock:
            interrupt = bool(self.current or self._preview_session)
            self._stopping += 1
            self._estop_count += 1
            self.paused = True
            self.loop = self._resume_loop_after_answer = False
            self._prepared.clear()
            self._preview_session = self._next_wav = None
            store.set_run_state()
            self._cancel_current("session_closed")
            store.cancel_queued("session_closed")
            store.loop_flag(False)
        try:
            if interrupt:
                self._interrupt_current()
        finally:
            with self._submit_lock:
                self._stopping -= 1
        store.audit("playout.session_closed", "system")

    def pause(self, reason="operator"):
        self.paused = True
        store.audit("playout.pause", "operator", reason)
        return self.snapshot()

    def resume(self):
        """显式恢复：清除急停与安全保持，并重新读取脚本游标。"""
        with self._submit_lock:
            if self._stopping:
                return self.snapshot()
            self._sync()
            if self.estop or self.safe_hold:
                store.set_run_state(estop=False, hold=False, reason="operator_resume")
            self.estop = self.safe_hold = self.paused = False
            self.hold_reason = ""
            store.audit("playout.resume", "operator")
            self._wake.set()
            return self.snapshot()

    def set_loop(self, on):
        with self._submit_lock:
            if (self.estop or self.safe_hold) and on:
                return self.snapshot()
            # 操作员在回答期间主动关循环，不能被自动续播覆盖。
            self._resume_loop_after_answer = False
            self.loop = bool(on)
            store.loop_flag(self.loop, cancel_scripts_in=self.room_id)
            if not self.loop and self._auto_pending and self._auto_pending["id"] != (self.current or {}).get("id"):
                self._auto_pending = None
            store.audit("playout.loop", "operator", str(self.loop))
            self._wake.set()
            return self.snapshot()

    def _cancel_current(self, reason):
        self._interrupted.set()
        if self.current:
            store.utterance_state(self.current["id"], "canceled", reason)
            self.current = None
        self._auto_pending = None

    def emergency_stop(self):
        # 先使所有在途准备和提交失效，不在网络上传锁后排队。
        with self._submit_lock:
            self._estop_count += 1
            self.estop = self.safe_hold = self.paused = True
            self.hold_reason = "estop"
            self.loop = self._resume_loop_after_answer = False
            self._next_wav = self._preview_session = None
            self._prepared.clear()
            store.set_run_state(estop=True, hold=True, reason="estop")
            self._cancel_current("estop")
            store.cancel_queued("estop")
            store.loop_flag(False)
            self._stopping += 1
        try:
            self._interrupt_current()
        finally:
            with self._submit_lock:
                self._stopping -= 1
        store.audit("playout.estop", "operator")
        return self.snapshot()

    def skip(self):
        with self._submit_lock:
            if self.current and self._interrupt_current():
                self._cancel_current("operator_skip")
        return self.snapshot()

    def _hold(self, reason):
        """未起播/未结束/引擎异常时停止派发，禁止自动恢复。"""
        with self._submit_lock:
            if self.estop:
                return
            self._estop_count += 1
            self.safe_hold = self.paused = True
            self.loop = self._resume_loop_after_answer = False
            self.hold_reason = reason
            self._next_wav = self._auto_pending = None
            self._prepared.clear()
            store.set_run_state(hold=True, reason=reason, actor="system")
            store.loop_flag(False)
            store.cancel_queued(f"safe_hold:{reason}")
            self._interrupt_current()
            store.audit("playout.safe_hold", "system", reason)

    def _interrupt_current(self):
        return self._interrupt_session(store.stage_get().get("sessionid"))

    def _interrupt_session(self, sid):
        if sid:
            try:
                self.engine.interrupt(sid)
                return True
            except EngineError as e:
                self.last_error = str(e)
        return False

    def change_card(self, validate, commit, *, stop_old=False, cursor=0):
        """与音频提交串行。先核对请求，再停旧讲解，最后在相同运行周期内写卡。"""
        with self._send_lock:
            with self._submit_lock:
                run = self._sync()
                if self.estop or self.safe_hold:
                    return 409, {"error": "急停或安全保持中不能变更商品卡"}
                invalid = validate() if validate else None
                if invalid is not None:
                    return invalid
                stage = store.stage_get()
                sid = stage.get("sessionid")
                stop = stop_old and (self.current or self._preview_session ==
                                     (sid, stage.get("session_epoch"), stage.get("lease_id")))
                if stop:
                    self._cancel_current("card_change")
            if stop:
                try:
                    stopped = self._interrupt_session(sid) and self._wait_idle(sid, max_wait=2.0)
                except EngineError as exc:
                    self.last_error = str(exc)
                    stopped = False
                if not stopped:
                    self._hold("card_stop_failed")
                    return 409, {"error": "未能确认旧播报停止，商品卡未变更，请检查引擎"}
            with self._submit_lock:
                if self._sync()["run_epoch"] != run["run_epoch"] or self.estop or self.safe_hold:
                    return 409, {"error": "排播状态已变化，商品卡未变更"}
                code, result = commit()
                if 200 <= code < 300:
                    # 取消包含旧资料的预备回答，正在请求模型的回答也不能跨卡入队。
                    store.set_run_state()
                    store.cancel_queued("card_change")
                    if cursor is not None:
                        store.script_index_set(cursor)
                    self._prepared.clear()
                    self._preview_session = self._auto_pending = self._next_wav = None
                    self._wake.set()
                return code, result

    def preview(self, text, cfg):
        """试听也服从急停和舞台租约。慢合成、慢上传期间仍可立即急停。"""
        with self._submit_lock:
            run, stage = self._sync(), store.stage_get()
            if self.estop or self.safe_hold:
                return 409, {"error": "急停或安全保持中，不能试听"}
            sid, epoch = stage.get("sessionid"), stage.get("session_epoch")
            external = (cfg.get("tts") or {}).get("enabled")
            if not external and (not sid or stage.get("state") != "live"):
                return 409, {"error": "舞台未连接，请先打开舞台再试听"}
        audio = tts.synthesize(cfg["tts"], text) if external else None
        if not external and getattr(self.engine, "mode", None) == "audio":
            wav, _duration = self._answer_audio(text, cfg.get("voice_id") or self.voice)
            if not wav:
                reason = ("试听音色已锁定，请检查网络后重试。需要使用 Windows 备用音色时，请先取消锁定并应用音色。"
                          if self.voice_locked else "未生成试听语音，请检查网络或 Windows 中文语音。")
                return 409, {"error": reason}
            audio = {"wav": wav, "bytes": len(wav)}
            external = True
        info = {"ok": True, "provider": "tts" if external else "engine", "played": False,
                **({k: v for k, v in audio.items() if k != "wav"} if audio else {"bytes": 0})}
        with self._send_lock:
            with self._submit_lock:
                state = self._sync()
                if self.estop or self.safe_hold or state["run_epoch"] != run["run_epoch"]:
                    return 409, {"error": "排播状态已变更，已取消试听"}
                if not sid or stage.get("state") != "live":
                    return 200, {**info, "note": "合成成功，打开舞台后可试听"}
                current = store.stage_get()
                age = store.stage_age_seconds(current)
                if (current.get("sessionid") != sid or current.get("session_epoch") != epoch
                        or current.get("state") != "live" or age is None or age > LEASE_MAX_AGE
                        or not current.get("lease_id") or current["lease_id"] != stage.get("lease_id")
                        or store.switch_active(self.room_id)):
                    return 409, {"error": "舞台或商品卡状态已变化，已取消试听"}
                if self.current:
                    if not self._interrupt_current():
                        return 409, {"error": "当前播报未能打断，已取消试听"}
                    self._cancel_current("voice_preview")
                self.pause("tts_preview" if external else "engine_preview")
                generation = self._estop_count
                self._preview_session = (sid, epoch, stage["lease_id"])
            try:
                if external:
                    self.engine.speak_audio(sid, audio["wav"])
                else:
                    self.engine.human(sid, text, voice=cfg.get("voice_id") or self.voice, interrupt=True)
            finally:
                # 引擎可能在收到打断之后才接受慢上传。补发打断前禁止下一次提交。
                if self._estop_count != generation:
                    self._interrupt_session(sid)
            if self._estop_count != generation:
                return 409, {"error": "试听已停止"}
        return 200, {**info, "played": True, "note": "已暂停排播，试听后请点“继续”"}

    def snapshot(self):
        return {"paused": self.paused, "estop": self.estop, "safe_hold": self.safe_hold,
                "hold_reason": self.hold_reason, "loop": self.loop,
                "current": self.current, "last_error": self.last_error,
                "preparing_answers": self._preparing_answers,
                "resume_after_answer": self._resume_loop_after_answer,
                "spotlight": self.spotlight,
                "continuous": self.continuous, "scripts": len(self._scripts),
                "prefetch_alive": self._prefetch.is_alive(),
                "voice_locked": self.voice_locked, "last_voice": dict(self.last_voice),
                "cache_job": dict(self._cache_job),
                "preload_ready": bool(self._next_wav),
                "preload_seconds": round((self._next_wav or {}).get("duration", 0.0), 2)}

    # ---------- 门禁 ----------
    def _card_ready(self, card):
        return store.card_ready(card, self.mode, self.card_mode)

    def _can_fill(self, card):
        return (self._card_ready(card) and store.script_ready(card["sku"], self.mode)
                and not (self.shelf_warning and self.shelf_warning(card.get("sku")))
                and (card.get("confirmation_kind") != "assistant" or self.shop_ready and self.shop_ready(card)))

    def gate(self, utt):
        if not douyin.eligible(utt.get("evidence")):
            return False, "source_changed"
        st = self._sync()
        if utt.get("room_id") and utt["room_id"] != self.room_id:
            return False, "room_mismatch"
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
        if not self._card_ready(card):
            return False, "card_not_confirmed"
        if card.get("confirmation_kind") == "assistant" and not (self.shop_ready and self.shop_ready(card)):
            return False, "shop_not_verified"
        if utt["kind"] == "direct":
            if utt.get("run_epoch") != st["run_epoch"] or utt.get("sku") != card["sku"]:
                return False, "direct_context_changed"
            if self.spotlight:
                return False, "spot_active"
        if (utt["kind"] in ("script", "script_batch", "direct") and self.shelf_warning
                and self.shelf_warning(card.get("sku"))):
            return False, "shelf_mismatch"
        if utt["kind"] == "spot":
            if (not self.spotlight or card.get("confirmation_kind") != "assistant"
                    or utt.get("sku") != card["sku"] or not store.script_ready(card["sku"], "live")):
                return False, "spot_changed"
        if self.spotlight and utt["kind"] in ("script", "script_batch"):
            return False, "spot_active"
        if utt.get("card_epoch") is not None and int(utt["card_epoch"]) != int(card["card_epoch"]):
            return False, "card_epoch_changed"
        if utt.get("catalog_version") is not None and int(utt["catalog_version"]) != store.catalog_version():
            return False, "catalog_changed"
        if utt.get("session_epoch") is not None and stage.get("session_epoch") is not None \
                and int(utt["session_epoch"]) != int(stage["session_epoch"]):
            return False, "session_changed"
        if utt.get("expires_at") and utt["expires_at"] <= store.iso():
            return False, "expired"
        if utt["kind"] in ("script", "script_batch"):
            if utt.get("sku") and utt["sku"] != card["sku"]:
                return False, "script_wrong_sku"
            if not store.script_ready(card["sku"], self.mode):
                return False, "script_unapproved"
        return True, ""

    # ---------- 主循环 ----------
    def _claim_next(self):
        # 单线程排播，能走到这里说明上一句已结束（含取消、过期、拒绝入队）。
        # 只在所有回调都已返回且没有待答问题时续播，避免漏掉异常退出的路径。
        with self._submit_lock:
            if self.paused or self.safe_hold or self.estop:
                return None
            if self.spotlight and not self._preparing_answers and self.loop:
                return store.claim_utterance(answers_only=True)
            if self._preparing_answers or not self.loop:
                reply = store.claim_utterance(answers_only=True)
                if reply or self._preparing_answers or not self._resume_loop_after_answer:
                    return reply
                self.resume_script()
            return store.claim_utterance()

    @store.worker_reads()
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
                self._wake.clear()
                utt = self._claim_next()
                if not utt:
                    self._auto_fill()
                    self._wake.wait(0.1)
                    continue
                self._play(utt)
            except Exception as e:  # 任何异常都不能让调度线程死掉
                self.last_error = f"{type(e).__name__}: {e}"
                store.audit("playout.error", "system", self.last_error)
                time.sleep(0.5)

    def _batch_text(self, card, *, preload=False):
        """短稿保留整组合成，长稿每次只取当前段或提前准备下一段。"""
        parts = self._segments.get(card["sku"])
        if parts:
            pending = self._auto_pending or {}
            if preload and pending.get("segment") == card["sku"] and (self.current or {}).get("id") == pending["id"]:
                return parts[pending["next"]]
            return parts[store.script_index() % len(parts)]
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

    @store.worker_reads()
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
        with self._submit_lock:
            self._prefetch_if_needed()

    def _prefetch_if_needed(self):
        if self.spotlight or not self.continuous or not self.loop or self.paused:
            return
        st = self._sync()
        if st.get("estop") or st.get("safe_hold"):
            return
        if store.switch_active(self.room_id):
            return
        card = store.room_card(self.room_id)
        if not self._can_fill(card):
            return
        stage = store.stage_get()
        if not stage.get("sessionid") or stage.get("state") != "live":
            return
        queue = store.queue_snapshot()
        # 评论/回答优先；只有队列里全是讲解时才提前补下一组。
        if any(row.get("kind") not in ("script", "script_batch") for row in queue):
            return
        segmented = card["sku"] in self._segments
        if len(queue) >= 2 or (segmented and (queue or self.current)):
            return
        text = self._batch_text(card)
        if not text:
            return
        row = store.utterance_add("script" if segmented else "script_batch", text, sku=card["sku"],
                                  card_epoch=card["card_epoch"], catalog_version=store.catalog_version(),
                                  priority=1, expires_seconds=300, actor="prefetch_batch", room_id=self.room_id,
                                  session_epoch=stage.get("session_epoch"), run_epoch=st.get("run_epoch"))
        if not segmented and self._auto_pending is None:
            self._auto_pending = {"id": row["id"], "batch": True, "next": 0}
        store.audit("playout.prefetch", "system", f"{row['id'][:8]} depth={len(queue) + 1}")

    def _preload_key(self, text, card, stage):
        return (text.strip(), self.voice, self.room_id, card.get("sku"), card.get("card_epoch"),
                store.catalog_version(), stage.get("sessionid"), stage.get("session_epoch"),
                stage.get("lease_id"), self._estop_count, self._voice_epoch)

    def _warm_once(self):
        """回答期间也保留匹配的预合成。仅在商品、稿件、声音、舞台全部匹配时复用。"""
        with self._submit_lock:
            if self.spotlight or not self.continuous or not (self.loop or self._resume_loop_after_answer):
                return
            self._sync()
            if self.paused or self._external_locked() or store.switch_active(self.room_id):
                return
            card = store.room_card(self.room_id)
            stage = store.stage_get()
            if (not self._can_fill(card)
                    or not stage.get("sessionid") or stage.get("state") != "live"):
                return
            if card["sku"] in self._segments and self.loop and not self.current:
                # 第一次由调度线程准备，预合成线程专门准备后续段，避免重复合成。
                return
            text = self._batch_text(card, preload=True)
            if not text:
                return
            key = self._preload_key(text, card, stage)
            if self._next_wav and self._next_wav.get("key") == key and Path(self._next_wav["path"]).is_file():
                return
            self._next_wav = None
            voice = self.voice
        try:
            path, duration = edge_tts.synthesize(text, voice)
        except (edge_tts.EdgeTTSError, OSError, subprocess.TimeoutExpired) as e:
            self.last_error = "下一段预生成未完成，将按当前音色策略处理"
            return
        with self._submit_lock:
            card = store.room_card(self.room_id)
            if (self.paused or not (self.loop or self._resume_loop_after_answer)
                    or store.switch_active(self.room_id) or self._batch_text(card, preload=True) != text
                    or self._preload_key(text, card, store.stage_get()) != key):
                return
            self._next_wav = {"key": key, "text": text, "path": path, "duration": duration}
            store.audit("playout.preload_ready", "system", f"{duration:.1f}s")

    def _script_audio(self, utt, stage):
        preload = self._next_wav
        key = self._preload_key(utt["text"], store.room_card(self.room_id), stage)
        try:
            if preload and preload.get("key") == key:
                return Path(preload["path"]).read_bytes(), preload["duration"]
            # 预加载线程可能尚未轮到，直接查已完成的同音色 WAV。此处永不联网。
            cached = edge_tts.cached(utt["text"], self.voice)
            if cached:
                return Path(cached[0]).read_bytes(), cached[1]
        except OSError as exc:
            self._next_wav = None
            self.last_error = f"preload: {exc}"
        return None, None

    def enqueue_direct(self, text, context, *, immediate, max_pending):
        """操作员原话只经过当前音色合成。合成前后都核对现场，失败时不打断。"""
        def check():
            valid, reason = self.gate(dict(kind="direct", **context))
            if self.paused or self._stopping or self._stop.is_set():
                return "排播已暂停或停止，请先检查总控状态"
            if not valid:
                return {"shelf_mismatch": "请先核对商品链接和报价",
                        "spot_active": "正在点播商品，请结束后再试",
                        "switch_pending": "正在切换商品，请稍后再试"}.get(
                            reason, "舞台、商品或排播状态已变化，请检查后重试")

        with self._submit_lock:
            if issue := check():
                return 409, {"error": issue}
            if store.pending_count() >= max_pending:
                raise BufferError("待播队列已满，请稍后再试")
            voice, epoch = self.voice, self._voice_epoch
        self._voice_source.name = "edge"
        audio, duration = self._answer_audio(text)
        with self._send_lock, self._submit_lock:
            if issue := check():
                return 409, {"error": issue}
            if (voice, epoch) != (self.voice, self._voice_epoch):
                return 409, {"error": "音色已变更，请重新提交"}
            if audio is None and (self._external_locked() or getattr(self.engine, "mode", "") == "audio"):
                return 503, {"error": "当前音色暂时无法合成，未打断讲解"}
            row = store.utterance_add("direct", text, **context, priority=12, expires_seconds=240,
                                      actor="operator", max_pending=max_pending)
            if not row:
                return 409, {"error": "排播状态已变化，请重新提交"}
            self._prepared[row["id"]] = (voice, audio, duration, self._voice_source.name, epoch)
            # 只打断循环稿，保留正在回答的弹幕、其他人工播报和之前的循环开关。
            accepted = self.break_in_for_answer(soft=not immediate)
            self._wake.set()
            return 202, {"ok": True, "id": row["id"], "wait": not immediate or not accepted}

    def enqueue_ready(self, enqueue, text, run_epoch):
        """合成期间继续讲解。只有有效回答入队后才打断，避免等模型、合成时冷场。"""
        with self._submit_lock:
            voice, revision = self.voice, self._voice_epoch
            if self._sync()["run_epoch"] != run_epoch or self.paused:
                return enqueue()
        self._voice_source.name = "edge"
        audio, duration = self._answer_audio(text)
        with self._submit_lock:
            if (revision == self._voice_epoch and audio is None and
                    (self._external_locked() or getattr(self.engine, "mode", "") == "audio")):
                return None
            row = enqueue()
            if row is None:
                return None
            valid, _ = self.gate(row)
            if valid and not self.paused:
                if voice == self.voice and revision == self._voice_epoch:
                    self._prepared[row["id"]] = (voice, audio, duration, self._voice_source.name, revision)
                self.break_in_for_answer(soft=False)
            self._wake.set()
            return row

    def _auto_fill(self):
        with self._submit_lock:
            self._fill_if_needed()

    def _fill_if_needed(self):
        st = self._sync()
        if self.spotlight or not self.loop or self.paused or st.get("estop") or st.get("safe_hold"):
            return
        if store.switch_active(self.room_id):
            return
        card = store.room_card(self.room_id)
        if not self._can_fill(card):
            return
        if store.pending_count():
            return
        candidates = [i for i, s in enumerate(self._scripts) if s.get("sku") == card["sku"]]
        if not candidates:
            return
        parts = self._segments.get(card["sku"])
        if self.continuous and (parts or len(candidates) > 1):
            self._prefetch_if_needed()
            return
        stage = store.stage_get()
        pos = store.script_index() % len(parts or candidates)
        item = ({"sku": card["sku"], "text": parts[pos]} if parts else self._scripts[candidates[pos]])
        row = store.utterance_add("script", item["text"], sku=item["sku"], card_epoch=card["card_epoch"],
                                  catalog_version=store.catalog_version(), priority=1, expires_seconds=120,
                                  actor="auto_fill", room_id=self.room_id, session_epoch=stage.get("session_epoch"),
                                  run_epoch=st.get("run_epoch"))
        if not parts:
            self._auto_pending = {"id": row["id"], "pos": pos, "next": (pos + 1) % len(candidates)}

    def _wait_idle(self, sid, max_wait=10.0):
        """等当前句子收尾；超过上限返回 False，绝不半句抢话。
        100ms 轮询：硬打断后引擎通常 0.1s 内就静音，不必按 300ms 节奏白等。"""
        deadline = time.time() + max_wait
        while time.time() < deadline:
            if self._sync().get("estop"):
                return False
            try:
                if not self.engine.speaking(sid):
                    return True
            except EngineError:
                raise
            time.sleep(0.1)
        return False

    def _same_stage(self, sessionid, epoch):
        stage = store.stage_get()
        return stage.get("sessionid") == sessionid and (epoch is None or int(stage.get("session_epoch") or 0) == int(epoch))

    def _answer_audio(self, text, override_voice=None):
        """在提交锁外准备回答。缓存未命中时可能联网，急停不能排在合成之后。"""
        voice = override_voice or self.voice
        self._voice_source.name = "edge"
        if self._external_locked():
            try:
                self._voice_source.name = "external"
                audio = realtime.VOICE.call(tts.synthesize, store.config()["tts"], text, timeout=10)
                return audio["wav"], None
            except (tts.TTSError, OSError, subprocess.TimeoutExpired) as exc:
                self.last_error = "锁定的外部语音不可用，未切换其他声音"
                store.audit("tts.locked_unavailable", "system", type(exc).__name__)
                return None, None
        previous, retry_at = self._voice_retry
        try:
            # 网络短暂不可用时仍首选对应音色的成品。只有备用语音本身可用才跳过重试。
            if not self.voice_locked and previous == voice and time.monotonic() < retry_at:
                hit = edge_tts.cached(text, voice)
                if hit:
                    return Path(hit[0]).read_bytes(), hit[1]
                if not (store.config().get("tts") or {}).get("enabled"):
                    backup = tts.local_fallback(text)
                    if backup:
                        self._voice_source.name = "windows"
                        store.audit("tts.local_fallback", "system", "Windows zh-CN")
                        return backup
            timeout = 2.5 if text.startswith("现在是北京时间") else 4
            path, duration = edge_tts.synthesize(text, voice, timeout=timeout)
            return Path(path).read_bytes(), duration
        except (edge_tts.EdgeTTSError, OSError, subprocess.TimeoutExpired) as e:
            # TimeoutExpired 的原文包含进程参数和回答，不能抄进日志。
            self.last_error = "Edge 语音准备超时" if isinstance(e, subprocess.TimeoutExpired) else "Edge 语音准备失败"
            store.audit("edge_tts.fallback", "system", type(e).__name__)
        if self.voice_locked:
            self._voice_source.name = "engine"
            # 桌面版的 /human 正是试听调用。锁定时不准进入系统女声或另一家服务。
            if getattr(self.engine, "mode", "") == "audio":
                self.last_error = "当前音色暂时不可用，已阻止切换系统音色"
            else:
                self.last_error = "预合成未完成，已改用同音色的试听通道"
            return None, None
        cfg = store.config().get("tts") or {}
        if cfg.get("enabled"):
            try:
                self._voice_source.name = "external"
                return realtime.VOICE.call(tts.synthesize, cfg, text, timeout=4)["wav"], None
            except (tts.TTSError, OSError, subprocess.TimeoutExpired) as e:
                self.last_error = "备用语音服务未就绪"
                store.audit("tts.fallback", "system", type(e).__name__)
        backup = tts.local_fallback(text)
        if backup:
            self._voice_source.name = "windows"
            self._voice_retry = (voice, time.monotonic() + 25)
            store.audit("tts.local_fallback", "system", "Windows zh-CN")
            return backup
        store.audit("tts.local_unavailable", "system", "engine fallback")
        return None, None

    def _play(self, utt):
        with self._submit_lock:
            estop_count = self._estop_count
            prepared = self._prepared.pop(utt["id"], None)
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
                    store.stage_release_observed(stage)
                    store.utterance_state(utt["id"], "canceled", "stage_gone")
                    store.audit("utterance.canceled", "system", f"{utt['id'][:8]} stage_gone")
                    return
            except EngineError:
                pass  # 引擎未提供会话列表时以 /is_speaking 为准
            # 回答/转人工要等讲解句自然说完（软插播）；连播一组最长可到 180 秒，
            # 用短上限会把它判成 engine_busy 丢掉。讲解句自身仍用短上限防止卡死。
            wait_cap = ANSWER_WAIT_MAX if utt["kind"] in ("answer", "handoff", "direct") else 10.0
            if not self._wait_idle(sid, max_wait=wait_cap):
                store.utterance_state(utt["id"], "canceled", "engine_busy" if not self.estop else "estop")
                store.audit("utterance.canceled", "system", f"{utt['id'][:8]} engine_busy")
                return
        except EngineError as e:
            store.utterance_state(utt["id"], "canceled", "engine_unreachable")
            self.last_error = str(e)
            return
        script = utt["kind"] in ("script", "script_batch")
        voice, revision = self.voice, self._voice_epoch
        self._voice_source.name = "cache"
        external = self._external_locked()
        if script and external:
            audio, duration = self._answer_audio(utt["text"])
        elif script:
            audio, duration = self._script_audio(utt, stage)
            if audio is None and (utt.get("sku") in self._segments or getattr(self.engine, "mode", None) == "audio"):
                # 已锁定的本机直播首段直接走试听通道，避免先等一次问答超时再从头合成。
                if self.voice_locked and getattr(self.engine, "mode", "") != "audio":
                    self._voice_source.name = "engine"
                else:
                    audio, duration = self._answer_audio(utt["text"])
        elif prepared and prepared[0] == voice and prepared[4] == revision:
            _, audio, duration, self._voice_source.name, _ = prepared
        else:
            audio, duration = self._answer_audio(utt["text"])

        # 上传互斥只约束正常提交和试听。急停不会等 HTTP 返回。
        with self._send_lock:
            with self._submit_lock:
                if self._stop.is_set() or self._estop_count != estop_count:
                    store.utterance_state(utt["id"], "canceled", "estop")
                    return
                row = store.get_utterance(utt["id"])
                if not row or row["state"] not in ("queued", "dispatching"):
                    return
                if script and (self._preparing_answers or not self.loop):
                    reason = "break_in" if self._preparing_answers or self._resume_loop_after_answer else "loop_off"
                    store.utterance_state(utt["id"], "canceled", reason)
                    return
                if not self._same_stage(sid, epoch) or store.stage_get().get("lease_id") != stage.get("lease_id"):
                    store.utterance_state(utt["id"], "canceled", "session_changed")
                    return
                ok, reason = self.gate(utt)
                if not ok:
                    store.utterance_state(utt["id"], "canceled", reason)
                    store.audit("utterance.canceled", "system", f"{utt['id'][:8]} {reason}")
                    return
                if self.paused or voice != self.voice or revision != self._voice_epoch:
                    store.utterance_state(utt["id"], "queued")
                    self._wake.set()
                    return
                if audio is None and (external or getattr(self.engine, "mode", "") == "audio"):
                    store.utterance_state(utt["id"], "canceled", "voice_unavailable")
                    if script:
                        self.pause("voice_unavailable")
                    return
                self._preview_session = None
                self._interrupted.clear()
                parts = self._segments.get(utt.get("sku")) if script else None
                if parts:
                    pos = store.script_index() % len(parts)
                    if parts[pos] != utt["text"]:
                        store.utterance_state(utt["id"], "canceled", "script_position_changed")
                        return
                    self._auto_pending = {"id": utt["id"], "segment": utt["sku"], "version": utt["catalog_version"],
                                          "pos": pos, "next": (pos + 1) % len(parts)}
                self.current = {"id": utt["id"], "text": utt["text"], "kind": utt["kind"]}
                store.utterance_state(utt["id"], "playing",
                                      fields={"dispatched_at": store.iso(), "sessionid": sid})
            used_tts = audio is not None
            error = None
            try:
                if used_tts:
                    self.engine.speak_audio(sid, audio, text=utt["text"])
                else:
                    self.engine.human(sid, utt["text"], voice=voice, interrupt=False)
            except EngineError as exc:
                error = exc
            with self._submit_lock:
                canceled = self._interrupted.is_set() or self._estop_count != estop_count
                if not canceled and error:
                    # 请求可能已被引擎接收，回执丢失时不能再改用文本重播。
                    store.utterance_state(utt["id"], "unknown", f"engine:{error}")
                    self.last_error = str(error)
                    self.current = None
                    self._hold("engine_submit_failed")
                    return
            if canceled:
                self._interrupt_session(sid)
                return
            source = self._voice_source.name if used_tts else "engine"
            actual = {"windows": "Windows 中文系统音色", "external": (store.config().get("tts") or {}).get("voice")}.get(source, voice)
            self.last_voice = dict(source=source, voice=actual, kind=utt["kind"])
            if source in ("engine", "edge", "cache", "external"):
                self.last_error = ""
            store.audit("playout.voice", "system", source + " " + (voice if source in ("engine", "edge", "cache") else ""))
            if used_tts and duration is not None:
                action = "playout.preload_play" if source == "cache" else "playout." + source + "_tts"
                store.audit(action, "system", f"{duration:.1f}s")
        # 轮询不占提交锁。每次写回前与硬打断互斥，取消后绝不能再标记为
        # playing / played，也不能因正在等待起播而误触发 no_start 安全保持。
        try:
            spoke = self._wait_speaking(sid, start_timeout=15.0)
            with self._submit_lock:
                if self._interrupted.is_set():
                    return
                if self.estop:
                    store.utterance_state(utt["id"], "canceled", "estop")
                    return
                if not spoke:
                    self.current = None
                    store.utterance_state(utt["id"], "unknown", "no_start")
                    store.audit("utterance.unknown", "system", f"{utt['id'][:8]} no_start")
                    self._hold("no_start")
                    return
                store.utterance_state(utt["id"], "playing", fields={"spoke_at": store.iso()})
                if parts and self._auto_pending and self._auto_pending["id"] == utt["id"]:
                    self._auto_pending["segment_started"] = True
            ended = self._wait_quiet(sid, 180.0 if utt["kind"] == "script_batch" else 90.0,
                                     required=1 if used_tts else 3)
            with self._submit_lock:
                if self._interrupted.is_set():
                    return
                self.current = None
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
                        store.script_index_set(0 if self._auto_pending.get("batch") else self._auto_pending["next"])
                        self._auto_pending = None
        except EngineError as e:
            with self._submit_lock:
                if self._interrupted.is_set():
                    return
                self.current = None
                stalled = isinstance(e, _AudioStalled)
                store.utterance_state(utt["id"], "unknown", "audio_stalled" if stalled else f"engine:{e}")
                self.last_error = str(e)
                self._hold("audio_stalled" if stalled else "engine_lost")
        finally:
            with self._submit_lock:
                self.current = None

    def _poll_output(self, sid):
        speaking = self.engine.speaking(sid)
        if self.audio_stalled and self.audio_stalled():
            raise _AudioStalled("声卡连续 3 秒未能写入，已停止排播并保留讲稿进度。请检查 Windows 输出设备。")
        return speaking

    def _wait_speaking(self, sid, start_timeout):
        deadline = time.time() + start_timeout
        while not self._interrupted.is_set() and time.time() < deadline:
            if self._sync().get("estop"):
                return False
            if self._poll_output(sid):
                return True
            self._interrupted.wait(0.1)
        return False

    def _wait_quiet(self, sid, max_wait, required=1):
        """等说完。本地合成的整段音频一次推给引擎，1 次静音确认足够，不必 3 次。"""
        deadline = time.time() + max_wait
        quiet = 0
        while not self._interrupted.is_set() and time.time() < deadline:
            if self._sync().get("estop"):
                return False
            if self._poll_output(sid):
                quiet = 0
            else:
                quiet += 1
                if quiet >= required:
                    return True
            self._interrupted.wait(0.15)
        return False
