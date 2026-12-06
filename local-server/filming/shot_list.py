import csv
import io
import os

FLAG = "STUDIO_PREVIS_SHOT_LIST"
FPS = 24
COLUMNS = ("no", "key", "start", "end", "start_f", "end_f", "frames", "dur", "size", "angle", "move", "rig", "chars", "warnings")

def enabled(env=None):
    return str((env if env is not None else os.environ).get(FLAG, "off")).strip().lower() in ("on", "1", "true")

def frame(sec):
    return int(round(sec * FPS))

def timecode(f):
    s, ff = divmod(int(f), FPS)
    m, ss = divmod(s, 60)
    h, mm = divmod(m, 60)
    return "%02d:%02d:%02d:%02d" % (h, mm, ss, ff)

def chars_in(scene, t):
    from . import camera_path, camera_rigs
    cam = camera_path.sample_cam(scene["cam"], t)
    out = []
    for o in scene["objs"]:
        if o.get("kind") != "char" or not o.get("name"):
            continue
        xy = camera_rigs.project(cam, camera_rigs._head_pt(o, t), scene.get("aspect"))
        if xy is not None and abs(xy[0]) <= 1 and abs(xy[1]) <= 1:
            out.append(o["name"])
    return out

def _move_name(written, internal):
    if isinstance(written, str) and written:
        return written
    from .camera_moves import PREVIS
    return next((k for k, v in PREVIS.items() if v == internal), internal)

def rows(shots_out, rigs, desc_shots):
    out = []
    for i, (s, r, ds) in enumerate(zip(shots_out, rigs, desc_shots)):
        sc = s["scene"]
        plan = sc["cam"].get("plan") or {}
        f0, f1 = frame(s["from"]), frame(s["to"])
        out.append({"no": i + 1, "key": s["key"], "start": timecode(f0), "end": timecode(f1),
                    "start_f": f0, "end_f": f1, "frames": f1 - f0, "dur": round(s["to"] - s["from"], 3),
                    "size": r["size"] if r else plan.get("size", "ms"), "angle": "eye" if r else plan.get("angle", "eye"),
                    "move": "static" if r else _move_name((ds.get("camera") or {}).get("move"), sc["cam"].get("move", "static")), "rig": r["type"] if r else "",
                    "chars": chars_in(sc, (s["to"] - s["from"]) / 2), "warnings": len(s.get("warnings") or [])})
    return out

def to_csv(rs):
    buf = io.StringIO()
    w = csv.writer(buf, lineterminator="\n")
    w.writerow(COLUMNS)
    for r in rs:
        w.writerow(["、".join(r[c]) if c == "chars" else r[c] for c in COLUMNS])
    return buf.getvalue()
