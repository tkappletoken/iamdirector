import math
import os
import re

FLAG = "STUDIO_PREVIS_RELATE"
SIDES = ("left", "right", "front", "back")
GAP_DEFAULT = 0.2
GAP_MAX = 5.0

class RelateError(ValueError):
    pass

def enabled(env=None):
    return str((env if env is not None else os.environ).get(FLAG, "off")).strip().lower() in ("on", "1", "true")

def axis(face, side):
    a = math.radians(face)
    front = (math.sin(a), math.cos(a))
    right = (-math.cos(a), math.sin(a))
    return {"front": front, "back": (-front[0], -front[1]), "right": right, "left": (-right[0], -right[1])}[side]

def extent(size, face, u):
    a = math.radians(face)
    X, Z = (math.cos(a), -math.sin(a)), (math.sin(a), math.cos(a))
    return size[0] / 2 * abs(u[0] * X[0] + u[1] * X[1]) + size[2] / 2 * abs(u[0] * Z[0] + u[1] * Z[1])

def face_toward(frm, to):
    dx, dz = to[0] - frm[0], to[2] - frm[2]
    if math.hypot(dx, dz) < 0.01:
        return None
    return round(math.degrees(math.atan2(dx, dz)), 3) + 0.0

def check(a, w):
    if "face_to" not in a and "beside" not in a:
        return False
    if "on" in a:
        raise RelateError("%s 坐、躺在東西上時位置和方向照那件東西，不能再寫 face_to／beside" % w)
    if "face_to" in a:
        if "face" in a:
            raise RelateError("%s 的 face 和 face_to 只能擇一" % w)
        if not isinstance(a["face_to"], str) or not a["face_to"].strip():
            raise RelateError("%s.face_to 要是角色或道具的名稱" % w)
    if "beside" in a:
        b = a["beside"]
        if "at" in a:
            raise RelateError("%s 的 at 和 beside 只能擇一" % w)
        if not isinstance(b, dict):
            raise RelateError("%s.beside 要是物件 {ref, side, gap}" % w)
        extra = set(b) - {"ref", "side", "gap"}
        if extra:
            raise RelateError("%s.beside 不認得的欄位 %s" % (w, "、".join(sorted(extra))))
        if not isinstance(b.get("ref"), str) or not b["ref"].strip():
            raise RelateError("%s.beside.ref 要是角色或道具的名稱" % w)
        if b.get("side", "right") not in SIDES:
            raise RelateError("%s.beside.side 只能是 %s" % (w, "／".join(SIDES)))
        g = b.get("gap", GAP_DEFAULT)
        if isinstance(g, bool) or not isinstance(g, (int, float)) or not 0 <= g <= GAP_MAX:
            raise RelateError("%s.beside.gap 要是 0–%g 的公尺數" % (w, GAP_MAX))
    return True

def _find(v, me, objs, refs, w):
    chars = [c for c in objs if c["kind"] == "char"]
    m = re.fullmatch(r"actors\[(\d+)\]", v)
    if m:
        tg = chars[int(m.group(1))] if int(m.group(1)) < len(chars) else None
    else:
        tg = next((c for c in chars if c["name"] == v), None) or refs.get(v)
    if tg is None:
        raise RelateError("%s 找不到「%s」：只能是 actors[i]、角色名稱、props[i]、set[i] 或道具名稱" % (w, v))
    if tg is me:
        raise RelateError("%s 不能對著自己" % w)
    return tg

def _set_face(o, f):
    o["base"]["r"][1] = f

def _place(o, a, ref):
    b = a["beside"]
    P, phi = ref["base"]["p"], ref["base"]["r"][1]
    u = axis(phi, b.get("side", "right"))
    d = extent(ref["size"], phi, u) + extent(o["size"], o["base"]["r"][1], u) + b.get("gap", GAP_DEFAULT)
    o["base"]["p"][0] = round(P[0] + u[0] * d, 4) + 0.0
    o["base"]["p"][2] = round(P[2] + u[1] * d, 4) + 0.0

def _turn(o, tgt, w):
    from .shots import sample
    f = face_toward(o["base"]["p"], sample(tgt, 0)["p"])
    if f is None:
        raise RelateError("%s 跟 face_to 的目標站在同一點" % w)
    _set_face(o, f)

def apply(items, objs, refs):
    from .shots import sample
    order = {id(c): i for i, c in enumerate(c for c in objs if c["kind"] == "char")}
    plan = []
    for o, a, w, free in items:
        tgt = _find(a["face_to"], o, objs, refs, w + ".face_to") if "face_to" in a else None
        ref = None
        if "beside" in a:
            ref = _find(a["beside"]["ref"], o, objs, refs, w + ".beside.ref")
            if ref["kind"] == "char" and order[id(ref)] > order[id(o)]:
                raise RelateError("%s.beside.ref「%s」要是寫在前面的角色（或道具）" % (w, a["beside"]["ref"]))
            if "face" not in a and tgt is None:
                _set_face(o, ref["base"]["r"][1])
            _place(o, a, ref)
        plan.append((o, a, w, free, tgt, ref))
    for o, a, w, free, tgt, ref in plan:
        if tgt is not None:
            _turn(o, tgt, w)
    for o, a, w, free, tgt, ref in plan:
        if tgt is not None and ref is not None:
            for _ in range(2):
                _place(o, a, ref)
                _turn(o, tgt, w)
    for o, a, w, free, tgt, ref in plan:
        if tgt is None:
            continue
        for j in free:
            k = o["keys"][j]
            f = face_toward(k["p"], sample(tgt, k["t"])["p"])
            if f is not None:
                k["r"] = [k["r"][0], f, k["r"][2]]
