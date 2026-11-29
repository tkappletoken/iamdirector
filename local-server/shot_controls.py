import re

MOVES = {
    "static": ("static shot", "固定鏡頭"),
    "pan_left": ("pan left", "向左橫搖"), "pan_right": ("pan right", "向右橫搖"),
    "tilt_up": ("tilt up", "向上仰"), "tilt_down": ("tilt down", "向下俯"),
    "dolly_in": ("dolly in", "推近"), "dolly_out": ("dolly out", "拉遠"),
    "zoom_in": ("zoom in", "變焦推近"), "zoom_out": ("zoom out", "變焦拉遠"),
    "truck_left": ("truck left", "向左平移"), "truck_right": ("truck right", "向右平移"),
    "pedestal_up": ("pedestal up", "垂直上升"), "pedestal_down": ("pedestal down", "垂直下降"),
    "arc": ("arc shot around the subject", "弧形繞拍"),
    "tracking": ("tracking shot following the subject", "跟拍"),
    "handheld": ("handheld camera with slight natural shake", "手持"),
    "whip_pan": ("whip pan", "甩鏡"),
    "crane_up": ("crane up", "搖臂上升"), "crane_down": ("crane down", "搖臂下降"),
    "aerial": ("aerial drone shot", "空拍"),
    "tiny_planet": ("tiny planet 360-degree view", "小星球"),
    "orbit_360": ("360-degree orbit around the subject", "環繞一圈"),
    "bullet_time": ("bullet time, time frozen while the camera moves around the subject", "子彈時間"),
    "camera_roll": ("camera roll rotating around the lens axis", "鏡頭旋轉"),
    "dolly_zoom": ("dolly zoom (vertigo effect)", "滑動變焦"),
    "rack_focus": ("rack focus from foreground to background", "移焦"),
    "crash_zoom": ("crash zoom", "急推變焦"),
    "fpv_drone": ("FPV drone flying through the space", "穿越機"),
    "top_down_drop": ("top-down dive dropping toward the subject", "俯衝"),
    "bolt_cam": ("high-speed robotic arm bolt cam move", "高速機械臂"),
}
RARE = ("tiny_planet", "bullet_time", "bolt_cam")
SPEEDS = {"slow": "slow", "medium": "", "fast": "fast"}
TEXT_FIELDS = ("lens", "color", "light", "location", "sound", "style")
LABEL = {"lens": "Lens", "color": "Color", "light": "Light", "location": "Location", "sound": "Sound", "style": "Style"}
KEYS = ("camera_move", "speed", "direction", "end") + TEXT_FIELDS + ("allow_cuts",)
MAX_TEXT = 120
CONTINUOUS = "Single continuous shot from start to end."

class ControlsError(ValueError):
    def __init__(self, code):
        super().__init__(code)
        self.code = code

def _txt(v):
    s = re.sub(r"[\x00-\x1f\x7f]", " ", str(v or "")).strip()
    return re.sub(r"\s{2,}", " ", s)[:MAX_TEXT].rstrip(" .。")

def check(controls):
    if not isinstance(controls, dict):
        raise ControlsError("bad_controls")
    if set(controls) - set(KEYS):
        raise ControlsError("unknown_control")
    out = {}
    mv = controls.get("camera_move")
    if mv not in (None, ""):
        if not isinstance(mv, str) or mv not in MOVES:
            raise ControlsError("unknown_move")
        out["camera_move"] = mv
    sp = controls.get("speed")
    if sp not in (None, ""):
        if not isinstance(sp, str) or sp not in SPEEDS:
            raise ControlsError("bad_speed")
        out["speed"] = sp
    for k in ("direction", "end") + TEXT_FIELDS:
        t = _txt(controls.get(k))
        if t:
            out[k] = t
    if controls.get("allow_cuts") is True:
        out["allow_cuts"] = True
    return out

def camera_line(c):
    mv = c.get("camera_move")
    if not mv:
        return ""
    head = MOVES[mv][0]
    if mv != "static":
        sp = SPEEDS.get(c.get("speed") or "", "")
        head = (sp + " " if sp else "") + head
        if c.get("direction"):
            head += " " + c["direction"]
    line = "Camera: " + head
    if mv != "static" and c.get("end"):
        line += ", ending on " + c["end"] + " and then holding still"
    return line + "."

def apply(prompt, controls):
    c = check(controls)
    segs = [camera_line(c), str(prompt or "").strip()]
    for k in TEXT_FIELDS:
        if c.get(k):
            segs.append("%s: %s." % (LABEL[k], c[k]))
    if c.get("camera_move") and not c.get("allow_cuts"):
        segs.append(CONTINUOUS)
    warn = []
    if c.get("camera_move") in RARE:
        warn.append("rare_move")
    return re.sub(r"\s{2,}", " ", " ".join(s for s in segs if s)).strip(), warn

def catalog():
    return [{"id": k, "en": v[0], "zh": v[1], "rare": k in RARE} for k, v in MOVES.items()]

def director_catalog():
    return {"moves": catalog(), "speeds": list(SPEEDS), "text_fields": list(TEXT_FIELDS),
            "labels": dict(LABEL), "max_text": MAX_TEXT}

DC_KEYS = ("move", "speed", "direction", "end", "allow_cuts", "lens", "style", "color", "light", "location", "sound",
           "blocking", "perf", "by")
DC_BY = ("agent", "human")
DC_BLOCK_KEYS = ("name", "x", "depth", "facing", "tox", "todepth", "action")

def dc_clean(dc):
    if not isinstance(dc, dict):
        raise ValueError("dc 要是物件")
    extra = set(dc) - set(DC_KEYS)
    if extra:
        raise ValueError("不認得的欄位 %s" % "、".join(sorted(extra)))
    out = {}
    for k, v in dc.items():
        if k == "blocking":
            if not isinstance(v, list):
                raise ValueError("blocking 要是清單")
            rows = []
            for i, b in enumerate(v):
                if not isinstance(b, dict) or set(b) - set(DC_BLOCK_KEYS):
                    raise ValueError("blocking[%d] 只收 %s" % (i, "、".join(DC_BLOCK_KEYS)))
                rows.append({kk: vv for kk, vv in b.items() if vv not in (None, "")})
            v = rows
        elif k == "perf":
            if not isinstance(v, list) or not all(isinstance(p, dict) and set(p) <= {"name", "notes"} for p in v):
                raise ValueError("perf 要是 [{name, notes}]")
            v = [{"name": p.get("name"), "notes": "\n".join(p["notes"]) if isinstance(p.get("notes"), list) else p.get("notes")}
                 for p in v]
        elif k == "by":
            if v not in DC_BY:
                raise ValueError("by 只能是 %s" % "／".join(DC_BY))
        elif k == "allow_cuts":
            if not isinstance(v, bool):
                raise ValueError("allow_cuts 要是 true／false")
        elif v is not None and not isinstance(v, str):
            raise ValueError("%s 要是字串" % k)
        if v in (None, "", [], False):
            continue
        out[k] = v
    if not set(out) - {"by"}:
        raise ValueError("dc 是空的（要清掉請給 null）")
    return out

def dc_controls(dc):
    c = {"camera_move": dc.get("move"), "speed": dc.get("speed"), "direction": dc.get("direction"), "end": dc.get("end")}
    if dc.get("allow_cuts"):
        c["allow_cuts"] = True
    for k in ("lens", "style", "color", "light", "location", "sound"):
        c[k] = dc.get(k)
    return {k: v for k, v in c.items() if v not in (None, "")}

def dc_desc(dc):
    cam = {k: dc[k] for k in ("move", "speed", "direction", "end") if dc.get(k)}
    if dc.get("allow_cuts"):
        cam["allow_cuts"] = True
    blocking = []
    for b in dc.get("blocking") or []:
        one = {"name": b.get("name"), "at": {k: v for k, v in (("x", b.get("x")), ("depth", b.get("depth"))) if v}}
        if b.get("facing"):
            one["facing"] = b["facing"]
        to = {k: v for k, v in (("x", b.get("tox")), ("depth", b.get("todepth"))) if v}
        if to:
            one["to"] = to
        if b.get("action"):
            one["action"] = b["action"]
        blocking.append(one)
    perf = [{"name": p.get("name"), "notes": [n for n in str(p.get("notes") or "").split("\n") if n.strip()]}
            for p in dc.get("perf") or []]
    d = {"version": 1, "prompt": "x", "camera": cam, "blocking": blocking, "performance": perf}
    d.update({k: dc[k] for k in ("lens", "style", "color", "light", "location", "sound") if dc.get(k)})
    return d

def dirctl_preview(body):
    from filming import dir_controls
    try:
        out = dir_controls.compose(body if isinstance(body, dict) else {}, apply_controls=apply)
    except (dir_controls.DirControlsError, ControlsError) as e:
        return 400, {"error": str(e)}
    return 200, {"prompt": out["prompt"], "warnings": out["warnings"]}

def previs_rig(body):
    from filming import camera_rigs
    body = body if isinstance(body, dict) else {}
    scene, spec = body.get("scene"), body.get("spec")
    if not isinstance(scene, dict) or not isinstance(scene.get("objs"), list):
        return 400, {"error": "scene 要是 3D 預演的場景"}
    try:
        return 200, camera_rigs.rig(scene, spec)
    except (ValueError, KeyError, TypeError, IndexError) as e:
        return 400, {"error": str(e) or type(e).__name__}

def previs_from_dc(body):
    from filming import dir_controls as D
    body = body if isinstance(body, dict) else {}
    dur, aspect = body.get("dur", 5), body.get("aspect") or "16:9"
    if isinstance(dur, bool) or not isinstance(dur, (int, float)) or not 1 <= dur <= 30:
        return 400, {"error": "dur 是秒數（1–30）"}
    if not isinstance(aspect, str) or not re.match(r"^\d{1,2}:\d{1,2}$", aspect):
        return 400, {"error": "aspect 要像 16:9"}
    try:
        dc = dc_clean(body.get("dc"))
        if not dc.get("blocking"):
            return 400, {"error": "這一鏡的導演控制沒有站位（blocking）"}
        scene = D.to_scene(dc_desc(dc), dur=dur, aspect=aspect)
    except (ValueError, KeyError, TypeError) as e:
        return 400, {"error": str(e) or type(e).__name__}
    return 200, {"scene": scene}
