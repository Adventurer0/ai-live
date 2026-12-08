import json, time, urllib.request, sys

BASE = "http://127.0.0.1:8030"


def call(method, path, body=None):
    data = None if body is None else json.dumps(body).encode()
    req = urllib.request.Request(BASE + path, data=data, method=method,
                                 headers={"Content-Type": "application/json"} if data else {})
    with urllib.request.urlopen(req, timeout=10) as r:
        return r.status, json.loads(r.read().decode() or "{}")


def utt(uid):
    rows = call("GET", "/v1/utterances")[1]["utterances"]
    return next((u for u in rows if u["id"] == uid), None)


def wait(uid, states, timeout=20):
    end = time.time() + timeout
    while time.time() < end:
        u = utt(uid)
        if u and u["state"] in states:
            return u
        time.sleep(0.3)
    raise SystemExit(f"timeout {uid} {states} last={u}")


print("state0:", {k: call("GET", "/v1/state")[1]["card"][k] for k in ("sku", "card_epoch")})
call("POST", "/v1/playout/actions", {"action": "pause"})
c = call("POST", "/v1/events/comments", {"source": "manual", "room_id": "rehearsal",
                                         "text": "这个多重？", "event_id": "e2e-2"})[1]
print("queued:", c["answer"], c["utterance_id"][:8])
code, sw = call("POST", "/v1/catalog/switches", {"room_id": "rehearsal", "to_sku": "A11",
                                                 "expected_card_epoch": 1})
print("switch:", code, sw.get("state"))
code, conf = call("POST", f"/v1/catalog/switches/{sw['id']}/confirmations", {"kind": "mock"})
print("confirm:", code, conf.get("state"), conf.get("platform_state"))
call("POST", "/v1/playout/actions", {"action": "resume"})
u = wait(c["utterance_id"], {"canceled", "played", "failed"})
print("stale answer:", u["state"], u["reason"])

card = call("GET", "/v1/state")[1]["card"]
print("card now:", card["sku"], "epoch", card["card_epoch"], card["platform_state"])
c2 = call("POST", "/v1/events/comments", {"source": "manual", "room_id": "rehearsal",
                                          "text": "这个多重？", "event_id": "e2e-3"})[1]
print("answer2:", c2["answer"])
u2 = wait(c2["utterance_id"], {"played", "unknown", "failed"})
print("played2:", u2["state"], u2["spoke_at"], u2["ended_at"])

print("loop on:", call("POST", "/v1/playout/actions", {"action": "loop_on"})[1])
time.sleep(18)
queue = call("GET", "/v1/state")[1]["queue"]
recent = call("GET", "/v1/utterances")[1]["utterances"][:4]
print("queue:", [(q["kind"], q["sku"], q["state"]) for q in queue])
print("recent:", [(r["kind"], r["sku"], r["state"]) for r in recent])
print("loop off:", call("POST", "/v1/playout/actions", {"action": "loop_off"})[1])
print("estop:", call("POST", "/v1/playout/actions", {"action": "estop"})[1])
print("resume:", call("POST", "/v1/playout/actions", {"action": "resume"})[1])
code, data = call("GET", "/v1/audit")
print("audit tail:", [a["action"] for a in data["audit"][:8]])