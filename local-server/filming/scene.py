import math

from . import camera_moves, camera_path, furniture, lights, placement, pose, prop_shapes

VERSION = 1
MAX_ACTORS, MAX_PROPS, MAX_SET, MAX_PATH = 8, 24, 8, 24
ASPECTS = ("16:9", "9:16", "1:1", "4:3", "3:4", "21:9")
KEY_HEX = ("#8b5cf6", "#22c55e", "#f97316", "#3b82f6", "#ef4444", "#eab308", "#ec4899", "#14b8a6")
PROP_PRESETS = {"chair": (45, 90, 48), "table": (120, 75, 70), "cafe": (70, 75, 70), "cup": (8, 10, 8), "phone": (7, 15, 1),
                "bag": (32, 26, 12), "door": (90, 210, 6), "sofa": (200, 85, 90), "bed": (150, 50, 200),
                "car": (180, 145, 450), "bike": (60, 105, 175), "umbrella": (100, 90, 100), "box": (40, 30, 30)}
SET_PIECES = {"floor": (1200, 2, 1200), "wall": (400, 300, 12), "box": (100, 100, 100), "cyl": (60, 100, 60),
              "ramp": (200, 60, 200)}
TOP = {"version", "dur", "aspect", "actors", "props", "set", "camera"}

class SceneError(ValueError):
    pass

def _num(v, where, lo, hi):
    if isinstance(v, bool) or not isinstance(v, (int, float)) or not lo <= v <= hi:
        raise SceneError("%s 要是 %s–%s 的數字" % (where, lo, hi))
    return round(float(v), 3)

def _at(v, where):
    if not isinstance(v, (list, tuple)) or len(v) != 2:
        raise SceneError("%s 要是 [x, z]（公尺）" % where)
    return [_num(v[0], where + "[0]", -50, 50), _num(v[1], where + "[1]", -50, 50)]

def _text(v, where, limit=40):
    if v is None:
        return ""
    if not isinstance(v, str) or len(v) > limit or any(ord(c) < 32 for c in v):
        raise SceneError("%s 要是最多 %d 字的文字" % (where, limit))
    return v

def _keys(d, allowed, where):
    if not isinstance(d, dict):
        raise SceneError("%s 要是物件" % where)
    extra = set(d) - allowed
    if extra:
        raise SceneError("%s 不認得的欄位 %s" % (where, "、".join(sorted(extra))))

def _id(prefix, i):
    return "%s%02d" % (prefix, i)

def compile(desc):
    _keys(desc, TOP | ({"lights"} if lights.enabled() else set()), "描述檔")
    if desc.get("version") != VERSION:
        raise SceneError("version 要是 %d" % VERSION)
    dur = _num(desc.get("dur", 5), "dur", 1, 30)
    aspect = desc.get("aspect", "16:9")
    if aspect not in ASPECTS:
        raise SceneError("aspect 只能是 %s" % "／".join(ASPECTS))
    objs = []
    place_on = placement.enabled()
    cam2 = camera_path.cam2_on()
    pose_on = pose.enabled()
    refs = {}
    for i, s in enumerate(desc.get("set") or [{"kind": "floor"}]):
        w = "set[%d]" % i
        _keys(s, {"kind", "at", "face", "size_cm", "name"} if place_on else {"kind", "at", "face", "size_cm"}, w)
        if s.get("kind") not in SET_PIECES:
            raise SceneError("%s.kind 只能是 %s" % (w, "／".join(SET_PIECES)))
        cm = s.get("size_cm") or SET_PIECES[s["kind"]]
        if not isinstance(cm, (list, tuple)) or len(cm) != 3:
            raise SceneError("%s.size_cm 要是 [寬, 高, 深]（公分）" % w)
        x, z = _at(s.get("at", [0, 0]), w + ".at")
        objs.append(_obj(_id("s", i), s["kind"], _text(s.get("name"), w + ".name") if place_on else "", "",
                         "#b9bdc3" if s["kind"] == "floor" else "#c9ccd1",
                         [_num(c, w + ".size_cm", 1, 6000) / 100 for c in cm], x, z, s.get("face", 0), w))
        if place_on or pose_on:
            refs[w] = objs[-1]
            if objs[-1]["name"]:
                refs.setdefault(objs[-1]["name"], objs[-1])
    if len(objs) > MAX_SET:
        raise SceneError("set 最多 %d 件" % MAX_SET)
    props = desc.get("props") or []
    if len(props) > MAX_PROPS:
        raise SceneError("props 最多 %d 個" % MAX_PROPS)
    shapes_on = prop_shapes.enabled()
    legs_on = furniture.enabled()
    for i, p in enumerate(props):
        w = "props[%d]" % i
        if shapes_on and isinstance(p, dict) and "shape" in p:
            _keys(p, {"shape", "name", "at", "face"} | (placement.KEYS if place_on else set()), w)
            try:
                sp = prop_shapes.normalize(p["shape"])
            except prop_shapes.PropError as e:
                raise SceneError("%s.shape：%s" % (w, e)) from None
            x, z = _at(p.get("at", [0, 0]), w + ".at")
            o = _obj(_id("p", i), "prop", _text(p.get("name") or sp["name"], w + ".name"), "", "#9ea3aa",
                     sp["size"], x, z, p.get("face", 0), w)
            o["parts"] = sp["parts"]
            objs.extend(_placed(o, p, refs, w) if place_on else _reg(o, refs, w, pose_on))
            continue
        _keys(p, {"preset", "name", "at", "face", "size_cm"} | (placement.KEYS if place_on else set()), w)
        if p.get("preset") not in PROP_PRESETS:
            raise SceneError("%s.preset 只能是 %s" % (w, "／".join(PROP_PRESETS)))
        cm = p.get("size_cm") or PROP_PRESETS[p["preset"]]
        if not isinstance(cm, (list, tuple)) or len(cm) != 3:
            raise SceneError("%s.size_cm 要是 [寬, 高, 深]（公分）" % w)
        x, z = _at(p.get("at", [0, 0]), w + ".at")
        o = _obj(_id("p", i), "prop", _text(p.get("name"), w + ".name"), "", "#9ea3aa",
                 [_num(c, w + ".size_cm", 1, 6000) / 100 for c in cm], x, z, p.get("face", 0), w)
        o["preset"] = p["preset"]
        if legs_on and p["preset"] in furniture.KINDS:
            o["parts"] = furniture.parts(p["preset"], o["size"])
        objs.extend(_placed(o, p, refs, w) if place_on else _reg(o, refs, w, pose_on))
    if sum(1 for o in objs if o["kind"] == "prop") > MAX_PROPS:
        raise SceneError("props 最多 %d 個（repeat／circle 展開後也算）" % MAX_PROPS)
    actors = desc.get("actors") or []
    if not 0 < len(actors) <= MAX_ACTORS:
        raise SceneError("actors 要有 1–%d 個角色" % MAX_ACTORS)
    for i, a in enumerate(actors):
        w = "actors[%d]" % i
        _keys(a, {"name", "who", "height", "at", "face", "path"} | ({"pose", "on", "seat_cm"} if pose_on else set()), w)
        h = _num(a.get("height", 1.72), w + ".height", 0.2, 3)
        x, z = _at(a.get("at", [0, 0]), w + ".at")
        o = _obj(_id("c", i), "char", _text(a.get("name"), w + ".name"), _text(a.get("who"), w + ".who"),
                 KEY_HEX[i % len(KEY_HEX)], [0.5, h, 0.3], x, z, a.get("face", 0), w)
        if pose_on:
            _pose(o, a, refs, w, h)
        path = a.get("path") or []
        if not isinstance(path, list) or len(path) > MAX_PATH:
            raise SceneError("%s.path 要是最多 %d 個點的陣列" % (w, MAX_PATH))
        if path:
            keys, last = [{"t": 0.0, "p": o["base"]["p"], "r": o["base"]["r"], "s": [1, 1, 1], "e": "io"}], 0.0
            for j, k in enumerate(path):
                wk = "%s.path[%d]" % (w, j)
                _keys(k, {"t", "at", "face"} | ({"ease"} if cam2 else set()), wk)
                t = _num(k.get("t"), wk + ".t", 0.05, dur)
                if t <= last:
                    raise SceneError("%s.t 要比前一個點晚" % wk)
                kx, kz = _at(k.get("at"), wk + ".at")
                face = _num(k.get("face", a.get("face", 0)), wk + ".face", -360, 360)
                e = k.get("ease", "io")
                if e not in camera_path.EASES:
                    raise SceneError("%s.ease 只能是 %s" % (wk, "／".join(camera_path.EASES)))
                keys.append({"t": t, "p": [kx, 0.0, kz], "r": [0.0, face, 0.0], "s": [1, 1, 1], "e": e})
                last = t
            o["keys"] = keys
        objs.append(o)
    cam = desc.get("camera") or {"move": "static"}
    fol_on = camera_path.follow_on()
    _keys(cam, {"move", "speed", "size", "angle"} | ({"ease", "seed", "shake", "dof"} if cam2 else set())
          | ({"follow", "follow_smooth"} if fol_on else set()), "camera")
    try:
        pc = camera_moves.previs_cam(cam.get("move", "static"), cam.get("speed"), cam.get("size", "ms"), cam.get("angle", "eye"))
    except camera_moves.MoveError as e:
        raise SceneError("camera：%s" % e) from None
    if pc and cam2:
        pc.update(_cam2(cam))
    if pc and fol_on:
        pc.update(_follow(cam, objs))
    note = "" if pc else "這個運鏡 3D 預演做不到，只寫進提示詞（%s）" % cam.get("move")
    out_lights = None
    if "lights" in desc:
        try:
            out_lights = lights.normalize(desc["lights"])
        except lights.LightsError as e:
            raise SceneError(str(e)) from None
    return {"v": VERSION, "dur": dur, "fps": 24, "aspect": aspect, "objs": objs,
            **({"lights": out_lights} if out_lights else {}),
            "cam": {"move": (pc or {}).get("move", "static"), "base": {"p": [0, 1.55, 5], "look": [0, 1.2, 0], "mm": 35, "roll": 0},
                    "keys": [], "plan": {k: v for k, v in (pc or {}).items() if k != "move"}},
            "note": note}

def _follow(cam, objs):
    if "follow" not in cam:
        if "follow_smooth" in cam:
            raise SceneError("camera.follow_smooth 要搭配 camera.follow")
        return {}
    who = cam["follow"]
    chars = [o for o in objs if o["kind"] == "char"]
    hit = next((o for o in chars if isinstance(who, str) and who and who in (o["name"], o["who"])), None)
    if hit is None:
        raise SceneError("camera.follow 找不到角色 %r（用 actors 的 name；有 %s）" % (who, "、".join(o["name"] or o["id"] for o in chars)))
    return {"follow": hit["id"], "follow_smooth": _num(cam.get("follow_smooth", 0.5), "camera.follow_smooth", 0, 0.9)}

def _cam2(cam):
    out = {}
    if "ease" in cam:
        if cam["ease"] not in camera_path.EASES:
            raise SceneError("camera.ease 只能是 %s" % "／".join(camera_path.EASES))
        out["ease"] = cam["ease"]
    if "seed" in cam:
        s = cam["seed"]
        if isinstance(s, bool) or not isinstance(s, int) or not 1 <= s <= 999999:
            raise SceneError("camera.seed 要是 1–999999 的整數")
        out["seed"] = s
    if "shake" in cam:
        out["shake"] = _num(cam["shake"], "camera.shake", 0, 3)
    if "dof" in cam:
        if not isinstance(cam["dof"], bool):
            raise SceneError("camera.dof 要是 true 或 false")
        if cam["dof"]:
            out["dof"] = True
    return out

SEAT_CM = {"chair": 45, "sofa": 42, "bed": 50, "box": 30}

def _reg(o, refs, w, on):
    if on:
        refs[w] = o
        if o["name"]:
            refs.setdefault(o["name"], o)
    return [o]

def _seat(t, a, w):
    if a.get("seat_cm") is not None:
        return _num(a["seat_cm"], w + ".seat_cm", 5, 300) / 100
    if t.get("preset") in SEAT_CM:
        return t["base"]["p"][1] + SEAT_CM[t["preset"]] / 100
    if t.get("parts"):
        tops = [q["at"][1] + q["size"][1] / 2 for q in t["parts"]]
        low = [v for v in tops if v <= t["size"][1] * 0.6]
        return t["base"]["p"][1] + (max(low) if low else max(tops))
    return placement.top(t)

def _pose(o, a, refs, w, h):
    if "pose" in a:
        if a["pose"] not in pose.POSES:
            raise SceneError("%s.pose 只能是 %s" % (w, "／".join(pose.POSES)))
        o["pose"] = a["pose"]
    elif "on" in a or "seat_cm" in a:
        raise SceneError("%s 的 on／seat_cm 要搭配 pose" % w)
    if "on" not in a:
        if o.get("pose") == "sit":
            raise SceneError("%s.pose 是 sit 時要給 on（坐在哪）" % w)
        return
    try:
        t = placement._ref(a["on"], refs, w + ".on")
    except placement.PlaceError as e:
        raise SceneError(str(e)) from None
    b = o["base"]
    if "at" not in a:
        b["p"][0], b["p"][2] = t["base"]["p"][0], t["base"]["p"][2]
    if "face" not in a:
        b["r"][1] = t["base"]["r"][1]
    surf = _seat(t, a, w)
    if o["pose"] == "sit":
        o["hip"] = round(surf + pose.SEG["thigh"][2] / 2 * max(0.3, h), 3)
        if furniture.enabled():
            rest = _table_rest(o, refs)
            if rest is not None:
                o["rest"] = rest
    else:
        b["p"][1] = round(surf if o["pose"] == "lie" else placement.top(t), 3)
    o["sit_on"] = t["id"]

REACH = (0.15, 0.3, 0.45)

def _table_rest(o, refs):
    b = o["base"]
    yaw = math.radians(b["r"][1])
    tables, seen = [], set()
    for t in refs.values():
        if id(t) not in seen and t.get("kind") == "prop" and t.get("preset") in furniture.TABLES:
            seen.add(id(t))
            tables.append(t)
    for r in REACH:
        hx, hz = b["p"][0] + r * math.sin(yaw), b["p"][2] + r * math.cos(yaw)
        for t in tables:
            tb = t["base"]
            a = math.radians(tb["r"][1])
            dx, dz = hx - tb["p"][0], hz - tb["p"][2]
            lx, lz = dx * math.cos(a) - dz * math.sin(a), dx * math.sin(a) + dz * math.cos(a)
            if abs(lx) <= t["size"][0] / 2 and abs(lz) <= t["size"][2] / 2:
                return round(tb["p"][1] + t["size"][1] - b["p"][1], 3)
    return None

def _placed(o, p, refs, w):
    try:
        out = placement.apply(o, p, refs, w)
    except placement.PlaceError as e:
        raise SceneError(str(e)) from None
    refs[w] = out[0]
    if out[0]["name"]:
        refs.setdefault(out[0]["name"], out[0])
    return out

def _obj(oid, kind, name, who, color, size, x, z, face, where):
    face = _num(face, where + ".face", -360, 360)
    return {"id": oid, "kind": kind, "name": name, "who": who, "preset": "", "color": color,
            "size": [round(v, 3) for v in size], "base": {"p": [x, 0.0, z], "r": [0.0, face, 0.0], "s": [1, 1, 1]},
            "keys": []}
