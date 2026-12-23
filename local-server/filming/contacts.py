"""接觸圖與擦身、懸空提醒（plan 3d-forma-blender_03503c D3；開關 STUDIO_PREVIS_CONTACT）。

clearance 只報穿模（重疊超過 2 公分）。走位擦過家具（差幾公分）、杯子浮在桌面上、沉進桌面裡，它都不報。
這裡把每一對東西整段時間的最短距離量出來，分成四類（做法參考 forma 的 lint 接觸圖與 clearance(a, b)，程式是自己寫的）：

    INTERSECTING  重疊超過 TOL（2 公分）＝clearance 的 overlap
    CONTACT       相距 TOL 以內（貼著、碰到）
    NEAR_GAP      TOL 到 NEAR（10 公分）之間：差一點就撞到
    DISJOINT      NEAR 以上

形狀跟 clearance 同一套（每塊零件是直立稜柱：xz 凸多邊形＋一段高度）。兩個稜柱的最短距離
＝√(xz 多邊形距離² ＋ 高度區間距離²)，是精確解；重疊時距離是負的穿透深度（clearance._depth）。

    graph(scene)     → [{a, b, a_id, b_id, cm, t, class}]，cm＝整段最短距離（公分，重疊是負的），t＝最近的那一刻
    support(scene)   → [{id, name, kind: float|sink, cm}]：道具底部跟下面那個面差超過 TOL（地面算 y＝0；拿在手上的不算）
    warnings(scene)  → 給人看的提醒：有在動的那一對擦身（CONTACT／NEAR_GAP），道具懸空或沉進去
只用標準庫。
"""
import math
import os

from . import clearance as C
from . import shots

FLAG = "STUDIO_PREVIS_CONTACT"
TOL = C.TOL
NEAR = 0.10


def enabled(env=None):
    return str((env if env is not None else os.environ).get(FLAG, "off")).strip().lower() in ("on", "1", "true")


def classify(d):
    if d < -TOL:
        return "INTERSECTING"
    if d <= TOL:
        return "CONTACT"
    return "NEAR_GAP" if d < NEAR else "DISJOINT"


def _seg_d2(px, pz, ax, az, bx, bz):
    dx, dz = bx - ax, bz - az
    L = dx * dx + dz * dz
    u = 0.0 if L == 0 else max(0.0, min(1.0, ((px - ax) * dx + (pz - az) * dz) / L))
    qx, qz = ax + u * dx - px, az + u * dz - pz
    return qx * qx + qz * qz


def _poly_dist(a, b):
    """兩個凸多邊形在 xz 的最短距離（重疊回 0）。"""
    if C._sat(a, b) > 0:
        return 0.0
    best = math.inf
    for P, Q in ((a, b), (b, a)):
        n = len(Q)
        for px, pz in P:
            for i in range(n):
                best = min(best, _seg_d2(px, pz, Q[i][0], Q[i][1], Q[(i + 1) % n][0], Q[(i + 1) % n][1]))
    return math.sqrt(best)


def _bb_gap(u, v):
    gx = max(0.0, max(u[0], v[0]) - min(u[1], v[1]))
    gz = max(0.0, max(u[2], v[2]) - min(u[3], v[3]))
    return math.hypot(gx, gz)


def distance(A, B, obb=False, cap=math.inf):
    """兩件東西（clearance._shape 的 (稜柱串, 外框)）的有號最短距離（公尺，重疊時是負的穿透深度）。
    cap：已知的最小值，外框就比它遠的零件對不用算（結果 ≥cap 時回的值只保證 ≥cap）。"""
    dep = C._depth(A, B, obb)
    if dep > 0:
        return -dep
    (PA, ua), (PB, ub) = A, B
    if _bb_gap(ua, ub) >= cap:
        return cap
    best = cap
    for a in PA:
        for b in PB:
            dy = max(0.0, max(a["y"][0], b["y"][0]) - min(a["y"][1], b["y"][1]))
            if dy >= best or math.hypot(_bb_gap(a["bb"], b["bb"]), dy) >= best:
                continue
            best = min(best, math.hypot(_poly_dist(a["poly"], b["poly"]), dy))
    return best


def _objs(scene):
    return [o for o in scene.get("objs") or [] if o.get("kind") not in C.PASS]


def graph(scene, obb=None):
    obb = C.obb_on() if obb is None else bool(obb)
    objs = _objs(scene)
    pairs = [(b, a) if C._rank(b) < C._rank(a) else (a, b) for i, a in enumerate(objs) for b in objs[i + 1:] if C._pair_ok(a, b)]
    moving = {o["id"] for o in objs if o.get("keys") or o.get("pose_keys")}
    static = {}
    best = {}
    for t in C._times(scene.get("dur") or 5):
        cur = {}
        for o in objs:
            if o["id"] in moving:
                cur[o["id"]] = C._shape(o, shots.sample(o, t), t)
            else:
                if o["id"] not in static:
                    static[o["id"]] = C._shape(o, shots.sample(o, 0))
                cur[o["id"]] = static[o["id"]]
        for a, b in pairs:
            k = (a["id"], b["id"])
            if k in best and a["id"] not in moving and b["id"] not in moving:
                continue
            d = distance(cur[a["id"]], cur[b["id"]], obb, best[k][0] if k in best else math.inf)
            if k not in best or d < best[k][0]:
                best[k] = (d, t)
    out = []
    for a, b in pairs:
        d, t = best[(a["id"], b["id"])]
        out.append({"a": C._label(a), "b": C._label(b), "a_id": a["id"], "b_id": b["id"], "cm": round(d * 100, 1),
                    "t": t, "class": classify(d), "moving": a["id"] in moving or b["id"] in moving})
    return out


def support(scene):
    """道具懸空、沉進去（第 0 秒）。下面的面＝外框在這件道具底下、而且底部比它低的零件裡最高的頂面；都沒有就是地面 y＝0。"""
    objs = _objs(scene)
    over_ramp = [C._shape(o, shots.sample(o, 0)) for o in scene.get("objs") or [] if o.get("kind") == "ramp"]
    shapes = {o["id"]: C._shape(o, shots.sample(o, 0)) for o in objs}
    out = []
    for o in objs:
        if o["kind"] != "prop" or o.get("hold"):
            continue
        P, _u = shapes[o["id"]]
        bottom = min(p["y"][0] for p in P)
        if any(C._sat(p["poly"], q["poly"]) > 0 for p in P for r, _ in over_ramp for q in r):
            continue                         # 斜坡上：不判
        top = 0.0
        for q in objs:
            if q is o or q["kind"] == "char":
                continue
            for b in shapes[q["id"]][0]:
                if b["y"][0] < bottom - 1e-6 and any(C._sat(p["poly"], b["poly"]) > 0 for p in P):
                    top = max(top, b["y"][1])
        gap = bottom - top
        if abs(gap) > TOL:
            out.append({"id": o["id"], "name": C._label(o), "kind": "float" if gap > 0 else "sink", "cm": round(abs(gap) * 100, 1)})
    return out


def warnings(scene, g=None):
    g = graph(scene) if g is None else g
    out = []
    for e in g:
        if e["moving"] and e["class"] in ("CONTACT", "NEAR_GAP"):
            out.append("「%s」在 %.1f 秒擦過「%s」（最近 %.0f 公分）" % (e["a"], e["t"], e["b"], max(0.0, e["cm"])))
    for s in support(scene):
        out.append("「%s」%s %.0f 公分" % (s["name"], "浮在半空" if s["kind"] == "float" else "沉進下面的東西", s["cm"]))
    return out
