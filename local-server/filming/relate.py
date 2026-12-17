"""相對站位（plan 3d-forma-blender_03503c D4；開關 STUDIO_PREVIS_RELATE）：face_to（面向誰）與 beside（站在誰旁邊）。

對坐、並肩、站在桌邊，以前要 Agent 自己算面向角度與座標，算錯一點兩個人就看歪、或擠在一起。
這裡讓角色直接寫關係（做法參考 forma 的 align／on 相對擺放與 Blender 的 Track To 約束，程式是自己寫的）：

    "face_to": "Ann"                                    面向 Ann（或道具名稱、actors[i]、props[i]、set[i]）
    "beside": {"ref": "桌", "side": "front", "gap": 0.2} 站在桌子的前面，兩個外框之間留 0.2 公尺

side 是對 ref 自己的方向說的（ref 面向 face 那一邊是 front；right 是 ref 的右手邊）。
gap 是兩個外框（size 的寬×深，照各自的面向轉）沿著那個方向之間的距離，預設 0.2 公尺。
beside 沒寫 face／face_to 時跟 ref 面向同一邊。face_to 也會套到走位點：沒寫 face 的點照那個時刻目標的位置轉過去。
角度慣例：face θ 時身體正面朝 (sinθ, cosθ)（xz），右手邊是 (−cosθ, sinθ)。只用標準庫。
"""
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
    """ref 面向 face 度時，side 那一邊的單位向量 (x, z)。"""
    a = math.radians(face)
    front = (math.sin(a), math.cos(a))
    right = (-math.cos(a), math.sin(a))
    return {"front": front, "back": (-front[0], -front[1]), "right": right, "left": (-right[0], -right[1])}[side]


def extent(size, face, u):
    """寬×深的外框（面向 face 度）沿單位向量 u 的半長。"""
    a = math.radians(face)
    X, Z = (math.cos(a), -math.sin(a)), (math.sin(a), math.cos(a))     # 自己的 +x、+z 在世界裡的方向
    return size[0] / 2 * abs(u[0] * X[0] + u[1] * X[1]) + size[2] / 2 * abs(u[0] * Z[0] + u[1] * Z[1])


def face_toward(frm, to):
    dx, dz = to[0] - frm[0], to[2] - frm[2]
    if math.hypot(dx, dz) < 0.01:
        return None
    return round(math.degrees(math.atan2(dx, dz)), 3) + 0.0


def check(a, w):
    """角色描述裡的 face_to／beside 先驗形狀（找目標要等全部建好）。回要不要處理。"""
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
    o["base"]["r"][1] = f                     # keys[0] 跟 base 共用同一個串列：一起改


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
    """items：[(角色物件, 描述, 位置字串, 沒寫 face 的走位點 index)]。
    先照角色順序擺 beside（ref 要是道具或寫在前面的角色），再全部轉 face_to；兩個都有的照新的面向再擺一次、再轉一次
    （外框沿著那個方向的半長跟面向有關）。最後把 face_to 套到沒寫 face 的走位點。"""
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
            for _ in range(2):              # 第一輪擺完就在 ref 的那條方向上，第二輪的面向與半長就是最後的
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
