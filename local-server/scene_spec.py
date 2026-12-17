"""預演場景的規格自述（forma 參考研究 F2，開關 STUDIO_SCENE_SPEC，預設 off）。

Agent 寫場景描述檔（filming/scene.py）與鏡頭描述檔（filming/shots.py）時，規格以前只寫在 docstring 裡，
寫錯要等送出去才知道。這支把**同一份常數**（scene.TOP、PROP_PRESETS、SET_PIECES、MAX_*、ASPECTS、
camera_moves 的運鏡／景別／角度）輸出成 JSON Schema，照主題分段給（先拿目錄，要哪段再拿哪段，不一次吐完）：

    index   目錄：有哪些主題、每段多長、最小的範例（預設）
    scene   場景描述檔的 JSON Schema（draft 2020-12）
    shots   鏡頭描述檔的 JSON Schema（scene 那段嵌在裡面）
    camera  運鏡 id、速度、景別、角度，以及哪些運鏡預演做不到
    props   道具與佈景的預設尺寸（公分，寬×高×深）

預演的進階欄位（A2 shape、A7 擺放、A8 姿勢、A9 燈光、A10 運鏡進階）各有自己的開關：**開著的才寫進 schema**，
跟 scene.compile 認不認得同一個判斷；全部關著時 schema 與 index 跟以前逐字元相同（tests/test_previs_spec.py 守著）。

build（plan 3d-forma-blender A6，開關 STUDIO_PREVIS_BUILD，預設 off）：{build: 描述檔} 一次做完「驗 → 建場景 →
排攝影機路徑 → 碰撞與出畫」，回場景與 warnings；帶 save（previs 鍵）時由伺服器存進那一鏡（handler 做，這支不碰資料庫）。

check(desc) 用的是**送出時真正跑的那一份驗證**（scene.compile／shots.compile），不另寫一套：
回 {"ok": true, kind, 摘要} 或 {"ok": false, "error": 帶位置的訊息}。只算不寫、不花錢。

網頁（studio_admin）與桌面本機（studio_local）共用；只用標準庫＋filming（函式裡才 import）。
"""
import collections
import hashlib
import json
import os
import re
import threading

TOPICS = ("index", "scene", "shots", "camera", "props")
SCHEMA_ID = "urn:iamdirector:schema:"
# JSON Schema 的方言識別字（不是要連的網址，是規格版本的名字；*_DEFAULT 是 test_no_hardcoded_urls 允許的常數形狀）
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


SHOTS_BUILD_FLAG = "STUDIO_PREVIS_SHOTS_BUILD"


def shots_build_on(env=None):
    """D1：build 一次收多個鏡頭（鏡頭描述檔），鏡頭的 camera 可以帶 rig（過肩／反打／雙人鏡）。"""
    return str((env if env is not None else os.environ).get(SHOTS_BUILD_FLAG, "off")).strip().lower() in ("on", "1", "true")


# 預演的 KV 鍵（＝ui2 shotKey：previs＋專案後綴＋-sid）；build 的 save 只准寫這種鍵
SAVE_KEY_RE = re.compile(r"^previs(-[0-9a-z]{1,8}|-none)?-[0-9a-z]{4,}$")


def _features():
    """各進階欄位現在開著沒有（全部讀各自模組的 enabled，跟 scene.compile 同一個判斷）。"""
    from filming import blockout_frames, camera_path, clearance, hold, lights, placement, pose, prop_shapes
    return {"shape": prop_shapes.enabled(), "prims": prop_shapes.prims_on(), "placement": placement.enabled(),
            "pose": pose.enabled(), "lights": lights.enabled(), "cam2": camera_path.cam2_on(),
            "draft": blockout_frames.use_draft(), "build": build_on(),
            **({"follow": True} if camera_path.follow_on() else {}),
            **({"occlusion": True} if clearance.occlusion_on() else {}),
            **({"safe_zone": True} if clearance.safe_on() else {}),
            **({"hold": True} if hold.enabled() else {}),
            **({"pose_keys": True} if pose.keys_on() else {}),
            **({"look_at": True} if pose.enabled() and pose.look_on() else {}),
            **({"relate": True} if _relate_on() else {})}


def editor_flags():
    """伺服器開著、預演編輯器（previs/core.js）也要照做的開關 → 放進頁面 manifest 的鍵（網頁與桌面同一份）。
    關著時是空的：manifest 一個鍵都不多、頁面一字不差。編輯器跟 build 才會拍出同一個鏡頭。"""
    from filming import blockout_frames, board, camera_path, fix_hints, floor_plan
    return {**({"previs_frame_group": True} if camera_path.group_on() else {}),     # E8：自動取景只瞄主要那一群
            **({"previs_frame_fit": True} if camera_path.fit_on() else {}),       # E9：自動取景照人數拉寬
            **({"previs_fix_ui": True} if fix_hints.ui_on() else {}),            # F1：提醒旁邊一鍵修好
            **({"previs_board_ui": True} if board.ui_on() else {}),              # F2：整場分鏡板與下載
            **({"previs_plan_ui": True} if floor_plan.ui_on() else {}),          # F3：俯視、立面小視窗
            **({"previs_follow_ui": True} if camera_path.follow_ui_on() else {}),  # F4：運鏡選單多「跟拍」
            **({"previs_lock_ui": True} if blockout_frames.lock_ui_on() else {})}  # M7-0：用灰模當首尾幀


def _relate_on():
    from filming import relate
    return relate.enabled()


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


RIG_SCHEMA = {"type": "object", "additionalProperties": False, "required": ["type"],
              "description": "對準角色的固定機位：ots 越過 over 看 at；reverse 是那一支的反打；two_shot 讓 a、b 都入鏡",
              "properties": {"type": {"enum": ["ots", "reverse", "two_shot"]},
                             "over": {"type": "string", "maxLength": 40}, "at": {"type": "string", "maxLength": 40},
                             "a": {"type": "string", "maxLength": 40}, "b": {"type": "string", "maxLength": 40},
                             "t": {"type": "number", "minimum": 0, "description": "取角色在這一鏡第幾秒的位置（預設 0）"},
                             "side": {"enum": ["front", "back"], "default": "front"}}}


def camera_schema(rig=False):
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
    if rig:
        props["rig"] = RIG_SCHEMA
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
    if f.get("pose_keys"):
        from filming import pose
        step.update({"pose": {"enum": list(pose.POSES), "description": "到這一點時換成這個姿勢（前 0.5 秒慢慢換）；sit 要給 on"},
                     "on": _ref("坐、躺或站在它上面（搭配 pose；不給 at、face 就照它的位置與方向）")})
    actor = {"type": "object", "additionalProperties": False,
             "properties": {"name": _text(), "who": _text(), "height": _num(0.2, 3, "身高（公尺，預設 1.72）"),
                            "at": _at("地面位置 [x, z]（公尺）"), "face": face,
                            "path": {"type": "array", "maxItems": sc.MAX_PATH, "description": "走位：t 秒時走到 at；t 要遞增",
                                     "items": {"type": "object", "additionalProperties": False, "required": ["t"] if f.get("pose_keys") else ["t", "at"],
                                               "properties": step}}}}
    if f["pose"]:
        from filming import pose
        actor["properties"].update({"pose": {"enum": list(pose.POSES), "description": "姿勢；sit 要給 on"},
                                    "on": _ref("坐、躺或站在它上面（搭配 pose）"),
                                    "seat_cm": _num(5, 300, "坐面離地高度（公分；不給照道具估）")})
    if f.get("look_at"):
        actor["properties"]["look_at"] = dict(_text(), description="頭轉向看誰或看哪件東西（actors[i]、角色名稱、props[i]、set[i] 或道具名稱；頭最多左右轉 70 度）")
    if f.get("relate"):
        from filming import relate
        actor["properties"].update({
            "face_to": dict(_text(), description="身體面向誰或哪件東西（actors[i]、角色名稱、props[i]、set[i] 或道具名稱；跟 face 擇一；沒寫 face 的走位點也照著轉）"),
            "beside": {"type": "object", "additionalProperties": False, "required": ["ref"],
                       "description": "站在誰或哪件東西旁邊（跟 at 擇一；沒寫 face／face_to 時跟它面向同一邊）",
                       "properties": {"ref": dict(_text(), description="道具，或寫在前面的角色"),
                                      "side": {"enum": list(relate.SIDES), "default": "right", "description": "對 ref 自己的方向：front＝它面向的那一邊"},
                                      "gap": _num(0, relate.GAP_MAX, "兩個外框之間留多少公尺（預設 0.2）")}}})
    prop = {"type": "object", "additionalProperties": False, "required": ["preset"],
            "properties": {"preset": {"enum": list(sc.PROP_PRESETS)}, "name": _text(), "at": _at("地面位置 [x, z]（公尺）"),
                           "face": face, "size_cm": _size_cm()}}
    if f["placement"]:
        prop["properties"].update(_place_props())
    held = {"hold": dict(_text(), description="拿在誰手上（actors 的 name 或 who；不用給 at，也不能跟擺放一起用）"),
            "hand": {"enum": ["r", "l"], "default": "r", "description": "哪隻手"}} if f.get("hold") else {}
    prop["properties"].update(held)
    if f["shape"]:
        shaped = {"type": "object", "additionalProperties": False, "required": ["shape"],
                  "properties": {"shape": _shape_schema(), "name": _text(), "at": _at("地面位置 [x, z]（公尺）"), "face": face,
                                 **(_place_props() if f["placement"] else {}), **held}}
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
    assert set(props) - {"lights"} == set(sc.TOP), "scene.TOP 變了，這裡要跟著改"          # 漂移就在產生時炸，不靜靜少一欄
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
                                                              "camera": camera_schema(rig=shots_build_on()),
                                                              **_line_schema()}}}}}


def _line_schema():
    """E3（STUDIO_PREVIS_PACING）開著時鏡頭可以帶台詞（只拿來估這一鏡要多長）。"""
    from filming import pacing
    if not pacing.enabled():
        return {}
    return {"line": {"type": "string", "minLength": 1, "maxLength": pacing.LINE_MAX,
                     "description": "這一鏡的台詞；用來估要幾秒才唸得完（中文每秒 %d 字）" % pacing.CJK_RATE}}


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
    """有任何進階欄位開著才多這兩鍵（全部關著時 index 跟以前逐字元相同）。"""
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
    """拿掉一個寫錯的項目時放回去的替身：保留 name／who（別的項目可能參照它），其他用最簡單的合法值。"""
    keep = {k: v for k, v in (item.items() if isinstance(item, dict) else ())
            if k in ("name", "who") and isinstance(v, str) and 0 < len(v) <= 40}
    base = {"set": {"kind": "box"}, "props": {"preset": "box"}, "actors": {}}[group]
    if group != "actors":
        keep.pop("who", None)
    return dict(base, at=[0, 0], **keep)


def lint(desc, compile_fn, error_cls, limit=40):
    """plan 3d-forma-blender A6 驗收（STUDIO_PREVIS_LINT）：compile 一次只報第一個錯，Agent 有三個錯就要來回三次。
    這裡把報錯的那一項換成替身再編一次，直到編得過或分不出是哪一項，一次回全部的錯（照發現的順序）。
    只動自己的複本；回 [訊息, …]（空＝沒有錯）。"""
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
            return errors                       # 換了替身還是同一個錯：分不下去了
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
    """用送出時真正跑的驗證（scene.compile／shots.compile）驗描述檔。有 shots 欄位就當鏡頭描述檔。"""
    sc, sh, _cm = _mods()
    if not isinstance(desc, dict):
        return {"ok": False, "error": "描述檔要是物件"}
    try:
        if "shots" in desc:
            out = _shots_compile(desc)[0] if shots_build_on() else sh.compile(desc)
            return {"ok": True, "kind": "shots", "dur": out["dur"], "shots": [s["key"] for s in out["shots"]],
                    "notes": [s["note"] for s in out["shots"] if s.get("note")]}
        out = sc.compile(desc)
        return {"ok": True, "kind": "scene", "dur": out["dur"], "objects": len(out["objs"]),
                "notes": [out["note"]] if out.get("note") else []}
    except sc.SceneError as e:
        return _fail(desc, sc, e) if "shots" not in desc else {"ok": False, "error": str(e)}
    except sh.ShotsError as e:
        return {"ok": False, "error": str(e)}


RIG_SIZES = {"ots": ("cu", "mcu", "ms"), "reverse": ("cu", "mcu", "ms"), "two_shot": ("ms", "ws")}   # ＝camera_rigs 收的景別
RIG_DEFAULT_SIZE = {"ots": "mcu", "reverse": "mcu", "two_shot": "ms"}
RIG_NAMES = {"ots": ("over", "at"), "reverse": ("over", "at"), "two_shot": ("a", "b")}


def _rig_of(cam, where, ShotsError):
    """鏡頭 camera 裡的 rig → (給 scene.compile 的 camera, 正規化的 rig 或 None)。不合法拋 ShotsError。"""
    if not isinstance(cam, dict) or "rig" not in cam:
        return cam, None
    r = cam["rig"]
    w = where + ".camera.rig"
    if not isinstance(r, dict) or r.get("type") not in RIG_NAMES:
        raise ShotsError("%s.type 只能是 ots／reverse／two_shot" % w)
    names = RIG_NAMES[r["type"]]
    extra = set(r) - {"type", "t", "side"} - set(names)
    if extra:
        raise ShotsError("%s 不認得的欄位 %s" % (w, "、".join(sorted(extra))))
    for k in names:
        if not isinstance(r.get(k), str) or not r[k].strip():
            raise ShotsError("%s.%s 要是角色名字" % (w, k))
    if r[names[0]] == r[names[1]]:
        raise ShotsError("%s 的 %s 和 %s 要是兩個不同的角色" % ((w,) + names))
    t = r.get("t", 0)
    if isinstance(t, bool) or not isinstance(t, (int, float)) or t < 0:
        raise ShotsError("%s.t 要是 ≥0 的秒數（這一鏡裡的第幾秒）" % w)
    if r.get("side", "front") not in ("front", "back"):
        raise ShotsError("%s.side 只能是 front／back" % w)
    size = cam.get("size") or RIG_DEFAULT_SIZE[r["type"]]
    if size not in RIG_SIZES[r["type"]]:
        raise ShotsError("%s.camera.size：%s 只能配 %s" % (where, r["type"], "／".join(RIG_SIZES[r["type"]])))
    rest = {k: v for k, v in cam.items() if k != "rig"}
    rest["size"] = size
    return rest, dict(r, t=t, side=r.get("side", "front"), size=size)


def _shots_compile(desc):
    """D1：shots.compile，但鏡頭的 camera 可以帶 rig（先拿掉 rig 給 scene.compile 驗，rig 自己驗）。→ (compiled, rigs)。"""
    _sc, sh, _cm = _mods()
    if not isinstance(desc, dict) or not isinstance(desc.get("shots"), list):
        return sh.compile(desc), []
    from filming import pacing
    plain, rigs = [], []
    for i, s in enumerate(desc["shots"]):
        if isinstance(s, dict) and "line" in s and pacing.enabled():       # E3：台詞只拿來算節奏，scene.compile 不需要
            ln = s["line"]
            if not isinstance(ln, str) or not ln.strip() or len(ln) > pacing.LINE_MAX:
                raise sh.ShotsError("shots[%d].line 要是 1–%d 字的台詞" % (i, pacing.LINE_MAX))
            s = {k: v for k, v in s.items() if k != "line"}
        if isinstance(s, dict) and "camera" in s:
            cam, r = _rig_of(s["camera"], "shots[%d]" % i, sh.ShotsError)
            s = dict(s, camera=cam)
        else:
            r = None
        plain.append(s)
        rigs.append(r)
    out = sh.compile(dict(desc, shots=plain))
    names = {o.get("name") for o in (desc.get("scene") or {}).get("actors") or [] if isinstance(o, dict)}
    for i, r in enumerate(rigs):
        if r:
            missing = [r[k] for k in RIG_NAMES[r["type"]] if r[k] not in names]
            if missing:
                raise sh.ShotsError("shots[%d].camera.rig 找不到角色 %s（要是 actors 的 name）" % (i, "、".join(missing)))
    return out, rigs


def _rig_cam(scene, r):
    """照 rig 算這一鏡的固定機位 → (cam, notes)。"""
    from filming import camera_rigs
    spec = {"rig": "two_shot" if r["type"] == "two_shot" else "ots", "t": min(r["t"], scene["dur"]),
            "side": r["side"], "size": r["size"]}
    if r["type"] == "two_shot":
        spec.update(a=r["a"], b=r["b"])
    elif r["type"] == "ots":
        spec.update(over=r["over"], at=r["at"])
    else:                                            # 反打：越過 at 看 over（同一條 180 度線）
        spec.update(over=r["at"], at=r["over"])
    cam = camera_rigs.rig(scene, spec)
    return cam, cam.pop("notes", [])


def _full_scene(desc, sub):
    """整段時間軸的場景（物件照完整走位，攝影機留預設，每鏡的機位另外帶）。"""
    sc, _sh, _cm = _mods()
    full = sc.compile(dict(desc["scene"], camera={"move": "static"}))
    full.pop("note", None)
    full.pop("blocking", None)
    if sub is not None:
        full["subject_height"] = sub
    return full


# ── E1（STUDIO_PREVIS_LEAN）：build 回應瘦身 ──
# 總分基準（plan n45）全開時回應是全關的 19 倍：每次都整張附上立面圖、平面圖與整張接觸圖。forma 的預覽是要了才產。
# 開著時：圖只在 build 帶 views（["floor_plan", "elevation"]）點名時才附；接觸圖只留碰到、貼著、差一點的（DISJOINT 不列）。
LEAN_FLAG = "STUDIO_PREVIS_LEAN"
VIEW_NAMES = ("floor_plan", "elevation")


def lean_on(env=None):
    return str((env if env is not None else os.environ).get(LEAN_FLAG, "off")).strip().lower() in ("on", "1", "true")


def _want(views, name):
    """這張圖要不要附：沒開 E1 照舊（開關決定）；開著只附 views 點名的。"""
    return not lean_on() or name in (views or ())


class _ShotFail(Exception):
    pass


def _shot_scenes(desc):
    """D1：每鏡排好機位的場景 → (compiled, rigs, [(鏡頭, 場景, 說明)])；編不過 raise _ShotFail（訊息照原樣給使用者）。"""
    from filming import camera_path, camera_rigs
    _sc, sh, _cm = _mods()
    try:
        compiled, rigs = _shots_compile(desc)
    except sh.ShotsError as e:
        raise _ShotFail(str(e))
    sub = (desc.get("scene") or {}).get("subject_height")
    out = []
    for s, r in zip(compiled["shots"], rigs):
        scene = dict(s["scene"])
        if sub is not None and "subject_height" not in scene:
            scene["subject_height"] = sub
        notes = [s["note"]] if s.get("note") else []
        if r:
            try:
                cam, rig_notes = _rig_cam(scene, r)
            except camera_rigs.RigError as e:
                raise _ShotFail("%s.camera.rig %s" % (s["key"], e))
            scene = camera_rigs.place(scene, cam)
            notes += rig_notes
        else:
            scene, path_note = camera_path.apply(scene)
            if path_note:
                notes.append(path_note)
        scene.pop("blocking", None)
        out.append((s, scene, notes))
    return compiled, rigs, out


def _build_shots(desc, views=None):
    """D1（STUDIO_PREVIS_SHOTS_BUILD）：一次建好全部鏡頭。每鏡：有 rig 就放固定機位，沒有就照運鏡排路徑；各自做碰撞與出畫檢查。"""
    from filming import clearance, fix_hints
    try:
        compiled, rigs, scenes = _shot_scenes(desc)
    except _ShotFail as e:
        return {"ok": False, "error": str(e)}
    sub = (desc.get("scene") or {}).get("subject_height")
    shots_out, warnings, objects, found_all = [], [], 0, []
    for i, (s, scene, notes) in enumerate(scenes):
        found = clearance.check(scene)["issues"]
        issues = [it["text"] for it in found]
        found_all += [dict(it, text="%s：%s" % (s["key"], it["text"]), cam_path=["shots", i, "camera"],
                           actors_path=["scene", "actors"], me=(s["key"], it["kind"], it["a_name"], it["b_name"]))
                      for it in found]
        extra = dict(_contacts(scene, issues), **_views(scene, views))
        warnings += ["%s：%s" % (s["key"], t) for t in issues]
        objects = max(objects, len(scene["objs"]))
        shots_out.append(dict({"key": s["key"], "from": s["from"], "to": s["to"], "scene": scene,
                               "warnings": issues, "notes": notes}, **extra))
    out = {"ok": True, "kind": "shots", "dur": compiled["dur"], "aspect": compiled["aspect"],
           "shots": shots_out, "warnings": warnings, "objects": objects}
    from filming import blender
    if blender.blend_shots_on():    # D5（STUDIO_PREVIS_BLEND_SHOTS）：整段場景＋每鏡機位，原樣送 /api/previs-glb 就是多攝影機的 .glb
        out["timeline"] = {"scene": _full_scene(desc, sub),
                           "shots": [{"key": s["key"], "from": s["from"], "to": s["to"], "cam": s["scene"]["cam"]} for s in shots_out]}
        if blender.blend_track_on():    # E7（D5＋D7 都開）：每鏡的 Track To 對準誰——rig 用它看的那個角色，其他鏡用第一個角色
            for t, r in zip(out["timeline"]["shots"], rigs):
                if r:
                    t["aim"] = {"two_shot": r.get("b"), "ots": r.get("at"), "reverse": r.get("over")}.get(r["type"])
    from filming import pacing
    if pacing.enabled():            # E3（STUDIO_PREVIS_PACING）：空檔、只重疊一半、台詞唸不完、沒拍到頭尾
        out["pacing"] = pacing.check([{"key": s["key"], "from": s["from"], "to": s["to"], "line": d.get("line")}
                                      for s, d in zip(shots_out, desc["shots"])], compiled["dur"])
        out["warnings"] = out["warnings"] + [p["text"] for p in out["pacing"]]
    if _board_on() and _want(views, "board"):    # E4（STUDIO_PREVIS_BOARD）：一張 SVG 看整場，每鏡一格
        from filming import board, shot_list as sl
        out["board"] = board.svg(shots_out, compiled["aspect"], sl.rows(shots_out, rigs, desc["shots"]), _move_names())
    from filming import shot_list
    if shot_list.enabled():         # E2（STUDIO_PREVIS_SHOT_LIST）：一鏡一列的鏡頭清單（shot_list.to_csv 轉 CSV）
        out["shot_list"] = shot_list.rows(shots_out, rigs, desc["shots"])
    from filming import edl
    if edl.enabled():               # E6（STUDIO_PREVIS_EDL）：CMX3600 剪輯表，一鏡一個事件
        out["edl"] = edl.cmx3600(shots_out)
    from filming import axis_lint
    if axis_lint.enabled():         # D2（STUDIO_PREVIS_AXIS_LINT）：相鄰兩鏡跳到兩人連線另一側就提醒
        out["axis"] = axis_lint.jumps(shots_out)
        out["warnings"] = warnings + [j["text"] for j in out["axis"]]
    if fix_hints.enabled():         # E10b（STUDIO_PREVIS_FIX_HINTS）：每鏡的遮擋與安全框也附修法；角色一挪每鏡都變，所以整份一起重驗
        fixes = fix_hints.suggest(desc, found_all, _shots_issue_keys)
        if fixes:
            out["fixes"] = fixes
    return out


def _shots_issue_keys(desc):
    """E10b：多鏡頭描述檔所有鏡頭的提醒鍵（鏡頭代號＋種類＋誰；接觸與跳軸去掉數字）。編不過回 None。"""
    from filming import axis_lint, clearance
    try:
        _c, _r, scenes = _shot_scenes(desc)
    except _ShotFail:
        return None
    keys = set()
    for s, scene, _n in scenes:
        found = clearance.check(scene)["issues"]
        texts = [it["text"] for it in found]
        _contacts(scene, texts)
        keys |= {(s["key"], it["kind"], it["a_name"], it["b_name"]) for it in found}
        keys |= {(s["key"], "contact", re.sub(r"[0-9.–]+", "#", t)) for t in texts[len(found):]}
    if axis_lint.enabled():
        keys |= {("axis", re.sub(r"[0-9.–]+", "#", j["text"])) for j in axis_lint.jumps(
            [{"key": s["key"], "from": s["from"], "to": s["to"], "scene": scene} for s, scene, _n in scenes])}
    return keys


def _move_names():
    """分鏡板格子上的運鏡中文名（filming 不 import 根目錄的模組，由這裡給）。"""
    try:
        import shot_controls
    except ImportError:              # 桌面版的子集沒有這支時照代號寫
        return {}
    return {k: v[1] for k, v in shot_controls.MOVES.items()}


def _board_on():
    from filming import board
    return board.enabled()


def _contacts(scene, issues):
    """D3（STUDIO_PREVIS_CONTACT）：接觸圖＋道具懸空／沉進去；擦身與懸空的提醒接在 issues 後面（就地加）。關著回 {}。"""
    from filming import contacts
    if not contacts.enabled():
        return {}
    g = contacts.graph(scene)
    issues += contacts.warnings(scene, g)
    if lean_on():
        g = [e for e in g if e["class"] != "DISJOINT"]
    return {"contacts": g, "support": contacts.support(scene)}


def _views(scene, views=None):
    """D6（STUDIO_PREVIS_ELEVATION）：前視、側視立面圖（第 0 秒）。關著回 {}。"""
    from filming import floor_plan
    if not floor_plan.elevation_on() or not _want(views, "elevation"):
        return {}
    return {"elevation": {v: floor_plan.elevation(scene, v) for v in floor_plan.VIEWS}}


def build(desc, views=None):
    """一次做完：驗（scene.compile）→ 排攝影機路徑（camera_path.apply）→ 碰撞與出畫（clearance.check）。
    回 {"ok": true, scene, warnings, objects} 或 {"ok": false, error}。只算不寫。"""
    from filming import camera_path, clearance
    sc, _sh, _cm = _mods()
    if not isinstance(desc, dict):
        return {"ok": False, "error": "描述檔要是物件"}
    if "shots" in desc and shots_build_on():
        return _build_shots(desc, views)
    try:
        compiled = sc.compile(desc)
    except sc.SceneError as e:
        return _fail(desc, sc, e)
    note = compiled.pop("note", "")
    scene, path_note = camera_path.apply(compiled)
    scene.pop("blocking", None)
    notes = [t for t in (note, path_note) if t]
    found = clearance.check(scene)["issues"]
    issues = [it["text"] for it in found]
    extra = dict(_contacts(scene, issues), **_views(scene, views))
    from filming import fix_hints
    if fix_hints.enabled():         # E10（STUDIO_PREVIS_FIX_HINTS）：遮擋與安全框附修法，重驗過才給
        fixes = fix_hints.suggest(desc, found, _issue_keys)
        if fixes:
            extra["fixes"] = fixes
    if lint_on():       # 說明（運鏡怎麼做到的）跟要改的問題（穿模、出畫）分開：warnings 只放要改的
        out = {"ok": True, "scene": scene, "warnings": issues, "notes": notes, "objects": len(scene["objs"])}
    else:
        out = {"ok": True, "scene": scene, "warnings": notes + issues, "objects": len(scene["objs"])}
    out.update(extra)
    from filming import floor_plan
    if floor_plan.enabled() and _want(views, "floor_plan"):        # C6（STUDIO_PREVIS_FLOOR_PLAN）：俯視平面圖，MCP 與 /api 都從這裡拿
        out["floor_plan"] = floor_plan.svg(scene)
    return out


def _issue_keys(desc):
    """E10：這一版描述檔 build 出來的所有提醒 → 鍵的集合（碰撞、出畫、遮擋、安全框照種類與誰；接觸的提醒去掉數字）。編不過回 None。"""
    from filming import camera_path, clearance
    sc, _sh, _cm = _mods()
    try:
        compiled = sc.compile(desc)
    except sc.SceneError:
        return None
    compiled.pop("note", None)
    scene, _n = camera_path.apply(compiled)
    scene.pop("blocking", None)
    found = clearance.check(scene)["issues"]
    texts = [it["text"] for it in found]
    _contacts(scene, texts)
    return ({(it["kind"], it["a_name"], it["b_name"]) for it in found}
            | {("contact", re.sub(r"[0-9.–]+", "#", t)) for t in texts[len(found):]})


# ── D8（STUDIO_PREVIS_DELTA）：build 只回差異 ──
# forma 的回應以差異為主（沒變的物件只佔一行）。這裡：每次 build 回 rev（場景內容的雜湊），伺服器記住最近 SNAP_MAX 份；
# 下次帶 since＝上一次的 rev，就把 scene 換成 delta（變了或新增的物件整件給、其他只列 id；頂層欄位只給改過的）。
# 找不到 since（伺服器重開、被擠掉）就照舊回整份 scene，並帶 full＝true。apply_delta(舊場景, delta) 還原成新場景。
DELTA_FLAG = "STUDIO_PREVIS_DELTA"
SNAP_MAX = 64
REV_RE = re.compile(r"^[0-9a-f]{16}$")
_SNAPS = collections.OrderedDict()
_SNAP_LOCK = threading.Lock()


def delta_on(env=None):
    return str((env if env is not None else os.environ).get(DELTA_FLAG, "off")).strip().lower() in ("on", "1", "true")


def rev_of(scene):
    raw = json.dumps(scene, sort_keys=True, separators=(",", ":"), ensure_ascii=False).encode("utf-8")
    return hashlib.sha256(raw).hexdigest()[:16]


def _remember(rev, scene):
    with _SNAP_LOCK:
        _SNAPS[rev] = scene
        _SNAPS.move_to_end(rev)
        while len(_SNAPS) > SNAP_MAX:
            _SNAPS.popitem(last=False)


def _recall(rev):
    with _SNAP_LOCK:
        return _SNAPS.get(rev)


def diff(old, new):
    """舊場景 → 新場景的差異。"""
    before = {o["id"]: o for o in old.get("objs") or []}
    objs = {o["id"]: o for o in new["objs"] if before.get(o["id"]) != o}
    return {"ids": [o["id"] for o in new["objs"]], "objs": objs,
            "set": {k: v for k, v in new.items() if k != "objs" and old.get(k, object()) != v},
            "unset": sorted(k for k in old if k not in new),
            "unchanged": len(new["objs"]) - len(objs)}


CAM_BASE = {"p": [0, 1.55, 5], "look": [0, 1.2, 0], "mm": 35, "roll": 0}    # ＝scene.compile 給的預設機位


def _cam_from_plan(sc, cp):
    from filming import camera_path
    cam0 = {"move": cp["move"], "base": dict(CAM_BASE), "keys": [], "plan": cp["plan"]}
    return camera_path.apply(dict(sc, cam=cam0))[0]["cam"]


def apply_delta(old, d):
    """舊場景＋delta → 新場景（客戶端用；跟伺服器回整份時相同）。
    cam_plan：攝影機只給運鏡設定，路徑用同一支 camera_path.apply 照新場景重算（伺服器先試算過、確定一模一樣才這樣給）。"""
    sc = {k: v for k, v in old.items() if k != "objs" and k not in d["unset"]}
    sc.update(d["set"])
    by = {o["id"]: o for o in old.get("objs") or []}
    by.update(d["objs"])
    sc["objs"] = [by[i] for i in d["ids"]]
    if "cam_plan" in d:
        sc["cam"] = _cam_from_plan(sc, d["cam_plan"])
    return sc


def _delta(out, since):
    """build 的回應（單一場景）加 rev；since 對得上就把 scene 換成 delta。"""
    scene = out["scene"]
    rev = rev_of(scene)
    _remember(rev, scene)
    out = dict(out, rev=rev)
    if since is None:
        return out
    old = _recall(since)
    if old is None:
        return dict(out, full=True)
    d = diff(old, scene)
    cam = scene.get("cam") or {}
    if "cam" in d["set"] and isinstance(cam.get("plan"), dict):
        # 攝影機路徑是照場景算出來的（換一個人的位置整條都會變）：試算一次，重算得出一模一樣才只給運鏡設定
        slim = dict(d, set={k: v for k, v in d["set"].items() if k != "cam"}, cam_plan={"move": cam.get("move"), "plan": cam["plan"]})
        try:
            same = apply_delta(old, slim) == scene
        except (KeyError, TypeError, ValueError):
            same = False
        if same:
            d = slim
    out = {k: v for k, v in out.items() if k != "scene"}
    out.update(since=since, delta=d)
    return out


def save_key(body):
    """build 帶的 save：要是預演的鍵才收。回鍵或 None（沒帶）；格式不對拋 SpecError。"""
    k = body.get("save")
    if k is None:
        return None
    if not isinstance(k, str) or len(k) > 32 or not SAVE_KEY_RE.match(k):
        raise SpecError(400, "bad_save", "save 要是這一鏡的預演鍵（previs-<專案>-<鏡頭 id>）")
    return k


def api(body, save=None):
    """/api/scene-spec 的處理（網頁與桌面共用）：{topic} 拿規格、{check: 描述檔} 驗、{build: 描述檔} 建（開關開著才有）。
    save(key, scene)：伺服器那邊的寫入（build 帶 save 時才叫）。回 (status, obj)。"""
    if not isinstance(body, dict):
        return 400, {"error": {"code": "bad_body", "message": "要給 JSON 物件"}}
    try:
        if "build" in body and build_on():
            key = save_key(body)
            views = body.get("views") if lean_on() else None
            names = VIEW_NAMES + (("board",) if _board_on() else ())       # E4：分鏡板開著才多一種
            if views is not None and not (isinstance(views, list) and all(v in names for v in views)):
                raise SpecError(400, "bad_views", "views 只能列 " + "、".join(names))
            out = build(body["build"], views)
            if out["ok"] and key and out.get("kind") == "shots":
                raise SpecError(400, "bad_save", "多個鏡頭要一鏡一鏡存：save 只能配單一場景")
            if out["ok"] and key:
                if save is None:
                    raise SpecError(501, "save_unavailable", "這裡不能存")
                save(key, out["scene"])
                out["saved"] = key
            if delta_on() and out["ok"] and out.get("kind") != "shots":
                since = body.get("since")
                if since is not None and not (isinstance(since, str) and REV_RE.match(since)):
                    raise SpecError(400, "bad_since", "since 要是上一次 build 回的 rev")
                out = _delta(out, since)
            return 200, out
        if "check" in body:
            return 200, check(body["check"])
        return 200, spec(body.get("topic"))
    except SpecError as e:
        return e.code, {"error": {"code": e.kind, "message": e.message}}
