import hashlib
import json
import os
import re
import socket
import threading
import time

import comfyui_example
import provider_decl
from provider_registry import DEFAULT, SOURCE_RE
from upstream import ConsoleError

OFF = "供應商模組沒有開（STUDIO_PROVIDER_MODULES）"
LOCAL_ENV = "STUDIO_PROVIDER_LOCAL"
LOCAL_SETTING = "允許連本機生成工具"
LOCAL_OFF = "這是連這台電腦上的生成工具（ComfyUI 這類）：請使用者到設定打開「%s」，重新開啟 App 之後才能用" % LOCAL_SETTING
DEFAULT_CAP_USD = 1.0
MAX_PAID_TRIALS = 3
TRIAL_PROMPT = "A red ball rolls slowly across a white table."
TTS_TEXT = "測試"
OPS = ("draft", "probe", "save", "export", "import", "comfyui")

def local_on(env=None):
    return str((env if env is not None else os.environ).get(LOCAL_ENV, "")).strip().lower() in ("1", "on", "true")

class FlowError(Exception):
    def __init__(self, status, msg, **extra):
        super().__init__(msg)
        self.status, self.body = status, dict({"error": msg}, **extra)

def _hash(doc):
    return hashlib.sha256(json.dumps(doc, sort_keys=True, ensure_ascii=False).encode()).hexdigest()[:16]

def _scrub(obj, keys):
    keys = [k for k in keys if isinstance(k, str) and len(k) >= 8]
    if not keys:
        return obj
    text = json.dumps(obj, ensure_ascii=False, default=str)
    for k in keys:
        text = text.replace(json.dumps(k, ensure_ascii=False)[1:-1], "…" + k[-4:])
    return json.loads(text)

def fingerprint(mod):
    ops = json.loads(json.dumps(mod["ops"]))
    for op in ops.values():
        for k in ("every_s", "max_s"):
            op.get("poll", {}).pop(k, None)
    models = sorted(json.dumps({k: v for k, v in m.items() if k != "label"}, sort_keys=True) for m in mod["models"])
    core = {"base": mod["base"], "hosts": sorted(h.lower() for h in mod["allow_hosts"]), "auth": mod["auth"],
            "verify": mod.get("verify"), "local": mod.get("local") is True, "models": models, "ops": ops}
    return hashlib.sha256(json.dumps(core, sort_keys=True, ensure_ascii=False).encode()).hexdigest()

def _quote(model):
    p = model.get("pricing") or {}
    if p.get("unit", "usd") != "usd":
        return None
    nums = [p[k] for k in ("from", "to") if isinstance(p.get(k), (int, float))]
    return float(max(nums)) if nums else None

def _res_rank(r):
    m = re.search(r"\d+", str(r))
    return int(m.group()) if m else 1 << 30

def cheapest(mod):
    rows = [(_quote(m), i, m) for i, m in enumerate(mod["models"])]
    priced = [r for r in rows if r[0] is not None]
    q, _, m = min(priced) if priced else rows[0]
    return m, q

def minimal_payload(model):
    c = model.get("constraints") or {}
    kind = model["modality"]
    out = {"model": model["ref"], "prompt": TRIAL_PROMPT}
    secs = c.get("allowed_seconds")
    if isinstance(secs, list) and secs:
        out["seconds"] = min(secs)
    elif isinstance(c.get("min_seconds"), (int, float)):
        out["seconds"] = c["min_seconds"]
    res = c.get("allowed_resolutions")
    if isinstance(res, list) and res:
        out["resolution"] = min(res, key=_res_rank)
    if kind == "tts":
        out["input"] = TTS_TEXT
    return out

def card(mod):
    a = mod["auth"]
    ops = {}
    for kind, op in mod["ops"].items():
        s = op["submit"]
        ops[kind] = {"method": s.get("method") or ("POST" if "body" in s else "GET"), "path": s.get("path") or s.get("url")}
    return {"id": mod["id"], "label": mod["label"], "hosts": list(mod["allow_hosts"]),
            "auth": {"type": a["type"], "name": a.get("name")}, "needs_key": a["type"] != "none",
            "local_free": _free_local(mod),
            "models": [{"ref": m["ref"], "label": m.get("label") or m["ref"], "modality": m["modality"],
                        "price_usd": _quote(m)} for m in mod["models"]],
            "submit": ops,
            "data_flow": "提示詞與素材只會送到：%s" % "、".join(mod["allow_hosts"]),
            "key_note": "輸入金鑰＝這把金鑰只送到上面這些網域；網域、認證方式、模型、標價或送件內容之後有改，要重新輸入",
            "fingerprint": fingerprint(mod),
            **({"comfyui": _comfy_card(mod)} if comfyui_example.unmap(mod) else {})}

def _comfy_card(mod):
    u = comfyui_example.unmap(mod)
    return {"port": u["port"], "map": u["map"], "modality": u["modality"], "fields": list(comfyui_example.FIELDS),
            "license_note": comfyui_example.LICENSE_NOTE}

def _free_local(mod):
    return mod.get("local") is True and mod["auth"]["type"] == "none"

def _write(path, obj):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    tmp = path + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(obj, f, ensure_ascii=False, indent=1)
    os.replace(tmp, path)

def _read(path, default=None):
    try:
        with open(path, encoding="utf-8") as f:
            return json.load(f)
    except (OSError, ValueError):
        return default

class Flow:
    def __init__(self, data_dir, key_for, all_keys, transport_for=None, resolver=socket.getaddrinfo,
                 spawn=None, sleep=time.sleep, clock=time.monotonic, own_port=lambda: None):
        self.dir = os.path.join(data_dir, "providers")
        self.key_for, self.all_keys = key_for, all_keys
        self.transport_for, self.resolver = transport_for, resolver
        self.spawn = spawn or (lambda fn: threading.Thread(target=fn, daemon=True).start())
        self.sleep, self.clock = sleep, clock
        self.own_port = own_port
        self.lock = threading.Lock()

    def _draft_path(self, pid):
        return os.path.join(self.dir, "drafts", pid + ".json")

    def _saved_path(self, pid):
        return os.path.join(self.dir, pid + ".json")

    def _trials_path(self):
        return os.path.join(self.dir, "trials.json")

    def cap_usd(self, pid):
        got = (_read(os.path.join(self.dir, "limits.json"), {}) or {}).get(pid) or {}
        v = got.get("max_cost_per_job_usd")
        return float(v) if isinstance(v, (int, float)) and v >= 0 else DEFAULT_CAP_USD

    def _keybind_path(self):
        return os.path.join(self.dir, "keybind.json")

    def bind_key(self, pid, mod):
        with self.lock:
            b = _read(self._keybind_path(), {}) or {}
            b[pid] = fingerprint(mod)
            _write(self._keybind_path(), b)

    def key_ok(self, pid, mod):
        if mod["auth"]["type"] == "none":
            return True
        return bool(self.key_for(pid)) and (_read(self._keybind_path(), {}) or {}).get(pid) == fingerprint(mod)

    def _provider(self, mod):
        t = self.transport_for(mod) if self.transport_for else None
        return provider_decl.DeclProvider(mod, transport=t, resolver=self.resolver, sleep=self.sleep, clock=self.clock)

    def _routed(self, mod):
        import provider_route
        return provider_route.Routed(self._provider(mod), self)

    def check(self, doc, known_keys=()):
        mod = provider_decl.load(doc, allow_local=local_on(), known_keys=known_keys)
        if mod.get("local") is True:
            own = self.own_port()
            if not own:
                raise provider_decl.ModuleError(["還不知道本機伺服器的連接埠，先不收 local 模組"])
            if any(h.rsplit(":", 1)[-1] == str(own) for h in mod["allow_hosts"]):
                raise provider_decl.ModuleError(["local 模組不准指向本機伺服器自己（連接埠 %s）" % own])
            mod["_deny_ports"] = [own]
        return mod

    def _load(self, doc):
        try:
            return self.check(doc, known_keys=self.all_keys())
        except provider_decl.ModuleError as e:
            errs = list(e.errors)
            if doc.get("local") is True and not local_on():
                errs.insert(0, LOCAL_OFF)
                raise FlowError(400, LOCAL_OFF, errors=errs, need_setting=LOCAL_SETTING) from None
            raise FlowError(400, "模組沒通過檢查", errors=errs) from None

    def _pid(self, body):
        pid = body.get("id")
        if not isinstance(pid, str) or not SOURCE_RE.match(pid) or pid == DEFAULT:
            raise FlowError(400, "id 不對（小寫英數與 -，不能是 appletoken）")
        return pid

    def draft_provider(self, pid):
        doc = _read(self._draft_path(pid)) if SOURCE_RE.match(pid or "") else None
        if not isinstance(doc, dict):
            return None
        try:
            return self._provider(self.check(doc))
        except provider_decl.ModuleError:
            return None

    def register_saved(self, registry):
        try:
            names = sorted(os.listdir(self.dir))
        except OSError:
            return
        for n in names:
            if not n.endswith(".json") or n in ("trials.json", "limits.json"):
                continue
            doc = _read(os.path.join(self.dir, n))
            try:
                if isinstance(doc, dict) and doc.get("id") + ".json" == n:
                    registry.register(self._routed(self.check(doc)))
            except (provider_decl.ModuleError, ValueError, TypeError):
                continue

    def listing(self):
        trials = self._trials()
        rows = []
        for state, d in (("saved", self.dir), ("draft", os.path.join(self.dir, "drafts"))):
            try:
                names = sorted(n for n in os.listdir(d) if n.endswith(".json"))
            except OSError:
                continue
            for n in names:
                if n in ("trials.json", "limits.json", "keybind.json"):
                    continue
                doc = _read(os.path.join(d, n))
                try:
                    mod = self.check(doc) if isinstance(doc, dict) else None
                except provider_decl.ModuleError:
                    mod = None
                if not mod or mod["id"] + ".json" != n:
                    continue
                rows.append({"id": mod["id"], "state": state, "card": card(mod), "key_set": self.key_ok(mod["id"], mod),
                             "trial": (trials.get(mod["id"]) or {}).get("last")})
        return _scrub({"on": True, "allow_local": local_on(), "providers": rows}, self.all_keys())

    def handle(self, body, registry=None):
        op = body.get("op") if isinstance(body, dict) else None
        if op not in OPS:
            raise FlowError(400, "op 只收 draft／probe／save／export／import／comfyui")
        out = self.save(body, registry) if op == "save" else getattr(self, "import_" if op == "import" else op)(body)
        return _scrub(out, self.all_keys())

    def draft(self, body):
        doc = body.get("module")
        if not isinstance(doc, dict):
            raise FlowError(400, "module 要是一份 JSON 物件")
        pid = self._pid(doc)
        mod = self._load(doc)
        _write(self._draft_path(pid), doc)
        has = self.key_ok(pid, mod)
        return {"id": pid, "draft": _hash(doc), "card": card(mod), "key_set": has,
                "next": "provider_probe" if has else "請使用者在模組卡上輸入 %s 的金鑰，再 provider_probe" % mod["label"]}

    def export(self, body):
        pid = self._pid(body)
        doc = _read(self._saved_path(pid))
        if not isinstance(doc, dict) or doc.get("id") != pid:
            raise FlowError(404, "沒有存好的 %s；匯出只收 provider_save 過的模組" % pid)
        mod = self._load(doc)
        return {"id": pid, "module": doc, "hosts": list(mod["allow_hosts"]),
                "note": "這是模組 JSON 原樣：不含金鑰，也不含單件上限、金鑰綁定這些個人設定"}

    def import_(self, body):
        doc = body.get("module")
        if not isinstance(doc, dict):
            raise FlowError(400, "module 要是一份 JSON 物件")
        pid = self._pid(doc)
        mod = self._load(doc)
        exists = os.path.exists(self._saved_path(pid)) or os.path.exists(self._draft_path(pid))
        if exists and self.key_for(pid):
            raise FlowError(409, "這台電腦已經有 %s 的模組而且綁了金鑰，不覆蓋；請另取 id（模型 ref 的前綴一起改）再匯入" % pid)
        _write(self._draft_path(pid), doc)
        hosts = list(mod["allow_hosts"])
        return {"id": pid, "state": "draft", "draft": _hash(doc), "card": card(mod), "hosts": hosts,
                "hosts_line": "這個模組會連到：%s" % "、".join(hosts), "key_set": self.key_ok(pid, mod),
                "next": "匯入的模組先停用：請使用者看過模組卡上的網域、在卡上輸入 %s 的金鑰，再 provider_probe → provider_save"
                        % mod["label"]}

    def comfyui(self, body):
        pid = self._pid({"id": body.get("id") or "comfyui"})
        old = None
        if body.get("workflow") is None:
            for path in (self._draft_path(pid), self._saved_path(pid)):
                old = comfyui_example.unmap(_read(path) or {})
                if old:
                    break
            if not old:
                raise FlowError(404, "沒有 %s 的工作流：第一次要帶 workflow（ComfyUI 用「Export (API)」存出來的 JSON）" % pid)
        old = old or {}
        try:
            doc = comfyui_example.build(body.get("workflow") or old.get("workflow"),
                                        body.get("map") or old.get("map"),
                                        port=body.get("port", old.get("port", comfyui_example.DEFAULT_PORT)),
                                        pid=pid, modality=body.get("modality") or old.get("modality") or "image")
        except provider_decl.ModuleError as e:
            raise FlowError(400, "工作流或欄位對應沒通過檢查", errors=list(e.errors)) from None
        out = self.import_({"module": doc})
        out.update(license_note=comfyui_example.LICENSE_NOTE,
                   next="先停用：請 provider_probe 試打（真的送一件到這台電腦的 ComfyUI，不花錢），trial.state＝done 之後 provider_save 才啟用")
        return out

    def _trials(self):
        return _read(self._trials_path(), {}) or {}

    def probe(self, body):
        pid = self._pid(body)
        doc = _read(self._draft_path(pid))
        if not isinstance(doc, dict):
            raise FlowError(404, "沒有 %s 的草稿；先 provider_draft" % pid)
        mod = self._load(doc)
        h = _hash(doc)
        key = self.key_for(pid) if mod["auth"]["type"] != "none" else ""
        if mod["auth"]["type"] != "none" and not key:
            raise FlowError(409, "還沒有 %s 的金鑰：請使用者在模組卡上輸入" % mod["label"])
        if not self.key_ok(pid, mod):
            raise FlowError(409, "%s 的網域、認證方式或模型標價跟使用者輸入金鑰時看到的不一樣：請使用者看過模組卡後重新輸入金鑰"
                            % mod["label"])
        p = self._provider(mod)
        out = {"id": pid, "draft": h}
        try:
            out["verify"] = dict(p.verify(key))
        except ConsoleError as e:
            out["verify"] = {"ok": False, "error": e.body}
        model, quote = cheapest(mod)
        if quote is None and _free_local(mod):
            quote = 0.0
        payload = minimal_payload(model)
        cap = self.cap_usd(pid)
        try:
            out["dry_run"] = dict(p.preview(model["modality"], payload, key), ok=True)
        except ConsoleError as e:
            out["dry_run"] = {"ok": False, "error": e.body}
        out["quote"] = {"model": model["ref"], "params": payload, "usd": quote, "cap_usd": cap}
        out["trial"] = self._trial(pid, h, p, model, payload, key, quote, cap,
                                   out["verify"].get("ok") and out["dry_run"]["ok"], free=_free_local(mod))
        with self.lock:
            t = self._trials()
            t.setdefault(pid, {})["probed"] = {"draft": h, "ok": bool(out["verify"].get("ok") and out["dry_run"]["ok"])}
            _write(self._trials_path(), t)
        out["spent_line"] = self._spent_line(mod["label"], out["trial"])
        return out

    @staticmethod
    def _spent_line(label, trial):
        st = trial.get("state")
        usd = trial.get("spent_usd")
        if st == "skipped":
            return "這次試打沒有花錢（只做 dry-run）：%s" % trial["reason"]
        if st == "running":
            return "試打送出了，預估花費 %.2f 美元（%s 標價上緣）；做完再叫一次 provider_probe 看結果" % (usd, label)
        if st == "done" and not usd:
            return "這次試打在這台電腦上跑完，沒有花錢（%s）" % label
        if st == "done":
            return "這次試打花了約 %.2f 美元（%s 標價上緣，實際以 %s 帳單為準）" % (usd, label, label)
        if st == "failed":
            return ("試打失敗，預估花費 %.2f 美元（已經送出，%s 可能照樣收費）" % (usd, label) if usd
                    else "試打失敗，沒有送出、沒有花錢")
        return ""

    def _trial(self, pid, h, p, model, payload, key, quote, cap, ready, free=False):
        with self.lock:
            t = self._trials()
            rec = t.get(pid) or {}
            last = rec.get("last")
            if last and last.get("draft") == h:
                return last
            def skip(reason):
                return {"state": "skipped", "reason": reason, "spent_usd": 0}
            if not ready:
                return skip("金鑰驗證或 dry-run 沒有過，先修好草稿")
            if quote is None:
                return skip("報不出價格（模型沒寫美元的 pricing），不能真的送")
            if quote > cap:
                return skip("報價 %.2f 美元超過單件上限 %.2f 美元" % (quote, cap))
            if not free and rec.get("paid", 0) >= MAX_PAID_TRIALS:
                return skip("%s 已經真的試打 %d 次，不再花錢；回報卡在哪" % (pid, MAX_PAID_TRIALS))
            last = {"state": "running", "draft": h, "model": model["ref"], "params": payload, "spent_usd": 0,
                    "quote_usd": quote, "started": int(time.time())}
            rec["paid"] = rec.get("paid", 0) + (0 if free else 1)
            rec["last"] = last
            t[pid] = rec
            _write(self._trials_path(), t)

        def run():
            res = {}
            try:
                handle = p.submit(model["modality"], payload, key)
                res.update(spent_usd=quote, job=handle["id"])
                raw, ctype, _ = p.finish(handle, key)
                res.update(state="done", bytes=len(raw), content_type=ctype)
            except ConsoleError as e:
                res.update(state="failed", error=e.body)
            except Exception as e:
                res.update(state="failed", error={"error": {"code": "internal", "message": type(e).__name__}})
            with self.lock:
                t2 = self._trials()
                cur = (t2.get(pid) or {}).get("last") or {}
                if cur.get("draft") == h:
                    cur.update(_scrub(res, [key]), finished=int(time.time()))
                    t2[pid]["last"] = cur
                    _write(self._trials_path(), t2)

        last = dict(last, spent_usd=quote)
        self.spawn(run)
        with self.lock:
            got = (self._trials().get(pid) or {}).get("last") or last
        return got if got.get("state") != "running" else last

    def save(self, body, registry=None):
        pid = self._pid(body)
        doc = _read(self._draft_path(pid))
        if not isinstance(doc, dict):
            raise FlowError(404, "沒有 %s 的草稿；先 provider_draft" % pid)
        mod = self._load(doc)
        h = _hash(doc)
        probed = (self._trials().get(pid) or {}).get("probed") or {}
        if probed.get("draft") != h or not probed.get("ok"):
            raise FlowError(409, "這一版草稿還沒 provider_probe 通過（金鑰驗證與 dry-run 都要過）")
        last = (self._trials().get(pid) or {}).get("last") or {}
        if _free_local(mod) and not (last.get("draft") == h and last.get("state") == "done"):
            raise FlowError(409, "本機工具要試打成功才啟用：provider_probe 的 trial.state 要是 done（現在是 %s）"
                            % (last.get("state") if last.get("draft") == h else "還沒試打"))
        _write(self._saved_path(pid), doc)
        try:
            os.remove(self._draft_path(pid))
        except OSError:
            pass
        if registry is not None:
            registry.register(self._routed(mod))
        return {"id": pid, "saved": True, "card": card(mod)}
