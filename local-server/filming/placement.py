"""場景擺放輔助（plan 3d-forma-blender_03503c A7；開關 STUDIO_PREVIS_PLACE，預設 off）。

Agent 跟使用者講的是「杯子放在桌上」「沙發靠牆」「六張椅子圍成一圈」，不是座標。
這裡把這幾句換成座標（Blender 的 snap／align／array 那一類），結果交給 A1 的碰撞檢查也是零穿模。

scene.py 描述檔的 props 多四個欄位（開關打開才收；關著時是不認得的欄位，跟以前一樣擋）：

    on       "props[0]"／"set[1]"／道具或佈景的名稱：底部放在它的頂面；沒給 at 就放在它正中央
    against  同上，或 {"ref": …, "along_cm": 沿著它左右移, "gap_cm": 留縫}：背面貼著它的正面（+z 那面），面向跟它一樣
    repeat   {"n": 2–12, "step_cm": [dx, dz]}：照間距排成一列（第一個就是自己）
    circle   {"n": 3–12, "radius_cm": r, "center": [x, z]（公尺，可省＝自己的 at）}：圍成一圈、每個都面向中心

只能參照描述檔裡**前面**已經出現的東西（佈景都在道具前面），所以不會繞圈。佈景（set）開關打開時可以帶 name。
只用標準庫。
"""
import copy
import math
import os

FLAG = "STUDIO_PREVIS_PLACE"
KEYS = {"on", "against", "repeat", "circle"}
MAX_N = 12


class PlaceError(ValueError):
    pass


def enabled(env=None):
    env = os.environ if env is None else env
    return str(env.get(FLAG, "off")).strip().lower() == "on"


def _num(v, where, lo, hi):
    if isinstance(v, bool) or not isinstance(v, (int, float)) or not lo <= v <= hi:
        raise PlaceError("%s 要是 %s–%s 的數字" % (where, lo, hi))
    return float(v)


def _ref(name, refs, where):
    if not isinstance(name, str) or name not in refs:
        raise PlaceError("%s 找不到「%s」：只能指前面出現過的 set[i]、props[i] 或名稱" % (where, name))
    t = refs[name]
    if t["kind"] == "char":
        raise PlaceError("%s 不能放在角色身上" % where)
    return t


def top(t):
    """物件頂面的高度（公尺）：地板是 0，其他是底部＋高。"""
    return 0.0 if t["kind"] == "floor" else t["base"]["p"][1] + t["size"][1]


def _r3(v):
    return round(v, 3) + 0.0


def apply(o, p, refs, w):
    """o＝scene.py 剛建好的道具物件（會直接改它），p＝描述項。回 [o, 複製出來的…]。"""
    b = o["base"]
    if "on" in p and "against" in p:
        raise PlaceError("%s 的 on 跟 against 只能選一個" % w)
    if "on" in p:
        t = _ref(p["on"], refs, w + ".on")
        b["p"][1] = _r3(top(t))
        if "at" not in p:
            b["p"][0], b["p"][2] = t["base"]["p"][0], t["base"]["p"][2]
    if "against" in p:
        a = p["against"]
        if isinstance(a, dict):
            extra = set(a) - {"ref", "along_cm", "gap_cm"}
            if extra:
                raise PlaceError("%s.against 不認得的欄位 %s" % (w, "、".join(sorted(extra))))
            name, along = a.get("ref"), _num(a.get("along_cm", 0), w + ".against.along_cm", -3000, 3000) / 100
            gap = _num(a.get("gap_cm", 0), w + ".against.gap_cm", 0, 500) / 100
        else:
            name, along, gap = a, 0.0, 0.0
        t = _ref(name, refs, w + ".against")
        th = math.radians(t["base"]["r"][1])
        n = (math.sin(th), math.cos(th))                       # 它的正面朝向（+z 轉 face 度）
        tg = (math.cos(th), -math.sin(th))                     # 沿著它的左右（+x 轉 face 度）
        d = t["size"][2] / 2 + o["size"][2] / 2 + gap
        b["p"][0] = _r3(t["base"]["p"][0] + n[0] * d + tg[0] * along)
        b["p"][2] = _r3(t["base"]["p"][2] + n[1] * d + tg[1] * along)
        b["p"][1] = _r3(t["base"]["p"][1] if t["kind"] != "floor" else 0.0)
        b["r"][1] = t["base"]["r"][1]
    out = [o]
    if "repeat" in p and "circle" in p:
        raise PlaceError("%s 的 repeat 跟 circle 只能選一個" % w)
    if "repeat" in p:
        r = p["repeat"]
        if not isinstance(r, dict) or set(r) - {"n", "step_cm"}:
            raise PlaceError("%s.repeat 要是 {n, step_cm}" % w)
        n = int(_num(r.get("n"), w + ".repeat.n", 2, MAX_N))
        st = r.get("step_cm")
        if not isinstance(st, (list, tuple)) or len(st) != 2:
            raise PlaceError("%s.repeat.step_cm 要是 [dx, dz]（公分）" % w)
        dx, dz = (_num(v, w + ".repeat.step_cm", -3000, 3000) / 100 for v in st)
        for k in range(1, n):
            c = _copy(o, k)
            c["base"]["p"][0] = _r3(b["p"][0] + dx * k)
            c["base"]["p"][2] = _r3(b["p"][2] + dz * k)
            out.append(c)
    if "circle" in p:
        r = p["circle"]
        if not isinstance(r, dict) or set(r) - {"n", "radius_cm", "center"}:
            raise PlaceError("%s.circle 要是 {n, radius_cm, center}" % w)
        n = int(_num(r.get("n"), w + ".circle.n", 3, MAX_N))
        rad = _num(r.get("radius_cm"), w + ".circle.radius_cm", 10, 3000) / 100
        ctr = r.get("center", [b["p"][0], b["p"][2]])
        if not isinstance(ctr, (list, tuple)) or len(ctr) != 2:
            raise PlaceError("%s.circle.center 要是 [x, z]（公尺）" % w)
        cx, cz = (_num(v, w + ".circle.center", -50, 50) for v in ctr)
        out = []
        for k in range(n):
            c = o if k == 0 else _copy(o, k)
            a = 2 * math.pi * k / n
            c["base"]["p"][0] = _r3(cx + rad * math.sin(a))
            c["base"]["p"][2] = _r3(cz + rad * math.cos(a))
            c["base"]["r"][1] = _r3(math.degrees(a) % 360 - 180)      # 面向中心＝a＋180°，換到 −180..180
            out.append(c)
    return out


def _copy(o, k):
    c = copy.deepcopy(o)
    c["id"] = "%s_%d" % (o["id"], k)
    if o["name"]:
        c["name"] = ("%s %d" % (o["name"], k + 1))[:40]
    return c
