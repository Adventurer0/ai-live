"""持久化层：SQLite + 单写锁。所有状态变更都经过这里，便于审计和测试。"""
import json
import os
import re
import secrets
import sqlite3
import threading
import uuid
from datetime import datetime, timezone, timedelta
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
DATA = Path(os.environ.get("CTL_DATA", ROOT / "data"))
DB_PATH = Path(os.environ.get("CTL_DB", DATA / "controller.db"))
CATALOG_SEED = Path(os.environ.get("CTL_CATALOG", ROOT / "state" / "catalog.json"))

LOCK = threading.RLock()
LOCAL_TZ = timezone(timedelta(hours=8))


def now():
    return datetime.now(LOCAL_TZ)


def iso(dt=None):
    return (dt or now()).isoformat(timespec="seconds")


def today():
    return now().date().isoformat()


def connect():
    DB_PATH.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(DB_PATH, timeout=10, isolation_level=None)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA journal_mode=WAL")
    conn.execute("PRAGMA foreign_keys=ON")
    conn.execute("PRAGMA busy_timeout=8000")
    return conn


def q(sql, args=()):
    with connect() as conn:
        cur = conn.execute(sql, args)
        return cur.fetchall()


def q1(sql, args=()):
    rows = q(sql, args)
    return rows[0] if rows else None


def tx(fn):
    """在写事务里执行 fn(conn)；异常回滚。"""
    with LOCK:
        conn = connect()
        try:
            conn.execute("BEGIN IMMEDIATE")
            value = fn(conn)
            conn.execute("COMMIT")
            return value
        except Exception:
            conn.execute("ROLLBACK")
            raise
        finally:
            conn.close()


SCHEMA = """
CREATE TABLE IF NOT EXISTS meta(key TEXT PRIMARY KEY, value TEXT);
CREATE TABLE IF NOT EXISTS product(
    sku TEXT PRIMARY KEY, name TEXT NOT NULL, aliases TEXT NOT NULL DEFAULT '[]',
    status TEXT NOT NULL DEFAULT 'draft', updated_at TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS fact(
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    sku TEXT NOT NULL, field TEXT NOT NULL, value TEXT NOT NULL, unit TEXT DEFAULT '',
    condition TEXT DEFAULT '', source_id TEXT DEFAULT '', source_quote TEXT DEFAULT '',
    speakable INTEGER NOT NULL DEFAULT 1, valid_from TEXT DEFAULT '',
    valid_to TEXT DEFAULT '', status TEXT NOT NULL DEFAULT 'approved',
    verified_by TEXT DEFAULT '', verified_at TEXT DEFAULT '',
    is_test INTEGER NOT NULL DEFAULT 0,
    UNIQUE(sku, field));
CREATE TABLE IF NOT EXISTS room_card(
    room_id TEXT PRIMARY KEY, sku TEXT, card_id TEXT, card_epoch INTEGER NOT NULL DEFAULT 0,
    platform_state TEXT NOT NULL DEFAULT 'unknown', confirmation_kind TEXT DEFAULT '',
    confirmed_at TEXT DEFAULT '', updated_at TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS switch(
    id TEXT PRIMARY KEY, room_id TEXT NOT NULL, from_sku TEXT, to_sku TEXT NOT NULL,
    state TEXT NOT NULL, desired_sku TEXT NOT NULL, confirmed_sku TEXT,
    platform_state TEXT NOT NULL DEFAULT 'unknown', confirmation_kind TEXT DEFAULT '',
    deadline_at TEXT, evidence TEXT DEFAULT '', request_id TEXT DEFAULT '',
    created_at TEXT NOT NULL, updated_at TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS inbox(
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    source TEXT NOT NULL, room_id TEXT NOT NULL, event_id TEXT NOT NULL,
    text TEXT NOT NULL, occurred_at TEXT DEFAULT '', received_at TEXT NOT NULL,
    state TEXT NOT NULL, reason TEXT DEFAULT '', sku TEXT, field TEXT,
    utterance_id TEXT, UNIQUE(source, room_id, event_id));
CREATE TABLE IF NOT EXISTS utterance(
    id TEXT PRIMARY KEY, kind TEXT NOT NULL, text TEXT NOT NULL, sku TEXT,
    card_epoch INTEGER, catalog_version INTEGER, priority INTEGER NOT NULL DEFAULT 5,
    state TEXT NOT NULL, reason TEXT DEFAULT '', created_at TEXT NOT NULL,
    expires_at TEXT, dispatched_at TEXT, spoke_at TEXT, ended_at TEXT,
    sessionid TEXT, evidence TEXT DEFAULT '[]');
CREATE TABLE IF NOT EXISTS stage(
    id INTEGER PRIMARY KEY CHECK (id = 1),
    sessionid TEXT, session_epoch INTEGER NOT NULL DEFAULT 0,
    state TEXT NOT NULL DEFAULT 'stopped', avatar_id TEXT, voice_id TEXT,
    lease_id TEXT NOT NULL DEFAULT '',
    updated_at TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS stage_ticket(
    id TEXT PRIMARY KEY, room_id TEXT NOT NULL, expires_at TEXT NOT NULL,
    created_at TEXT NOT NULL, revoked INTEGER NOT NULL DEFAULT 0);
CREATE TABLE IF NOT EXISTS fact_history(
    id INTEGER PRIMARY KEY AUTOINCREMENT, sku TEXT NOT NULL, field TEXT NOT NULL,
    value TEXT NOT NULL, unit TEXT DEFAULT '', condition TEXT DEFAULT '',
    source_quote TEXT DEFAULT '', catalog_version INTEGER NOT NULL,
    recorded_at TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS audit(
    id INTEGER PRIMARY KEY AUTOINCREMENT, at TEXT NOT NULL, actor TEXT,
    action TEXT NOT NULL, detail TEXT DEFAULT '');
"""


def audit(action, actor="system", detail=""):
    with LOCK:
        conn = connect()
        try:
            conn.execute("BEGIN IMMEDIATE")
            conn.execute("INSERT INTO audit(at,actor,action,detail) VALUES(?,?,?,?)",
                         (iso(), actor, action, detail))
            conn.execute("COMMIT")
        finally:
            conn.close()


def _seed_catalog(conn):
    seed = json.loads(CATALOG_SEED.read_text(encoding="utf-8"))
    version = int(seed.get("revision", 1))
    for p in seed["products"]:
        conn.execute("INSERT OR REPLACE INTO product(sku,name,aliases,status,updated_at) VALUES(?,?,?,?,?)",
                     (p["sku"], p["name"], json.dumps(p.get("aliases", []), ensure_ascii=False),
                      p.get("status", "draft"), iso()))
    for f in seed["facts"]:
        conn.execute("""INSERT OR REPLACE INTO fact
            (sku,field,value,unit,condition,source_id,source_quote,speakable,valid_from,valid_to,status,verified_by,verified_at,is_test)
            VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
                     (f["sku"], f["field"], str(f["value"]), f.get("unit", ""), f.get("condition", ""),
                      f.get("source_id", ""), f.get("source_quote", ""), 1 if f.get("speakable", True) else 0,
                      f.get("valid_from", ""), f.get("valid_to", ""), f.get("status", "approved"),
                      f.get("verified_by", ""), f.get("verified_at", ""),
                      1 if (f.get("test") or "【测试" in str(f.get("source_quote") or "")) else 0))
    conn.execute("INSERT OR REPLACE INTO meta(key,value) VALUES('catalog_version',?)", (str(version),))
    scripts = seed.get("scripts", [])
    conn.execute("INSERT OR REPLACE INTO meta(key,value) VALUES('scripts',?)",
                 (json.dumps(scripts, ensure_ascii=False),))


def _add_column(conn, table, name, ddl):
    cols = {r["name"] for r in conn.execute(f"PRAGMA table_info({table})")}
    if name not in cols:
        conn.execute(f"ALTER TABLE {table} ADD COLUMN {name} {ddl}")


LEGACY_DB = Path(r"D:\DigiLive\runtime\livestream-v1.0.4\data\livestream.db")


def _seed_legacy_config(conn):
    """首次启动时把旧 LiveStream 后台里保存的 LLM/TTS 地址迁到本控制器 UI。"""
    if conn.execute("SELECT 1 FROM meta WHERE key='config'").fetchone():
        return
    cfg = json.loads(json.dumps(DEFAULT_CONFIG))
    if not LEGACY_DB.is_file():
        return
    try:
        legacy = sqlite3.connect(f"file:{LEGACY_DB}?mode=ro", uri=True)
        row = legacy.execute("SELECT llm_api_key,llm_base_url,llm_model,tts_base_url,tts_model,tts_voice "
                             "FROM app_settings LIMIT 1").fetchone()
        legacy.close()
    except Exception:
        return
    if row:
        key, base, model, tts_base, tts_model, tts_voice = row
        cfg["llm"].update({"enabled": False, "base_url": base or "", "model": model or "",
                           "api_key": key or "", "mode": "assist"})
        cfg["tts"].update({"enabled": False, "base_url": tts_base or "", "model": tts_model or "",
                           "voice": ("alloy" if (tts_voice or "") in ("", "edgetts") else tts_voice),
                           "api_key": ""})
        conn.execute("INSERT OR REPLACE INTO meta(key,value) VALUES('config',?)",
                     (json.dumps(cfg, ensure_ascii=False),))


def init():
    with LOCK:
        conn = connect()
        try:
            conn.executescript(SCHEMA)
            _add_column(conn, "fact", "is_test", "INTEGER NOT NULL DEFAULT 0")
            _add_column(conn, "stage", "lease_id", "TEXT NOT NULL DEFAULT ''")
            _add_column(conn, "utterance", "session_epoch", "INTEGER")
            _add_column(conn, "utterance", "run_epoch", "INTEGER")
            conn.execute("CREATE UNIQUE INDEX IF NOT EXISTS idx_switch_request "
                         "ON switch(room_id, request_id) WHERE request_id <> ''")
            conn.execute("CREATE INDEX IF NOT EXISTS idx_switch_room ON switch(room_id, created_at)")
            conn.execute("INSERT OR IGNORE INTO stage(id,sessionid,session_epoch,state,voice_id,lease_id,updated_at) "
                         "VALUES(1,NULL,0,'stopped',NULL,'',?)", (iso(),))
            if not conn.execute("SELECT 1 FROM meta WHERE key='catalog_version'").fetchone():
                _seed_catalog(conn)
            conn.execute("INSERT OR IGNORE INTO meta(key,value) VALUES('loop','0')")
            conn.execute("INSERT OR IGNORE INTO meta(key,value) VALUES('run_epoch','0')")
            conn.execute("INSERT OR IGNORE INTO meta(key,value) VALUES('estop','0')")
            conn.execute("INSERT OR IGNORE INTO meta(key,value) VALUES('safe_hold','0')")
            conn.execute("INSERT OR IGNORE INTO meta(key,value) VALUES('hold_reason','')")
            conn.execute("INSERT OR IGNORE INTO meta(key,value) VALUES('script_index','0')")
            _seed_legacy_config(conn)
            # 重启对账：未完成的切品事务一律转“待对账”，对应房间停商品内容直到人工核对。
            pending = conn.execute("SELECT id, room_id FROM switch WHERE state IN ('preparing','awaiting_confirmation')").fetchall()
            for row in pending:
                conn.execute("UPDATE switch SET state='uncertain', evidence='restart-reconciliation', updated_at=? WHERE id=?",
                             (iso(), row["id"]))
                conn.execute("UPDATE room_card SET platform_state='unknown', updated_at=? WHERE room_id=?",
                             (iso(), row["room_id"]))
            if pending:
                conn.execute("INSERT INTO audit(at,actor,action,detail) VALUES(?,?,?,?)",
                             (iso(), "system", "switch.reconcile",
                              f"{len(pending)} 个未决事务转待对账，相关房间暂停商品内容"))
        finally:
            conn.close()
    audit("init", detail=str(DB_PATH))


def products():
    rows = [dict(r) for r in q("SELECT * FROM product ORDER BY sku")]
    for r in rows:
        try:
            aliases = json.loads(r.get("aliases") or "[]")
        except (TypeError, ValueError):
            aliases = []
        r["aliases"] = [str(a) for a in aliases if str(a).strip()]
    return rows


def upsert_product(sku, name, aliases=None, status="draft", actor="operator"):
    """新增/更新商品主档；资料仍须逐条 set_field 发布。"""
    sku = str(sku or "").strip()
    name = str(name or "").strip()
    status = str(status or "draft").strip().lower()
    if not sku or not name:
        raise ValueError("sku 和 name 不能为空")
    if len(name) > 80:
        raise ValueError("name 最长 80 字")
    if status not in ("draft", "active"):
        raise ValueError("status 只能是 draft 或 active")
    aliases = [str(a) for a in (aliases or []) if str(a).strip()]
    def _run(conn):
        conn.execute("""INSERT INTO product(sku,name,aliases,status,updated_at) VALUES(?,?,?,?,?)
            ON CONFLICT(sku) DO UPDATE SET name=excluded.name,aliases=excluded.aliases,
            status=excluded.status,updated_at=excluded.updated_at""",
                     (sku, name, json.dumps(aliases, ensure_ascii=False), status, iso()))
        conn.execute("INSERT INTO audit(at,actor,action,detail) VALUES(?,?,?,?)",
                     (iso(), actor, "product.upsert", f"{sku} {name}"))
    tx(_run)
    return {"sku": sku, "name": name, "aliases": aliases, "status": status}


def run_state():
    rows = {r["key"]: r["value"] for r in q("SELECT key,value FROM meta WHERE key IN "
                                            "('run_epoch','estop','safe_hold','hold_reason')")}
    return {"run_epoch": int(rows.get("run_epoch") or 0),
            "estop": rows.get("estop") == "1",
            "safe_hold": rows.get("safe_hold") == "1",
            "hold_reason": rows.get("hold_reason") or ""}


def set_run_state(estop=None, hold=None, reason="", actor="operator"):
    """停播/保持状态先落库再返回；run_epoch 每次变化都递增，作废在途提交。"""
    def _run(conn):
        cur = {r["key"]: r["value"] for r in conn.execute(
            "SELECT key,value FROM meta WHERE key IN ('run_epoch','estop','safe_hold','hold_reason')")}
        epoch = int(cur.get("run_epoch") or 0) + 1
        e = cur.get("estop") == "1" if estop is None else bool(estop)
        h = cur.get("safe_hold") == "1" if hold is None else bool(hold)
        r = reason if reason else (cur.get("hold_reason") or "")
        for k, v in (("run_epoch", str(epoch)), ("estop", "1" if e else "0"),
                     ("safe_hold", "1" if h else "0"), ("hold_reason", r)):
            conn.execute("INSERT OR REPLACE INTO meta(key,value) VALUES(?,?)", (k, v))
        return {"run_epoch": epoch, "estop": e, "safe_hold": h, "hold_reason": r}
    out = tx(_run)
    audit("run.state", actor, f"estop={out['estop']} hold={out['safe_hold']} reason={out['hold_reason']}")
    return out


def catalog_version():
    row = q1("SELECT value FROM meta WHERE key='catalog_version'")
    return int(row["value"]) if row else 0


DEFAULT_CONFIG = {
    "avatar_id": "wav2lip256_avatar1",
    "voice_id": "zh-CN-XiaoxiaoNeural",
    "llm": {
        "enabled": False,
        "base_url": "",
        "api_key": "",
        "model": "",
        "mode": "assist",
        "temperature": 0.4,
        "system_prompt": "",
    },
    "tts": {
        "enabled": False,
        "base_url": "",
        "api_key": "",
        "model": "",
        "voice": "",
        "format": "wav",
    },
    "danmaku": {
        "enabled": False,
        "host": "127.0.0.1",
        "port": 8040,
        "room": "rehearsal",
    },
    "screen": {
        "enabled": False,
        "region": [0, 0, 0, 0],
        "interval": 3.0,
        "only_questions": True,
        "room": "rehearsal",
    },
    # 弹幕优先：画面字幕/视频号弹幕的问题插到正在播的讲解前面，答完后自动恢复循环。
    # soft=True：等当前这句自然说完再开口，话术不被切断（现场听感最自然）；
    # soft=False：立刻掐断当前句，响应最快但话术会被切半句。
    "break_in": {
        "enabled": True,
        "soft": True,
    },
}


def _deep_merge(base, patch):
    out = dict(base)
    for k, v in (patch or {}).items():
        if isinstance(v, dict) and isinstance(out.get(k), dict):
            out[k] = _deep_merge(out[k], v)
        else:
            out[k] = v
    return out


def config():
    """运行配置：头像、音色、LLM 与外部 TTS。API Key 只存本机 SQLite。"""
    row = q1("SELECT value FROM meta WHERE key='config'")
    try:
        saved = json.loads(row["value"]) if row and row["value"] else {}
    except ValueError:
        saved = {}
    return _deep_merge(DEFAULT_CONFIG, saved)


def config_update(patch, actor="operator"):
    merged = _deep_merge(config(), patch or {})
    with LOCK:
        conn = connect()
        try:
            conn.execute("BEGIN IMMEDIATE")
            conn.execute("INSERT INTO meta(key,value) VALUES('config',?) "
                         "ON CONFLICT(key) DO UPDATE SET value=excluded.value",
                         (json.dumps(merged, ensure_ascii=False),))
            conn.execute("COMMIT")
        finally:
            conn.close()
    safe = json.loads(json.dumps(merged))
    for part in ("llm", "tts"):
        if safe.get(part, {}).get("api_key"):
            safe[part]["api_key"] = "***"
    audit("config.update", actor, json.dumps(safe, ensure_ascii=False)[:500])
    return merged


def facts(sku):
    rows = q("SELECT * FROM fact WHERE sku=? AND status='approved' ORDER BY field", (sku,))
    t = today()
    out = []
    for r in rows:
        if r["valid_from"] and r["valid_from"] > t:
            continue
        if r["valid_to"] and r["valid_to"] < t:
            continue
        out.append(dict(r))
    return out


def fact_map(sku):
    return {f["field"]: f for f in facts(sku)}


FIELD_UNITS = {
    "weight": ("kg", "公斤", "斤"),
    "load": ("kg", "公斤", "斤"),
    "size": ("cm", "厘米"),
    "battery": ("wh", "瓦时"),
    "range": ("km", "公里"),
    "charging": ("小时", "h", "分钟", "min"),
}
NUMERIC_FIELDS = {"weight", "load", "battery", "range", "charging"}
NUMERIC = re.compile(r"^约?\s*(\d+(?:\.\d{1,2})?)\s*(kg|公斤|斤|wh|瓦时|km|公里|小时|h|分钟|min|cm|厘米)?$", re.I)
SIZE = re.compile(r"^\d+(?:\.\d+)?(?:\s*[×xX*]\s*\d+(?:\.\d+)?){0,2}$")


def validate_fact(sku, field, value, unit, source_quote):
    """发布前校验：空值、缺出处、单位不符、非数值占位都不允许进入可播资料。"""
    val = str(value or "").strip()
    if not val:
        raise ValueError("数值不能为空")
    if not str(source_quote or "").strip():
        raise ValueError("必须提供可回查的出处原文")
    if len(str(source_quote).strip()) < 4:
        raise ValueError("出处原文过短，无法回查")
    if field in NUMERIC_FIELDS:
        if field == "range" and re.match(r"^\d+(?:\.\d+)?\s*[-–—~至到]\s*\d+(?:\.\d+)?$", val):
            pass
        elif not NUMERIC.match(unicodedata_normalize(val)):
            raise ValueError(f"{field} 必须是可核对的数值（可带单位），不能是“{val}”这类占位文本")
    elif field == "size":
        if not SIZE.match(val):
            raise ValueError(f"size 必须是数字或“长 × 宽 × 高”，当前为“{val}”")
    elif field == "detach":
        if not re.match(r"^(可以|能|可|不能|不可)", val):
            raise ValueError("detach 只能是“可以/不能”这类明确结论")
    allowed = FIELD_UNITS.get(field)
    if allowed:
        u = str(unit or "").strip()
        if u.lower() not in {a.lower() for a in allowed}:
            raise ValueError(f"{field} 的单位必须是 {'/'.join(allowed)}，当前为“{u or '空'}”")


def unicodedata_normalize(value):
    return str(value).replace(" ", "")


def set_field(sku, field, value, unit="", condition="", source_quote="", speakable=True,
              valid_from="", valid_to="", status="approved", actor="operator"):
    validate_fact(sku, field, value, unit, source_quote)
    for label, v in (("valid_from", valid_from), ("valid_to", valid_to)):
        if v and not re.match(r"^\d{4}-\d{2}-\d{2}$", str(v)):
            raise ValueError(f"{label} 必须是 YYYY-MM-DD")
    is_test = 1 if ("【测试" in str(source_quote) or str(status) == "test") else 0
    def _run(conn):
        conn.execute("""INSERT INTO fact(sku,field,value,unit,condition,source_quote,speakable,valid_from,valid_to,status,verified_by,verified_at,is_test)
            VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?)
            ON CONFLICT(sku,field) DO UPDATE SET value=excluded.value,unit=excluded.unit,
            condition=excluded.condition,source_quote=excluded.source_quote,speakable=excluded.speakable,
            valid_from=excluded.valid_from,valid_to=excluded.valid_to,status=excluded.status,
            verified_by=excluded.verified_by,verified_at=excluded.verified_at,is_test=excluded.is_test""",
                     (sku, field, str(value), unit, condition, source_quote, 1 if speakable else 0,
                      valid_from, valid_to, status, actor, iso(), is_test))
        conn.execute("UPDATE meta SET value=CAST(value AS INTEGER)+1 WHERE key='catalog_version'")
        ver = conn.execute("SELECT value FROM meta WHERE key='catalog_version'").fetchone()["value"]
        # 每次发布都留不可变历史，回答只引用发布时的版本与原文。
        conn.execute("""INSERT INTO fact_history(sku,field,value,unit,condition,source_quote,catalog_version,recorded_at)
            VALUES(?,?,?,?,?,?,?,?)""",
                     (sku, field, str(value), unit, condition, source_quote, int(ver), iso()))
        return int(ver)
    ver = tx(_run)
    audit("catalog.update", actor, f"{sku}.{field} -> version {ver}")
    return ver


def room_card(room_id):
    r = q1("SELECT * FROM room_card WHERE room_id=?", (room_id,))
    if not r:
        return {"room_id": room_id, "sku": None, "card_id": None, "card_epoch": 0,
                "platform_state": "unknown", "confirmation_kind": "", "confirmed_at": ""}
    return dict(r)


def ensure_room(room_id):
    def _run(conn):
        conn.execute("INSERT OR IGNORE INTO room_card(room_id,updated_at) VALUES(?,?)", (room_id, iso()))
    tx(_run)


def set_room_card(room_id, sku, card_id, epoch, platform_state, kind, evidence=""):
    def _run(conn):
        conn.execute("""INSERT INTO room_card(room_id,sku,card_id,card_epoch,platform_state,confirmation_kind,confirmed_at,updated_at)
            VALUES(?,?,?,?,?,?,?,?)
            ON CONFLICT(room_id) DO UPDATE SET sku=excluded.sku,card_id=excluded.card_id,
            card_epoch=excluded.card_epoch,platform_state=excluded.platform_state,
            confirmation_kind=excluded.confirmation_kind,confirmed_at=excluded.confirmed_at,updated_at=excluded.updated_at""",
                     (room_id, sku, card_id, epoch, platform_state, kind, iso() if platform_state == "confirmed" else "",
                      iso()))
    tx(_run)
    audit("card.set", "system", f"{room_id}:{sku}:{platform_state}:epoch={epoch} {evidence}")
    return room_card(room_id)


def _parse_time(value):
    v = str(value or "").strip()
    if not v:
        return None
    try:
        if v.endswith("Z"):
            v = v[:-1] + "+00:00"
        dt = datetime.fromisoformat(v)
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=LOCAL_TZ)
        return dt
    except ValueError:
        return None


def inbox_insert(source, room_id, event_id, text, occurred_at="", max_age_seconds=30):
    """收件箱按（来源, 房间, 事件）幂等；平台旧回放不续命，直接标过期。"""
    happened = _parse_time(occurred_at)
    stale = bool(happened and (now() - happened).total_seconds() > max_age_seconds)
    state = "expired" if stale else "received"
    reason = "source_time_too_old" if stale else ""
    def _run(conn):
        cur = conn.execute("""INSERT OR IGNORE INTO inbox(source,room_id,event_id,text,occurred_at,received_at,state,reason)
            VALUES(?,?,?,?,?,?,?,?)""",
                           (source, room_id, event_id, text, occurred_at, iso(), state, reason))
        if cur.rowcount == 0:
            return None
        return {"id": conn.execute("SELECT id FROM inbox WHERE source=? AND room_id=? AND event_id=?",
                                   (source, room_id, event_id)).fetchone()["id"], "state": state}
    return tx(_run)


def inbox_mark(row_id, state, reason="", sku=None, field=None, utterance_id=None):
    def _run(conn):
        conn.execute("UPDATE inbox SET state=?,reason=?,sku=?,field=?,utterance_id=? WHERE id=?",
                     (state, reason, sku, field, utterance_id, row_id))
    tx(_run)


def inbox_recent(limit=30):
    rows = q("SELECT id,source,room_id,event_id,text,state,reason,sku,field,"
             "received_at AS created_at,occurred_at FROM inbox ORDER BY id DESC LIMIT ?", (int(limit),))
    return [dict(r) for r in rows]


def comment_counts():
    rows = q("SELECT state, COUNT(*) n FROM inbox GROUP BY state")
    return {r["state"]: r["n"] for r in rows}


def utterance_add(kind, text, sku=None, card_epoch=None, catalog_version=None, priority=5,
                  expires_seconds=30, evidence=None, actor="system", max_pending=None,
                  session_epoch=None, run_epoch=None):
    uid = str(uuid.uuid4())
    created = now()
    exp = (created + timedelta(seconds=expires_seconds)).isoformat(timespec="seconds")
    def _run(conn):
        if max_pending is not None:
            n = conn.execute("SELECT COUNT(*) n FROM utterance WHERE state IN ('queued','dispatching')").fetchone()["n"]
            if n >= max_pending:
                raise BufferError("待播队列已满，请稍后再试")
        conn.execute("""INSERT INTO utterance(id,kind,text,sku,card_epoch,catalog_version,priority,state,reason,created_at,expires_at,evidence,session_epoch,run_epoch)
            VALUES(?,?,?,?,?,?,?,'queued','',?,?,?,?,?)""",
                     (uid, kind, text, sku, card_epoch, catalog_version, priority, iso(created), exp,
                      json.dumps(evidence or [], ensure_ascii=False), session_epoch, run_epoch))
    tx(_run)
    audit("utterance.enqueue", actor, f"{kind} {uid[:8]} sku={sku}")
    return get_utterance(uid)


def get_utterance(uid):
    r = q1("SELECT * FROM utterance WHERE id=?", (uid,))
    return dict(r) if r else None


def claim_utterance():
    """取一条最急的待播，并原子地置为 dispatching。

    同一秒可能涌入多条弹幕，created_at 只到秒级会并列；再按 rowid 兜底，
    保证「多观众同时提问」严格按到达顺序播放，不会因排序不稳定而乱序。
    """
    def _run(conn):
        row = conn.execute("SELECT * FROM utterance WHERE state='queued' "
                           "ORDER BY priority DESC, created_at, rowid LIMIT 1").fetchone()
        if not row:
            return None
        conn.execute("UPDATE utterance SET state='dispatching' WHERE id=?", (row["id"],))
        return dict(row)
    return tx(_run)


def utterance_state(uid, state, reason="", fields=None):
    def _run(conn):
        sets = ["state=?", "reason=?"] + ([f"{k}=?" for k in fields] if fields else [])
        args = [state, reason] + (list(fields.values()) if fields else [])
        conn.execute(f"UPDATE utterance SET {', '.join(sets)} WHERE id=?", args + [uid])
    tx(_run)


def cancel_queued(reason="estop"):
    def _run(conn):
        n = conn.execute("UPDATE utterance SET state='canceled', reason=? WHERE state='queued'", (reason,)).rowcount
        return n
    n = tx(_run)
    audit("queue.cancel", "system", f"{reason} {n} 条")
    return n


def pending_count():
    row = q1("SELECT COUNT(*) n FROM utterance WHERE state IN ('queued','dispatching')")
    return int(row["n"]) if row else 0


def queue_snapshot():
    return [dict(r) for r in q("SELECT id,kind,text,sku,state,priority,created_at FROM utterance WHERE state IN ('queued','dispatching') ORDER BY priority DESC, created_at LIMIT 40")]


def utterance_recent(limit=30):
    return [dict(r) for r in q("SELECT id,kind,text,sku,state,reason,created_at,dispatched_at,spoke_at,ended_at FROM utterance ORDER BY created_at DESC LIMIT ?", (limit,))]


def stage_get():
    r = q1("SELECT * FROM stage WHERE id=1")
    return dict(r) if r else {"sessionid": None, "session_epoch": 0, "state": "stopped", "lease_id": ""}


def stage_set(sessionid=None, epoch=None, state=None, avatar=None, clear_session=False, lease_id=None):
    def _run(conn):
        cur = conn.execute("SELECT * FROM stage WHERE id=1").fetchone()
        new_sid = None if clear_session else (sessionid if sessionid is not None else cur["sessionid"])
        new_lease = "" if clear_session else (lease_id if lease_id is not None else cur["lease_id"])
        conn.execute("""UPDATE stage SET sessionid=?, session_epoch=?, state=?, avatar_id=?, lease_id=?, updated_at=? WHERE id=1""",
                     (new_sid,
                      epoch if epoch is not None else cur["session_epoch"],
                      state if state is not None else cur["state"],
                      avatar if avatar is not None else cur["avatar_id"],
                      new_lease, iso()))
    tx(_run)
    return stage_get()


def stage_lease_new(epoch):
    lease = str(uuid.uuid4())
    def _run(conn):
        conn.execute("UPDATE stage SET lease_id=?, session_epoch=?, state='live', updated_at=? WHERE id=1",
                     (lease, epoch, iso()))
    tx(_run)
    return lease


def stage_touch(lease):
    if not lease:
        return False
    def _run(conn):
        return conn.execute("UPDATE stage SET updated_at=? WHERE id=1 AND lease_id=?", (iso(), lease)).rowcount > 0
    return bool(tx(_run))


def stage_release(lease):
    """只有当前租约持有者能释放；旧页面迟到的释放不得清掉新会话。"""
    def _run(conn):
        n = conn.execute("UPDATE stage SET sessionid=NULL, state='stopped', lease_id='', updated_at=? "
                         "WHERE id=1 AND lease_id=?", (iso(), lease)).rowcount
        return n > 0
    return bool(tx(_run))


def stage_state(state, lease=None):
    def _run(conn):
        if lease is None:
            conn.execute("UPDATE stage SET state=?,updated_at=? WHERE id=1", (state, iso()))
        else:
            conn.execute("UPDATE stage SET state=?,updated_at=? WHERE id=1 AND lease_id=?", (state, iso(), lease))
    tx(_run)


def stage_age_seconds():
    st = stage_get()
    t = _parse_time(st.get("updated_at"))
    return None if not t else (now() - t).total_seconds()


def ticket_create(room_id, ttl_seconds=900):
    tid = secrets.token_urlsafe(24)
    exp = (now() + timedelta(seconds=ttl_seconds)).isoformat(timespec="seconds")
    def _run(conn):
        conn.execute("INSERT INTO stage_ticket(id,room_id,expires_at,created_at) VALUES(?,?,?,?)",
                     (tid, room_id, exp, iso()))
    tx(_run)
    audit("stage.ticket", "operator", f"{room_id} expires {exp}")
    return {"ticket": tid, "room_id": room_id, "expires_at": exp}


def ticket_valid(ticket, room_id=None):
    if not ticket:
        return False
    r = q1("SELECT * FROM stage_ticket WHERE id=?", (ticket,))
    if not r or r["revoked"]:
        return False
    if room_id is not None and r["room_id"] != room_id:
        return False
    return r["expires_at"] > iso()


def ticket_revoke(ticket):
    def _run(conn):
        conn.execute("UPDATE stage_ticket SET revoked=1 WHERE id=?", (ticket,))
    tx(_run)


def loop_flag(on=None):
    if on is None:
        row = q1("SELECT value FROM meta WHERE key='loop'")
        return row["value"] == "1" if row else False
    def _run(conn):
        conn.execute("INSERT OR REPLACE INTO meta(key,value) VALUES('loop',?)", ("1" if on else "0",))
    tx(_run)
    return on


def scripts():
    row = q1("SELECT value FROM meta WHERE key='scripts'")
    return json.loads(row["value"]) if row else []


def set_scripts(items, actor="operator"):
    """整表替换循环讲解稿；每项 {sku,text}，发言前仍受商品/卡代际门禁约束。"""
    if not isinstance(items, list):
        raise ValueError("scripts 必须是列表")
    clean = []
    for item in items:
        sku = str(item.get("sku") or "").strip()
        text = str(item.get("text") or "").strip()
        if not sku or not text:
            raise ValueError("每条讲解稿都必须有 sku 和 text")
        clean.append({"sku": sku, "text": text})
    if not clean:
        raise ValueError("讲解稿不能为空")
    def _run(conn):
        conn.execute("INSERT OR REPLACE INTO meta(key,value) VALUES('scripts',?)",
                     (json.dumps(clean, ensure_ascii=False),))
        conn.execute("INSERT INTO audit(at,actor,action,detail) VALUES(?,?,?,?)",
                     (iso(), actor, "scripts.update", f"{len(clean)} 条"))
    tx(_run)
    return len(clean)


def script_index():
    row = q1("SELECT value FROM meta WHERE key='script_index'")
    return int(row["value"]) if row else 0


def script_index_set(value):
    def _run(conn):
        conn.execute("INSERT OR REPLACE INTO meta(key,value) VALUES('script_index',?)", (str(int(value)),))
    tx(_run)


SWITCH_BLOCKING = ("preparing", "awaiting_confirmation", "uncertain", "failed")


def switch_create(room_id, from_sku, to_sku, request_id, expected_epoch, deadline_seconds=30):
    """同一 request_id 重试返回原事务；不同载荷复用 ID 返回冲突。"""
    sid = str(uuid.uuid4())
    deadline = (now() + timedelta(seconds=deadline_seconds)).isoformat(timespec="seconds")
    def _run(conn):
        cur = conn.execute("SELECT * FROM room_card WHERE room_id=?", (room_id,)).fetchone()
        epoch = cur["card_epoch"] if cur else 0
        if expected_epoch is not None and int(expected_epoch) != epoch:
            return {"result": "epoch"}
        if request_id:
            prior = conn.execute("SELECT * FROM switch WHERE room_id=? AND request_id=?",
                                 (room_id, request_id)).fetchone()
            if prior:
                if prior["to_sku"] == to_sku and (prior["from_sku"] or "") == (from_sku or ""):
                    return {"result": "existing", "id": prior["id"]}
                return {"result": "conflict"}
        existing = conn.execute("SELECT * FROM switch WHERE room_id=? AND state IN ('preparing','awaiting_confirmation','uncertain','failed')",
                                (room_id,)).fetchone()
        if existing:
            return {"result": "busy", "id": existing["id"]}
        conn.execute("""INSERT INTO switch(id,room_id,from_sku,to_sku,state,desired_sku,platform_state,deadline_at,request_id,created_at,updated_at)
            VALUES(?,?,?,?,'awaiting_confirmation',?,'unknown',?,?,?,?)""",
                     (sid, room_id, from_sku, to_sku, to_sku, deadline, request_id, iso(), iso()))
        return {"result": "new", "id": sid}
    out = tx(_run)
    if out["result"] in ("new", "existing"):
        audit("switch.create", "operator", f"{room_id} {from_sku}->{to_sku} ({out['id'][:8]}) {out['result']}")
    return out


def switch_get(sid):
    r = q1("SELECT * FROM switch WHERE id=?", (sid,))
    return dict(r) if r else None


def switch_active(room_id):
    marks = ",".join("?" * len(SWITCH_BLOCKING))
    r = q1(f"SELECT * FROM switch WHERE room_id=? AND state IN ({marks}) ORDER BY created_at DESC",
           (room_id, *SWITCH_BLOCKING))
    return dict(r) if r else None


def switch_expired(sid):
    s = switch_get(sid)
    return bool(s and s["deadline_at"] and s["deadline_at"] < iso())


def sweep_switches():
    """定期巡检：等待超时且无回执 → 待对账，房间卡置 unknown，商品内容停到人工核对。"""
    def _run(conn):
        rows = conn.execute("SELECT * FROM switch WHERE state IN ('preparing','awaiting_confirmation') "
                            "AND deadline_at IS NOT NULL AND deadline_at < ?", (iso(),)).fetchall()
        out = []
        for s in rows:
            conn.execute("UPDATE switch SET state='uncertain', evidence='deadline', updated_at=? WHERE id=?",
                         (iso(), s["id"]))
            conn.execute("UPDATE room_card SET platform_state='unknown', updated_at=? WHERE room_id=?",
                         (iso(), s["room_id"]))
            out.append(s["id"])
        return out
    ids = tx(_run)
    for sid in ids:
        audit("switch.timeout", "system", f"{sid[:8]} 超时无回执，转待对账")
    return ids


def switch_confirm(sid, kind, observed_card_id="", room_id="", evidence="", actor="operator", expected_epoch=None):
    """确认切卡：核对房间、目标卡、有效期与代际后才原子提交。"""
    def _run(conn):
        s = conn.execute("SELECT * FROM switch WHERE id=?", (sid,)).fetchone()
        if not s:
            return "missing"
        if s["state"] != "awaiting_confirmation":
            return "stale"
        if not room_id or room_id != s["room_id"]:
            return "room_mismatch"
        if s["deadline_at"] and s["deadline_at"] < iso():
            conn.execute("UPDATE switch SET state='uncertain', evidence='deadline', updated_at=? WHERE id=?", (iso(), sid))
            conn.execute("UPDATE room_card SET platform_state='unknown', updated_at=? WHERE room_id=?", (iso(), s["room_id"]))
            return "expired"
        cur = conn.execute("SELECT * FROM room_card WHERE room_id=?", (s["room_id"],)).fetchone()
        if not cur:
            return "room_unknown"
        if expected_epoch is None or int(expected_epoch) != int(cur["card_epoch"]):
            return "epoch_mismatch"
        expected_card = f"mock-{s['to_sku']}" if kind == "mock" else str(observed_card_id)
        if not observed_card_id:
            return "observed_missing"
        if kind == "mock" and observed_card_id != expected_card:
            return "card_mismatch"
        epoch = int(cur["card_epoch"]) + 1
        conn.execute("""UPDATE room_card SET sku=?, card_id=?, platform_state='confirmed', confirmation_kind=?,
            confirmed_at=?, card_epoch=?, updated_at=? WHERE room_id=?""",
                     (s["to_sku"], observed_card_id, kind, iso(), epoch, iso(), s["room_id"]))
        conn.execute("""UPDATE switch SET state='committed', platform_state='confirmed', confirmation_kind=?,
            confirmed_sku=?, evidence=?, updated_at=? WHERE id=?""",
                     (kind, s["to_sku"], evidence, iso(), sid))
        return ("ok", s["room_id"], s["from_sku"], s["to_sku"], epoch)
    res = tx(_run)
    if res in ("missing", "stale", "room_mismatch", "expired", "room_unknown", "epoch_mismatch",
               "observed_missing", "card_mismatch"):
        return res
    _, room_id, from_sku, to_sku, epoch = res
    audit("switch.commit", actor, f"{room_id} {from_sku}->{to_sku} epoch={epoch} kind={kind}")
    return "ok"


def switch_fail(sid, reason, actor="operator"):
    """失败即锁：不能凭“上次确认”继续播旧商品，必须重设或对账。"""
    def _run(conn):
        s = conn.execute("SELECT * FROM switch WHERE id=?", (sid,)).fetchone()
        if not s:
            return "missing"
        if s["state"] not in ("awaiting_confirmation", "preparing", "uncertain"):
            return "stale"
        conn.execute("UPDATE switch SET state='failed', evidence=?, platform_state='unknown', updated_at=? WHERE id=?",
                     (reason, iso(), sid))
        conn.execute("UPDATE room_card SET platform_state='unknown', updated_at=? WHERE room_id=?",
                     (iso(), s["room_id"]))
        return "ok"
    res = tx(_run)
    if res == "ok":
        audit("switch.fail", actor, f"{sid[:8]} {reason}")
    return res


def switch_reconcile(sid, observed_card_id, room_id="", expected_epoch=None, kind="mock",
                     evidence="local-simulation", actor="operator"):
    """超时/失败后人工对账：只接受明确观测到的卡；确认后卡片才恢复可播。"""
    def _run(conn):
        s = conn.execute("SELECT * FROM switch WHERE id=?", (sid,)).fetchone()
        if not s:
            return "missing"
        if s["state"] not in ("uncertain", "failed", "awaiting_confirmation"):
            return "stale"
        if room_id and room_id != s["room_id"]:
            return "room_mismatch"
        if not observed_card_id:
            return "observed_missing"
        cur = conn.execute("SELECT * FROM room_card WHERE room_id=?", (s["room_id"],)).fetchone()
        if not cur:
            return "room_unknown"
        if expected_epoch is not None and int(expected_epoch) != int(cur["card_epoch"]):
            return "epoch_mismatch"
        if kind == "mock":
            candidates = {f"mock-{s['to_sku']}": s["to_sku"]}
            if s["from_sku"]:
                candidates[f"mock-{s['from_sku']}"] = s["from_sku"]
            if observed_card_id not in candidates:
                return "card_mismatch"
            sku = candidates[observed_card_id]
        else:
            sku = str(observed_card_id)
        epoch = int(cur["card_epoch"]) + 1
        conn.execute("""UPDATE room_card SET sku=?, card_id=?, platform_state='confirmed', confirmation_kind=?,
            confirmed_at=?, card_epoch=?, updated_at=? WHERE room_id=?""",
                     (sku, observed_card_id, kind, iso(), epoch, iso(), s["room_id"]))
        conn.execute("""UPDATE switch SET state='reconciled', platform_state='confirmed', confirmation_kind=?,
            confirmed_sku=?, evidence=?, updated_at=? WHERE id=?""",
                     (kind, sku, evidence, iso(), sid))
        return ("ok", s["room_id"], sku, epoch)
    res = tx(_run)
    if isinstance(res, str):
        return res
    _, room, sku, epoch = res
    audit("switch.reconcile", actor, f"{room} -> {sku} epoch={epoch} {evidence}")
    return "ok"


def switches_recent(limit=10):
    return [dict(r) for r in q("SELECT * FROM switch ORDER BY created_at DESC LIMIT ?", (limit,))]


def audit_tail(limit=30):
    return [dict(r) for r in q("SELECT * FROM audit ORDER BY id DESC LIMIT ?", (limit,))]


def stats():
    return {
        "catalog_version": catalog_version(),
        "products": len(products()),
        "inbox": comment_counts(),
        "queue": len(queue_snapshot()),
        "loop": loop_flag(),
    }