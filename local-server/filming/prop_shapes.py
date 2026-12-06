import math
import os

from . import glb

FLAG = "STUDIO_TEXT_PROPS"
SHAPES = ("box", "cyl", "cone", "sphere", "wedge")
PRIMS_FLAG = "STUDIO_PREVIS_PRIMS"
SIZED = ("capsule", "torus")
MAX_PARTS = 24
SEG, RINGS = 24, 12
CAP, TUBE = 6, 12
SPEC = {
    "shape": list(SHAPES), "max_parts": MAX_PARTS,
    "units": "size／at 用公分、y 朝上；at 是零件中心；rot 是度數（Euler XYZ）",
    "example": {"name": "街燈", "parts": [{"shape": "cyl", "size": [12, 300, 12], "at": [0, 150, 0]},
                                         {"shape": "sphere", "size": [40, 40, 40], "at": [0, 310, 0], "color": "#fde68a"}]},
}

class PropError(ValueError):
    pass

def enabled(env=None):
    env = os.environ if env is None else env
    return str(env.get(FLAG, "off")).strip().lower() == "on"

def prims_on(env=None):
    env = os.environ if env is None else env
    return str(env.get(PRIMS_FLAG, "off")).strip().lower() == "on"

def shapes():
    return SHAPES + SIZED if prims_on() else SHAPES

def _num(v, where, lo, hi):
    if isinstance(v, bool) or not isinstance(v, (int, float)) or not lo <= v <= hi:
        raise PropError("%s 要是 %s–%s 的數字" % (where, lo, hi))
    return float(v)

def _vec(v, where, lo, hi, default=None):
    if v is None and default is not None:
        return list(default)
    if not isinstance(v, (list, tuple)) or len(v) != 3:
        raise PropError("%s 要是 3 個數字" % where)
    return [_num(x, "%s[%d]" % (where, i), lo, hi) for i, x in enumerate(v)]

def _color(v, where):
    if v is None:
        return "#a7acb3"
    if not isinstance(v, str) or len(v) != 7 or v[0] != "#" or any(c not in "0123456789abcdefABCDEF" for c in v[1:]):
        raise PropError("%s 要是 #rrggbb" % where)
    return v.lower()

def _rot(r):
    a, b, c = (math.radians(v) for v in r)
    ca, sa, cb, sb, cc, sc = math.cos(a), math.sin(a), math.cos(b), math.sin(b), math.cos(c), math.sin(c)
    return [[cb * cc, -cb * sc, sb],
            [ca * sc + sa * sb * cc, ca * cc - sa * sb * sc, -sa * cb],
            [sa * sc - ca * sb * cc, sa * cc + ca * sb * sc, ca * cb]]

def _box():
    P, N, I = [], [], []
    for axis, sgn in ((0, 1), (0, -1), (1, 1), (1, -1), (2, 1), (2, -1)):
        u, v = [k for k in range(3) if k != axis]
        base = len(P)
        for du, dv in ((-1, 1), (1, 1), (-1, -1), (1, -1)):
            p = [0.0, 0.0, 0.0]
            p[axis] = 0.5 * sgn
            p[u] = 0.5 * du * (sgn if axis != 1 else 1)
            p[v] = 0.5 * dv * (1 if axis != 1 else sgn)
            n = [0.0, 0.0, 0.0]
            n[axis] = float(sgn)
            P.append(p)
            N.append(n)
        I += [base, base + 2, base + 1, base + 2, base + 3, base + 1]
    return P, N, _fix_winding(P, N, I)

def _fix_winding(P, N, I):
    out = []
    for k in range(0, len(I), 3):
        a, b, c = I[k:k + 3]
        e1 = [P[b][i] - P[a][i] for i in range(3)]
        e2 = [P[c][i] - P[a][i] for i in range(3)]
        cr = [e1[1] * e2[2] - e1[2] * e2[1], e1[2] * e2[0] - e1[0] * e2[2], e1[0] * e2[1] - e1[1] * e2[0]]
        n = [N[a][i] + N[b][i] + N[c][i] for i in range(3)]
        out += [a, b, c] if sum(cr[i] * n[i] for i in range(3)) >= 0 else [a, c, b]
    return out

def _cyl(top):
    P, N, I = [], [], []
    slope = 0.5 - top * 0.5
    for y in (0.5, -0.5):
        r = top * 0.5 if y > 0 else 0.5
        for x in range(SEG + 1):
            th = x / SEG * 2 * math.pi
            s, c = math.sin(th), math.cos(th)
            P.append([r * s, y, r * c])
            ln = math.hypot(1, slope)
            N.append([s / ln, slope / ln, c / ln])
    for x in range(SEG):
        a, b, c, d = x, x + SEG + 1, x + SEG + 2, x + 1
        if top > 0:
            I += [a, b, d]
        I += [b, c, d]
    for y, r in ((0.5, top * 0.5), (-0.5, 0.5)):
        if r <= 0:
            continue
        ctr = len(P)
        P.append([0.0, y, 0.0])
        N.append([0.0, 1.0 if y > 0 else -1.0, 0.0])
        for x in range(SEG + 1):
            th = x / SEG * 2 * math.pi
            P.append([r * math.sin(th), y, r * math.cos(th)])
            N.append([0.0, 1.0 if y > 0 else -1.0, 0.0])
        for x in range(SEG):
            I += [ctr, ctr + 1 + x, ctr + 2 + x]
    return P, N, _fix_winding(P, N, I)

def _sphere():
    P, N, I = [], [], []
    for iy in range(RINGS + 1):
        v = iy / RINGS
        for ix in range(SEG + 1):
            u = ix / SEG
            x = -0.5 * math.cos(u * 2 * math.pi) * math.sin(v * math.pi)
            y = 0.5 * math.cos(v * math.pi)
            z = 0.5 * math.sin(u * 2 * math.pi) * math.sin(v * math.pi)
            P.append([x, y, z])
            ln = math.sqrt(x * x + y * y + z * z) or 1
            N.append([x / ln, y / ln, z / ln])
    w = SEG + 1
    for iy in range(RINGS):
        for ix in range(SEG):
            a, b, c, d = iy * w + ix + 1, iy * w + ix, (iy + 1) * w + ix, (iy + 1) * w + ix + 1
            if iy != 0:
                I += [a, b, d]
            if iy != RINGS - 1:
                I += [b, c, d]
    return P, N, _fix_winding(P, N, I)

def _wedge():
    tri = [(-0.5, -0.5), (0.5, -0.5), (0.5, 0.5)]
    P, N, I = [], [], []

    def face(pts, n):
        base = len(P)
        for p in pts:
            P.append(list(p))
            N.append(list(n))
        for k in range(1, len(pts) - 1):
            I.extend([base, base + k, base + k + 1])
    for x, sgn in ((-0.5, -1), (0.5, 1)):
        face([(x, y, z) for z, y in tri], (sgn, 0, 0))
    face([(-0.5, -0.5, -0.5), (0.5, -0.5, -0.5), (0.5, -0.5, 0.5), (-0.5, -0.5, 0.5)], (0, -1, 0))
    face([(-0.5, -0.5, 0.5), (0.5, -0.5, 0.5), (0.5, 0.5, 0.5), (-0.5, 0.5, 0.5)], (0, 0, 1))
    s = 1 / math.sqrt(2)
    face([(-0.5, -0.5, -0.5), (-0.5, 0.5, 0.5), (0.5, 0.5, 0.5), (0.5, -0.5, -0.5)], (0, s, -s))
    return P, N, _fix_winding(P, N, I)

def _capsule(size):
    rx, h, rz = size[0] / 2, size[1], size[2] / 2
    ry = min(min(rx, rz), h / 2)
    hl = h / 2 - ry
    P, N, I = [], [], []
    rings = []
    for half, y0 in ((0, hl), (1, -hl)):
        for i in range(CAP + 1):
            phi = (half + i / CAP) * math.pi / 2
            rings.append((y0 + ry * math.cos(phi), math.sin(phi), math.cos(phi)))
    for y, sr, cr in rings:
        for x in range(SEG + 1):
            th = x / SEG * 2 * math.pi
            P.append([rx * sr * math.sin(th), y, rz * sr * math.cos(th)])
            N.append([sr * math.sin(th), cr, sr * math.cos(th)])
    w = SEG + 1
    for r in range(len(rings) - 1):
        for x in range(SEG):
            a, b, c, d = r * w + x, (r + 1) * w + x, (r + 1) * w + x + 1, r * w + x + 1
            if r != 0:
                I += [a, b, d]
            if r != len(rings) - 2:
                I += [b, c, d]
    return P, N, I

def _torus(size):
    r = size[1] / 2
    ax, az = size[0] / 2 - r, size[2] / 2 - r
    P, N, I = [], [], []
    for i in range(SEG + 1):
        u = i / SEG * 2 * math.pi
        su, cu = math.sin(u), math.cos(u)
        for j in range(TUBE + 1):
            v = j / TUBE * 2 * math.pi
            sv, cv = math.sin(v), math.cos(v)
            P.append([(ax + r * cv) * su, r * sv, (az + r * cv) * cu])
            N.append([cv * su, sv, cv * cu])
    w = TUBE + 1
    for i in range(SEG):
        for j in range(TUBE):
            a, b, c, d = i * w + j, (i + 1) * w + j, (i + 1) * w + j + 1, i * w + j + 1
            I += [a, b, d, b, c, d]
    return P, N, I

SIZED_GEN = {"capsule": _capsule, "torus": _torus}
UNIT = {"box": _box, "cyl": lambda: _cyl(1), "cone": lambda: _cyl(0), "sphere": _sphere, "wedge": _wedge}

def mesh(part):
    if part["shape"] in SIZED_GEN:
        P, N, I = SIZED_GEN[part["shape"]](part["size"])
        sx = sy = sz = 1.0
    else:
        P, N, I = UNIT[part["shape"]]()
        sx, sy, sz = part["size"]
    R = _rot(part.get("rot") or [0, 0, 0])
    at = part["at"]
    pos, nor = [], []
    for p, n in zip(P, N):
        v = (p[0] * sx, p[1] * sy, p[2] * sz)
        pos.append(tuple(sum(R[i][j] * v[j] for j in range(3)) + at[i] for i in range(3)))
        m = (n[0] / sx, n[1] / sy, n[2] / sz)
        w = [sum(R[i][j] * m[j] for j in range(3)) for i in range(3)]
        ln = math.sqrt(sum(c * c for c in w)) or 1
        nor.append(tuple(c / ln for c in w))
    return pos, nor, list(I)

def _bounds(parts):
    lo, hi = [math.inf] * 3, [-math.inf] * 3
    for p in parts:
        for v in mesh(p)[0]:
            lo = [min(a, b) for a, b in zip(lo, v)]
            hi = [max(a, b) for a, b in zip(hi, v)]
    return lo, hi

def normalize(desc):
    if not isinstance(desc, dict):
        raise PropError("形狀描述要是物件")
    extra = set(desc) - {"name", "parts", "height_cm"}
    if extra:
        raise PropError("不認得的欄位 %s" % "、".join(sorted(extra)))
    name = desc.get("name") or ""
    if not isinstance(name, str) or len(name) > 40 or any(ord(c) < 32 for c in name):
        raise PropError("name 要是最多 40 字的文字")
    raw = desc.get("parts")
    if not isinstance(raw, list) or not 0 < len(raw) <= MAX_PARTS:
        raise PropError("parts 要有 1–%d 個零件" % MAX_PARTS)
    parts = []
    for i, p in enumerate(raw):
        w = "parts[%d]" % i
        if not isinstance(p, dict):
            raise PropError("%s 要是物件" % w)
        extra = set(p) - {"shape", "size", "at", "rot", "color"}
        if extra:
            raise PropError("%s 不認得的欄位 %s" % (w, "、".join(sorted(extra))))
        ok = shapes()
        if p.get("shape") not in ok:
            raise PropError("%s.shape 只能是 %s" % (w, "／".join(ok)))
        size = _vec(p.get("size"), w + ".size", 0.5, 2000)
        if p["shape"] == "torus" and size[1] >= min(size[0], size[2]):
            raise PropError("%s.size 的高（管子粗細）要比寬、深都小" % w)
        parts.append({"shape": p["shape"],
                      "size": [c / 100 for c in _vec(p.get("size"), w + ".size", 0.5, 2000)],
                      "at": [c / 100 for c in _vec(p.get("at"), w + ".at", -2000, 2000, (0, 0, 0))],
                      "rot": _vec(p.get("rot"), w + ".rot", -360, 360, (0, 0, 0)),
                      "color": _color(p.get("color"), w + ".color")})
    lo, hi = _bounds(parts)
    k = 1.0
    if desc.get("height_cm") is not None:
        k = _num(desc["height_cm"], "height_cm", 1, 2000) / 100 / max(1e-6, hi[1] - lo[1])
    cx, cz = (lo[0] + hi[0]) / 2, (lo[2] + hi[2]) / 2
    for p in parts:
        p["at"] = [round((p["at"][0] - cx) * k, 4), round((p["at"][1] - lo[1]) * k, 4), round((p["at"][2] - cz) * k, 4)]
        p["size"] = [round(c * k, 4) for c in p["size"]]
        p["rot"] = [round(c, 3) for c in p["rot"]]
    lo, hi = _bounds(parts)
    size = [round(hi[i] - lo[i], 3) for i in range(3)]
    if max(size) > 60:
        raise PropError("整個道具超過 60 公尺")
    return {"name": name, "parts": parts, "size": size}

def to_glb(prop):
    out = []
    for i, p in enumerate(prop["parts"]):
        pos, nor, idx = mesh(p)
        out.append({"name": "%s_%d" % (p["shape"], i), "color": p["color"], "positions": pos, "normals": nor, "indices": idx})
    return glb.build(out, prop.get("name") or "prop")
