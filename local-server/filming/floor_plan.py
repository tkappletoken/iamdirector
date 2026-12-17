"""俯視平面圖（plan 3d-forma-blender_03503c C6；開關 STUDIO_PREVIS_FLOOR_PLAN，預設 off）。

Agent 建完場景原本只拿到文字 warnings，看不到誰站哪、攝影機拍到哪。這裡把場景畫成一張俯視的 SVG：
物件在地面上的範圍（跟碰撞檢查同一套多邊形，clearance._shape）、角色面向、走位軌跡、攝影機位置、
運鏡路徑與水平視角。做法參考 forma 直接出正交視圖、Blender 的俯視正交——程式是自己寫的。

    svg(scene)   compile／camera_path.apply 之後的場景 → SVG 字串（只用標準庫）
    enabled()    開關

座標：SVG 一個單位＝1 公分；世界 x → SVG x，世界 z → SVG y（攝影機預設在 +z，所以在圖的下方）。
每個圖形帶 data-id／data-kind／data-role，給程式解析用；<title> 是給人看的名稱。
scene_spec.build 開著時把它放在 floor_plan（MCP 與 /api 共用）。
"""
import math
import os
from xml.sax.saxutils import escape, quoteattr

from . import camera_path, camera_rigs, clearance, shots

FLAG = "STUDIO_PREVIS_FLOOR_PLAN"
PASS = ("floor",)
MARGIN = 50          # 圖邊留白（公分）
FACE_LEN = 0.45      # 角色面向箭頭長（公尺）
COLORS = {"char": "#d9822b", "prop": "#6b7280", "wall": "#374151", "box": "#4b5563", "cyl": "#4b5563", "ramp": "#9ca3af"}


UI_FLAG = "STUDIO_PREVIS_PLAN_UI"     # F3：預演編輯器的俯視／前／側小視窗（圖在 previs/core.js floorPlanSvg／elevationSvg，跟這支逐條一致）


def ui_on(env=None):
    return str((env if env is not None else os.environ).get(UI_FLAG, "off")).strip().lower() in ("on", "1", "true")


def enabled(env=None):
    env = os.environ if env is None else env
    return str(env.get(FLAG, "off")).strip().lower() == "on"


def _c(v):
    return "%g" % round(v * 100, 1)


def _pts(poly):
    return " ".join("%s,%s" % (_c(x), _c(z)) for x, z in poly)


def fov_edges(cam, t, aspect, length):
    """攝影機在 t 的位置與水平視角兩條邊的端點（xz，公尺）。"""
    c = camera_path.sample_cam(cam, t)
    p, look = c["p"], c["look"]
    fx, fz = look[0] - p[0], look[2] - p[2]
    n = math.hypot(fx, fz) or 1.0
    fx, fz = fx / n, fz / n
    h = math.atan(math.tan(math.radians(camera_path.vfov(c["mm"])) / 2) * camera_rigs._aspect(aspect))
    ends = []
    for s in (-1, 1):
        a = s * h
        ends.append((p[0] + (fx * math.cos(a) - fz * math.sin(a)) * length, p[2] + (fx * math.sin(a) + fz * math.cos(a)) * length))
    return (p[0], p[2]), ends


def svg(scene, t=0.0):
    """t：物件、面向、視角畫在第幾秒（F3 編輯器的小視窗跟著時間軸動；build 一律 0）；軌跡與運鏡路徑照整段。"""
    objs = [o for o in scene.get("objs") or [] if o.get("kind") not in PASS]
    ts = clearance._times(scene.get("dur") or 5)
    shapes, xs, zs = [], [], []

    def grow(pts):
        for x, z in pts:
            xs.append(x)
            zs.append(z)

    for o in objs:
        prisms, _u = clearance._shape(o, shots.sample(o, t), t)
        polys = [p["poly"] for p in prisms]
        for poly in polys:
            grow(poly)
        trail = [shots.sample(o, t)["p"] for t in ts] if o.get("keys") else []
        trail = [(q[0], q[2]) for q in trail]
        grow(trail)
        shapes.append((o, polys, trail))
    cam = scene.get("cam") or {}
    cam = cam if cam.get("base") else None
    fov = None
    if cam:
        c0 = camera_path.sample_cam(cam, t)
        far = max([math.hypot(x - c0["p"][0], z - c0["p"][2]) for x, z in zip(xs, zs)] or [3.0])
        fov = fov_edges(cam, t, scene.get("aspect") or "16:9", max(1.0, far + 0.3))
        cpath = [(q["p"][0], q["p"][2]) for q in (camera_path.sample_cam(cam, t) for t in ts)] if cam.get("keys") else []
        grow([fov[0]] + fov[1] + cpath)
    if not xs:
        xs, zs = [0.0], [0.0]
    x0, z0 = min(xs) * 100 - MARGIN, min(zs) * 100 - MARGIN
    w, h = max(xs) * 100 - x0 + MARGIN, max(zs) * 100 - z0 + MARGIN
    out = ['<svg xmlns="http://www.w3.org/2000/svg" viewBox="%g %g %g %g" data-unit="cm">' % (
        round(x0, 1), round(z0, 1), round(w, 1), round(h, 1))]
    out.append('<g data-role="objs" stroke="#111827" stroke-width="1.5">')
    for o, polys, _trail in shapes:
        name = clearance._label(o)
        out.append('<g data-id=%s data-kind=%s fill=%s fill-opacity="0.55"><title>%s</title>' % (
            quoteattr(o["id"]), quoteattr(o["kind"]), quoteattr(COLORS.get(o["kind"], "#6b7280")), escape(name)))
        for poly in polys:
            out.append('<polygon points="%s"/>' % _pts(poly))
        if o["kind"] == "char":
            s = shots.sample(o, t)
            b = math.radians(s["r"][1])
            tip = (s["p"][0] + math.sin(b) * FACE_LEN, s["p"][2] + math.cos(b) * FACE_LEN)
            out.append('<line data-role="face" x1="%s" y1="%s" x2="%s" y2="%s" stroke-width="3"/>' % (
                _c(s["p"][0]), _c(s["p"][2]), _c(tip[0]), _c(tip[1])))
        bx = [x for poly in polys for x, _z in poly] or [0.0]
        bz = [z for poly in polys for _x, z in poly] or [0.0]
        out.append('<text x="%s" y="%s" font-size="14" text-anchor="middle" stroke="none" fill="#111827">%s</text>' % (
            _c((min(bx) + max(bx)) / 2), _c(min(bz) - 0.06), escape(name)))
        out.append('</g>')
    out.append('</g><g data-role="paths" fill="none" stroke-dasharray="6 4" stroke-width="2">')
    for o, _polys, trail in shapes:
        if trail:
            out.append('<polyline data-id=%s stroke=%s points="%s"/>' % (
                quoteattr(o["id"]), quoteattr(COLORS.get(o["kind"], "#6b7280")), _pts(trail)))
    out.append('</g>')
    if fov:
        (cx, cz), (l, r) = fov
        out.append('<g data-role="camera" stroke="#2563eb" stroke-width="1.5"><title>攝影機</title>')
        out.append('<polygon data-role="fov" fill="#2563eb" fill-opacity="0.08" points="%s"/>' % _pts([(cx, cz), l, r]))
        if cpath:
            out.append('<polyline data-role="cam_path" fill="none" stroke-dasharray="4 3" points="%s"/>' % _pts(cpath))
        out.append('<circle data-role="cam" cx="%s" cy="%s" r="12" fill="#2563eb"/>' % (_c(cx), _c(cz)))
        out.append('</g>')
    out.append('</svg>')
    return "".join(out)


# ── D6（STUDIO_PREVIS_ELEVATION）：正交前視、側視立面圖 ──
# 俯視圖看不到高度：坐面、桌面、手上的道具、頭頂跟門框差多少。每塊零件是直立稜柱，正交投影到立面剛好是矩形
# （水平＝多邊形在那個方向的投影範圍，垂直＝高度區間），所以圖上量到的高度就是場景的值。做法參考 forma 的 front／quad 預覽
# 與標尺寸的 SVG、Blender 的前視／側視正交，程式是自己寫的。
#   front  從 +z（預設攝影機那一側）看向 −z：圖的橫軸＝世界 x
#   side   從 +x 看向 −x：圖的橫軸＝世界 −z（觀看者的右手邊）
# SVG 一個單位＝1 公分；圖的 y＝−高度（地面在 y＝0，往上是負的）。每件東西的 data-top 是頂端離地公分數。
ELEV_FLAG = "STUDIO_PREVIS_ELEVATION"
VIEWS = {"front": (1.0, 0.0), "side": (0.0, -1.0)}       # 橫軸方向 (x, z)


def elevation_on(env=None):
    env = os.environ if env is None else env
    return str(env.get(ELEV_FLAG, "off")).strip().lower() == "on"


def elevation(scene, view="front", t=0.0):
    if view not in VIEWS:
        raise ValueError("view 只能是 %s" % "／".join(VIEWS))
    ax, az = VIEWS[view]
    objs = [o for o in scene.get("objs") or [] if o.get("kind") not in PASS]
    items, us, ys = [], [0.0], [0.0]
    for o in objs:
        prisms, _u = clearance._shape(o, shots.sample(o, t), t)
        rects = []
        for p in prisms:
            proj = [x * ax + z * az for x, z in p["poly"]]
            rects.append((min(proj), max(proj), p["y"][0], p["y"][1]))
            us += [min(proj), max(proj)]
            ys += [p["y"][0], p["y"][1]]
        items.append((o, rects))
    cam = scene.get("cam") or {}
    cp = None
    if cam.get("base"):
        c = camera_path.sample_cam(cam, t)
        cp = (c["p"][0] * ax + c["p"][2] * az, c["p"][1])
        us.append(cp[0])
        ys.append(cp[1])
    u0, u1 = min(us) * 100 - MARGIN, max(us) * 100 + MARGIN
    top = max(ys) * 100 + MARGIN
    bottom = -min(ys) * 100 + MARGIN
    out = ['<svg xmlns="http://www.w3.org/2000/svg" viewBox="%g %g %g %g" data-unit="cm" data-view=%s>' % (
        round(u0, 1), round(-top, 1), round(u1 - u0, 1), round(top + bottom, 1), quoteattr(view))]
    out.append('<line data-role="ground" x1="%g" y1="0" x2="%g" y2="0" stroke="#9ca3af" stroke-width="2"/>' % (round(u0, 1), round(u1, 1)))
    out.append('<g data-role="objs" stroke="#111827" stroke-width="1.5">')
    for o, rects in items:
        if not rects:
            continue
        hi = max(r[3] for r in rects)
        name = clearance._label(o)
        out.append('<g data-id=%s data-kind=%s data-top="%s" fill=%s fill-opacity="0.55"><title>%s</title>' % (
            quoteattr(o["id"]), quoteattr(o["kind"]), _c(hi), quoteattr(COLORS.get(o["kind"], "#6b7280")), escape(name)))
        for a, b, y0, y1 in rects:
            out.append('<rect x="%s" y="%s" width="%s" height="%s"/>' % (_c(a), _c(-y1), _c(b - a), _c(y1 - y0)))
        mid = (min(r[0] for r in rects) + max(r[1] for r in rects)) / 2
        out.append('<text x="%s" y="%s" font-size="14" text-anchor="middle" stroke="none" fill="#111827">%s %s 公分</text>' % (
            _c(mid), _c(-hi - 0.04), escape(name), _c(hi)))
        out.append('</g>')
    out.append('</g>')
    if cp:
        out.append('<g data-role="camera" stroke="#2563eb"><title>攝影機</title>'
                   '<circle data-role="cam" cx="%s" cy="%s" r="10" fill="#2563eb" data-height="%s"/></g>' % (
                       _c(cp[0]), _c(-cp[1]), _c(cp[1])))
    out.append('</svg>')
    return "".join(out)
