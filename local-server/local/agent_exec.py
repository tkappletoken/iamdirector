"""桌面本機模式的 Filming Agent 執行端（m2-agent-loop 第三期；設計見 docs/agent-executor.md 第 2 節）。

開關 STUDIO_LOCAL_AGENT_LOOP／agent_loop.json，預設 off。關著的時候 studio_local 不 import 這支，所以也不會 import filming
（tests/test_local_agent_loop.py 用子程序證明）。

LocalExecutor 走**回環的 Agent 身分**（st.agent_loop，跟 /mcp 工具同一條）打本機 /api/*：只打得到 AGENT_ALLOWED，
核准、設上限、換金鑰一律 403。也就是說「Agent 不能替人放行、不能改上限」是由既有的門擋，不是靠這支自律。

    submit  POST /api/generate（require_confirmation → 一律建核准卡，在預先授權上限內 try_auto 自動核准）
            → 卡 approved：POST /api/takes（queued）→ POST /api/approvals/submit（帶 expect_amount）→ /api/takes/move generating
            → 卡 pending：blocked card_pending（帶 approve_url）；同一個動作再送時先讀那張卡，核准了才送
            → 漲價（409 repriced）：blocked repriced
            → Agent 直送開著卻被拒（沒設上限 409／超過上限 402）：blocked over_limit（停下來問人；Agent 改不了上限）
    poll    GET /api/status → completed：take ready；failed：take failed（price_charged＝0 或狀態 refunded 才算錢退了）
    qc      LocalExecutor 本身沒有：預設主迴圈停在 check，由呼叫端回 checked 事件。開關 agent_qc.json 開著時包一層 AutoQC，
            check 那一步自己打 /api/qc（每鏡一張驗片卡，走預先授權／Agent 直送和上限）
            （FakeExecutor 或 Agent 自己看片），這支只負責把報告記到 take（/api/takes/qc）
    deliver POST /api/chains（chain_segments）＋每鏡 /api/takes/pick → export＝接力 id；匯出由人在導演台按
    lock_qc STUDIO_BLOCKOUT_FRAMES 不是 legacy（而且這支會被叫到＝STUDIO_LOCAL_AGENT_LOOP 開著）才做：
            start 時標 blockout_pending 就先回應（動作 wait_blockout），背景執行緒依序準備每一鏡的灰模首幀
            （blockout_frames.preparer，只渲染＋驗收，不上傳、generate 不變；同一個 run 一次只有一支 Blender，
            結束時確認每個 Blender PID 都已結束），結果寫進 <data_dir>/blockout/<run>/results.json；
            step 看到結果才 apply_blockout、往下走到預算閘（程序重啟、執行緒不見了，step 會再起一次）；
            呼叫端回 checked 時，動作帶 lock_qc_ref 就用 video_of(job) 取這支生成影片（studio_local 注入：程序內的
            _cache_job，本機已落地就給那份；不走 /api/download——那支不在 Agent 白名單，白名單不為這個改），
            blockout_frames.measure 量構圖，報告併進 reports（記到 take、分數進 log，只量不判）。
            取不到片或量不出來：notes 記 lock_qc_unavailable，不影響定稿

冪等：self.ids＝{動作 id: {"card", "take", "job"}}，跟主迴圈的狀態一起存在 agent_runs/<run>.json。

這支只准 import 標準庫與 filming（桌面版附的 Python 沒有第三方套件）。
"""
import json
import os
import re
import secrets
import threading
import urllib.error
import urllib.request

from filming import agent_loop, blender, blockout_frames, dir_controls, executor as fexec, frames as ffr, long_plan, qc_report

DONE = ("completed", "succeeded", "success", "done")


def own_key_refunded(s):
    """錢退了沒（11-20：沿用 gen_retry.own_key_refunded 的規則）：本機只有自己的金鑰、本站沒有扣款紀錄，
    上游的狀態回應明講 price_charged＝0，或狀態就是 refunded，才算退了。沒有依據＝不知道＝停在 wait_refund，不猜。"""
    if not isinstance(s, dict):
        return False
    if str(s.get("status") or "").lower() == "refunded":
        return True
    v = s.get("price_charged")
    if v is None or isinstance(v, bool):
        return False
    try:
        return float(v) == 0.0
    except (TypeError, ValueError):
        return False
FAILED = ("failed", "error", "cancelled", "canceled", "generation_failed")


class LocalExecutor:
    def __init__(self, port, secret, *, model, aspect_ratio="9:16", resolution="720p", project_id=None, ids=None,
                 timeout=30, caps=None, frames=None, relay=None, relay_cache=None, extra=None, work_frames=None,
                 blockout_of=None, upload=None, blockout_cache=None):
        self.base = "http://127.0.0.1:%d" % port
        self._secret = secret
        self.model, self.aspect_ratio, self.resolution = model, aspect_ratio, resolution
        # 範本作品的附加欄位（work_run；只收 PAYLOAD_EXTRA 那兩個）：報價與送件的 body 都帶，核准卡的金額才含聲音
        self.extra = {k: v for k, v in (extra or {}).items() if k in PAYLOAD_EXTRA + PAYLOAD_EXTRA_FRAMES}
        # 作品每一鏡的首尾幀／參考圖（STUDIO_WORK_FRAMES；work_run 開拍時帶進來）：{鏡號: {first_frame?, last_frame?} 或
        # {input_references}}。沒帶＝空，body 跟以前一字不差
        self._work_frames = work_frames if isinstance(work_frames, dict) else {}
        self.project_id = project_id
        self.ids = ids if ids is not None else {}
        self.timeout = timeout
        # 導演控制：caps＝model_caps.caps(model) 那一列；frames＝model_caps.frames_payload（首尾幀換成那一家吃的欄位）。
        # 都由 studio_local 注入（這支只 import 標準庫與 filming）。動作沒帶 controls 時用不到，body 跟以前一字不差
        self.caps = caps if isinstance(caps, dict) else {}
        self._frames = frames
        self.notes = []                                  # 沒接上的東西（例如首幀接力），回給呼叫端看
        # 首幀接力（STUDIO_LOCAL_FRAME_RELAY，預設 off；studio_local 開著才注入）：relay(上一鏡定稿的 take) →
        # ("asset://ast_…", None) 或 (None, 原因代碼)。取格或上傳失敗只記 frame_relay:fallback:<代碼>，照舊送件
        self._relay = relay
        # 同一個來源 take 取出的首幀只上傳一次：{take id: "asset://…"}。重做那一鏡、或下一鏡又接同一個來源都沿用。
        # 由 _executor 傳 run 紀錄裡的那一份（跟 ids 一起存檔），跨 step 有效
        self._relay_cache = relay_cache if relay_cache is not None else {}
        # 灰模首尾幀進送件（M7-0；STUDIO_BLOCKOUT_FRAMES=on＋STUDIO_BLOCKOUT_SEND=on 才注入 upload）：
        # blockout_of(鏡號) → (這一鏡的灰模結果, 規劃有沒有釘尾幀)；upload(路徑, 名稱) → ("asset://…", None) 或 (None, 原因)。
        # 上傳過的存在 blockout_cache（{"鏡號/種類": "asset://…"}，跟 ids 一起存檔）：重做、重新報價都不重傳
        self._blockout_of, self._upload = blockout_of, upload
        self._bo_cache = blockout_cache if blockout_cache is not None else {}

    def __repr__(self):                                  # 不帶回環秘密
        return "LocalExecutor(%s, model=%s)" % (self.base, self.model)

    def _call(self, method, path, body=None):
        data = json.dumps(body).encode() if body is not None else None
        r = urllib.request.Request(self.base + path, data=data, method=method)
        r.add_header("Authorization", "Bearer " + self._secret)
        if data is not None:
            r.add_header("Content-Type", "application/json")
        try:
            with urllib.request.urlopen(r, timeout=self.timeout) as resp:
                raw = resp.read()
                return resp.status, (json.loads(raw) if raw[:1] in (b"{", b"[") else {})
        except urllib.error.HTTPError as e:
            raw = e.read()
            try:
                return e.code, json.loads(raw)
            except ValueError:
                return e.code, {"error": "HTTP %d" % e.code}
        except (urllib.error.URLError, OSError) as e:
            raise fexec.ExecutorError("連不到本機伺服器：%s" % getattr(e, "reason", e)) from None

    def _ok(self, code, obj, what):
        if not 200 <= code < 300:
            raise fexec.ExecutorError("%s 失敗（HTTP %d）：%s" % (what, code, (obj or {}).get("error")))
        return obj

    @staticmethod
    def _amount(card):
        v = card.get("amount")                           # approvals.public：points 看點數、own_key 看上游額度
        try:
            return float(v) if v is not None else None
        except (TypeError, ValueError):
            return None

    def _blocked(self, card, reason="card_pending"):
        return {"state": "blocked", "reason": reason, "card": card.get("id"), "approve_url": card.get("approve_url"),
                "detail": card.get("note") or "核准卡要你本人在 App 裡核准"}

    # ── submit ──
    def submit(self, req):
        rec = self.ids.setdefault(req["id"], {})
        if rec.get("job"):                               # 已經送過：同一支，不再扣
            return {"state": "submitted", "job": rec["job"], "take": rec["take"], "cost": rec.get("cost")}
        card = None
        if rec.get("card"):
            code, card = self._call("GET", "/api/approvals?id=" + rec["card"])
            card = self._ok(code, card, "讀核准卡")
            if card.get("status") in ("rejected", "expired", "failed"):
                relay = rec.get("relay")
                rec.clear()                              # 人拒絕或過期（含 Agent 直送超過上限）：重新報價、建一張新卡
                if relay:
                    rec["relay"] = relay                 # 接力已上傳的那張沿用，不重傳
                card = None
            elif card.get("status") == "pending":
                return self._blocked(card)
        if card is None:
            src = req["first_frame"].get("source")
            relay_ref = bo_refs = None
            if src == "prev_last" and self._relay is not None and not self._work_frames.get(req["shot_key"]):
                relay_ref = rec.get("relay") or self._relay_first(req, rec)
            elif src == "blockout" and self._upload is not None and self._blockout_of is not None:
                bo_refs = self._blockout_refs(req)       # 失敗只記 blockout:fallback:<代碼>，照舊只送提示詞
            elif src in ("prev_last", "blockout"):
                self._note("first_frame")                # 首幀接力沒開／灰模首幀還沒接（要先取格上傳）：只送提示詞
            body = self._body(req, relay_first=relay_ref, blockout=bo_refs)
            code, sheet = self._call("POST", "/api/generate", body)
            if code in (402, 409) and isinstance(sheet, dict) and sheet.get("direct"):
                # Agent 直送被拒（沒設上限 409／超過上限 402）：卡片已標 rejected、上游沒收到東西。停下來問人（over_limit）；
                # 人調高上限之後 resume，這張被拒的卡會重新報價、建新卡（上面那段，接力那張沿用 rec["relay"]）。Agent 自己改不了上限
                card = sheet.get("approval") if isinstance(sheet.get("approval"), dict) else {}
                rec["card"] = card.get("id")
                return self._blocked(dict(card, note=sheet.get("error")), "over_limit")
            sheet = self._ok(code, sheet, what="報價")
            card = sheet.get("approval")
            if not isinstance(card, dict) or not card.get("id"):
                raise fexec.ExecutorError("報價沒有建出核准卡（本機的 Agent 報價一律建卡）")
            rec["card"] = card["id"]
            if card.get("status") != "approved":
                return self._blocked(card)
        cost = self._amount(card)
        if not rec.get("take"):
            t = self._ok(*self._call("POST", "/api/takes", {
                "project_id": self.project_id, "shot_key": req["shot_key"], "parent_take": self._take_of(req["parent"]),
                "reason": req.get("reason"), "approval_id": card["id"], "status": "queued"}), what="記 take")
            rec["take"] = t["id"]
        code, out = self._call("POST", "/api/approvals/submit", {"id": card["id"], "expect_amount": card.get("amount")})
        if code == 409 and isinstance(out, dict) and out.get("repriced"):
            return self._blocked(out.get("approval") or card, "repriced")
        if code == 409 and isinstance(out, dict) and "approval" not in out:
            # 卡片送不出去（還沒核准、剛被收回、上限改了）：上游沒收到東西，不算失敗、不吃重做次數，等人
            return self._blocked(dict(card, note=out.get("error")))
        if not 200 <= code < 300 or not out.get("id"):
            # 上游明確拒絕確認：沒有建任務、沒有扣（本機只有自己的金鑰，卡片已標 failed）
            self._call("POST", "/api/takes/move", {"id": rec["take"], "status": "failed",
                                                   "error": str((out or {}).get("error") or code)[:200]})
            self._call("POST", "/api/takes/move", {"id": rec["take"], "status": "refunded"})
            failed = {"state": "failed", "refunded": True, "take": rec["take"]}
            rec.clear()
            return failed
        rec.update(job=out["id"], cost=cost)
        self._ok(*self._call("POST", "/api/takes/move", {"id": rec["take"], "status": "generating", "job_id": out["id"]}),
                 what="take 轉 generating")
        return {"state": "submitted", "job": out["id"], "take": rec["take"], "cost": cost}

    def _relay_first(self, req, rec):
        """prev_last 的這一鏡：上一鏡定稿的最後一格 → 上傳 → asset://。失敗回 None（記退回代碼，照舊送件）。"""
        take = req["first_frame"].get("take")
        if not take:
            self._note("frame_relay:fallback:no_prev")
            return None
        if self._relay_cache.get(take):
            rec["relay"] = self._relay_cache[take]
            self._note("frame_relay")
            return rec["relay"]
        try:
            ref, why = self._relay(take)
        except Exception as e:                           # noqa: BLE001 —— 接力壞了不擋送件
            ref, why = None, "error:" + type(e).__name__
        if not ref:
            self._note("frame_relay:fallback:" + str(why or "unknown"))
            return None
        rec["relay"] = ref                               # 同一個動作再報價（卡被拒、過期）不重傳
        self._relay_cache[take] = ref                    # 同一個來源 take：重做、別的動作也不重傳
        self._note("frame_relay")
        return ref

    def _blockout_refs(self, req):
        """這一鏡的灰模 → 依這一家收的種類上傳 → {種類: "asset://…"}。沒準備好、這一家都不收、首幀傳不上去 → None。"""
        key = req["shot_key"]
        try:
            bo, pin_last = self._blockout_of(key)
        except Exception:                                # noqa: BLE001
            bo, pin_last = None, False
        ups = (bo or {}).get("uploads") or {}
        if not ups:
            self._note("blockout:fallback:" + str((bo or {}).get("fallback") or "not_ready"))
            return None
        caps = {k: (self.caps.get(k) or {}).get("status") if isinstance(self.caps.get(k), dict) else self.caps.get(k)
                for k in ("first_frame", "last_frame", "input_references")}
        kinds = [k for k in blockout_frames.slots(caps) if k != "last_frame" or pin_last]
        if not kinds:
            self._note("blockout:fallback:caps")
            return None
        refs = {}
        for kind in kinds:
            ck = "%s/%s" % (key, kind)
            ref = self._bo_cache.get(ck)
            if not ref:
                try:
                    ref, why = self._upload(ups.get(kind), "blockout-%s-%s" % (key, kind))
                except Exception as e:                   # noqa: BLE001 —— 上傳壞了不擋送件
                    ref, why = None, "error:" + type(e).__name__
                if not ref:
                    self._note("blockout:fallback:upload:%s" % (why or "unknown"))
                    if kind != "last_frame":
                        return None                      # 首幀或運鏡片傳不上去：這一鏡照舊送
                    continue                             # 尾幀傳不上去：只送首幀
                self._bo_cache[ck] = ref
            refs[kind] = ref
        return refs

    def _note(self, code):
        if code not in self.notes:
            self.notes.append(code)

    def _body(self, req, relay_first=None, blockout=None):
        body = self._body_base(req)
        wf = self._work_frames.get(req.get("shot_key"))
        if wf:
            if blockout:
                self._note("blockout:fallback:work_frames")      # 作品指定的首尾幀優先
            return self._with_work_frames(body, wf, req)
        if blockout:
            if any(k in body for k in ("frame_images", "image_url", "input_references")):
                self._note("blockout:controls_win")              # 導演控制已經組了首尾幀或參考
                return body
            if self._frames is None:
                self._note("blockout:fallback:no_caps")
                return body
            try:
                extra, notes = blockout_frames.bind(self.model, blockout, self._frames, pin_last="last_frame" in blockout)
            except ValueError:                           # model_caps.CapsError：這一家吃不了，照舊送
                self._note("blockout:fallback:caps")
                return body
            body.update(extra)
            self._note("blockout_frames")
            for n in notes:
                self._note("frames:" + n if n != "last_dropped" else "blockout:last_dropped")
            return body
        if relay_first and not any(k in body for k in ("frame_images", "image_url")):
            if self._frames is None:
                self._note("frame_relay:fallback:no_caps")
                return body
            try:
                extra, notes = self._frames(self.model, relay_first, None)
            except ValueError:                           # model_caps.CapsError：這一家吃不了首幀，照舊送
                self._note("frame_relay:fallback:caps")
                return body
            body.update(extra)
            for n in notes:
                self._note("frames:" + n)
        return body

    def _with_work_frames(self, body, wf, req):
        """這一鏡在作品裡指定了首尾幀或參考圖：照它送（首幀接力這一鏡不做，記 work_frames:over_relay）。
        導演控制已經組了首尾幀或參考圖的話以導演控制為準（記 work_frames:controls_win）。"""
        if any(k in body for k in ("frame_images", "image_url", "input_references")):
            self._note("work_frames:controls_win")
            return body
        if (req.get("first_frame") or {}).get("source") == "prev_last":
            self._note("work_frames:over_relay")
        if wf.get("input_references"):
            body["input_references"] = [dict(r) for r in wf["input_references"]]
            self._note("work_frames:refs")
            return body
        if self._frames is None:
            raise fexec.ExecutorError("這一鏡指定了首尾幀，但沒有 model_caps.frames_payload 可以換欄位")
        try:
            extra, notes = self._frames(self.model, wf.get("first_frame"), wf.get("last_frame"))
        except ValueError as e:                          # model_caps.CapsError：已知會失敗，不送
            raise fexec.ExecutorError(str(e)) from None
        body.update(extra)
        self._note("work_frames:frames")
        for n in notes:
            self._note("frames:" + n)
        return body

    def _body_base(self, req):
        """一鏡的 /api/generate body。沒有 controls：跟以前一字不差。有：dir_controls.compose(desc, caps) 組
        （提示詞含運鏡／站位／表演；controls、cast 交給本機的 cast_refs.prepare；首尾幀照 model_caps 換欄位）。"""
        base = {"model": self.model, "prompt": req["prompt"], "seconds": int(round(req["seconds"])),
                "aspect_ratio": self.aspect_ratio, "resolution": self.resolution, "require_confirmation": True}
        base.update(self.extra)                          # 沒有附加欄位（一般的 run）：body 跟以前一字不差
        desc = req.get("controls")
        if not desc:
            return base
        try:
            comp = dir_controls.compose(desc, self.caps)
        except dir_controls.DirControlsError as e:
            raise fexec.ExecutorError("導演控制的描述檔組不出生成輸入：%s" % e) from None
        b = comp["body"]
        for w in comp["warnings"]:
            self._note("controls:" + w)
        if b.get("model") and b["model"] != self.model:
            self._note("controls:model_ignored")         # 這一次拍片的模型固定（報價、上限都照它）
        body = dict(base, prompt=b["prompt"] or base["prompt"])
        if b.get("resolution"):
            body["resolution"] = b["resolution"]
        for k in ("controls", "cast", "cast_shot", "input_references"):
            if k in b:
                body[k] = b[k]
        if b.get("first_frame") or b.get("last_frame"):
            if self._frames is None:
                raise fexec.ExecutorError("描述檔帶了首尾幀，但沒有 model_caps.frames_payload 可以換欄位")
            try:
                extra, notes = self._frames(self.model, b.get("first_frame"), b.get("last_frame"))
            except ValueError as e:                      # model_caps.CapsError：已知會失敗，不送
                raise fexec.ExecutorError(str(e)) from None
            body.update(extra)
            for n in notes:
                self._note("frames:" + n)
        return body

    def _take_of(self, parent):
        return parent if isinstance(parent, str) and parent.startswith("tk_") else None

    # ── poll ──
    def poll(self, req):
        code, s = self._call("GET", "/api/status?id=" + str(req["job"]))
        s = self._ok(code, s, "查進度")
        state = str(s.get("status") or "").lower()
        refunded = own_key_refunded(s)
        if req["purpose"] == "refund":
            if refunded:
                self._call("POST", "/api/takes/move", {"id": req["take"], "status": "refunded"})
            return {"state": "failed", "refunded": refunded}
        if state in DONE:
            self._call("POST", "/api/takes/move", {"id": req["take"], "status": "ready"})
            return {"state": "ready", "take": req["take"]}
        if state in FAILED or state == "refunded":
            self._call("POST", "/api/takes/move", {"id": req["take"], "status": "failed", "error": state})
            if refunded:
                self._call("POST", "/api/takes/move", {"id": req["take"], "status": "refunded"})
            return {"state": "failed", "refunded": refunded}
        return {"state": "running"}

    # ── 品管報告記回 take（qc 本身由呼叫端做）──
    def record_qc(self, take, reports):
        self._ok(*self._call("POST", "/api/takes/qc", {"id": take, "reports": reports}), what="記品管")

    # ── deliver ──
    def deliver(self, req):
        segs = [dict(s) for s in req["chain_segments"]]
        for s in segs:
            s["model"] = self.model
        c = self._ok(*self._call("POST", "/api/chains", {"project_id": self.project_id, "segments": segs}), what="建接力")
        for key, take in req["picks"].items():
            if take:
                self._ok(*self._call("POST", "/api/takes/pick", {"id": take}), what="定稿 %s" % key)
        return {"export": c["id"]}


class AutoQC:
    """主迴圈自動驗片（開關 agent_qc.json／STUDIO_LOCAL_AGENT_QC，預設 off＝照舊由 Agent 自己看片回 checked）。

    check 那一步：這一鏡的 take → job → 以 Agent 身分打本機 /api/qc（不帶 frames，伺服器自己從成片取三格）→ 建一張驗片卡，
    跟生成一樣走預先授權／Agent 直送和上限 → 卡片核准了就 submit_approved 拿判定 → qc_report → 記到 take、交給主迴圈。
    做不了（卡片等人核准、直送超過上限、Agent 範圍不是 full、判定讀不出來…）→ 回 None：主迴圈停在 check、交回呼叫端，
    notes 記 agent_qc:<原因>。人核准卡片之後 Agent 再 step（不帶 event）就會接著送；也可以照舊自己看片回 checked。
    同一個動作只驗一次：卡片 id 與結果記在 ids[動作 id]（存檔一起存），續跑不重報價、不重扣。"""

    def __init__(self, local, extras=None):
        self.local = local
        self.submit, self.poll, self.deliver, self.record_qc = local.submit, local.poll, local.deliver, local.record_qc
        self.notes = local.notes
        # 不花錢的那幾項（seam_check、lock_qc）：extras(act, job) → (報告清單, None) 或 (None, 原因代碼)。
        # 先跑它們再開驗片卡——量不出來就交回呼叫端，不先花驗片的錢
        self._extras = extras

    def _stop(self, code):
        self.local._note("agent_qc:" + code)
        return None

    def qc(self, req):
        L = self.local
        rec = L.ids.setdefault(req["id"], {})
        if rec.get("qc_reports") is not None:
            return rec["qc_reports"]
        job = rec.get("qc_job")
        if not job:
            code, t = L._call("GET", "/api/takes?id=" + str(req["take"]))
            job = t.get("job_id") if 200 <= code < 300 and isinstance(t, dict) else None
            if not job:
                return self._stop("no_job")
            rec["qc_job"] = job
        extra = rec.get("qc_extra")
        if extra is None and self._extras is not None:
            extra, why = self._extras(req, job)
            if extra is None:
                return self._stop(why or "extra_unavailable")
            rec["qc_extra"] = extra
        card = None
        if rec.get("qc_card"):
            code, card = L._call("GET", "/api/approvals?id=" + rec["qc_card"])
            if not (200 <= code < 300 and isinstance(card, dict)) or card.get("status") in ("rejected", "expired", "failed"):
                rec.pop("qc_card", None)                 # 被拒或過期：重新報價、建一張新卡
                card = None
            elif card.get("status") == "pending":
                return self._stop("card_pending")
        if card is None:
            code, sheet = L._call("POST", "/api/qc", {"job": job})
            if code == 403:
                return self._stop("scope")               # 本機 Agent 範圍不是 full
            if code in (402, 409) and isinstance(sheet, dict) and sheet.get("direct"):
                return self._stop("over_limit")          # Agent 直送被拒：卡片已 rejected，人調高上限之後再 step
            if not 200 <= code < 300 or not isinstance(sheet, dict):
                return self._stop("quote_failed:%d" % code)
            card = sheet.get("approval") or {}
            if not card.get("id"):
                return self._stop("no_card")
            rec["qc_card"] = card["id"]
            if card.get("status") != "approved":
                return self._stop("card_pending")
        code, out = L._call("POST", "/api/approvals/submit", {"id": card["id"], "expect_amount": card.get("amount")})
        if not 200 <= code < 300 or not isinstance(out, dict) or not isinstance(out.get("verdict"), dict):
            if 200 <= code < 300 or code >= 500:
                rec.pop("qc_card", None)                 # 卡片已經用掉或標 failed：下次重新報價
            return self._stop("submit_failed:%d" % code)
        if not out["verdict"].get("ok"):
            rec.pop("qc_card", None)
            return self._stop("unreadable")              # 判定讀不出來不算不合格（不白重抽），交回 Agent 自己看
        reports = [qc_report.from_qc_verdict(out["verdict"], job, req["shot_key"])] + list(extra or [])
        L.record_qc(req["take"], reports)
        rec["qc_reports"] = reports
        L._note("agent_qc")
        return reports


class WithQC:
    """把一個品管來源（例如 FakeExecutor.qc、之後的本機驗片）接到 LocalExecutor 上，報告順便記到 take。"""

    def __init__(self, local, qc):
        self.local, self._qc = local, qc
        self.submit, self.poll, self.deliver = local.submit, local.poll, local.deliver

    def qc(self, req):
        reports = self._qc(req)
        self.local.record_qc(req["take"], reports)
        return reports


# ───────────────────────────────────────────── /api/local/agent/*（studio_local._agentloop 呼叫）

RUN_ID = re.compile(r"^agr_[0-9a-f]{24}$")
# 只給一句話時規劃只是佔位（整句複製成幾段、不拆鏡；docs/agent-first-run.md #4）：明講下一步要 Agent 自己寫鏡頭表
NEXT_DRAFT = ("這只是草稿：你只給了一句需求，規劃把整句平均切段、沒有拆鏡。請先把需求拆成鏡頭表，"
              "寫成 input={\"version\":1,\"segments\":[{\"prompt\":…,\"seconds\":…},…]}（request 只是說明），"
              "再呼叫一次 agent_plan 看預算，確定了才 agent_run(action=start)")
START_KEYS = {"request", "input", "caps", "has_cast_refs", "max_retakes", "target_seconds", "model", "aspect_ratio",
              "resolution", "project_id", "budget", "storyboard", "cast", "payload_extra"}
# 範本作品送件時要多帶的欄位（templates.build 的 shot 裡有、主迴圈的 body 原本沒有的）：只收這兩個
PAYLOAD_EXTRA = ("negative_prompt", "generate_audio")
# STUDIO_WORK_FRAMES 開著時範本作品還多帶這兩個（templates.build 照能力表換好的首尾幀）；關著時 clean_extra 照舊不收
PAYLOAD_EXTRA_FRAMES = ("frame_images", "image_url")
WORK_FRAMES_ENV = "STUDIO_WORK_FRAMES"


def clean_extra(v, frames=False):
    """start 的 payload_extra → 只留 PAYLOAD_EXTRA、型別對的；其他鍵或型別不對丟 ValueError。
    frames（STUDIO_WORK_FRAMES 開著）：多收 frame_images（字串或物件陣列）與 image_url（字串）。"""
    if v is None:
        return {}
    keys = PAYLOAD_EXTRA + (PAYLOAD_EXTRA_FRAMES if frames else ())
    if not isinstance(v, dict) or set(v) - set(keys):
        raise ValueError("payload_extra 只收 %s" % "、".join(keys))
    out = {}
    if frames and v.get("frame_images") is not None:
        fi = v["frame_images"]
        if not isinstance(fi, list) or not 0 < len(fi) <= 2 or not all(isinstance(x, (str, dict)) for x in fi):
            raise ValueError("payload_extra.frame_images 要是 1–2 個的陣列（網址字串或 {frame_type, image_url}）")
        out["frame_images"] = fi
    if frames and v.get("image_url") is not None:
        if not isinstance(v["image_url"], str) or not v["image_url"].strip():
            raise ValueError("payload_extra.image_url 要是字串")
        out["image_url"] = v["image_url"]
    if v.get("negative_prompt") is not None:
        if not isinstance(v["negative_prompt"], str) or len(v["negative_prompt"]) > 2000:
            raise ValueError("payload_extra.negative_prompt 要是 2000 字以內的字串")
        out["negative_prompt"] = v["negative_prompt"]
    if v.get("generate_audio") is not None:
        if not isinstance(v["generate_audio"], bool):
            raise ValueError("payload_extra.generate_audio 要是 true／false")
        out["generate_audio"] = v["generate_audio"]
    return out
# 長片接力（plan_ea79c4 fb2-long／filming-agent_48c0ee long-film），兩個開關都預設關、只看環境變數：
#   STUDIO_LONG_FILM            plan／start 沒帶 caps 時用 model_caps.caps(model) 補（不補就不會接力、也不排接縫）；
#                               只有一句需求、沒有 Agent 的腳本時改用 draft_long（6–10 段）。Agent 寫的腳本永遠優先
#   STUDIO_LONG_FILM_SEAM_REDO  交片前量每個接縫，不合格（SSIM < 門檻）的那一段重做一次（每個接縫最多 1 次，
#                               原因 seam_jump、附分數；重做次數與預估費用寫進交片紀錄 summary.seam_redo）
LONG_FILM_ENV = "STUDIO_LONG_FILM"
SEAM_REDO_ENV = "STUDIO_LONG_FILM_SEAM_REDO"
NEXT_DRAFT_LONG = ("這是長片退路的草稿（STUDIO_LONG_FILM）：照目標秒數切成 6–10 段、每段標上段落位置，內容還是同一句需求。"
                   "你自己寫的分鏡永遠優先：把需求拆成鏡頭表寫成 input，再呼叫一次 agent_plan")


def _clean_shot_frames(v):
    """start 的 shot_frames（只有 STUDIO_WORK_FRAMES 開著才收得進來）→ {鏡號: {first_frame?, last_frame?} 或 {input_references}}。"""
    if v is None:
        return {}
    if not isinstance(v, dict) or len(v) > 30:
        raise ValueError("shot_frames 要是 {鏡號: {…}}（最多 30 鏡）")
    out = {}
    for k, f in v.items():
        if not isinstance(f, dict) or not f or set(f) - {"first_frame", "last_frame", "input_references"}:
            raise ValueError("shot_frames.%s 只能有 first_frame、last_frame 或 input_references" % k)
        if f.get("input_references") and (f.get("first_frame") or f.get("last_frame")):
            raise ValueError("shot_frames.%s：首尾幀跟參考圖只能選一種" % k)
        if any(f.get(x) is not None and not isinstance(f[x], str) for x in ("first_frame", "last_frame")) or \
                (f.get("input_references") is not None and not isinstance(f["input_references"], list)):
            raise ValueError("shot_frames.%s 的型別不對" % k)
        out[str(k)] = f
    return out


def _flag(env, name):
    return str((env if env is not None else os.environ).get(name, "")).strip().lower() in ("1", "on", "true")


def long_film_on(env=None):
    return _flag(env, LONG_FILM_ENV)


def seam_redo_on(env=None):
    return _flag(env, SEAM_REDO_ENV)


def _plan_caps(body, caps_of, env):
    """→ (caps, 要加的警告)。STUDIO_LONG_FILM 沒開、或呼叫端自己給了 caps：原樣（跟以前一樣）。"""
    caps = body.get("caps")
    # 灰模首尾幀真的送（M7-0，STUDIO_BLOCKOUT_SEND）也要照模型能力表規劃：不然 long_plan 不知道這一家收首幀，灰模那幾鏡不會排成 blockout
    if caps is not None or not (long_film_on(env) or blockout_frames.send_on(env)) or caps_of is None:
        return caps, []
    model = body.get("model")
    if not isinstance(model, str) or not model.strip():
        return caps, ["caps_no_model"]                  # 只規劃又沒給 model：補不了，照舊（不接力）
    caps = caps_of(model.strip()) or {}
    warn = ["caps_auto"]
    if (caps.get("first_frame") or {}).get("status") != "ok":
        warn.append("caps_no_first_frame")              # 能力表裡這個模型的首幀沒實測過：不接力
    return caps, warn


class SeamGate:
    """交片前的接縫閘（STUDIO_LONG_FILM_SEAM_REDO 開著才包）：deliver 動作帶 seam_redo 時，先量每個接縫
    （seam(上一段定稿的 job, 這一段定稿的 job)，跟自動驗片同一支量法），不合格而且還沒重做過的回 {"seam_failed": […]}
    交給主迴圈只重做那幾段；都合格（或都重做過了）才真的交片，回應多 seams（每個接縫的分數）。量不出來的接縫不擋，
    notes 記 seam_redo:unmeasured。其他動作原樣交給裡面那一層。"""

    def __init__(self, inner, ids, seam, user_frames=()):
        self._inner, self._ids, self._seam = inner, ids, seam
        # 使用者在作品裡指定了首幀的鏡（STUDIO_WORK_FRAMES）：接縫不合格也不重做（重做會換掉他指定的首幀），記 skipped
        self._user_frames = set(user_frames or ())
        self.notes = inner.notes

    def __getattr__(self, k):
        return getattr(self._inner, k)

    def _note(self, code):
        if code not in self.notes:
            self.notes.append(code)

    def deliver(self, req):
        sr = req.get("seam_redo")
        if not sr:
            return self._inner.deliver(req)
        job_of = {r["take"]: r.get("job") for r in self._ids.values() if isinstance(r, dict) and r.get("take")}
        picks = req.get("picks") or {}
        scores, bad = [], []
        for after, before in sr["seams"]:
            a, b = job_of.get(picks.get(after)), job_of.get(picks.get(before))
            try:
                score = self._seam(a, b) if a and b else None
            except Exception:                           # noqa: BLE001 —— 量不出來不擋交片
                score = None
            score = None if score is None else round(float(score), 3)
            scores.append({"key": before, "after": after, "score": score})
            if score is None:
                self._note("seam_redo:unmeasured")
            elif score < sr["threshold"] and before in self._user_frames:
                scores[-1]["skipped"] = "user_frame"
            elif score < sr["threshold"] and before not in sr["done"]:
                bad.append({"key": before, "score": score})
        if bad:
            return {"seam_failed": bad}
        return dict(self._inner.deliver(req) or {}, seams=scores)


STEP_KEYS = {"run", "decision", "event"}
# 呼叫端能送的事件：Agent 自己看片（checked）、按中斷、補好的分鏡（controls）；其他結果只由執行端產生
CALLER_EVENTS = ("checked", "interrupt", "controls")
_GUARD = threading.Lock()
_BUSY = set()


def _path(data_dir, run):
    d = os.path.join(data_dir, "agent_runs")
    os.makedirs(d, mode=0o700, exist_ok=True)
    return os.path.join(d, run + ".json")


def _load(data_dir, run):
    if not RUN_ID.match(str(run or "")):
        return None
    try:
        with open(_path(data_dir, run), encoding="utf-8") as f:
            return json.load(f)
    except (OSError, ValueError):
        return None


def _save(data_dir, run, rec):
    p = _path(data_dir, run)
    tmp = p + ".tmp"
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w", encoding="utf-8") as f:
        json.dump(rec, f, ensure_ascii=False)
    os.replace(tmp, p)


def _reply(run, rec, act, ex):
    st = rec["state"]
    return {"run": run, "action": act, "summary": agent_loop.summary(st), "log_tail": st["log"][-8:],
            "notes": sorted(set(rec.get("notes", []) + (ex.notes if ex else [])))}


def _blockout_of(rec):
    """執行端問「這一鏡的灰模」：(state 裡這一鏡的 blockout, 規劃有沒有把尾幀釘成灰模)。讀 rec 當下的 state（step 裡才寫回）。"""
    def of(key):
        s = next((x for x in rec["state"]["shots"] if x["key"] == key), {})
        seg = next((g for g in ((rec["state"].get("plan") or {}).get("segments") or []) if g.get("key") == key), {})
        return s.get("blockout"), ((seg.get("last_frame") or {}).get("pin") == "blockout")
    return of


def _executor(rec, port, secret, caps_of, frames, relay=None, upload=None):
    e = rec["exec"]
    return LocalExecutor(port, secret, model=e["model"], aspect_ratio=e["aspect_ratio"], resolution=e["resolution"],
                         project_id=e.get("project_id"), ids=rec["ids"], caps=caps_of(e["model"]) if caps_of else None,
                         frames=frames, relay=relay, relay_cache=rec.setdefault("relay_by_take", {}), extra=e.get("extra"),
                         work_frames=e.get("frames"),
                         **({"blockout_of": _blockout_of(rec), "upload": upload,
                             "blockout_cache": rec.setdefault("blockout_refs", {})} if upload is not None else {}))


_RENDERING = set()                                      # 正在背景渲染灰模的 run（同一個 run 只准一支 Blender）


def _bo_dir(data_dir, run):
    return os.path.join(data_dir, "blockout", run)


def _alive(pid):
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    return True


def _render_bg(data_dir, run, scenes, *, env, render, caps, ffprobe, ffmpeg):
    """背景執行緒：依序準備每一鏡（一次一支 Blender），結果原子寫進 results.json。同一個 run 已經在跑就不再起。"""
    with _GUARD:
        if run in _RENDERING:
            return False
        _RENDERING.add(run)
    wd = _bo_dir(data_dir, run)

    def work():
        pids, results = [], {}
        try:
            def rfn(scene, outdir):
                kw = {"on_start": pids.append}
                if render is None:
                    kw["ffmpeg"] = ffmpeg or "ffmpeg"
                    if blockout_frames.use_draft(env):       # 草稿渲染（A11，STUDIO_PREVIS_DRAFT=on 而且 shadow）
                        kw["draft"] = True
                return (render or blender.render)(scene, outdir, **kw)
            prep = blockout_frames.preparer(wd, env, rfn, caps, ffprobe)
            for key in sorted(scenes):
                results[key] = prep(key, scenes[key]) if prep else {"mode": "legacy", "first_frame": None,
                                                                      "fallback": "legacy"}
        except Exception as e:                          # noqa: BLE001 — 背景壞了：沒做完的鏡一律降級，不擋主迴圈
            for key in scenes:
                results.setdefault(key, {"mode": blockout_frames.mode(env), "first_frame": None,
                                         "fallback": "render", "error": str(e)[:200]})
        finally:
            out = {"results": results, "pids": pids, "pids_ended": not any(_alive(p) for p in pids)}
            os.makedirs(wd, mode=0o700, exist_ok=True)
            tmp = os.path.join(wd, "results.json.tmp")
            with open(tmp, "w", encoding="utf-8") as f:
                json.dump(out, f, ensure_ascii=False)
            os.replace(tmp, os.path.join(wd, "results.json"))
            with _GUARD:
                _RENDERING.discard(run)
    threading.Thread(target=work, name="blockout-" + run, daemon=True).start()
    return True


def _blockout_sync(data_dir, run, rec, st, **kw):
    """step 進來時：背景渲染做完了就寫回主迴圈；還沒做完而且沒在跑（程序重啟過）就再起一次。"""
    if not st.get("blockout_pending"):
        return
    try:
        with open(os.path.join(_bo_dir(data_dir, run), "results.json"), encoding="utf-8") as f:
            res = json.load(f)
    except (OSError, ValueError):
        res = None
    if res is not None:
        agent_loop.apply_blockout(st, res.get("results") or {})
        rec["blockout"] = {"pids": res.get("pids", []), "pids_ended": res.get("pids_ended")}
        return
    with _GUARD:
        running = run in _RENDERING
    if not running:
        try:
            with open(os.path.join(_bo_dir(data_dir, run), "scenes.json"), encoding="utf-8") as f:
                scenes = json.load(f)
        except (OSError, ValueError):
            agent_loop.apply_blockout(st, {k: {"first_frame": None, "fallback": "lost"} for k in st["blockout_pending"]})
            return
        _render_bg(data_dir, run, scenes, **kw)


def _auto_extras(rec, local, video_of, ffmpeg, env, seam):
    """自動驗片的不花錢那幾項（AutoQC 用）：照 check 動作的 checks 跑 seam_check 與 lock_qc。
    → extras(act, job) → (報告清單, None) 或 (None, 原因代碼：seam_unavailable／lock_qc_unavailable)。
    seam(prev_job, job) → SSIM 分數或 None（studio_local 注入：上一鏡定稿的最後一格 vs 這一鏡的第一格，postblocks.seam_check 的量法）。"""
    keys = [s["key"] for s in rec["state"]["shots"]]

    def run(act, job):
        out = []
        checks = act.get("checks") or []
        if "seam_check" in checks:
            i = act.get("segment") or 0
            if i <= 0 or seam is None or video_of is None:
                return None, "seam_unavailable"
            code, d = local._call("GET", "/api/takes?project_id=%s&shot_key=%s" % (local.project_id or "", keys[i - 1]))
            prev = next((t for t in (d or {}).get("items", []) if t.get("id") == (d or {}).get("best")), None) \
                if 200 <= code < 300 and isinstance(d, dict) else None
            try:
                score = seam(prev["job_id"], job) if prev and prev.get("job_id") else None
            except Exception:                           # noqa: BLE001
                score = None
            if score is None:
                return None, "seam_unavailable"
            ok = score >= long_plan.SEAM_THRESHOLD
            out.append(qc_report.report("seam_check", "%s>%s" % (keys[i - 1], act["shot_key"]), ok, round(float(score), 3),
                                        [] if ok else ["seam_jump"], None if ok else {"scope": "shot", "target": act["shot_key"]},
                                        "seam_check", "SSIM %.3f（門檻 %.2f）" % (score, long_plan.SEAM_THRESHOLD)))
        ref = act.get("lock_qc_ref")
        if "lock_qc" in checks and ref and blockout_frames.mode(env) != "legacy":
            try:
                rep = blockout_frames.measure(act["shot_key"], {"first_frame": ref}, video_of(job), env, ffmpeg=ffmpeg)
            except Exception:                           # noqa: BLE001
                rep = None
            if rep is None or rep.get("score") is None:
                return None, "lock_qc_unavailable"
            out.append(rep)
        return out, None
    return run


def _lock_qc(rec, st, video_of, ffmpeg, env):
    """checked 進來之前：動作帶 lock_qc_ref 就量構圖。→ 要併進 reports 的報告（或 None）；量不出來記 lock_qc_unavailable。"""
    act = st.get("inflight") or {}
    ref = act.get("lock_qc_ref")
    if not ref or blockout_frames.mode(env) == "legacy":
        return None
    job = next((tk.get("job") for s in st["shots"] for tk in s["takes"] if tk["take"] == act.get("take")), None)
    try:
        if not job or video_of is None:
            raise fexec.ExecutorError("這支 take 沒有 job，或沒有取片的方法")
        rep = blockout_frames.measure(act["shot_key"], {"first_frame": ref}, video_of(job), env, ffmpeg=ffmpeg)
        if rep is None or rep.get("score") is None:
            raise fexec.ExecutorError("量不出構圖")
        return rep
    except Exception:                                   # noqa: BLE001 — 取片／量測壞了只記 unavailable，不影響定稿
        rec["notes"] = sorted(set(rec.get("notes", []) + ["lock_qc_unavailable"]))
        return None


RUNS_MAX = 20


def runs(data_dir):
    """→ [{run, request, phase, pause_reason, updated}]，依修改時間新到舊，最多 RUNS_MAX 筆；讀不出來的檔跳過。"""
    d = os.path.join(data_dir, "agent_runs")
    try:
        names = [n[:-5] for n in os.listdir(d) if n.endswith(".json") and RUN_ID.match(n[:-5])]
    except OSError:
        return []
    def mtime(r):
        try:
            return os.path.getmtime(_path(data_dir, r))
        except OSError:
            return 0
    out = []
    for r in sorted(names, key=mtime, reverse=True):
        rec = _load(data_dir, r)
        if not rec:
            continue
        st = rec.get("state") or {}
        out.append({"run": r, "request": st.get("request"), "phase": st.get("phase"),
                    "pause_reason": (st.get("pause") or {}).get("reason"), "updated": int(mtime(r))})
        if len(out) >= RUNS_MAX:
            break
    return out


def film_shots(data_dir, run):
    """交片預覽要的那一份：這一次拍的每一鏡有哪幾支 take（id，照送出的順序）、作品 id。→ dict 或 None（沒有這一次）。"""
    rec = _load(data_dir, run)
    if not rec:
        return None
    st = rec["state"]
    segs = {g.get("key"): g for g in ((st.get("plan") or {}).get("segments") or []) if isinstance(g, dict)}
    # 真的帶著接力首幀送出去的 take（執行端 ids 記的 relay）：接片時那一段開頭重複上一段最後一格（film-relay-seam）
    relayed = sorted({r["take"] for r in (rec.get("ids") or {}).values()
                      if isinstance(r, dict) and r.get("relay") and r.get("take")})
    return {"run": run, "relayed": relayed, "phase": st.get("phase"), "project_id": (rec.get("exec") or {}).get("project_id"),
            "request": st.get("request"), "model": (rec.get("exec") or {}).get("model"),
            "shots": [{"key": s["key"], "takes": [t["take"] for t in s.get("takes") or [] if t.get("take")],
                       "prompt": (segs.get(s["key"]) or {}).get("prompt"), "seconds": (segs.get(s["key"]) or {}).get("seconds")}
                      for s in st.get("shots") or []],
            **({"seam_redo": agent_loop.seam_redo_summary(st)} if st.get("seam_redo") is not None else {})}


def handle(op, body, *, data_dir, port, secret, caps_of=None, frames=None, ffmpeg=None, render=None, env=None,
           video_of=None, relay=None, auto_qc=False, seam=None, upload=None):
    """→ (HTTP 狀態碼, JSON)。op：runs／get／plan（只規劃）／start／step。每一步最多輪詢一次就交回（不卡住請求），呼叫端再 step。"""
    bo_kw = {"env": env, "render": render, "caps": None, "ffprobe": ffr.find_ffprobe(ffmpeg), "ffmpeg": ffmpeg}
    if op == "runs":                                    # 面板與 Agent 找「目前的 run」：最近改過的 20 筆，唯讀
        return 200, {"items": runs(data_dir)}
    if op == "get":
        rec = _load(data_dir, body.get("run"))
        if not rec:
            return 404, {"error": "沒有這一次拍片"}
        st = rec["state"]
        if st.get("blockout_pending"):                  # 只回報、不寫回（寫回由 step 做，免得跟 step 搶同一份狀態）
            done = os.path.exists(os.path.join(_bo_dir(data_dir, body["run"]), "results.json"))
            with _GUARD:
                rendering = body["run"] in _RENDERING
            st = dict(st, blockout_progress={"done": done, "rendering": rendering})
        return 200, dict(st, run=body["run"], blockout_pids=rec.get("blockout"), exec={k: rec["exec"].get(k) for k in ("model", "project_id")})
    if op == "plan":                                    # 只規劃：跑 agent_loop.start（純函式），不存、不送、不花錢
        extra = set(body) - START_KEYS
        if extra:
            return 400, {"error": "不認得的欄位 %s" % "、".join(sorted(extra))}
        bud = body.get("budget")
        if isinstance(bud, dict) and "auto" in bud:
            return 400, {"error": "這裡沒有 auto：要不要自動核准由核准卡的預先授權決定（你本人在 App 裡設）"}
        try:
            caps, caps_warn = _plan_caps(body, caps_of, env)
            st = agent_loop.start(body.get("request"), body.get("input"), caps, budget=bud,
                                  has_cast_refs=body.get("has_cast_refs", False), max_retakes=body.get("max_retakes", 1),
                                  target_seconds=body.get("target_seconds"), gate="cards",
                                  storyboard=body.get("storyboard"), cast=body.get("cast"),
                                  long_film=long_film_on(env), seam_redo=seam_redo_on(env))
            st["warnings"] += caps_warn
        except agent_loop.LoopError as e:
            return 400, {"error": str(e)}
        p = st["plan"]
        return 200, {"dry_run": True, "summary": agent_loop.summary(st), "totals": p["totals"], "warnings": st["warnings"],
                     "segments": [{k: s.get(k) for k in ("key", "seconds", "prompt", "first_frame")} for s in p["segments"]],
                     "seams": p["seams"], "must_ask": st.get("must_ask") or [], "controls_gaps": st.get("controls_gaps") or {},
                     "next": NEXT_DRAFT_LONG if "script_draft_long" in st["warnings"] else
                     NEXT_DRAFT if "script_draft" in st["warnings"] else
                     "要開拍就 agent_run(action=start, 同樣的 request／input／storyboard＋model)；花錢照核准卡與上限"}
    if op == "start":
        extra = set(body) - START_KEYS - ({"shot_frames"} if _flag(env, WORK_FRAMES_ENV) else set())
        if extra:
            return 400, {"error": "不認得的欄位 %s" % "、".join(sorted(extra))}
        model = body.get("model")
        if not isinstance(model, str) or not model.strip() or len(model) > 120:
            return 400, {"error": "要給 model（模型 ref）"}
        bud = body.get("budget")
        if isinstance(bud, dict) and "auto" in bud:
            return 400, {"error": "這裡沒有 auto：要不要自動核准由核准卡的預先授權決定（你本人在 App 裡設）"}
        try:
            extra = clean_extra(body.get("payload_extra"), frames=_flag(env, WORK_FRAMES_ENV))
            wframes = _clean_shot_frames(body.get("shot_frames"))
        except ValueError as e:
            return 400, {"error": str(e)}
        run = "agr_" + secrets.token_hex(12)
        try:
            caps, caps_warn = _plan_caps(body, caps_of, env)
            st = agent_loop.start(body.get("request"), body.get("input"), caps, budget=bud,
                                  has_cast_refs=body.get("has_cast_refs", False), max_retakes=body.get("max_retakes", 1),
                                  target_seconds=body.get("target_seconds"), gate="cards",
                                  storyboard=body.get("storyboard"), cast=body.get("cast"),
                                  long_film=long_film_on(env), seam_redo=seam_redo_on(env))
            st["warnings"] += caps_warn
        except agent_loop.LoopError as e:
            return 400, {"error": str(e)}
        unknown = sorted(set(wframes) - {s["key"] for s in st["shots"]})
        if unknown:                                     # 鏡號要在規劃裡（先擋，再起灰模渲染）
            return 400, {"error": "shot_frames 的鏡號 %s 不在規劃裡" % "、".join(unknown)}
        # 灰模（shadow）：開關不是 legacy 才準備；在背景渲染，start 先回 wait_blockout（渲染壞了只降級，不擋規劃）
        if blockout_frames.mode(env) != "legacy":
            scenes = agent_loop.mark_blockout_pending(st, body.get("input"))
            if scenes:
                wd = _bo_dir(data_dir, run)
                os.makedirs(wd, mode=0o700, exist_ok=True)
                with open(os.path.join(wd, "scenes.json"), "w", encoding="utf-8") as f:
                    json.dump(scenes, f, ensure_ascii=False)
                _render_bg(data_dir, run, scenes, **bo_kw)
        rec = {"state": st, "ids": {}, "notes": [], "exec": {
            "model": model.strip(), "aspect_ratio": body.get("aspect_ratio") or "9:16",
            "resolution": body.get("resolution") or "720p", "project_id": body.get("project_id")}}
        if extra:                                       # 沒有附加欄位的 run：exec 跟以前一樣（存檔形狀不變）
            rec["exec"]["extra"] = extra
        if wframes:                                     # 作品每一鏡的首尾幀／參考圖（STUDIO_WORK_FRAMES）
            rec["exec"]["frames"] = wframes
        event = None
    elif op == "step":
        extra = set(body) - STEP_KEYS
        if extra:
            return 400, {"error": "不認得的欄位 %s" % "、".join(sorted(extra))}
        run = body.get("run")
        rec = _load(data_dir, run)
        if not rec:
            return 404, {"error": "沒有這一次拍片"}
        event = body.get("event")
        if body.get("decision") is not None:
            if event is not None:
                return 400, {"error": "decision 與 event 一次只給一個"}
            event = {"type": "human", "decision": body["decision"]}
        elif event is not None and (not isinstance(event, dict) or event.get("type") not in CALLER_EVENTS):
            return 400, {"error": "event 只能是 %s（其他結果由執行端產生）" % "、".join(CALLER_EVENTS)}
    else:
        return 404, {"error": "沒有這支端點"}
    with _GUARD:
        if run in _BUSY:
            return 409, {"error": "這一次拍片正在跑，等它這一步回來再送"}
        _BUSY.add(run)
    ex = None
    try:
        # 灰模首尾幀真的送（M7-0）：兩個開關都開才給執行端上傳的方法；沒開時執行端跟以前一模一樣
        ex = _executor(rec, port, secret, caps_of, frames, relay,
                       upload if (upload is not None and blockout_frames.send_on(env)) else None)
        if auto_qc:                                     # agent_qc.json 開著：check 那一步自己驗片（每鏡一張驗片卡）＋接縫、鎖位
            ex = AutoQC(ex, _auto_extras(rec, ex, video_of, ffmpeg or ffr.find_ffmpeg(), env, seam))
        if seam is not None and (rec["state"].get("seam_redo") is not None):     # 這個 run 開拍時開關開著才有
            ex = SeamGate(ex, rec["ids"], seam, (rec["exec"].get("frames") or {}).keys())
        st = rec["state"]
        if op == "step":
            _blockout_sync(data_dir, run, rec, st, **bo_kw)
        try:
            if event is not None and event.get("type") == "checked":
                take = (st.get("inflight") or {}).get("take")
                rep = _lock_qc(rec, st, video_of, ffmpeg or ffr.find_ffmpeg(), env)
                if rep is not None and isinstance(event.get("reports"), list):
                    event = dict(event, reports=[r for r in event["reports"] if (r or {}).get("block") != "lock_qc"] + [rep])
                st, _ = agent_loop.step(st, dict(event, action=(st.get("inflight") or {}).get("id")))
                ex.record_qc(take, event.get("reports"))
                event = None
            st, act = fexec.run(st, ex, max_polls=1, event=event)
        except agent_loop.LoopError as e:
            return 400, {"error": str(e)}
        except fexec.ExecutorError as e:
            # 狀態停在原本那一步（同一個動作 id 會再發一次），但已經建的卡／take／job 要先存：續跑才不會重送、重扣
            _save(data_dir, run, rec)
            return 502, {"error": str(e).replace(secret, "…"), "run": run, "retry": "修好之後用 step 續跑同一個 run"}
        rec["state"], rec["notes"] = st, sorted(set(rec["notes"] + ex.notes))
        _save(data_dir, run, rec)
        return 200, _reply(run, rec, act, ex)
    finally:
        with _GUARD:
            _BUSY.discard(run)
