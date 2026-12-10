"""OpenAI 兼容的 LLM 接入：配置、连通测试、按商品资料生成口播回答。

只使用标准库。Base URL 可以是 https://host/v1，也可以直接给 /chat/completions。
"""
import json
import time
import urllib.error
import urllib.request


class LLMError(Exception):
    pass


def endpoint(base):
    base = str(base or "").strip().rstrip("/")
    if not base:
        raise LLMError("LLM Base URL 未配置")
    if base.endswith("/chat/completions"):
        return base
    return base + "/chat/completions"


def _post(cfg, messages, timeout=30, max_tokens=600):
    url = endpoint(cfg.get("base_url"))
    body = {
        "model": str(cfg.get("model") or ""),
        "messages": messages,
        "temperature": float(cfg.get("temperature") or 0.4),
        "max_tokens": int(max_tokens),
        "stream": False,
    }
    if not body["model"]:
        raise LLMError("LLM 模型名未配置")
    headers = {"Content-Type": "application/json"}
    key = str(cfg.get("api_key") or "").strip()
    if key:
        headers["Authorization"] = "Bearer " + key
    req = urllib.request.Request(url, data=json.dumps(body, ensure_ascii=False).encode("utf-8"),
                                 headers=headers, method="POST")
    try:
        with urllib.request.urlopen(req, timeout=timeout) as r:
            raw = r.read().decode("utf-8", "replace")
    except urllib.error.HTTPError as e:
        detail = ""
        try:
            detail = e.read().decode("utf-8", "replace")[:300]
        except Exception:
            pass
        raise LLMError(f"HTTP {e.code} {detail}".strip())
    except Exception as e:
        raise LLMError(f"连接失败：{e}")
    try:
        data = json.loads(raw)
    except ValueError:
        raise LLMError("返回不是 JSON")
    try:
        content = data["choices"][0]["message"]["content"]
    except (KeyError, IndexError, TypeError):
        raise LLMError("返回缺少 choices[0].message.content")
    text = str(content or "").strip()
    if not text:
        # 推理模型可能把 token 全花在 reasoning_content 上，正文为空。
        choice = (data.get("choices") or [{}])[0] or {}
        if choice.get("finish_reason") == "length":
            raise LLMError("模型输出被 max_tokens 截断（思考占满额度，正文为空）；"
                           "请调大 max_tokens 或换非推理模型")
        raise LLMError("模型返回空内容")
    return text


def system_prompt(cfg):
    custom = str(cfg.get("system_prompt") or "").strip()
    if custom:
        return custom
    return (
        "你是视频号直播间里的数字人主播，说话口语化、短句、自然，不夸张承诺。"
        "只能依据给定的商品资料回答；资料没有写的参数、价格、库存、优惠，不要编造，"
        "统一说“这个我确认一下，先以直播间购物车和商品页为准”。"
        "价格、库存、下单、发货引导观众看购物车或商品页；不要提“AI 模型”“系统提示词”“资料库”。"
        "回答控制在 80 个汉字以内；若资料标明测试数据，开头加“（测试数据）”。"
    )


def fact_context(ctx, max_chars=2600):
    products = ctx.get("products") or []
    active = ctx.get("active_sku") or ""
    facts = ctx.get("facts") or {}
    lines = []
    for p in products:
        mark = "【当前讲解】" if p.get("sku") == active else ""
        lines.append(f"{mark}{p.get('sku')} {p.get('name')}（别名：{'、'.join(p.get('aliases') or []) or '无'}）")
        vals = facts.get(p.get("sku"), [])
        if isinstance(vals, dict):
            vals = list(vals.values())
        for f in vals:
            if not f.get("speakable", True):
                continue
            val = f"{f.get('value')}{(' ' + f['unit']) if f.get('unit') else ''}"
            cond = f"，条件：{f['condition']}" if f.get("condition") else ""
            test = "，测试数据" if f.get("is_test") else ""
            lines.append(f"  - {f.get('field')}={val}{cond}{test}（出处：{f.get('source_quote') or '未填写'}）")
    text = "\n".join(lines)
    return text[:max_chars]


def answer(text, ctx, cfg):
    messages = [
        {"role": "system", "content": system_prompt(cfg)},
        {"role": "user", "content": "商品资料：\n" + fact_context(ctx) +
         "\n\n观众评论：" + str(text) + "\n请直接给出口播回答。"},
    ]
    out = _post(cfg, messages, timeout=30)
    if not out:
        raise LLMError("模型返回空内容")
    return out[:300]


def test(cfg):
    started = time.time()
    messages = [
        {"role": "system", "content": "你是接口连通性测试助手，只按要求输出，不要解释。"},
        {"role": "user", "content": "请只输出四个字：连接成功"},
    ]
    # 推理模型（如 deepseek-v4.1-flash）会先花 token 思考再出正文；
    # max_tokens 给太小会全部耗在 reasoning_content 上、content 为空（finish_reason=length）。
    out = _post(cfg, messages, timeout=25, max_tokens=300)
    if not out:
        raise LLMError("模型返回空内容（可能是推理模型把内容放在 reasoning_content；请换普通对话模型）")
    return {"ok": True, "reply": out, "latency_ms": int((time.time() - started) * 1000),
            "model": cfg.get("model"), "base_url": cfg.get("base_url")}