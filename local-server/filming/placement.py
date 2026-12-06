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
    return 0.0 if t["kind"] == "floor" else t["base"]["p"][1] + t["size"][1]

def _r3(v):
    return round(v, 3) + 0.0

def apply(o, p, refs, w):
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
        n = (math.sin(th), math.cos(th))
        tg = (math.cos(th), -math.sin(th))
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
            c["base"]["r"][1] = _r3(math.degrees(a) % 360 - 180)
            out.append(c)
    return out

def _copy(o, k):
    c = copy.deepcopy(o)
    c["id"] = "%s_%d" % (o["id"], k)
    if o["name"]:
        c["name"] = ("%s %d" % (o["name"], k + 1))[:40]
    return c
