"""專案與小型 KV：讀寫**本站庫**（計畫 iamdirector-appletoken_f9b1fe P4，2026-11-03）。

以前這兩樣存在 AppleToken 的 console（`/internal/studio/projects…`、
`/internal/studio/kv/{key}`），這裡只是代理。切割之後改讀寫本站的
`studio_projects`／`studio_project_items`／`studio_kv`（002_content.sql）。

**表沒有改**：那三張表的 `tenant_id` 在 004_foreign_keys.sql 就已經是
`REFERENCES users(id)`——本站的「租戶」就是那個創作者自己。所以這裡一律
用 `tenant_id = 使用者 id`，不另開欄位。

**回應形狀照 console 那兩支 controller 抄**（ui2.html 與 cli/ 都照那個形狀寫）：
    GET  projects       {"projects": [{id,name,created_at,item_count}], "items": {item_id: [project_id…]}}
    create              {"id","name","item_count":0}
    delete／items       {"ok": true}
    kv get              {"key","value","bytes","updated_at"}
    kv put              {"key","bytes"}
    kv delete           {"key","deleted"}
錯誤一律拋 StoreError(code, {"error": {"code","message"}})——跟 console 的
`fail()` 同一個形狀，studio_admin 那側的解包邏輯不用改。

上限也照抄：專案 200 個、名稱 1–60 字（同名不分大小寫算重複，由
`studio_projects_name_uniq` 擋）、KV 單筆 256 KB（由 `studio_kv_bytes_check` 擋）。
"""
import json
import secrets
import re
import threading
import time

import agent_tx

MAX_PROJECTS = 200
NAME_MAX = 60
KV_MAX_BYTES = 262144
ITEM_KIND = "job"
KEY_RE = re.compile(r"^[a-z0-9_-]{1,32}$")
UUID_RE = re.compile(r"^[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12}$")
ITEM_RE = re.compile(r"^[A-Za-z0-9_-]{1,64}$")


class StoreError(RuntimeError):
    def __init__(self, code, err_code, message):
        super().__init__(message)
        self.code = code
        self.body = {"error": {"code": err_code, "message": message}}


def _iso(v):
    return v.isoformat() if hasattr(v, "isoformat") else v


# ─────────────────────────────────────────────── 專案

def list_projects(conn, uid):
    with conn.cursor() as cur:
        cur.execute(
            "SELECT p.id, p.name, p.created_at, count(i.item_id)"
            "  FROM studio_projects p"
            "  LEFT JOIN studio_project_items i ON i.project_id = p.id"
            " WHERE p.tenant_id = %s"
            " GROUP BY p.id, p.name, p.created_at"
            " ORDER BY p.created_at", (uid,))
        projects = [{"id": str(r[0]), "name": r[1], "created_at": _iso(r[2]),
                     "item_count": int(r[3])} for r in cur.fetchall()]
        cur.execute(
            "SELECT item_id, project_id FROM studio_project_items"
            " WHERE tenant_id = %s AND item_kind = %s", (uid, ITEM_KIND))
        items = {}
        for item_id, pid in cur.fetchall():
            items.setdefault(item_id, []).append(str(pid))
    return {"projects": projects, "items": items}


def create_project(conn, uid, name):
    name = (name or "").strip()
    if not name or len(name) > NAME_MAX:
        raise StoreError(400, "bad_name", "專案名稱要有 1–%d 個字" % NAME_MAX)
    with conn.cursor() as cur:
        cur.execute("SELECT count(*) FROM studio_projects WHERE tenant_id = %s", (uid,))
        if cur.fetchone()[0] >= MAX_PROJECTS:
            raise StoreError(409, "too_many", "專案數已達上限 %d 個" % MAX_PROJECTS)
        # ON CONFLICT 不寫欄位：唯一索引是運算式（lower(btrim(name))），
        # 撞到就是同名。不用 try/except 接 UniqueViolation——那會讓整個交易作廢。
        cur.execute(
            "INSERT INTO studio_projects (tenant_id, name, created_by) VALUES (%s, %s, %s)"
            " ON CONFLICT DO NOTHING RETURNING id", (uid, name, uid))
        row = cur.fetchone()
    if row is None:
        raise StoreError(409, "duplicate_name", "已經有同名的專案了")
    return {"id": str(row[0]), "name": name, "item_count": 0}


def _check_pid(pid):
    if not UUID_RE.match(pid or ""):
        raise StoreError(400, "bad_id", "專案 id 不合法")


def rename_project(conn, uid, pid, name):
    """改專案名稱（2026-11-15 VM 驗收 F2：作品與專案原本只能在建立時取名）。

    規則跟建立一樣：1–60 字、同一個人底下不分大小寫不能重名。同名用 NOT EXISTS
    先擋，不靠唯一索引丟例外——例外會讓整個交易作廢。改成自己原本的名字（只差大小寫）照樣成功。
    授權只要 studio_projects 的 name 欄位 UPDATE（grants-studio_app-rename.sql）。
    """
    _check_pid(pid)
    name = (name or "").strip()
    if not name or len(name) > NAME_MAX:
        raise StoreError(400, "bad_name", "專案名稱要有 1–%d 個字" % NAME_MAX)
    with conn.cursor() as cur:
        cur.execute(
            "UPDATE studio_projects SET name = %s"
            " WHERE tenant_id = %s AND id = %s::uuid"
            "   AND NOT EXISTS (SELECT 1 FROM studio_projects q"
            "                    WHERE q.tenant_id = %s AND q.id <> %s::uuid"
            "                      AND lower(btrim(q.name)) = lower(btrim(%s)))"
            " RETURNING id", (name, uid, pid, uid, pid, name))
        if cur.fetchone() is None:
            cur.execute("SELECT 1 FROM studio_projects WHERE tenant_id = %s AND id = %s::uuid", (uid, pid))
            if cur.fetchone() is None:
                raise StoreError(404, "not_found", "找不到這個專案")
            raise StoreError(409, "duplicate_name", "已經有同名的專案了")
    return {"id": pid, "name": name}


def delete_project(conn, uid, pid):
    _check_pid(pid)
    with conn.cursor() as cur:
        cur.execute("DELETE FROM studio_projects WHERE tenant_id = %s AND id = %s::uuid",
                    (uid, pid))
        if cur.rowcount == 0:
            raise StoreError(404, "not_found", "找不到這個專案")
    return {"ok": True}


def owns_project(conn, uid, pid):
    """這個專案是不是這個人的（AI 分鏡掛在專案下時用，2026-11-14）。別人的、不存在的一律 False。"""
    if not UUID_RE.match(pid or ""):
        return False
    with conn.cursor() as cur:
        cur.execute("SELECT 1 FROM studio_projects WHERE tenant_id = %s AND id = %s::uuid", (uid, pid))
        return cur.fetchone() is not None


def attach_item(conn, uid, pid, item_id):
    _check_pid(pid)
    if not ITEM_RE.match(item_id or ""):
        raise StoreError(400, "bad_item", "item_id 不合法")
    with conn.cursor() as cur:
        cur.execute("SELECT 1 FROM studio_projects WHERE tenant_id = %s AND id = %s::uuid",
                    (uid, pid))
        if cur.fetchone() is None:
            raise StoreError(404, "not_found", "找不到這個專案")
        cur.execute(
            "INSERT INTO studio_project_items (project_id, tenant_id, item_kind, item_id, added_by)"
            " VALUES (%s::uuid, %s, %s, %s, %s) ON CONFLICT DO NOTHING",
            (pid, uid, ITEM_KIND, item_id, uid))
    return {"ok": True}


def detach_item(conn, uid, pid, item_id):
    _check_pid(pid)
    with conn.cursor() as cur:
        cur.execute(
            "DELETE FROM studio_project_items WHERE tenant_id = %s AND project_id = %s::uuid"
            "   AND item_kind = %s AND item_id = %s", (uid, pid, ITEM_KIND, item_id))
    return {"ok": True}


# ─────────────────────────────────────────────── 小型 KV

def _check_key(key):
    if not KEY_RE.match(key or ""):
        raise StoreError(400, "invalid_key", "key 只允許小寫英數與 - _，長度 1–32")


def kv_get(conn, uid, key):
    _check_key(key)
    with conn.cursor() as cur:
        cur.execute("SELECT value, bytes, updated_at FROM studio_kv"
                    " WHERE tenant_id = %s AND key = %s", (uid, key))
        row = cur.fetchone()
    if row is None:
        return {"key": key, "value": None, "bytes": None, "updated_at": None}
    # psycopg 已經把 jsonb 解成 Python 物件（JSON 字串會變成 str，不要再 loads 一次）。
    return {"key": key, "value": row[0], "bytes": row[1], "updated_at": _iso(row[2])}


def kv_get_many(conn, uid, keys):
    """一次讀好幾個鍵（工作台首次載入合併讀取，計畫 e1cadd t1）。

    回 {key: value}，沒存過的鍵是 None——跟 kv_get 的「沒存過不是錯」同一個語意。
    一條 SELECT，不是逐鍵查：合併的整個意義就是這一趟只開一條連線。
    """
    keys = list(dict.fromkeys(keys))          # 去重、保留順序
    for k in keys:
        _check_key(k)
    out = {k: None for k in keys}
    if not keys:
        return out
    with conn.cursor() as cur:
        cur.execute("SELECT key, value FROM studio_kv"
                    " WHERE tenant_id = %s AND key = ANY(%s)", (uid, keys))
        for k, v in cur.fetchall():
            out[k] = v
    return out


def kv_put(conn, uid, key, value):
    _check_key(key)
    # 位元組數照 console 的算法（JSON、不跳脫非 ASCII），上限才對得上。
    blob = json.dumps(value, ensure_ascii=False, separators=(",", ":"))
    n = len(blob.encode("utf-8"))
    if n > KV_MAX_BYTES:
        raise StoreError(413, "too_large", "資料 %d bytes，超過 %d bytes 上限" % (n, KV_MAX_BYTES))
    if agent_tx.on():                         # 同名覆蓋前先留版本（STUDIO_AGENT_TX，預設 off）
        agent_tx.before_write(conn, uid, key, value)
    with conn.cursor() as cur:
        cur.execute(
            "INSERT INTO studio_kv (tenant_id, key, value, bytes, updated_by)"
            " VALUES (%s, %s, %s::jsonb, %s, %s)"
            " ON CONFLICT (tenant_id, key) DO UPDATE SET value = EXCLUDED.value,"
            "   bytes = EXCLUDED.bytes, updated_by = EXCLUDED.updated_by, updated_at = now()",
            (uid, key, blob, n, uid))
    return {"key": key, "bytes": n}


def kv_delete(conn, uid, key):
    _check_key(key)
    if agent_tx.on():
        agent_tx.before_write(conn, uid, key, deleting=True)
    with conn.cursor() as cur:
        cur.execute("DELETE FROM studio_kv WHERE tenant_id = %s AND key = %s", (uid, key))
        return {"key": key, "deleted": cur.rowcount > 0}


# ── Agent 建作品（P1 的 create_work）──────────────────────────
#
# 一部作品＝一個專案＋它自己那一格分鏡（ui2.html 的 boardKey：'sb_' + 專案 id 去連字號前 29 碼）。
# 分鏡那一格是工作台自己的鍵（cli tools.UI_OWNED_STORE_KEY_PREFIXES），Agent 直接 store_put 要 delete 權限；
# 這裡在**同一個交易**裡先建一個全新的專案再寫它的分鏡——新專案那一格本來就是空的，蓋不到任何東西。
# 形狀照 ui2.html 主線寫分鏡的那一份（{sid, prompt, seconds, pick}），主線打開就看得到。
WORK_SHOTS_MAX = 30
WORK_PROMPT_MAX = 2000


def board_key(pid):
    return "sb_" + str(pid).replace("-", "")[:29]


def normalize_shots(shots):
    if not isinstance(shots, list) or not 1 <= len(shots) <= WORK_SHOTS_MAX:
        raise StoreError(400, "bad_shots", "分鏡要有 1–%d 鏡" % WORK_SHOTS_MAX)
    out = []
    for i, s in enumerate(shots, 1):
        s = s if isinstance(s, dict) else {"prompt": s}
        p = s.get("prompt")
        if not isinstance(p, str) or not p.strip() or len(p) > WORK_PROMPT_MAX:
            raise StoreError(400, "bad_shots", "第 %d 鏡的 prompt 要有 1–%d 個字" % (i, WORK_PROMPT_MAX))
        sec = s.get("seconds")
        if sec not in (None, ""):
            if isinstance(sec, bool) or not isinstance(sec, (int, float)) or not 1 <= sec <= 30:
                raise StoreError(400, "bad_shots", "第 %d 鏡的 seconds 要是 1–30 的數字" % i)
        out.append({"sid": "s%s%02d" % (secrets.token_hex(5), i), "prompt": p.strip(),
                    "seconds": sec if sec not in (None, "") else None, "pick": True})
    return out


# ── Agent 精準改一鏡／搬一鏡（遠端 MCP 的 shot_edit、shot_move，11-21）────────
#
# 不整份覆蓋：呼叫端帶「它讀到的樣子」（這一鏡的原文、整份的鏡頭順序），對不上就回 409 conflict 並附目前的樣子，
# 不蓋掉人或另一個 Agent 剛改的。寫入用條件式 UPDATE（WHERE value = 讀到的那份）：讀與寫之間有人存過，
# 這一句改到 0 列＝衝突。不用 SELECT … FOR UPDATE——桌面本機的 SQLite 翻譯沒有那個寫法，條件式寫入兩邊都成立。
_UNSET = object()


def _shot_at(board, shot):
    """shot：1 起算的第幾鏡，或 sid。"""
    if isinstance(shot, int) and not isinstance(shot, bool):
        return shot - 1 if 1 <= shot <= len(board) else None
    if isinstance(shot, str) and shot:
        for i, x in enumerate(board):
            if isinstance(x, dict) and x.get("sid") == shot:
                return i
    return None


def _board_read(conn, uid, pid):
    _check_pid(pid)
    key = board_key(pid)
    board = kv_get(conn, uid, key).get("value")
    if not isinstance(board, list) or not board:
        raise StoreError(404, "not_found", "找不到這部作品的分鏡")
    return key, board


def _conflict(message, current):
    e = StoreError(409, "conflict", message)
    e.body["current"] = current
    return e


def _shot_view(board, idx):
    """一鏡現在的樣子（409 的 current）：{shot, sid, prompt, seconds}；那一鏡已經不在了是 None。"""
    if idx is None or not 0 <= idx < len(board):
        return None
    sh = board[idx] if isinstance(board[idx], dict) else {"prompt": str(board[idx])}
    return {"shot": idx + 1, "sid": sh.get("sid"), "prompt": sh.get("prompt"), "seconds": sh.get("seconds")}


def _order(board):
    return [x.get("sid") if isinstance(x, dict) else None for x in board]


def _board_cas(conn, uid, key, old, new, current_of):
    """比對後寫入（讀到的 old 跟庫裡一樣才寫）。寫不進去＝讀完之後有人改了：重讀庫裡**現在那一份**，
    用 current_of(現在的分鏡) 算 409 的 current（不是我們準備要寫的那份——Agent 要照現在的重新決定）。"""
    dump = lambda v: json.dumps(v, ensure_ascii=False, separators=(",", ":"))
    blob = dump(new)
    n = len(blob.encode("utf-8"))
    if n > KV_MAX_BYTES:
        raise StoreError(413, "too_large", "資料 %d bytes，超過 %d bytes 上限" % (n, KV_MAX_BYTES))
    if agent_tx.on():                         # 條件寫入沒寫成會拋 409，同一個交易回滾，這份版本也不留
        agent_tx.before_write(conn, uid, key, new, old=(True, old))
    with conn.cursor() as cur:
        cur.execute("UPDATE studio_kv SET value = %s::jsonb, bytes = %s, updated_by = %s, updated_at = now()"
                    " WHERE tenant_id = %s AND key = %s AND value = %s::jsonb",
                    (blob, n, uid, uid, key, dump(old)))
        if cur.rowcount != 1:
            now = kv_get(conn, uid, key).get("value")
            raise _conflict("分鏡在你讀過之後被改過了，沒有寫入；照 current 重新讀過再改",
                            current_of(now if isinstance(now, list) else []))
    return n


def shot_edit(conn, uid, pid, shot, expect, prompt=_UNSET, seconds=_UNSET):
    """改一鏡的 prompt／seconds。expect＝呼叫端讀到的這一鏡 prompt；跟現在的不一樣就 409（附這一鏡現在的樣子）。"""
    if prompt is _UNSET and seconds is _UNSET:
        raise StoreError(400, "nothing", "要給 prompt 或 seconds 至少一項")
    if not isinstance(expect, str):
        raise StoreError(400, "bad_expect", "expect 要是你讀到的這一鏡 prompt（字串），用來確認沒有人在你之後改過")
    if prompt is not _UNSET and (not isinstance(prompt, str) or not prompt.strip() or len(prompt) > WORK_PROMPT_MAX):
        raise StoreError(400, "bad_prompt", "prompt 要有 1–%d 個字" % WORK_PROMPT_MAX)
    if seconds is not _UNSET and seconds is not None and (
            isinstance(seconds, bool) or not isinstance(seconds, (int, float)) or not 1 <= seconds <= 30):
        raise StoreError(400, "bad_seconds", "seconds 要是 1–30 的數字，或 null")
    key, board = _board_read(conn, uid, pid)
    idx = _shot_at(board, shot)
    if idx is None:
        raise StoreError(404, "no_shot", "這部作品沒有這一鏡（shot 用 1 起算的第幾鏡，或 sid）")
    cur_shot = board[idx] if isinstance(board[idx], dict) else {"prompt": str(board[idx])}
    if str(cur_shot.get("prompt") or "") != expect:
        raise _conflict("第 %d 鏡在你讀過之後被改過了，沒有寫入" % (idx + 1), _shot_view(board, idx))
    sh = dict(cur_shot)                         # 其他欄位（dc、pick…）原樣留著
    if prompt is not _UNSET:
        sh["prompt"] = prompt.strip()
    if seconds is not _UNSET:
        sh["seconds"] = seconds
    new = list(board)
    new[idx] = sh
    sid = sh.get("sid")
    # 搶寫輸了：current 是現在庫裡的這一鏡（有 sid 照 sid 找——可能已經被搬到別的位置）
    _board_cas(conn, uid, key, board, new, lambda b: _shot_view(b, _shot_at(b, sid) if sid else idx))
    return {"key": key, "shot": idx + 1, "sid": sh.get("sid"), "prompt": sh.get("prompt"), "seconds": sh.get("seconds"),
            "prev": {"prompt": cur_shot.get("prompt"), "seconds": cur_shot.get("seconds")}}


def shot_move(conn, uid, pid, shot, to, expect_order):
    """把一鏡搬到第 to 鏡（1 起算）。expect_order＝呼叫端讀到的整份 sid 順序；跟現在的不一樣就 409（附現在的順序）。"""
    if not isinstance(expect_order, list) or not all(isinstance(x, str) for x in expect_order):
        raise StoreError(400, "bad_expect", "expect_order 要是你讀到的每一鏡 sid（照順序），用來確認沒有人在你之後改過")
    key, board = _board_read(conn, uid, pid)
    order = [x.get("sid") if isinstance(x, dict) else None for x in board]
    if order != expect_order:
        raise _conflict("分鏡的順序在你讀過之後變了，沒有搬", {"order": order})
    idx = _shot_at(board, shot)
    if idx is None:
        raise StoreError(404, "no_shot", "這部作品沒有這一鏡（shot 用 1 起算的第幾鏡，或 sid）")
    if isinstance(to, bool) or not isinstance(to, int) or not 1 <= to <= len(board):
        raise StoreError(400, "bad_to", "to 要是 1–%d（搬到第幾鏡）" % len(board))
    new = list(board)
    moved = new.pop(idx)
    new.insert(to - 1, moved)
    _board_cas(conn, uid, key, board, new, lambda b: {"order": _order(b)})
    return {"key": key, "sid": moved.get("sid") if isinstance(moved, dict) else None, "from": idx + 1, "to": to,
            "order": [x.get("sid") if isinstance(x, dict) else None for x in new], "prev_order": order}


# ── 畫面存整份分鏡時，跟 Agent 剛寫的那幾鏡逐鏡合併（桌面本機 studio_local._board_merge、網頁 studio_admin 共用）──
#
# 核心是 merge_shots：給「畫面送來的整份」、「伺服器現在那份」、哪幾鏡是 Agent 在畫面上次同步之後寫的（late）、
# 其中哪幾鏡人也改過（touched），照欄位逐鏡合併：
#     人沒動那一鏡 → 那幾個欄位留伺服器上 Agent 寫的
#     人也改了     → 以人為準；prev 對照表裡的欄位（dc → dc_prev）把 Agent 那份留著，可以拿回來
# 兩邊怎麼知道 late／touched 不一樣：
#     桌面本機   畫面存檔時帶 {rev, touched}（dirctl-mcp），rev 之後 Agent 寫過的就是 late
#     網頁       畫面不帶 rev；伺服器記下 Agent 寫之前的樣子（base）與寫的樣子（agent），三方比對：
#                畫面送來的跟 base 一樣＝畫面還是舊的（late、人沒動）；跟 base、agent 都不一樣＝人改過（touched）
# 放在這裡而不是新檔：桌面版打包清單已經有 studio_store，新增根目錄模組要另外改桌面 repo 的打包清單。
DC_FIELDS = ("dc", "dc_prev")
DC_PREV = {"dc": "dc_prev"}
TEXT_FIELDS = ("prompt", "seconds")


def merge_shots(value, server, late, touched, fields, prev=None):
    """回 (合併後的整份, 合併了哪幾鏡)。value 不會被改動（逐鏡複製）。"""
    prev = prev or {}
    by = {s.get("sid"): s for s in (server if isinstance(server, list) else []) if isinstance(s, dict) and s.get("sid")}
    out, merged = [], []
    for i, s in enumerate(value):
        sid = s.get("sid") if isinstance(s, dict) else None
        if sid not in late or sid not in by:
            out.append(s)
            continue
        s, a = dict(s), by[sid]
        if sid in touched:                             # 人也改了：以人為準，Agent 的那份留著可以拿回來
            for k, pk in prev.items():
                if a.get(k) and a.get(k) != s.get(k):
                    s[pk] = a[k]
            kept = "human"
        else:                                          # 人沒動：留 Agent 寫的
            for k in fields:
                s.pop(k, None)
                if a.get(k):
                    s[k] = a[k]
            kept = "agent"
        merged.append(dict({"shot": i + 1, "sid": sid, "kept": kept}, **{k: s.get(k) for k in fields}))
        out.append(s)
    return out, merged


def merge_order(value, base_order, agent_order):
    """搬鏡：畫面送來的順序還是 Agent 搬之前的（base_order）→ 照 Agent 的順序排；人自己也動過順序就照人的。"""
    sids = [s.get("sid") if isinstance(s, dict) else None for s in value]
    if not agent_order or sids != list(base_order or []):
        return value, False
    pos = {sid: i for i, sid in enumerate(agent_order)}
    out = sorted(value, key=lambda s: pos.get(s.get("sid") if isinstance(s, dict) else None, len(agent_order)))
    return out, out != value


class AgentWrites:
    """網頁版：記 Agent 經 shot_edit／shot_move 寫了哪幾鏡（寫之前與寫之後的樣子），給畫面存檔時三方比對。

    只放記憶體：程序重開就沒了——那時候退回整份寫入（＝以前的行為），不會誤合併。一筆最多留 TTL 秒。"""
    TTL = 6 * 3600
    MAX_KEYS = 2000

    def __init__(self, fields=TEXT_FIELDS):
        self._lock = threading.Lock()
        self._d = {}                                   # (uid, key) → {"shots": {sid: {base, agent, at}}, "order": {...}|None}
        self.fields = tuple(fields)                    # 比對哪幾欄（預設 prompt／seconds；網頁版導演控制另開一份比 dc，④D）

    def _slot(self, uid, key):
        k = (str(uid), key)
        slot = self._d.get(k)
        if slot is None:
            if len(self._d) >= self.MAX_KEYS:
                self._d.pop(next(iter(self._d)))
            slot = self._d[k] = {"shots": {}, "order": None}
        return slot

    def _expire(self, slot, now):
        slot["shots"] = {sid: e for sid, e in slot["shots"].items() if now - e["at"] < self.TTL}
        if slot["order"] and now - slot["order"]["at"] >= self.TTL:
            slot["order"] = None

    def edit(self, uid, key, sid, base, agent):
        with self._lock:
            slot = self._slot(uid, key)
            old = slot["shots"].get(sid)
            # 連改兩次：base 留第一次之前的（畫面記憶體裡可能還是那一版）
            slot["shots"][sid] = {"base": old["base"] if old else dict(base), "agent": dict(agent), "at": time.time()}

    def move(self, uid, key, base_order, agent_order):
        with self._lock:
            slot = self._slot(uid, key)
            old = slot["order"]
            slot["order"] = {"base": list(old["base"] if old else base_order), "agent": list(agent_order), "at": time.time()}

    def plan(self, uid, key, value):
        """畫面送來 value 時要怎麼合併：回 (合併後, 說明)。寫不寫合併後的由呼叫端照模式決定（shadow 只記 log）。
        Agent 寫的版本用這裡記下的那份（就是 Agent 那一次寫進去的），不另外讀庫。

        說明＝{"merged": [...], "order": bool}；沒有要合併的回 (value, None)。"""
        if not isinstance(value, list):
            return value, None
        now = time.time()
        with self._lock:
            slot = self._d.get((str(uid), key))
            if not slot:
                return value, None
            self._expire(slot, now)
            pend = {sid: dict(e) for sid, e in slot["shots"].items()}
            order = dict(slot["order"]) if slot["order"] else None
        pick = lambda s: {k: s.get(k) for k in self.fields}
        incoming = {s.get("sid"): s for s in value if isinstance(s, dict) and s.get("sid")}
        late, touched, done = set(), set(), set()
        for sid, e in pend.items():
            s = incoming.get(sid)
            if s is None:                              # 人把那一鏡刪了：照人的
                done.add(sid)
                continue
            cur = pick(s)
            if cur == e["base"]:
                late.add(sid)                          # 畫面還是舊的：留 Agent 寫的
            else:
                done.add(sid)                          # 已經同步（跟 agent 一樣）或人改過：照畫面送來的，不用再記
                if cur != e["agent"]:
                    touched.add(sid)
        server = [dict(e["agent"], sid=sid) for sid, e in pend.items()]
        out, merged = merge_shots(value, server, late, set(), self.fields)
        reordered = False
        if order:
            out, reordered = merge_order(out, order["base"], order["agent"])
        # 「該合併的」記錄（late）合併之後也留著：畫面記憶體還是舊的，下一次存檔還會送舊的來，要照樣擋；
        # 等畫面送來的已經跟 Agent 一樣（同步了）或人改過了（done）才拿掉。apply 只決定這一次寫不寫合併後的。
        with self._lock:
            slot = self._d.get((str(uid), key))
            if slot:
                for sid in done:
                    slot["shots"].pop(sid, None)
                if order and not reordered:
                    slot["order"] = None
        if not merged and not reordered:
            return value, None
        return out, {"merged": merged, "order": reordered, "human": sorted(touched)}


def meta_key(pid):
    """這部作品用的範本與欄位（P2）：{template, fields}。送件的 payload 與後製計畫每次都由範本程式從欄位重新組
    （templates.build），不存組好的那一份——存了就有人能改掉 negative。"""
    return "tp_" + str(pid).replace("-", "")[:29]


def create_work(conn, uid, name, shots, meta=None):
    lst = normalize_shots(shots)
    proj = create_project(conn, uid, name)
    kv_put(conn, uid, board_key(proj["id"]), lst)
    out = {"project_id": proj["id"], "name": proj["name"], "shots": len(lst), "board_key": board_key(proj["id"])}
    if meta:
        kv_put(conn, uid, meta_key(proj["id"]), meta)
        out["template"] = meta.get("template")
    return out


def work_get(conn, uid, pid):
    """一部作品的全部（使用回饋 #1 第 5 條）：名字、分鏡（sid／prompt／seconds），範本作品再帶 template 與 fields。"""
    _check_pid(pid)
    with conn.cursor() as cur:
        cur.execute("SELECT name FROM studio_projects WHERE tenant_id = %s AND id = %s::uuid", (uid, pid))
        row = cur.fetchone()
    if row is None:
        raise StoreError(404, "not_found", "找不到這部作品")
    board = kv_get(conn, uid, board_key(pid)).get("value")
    meta = kv_get(conn, uid, meta_key(pid)).get("value")
    out = {"project_id": pid, "name": row[0],
           # sid：shot_edit／shot_move 用它指定那一鏡、比對順序（複製作品時 normalize_shots 會重發，不沿用）
           "shots": [{"sid": s.get("sid"), "prompt": s.get("prompt"), "seconds": s.get("seconds")}
                     for s in (board if isinstance(board, list) else []) if isinstance(s, dict)]}
    if isinstance(meta, dict) and isinstance(meta.get("template"), str):
        out["template"], out["fields"] = meta["template"], meta.get("fields") or {}
    return out


def work_meta(conn, uid, pid):
    _check_pid(pid)
    got = kv_get(conn, uid, meta_key(pid))
    v = got.get("value") if isinstance(got, dict) else None
    if not isinstance(v, dict) or not isinstance(v.get("template"), str):
        raise StoreError(404, "no_template", "這部作品不是用範本建的（沒有範本的送件設定）")
    return v
