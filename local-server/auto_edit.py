"""一鍵粗剪與剪輯指令（plan ai_6883c4，開關 STUDIO_AUTO_EDIT，預設 off）。

網頁版（studio_admin）與桌面本機（local/studio_local）共用這一份，只 import 標準庫與根目錄的 line_timing。
不打上游、不花錢、不寫任何存檔：伺服器只算出一串「剪輯指令」，工作台照著放上時間軸（人按得到的才做得到）。

剪輯指令（ops）是一串 dict，時間一律是**整條時間軸上的秒數**：
    {"op": "add_shot", "uid": 片段, "in"?: 入點, "out"?: 出點}   照順序排上 V1：已經在 V1 的整格搬過來，不在的補一格
    {"op": "add_text", "start": 秒, "end": 秒, "text": 字}         一句字幕，掛在那個時間點底下的那一段
    {"op": "add_sfx", "id": 音效, "at": 秒, "lane"?: "A1"|"A2"}   一支音效（要開音效庫）
    {"op": "trim", "index": 第幾段（0 起）, "in": 入點, "out": 出點}
    {"op": "move", "from": 第幾段, "to": 第幾段}
check_ops() 是唯一的驗證：粗剪產生的、Agent 送來的都走這一支。

粗剪（rough_cut）：分鏡順序 × 每一鏡現在用的那一版 → add_shot；台詞照 line_timing 的分段落在那一段念台詞的時間，
不再整鏡平均分（長句照標點拆、每句不超過約 18 字，同 ui2 的 cueSplit）。沒有可用版本的鏡列進 missing。
"""
import os
import re

import line_timing

ENV = "STUDIO_AUTO_EDIT"
OPS_ENV = "STUDIO_TIMELINE_OPS"   # 第 2 項：Agent 經 MCP timeline_apply 送剪輯指令、工作台照著套（預設 off）
OPS_TOOL = "timeline_apply"
SFX_ENV = "STUDIO_AUTO_SFX"       # 第 3 項：粗剪時照每一鏡的動作配音效（要音效庫 STUDIO_SFX_LIBRARY 也開著；預設 off）
SFX_CATS = ("action", "emotion")  # 自動配的只有動作與情緒：環境音一支二三十秒會蓋過下一鏡，轉場要放在接縫上，先不自動放
SFX_PER_SHOT = 2
SFX_LEAD = 0.2                    # 動作段開始後多久響
MAX_SHOTS = 200          # 同 export_spec.MAX_VIDEO
MAX_OPS = 2000
MAX_TEXT = 200
MAX_TOTAL = 30 * 60      # 同 export_spec.MAX_TOTAL
CUE_CHARS = 18
UID = re.compile(r"^[A-Za-z0-9_.:-]{1,80}$")
SFX_ID = re.compile(r"^[a-z0-9][a-z0-9_-]{0,63}$")
OPS = ("add_shot", "add_text", "add_sfx", "trim", "move")


def mode():
    v = (os.environ.get(ENV) or "").strip().lower()
    return "on" if v == "on" else "off"


def ops_on():
    return (os.environ.get(OPS_ENV) or "").strip().lower() == "on"


ANIM_ENV = "STUDIO_TIMELINE_ANIM"   # 第 4 項：套指令時播剪輯動畫（只是呈現；使用者還能在畫面上關，記在本機；預設 off）


# 桌面版開箱就開這四個（使用者 2026-12-17 選 A）：殼只傳白名單上的開關名稱、從來不帶這四個，
# 所以由本機伺服器的 main() 補成 on（studio_local.desktop_defaults）；環境裡明寫 off 照樣關（測試、除錯）。
# 網頁版不讀這一份，照舊預設關
DESKTOP_ON = (ENV, OPS_ENV, SFX_ENV, ANIM_ENV)


def anim_on():
    return (os.environ.get(ANIM_ENV) or "").strip().lower() == "on"


def sfx_on():
    return (os.environ.get(SFX_ENV) or "").strip().lower() == "on"


# 觸發詞：動作的文字裡出現這些詞才配那一支（音效庫的標籤是給人搜尋用的，太寬：「街燈在玻璃上」會配到玻璃碎裂）。
# 只收動作與情緒類；id 一定要在 sfx_library.json 裡（tests/test_auto_sfx.py 守）
SFX_CUES = {
    "door-open": ("推門", "推開門", "開門", "打開門", "推開店門"),
    "door-close": ("關門", "關上門", "甩上門"),
    "door-knock": ("敲門", "敲了敲門"),
    "running": ("奔跑", "跑步", "跑向", "跑過", "衝向"),
    "car-skid": ("急剎", "急煞", "緊急煞車"),
    "car-horn": ("按喇叭", "喇叭聲"),
    "bus-brake": ("公車剎車", "公車煞車", "公車停下"),
    "glass-break": ("打破玻璃", "玻璃碎", "摔碎", "打碎", "砸碎"),
    "punch": ("揮拳", "一拳", "出拳", "打了他"),
    "body-fall": ("跌倒", "摔倒", "倒在地", "倒地"),
    "page-turn": ("翻書", "翻頁", "翻開書"),
    "phone-vibrate": ("手機震動", "收到訊息", "訊息通知"),
    "phone-ring": ("電話響", "鈴聲響", "手機響"),
    "water-pour": ("倒水", "倒茶", "倒咖啡"),
    "light-switch": ("開燈", "關燈"),
    "camera-shutter": ("拍照", "按下快門"),
    "typing": ("打字", "敲鍵盤"),
    "heartbeat": ("心跳",),
    "gasp": ("倒抽一口氣", "驚呼"),
    "sigh": ("嘆氣", "嘆了口氣"),
    "ding": ("門鈴",),
    "applause": ("歡呼",),
    "cheer": ("鼓掌",),
}


def sfx_pick(text, items):
    """一段動作的文字 → 最合的那一支音效 id；沒有或打平（看不出是哪一支）回 None。
    只看 SFX_CUES：命中的觸發詞越長越優先（「倒抽一口氣」勝過「倒水」不會同時命中的情況下也一樣），打平就不放。
    items 是音效清單（只配清單裡有、而且是動作或情緒類的）。"""
    t = str(text or "")
    have = {it.get("id") for it in items or () if isinstance(it, dict) and it.get("cat", it.get("category")) in SFX_CATS}
    best, top, tie = None, 0, False
    for sid, cues in SFX_CUES.items():
        if sid not in have:
            continue
        score = max((len(c) for c in cues if c in t), default=0)
        if score > top:
            best, top, tie = sid, score, False
        elif score and score == top:
            tie = True
    return None if tie or not best else best


def sfx_ops(prompt, seconds, dur, at, items):
    """一鏡 → add_sfx 指令：每一段動作配一支、放在那段開頭（照片長縮放），同一鏡不重複、最多 SFX_PER_SHOT 支。"""
    sec = seconds if isinstance(seconds, (int, float)) and not isinstance(seconds, bool) and seconds > 0 else dur
    r = line_timing.shot(prompt, sec)
    if not r or not r["segments"]:
        return []
    ps = line_timing.pieces(str(prompt or "")[:line_timing.MAX_PROMPT])
    scale = dur / float(sec) if sec else 1.0
    out, used = [], set()
    for seg, p in zip(r["segments"], ps):
        if seg["kind"] != "action" or p["kind"] != "action" or len(out) >= SFX_PER_SHOT:
            continue
        sid = sfx_pick(p["text"], items)
        if sid and sid not in used:
            used.add(sid)
            out.append({"op": "add_sfx", "id": sid, "at": round(at + min(seg["start"] * scale + SFX_LEAD, max(0.0, dur - 0.2)), 2),
                        "lane": "A1"})
    return out


def activity_args(body):
    """Agent 報的 timeline_apply 動態 → 要存的 args（{"ops": 驗過的指令}）。錯了丟 OpsError。
    網頁（studio_admin._agent_activity_post）與桌面（studio_local._agent_activity）共用。action 一律是空的：
    agent_activity.action 的 CHECK 只收 place／trim／export（018），migration 只新增不改約束，工作台改看工具名。"""
    if body.get("action") is not None:
        raise OpsError("timeline_apply 不帶 action")
    a = body.get("args") if isinstance(body.get("args"), dict) else {}
    return {"ops": check_ops(a.get("ops"))}


class OpsError(Exception):
    def __init__(self, msg):
        super().__init__(msg)
        self.msg = msg


def _num(v, name, lo=0.0, hi=float(MAX_TOTAL)):
    if isinstance(v, bool) or not isinstance(v, (int, float)) or v != v or not lo <= v <= hi:
        raise OpsError("%s 要是 %g～%g 之間的數字" % (name, lo, hi))
    return round(float(v), 3)


def _int(v, name):
    if isinstance(v, bool) or not isinstance(v, int) or not 0 <= v < MAX_SHOTS:
        raise OpsError("%s 要是 0～%d 的整數" % (name, MAX_SHOTS - 1))
    return v


def check_ops(ops):
    """→ 驗過、只留認得欄位的 ops。錯了丟 OpsError（訊息寫給使用者看，含第幾條）。"""
    if not isinstance(ops, list) or not ops:
        raise OpsError("剪輯指令是空的")
    if len(ops) > MAX_OPS:
        raise OpsError("剪輯指令最多 %d 條" % MAX_OPS)
    out = []
    for k, o in enumerate(ops):
        at = "第 %d 條" % (k + 1)
        if not isinstance(o, dict) or o.get("op") not in OPS:
            raise OpsError("%s 不認得（只收 %s）" % (at, "、".join(OPS)))
        op = o["op"]
        try:
            if op == "add_shot":
                if not isinstance(o.get("uid"), str) or not UID.match(o["uid"]):
                    raise OpsError("缺片段")
                q = {"op": op, "uid": o["uid"]}
                if o.get("in") is not None:
                    q["in"] = _num(o["in"], "入點")
                if o.get("out") is not None:
                    q["out"] = _num(o["out"], "出點")
                if "in" in q and "out" in q and q["out"] - q["in"] < 0.2:
                    raise OpsError("太短")
            elif op == "add_text":
                t = o.get("text")
                if not isinstance(t, str) or not t.strip():
                    raise OpsError("沒有字")
                if len(t) > MAX_TEXT:
                    raise OpsError("字太多（最多 %d 字）" % MAX_TEXT)
                q = {"op": op, "start": _num(o.get("start"), "起點"), "end": _num(o.get("end"), "迄點"),
                     "text": t.strip()}
                if q["end"] <= q["start"]:
                    raise OpsError("迄點要在起點之後")
            elif op == "add_sfx":
                if not isinstance(o.get("id"), str) or not SFX_ID.match(o["id"]):
                    raise OpsError("缺音效")
                q = {"op": op, "id": o["id"], "at": _num(o.get("at"), "時間點")}
                if o.get("lane") is not None:
                    if o["lane"] not in ("A1", "A2"):
                        raise OpsError("聲音軌只能是 A1／A2")
                    q["lane"] = o["lane"]
            elif op == "trim":
                q = {"op": op, "index": _int(o.get("index"), "第幾段"),
                     "in": _num(o.get("in"), "入點"), "out": _num(o.get("out"), "出點")}
                if q["out"] - q["in"] < 0.2:
                    raise OpsError("太短")
            else:
                q = {"op": op, "from": _int(o.get("from"), "從第幾段"), "to": _int(o.get("to"), "到第幾段")}
        except OpsError as e:
            raise OpsError("%s（%s）：%s" % (at, op, e.msg)) from None
        out.append(q)
    return out


def cue_split(text, t0, t1):
    """一句台詞 → 幾句字幕（照標點拆、每句不超過約 18 字），時間照字數比例分。同 ui2 的 cueSplit。"""
    parts = []
    for p in re.split(r"(?<=[。！？!?；;，,、])", str(text or "")):
        p = p.strip()
        if not p:
            continue
        if parts and len(parts[-1]) + len(p) <= CUE_CHARS:
            parts[-1] += p
        else:
            parts.append(p)
    if not parts or t1 <= t0:
        return []
    total = sum(len(p) for p in parts) or 1
    out, t = [], t0
    for p in parts:
        d = (t1 - t0) * len(p) / total
        out.append({"start": round(t, 2), "end": round(t + d, 2), "text": re.sub(r"[，,、；;]$", "", p)})
        t += d
    return out


def line_spans(prompt, seconds, dur):
    """一鏡的台詞 → [(片段內起點, 迄點, 台詞)]。時間照 line_timing 的分段，再從分鏡秒數縮放到實際片長。"""
    sec = seconds if isinstance(seconds, (int, float)) and not isinstance(seconds, bool) and seconds > 0 else dur
    r = line_timing.shot(prompt, sec)
    if not r or not r["segments"]:
        return []
    ps = line_timing.pieces(str(prompt or "")[:line_timing.MAX_PROMPT])
    scale = dur / float(sec) if sec else 1.0
    out = []
    for seg, p in zip(r["segments"], ps):
        if seg["kind"] == "line" and p["kind"] == "line":
            out.append((seg["start"] * scale, seg["end"] * scale, p["text"]))
    return out


def rough_cut(body, sfx_items=None):
    """POST /api/auto-edit 的本體 → (status, dict)。
    body：{shots: [{sid, prompt, seconds, uid?, in?, out?, dur?}]}，照分鏡順序；uid 是那一鏡現在用的那一版（沒有就是還沒拍好）。
    回 {ops, missing: [沒有版本的 sid], total: 片長秒數}。
    sfx_items：音效清單（sfx_library.catalog 的 items）。呼叫端只在 STUDIO_AUTO_SFX 與音效庫都開著時給；沒給就不配音效。"""
    if not isinstance(body, dict) or not isinstance(body.get("shots"), list):
        return 400, {"error": "要帶 shots"}
    ops, cues, sfx, missing, acc = [], [], [], [], 0.0
    for s in body["shots"][:MAX_SHOTS]:
        s = s if isinstance(s, dict) else {}
        sid = str(s.get("sid") or "")[:80]
        uid = s.get("uid")
        if not isinstance(uid, str) or not UID.match(uid):
            missing.append(sid)
            continue
        try:
            a = _num(s.get("in", 0) or 0, "入點")
            b = _num(s["out"], "出點") if s.get("out") is not None else a + _num(s.get("dur"), "片長", 0.2)
        except OpsError:
            missing.append(sid)
            continue
        if b - a < 0.2:
            missing.append(sid)
            continue
        op = {"op": "add_shot", "uid": uid}
        if s.get("in") is not None or s.get("out") is not None:
            op.update({"in": a, "out": b})
        ops.append(op)
        prompt = s.get("prompt") if isinstance(s.get("prompt"), str) else ""
        for t0, t1, text in line_spans(prompt, s.get("seconds"), b - a):
            for q in cue_split(text, acc + t0, acc + t1):
                cues.append(q)
        if sfx_items:
            sfx += sfx_ops(prompt, s.get("seconds"), b - a, acc, sfx_items)
        acc += b - a
    ops += [{"op": "add_text", "start": q["start"], "end": q["end"], "text": q["text"][:MAX_TEXT]} for q in cues if q["text"]]
    ops += sfx
    return 200, {"ops": ops, "missing": missing, "total": round(acc, 2)}
