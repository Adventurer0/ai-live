"""端到端：真实 LLM 回答 + 软插播不打断 + 答完续播。

用法：python tests/e2e_llm.py
前置：库里 llm.enabled=true，mode=auto/primary。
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
PORT = 18042
BASE = f"http://127.0.0.1:{PORT}"
PW = "test-operator"

QUESTIONS = ["A09 多重？", "A09 电池多少瓦时", "A09 充电要多久", "A09 能上地铁吗"]


def call(method, url, body=None, timeout=60):
    data = None if body is None else json.dumps(body).encode()
    headers = {"X-Operator": PW}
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


def wait_for(fn, timeout=90, interval=0.2):
    end = time.time() + timeout
    last = None
    while time.time() < end:
        last = fn()
        if last:
            return last
        time.sleep(interval)
    raise AssertionError(f"等待超时，最后：{last}")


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
                    return self._json({"sdp": "v0\r\n", "type": "answer", "sessionid": 9002})
                if self.path == "/human":
                    text = body.get("text", "")
                    dur = min(8.0, max(1.0, len(text) * 0.14))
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
    tmp = tempfile.mkdtemp(prefix="ailive-llm-")
    # 复用正式库的 LLM 配置（api_key 在库里），但用独立 DB 跑，避免污染
    env = dict(os.environ)
    env.update({
        "CTL_DB": str(Path(tmp) / "t.db"),
        "CTL_DATA": tmp,
        "CTL_ENGINE": f"http://127.0.0.1:{engine.port}",
        "CTL_PORT": str(PORT),
        "CTL_ROOM": "rehearsal",
        "CTL_MODE": "rehearsal",
        "CTL_CARD_MODE": "mock",
        "CTL_OPERATOR_PASSWORD": PW,
        "CTL_CONTINUOUS_SCRIPTS": "0",
        "PYTHONPATH": str(ROOT),
        "PYTHONIOENCODING": "utf-8",
    })
    proc = subprocess.Popen([PY, "-m", "ctl.main", "--port", str(PORT)], cwd=str(ROOT),
                            env=env, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    ok = True
    try:
        wait_for(lambda: call("GET", BASE + "/health")[0] in (200, 401), timeout=30)
        # 新库没有 LLM 配置，从正式库复制一份
        sys.path.insert(0, str(ROOT))
        from ctl import store as main_store
        lcfg = main_store.config().get("llm") or {}
        code, _ = call("POST", BASE + "/v1/models/llm/save", {
            "enabled": True, "mode": "auto",
            "base_url": lcfg.get("base_url"), "model": lcfg.get("model"),
            "api_key": lcfg.get("api_key"), "temperature": lcfg.get("temperature", 0.4),
        })
        print(f"[配置] LLM 写入 → HTTP {code}  model={lcfg.get('model')}")
        call("POST", BASE + "/v1/stage/session", {"sessionid": "9002"})
        call("POST", BASE + "/v1/catalog/rooms/set-card", {"sku": "A09", "kind": "mock"})
        call("POST", BASE + "/v1/playout/actions", {"action": "loop_on"})
        time.sleep(2.5)

        print(f"\n[提问] 逐条问 {len(QUESTIONS)} 个问题（每条之间等它答完）")
        results = []
        for i, q in enumerate(QUESTIONS):
            t0 = time.time()
            code, res = call("POST", BASE + "/v1/events/comments",
                             {"source": "wxlive", "room_id": "rehearsal", "text": q,
                              "event_id": f"llm-{i}"})
            dt = round(time.time() - t0, 2)
            results.append((q, res))
            print(f"  {q}")
            print(f"    → state={res.get('state')} break_in={res.get('break_in')} "
                  f"evidence={res.get('evidence')}  ({dt}s)")
            print(f"    → 回答：{res.get('answer')}")
            if res.get("llm_error"):
                print(f"    → LLM 错误：{res.get('llm_error')}")
                ok = False
            # 等这条播完再问下一个
            try:
                wait_for(lambda: not call("GET", BASE + "/health")[1].get("engine_speaking"),
                         timeout=60)
            except AssertionError:
                pass
            time.sleep(0.5)

        # 等所有回答真正播完，再看统计
        def all_done():
            st = call("GET", BASE + "/v1/state")[1]
            h = call("GET", BASE + "/health")[1]
            return not st.get("queue") and not h.get("engine_speaking")
        try:
            wait_for(all_done, timeout=120)
        except AssertionError:
            print("  ! 等待播完超时")
        time.sleep(1.0)

        # 校验
        print("\n[校验]")
        llm_used = [r for _, r in results if str(r.get("evidence", "")).startswith("llm:")]
        print(f"  大模型实际参与回答：{len(llm_used)}/{len(results)} 条")
        for q, r in results:
            ev = str(r.get("evidence") or "")
            tag = "大模型" if ev.startswith("llm:") else "规则"
            print(f"    {q:16s} → {tag}（{ev}）")
        if not llm_used:
            ok = False
            print("  ✗ 没有任何一条走大模型")

        rows = {u.get("id"): u for u in call("GET", BASE + "/v1/utterances")[1]["utterances"]}
        played = [r for _, r in results
                  if (rows.get(r.get("utterance_id")) or {}).get("state") == "played"]
        print(f"  回答真正播出：{len(played)}/{len(results)} 条")
        if len(played) != len(results):
            ok = False
            for q, r in results:
                st = (rows.get(r.get("utterance_id")) or {}).get("state")
                if st != "played":
                    print(f"    ✗ {q} → {st}")

        said = [t for t, _, _ in engine.spans]
        answers = [t for t in said if not t.startswith("【")]
        print(f"  实际播出 {len(said)} 句，其中回答 {len(answers)} 句：")
        for i, t in enumerate(answers):
            print(f"    {i+1}. {t}")

        if engine.interrupts != 0:
            ok = False
            print(f"  ✗ 发生了 {engine.interrupts} 次打断（应为 0）")
        else:
            print("  ✓ 全程零打断，讲解话术完整")

        st = call("GET", BASE + "/v1/state")[1]
        if st.get("playout", {}).get("loop") is not True:
            ok = False
            print(f"  ✗ 答完没有恢复循环（loop={st.get('playout', {}).get('loop')}）")
        else:
            print("  ✓ 答完已恢复讲解循环")

        print("\n" + ("=" * 50))
        print("结果：" + ("全部通过 ✓" if ok else "存在失败项 ✗"))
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
