import json
import os
import re

TOPICS = ("index", "scene", "shots", "camera", "props")
SCHEMA_ID = "urn:iamdirector:schema:"
DIALECT_DEFAULT = "https://json-schema.org/draft/2020-12/schema"

class SpecError(ValueError):
    def __init__(self, code, kind, message):
        super().__init__(message)
        self.code, self.kind, self.message = code, kind, message

def on(env=None):
    return str((env if env is not None else os.environ).get("STUDIO_SCENE_SPEC", "off")).strip().lower() in ("on", "1", "true")

def lint_on(env=None):
    return str((env if env is not None else os.environ).get("STUDIO_PREVIS_LINT", "off")).strip().lower() in ("on", "1", "true")

def build_on(env=None):
    return str((env if env is not None else os.environ).get("STUDIO_PREVIS_BUILD", "off")).strip().lower() in ("on", "1", "true")

SAVE_KEY_RE = re.compile(r"^previs(-[0-9a-z]{1,8}|-none)?-[0-9a-z]{4,}$")

def _features():
    from filming import blockout_frames, camera_path, lights, placement, pose, prop_shapes
    return {"shape": prop_shapes.enabled(), "prims": prop_shapes.prims_on(), "placement": placement.enabled(),
            "pose": pose.enabled(), "lights": lights.enabled(), "cam2": camera_path.cam2_on(),
            "draft": blockout_frames.use_draft(), "build": build_on(),
            **({"follow": True} if camera_path.follow_on() else {})}

def _mods():
    from filming import camera_moves, scene, shots
    return scene, shots, camera_moves

def _num(lo, hi, desc=None):
    d = {"type": "number", "minimum": lo, "maximum": hi}
    if desc:
        d["description"] = desc
    return d

def _at(desc):
    return {"type": "array", "items": _num(-50, 50), "minItems": 2, "maxItems": 2, "description": desc}

def _size_cm():
    return {"type": "array", "items": _num(1, 6000), "minItems": 3, "maxItems": 3,
            "description": "[寬, 高, 深]（公分）；不給用預設尺寸"}

def _text(limit=40):
    return {"type": "string", "maxLength": limit}

def camera_schema():
    _s, _sh, cm = _mods()
    props = {"move": {"enum": list(cm.PREVIS), "default": "static"},
             "speed": {"enum": ["slow", "medium", "fast"]},
             "size": {"enum": list(cm.SIZES), "default": "ms"},
             "angle": {"enum": list(cm.ANGLES), "default": "eye"}}
    if _features()["cam2"]:
        from filming import camera_path
        props.update({"ease": {"enum": list(camera_path.EASES), "description": "運鏡緩動：io 慢進慢出、in 慢進、out 慢出、lin 等速"},
                      "seed": {"type": "integer", "minimum": 1, "maximum": 999999, "description": "手持晃動的亂數種子（同一個值逐格相同）"},
                      "shake": _num(0, 3, "手持晃動幅度（1＝預設）"),
                      "dof": {"type": "boolean", "description": "渲染時景深對焦主體"}})
    if _features().get("follow"):
        props.update({"follow": {"type": "string", "maxLength": 40, "description": "跟拍哪個角色（actors 的 name）：攝影機照運鏡走，視線一直對著他"},
                      "follow_smooth": _num(0, 0.9, "跟拍的平滑量：0 鎖死，越大轉得越慢越穩（預設 0.5）")})
    return {"type": "object", "additionalProperties": False, "properties": props}

def _ref(desc):
    return {"type": "string", "maxLength": 40, "description": desc + "：道具或佈景的 name，或 set[i]／props[i]（要在它前面出現）"}

def _place_props():
    return {"on": _ref("放在它上面（不給 at 就放正中央）"),
            "against": {"oneOf": [_ref("靠著它的正面"),
                                  {"type": "object", "additionalProperties": False, "required": ["ref"],
                                   "properties": {"ref": _ref("靠著它的正面"), "along_cm": _num(-3000, 3000, "沿著它左右偏移（公分）"),
                                                  "gap_cm": _num(0, 500, "離開幾公分")}}]},
            "repeat": {"type": "object", "additionalProperties": False, "required": ["n", "step_cm"],
                       "description": "排成一列（n 個，含自己；跟 circle 二選一）",
                       "properties": {"n": {"type": "integer", "minimum": 2, "maximum": 12},
                                      "step_cm": {"type": "array", "items": _num(-3000, 3000), "minItems": 2, "maxItems": 2,
                                                  "description": "每個之間 [dx, dz]（公分）"}}},
            "circle": {"type": "object", "additionalProperties": False, "required": ["n", "radius_cm"],
                       "description": "圍成一圈、都面向中心（n 個，含自己）",
                       "properties": {"n": {"type": "integer", "minimum": 3, "maximum": 12}, "radius_cm": _num(10, 3000),
                                      "center": _at("圓心 [x, z]（公尺；不給＝自己的位置）")}}}

def _shape_schema():
    from filming import prop_shapes
    part = {"type": "object", "additionalProperties": False, "required": ["shape", "size"],
            "properties": {"shape": {"enum": list(prop_shapes.shapes())},
                           "size": {"type": "array", "items": _num(0.5, 2000), "minItems": 3, "maxItems": 3, "description": "[寬, 高, 深]（公分）"},
                           "at": {"type": "array", "items": _num(-2000, 2000), "minItems": 3, "maxItems": 3, "description": "零件中心（公分，y 朝上）"},
                           "rot": {"type": "array", "items": _num(-360, 360), "minItems": 3, "maxItems": 3, "description": "度數（Euler XYZ）"},
                           "color": {"type": "string", "pattern": "^#[0-9a-fA-F]{6}$"}}}
    return {"type": "object", "additionalProperties": False, "required": ["parts"],
            "description": "用基本形狀組一個道具（腳印自動置中、底部貼地）",
            "properties": {"name": _text(), "height_cm": _num(1, 2000, "整個道具等比縮放到這個高度"),
                           "parts": {"type": "array", "items": part, "minItems": 1, "maxItems": prop_shapes.MAX_PARTS}}}

def scene_schema():
    sc, _sh, _cm = _mods()
    face = _num(-360, 360, "面向（度，繞 y 軸；0＝朝著預設攝影機）")
    f = _features()
    step = {"t": _num(0.05, 30, "秒（不超過 dur）"), "at": _at("走到哪"), "face": face}
    if f["cam2"]:
        from filming import camera_path
        step["ease"] = {"enum": list(camera_path.EASES), "default": "io", "description": "走到這一點的緩動"}
    actor = {"type": "object", "additionalProperties": False,
             "properties": {"name": _text(), "who": _text(), "height": _num(0.2, 3, "身高（公尺，預設 1.72）"),
                            "at": _at("地面位置 [x, z]（公尺）"), "face": face,
                            "path": {"type": "array", "maxItems": sc.MAX_PATH, "description": "走位：t 秒時走到 at；t 要遞增",
                                     "items": {"type": "object", "additionalProperties": False, "required": ["t", "at"],
                                               "properties": step}}}}
    if f["pose"]:
        from filming import pose
        actor["properties"].update({"pose": {"enum": list(pose.POSES), "description": "姿勢；sit 要給 on"},
                                    "on": _ref("坐、躺或站在它上面（搭配 pose）"),
                                    "seat_cm": _num(5, 300, "坐面離地高度（公分；不給照道具估）")})
    prop = {"type": "object", "additionalProperties": False, "required": ["preset"],
            "properties": {"preset": {"enum": list(sc.PROP_PRESETS)}, "name": _text(), "at": _at("地面位置 [x, z]（公尺）"),
                           "face": face, "size_cm": _size_cm()}}
    if f["placement"]:
        prop["properties"].update(_place_props())
    if f["shape"]:
        shaped = {"type": "object", "additionalProperties": False, "required": ["shape"],
                  "properties": {"shape": _shape_schema(), "name": _text(), "at": _at("地面位置 [x, z]（公尺）"), "face": face,
                                 **(_place_props() if f["placement"] else {})}}
        prop = {"oneOf": [prop, shaped]}
    piece = {"type": "object", "additionalProperties": False, "required": ["kind"],
             "properties": {"kind": {"enum": list(sc.SET_PIECES)}, "at": _at("地面位置 [x, z]（公尺）"), "face": face,
                            "size_cm": _size_cm()}}
    if f["placement"]:
        piece["properties"]["name"] = _text()
    props = {"version": {"const": sc.VERSION}, "dur": _num(1, 30, "秒（預設 5）"),
             "aspect": {"enum": list(sc.ASPECTS), "default": "16:9"},
             "actors": {"type": "array", "items": actor, "minItems": 1, "maxItems": sc.MAX_ACTORS},
             "props": {"type": "array", "items": prop, "maxItems": sc.MAX_PROPS},
             "set": {"type": "array", "items": piece, "maxItems": sc.MAX_SET, "description": "不給就只有地板"},
             "camera": camera_schema()}
    if f["lights"]:
        from filming import lights
        props["lights"] = {"type": "object", "additionalProperties": False, "required": ["preset"],
                           "properties": {"preset": {"enum": list(lights.NAMES)}, "az": _num(-360, 360, "主光方位（度）"),
                                          "intensity": _num(0, 3, "亮度倍數")}}
    assert set(props) - {"lights"} == set(sc.TOP), "scene.TOP 變了，這裡要跟著改"
    return {"$schema": DIALECT_DEFAULT, "$id": SCHEMA_ID + "scene",
            "title": "場景描述檔", "type": "object", "additionalProperties": False,
            "required": ["version", "actors"], "properties": props}

def shots_schema():
    _sc, sh, _cm = _mods()
    sc_schema = scene_schema()
    inner = {k: v for k, v in sc_schema.items() if not k.startswith("$")}
    return {"$schema": DIALECT_DEFAULT, "$id": SCHEMA_ID + "shots",
            "title": "鏡頭描述檔", "type": "object", "additionalProperties": False,
            "required": ["version", "scene", "shots"],
            "properties": {"version": {"const": sh.VERSION}, "scene": inner,
                           "shots": {"type": "array", "minItems": 1, "maxItems": sh.MAX_SHOTS,
                                     "items": {"type": "object", "additionalProperties": False,
                                               "required": ["key", "from", "to"],
                                               "properties": {"key": {"type": "string", "pattern": sh.KEY_RE.pattern},
                                                              "from": _num(0, 30, "場景時間軸上的秒數"),
                                                              "to": _num(0, 30, "to−from 要 %d–%d 秒" % (sh.SHOT_MIN, sh.SHOT_MAX)),
                                                              "camera": camera_schema()}}}}}

EXAMPLE = {"version": 1, "dur": 6, "aspect": "9:16",
           "actors": [{"name": "Max", "at": [0, 0], "face": 0, "path": [{"t": 3, "at": [1.2, 0.5]}]}],
           "props": [{"preset": "sofa", "at": [0, -1.2]}],
           "camera": {"move": "dolly_in", "speed": "slow", "size": "ms"}}

def spec(topic=None):
    topic = topic or "index"
    if topic not in TOPICS:
        raise SpecError(400, "bad_topic", "topic 只能是 %s" % "／".join(TOPICS))
    sc, sh, cm = _mods()
    if topic == "scene":
        return {"topic": topic, "schema": scene_schema()}
    if topic == "shots":
        return {"topic": topic, "schema": shots_schema()}
    if topic == "camera":
        return {"topic": topic, "moves": list(cm.PREVIS), "previs_cannot": sorted(k for k, v in cm.PREVIS.items() if v is None),
                "speeds": ["slow", "medium", "fast"], "sizes": list(cm.SIZES), "angles": list(cm.ANGLES)}
    if topic == "props":
        return {"topic": topic, "unit": "cm [寬, 高, 深]", "props": {k: list(v) for k, v in sc.PROP_PRESETS.items()},
                "set": {k: list(v) for k, v in sc.SET_PIECES.items()}}
    sizes = {t: len(json.dumps(spec(t), ensure_ascii=False)) for t in TOPICS if t != "index"}
    return {"topic": "index", "topics": {t: {"chars": n} for t, n in sizes.items()},
            "units": "公尺、秒、度；at＝地面 [x, z]，y 朝上", "limits": {"actors": sc.MAX_ACTORS, "props": sc.MAX_PROPS,
                                                                     "set": sc.MAX_SET, "path": sc.MAX_PATH, "shots": sh.MAX_SHOTS,
                                                                     "dur": [1, 30], "shot_len": [sh.SHOT_MIN, sh.SHOT_MAX]},
            "example": EXAMPLE, "check": "給 check＝描述檔，用送出時同一份驗證先驗一次",
            **_index_more()}

def _index_more():
    f = _features()
    if not any(f.values()):
        return {}
    out = {"features": f}
    if f["build"]:
        out["build"] = "給 build＝描述檔：驗、建場景、排攝影機、查碰撞與出畫，一次回 scene 與 warnings；加 save＝previs 鍵就存進那一鏡"
    return out

_ITEM = re.compile(r"^(set|props|actors)\[(\d+)\]")
_TOP_FIX = {"version": ("version", 1), "dur": ("dur", 5), "aspect": ("aspect", "16:9")}

def _stand_in(group, item):
    keep = {k: v for k, v in (item.items() if isinstance(item, dict) else ())
            if k in ("name", "who") and isinstance(v, str) and 0 < len(v) <= 40}
    base = {"set": {"kind": "box"}, "props": {"preset": "box"}, "actors": {}}[group]
    if group != "actors":
        keep.pop("who", None)
    return dict(base, at=[0, 0], **keep)

def lint(desc, compile_fn, error_cls, limit=40):
    import copy
    d = copy.deepcopy(desc)
    errors = []
    for _ in range(limit):
        try:
            compile_fn(d)
            return errors
        except error_cls as e:
            msg = str(e)
        if msg in errors:
            return errors
        errors.append(msg)
        m = _ITEM.match(msg)
        head = re.split(r"[ .：\[]", msg, 1)[0]
        if m and isinstance(d.get(m.group(1)), list) and int(m.group(2)) < len(d[m.group(1)]):
            g, i = m.group(1), int(m.group(2))
            d[g][i] = _stand_in(g, d[g][i])
        elif head in _TOP_FIX:
            k, v = _TOP_FIX[head]
            d[k] = v
        elif head == "camera":
            d.pop("camera", None)
        elif "不認得的欄位" in msg and msg.startswith("描述檔"):
            for k in [k for k in d if k not in compile_fn.__globals__.get("TOP", ())]:
                d.pop(k)
        else:
            return errors
    return errors

def _fail(desc, sc, e):
    out = {"ok": False, "error": str(e)}
    if lint_on():
        out["errors"] = lint(desc, sc.compile, sc.SceneError) or [str(e)]
    return out

def check(desc):
    sc, sh, _cm = _mods()
    if not isinstance(desc, dict):
        return {"ok": False, "error": "描述檔要是物件"}
    try:
        if "shots" in desc:
            out = sh.compile(desc)
            return {"ok": True, "kind": "shots", "dur": out["dur"], "shots": [s["key"] for s in out["shots"]],
                    "notes": [s["note"] for s in out["shots"] if s.get("note")]}
        out = sc.compile(desc)
        return {"ok": True, "kind": "scene", "dur": out["dur"], "objects": len(out["objs"]),
                "notes": [out["note"]] if out.get("note") else []}
    except sc.SceneError as e:
        return _fail(desc, sc, e) if "shots" not in desc else {"ok": False, "error": str(e)}
    except sh.ShotsError as e:
        return {"ok": False, "error": str(e)}

def build(desc):
    from filming import camera_path, clearance
    sc, _sh, _cm = _mods()
    if not isinstance(desc, dict):
        return {"ok": False, "error": "描述檔要是物件"}
    try:
        compiled = sc.compile(desc)
    except sc.SceneError as e:
        return _fail(desc, sc, e)
    note = compiled.pop("note", "")
    scene, path_note = camera_path.apply(compiled)
    scene.pop("blocking", None)
    notes = [t for t in (note, path_note) if t]
    issues = [it["text"] for it in clearance.check(scene)["issues"]]
    if lint_on():
        return {"ok": True, "scene": scene, "warnings": issues, "notes": notes, "objects": len(scene["objs"])}
    return {"ok": True, "scene": scene, "warnings": notes + issues, "objects": len(scene["objs"])}

def save_key(body):
    k = body.get("save")
    if k is None:
        return None
    if not isinstance(k, str) or len(k) > 32 or not SAVE_KEY_RE.match(k):
        raise SpecError(400, "bad_save", "save 要是這一鏡的預演鍵（previs-<專案>-<鏡頭 id>）")
    return k

def api(body, save=None):
    if not isinstance(body, dict):
        return 400, {"error": {"code": "bad_body", "message": "要給 JSON 物件"}}
    try:
        if "build" in body and build_on():
            key = save_key(body)
            out = build(body["build"])
            if out["ok"] and key:
                if save is None:
                    raise SpecError(501, "save_unavailable", "這裡不能存")
                save(key, out["scene"])
                out["saved"] = key
            return 200, out
        if "check" in body:
            return 200, check(body["check"])
        return 200, spec(body.get("topic"))
    except SpecError as e:
        return e.code, {"error": {"code": e.kind, "message": e.message}}
