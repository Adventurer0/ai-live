"""手工验收脚本：多个观众同时提问，按到达顺序逐条回答，一条不丢。

用法：python tests/e2e_multi_ask.py
"""
import json
import os
import subprocess
import sys
import tempfile
import threading
import time
import urllib.error
import urllib.request
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
PY = sys.executable
PORT = 18041
BASE = f"http://127.0.0.1:{PORT}"

QUESTIONS = ["A09 多重？", "A09 电池多少瓦时", "A09 电池能拆吗", "A09 充电要多久"]
EXPECT = ["7.6", "74", "可以拆", "3.5"]   # 依次应出现在回答里的关键数字/结论


def call(method, url, body=None, timeout=8):
    data = None if body is None else json.dumps(body).encode()
    headers = {"X-Operator": "test-operator"}
    if data:
        headers["Content-Type"] = "application/json"
    req = urllib.request.Request(url, data=data, method=method, headers=headers)
    try:
        with urllib.request.urlopen(req, timeout=timeout) as r:
            return r.status, json.loads(r.read().decode() or "{}")
    except urllib.error.HTTPError as e:
        try:
            return e.code, json.loads(e.read().decode() or "{}")
        except ValueError:
            return e.code, {}


def wait_for(fn, timeout=40, interval=0.1):
    end = time.time() + timeout
    last = None
    while time.time() < end:
        last = fn()
        if last:
            return last
        time.sleep(interval)
    raise AssertionError(f"等待超时，最后结果：{last}")


class Engine:
    def __init__(self):
        self.lock = threading.Lock()
        self.spans = []
        self.until = 0.0
        self.interrupts = 0
        outer = self

        class H(BaseHTTPRequestHandler):
            def log_message(self, *a):
                pass

            def _json(self, obj, code=200):
                b = json.dumps(obj).encode()
                self.send_response(code)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(b)))
                self.end_headers()
                self.wfile.write(b)

            def do_GET(self):
                self._json({"status": "ok"})

            def do_POST(self):
                n = int(self.headers.get("Content-Length") or 0)
                body = json.loads(self.rfile.read(n) or b"{}")
                if self.path == "/offer":
                    return self._json({"sdp": "v=0\r\n", "type": "answer", "sessionid": 9001})
                if self.path == "/human":
                    text = body.get("text", "")
                    dur = min(6.0, max(1.0, len(text) * 0.12))
                    with outer.lock:
                        outer.spans.append((text, time.time(), dur))
                        outer.until = time.time() + dur
                    return self._json({"code": 0, "msg": "ok"})
                if self.path == "/is_speaking":
                    return self._json({"code": 0, "data": time.time() < outer.until})
                if self.path == "/interrupt_talk":
                    with outer.lock:
                        outer.interrupts += 1
                        outer.until = 0
                    return self._json({"code": 0, "msg": "ok"})
                return self._json({"code": 0})

        self.httpd = ThreadingHTTPServer(("127.0.0.1", 0), H)
        self.port = self.httpd.server_address[1]
        threading.Thread(target=self.httpd.serve_forever, daemon=True).start()


def main():
    engine = Engine()
    tmp = tempfile.mkdtemp(prefix="ailive-multi-")
    env = dict(os.environ)
    env.update({
        "CTL_DB": str(Path(tmp) / "t.db"),
        "CTL_DATA": tmp,
        "CTL_ENGINE": f"http://127.0.0.1:{engine.port}",
        "CTL_PORT": str(PORT),
        "CTL_ROOM": "rehearsal",
        "CTL_MODE": "rehearsal",
        "CTL_CARD_MODE": "mock",
        "CTL_TOKEN": "test-operator",
        "CTL_CONTINUOUS_SCRIPTS": "1",
        "PYTHONPATH": str(ROOT),
        "PYTHONIOENCODING": "utf-8",
    })
    proc = subprocess.Popen([PY, "-m", "ctl.main", "--port", str(PORT)], cwd=str(ROOT),
                            env=env, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    ok = True
    try:
        wait_for(lambda: call("GET", BASE + "/health")[0] == 200, timeout=30)
        call("POST", BASE + "/v1/stage/session", {"sessionid": "9001"})
        call("POST", BASE + "/v1/catalog/rooms/set-card", {"sku": "A09", "kind": "mock"})
        call("POST", BASE + "/v1/playout/actions", {"action": "loop_on"})
        time.sleep(2.0)   # 让讲解跑起来，制造“正在播”的现场

        # 四个观众在 0.4 秒内连续提问
        utts = []
        for i, q in enumerate(QUESTIONS):
            code, res = call("POST", BASE + "/v1/events/comments",
                             {"source": "wxlive", "room_id": "rehearsal", "text": q,
                              "event_id": f"multi-{i}"})
            utts.append((q, res))
            print(f"[提问{i}] {q} → state={res.get('state')} "
                  f"utt={str(res.get('utterance_id'))[:8]} break_in={res.get('break_in')}")
            time.sleep(0.1)

        for q, res in utts:
            if res.get("state") != "answered":
                ok = False
                print(f"  ✗ {q} 未被回答：{res}")

        # 等队列排空
        def drained():
            st = call("GET", BASE + "/v1/state")[1]
            h = call("GET", BASE + "/health")[1]
            return not st.get("queue") and not h.get("engine_speaking")
        wait_for(drained, timeout=60)

        # 权威判据：每条 utterance 的最终状态。played=真的播了，canceled=被丢。
        rows = {(u.get("id")): u for u in call("GET", BASE + "/v1/utterances")[1]["utterances"]}
        print("\n[每条提问的最终状态]")
        for q, res in utts:
            uid = res.get("utterance_id")
            row = rows.get(uid) or {}
            print(f"  {q}  →  state={row.get('state')}  reason={row.get('reason') or '—'}")
            if row.get("state") != "played":
                ok = False
                print(f"    ✗ 这条回答没有播出去（{row.get('state')} / {row.get('reason')}）")

        # 校验播出顺序：回答带「（测试数据）」前缀，讲解是【测试讲解】
        said = [t for t, _, _ in engine.spans]
        ans = [t for t in said if t.startswith("（测试数据）")]
        print(f"\n[实际播出顺序] 共 {len(said)} 句，其中回答 {len(ans)} 句：")
        for i, t in enumerate(ans):
            print(f"  {i + 1}. {t}")

        if len(ans) != len(QUESTIONS):
            ok = False
            print(f"  ✗ 期望 {len(QUESTIONS)} 条回答，实际 {len(ans)} 条——有问题被吞了")
        else:
            for i, key in enumerate(EXPECT):
                if key not in ans[i]:
                    ok = False
                    print(f"  ✗ 第 {i + 1} 条回答内容不对：期望含「{key}」，实际「{ans[i]}」")
            if ok:
                print("  ✓ 四条回答按提问顺序逐条播出，一条不丢、不乱序")

        # 播完之后应该回到讲解循环
        def loop_back():
            st = call("GET", BASE + "/v1/state")[1]
            return st.get("playout", {}).get("loop") is True
        try:
            wait_for(loop_back, timeout=30)
            print("[收尾] ✓ 答完已回到讲解循环")
        except AssertionError:
            ok = False
            print("[收尾] ✗ 答完没有回到讲解循环")

        print(f"[打断统计] interrupt 调用 {engine.interrupts} 次（软插播应为 0）")
        if engine.interrupts != 0:
            ok = False
        return 0 if ok else 1
    finally:
        proc.terminate()
        try:
            proc.wait(timeout=5)
        except subprocess.TimeoutExpired:
            proc.kill()
        engine.httpd.shutdown()


if __name__ == "__main__":
    sys.exit(main())
