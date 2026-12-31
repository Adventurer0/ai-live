"""按商品保存规则口播。未自定义时保持原有判定，预览绝不调模型、排队或动商品卡。"""
import re

from . import llm, qa, store
from .rulebook import BOOK, template

FACT_KEYS = qa.FACT_FIELDS
SPECIAL = {"link_quote": "链接报价", "compare": "对比结果", "link_compare": "对比结果", "need_model": "追问"}
TOKENS = re.compile(r"\{([^{}]+)\}")
MAX_TEXT = 280


def time_values():
    now = store.now()
    return {"时间": f"{now.hour}点{now.minute:02d}分",
            "日期": f"{now.month}月{now.day}日，星期{'一二三四五六日'[now.weekday()]}"}


def rule_key(result):
    key = result.get("rule_key") or result.get("reason") or ""
    if key == "airline_partial":
        return "airline"
    if key in ("grounded", "link_fact"):
        key = result.get("field")
    if key and key.startswith("missing_"):
        return "missing"
    return key if key in BOOK else ""


def configured(cfg, sku, key):
    return ((cfg.get("interaction") or {}).get("answers", {}).get(sku) or {}).get(key)


def requirements(key):
    if key in FACT_KEYS or key == "price":
        return [key]
    return {"airline": ["battery", "detach"], "grounded_summary": ["weight", "charging"]}.get(key, [])


def _values(key, product, facts, *, original=""):
    """只暴露这一条规则已通过判定的字段，不允许模板自行访问其他商品或任意属性。"""
    sku = product["sku"]
    label = product.get("name") if product.get("status") == "active" and product.get("name") in qa._aliases(product) else sku
    values = {"商品名": label}
    f = facts.get(key)
    if key in FACT_KEYS:
        values["资料值"] = qa._fmt_value(f).rstrip("。") if f else ""
    if key == "airline":
        values["电池能量"] = qa._fmt_value(facts["battery"]) if facts.get("battery") else ""
    if key in ("airline", "detach"):
        values["拆装说明"] = qa.detach_word(facts["detach"]) if facts.get("detach") else ""
    if key == "charging":
        values["充电时长"] = qa.charging_time(f) if f else ""
    if key == "price":
        # 复用问题中指定套餐筛出的报价，绝不替换为固定金额。
        values["报价"] = (original.removesuffix(template("price").split("}", 1)[1]) if original else
                        (qa._fmt_value(f).rstrip("。") if f else ""))
    if key == "grounded_summary":
        for field, word in (("weight", "重量回答"), ("charging", "充电回答")):
            values[word] = qa._sentence(label, facts[field], field) if field in facts else ""
    if key in SPECIAL:
        values[SPECIAL[key]] = original
    if key in ("date", "clock"):
        name = "时间" if key == "clock" else "日期"
        values[name] = time_values()[name]
    return values


def _facts(ctx, sku):
    return {k: f for k, f in ctx.get("facts", {}).get(sku, {}).items()
            if f.get("speakable", True) and (ctx.get("mode") != "live" or not qa.is_test_fact(f, ctx))}


def _render(key, text, values, facts):
    spoken = TOKENS.sub(lambda m: values[m[1]] or "〔" + m[1] + "〕", text)
    if key in FACT_KEYS:
        condition = str((facts.get(key) or {}).get("condition") or "").strip()
        if condition and condition not in spoken:
            spoken += condition + "。"
    return spoken



# 仅将“3C 认证”整体视为认证名。认证以外的数字照常与对应参数核对。
_CERT = re.compile(r"(?<![\da-z.])(?:[3三]\s*c|ccc)\s*认证", re.I)
_FLIGHT = re.compile(
    r"包过|随便上飞机|(?:一定|肯定|绝对|保证|确定|直接|就)(?:能|可以|允许)?(?:带上飞机|上飞机|登机|通过安检|过安检|带上|上)|"
    r"(?:可以|能)(?:带上飞机|上飞机|登机|通过安检|过安检)(?=了|的|[。！!，,]|$)")
_HINTS = {
    "claim": "这句话会被当作保证或促销承诺，请改成可核实的描述。",
    "model": "这个型号没有对应的已启用商品，请核对型号，或插入「商品名」。",
    "cross_sku": "这里提到了其他商品，请改用当前商品名，或插入「商品名」。",
    "number": "这项数字或单位与本条规则的资料不匹配，请核对或点击下方变量插入。",
    "flight": "这句话承诺能登机或通过安检。可改为“能否携带，请提前向所乘航司确认”。",
    "certificate": "这款没有可用的 3C 认证资料。请取消勾选该款，或在「商品资料 → 认证说明」补齐已核实、可口播的认证资料。",
    "detach": "与本款电池拆装资料不一致，请插入「拆装说明」。",
}


class RuleError(ValueError):
    def __init__(self, issues):
        self.issues = issues
        super().__init__(" ".join((("、".join(i.get("skus", [])) + " ") if i.get("skus") else "") +
                                  (("「" + i["term"] + "」") if i["term"] else "") + i["hint"] for i in issues))


def _approved_cert(fact):
    if not fact or fact.get("is_test") or not fact.get("speakable", True):
        return False
    value = qa.norm(fact.get("value"))
    for clause in re.split(r"[，,。；;！!？?]", value):
        if (_CERT.search(clause) and not re.search(r"不|未|没|无|缺|待|过期|失效|撤销|取消|无法|是否|查询|核实中", clause)):
            return True
    return False


def _locate_number(text, normalized):
    for m in re.finditer(r"(?:\d+(?:\.\d+)?|[零一二三四五六七八九十百千万两点]+)\s*"
                         r"(?:公斤|千克|千米|公里|瓦时|小时|厘米|分钟|千瓦|kg|km|cm|wh|mah|min|斤|元|块|天|年|月|%|折|h)?", text, re.I):
        if llm._normalize_claim(m[0]) == normalized:
            return m[0].strip()
    return normalized


def _check(text, key, values, ctx, sku, evidence):
    from .interaction import private
    if not isinstance(text, str) or not text.strip() or len(text) > MAX_TEXT:
        raise ValueError("请填写 1 到 280 字的回答。")
    literal = TOKENS.sub("", text)
    unknown = [n for n in TOKENS.findall(text) if n not in values]
    if "{" in literal or "}" in literal or unknown:
        term = "{" + unknown[0] + "}" if unknown else ("{" if "{" in literal else "}")
        raise RuleError([dict(code="variable", term=term, hint="变量无效，请用回答框下的按钮重新插入。")])
    if private(text) or qa.INJECTION.search(text) or qa.INSTRUCTION.search(text):
        raise ValueError("回答中请勿填写联系方式、隐私或控制指令。")
    if key in ("price", "link_quote") and ("{报价}" if key == "price" else "{链接报价}") not in text:
        raise ValueError("请保留报价变量，口播会使用当时已核对的套餐价。")
    issues = []
    def report(code, term):
        item = dict(code=code, term=term, hint=_HINTS[code])
        if item not in issues:
            issues.append(item)

    if key in ("airline", "airline_missing"):
        for match in _FLIGHT.finditer(literal):
            if not literal[:match.start()].endswith(("不", "不能", "不保证", "无法保证")):
                report("flight", match[0])
    extra = literal.replace("不能替航司作保证", "").replace("不作保证", "")
    cert = None
    if _CERT.search(extra):
        cert = _facts(ctx, sku).get("cert")
        if not _approved_cert(cert):
            report("certificate", _CERT.search(extra)[0])
        # 已单独核查认证文字，不能再把“3”当成产品数值，也不能放行文中其他数字。
        extra = _CERT.sub("认证", extra)
    if key in ("price", "link_quote", "guide_price", "guide_stock", "link_extra", "link_coupon"):
        raw = re.search(r"[¥￥]|[0-9]+|[零一二两三四五六七八九十百千万]+(?:元|块钱|折)", extra)
        if raw:
            issues.append(dict(code="price",term=raw[0],hint="请勿写死价格或库存，请使用已核对的报价变量或引导查看商品页。"))
    field = key if key != "detach" else ""
    if extra.strip():
        rule = {"field": field, "evidence": evidence, "subject_sku": sku}
        for code, term in llm.answer_issues(extra, ctx, rule):
            if code == "claim" and any(i["code"]=="flight" and term in i["term"] for i in issues):
                continue
            if code == "number":
                if any(i["code"]=="price" for i in issues):
                    continue
                term = _locate_number(literal, term)
            report(code, term)
    if key in ("detach", "airline") and values.get("拆装说明"):
        opposite = r"不能拆|不可拆|无法拆" if values["拆装说明"] == "可以拆下" else r"可以拆|可拆|(?<!不)能拆"
        if match := re.search(opposite, literal):
            report("detach", match[0])
    if issues:
        raise RuleError(issues)
    return cert


def _owner(result, ctx, text):
    if result.get("subject_sku"):
        return result["subject_sku"]
    if text and result.get("reason") not in ("general", "simple"):
        named = qa.find_skus(text, ctx.get("products", []))
        if named:
            return named[0]
    return ctx.get("active_sku")


def apply(result, ctx, cfg, text="", *, owner=None):
    if not result.get("spoken") or result.get("action") == "silent":
        return result
    key = rule_key(result)
    sku = owner or _owner(result, ctx, text)
    if not key or not sku:
        return result
    result = dict(result, rule_key=key, rule_sku=sku)
    custom = configured(cfg, sku, key)
    if not custom:
        return result
    if custom["mode"] == "mute":
        return {"action": "silent", "reason": "rule_disabled", "rule_key": key, "rule_sku": sku}
    product = next((p for p in ctx["products"] if p["sku"] == sku), None)
    if not product:
        return result
    facts = _facts(ctx, sku)
    if any(k not in facts for k in requirements(key)):
        return result
    values = _values(key, product, facts, original=result["spoken"])
    try:
        cert = _check(custom["text"], key, values, ctx, sku, result.get("evidence", []))
    except ValueError:
        # 商品资料变更后，已保存的旧数字可能不再有效。
        return dict(result, rule_invalid=True)
    if cert:
        result["evidence"] = list(dict.fromkeys([*(result.get("evidence") or []), cert["id"]]))
    spoken = _render(key, custom["text"], values, facts)
    if result["spoken"].startswith("您问的是 ") and not spoken.startswith("您问的是 "):
        spoken = f"您问的是 {sku}，" + spoken
    if result["spoken"].startswith("（测试数据）"):
        spoken = "（测试数据）" + spoken
    # 普通问题的自定义兜底只在模型未能回答时使用。
    return dict(result, spoken=spoken, custom_rule=key != "general")


def _editor_context(sku, products):
    current = next((p for p in products if p["sku"] == sku), None)
    if not current:
        raise ValueError("商品不存在或已移入回收站，请重新选择。")
    active = current["status"] == "active"
    available = [p for p in products if p["status"] == "active"] if active else products
    return current, dict(active_sku=sku, confirmed=True, products=available, mode="live" if active else "rehearsal",
                         facts={sku: store.fact_map(sku)})


def _entry(key, product, ctx, cfg, proposed=None):
    sku = product["sku"]
    facts = _facts(ctx, sku)
    row = BOOK[key]
    default = template(key, (facts.get(key) or {}).get("unit"))
    values = _values(key, product, facts)
    item = proposed if proposed is not None else configured(cfg, sku, key)
    mode = (item or {}).get("mode", "default")
    text = item["text"] if mode == "custom" else default
    missing = [k for k in requirements(key) if k not in facts]
    error = ""
    if mode == "custom":
        ids = [facts[k]["id"] for k in requirements(key) if k in facts]
        try:
            _check(text, key, values, ctx, sku, ids)
        except ValueError as e:
            if proposed is not None:
                raise
            error = str(e)
    preview = _render(key, text, values, facts) if mode != "mute" else ""
    condition = (facts.get(key) or {}).get("condition", "") if key in FACT_KEYS else ""
    return dict(row, default=default, mode=mode, text=text, variables=values, preview=preview,
                first=bool(item and item.get("first")), related=[],
                missing=missing, error=error, condition=condition)


def _updated(cfg, sku, key, change):
    options = cfg.get("interaction") or {}
    answers = dict(options.get("answers", {}))
    answers[sku] = {**answers.get(sku, {}), key: change}
    return {**cfg, "interaction": {**options, "answers": answers}}


def manage(payload):
    from . import interaction
    action = payload.get("action")
    sku = payload.get("sku")
    if action not in ("open", "try", "check", "save", "presets"):
        raise ValueError("请选择查看、试问或保存。")
    with store.LOCK:
        cfg = store.config()
        options = cfg.get("interaction", {})
        version, revision = store.catalog_version(), options.get("revision", 0)
        products = store.products()
        current, ctx = _editor_context(sku, products)
        if action == "open":
            entries = {k: _entry(k, current, ctx, cfg) for k in BOOK}
            baseline = {**cfg, "interaction": {**options, "presets": {}}}
            for index, row in enumerate(options.get("presets", {}).get(sku, [])):
                for question in row["questions"]:
                    rule = rule_key(interaction.resolve(question, ctx, baseline))
                    if rule in entries:
                        entries[rule]["related"].append({"index": index, "question": question})
            return 200, dict(sku=sku, checks=True, products=[{k: p[k] for k in ("sku", "name", "status")} for p in products],
                             revision=revision, version=version, scope=options.get("scope", "product"),
                             primary=bool(cfg.get("llm", {}).get("enabled") and cfg["llm"].get("mode") == "primary"),
                             entries=list(entries.values()),
                             presets=interaction.preset_text(options, sku))
        if revision != payload.get("revision") or version != payload.get("version"):
            return 409, {"error": "规则或商品资料已更新，请先复制未保存的内容，再点「重新读取」核对。"}
        patch = {"revision": revision + 1}
        if action == "presets":
            patch["presets"] = {sku: interaction.parse_presets(payload.get("presets"))}
        else:
            key, mode = payload.get("key"), payload.get("mode")
            if action == "try" and mode == "preset":
                staged = {**cfg, "interaction": {**options, "presets": {sku: interaction.parse_presets(payload.get("presets"))}}}
            elif not isinstance(key, str) or key not in BOOK or mode not in ("default", "mute", "custom"):
                raise ValueError("请选择有效的规则和回答方式。")
            else:
                change = None if mode == "default" else dict(mode=mode, first=payload.get("first") is True,
                                                             text=payload.get("text") if mode == "custom" else "")
                if action == "try":
                    _entry(key, current, ctx, cfg, change or {"mode": "default"})
                staged = _updated(cfg, sku, key, change)
            if action == "try":
                question = payload.get("question", "")
                if not isinstance(question, str) or not 1 <= len(question.strip()) <= 300:
                    raise ValueError("请输入 1 到 300 字的试问内容。")
                if interaction.private(question):
                    raise ValueError("请移除联系方式和个人信息再试问。")
                if any(s != sku for s in qa.find_skus(question, ctx["products"])):
                    raise ValueError("试问只使用选中商品，请去掉其他商品型号。")
                from . import links
                if links.parse(question):
                    raise ValueError("这里仅试问单款内容。请去掉链接号，或在「商品切换」中预览已核对的链接。")
                ctx["products"] = [current]
                answer = interaction.resolve(question, ctx, staged)
                return 200, dict(key=rule_key(answer), reason=answer.get("reason"), action=answer["action"],
                                 text=answer.get("spoken", ""), model=interaction.use_model(answer, cfg.get("llm", {})))
            targets = payload.get("targets")
            if not isinstance(targets, list) or not all(isinstance(s, str) for s in targets) or sku not in targets:
                raise ValueError("请勾选需要修改的商品。")
            problems = {}
            patch["answers"] = {}
            for dest in dict.fromkeys(targets):
                p, other = _editor_context(dest, products)
                if change:
                    try:
                        _entry(key, p, other, cfg, change)
                    except RuleError as e:
                        for issue in e.issues:
                            group = problems.setdefault((issue["code"], issue["term"]), dict(issue, skus=[]))
                            group["skus"].append(dest)
                    except ValueError as e:
                        raise ValueError(f"「{p['name']}」{e}") from e
                patch["answers"][dest] = {key: change}
            if problems:
                raise RuleError(list(problems.values()))
            if action == "check":
                return 200, {"ok": True}
        store.config_update({"interaction": patch}, actor="operator")
        interaction.REPLIES.clear()
        return 200, {"ok": True, "revision": revision + 1}
