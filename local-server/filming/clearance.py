"""走位與道具的碰撞、出畫檢查（plan 3d-forma-blender_03503c A1；開關 STUDIO_PREVIS_CLEARANCE，預設 off）。

灰模渲染之前先量：角色穿過沙發、兩個人疊在一起、道具插進牆裡，這些拿去生成一樣會壞，
在這裡就先攔下來回 warnings，不用等渲染、更不用等花錢生成之後才發現。
做法參考 forma 的 spatial.rs（clearance 算最短距離、lint 出接觸圖）——只參考做法，程式是自己寫的。

    check(scene)   previs v1 場景 → {"issues": [...], "frames": 取樣格數}
    enabled()      開關（STUDIO_PREVIS_CLEARANCE=on 才開）

每一件物件在每一個取樣時間組成「直立稜柱」：地面上的凸多邊形（照 three 的 Euler XYZ 轉完 8 個角，投到 xz 再取凸包）
＋一段高度。只轉 y 軸時跟方盒完全一樣；有俯仰／側滾時是包住它的稜柱（寧可多報，不漏報）。
角色拆成 core.js figureParts 的三塊（下身、上身、頭），跟編輯器畫出來的一樣。

    overlap    兩件東西重疊超過 TOL（2 公分）。地板、斜坡不算（本來就是要站上去的），
               佈景之間（牆接牆）也不算；同一個時間段連續重疊合成一筆，記最深的公分數。
    off_frame  角色整個人出了畫面（頭和下身中心都在畫外，或在攝影機後面）。走出畫面可能是故意的，所以只提醒。
    occluded   （C4，開關 STUDIO_PREVIS_OCCLUSION）頭在畫面裡，但攝影機到頭中心那條線穿過別的東西超過 TOL，
               而且連續 2 個取樣以上（閃一下不算）。記離攝影機最近的那件。做法同 Blender 從攝影機 ray_cast。
    ui_zone    （C5，開關 STUDIO_PREVIS_SAFE_ZONE）9:16 時臉（頭中心）落在平台會蓋住的地方：底部字幕區或右側按鈕欄（SAFE_ZONES）。
               做法同 Blender 攝影機 Safe Areas。b 是區域代號（bottom／right）。

座標、取樣與 previs/core.js clearance() 逐格相同（tests/test_previs_clearance.py 用 Node 對照）。只用標準庫。
"""
import math
import os

from . import camera_path, camera_rigs, shots
from . import pose as posing

FLAG = "STUDIO_PREVIS_CLEARANCE"
OCCL_FLAG = "STUDIO_PREVIS_OCCLUSION"
SAFE_FLAG = "STUDIO_PREVIS_SAFE_ZONE"
OBB_FLAG = "STUDIO_PREVIS_OBB"       # C9：有轉角的零件用 3D 有向方盒算重疊（_depth）
# 直式平台會蓋住的地方（畫面座標 −1..1，x 往右、y 往上）：(代號, 名稱, x0, x1, y0, y1)＝core.js SAFE_ZONES
SAFE_ZONES = (("bottom", "底部字幕區", -1.0, 1.0, -1.0, -0.6), ("right", "右側按鈕欄", 0.72, 1.0, -0.6, 0.4))
ZONE_NAMES = {z[0]: z[1] for z in SAFE_ZONES}
OCCL_MIN = 2                # 連續幾個取樣被擋才報（2 個取樣＝4 格以上，鏡頭帶過柱子那一下不算）
STEP = 1 / 12               # 取樣間隔（秒，2 格）：人走 1.5 m/s 時一步 12.5 公分，穿過一張椅子一定會被取到
TOL = 0.02                  # 2 公分內算碰到、不算穿模（杯子放在桌上、人靠著牆）
FIG = {"lower": (0.22, 0.48, 0.13), "upper": (0.27, 0.36, 0.15), "head": (0.14, 0.14, 0.14)}   # ＝core.js FIG
GAP = 0.01
PASS = ("floor", "ramp")    # 站上去的東西：不檢查
SET = ("wall", "box", "cyl")
NAMES = {"chair": "椅子", "table": "桌子", "cafe": "咖啡桌", "cup": "杯子", "phone": "手機", "bag": "包包", "door": "門",
         "sofa": "沙發", "bed": "床", "car": "汽車", "bike": "腳踏車", "umbrella": "傘", "box": "紙箱"}   # ＝core.js PROP_PRESETS
KIND_NAMES = {"wall": "牆", "box": "方塊", "cyl": "圓柱", "prop": "道具", "char": "角色"}


def enabled(env=None):
    env = os.environ if env is None else env
    return str(env.get(FLAG, "off")).strip().lower() == "on"


def occlusion_on(env=None):
    env = os.environ if env is None else env
    return str(env.get(OCCL_FLAG, "off")).strip().lower() == "on"


def _jround(x):
    return math.floor(x + 0.5)


def _rot(r):
    """three 的 Euler XYZ（度）→ 3×3 矩陣（R = Rx·Ry·Rz）。"""
    a, b, c = (math.radians(v) for v in r)
    ca, sa, cb, sb, cc, sc = math.cos(a), math.sin(a), math.cos(b), math.sin(b), math.cos(c), math.sin(c)
    return [[cb * cc, -cb * sc, sb],
            [ca * sc + sa * sb * cc, ca * cc - sa * sb * sc, -sa * cb],
            [sa * sc - ca * sb * cc, sa * cc + ca * sb * sc, ca * cb]]


def _hull(pts):
    """xz 平面的凸包（逆時針）。"""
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


def _boxes(o, t=0.0):
    """物件自己座標系裡的方盒 [(半寬, 半高, 半深, 中心 (x, y, z), 自己的轉角或 None)]：
    角色三塊；有姿勢的角色 11 塊（A8）；基本形狀道具照零件（A2，球、圓柱用外框）；其他一塊（底部貼著 base.p）。"""
    w, h, d = o["size"]
    if o["kind"] == "char" and o.get("pose"):
        return [_part_box(q) for q in posing.parts_at(o, t)]           # C1：有 pose_keys 時照 t 的姿勢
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
        # 只轉 y 軸（絕大多數）：方盒的四個角就是凸包，不用轉 8 個角再算凸包
        b = math.radians(pose["r"][1])
        c, n = math.cos(b), math.sin(b)
        poly = []
        for dx, dz in ((-hw, -hd), (hw, -hd), (hw, hd), (-hw, hd)):
            vx, vz = (cx + dx) * s[0], (cz + dz) * s[2]
            poly.append((c * vx + n * vz + p[0], -n * vx + c * vz + p[2]))
        xs, zs = [q[0] for q in poly], [q[1] for q in poly]
        return {"poly": poly, "y": (p[1] + (cy - hh) * s[1], p[1] + (cy + hh) * s[1]),
                "bb": (min(xs), max(xs), min(zs), max(zs)), "box": box, "pose": pose, "rot": False}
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
    return {"poly": poly, "y": (min(ys), max(ys)), "bb": (min(xs), max(xs), min(zs), max(zs)), "box": box, "pose": pose, "rot": True}


def _obb(pr):
    """稜柱原本那個方盒的有向方盒：(中心, 三個軸, 三個半長)（世界座標）。"""
    if "obb" not in pr:
        hw, hh, hd, c, lr = pr["box"]
        pose = pr["pose"]
        s, p = pose["s"], pose["p"]
        R = _rot(pose["r"])
        M = R
        if lr is not None:
            L = _rot(lr)
            M = [[sum(R[i][k] * L[k][j] for k in range(3)) for j in range(3)] for i in range(3)]
        v = [c[i] * s[i] for i in range(3)]
        C = [sum(R[i][j] * v[j] for j in range(3)) + p[i] for i in range(3)]
        pr["obb"] = (C, [[M[i][j] for i in range(3)] for j in range(3)], (hw * s[0], hh * s[1], hd * s[2]))
    return pr["obb"]


def _sat3(A, B):
    """兩個有向方盒的穿透深度（3D 分離軸，15 條軸取最小的重疊量；沒重疊回 0）。"""
    (ca, aa, ha), (cb, ab, hb) = A, B
    d = [cb[i] - ca[i] for i in range(3)]
    best = math.inf
    axes = aa + ab + [[x[1] * y[2] - x[2] * y[1], x[2] * y[0] - x[0] * y[2], x[0] * y[1] - x[1] * y[0]] for x in aa for y in ab]
    for L in axes:
        n = math.sqrt(L[0] * L[0] + L[1] * L[1] + L[2] * L[2])
        if n < 1e-9:
            continue
        L = [L[0] / n, L[1] / n, L[2] / n]
        ra = sum(ha[i] * abs(aa[i][0] * L[0] + aa[i][1] * L[1] + aa[i][2] * L[2]) for i in range(3))
        rb = sum(hb[i] * abs(ab[i][0] * L[0] + ab[i][1] * L[1] + ab[i][2] * L[2]) for i in range(3))
        ov = ra + rb - abs(d[0] * L[0] + d[1] * L[1] + d[2] * L[2])
        if ov <= 0:
            return 0.0
        best = min(best, ov)
    return 0.0 if best is math.inf else best


def _sat(a, b):
    """兩個凸多邊形在 xz 的重疊深度（沒重疊回 0）：分離軸定理，取各軸重疊量的最小值。"""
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


def _shape(o, pose, t=0.0):
    P = [_prism(b, pose) for b in _boxes(o, t)]
    return P, _union(P)


def _depth(A, B, obb=False):
    """兩件東西（各自 (稜柱串, 外框)）最深的重疊（公尺）。
    obb（C9）：兩塊裡有一塊帶轉角（斜放的大腿、小腿）時改用 3D 有向方盒算；都沒轉角照柱體（一樣準、比較快）。
    柱體包住方盒，所以柱體沒碰到的那一對一定沒碰到，前面的篩選照舊。"""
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
            if obb and (a["rot"] or b["rot"]):
                best = max(best, _sat3(_obb(a), _obb(b)))
            else:
                best = max(best, min(dy, _sat(a["poly"], b["poly"])))
    return best


def _clip(a, d, pr):
    """線段 a→a+d 穿過稜柱 pr 的那一段 (t0, t1)（0..1），沒穿過回 None。Cyrus-Beck 裁切。
    起點在稜柱裡面（攝影機在佈景裡）不算擋，回 None。"""
    y0, y1 = pr["y"]
    if abs(d[1]) < 1e-12:
        if not (y0 < a[1] < y1):
            return None
        t0, t1 = 0.0, 1.0
    else:
        u, v = (y0 - a[1]) / d[1], (y1 - a[1]) / d[1]
        t0, t1 = max(0.0, min(u, v)), min(1.0, max(u, v))
    poly = pr["poly"]
    n = len(poly)
    if n < 3:
        return None
    area = sum(poly[i][0] * poly[(i + 1) % n][1] - poly[(i + 1) % n][0] * poly[i][1] for i in range(n))
    sg = 1.0 if area > 0 else -1.0
    inside = y0 < a[1] < y1
    for i in range(n):
        x1, z1 = poly[i]
        x2, z2 = poly[(i + 1) % n]
        ex, ez = x2 - x1, z2 - z1
        f0 = sg * (ex * (a[2] - z1) - ez * (a[0] - x1))     # ≥ 0 在裡面
        f1 = sg * (ex * d[2] - ez * d[0])
        if f0 <= 0:
            inside = False
        if abs(f1) < 1e-12:
            if f0 < 0:
                return None
        elif f1 > 0:
            t0 = max(t0, -f0 / f1)
        else:
            t1 = min(t1, -f0 / f1)
    if inside or t1 <= t0:
        return None
    return t0, t1


def _seg_bb(a, d, bb):
    """xz 平面上線段 a→a+d 有沒有碰到外框 bb＝(x0, x1, z0, z1)（slab 測試，只用來先剔掉不可能的）。"""
    t0, t1 = 0.0, 1.0
    for p0, dd, lo, hi in ((a[0], d[0], bb[0], bb[1]), (a[2], d[2], bb[2], bb[3])):
        if abs(dd) < 1e-12:
            if p0 < lo or p0 > hi:
                return False
            continue
        u, v = (lo - p0) / dd, (hi - p0) / dd
        if u > v:
            u, v = v, u
        t0, t1 = max(t0, u), min(t1, v)
        if t1 < t0:
            return False
    return True


def _blocker(c, q, me, objs, cur):
    """攝影機 c 到點 q 之間、穿過超過 TOL 的東西裡離攝影機最近的那件（不算 me 自己）；沒有回 None。"""
    a = c["p"]
    d = [q[0] - a[0], q[1] - a[1], q[2] - a[2]]
    ln = math.sqrt(d[0] * d[0] + d[1] * d[1] + d[2] * d[2])
    ylo, yhi = min(a[1], q[1]), max(a[1], q[1])
    x0, x1, z0, z1 = min(a[0], q[0]), max(a[0], q[0]), min(a[2], q[2]), max(a[2], q[2])
    best, who = math.inf, None
    for o in objs:
        if o["id"] == me:
            continue
        P, u = cur[o["id"]]
        if u[1] < x0 or x1 < u[0] or u[3] < z0 or z1 < u[2] or not _seg_bb(a, d, u):
            continue
        for pr in P:
            if pr["y"][1] < ylo or pr["y"][0] > yhi or not _seg_bb(a, d, pr["bb"]):
                continue
            seg = _clip(a, d, pr)
            if seg and (seg[1] - seg[0]) * ln > TOL and seg[0] < best:
                best, who = seg[0], o["id"]
    return who


def _pair_ok(a, b):
    if a["kind"] in PASS or b["kind"] in PASS:
        return False
    for x, y in ((a, b), (b, a)):              # 坐在用方盒代表的道具上（椅子、沙發預設是實心方盒）：不算穿模
        if x["kind"] == "char" and x.get("sit_on") == y["id"] and not y.get("parts"):
            return False
        if isinstance(y.get("hold"), dict) and y["hold"].get("id") == x["id"]:   # C2：拿在手上的道具跟拿著它的人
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


def safe_on(env=None):
    env = os.environ if env is None else env
    return str(env.get(SAFE_FLAG, "off")).strip().lower() == "on"


def zone_of(xy):
    """畫面座標落在哪個會被蓋住的區域（代號），都沒有回 None。"""
    for key, _n, x0, x1, y0, y1 in SAFE_ZONES:
        if x0 <= xy[0] <= x1 and y0 <= xy[1] <= y1:
            return key
    return None


def obb_on(env=None):
    env = os.environ if env is None else env
    return str(env.get(OBB_FLAG, "off")).strip().lower() == "on"


def check(scene, occlusion=None, safe=None, obb=None):
    occl = occlusion_on() if occlusion is None else bool(occlusion)
    obb = obb_on() if obb is None else bool(obb)
    safe = (safe_on() if safe is None else bool(safe)) and (scene.get("aspect") or "16:9") == "9:16"
    runs = {}
    objs = [o for o in scene.get("objs") or [] if o.get("kind") not in PASS]
    pairs = [(b, a) if _rank(b) < _rank(a) else (a, b)       # 訊息裡角色寫在前面、其次道具、佈景最後
             for i, a in enumerate(objs) for b in objs[i + 1:] if _pair_ok(a, b)]
    moving = {o["id"] for o in objs if o.get("keys") or o.get("pose_keys")}
    cam = _cam(scene)
    aspect = scene.get("aspect") or "16:9"
    ts = _times(scene.get("dur") or 5)
    static = {}
    open_, issues = {}, []

    def close(key, t_end):
        it = open_.pop(key)
        it["to"] = t_end
        if key[0] != "occluded" or runs.pop(key, 0) >= OCCL_MIN:
            issues.append(it)

    prev = 0.0
    for t in ts:
        cur = {}
        for o in objs:
            if o["id"] in moving:
                cur[o["id"]] = _shape(o, shots.sample(o, t), t)
            else:
                if o["id"] not in static:
                    static[o["id"]] = _shape(o, shots.sample(o, 0))
                cur[o["id"]] = static[o["id"]]
        hit = {}
        for a, b in pairs:
            if a["id"] not in moving and b["id"] not in moving and t > 0:
                continue                    # 兩件都不動：第 0 格量過就好
            d = _depth(cur[a["id"]], cur[b["id"]], obb)
            if d > TOL:
                hit[("overlap", a["id"], b["id"])] = d
        if cam:
            c = camera_path.sample_cam(cam, t)
            for o in objs:
                if o["kind"] != "char":
                    continue
                s = shots.sample(o, t)
                h = o["size"][1] * s["s"][1]
                if o.get("pose"):           # 有姿勢的角色：骨盆與頭的中心（坐、躺時高度不一樣）
                    ps = posing.parts_at(o, t)
                    R = _rot(s["r"])
                    pts = [[sum(R[i][j] * (a[j] * s["s"][j]) for j in range(3)) + s["p"][i] for i in range(3)]
                           for a in (posing.anchor(ps, "pelvis"), posing.anchor(ps, "head"))]
                else:
                    pts = ([s["p"][0], s["p"][1] + h * 0.24, s["p"][2]], [s["p"][0], s["p"][1] + h * 0.93, s["p"][2]])
                ins, xys = [], []
                for q in pts:
                    xy = camera_rigs.project(c, q, aspect)
                    xys.append(xy)
                    ins.append(bool(xy and abs(xy[0]) <= 1 and abs(xy[1]) <= 1))
                if safe and ins[1]:
                    z = zone_of(xys[1])
                    if z:
                        hit[("ui_zone", o["id"], z)] = 0.0
                if not any(ins):
                    hit[("off_frame", o["id"], "")] = 0.0
                elif occl:
                    if ins[1]:
                        who = _blocker(c, pts[1], o["id"], objs, cur)
                        if who is not None:
                            hit[("occluded", o["id"], who)] = 0.0
        for key in list(open_):
            if key not in hit and not (key[0] == "overlap" and key[1] not in moving and key[2] not in moving):
                close(key, prev)
        for key, d in hit.items():
            if key[0] == "occluded":
                runs[key] = runs.get(key, 0) + 1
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
        it["b_name"] = ZONE_NAMES[it["b"]] if it["kind"] == "ui_zone" else _label(by_id[it["b"]]) if it["b"] else ""
        if it["kind"] in ("off_frame", "occluded", "ui_zone"):
            del it["depth_cm"]
        it["text"] = message(it)
    issues.sort(key=lambda i: (i["from"], i["kind"], i["a"], i["b"]))
    return {"issues": issues, "frames": len(ts)}


def message(it):
    a, b = _jround(it["from"] * 10) / 10, _jround(it["to"] * 10) / 10      # 先自己進位：%.1f 遇到 0.25 會銀行家進位，跟 JS toFixed 不同
    span = "%.1f–%.1f 秒" % (a, b) if b > a else "%.1f 秒" % a
    if it["kind"] == "off_frame":
        return "「%s」在 %s 不在畫面裡" % (it["a_name"], span)
    if it["kind"] == "ui_zone":
        return "「%s」在 %s 臉落在%s，直式平台會蓋住" % (it["a_name"], span, it["b_name"])
    if it["kind"] == "occluded":
        return "「%s」在 %s 被「%s」擋住臉" % (it["a_name"], span, it["b_name"])
    return "「%s」和「%s」在 %s 重疊（最深 %d 公分）" % (it["a_name"], it["b_name"], span, it["depth_cm"])
