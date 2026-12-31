"""桌面端助手的本场商品控件。读取和讲解各用一次短期请求，不提供公共回执接口。"""
from __future__ import annotations

from decimal import Decimal
import re
import threading
import time
import uuid

from . import links

ERRORS = {
    "page": "请在内置助手打开本场直播管理，确认商品列表可见",
    "unavailable": "未读到可核对的商品行和讲解控件，请在助手展开本场商品列表，或转人工切卡",
    "ambiguous": "商品行重复或讲解状态不唯一，请人工核对",
    "incomplete": "已找到商品区域，但编号、名称或 ID 不完整。请展开本场货架后重新读取",
    "changed": "本场商品、顺序或讲解卡已变化，请重新读取并核对",
    "blocked": "目标讲解按钮不可用或有弹窗，请人工核对",
}


class CheckFailed(ValueError):
    pass


def normalize(rows):
    if not isinstance(rows, list) or not 1 <= len(rows) <= 200:
        raise CheckFailed(ERRORS["unavailable"])
    result = {}
    keys = set()
    for row in rows:
        if not isinstance(row, dict):
            raise CheckFailed(ERRORS["ambiguous"])
        no = row.get("number")
        title, key, price = row.get("title"), row.get("id"), row.get("price")
        if (type(no) is not int or not 1 <= no <= 999 or no in result
                or not isinstance(title, str) or not title.strip() or len(title) > 180
                or not isinstance(key, str) or not re.fullmatch(r"[\w.-]{0,96}", key)
                or not isinstance(price, str) or not re.fullmatch(r"(?:\d{1,9}(?:\.\d{1,2})?)?", price)
                or type(row.get("active")) is not bool or type(row.get("canStart")) is not bool
                or row["active"] and row["canStart"]):
            raise CheckFailed(ERRORS["ambiguous"])
        identity = ("id", key) if key else ("title", title, price)
        if identity in keys:
            raise CheckFailed(ERRORS["ambiguous"])
        keys.add(identity)
        result[no] = {k: row[k] for k in ("number", "title", "id", "price", "active", "canStart")}
        if "priceKind" in row:
            kind, other = row["priceKind"], row.get("originalPrice", "")
            if (kind not in ("fixed", "promotion", "coupon", "pair", "from", "unknown") or not key
                    or not isinstance(other, str) or not re.fullmatch(r"(?:\d{1,9}(?:\.\d{1,2})?)?", other)
                    or (other and (kind not in ("promotion", "pair", "coupon") or not price or Decimal(other) <= Decimal(price)))
                    or (kind == "pair" and not other) or (kind == "unknown") != (not price)):
                raise CheckFailed(ERRORS["ambiguous"])
            result[no].update(priceKind=kind, originalPrice=other)
            if kind in ("from", "unknown"):
                result[no]["canStart"] = False
    if sum(row["active"] for row in result.values()) > 1:
        raise CheckFailed(ERRORS["ambiguous"])
    return dict(sorted(result.items()))


def fingerprint(rows):
    return [{k: row[k] for k in ("number", "id", "title", "price", "priceKind", "originalPrice") if k in row}
            for row in rows.values()]


def active(rows):
    return next((n for n, r in rows.items() if r["active"]), None)


def confirm_coupon(row, link, check):
    """只能确认已有报价的优惠条件，不能通过核价修改报价或替换平台商品。"""
    n = link["number"]
    if (not row or not row["id"] or row["id"] != link.get("product_id")
            or row.get("priceKind") not in ("pair", "unknown", "fixed", "coupon")
            or check.get("verified") is not True
            or any(check.get(k) != link.get(k) for k in ("number", "sku", "quote", "product_id"))):
        raise CheckFailed(f"{n} 号商品或报价已变，请重新核对券后价")
    fields = [check.get(k) for k in ("original", "discount", "final")]
    if any(not isinstance(v, str) or not re.fullmatch(r"[0-9]{1,9}(?:\.[0-9]{1,2})?", v) for v in fields):
        raise CheckFailed(f"{n} 号金额最多保留两位小数")
    original, discount, final = map(Decimal, fields)
    match = links._MONEY.search(link["quote"])
    if (not match or min(discount, final) <= 0 or original - discount != final
            or final != Decimal(match[0].rstrip("元 "))):
        raise CheckFailed(f"{n} 号原价减优惠券必须等于已核对的商品报价")
    if ((row.get("originalPrice") and Decimal(row["originalPrice"]) != original)
            or row["price"] and Decimal(row["price"]) != (original if row["priceKind"] == "fixed" else final)):
        raise CheckFailed(f"{n} 号金额与本场货架不符，请重新读取货架")
    return dict(original=fields[0], discount=fields[1], final=fields[2],
                manual=row["priceKind"] in ("unknown", "fixed"))


def mismatch(row, link):
    n = link["number"]
    if not row:
        return f"{n} 号不在本场货架"
    key = link.get("product_id")
    if key and key != row["id"]:
        return f"{n} 号商品 ID 已变化，请重新绑定"
    if row.get("priceKind") == "from":
        return f"{n} 号为起价，请人工核对具体规格，不能按固定价点播"
    if link.get("_coupon") and key and row.get("priceKind") in ("pair", "fixed", "unknown", "coupon"):
        # 本场回执由 Director 附加，持久化的链接和离线清单均不包含回执。
        try:
            confirm_coupon(row, link, dict(link, **link["_coupon"], verified=True))
        except CheckFailed as exc:
            return str(exc)
        return ""
    if row.get("priceKind") == "pair":
        return f"{n} 号显示两个金额，请在「链接与报价」核对券后价"
    if row.get("priceKind") == "unknown":
        return f"{n} 号未读到明确价格，请在「链接与报价」核对券后价或重新读取货架"
    if row["price"]:
        match = links._MONEY.search(link["quote"])
        if not match or Decimal(match[0].rstrip("元 ")) != Decimal(row["price"]):
            return f"{n} 号助手显示价格与绑定报价不一致，请核对后再启用"
    if row.get("priceKind") and not key:
        return f"{n} 号尚未绑定本场商品 ID，请选择并确认对应的商品"
    return ""


def check_map(rows, bindings):
    if active(rows) not in bindings:
        raise CheckFailed("请先在助手将已绑定的一款设为讲解中，作为点播后返回的商品")
    for no, link in bindings.items():
        row = rows.get(no)
        if issue := mismatch(row, link):
            raise CheckFailed(issue)
        if row.get("priceKind") == "unknown" or link.get("_coupon", {}).get("manual"):
            raise CheckFailed(f"{no} 号仅人工核价，助手未显示券后金额，不能自动切卡")
        if not (row["active"] or row["canStart"]):
            raise CheckFailed(f"没有找到 {no} 号的可用讲解控件，请核对本场商品列表")


def card_id(row):
    return "wx:" + str(row["number"]) + ":" + (row["id"] or row["title"])


class Bridge:
    def __init__(self, feed, notify):
        self.feed, self.notify = feed, notify
        self.lock = threading.Lock()
        self.sync = threading.Lock()
        self.pending = None
        self.done = threading.Event()
        self.response = None

    def report(self, token, packet):
        source = self.feed.session()
        with self.lock:
            if (not self.pending or not source or token != source[0] or packet.get("live") != source[2]
                    or self.pending != (source, packet.get("nonce")) or self.done.is_set()):
                return False
            self.response = packet.get("data")
            self.done.set()
            return True

    def exchange(self, session, op, **args):
        if not callable(self.notify):
            raise CheckFailed("请从 DigiLive 桌面工作台打开视频号助手")
        with self.sync:
            if not session or session != self.feed.session():
                raise CheckFailed("助手未接通或场次已变化，请在本场开启弹幕接入后重新核对")
            nonce = uuid.uuid4().hex
            with self.lock:
                self.pending = session, nonce
                self.response = None
                self.done.clear()
            try:
                self.notify(session[0], dict(op=op, live=session[2], nonce=nonce,
                                              until=int(time.time() * 1000) + 2000, **args))
                self.done.wait(2.8)
            except (OSError, ValueError) as exc:
                raise CheckFailed("未连接本场助手，请转人工核对") from exc
            finally:
                with self.lock:
                    self.pending = None
                    result = self.response
            if session != self.feed.session() or not isinstance(result, dict):
                raise CheckFailed("未能确认本场助手状态，请检查助手直播管理页并人工核对")
            if result.get("error"):
                raise CheckFailed(ERRORS.get(str(result["error"]), ERRORS["unavailable"]))
            return result

    def read(self, session):
        return normalize(self.exchange(session, "read").get("rows"))

    def take(self, session, rows, previous, target, *, checked_link=None):
        confirmed = None
        if rows[target].get("priceKind") == "pair":
            if (not checked_link or checked_link.get("number") != target or not checked_link.get("_coupon")
                    or mismatch(rows[target], checked_link)):
                raise CheckFailed("请先确认该商品本场的券后价")
            confirmed = target
        data = self.exchange(session, "take", expected=fingerprint(rows), previous=previous, target=target,
                             confirmedPair=confirmed)
        if data.get("clicked") is not True:
            raise CheckFailed("没有取得讲解操作结果，请人工核对")
