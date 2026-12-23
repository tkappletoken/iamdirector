"""Agent 交易式還原（forma 參考研究 F1，開關 STUDIO_AGENT_TX，預設 off）。

Agent 直接改專案的 KV 和分鏡，安全網是「改壞了救得回來」。現在 KV 是同名就覆蓋，覆蓋前的樣子就沒了。
開關打開時：

    寫入前留版本   studio_store 的 kv_put／kv_delete／分鏡條件寫入在**同一個交易**裡先把舊值存進
                   studio_kv_versions（041），內容一樣就不存；每個鍵只留最近 KEEP 份
    checkpoint     把指定的幾個鍵（或一部作品的分鏡）現在的樣子記成一個命名的還原點
    rollback       把還原點裡的每個鍵寫回去（寫回本身也會留版本，所以 rollback 也能 undo）
    undo           把一個鍵退回上一個版本，可以連退好幾步（退過的版本標 undone，不會來回切換）
    list           列還原點與某個鍵的版本（只給摘要，不回內容）

網頁（studio_admin）和桌面本機（local/studio_local，SQLite）用同一份：SQL 只用 sqlite_store 翻得到的寫法。
**留版本失敗絕不擋住原本的寫入**：包在 SAVEPOINT 裡，出錯就退回 SAVEPOINT、照常寫（例如表還沒建）。
開關關著時 studio_store 完全不碰這張表，多一條 SQL 都沒有（tests/test_agent_tx.py 守著）。

只用標準庫。
"""
import json
import os
import re
import secrets

KEEP = 10                      # 每個鍵留幾份版本
MAX_CHECKPOINTS = 30           # 每人留幾個還原點（超過刪最舊的）
MAX_KEYS = 32                  # 一個還原點最多幾個鍵
LABEL_RE = re.compile(r"^[A-Za-z0-9_\-一-鿿]{1,40}$")
KEY_RE = re.compile(r"^[a-z0-9_-]{1,32}$")       # 同 studio_store.KEY_RE
# 伺服器自己寫的紀錄類鍵：不是使用者或 Agent 的內容，留版本只是浪費
SKIP_KEYS = frozenset({"image_recover_log", "image_timeouts", "job_media", "my_sfx", "my_sfx_stored"})
# 只有伺服器寫的鍵：誰都不能用還原點／rollback／undo 動它（本人也不行）。my_sfx_stored 是我的音效的 S3 累計用量，
# 退回舊版本＝把上限退回去（my_sfx_web；/api/store 對這兩個鍵也回 403）
SERVER_KEYS = frozenset({"my_sfx", "my_sfx_stored"})
ORIGINS = ("write", "delete", "checkpoint", "rollback")
OPS = ("checkpoint", "rollback", "undo", "list")


class TxError(ValueError):
    def __init__(self, code, kind, message):
        super().__init__(message)
        self.code, self.kind, self.message = code, kind, message

    @property
    def body(self):
        return {"error": {"code": self.kind, "message": self.message}}


def on(env=None):
    """開關現讀（同 cast_refs.profile_on 的形狀）。"""
    return str((env if env is not None else os.environ).get("STUDIO_AGENT_TX", "off")).strip().lower() in ("on", "1", "true")


def _blob(value):
    return json.dumps(value, ensure_ascii=False, separators=(",", ":"))


def _same(a, b):
    return _blob(a) == _blob(b)


def _insert(cur, uid, key, existed, value, origin, label=None, batch=None):
    blob = _blob(value) if existed else None
    cur.execute("INSERT INTO studio_kv_versions (tenant_id, key, existed, value, bytes, origin, label, batch)"
                " VALUES (%s, %s, %s, %s::jsonb, %s, %s, %s, %s)",
                (uid, key, existed, blob, len(blob.encode("utf-8")) if blob else 0, origin, label, batch))


def _prune(cur, uid, key):
    # 留最近 KEEP 份「寫入」版本；還原點的列由 _prune_checkpoints 管
    cur.execute("DELETE FROM studio_kv_versions WHERE tenant_id = %s AND key = %s AND origin <> 'checkpoint'"
                " AND id < (SELECT id FROM studio_kv_versions WHERE tenant_id = %s AND key = %s"
                "           AND origin <> 'checkpoint' ORDER BY id DESC LIMIT 1 OFFSET %s)",
                (uid, key, uid, key, KEEP - 1))


def _current(cur, uid, key):
    cur.execute("SELECT value FROM studio_kv WHERE tenant_id = %s AND key = %s", (uid, key))
    row = cur.fetchone()
    return (False, None) if row is None else (True, row[0])


def before_write(conn, uid, key, new=None, *, deleting=False, old=None, origin=None):
    """studio_store 寫入前呼叫（呼叫端已確認 on()）。old 已知就傳 (existed, value)，省一次讀。

    在 SAVEPOINT 裡做：任何失敗都退回 SAVEPOINT，不影響呼叫端接著寫。
    """
    if key in SKIP_KEYS:
        return
    with conn.cursor() as cur:
        cur.execute("SAVEPOINT agent_tx")
        try:
            existed, value = old if old is not None else _current(cur, uid, key)
            if deleting and not existed:
                cur.execute("RELEASE SAVEPOINT agent_tx")
                return
            if not deleting and existed and _same(value, new):
                cur.execute("RELEASE SAVEPOINT agent_tx")
                return
            _insert(cur, uid, key, existed, value, origin or ("delete" if deleting else "write"))
            _prune(cur, uid, key)
            cur.execute("RELEASE SAVEPOINT agent_tx")
        except Exception:
            cur.execute("ROLLBACK TO SAVEPOINT agent_tx")
            cur.execute("RELEASE SAVEPOINT agent_tx")


# ── 操作（/api/agent-tx 與 MCP project_tx 的後端）──────────────────

def _label(v):
    if not isinstance(v, str) or not LABEL_RE.match(v):
        raise TxError(400, "bad_label", "label 要是 1–40 個字（中英數、- _）")
    return v


def _keys(body, board_key):
    keys = body.get("keys")
    pid = body.get("project_id")
    out = []
    if keys is not None:
        if not isinstance(keys, list) or not all(isinstance(k, str) and KEY_RE.match(k) for k in keys):
            raise TxError(400, "bad_keys", "keys 要是 KV 鍵的陣列（小寫英數與 - _，1–32 字）")
        out.extend(keys)
    if pid is not None:
        if not isinstance(pid, str) or not re.match(r"^[0-9a-fA-F-]{8,40}$", pid):
            raise TxError(400, "bad_project", "project_id 格式不對")
        out.append(board_key(pid))
    out = list(dict.fromkeys(out))
    if not 1 <= len(out) <= MAX_KEYS:
        raise TxError(400, "bad_keys", "要給 keys 或 project_id，合計 1–%d 個鍵" % MAX_KEYS)
    return out


def _guard(keys, may_write):
    """呼叫者（Agent／權杖）本來就寫不到的鍵，不能借還原點或 undo 繞過去寫。may_write 是 None＝本人（不限，SERVER_KEYS 除外）。"""
    srv = sorted(set(keys) & SERVER_KEYS)
    if srv:
        raise TxError(403, "key_not_allowed", "這幾個鍵只有伺服器能改：%s" % "、".join(srv))
    if may_write is None:
        return
    bad = sorted({k for k in keys if not may_write(k)})
    if bad:
        raise TxError(403, "key_not_allowed", "這幾個鍵 Agent 不能改：%s" % "、".join(bad))


def checkpoint(conn, uid, body, board_key, may_write=None):
    label = _label(body.get("label"))
    keys = _keys(body, board_key)
    _guard(keys, may_write)                             # SERVER_KEYS 不進還原點：rollback 才退不回去
    batch = "ckp_" + secrets.token_hex(8)
    with conn.cursor() as cur:
        for k in keys:
            existed, value = _current(cur, uid, k)
            _insert(cur, uid, k, existed, value, "checkpoint", label, batch)
        # 還原點超過上限：刪最舊的那幾批
        cur.execute("SELECT batch FROM studio_kv_versions WHERE tenant_id = %s AND origin = 'checkpoint'"
                    " GROUP BY batch ORDER BY max(id) DESC", (uid,))
        old = [r[0] for r in cur.fetchall()][MAX_CHECKPOINTS:]
        for b in old:
            cur.execute("DELETE FROM studio_kv_versions WHERE tenant_id = %s AND batch = %s", (uid, b))
    return {"op": "checkpoint", "label": label, "checkpoint": batch, "keys": keys}


def rollback(conn, uid, body, put, delete, may_write=None):
    """put(conn, uid, key, value)／delete(conn, uid, key) 是 studio_store 的寫入（會照常留版本，所以能 undo）。"""
    label = body.get("checkpoint") or body.get("label")
    if not isinstance(label, str) or not label:
        raise TxError(400, "bad_label", "要給 label（或 checkpoint id）")
    with conn.cursor() as cur:
        cur.execute("SELECT batch FROM studio_kv_versions WHERE tenant_id = %s AND origin = 'checkpoint'"
                    " AND (label = %s OR batch = %s) ORDER BY id DESC LIMIT 1", (uid, label, label))
        row = cur.fetchone()
        if row is None:
            raise TxError(404, "no_checkpoint", "沒有這個還原點")
        cur.execute("SELECT key, existed, value FROM studio_kv_versions WHERE tenant_id = %s AND batch = %s ORDER BY id",
                    (uid, row[0]))
        rows = cur.fetchall()
    _guard([r[0] for r in rows], may_write)             # 整批先驗：有一個不准就整個不做，不寫一半
    changed = []
    for key, existed, value in rows:
        e_now, v_now = _read(conn, uid, key)
        if bool(existed) == e_now and (not existed or _same(value, v_now)):
            continue
        if existed:
            put(conn, uid, key, value)
        else:
            delete(conn, uid, key)
        changed.append(key)
    return {"op": "rollback", "checkpoint": row[0], "changed": changed}


def _read(conn, uid, key):
    with conn.cursor() as cur:
        return _current(cur, uid, key)


def undo(conn, uid, body, steps_max=KEEP, may_write=None):
    """把 key 退回上一個版本。直接寫 studio_kv（不經 kv_put，免得退回去這一步又留一份版本、下次 undo 來回切）。"""
    key = body.get("key")
    if not isinstance(key, str) or not KEY_RE.match(key):
        raise TxError(400, "bad_key", "key 要是 KV 鍵（小寫英數與 - _，1–32 字）")
    _guard([key], may_write)
    steps = body.get("steps", 1)
    if isinstance(steps, bool) or not isinstance(steps, int) or not 1 <= steps <= steps_max:
        raise TxError(400, "bad_steps", "steps 要是 1–%d" % steps_max)
    with conn.cursor() as cur:
        cur.execute("SELECT id, existed, value FROM studio_kv_versions WHERE tenant_id = %s AND key = %s"
                    " AND origin <> 'checkpoint' AND undone = %s ORDER BY id DESC LIMIT %s", (uid, key, False, steps))
        rows = cur.fetchall()
        if len(rows) < steps:
            raise TxError(409, "nothing_to_undo", "這個鍵沒有可以退回的版本" if not rows else
                          "只剩 %d 個版本可以退" % len(rows))
        vid, existed, value = rows[-1]
        if existed:
            blob = _blob(value)
            cur.execute("INSERT INTO studio_kv (tenant_id, key, value, bytes, updated_by) VALUES (%s, %s, %s::jsonb, %s, %s)"
                        " ON CONFLICT (tenant_id, key) DO UPDATE SET value = EXCLUDED.value, bytes = EXCLUDED.bytes,"
                        " updated_by = EXCLUDED.updated_by, updated_at = now()",
                        (uid, key, blob, len(blob.encode("utf-8")), uid))
        else:
            cur.execute("DELETE FROM studio_kv WHERE tenant_id = %s AND key = %s", (uid, key))
        for r in rows:
            cur.execute("UPDATE studio_kv_versions SET undone = %s WHERE id = %s AND tenant_id = %s", (True, r[0], uid))
    return {"op": "undo", "key": key, "steps": steps, "existed": bool(existed)}


def listing(conn, uid, body):
    key = body.get("key")
    out = {"op": "list", "checkpoints": []}
    with conn.cursor() as cur:
        cur.execute("SELECT batch, label, count(*), max(created_at) FROM studio_kv_versions"
                    " WHERE tenant_id = %s AND origin = 'checkpoint' GROUP BY batch, label ORDER BY max(id) DESC LIMIT %s",
                    (uid, MAX_CHECKPOINTS))
        out["checkpoints"] = [{"checkpoint": b, "label": l, "keys": n, "at": _iso(t)} for b, l, n, t in cur.fetchall()]
        if key is not None:
            if not isinstance(key, str) or not KEY_RE.match(key):
                raise TxError(400, "bad_key", "key 要是 KV 鍵（小寫英數與 - _，1–32 字）")
            cur.execute("SELECT origin, existed, bytes, undone, created_at FROM studio_kv_versions WHERE tenant_id = %s"
                        " AND key = %s AND origin <> 'checkpoint' ORDER BY id DESC LIMIT %s", (uid, key, KEEP))
            out["key"] = key
            out["versions"] = [{"origin": o, "existed": bool(e), "bytes": b, "undone": bool(u), "at": _iso(t)}
                               for o, e, b, u, t in cur.fetchall()]
    return out


def _iso(t):
    return t.isoformat() if hasattr(t, "isoformat") else t


def run(conn, uid, body, *, board_key, put, delete, may_write=None):
    """/api/agent-tx 的單一入口。body.op ∈ OPS。may_write(key)：呼叫者能不能寫這個鍵（None＝本人，不限）。"""
    if not isinstance(body, dict):
        raise TxError(400, "bad_body", "要給 JSON 物件")
    op = body.get("op")
    if op == "checkpoint":
        return checkpoint(conn, uid, body, board_key, may_write)
    if op == "rollback":
        return rollback(conn, uid, body, put, delete, may_write)
    if op == "undo":
        return undo(conn, uid, body, may_write=may_write)
    if op == "list":
        return listing(conn, uid, body)
    raise TxError(400, "bad_op", "op 只能是 %s" % "／".join(OPS))


def api(conn, uid, body, may_write=None):
    """/api/agent-tx 的處理函式（網頁 studio_admin 與桌面 studio_local 都用這一支）：錯誤換成 studio_store.StoreError，
    兩邊的 _store 出口照同一個形狀回。studio_store 在這裡才 import（它在檔頭 import 這支）。"""
    import studio_store
    try:
        return run(conn, uid, body, board_key=studio_store.board_key, put=studio_store.kv_put, delete=studio_store.kv_delete,
                   may_write=may_write)
    except TxError as e:
        raise studio_store.StoreError(e.code, e.kind, e.message) from None
