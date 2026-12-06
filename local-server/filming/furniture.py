import os

FLAG = "STUDIO_PREVIS_TABLE_LEGS"
TABLES = ("table", "cafe")
KINDS = TABLES + ("chair",)
SEAT = 0.45
TOP = 0.04
LEG = 0.05
INSET = 0.04
COLOR = "#9ea3aa"

def enabled(env=None):
    env = os.environ if env is None else env
    return str(env.get(FLAG, "off")).strip().lower() == "on"

def _r(v):
    return round(v, 4) + 0.0

def _legs(w, d, lh, leg):
    ix = min(INSET, w * 0.1) + leg / 2
    iz = min(INSET, d * 0.1) + leg / 2
    return [{"shape": "box", "size": [_r(leg), _r(lh), _r(leg)],
             "at": [_r(sx * (w / 2 - ix)), _r(lh / 2), _r(sz * (d / 2 - iz))], "rot": [0, 0, 0], "color": COLOR}
            for sx, sz in ((-1, -1), (1, -1), (1, 1), (-1, 1))]

def parts(preset, size):
    if preset not in KINDS:
        return None
    w, h, d = (float(c) for c in size)
    if preset == "chair":
        s = min(SEAT, h)
        t = min(TOP, s * 0.3)
        leg = min(LEG, w * 0.2, d * 0.2)
        out = [{"shape": "box", "size": [_r(w), _r(t), _r(d)], "at": [0.0, _r(s - t / 2), 0.0], "rot": [0, 0, 0], "color": COLOR}]
        out += _legs(w, d, s - t, leg)
        if h - s > 0.01:
            bd = min(TOP, d * 0.2)
            out.append({"shape": "box", "size": [_r(w), _r(h - s), _r(bd)], "at": [0.0, _r(s + (h - s) / 2), _r(-(d / 2 - bd / 2))],
                        "rot": [0, 0, 0], "color": COLOR})
        return out
    t = min(TOP, h * 0.3)
    leg = min(LEG, w * 0.2, d * 0.2)
    out = [{"shape": "box", "size": [_r(w), _r(t), _r(d)], "at": [0.0, _r(h - t / 2), 0.0], "rot": [0, 0, 0], "color": COLOR}]
    return out + _legs(w, d, h - t, leg)
