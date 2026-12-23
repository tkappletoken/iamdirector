"""Filming Agent 的執行端介面（m2-agent-loop 第二期；接法見 docs/agent-executor.md）。

主迴圈（agent_loop）只發動作、收事件；真正去送件、輪詢、品管的是執行端。這支定義執行端要有哪幾個方法、
每個方法吃什麼吐什麼，並提供：

    run(state, executor)  把主迴圈的動作換成執行端呼叫、把回應換成事件餵回去，直到要問人、結束，或輪詢次數用完
    FakeExecutor          測試與 dry-run 用：結果照劇本走，不打網路、不花錢

執行端的方法（鴨子型別，回傳都是 dict）：

    submit(req) → {"state": "submitted", "job", "take", "cost"?}
                  {"state": "blocked", "reason": card_pending|repriced|over_limit, "detail"?, "approve_url"?, "card"?}
                  {"state": "failed", "refunded": bool, "take"?, "job"?, "detail"?}
        req＝generate 動作原樣（id、shot_key、attempt、chain_action、reason、parent、first_frame、prompt、refs、seconds、cost）。
        **要照 req["id"] 冪等**：同一個 id 再送一次（續跑、被擋下後核准了再送）要回同一個 job，不可以再扣一次。
    poll(req)   → {"state": "running"} | {"state": "ready", "take"?} | {"state": "failed", "refunded": bool}
        req＝{"job", "take", "shot_key", "purpose": "generate"|"refund"}；purpose＝refund 時只看錢退了沒（refunded）。
    qc(req)     → [qc_report.report(...) …]（選配；沒有這個方法時 run 停在 check 動作，由呼叫端回 checked 事件）
        req＝check 動作原樣（id、shot_key、take、checks）。每一種 check 回一份報告。
    deliver(req) → {"export": id}（選配；沒有這個方法時 run 停在 deliver 動作交給呼叫端）

執行端不准自己決定重做、不准自己改上限：那兩件事只有主迴圈（重做）與人（上限）能做。

只准 import 標準庫與這個套件自己。
"""
from . import agent_loop, qc_report

MAX_STEPS = 400
MAX_POLLS = 60


class ExecutorError(RuntimeError):
    pass


def _poll(ex, req, max_polls, sleep):
    """輪詢到有結果（生成：ready／failed；退款：refunded）為止；次數用完回 None。"""
    for n in range(max_polls):
        r = ex.poll(req)
        if not isinstance(r, dict) or r.get("state") not in ("running", "ready", "failed"):
            raise ExecutorError("poll 回了看不懂的東西：%r" % (r,))
        if (r.get("refunded") is True) if req["purpose"] == "refund" else r["state"] != "running":
            return r
        if sleep and n + 1 < max_polls:
            sleep()
    return None                                         # 還在跑：交回呼叫端，狀態存起來之後續跑（同一個動作 id）


def _generate(ex, act, max_polls, sleep):
    r = ex.submit(act)
    s = (r or {}).get("state")
    if s == "blocked":
        return {"type": "submit_blocked", "reason": r.get("reason"), "detail": r.get("detail"),
                "approve_url": r.get("approve_url"), "card": r.get("card")}
    if s == "failed":
        return {"type": "generate_failed", "refunded": r.get("refunded") is True, "take": r.get("take"), "job": r.get("job")}
    if s != "submitted" or not r.get("job") or not r.get("take"):
        raise ExecutorError("submit 要回 submitted（帶 job、take）、blocked 或 failed：%r" % (r,))
    p = _poll(ex, {"job": r["job"], "take": r["take"], "shot_key": act["shot_key"], "purpose": "generate"},
              max_polls, sleep)
    if p is None:
        return None
    if p["state"] == "failed":
        return {"type": "generate_failed", "refunded": p.get("refunded") is True, "take": r["take"], "job": r["job"]}
    return {"type": "generated", "take": p.get("take") or r["take"], "job": r["job"], "cost": r.get("cost")}


def run(state, executor, *, max_steps=MAX_STEPS, max_polls=MAX_POLLS, sleep=None, event=None):
    """→ (狀態, 最後一個動作)。停在 ask／done／stopped，或某一個動作輪詢 max_polls 次還沒好（那時動作是 generate／
    wait_refund，狀態裡 inflight 還在，存起來之後再呼叫 run 會用同一個動作 id 續跑）。"""
    st, act = agent_loop.step(state, event)
    for _ in range(max_steps):
        d = act["do"]
        if d in ("ask", "done", "stopped", "wait_blockout"):
            return st, act
        if d == "generate":
            ev = _generate(executor, act, max_polls, sleep)
        elif d == "wait_refund":
            p = _poll(executor, {"job": act.get("job"), "take": act["take"], "shot_key": act["shot_key"],
                                 "purpose": "refund"}, max_polls, sleep)
            ev = None if p is None else {"type": "refunded"}
        elif d == "check":
            if not hasattr(executor, "qc"):
                return st, act                          # 沒有 qc：交給呼叫端（Agent 自己看片，回 checked 事件）
            reports = executor.qc(act)
            if reports is None:
                return st, act                          # qc 這一次做不了（例如驗片卡等人核准）：交回呼叫端，狀態停在 check
            ev = {"type": "checked", "reports": reports}
        elif d == "deliver":
            if not hasattr(executor, "deliver"):
                return st, act
            out = executor.deliver(act) or {}
            if out.get("seam_failed"):                  # 交片前接縫不合格（只有 STUDIO_LONG_FILM_SEAM_REDO 開著的執行端會回）
                ev = {"type": "seam_failed", "seams": out["seam_failed"]}
            elif "seams" in out:
                ev = {"type": "delivered", "export": out.get("export"), "seams": out["seams"]}
            else:
                ev = {"type": "delivered", "export": out.get("export")}
        else:
            raise ExecutorError("不認得的動作 %s" % d)
        if ev is None:
            return st, act
        ev["action"] = act["id"]
        st, act = agent_loop.step(st, ev)
    raise ExecutorError("跑了 %d 步還沒結束" % max_steps)


class FakeExecutor:
    """照劇本回結果的執行端（不打網路、不花錢）。

    script＝{鏡號: [每一次嘗試的結果…]}，結果可以是：
        "pass"                 生成成功、品管通過
        "fail:<缺點代碼>"      生成成功、品管不合格（seam_jump 記在 seam_check，其他記在 qc）
        "gen_failed"           生成失敗、錢已退
        "gen_failed_held"      生成失敗、錢第二次輪詢才退
        "blocked:<原因>"       第一次送件被核准卡擋下（card_pending…），同一個動作 id 再送就過
    沒寫的一律 pass。polls＝生成要輪詢幾次才好（測試「還在跑」用）。calls 記下每一次呼叫，給測試看。"""

    def __init__(self, script=None, polls=1, price_per_second=None):
        self.script = script or {}
        self.polls = polls
        self.price = price_per_second
        self.calls = []
        self.jobs = {}              # action id → job（冪等：同一個 id 回同一個 job）
        self._state = {}            # job → {"left", "outcome", "take", "refund_left"}
        self._blocked = set()
        self._attempt = {}          # take → 第幾次嘗試（自己發的 take 在 submit 記）
        self._foreign = {}          # 鏡號 → 別的執行端發的 take（例如本機的 LocalExecutor），照出現順序算第幾次
        self.spent = 0.0

    def _outcome(self, key, attempt):
        seq = self.script.get(key) or []
        return seq[attempt - 1] if attempt <= len(seq) else "pass"

    def submit(self, req):
        self.calls.append(("submit", req["id"], req["shot_key"], req["attempt"]))
        o = self._outcome(req["shot_key"], req["attempt"])
        if o.startswith("blocked:") and req["id"] not in self._blocked:
            self._blocked.add(req["id"])
            return {"state": "blocked", "reason": o[8:], "detail": "模擬：核准卡等人核准",
                    "approve_url": "iamdirector://approve/apv_fake%s" % req["id"], "card": "apv_fake%s" % req["id"]}
        if req["id"] in self.jobs:
            j = self.jobs[req["id"]]
            return {"state": "submitted", "job": j, "take": self._state[j]["take"], "cost": req.get("cost")}
        j = "job-%s-%d" % (req["shot_key"], req["attempt"])
        take = "tk-%s-%d" % (req["shot_key"], req["attempt"])
        self.jobs[req["id"]] = j
        self._attempt[take] = req["attempt"]
        self._state[j] = {"left": self.polls, "outcome": o, "take": take, "refund_left": 2, "cost": req.get("cost") or 0}
        if o == "gen_failed":
            return {"state": "failed", "refunded": True, "take": take, "job": j}
        self.spent += self._state[j]["cost"]
        return {"state": "submitted", "job": j, "take": take, "cost": req.get("cost")}

    def poll(self, req):
        self.calls.append(("poll", req["job"], req["purpose"]))
        s = self._state[req["job"]]
        if req["purpose"] == "refund":
            s["refund_left"] -= 1
            if s["refund_left"] <= 0 and not s.get("refunded"):
                self.spent -= s["cost"]
                s["refunded"] = True
            return {"state": "failed", "refunded": bool(s.get("refunded"))}
        s["left"] -= 1
        if s["left"] > 0:
            return {"state": "running"}
        if s["outcome"] == "gen_failed_held":
            return {"state": "failed", "refunded": False}
        return {"state": "ready", "take": s["take"]}

    def qc(self, req):
        self.calls.append(("qc", req["id"], req["shot_key"], req["take"]))
        attempt = self._attempt.get(req["take"])
        if attempt is None:
            seen = self._foreign.setdefault(req["shot_key"], [])
            if req["take"] not in seen:
                seen.append(req["take"])
            attempt = seen.index(req["take"]) + 1
        o = self._outcome(req["shot_key"], attempt)
        bad = None
        if o.startswith("fail:"):
            bad = "seam_check" if o == "fail:seam_jump" and "seam_check" in req["checks"] else "qc"
        return [qc_report.report(c, req["take"], c != bad, defects=[o[5:]] if c == bad else [], source="fake")
                for c in req["checks"]]

    def deliver(self, req):
        self.calls.append(("deliver", req["id"]))
        return {"export": "exp-fake"}
