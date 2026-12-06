import math
import os

from . import clearance, pose as posing, shots

FLAG = "STUDIO_PREVIS_HOLD"
HANDS = ("r", "l")
RATE = 6
MAX_KEYS = 200

def enabled(env=None):
    env = os.environ if env is None else env
    return str(env.get(FLAG, "off")).strip().lower() == "on"

def _r(v):
    return [round(x, 5) + 0.0 for x in v]

def hand_local(c, hand, t=0.0):
    ps = posing.parts_at(c, t)
    f = next(q for q in ps if q["name"] == ("l" if hand == "l" else "r") + "_farm")
    a = math.radians(f["rot"][0])
    h = f["size"][1] / 2
    return [f["at"][0], f["at"][1] - h * math.cos(a), f["at"][2] - h * math.sin(a)]

def _world(s, v):
    R = clearance._rot(s["r"])
    return [sum(R[i][j] * (v[j] * s["s"][j]) for j in range(3)) + s["p"][i] for i in range(3)]

def bake(scene):
    by = {o["id"]: o for o in scene.get("objs") or []}
    dur = float(scene.get("dur") or 5)
    for o in scene.get("objs") or []:
        h = o.get("hold")
        c = by.get(h.get("id")) if isinstance(h, dict) else None
        if not c or c["kind"] != "char" or o["kind"] != "prop":
            continue
        half = o["size"][1] * o["base"]["s"][1] / 2
        sc = list(o["base"]["s"])

        def at(t):
            s = shots.sample(c, t)
            w = _world(s, hand_local(c, h.get("hand"), t))
            return _r([w[0], w[1] - half, w[2]]), [0.0, round(s["r"][1], 4) + 0.0, 0.0]
        p, r = at(0)
        o["base"] = {"p": p, "r": r, "s": sc}
        o["keys"] = []
        if c.get("keys") or c.get("pose_keys"):
            end = min(dur, max(float(k["t"]) for k in (c.get("keys") or []) + (c.get("pose_keys") or [])))
            n = max(1, min(MAX_KEYS - 1, int(math.floor(end * RATE + 0.5))))
            for i in range(n + 1):
                t = round(end * i / n, 3) + 0.0
                p, r = at(t)
                o["keys"].append({"t": t, "p": p, "r": r, "s": list(sc), "e": "lin"})
    return scene
