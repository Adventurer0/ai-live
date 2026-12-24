"""无浏览器舞台：引擎用 virtualcam 直出时，会话不由浏览器建立，租约也没人续。

原来舞台页（static/stage.html）负责两件事：建立引擎会话、定时心跳续租。把引擎换成
`--transport virtualcam` 后画面直接进虚拟摄像头，浏览器可以完全不打开，于是这两件事
都没人做了，排播闸门会因为 `stage_not_live` / 租约过期而拒绝派发（现象：弹幕命中后
utterance 直接 canceled，reason=stage_gone）。

这个模块补上缺的那一环：发现引擎里有 transport=virtualcam 的会话，就把它登记成舞台
会话并持续续租。浏览器舞台优先，同一会话换了租约也要让位。

约定：
- 只认引擎自己报出来的会话，不自造 sessionid；
- 引擎里没有 virtualcam 会话（例如换回 webrtc）时撤销自己的登记；
- 任何异常都不抛出，避免打挂控制器主循环。
"""
import threading
import uuid

from . import store
from .engine import EngineError
from .playout import LEASE_MAX_AGE

TICK = 10.0  # 续租间隔；LEASE_MAX_AGE 是 45 秒，留足重试余量


class HeadlessStage:
    def __init__(self, engine):
        self.engine = engine
        self._sid = ""
        self._lease = ""
        self._stop = threading.Event()
        self._thread = None

    def start(self):
        if self._thread and self._thread.is_alive():
            return
        self._stop.clear()
        self._thread = threading.Thread(target=self._loop, name="headless-stage", daemon=True)
        self._thread.start()

    def stop(self):
        self._stop.set()

    def release_own(self):
        with store.LOCK:
            if self._lease and store.stage_get().get("sessionid") == self._sid:
                store.stage_release(self._lease)
            self._sid = self._lease = ""

    def status(self):
        return {"sessionid": self._sid, "leased": bool(self._lease)}

    def _virtualcam_session(self):
        """None 表示本轮无法判断，空串表示确认没有直出会话。"""
        try:
            items = self.engine.session_info()
        except EngineError:
            return None
        for item in items:
            audio = getattr(self.engine, "mode", None) == "audio" and item.get("transport") == "audio"
            if audio or item.get("transport") == "virtualcam":
                sid = item.get("sessionid")
                return str(sid) if sid is not None and sid != "" else None
        return ""

    def _loop(self):
        while not self._stop.wait(TICK):
            try:
                self._tick()
            except Exception:
                pass

    def _tick(self):
        sid = self._virtualcam_session()
        if sid is None:
            # 暂时失联时不撤销也不续租。长时间失联仍由排播门禁拦截。
            return
        if not sid:
            self._retire()
            return

        # 与控制器内其他舞台写操作互斥，登记会话和租约只写一次。
        with store.LOCK:
            if self._stop.is_set():
                return
            st = store.stage_get()
            cur = st.get("sessionid")
            ours = self._lease and st.get("lease_id") == self._lease and cur == self._sid
            if ours and cur == sid and st.get("state") == "live":
                if not store.stage_touch(self._lease):
                    self._sid, self._lease = "", ""
                return
            if not ours and cur and st.get("state") in ("live", "recovering"):
                # 同 ID 也可能换了持有人。控制器重启后只接管已经过期的同 ID 登记。
                age = store.stage_age_seconds()
                if cur != sid or age is None or age <= LEASE_MAX_AGE:
                    self._sid, self._lease = "", ""
                    return
            epoch = int(st.get("session_epoch") or 0) + 1
            lease = str(uuid.uuid4())
            store.stage_set(sessionid=sid, epoch=epoch, state="live", lease_id=lease)
            self._sid, self._lease = sid, lease
        store.audit("stage.headless", "system", f"直出会话 {sid[:8]} 登记为舞台")

    def _retire(self):
        if not self._lease:
            return
        # 浏览器可能已经写入新的会话 ID，下一步才会换发租约。
        with store.LOCK:
            same_session = store.stage_get().get("sessionid") == self._sid
            released = same_session and store.stage_release(self._lease)
            self._sid, self._lease = "", ""
        if released:
            store.audit("stage.headless", "system", "引擎已无 virtualcam 会话，直出舞台登记已撤销")
