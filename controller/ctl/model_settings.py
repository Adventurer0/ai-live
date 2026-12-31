"""模型与语音配置的输入校验。只处理配置，不发出模型请求。"""
from urllib.parse import urlsplit

from . import store


def _service(value):
    url = urlsplit(str(value or "").strip())
    if (url.scheme not in ("http", "https") or not url.hostname or url.username is not None
            or url.password is not None):
        raise ValueError("Base URL 应为完整的 HTTP 或 HTTPS 地址，密钥请单独填写")
    return url.scheme, url.hostname, url.port or (443 if url.scheme == "https" else 80)


def temperature(value):
    if type(value) not in (int, float, str):
        raise ValueError("回复随机性应为 0 到 1 之间的数字")
    try:
        number = float(value)
    except (ValueError, OverflowError):
        raise ValueError("回复随机性应为 0 到 1 之间的数字") from None
    if not 0 <= number <= 1:
        raise ValueError("回复随机性应为 0 到 1 之间的数字")
    return number


def _candidate(part, current, payload):
    fields = ("mode", "temperature", "system_prompt", "thinking") if part == "llm" else ("voice", "format", "pcm_rate")
    result = {**current, **{k: payload[k] for k in ("enabled", "base_url", "model", *fields) if k in payload}}
    if type(result.get("enabled")) is not bool:
        raise ValueError("请核对启用开关")
    for field in ("base_url", "model", "voice", "system_prompt"):
        if field in result and not isinstance(result[field], str):
            raise ValueError("请检查模型配置格式")
    base = result["base_url"] = result["base_url"].strip()
    result["model"] = result["model"].strip()
    if result["enabled"] or (base and base != current.get("base_url")):
        _service(base)
    if result["enabled"] and not result["model"]:
        raise ValueError("模型名不能为空")
    key = str(payload.get("api_key") or "").strip()
    if payload.get("clear_api_key") is True:
        if key and key != "***":
            raise ValueError("不能同时清除和填写新密钥")
        result["api_key"] = ""
    elif key and key != "***":
        result["api_key"] = key
    elif current.get("api_key") and base != current.get("base_url") and (
            not base or not current.get("base_url") or _service(base) != _service(current["base_url"])):
        raise ValueError("接口服务已更换，请填写新密钥或勾选「清除已保存的密钥」")
    if part == "llm":
        if result["mode"] not in ("assist", "auto", "primary"):
            raise ValueError("请选择问答接入模式")
        if result["thinking"] not in ("auto", "default", "enabled", "disabled"):
            raise ValueError("请选择模型思考模式")
        result["temperature"] = temperature(result["temperature"])
    else:
        if result["enabled"] and not result["voice"].strip():
            raise ValueError("TTS 音色不能为空（如 alloy / zh-CN-XiaoxiaoNeural）")
        if result["format"] not in ("wav", "mp3", "pcm"):
            raise ValueError("请核对语音返回格式")
        if type(result["pcm_rate"]) is not int or result["pcm_rate"] not in PCM_RATES:
            raise ValueError("请核对 PCM 采样率")
    return result


PCM_RATES = (8000, 16000, 22050, 24000, 32000, 44100, 48000)


def save(part, payload):
    with store.LOCK:
        current = store.config()[part]
        result = _candidate(part, current, payload)
        store.config_update({part: result})
    return result
