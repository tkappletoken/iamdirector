"""遮擋與安全框提醒附修法（plan 3d-forma-blender_03503c E10；開關 STUDIO_PREVIS_FIX_HINTS，預設 off）。

總分基準卡住的兩份都是「提醒有報、Agent 不知道怎麼修」：臉被擋住（C4）、臉落進直式平台的按鈕欄（C5）。
描述檔的 camera 沒有機位座標（只有 move／speed／size／angle），所以修法只能改描述檔裡現有的欄位。
這裡照順序試一小組候選改法，每一個都整套重驗（compile → 攝影機路徑 → 碰撞與出畫 → 接觸），
只回「那條提醒消失、而且沒有冒出任何新提醒」的第一個：

    1 運鏡放慢（speed: slow；推近、拉遠類的終點就不會那麼緊）
    2 高角度（angle: high；只給遮擋——從上面越過前面那個人）
    3 景別放寬一級（cu → mcu → ms → ws → ews）
    4 把相關的角色挪開：安全框挪那個人、遮擋先挪被擋的再挪擋住的；10、20、30、50 公分，前後左右

每一筆：{"for": 提醒原文, "text": 給人看的一句, "set": [{"path": [...], "value": ...}]}。
set 照順序寫進描述檔（path 是描述檔裡的鍵與索引）就是修好的版本。只用標準庫（網頁與桌面共用）。
"""
import copy
import os

FLAG = "STUDIO_PREVIS_FIX_HINTS"
KINDS = ("occluded", "ui_zone")
SIZES = ("ecu", "cu", "mcu", "ms", "ws", "ews")
STEPS_CM = (10, 20, 30, 50)
SIZE_NAMES = {"ecu": "大特寫", "cu": "特寫", "mcu": "近景", "ms": "中景", "ws": "全景", "ews": "大全景"}


def enabled(env=None):
    return str((env if env is not None else os.environ).get(FLAG, "off")).strip().lower() in ("on", "1", "true")


def put(desc, path, value):
    """把 value 寫進描述檔的 path（鍵與索引；中間的物件不存在就建）。"""
    cur = desc
    for k in path[:-1]:
        if isinstance(cur, dict) and k not in cur:
            cur[k] = {}
        cur = cur[k]
    cur[path[-1]] = value


def apply(desc, fix):
    """回套好修法的新描述檔（不改原本的）。"""
    d = copy.deepcopy(desc)
    for s in fix["set"]:
        put(d, s["path"], copy.deepcopy(s["value"]))
    return d


def _get(desc, path):
    cur = desc
    for k in path:
        if isinstance(cur, dict) and isinstance(k, str):
            cur = cur.get(k)
        elif isinstance(cur, list) and isinstance(k, int) and 0 <= k < len(cur):
            cur = cur[k]
        else:
            return None
    return cur


def _label(path):
    """["shots", 2, "camera", "speed"] → shots[2].camera.speed（給人看的那一句用）。"""
    out = ""
    for k in path:
        out += "[%d]" % k if isinstance(k, int) else ("." if out else "") + k
    return out


def _actor(actors, name):
    for i, a in enumerate(actors or []):
        if isinstance(a, dict) and name in (a.get("name"), a.get("who")):
            at = a.get("at")
            if isinstance(at, list) and len(at) == 2 and all(isinstance(v, (int, float)) and not isinstance(v, bool) for v in at):
                return i, at
            return None
    return None


def _candidates(desc, it):
    """it 可帶 cam_path／actors_path（E10b 多鏡頭：["shots", i, "camera"]、["scene", "actors"]）；rig 鏡頭沒有 speed／angle，只試景別與挪角色。"""
    cp = list(it.get("cam_path") or ["camera"])
    ap = list(it.get("actors_path") or ["actors"])
    cam = _get(desc, cp)
    cam = cam if isinstance(cam, dict) else {}
    rig = "rig" in cam
    move = cam.get("move", "static")
    if not rig and move != "static" and cam.get("speed") != "slow":
        yield {"text": "運鏡放慢（%s 改成 slow）" % _label(cp + ["speed"]), "set": [{"path": cp + ["speed"], "value": "slow"}]}
    if not rig and it["kind"] == "occluded" and cam.get("angle", "eye") == "eye":
        yield {"text": "改成高角度，從上面越過前面的人（%s 改成 high）" % _label(cp + ["angle"]), "set": [{"path": cp + ["angle"], "value": "high"}]}
    size = cam.get("size", "ms")
    if size in SIZES[:-1]:
        wider = SIZES[SIZES.index(size) + 1]
        yield {"text": "景別放寬成%s（%s 改成 %s）" % (SIZE_NAMES[wider], _label(cp + ["size"]), wider), "set": [{"path": cp + ["size"], "value": wider}]}
    who = [it["a_name"]] + ([it["b_name"]] if it["kind"] == "occluded" else [])
    for name in who:
        hit = _actor(_get(desc, ap), name)
        if not hit:
            continue
        i, at = hit
        for cm in STEPS_CM:
            for axis, sign, word in ((0, 1, "x 加"), (0, -1, "x 減"), (1, 1, "z 加"), (1, -1, "z 減")):
                to = [round(v, 3) for v in at]
                to[axis] = round(at[axis] + sign * cm / 100, 3)
                yield {"text": "把「%s」挪 %d 公分（%s 改成 [%s, %s]，%s %d 公分）"
                               % (name, cm, _label(ap + [i, "at"]), _n(to[0]), _n(to[1]), word, cm),
                       "set": [{"path": ap + [i, "at"], "value": to}]}


def _n(v):
    return ("%.3f" % v).rstrip("0").rstrip(".")


def suggest(desc, issues, keys_of, limit=40):
    """issues：clearance.check 的 issues（有 kind／a_name／b_name／text）。keys_of(描述檔) → 那一版所有提醒的鍵集合（編不過回 None）。
    多鏡頭（E10b）的 issue 另帶 cam_path、actors_path 與 me（它在 keys_of 裡的鍵）。
    → 修法清單（每條遮擋或安全框提醒至多一筆，找不到就不列）。limit：整次最多重驗幾次。"""
    base = keys_of(desc)
    if base is None:
        return []
    out, tried = [], 0
    for it in issues:
        if it["kind"] not in KINDS:
            continue
        me = tuple(it.get("me") or (it["kind"], it["a_name"], it["b_name"]))
        for c in _candidates(desc, it):
            if tried >= limit:
                return out
            tried += 1
            got = keys_of(apply(desc, c))
            if got is not None and me not in got and got <= base:
                out.append(dict(c, **{"for": it["text"]}))
                break
    return out


# ── 編輯器版（F1；開關 STUDIO_PREVIS_FIX_UI，預設 off）：＝previs/core.js fixCandidates／applyFix／fixSuggest，逐條相同 ──
# 編輯器手上的是場景（objs＋已經算好路徑的 cam），不是描述檔：運鏡的速度、角度、景別從分鏡表來（plan），
# 改了要重算攝影機路徑（regen 由呼叫端給：伺服器用 camera_path.apply，編輯器用它自己的 genPath）；
# 挪人＝起點與每個關鍵幀一起平移。text 是畫面上給人看的那一句，不帶欄位名稱。
UI_FLAG = "STUDIO_PREVIS_FIX_UI"
MOVABLE = ("char", "prop")


def ui_on(env=None):
    return str((env if env is not None else os.environ).get(UI_FLAG, "off")).strip().lower() in ("on", "1", "true")


def scene_candidates(scene, it, plan):
    plan = plan if isinstance(plan, dict) else {}
    rig = "rig" in plan
    move = plan.get("move") or "static"
    if not rig and move != "static" and plan.get("speed") != "slow":
        yield {"kind": "cam", "text": "運鏡放慢", "plan": {"speed": "slow"}}
    if not rig and it["kind"] == "occluded" and (plan.get("angle") or "eye") == "eye":
        yield {"kind": "cam", "text": "改成高角度，從上面越過前面的人", "plan": {"angle": "high"}}
    size = plan.get("size") or "ms"
    if size in SIZES[:-1]:
        wider = SIZES[SIZES.index(size) + 1]
        yield {"kind": "cam", "text": "景別放寬成" + SIZE_NAMES[wider], "plan": {"size": wider}}
    by_id = {o.get("id"): o for o in scene.get("objs") or []}
    who = [(it["a"], it["a_name"])] + ([(it["b"], it["b_name"])] if it["kind"] == "occluded" else [])
    for oid, name in who:
        o = by_id.get(oid)
        if not o or o.get("kind") not in MOVABLE or o.get("sit_on"):
            continue
        for cm in STEPS_CM:
            for d in ([cm / 100, 0], [-cm / 100, 0], [0, cm / 100], [0, -cm / 100]):
                yield {"kind": "move", "id": oid, "d": d, "text": "把「%s」挪開 %d 公分" % (name, cm)}


def apply_scene(scene, fix, regen, plan):
    """回套好修法的新場景（不改原本的）。運鏡類交給 regen(場景, 新的 plan)。"""
    s = copy.deepcopy(scene)
    if fix["kind"] == "cam":
        return regen(s, dict(plan or {}, **fix["plan"]))
    dx, dz = fix["d"]
    for o in s.get("objs") or []:
        if o.get("id") == fix["id"]:
            for q in [o["base"]] + [k for k in o.get("keys") or [] if "p" in k]:
                q["p"] = [q["p"][0] + dx, q["p"][1], q["p"][2] + dz]
    return s


def _ikey(i):
    return (i["kind"], i["a"], i["b"])


def suggest_scene(scene, issues, check, regen, plan, limit=40):
    """check(場景) → 提醒清單（clearance 的 issues）。→ 每條遮擋或安全框提醒至多一筆修法（找不到就不列）。"""
    base = {_ikey(i) for i in check(scene)}
    out, tried = [], 0
    for it in issues:
        if it["kind"] not in KINDS:
            continue
        for c in scene_candidates(scene, it, plan):
            if tried >= limit:
                return out
            tried += 1
            got = {_ikey(i) for i in check(apply_scene(scene, c, regen, plan))}
            if _ikey(it) not in got and got <= base:
                out.append(dict(c, **{"for": it["text"]}))
                break
    return out
