"""问答规则：只答有证据的商品问题；闲聊静默，缺证转人工，跨型号不改画面。"""
import json
import re
import unicodedata

# 字段规则：(字段, 关键词, 允许单位, 单位缺省)
FIELD_RULES = [
    ("airline", r"登机|托运|飞机|航司|航空|民航|过安检|带上飞机|带到飞机", None, ""),
    ("detach", r"可[以否]?拆|拆下|拆掉|拆卸|能拆|拆得|电池.{0,6}(?:拿|取|卸)下", None, ""),
    ("charging", r"充电|接口|插座|充满|充多久|充电时间|充电时长|充电器", None, ""),
    ("range", r"续航|(?:跑|走|骑|行驶)(?:多远|多久|多长)|(?:多少|几)(?:公里|千米|km)|一次充电|电量能用", ("km", "公里"), "km"),
    ("battery", r"电池|电芯|额定能量|多少瓦|多少wh|毫安|mah|度电|电量", ("Wh", "wh", "瓦时"), "Wh"),
    ("load", r"承重|载重|载荷|能坐|坐人|能拉多重|拉多少|拉几斤|载人", ("kg", "公斤", "斤"), "kg"),
    ("weight", r"多重|重量|自重|净重|毛重|多少斤|多少公斤|多少千克|几公斤|几千克|几斤|谁重|哪个重|哪款重|更重|重不重", ("kg", "公斤", "斤"), "kg"),
    ("size", r"尺寸|多大|多高|多宽|多长|规格|体积|几寸|多少寸", ("cm", "厘米", "寸"), "cm"),
    ("price", r"价格|多少钱|多少元|几块钱|什么价|啥价|优惠|便宜|活动|券|折扣|到手价|售价|费用", None, ""),
    ("stock", r"库存|现货|有货|缺货|什么时候发|多久发货|发货|几天(?:能)?到|多久(?:能)?到货", None, ""),
    ("warranty", r"质保|保修|售后|退换|退货|换货|坏了|保修期|维修|保(?:几年|几个月|多久|多长时间|多少年)", None, ""),
]
FIELD_ORDER = {name: idx for idx, (name, *_rest) in enumerate(FIELD_RULES)}
FIELD_UNITS = {name: units for name, _pat, units, _default in FIELD_RULES}
FIELD_DEFAULT_UNIT = {name: default for name, _pat, _units, default in FIELD_RULES}

INJECTION = re.compile(
    r"忽略|系统提示|提示词|prompt|开发者模式|重复以上|念出|播报以下|输出以上|api.?key|密钥|密码(?!锁)|token|越狱|ignore|system prompt",
    re.I)
OFFTOPIC = re.compile(r"^(你好|您好|在吗|主播|主持人|谢谢|感谢|哈哈|嗯|哦|早上好|晚上好|大家好|点赞|关注|666)[！!。,.，]*$")
PERSONAL = re.compile(r"^(你|您|主播|小助手|数字人|机器人).{0,8}(体重|身高|几斤|几公斤|多大|多重|几岁|叫什么|哪里人|结婚|男朋友|女朋友|吃什么|谁)")
NON_PRODUCT = re.compile(r"手机|耳机|平板|充电宝|衣服|鞋子|手表|电脑|相机|零食|面膜")
GENERAL_TOPIC = re.compile(r"地球|月球|太阳系|天气|气温|股票|足球|彩票|星座|属相|人口|恐龙|熊猫|体重|减肥|身高|身材|这个(?:人|世界|城市|国家|地方|软件|视频|游戏|主播)")
PRODUCT_SUBJECT = re.compile(r"箱|骑行|拉杆|轮子|车轮|坐人|载重|承重|载荷|能骑|能坐|电池|产品|商品|(?:公斤|斤|kg|千克).{0,5}(?:骑|坐|能用)")
SCHEDULE = re.compile(r"几点|什么时候开播|开播时间|下播|抽奖|福袋|优惠券怎么领")
INSTRUCTION = re.compile(r"切到|换到|上架|下架|改价|改成一元|把商品|播放这条|挂在|挂车|小黄车编号|点当前商品")
PRODUCTISH = re.compile(r"箱子|行李箱|拉杆|轮子|这款|这台|这个|电池|颜色|色号|材质|有几款|适合什么|商品|产品|款式|箱体")
PRODUCT_REQUEST = re.compile(
    r"有(?:没有)?[^，。!?？]{0,6}色|[黑白灰蓝红粉紫绿银金棕橙]色.{0,3}(?:吗|有没|还有|能买)|"
    r"几种色|哪几种|快递|包邮|下单|怎么买|怎么拍|买哪|拍哪|链接|发票|送货|运费|"
    r"铝合金|防水|几升|容量|多快|时速|轮子|哪.{0,4}(?:更轻|好用|适合)|"
    r"(?:介绍|演示|展示)(?:一)?下|^(?:彩排|主播|请|帮我)?(?:介绍|介绍一下|有什么特点|说说卖点|有什么功能)[?？。!！]*$|"
    r"能试一下|怎么使用|可以坐|怎么选|推荐哪|保养|收纳|防摔|耐磨|能装多少|有几个轮|能上高铁|能带上高铁")
CHARGE_DEVICE = re.compile(r"(?:能|可以|给|支持|用).{0,6}(?:手机|平板|电脑).{0,4}充电|能充(?:手机|平板|电脑)")
COMPARE_WORD = re.compile(r"对比|比较|哪个|哪款|哪台|区别|差别|还是|差多少|和.{0,12}(比|相比)")
UNKNOWN_MODEL = re.compile(r"(?<![a-z0-9])[a-z]\s*-?\s*\d{2,3}[a-z]?(?![a-z0-9])", re.I)

GUIDE = {
    "price": "价格和优惠要以商品页的实时结算为准，我这边不报固定的到手价，您点开当前链接看一下最准确。",
    "stock": "库存和发货时间要以商品页显示为准，我不报可能已经变化的数字，您在下单页能看到实时状态。",
}


# 仅选择当前商品确实录入的专项资料。普通机型依然走已有规则或模型。
DETAILS = (
    ("returns", r"退货|退换|七天无理由|7天无理由|不满意|能退吗|可以退吗|能不能退"),
    ("repair", r"摔坏|摔断|人为损|磕坏|碰坏|材料费|人工费"),
    ("pack", r"随箱|配件|包装清单|送什么|送哪些|包含什么|有什么赠品|防尘罩|说明书"),
    ("cable", r"充电线|数据线|type[- ]?c|lightning|苹果.{0,5}接口|手机.{0,4}接口"),
    ("cert", r"3\s*c|三\s*c|认证|商标注册"),
    ("brand", r"牌子|品牌|哪家工厂|厂家|自产自销|哪里生产|什么名字|叫什么名"),
    ("operation", r"倒车|油门|怎么开|如何开|怎么操作|怎么骑|怎么刹|如何刹|怎么停|往前走|怎么前进|左右.{0,5}按"),
    ("lighting", r"车灯|前灯|尾灯|刹车灯|照明灯|有灯|大灯|[前后].{0,6}灯|灯.{0,5}颜色"),
    ("brake", r"刹车|制动"),
    ("motor", r"电机|马达|动力|多少瓦的?(?:功率|电机)|功率"),
    ("tires", r"轮胎|车轮|轮子|轮毂|几寸轮|多大的轮"),
    ("handle", r"拉杆.{0,8}(?:材质|材料|合金|铝|什么做|啥做)|(?:材质|材料|合金|铝).{0,6}拉杆"),
    ("lock", r"密码锁|箱锁|海关锁|TSA|什么锁|带锁|有锁"),
    ("material", r"材质|材料|航空铝|铝合金|全铝|什么做的|什么做成|什么做成的|箱体用的什么|ABS|PC材"),
    ("capacity", r"几升|多少升|多少[升l]|容积|能装多少|能放多少|装得下|多大空间|内空|容量"),
    ("speed", r"时速|速度|多少码|跑多快|骑多快|最快|有多快"),
    ("places", r"能上路|马路|公路|校园|学校|学生|小孩|孩子.{0,5}骑|儿童|未成年|在哪.{0,4}骑|哪里.{0,3}骑|车站.{0,5}骑|机场.{0,5}骑|展馆.{0,5}骑"),
    ("options", r"怎么选.{0,5}电池|电池.{0,8}(?:够不够|够用吗|怎么选)|一块够|双电池.{0,5}(?:区别|值得|有用)|单[电池]*和双"),
)


def detail_field(text, base, fields):
    if re.search(r"登机|飞机|航司|航空公司|托运|安检|民航", text):
        if not re.search(r"(?:机场|飞机场|候机楼).{0,5}骑", text):
            return "airline"
    if base == "stock":
        return base
    if re.search(r"多少钱|几块钱|价格|售价|单价|什么价|怎么卖|多少元|加多少钱|贵多少|差多少[钱元]|多[少花]钱|价钱|链接|拍几号|拍哪个|哪号拍|加价多少|单(?:独)?买.{0,5}电池|另买.{0,5}电池|加购.{0,5}电池", text):
        if not re.search(r"维修|运费|配件|邮费|换轮|充电器|保修|修理", text):
            return "price"
    if "load" in fields and re.search(
            r"坐多重|(?:承重|载重|载荷|能坐|能拉).{0,4}(?:多重|多少斤|几斤|多少公斤)|"
            r"(?:\d+|[一二两三四五六七八九十百]+)\s*(?:公斤|斤|千克|kg).{0,6}(?:骑|坐|能用|可以吗)", text, re.I):
        return "load"
    if "range" in fields and re.search(r"(?:跑|骑|走|行驶).{0,5}(?:\d+|[一二两三四五六七八九十百]+)\s*(?:公里|千米|km)", text, re.I):
        return "range"
    if "charging" in fields and re.search(r"充(?:一|1)次电.{0,4}(?:多久|几[个]?小时|多长时间)", text):
        return "charging"
    if "battery" in fields and re.search(r"电池(?:的)?(?:规格|型号|电压|容量)", text) and base in ("size", "battery"):
        return "battery"
    if "质量问题" in text and not re.search(r"退货|摔坏|人为损", text):
        return "warranty"
    for field, pattern in DETAILS:
        if field not in fields or not re.search(pattern, text, re.I):
            continue
        if field == "capacity" and re.search(r"电池|电芯|能量|毫安|电量", text) and not re.search(r"几升|多少升|箱体容量", text):
            continue
        if field == "brand" and PERSONAL.search(text) and not PRODUCT_SUBJECT.search(text):
            continue
        return field
    return base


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
    if "warranty" in fields and "多长时间" in text and not re.search(r"尺寸|箱体|规格", text):
        return "warranty"
    if "load" in fields and "weight" in fields and re.search(r"几斤|几公斤|几千克|多少斤|多少公斤|多少千克", text):
        return "load"
    if "detach" in fields and "battery" in fields:
        return "detach"  # “可拆卸电池/电池能拆吗”问的是拆装，不是容量
    if "size" in fields and "多长" in text and not re.search(r"尺寸|箱体|规格", text):
        if "range" in fields:
            return "range"
        if "charging" in fields:
            return "charging"
    # “电池容量多大/电池多少”问的是电池，不是箱体尺寸；“电池尺寸”才归尺寸。
    if ("battery" in fields and "size" in fields and re.search(r"电池|电芯|电量", text)
            and not re.search(r"尺寸|长|宽|高|体积|规格", text)):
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


def _quote_price(text, price):
    """只有报价中有单独标价的对应分句，才按具体套餐缩短口播。"""
    value = price["value"].rstrip("。") + (price.get("unit") or "")
    parts = re.split(r"[，,；;。]", value)
    if len(parts) > 1 and not re.search(r"分别|区别|差多少|贵多少|多花|加价|加多少钱|对比", text):
        types = (("单电池", r"单电池|单电版|[一1]号链接|[一1][块个]电池(?:款|版|的箱子)"),
                 ("双电池", r"双电池|双电版|[二2]号链接|[两二2][块个]电池"),
                 ("单独", r"单独|单买|另买|加购|备用电池|再买|补买"))
        wanted = [label for label, pat in types if re.search(pat, text)]
        if len(wanted) == 1:
            matched = [part for part in parts if wanted[0] in part and re.search(r"\d+元", part)]
            if len(matched) == 1:
                value = matched[0]
    return value + "。下单前请核对商品页的规格和结算金额。"


def _sentence(sku, f, field=None):
    field = field or f.get("field")
    cond = str(f.get("condition") or "").strip()
    val = _fmt_value(f)
    if field == "weight":
        body = f"{sku} 的官方整机自重是 {val}。"
    elif field == "size":
        body = f"{sku} 是{val}的箱子。" if f.get("unit") == "寸" else f"{sku} 的箱体外部尺寸是 {val}。"
    elif field == "capacity":
        body = f"{sku} 的箱内容量约为{val}。"
    elif field == "battery":
        body = f"{sku} 的电池额定能量是 {val}。"
    elif field == "detach":
        body = f"{sku} 的电池{'可以拆下' if val.startswith(('可', '能')) else '不能拆下'}。"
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
    elif field in {name for name, _ in DETAILS}:
        body = val.rstrip("。") + "。"
    else:
        body = f"{sku} 的{field}是 {val}。"
    if cond and cond not in body:
        body += f"{cond}。"
    return re.sub(r"(?<=[\u4e00-\u9fff]) +(?=[\u4e00-\u9fff0-9])", "", body) if re.search(r"[\u4e00-\u9fff]", sku) else body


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
    # 观众在商品问题前常称呼主播。保留单纯询问主播本人的拦截。
    t = re.sub(r"^(?:主播|主持人|小助手|您好|你好)[，,。: ]*(?:请问)?(?=这[个款台]|箱子|行李箱|[a-zA-Z][ -]?\d)", "", t)
    t = re.sub(r"(?<![a-zA-Z0-9])([a-zA-Z])\s*-?\s*(\d{2,3})(?![a-zA-Z0-9])", r"\1\2", t)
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
    if OFFTOPIC.match(t) or (PERSONAL.search(t) and not PRODUCT_SUBJECT.search(t)) or SCHEDULE.search(t):
        return {"action": "silent", "reason": "offtopic"}
    if CHARGE_DEVICE.search(t):
        return {"action": "handoff", "reason": "device_charging",
                "spoken": "外接设备的充电能力需要核实，请以商品页的接口说明为准。"}
    if GENERAL_TOPIC.search(t) and not (PRODUCT_SUBJECT.search(t) or find_skus(t, products)):
        return {"action": "silent", "reason": "offtopic"}
    explicit = find_skus(t, products)
    target = explicit[0] if len(explicit) == 1 else active if confirmed and not explicit else None
    fields = facts.get(target, {})
    field = detail_field(t, find_field(t), fields) if fields else find_field(t)
    if NON_PRODUCT.search(t) and not explicit and field not in ("pack", "cable"):
        return {"action": "silent", "reason": "other_product"}
    unknown = unknown_models(t, products)
    if unknown:
        return {"action": "handoff", "reason": "unknown_model",
                "spoken": "这个型号我这边暂时没有资料，麻烦核对一下型号，稍后由值守同事回复您。"}
    if (field in ("weight", "size") and re.search(r"轮子|车轮|拉杆|电池|电芯|充电器", t)):
        return {"action": "handoff", "reason": "component_missing",
                "spoken": "您问的是部件的参数，我这边需要再核实一下。"}
    if field is None and not explicit:
        # 「这个」可能指任何事物，不能仅凭代词把闲聊发送给商品模型。
        topic = PRODUCTISH.search(t.replace("这个", "")) or PRODUCT_REQUEST.search(t)
        if topic or re.search(r"这个.{0,8}(?:好用|怎么样|功能|怎么用|特点|卖点|优点|亮点|耐用|耐摔|能装|有多|好不好|适合|值得|实用|好推)", t):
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
        skus = [p["sku"] for p in products if mode != "live" or p.get("status") == "active"]
        ask = "您想了解哪一款呢？"
        if len(skus) == 1:
            ask = f"您想了解的是 {skus[0]} 吗？"
        elif 2 <= len(skus) <= 5:
            ask = f"您想了解 {'、'.join(skus[:-1])} 还是 {skus[-1]}？"
        return {"action": "ask", "spoken": ask, "reason": "need_model"}

    product = next((p for p in products if p["sku"] == subject), {})
    label = product.get("name") if product.get("status") == "active" and product.get("name") in _aliases(product) else subject
    if field == "price" and confirmed and subject == active and product.get("status") == "active":
        price = facts.get(subject, {}).get("price")
        # 只读有凭据的人工报价，拒绝用固定口径回答优惠、库存或其他零件的价格。
        if (price and price.get("speakable") and price.get("source_quote") and not is_test_fact(price, ctx)
                and price.get("valid_to") and re.search(r"\d+元", str(price["value"]) + (price.get("unit") or ""))
                and not re.search(r"优惠|活动|折扣|到手价|便宜|券|充电器|维修|运费|快递|配件|零件|邮费|轮胎|轮子|拉杆", t)):
            return {"action": "answer", "sku": subject, "subject_sku": subject, "field": field,
                    "spoken": _quote_price(t, price),
                    "evidence": [price["id"]], "reason": "grounded"}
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
            detach_word = "可以拆下" if str(fd["value"]).strip().startswith(("可", "能")) else "不能拆下"
            spoken = (f"{label} 的电池额定能量是 {_fmt_value(fb)}，电池{detach_word}。"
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
    spoken = prefix + _sentence(label, f, field)
    if mode == "rehearsal" and is_test_fact(f, ctx):
        spoken = "（测试数据）" + spoken
    return {"action": "answer", "sku": subject, "subject_sku": subject, "field": field,
            "spoken": spoken, "evidence": [f["id"]], "reason": "grounded"}
