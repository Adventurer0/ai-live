"""弹幕回答范围、当前商品预设与不需要模型的日常互动。"""
from collections import OrderedDict
import hashlib
import json
import re
import threading
import time

from . import llm, qa, store, reply_rules
from .rulebook import template

SCOPES = ("product", "simple", "all")
_LOCAL = re.compile(r"^(?:你好|您好|哈喽|早上好|中午好|晚上好|大家好|在吗|谢谢|感谢|收到|听得到吗|听得见吗|有声音吗|能听到吗|看得到吗|看得见吗|能看到吗|现在几点(?:钟)?|几点(?:钟)?了?|今天几号|今天星期几|今天周几|你是谁|你叫什么(?:名字)?|你是数字人吗|是真人吗|你是机器人吗)$")
_SENSITIVE = re.compile(r"@|https?[:：]|www\.|微信号|加我|加微|手机号|身份证|联系方式|私信|验证码|(?:\d[\s.-]*){7}|(?:电话|手机|住址|收件人|我叫|名字|微信|邮箱|订单号|家庭地址)[是为:：]|(?:v信|微.?信号|加v|qq号)", re.I)
_ASK = re.compile(r"[?？]|多少|怎么|什么|为何|哪里|哪[种个天]|怎样|为什么|如何|能否|是不是|有没有|吗|么|几[点时天岁]|请问|可以|推荐|介绍|是啥|等于|哪儿|多大|多高|几$|谁|在哪|说说|讲讲|能不能|你会|有多|能讲|怎么回事|什么意思")
_PROTECTED = {"instruction", "too_long", "empty", "unknown_model", "component_missing", "test_data_in_live"}


def key(text):
    return re.sub(r"[\s!?。.,，、~～]+", "", qa.norm(text)).casefold()


def without_nickname(text, nickname):
    text = str(text or "").strip()
    name = str(nickname or "").strip()
    if name and text.startswith(name):
        tail = text[len(name):].lstrip()
        if tail.startswith((":", "：")):
            return tail[1:].strip()
    return text


def private(text):
    return bool(_SENSITIVE.search(qa.norm(text)))


def simple_request(text):
    t = re.sub(r"^(?:主播|你好主播|你好请问|请问|小助手|小姐姐|数字人)[，, ]*", "", qa.norm(text))
    t = key(t)
    if re.search(r"现在几点(?:钟)?了?$", t) and len(t) <= 18:
        return "现在几点"
    return t if _LOCAL.fullmatch(t) else ""


def simple_kind(text):
    t = simple_request(text)
    if not t:
        return ""
    if "几点" in t:
        return "clock"
    if t.startswith("今天"):
        return "date"
    if re.search(r"谁|叫什么|数字人|真人|机器人", t):
        return "identity"
    if t in ("谢谢", "感谢", "收到"):
        return "thanks"
    return "signal" if "声音" in t or "听" in t or "看" in t else "greeting"


def _simple(text):
    kind = simple_kind(text)
    return template(kind).format(**reply_rules.time_values()) if kind else ""


def parse_presets(value):
    if not isinstance(value, str) or len(value) > 8000:
        raise ValueError("预设内容最多 8000 字")
    rows, seen = [], set()
    for n, line in enumerate(value.splitlines(), 1):
        if not line.strip():
            continue
        left, sep, right = line.partition("=")
        answer = right.strip()
        questions = [q.strip() for q in left.split("|")]
        if not sep or not 1 <= len(answer) <= 160 or not 1 <= len(questions) <= 8:
            raise ValueError(f"第 {n} 行请按「问题一|问题二 = 回答」填写，回答最多 160 字")
        for q in questions:
            if not key(q) or len(q) > 80 or key(q) in seen:
                raise ValueError(f"第 {n} 行问题为空、重复或超过 80 字")
            if private(q) or private(answer) or qa.INJECTION.search(q) or qa.INSTRUCTION.search(q):
                raise ValueError(f"第 {n} 行请勿包含个人信息、链接或控制指令")
            seen.add(key(q))
        rows.append({"questions": questions, "answer": answer})
    if len(rows) > 40:
        raise ValueError("一个商品最多保存 40 条预设")
    return rows


def preset_text(settings, sku):
    rows = (settings.get("presets") or {}).get(sku) or []
    return "\n".join("|".join(r["questions"]) + " = " + r["answer"] for r in rows)


def resolve(text, ctx, cfg):
    base = _resolve(text, ctx, cfg)
    return reply_rules.apply(base, ctx, cfg, text)


def _resolve(text, ctx, cfg):
    original = qa.analyze(text, ctx)
    if original.get("reason") in _PROTECTED:
        return original
    if private(text):
        return {"action": "silent", "reason": "private"}
    settings = cfg.get("interaction") or {}
    scope = settings.get("scope", "product")
    active = ctx.get("active_sku")
    if (active and ctx.get("confirmed") and original.get("reason") != "compare"
            and not (scope == "product" and simple_request(text))
            and original.get("subject_sku") in (None, active)
            and not set(qa.find_skus(text, ctx["products"])) - {active}):
        for row in (settings.get("presets") or {}).get(active) or []:
            if any(key(q) == key(text) for q in row["questions"]):
                # 仅在精确命中时再判断一次没有预设的走向。保留预设原文，关闭优先后即可恢复。
                if settings.get("answers", {}).get(active):
                    base = _resolve(text, ctx, {**cfg, "interaction": {**settings, "presets": {}}})
                    choice = reply_rules.configured(cfg, active, reply_rules.rule_key(base))
                    if choice and choice.get("first"):
                        return base
                if ctx.get("mode") == "live" and not llm.live_answer_supported(row["answer"], ctx, original):
                    break
                return {"action": "answer", "spoken": row["answer"], "reason": "preset",
                        "subject_sku": active, "evidence": original.get("evidence", [])}
    # 预设优先。问整款的特点时现有商品卡已够回答，不能让它排在慢模型后面。
    # 具体部件、颜色、材料等不套用整机摘要，缺资料时交给原问答策略。
    if (cfg.get("llm") or {}).get("mode") != "primary" or reply_rules.configured(cfg, active, "grounded_summary"):
        summary = _summary(text, ctx, original)
        if summary.get("reason") == "grounded_summary":
            return summary
    if scope in ("simple", "all"):
        reply = _simple(text)
        if reply:
            return {"action": "answer", "spoken": reply, "reason": "simple", "rule_key": simple_kind(text), "evidence": []}
    if (original.get("action") == "silent" and scope == "all" and
            original.get("reason") in ("offtopic", "other_product") and _ASK.search(text)
            and not qa.SCHEDULE.search(text) and not qa.PERSONAL.search(text)):
        if not cfg.get("llm", {}).get("enabled"):
            return {"action": "silent", "reason": "general_disabled"}
        return {"action": "handoff", "reason": "general", "spoken": template("general")}
    return original


def use_model(rule, options):
    if rule.get("custom_rule") or rule.get("action") == "silent" or rule.get("reason") in _PROTECTED | {"simple", "preset", "link_quote", "link_extra", "link_compare", "link_fact"}:
        return False
    mode = options.get("mode")
    return bool(options.get("enabled") and (
        mode == "primary" or (mode == "assist" and rule["action"] == "handoff")
        or (mode == "auto" and rule["action"] in ("ask", "handoff"))))


_INTRO = re.compile(
    r"(?:你好|您好|主播|彩排|请问|可以|请|能不能|能|麻烦|帮我|给我|给大家|帮忙|简单)*"
    r"(?:(?:介绍|简述|说说|讲讲|讲解)(?:一下|下)?(?:这款|这个|这台|这件|这只|这款的|本款|当前)?"
    r"(?:骑行箱|行李箱|箱子|拉杆箱|产品|商品|型号)?(?:的?(?:主要)?(?:特点|卖点|参数|亮点|优点))?|"
    r"(?:这款|这台|这只|这个|本款|当前)?(?:骑行箱|行李箱|箱子|拉杆箱|产品|商品|型号)?"
    r"(?:有(?:什么|哪些|啥)?|的)?(?:主要)?(?:特点|卖点|亮点|优点|主要参数)(?:是(?:什么|啥)|有哪些)?)"
    r"(?:吗|呢|吧|呀|啊|呗|可以吗|谢谢)?")


def fallback(text, ctx, rule, cfg=None):
    result = _summary(text, ctx, rule)
    return reply_rules.apply(result, ctx, cfg, text) if cfg and result is not rule else result


def _summary(text, ctx, rule):
    """只为本款的概括性提问组合已核实、允许口播的两条规格。"""
    sku = ctx.get("active_sku")
    if (not sku or not ctx.get("confirmed") or rule.get("reason") not in ("no_field", "missing_None")
            or rule.get("action") != "handoff" or set(qa.find_skus(text, ctx["products"])) - {sku}):
        return rule
    question = key(text)
    if rule.get("reason") == "missing_None":
        question = question.replace(key(sku), "型号")
    if not _INTRO.fullmatch(question):
        return rule
    items = [qa.analyze(x, ctx) for x in ("这款箱子多重", "这款箱子充满电要多久")]
    if any(r.get("reason") != "grounded" or r.get("subject_sku") != sku for r in items):
        return rule
    a, b = items
    return {"action": "answer", "spoken": a["spoken"] + b["spoken"].removeprefix("（测试数据）"),
            "reason": "grounded_summary", "subject_sku": ctx["active_sku"],
            "evidence": a["evidence"] + b["evidence"]}


def warmable(ctx, cfg):
    """常见商品回答与少量已保存预设。只用本地规则生成，不请求模型或取历史消息。"""
    sku = ctx.get("active_sku")
    if not sku or not ctx.get("confirmed"):
        return []
    rows = ((cfg.get("interaction") or {}).get("presets") or {}).get(sku) or []
    questions = ["箱子充满需要多久", "箱子多重", "保修多久", "这款续航多少公里"]
    questions.extend(row["questions"][0] for row in rows[:8] if row.get("questions"))
    questions.extend(["介绍一下这款箱子", "你好", "谢谢"])
    texts = []
    for question in questions:
        decision = resolve(question, ctx, cfg)
        if decision.get("reason") == "no_field":
            decision = fallback(question, ctx, decision, cfg)
        if decision.get("action") == "answer" and decision["spoken"] not in texts:
            texts.append(decision["spoken"])
    return texts


class ProductReplies:
    """只复用同场次、同商品和同资料的重复静态问题。仅在进程内保留短暂结果。"""
    def __init__(self, ttl=600, capacity=64):
        self.ttl = ttl
        self.capacity = capacity
        self.lock = threading.Lock()
        self.entries = OrderedDict()

    @staticmethod
    def signature(text, ctx, rule, cfg, session):
        if (not ctx.get("confirmed") or not ctx.get("active_sku") or rule.get("reason") != "no_field"
                or private(text) or len(text) > 55 or not re.search(
                    r"介绍|特点|主要参数|卖点|材质|容积|颜色|几种色|功能|轮子|防水|尺寸|续航|保养|收纳", text)
                or re.search(r"今天|现在|这次|时间|地址|价格|多少[钱元]|库存|能买|有货|下单|链接|优惠|发货|快递|赠品|售后|订单|我|朋友|家人|名字|电话", text)
                or set(qa.find_skus(text, ctx.get("products", []))) - {ctx.get("active_sku")}):
            return None
        opts = cfg.get("llm") or {}
        data = [store.today(), session, qa.norm(text).casefold().rstrip("? !。"), ctx["active_sku"],
                ctx.get("mode"), (cfg.get("interaction") or {}).get("revision", 0),
                [opts.get(k) for k in ("model", "mode", "base_url", "system_prompt", "temperature", "thinking")]]
        return hashlib.sha256(json.dumps(data, ensure_ascii=True).encode("ascii")).digest()

    def clear(self):
        with self.lock:
            self.entries.clear()

    def get(self, key):
        if key is None:
            return None
        with self.lock:
            entry = self.entries.get(key)
            if entry is not None:
                until, spoken = entry
                if time.monotonic() < until:
                    self.entries.move_to_end(key)
                    return spoken
                del self.entries[key]
        return None

    def put(self, key, spoken):
        if key is None or not spoken or private(spoken):
            return
        with self.lock:
            self.entries[key] = (time.monotonic() + self.ttl, spoken)
            self.entries.move_to_end(key)
            while len(self.entries) > self.capacity:
                self.entries.popitem(last=False)


REPLIES = ProductReplies()
