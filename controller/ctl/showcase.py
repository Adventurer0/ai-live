"""弹幕点播编排。发起讲解、助手回读、背景呈现、实际播完是四个独立条件。"""
from __future__ import annotations

from collections import deque
import re
import threading
import time
import uuid

from . import interaction, links, qa, scenery, store
from . import shop_bridge as shop
from .shop_bridge import CheckFailed


def _chunks(text, limit=120):
    while len(text) > limit:
        cut = max(text.rfind(c, 0, limit) for c in "。？！；!?") + 1
        if cut < limit // 2:
            cut = max(text.rfind(c, 0, limit) for c in "，、, ") + 1
        if cut < limit // 2:
            cut = limit
        yield text[:cut]
        text = text[cut:].strip()
    if text:
        yield text


class Director:
    def __init__(self, playout, feed, scene, bridge, reply, *, clock=time.monotonic):
        self.playout, self.room = playout, playout.room_id
        self.feed, self.scene, self.bridge, self.reply = feed, scene, bridge, reply
        self.clock = clock
        self.guard = threading.RLock()       # 仅用于点播入队和取队，不在此锁内等待远端
        self.transition = threading.RLock()  # 本机切卡与操作员命令串行
        self.stop_event, self.wake = threading.Event(), threading.Event()
        self.thread = threading.Thread(target=self._run, name="shop-presenter", daemon=True)
        self.cfg = links.read()
        self.items = links.catalog()
        self.pair = None
        self._bindings = links.bindings(self.cfg)
        self._coupons = {}
        self.last_read = self.proof = None
        self.armed = self.activating = False
        self.message, self.phase = "", "off"
        self.queue = deque()
        self.last_monitor = self.last_observed = 0
        self._clear()
        self.playout.shop_ready = self.ready
        self.playout.shelf_warning = self.script_warning
        self.scene.configure(self.cfg["video"], self.items)

    def _clear(self):
        self.session, self.current, self.focus, self.home = None, None, None, None
        self.snapshot, self.stage, self.pending = {}, None, None
        self.epoch = self.started = self.enrolled = self.until = self.deadline = 0
        self.rows, self.cover = [], None
        self.ready_time = 0
        self.queue.clear()

    def start(self):
        self.feed.shop = self
        self.thread.start()

    def close(self):
        self.stop_event.set()
        self.wake.set()
        if self.feed.shop is self:
            self.feed.shop = None
        if self.pair and self.pair.feed.shop is self.pair:
            self.pair.feed.shop = None
        self.disable("工作台已退出")
        if self.thread.is_alive():
            self.thread.join(4)
        self.scene.stop()

    def report(self, token, obj):
        return self.bridge.report(token, obj)

    def _current_proof(self):
        found = self.proof
        if found and found["session"] == self.feed.session() and self.clock() - found["at"] <= 180:
            return found
        return None

    def shelf(self):
        """过期列表仅用于对照已有绑定，切卡仍需三分钟内的新鲜凭据。"""
        if self.armed:
            return self.snapshot
        found = self.last_read
        return found["rows"] if found and found["session"] == self.feed.session() else {}

    def _valid_coupons(self, rows, bound):
        if not self._coupons:
            return {}
        session, day = self.feed.session(), store.today()
        return {n: receipt for n, receipt in self._coupons.items()
                if n in rows and receipt[:4] == (session, day, bound.get(n), shop.fingerprint({n: rows[n]}))}

    @property
    def bindings(self):
        bound = self._bindings
        if not self.last_read:
            return bound
        rows = self.shelf()
        checks = self._valid_coupons(rows, bound)
        result = dict(bound)
        for n, row in rows.items():
            if n in checks:
                result[n] = dict(bound[n], _coupon=checks[n][4])
            elif n in bound and row.get("priceKind") == "coupon" and not shop.mismatch(row, bound[n]):
                result[n] = dict(bound[n], _coupon_price=True)
        return result

    def _check_coupons(self, data, rows):
        requested = data.get("coupon_checks", [])
        if not isinstance(requested, list) or len(requested) > 100:
            raise CheckFailed("请逐行核对券后价")
        if not requested:
            return {}
        proof = self._current_proof()
        if not proof or proof["id"] != data.get("read_id"):
            raise CheckFailed("核价所用的货架已过期，请重新读取并确认券后价")
        bound = links.bindings(links.validate(data, links.catalog(), complete=False))
        checks = {}
        for check in requested:
            n = check.get("number") if isinstance(check, dict) else None
            if type(n) is not int or n not in bound or n in checks:
                raise CheckFailed("核价链接重复或未绑定")
            coupon = shop.confirm_coupon(rows.get(n), bound[n], check)
            checks[n] = (proof["session"], store.today(), bound[n], shop.fingerprint({n: rows[n]}), coupon)
        # 编辑期间商品可能已被换掉。保存之前只读复核，绝不下发讲解操作。
        current = self.bridge.read(proof["session"])
        if (self._current_proof() is not proof or shop.fingerprint(current) != shop.fingerprint(rows)):
            self.proof = None
            self.last_read = dict(proof, rows=current)
            self._coupons = {}
            raise CheckFailed("货架已变化，请重新读取并确认券后价")
        return checks

    def script_warning(self, sku, rows=None, *, bound=None, version=None):
        rows = self.shelf() if rows is None else rows
        if not rows or not any(r.get("priceKind") for r in rows.values()):
            return ""
        info = self.items.get(sku, {})
        # 绑定依赖已审核的商品资料。改稿或改价后，旧绑定不能直接用于新稿。
        if self.cfg["revision"] and self.cfg["catalog_version"] != (store.catalog_version() if version is None else version):
            return "商品资料已更新，请在「商品切换」重新核对讲稿和报价并保存"
        # 只核对原稿里明写的编号，不自动改写正式稿。
        if bound is None:
            bound = self.bindings
        for n in info.get("references", []):
            binding = bound.get(n)
            if not binding or binding["sku"] != sku or shop.mismatch(rows.get(n), binding):
                return f"「{info['name']}」原稿提到 {n} 号，但与本场绑定或价格不符，请先核对讲稿"
            approved = {q["quote"] for q in info.get("quotes", []) if q["number"] == n}
            if approved and binding["quote"] not in approved:
                return f"「{info['name']}」讲稿中的 {n} 号与资料标注的套餐报价不一致，请核对编号和讲稿"
        for n, binding in bound.items():
            if binding["sku"] == sku:
                issue = shop.mismatch(rows.get(n), binding)
                if issue:
                    return issue
        return ""

    def status(self, *, detail=False):
        proof = self._current_proof()
        with self.guard:
            active = self.armed
            observed = self.shelf()
            bound = self.bindings
            conflicts = {str(n): issue for n, b in bound.items()
                         if observed and (issue := shop.mismatch(observed.get(n), b))}
            version = store.catalog_version() if observed else None
            warnings = {sku: issue for sku in self.items
                        if (issue := self.script_warning(sku, observed, bound=bound, version=version))}
            data = {"dual": self.pair.status() if self.pair else {}, "armed": active, "phase": self.phase, "message": self.message,
                    "connected": bool(self.feed.session()), "current": self.current,
                    "focus": (self.focus or {}).get("number"), "home": (self.home or {}).get("number"),
                    "queue": [r["number"] for r in self.queue], "seconds_left": max(0, round(self.until - self.clock())),
                    "read_id": proof["id"] if proof else "", "observed": list(observed.values()),
                    "coupons": {str(n): b["_coupon"] for n, b in bound.items() if "_coupon" in b},
                    "conflicts": conflicts, "script_warnings": warnings,
                    "video": self.scene.status(detail=detail), "revision": self.cfg["revision"]}
        if detail:
            with store.read_snapshot():
                data.update(settings=self.cfg, catalog=links.catalog(), catalog_version=store.catalog_version(),
                            card_epoch=store.room_card(self.room)["card_epoch"], default_folder=str(scenery.default_folder()),
                            desktop=callable(getattr(self.bridge, "notify", None)))
        return data

    def _check_saved(self, data):
        if self.cfg["revision"] != data.get("revision") or self.cfg["catalog_version"] != store.catalog_version():
            raise CheckFailed("商品资料或绑定发生变化，请重新读取、核对并保存")
        items = links.catalog()
        links.validate(self.cfg, items)
        if not self.armed:
            self.items = items

    def command(self, data):
        op = data.get("action")
        if op in ("dual_read", "dual_switch", "dual_follow", "dual_stop"):
            if self.pair is None:
                raise CheckFailed("双端跟随需要桌面助手")
            return self.pair.command(data)
        if op == "disable":
            self.disable("已转人工，请重新核对实际讲解卡")
        elif op == "show_video":
            self.scene.show()
        elif op == "list_video":
            try:
                return {"files": scenery.video_library(data.get("folder"))}
            except (OSError, RuntimeError) as exc:
                raise CheckFailed("无法读取素材，请检查文件夹路径和权限") from exc
        elif op == "plan":
            return self.plan(data)
        else:
            with self.transition:
                if self.pair and self.pair.active:
                    raise CheckFailed("请先停止双端跟随")
                if self.armed or self.activating:
                    raise CheckFailed("本场自动切卡已启用，修改前请先转人工")
                if op == "save":
                    video = scenery.validate_video(data.get("video"))
                    known = self.shelf()
                    if known:
                        for row in data.get("links", []) if isinstance(data.get("links"), list) else ():
                            if isinstance(row, dict) and row.get("product_id"):
                                observed = known.get(row.get("number")) if type(row.get("number")) is int else None
                                if not observed or observed["id"] != row["product_id"]:
                                    raise CheckFailed("本场商品 ID 或编号已变化，请重新读取货架后绑定")
                    checks = self._check_coupons(data, known)
                    self.cfg = links.save(data, video)
                    self.items, self._bindings = links.catalog(), links.bindings(self.cfg)
                    self._coupons = {**self._valid_coupons(known, self._bindings), **checks}
                    self.scene.configure(video, self.items)
                    self._follow_card()
                    self.message = "已保存，自动切卡需要每场单独启用"
                elif op == "refresh_video":
                    self.items = links.catalog()
                    self.scene.configure(self.cfg["video"], self.items)
                    self._follow_card()
                elif op == "read":
                    self.proof = None
                    session = self.feed.session()
                    rows = self.bridge.read(session)
                    self._coupons = self._valid_coupons(rows, self._bindings)
                    self.last_read = self.proof = dict(session=session, rows=rows, id=uuid.uuid4().hex, at=self.clock())
                    self.message = "请逐行核对商品、链接和报价，本次读取 3 分钟内有效"
                elif op == "arm":
                    self.activating = True
                    try:
                        self._arm(data)
                    finally:
                        self.activating = False
                elif op == "manual":
                    self._manual(data)
                else:
                    raise ValueError("未知点播操作")
        return self.status(detail=True)

    def plan(self, data):
        parsed = links.parse(data.get("text"))
        if not parsed:
            return {"plan": "没有识别到明确链接点播，不切卡", "switch": False}
        bound = self.bindings
        nums = parsed["numbers"]
        if not bound or any(n not in bound for n in nums):
            return {"plan": "含未绑定的编号，不切卡", "switch": False}
        self._check_saved(data)
        rows = self.shelf()
        for n in nums:
            if rows and (issue := shop.mismatch(rows.get(n), bound[n])):
                return {"plan": issue + "。不切卡、不报价。", "switch": False}
        offers = "".join(links.offer(bound[n], self.items) for n in nums)
        if not parsed["request"]:
            if links._NEGATIVE.search(parsed["text"]) and not qa.find_field(parsed["question"]):
                return {"plan": "没有明确点播，不切卡。", "switch": False}
            return {"plan": "只答问题，不切卡。可用报价为" + offers, "switch": False}
        sku = bound[nums[0]]["sku"]
        return {"plan": offers + ("先回答附带问题，再讲解。" if parsed["question"] else "") + self.cfg["talks"][sku],
                "switch": True, "numbers": nums, "sku": sku, "seconds": self.cfg["seconds"]}

    def _manual(self, data):
        self._check_saved(data)
        link = self.bindings.get(links.bounded(data.get("number"), 1, 999, "链接号"))
        evidence = str(data.get("evidence") or "").strip()
        card_id = str(data.get("card_id") or "").strip()
        if not link or not evidence or not card_id or card_id.lower().startswith("mock-") or data.get("verified") is not True:
            raise CheckFailed("请核对实际商品，填写实际卡 ID 和核对依据")
        if len(card_id) > 100 or len(evidence) > 160:
            raise CheckFailed("卡 ID 或核对依据过长")
        if self.playout.mode == "live" and self.playout.card_mode != "manual":
            raise CheckFailed("正式人工核卡请使用人工核卡模式")
        self._adopt(link, card_id, "manual", evidence, data.get("card_epoch"))
        self._follow_card()
        self.message = "已记录人工核对，软件未操作平台讲解按钮"

    def _adopt(self, link, ident, kind, evidence, epoch):
        def validate():
            if store.switch_active(self.room) or store.room_card(self.room)["card_epoch"] != epoch:
                return 409, {"error": "当前商品卡已变化或等待对账，请刷新后重试"}
            if self.cfg["catalog_version"] != store.catalog_version():
                return 409, {"error": "请重新核对商品资料"}
            if kind == "assistant" and self.feed.session() != self.session:
                return 409, {"error": "场次已改变"}
        def commit():
            if invalid := validate():
                return invalid
            return 200, store.set_room_card(self.room, link["sku"], ident, epoch + 1, "confirmed", kind, evidence)
        same = store.room_card(self.room)["sku"] == link["sku"]
        code, card = self.playout.change_card(validate, commit, stop_old=True, cursor=None if same else 0)
        if code != 200:
            raise CheckFailed(card["error"])
        return card

    def _arm(self, data):
        self._check_saved(data)
        proof = self._current_proof()
        if not proof or proof["id"] != data.get("read_id") or data.get("verified") is not True:
            raise CheckFailed("请先读取本场助手列表并逐行确认商品和价格")
        if not self.cfg["video"]["enabled"]:
            raise CheckFailed("请先开启并保存背景输出，可在无素材时使用中性底")
        stage = store.stage_get()
        if not stage.get("sessionid") or stage["state"] != "live" or not stage.get("lease_id"):
            raise CheckFailed("请先等数字人画面连接")
        if self.playout.paused or self.playout.estop or self.playout.safe_hold:
            raise CheckFailed("请先检查排播状态并恢复")
        if not self.scene.status()["ready"]:
            raise CheckFailed("背景尚未输出，请检查背景窗口或虚拟摄像头")
        rows = self.bridge.read(proof["session"])
        if shop.fingerprint(rows) != shop.fingerprint(proof["rows"]) or shop.active(rows) != shop.active(proof["rows"]):
            self._coupons = self._valid_coupons(rows, self._bindings)
            self.last_read = dict(proof, rows=rows)
            self.proof = None
            raise CheckFailed(shop.ERRORS["changed"])
        shop.check_map(rows, self.bindings)
        n = shop.active(rows)
        if problem := self.script_warning(self.bindings[n]["sku"], rows):
            raise CheckFailed(problem)
        self.session = proof["session"]
        try:
            card = self._adopt(self.bindings[n], shop.card_id(rows[n]), "assistant", f"本场核对{n}号", data.get("card_epoch"))
        except Exception:
            self.session = None
            raise
        self.current, self.snapshot, self.epoch = n, rows, card["card_epoch"]
        self.stage = stage["session_epoch"], stage["lease_id"]
        self.authorized_day = store.today()
        self.enrolled = self.last_observed = self.clock()
        self.message, self.phase = "本场已授权，正在核对背景", "video"
        self.proof = None
        self.armed = True
        self._show_video()
        self.wake.set()
        store.audit("showcase.arm", "operator", f"已核对 {len(self.bindings)} 个链接，当前 {n} 号")

    def clear_requests(self):
        with self.guard:
            while self.queue:
                row = self.queue.popleft()
                store.inbox_mark(row["inbox_id"], "silent", "operator_clear")

    def disable(self, message="已转人工", *, failed=False):
        # 先截断在途门禁，操作员不必等待助手返回才停止新的点击。
        self.armed = False
        with self.transition:
            if self.pair:
                self.pair.clear()
            if not self.session:
                self.proof = None
                return
            self.armed = False
            p = self.playout
            with p._submit_lock:
                p.spotlight = False
                store.retire_shop(self.room, message[:120])
                store.set_run_state()
                store.cancel_queued("shop_stopped")
                p._prepared.clear()
                p._next_wav = None
                p._resume_loop_after_answer = p.loop = False
                store.loop_flag(False)
                speaking = bool(p.current)
                if speaking:
                    p._cancel_current("shop_stopped")
            if speaking:
                p._interrupt_current()
            self.scene.select("")
            with self.guard:
                self.clear_requests()
                if self.focus and self.focus.get("inbox_id") and self.phase != "holding":
                    store.inbox_mark(self.focus["inbox_id"], "silent", message[:120])
                self.proof = None
                self._clear()
                self.phase = "attention" if failed else "off"
                self.message = message
            store.audit("showcase.stop", "system" if failed else "operator", message[:120])

    def ready(self, card):
        # 排播锁内也会调用。不能等待切换锁或桌面消息。
        return (self.armed and self.phase in ("idle", "speaking", "holding")
                and card.get("card_epoch") == self.epoch and self.feed.session() == self.session
                and self.clock() - self.last_observed < 4.5 and self.authorized_day == store.today()
                and self.cfg["catalog_version"] == store.catalog_version() and self.scene.status()["ready"]
                and self.scene.sku == card.get("sku"))

    def on_request(self, token, epoch, event_id, text, occurred, birth):
        """只在已验真的助手分发线程调用，HTTP 模拟弹幕没有此入口。"""
        if not self.armed:
            return None
        parsed = links.parse(text)
        if not parsed or not parsed["request"]:
            return None
        n = parsed["numbers"][0]
        with self.guard:
            if (not self.armed or not self.session or self.session[:2] != (token, epoch)
                    or birth < self.enrolled or self.feed.session() != self.session):
                return {"state": "silent", "reason": "场次已变更"}
            if (n not in self.bindings or self.playout.paused or self.playout.estop or self.playout.safe_hold):
                return {"state": "silent", "reason": "链接未绑定或排播已暂停"}
            sku = self.bindings[n]["sku"]
            named = qa.find_skus(text, list(self.items.values()))
            if named and sku not in named:
                return {"state": "silent", "reason": "商品名和编号不一致"}
            record = store.inbox_insert("wxlive", self.room, event_id, text, occurred)
            if not record or record["state"] == "expired":
                return {"state": "duplicate" if not record else "expired", "reason": "重复或过期"}
            matches = [r for r in [self.focus, *self.queue] if r and r["number"] == n and not r.get("returning")]
            if matches:
                if parsed["question"] and not matches[0].get("question") and not matches[0].get("submitted"):
                    matches[0]["question"] = parsed["question"]
                state, note = "merged", f"已合并 {n} 号重复点播"
            else:
                self.queue.append(dict(number=n, question=parsed["question"], inbox_id=record["id"]))
                state, note = "requested", f"已收到 {n} 号点播"
            store.inbox_mark(record["id"], state, note, sku=sku)
            self.wake.set()
            return {"state": state, "reason": note}

    def _follow_card(self):
        if not self.cfg["video"]["enabled"]:
            return
        card = store.room_card(self.room)
        known = (card.get("platform_state") == "confirmed" and not store.switch_active(self.room)
                 and card.get("confirmation_kind") != "assistant")
        self.scene.select(card.get("sku") if known else "")

    def _verify(self):
        if not self.armed or self.feed.session() != self.session:
            raise CheckFailed("助手掉线或场次已改变，请重新核对本场商品")
        if self.playout.estop or self.playout.safe_hold or self.stop_event.is_set():
            raise CheckFailed("排播已停止，请人工核对本场商品")
        if self.cfg["catalog_version"] != store.catalog_version() or self.authorized_day != store.today():
            raise CheckFailed("商品资料或核对日期发生变化，请重新核对")
        card = store.room_card(self.room)
        if card["card_epoch"] != self.epoch or card["confirmation_kind"] != "assistant":
            raise CheckFailed("当前卡已被其他操作改变，请人工核对")
        stage = store.stage_get()
        age = store.stage_age_seconds(stage)
        if (self.stage != (stage["session_epoch"], stage.get("lease_id")) or stage["state"] != "live"
                or age is None or age > 45):
            raise CheckFailed("数字人画面已断开或重启，请重新核对")

    def _observe(self):
        rows = self.bridge.read(self.session)
        self._verify()
        if shop.fingerprint(rows) != shop.fingerprint(self.snapshot):
            self._coupons = self._valid_coupons(rows, self._bindings)
            self.last_read = dict(session=self.session, rows=rows)
            raise CheckFailed(shop.ERRORS["changed"])
        self.last_observed = self.clock()
        active = shop.active(rows)
        if self.pending:
            goal = self.pending["number"]
            if active not in (self.current, goal, None):
                raise CheckFailed("助手正在讲解其他商品，请转人工核对")
            self.pending["hits"] = self.pending["hits"] + 1 if active == goal else 0
        else:
            if active != self.current:
                raise CheckFailed("讲解卡已由其他人改变，已停止点播并转人工")
            shop.check_map(rows, self.bindings)
        self.snapshot = rows

    def _prepare_question(self, focus, link):
        focus["answer"] = ""
        focus["answer_ready"] = True
        if not focus.get("question"):
            return
        q = focus["question"]
        if links._PRICE.search(q) and qa.find_field(q) in (None, "price") and not links._PROMO.search(q):
            return
        focus["answer_ready"] = False
        focus["answer_deadline"] = self.clock() + 5
        def work():
            try:
                # 模型只能整理问题的回答，无权返回操作指令、卡号或素材名。
                reply = self.reply(q, link)
                if reply and not interaction.private(reply) and not links._BANNED_TALK.search(reply):
                    focus["answer"] = reply[:260]
            except Exception as exc:
                store.audit("showcase.question", "system", type(exc).__name__)
            finally:
                focus["answer_ready"] = True
                self.wake.set()
        threading.Thread(target=work, name="shop-question", daemon=True).start()

    def _begin(self, request):
        self._verify()
        n = request["number"]
        link = self.bindings[n]
        p = self.playout
        returning = request.get("returning")
        if self.clock() - self.last_observed > .35:
            self._observe()
        def validate():
            if p.paused or not self.armed or self.session != self.feed.session():
                return 409, {"error": "切换前助手或排播状态已改变"}
            if store.switch_active(self.room) or store.room_card(self.room)["card_epoch"] != self.epoch:
                return 409, {"error": "商品卡不一致，请重新核对"}
        def commit():
            if invalid := validate():
                return invalid
            self._verify()
            if not self.home:
                # change_card 已确认旧声停止。被打断的段落尚未推进，从该段恢复。
                self.home = dict(number=self.current, cursor=store.script_index())
            p.spotlight = True
            if n == self.current:
                return 200, {}
            result = store.switch_create(self.room, self.bindings[self.current]["sku"], link["sku"],
                                         f"shop:{n}:{uuid.uuid4().hex}", self.epoch, 15)
            if result["result"] != "new":
                return 409, {"error": "无法建立本次切卡记录，请核对实际商品"}
            return 200, result
        self.phase = "returning" if returning else "switching"
        self.message = f"正在{'回到' if returning else '切换到'} {n} 号，等待助手核对"
        self.until = self.started = 0
        self.rows = []
        code, result = p.change_card(validate, commit, stop_old=True, cursor=None)
        if code != 200:
            raise CheckFailed(result["error"])
        self._verify()
        if not returning:
            self._prepare_question(request, link)
        if n == self.current:
            self._show_video()
            return
        self.pending = dict(number=n, id=result["id"], hits=0)
        self.deadline = self.clock() + 10
        if link["sku"] != self.bindings[self.current]["sku"]:
            self.scene.select("")
        self._verify()
        if p.paused:
            raise CheckFailed("已暂停，请人工核对讲解卡")
        bound = self.bindings
        shop.check_map(self.snapshot, bound)
        self.bridge.take(self.session, self.snapshot, self.current, n, checked_link=bound[n])
        store.audit("showcase.take", "assistant", f"{self.current} -> {n} 号，仅已发起，等待回读")

    def _commit(self):
        n = self.pending["number"]
        link = self.bindings[n]
        shop.check_map(self.snapshot, self.bindings)
        def commit():
            self._verify()
            if shop.active(self.snapshot) != n or self.pending["hits"] < 2:
                return 409, {"error": "未能连续确认目标讲解卡"}
            outcome = store.switch_confirm(self.pending["id"], "assistant", shop.card_id(self.snapshot[n]),
                                           self.room, f"连续两次核对 {n} 号讲解中", "assistant", self.epoch)
            if outcome != "ok":
                return 409, {"error": "讲解卡回执过期或不一致，请人工核对"}
            return 200, store.room_card(self.room)
        pos = self.home["cursor"] if self.focus.get("returning") else 0
        code, card = self.playout.change_card(None, commit, cursor=pos)
        if code != 200 or card.get("sku") != link["sku"]:
            raise CheckFailed(card.get("error", "讲解卡与预期不符"))
        self.current, self.pending, self.epoch = n, None, card["card_epoch"]
        self._show_video()

    def _show_video(self):
        self.phase = "video"
        self.deadline = self.clock() + 8
        self.cover = self.scene.select(self.bindings[self.current]["sku"])
        self.message = f"{self.current} 号讲解卡已核对，正在确认画面"

    def _resume(self):
        with self.playout._submit_lock:
            if self.home:
                store.script_index_set(self.home["cursor"])
            self.home, self.focus, self.rows = None, None, []
            self.phase = "idle"
            self.playout.spotlight = False
            self.playout._wake.set()
        self.until = 0
        self.message = f"正在讲解 {self.current} 号，等待观众点播"

    def _enqueue(self, text):
        link = self.bindings[self.current]
        item = self.items[link["sku"]]
        p = self.playout
        with p._submit_lock:
            self._verify()
            if not self.ready(store.room_card(self.room)):
                raise CheckFailed("讲解卡或背景已失效，请人工核对")
            row = store.utterance_add("spot", text, sku=link["sku"], card_epoch=self.epoch,
                catalog_version=self.cfg["catalog_version"], priority=9, expires_seconds=240,
                actor="assistant", room_id=self.room, session_epoch=self.stage[0],
                run_epoch=store.run_state()["run_epoch"],
                valid_until=min(filter(None, (item["price_until"], item["script_until"])), default=""),
                evidence={"number": self.current, "revision": self.cfg["revision"]})
            if not row:
                raise CheckFailed("排播状态已改变，点播未提交")
            self.rows.append(row["id"])
            p._wake.set()

    def _speak(self):
        f = self.focus
        if not f or f.get("returning"):
            self._resume()
            return
        link = self.bindings[self.current]
        f["submitted"] = True
        self.phase = "speaking"
        self.message = f"正在讲解 {self.current} 号，讲完后按队列继续"
        self._enqueue(links.offer(link, self.items))
        store.inbox_mark(f["inbox_id"], "requested", "报价和短讲已排播", link["sku"], utterance_id=self.rows[0])

    def _next(self):
        p = self.playout
        if p.paused or p._preparing_answers or (p.current and p.current["kind"] not in ("script", "script_batch")):
            return
        with self.guard:
            if self.queue:
                self.focus = self.queue.popleft()
            elif self.home and self.home["number"] != self.current:
                self.focus = {"number": self.home["number"], "returning": True}
            elif self.home:
                self._resume()
                return
            else:
                return
        self._begin(self.focus)

    def _spoken(self):
        if not self.rows:
            raise CheckFailed("没有找到本次短讲")
        rows = [store.get_utterance(r) for r in self.rows]
        if any(not r or r["state"] in ("canceled", "unknown", "failed") for r in rows):
            raise CheckFailed("点播被取消或未能确认播完，请人工核对")
        if not self.started and (rows[0].get("spoke_at") or rows[0]["state"] == "played"):
            self.started = self.clock()
            self.until = self.started + self.cfg["seconds"]
        f = self.focus
        if not f.get("added"):
            if not f.get("answer_ready") and self.clock() < f["answer_deadline"]:
                return
            if f.get("answer"):
                for part in _chunks(f["answer"]):
                    self._enqueue(part)
            for part in _chunks(self.cfg["talks"][self.bindings[self.current]["sku"]]):
                self._enqueue(part)
            f["added"] = True
            return
        if all(r["state"] == "played" for r in rows):
            self.phase = "holding"
            self.message = f"{self.current} 号已讲完，达到最短时长后继续"
            store.inbox_mark(f["inbox_id"], "answered", "点播已播完", self.bindings[self.current]["sku"],
                             utterance_id=self.rows[0])
            store.audit("showcase.played", "assistant", f"{self.current} 号报价和短讲已播完")

    def step(self):
        """状态推进只在一个工作线程中执行。每次最多提交一个讲解操作。"""
        now = self.clock()
        if self.pair and self.pair.active:
            self.pair.tick()
        if now - self.last_monitor > .8:
            self.last_monitor = now
            self.scene.watchdog()
            if not self.armed:
                self._follow_card()
        if not self.armed:
            return
        self._verify()
        if self.pending and now > self.deadline:
            raise CheckFailed("等待讲解中超时，已停播，请人工核对当前商品")
        if self.pending or now - self.last_observed >= 1.25:
            self._observe()
        if self.pending:
            if self.pending["hits"] >= 2:
                self._commit()
            return
        status = self.scene.status()
        if self.phase == "video":
            if status["generation"] == self.cover and status["ready"]:
                self._speak()
            elif self.clock() > self.deadline:
                raise CheckFailed("未收到背景画面回执，请检查窗口或引擎后人工核对讲解卡")
            return
        if not status["ready"] or status["generation"] != self.cover:
            raise CheckFailed("背景输出已中断，请检查背景窗口或引擎")
        if self.playout.paused:
            return
        if self.phase == "speaking":
            self._spoken()
        elif self.phase == "idle" or (self.phase == "holding" and self.clock() >= self.until):
            self._next()

    def _run(self):
        while not self.stop_event.is_set():
            self.wake.clear()
            try:
                with self.transition:
                    self.step()
            except CheckFailed as exc:
                if self.armed:
                    self.disable(str(exc), failed=True)
            except Exception as exc:
                if self.armed:
                    self.disable("点播发生异常，请人工核对讲解卡", failed=True)
                store.audit("showcase.error", "system", type(exc).__name__)
            self.wake.wait(.3 if self.pending else (.16 if self.armed else .85))
