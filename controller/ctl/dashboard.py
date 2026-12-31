"""直播控制台快照。状态读取不做舞台对账，不等引擎，不枚举形象文件。"""
import threading
import time

from . import collector, danmaku, interaction, store
from .engine import EngineError


class EngineProbe:
    """同一控制器的多个页面共享一次后台探测。引擎状态仅供显示，不参与派发。"""

    REFRESH_AFTER = 1.0
    STALE_AFTER = 6.0

    def __init__(self, engine):
        self.engine = engine
        self._lock = threading.Lock()
        self._worker = None
        self._stage_key = None
        self._updated = None
        self._sample = (None, None, "")

    def status(self, stage):
        sid = stage.get("sessionid")
        key = (str(sid) if sid is not None else "", stage.get("session_epoch"))
        with self._lock:
            age = time.monotonic() - self._updated if self._stage_key == key else None
            if age is None or age >= self.REFRESH_AFTER:
                if self._worker is None or not self._worker.is_alive():
                    self._worker = threading.Thread(target=self._refresh, args=(key,),
                                                    name="dashboard-engine", daemon=True)
                    self._worker.start()
            known = age is not None and age <= self.STALE_AFTER
            reachable, speaking, transport = self._sample if known else (None, None, "")
        return {"engine": self.engine.base, "engine_reachable": reachable,
                "engine_speaking": speaking, "transport": transport,
                "age_seconds": round(age, 2) if age is not None else None}

    def _refresh(self, key):
        # 只在更新结果时加锁，慢请求不能阻塞读者。
        try:
            sample = self._query(key[0])
        except EngineError:
            sample = (False, None, "")
        with self._lock:
            self._stage_key = key
            self._sample = sample
            self._updated = time.monotonic()

    def _query(self, sid):
        try:
            sessions = self.engine.session_info()
        except EngineError:
            # 旧引擎可能没有管理接口，此时仅检查服务是否可达。
            return self.engine.ping(), None, ""
        if not sid:
            # 引擎直出会话可能早于守护线程登记，避免这时引导操作员再开 WebRTC。
            virtual = any(item.get("transport") == "virtualcam" for item in sessions)
            return True, None, "virtualcam" if virtual else ""
        for item in sessions:
            if str(item.get("sessionid")) != sid:
                continue
            transport = item.get("transport")
            if transport not in ("virtualcam", "webrtc", "audio"):
                transport = ""
            speaking = item.get("speaking")
            if not isinstance(speaking, bool):
                try:
                    speaking = self.engine.speaking(sid)
                except EngineError:
                    speaking = None
            return True, speaking, transport
        return True, None, ""


def card_capabilities(room, card_mode, card, run, mode="rehearsal"):
    supported = card_mode == "manual" or (card_mode == "mock" and mode != "live")
    allowed = supported and not (run.get("estop") or run.get("safe_hold"))
    return {"room_id": room, "mode": card_mode,
            "can_request": allowed and store.card_ready(card, mode, card_mode),
            "can_verify": allowed and card_mode == "mock", "can_set": allowed,
            "platform_state": card["platform_state"], "card_epoch": card["card_epoch"], "sku": card["sku"]}


def danmaku_status(cfg, settings=None, desktop=False):
    settings = settings if settings is not None else store.config()
    model = settings.get("llm") or {}
    status = collector.FEED.status() if collector.FEED.active else danmaku.RECEIVER.status()
    return {"receiver": status, "config": cfg, "desktop": desktop,
            "model": {"name": model.get("model"), "enabled": bool(model.get("enabled")),
                      "mode": model.get("mode")},
            "hint": "启动自动接收后，在视频号助手确认登录和直播状态。"}


def snapshot(runtime, room, mode, card_mode):
    with store.read_snapshot():
        stage = store.stage_get()
        card = store.room_card(room)
        current = store.q1("SELECT name FROM product WHERE sku=? AND status='active'", (card.get("sku"),))
        if current:
            card["name"] = current["name"]
        run = store.run_state()
        queue = store.queue_snapshot()
        stats = store.stats(queue)
        cursor = store.script_index()
        position = runtime.playout.script_position(card.get("sku"), cursor)
        switches = store.switches_recent(5, room=room)
        card["ready"] = store.card_ready(card, mode, card_mode)
        review = store.script_review(card.get("sku")) or {}
        card["script_ready"] = mode != "live" or bool(review.get("valid"))
        card["script_fact_notice"] = store.script_fact_notice(review)
        inbox = store.inbox_recent(30)
        cfg = store.config()

    # 只公开显示所需字段，避免返回舞台租约、密钥、提示词和形象列表。
    stage["leased"] = bool(stage.pop("lease_id", ""))
    config = {"avatar_id": cfg.get("avatar_id"), "voice_id": cfg.get("voice_id"),
              "break_in": {k: (cfg.get("break_in") or {}).get(k, True) for k in ("enabled", "soft")}}
    settings = cfg.get("interaction") or {}
    config["interaction"] = {"scope": settings.get("scope", "product"),
                             "auto_start": bool(settings.get("auto_start")), "sku": card.get("sku"),
                             "revision": settings.get("revision", 0),
                             "presets": interaction.preset_text(settings, card.get("sku"))}
    config["break_in"]["wait_ready"] = (cfg.get("break_in") or {}).get("wait_ready")
    dm_cfg = {k: v for k, v in (cfg.get("danmaku") or {}).items() if k in store.DEFAULT_CONFIG["danmaku"]}
    return {
        "state": {"room": room, "card": card, "stage": stage, "run": run,
                  "playout": runtime.playout.snapshot(), "stats": stats, "queue": queue,
                  "live_tools": {"paragraph": position, "cursor": cursor},
                  "switches": switches, "config": config, "card_mode": card_mode, "mode": mode,
                  "lease_age": store.stage_age_seconds(stage)},
        "health": runtime.dashboard_probe.status(stage),
        "caps": card_capabilities(room, card_mode, card, run, mode),
        "inbox": {"inbox": inbox, "counts": stats["inbox"]},
        "dm": danmaku_status(dm_cfg, cfg, callable(getattr(runtime, "notify_feed", None))),
    }
