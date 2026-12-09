"""手工验收脚本（不在 unittest 自动发现里）：跑一次「软插播」真链路。

真实链路：控制器进程 + 假引擎，模拟视频号弹幕提问，验证
  1) 讲解句正在说时，提问**不切断**它（引擎零次 interrupt）；
  2) 回答必须等这一句自然说完才开口；
  3) 回答播完后讲解循环自动恢复。

用法：python tests/e2e_soft_break.py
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
PORT = 18040
BASE = f"http://127.0.0.1:{PORT}"

# 讲解句故意设长：约 3.6 秒，足够让我们在它说话期间插入提问。
SCRIPT_TEXT = "这款车的整车重量是七点六公斤，电池是七十四瓦时，日常通勤完全够用"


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


def wait_for(fn, timeout=20, interval=0.1):
    end = time.time() + timeout
    last = None
    while time.time() < end:
        last = fn()
        if last:
            return last
        time.sleep(interval)
    raise AssertionError(f"等待超时，最后结果：{last}")


class Engine:
    """假引擎：每句占 min(6, max(1.2, 0.12*字数)) 秒；记录打断次数与每句起止。"""

    def __init__(self):
        self.lock = threading.Lock()
        self.spans = []          # [(text, start, duration)]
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
                    dur = min(6.0, max(1.2, len(text) * 0.12))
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
    tmp = tempfile.mkdtemp(prefix="ailive-e2e-")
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
        "CTL_CONTINUOUS_SCRIPTS": "0",   # 逐段模式：软插播等的是这一段
        "PYTHONPATH": str(ROOT),
        "PYTHONIOENCODING": "utf-8",
    })
    proc = subprocess.Popen([PY, "-m", "ctl.main", "--port", str(PORT)], cwd=str(ROOT),
                            env=env, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    ok = True
    try:
        wait_for(lambda: call("GET", BASE + "/health")[0] == 200, timeout=30)
        code, st = call("POST", BASE + "/v1/stage/session", {"sessionid": "9001"})
        assert code == 200, st
        call("POST", BASE + "/v1/catalog/rooms/set-card", {"sku": "A09", "kind": "mock"})
        call("POST", BASE + "/v1/catalog/scripts", {"sku": "A09", "texts": [SCRIPT_TEXT]})
        call("POST", BASE + "/v1/playout/actions", {"action": "loop_on"})

        # 等讲解句真的开始说
        wait_for(lambda: [s for s in engine.spans if SCRIPT_TEXT in s[0]], timeout=20)
        script_span = [s for s in engine.spans if SCRIPT_TEXT in s[0]][0]
        script_start = script_span[1]
        script_end = script_start + script_span[2]
        print(f"[1] 讲解句开始说话，预计 {script_span[2]:.1f} 秒后结束（{script_start:.2f} → {script_end:.2f}）")

        # 讲解还没说完就提问（视频号来源 → 走软插播）
        time.sleep(max(0.0, script_end - time.time() - 1.2))
        code, res = call("POST", BASE + "/v1/events/comments",
                         {"source": "wxlive", "room_id": "rehearsal", "text": "A09 多重？"})
        asked_at = time.time()
        print(f"[2] 提问已提交：state={res.get('state')} break_in={res.get('break_in')} "
              f"（此刻距讲解句结束还有 {script_end - asked_at:.2f} 秒）")
        assert res.get("state") == "answered", res
        assert res.get("break_in") == "soft", f"应走软插播，实际 {res.get('break_in')}"

        # 等回答真的说出口
        answer_span = wait_for(
            lambda: next((s for s in engine.spans if "7.6" in s[0] and s is not script_span), None),
            timeout=25)
        print(f"[3] 回答开始说话：{answer_span[1]:.2f}（讲解句结束于 {script_end:.2f}）")

        if answer_span[1] < script_end - 0.15:
            ok = False
            print("  ✗ 回答在讲解句结束前就开口了——软插播没生效")
        else:
            print(f"  ✓ 回答等到讲解句播完才开口（晚 {answer_span[1] - script_end:+.2f} 秒）")

        if engine.interrupts != 0:
            ok = False
            print(f"  ✗ 引擎被打断 {engine.interrupts} 次——软插播不应切断话术")
        else:
            print("  ✓ 零次打断，讲解话术完整播完")

        # 答完应恢复循环
        def loop_resumed():
            st = call("GET", BASE + "/v1/state")[1]
            return st.get("playout", {}).get("loop") is True or st.get("loop") is True
        try:
            wait_for(loop_resumed, timeout=25)
            print("[4] ✓ 回答播完后讲解循环已自动恢复")
        except AssertionError:
            ok = False
            print("[4] ✗ 回答播完后循环没有恢复")

        st = call("GET", BASE + "/v1/state")[1]
        print(f"[5] 收尾状态：queue={len(st.get('queue') or [])} "
              f"loop={st.get('playout', {}).get('loop')}")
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
