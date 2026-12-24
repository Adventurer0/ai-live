"""在本机排练时测硬打断。默认只检查，显式加 --send 才会发送一条可播出的弹幕。

控制器、引擎和弹幕接收器需已启动。计时终点是引擎 speaking 状态变化，
不含声卡与直播伴侣的播放缓冲。只使用标准库，不修改运行配置。
"""
import argparse
import json
import os
import sys
import time
import urllib.request
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from ctl.engine import Engine, EngineError  # noqa: E402


def request(port, path, token=None, payload=None):
    headers = {}
    if token:
        headers["X-Operator"] = token
    data = None
    if payload is not None:
        headers["Content-Type"] = "application/json"
        data = json.dumps(payload).encode()
    req = urllib.request.Request(f"http://127.0.0.1:{port}{path}", data=data, headers=headers)
    # 只走本机操作员接口，不用第三方回调或系统 HTTP 代理。
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    with opener.open(req, timeout=45 if data else 5) as response:
        return json.load(response)


def speaking(engine, sid):
    for item in engine.session_info():
        if str(item.get("sessionid")) == sid and isinstance(item.get("speaking"), bool):
            return item["speaking"]
    raise RuntimeError("引擎会话已改变或没有布尔型 speaking 字段")


def measure(token, send=False, question="这个多重？"):
    def get(path):
        return request(8030, "/v1/" + path, token=token)

    state = get("state")
    if state.get("mode") != "rehearsal":
        raise RuntimeError("只可在本机演练模式测量，未发送测试内容")
    receiver = get("danmaku")["receiver"]
    cfg = state["config"].get("break_in") or {}
    playout, stage = state["playout"], state["stage"]
    current = playout.get("current") or {}
    if not receiver["running"] or receiver["room"] != state["room"]:
        raise RuntimeError("请先在当前房间启动弹幕接收器")
    if not cfg.get("enabled") or cfg.get("soft", True):
        raise RuntimeError("当前未开启硬打断")
    if stage["state"] != "live" or not playout["loop"] or playout["paused"]:
        raise RuntimeError("舞台未就绪或讲解循环未开启")
    if current.get("kind") not in ("script", "script_batch") or any(
            row["kind"] in ("answer", "handoff") for row in state["queue"]):
        raise RuntimeError("请在讲解中且没有其他回答排队时测量")
    sid = str(stage["sessionid"])
    engine = Engine()
    if not speaking(engine, sid):
        raise RuntimeError("引擎尚未开口，请在讲解时测量")
    if not send:
        print("检查通过，未发送弹幕。仅在排练时加 --send 实测，会打断当前讲解并发声。")
        return

    # 控制器会生成 sim- 编号，不会把它算作从平台收到的真实消息。
    payload = {"action": "test", "nickname": "延迟测试", "text": question}
    # 回调可能阻塞在大模型请求上，发送与采样必须并行。
    with ThreadPoolExecutor(max_workers=1) as pool:
        start = time.monotonic()
        future = pool.submit(request, 8030, "/v1/danmaku", token=token, payload=payload)
        quiet = None
        while True:
            if future.done():
                result = future.result()["result"]
                if result.get("break_in") not in ("hard", "ready"):
                    raise RuntimeError("该弹幕未触发硬打断，状态为 " + str(result.get("state")))
            active = speaking(engine, sid)
            elapsed = time.monotonic() - start
            if elapsed > 45:
                raise RuntimeError("未在 45 秒内观测到先停后说，无法给出有效延迟")
            if not active and quiet is None:
                quiet = elapsed
            elif active and quiet is not None:
                observed = get("stage/state")
                break
            time.sleep(0.02)
        reply = future.result()["result"]
    uid = reply.get("utterance_id")
    now = observed["playout"].get("current") or {}
    rows = {row["id"]: row for row in get("utterances")["utterances"]}
    old = rows.get(current["id"], {})
    if (not uid or reply.get("break_in") not in ("hard", "ready") or now.get("id") != uid
            or observed["stage"].get("session_epoch") != stage.get("session_epoch")
            or old.get("state") != "canceled" or old.get("reason") != "break_in"):
        raise RuntimeError("讲解自然结束、会话变化或其他语音插入，本次样本无效")
    gap = max(0, elapsed - quiet)
    # 备好再打断时，前段时间仍在讲解。把等待模型的时间与真正静音的间隔分开报告。
    ok = (gap < 1.5 if reply.get("break_in") == "ready" else quiet < 0.5 and elapsed < 1.5)
    print(f"模拟提问到讲解停止 {quiet:.3f} 秒，到引擎回答 {elapsed:.3f} 秒，"
          f"中间静音约 {gap:.3f} 秒。{'达标' if ok else '未达标'}")
    return ok


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--send", action="store_true", help="发送测试弹幕，会实际打断讲解并发声")
    parser.add_argument("--question", default="这个多重？")
    args = parser.parse_args()
    try:
        data = Path(os.environ.get("CTL_DATA", ROOT / "data"))
        password = (os.environ.get("CTL_OPERATOR_PASSWORD") or os.environ.get("CTL_TOKEN")
                    or (data / "operator-password.txt").read_text(encoding="utf-8").strip())
        if measure(password, args.send, args.question) is False:
            sys.exit(1)
    except (OSError, EngineError, RuntimeError, KeyError, IndexError, ValueError) as exc:
        sys.exit(f"未取得有效样本：{exc}")
