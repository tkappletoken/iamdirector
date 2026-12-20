"""整個 3D 預演場景匯出成 .glb（plan 3d-forma-blender_03503c A4；開關 STUDIO_PREVIS_GLB，預設 off）。

forma 匯出 glb／step／stl，Blender 能讀能寫一堆格式；我們的預演原本只出 mp4 與 PNG，使用者沒辦法把場景帶去別的工具接著做。
這裡把 previs v1 場景（物件、人偶、攝影機、關鍵影格）組成一個 glTF 2.0 二進位檔：

    export(scene) → bytes
      每件物件一個 node（位置、轉角、縮放＝base；有關鍵影格的每一格取樣成動畫，LINEAR）
        底下每個零件一個子 node＋mesh（人偶三塊或 A8 的 11 塊、A2 的形狀零件、佈景與預設道具的方盒）
      攝影機一個 node＋perspective camera（垂直視角＝core.js vfov、畫面比例＝scene.aspect），運鏡也取樣成動畫
      動畫一條 "previs"，每 1/24 秒一格，跟 Blender 路線（blender.prepare）同一組時間

姿態照 shots.sample、攝影機照 camera_path.sample_cam（都跟 core.js 逐格相同），座標不用換（glTF 也是 y 朝上、公尺）。
焦距變化（變焦、dolly zoom）glTF 核心規格沒辦法做動畫，只放第 0 格的視角，每一格的焦距寫在 camera node 的 extras.mm。
只用標準庫。
"""
import math
import os

from . import blender, camera_path, glb, pose, prop_shapes, shots

FLAG = "STUDIO_PREVIS_GLB"
FPS = 24
NEUTRAL = "#a7acb3"


def enabled(env=None):
    env = os.environ if env is None else env
    return str(env.get(FLAG, "off")).strip().lower() == "on"


def obj_parts(o):
    """物件自己座標系裡的零件（{shape, size, at, rot, color}，公尺）。"""
    w, h, d = o["size"]
    col = o.get("color") or NEUTRAL
    k = o["kind"]
    if pose.animated(o):
        # C7（STUDIO_PREVIS_POSE_EXPORT）：換姿勢的角色每塊以自己的中心為原點，位置與轉角交給子 node 的動畫
        return [dict(p, color=col) for p in pose.local_parts(o)]
    if k == "char" and o.get("pose"):
        return [dict(p, color=col) for p in pose.parts(h, o["pose"], o.get("hip"), o.get("rest"))]
    if k == "char":
        return [{"shape": "box", "size": [pw, ph, pd], "at": [0, y, 0], "rot": [0, 0, 0], "color": col}
                for _n, (pw, ph, pd), y in blender.figure_parts(h)]
    if k == "prop" and o.get("parts"):
        return [dict(p) for p in o["parts"]]
    if k == "floor":
        return [{"shape": "box", "size": [w, h, d], "at": [0, -h / 2, 0], "rot": [0, 0, 0], "color": col}]
    if k == "cyl":
        return [{"shape": "cyl", "size": [w, h, w], "at": [0, h / 2, 0], "rot": [0, 0, 0], "color": col}]
    if k == "ramp":
        return [{"shape": "wedge", "size": [w, h, d], "at": [0, h / 2, 0], "rot": [0, 0, 0], "color": col}]
    return [{"shape": "box", "size": [w, h, d], "at": [0, h / 2, 0], "rot": [0, 0, 0], "color": col}]


def _qmul(a, b):
    ax, ay, az, aw = a
    bx, by, bz, bw = b
    return (aw * bx + ax * bw + ay * bz - az * by, aw * by - ax * bz + ay * bw + az * bx,
            aw * bz + ax * by - ay * bx + az * bw, aw * bw - ax * bx - ay * by - az * bz)


def _axis(i, deg):
    h = math.radians(deg) / 2
    v = [0.0, 0.0, 0.0]
    v[i] = math.sin(h)
    return (v[0], v[1], v[2], math.cos(h))


def quat_xyz(r):
    """three 的 Euler XYZ（度）→ 四元數 (x, y, z, w)：R = Rx·Ry·Rz。"""
    return _qmul(_qmul(_axis(0, r[0]), _axis(1, r[1])), _axis(2, r[2]))


def _quat_m(m):
    """3×3 旋轉矩陣 → 四元數 (x, y, z, w)。"""
    tr = m[0][0] + m[1][1] + m[2][2]
    if tr > 0:
        s = 0.5 / math.sqrt(tr + 1)
        return ((m[2][1] - m[1][2]) * s, (m[0][2] - m[2][0]) * s, (m[1][0] - m[0][1]) * s, 0.25 / s)
    if m[0][0] > m[1][1] and m[0][0] > m[2][2]:
        s = 2 * math.sqrt(1 + m[0][0] - m[1][1] - m[2][2])
        return (0.25 * s, (m[0][1] + m[1][0]) / s, (m[0][2] + m[2][0]) / s, (m[2][1] - m[1][2]) / s)
    if m[1][1] > m[2][2]:
        s = 2 * math.sqrt(1 + m[1][1] - m[0][0] - m[2][2])
        return ((m[0][1] + m[1][0]) / s, 0.25 * s, (m[1][2] + m[2][1]) / s, (m[0][2] - m[2][0]) / s)
    s = 2 * math.sqrt(1 + m[2][2] - m[0][0] - m[1][1])
    return ((m[0][2] + m[2][0]) / s, (m[1][2] + m[2][1]) / s, 0.25 * s, (m[1][0] - m[0][1]) / s)


def cam_quat(c):
    """＝three 的 camera.lookAt(look)（up＝+y）再 rotateZ(roll)：鏡頭看 −z。"""
    z = [c["p"][i] - c["look"][i] for i in range(3)]
    zl = math.sqrt(sum(v * v for v in z)) or 1
    z = [v / zl for v in z]
    x = [z[2], 0.0, -z[0]]                                  # up × z
    xl = math.hypot(x[0], x[2]) or 1
    x = [v / xl for v in x]
    y = [z[1] * x[2] - z[2] * x[1], z[2] * x[0] - z[0] * x[2], z[0] * x[1] - z[1] * x[0]]
    m = [[x[0], y[0], z[0]], [x[1], y[1], z[1]], [x[2], y[2], z[2]]]
    q = _quat_m(m)
    return _qmul(q, _axis(2, c.get("roll") or 0)) if c.get("roll") else q


def _cont(qs):
    """相鄰兩格的四元數取同一側（LINEAR 內插才不會繞遠路）。"""
    out = [qs[0]]
    for q in qs[1:]:
        p = out[-1]
        out.append(q if sum(a * b for a, b in zip(p, q)) >= 0 else tuple(-v for v in q))
    return out


def _aspect(a):
    try:
        w, h = (int(x) for x in str(a or "16:9").split(":"))
        return w / h
    except (ValueError, ZeroDivisionError):
        return 16 / 9


BAD_SCENE = "場景不完整，重新開一次 3D 預演再下載"
BAD_OBJ = "場景裡有讀不懂的物件，重新開一次 3D 預演再下載"


MAX_OBJS, MAX_TOTAL_PARTS, MAX_KEYS, MAX_TOTAL_KEYS = 200, 600, 200, 600   # 工作量上限（網頁版登入就打得到：零件、關鍵影格不設限會被拿來灌 CPU）


def _finite(v):
    """整棵樹裡的數字都要是有限值（NaN／Infinity 會讓取樣與組檔出怪值）。"""
    if isinstance(v, float):
        return math.isfinite(v)
    if isinstance(v, dict):
        return all(_finite(x) for x in v.values())
    if isinstance(v, list):
        return all(_finite(x) for x in v)
    return True


def _within_limits(sc):
    """零件照 export 實際會建的算（obj_parts，跟組檔同一支）；關鍵影格每件 ≤ 200、整個場景（含攝影機）≤ 600。"""
    if not _finite(sc):
        return False
    parts_total, keys_total = 0, 0
    for o in sc["objs"]:
        if not isinstance(o, dict):
            return False
        parts = o.get("parts")
        if parts is not None and not (isinstance(parts, list) and len(parts) <= prop_shapes.MAX_PARTS):
            return False
        keys = o.get("keys")
        if keys is not None and not (isinstance(keys, list) and len(keys) <= MAX_KEYS):
            return False
        try:
            parts_total += len(obj_parts(o))
        except (KeyError, TypeError, ValueError, IndexError, AttributeError):
            return False
        pk = o.get("pose_keys") if pose.export_on() else None    # C7 開著才會照它逐格算
        if pk is not None and not (isinstance(pk, list) and len(pk) <= MAX_KEYS):
            return False
        keys_total += len(keys or []) + len(pk or [])
        if parts_total > MAX_TOTAL_PARTS:
            return False
    ck = sc["cam"].get("keys")
    if ck is not None and not (isinstance(ck, list) and len(ck) <= MAX_KEYS):
        return False
    return keys_total + len(ck or []) <= MAX_TOTAL_KEYS


def _shots_ok(v, sc):
    """D5 的 shots：1–12 鏡，key 是鏡頭代號、from／to 在場景長度內、cam 有 base 且關鍵影格在上限內。不合格回 None。"""
    if not (isinstance(v, list) and 0 < len(v) <= shots.MAX_SHOTS and _finite(v)):
        return None
    out, total = [], 0
    for sh in v:
        if not (isinstance(sh, dict) and isinstance(sh.get("key"), str) and shots.KEY_RE.match(sh["key"])
                and all(isinstance(sh.get(k), (int, float)) and not isinstance(sh.get(k), bool) for k in ("from", "to"))
                and 0 <= sh["from"] < sh["to"] <= sc["dur"] and isinstance(sh.get("cam"), dict)
                and isinstance(sh["cam"].get("base"), dict)):
            return None
        ck = sh["cam"].get("keys") or []
        if not isinstance(ck, list) or len(ck) > MAX_KEYS:
            return None
        total += len(ck)
        out.append({"key": sh["key"], "from": float(sh["from"]), "to": float(sh["to"]), "cam": sh["cam"]})
    return out if total <= MAX_TOTAL_KEYS else None


def respond(body):
    """/api/previs-glb 的共用處理（桌面本機與網頁版同一份）：{scene} → (200, bytes) 或 (400, {error})。
    先擋工作量（物件 ≤ 200、每件零件 ≤ 24、全場景零件 ≤ 600、關鍵影格 ≤ 200、數字都要有限），再組檔。"""
    sc = body.get("scene") if isinstance(body, dict) else None
    if not (isinstance(sc, dict) and isinstance(sc.get("objs"), list) and isinstance(sc.get("cam"), dict)
            and isinstance(sc.get("dur"), (int, float)) and 0 < sc["dur"] <= 60 and len(sc["objs"]) <= MAX_OBJS
            and _within_limits(sc)):
        return 400, {"error": BAD_SCENE}
    shots_ = None
    if isinstance(body, dict) and "shots" in body and blender.blend_shots_on():
        shots_ = _shots_ok(body["shots"], sc)
        if shots_ is None:
            return 400, {"error": BAD_SCENE}
    try:
        return 200, export(sc, shots_)
    except (KeyError, TypeError, ValueError, IndexError, ZeroDivisionError, AttributeError):
        return 400, {"error": BAD_OBJ}


def export(scene, shots_=None):
    """shots_（D5，STUDIO_PREVIS_BLEND_SHOTS）：[{key, from, to, cam}]——主攝影機 "shot" 改成剪好的那一條，
    另外每鏡一支攝影機 "shot-<key>"（整條時間軸都有動畫，鏡頭範圍外停在頭尾），extras.markers 記每鏡從第幾格開始、用哪一支。"""
    if "plan" in scene.get("cam", {}) and not scene["cam"].get("keys"):
        scene = camera_path.apply(scene)[0]
    frames = max(1, camera_path._jround(float(scene["dur"]) * FPS))
    ts = [i / FPS for i in range(frames)]
    W = glb.Writer()
    nodes, meshes, mats, mat_of, top = [], [], [], {}, []
    channels, samplers = [], []
    t_acc = W.accessor(ts, glb.FLOAT, "SCALAR", minmax=True) if frames > 1 else None

    def material(col):
        col = str(col or NEUTRAL).lower()
        if col not in mat_of:
            mat_of[col] = len(mats)
            mats.append({"name": col, "pbrMetallicRoughness": {"baseColorFactor": glb.srgb_to_linear(col),
                                                               "metallicFactor": 0.0, "roughnessFactor": 0.85}})
        return mat_of[col]

    def animate(node, path, values, typ):
        samplers.append({"input": t_acc, "output": W.accessor(values, glb.FLOAT, typ), "interpolation": "LINEAR"})
        channels.append({"sampler": len(samplers) - 1, "target": {"node": node, "path": path}})

    for o in scene["objs"]:
        kids = []
        tr = pose.part_tracks(o, ts, scene["objs"]) if pose.animated(o) else None
        for i, p in enumerate(obj_parts(o)):
            pos, nor, idx = prop_shapes.mesh(p)
            a_pos = W.accessor(pos, glb.FLOAT, "VEC3", glb.ARRAY_BUFFER, minmax=True)
            a_nor = W.accessor(nor, glb.FLOAT, "VEC3", glb.ARRAY_BUFFER)
            a_idx = W.accessor(idx, glb.USHORT if len(pos) < 65536 else glb.UINT, "SCALAR", glb.ELEMENT_ARRAY_BUFFER)
            meshes.append({"name": "%s_%d" % (o["id"], i), "primitives": [{"attributes": {"POSITION": a_pos, "NORMAL": a_nor},
                                                                         "indices": a_idx, "material": material(p.get("color")),
                                                                         "mode": 4}]})
            nodes.append({"name": "%s_%d" % (o["id"], i), "mesh": len(meshes) - 1})
            kids.append(len(nodes) - 1)
            if tr is not None:                     # C7：這一塊在角色座標系裡的位置與轉角，每一格一個值
                seq = tr[p["name"]]
                nodes[-1]["name"] = "%s_%s" % (o["id"], p["name"])
                nodes[-1]["translation"] = [float(v) for v in seq[0][0]]
                nodes[-1]["rotation"] = list(quat_xyz(seq[0][1]))
                if t_acc is not None:
                    animate(len(nodes) - 1, "translation", [tuple(a) for a, _r in seq], "VEC3")
                    animate(len(nodes) - 1, "rotation", _cont([quat_xyz(r) for _a, r in seq]), "VEC4")
        s0 = shots.sample(o, 0)
        node = {"name": o.get("name") or o["id"], "children": kids, "translation": [float(v) for v in s0["p"]],
                "rotation": list(quat_xyz(s0["r"])), "scale": [float(v) for v in s0["s"]],
                "extras": {"id": o["id"], "kind": o["kind"]}}
        nodes.append(node)
        ni = len(nodes) - 1
        top.append(ni)
        if o.get("keys") and t_acc is not None:
            ss = [shots.sample(o, t) for t in ts]
            animate(ni, "translation", [tuple(s["p"]) for s in ss], "VEC3")
            animate(ni, "rotation", _cont([quat_xyz(s["r"]) for s in ss]), "VEC4")
            animate(ni, "scale", [tuple(s["s"]) for s in ss], "VEC3")
    if shots_:
        cs = [blender.shot_cam(shots_[blender.cut_index(shots_, t)], t) for t in ts]
    else:
        cs = [camera_path.sample_cam(scene["cam"], t) for t in ts]
    cam = {"type": "perspective", "perspective": {"yfov": math.radians(camera_path.vfov(cs[0]["mm"])),
                                                  "aspectRatio": _aspect(scene.get("aspect")), "znear": 0.05, "zfar": 400.0}}
    nodes.append({"name": "shot", "camera": 0, "translation": [float(v) for v in cs[0]["p"]], "rotation": list(cam_quat(cs[0])),
                  "extras": {"mm": [round(c["mm"], 3) for c in cs]}})
    ci = len(nodes) - 1
    top.append(ci)
    if (scene["cam"].get("keys") or shots_) and t_acc is not None:
        animate(ci, "translation", [tuple(c["p"]) for c in cs], "VEC3")
        animate(ci, "rotation", _cont([cam_quat(c) for c in cs]), "VEC4")
    cams, markers = [cam], []
    for sh in shots_ or []:
        ss = [blender.shot_cam(sh, t) for t in ts]
        cams.append({"type": "perspective", "perspective": {"yfov": math.radians(camera_path.vfov(ss[0]["mm"])),
                                                            "aspectRatio": _aspect(scene.get("aspect")), "znear": 0.05, "zfar": 400.0}})
        name = "shot-%s" % sh["key"]
        nodes.append({"name": name, "camera": len(cams) - 1, "translation": [float(v) for v in ss[0]["p"]],
                      "rotation": list(cam_quat(ss[0])), "extras": {"mm": [round(c["mm"], 3) for c in ss]}})
        top.append(len(nodes) - 1)
        if t_acc is not None:
            animate(len(nodes) - 1, "translation", [tuple(c["p"]) for c in ss], "VEC3")
            animate(len(nodes) - 1, "rotation", _cont([cam_quat(c) for c in ss]), "VEC4")
        markers.append({"name": name, "frame": camera_path._jround(sh["from"] * FPS), "camera": len(nodes) - 1})
    doc = {"asset": {"version": "2.0", "generator": glb.GENERATOR}, "scene": 0,
           "scenes": [{"name": "previs", "nodes": top}], "nodes": nodes, "meshes": meshes, "materials": mats,
           "cameras": cams, "extras": {"fps": FPS, "frames": frames, "aspect": scene.get("aspect") or "16:9"}}
    if markers:
        doc["extras"]["markers"] = markers
    if channels:
        doc["animations"] = [{"name": "previs", "channels": channels, "samplers": samplers}]
    return W.pack(doc)
