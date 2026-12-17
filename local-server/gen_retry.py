"""generation_failed 自動重試（M3，plan_ea79c4；11-20 實測：gputw 首幀約 4 成偶發 generation_failed，重送同樣內容就成功）。

掛在 /api/status 的輪詢（網頁與本機）：上游回終點狀態 → takes.sync_job 同步到記著這個 job 的 take →
**狀態剛變成 failed 的那一次**才判斷要不要重送（不會每次輪詢都重送）：

    1. takes.retry_plan：**錢退了才准**（generation_charges.status 在 takes.REFUNDED，或 take 已標 refunded）；
       own_key 的件本站沒有扣款紀錄，要上游的狀態明講 price_charged＝0 才算退了（own_key_refunded），沒講就 waiting_refund
    2. 次數只算有 parent_take 的那幾支，最多 MAX_RETRIES 次
    3. 送件內容讀原本那張核准卡的 payload（approvals.payload_for_card 記的那份，不另外存）；沒有 → no_payload，留給人
    4. 照舊走報價 → 核准卡（付款方＝原本那張卡鎖定的那一個）：預先授權開著而且在上限內才會自動核准、自動送；
       超過上限或沒開 → 卡片 pending，等人核准（waiting_approval）
    5. 每一次都記一支新的 take（parent_take＝原本那支、reason＝generation_failed、approval_id＝新卡、job_id＝新件）

開關 GEN_RETRY（保護原則，使用者 11-19）：
    off（預設）  什麼都不做：連 sync_job 都不呼叫，/api/status 的回應一字不差
    shadow       同步 take、算出決策，只記 [gen_retry] 原因代碼，不重送、不改回應
    on           照上面送；/api/status 的回應多一欄 retry（只多加，不改原本的欄位）
任何一步出錯 → 不重送、不改原本的回應，只記原因代碼。

品管不合格自動重抽（fb1-gen #4，開關 GEN_RETRY_QC，同樣 off／shadow／on、預設 off）：
    掛在 /api/qc 拿到判定之後（網頁與本機；網頁版的 cached 結果不再觸發）。判定轉成品管報告
    （跟 filming.qc_report.from_qc_verdict 同一個形狀——網頁映像沒有 filming，所以這裡照抄，測試逐筆比對）
    記回那支 take（shadow 起就記，只換 block＝qc 那一份），不合格才重抽：
    1. reason＝qc:<缺點代碼>（小寫加底線；不合格式一律 qc:other）；判定讀不出來（unreadable）不重抽——那是驗片模型的事、不是片的事
    2. 次數分開算：品管重抽最多 MAX_QC_RETRIES 次、只算 reason 是 qc: 的子 take；生成失敗最多 MAX_RETRIES 次、只算 generation_failed 的
       （11-20：在這裡先按 reason 篩，再交給 takes.retake_plan，takes.py 不改）；已定稿、已有通過品管的照 retake_plan 停
    3. 之後跟 generation_failed 同一條：讀原卡 payload → 報價 → 核准卡（上限照算）→ 上限內才自動送
"""
import os
import re
import sys

import approvals
import cast_refs
import studio_store
import takes

MODES = ("off", "shadow", "on")
MAX_RETRIES = 2
MAX_QC_RETRIES = 1
QC_THRESHOLD = 7                  # 同 qc.DEFAULT_THRESHOLD／qc_report.from_qc_verdict 的預設
GEN_REASON = "generation_failed"
QC_PREFIX = "qc:"
# 選 reason 的順序：最該重抽的缺點排前面（數量不對是 #4 的起因）
QC_ORDER = ("count_mismatch", "character_mismatch", "artifacts", "low_score", "color_mismatch")


def _mode(env):
    v = os.environ.get(env, "").strip().lower()
    return v if v in MODES else "off"


def mode():
    return _mode("GEN_RETRY")


def qc_mode():
    return _mode("GEN_RETRY_QC")


def terminal(st):
    """上游狀態是不是終點（成功或失敗）：只有終點才值得同步 take。"""
    s = str((st or {}).get("status") or "").lower() if isinstance(st, dict) else ""
    return s in takes.UPSTREAM_READY or s in takes.UPSTREAM_FAILED


def own_key_refunded(st):
    """own_key 的件：上游的狀態回應明講沒收錢（price_charged＝0）才算退了。沒有這一欄＝不知道＝不重送。"""
    v = (st or {}).get("price_charged") if isinstance(st, dict) else None
    if v is None or isinstance(v, bool):
        return False
    try:
        return float(v) == 0.0
    except (TypeError, ValueError):
        return False


def log(code, extra=""):
    sys.stderr.write("[gen_retry] %s%s\n" % (code, (" " + extra) if extra else ""))


def plan(conn, tenant, job_id, st, charge_status):
    """在一個交易裡：sync_job → retry_plan → 讀卡片 payload。
    回 None（沒有 take 記著、或不是剛變成 failed）或 {"retake": True, "take", "payload", "payer"}／{"stop": 代碼, "take"}。"""
    err = (st or {}).get("error") if isinstance(st, dict) else None
    got = takes.sync_job(conn, tenant, job_id, (st or {}).get("status"),
                         error=err if isinstance(err, str) else (str(err)[:200] if err else None))
    if not got:
        return None
    take, changed = got
    if not changed or take["status"] != "failed":
        return None
    shot = takes.list_takes(conn, tenant, take.get("project_id"), take["shot_key"])
    p = takes.retry_plan(take, charge_status, _budget(shot, lambda r: r == GEN_REASON), MAX_RETRIES)
    if p.get("retake"):
        p = _shared_stop(shot) or p
    if not p.get("retake"):
        return {"stop": p.get("stop") or "no_retake", "take": take["id"]}
    return _with_payload(conn, tenant, take, GEN_REASON)


def _budget(shot, mine):
    """次數分開算：交給 retake_plan 的只有原始的幾支＋reason 屬於這一種的子 take（retake_plan 數的是有 parent_take 的）。"""
    return [t for t in shot if not t.get("parent_take") or mine(str(t.get("reason") or ""))]


def _shared_stop(shot):
    """已定稿、已有通過品管的：看整鏡（不分 reason），照 retake_plan 自己的停止條件。"""
    p = takes.retake_plan(shot, "auto", 1 << 30) if shot else None
    return p if p and p.get("stop") in ("already_picked", "already_ok") else None


def _with_payload(conn, tenant, take, reason):
    card = approvals.get(conn, tenant, take["approval_id"]) if take.get("approval_id") else None
    payload = (card or {}).get("payload")
    if not isinstance(payload, dict) or not payload:
        return {"stop": "no_payload", "take": take["id"]}
    notes = []
    if cast_refs.mode() != "legacy":            # 表演筆記帶入：跟後端組角色參考同一個開關（STUDIO_CAST_REFS）
        try:
            raw = studio_store.kv_get(conn, tenant, cast_refs.STORE_KEY).get("value")
            payload, notes = cast_refs.refresh_notes(payload, raw)
        except Exception as e:                  # noqa: BLE001 —— 讀不到角色庫：照原本的 payload 重送
            log("notes_skipped", type(e).__name__)
    return {"retake": True, "take": take, "payload": payload, "payer": card.get("payer"), "notes": notes, "reason": reason}


def _report(subject, ok, score, defects, redo, note=""):
    return {"block": "qc", "subject": str(subject)[:64], "ok": bool(ok),
            "score": None if score is None else round(float(score), 3), "defects": list(dict.fromkeys(defects)),
            "redo": None if redo is None else {"scope": redo["scope"], "target": str(redo.get("target", ""))[:64]},
            "source": "qc", "note": str(note or "")[:120]}


def qc_report(v, job_id, shot=None, threshold=QC_THRESHOLD):
    """qc 的判定 → 品管報告。**照抄** filming.qc_report.from_qc_verdict（網頁映像沒有 filming 套件）；
    tests/test_qc_retry.py 拿兩邊逐筆比對，漂了會紅。"""
    target = {"scope": "shot", "target": shot if shot is not None else job_id}
    if not isinstance(v, dict) or not v.get("ok"):
        return _report(job_id, False, None, ["unreadable"], target)
    defects = []
    if not v.get("subjects_ok"):
        defects.append("character_mismatch")
    if v.get("colors_ok") is False:
        defects.append("color_mismatch")
    if v.get("defects"):
        defects.append("artifacts")
    if v.get("count_ok") is False:
        defects.append("count_mismatch")
    overall = int(v.get("overall") or 0)
    if overall < threshold:
        defects.append("low_score")
    ok = bool(v.get("subjects_ok") and not v.get("defects") and overall >= threshold and v.get("count_ok", True))
    return _report(job_id, ok, overall / 10.0, defects, None if ok else target, "overall %d/10" % overall)


def qc_reason(defects):
    """缺點代碼 → take 的 reason：qc:<代碼>，正規化成小寫加底線；不合 036 的 CHECK（^[a-z_:+]{1,64}$）一律 qc:other。"""
    ds = [str(d) for d in (defects or []) if isinstance(d, str)]
    pick = next((d for d in QC_ORDER if d in ds), ds[0] if ds else "")
    code = re.sub(r"[^a-z_]+", "_", pick.strip().lower()).strip("_")
    r = QC_PREFIX + code
    return r if code and takes.REASON.match(r) else QC_PREFIX + "other"


def qc_plan(conn, tenant, job_id, verdict):
    """在一個交易裡：找記著這個 job 的 take → 記品管報告 → 不合格才決定要不要重抽。
    回 None（沒有 take 記著、或合格）或 plan() 的形狀（多一欄 reason）。"""
    take = takes.by_job(conn, tenant, job_id)
    if not take:
        return None
    rep = qc_report(verdict, job_id)
    keep = [r for r in (take.get("qc") or []) if isinstance(r, dict) and r.get("block") != "qc"]
    take = takes.record_qc(conn, tenant, take["id"], (keep + [rep])[-32:])
    if rep["ok"]:
        return None
    if "unreadable" in rep["defects"]:
        return {"stop": "qc_unreadable", "take": take["id"]}
    reason = qc_reason(rep["defects"])
    shot = takes.list_takes(conn, tenant, take.get("project_id"), take["shot_key"])
    p = takes.retake_plan(_budget(shot, lambda r: r.startswith(QC_PREFIX)), reason, MAX_QC_RETRIES)
    if p.get("retake"):
        p = _shared_stop(shot) or p
    if not p.get("retake"):
        return {"stop": p.get("stop") or "no_retake", "take": take["id"]}
    return _with_payload(conn, tenant, take, reason)


AUTO_REASON = "auto_take"          # 自動建的 take：之後統計分得出「人送的件」跟 Agent 建的


def auto_mode():
    """STUDIO_AUTO_TAKES（off 預設／shadow／on）：人送的件送出後自動記一支 take，自動重試才有東西可以接。"""
    return _mode("STUDIO_AUTO_TAKES")


def _take_of_card(conn, tenant, approval_id):
    with conn.cursor() as cur:
        cur.execute("SELECT id FROM shot_takes WHERE tenant_id = %s::uuid AND approval_id = %s LIMIT 1",
                    (str(tenant), str(approval_id)))
        row = cur.fetchone()
    return row[0] if row else None


def auto_take(conn, tenant, job_id, approval_id=None, charge_id=None, apply=True):
    """送件成功之後：這支 job 還沒有 take（也沒有哪支 take 記著同一張核准卡）就記一支。
    shot_key：送件的 payload 裡沒有鏡號（ui2 不送；cast_shot 在存卡之前就被拿掉，而且沒有專案，單用鏡號會跟別的作品撞），
    所以用上游的 job id 自成一鏡；不合 SHOT_KEY 記 bad_shot_key。
    → {"skip": 代碼} 或 {"would": shot_key}（apply=False）或 {"take": id, "shot_key": …}"""
    if not job_id:
        return {"skip": "no_shot_key"}
    if takes.by_job(conn, tenant, job_id):
        return {"skip": "has_take"}
    if approval_id and _take_of_card(conn, tenant, approval_id):
        return {"skip": "has_take"}                     # 先建 take、送出後才補 job id 的（主迴圈）
    key = str(job_id)
    if not takes.SHOT_KEY.match(key):
        return {"skip": "bad_shot_key"}
    if not apply:
        return {"would": key}
    t = takes.create(conn, tenant, project_id=None, shot_key=key, job_id=key, reason=AUTO_REASON,
                     approval_id=approval_id, charge_id=charge_id, status="generating")
    return {"take": t["id"], "shot_key": key}


def record(conn, tenant, take, approval_id, job_id, reason=GEN_REASON):
    """記這一次重試（新的一支 take）。送出了就是 generating，還在等人核准就是 queued。"""
    return takes.create(conn, tenant, project_id=take.get("project_id"), shot_key=take["shot_key"], job_id=job_id,
                        parent_take=take["id"], reason=reason, approval_id=approval_id,
                        status="generating" if job_id else "queued")


def public(result):
    """/api/status 回應多加的 retry 欄（mode=on 才帶）。"""
    keep = ("state", "stop", "take", "reason", "approval_id", "approval_status", "job_id", "approve_url")
    return {k: result[k] for k in keep if result.get(k) is not None}
