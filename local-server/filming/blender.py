import json
import math
import os
import shutil
import subprocess

from . import blockout, camera_path, lights, pose, prop_shapes, shots

FPS = 24
APP = "/Applications/Blender.app/Contents/MacOS/Blender"
FIG = {"lower": (0.22, 0.48, 0.13), "upper": (0.27, 0.36, 0.15), "head": (0.14, 0.14, 0.14)}
GAP = 0.01

class BlenderError(RuntimeError):
    pass

def find(env=None):
    env = os.environ if env is None else env
    for p in (env.get("BLENDER"), shutil.which("blender"), APP):
        if p and os.path.isfile(p) and os.access(p, os.X_OK):
            return p
    return None

def figure_parts(height):
    H = max(0.3, float(height or 1.72))
    g = GAP * H
    lo, up, hd = [tuple(v * H for v in FIG[k]) for k in ("lower", "upper", "head")]
    y_lo = lo[1] / 2
    y_up = lo[1] + g + up[1] / 2
    y_hd = lo[1] + g + up[1] + g + hd[1] / 2
    return [("lower", lo, y_lo), ("upper", up, y_up), ("head", hd, y_hd)]

def to_b(p):
    return [p[0], -p[2], p[1]]

def _rot_b(r):
    return [math.radians(r[0]), math.radians(-r[2]), math.radians(r[1])]

def _mesh_part(p, color):
    pos, _n, idx = prop_shapes.mesh(p)
    return {"shape": "ramp", "verts": [to_b(v) for v in pos], "faces": [idx[i:i + 3] for i in range(0, len(idx), 3)], "color": color}

def _parts(o):
    w, h, d = o["size"]
    k = o["kind"]
    if k == "prop" and o.get("parts"):
        return [_mesh_part(p, p.get("color")) for p in o["parts"]]
    if k == "char" and o.get("pose"):
        return [_mesh_part(p, None) for p in pose.parts(h, o["pose"], o.get("hip"), o.get("rest"))]
    if k == "char":
        return [{"shape": "box", "size": [pw, pd, ph], "z": y} for _n, (pw, ph, pd), y in figure_parts(h)]
    if k == "floor":
        return [{"shape": "box", "size": [w, d, h], "z": -h / 2}]
    if k == "cyl":
        return [{"shape": "cyl", "size": [w, w, h], "z": h / 2}]
    if k == "ramp":
        vs = []
        for ze in (-w / 2, w / 2):
            for (sx, sy) in ((-d / 2, 0), (d / 2, 0), (d / 2, h)):
                vs.append(to_b([-ze, sy, sx]))
        return [{"shape": "ramp", "verts": vs, "faces": [[0, 1, 2], [3, 5, 4], [0, 3, 4, 1], [1, 4, 5, 2], [0, 2, 5, 3]]}]
    return [{"shape": "box", "size": [w, d, h], "z": h / 2}]

def _posed_parts(o, ts, objs=None):
    tr = pose.part_tracks(o, ts, objs)
    out = []
    for p in pose.local_parts(o):
        m = _mesh_part(p, None)
        m["track"] = [{"loc": to_b(at), "rot": _rot_b(rot)} for at, rot in tr[p["name"]]]
        out.append(m)
    return out

DRAFT = {"pct": 50, "step": 2, "eevee_samples": 4}

BLEND_SHOTS_FLAG = "STUDIO_PREVIS_BLEND_SHOTS"

def blend_shots_on(env=None):
    return str((env if env is not None else os.environ).get(BLEND_SHOTS_FLAG, "off")).strip().lower() in ("on", "1", "true")

def shot_cam(sh, t):
    local = min(max(t - sh["from"], 0.0), sh["to"] - sh["from"])
    return camera_path.sample_cam(sh["cam"], local)

def cut_index(shots_, t):
    started = [i for i, sh in enumerate(shots_) if sh["from"] <= t + 1e-9]
    if not started:
        return min(range(len(shots_)), key=lambda i: shots_[i]["from"])
    return max(started, key=lambda i: (shots_[i]["from"], i))

TRACK_FLAG = "STUDIO_PREVIS_BLEND_TRACK"

def blend_track_on(env=None):
    return str((env if env is not None else os.environ).get(TRACK_FLAG, "off")).strip().lower() in ("on", "1", "true")

def aim_track(scene, looks, ts, who=None):
    from .clearance import _rot
    chars = [o for o in scene["objs"] if o["kind"] == "char"]
    subj = next((o for o in chars if who is not None and o.get("name") == who), chars[0] if chars else None)
    if subj is None:
        return {"parent": None, "aim": [to_b(L) for L in looks]}
    aim = []
    for t, L in zip(ts, looks):
        s = shots.sample(subj, t)
        R = _rot(s["r"])
        d = [L[i] - s["p"][i] for i in range(3)]
        loc = [sum(R[j][i] * d[j] for j in range(3)) / (s["s"][i] or 1.0) for i in range(3)]
        aim.append(to_b(loc))
    return {"parent": subj["id"], "aim": aim}

def _cam_rec(c):
    return {"loc": to_b(c["p"]), "look": to_b(c["look"]), "mm": c["mm"], "roll": c["roll"]}

def prepare(scene, draft=False, shots_=None):
    if "plan" in scene.get("cam", {}) and not scene["cam"].get("keys"):
        scene = camera_path.apply(scene)[0]
    size = blockout.export_size(scene.get("aspect"))
    frames = max(1, camera_path._jround(float(scene["dur"]) * FPS))
    ts = [i / FPS for i in range(frames)]
    objs = []
    for o in scene["objs"]:
        moving = bool(o.get("keys"))
        track = []
        for t in (ts if moving else ts[:1]):
            s = shots.sample(o, t)
            track.append({"loc": to_b(s["p"]), "rot": _rot_b(s["r"]), "scale": [s["s"][0], s["s"][2], s["s"][1]]})
        objs.append({"id": o["id"], "kind": o["kind"], "color": o.get("color") or "#a7acb3",
                     "parts": _posed_parts(o, ts, scene["objs"]) if pose.animated(o) else _parts(o), "track": track})
    cam = []
    for t in ts:
        if shots_:
            c = shot_cam(shots_[cut_index(shots_, t)], t)
        else:
            c = camera_path.sample_cam(scene["cam"], t)
        cam.append(_cam_rec(c))
    far = 1.0
    for o in objs:
        for tr in o["track"][:1]:
            for c in (cam[0], cam[-1]):
                far = max(far, math.dist(tr["loc"], c["loc"]))
    out = {"w": size["w"], "h": size["h"], "fps": FPS, "frames": frames, "objs": objs, "cam": cam,
           "depth": {"near": 0.1, "far": round(far * 1.5, 3)}}
    if scene.get("lights"):
        L = lights.resolve(lights.normalize(scene["lights"]))
        out["lights"] = {"suns": [dict(l, dir=to_b(l["dir"])) for l in L["lights"]], "ambient": L["ambient"]}
    if (scene["cam"].get("plan") or {}).get("dof") or scene["cam"].get("dof"):
        out["dof"] = {"fstop": 2.8, "focus": [round(math.dist(c["loc"], c["look"]), 4) for c in cam]}
    if blend_track_on() and not any(c["roll"] for c in cam):
        tr = aim_track(scene, [[c["look"][0], c["look"][2], -c["look"][1]] for c in cam], ts)
        out["track"] = tr
    if shots_:
        out["shots"] = []
        for sh in shots_:
            sts = [sh["from"] + i / FPS for i in range(max(1, camera_path._jround((sh["to"] - sh["from"]) * FPS)))]
            item = {"name": "shot-%s" % sh["key"], "start": camera_path._jround(sh["from"] * FPS),
                    "cam": [_cam_rec(shot_cam(sh, t)) for t in sts]}
            if blend_track_on() and not any(c["roll"] for c in item["cam"]):
                item["track"] = aim_track(scene, [[c["look"][0], c["look"][2], -c["look"][1]] for c in item["cam"]], sts, sh.get("aim"))
            out["shots"].append(item)
    if draft:
        out["draft"] = dict(DRAFT)
    return out

BPY = r'''
import bpy, json, math, os, sys
from mathutils import Quaternion, Vector

D = json.load(open(sys.argv[sys.argv.index("--") + 1], encoding="utf-8"))
OUT = sys.argv[sys.argv.index("--") + 2]
bpy.ops.wm.read_factory_settings(use_empty=True)
sc = bpy.context.scene
sc.render.resolution_x, sc.render.resolution_y, sc.render.resolution_percentage = D["w"], D["h"], 100
sc.render.fps, sc.frame_start, sc.frame_end = D["fps"], 1, D["frames"]
sc.render.image_settings.file_format = "PNG"
sc.render.image_settings.color_mode = "RGB"
sc.view_settings.view_transform = "Standard"

def lin(c):
    return c / 12.92 if c <= 0.04045 else ((c + 0.055) / 1.055) ** 2.4

def material(hexv):
    m = bpy.data.materials.new("m" + hexv)
    rgb = [lin(int(hexv[i:i + 2], 16) / 255) for i in (1, 3, 5)]
    m.diffuse_color = rgb + [1.0]
    if D.get("lights"):                   # A9：Eevee 讀節點樹的 Base Color（Workbench 照舊讀 diffuse_color，沒有燈光的場景不碰）
        try:
            m.use_nodes = True
        except (AttributeError, TypeError):
            pass
        for n in (m.node_tree.nodes if m.node_tree else []):
            if n.type == "BSDF_PRINCIPLED":
                n.inputs["Base Color"].default_value = rgb + [1.0]
                n.inputs["Roughness"].default_value = 0.85
    return m

def keyframe(ob, tr, f):
    ob.location = tr["loc"]
    ob.rotation_euler = tr["rot"]
    ob.scale = tr["scale"]
    for p in ("location", "rotation_euler", "scale"):
        ob.keyframe_insert(p, frame=f)

for o in D["objs"]:
    root = bpy.data.objects.new(o["id"], None)
    sc.collection.objects.link(root)
    root.rotation_mode = "YZX"
    mat = material(o["color"])
    for part in o["parts"]:
        if part["shape"] == "ramp":
            me = bpy.data.meshes.new(o["id"] + "_m")
            me.from_pydata(part["verts"], [], part["faces"])
            ob = bpy.data.objects.new(o["id"] + "_p", me)
        else:
            if part["shape"] == "cyl":
                bpy.ops.mesh.primitive_cylinder_add(radius=0.5, depth=1, vertices=32)
            else:
                bpy.ops.mesh.primitive_cube_add(size=1)
            ob = bpy.context.active_object
            for c in list(ob.users_collection):
                c.objects.unlink(ob)
            ob.scale = part["size"]
            ob.location = (0, 0, part["z"])
        sc.collection.objects.link(ob)
        ob.data.materials.append(material(part["color"]) if part.get("color") else mat)
        ob.parent = root
        if part.get("track"):
            ob.rotation_mode = "YZX"                         # C3：頭會左右轉，轉角換算成 YZX（同 root）
        for i, ptr in enumerate(part.get("track") or []):   # C7：換姿勢的角色每塊各自的關鍵影格（角色自己的座標系）
            ob.location, ob.rotation_euler = ptr["loc"], ptr["rot"]
            ob.keyframe_insert("location", frame=i + 1)
            ob.keyframe_insert("rotation_euler", frame=i + 1)
    for i, tr in enumerate(o["track"]):
        keyframe(root, tr, i + 1)

cd = bpy.data.cameras.new("shot")
cd.sensor_fit, cd.sensor_height, cd.clip_start, cd.clip_end = "VERTICAL", 24, 0.05, 400
cam = bpy.data.objects.new("shot", cd)
sc.collection.objects.link(cam)
sc.camera = cam
cam.rotation_mode = "QUATERNION"
for i, c in enumerate(D["cam"]):
    f = i + 1
    loc = Vector(c["loc"])
    q = (Vector(c["look"]) - loc).to_track_quat("-Z", "Y")
    if c["roll"]:
        q = q @ Quaternion((0, 0, 1), math.radians(c["roll"]))
    cam.location, cam.rotation_quaternion, cd.lens = loc, q, c["mm"]
    cam.keyframe_insert("location", frame=f)
    if not D.get("track"):
        cam.keyframe_insert("rotation_quaternion", frame=f)
    cd.keyframe_insert("lens", frame=f)
    if D.get("dof"):
        cd.dof.use_dof, cd.dof.aperture_fstop = True, D["dof"]["fstop"]
        cd.dof.focus_distance = D["dof"]["focus"][i]
        cd.dof.keyframe_insert("focus_distance", frame=f)
if D.get("track"):
    # D7：攝影機改用 Track To 約束（−Z 對準 aim、Y 朝上），aim 掛在主體角色底下、逐格寫它的位置
    aim = bpy.data.objects.new("aim", None)
    sc.collection.objects.link(aim)
    if D["track"]["parent"]:
        aim.parent = bpy.data.objects[D["track"]["parent"]]
    for i, a in enumerate(D["track"]["aim"]):
        aim.location = a
        aim.keyframe_insert("location", frame=i + 1)
    tc = cam.constraints.new("TRACK_TO")
    tc.target, tc.track_axis, tc.up_axis = aim, "TRACK_NEGATIVE_Z", "UP_Y"
for S in D.get("shots") or []:
    # D5：每鏡一支攝影機，時間軸標記綁這支攝影機（＝Marker ‣ Bind Camera to Markers：播到這一格換成它）
    sd = bpy.data.cameras.new(S["name"])
    sd.sensor_fit, sd.sensor_height, sd.clip_start, sd.clip_end = "VERTICAL", 24, 0.05, 400
    so = bpy.data.objects.new(S["name"], sd)
    sc.collection.objects.link(so)
    so.rotation_mode = "QUATERNION"
    for i, c in enumerate(S["cam"]):
        f = S["start"] + i + 1
        loc = Vector(c["loc"])
        q = (Vector(c["look"]) - loc).to_track_quat("-Z", "Y")
        if c["roll"]:
            q = q @ Quaternion((0, 0, 1), math.radians(c["roll"]))
        so.location, so.rotation_quaternion, sd.lens = loc, q, c["mm"]
        so.keyframe_insert("location", frame=f)
        if not S.get("track"):
            so.keyframe_insert("rotation_quaternion", frame=f)
        sd.keyframe_insert("lens", frame=f)
    if S.get("track"):
        # E7：這一鏡的攝影機也用 Track To，aim-<鏡頭> 掛在這一鏡的主體底下，只在這一鏡的範圍裡打關鍵影格
        sa = bpy.data.objects.new("aim-" + S["name"], None)
        sc.collection.objects.link(sa)
        if S["track"]["parent"]:
            sa.parent = bpy.data.objects[S["track"]["parent"]]
        for i, a in enumerate(S["track"]["aim"]):
            sa.location = a
            sa.keyframe_insert("location", frame=S["start"] + i + 1)
        st = so.constraints.new("TRACK_TO")
        st.target, st.track_axis, st.up_axis = sa, "TRACK_NEGATIVE_Z", "UP_Y"
    mk = sc.timeline_markers.new(S["name"], frame=S["start"] + 1)
    mk.camera = so

# 灰模畫面：Workbench（不要光影、只要形狀與分色）
sc.render.engine = "BLENDER_WORKBENCH"
sh = sc.display.shading
sh.light, sh.color_type = "STUDIO", "MATERIAL"
if D.get("dof"):
    sh.use_dof = True                     # Workbench 的景深要另外打開（照攝影機的 dof 設定）
world = bpy.data.worlds.new("w")
sc.world = world
world.color = (0.08, 0.09, 0.1)
if D.get("lights"):
    # 燈光預設（A9）：Eevee＋太陽燈，環境光＝世界顏色×強度；方向＝從主體指向燈（太陽燈的 -Z 朝向主體）
    for eng in ("BLENDER_EEVEE", "BLENDER_EEVEE_NEXT"):
        try:
            sc.render.engine = eng
            break
        except TypeError:
            continue
    for k, L in enumerate(D["lights"]["suns"]):
        ld = bpy.data.lights.new("sun%d" % k, "SUN")
        ld.energy = L["energy"]
        ld.color = [lin(int(L["color"][i:i + 2], 16) / 255) for i in (1, 3, 5)]
        lo = bpy.data.objects.new("sun%d" % k, ld)
        sc.collection.objects.link(lo)
        lo.rotation_mode = "QUATERNION"
        lo.rotation_quaternion = Vector(L["dir"]).to_track_quat("Z", "Y")
    A = D["lights"]["ambient"]
    world.color = [lin(int(A["color"][i:i + 2], 16) / 255) * A["energy"] for i in (1, 3, 5)]
if D.get("draft"):
    # 草稿（A11）：一半解析度、隔一格渲染（最後一格另外補）、Eevee 少取樣；放大與補格交給 render() 的 ffmpeg
    sc.render.resolution_percentage = D["draft"]["pct"]
    sc.frame_step = D["draft"]["step"]
    for k in ("eevee",):
        try:
            getattr(sc, k).taa_render_samples = D["draft"]["eevee_samples"]
        except AttributeError:
            pass
if D.get("blend_only"):
    # D5：只存 .blend（多鏡頭、標記綁攝影機），不渲染
    sc.frame_set(1)
    bpy.ops.wm.save_as_mainfile(filepath=os.path.join(OUT, "previs.blend"))
    with open(os.path.join(OUT, "done.json"), "w") as fh:
        json.dump({"blender": bpy.app.version_string, "blend": "previs.blend"}, fh)
    sys.exit(0)
sc.render.filepath = os.path.join(OUT, "frames", "f_####")
bpy.ops.render.render(animation=True)
if D.get("draft") and (D["frames"] - 1) % D["draft"]["step"]:
    sc.frame_set(D["frames"])
    sc.render.filepath = os.path.join(OUT, "frames", "f_%04d.png" % D["frames"])
    bpy.ops.render.render(write_still=True)

# 深度圖：Eevee＋材質覆寫（顏色＝攝影機距離，近白遠黑），不用合成器
for eng in ("BLENDER_EEVEE", "BLENDER_EEVEE_NEXT"):
    try:
        sc.render.engine = eng
        break
    except TypeError:
        continue
dm = bpy.data.materials.new("depth")
dm.use_nodes = True
nt = dm.node_tree
for n in list(nt.nodes):
    nt.nodes.remove(n)
cdn = nt.nodes.new("ShaderNodeCameraData")
mr = nt.nodes.new("ShaderNodeMapRange")
mr.inputs["From Min"].default_value = D["depth"]["near"]
mr.inputs["From Max"].default_value = D["depth"]["far"]
mr.inputs["To Min"].default_value = 1.0
mr.inputs["To Max"].default_value = 0.0
em = nt.nodes.new("ShaderNodeEmission")
outn = nt.nodes.new("ShaderNodeOutputMaterial")
nt.links.new(cdn.outputs["View Distance"], mr.inputs["Value"])
nt.links.new(mr.outputs["Result"], em.inputs["Color"])
nt.links.new(em.outputs["Emission"], outn.inputs["Surface"])
bpy.context.view_layer.material_override = dm
world.color = (0, 0, 0)
sc.frame_set(1)
sc.render.filepath = os.path.join(OUT, "depth.png")
bpy.ops.render.render(write_still=True)
with open(os.path.join(OUT, "done.json"), "w") as fh:
    json.dump({"blender": bpy.app.version_string, "engine_depth": sc.render.engine}, fh)
'''

def argv(blender, script_path, data_path, outdir):
    return [blender, "-b", "--factory-startup", "--python-exit-code", "1", "--python", script_path, "--", data_path, outdir]

def h264_encoder(ffmpeg):
    enc = subprocess.run([ffmpeg, "-hide_banner", "-encoders"], capture_output=True, text=True, timeout=60,
                         stdin=subprocess.DEVNULL).stdout
    return "libx264" if " libx264 " in enc else "h264_videotoolbox" if "h264_videotoolbox" in enc else None

def render(scene, outdir, blender=None, ffmpeg="ffmpeg", timeout=900, on_start=None, draft=False):
    blender = blender or find()
    if not blender:
        raise BlenderError("找不到 Blender")
    data = prepare(scene, draft=draft)
    os.makedirs(outdir, exist_ok=True)
    sp, dp, lp = (os.path.join(outdir, n) for n in ("blockout_bpy.py", "scene.json", "blender.log"))
    with open(sp, "w", encoding="utf-8") as fh:
        fh.write(BPY)
    with open(dp, "w", encoding="utf-8") as fh:
        json.dump(data, fh)
    with open(lp, "w", encoding="utf-8") as log:
        p = subprocess.Popen(argv(blender, sp, dp, outdir), stdout=log, stderr=subprocess.STDOUT, stdin=subprocess.DEVNULL)
        if on_start:
            on_start(p.pid)
        try:
            rc = p.wait(timeout=timeout)
        except subprocess.TimeoutExpired:
            p.kill()
            p.wait()
            raise BlenderError("Blender 超過 %d 秒，已結束 PID %d" % (timeout, p.pid)) from None
    if rc != 0 or not os.path.isfile(os.path.join(outdir, "done.json")):
        with open(lp, encoding="utf-8", errors="replace") as fh:
            tail = fh.read()[-600:]
        raise BlenderError("Blender 失敗（exit %s）：%s" % (rc, tail))
    fr = os.path.join(outdir, "frames")
    first, last = os.path.join(fr, "f_0001.png"), os.path.join(fr, "f_%04d.png" % data["frames"])
    files = {"first_frame": os.path.join(outdir, "first_frame.png"), "last_frame": os.path.join(outdir, "last_frame.png"),
             "depth": os.path.join(outdir, "depth.png"), "ref_video": os.path.join(outdir, "ref_video.mp4")}
    enc = h264_encoder(ffmpeg)
    if not enc:
        raise BlenderError("ffmpeg 沒有 H.264 編碼器")
    if draft:
        _draft_finish(data, fr, files, ffmpeg, enc, timeout)
        r = None
    else:
        shutil.copyfile(first, files["first_frame"])
        shutil.copyfile(last, files["last_frame"])
        r = subprocess.run([ffmpeg, "-hide_banner", "-loglevel", "error", "-y", "-framerate", str(FPS), "-i",
                            os.path.join(fr, "f_%04d.png"), "-c:v", enc, "-pix_fmt", "yuv420p", files["ref_video"]],
                           capture_output=True, text=True, timeout=timeout, stdin=subprocess.DEVNULL)
    if r is not None and r.returncode:
        raise BlenderError("灰模片編碼失敗：%s" % r.stderr[-300:])
    with open(os.path.join(outdir, "done.json"), encoding="utf-8") as fh:
        done = json.load(fh)
    return {"files": files, "pid": p.pid, "blender": done.get("blender"), "log": lp}

def save_blend(scene, shots_, outdir, blender=None, timeout=300, on_start=None):
    blender = blender or find()
    if not blender:
        raise BlenderError("找不到 Blender")
    data = dict(prepare(scene, shots_=shots_), blend_only=True)
    os.makedirs(outdir, exist_ok=True)
    sp, dp, lp = (os.path.join(outdir, n) for n in ("blockout_bpy.py", "scene.json", "blender.log"))
    with open(sp, "w", encoding="utf-8") as fh:
        fh.write(BPY)
    with open(dp, "w", encoding="utf-8") as fh:
        json.dump(data, fh)
    with open(lp, "w", encoding="utf-8") as log:
        p = subprocess.Popen(argv(blender, sp, dp, outdir), stdout=log, stderr=subprocess.STDOUT, stdin=subprocess.DEVNULL)
        if on_start:
            on_start(p.pid)
        try:
            rc = p.wait(timeout=timeout)
        except subprocess.TimeoutExpired:
            p.kill()
            p.wait()
            raise BlenderError("Blender 超過 %d 秒，已結束 PID %d" % (timeout, p.pid)) from None
    path = os.path.join(outdir, "previs.blend")
    if rc != 0 or not os.path.isfile(path):
        with open(lp, encoding="utf-8", errors="replace") as fh:
            raise BlenderError("Blender 失敗（exit %s）：%s" % (rc, fh.read()[-600:]))
    with open(os.path.join(outdir, "done.json"), encoding="utf-8") as fh:
        done = json.load(fh)
    return {"blend": path, "pid": p.pid, "blender": done.get("blender")}

def _draft_finish(data, fr, files, ffmpeg, enc, timeout):
    w, h, n, step = data["w"], data["h"], data["frames"], data["draft"]["step"]
    seq = os.path.join(fr, "seq")
    os.makedirs(seq, exist_ok=True)
    done = list(range(1, n + 1, step))
    for k, f in enumerate(done):
        os.link(os.path.join(fr, "f_%04d.png" % f), os.path.join(seq, "s_%04d.png" % (k + 1)))
    up = "scale=%d:%d:flags=bicubic" % (w, h)

    def ff(args, what):
        r = subprocess.run([ffmpeg, "-hide_banner", "-loglevel", "error", "-y"] + args, capture_output=True, text=True,
                           timeout=timeout, stdin=subprocess.DEVNULL)
        if r.returncode:
            raise BlenderError("草稿%s失敗：%s" % (what, r.stderr[-300:]))
    ff(["-i", os.path.join(fr, "f_0001.png"), "-vf", up, files["first_frame"]], "首幀放大")
    ff(["-i", os.path.join(fr, "f_%04d.png" % n), "-vf", up, files["last_frame"]], "尾幀放大")
    tmp = files["depth"] + ".half.png"
    os.replace(files["depth"], tmp)
    ff(["-i", tmp, "-vf", up, files["depth"]], "深度圖放大")
    os.remove(tmp)
    ff(["-framerate", "%g" % (FPS / step), "-i", os.path.join(seq, "s_%04d.png"),
        "-vf", up + ",fps=%d" % FPS, "-frames:v", str(n), "-c:v", enc, "-pix_fmt", "yuv420p", files["ref_video"]], "灰模片編碼")
