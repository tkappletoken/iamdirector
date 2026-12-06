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
    cur = desc
    for k in path[:-1]:
        if isinstance(cur, dict) and k not in cur:
            cur[k] = {}
        cur = cur[k]
    cur[path[-1]] = value

def apply(desc, fix):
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
