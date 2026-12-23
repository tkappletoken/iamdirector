"""每件影片的實際耗時 → 報價旁的預估等待時間（影片分析 P3，開關 STUDIO_ETA_HINT，預設關）。

表是 db/migrations/038_job_timings.sql。三個動作，各自吞掉自己的錯（統計壞了不能擋送件、查進度、報價）：

    note_quote(conn, quote_ref, body)        報價那一刻記模型、解析度、秒數
    note_done(conn, job_id, status)          查進度看到 completed：經 generation_charges 對回 quote_ref、補耗時
    estimate(conn, body)                     最近 RECENT 件的中位數；不到 MIN_SAMPLES 件回 None（不猜、不寫死）

桌面版本機模式（local/studio_local.py，SQLite）用同一套：表是 local/sqlite_store.py 的 local_timings，
完成時從 local_charges → local_quotes 的報價 payload 拿模型、解析度、秒數（note_local_done），estimate(local=True)。

只准 import 標準庫（跟 studio_admin 一起進映像）。
"""
import re

MIN_SAMPLES = 3
RECENT = 30
_RES = re.compile(r"^[0-9A-Za-z]{1,32}$")


def _key(body):
    """(model, resolution, seconds)；model 不合法回 None。resolution／seconds 沒給就是 NULL（跟有給的分開算）。"""
    if not isinstance(body, dict):
        return None
    model = str(body.get("model") or "").strip()
    if not model or len(model) > 200:
        return None
    res = str(body.get("resolution") or "").strip() or None
    if res is not None and not _RES.match(res):
        res = None
    secs = body.get("seconds")
    try:
        secs = int(secs) if secs is not None and str(secs).strip() != "" else None
    except (TypeError, ValueError):
        secs = None
    if secs is not None and not 1 <= secs <= 600:
        secs = None
    return model, res, secs


def note_quote(conn, quote_ref, body):
    k = _key(body)
    if not k or not quote_ref:
        return False
    with conn.cursor() as cur:
        cur.execute("INSERT INTO job_timings (quote_ref, model, resolution, seconds) VALUES (%s, %s, %s, %s) "
                    "ON CONFLICT (quote_ref) DO NOTHING", (str(quote_ref)[:255],) + k)
    return True


def elapsed_of(status):
    """上游進度回應 → 耗時秒數（completed 而且 created_at／completed_at 都是合理的整數才算）。"""
    if not isinstance(status, dict) or status.get("status") != "completed":
        return None
    try:
        e = int(status.get("completed_at")) - int(status.get("created_at"))
    except (TypeError, ValueError):
        return None
    return e if 1 <= e <= 86400 else None


def note_done(conn, job_id, status):
    e = elapsed_of(status)
    if e is None or not job_id:
        return False
    with conn.cursor() as cur:
        cur.execute("UPDATE job_timings t SET elapsed_seconds = %s, completed_at = now() "
                    "FROM generation_charges g WHERE g.upstream_job_id = %s AND t.quote_ref = g.quote_ref "
                    "AND t.elapsed_seconds IS NULL", (e, str(job_id)))
        return cur.rowcount > 0


def note_local_done(conn, job_id, status):
    """桌面本機：這一件的報價 payload（local_charges → local_quotes）拿模型、解析度、秒數，連耗時一起記一列。"""
    e = elapsed_of(status)
    if e is None or not job_id:
        return False
    with conn.cursor() as cur:
        cur.execute("SELECT q.payload FROM local_charges c JOIN local_quotes q ON q.quote_id = c.quote_id "
                    "WHERE c.job_id = %s", (str(job_id),))
        row = cur.fetchone()
        k = _key(row[0] if row and isinstance(row[0], dict) else None)
        if not k:
            return False
        cur.execute("INSERT INTO local_timings (job_id, model, resolution, seconds, elapsed_seconds) "
                    "VALUES (%s, %s, %s, %s, %s) ON CONFLICT (job_id) DO NOTHING", (str(job_id),) + k + (e,))
    return True


def estimate(conn, body, local=False):
    """回 {"est_seconds": 中位數, "samples": n} 或 None（樣本不夠、參數不合法）。"""
    k = _key(body)
    if not k:
        return None
    # NULL 也要對得上（沒給解析度的跟沒給的比）：Postgres 用 IS NOT DISTINCT FROM，SQLite 用 IS。
    # 兩句都寫死（tests/test_sql_grants 靜態讀 SQL 對授權，組出來的字串它讀不到）
    with conn.cursor() as cur:
        if local:
            cur.execute("SELECT elapsed_seconds FROM local_timings WHERE model = %s AND resolution IS %s "
                        "AND seconds IS %s ORDER BY completed_at DESC LIMIT %s", k + (RECENT,))
        else:
            cur.execute("SELECT elapsed_seconds FROM job_timings WHERE model = %s "
                        "AND resolution IS NOT DISTINCT FROM %s AND seconds IS NOT DISTINCT FROM %s "
                        "AND elapsed_seconds IS NOT NULL ORDER BY completed_at DESC LIMIT %s", k + (RECENT,))
        vals = sorted(int(r[0]) for r in cur.fetchall())
    if len(vals) < MIN_SAMPLES:
        return None
    n = len(vals)
    mid = vals[n // 2] if n % 2 else (vals[n // 2 - 1] + vals[n // 2] + 1) // 2
    return {"est_seconds": mid, "samples": n}


def basis(est):
    return "等待時間照本站最近 %d 件同模型、同解析度、同秒數的實際耗時（中位數），只是參考" % est["samples"]
