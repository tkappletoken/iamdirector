import math
import os
from xml.sax.saxutils import escape

from . import camera_path, camera_rigs, clearance
from .shots import sample

FLAG = "STUDIO_PREVIS_BOARD"
COLS = 4
PANEL_LONG = 240
GAP = 16
LABEL_H = 34
SKIP = ("floor", "ramp")
SIZE_NAMES = {"ecu": "大特寫", "cu": "特寫", "mcu": "近景", "ms": "中景", "ws": "全景", "ews": "大全景"}

UI_FLAG = "STUDIO_PREVIS_BOARD_UI"

def ui_on(env=None):
    return str((env if env is not None else os.environ).get(UI_FLAG, "off")).strip().lower() in ("on", "1", "true")

def enabled(env=None):
    return str((env if env is not None else os.environ).get(FLAG, "off")).strip().lower() in ("on", "1", "true")

def panel_px(aspect):
    a, _, b = str(aspect or "16:9").partition(":")
    try:
        r = float(a) / float(b)
    except (ValueError, ZeroDivisionError):
        r = 16 / 9
    return (PANEL_LONG, round(PANEL_LONG / r)) if r >= 1 else (round(PANEL_LONG * r), PANEL_LONG)

def to_px(xy, w, h):
    return ((xy[0] + 1) / 2 * w, (1 - xy[1]) / 2 * h)

def _boxes_world(o, t):
    s = sample(o, t)
    R = clearance._rot(s["r"])
    out = []
    for hx, hy, hz, c, rot in clearance._boxes(o, t):
        Q = clearance._rot(rot) if rot else None
        box = []
        for dx in (-hx, hx):
            for dy in (-hy, hy):
                for dz in (-hz, hz):
                    v = (dx, dy, dz)
                    if Q:
                        v = tuple(sum(Q[i][j] * v[j] for j in range(3)) for i in range(3))
                    loc = [(c[i] + v[i]) * s["s"][i] for i in range(3)]
                    box.append([sum(R[i][j] * loc[j] for j in range(3)) + s["p"][i] for i in range(3)])
        out.append(box)
    return out

def outline(o, cam, t, aspect, w, h):
    out = []
    for box in _boxes_world(o, t):
        pts = []
        for q in box:
            xy = camera_rigs.project(cam, q, aspect)
            if xy is None:
                break
            pts.append(to_px(xy, w, h))
        else:
            hull = clearance._hull(pts)
            if len(hull) >= 3:
                out.append(hull)
    return out

def unproject(cam, xy, depth, aspect):
    b = cam["base"] if "base" in cam else cam
    p, look = b["p"], b["look"]
    f = [look[i] - p[i] for i in range(3)]
    fl = math.sqrt(sum(v * v for v in f))
    f = [v / fl for v in f]
    r = [-f[2], 0.0, f[0]]
    rl = math.hypot(r[0], r[2]) or 1.0
    r = [v / rl for v in r]
    u = [r[1] * f[2] - r[2] * f[1], r[2] * f[0] - r[0] * f[2], r[0] * f[1] - r[1] * f[0]]
    tv = math.tan(math.radians(camera_path.vfov(b["mm"])) / 2)
    x1, y1 = xy[0] * tv * camera_rigs._aspect(aspect), xy[1] * tv
    roll = math.radians(b.get("roll") or 0)
    x, y = x1 * math.cos(roll) - y1 * math.sin(roll), x1 * math.sin(roll) + y1 * math.cos(roll)
    return [p[i] + depth * (f[i] + x * r[i] + y * u[i]) for i in range(3)]

def frame_quad(ref, cam, aspect, w, h):
    b = cam["base"] if "base" in cam else cam
    depth = math.sqrt(sum((b["look"][i] - b["p"][i]) ** 2 for i in range(3)))
    out = []
    for c in ((-1, 1), (1, 1), (1, -1), (-1, -1)):
        xy = camera_rigs.project(ref, unproject(cam, c, depth, aspect), aspect)
        if xy is None:
            return None
        out.append(to_px(xy, w, h))
    return out

def _arrow(a, b, color, attr, width=1.6):
    dx, dy = b[0] - a[0], b[1] - a[1]
    n = math.hypot(dx, dy) or 1.0
    ux, uy = dx / n, dy / n
    k = min(7.0, n / 2)
    tip = [b, (b[0] - k * ux + k * 0.5 * uy, b[1] - k * uy - k * 0.5 * ux), (b[0] - k * ux - k * 0.5 * uy, b[1] - k * uy + k * 0.5 * ux)]
    return ('<g %s data-x1="%.2f" data-y1="%.2f" data-x2="%.2f" data-y2="%.2f">'
            '<line x1="%.1f" y1="%.1f" x2="%.1f" y2="%.1f" stroke="%s" stroke-width="%s"/>%s</g>'
            % (attr, a[0], a[1], b[0], b[1], a[0], a[1], b[0], b[1], color, width,
               _poly(tip, 'fill="%s" stroke="none"' % color)))

MIN_ARROW = 4.0

def arrows(shot, aspect, w, h):
    sc = shot["scene"]
    dur = float(shot["to"]) - float(shot["from"])
    ref = camera_path.sample_cam(sc["cam"], dur / 2)
    parts = []
    c0, c1 = camera_path.sample_cam(sc["cam"], 0.0), camera_path.sample_cam(sc["cam"], dur)
    if c0 != c1:
        q0, q1 = frame_quad(ref, c0, aspect, w, h), frame_quad(ref, c1, aspect, w, h)
        for q, which, style in ((q0, "start", 'fill="none" stroke="#2563eb" stroke-width="1.2" stroke-dasharray="5 3"'),
                                (q1, "end", 'fill="none" stroke="#2563eb" stroke-width="1.6"')):
            if q:
                parts.append(_poly(q, style + ' data-cam="%s"' % which))
        if q0 and q1:
            m0 = (sum(p[0] for p in q0) / 4, sum(p[1] for p in q0) / 4)
            m1 = (sum(p[0] for p in q1) / 4, sum(p[1] for p in q1) / 4)
            if math.hypot(m1[0] - m0[0], m1[1] - m0[1]) >= MIN_ARROW:
                parts.append(_arrow(m0, m1, "#2563eb", 'data-cam="move"'))
    for o in sc["objs"]:
        if o.get("kind") != "char":
            continue
        a = camera_rigs.project(ref, camera_rigs._head_pt(o, 0.0), aspect)
        b = camera_rigs.project(ref, camera_rigs._head_pt(o, dur), aspect)
        if a is None or b is None:
            continue
        a, b = to_px(a, w, h), to_px(b, w, h)
        if math.hypot(b[0] - a[0], b[1] - a[1]) < MIN_ARROW:
            continue
        parts.append(_arrow(a, b, "#dc2626", 'data-arrow="%s"' % escape(o.get("name") or o["id"], {'"': "&quot;"})))
    return "".join(parts)

def _poly(pts, style):
    return '<polygon points="%s" %s/>' % (" ".join("%.1f,%.1f" % p for p in pts), style)

def _move_zh(move, names):
    return (names or {}).get(move, move)

def label(row, move_zh=None):
    size = SIZE_NAMES.get(row["size"], row["size"])
    return "%d　%s" % (row["no"], row["key"]), "%s · %s · %.1f 秒" % (size, _move_zh(row["move"], move_zh), row["dur"])

def panel(shot, aspect, w, h):
    sc = shot["scene"]
    dur = float(shot["to"]) - float(shot["from"])
    objs = [o for o in sc["objs"] if o.get("kind") not in SKIP]
    parts = []
    for t, style in ((0.0, 'fill="none" stroke="#94a3b8" stroke-opacity="0.45" stroke-dasharray="3 3"'),
                     (dur, 'fill="none" stroke="#94a3b8" stroke-opacity="0.45" stroke-dasharray="3 3"'),
                     (dur / 2, None)):
        cam = camera_path.sample_cam(sc["cam"], t)
        for o in objs:
            col = escape(o.get("color") or "#64748b", {'"': "&quot;"})
            st = style or ('fill="%s" fill-opacity="0.12" stroke="%s" stroke-width="1.4"' % (col, col) if o["kind"] == "char"
                           else 'fill="none" stroke="#475569" stroke-width="1"')
            parts += [_poly(hull, st) for hull in outline(o, cam, t, aspect, w, h)]
    cam = camera_path.sample_cam(sc["cam"], dur / 2)
    for o in objs:
        if o["kind"] != "char":
            continue
        xy = camera_rigs.project(cam, camera_rigs._head_pt(o, dur / 2), aspect)
        if xy is None:
            continue
        x, y = to_px(xy, w, h)
        parts.append('<circle cx="%.2f" cy="%.2f" r="3.5" fill="%s" data-key="%s" data-name="%s"/>'
                     % (x, y, escape(o.get("color") or "#64748b"), escape(shot["key"], {'"': "&quot;"}),
                        escape(o.get("name") or o["id"], {'"': "&quot;"})))
    return "".join(parts)

def svg(shots_out, aspect, rows, move_zh=None):
    w, h = panel_px(aspect)
    n = len(shots_out)
    cols = min(COLS, max(1, n))
    nrows = (n + cols - 1) // cols
    W = cols * w + (cols + 1) * GAP
    H = nrows * (h + LABEL_H) + (nrows + 1) * GAP
    out = ['<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 %d %d" width="%d" height="%d" '
           'font-family="sans-serif" font-size="12">' % (W, H, W, H),
           '<rect width="%d" height="%d" fill="#ffffff"/>' % (W, H)]
    for i, (shot, row) in enumerate(zip(shots_out, rows)):
        x0 = GAP + (i % cols) * (w + GAP)
        y0 = GAP + (i // cols) * (h + LABEL_H + GAP)
        out.append('<g transform="translate(%d %d)" data-panel="%s">' % (x0, y0, escape(shot["key"], {'"': "&quot;"})))
        out.append('<clipPath id="pv%d"><rect width="%d" height="%d"/></clipPath>' % (i, w, h))
        out.append('<rect width="%d" height="%d" fill="#f8fafc" stroke="#0f172a" stroke-width="1.2"/>' % (w, h))
        out.append('<g clip-path="url(#pv%d)">%s%s</g>' % (i, panel(shot, aspect, w, h), arrows(shot, aspect, w, h)))
        a, b = label(row, move_zh)
        out.append('<text x="2" y="%d" fill="#0f172a" font-weight="600">%s</text>' % (h + 15, escape(a)))
        out.append('<text x="2" y="%d" fill="#334155" font-size="11">%s</text>' % (h + 30, escape(b)))
        out.append("</g>")
    out.append("</svg>")
    return "".join(out)
