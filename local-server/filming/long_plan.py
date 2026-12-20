"""1 分鐘長片的接續規劃器（plan_ea79c4 M7；使用者：「影片加長到 1 分鐘，前後幀或參考圖銜接完美」）。

一支 60 秒的片要拆成好幾段生成（每段 2–15 秒）。接得好不好，要看每一段的**首幀從哪裡來**：

    prev_last  上一段定稿的最後一格（首幀接力；接縫最順，要那一家實測吃首幀）
    blockout   這一鏡的灰模首幀（換角度的硬切；鏡頭描述檔才有，同樣要吃首幀）
    cast_refs  角色參考圖（那一家不吃首幀時的退路：角色一致，但接縫會跳）
    none       什麼都沒有（只靠提示詞）

plan(輸入, caps) 只算不送、不花錢，回一份 Agent 照著跑的計畫：每段的首幀來源、尾幀要不要交給下一段、
哪些接縫要量（M1 postblocks.seam_check，後一段去掉第 1 格再接＝transition drop_first）、總秒數、總段數、
要上傳的圖幾張、成本估計（呼叫端給單價才算）。`chain_segments` 直接餵 chain_create（takes.clean_segments 吃得下）。

輸入兩種形狀：
    腳本     {"version": 1, "segments": [{"prompt": "…", "seconds": 15, "shot_key"?: "…"}, …]}
    鏡頭表   {"version": 1, "shots": 鏡頭描述檔（filming/shots.py）, "prompts": {"s1": "…"}}
             鏡頭表才有灰模（blockout 首幀、尾幀、運鏡參考片）；前後鏡首尾相接（from＝上一鏡的 to）才算接續，
             不相接＝刻意的硬切，用這一鏡自己的灰模首幀

caps 是 cli/appletoken/core/model_caps.caps(model) 那一格（只看實測 ok；沒測過＝不能用，退回參考圖並列進 warnings）。
"""
from . import blockout, shots

VERSION = 1
MAX_SEGMENTS, SEG_MIN, SEG_MAX = 12, 2, 15          # 同 takes.clean_segments
PROMPT_MAX = 2000
SEAM_THRESHOLD = 0.5                                 # 同 postblocks.seam_check 的預設
EPS = 1e-6


class PlanError(ValueError):
    pass


def _ok(cell):
    return (cell or {}).get("status") == "ok"


def _prompt(v, where):
    if v is None:
        return ""
    if not isinstance(v, str) or len(v) > PROMPT_MAX:
        raise PlanError("%s 要是最多 %d 字的文字" % (where, PROMPT_MAX))
    return v.strip()


def _from_script(desc):
    segs = desc.get("segments")
    if not isinstance(segs, list) or not 0 < len(segs) <= MAX_SEGMENTS:
        raise PlanError("segments 要有 1–%d 段" % MAX_SEGMENTS)
    out, seen = [], set()
    for i, s in enumerate(segs):
        w = "segments[%d]" % i
        if not isinstance(s, dict) or set(s) - {"prompt", "seconds", "shot_key"}:
            raise PlanError("%s 只能有 prompt、seconds、shot_key" % w)
        sec = s.get("seconds")
        if isinstance(sec, bool) or not isinstance(sec, (int, float)) or not SEG_MIN <= sec <= SEG_MAX:
            raise PlanError("%s.seconds 要是 %d–%d" % (w, SEG_MIN, SEG_MAX))
        key = s.get("shot_key") or "seg%d" % (i + 1)
        if not isinstance(key, str) or not shots.KEY_RE.match(key) or key in seen:
            raise PlanError("%s.shot_key 要是 1–32 個英數字、底線或連字號，而且不能重複" % w)
        seen.add(key)
        p = _prompt(s.get("prompt"), w + ".prompt")
        if not p:
            raise PlanError("%s.prompt 不能是空的" % w)
        out.append({"key": key, "seconds": float(sec), "prompt": p, "scene": None, "joined": i > 0})
    return out


def _from_shots(desc):
    try:
        sh = shots.compile(desc.get("shots"))
    except shots.ShotsError as e:
        raise PlanError("shots.%s" % e) from None
    prompts = desc.get("prompts") or {}
    if not isinstance(prompts, dict) or set(prompts) - {s["key"] for s in sh["shots"]}:
        raise PlanError("prompts 要是 {鏡號: 提示詞}，鏡號要在 shots 裡")
    out = []
    for i, s in enumerate(sh["shots"]):
        joined = i > 0 and abs(s["from"] - sh["shots"][i - 1]["to"]) < EPS
        out.append({"key": s["key"], "seconds": round(s["to"] - s["from"], 3), "from": s["from"], "to": s["to"],
                    "prompt": _prompt(prompts.get(s["key"]), "prompts.%s" % s["key"]), "scene": s["scene"],
                    "joined": joined})
    return out


def plan(desc, caps=None, *, has_cast_refs=False, price_per_second=None, max_retakes=1, target_seconds=None):
    """→ {"segments": [...], "seams": [...], "totals": {...}, "warnings": [...], "chain_segments": [...]}。

    has_cast_refs  這個專案有沒有角色參考圖（cast_refs 那條退路能不能走）
    price_per_second  單價（點數／秒，報價那一刻的數字由呼叫端給）；沒給就不估成本、warnings 帶 no_price
    max_retakes   每段最多重做幾次（同 chain_create），算最壞情況的段數與成本"""
    if not isinstance(desc, dict) or desc.get("version") != VERSION:
        raise PlanError("要給 version %d 的腳本（segments）或鏡頭表（shots）" % VERSION)
    if ("segments" in desc) == ("shots" in desc):
        raise PlanError("segments（腳本）與 shots（鏡頭表）要給其中一種")
    extra = set(desc) - {"version", "segments", "shots", "prompts"}
    if extra:
        raise PlanError("不認得的欄位 %s" % "、".join(sorted(extra)))
    if isinstance(max_retakes, bool) or not isinstance(max_retakes, int) or not 0 <= max_retakes <= 5:
        raise PlanError("max_retakes 要是 0–5")
    if price_per_second is not None and (isinstance(price_per_second, bool) or
                                         not isinstance(price_per_second, (int, float)) or price_per_second < 0):
        raise PlanError("price_per_second 要是 ≥ 0 的數字")
    segs = _from_shots(desc) if "shots" in desc else _from_script(desc)
    caps = caps if isinstance(caps, dict) else {}
    ff_ok, lf_ok = _ok(caps.get("first_frame")), _ok(caps.get("last_frame"))
    warnings, out, seams = [], [], []
    uploads = 0

    def warn(code):
        if code not in warnings:
            warnings.append(code)
    for i, s in enumerate(segs):
        seg = {"key": s["key"], "seconds": s["seconds"], "prompt": s["prompt"]}
        if "from" in s:
            seg["from"], seg["to"] = s["from"], s["to"]
        nxt = segs[i + 1] if i + 1 < len(segs) else None
        if s["joined"] and ff_ok:
            first = {"source": "prev_last", "from": segs[i - 1]["key"]}
        elif s["scene"] is not None and ff_ok:
            first = {"source": "blockout", "from": None}
            uploads += 1
        elif has_cast_refs:
            first = {"source": "cast_refs", "from": None}
            if s["joined"] or s["scene"] is not None:
                warn("first_frame_unavailable")         # 想接續（或有灰模）卻不能用首幀：退回參考圖，接縫會跳
        else:
            first = {"source": "none", "from": None}
            warn("no_continuity")                       # 不吃首幀、也沒有角色參考圖：只靠提示詞
        seg["first_frame"] = first
        hand = bool(nxt and nxt["joined"] and ff_ok)
        seg["last_frame"] = {"hand_off_to": nxt["key"] if hand else None,
                             "pin": "blockout" if (s["scene"] is not None and lf_ok) else None}
        # 首尾幀跟角色參考圖不能一起送：伺服器有 frame_images 就不附參考圖（cast_refs.py），MCP 也規定兩者擇一
        framed = first["source"] in ("prev_last", "blockout") or bool(seg["last_frame"]["pin"])
        seg["refs"] = ["cast_refs"] if has_cast_refs and not framed else []
        if has_cast_refs and framed:
            warn("refs_dropped_for_first_frame")        # 這一段的角色長相只靠首幀與提示詞
        if hand:
            uploads += 1                                # 定稿的最後一格要取出來上傳當下一段首幀（以來源 take 計：重做沿用同一張）
        if seg["last_frame"]["pin"]:
            uploads += 1
        if s["scene"] is not None:
            sp = blockout.spec(s["scene"], caps)
            seg["blockout"] = {"size": sp["size"], "bind": sp["bind"], "warnings": sp["warnings"]}
            if not lf_ok:
                warn("last_frame_untested")             # 灰模尾幀先不綁：那一家的尾幀還沒實測過
        if i > 0 and s["joined"]:
            seams.append({"seam": "seam%d" % i, "after": segs[i - 1]["key"], "before": s["key"], "check": "seam_check",
                          "threshold": SEAM_THRESHOLD, "transition": "drop_first" if first["source"] == "prev_last" else None,
                          "redo": {"scope": "shot", "target": s["key"]}})
        out.append(seg)
    if ff_ok and any(x["first_frame"]["source"] == "prev_last" for x in out) and \
            (caps.get("first_frame") or {}).get("drift") == "yes":
        warn("first_frame_drift")                       # 這一家首幀接力時鏡頭會往前漂（寫了 static 也一樣）
    total = round(sum(x["seconds"] for x in out), 3)
    if target_seconds is not None and abs(total - target_seconds) > 5:
        warn("length_off_target")
    n = len(out)
    totals = {"seconds": total, "segments": n, "worst_segments": n * (1 + max_retakes), "uploads": uploads,
              "seams": len(seams), "cost": None, "worst_cost": None}
    if price_per_second is None:
        warn("no_price")
    else:
        totals["cost"] = round(total * price_per_second, 2)
        totals["worst_cost"] = round(total * price_per_second * (1 + max_retakes), 2)
    chain = [{"prompt": x["prompt"], "seconds": x["seconds"], "shot_key": x["key"]} for x in out]
    return {"segments": out, "seams": seams, "totals": totals, "warnings": warnings, "chain_segments": chain}
