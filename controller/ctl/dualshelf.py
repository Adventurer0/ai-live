"""本场两个货架的身份、核价与回读。所有授权都只驻留内存。"""
import re
import time
import uuid
from decimal import Decimal

from . import douyin, links, shop_bridge as shop, store
from .shop_bridge import CheckFailed


def compatible(*fields):
    kinds = set()
    for field in fields:
        compact = re.sub(r"\s+", "", field)
        if re.search(r"单电|(?:一|1)块?电池", compact):
            kinds.add(1)
        if re.search(r"双电|(?:二|两|2)块?电池", compact):
            kinds.add(2)
    return len(kinds) < 2


def candidates(wx, dy, bound, settings):
    """核价不替代人工核对套餐。永远不以两边序号相同作为匹配证据。"""
    result = []
    for n, link in bound.items():
        a = wx.get(n)
        if (not a or not a["id"] or not link.get("product_id") or not a["price"]
                or not (a["active"] or a["canStart"]) or shop.mismatch(a, link)
                or link.get("_coupon", {}).get("manual")):
            continue
        amount = links._MONEY.search(link["quote"])
        if not amount or Decimal(amount[0].rstrip("元 ")) != Decimal(a["price"]):
            continue
        for line in settings["links"]:
            b = dy.get(line["number"])
            if not (b and line["sku"] == link["sku"] and line["confirmed"] and line["price"]
                    and compatible(link["quote"], a["title"], b["title"])
                    and b["price"] and b.get("priceKind", "fixed") == "fixed"
                    and (b["active"] or b["canStart"])
                    and Decimal(line["price"]) == Decimal(b["price"]) == Decimal(a["price"])):
                continue
            result.append(dict(wx=n, dy=b["number"], quote=link["quote"], sku=link["sku"],
                               title=a["title"], other=b["title"]))
    return result


def with_reasons(wx, dy, bound, state, pairs):
    """仅为操作员显示明细，不把展示字段带回助手或模型。"""
    dy_links = links.bindings(state)
    def reason(row, side):
        n = row["number"]
        link = (dy_links if side == "dy" else bound).get(n)
        if not link:
            return "未绑定，请在抖音助手选择本机商品" if side == "dy" else "请先在链接与报价绑定商品"
        if side == "wx":
            if not link.get("product_id"):
                return "请先绑定视频号商品 ID"
            if issue := shop.mismatch(row, link):
                return issue
            if link.get("_coupon", {}).get("manual"):
                return "仅人工核价，不能联动"
        elif not link.get("confirmed") or not link.get("price"):
            return "请在抖音助手填写到手价并勾选已核价"
        elif not row["price"] or Decimal(row["price"]) != Decimal(link["price"]):
            return "到手价与已确认的 " + link["price"] + " 元不一致"
        if not row["price"] or not (row["canStart"] or row["active"]):
            return "缺少明确到手价或讲解按钮不可用"
        if any(p[side] == n for p in pairs):
            return ""
        if side == "dy":
            for key, other in bound.items():
                a = wx.get(key)
                if a and other["sku"] == link["sku"] and a["price"] and Decimal(a["price"]) == Decimal(row["price"]):
                    if not compatible(other["quote"], a["title"], row["title"]):
                        return f"与视频号 {key} 号同价，但单、双电池套餐冲突"
        return "另一边没有已核对的同款同价套餐"
    return {key: [dict(r, issue=reason(r, key)) for r in rows.values()]
            for key, rows in (("wx", wx), ("dy", dy))}


class Pairing:
    def __init__(self, director, feed, bridge):
        self.d, self.feed, self.bridge = director, feed, bridge
        self.proof = self.active = None
        self.mapping = {}
        self.message = ""
        self.last = 0
        self.follow = self.pending = None
        self.sent = False
        self.observed = (None, None)
        self.next_check = 0
        self.stopping = False
        feed.shop = self
        director.pair = self

    def report(self, token, packet):
        return self.bridge.report(token, packet)

    def on_request(self, token, epoch, event_id, text, occurred, birth):
        # 跟随仅由货架状态触发，绝不从评论推断讲解操作。
        return None

    def current_number(self):
        active = self.active
        if active:
            if self.pending or self.feed.session() != active["session"] or time.monotonic()-self.last >= 4.5:
                return 0
            return self.observed[1]
        follow = self.follow
        if follow and follow[0] == self.feed.session():
            return follow[2] if store.room_card(self.d.room)["card_epoch"] == follow[1] else 0
        return None

    def status(self):
        return dict(armed=bool(self.active), message=self.message, mapping=self.mapping if self.active else {})

    def clear(self):
        self.active = self.proof = self.follow = self.pending = None
        self.mapping = {}
        self.message = ""

    def check(self, proof):
        if (not proof or proof["session"] != self.feed.session()
                or proof["wx_session"] != self.d.feed.session() or proof["day"] != store.today()
                or proof["version"] != store.catalog_version() or proof["rev"] != self.d.cfg["revision"]
                or proof["dy_rev"] != douyin.read()["revision"]):
            raise CheckFailed("两边场次、日期或绑定有变化，请重新读取核对")
        if self.stopping:
            raise CheckFailed("已停止双端跟随")
        if self.d.playout.estop or self.d.playout.safe_hold or self.d.stop_event.is_set():
            raise CheckFailed("排播已停止，不切卡")

    def read(self):
        self.proof = None
        self.message = ""
        state = douyin.read()
        session = self.feed.session()
        if state.get("room") != "shop" or not session or session[2] != "shop":
            raise CheckFailed("请在弹幕接入选择抖店中控台，登录并确认本场，等待接通")
        self.d.command({"action": "read"})
        p = self.d.proof
        if not p:
            raise CheckFailed("视频号货架读取失败")
        dy = self.bridge.read(session)
        possible = candidates(p["rows"], dy, self.d.bindings, state)
        proof = dict(session=session, wx_session=p["session"], day=store.today(), version=store.catalog_version(),
                     dy_rev=state["revision"], rev=self.d.cfg["revision"], dy=dy, wx=p["rows"],
                     read_id=p["id"], id=uuid.uuid4().hex, at=time.monotonic(), possible=possible,
                     epoch=store.room_card(self.d.room)["card_epoch"])
        self.check(proof)
        if (state.get("catalog_version") != proof["version"] or self.d.cfg["catalog_version"] != proof["version"]):
            possible = proof["possible"] = []
            self.message = "请重新核对并保存两边绑定"
        elif not possible:
            self.message = "没有已绑定且同商品、同核对价的组合。请核对套餐、券价和商品资料。"
        else:
            self.message = "请对照标题及套餐逐项勾选，核对结果三分钟内有效"
        self.proof = proof
        return dict(**self.status(), proof=proof["id"], pairs=possible,
                    **with_reasons(p["rows"], dy, self.d.bindings, state, possible))

    def rows(self, proof, side):
        self.check(proof)
        b, session = ((self.bridge, proof["session"]) if side == "dy"
                      else (self.d.bridge, proof["wx_session"]))
        rows = b.read(session)
        if shop.fingerprint(rows) != shop.fingerprint(proof[side]):
            raise CheckFailed("抖音或视频号商品列表、ID 或价格已改变，停止联动")
        self.check(proof)
        return rows

    def confirm(self, data):
        proof = self.proof
        if not proof:
            raise CheckFailed("请先重新读取两边货架")
        self.check(proof)
        if (time.monotonic()-proof["at"] > 180 or data.get("proof") != proof["id"]
                or proof["epoch"] != store.room_card(self.d.room)["card_epoch"]
                or data.get("verified") is not True or self.d.playout.paused):
            raise CheckFailed("请恢复排播并重新读取、勾选两边同款同套餐")
        mapping = {}
        choices = data.get("pairs")
        if not isinstance(choices, list) or not choices:
            raise CheckFailed("请选择要联动的套餐")
        for pair in choices:
            if not isinstance(pair, dict):
                raise CheckFailed("请重新核对商品")
            n, m = pair.get("wx"), pair.get("dy")
            if (type(n) is not int or type(m) is not int or n in mapping or m in mapping.values()
                    or not any(r["wx"] == n and r["dy"] == m for r in proof["possible"])):
                raise CheckFailed("只允许一对一联动已核对商品，请检查重复绑定或报价变化")
            mapping[n] = m
        for side in ("wx", "dy"):
            if shop.active(self.rows(proof, side)) != shop.active(proof[side]):
                raise CheckFailed("讲解卡已改变，请重新读取")
        self.proof = None
        return proof, mapping

    def take(self, proof, side, number, previous):
        rows = self.rows(proof, side)
        if shop.active(rows) != previous or self.d.playout.paused:
            raise CheckFailed("当前讲解或播放状态发生变化，已停止切卡")
        if previous == number:
            return
        if not rows[number]["canStart"]:
            raise CheckFailed("目标商品讲解按钮不可用")
        if proof is self.active and (self.stopping or store.room_card(self.d.room)["card_epoch"] != proof["epoch"]):
            raise CheckFailed("工作台商品已改变，停止跟随")
        self.sent = True
        if side == "dy":
            self.bridge.take(proof["session"], rows, previous, number)
        else:
            self.d.bridge.take(proof["wx_session"], rows, previous, number, checked_link=self.d.bindings[number])

    def preflight(self, proof, mapping, n):
        if type(n) is not int or n not in mapping:
            raise CheckFailed("未确认此组商品")
        d = self.d
        d._check_saved({"revision": proof["rev"]})
        link, m = d.bindings[n], mapping[n]
        if d.playout.mode == "live" and d.playout.card_mode != "manual":
            raise CheckFailed("请先在人工核卡模式下使用一键切换")
        if d.script_warning(link["sku"], proof["wx"]):
            raise CheckFailed("请先核对本款讲稿和货架")
        if store.switch_active(d.room):
            raise CheckFailed("仍有商品等待对账")
        if d.playout.paused or self.stopping or store.room_card(d.room)["card_epoch"] != proof["epoch"]:
            raise CheckFailed("排播或本机商品已变化，停止切卡")
        return link, m

    def switch(self, proof, mapping, n, *, observed=None):
        d = self.d
        link, m = self.preflight(proof, mapping, n)
        if observed is None:
            self.take(proof, "dy", m, shop.active(proof["dy"]))
            self.take(proof, "wx", n, shop.active(proof["wx"]))
        else:
            # 重新核对来源，再对尚未跟上的一边操作一次。绝不点击来源端或结束讲解。
            wx0, dy0 = observed
            if wx0 != n:
                if dy0 != m or shop.active(self.rows(proof, "dy")) != m:
                    raise CheckFailed("抖音已切到其他商品")
                self.take(proof, "wx", n, wx0)
            elif dy0 != m:
                if shop.active(self.rows(proof, "wx")) != n:
                    raise CheckFailed("视频号已切到其他商品")
                self.take(proof, "dy", m, dy0)
        hits = 0
        until = time.monotonic()+8
        while time.monotonic() < until:
            wx, dy = self.rows(proof, "wx"), self.rows(proof, "dy")
            if d.playout.paused:
                break
            if observed and (shop.active(wx) not in (None, n, observed[0]) or
                             shop.active(dy) not in (None, m, observed[1])):
                raise CheckFailed("两边讲解出现冲突")
            hits = hits+1 if shop.active(wx) == n and shop.active(dy) == m else 0
            if hits >= 2:
                self.check(proof)
                card = d._adopt(link, shop.card_id(wx[n]), "manual", f"两端回读 视频号{n} 抖音{m}", proof["epoch"])
                proof["epoch"] = card["card_epoch"]
                self.observed = n, m
                self.last = time.monotonic()
                self.follow = proof["session"], card["card_epoch"], m
                d._follow_card()
                d.last_read = dict(d.last_read, rows=wx)
                d.proof = None
                d.message = self.message = f"两边讲解中 · 视频号 {n} 号 / 抖音 {m} 号"
                store.audit("showcase.dual", "operator", self.message)
                return self.status()
            time.sleep(.3)
        raise CheckFailed("未连续两次确认双端讲解中")

    def command(self, data):
        action = data["action"]
        if action == "dual_stop":
            self.stopping = True
        with self.d.transition:
            if action == "dual_stop":
                self.clear()
                self.stopping = False
                self.message = "已停止跟随，未操作平台讲解按钮"
                return self.status()
            if self.active:
                raise CheckFailed("已在双端跟随，请先停止跟随")
            if self.d.armed or self.d.activating:
                raise CheckFailed("已有点播任务，请先转人工")
            if action == "dual_read":
                return self.read()
            proof, mapping = self.confirm(data)
            if action == "dual_switch":
                self.sent = False
                try:
                    return self.switch(proof, mapping, data.get("number"))
                except Exception as exc:
                    if not self.sent:
                        raise
                    self.follow = None
                    self.d.playout.pause("dual_unverified")
                    why = str(exc) if isinstance(exc, CheckFailed) else "讲解操作未确认"
                    self.message = f"{why}。可能只切了一边，已暂停排播，请手动核对，不自动重试"
                    raise CheckFailed(self.message) from exc
            if action != "dual_follow":
                raise CheckFailed("不支持此双端操作")
            wx, dy = shop.active(proof["wx"]), shop.active(proof["dy"])
            if (wx is not None or dy is not None) and (wx not in mapping or mapping[wx] != dy):
                raise CheckFailed("两边请先都不讲解，或讲解已勾选的同一套餐，再读取核对")
            for n in mapping:
                self.preflight(proof, mapping, n)
            self.active, self.mapping = proof, mapping
            self.d.proof = self.follow = self.pending = None
            self.observed = wx, dy
            self.sent = False
            self.last = time.monotonic()
            self.next_check = 0
            self.message = "已启用双向跟随。请在任一平台点讲解，弹幕不切卡。"
            self.d.wake.set()
            return self.status()

    def tick(self):
        """已有商品线程定时观察两边。只跟随稳定的单边变化，同步后的回显不再触发。"""
        proof = self.active
        if not proof or self.d.clock() < self.next_check:
            return
        self.next_check = self.d.clock() + .65
        try:
            self.check(proof)
            if self.d.playout.paused or store.room_card(self.d.room)["card_epoch"] != proof["epoch"]:
                raise CheckFailed("排播暂停或工作台商品已改变")
            wx, dy = (shop.active(self.rows(proof, key)) for key in ("wx", "dy"))
            self.last = time.monotonic()
            change = (wx, dy)
            if change == self.observed:
                self.pending = None
                return
            if not self.pending or self.pending[0] != change:
                self.pending = change, self.last
                return
            wx_changed, dy_changed = wx != self.observed[0], dy != self.observed[1]
            if wx_changed and wx is None or dy_changed and dy is None:
                # 商品切换可能短暂无讲解卡。不会替用户结束或重新打开任何讲解。
                if change == (None, None):
                    self.observed, self.pending = change, None
                    self.message = "两边都已结束讲解，等待手动选择"
                elif self.last - self.pending[1] > 8:
                    raise CheckFailed("一边已结束讲解，请手动核对")
                return
            n = wx if wx_changed else next((k for k, v in self.mapping.items() if v == dy), None)
            if n not in self.mapping:
                raise CheckFailed("新讲解的商品不在本场核对范围")
            if wx_changed and dy_changed and self.mapping[n] != dy:
                raise CheckFailed("两边同时切到不同套餐")
            self.sent = False
            self.switch(proof, self.mapping, n, observed=change)
            self.pending = None
            self.sent = False
        except Exception as exc:
            if self.sent:
                self.d.playout.pause("dual_unverified")
            why = str(exc) if isinstance(exc, CheckFailed) else "读取讲解状态失败"
            self.clear()
            self.message = why + "，已停止跟随，请手动核对两边讲解卡"
            self.d.message = self.message
            self.d.phase = "attention"
            store.audit("showcase.dual.stop", "system", self.message)
