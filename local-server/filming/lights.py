import math
import os

FLAG = "STUDIO_PREVIS_LIGHTS"
PRESETS = {
    "day": ([("key", -35, 55, "#fff4e0", 3.0)], ("#bcd0ee", 0.6)),
    "window": ([("key", -80, 20, "#fff1d6", 2.6)], ("#7f8796", 0.22)),
    "night": ([("key", 30, 40, "#9fb4ff", 0.6)], ("#1c2438", 0.08)),
    "three_point": ([("key", -45, 35, "#ffffff", 2.6), ("fill", 50, 15, "#ffffff", 0.8), ("back", 180, 45, "#ffffff", 1.8)],
                    ("#9aa0aa", 0.15)),
    "silhouette": ([("back", 180, 12, "#ffe6c2", 4.0)], ("#2a2a30", 0.03)),
}
NAMES = tuple(PRESETS)

class LightsError(ValueError):
    pass

def enabled(env=None):
    env = os.environ if env is None else env
    return str(env.get(FLAG, "off")).strip().lower() == "on"

def _r(v):
    return math.floor(v * 1e6 + 0.5) / 1e6 + 0.0

def normalize(spec, where="lights"):
    if not isinstance(spec, dict):
        raise LightsError("%s 要是物件" % where)
    extra = set(spec) - {"preset", "az", "intensity"}
    if extra:
        raise LightsError("%s 不認得的欄位 %s" % (where, "、".join(sorted(extra))))
    if spec.get("preset") not in PRESETS:
        raise LightsError("%s.preset 只能是 %s" % (where, "／".join(NAMES)))
    out = {"preset": spec["preset"]}
    for k, lo, hi in (("az", -360, 360), ("intensity", 0, 3)):
        if k in spec:
            v = spec[k]
            if isinstance(v, bool) or not isinstance(v, (int, float)) or not lo <= v <= hi:
                raise LightsError("%s.%s 要是 %s–%s 的數字" % (where, k, lo, hi))
            out[k] = float(v)
    return out

def resolve(spec):
    lights, (amb_c, amb_e) = PRESETS[spec["preset"]]
    rot = spec.get("az", 0.0)
    k = spec.get("intensity", 1.0)
    out = []
    for name, az, el, col, e in lights:
        a, b = math.radians(az + rot), math.radians(el)
        out.append({"name": name, "dir": [_r(math.sin(a) * math.cos(b)), _r(math.sin(b)), _r(math.cos(a) * math.cos(b))],
                    "color": col, "energy": _r(e * k)})
    return {"lights": out, "ambient": {"color": amb_c, "energy": _r(amb_e * k)}}
