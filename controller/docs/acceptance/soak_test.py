"""连续运行压测：模拟弹幕、切卡、急停/恢复，采样控制器与引擎状态。

用法：
  python soak_test.py --minutes 45 --base http://127.0.0.1:8030 \
      --password-file D:/DigiLive/controller/data/operator-password.txt \
      --out soak-result.json

只使用标准库；失败不终止，全部记录进结果，便于事后判断。
"""
import argparse
import http.cookiejar
import json
import statistics
import time
import urllib.error
import urllib.request
import uuid
from datetime import datetime, timedelta, timezone

CST = timezone(timedelta(hours=8))

COMMENTS = [
    "这个电池能拆下来吗？",
    "A09 有多重？",
    "A11 续航多久？",
    "你们老板电话多少？",
    "今天天气怎么样？",
    "这个能带上飞机吗？",
    "A09 和 A11 哪个重？",
    "多少钱？",
    "这个电池是多大容量？",
    "A11 能装多少东西？",
]


class Client:
    def __init__(self, base, password):
        self.base = base.rstrip("/")
        self.jar = http.cookiejar.CookieJar()
        self.opener = urllib.request.build_opener(urllib.request.HTTPCookieProcessor(self.jar))
        code, body = self.post("/v1/login", {"password": password})
        if code != 200:
            raise SystemExit(f"登录失败 {code}: {body}")
        self.logged_in_at = now()

    def request(self, method, path, body=None, headers=None, timeout=10):
        data = None if body is None else json.dumps(body).encode()
        h = dict(headers or {})
        if data:
            h["Content-Type"] = "application/json"
        req = urllib.request.Request(self.base + path, data=data, method=method, headers=h)
        try:
            with self.opener.open(req, timeout=timeout) as r:
                raw = r.read().decode() or "{}"
                try:
                    return r.status, json.loads(raw)
                except ValueError:
                    return r.status, {"raw": raw[:300]}
        except urllib.error.HTTPError as e:
            raw = e.read().decode() or "{}"
            try:
                return e.code, json.loads(raw)
            except ValueError:
                return e.code, {"raw": raw[:300]}
        except Exception as e:  # 网络中断等
            return 0, {"error": f"{type(e).__name__}: {e}"}

    def get(self, path):
        return self.request("GET", path)

    def post(self, path, body=None, headers=None):
        return self.request("POST", path, body, headers)


def now():
    return datetime.now(CST).isoformat(timespec="seconds")


def state(c):
    code, st = c.get("/v1/state")
    return st if code == 200 else {}


def utterances(c):
    code, out = c.get("/v1/utterances")
    return out.get("utterances", []) if code == 200 else []


def engine_speaking(c):
    st = state(c)
    # 控制器没有代理 is_speaking，这里通过引擎直连（本机回环）判断
    try:
        with urllib.request.urlopen("http://127.0.0.1:8010/is_speaking", timeout=4) as r:
            return json.loads(r.read().decode()).get("data")
    except Exception:
        return None


def wait_until(fn, timeout, interval=1.0):
    end = time.time() + timeout
    while time.time() < end:
        v = fn()
        if v:
            return v
        time.sleep(interval)
    return None


def switch_once(c, to_sku, log):
    code, st = c.get("/v1/state")
    if code != 200:
        return {"ok": False, "stage": "state", "code": code}
    epoch = st["card"]["card_epoch"]
    payload = {"room_id": st["room"]["room_id"] if isinstance(st.get("room"), dict) else st.get("room", "rehearsal"),
               "to_sku": to_sku, "expected_card_epoch": epoch,
               "request_id": str(uuid.uuid4()), "deadline_seconds": 60}
    code, sw = c.post("/v1/catalog/switches", payload)
    if code != 202:
        return {"ok": False, "stage": "create", "code": code, "body": sw}
    sid = sw["id"]
    # 等旧句被取消、门禁进入切卡态
    time.sleep(1.5)
    code, conf = c.post(f"/v1/catalog/switches/{sid}/confirmations", {
        "kind": "mock", "observed_card_id": f"mock-{to_sku}",
        "room_id": payload["room_id"], "expected_card_epoch": epoch,
        "evidence": "soak"})
    if code != 200:
        # 可能卡代际被别的动作推进，尝试用当前代际重试一次
        st2 = state(c)
        epoch2 = st2.get("card", {}).get("card_epoch")
        if epoch2 is not None and epoch2 != epoch:
            code, conf = c.post(f"/v1/catalog/switches/{sid}/confirmations", {
                "kind": "mock", "observed_card_id": f"mock-{to_sku}",
                "room_id": payload["room_id"], "expected_card_epoch": epoch2,
                "evidence": "soak-retry"})
    ok = code == 200
    log.append({"at": now(), "kind": "switch", "to": to_sku, "ok": ok,
                "code": code, "epoch": epoch, "switch_id": sid,
                "body": conf if not ok else {"state": conf.get("state")},
                "room_state": conf.get("room_card_state") if isinstance(conf, dict) else None})
    return {"ok": ok, "epoch": epoch}


def estop_cycle(c, log):
    code, body = c.post("/v1/playout/actions", {"action": "estop"})
    log.append({"at": now(), "kind": "estop", "ok": code == 200, "code": code, "body": body})
    time.sleep(2)
    st = state(c)
    code2, cmt = c.post("/v1/events/comments", {
        "room_id": st.get("room", {}).get("room_id", "rehearsal") if isinstance(st.get("room"), dict) else "rehearsal",
        "text": "急停期间这条不该播", "event_id": str(uuid.uuid4()),
        "occurred_at": now(), "source": "manual"})
    log.append({"at": now(), "kind": "estop_comment", "code": code2,
                "state": cmt.get("state"), "reason": cmt.get("reason")})
    code3, body3 = c.post("/v1/playout/actions", {"action": "resume"})
    log.append({"at": now(), "kind": "resume", "ok": code3 == 200, "code": code3, "body": body3})
    time.sleep(2)
    st = state(c)
    return {"estop_ok": code == 200, "silent_during_hold": cmt.get("state") == "silent",
            "resume_ok": code3 == 200, "estop_after": st.get("run", {}).get("estop"),
            "hold_after": st.get("run", {}).get("safe_hold")}


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--base", default="http://127.0.0.1:8030")
    ap.add_argument("--password-file", default="D:/DigiLive/controller/data/operator-password.txt")
    ap.add_argument("--minutes", type=float, default=45)
    ap.add_argument("--interval", type=float, default=40)
    ap.add_argument("--out", default="soak-result.json")
    args = ap.parse_args()

    password = open(args.password_file, encoding="utf-8").read().strip()
    c = Client(args.base, password)
    started = time.time()
    deadline = started + args.minutes * 60
    log, samples, errors, latencies = [], [], [], []
    switches = 0
    comments = 0
    estop_done = fail_done = False
    session_ids = set()
    peak_queue = 0
    hold_seen = False

    st0 = state(c)
    log.append({"at": now(), "kind": "start", "stage": st0.get("stage"), "card": st0.get("card"),
                "minutes": args.minutes, "interval": args.interval})

    while time.time() < deadline:
        loop_start = time.time()
        st = state(c)
        if not st:
            errors.append({"at": now(), "kind": "state", "detail": "无法读取 /v1/state"})
            time.sleep(5)
            continue
        sid = st.get("stage", {}).get("sessionid")
        if sid:
            session_ids.add(sid)
        queue = [u for u in utterances(c) if u.get("state") in ("queued", "dispatching")]
        peak_queue = max(peak_queue, len(queue))
        samples.append({"at": now(), "sessionid": sid, "stage": st.get("stage", {}).get("state"),
                        "queue": len(queue), "estop": st.get("run", {}).get("estop"),
                        "hold": st.get("run", {}).get("safe_hold"),
                        "current": (st.get("playout") or {}).get("current")})

        room = st.get("room") if isinstance(st.get("room"), str) else (st.get("room") or {}).get("room_id", "rehearsal")
        text = COMMENTS[comments % len(COMMENTS)]
        t0 = time.time()
        code, resp = c.post("/v1/events/comments", {
            "room_id": room, "text": text, "event_id": str(uuid.uuid4()),
            "occurred_at": now(), "source": "manual"})
        dt = (time.time() - t0) * 1000
        latencies.append(dt)
        comments += 1
        if code not in (200, 202):
            errors.append({"at": now(), "kind": "comment", "code": code, "body": resp, "text": text})
        log.append({"at": now(), "kind": "comment", "code": code, "state": resp.get("state"),
                    "reason": resp.get("reason"), "ms": round(dt, 1), "text": text})

        elapsed = time.time() - started
        # 6 分钟后做一次急停/恢复；13 分钟后做一次 fail + reconcile
        if not estop_done and elapsed > 360:
            r = estop_cycle(c, log)
            estop_done = True
            if not (r["estop_ok"] and r["silent_during_hold"] and r["resume_ok"]):
                errors.append({"at": now(), "kind": "estop_cycle", "detail": r})
        if not fail_done and elapsed > 780:
            st = state(c)
            epoch = st.get("card", {}).get("card_epoch")
            sku = st.get("card", {}).get("sku")
            to = "A09" if sku == "A11" else "A11"
            code, sw = c.post("/v1/catalog/switches", {
                "room_id": room, "to_sku": to, "expected_card_epoch": epoch,
                "request_id": str(uuid.uuid4()), "deadline_seconds": 30})
            if code == 202:
                sid2 = sw["id"]
                time.sleep(1)
                code2, body2 = c.post(f"/v1/catalog/switches/{sid2}/fail", {"reason": "soak_fail"})
                time.sleep(1)
                st2 = state(c)
                code3, body3 = c.post(f"/v1/catalog/switches/{sid2}/reconcile", {
                    "observed_card_id": f"mock-{sku}", "room_id": room,
                    "expected_card_epoch": st2.get("card", {}).get("card_epoch"),
                    "kind": "mock", "evidence": "soak-reconcile"})
                fail_done = True
                log.append({"at": now(), "kind": "fail_reconcile", "create": code,
                            "fail": code2, "reconcile": code3,
                            "card_state": st2.get("card", {}).get("platform_state"),
                            "body": body3 if code3 != 200 else {"state": body3.get("state")}})
                if code3 != 200:
                    errors.append({"at": now(), "kind": "fail_reconcile", "code": code3, "body": body3})
            else:
                errors.append({"at": now(), "kind": "fail_create", "code": code, "body": sw})
                fail_done = True

        # 每 3 条评论切一次卡（避开急停窗口）
        if comments % 3 == 0 and (not estop_done or elapsed > 420):
            st = state(c)
            sku = st.get("card", {}).get("sku")
            to = "A11" if sku == "A09" else "A09"
            r = switch_once(c, to, log)
            switches += 1
            if not r["ok"]:
                errors.append({"at": now(), "kind": "switch", "detail": r})

        st = state(c)
        if st.get("run", {}).get("safe_hold") or st.get("run", {}).get("estop"):
            hold_seen = True
            # 异常保持：记录后恢复，避免压测卡死
            errors.append({"at": now(), "kind": "unexpected_hold",
                           "run": st.get("run"), "playout": st.get("playout")})
            c.post("/v1/playout/actions", {"action": "resume"})

        # 控制节奏：保证每轮 interval 秒
        sleep = args.interval - (time.time() - loop_start)
        if sleep > 0:
            time.sleep(sleep)

    st_end = state(c)
    result = {
        "started": datetime.fromtimestamp(started, CST).isoformat(timespec="seconds"),
        "ended": now(),
        "minutes": round((time.time() - started) / 60, 1),
        "comments": comments,
        "switch_cycles": switches,
        "comment_ok": sum(1 for x in log if x["kind"] == "comment" and x["code"] in (200, 202)),
        "silent": sum(1 for x in log if x["kind"] == "comment" and x.get("state") == "silent"),
        "duplicate": sum(1 for x in log if x["kind"] == "comment" and x.get("state") == "duplicate"),
        "expired": sum(1 for x in log if x["kind"] == "comment" and x.get("state") == "expired"),
        "latency_ms": {"p50": round(statistics.median(latencies), 1) if latencies else None,
                       "p95": round(sorted(latencies)[max(0, int(len(latencies) * 0.95) - 1)], 1) if latencies else None,
                       "max": round(max(latencies), 1) if latencies else None},
        "peak_queue": peak_queue,
        "session_ids": sorted(session_ids),
        "session_changes": len(session_ids) - 1,
        "unexpected_hold_seen": hold_seen,
        "errors": errors,
        "final_state": {"stage": st_end.get("stage"), "card": st_end.get("card"),
                        "run": st_end.get("run"), "playout": st_end.get("playout")},
        "log": log,
        "samples": samples,
    }
    with open(args.out, "w", encoding="utf-8") as f:
        json.dump(result, f, ensure_ascii=False, indent=1)
    print(json.dumps({k: result[k] for k in ("minutes", "comments", "comment_ok", "silent",
                                             "latency_ms", "peak_queue", "session_changes",
                                             "errors", "final_state")}, ensure_ascii=False, indent=1))


if __name__ == "__main__":
    main()