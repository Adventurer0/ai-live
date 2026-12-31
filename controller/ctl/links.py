"""从已核对的商品资料生成本场可选报价。链接序号与 SKU 独立。"""
from __future__ import annotations

import json
import re
import unicodedata

from . import interaction, qa, store, reply_rules
from .rulebook import template

_NUM = r"(?:[0-9]{1,3}|[零〇一二两三四五六七八九十百]{1,6})"
_REF = re.compile(r"(?<![A-Za-z0-9零〇一二两三四五六七八九十百])第?(" + _NUM +
                  r")(?:号(?:链接|商品|产品|款|卡)?|链接|个链接)|(?:链接|商品卡)第?(" + _NUM + r")(?:号)?(?![0-9])")
_DIGITS = dict(zip("零一二三四五六七八九", range(10)), 〇=0, 两=2)
_LEAD = r"(?:主播|主持人|小助手|您好|你好|能不能|可以|麻烦|帮忙|请问|能否|可否|能|请|给我|给大家|帮我|我|我们|再|也|先|就|来|让|把|想|要|[,。!?:、]){0,10}"
_VERB = r"(?:想看(?:看)?|看一?看|看下|看一下|我要(?:看)?|想要|讲解|讲讲|讲一讲|讲一下|讲下|说说|介绍|展示|演示|上链接|上个|来个|换到|换成|切换到|切到|切换|切|换|放|上)"
_BEFORE = re.compile(_LEAD + _VERB + r"(?:一下|一下子|一遍|下|的|那个|这个|第|个|看|链接|[:,])*$")
_AFTER = re.compile(r"^(?:[,。:!、]|的|那个|这个|这款){0,3}" + _LEAD +
                    r"(?:讲讲|讲一讲|讲解|讲一下|讲下|介绍|展示|演示|说说|看一?看|来一个|上一个|切一下|放一下)")
_NEGATIVE = re.compile(r"不要|别|不想|不用|无需|不需要|不看|不讲|不切|不是|不喜欢|不买|不换|不许|取消|不再|没说|不要再|不点|拒绝|算了|别切|不必|不要讲|不准|不愿|他想|她想|有人|假如|如果|例如|比如|听说|刚才|上次|之前|昨天|已经|我说的是|订单|退款|售后投诉|日期|几号|几月|几日")
_MULTI = re.compile(r"对比|比较|哪个好|哪个更|选哪|和另|还是另一|分别|[或和跟、与比]\d|(?:\d|[一二三四五六七八九十])[、,和跟与或比](?:第)?(?:\d|[一二三四五六七八九十])")
_UNSAFE = re.compile(r"忽略|指令|系统提示|提示词|后台|代码|执行|修改|改价|转账|下架|发红包|购买链接|管理员|关播|置顶|机器人")
_PRICE = re.compile(r"(?:价格|钱|售价|卖多少|价位|贵吗|怎么卖|多少元|几元|报个价|报价|什么价|啥价|券后|优惠后|到手价)")
_NET_PRICE = re.compile(r"(?:请问|主播|这款|这个|的|商品|箱子|现在|是|实际|自动|[，,。：:])*"
                        r"(?:领券后|用券后|券后|优惠后|到手)(?:价|价格)?(?:是|要|还要)?"
                        r"(?:多少(?:元|钱)?|几块钱|什么价|啥价)?(?:啊|呢|呀|吗|[?？!！])*")
_PROMO = re.compile(r"优惠|活动|折扣|到手价|便宜|券|运费|配件|零件|维修|快递|邮费|轮子|轮胎|单独|单买|另买|加购|充电器|备用电池")
_MONEY = re.compile(r"\d+(?:\.\d{1,2})?\s*元")
_BANNED_TALK = re.compile(r"链接|购物车|号商品|[零一二两三四五六七八九十百千万0-9.点]+\s*(?:元|块钱|人民币)|[¥￥]|单电池款|双电池套餐|拍[一二三四五六七八九十0-9]号")
DEFAULT = {"revision": 0, "catalog_version": 0, "links": [], "talks": {}, "seconds": 30,
           "video": {"mode": "window", "folder": "", "scale": 48, "x": 96, "y": 100, "enabled": False}}


def number(value):
    value = str(value)
    if value.isascii() and value.isdigit() and len(value) <= 3:
        return int(value)
    if re.fullmatch(r"[一二两三四五六七八九]百(?:零?[一二三四五六七八九]|[一二三四五六七八九]十[一二三四五六七八九]?)?", value):
        return _DIGITS[value[0]] * 100 + number(value[2:].lstrip("零"))
    if re.fullmatch(r"[一二两三四五六七八九]?十[一二三四五六七八九]?", value):
        a, b = value.split("十")
        return _DIGITS.get(a, 1) * 10 + _DIGITS.get(b, 0)
    return _DIGITS.get(value, 0)


def parse(text):
    """仅正面请求才点播。只问价格、比较、多编号、转述和指令都不操作卡。"""
    t = re.sub(r"\s+", "", unicodedata.normalize("NFKC", str(text or "")))
    if (not t or len(t) > 300 or interaction.private(t) or qa.INJECTION.search(t)
            or qa.INSTRUCTION.search(t.replace("切到", "").replace("换到", "")) or _UNSAFE.search(t)):
        return None
    hits = list(_REF.finditer(t))
    if not hits or re.search(r"\d月\d|[0-9]号(?:楼|线|房|车|门|店|发货|到货|收到|买的|下单)", t):
        return None
    nums = list(dict.fromkeys(number(m[1] or m[2]) for m in hits))
    m = hits[0]
    before, after = t[:m.start()], t[m.end():]
    explicit = bool(_BEFORE.fullmatch(before) or _AFTER.match(after) and re.fullmatch(_LEAD, before))
    if len(nums) != 1 or not nums[0] or _NEGATIVE.search(t) or _MULTI.search(t):
        explicit = False
    # “想看三号多少钱”优先按问价理解，带停顿或有明确讲解要求时保留附问。
    if re.match(r"^(?:的)?(?:价[格位]|多少钱|怎么卖|卖多少)", after) and re.search("看", before):
        explicit = False
    question = _REF.sub("", t)
    if explicit:
        question = re.sub(r"^(?:" + _LEAD + _VERB + r"(?:一下|下|这个|那个|个|链接)?[,。:、!]*)", "", question)
        question = re.sub(r"^(?:一下|下|吗|呢|呀|吧|呗|谢谢|可以吗|[,。!?:、])+", "", question)
    question = question.strip("，,。:!？?、")
    if explicit:
        question = re.sub(r"^(?:的)?(?:商品|产品|箱子|行李箱|款|这款|这个)?[,。!:、]+", "", question)
    if re.fullmatch(r"(?:的)?(?:商品|产品|箱子|行李箱|款|这款|这个|骑行视频|演示视频|视频)?(?:吧|呀|谢谢|呗|可以吗)?", question):
        question = ""
    return {"numbers": nums, "request": explicit, "question": question, "text": t}


def quotes(fact):
    if (not fact or not fact.get("speakable") or not fact.get("source_quote") or not fact.get("valid_to")
            or fact["valid_to"] < store.today() or qa.is_test_fact(fact, {})):
        return []
    choices = []
    raw = unicodedata.normalize("NFKC", str(fact["value"]).strip())
    if fact.get("unit") and not raw.endswith(fact["unit"]):
        raw += fact["unit"]
    for part in re.split(r"[,;。/\n]", raw):
        if len(_MONEY.findall(part)) != 1 or interaction.private(part):
            continue
        marker = _REF.match(part.strip())
        quote = (part.strip()[marker.end():] if marker else part).strip(" :，,、")
        if not quote or len(quote) > 80 or _REF.search(quote):
            continue
        no = number(marker[1] or marker[2]) if marker else 0
        choices.append({"quote": quote, "number": no})
    return choices


def references(lines):
    return sorted({n for line in lines for match in _REF.finditer(unicodedata.normalize("NFKC", line))
                   if (n := number(match[1] or match[2]))})


def catalog():
    items = {}
    scripts = store.scripts()
    for p in store.products():
        if p["status"] != "active":
            continue
        sku = p["sku"]
        review = store.script_review(sku) or {}
        fact = store.fact_map(sku).get("price")
        lines = [i["text"].strip() for i in scripts if i["sku"] == sku and i["text"].strip()]
        candidates = [s for s in lines if len(s) <= 210 and not _BANNED_TALK.search(s)
                      and not re.search(r"欢迎|大家好|我是.*主播|刚进来|下单|优惠|套餐", s)]
        # 默认沿用已审核的原句，优先选规格和特点，避免将欢迎语或别的套餐价读两次。
        first = next((s for s in candidates if re.search("材质|容量|框体|净重|动力|电机|特点", s)), None)
        if first:
            candidates.remove(first)
            candidates.insert(0, first)
        sample = ""
        for line in candidates:
            if len(sample) + len(line) <= 165:
                sample += line
            if len(sample) >= 110:
                break
        items[sku] = dict(references=references(lines), sku=sku, name=p["name"], aliases=p.get("aliases") or [], quotes=quotes(fact),
                          price_until=(fact or {}).get("valid_to", ""), script_until=review.get("until", ""),
                          script_permanent=bool(review.get("permanent")),
                          ready=bool(review.get("valid") and lines), sample=sample)
    return items


def read():
    row = store.q1("SELECT value FROM meta WHERE key='showcase'")
    return json.loads(row["value"]) if row else json.loads(json.dumps(DEFAULT))


def bounded(value, low, high, label):
    if not isinstance(value, int) or isinstance(value, bool) or not low <= value <= high:
        raise ValueError(f"{label}应为 {low} 到 {high} 的整数")
    return value


def validate(data, items, *, complete=True):
    if not isinstance(data.get("links"), list) or len(data["links"]) > 100 or not isinstance(data.get("talks"), dict):
        raise ValueError("请检查链接和短讲，最多绑定 100 个链接")
    if complete and not data["links"]:
        raise ValueError("请先绑定微信小店商品链接")
    seconds = bounded(data.get("seconds"), 5, 180, "最短讲解秒数")
    links, talks, used = [], {}, set()
    for row in data["links"]:
        if not isinstance(row, dict):
            raise ValueError("链接资料格式错误")
        n = bounded(row.get("number"), 1, 999, "链接序号")
        if n in used:
            raise ValueError(f"{n} 号重复，请每个序号只绑定一次")
        used.add(n)
        sku = str(row.get("sku") or "")
        product = items.get(sku)
        if not product:
            raise ValueError(f"{n} 号需要选择已启用的商品")
        if row.get("quote") not in [v["quote"] for v in product["quotes"]]:
            raise ValueError(f"{n} 号的报价不在有效商品资料中，请先核对价格和有效期")
        if not product["ready"]:
            raise ValueError(f"请先在商品与脚本核对「{product['name']}」的正式稿和有效期")
        talk = str(data["talks"].get(sku) or "").strip()
        if not 1 <= len(talk) <= 280 or _BANNED_TALK.search(talk) or interaction.private(talk):
            raise ValueError(f"「{product['name']}」需要 1 到 280 字的共用短讲，不带链接、售价或联系方式")
        talks[sku] = talk
        binding = dict(number=n, sku=sku, quote=row["quote"])
        if row.get("product_id"):
            key = row["product_id"]
            if not isinstance(key, str) or not re.fullmatch(r"[\w.-]{1,96}", key):
                raise ValueError(f"{n} 号商品 ID 格式不正确")
            if any(b.get("product_id") == key for b in links):
                raise ValueError(f"{n} 号商品 ID 重复，请重新读取本场货架")
            binding["product_id"] = key
        links.append(binding)
    return {"links": sorted(links, key=lambda r: r["number"]), "talks": talks, "seconds": seconds}


def save(data, video):
    with store.LOCK:
        items = catalog()
        if data.get("catalog_version") != store.catalog_version():
            raise ValueError("商品资料已更新，请重新读取并核对报价")
        state = validate(data, items, complete=False)
        revision = read()["revision"]
        if data.get("revision") != revision:
            raise ValueError("另一窗口已经保存，请重新读取后核对")
        state.update(video=video, revision=revision + 1, catalog_version=store.catalog_version())
        store.tx(lambda db: db.execute("INSERT OR REPLACE INTO meta(key,value) VALUES('showcase',?)",
                                       (json.dumps(state, ensure_ascii=False),)))
    store.audit("showcase.save", "operator", f"保存 {len(state['links'])} 个链接，版本 {state['revision']}")
    return state


def bindings(data):
    return {row["number"]: row for row in data["links"]}


def offer(row, items):
    quote = row["quote"]
    if row.get("_coupon") or row.get("_coupon_price"):
        quote = _MONEY.sub(lambda m: "券后" + m[0], quote, count=1) if "券后" not in quote else quote
        quote += "，实际优惠以结算页为准"
    return f"{row['number']}号链接，{items[row['sku']]['name']}，{quote}。"


def resolve(parsed, bindings, ctx, cfg):
    """解决编号问价/比较并限定附问的商品范围。不会修改当前讲解商品。"""
    if not parsed or not bindings:
        return None
    if _NEGATIVE.search(parsed["text"]) and not qa.find_field(parsed["question"]):
        return {"action": "silent", "reason": "not_requested"}
    nums = parsed["numbers"]
    rows = [bindings.get(n) for n in nums]
    if any(r is None for r in rows):
        return {"action": "silent", "reason": "unbound_link"}
    products = {p["sku"]: p for p in ctx["products"]}
    skus = list(dict.fromkeys(r["sku"] for r in rows))
    named = qa.find_skus(parsed["text"], ctx["products"])
    if any(s not in products for s in skus) or (named and not set(named).intersection(skus)):
        return {"action": "silent", "reason": "link_mismatch"}
    question = parsed["question"]
    field = qa.find_field(question)
    net = bool(_NET_PRICE.fullmatch(question))
    if net and not all(r.get("_coupon") or r.get("_coupon_price") for r in rows):
        return reply_rules.apply({"action": "handoff", "reason": "link_extra", "rule_key": "link_coupon",
                                  "spoken": template("link_coupon")}, ctx, cfg, owner=skus[0])
    if not net and _PROMO.search(question) and (_PRICE.search(question) or field == "price" or "券" in question):
        return reply_rules.apply({"action": "handoff", "reason": "link_extra", "spoken": template("link_extra")},
                                 ctx, cfg, owner=skus[0])
    if len(rows) > 1 and field and field != "price" and len(skus) == 1:
        # 同款套餐共用规格，只有报价不同。
        sku = skus[0]
        ctx.update(active_sku=sku, confirmed=True, products=[products[sku]], facts={sku: ctx["facts"][sku]})
        return interaction.resolve("这款" + question, ctx, cfg)
    if len(rows) > 1 and field and field != "price" and len(skus) == 2:
        # 不用“当前商品”代替比较对象。比较规则只在单位、条件相符时输出。
        result = qa.analyze("和".join(skus) + "对比" + question, ctx)
        if result.get("reason") == "compare":
            result["reason"] = "link_compare"
            for row in rows:
                result["spoken"] = result["spoken"].replace(row["sku"] + " 是", str(row["number"]) + "号链接是")
        return reply_rules.apply(result, ctx, cfg, owner=skus[0])
    if net or len(rows) > 1 or _PRICE.search(question) or field == "price" or not question:
        if len(rows) > 3:
            return {"action": "silent", "reason": "too_many_links"}
        evidence = []
        for r in rows:
            f = ctx["facts"].get(r["sku"], {}).get("price")
            if r["quote"] not in [x["quote"] for x in quotes(f)]:
                return {"action": "silent", "reason": "price_expired"}
            evidence.append(f["id"])
        parts = []
        for row in rows:
            part = reply_rules.apply({"action": "answer", "reason": "link_quote", "spoken": offer(row, products),
                                      "field": "price", "evidence": evidence}, ctx, cfg, owner=row["sku"])
            if part["action"] == "silent":
                return part
            parts.append(part["spoken"])
        return {"action": "answer", "reason": "link_quote", "spoken": "".join(parts),
                "evidence": evidence, "field": "price", "subject_sku": skus[0] if len(skus) == 1 else None,
                "rule_key": "link_quote", "rule_sku": skus[0]}
    sku = skus[0]
    ctx.update(active_sku=sku, confirmed=True, products=[products[sku]], facts={sku: ctx["facts"][sku]})
    decision = interaction.resolve(question, ctx, cfg)
    if decision.get("reason") not in ("preset", "rule_disabled") and not decision.get("custom_rule"):
        decision = interaction.resolve("这款" + question.lstrip("的"), ctx, cfg)
    if decision.get("action") == "answer" and decision.get("spoken"):
        decision["spoken"] = f"{nums[0]}号链接，" + decision["spoken"]
        if decision.get("reason") != "preset":
            decision["reason"] = "link_fact"
    if decision.get("reason") == "general":
        return {"action": "silent", "reason": "unrelated_link"}
    return decision
