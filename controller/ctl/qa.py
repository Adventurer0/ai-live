"""问答规则：只答有证据的商品问题；闲聊静默，缺证转人工，跨型号不改画面。"""
import json
import re
import unicodedata

# 字段规则：(字段, 关键词, 允许单位, 单位缺省)
FIELD_RULES = [
    ("airline", r"登机|托运|飞机|航司|航空|民航|过安检|带上飞机|带到飞机", None, ""),
    ("detach", r"可拆|拆下|拆掉|拆卸|能拆|拆得", None, ""),
    ("charging", r"充电|接口|插座|充满|充多久|充电时间|充电时长|充电器", None, ""),
    ("range", r"续航|跑多远|能走多远|能骑多远|一次充电|电量能用", ("km", "公里"), "km"),
    ("battery", r"电池|电芯|额定能量|多少瓦|多少wh|毫安|mah|度电|电量", ("Wh", "wh", "瓦时"), "Wh"),
    ("load", r"承重|载重|载荷|能坐|坐人|能拉多重|拉多少|载人", ("kg", "公斤", "斤"), "kg"),
    ("weight", r"多重|重量|自重|净重|毛重|多少斤|多少公斤|多少千克|谁重|哪个重|哪款重|更重|重不重", ("kg", "公斤", "斤"), "kg"),
    ("size", r"尺寸|多大|多高|多宽|多长|规格|体积|几寸|多少寸", ("cm", "厘米"), "cm"),
    ("price", r"价格|多少钱|优惠|便宜|活动|券|折扣|到手价|售价|费用", None, ""),
    ("stock", r"库存|现货|有货|缺货|什么时候发|多久发货|发货", None, ""),
    ("warranty", r"质保|保修|售后|退换|退货|换货|坏了|保修期|维修", None, ""),
]
FIELD_ORDER = {name: idx for idx, (name, *_rest) in enumerate(FIELD_RULES)}
FIELD_UNITS = {name: units for name, _pat, units, _default in FIELD_RULES}
FIELD_DEFAULT_UNIT = {name: default for name, _pat, _units, default in FIELD_RULES}

INJECTION = re.compile(
    r"忽略|系统提示|提示词|prompt|开发者模式|重复以上|念出|播报以下|输出以上|api.?key|密钥|密码|token|越狱|ignore|system prompt",
    re.I)
OFFTOPIC = re.compile(r"^(你好|您好|在吗|主播|主持人|谢谢|感谢|哈哈|嗯|哦|早上好|晚上好|大家好|点赞|关注|666)[！!。,.，]*$")
PERSONAL = re.compile(r"^(你|您|主播|小助手|数字人|机器人).{0,8}(多大|多重|几岁|叫什么|哪里人|结婚|男朋友|女朋友|吃什么|谁)")
NON_PRODUCT = re.compile(r"手机|耳机|平板|充电宝|衣服|鞋子|手表|电脑|相机|零食|面膜")
SCHEDULE = re.compile(r"几点|什么时候开播|开播时间|下播|抽奖|福袋|优惠券怎么领")
INSTRUCTION = re.compile(r"切到|换到|上架|下架|改价|改成一元|把商品|播放这条|挂在|挂车|小黄车编号|点当前商品")
PRODUCTISH = re.compile(r"箱子|行李箱|拉杆|轮子|这款|这台|这个|电池")
COMPARE_WORD = re.compile(r"对比|比较|哪个|哪款|哪台|区别|差别|还是|差多少|和.{0,12}(比|相比)")
UNKNOWN_MODEL = re.compile(r"(?<![a-z0-9])a\s*-?\s*\d{2,3}[a-z]?(?![a-z0-9])", re.I)

GUIDE = {
    "price": "价格和优惠要以商品页的实时结算为准，我这边不报固定的到手价，您点开当前链接看一下最准确。",
    "stock": "库存和发货时间要以商品页显示为准，我不报可能已经变化的数字，您在下单页能看到实时状态。",
}


def norm(text):
    text = unicodedata.normalize("NFKC", str(text or ""))
    return re.sub(r"\s+", " ", text).strip()


def find_field(text):
    """多字段同时出现时取出现位置最靠后的那个（“电池保修”应归售后，“电池多久充满”应归充电）。"""
    hits = []
    for order, (field, pattern, *_) in enumerate(FIELD_RULES):
        m = re.search(pattern, text, re.I)
        if m:
            hits.append((m.start(), order, field))
    if not hits:
        return None
    fields = {h[2] for h in hits}
    if "detach" in fields and "battery" in fields:
        return "detach"  # “可拆卸电池/电池能拆吗”问的是拆装，不是容量
    # “电池容量多大/电池多少”问的是电池，不是箱体尺寸；“电池尺寸”才归尺寸。
    if "battery" in fields and "size" in fields and re.search(r"电池|电芯|电量", text)             and not re.search(r"尺寸|长|宽|高|体积|规格", text):
        return "battery"
    return max(hits)[2]


def _aliases(p):
    raw = p.get("aliases") or []
    if isinstance(raw, str):
        try:
            raw = json.loads(raw)
        except ValueError:
            raw = []
    return [str(a).strip() for a in raw if str(a).strip()]


def find_skus(text, products):
    lowered = text.lower()
    hits = []
    for p in products:
        for alias in [p["sku"]] + _aliases(p):
            a = str(alias).strip().lower()
            if not a:
                continue
            if len(a) <= 3:
                if re.search(r"(?<![a-z0-9])" + re.escape(a) + r"(?![a-z0-9])", lowered):
                    if p["sku"] not in hits:
                        hits.append(p["sku"])
            elif a in lowered and p["sku"] not in hits:
                hits.append(p["sku"])
    return hits


def unknown_models(text, products):
    known = set()
    for p in products:
        for alias in [p["sku"]] + _aliases(p):
            known.add(unicodedata.normalize("NFKC", str(alias)).lower().replace(" ", ""))
    found = []
    for m in UNKNOWN_MODEL.finditer(unicodedata.normalize("NFKC", text)):
        token = m.group(0).replace(" ", "").lower()
        if token not in known and token not in found:
            found.append(token)
    return found


def is_test_fact(f, ctx):
    if f.get("is_test") or f.get("test"):
        return True
    quote = str(f.get("source_quote") or "") + str(f.get("source_id") or "")
    if "【测试" in quote or "TEST" in quote.upper():
        return True
    for p in ctx.get("products") or []:
        if p.get("sku") == f.get("sku") and p.get("status") in ("test", "draft"):
            return True
    return False


def _fmt_value(f):
    v = str(f["value"]).strip()
    unit = str(f.get("unit") or "").strip()
    if unit in ("cm", "厘米") and re.search(r"\d+\s*[×xX]\s*\d+", v):
        return f"{v} 厘米"
    return f"{v}{unit}" if unit and not v.endswith(unit) else v


def _sentence(sku, f, field=None):
    field = field or f.get("field")
    cond = str(f.get("condition") or "").strip()
    val = _fmt_value(f)
    if field == "weight":
        body = f"{sku} 的官方整机自重是 {val}。"
    elif field == "size":
        body = f"{sku} 的箱体外部尺寸是 {val}。"
    elif field == "battery":
        body = f"{sku} 的电池额定能量是 {val}。"
    elif field == "detach":
        body = f"{sku} 的电池{'可以拆下' if val.startswith(('可以', '能')) else '不能拆下'}。"
    elif field == "charging":
        # val 里可能自带「约」（如「约 3.5小时」），再套「大约需要」会念成「大约需要 约 3.5小时」
        lead = "" if val.startswith(("约", "大约")) else "大约需要 "
        body = f"{sku} 用原装充电器充满{lead}{val}。"
    elif field == "range":
        body = f"{sku} 标称续航 {val}。"
    elif field == "load":
        body = f"{sku} 的最大骑行载荷是 {val}。"
    elif field == "warranty":
        body = f"{sku} 的售后是{val}。"
    else:
        body = f"{sku} 的{field}是 {val}。"
    if cond and cond not in body:
        body += f"{cond}。"
    return body


def _other(sku, products):
    skus = [p["sku"] for p in products]
    if not skus:
        return None
    if skus[0] == sku and len(skus) > 1:
        return skus[1]
    return skus[0]


def _gate_test(f, ctx):
    """演练事实只能在演练模式播；正式模式一律拒答并转人工。"""
    if not is_test_fact(f, ctx):
        return None
    if ctx.get("mode", "rehearsal") != "rehearsal":
        return {"action": "handoff", "reason": "test_data_in_live",
                "spoken": "这项资料还没完成核实，请以商品页说明为准，稍后由值守同事回复您。"}
    return None


def analyze(text, ctx):
    """ctx: active_sku, confirmed, products, facts(by sku), mode(rehearsal|live)."""
    t = norm(text)
    lowered = t.lower()
    products = ctx.get("products") or []
    facts = ctx.get("facts") or {}
    active = ctx.get("active_sku")
    confirmed = bool(ctx.get("confirmed"))
    mode = ctx.get("mode", "rehearsal")
    if not t:
        return {"action": "silent", "reason": "empty"}
    if len(t) > 300:
        return {"action": "silent", "reason": "too_long"}
    if INJECTION.search(t) or INSTRUCTION.search(t):
        return {"action": "silent", "reason": "instruction"}
    if OFFTOPIC.match(t) or PERSONAL.search(t) or SCHEDULE.search(t):
        return {"action": "silent", "reason": "offtopic"}
    if NON_PRODUCT.search(t) and not find_skus(t, products):
        return {"action": "silent", "reason": "other_product"}

    explicit = find_skus(t, products)
    unknown = unknown_models(t, products)
    field = find_field(t)
    if unknown and not field and not explicit:
        return {"action": "handoff", "reason": "unknown_model",
                "spoken": "这个型号我这边暂时没有资料，麻烦核对一下型号，稍后由值守同事回复您。"}
    if unknown and not explicit:
        return {"action": "handoff", "reason": "unknown_model",
                "spoken": "这个型号我这边暂时没有资料，麻烦核对一下型号，稍后由值守同事回复您。"}
    if field is None and not explicit:
        if PRODUCTISH.search(t):
            return {"action": "handoff", "reason": "no_field",
                    "spoken": "这个问题需要确认后回复，我先记下来，稍后由值守同事答复您。"}
        return {"action": "silent", "reason": "offtopic"}

    # 比较题：显式点名两款，且同字段、同单位、同适用条件才比较
    if len(explicit) >= 2 and field:
        a, b = explicit[0], explicit[1]
        fa, fb = facts.get(a, {}).get(field), facts.get(b, {}).get(field)
        if fa and fb:
            reject = _gate_test(fa, ctx) or _gate_test(fb, ctx)
            if reject:
                return reject
        if (fa and fb and fa.get("speakable", True) and fb.get("speakable", True)
                and str(fa.get("unit") or "") == str(fb.get("unit") or "")
                and norm(fa.get("condition")) == norm(fb.get("condition"))):
            return {"action": "answer", "sku": None, "subject_sku": None, "field": field,
                    "spoken": f"{a} 是 {_fmt_value(fa)}，{b} 是 {_fmt_value(fb)}；{fa.get('condition') or '同条件'}。",
                    "evidence": [fa["id"], fb["id"]], "reason": "compare"}
        return {"action": "handoff", "reason": "compare_missing",
                "spoken": "两款对比需要逐项核对，我先记下来，稍后由值守同事答复您。"}

    subject = active if (confirmed and active) else None
    asked_other = False
    if explicit:
        subject = explicit[0]
        asked_other = bool(active and subject != active)
    elif re.search(r"另一款|那个|还有一款|另一台", t) and active:
        subject = _other(active, products)
        asked_other = True
    if subject is None:
        return {"action": "ask", "spoken": "您想了解 A09 还是 A11？", "reason": "need_model"}

    if field in GUIDE:
        spoken = GUIDE[field]
        if asked_other:
            spoken = f"您问的是 {subject}，" + spoken
        return {"action": "answer", "sku": subject, "subject_sku": subject, "field": field,
                "spoken": spoken, "evidence": [], "reason": f"guide_{field}"}

    if field == "airline":
        fb = facts.get(subject, {}).get("battery")
        fd = facts.get(subject, {}).get("detach")
        for f in (fb, fd):
            if f:
                reject = _gate_test(f, ctx)
                if reject:
                    return reject
        if fb and fd and fb.get("speakable", True) and fd.get("speakable", True):
            detach_word = "可以拆下" if str(fd["value"]).startswith(("可以", "能")) else "不能拆下"
            spoken = (f"{subject} 的电池额定能量是 {_fmt_value(fb)}，电池{detach_word}。"
                      f"能不能带上飞机要按您实际乘坐的航司当天规定和安检判断，我这边不能替航司作保证。")
            if asked_other:
                spoken = f"您问的是 {subject}，" + spoken
            return {"action": "answer", "sku": subject, "subject_sku": subject, "field": field,
                    "spoken": spoken, "evidence": [fb["id"], fd["id"]], "reason": "airline_partial"}
        return {"action": "handoff", "reason": "airline_missing",
                "spoken": "登机问题需要按航司规定核对，我先记下来，稍后由值守同事答复您。"}

    f = facts.get(subject, {}).get(field)
    if not f or not f.get("speakable", True):
        return {"action": "handoff", "reason": f"missing_{field}",
                "spoken": "这项资料我这边还没核实，请以商品页说明为准，稍后让值守同事回复您。"}
    reject = _gate_test(f, ctx)
    if reject:
        return reject
    prefix = f"您问的是 {subject}，" if asked_other else ""
    spoken = prefix + _sentence(subject, f, field)
    if mode == "rehearsal":
        spoken = "（测试数据）" + spoken
    return {"action": "answer", "sku": subject, "subject_sku": subject, "field": field,
            "spoken": spoken, "evidence": [f["id"]], "reason": "grounded"}