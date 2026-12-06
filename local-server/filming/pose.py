import math
import os

FLAG = "STUDIO_PREVIS_POSE"
POSES = ("stand", "walk", "run", "sit", "point", "lie")
GAP = 0.01
SEG = {
    "pelvis": (0.22, 0.10, 0.13), "chest": (0.27, 0.26, 0.15), "head": (0.14, 0.14, 0.14),
    "uarm": (0.055, 0.17, 0.055), "farm": (0.05, 0.16, 0.05),
    "thigh": (0.085, 0.23, 0.09), "shin": (0.07, 0.25, 0.075),
}
LEG_X, ARM_X = 0.055, 0.165
ANGLES = {
    "stand": {},
    "walk": {"l_thigh": 25, "l_shin": -5, "r_thigh": -20, "r_shin": -25, "l_uarm": -20, "l_farm": 10, "r_uarm": 20, "r_farm": 15},
    "run": {"l_thigh": 50, "l_shin": -70, "r_thigh": -25, "r_shin": -45, "l_uarm": -40, "l_farm": 80, "r_uarm": 45,
            "r_farm": 80, "torso": 10},
    "sit": {"l_thigh": 90, "l_shin": -90, "r_thigh": 90, "r_shin": -90, "l_uarm": 15, "l_farm": 55, "r_uarm": 15, "r_farm": 55},
    "point": {"r_uarm": 90},
    "lie": {"root": -90},
}

def enabled(env=None):
    env = os.environ if env is None else env
    return str(env.get(FLAG, "off")).strip().lower() == "on"

def _rx(deg):
    a = math.radians(-deg)
    c, s = math.cos(a), math.sin(a)
    return [[1, 0, 0], [0, c, -s], [0, s, c]]

def _mul(A, B):
    return [[sum(A[i][k] * B[k][j] for k in range(3)) for j in range(3)] for i in range(3)]

def _app(R, v):
    return [sum(R[i][k] * v[k] for k in range(3)) for i in range(3)]

def _euler(R):
    return [round(math.degrees(math.atan2(-R[1][2], R[2][2])), 4) + 0.0, 0.0, 0.0]

def _r(v):
    return [round(x, 5) + 0.0 for x in v]

def default_hip(height):
    return SEG["shin"][1] * max(0.3, float(height or 1.72))

HOVER = 0.15

def rest_arms(H, hip_y, rest):
    ul = SEG["uarm"][1] * H
    sh_y = hip_y + GAP * H + SEG["pelvis"][1] * H + SEG["chest"][1] * H - 0.02 * H
    c = (sh_y - (rest + SEG["farm"][2] * H / 2 + 0.005)) / ul
    if 1 < c and (c - 1) * ul <= HOVER:
        return 0.0, 90.0
    if not 0 <= c <= 1:
        return None
    a = math.acos(c) * (180.0 / math.pi)
    return a, 90 - a

def parts(height, pose="stand", hip=None, rest=None):
    H = max(0.3, float(height or 1.72))
    A = ANGLES[pose]
    leg = SEG["thigh"][1] + SEG["shin"][1]
    if pose == "sit":
        hip_y = default_hip(H) if hip is None else float(hip)
    else:
        hip_y = leg * H
    if pose == "sit" and rest is not None:
        arms = rest_arms(H, hip_y, float(rest))
        if arms:
            A = dict(A, l_uarm=arms[0], r_uarm=arms[0], l_farm=arms[1], r_farm=arms[1])
    root = _rx(A.get("root", 0))
    base = [0.0, SEG["chest"][2] / 2 * H if pose == "lie" else 0.0, 0.0]

    def at_root(v):
        w = _app(root, v)
        return [w[0] + base[0], w[1] + base[1], w[2] + base[2]]
    out = []

    def seg(name, kind, top, R):
        w, h, d = (c * H for c in SEG[kind])
        c = [top[i] + _app(R, [0, -h / 2, 0])[i] for i in range(3)]
        Rw = _mul(root, R)
        out.append({"name": name, "shape": "box", "size": _r([w, h, d]), "at": _r(at_root(c)), "rot": _euler(Rw)})
        return [top[i] + _app(R, [0, -h, 0])[i] for i in range(3)]

    hip0 = [0.0, hip_y if pose != "lie" else leg * H, 0.0]
    Rt = _rx(-A.get("torso", 0))
    pel_h, ch_h = SEG["pelvis"][1] * H, SEG["chest"][1] * H
    g = GAP * H
    up = lambda d: _app(Rt, [0, d, 0])
    pel_c = [hip0[i] + up(g + pel_h / 2)[i] for i in range(3)]
    ch_c = [hip0[i] + up(g + pel_h + ch_h / 2)[i] for i in range(3)]
    hd_c = [hip0[i] + up(g + pel_h + ch_h + g + SEG["head"][1] * H / 2)[i] for i in range(3)]
    for name, c in (("pelvis", pel_c), ("chest", ch_c), ("head", hd_c)):
        out.append({"name": name, "shape": "box", "size": _r([v * H for v in SEG[name]]), "at": _r(at_root(c)),
                    "rot": _euler(_mul(root, Rt))})
    shoulder_y = g + pel_h + ch_h - 0.02 * H
    for side, sx in (("l", 1), ("r", -1)):
        hip = [hip0[0] + sx * LEG_X * H, hip0[1], hip0[2]]
        R1 = _rx(A.get(side + "_thigh", 0))
        knee = seg(side + "_thigh", "thigh", hip, R1)
        seg(side + "_shin", "shin", knee, _mul(R1, _rx(A.get(side + "_shin", 0))))
        sh = [hip0[i] + _app(Rt, [sx * ARM_X * H, shoulder_y, 0])[i] for i in range(3)]
        R2 = _mul(Rt, _rx(A.get(side + "_uarm", 0)))
        elbow = seg(side + "_uarm", "uarm", sh, R2)
        seg(side + "_farm", "farm", elbow, _mul(R2, _rx(A.get(side + "_farm", 0))))
    lo, hi = _bounds(out)
    dy = -lo[1] if pose != "sit" else 0.0
    dz = -(lo[2] + hi[2]) / 2 if pose == "lie" else 0.0
    for q in out:
        q["at"] = _r([q["at"][0], q["at"][1] + dy, q["at"][2] + dz])
    return out

def _bounds(ps):
    lo, hi = [math.inf] * 3, [-math.inf] * 3
    for q in ps:
        R = _rx(-q["rot"][0])
        hw, hh, hd = (c / 2 for c in q["size"])
        for dx in (-hw, hw):
            for dy in (-hh, hh):
                for dz in (-hd, hd):
                    v = _app(R, [dx, dy, dz])
                    w = [v[i] + q["at"][i] for i in range(3)]
                    lo = [min(a, b) for a, b in zip(lo, w)]
                    hi = [max(a, b) for a, b in zip(hi, w)]
    return lo, hi

def anchor(ps, name):
    return next(p["at"] for p in ps if p["name"] == name)
