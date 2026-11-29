import base64
import io
import os
import re
import secrets
import threading
import time

import provider_flow
from upstream import ConsoleError

QUOTE_TTL = 900
_PID = r"([a-z0-9][a-z0-9-]{1,31})"
QUOTE_ID = re.compile(r"^pq_%s_[0-9a-f]{16}$" % _PID)
JOB_ID = re.compile(r"^pj_%s_[0-9a-f]{16}$" % _PID)
JOB_PATH = re.compile(r"^/(?:videos|images)/(pj_[a-z0-9][a-z0-9-]{1,31}_[0-9a-f]{16})(/content(?:/\d+)?)?$")
SUBMIT_PATHS = {"/videos/generations": "video", "/images/generations": "image"}
PRICE_SAFE = {"model", "prompt", "negative_prompt", "image", "image_url", "first_frame_image", "last_frame_image",
              "aspect_ratio", "seed"}

def _fields(tpl, model, out):
    if isinstance(tpl, dict):
        for v in tpl.values():
            _fields(v, model, out)
    elif isinstance(tpl, list):
        for v in tpl:
            _fields(v, model, out)
    elif isinstance(tpl, str) and tpl.startswith("$model.") and model is not None:
        import provider_decl
        got = provider_decl.jget("$" + tpl.rstrip("?")[6:], model)
        if isinstance(got, (dict, list)):
            _fields(got, None, out)
    elif isinstance(tpl, str) and tpl.startswith("$."):
        out.add(re.split(r"[.\[]", tpl.rstrip("?")[2:], 1)[0])
    return out

def _no(code, kind, msg, **extra):
    return ConsoleError(code, {"error": dict({"code": kind, "message": msg}, **extra)})

def owner(path, payload):
    m = JOB_PATH.match((path or "").split("?")[0])
    if m:
        return JOB_ID.match(m.group(1)).group(1)
    qid = payload.get("quote_id") if isinstance(payload, dict) else None
    m = QUOTE_ID.match(qid) if isinstance(qid, str) else None
    return m.group(1) if m else None

class _Stream(io.BytesIO):
    def __init__(self, raw, ctype):
        super().__init__(raw)
        self.headers = {"Content-Length": str(len(raw)), "Content-Type": ctype}

class Routed:
    def __init__(self, decl, flow):
        self.decl, self.flow = decl, flow
        self.id, self.label = decl.id, decl.label
        self.quotes = {}
        self.lock = threading.Lock()

    def __getattr__(self, name):
        return getattr(self.decl, name)

    def owns(self, ref):
        return isinstance(ref, str) and ref.startswith(self.id + "/") and ref in self.decl._models

    def ready(self):
        return self.flow.key_ok(self.id, self.decl.mod)

    def _key(self):
        if self.decl.mod["auth"]["type"] == "none":
            return ""
        if not self.flow.key_for(self.id):
            raise _no(409, "provider_key_needed",
                      "%s 還沒填金鑰，所以不送：請使用者到設定頁的「供應商模組」卡片輸入這一家的金鑰" % self.label,
                      provider=self.id)
        if not self.ready():
            raise _no(409, "provider_key_stale",
                      "%s 的模組改過（網域、認證或標價），所以不送：請使用者到設定頁看過新的模組卡，重新輸入金鑰" % self.label,
                      provider=self.id)
        return self.flow.key_for(self.id)

    def catalog_rows(self):
        return [r for r in self.decl.list_models()["data"] if self.owns(r["ref"])]

    def _units(self, m, pl):
        spec = self.decl.mod["ops"][m["modality"]]["submit"]
        cons = m.get("constraints") or {}
        n = 1
        for f in sorted(_fields(spec.get("body"), m, set()) - PRICE_SAFE):
            v = pl.get(f)
            if v is None:
                continue
            if f in ("seconds", "duration"):
                ok_s, lo, hi = cons.get("allowed_seconds"), cons.get("min_seconds"), cons.get("max_seconds")
                if isinstance(ok_s, list) and ok_s:
                    if v in ok_s and not isinstance(v, bool):
                        continue
                    raise _no(400, "bad_seconds", "秒數 %s 不在 %s 允許的 %s 裡" % (v, m["ref"], ok_s), provider=self.id)
                if isinstance(hi, (int, float)) and isinstance(v, (int, float)) and not isinstance(v, bool) \
                        and (lo if isinstance(lo, (int, float)) else 0) < v <= hi:
                    continue
                raise _no(400, "bad_seconds", "模組沒寫 %s 允許的秒數（allowed_seconds），報不出這個秒數的價，所以不送；"
                          "不指定秒數就照標價送" % m["ref"], provider=self.id)
            if f == "resolution":
                ok_r = cons.get("allowed_resolutions")
                if isinstance(ok_r, list) and v in ok_r:
                    continue
                raise _no(400, "bad_resolution", "解析度 %s 不在 %s 宣告的範圍裡，所以不送" % (v, m["ref"]), provider=self.id)
            if f == "n":
                mx = cons.get("max_n", 1)
                if isinstance(v, int) and not isinstance(v, bool) and isinstance(mx, int) and 1 <= v <= mx:
                    n = v
                    continue
                raise _no(400, "bad_n", "張數 %s 超過 %s 允許的 %s" % (v, m["ref"], mx), provider=self.id)
            raise _no(400, "unpriced_field", "%s 這個欄位可能影響價格，模組沒有宣告它的範圍，所以不送" % f, provider=self.id)
        return n

    def _usd(self, pl):
        ref = pl.get("model")
        if not self.owns(ref):
            raise _no(400, "unknown_model", "%s 沒有模型 %s" % (self.label, ref), provider=self.id)
        m = self.decl._models[ref]
        q = provider_flow._quote(m)
        if q is None and self.decl.mod.get("local") is True and self.decl.mod["auth"]["type"] == "none":
            return 0.0
        if q is not None:
            q *= self._units(m, pl)
        if q is None:
            raise _no(409, "no_price", "%s 的 %s 沒有美元標價，報不出價就不送：請 Agent 在模組裡補上標價"
                      "（對一下官方價目）、重新存檔" % (self.label, ref), provider=self.id)
        cap = self.flow.cap_usd(self.id)
        if q > cap:
            raise _no(402, "over_cap", "%s 的 %s 一件約 %.2f 美元，超過單件上限 %.2f 美元，所以不送"
                      "（上限在 providers/limits.json 的 max_cost_per_job_usd）" % (self.label, ref, q, cap),
                      provider=self.id, usd="%.2f" % q, cap_usd="%.2f" % cap)
        return q

    def _job_path(self, jid):
        return os.path.join(self.flow.dir, "jobs", jid + ".json")

    def _save_job(self, jid, rec):
        provider_flow._write(self._job_path(jid), rec)

    def _job(self, jid):
        rec = provider_flow._read(self._job_path(jid)) if JOB_ID.match(jid) else None
        if not isinstance(rec, dict) or rec.get("provider") != self.id:
            raise _no(404, "not_found", "找不到這個任務（%s）" % jid, provider=self.id)
        return rec

    def call(self, path, key=None, payload=None, method=None, timeout=15.0, raw=False, meta=None, stream=False,
             user_agent=None):
        p = (path or "").split("?")[0]
        pl = payload if isinstance(payload, dict) else {}
        if p == "/models":
            return {"data": self.catalog_rows()}
        k = self._key()
        if p == "/quote":
            return self._sheet(self._kind(pl), pl, self._usd(pl), store=False)
        if p in SUBMIT_PATHS:
            kind = SUBMIT_PATHS[p]
            if pl.get("quote_id"):
                return self._confirm(str(pl["quote_id"]), pl.get("confirm"), k)
            usd = self._usd(pl)
            if self._kind(pl) != kind:
                raise _no(400, "wrong_kind", "%s 不是%s模型" % (pl.get("model"), "影片" if kind == "video" else "圖片"))
            if kind == "video" and pl.get("require_confirmation"):
                return self._sheet(kind, pl, usd, store=True)
            return self._submit(kind, pl, usd, k)
        m = JOB_PATH.match(p)
        if m:
            rec = self._job(m.group(1))
            h = rec["handle"]
            if m.group(2):
                body, ctype = self.decl.fetch(h, k)
                return _Stream(body, ctype) if stream else body
            got = self.decl.poll(h, k)
            rec["status"] = got["status"]
            self._save_job(m.group(1), rec)
            out = {"id": m.group(1), "status": got["status"]}
            if got.get("error"):
                out["error"] = {"code": "generation_failed", "message": got["error"]}
            return out
        raise _no(400, "not_supported", "%s 這個供應商模組只接影片和圖片的生成；這一步（%s）要用 AppleToken"
                  % (self.label, p), provider=self.id)

    def _kind(self, pl):
        ref = pl.get("model")
        if not self.owns(ref):
            raise _no(400, "unknown_model", "%s 沒有模型 %s" % (self.label, ref), provider=self.id)
        return self.decl._models[ref]["modality"]

    @staticmethod
    def _clean(pl):
        return {k: v for k, v in pl.items() if k not in ("require_confirmation", "quote_id", "confirm")}

    def _sheet(self, kind, pl, usd, store):
        qid = "pq_%s_%s" % (self.id, secrets.token_hex(8))
        exp = int(time.time()) + QUOTE_TTL
        if store:
            with self.lock:
                now = time.monotonic()
                for q in [q for q, v in self.quotes.items() if now - v["t"] > QUOTE_TTL]:
                    self.quotes.pop(q, None)
                self.quotes[qid] = {"kind": kind, "payload": self._clean(pl), "t": now}
        return {"object": "%s.confirmation" % kind, "status": "needs_confirmation", "quote_id": qid,
                "estimate": {"usd": "%.2f" % usd, "unit": "usd"}, "expires_at": exp, "_source": self.id}

    def _confirm(self, qid, confirm, k):
        with self.lock:
            q = self.quotes.pop(qid, None)
        if q is None or time.monotonic() - q["t"] > QUOTE_TTL:
            raise _no(400, "quote_expired", "確認單已過期（有效期 15 分鐘），請重新報價", provider=self.id)
        if not confirm:
            return {"quote_id": qid, "status": "cancelled", "_source": self.id}
        usd = self._usd(q["payload"])
        return self._submit(q["kind"], q["payload"], usd, k)

    def _submit(self, kind, pl, usd, k):
        jid = "pj_%s_%s" % (self.id, secrets.token_hex(8))
        pl = self._clean(pl)
        if kind == "image":
            body, ctype, h = self.decl.run("image", pl, k)
            if not str(ctype).startswith("image/"):
                raise _no(502, "bad_response", "%s 回的不是圖片（%s）" % (self.label, ctype or "沒有 content-type"))
            self._save_job(jid, {"provider": self.id, "kind": kind, "handle": h, "status": "completed", "usd": usd})
            return {"id": jid, "created": int(time.time()), "data": [{"b64_json": base64.b64encode(body).decode()}],
                    "estimate": {"usd": "%.2f" % usd, "unit": "usd"}, "_source": self.id}
        h = self.decl.submit(kind, pl, k)
        self._save_job(jid, {"provider": self.id, "kind": kind, "handle": h, "status": "queued", "usd": usd})
        return {"id": jid, "status": "queued", "estimate": {"usd": "%.2f" % usd, "unit": "usd"}, "_source": self.id}
