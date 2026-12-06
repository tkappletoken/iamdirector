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

KEYS_FLAG = "STUDIO_PREVIS_POSE_KEYS"
TRANS = 0.5

def keys_on(env=None):
    env = os.environ if env is None else env
    return str(env.get(KEYS_FLAG, "off")).strip().lower() == "on"

def parts_at(o, t=0.0, objs=None):
    ps = _parts_at(o, t)
    return _look(o, t, ps, objs) if o.get("look") and objs else ps

def _parts_at(o, t=0.0):
    ks = o.get("pose_keys")
    if not ks:
        return _key_parts(o, {"pose": o.get("pose") or "stand", "hip": o.get("hip"), "rest": o.get("rest")})
    i = 0
    while i < len(ks) - 1 and ks[i + 1]["t"] <= t:
        i += 1
    lk = _locked(o, ks, i, t)
    if lk is not None:
        return lk
    if i >= len(ks) - 1:
        return _key_parts(o, ks[-1])
    tb = ks[i + 1]["t"]
    ta = max(ks[i]["t"], tb - TRANS)
    if t <= ta:
        return _key_parts(o, ks[i])
    u = (t - ta) / (tb - ta)
    u = u * u * (3 - 2 * u)
    H = max(0.3, float(o["size"][1] or 1.72))
    key = ("blend", H, _kk(ks[i]), _kk(ks[i + 1]), u)
    if key not in _CACHE:
        (Aa, ha, ba, oa), (Ab, hb, bb, ob) = _key_plan(H, ks[i]), _key_plan(H, ks[i + 1])
        lerp = lambda a, b: a + (b - a) * u
        A = {j: lerp(Aa.get(j, 0), Ab.get(j, 0)) for j in sorted(set(Aa) | set(Ab))}
        _put(key, _place(_raw(H, A, lerp(ha, hb), lerp(ba, bb)), lerp(oa[0], ob[0]), lerp(oa[1], ob[1])))
    return [dict(q) for q in _CACHE[key]]

LOOK_FLAG = "STUDIO_PREVIS_LOOK_AT"
LOOK_YAW, LOOK_PITCH = 70.0, 40.0

def look_on(env=None):
    env = os.environ if env is None else env
    return str(env.get(LOOK_FLAG, "off")).strip().lower() == "on"

def look_point(tg, t):
    p, R, sc = _root(tg, t)
    if tg.get("kind") == "char" and tg.get("pose"):
        a = anchor(_parts_at(tg, t), "head")
    else:
        a = [0.0, tg["size"][1] * (0.93 if tg.get("kind") == "char" else 0.5), 0.0]
    a = [a[i] * sc[i] for i in range(3)]
    return [p[i] + sum(R[i][j] * a[j] for j in range(3)) for i in range(3)]

def _eul3(R):
    ry = math.asin(max(-1.0, min(1.0, R[0][2])))
    if abs(R[0][2]) < 0.9999999:
        rx, rz = math.atan2(-R[1][2], R[2][2]), math.atan2(-R[0][1], R[0][0])
    else:
        rx, rz = math.atan2(R[2][1], R[1][1]), 0.0
    return [round(math.degrees(v), 4) + 0.0 for v in (rx, ry, rz)]

def _look(o, t, ps, objs):
    tg = next((x for x in objs if x.get("id") == o["look"] and x is not o), None)
    hd = next((q for q in ps if q["name"] == "head"), None)
    if tg is None or hd is None:
        return ps
    Rh = _euler_m(hd["rot"])
    if Rh[1][1] < 0.5:
        return ps
    T = look_point(tg, t)
    p, R, sc = _root(o, t)
    d = [T[i] - p[i] for i in range(3)]
    loc = [sum(R[r][c] * d[r] for r in range(3)) / (sc[c] or 1) for c in range(3)]
    h = hd["size"][1]
    neck = [hd["at"][i] - Rh[i][1] * h / 2 for i in range(3)]
    v = [loc[i] - hd["at"][i] for i in range(3)]
    yaw = max(-LOOK_YAW, min(LOOK_YAW, math.degrees(math.atan2(v[0], v[2]))))
    pitch = max(-LOOK_PITCH, min(LOOK_PITCH, math.degrees(math.atan2(v[1], math.hypot(v[0], v[2])))))
    p0 = math.degrees(math.asin(max(-1.0, min(1.0, Rh[1][2]))))
    L = _mul(_euler_m([0.0, yaw, 0.0]), _euler_m([-(pitch - p0), 0.0, 0.0]))
    rel = _app(L, [hd["at"][i] - neck[i] for i in range(3)])
    out = [dict(q) for q in ps]
    for q in out:
        if q["name"] == "head":
            q["at"] = _r([neck[i] + rel[i] for i in range(3)])
            q["rot"] = _eul3(_mul(L, Rh))
    return out

LOCK_FLAG = "STUDIO_PREVIS_FOOT_LOCK"

def lock_on(env=None):
    env = os.environ if env is None else env
    return str(env.get(LOCK_FLAG, "off")).strip().lower() == "on"

SETTLE_FLAG = "STUDIO_PREVIS_WALK_SIT"
MOVING = ("walk", "run")

def settle_on(env=None):
    env = os.environ if env is None else env
    return str(env.get(SETTLE_FLAG, "off")).strip().lower() == "on"

PLANT = ("stand", "point")

def _ss(u):
    return u * u * (3 - 2 * u)

def _ta(ks, j):
    return max(ks[j - 1]["t"], ks[j]["t"] - TRANS)

def _state(o, ks, i, t, H):
    if i < len(ks) - 1:
        tb = ks[i + 1]["t"]
        ta = _ta(ks, i + 1)
        if t > ta:
            (Aa, ha, ba, oa), (Ab, hb, bb, ob) = _key_plan(H, ks[i]), _key_plan(H, ks[i + 1])
            u = _ss((t - ta) / (tb - ta))
            lerp = lambda a, b: a + (b - a) * u
            A = {j: lerp(Aa.get(j, 0), Ab.get(j, 0)) for j in sorted(set(Aa) | set(Ab))}
            return A, lerp(ha, hb), lerp(ba, bb), lerp(oa[0], ob[0]), lerp(oa[1], ob[1])
    A, h, b, off = _key_plan(H, ks[i])
    return A, h, b, off[0], off[1]

def _euler_m(r):
    a, b, c = (math.radians(v) for v in r)
    ca, sa, cb, sb, cc, sc = math.cos(a), math.sin(a), math.cos(b), math.sin(b), math.cos(c), math.sin(c)
    return [[cb * cc, -cb * sc, sb],
            [ca * sc + sa * sb * cc, ca * cc - sa * sb * sc, -sa * cb],
            [sa * sc - ca * sb * cc, sa * cc + ca * sb * sc, ca * cb]]

def _root(o, t):
    from . import shots
    s = shots.sample(o, t)
    return s["p"], _euler_m(s["r"]), s["s"]

def _feet_world(o, k, t):
    p, R, sc = _root(o, t)
    out = {}
    for q in _key_parts(o, k):
        if q["name"].endswith("_shin"):
            d = _app(_rx(-q["rot"][0]), [0, -q["size"][1] / 2, 0])
            loc = [(q["at"][n] + d[n]) * sc[n] for n in range(3)]
            w = _app(R, loc)
            out[q["name"][0]] = [w[n] + p[n] for n in range(3)]
    return out

def _lock_target(o, ks, i, t):
    n = len(ks)
    if i + 1 < n and ks[i + 1].get("lock") and ks[i + 1]["pose"] == "sit" and t > _ta(ks, i + 1):
        j = i + 1
    elif ks[i].get("lock") and ks[i]["pose"] == "sit" and i > 0:
        j = i
    else:
        return None
    tj = ks[j]["t"]
    f_sit = _feet_world(o, ks[j], tj)
    plant_in = ks[j - 1]["pose"] in PLANT
    plant_out = j + 1 < n and ks[j + 1]["pose"] in PLANT
    f_in = _feet_world(o, ks[j - 1], _ta(ks, j)) if plant_in else f_sit
    f_out = None if j + 1 >= n else _feet_world(o, ks[j + 1], ks[j + 1]["t"]) if plant_out else _feet_world(o, ks[j], _ta(ks, j + 1))

    def mix(a, b, u, y):
        return {s: [a[s][0] + (b[s][0] - a[s][0]) * u, y[s], a[s][2] + (b[s][2] - a[s][2]) * u] for s in ("l", "r")}

    def rise(a, b, u):
        return {s: a[s][1] + (b[s][1] - a[s][1]) * u for s in ("l", "r")}
    if t <= tj:
        if not plant_in:
            return None
        ta = _ta(ks, j)
        return mix(f_in, f_in, 0.0, rise(f_in, f_sit, _ss((t - ta) / (tj - ta))))
    if j + 1 < n and t > _ta(ks, j + 1):
        if not plant_out:
            return None
        ta = _ta(ks, j + 1)
        return mix(f_out, f_out, 0.0, rise(f_sit, f_out, _ss((t - ta) / (ks[j + 1]["t"] - ta))))
    if f_out is None:
        return mix(f_in, f_in, 0.0, rise(f_sit, f_sit, 0.0))
    ta_out = _ta(ks, j + 1)
    u = _ss(min(1.0, (t - tj) / (ta_out - tj))) if ta_out > tj else 1.0
    return mix(f_in, f_out, u, rise(f_sit, f_sit, 0.0))

def leg_ik(L1, L2, vy, vz):
    d = min(L1 + L2, max(abs(L1 - L2) + 1e-9, math.hypot(vy, vz)))
    phi = math.atan2(vz, -vy)
    al = math.acos(max(-1.0, min(1.0, (L1 * L1 + d * d - L2 * L2) / (2 * L1 * d))))
    be = math.acos(max(-1.0, min(1.0, (L1 * L1 + L2 * L2 - d * d) / (2 * L1 * L2))))
    return math.degrees(phi + al), -(180.0 - math.degrees(be))

def _locked(o, ks, i, t):
    F = _lock_target(o, ks, i, t)
    if F is None:
        return None
    H = max(0.3, float(o["size"][1] or 1.72))
    A, hip_y, base_y, dy, dz = _state(o, ks, i, t, H)
    p, R, sc = _root(o, t)
    A = dict(A)
    L1, L2 = SEG["thigh"][1] * H, SEG["shin"][1] * H
    for side in ("l", "r"):
        w = [F[side][n] - p[n] for n in range(3)]
        loc = [(R[0][n] * w[0] + R[1][n] * w[1] + R[2][n] * w[2]) / sc[n] for n in range(3)]
        A[side + "_thigh"], A[side + "_shin"] = leg_ik(L1, L2, loc[1] - dy - hip_y, loc[2] - dz)
    return _place(_raw(H, A, hip_y, base_y), dy, dz)

EXPORT_FLAG = "STUDIO_PREVIS_POSE_EXPORT"

def export_on(env=None):
    env = os.environ if env is None else env
    return str(env.get(EXPORT_FLAG, "off")).strip().lower() == "on"

def animated(o):
    return o.get("kind") == "char" and bool(o.get("pose_keys") or o.get("look")) and export_on()

def part_tracks(o, ts, objs=None):
    out = {}
    for t in ts:
        for q in parts_at(o, t, objs):
            out.setdefault(q["name"], []).append((q["at"], q["rot"]))
    return out

def local_parts(o):
    return [dict(q, at=[0.0, 0.0, 0.0], rot=[0.0, 0.0, 0.0]) for q in _parts_at(o, 0.0)]

_CACHE = {}

def _kk(k):
    return (k["pose"], k.get("hip"), k.get("rest"))

def _put(key, v):
    if len(_CACHE) > 4096:
        _CACHE.clear()
    _CACHE[key] = v

def _key_plan(H, k):
    key = ("plan", H) + _kk(k)
    if key not in _CACHE:
        A, h, b = _plan(H, *_kk(k))
        _put(key, (A, h, b, _offsets(k["pose"], _raw(H, A, h, b))))
    return _CACHE[key]

def _key_parts(o, k):
    key = (o["size"][1],) + _kk(k)
    if key not in _CACHE:
        _put(key, parts(*key))
    return [dict(q) for q in _CACHE[key]]

def _rx(deg):
    a = math.radians(-deg)
    c, s = math.cos(a), math.sin(a)
    return [[1, 0, 0], [0, c, -s], [0, s, c]]

def _mul(A, B):
    return [[A[i][0] * B[0][j] + A[i][1] * B[1][j] + A[i][2] * B[2][j] for j in range(3)] for i in range(3)]

def _app(R, v):
    return [R[0][0] * v[0] + R[0][1] * v[1] + R[0][2] * v[2], R[1][0] * v[0] + R[1][1] * v[1] + R[1][2] * v[2],
            R[2][0] * v[0] + R[2][1] * v[1] + R[2][2] * v[2]]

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

def _plan(H, pose, hip, rest):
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
    return A, hip_y, (SEG["chest"][2] / 2 * H if pose == "lie" else 0.0)

def _offsets(pose, out):
    lo, hi = _bounds(out)
    dy = -lo[1] if pose != "sit" else 0.0
    dz = -(lo[2] + hi[2]) / 2 if pose == "lie" else 0.0
    return dy, dz

def _place(out, dy, dz):
    for q in out:
        q["at"] = _r([q["at"][0], q["at"][1] + dy, q["at"][2] + dz])
    return out

def parts(height, pose="stand", hip=None, rest=None):
    H = max(0.3, float(height or 1.72))
    A, hip_y, base_y = _plan(H, pose, hip, rest)
    out = _raw(H, A, hip_y, base_y)
    return _place(out, *_offsets(pose, out))

def _raw(H, A, hip_y, base_y):
    root = _rx(A.get("root", 0))
    base = [0.0, base_y, 0.0]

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

    hip0 = [0.0, hip_y, 0.0]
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
