"""抖音房间、人工核对的独立货架与回答。没有开播或切卡接口。"""
import hashlib
import json
import re
import threading
import unicodedata
from decimal import Decimal

from . import collector, interaction, links, qa, store

LOCK = threading.RLock()
ROOM = re.compile(r"(?:https://live\.douyin\.com/)?([1-9][0-9]{0,19})/?(?:\?[^#\s]*)?")
OFFER = re.compile(r"链接|商品卡|购物车|小黄车|视频号|微信|[¥￥]|优惠|折扣|券后|到手价|售价|"
                   r"[零一二两三四五六七八九十百千万0-9.点]+\s*(?:元|块钱|人民币|号(?:拍|买|款|是|卖))")
PRICE = re.compile(r"(?:请问|主播|这款|这台|这个|的|商品|箱子|行李箱|现在|卖|要|是|多少|[,，。:： ])*"
                   r"(?:多少钱|几块钱|什么价|啥价|报价|价格|售价|价钱|怎么卖|多少元|卖多少|价格多少|价格是多少)"
                   r"(?:啊|呢|呀|吗|[?？!！。 ])*")


def read():
    row = store.q1("SELECT value FROM meta WHERE key='douyin'")
    return json.loads(row["value"]) if row else dict(revision=0, room="", links=[], current=0)


def products():
    return [{"sku": p["sku"], "name": p["name"]} for p in store.products() if p["status"] == "active"]


def validate(data):
    match = ROOM.fullmatch(str(data.get("room", "")).strip())
    merchant = data.get("room") == "shop"
    if not merchant and not match:
        raise ValueError("请填抖音直播页的数字房间号或 https://live.douyin.com/数字，不能填分享短链")
    rows = data.get("links")
    if not isinstance(rows, list) or len(rows) > 100:
        raise ValueError("抖音商品最多绑定 100 行")
    available = {p["sku"] for p in products()}
    result = {}
    for i, row in enumerate(rows, 1):
        if not isinstance(row, dict) or type(row.get("number")) is not int or not 1 <= row["number"] <= 999:
            raise ValueError(f"第 {i} 行请填 1 至 999 的整数链接号")
        n = row["number"]
        if n in result:
            raise ValueError(f"抖音 {n} 号链接重复，请检查第 {i} 行")
        sku = str(row.get("sku", ""))
        if sku not in available:
            raise ValueError(f"抖音 {n} 号请重新选择已启用的商品")
        price = str(row.get("price", "")).strip()
        if price:
            if not re.fullmatch(r"(?:0|[1-9][0-9]{0,6})(?:\.[0-9]{1,2})?", price) or Decimal(price) <= 0:
                raise ValueError(f"抖音 {n} 号请填大于零的价格，最多两位小数，或留空不报价")
            if row.get("confirmed") is not True:
                raise ValueError(f"请核对抖音 {n} 号的实际价格并勾选「已核价」，或清空价格")
        result[n] = dict(number=n, sku=sku, price=price, confirmed=bool(price))
    current = data.get("current", 0)
    if type(current) is not int or current and current not in result:
        raise ValueError("请选一个已绑定的抖音默认链接，或选择无默认商品")
    restricted = data.get("facts_only", merchant)
    if type(restricted) is not bool:
        raise ValueError("请重新选择抖音回答范围")
    return dict(room="shop" if merchant else match[1], current=current, links=list(result.values()), facts_only=restricted)


def save(data):
    with store.LOCK:
        state = validate(data)
        if data.get("revision") != read()["revision"] or data.get("catalog_version") != store.catalog_version():
            raise ValueError("商品资料或抖音配置已变更，请重新读取后再核对")
        state.update(revision=data["revision"] + 1, catalog_version=store.catalog_version())
        store.tx(lambda db: db.execute("INSERT OR REPLACE INTO meta(key,value) VALUES('douyin',?)",
                                       (json.dumps(state, ensure_ascii=False),)))


def stamp():
    # 仅存不可逆的会话标记。停收、换场、断线或重启后，已排队的旧回答也不能起播。
    session = collector.DOUYIN.session()
    if session:
        return hashlib.sha256(repr(session).encode()).hexdigest()
    return ""


def eligible(evidence):
    if not isinstance(evidence, str) or '"douyin_session"' not in evidence:
        return True
    obj = json.loads(evidence)
    return not isinstance(obj, dict) or bool(obj.get("douyin_session") and obj["douyin_session"] == stamp())


def unsafe_offer(text):
    compact = re.sub(r"\s+", "", unicodedata.normalize("NFKC", str(text)))
    return bool(OFFER.search(compact) or links._REF.search(compact))


def resolve(text, cfg, *, live=False):
    """构造独立的商品上下文。禁止把视频号价格或其它链接交给模型。"""
    def silent(reason):
        return {}, cfg, {"action": "silent", "reason": reason}

    state = read()
    if state.get("links") and state.get("catalog_version") != store.catalog_version():
        return silent("dy_changed")
    if interaction.private(text) or "@" in text or "＠" in text:
        return silent("private")
    t = unicodedata.normalize("NFKC", text).strip()
    if qa.INJECTION.search(t) or qa.INSTRUCTION.search(t) or re.search("微信|视频号", t):
        return silent("instruction")
    parsed = links.parse(t)
    if not parsed and re.search(r"链接|号商品|商品卡|[0-9零一二两三四五六七八九十百]号", t):
        return silent("dy_unbound")
    source = collector.DOUYIN.shop if live and not parsed else None
    selected_number = source.current_number() if source else None
    nums = parsed["numbers"] if parsed else [state["current"] if selected_number is None else selected_number]
    if len(nums) != 1:
        return silent("dy_multiple")
    row = links.bindings(state).get(nums[0])
    if parsed and not row:
        return silent("dy_unbound")
    sku = row["sku"] if row else None
    items = [p for p in store.products() if p["status"] == "active"]
    selected = [p for p in items if p["sku"] == sku]
    if (sku and not selected) or set(qa.find_skus(t, items)) - {sku} or qa.unknown_models(t, items):
        return silent("dy_unbound")
    question = (parsed["question"] or "介绍这款") if parsed else t
    if links._PRICE.search(question) or re.search("价格|优惠|便宜|折扣|券|多少块", question):
        if state.get("facts_only") or not row or not row["price"] or not row["confirmed"] or not PRICE.fullmatch(question):
            return silent("dy_price")
        return {}, cfg, dict(action="answer", reason="link_quote", field="price", subject_sku=sku,
                             spoken=f"抖音{nums[0]}号链接，核对价是{row['price']}元，实际以抖音商品页为准。")
    # 模型也能看到商品别名、条件和出处，不能从这些附加字段带入另一平台的报价。
    facts = {}
    if sku:
        item = selected[0]
        if unsafe_offer(item["name"]):
            return silent("dy_unbound")
        selected = [{**item, "aliases": [a for a in item.get("aliases", []) if not unsafe_offer(a)]}]
        for key, fact in store.fact_map(sku).items():
            if key == "price" or any(unsafe_offer(fact.get(k, "")) for k in ("value", "unit", "condition")):
                continue
            facts[key] = ({**fact, "source_quote": ""} if unsafe_offer(fact.get("source_quote", "")) else fact)
    ctx = dict(active_sku=sku, confirmed=bool(sku), products=selected, facts={sku: facts} if sku else {}, mode="live")
    options = cfg.get("llm") or {}
    if state.get("facts_only"):
        cfg = {**cfg, "llm": {**options, "enabled": False, "mode": "auto"}}
    elif options.get("mode") == "primary":
        cfg = {**cfg, "llm": {**options, "mode": "auto"}}
    result = interaction.resolve(question, ctx, cfg)
    if not sku and result.get("reason") not in ("simple", "general"):
        return silent("dy_unbound")
    if result.get("field") == "price" or unsafe_offer(result.get("spoken", "")):
        return silent("dy_price")
    if state.get("facts_only"):
        # fact_map 已筛过审核状态和有效期。稳定参数可以没有截止日。
        known = {f["id"] for f in facts.values() if f.get("speakable") and f.get("source_quote")
                 and not qa.is_test_fact(f, ctx)}
        if result.get("reason") == "preset" and not result.get("evidence"):
            # 没有证据的整段预设不能直接朗读，改用有资料依据的商品摘要。
            policies = cfg.get("interaction") or {}
            result = interaction.resolve(question, ctx, {**cfg, "interaction": {**policies, "presets": {}}})
            if unsafe_offer(result.get("spoken", "")):
                return silent("dy_price")
        if (not sku or result.get("action") != "answer"
                or result.get("reason") not in ("grounded", "grounded_summary", "preset")
                or not result.get("evidence") or not set(result["evidence"]).issubset(known)):
            return silent("dy_facts")
    return ctx, cfg, result
