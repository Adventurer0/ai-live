"""持久化层：SQLite + 单写锁。所有状态变更都经过这里，便于审计和测试。"""
import json
import os
import re
import secrets
import sqlite3
import threading
import unicodedata
import uuid
from contextlib import closing, contextmanager
from contextvars import ContextVar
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


_reader = ContextVar("store_reader", default=None)


@contextmanager
def worker_reads():
    """给单个后台线程复用只读连接。每次查询仍读最新提交，不跨轮询持有事务。"""
    with closing(connect()) as conn:
        conn.execute("PRAGMA query_only=ON")
        token = _reader.set(conn)
        try:
            yield
        finally:
            _reader.reset(token)


@contextmanager
def read_snapshot():
    """同一个请求的多次 q/q1 共用一个只读事务，不持有写锁或跨线程复用连接。"""
    with worker_reads():
        _reader.get().execute("BEGIN")
        yield


def q(sql, args=()):
    conn = _reader.get()
    if conn is not None:
        return conn.execute(sql, args).fetchall()
    with closing(connect()) as conn:
        return conn.execute(sql, args).fetchall()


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
            if conn.in_transaction:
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


LEGACY_DB = Path(os.environ.get("CTL_LEGACY_DB", r"D:\DigiLive\runtime\livestream-v1.0.4\data\livestream.db"))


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
            _add_column(conn, "utterance", "room_id", "TEXT")
            _add_column(conn, "inbox", "answer_provider", "TEXT")
            _add_column(conn, "inbox", "rule_key", "TEXT")
            _add_column(conn, "inbox", "rule_sku", "TEXT")
            _add_column(conn, "inbox", "model_ms", "INTEGER")
            conn.execute("CREATE UNIQUE INDEX IF NOT EXISTS idx_switch_request "
                         "ON switch(room_id, request_id) WHERE request_id <> ''")
            conn.execute("CREATE INDEX IF NOT EXISTS idx_switch_room ON switch(room_id, created_at)")
            conn.execute("CREATE INDEX IF NOT EXISTS idx_inbox_state ON inbox(state)")
            conn.execute("CREATE INDEX IF NOT EXISTS idx_utterance_pending ON utterance(priority DESC, created_at) "
                         "WHERE state IN ('queued','dispatching')")
            # SQLite 不会把 state='queued' 自动等价到上面的 IN 部分索引。
            conn.execute("CREATE INDEX IF NOT EXISTS idx_utterance_ready ON utterance(priority DESC, created_at) "
                         "WHERE state='queued'")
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


def retire_shop(room_id, reason):
    """平台讲解权限只活一场。中断后撤销未决事务，清除核对状态，必须人工重新核卡。"""
    def _run(conn):
        conn.execute("UPDATE switch SET state='aborted', evidence=?, updated_at=? WHERE room_id=? "
                     "AND request_id LIKE 'shop:%' AND state IN ('preparing','awaiting_confirmation','uncertain','failed')",
                     (reason, iso(), room_id))
        conn.execute("UPDATE room_card SET platform_state='unknown',card_epoch=card_epoch+1,updated_at=? "
                     "WHERE room_id=? AND confirmation_kind='assistant' AND platform_state='confirmed'",
                     (iso(), room_id))
    tx(_run)


def recover_playout():
    """控制器取得监听端口后，处理上次退出前尚未结束的任务，绝不重发旧评论。"""
    def _run(conn):
        conn.execute("UPDATE room_card SET platform_state='unknown',card_epoch=card_epoch+1,updated_at=? "
                     "WHERE confirmation_kind='assistant' AND platform_state='confirmed'", (iso(),))
        conn.execute("UPDATE switch SET state='aborted', evidence='controller_restart', updated_at=? "
                     "WHERE request_id LIKE 'shop:%' AND state IN ('preparing','awaiting_confirmation','uncertain','failed')",
                     (iso(),))
        canceled = conn.execute("UPDATE utterance SET state='canceled', reason='controller_restart' "
                                "WHERE state IN ('queued','dispatching')").rowcount
        unknown = conn.execute("UPDATE utterance SET state='unknown', reason='controller_restart' "
                               "WHERE state='playing'").rowcount
        interrupted = conn.execute("UPDATE inbox SET state='silent', reason='controller_restart', "
                                   "answer_provider=CASE WHEN answer_provider='llm_pending' THEN NULL "
                                   "ELSE answer_provider END WHERE state='received' AND utterance_id IS NULL").rowcount
        conn.execute("UPDATE meta SET value='0' WHERE key='loop'")
        if unknown:
            conn.execute("UPDATE meta SET value='1' WHERE key='safe_hold'")
            conn.execute("UPDATE meta SET value='controller_restart' WHERE key='hold_reason' "
                         "AND (SELECT value FROM meta WHERE key='estop')='0'")
        if canceled or unknown or interrupted:
            conn.execute("UPDATE meta SET value=CAST(value AS INTEGER)+1 WHERE key='run_epoch'")
            conn.execute("INSERT INTO audit(at,actor,action,detail) VALUES(?,?,?,?)",
                         (iso(), "system", "playout.recover",
                          f"取消 {canceled}，未确定是否播完 {unknown}，中断问题 {interrupted}"))
        return canceled, unknown, interrupted
    return tx(_run)


def products():
    rows = [dict(r) for r in q("SELECT * FROM product WHERE status<>'deleted' ORDER BY sku")]
    for r in rows:
        try:
            aliases = json.loads(r.get("aliases") or "[]")
        except (TypeError, ValueError):
            aliases = []
        r["aliases"] = [str(a) for a in aliases if str(a).strip()]
    return rows


def deleted_products():
    return [dict(r) for r in q("SELECT sku,name,updated_at AS deleted_at FROM product "
                               "WHERE status='deleted' ORDER BY updated_at DESC,sku")]


def recycle_product(sku, version, *, restore=False):
    """本地回收。保留主档、资料及历史编号，隔离讲稿和导入记录，恢复时沿用原有效期。"""
    def commit(conn):
        def read(key, default=None):
            row = conn.execute("SELECT value FROM meta WHERE key=?", (key,)).fetchone()
            return json.loads(row["value"]) if row else default

        def write(key, value):
            conn.execute("INSERT OR REPLACE INTO meta(key,value) VALUES(?,?)",
                         (key, json.dumps(value, ensure_ascii=False)))

        if type(version) is not int or read("catalog_version") != version:
            raise ValueError("商品列表已更新，请刷新后重试")
        product = conn.execute("SELECT name,status FROM product WHERE sku=?", (sku,)).fetchone()
        if not product or (product["status"] == "deleted") != restore:
            raise ValueError("商品不存在或状态已改变，请刷新列表")
        if conn.execute("SELECT 1 FROM room_card WHERE sku=?", (sku,)).fetchone():
            raise ValueError("这是当前商品，请先在「商品切换」切换到其他商品")
        marks = ",".join("?" * len(SWITCH_BLOCKING))
        if conn.execute(f"SELECT 1 FROM switch WHERE state IN ({marks}) AND "
                        "? IN (from_sku,to_sku,desired_sku,confirmed_sku)", (*SWITCH_BLOCKING, sku)).fetchone():
            raise ValueError("商品正在切换，请先完成商品卡核对")
        if conn.execute("SELECT 1 FROM utterance WHERE sku=? AND state IN ('queued','dispatching','playing')",
                        (sku,)).fetchone():
            raise ValueError("该商品还有待播或正在播报的内容，请播完后再操作")
        shop = read("showcase", {})
        numbers = [str(link["number"]) for link in shop.get("links", []) if link["sku"] == sku]
        if numbers:
            raise ValueError("请先在「商品切换」解除 " + "、".join(numbers) + " 号链接的绑定并保存")

        key = "product_trash:" + sku
        related = ("script_review:" + sku, "script_import:" + sku)
        scripts = read("scripts", [])
        if restore:
            saved = read(key)
            if not saved or saved.get("status") not in ("draft", "active", "test"):
                raise ValueError("缺少可恢复的商品记录")
            status = saved["status"]
            scripts.extend(saved["scripts"])
            for name in related:
                if saved.get(name) is not None:
                    write(name, saved[name])
            conn.execute("DELETE FROM meta WHERE key=?", (key,))
        else:
            status = "deleted"
            write(key, {"status": product["status"], "scripts": [s for s in scripts if s["sku"] == sku],
                        **{name: read(name) for name in related}})
            scripts = [s for s in scripts if s["sku"] != sku]
            conn.execute("DELETE FROM meta WHERE key IN (?,?)", related)
        write("scripts", scripts)
        conn.execute("UPDATE product SET status=?,updated_at=? WHERE sku=?", (status, iso(), sku))
        write("catalog_version", version + 1)
        # 未关联这件商品的已核对绑定继续使用，不替失效的旧绑定补签。
        if shop.get("revision") and shop.get("catalog_version") == version:
            shop.update(revision=shop["revision"] + 1, catalog_version=version + 1)
            write("showcase", shop)
        conn.execute("INSERT INTO audit(at,actor,action,detail) VALUES(?,?,?,?)",
                     (iso(), "operator", "product.restore" if restore else "product.delete",
                      f"{sku} {product['name']}"))
        return {"ok": True, "sku": sku, "version": version + 1,
                "note": product["name"] + (" 已恢复" if restore else " 已移入回收站")}
    return tx(commit)


def upsert_product(sku, name, aliases=None, status="draft", actor="operator", *, _conn=None):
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
    aliases = list(dict.fromkeys(str(a).strip() for a in (aliases or []) if str(a).strip()))

    def key(value):
        return re.sub(r"\s+", "", unicodedata.normalize("NFKC", value)).casefold()

    def _run(conn):
        if conn.execute("SELECT 1 FROM product WHERE sku=? AND status='deleted'", (sku,)).fetchone():
            raise ValueError("该编号在回收站中，请先恢复商品或更换编号")
        own = {key(alias) for alias in [sku] + aliases}
        for row in conn.execute("SELECT sku, aliases,status FROM product WHERE sku<>?", (sku,)):
            others = [row["sku"]] + json.loads(row["aliases"] or "[]")
            if any(key(alias) in own for alias in others):
                if row["status"] == "deleted":
                    raise ValueError(f"回收站中的 {row['sku']} 保留了该编号或别名，请先恢复或换一个")
                raise ValueError(f"型号或别名已由 {row['sku']} 使用，无法唯一识别")

        conn.execute("""INSERT INTO product(sku,name,aliases,status,updated_at) VALUES(?,?,?,?,?)
            ON CONFLICT(sku) DO UPDATE SET name=excluded.name,aliases=excluded.aliases,
            status=excluded.status,updated_at=excluded.updated_at""",
                     (sku, name, json.dumps(aliases, ensure_ascii=False), status, iso()))
        conn.execute("UPDATE meta SET value=CAST(value AS INTEGER)+1 WHERE key='catalog_version'")
        conn.execute("DELETE FROM meta WHERE key=?", ("script_review:" + sku,))
        conn.execute("INSERT INTO audit(at,actor,action,detail) VALUES(?,?,?,?)",
                     (iso(), actor, "product.upsert", f"{sku} {name}"))
    if _conn is not None:
        _run(_conn)
    else:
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
    "voice_locked": True,
    "llm": {
        "enabled": False,
        "base_url": "",
        "api_key": "",
        "model": "",
        "mode": "assist",
        "thinking": "auto",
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
        "pcm_rate": 24000,
    },
    "danmaku": {
        "enabled": False,
        "host": "127.0.0.1",
        "port": 8040,
        "room": "rehearsal",
    },
    "interaction": {"scope": "product", "auto_start": False, "presets": {}, "revision": 0},
    # 弹幕优先：视频号弹幕的问题插到正在播的讲解前面，答完后自动恢复循环。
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
    saved.pop("screen", None)
    return _deep_merge(DEFAULT_CONFIG, saved)


def config_update(patch, actor="operator"):
    with LOCK:
        merged = _deep_merge(config(), patch or {})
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


def facts(sku, *, include_expired=False):
    rows = q("SELECT * FROM fact WHERE sku=? AND status='approved' AND EXISTS "
             "(SELECT 1 FROM product WHERE sku=fact.sku AND status<>'deleted') ORDER BY field", (sku,))
    t = today()
    out = []
    for r in rows:
        if r["valid_from"] and r["valid_from"] > t:
            continue
        if not include_expired and r["valid_to"] and r["valid_to"] < t:
            continue
        out.append(dict(r))
    return out


def fact_map(sku):
    return {f["field"]: f for f in facts(sku)}


FIELD_UNITS = {
    "weight": ("kg", "公斤", "斤"),
    "load": ("kg", "公斤", "斤"),
    "size": ("cm", "厘米", "寸"),
    "capacity": ("升", "L"),
    "battery": ("wh", "瓦时"),
    "range": ("km", "公里"),
    "charging": ("小时", "h", "分钟", "min"),
}
NUMERIC_FIELDS = {"weight", "load", "battery", "range", "charging", "capacity"}
NUMERIC = re.compile(r"^约?\s*(\d+(?:\.\d{1,2})?)\s*(kg|公斤|斤|wh|瓦时|km|公里|小时|h|分钟|min|cm|厘米)?$", re.I)
SIZE = re.compile(r"^\d+(?:\.\d+)?(?:\s*[×xX*]\s*\d+(?:\.\d+)?){0,2}$")


def _check_day(label, value):
    if not value:
        return
    try:
        parsed = datetime.strptime(str(value), "%Y-%m-%d")
    except ValueError:
        raise ValueError(f"{label} 必须是有效的 YYYY-MM-DD 日期") from None
    if parsed.strftime("%Y-%m-%d") != value:
        raise ValueError(f"{label} 必须是 YYYY-MM-DD")


def validate_fact(sku, field, value, unit, source_quote):
    """发布前校验：空值、缺出处、单位不符、非数值占位都不允许进入可播资料。"""
    val = str(value or "").strip()
    if not val:
        raise ValueError("数值不能为空")
    if not str(source_quote or "").strip():
        raise ValueError("必须提供可回查的出处原文")
    if len(str(source_quote).strip()) < 4:
        raise ValueError("出处原文过短，无法回查")
    number = None
    if field in NUMERIC_FIELDS:
        interval = re.fullmatch(r"(\d+(?:\.\d{1,2})?)\s*[-–—~至到]\s*(\d+(?:\.\d{1,2})?)", val)
        if field in ("range", "charging") and interval:
            if not 0 < float(interval[1]) <= float(interval[2]):
                raise ValueError("区间下限须大于零，且不能大于上限")
        elif not (number := NUMERIC.fullmatch(unicodedata_normalize(val))):
            raise ValueError(f"{field} 必须是可核对的数值（可带单位），不能是“{val}”这类占位文本")
    elif field == "size":
        if not SIZE.match(val) or (unit == "寸" and re.search(r"[×xX*]", val)):
            raise ValueError(f"size 必须是数字或“长 × 宽 × 高”，当前为“{val}”")
    elif field == "detach":
        if not re.fullmatch(r"(?:可以|可|能|不能|不可|不可以)(?:拆卸|拆下(?:来)?|拆|取下|拿下)?[。！!]?", val):
            raise ValueError("detach 只能是“可以/不能”这类明确结论")
    allowed = FIELD_UNITS.get(field)
    if allowed:
        u = str(unit or "").strip()
        if u.lower() not in {a.lower() for a in allowed}:
            raise ValueError(f"{field} 的单位必须是 {'/'.join(allowed)}，当前为“{u or '空'}”")

        if number and number.group(2):
            names = {"公斤": "kg", "公里": "km", "瓦时": "wh", "小时": "h", "分钟": "min"}
            embedded, selected = number.group(2).lower(), u.lower()
            if names.get(embedded, embedded) != names.get(selected, selected):
                raise ValueError(f"数值中的单位 {embedded} 与所选单位 {u} 不一致")
            val = f"{'约' if val.startswith('约') else ''}{number.group(1)}"
    return val


def unicodedata_normalize(value):
    return str(value).replace(" ", "")


def set_field(sku, field, value, unit="", condition="", source_quote="", speakable=True,
              valid_from="", valid_to="", status="approved", actor="operator", *, _conn=None):
    unit = str(unit or "").strip()
    value = validate_fact(sku, field, value, unit, source_quote)
    _check_day("生效日期", valid_from)
    _check_day("失效日期", valid_to)
    if valid_from and valid_to and valid_from > valid_to:
        raise ValueError("生效日期不能晚于失效日期")
    is_test = 1 if ("【测试" in str(source_quote) or str(status) == "test") else 0
    def _run(conn):
        if not conn.execute("SELECT 1 FROM product WHERE sku=? AND status<>'deleted'", (sku,)).fetchone():
            raise ValueError("未知商品型号")
        conn.execute("""INSERT INTO fact(sku,field,value,unit,condition,source_quote,speakable,valid_from,valid_to,status,verified_by,verified_at,is_test)
            VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?)
            ON CONFLICT(sku,field) DO UPDATE SET value=excluded.value,unit=excluded.unit,
            source_id=CASE WHEN fact.source_quote=excluded.source_quote THEN fact.source_id ELSE '' END,
            condition=excluded.condition,source_quote=excluded.source_quote,speakable=excluded.speakable,
            valid_from=excluded.valid_from,valid_to=excluded.valid_to,status=excluded.status,
            verified_by=excluded.verified_by,verified_at=excluded.verified_at,is_test=excluded.is_test""",
                     (sku, field, str(value), unit, condition, source_quote, 1 if speakable else 0,
                      valid_from, valid_to, status, actor, iso(), is_test))
        conn.execute("UPDATE meta SET value=CAST(value AS INTEGER)+1 WHERE key='catalog_version'")
        ver = conn.execute("SELECT value FROM meta WHERE key='catalog_version'").fetchone()["value"]
        conn.execute("DELETE FROM meta WHERE key=?", ("script_review:" + sku,))
        # 每次发布都留不可变历史，回答只引用发布时的版本与原文。
        conn.execute("""INSERT INTO fact_history(sku,field,value,unit,condition,source_quote,catalog_version,recorded_at)
            VALUES(?,?,?,?,?,?,?,?)""",
                     (sku, field, str(value), unit, condition, source_quote, int(ver), iso()))
        conn.execute("INSERT INTO audit(at,actor,action,detail) VALUES(?,?,?,?)",
                     (iso(), actor, "catalog.update", f"{sku}.{field} -> version {ver}"))
        return int(ver)
    return _run(_conn) if _conn is not None else tx(_run)


def room_card(room_id):
    r = q1("SELECT * FROM room_card WHERE room_id=?", (room_id,))
    if not r:
        return {"room_id": room_id, "sku": None, "card_id": None, "card_epoch": 0,
                "platform_state": "unknown", "confirmation_kind": "", "confirmed_at": ""}
    return dict(r)


def card_ready(card, mode, card_mode):
    if not card.get("sku") or card.get("platform_state") != "confirmed":
        return False
    if card.get("confirmation_kind") == "assistant":
        return bool(str(card.get("card_id") or "").startswith("wx:") and
                    q1("SELECT 1 FROM product WHERE sku=? AND status='active'", (card["sku"],)))
    if mode != "live":
        return True
    if (card_mode == "mock" or card.get("confirmation_kind") not in ("manual", "official", "oba")
            or not card.get("card_id") or str(card["card_id"]).lower().startswith("mock-")):
        return False
    return bool(q1("SELECT 1 FROM product WHERE sku=? AND status='active'", (card["sku"],)))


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
        if re.fullmatch(r"\d{10}(?:\.\d+)?|\d{13}", v):
            return datetime.fromtimestamp(float(v) / (1000 if len(v) == 13 and "." not in v else 1), LOCAL_TZ)
        if v.endswith("Z"):
            v = v[:-1] + "+00:00"
        dt = datetime.fromisoformat(v)
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=LOCAL_TZ)
        return dt
    except (ValueError, OSError, OverflowError):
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


def inbox_provider(row_id, provider, model_ms=None, rule_key=None, rule_sku=None):
    tx(lambda conn: conn.execute("UPDATE inbox SET answer_provider=?,model_ms=?,rule_key=?,rule_sku=? WHERE id=?",
                                 (provider, model_ms, rule_key, rule_sku, row_id)))


def inbox_recent(limit=30):
    rows = q("SELECT i.id,i.source,i.room_id,i.event_id,i.text,i.state,i.reason,i.sku,i.field,"
             "i.received_at AS created_at,i.occurred_at,i.utterance_id,i.answer_provider,i.model_ms,i.rule_key,i.rule_sku,"
             "u.text AS reply_text,u.state AS playback_state,u.reason AS playback_reason,u.spoke_at AS spoke_at FROM inbox i "
             "LEFT JOIN utterance u ON u.id=i.utterance_id ORDER BY i.id DESC LIMIT ?", (int(limit),))
    return [dict(r) for r in rows]


def comment_counts():
    rows = q("SELECT state, COUNT(*) n FROM inbox GROUP BY state")
    return {r["state"]: r["n"] for r in rows}


def utterance_add(kind, text, sku=None, card_epoch=None, catalog_version=None, priority=5,
                  expires_seconds=30, evidence=None, actor="system", max_pending=None,
                  session_epoch=None, run_epoch=None, room_id=None, valid_until=""):
    uid = str(uuid.uuid4())
    created = now()
    expires = created + timedelta(seconds=expires_seconds)
    if valid_until:
        midnight = datetime.strptime(valid_until, "%Y-%m-%d").replace(tzinfo=LOCAL_TZ) + timedelta(days=1)
        expires = min(expires, midnight)
    exp = expires.isoformat(timespec="seconds")
    def _run(conn):
        # 生成回答期间若发生急停/安全保持/恢复，不能把旧回答塞进新的运行周期。
        # 与 INSERT 处于同一写事务，急停要么阻止入队，要么清掉已入队的回答。
        if kind in ("answer", "handoff", "spot", "direct") and run_epoch is not None:
            saved = conn.execute("SELECT value FROM meta WHERE key='run_epoch'").fetchone()
            if saved and int(saved["value"]) != run_epoch:
                return False
        if max_pending is not None:
            n = conn.execute("SELECT COUNT(*) n FROM utterance WHERE state IN ('queued','dispatching')").fetchone()["n"]
            if n >= max_pending:
                raise BufferError("待播队列已满，请稍后再试")
        conn.execute("""INSERT INTO utterance(id,kind,text,sku,card_epoch,catalog_version,priority,state,reason,created_at,expires_at,evidence,session_epoch,run_epoch,room_id)
            VALUES(?,?,?,?,?,?,?,'queued','',?,?,?,?,?,?)""",
                     (uid, kind, text, sku, card_epoch, catalog_version, priority, iso(created), exp,
                      json.dumps(evidence or [], ensure_ascii=False), session_epoch, run_epoch, room_id))
        return True
    if not tx(_run):
        return None
    audit("utterance.enqueue", actor, f"{kind} {uid[:8]} sku={sku}")
    return get_utterance(uid)


def get_utterance(uid):
    r = q1("SELECT * FROM utterance WHERE id=?", (uid,))
    return dict(r) if r else None


def claim_utterance(answers_only=False):
    """取一条最急的待播，并原子地置为 dispatching。

    同一秒可能涌入多条弹幕，created_at 只到秒级会并列；再按 rowid 兜底，
    保证「多观众同时提问」严格按到达顺序播放，不会因排序不稳定而乱序。
    """
    kinds = " AND kind IN ('answer','handoff','spot','direct')" if answers_only else ""
    # 空队列不抢写锁。有内容时仍在写事务中重新选取最高优先级，防止重复领取。
    if _reader.get() is not None and not q1("SELECT 1 FROM utterance WHERE state='queued'" + kinds + " LIMIT 1"):
        return None
    def _run(conn):
        row = conn.execute("SELECT * FROM utterance WHERE state='queued'" + kinds +
                           " ORDER BY priority DESC, created_at, rowid LIMIT 1").fetchone()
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
        n = conn.execute("UPDATE utterance SET state='canceled', reason=? WHERE state IN ('queued','dispatching')", (reason,)).rowcount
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
    return [dict(r) for r in q("SELECT id,kind,text,sku,state,reason,created_at,dispatched_at,spoke_at,ended_at,room_id,card_epoch,catalog_version,session_epoch FROM utterance ORDER BY created_at DESC LIMIT ?", (limit,))]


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


def stage_release_observed(stage):
    """引擎查询在事务外，返回时只清理发起查询时看到的那一代舞台。"""
    def _run(conn):
        return conn.execute("UPDATE stage SET sessionid=NULL, state='stopped', lease_id='', updated_at=? "
                            "WHERE id=1 AND sessionid=? AND session_epoch=? AND lease_id=?",
                            (iso(), stage["sessionid"], stage["session_epoch"], stage["lease_id"])).rowcount
    return bool(tx(_run))


def stage_state(state, lease=None):
    def _run(conn):
        if lease is None:
            conn.execute("UPDATE stage SET state=?,updated_at=? WHERE id=1", (state, iso()))
        else:
            conn.execute("UPDATE stage SET state=?,updated_at=? WHERE id=1 AND lease_id=?", (state, iso(), lease))
    tx(_run)


def stage_age_seconds(stage=None):
    st = stage if stage is not None else stage_get()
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


def loop_flag(on=None, *, cancel_scripts_in=None):
    if on is None:
        row = q1("SELECT value FROM meta WHERE key='loop'")
        return row["value"] == "1" if row else False
    def _run(conn):
        conn.execute("INSERT OR REPLACE INTO meta(key,value) VALUES('loop',?)", ("1" if on else "0",))
        # 仅操作员明确停止循环时清理本房间预排讲解。临时插播、当前句和在途回答不受影响。
        if not on and cancel_scripts_in is not None:
            conn.execute("UPDATE utterance SET state='canceled', reason='loop_off' "
                         "WHERE room_id=? AND kind IN ('script','script_batch') "
                         "AND state IN ('queued','dispatching')", (cancel_scripts_in,))
    tx(_run)
    return on


def scripts():
    row = q1("SELECT value FROM meta WHERE key='scripts'")
    return json.loads(row["value"]) if row else []


def script_review(sku):
    row = q1("SELECT value FROM meta WHERE key=?", ("script_review:" + str(sku),))
    if not row:
        return None
    saved = json.loads(row["value"])
    if saved.get("permanent") is True:
        # 价格、保修等单独到期。日期提醒不参与循环稿的排播判定。
        return {**saved, "valid": True}
    return {**saved, "valid": saved["until"] >= today()}


def script_fact_notice(review):
    if not review or not review.get("permanent"):
        return ""
    day = today()
    dates = review.get("fact_dates", {})
    labels = {"price": "价格", "warranty": "保修", "repair": "维修", "returns": "退换"}
    messages = []
    for expired, suffix in ((True, "已过期"), (False, "今天到期")):
        fields = [labels.get(k, k) for k, end in dates.items() if (end < day if expired else end == day)]
        if fields:
            messages.append("、".join(fields) + "资料" + suffix)
    return "，".join(messages)


def script_ready(sku, mode):
    if mode != "live":
        return True
    return bool((script_review(sku) or {}).get("valid"))


def set_scripts(items, actor="operator", *, sku_only="", approved_until="", permanent=False, expected_version=None, _conn=None):
    """替换讲稿。单品保存保留其他 SKU，核对信息随稿件或商品依据变更而失效。"""
    if not isinstance(items, list):
        raise ValueError("scripts 必须是列表")
    clean = []
    for item in items:
        sku = str(item.get("sku") or "").strip()
        text = str(item.get("text") or "").strip()
        if not sku or not text or (sku_only and sku != sku_only):
            raise ValueError("每条讲解稿都必须有正确的 sku 和 text")
        clean.append({"sku": sku, "text": text})
    if not clean:
        raise ValueError("讲解稿不能为空")
    if type(permanent) is not bool or (permanent and approved_until):
        raise ValueError("请选择长期有效或指定日期，不能同时使用。")
    if permanent and (not sku_only or type(expected_version) is not int):
        raise ValueError("长期有效需要指定商品和当前资料版本。")
    if approved_until:
        _check_day("核对有效期", approved_until)
        if not sku_only or approved_until < today() or expected_version is None:
            raise ValueError("正式讲稿需要当前资料版本和未过期的核对日期")

    def _run(conn):
        version = int(conn.execute("SELECT value FROM meta WHERE key='catalog_version'").fetchone()["value"])
        if expected_version is not None and int(expected_version) != version:
            raise ValueError("商品资料或讲稿已更新，请刷新核实后再保存")
        deleted = {r["sku"] for r in conn.execute("SELECT sku FROM product WHERE status='deleted'")}
        if any(item["sku"] in deleted for item in clean):
            raise ValueError("该商品在回收站中，请恢复后再编辑")
        if sku_only:
            previous = conn.execute("SELECT value FROM meta WHERE key='scripts'").fetchone()
            original = json.loads(previous["value"]) if previous else []
            same_text = [x["text"] for x in original if x.get("sku") == sku_only] == [x["text"] for x in clean]
            all_items = original if same_text else [x for x in original if x.get("sku") != sku_only] + clean
            conn.execute("DELETE FROM meta WHERE key=?", ("script_review:" + sku_only,))
        else:
            all_items = clean
            conn.execute("DELETE FROM meta WHERE key GLOB 'script_review:*'")
        if approved_until or permanent:
            if not conn.execute("SELECT 1 FROM product WHERE sku=? AND status='active'", (sku_only,)).fetchone():
                raise ValueError("核对正式讲稿前，请先启用已核实的商品")
            row = conn.execute("SELECT MIN(valid_to) AS end FROM fact WHERE sku=? AND status='approved' "
                               "AND speakable=1 AND is_test=0 AND valid_to>=?", (sku_only, today())).fetchone()
            if not permanent and row["end"] and approved_until > row["end"]:
                raise ValueError(f"讲稿核对日期不能超过商品资料有效期 {row['end']}")
            review = {"version": version + 1, "by": actor, "at": iso(), "until": approved_until}
            if permanent:
                dated = conn.execute("SELECT field,valid_to FROM fact WHERE sku=? AND status='approved' "
                                     "AND speakable=1 AND is_test=0 AND valid_to<>'' ORDER BY field", (sku_only,))
                review.update(permanent=True, fact_dates={r["field"]:r["valid_to"] for r in dated})
            conn.execute("INSERT INTO meta(key,value) VALUES(?,?)", ("script_review:" + sku_only, json.dumps(review)))
        conn.execute("UPDATE meta SET value=CAST(value AS INTEGER)+1 WHERE key='catalog_version'")
        conn.execute("UPDATE utterance SET state='canceled',reason='scripts_changed' "
                     "WHERE kind IN ('script','script_batch') AND state IN ('queued','dispatching')")
        if not sku_only or not same_text:
            conn.execute("INSERT OR REPLACE INTO meta(key,value) VALUES('scripts',?)",
                         (json.dumps(all_items, ensure_ascii=False),))
        conn.execute("INSERT INTO audit(at,actor,action,detail) VALUES(?,?,?,?)",
                     (iso(), actor, "scripts.update", f"{sku_only or '全部'} {len(clean)} 条 " +
                      ("长期有效" if permanent else f"核对至 {approved_until or '未核对'}")))
        return len(all_items)
    return _run(_conn) if _conn is not None else tx(_run)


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


def switch_by_request(room_id, request_id):
    row = q1("SELECT * FROM switch WHERE room_id=? AND request_id=?", (room_id, request_id))
    return dict(row) if row else None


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
        expected_card = f"mock-{s['to_sku']}"
        if not observed_card_id:
            return "observed_missing"
        if kind == "assistant" and (actor != "assistant" or not s["request_id"].startswith("shop:")
                                    or not observed_card_id.startswith("wx:") or not evidence.strip()):
            return "card_mismatch"
        if kind == "mock" and observed_card_id != expected_card:
            return "card_mismatch"
        if kind == "manual" and (not evidence.strip() or observed_card_id.lower().startswith("mock-")
                                 or (s["to_sku"] != cur["sku"] and observed_card_id == cur["card_id"])):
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
                     evidence="local-simulation", actor="operator", observed_sku=""):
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
        elif kind == "manual":
            sku = observed_sku
            if (not room_id or expected_epoch is None or not evidence.strip()
                    or observed_card_id.lower().startswith("mock-")
                    or not sku or sku not in (s["from_sku"], s["to_sku"])
                    or (sku != cur["sku"] and observed_card_id == cur["card_id"])):
                return "card_mismatch"
        else:
            return "card_mismatch"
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


def switches_recent(limit=10, room=None):
    where, args = (" WHERE room_id=?", (room, limit)) if room is not None else ("", (limit,))
    return [dict(r) for r in q("SELECT * FROM switch" + where + " ORDER BY created_at DESC, rowid DESC LIMIT ?", args)]


def audit_tail(limit=30):
    return [dict(r) for r in q("SELECT * FROM audit ORDER BY id DESC LIMIT ?", (limit,))]


def stats(queue=None):
    return {
        "catalog_version": catalog_version(),
        "products": q1("SELECT COUNT(*) AS n FROM product WHERE status<>'deleted'")["n"],
        "inbox": comment_counts(),
        "queue": len(queue if queue is not None else queue_snapshot()),
        "loop": loop_flag(),
    }
