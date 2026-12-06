import re

MIN_SAMPLES = 3
RECENT = 30
_RES = re.compile(r"^[0-9A-Za-z]{1,32}$")

def _key(body):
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
    k = _key(body)
    if not k:
        return None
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
