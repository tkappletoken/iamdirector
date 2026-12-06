import math
import os

from . import camera_path, camera_rigs, shots
from . import pose as posing

FLAG = "STUDIO_PREVIS_CLEARANCE"
STEP = 1 / 12
TOL = 0.02
FIG = {"lower": (0.22, 0.48, 0.13), "upper": (0.27, 0.36, 0.15), "head": (0.14, 0.14, 0.14)}
GAP = 0.01
PASS = ("floor", "ramp")
SET = ("wall", "box", "cyl")
NAMES = {"chair": "椅子", "table": "桌子", "cafe": "咖啡桌", "cup": "杯子", "phone": "手機", "bag": "包包", "door": "門",
         "sofa": "沙發", "bed": "床", "car": "汽車", "bike": "腳踏車", "umbrella": "傘", "box": "紙箱"}
KIND_NAMES = {"wall": "牆", "box": "方塊", "cyl": "圓柱", "prop": "道具", "char": "角色"}

def enabled(env=None):
    env = os.environ if env is None else env
    return str(env.get(FLAG, "off")).strip().lower() == "on"

def _jround(x):
    return math.floor(x + 0.5)

def _rot(r):
    a, b, c = (math.radians(v) for v in r)
    ca, sa, cb, sb, cc, sc = math.cos(a), math.sin(a), math.cos(b), math.sin(b), math.cos(c), math.sin(c)
    return [[cb * cc, -cb * sc, sb],
            [ca * sc + sa * sb * cc, ca * cc - sa * sb * sc, -sa * cb],
            [sa * sc - ca * sb * cc, sa * cc + ca * sb * sc, ca * cb]]

def _hull(pts):
    pts = sorted(set((round(x, 6), round(z, 6)) for x, z in pts))
    if len(pts) <= 2:
        return pts

    def cross(o, a, b):
        return (a[0] - o[0]) * (b[1] - o[1]) - (a[1] - o[1]) * (b[0] - o[0])
    lo, hi = [], []
    for p in pts:
        while len(lo) >= 2 and cross(lo[-2], lo[-1], p) <= 0:
            lo.pop()
        lo.append(p)
    for p in reversed(pts):
        while len(hi) >= 2 and cross(hi[-2], hi[-1], p) <= 0:
            hi.pop()
        hi.append(p)
    return lo[:-1] + hi[:-1]

def _boxes(o):
    w, h, d = o["size"]
    if o["kind"] == "char" and o.get("pose"):
        return [_part_box(q) for q in posing.parts(h, o["pose"], o.get("hip"), o.get("rest"))]
    if o["kind"] == "prop" and o.get("parts"):
        return [_part_box(q) for q in o["parts"]]
    if o["kind"] == "char":
        H = max(0.3, float(h or 1.72))
        g = GAP * H
        lo, up, hd = [tuple(v * H for v in FIG[k]) for k in ("lower", "upper", "head")]
        ys = (lo[1] / 2, lo[1] + g + up[1] / 2, lo[1] + g + up[1] + g + hd[1] / 2)
        return [(b[0] / 2, b[1] / 2, b[2] / 2, (0.0, y, 0.0), None) for b, y in zip((lo, up, hd), ys)]
    return [(w / 2, h / 2, d / 2, (0.0, h / 2, 0.0), None)]

def _part_box(q):
    r = q.get("rot") or [0, 0, 0]
    return (q["size"][0] / 2, q["size"][1] / 2, q["size"][2] / 2, tuple(q["at"]), None if not any(r) else list(r))

def _prism(box, pose):
    hw, hh, hd, c, lr = box
    cx, cy, cz = c
    s, p = pose["s"], pose["p"]
    if lr is None and pose["r"][0] == 0 and pose["r"][2] == 0:
        b = math.radians(pose["r"][1])
        c, n = math.cos(b), math.sin(b)
        poly = []
        for dx, dz in ((-hw, -hd), (hw, -hd), (hw, hd), (-hw, hd)):
            vx, vz = (cx + dx) * s[0], (cz + dz) * s[2]
            poly.append((c * vx + n * vz + p[0], -n * vx + c * vz + p[2]))
        xs, zs = [q[0] for q in poly], [q[1] for q in poly]
        return {"poly": poly, "y": (p[1] + (cy - hh) * s[1], p[1] + (cy + hh) * s[1]),
                "bb": (min(xs), max(xs), min(zs), max(zs))}
    R = _rot(pose["r"])
    L = _rot(lr) if lr is not None else None
    xz, ys = [], []
    for dx in (-hw, hw):
        for dy in (-hh, hh):
            for dz in (-hd, hd):
                q = [sum(L[i][j] * (dx, dy, dz)[j] for j in range(3)) for i in range(3)] if L else (dx, dy, dz)
                v = ((cx + q[0]) * s[0], (cy + q[1]) * s[1], (cz + q[2]) * s[2])
                w = [sum(R[i][j] * v[j] for j in range(3)) + p[i] for i in range(3)]
                xz.append((w[0], w[2]))
                ys.append(w[1])
    poly = _hull(xz)
    xs, zs = [q[0] for q in poly], [q[1] for q in poly]
    return {"poly": poly, "y": (min(ys), max(ys)), "bb": (min(xs), max(xs), min(zs), max(zs))}

def _sat(a, b):
    depth = math.inf
    for poly in (a, b):
        n = len(poly)
        for i in range(n):
            x1, z1 = poly[i]
            x2, z2 = poly[(i + 1) % n]
            ax, az = z1 - z2, x2 - x1
            ln = math.hypot(ax, az)
            if ln < 1e-12:
                continue
            ax, az = ax / ln, az / ln
            pa = [x * ax + z * az for x, z in a]
            pb = [x * ax + z * az for x, z in b]
            ov = min(max(pa), max(pb)) - max(min(pa), min(pb))
            if ov <= 0:
                return 0.0
            depth = min(depth, ov)
    return 0.0 if depth is math.inf else depth

def _union(P):
    return (min(q["bb"][0] for q in P), max(q["bb"][1] for q in P), min(q["bb"][2] for q in P), max(q["bb"][3] for q in P))

def _shape(o, pose):
    P = [_prism(b, pose) for b in _boxes(o)]
    return P, _union(P)

def _depth(A, B):
    (A, ua), (B, ub) = A, B
    if ua[1] <= ub[0] or ub[1] <= ua[0] or ua[3] <= ub[2] or ub[3] <= ua[2]:
        return 0.0
    best = 0.0
    for a in A:
        for b in B:
            if a["bb"][1] <= b["bb"][0] or b["bb"][1] <= a["bb"][0] or a["bb"][3] <= b["bb"][2] or b["bb"][3] <= a["bb"][2]:
                continue
            dy = min(a["y"][1], b["y"][1]) - max(a["y"][0], b["y"][0])
            if dy <= 0:
                continue
            best = max(best, min(dy, _sat(a["poly"], b["poly"])))
    return best

def _pair_ok(a, b):
    if a["kind"] in PASS or b["kind"] in PASS:
        return False
    for x, y in ((a, b), (b, a)):
        if x["kind"] == "char" and x.get("sit_on") == y["id"] and not y.get("parts"):
            return False
    return not (a["kind"] in SET and b["kind"] in SET)

def _rank(o):
    return 0 if o["kind"] == "char" else 1 if o["kind"] == "prop" else 2

def _label(o):
    return o.get("name") or o.get("who") or NAMES.get(o.get("preset") or "") or KIND_NAMES.get(o["kind"], o["id"])

def _times(dur):
    n = max(1, _jround(float(dur) / STEP))
    return [round(min(float(dur), i * STEP), 4) for i in range(n + 1)]

def _cam(scene):
    cam = scene.get("cam") or {}
    if "plan" in cam and not cam.get("keys"):
        return camera_path.apply(scene)[0]["cam"]
    return cam if cam.get("base") else None

def check(scene):
    objs = [o for o in scene.get("objs") or [] if o.get("kind") not in PASS]
    pairs = [(b, a) if _rank(b) < _rank(a) else (a, b)
             for i, a in enumerate(objs) for b in objs[i + 1:] if _pair_ok(a, b)]
    moving = {o["id"] for o in objs if o.get("keys")}
    cam = _cam(scene)
    aspect = scene.get("aspect") or "16:9"
    ts = _times(scene.get("dur") or 5)
    static = {}
    open_, issues = {}, []

    def close(key, t_end):
        it = open_.pop(key)
        it["to"] = t_end
        issues.append(it)

    prev = 0.0
    for t in ts:
        cur = {}
        for o in objs:
            if o["id"] in moving:
                cur[o["id"]] = _shape(o, shots.sample(o, t))
            else:
                if o["id"] not in static:
                    static[o["id"]] = _shape(o, shots.sample(o, 0))
                cur[o["id"]] = static[o["id"]]
        hit = {}
        for a, b in pairs:
            if a["id"] not in moving and b["id"] not in moving and t > 0:
                continue
            d = _depth(cur[a["id"]], cur[b["id"]])
            if d > TOL:
                hit[("overlap", a["id"], b["id"])] = d
        if cam:
            c = camera_path.sample_cam(cam, t)
            for o in objs:
                if o["kind"] != "char":
                    continue
                s = shots.sample(o, t)
                h = o["size"][1] * s["s"][1]
                if o.get("pose"):
                    ps = posing.parts(o["size"][1], o["pose"], o.get("hip"), o.get("rest"))
                    R = _rot(s["r"])
                    pts = [[sum(R[i][j] * (a[j] * s["s"][j]) for j in range(3)) + s["p"][i] for i in range(3)]
                           for a in (posing.anchor(ps, "pelvis"), posing.anchor(ps, "head"))]
                else:
                    pts = ([s["p"][0], s["p"][1] + h * 0.24, s["p"][2]], [s["p"][0], s["p"][1] + h * 0.93, s["p"][2]])
                inside = False
                for q in pts:
                    xy = camera_rigs.project(c, q, aspect)
                    if xy and abs(xy[0]) <= 1 and abs(xy[1]) <= 1:
                        inside = True
                if not inside:
                    hit[("off_frame", o["id"], "")] = 0.0
        for key in list(open_):
            if key not in hit and not (key[0] == "overlap" and key[1] not in moving and key[2] not in moving):
                close(key, prev)
        for key, d in hit.items():
            if key in open_:
                open_[key]["depth_cm"] = max(open_[key]["depth_cm"], _jround(d * 100))
            else:
                open_[key] = {"kind": key[0], "a": key[1], "b": key[2], "from": t, "to": t, "depth_cm": _jround(d * 100)}
        prev = t
    for key in list(open_):
        close(key, ts[-1])
    by_id = {o["id"]: o for o in objs}
    for it in issues:
        it["a_name"] = _label(by_id[it["a"]])
        it["b_name"] = _label(by_id[it["b"]]) if it["b"] else ""
        if it["kind"] == "off_frame":
            del it["depth_cm"]
        it["text"] = message(it)
    issues.sort(key=lambda i: (i["from"], i["kind"], i["a"], i["b"]))
    return {"issues": issues, "frames": len(ts)}

def message(it):
    a, b = _jround(it["from"] * 10) / 10, _jround(it["to"] * 10) / 10
    span = "%.1f–%.1f 秒" % (a, b) if b > a else "%.1f 秒" % a
    if it["kind"] == "off_frame":
        return "「%s」在 %s 不在畫面裡" % (it["a_name"], span)
    return "「%s」和「%s」在 %s 重疊（最深 %d 公分）" % (it["a_name"], it["b_name"], span, it["depth_cm"])
