"""運鏡 → 攝影機路徑（plan_ea79c4 M7-5 要用）：previs/core.js 的 framing／camPath／subjectTarget 逐行移植。

後端原本只知道運鏡的 id（scene.compile 的 cam.move＋plan），攝影機實際怎麼走是編輯器開啟時才在瀏覽器裡算。
Blender 路線（filming/blender.py）、之後的鎖位品管都要那條路徑，所以搬一份到這裡：
**跟 core.js 逐格相同**（tests/test_filming_blender.py 用 Node 跑 core.js 對照每一種運鏡）。core.js 改了，那項測試會紅。

apply(scene) 做的事＝編輯器的 genPath()：主體注視點用 subjectTarget(0 秒、景別)，跟拍跟第一個有走位的角色，
算出的關鍵影格填進 cam.keys、第一格當 cam.base。只用標準庫。

**主角身高**（scene 頂層的 subject_height，公尺；core.js 還沒有，編輯器那一側之後另外排）：
SIZE_FRAME 的畫面高是照真人 1.7 m 寫的，0.45 m 的小狗這種小角色拍起來會像遠景。給了 subject_height，
就用 scale＝身高÷1.7 把景別的畫面高、最近距離、機位高度偏移、各運鏡的位移量（升降、橫移、跟拍、手持晃動）等比例縮放；
角度類的（環繞、搖鏡、滾轉、變焦倍率）不變。**沒給＝scale 1，跟 core.js 逐格相同**（常數先乘好再代入，運算順序不變）。
"""
import math
import os

SIZE_FRAME = {"ews": (14, 24), "ws": (5, 28), "ms": (1.7, 35), "mcu": (0.95, 50), "cu": (0.5, 85), "ecu": (0.24, 100)}
SPEED_K = {"slow": 0.6, "steady": 1, "fast": 1.6}
SENSOR_H = 24
AIM = {"ecu": 0.93, "cu": 0.92, "mcu": 0.88, "ms": 0.74, "ws": 0.55, "ews": 0.5}


def _jround(x):
    return math.floor(x + 0.5)              # JS Math.round：.5 一律往正無限大進位


def r3(v):
    return _jround(v * 1000) / 1000


def clamp(v, a, b):
    return min(b, max(a, v))


def _num(v, d):
    try:
        f = float(v)
    except (TypeError, ValueError):
        return d
    return f if math.isfinite(f) else d


def vfov(mm):
    return 2 * math.atan(SENSOR_H / 2 / max(6, _num(mm, 35) or 35)) * 180 / math.pi


def _rad(d):
    return d * math.pi / 180


CAM2_FLAG = "STUDIO_PREVIS_CAM2"          # A10：運鏡緩動、手持 seed／幅度、Blender 景深（預設 off）
EASES = ("io", "in", "out", "lin")


def cam2_on(env=None):
    env = os.environ if env is None else env
    return str(env.get(CAM2_FLAG, "off")).strip().lower() == "on"


def _ease(u):
    return u * u * (3 - 2 * u)


def _around(T, d, az, y):
    return [T[0] + d * math.sin(_rad(az)), y, T[2] + d * math.cos(_rad(az))]


REF_HEIGHT = 1.7                    # SIZE_FRAME 是照這個身高寫的


def subject_scale(scene):
    """scene 頂層的 subject_height（公尺）→ scale＝身高÷1.7；沒給回 1.0。不合法拋 ValueError。"""
    h = (scene or {}).get("subject_height")
    if h is None:
        return 1.0
    if isinstance(h, bool) or not isinstance(h, (int, float)) or not 0.05 <= h <= 3:
        raise ValueError("subject_height 要是 0.05–3 公尺")
    return h / REF_HEIGHT


def framing(cam, T, scale=1.0, d_min=0):
    """d_min（E9 照人數拉寬）：攝影機至少退到這個距離；0＝跟以前逐位相同。"""
    c = cam or {}
    h_frame, mm = SIZE_FRAME.get(c.get("size"), SIZE_FRAME["ms"])
    h_frame = h_frame * scale
    half = _rad(vfov(mm) / 2)
    d = max(clamp(h_frame / 2 / math.tan(half), 0.6 * scale, 60), d_min or 0)
    y, roll, top = T[1] + 0.15 * scale, 0, False
    a = c.get("angle")
    if a == "high":
        y = T[1] + d * 0.55
    elif a == "low":
        y = max(0.25 * scale, T[1] - d * 0.35)
    elif a == "top":
        y, top = T[1] + d, True
    elif a == "dutch":
        roll = 14
    return {"d": d, "mm": mm, "y": y, "roll": roll, "top": top}


def cam_path(cam, ctx):
    """＝core.js camPath(cam, ctx)：→ {"keys": [{t, p, look, mm, roll}], "note"}。ctx: {target, dur, follow(t), scale}。

    scale（主角身高÷1.7，預設 1）：見模組說明；1 的時候跟 core.js 逐格相同。"""
    c = cam or {}
    ctx = ctx or {}
    T = ctx.get("target") or [0, 1.2, 0]
    dur = clamp(_num(ctx.get("dur"), 5), 0.5, 30)
    k = SPEED_K.get(c.get("speed"), 1)
    s = float(ctx.get("scale") or 1.0)
    f = framing(c, T, s, ctx.get("d_min") or 0)
    # 位移量照主角大小縮放（s＝1 時每個常數都跟 core.js 一樣，乘出來不變）
    c24, c04, c11, c22, c7, c26, c008, c005, c006, c004 = (v * s for v in (2.4, 0.4, 1.1, 2.2, 7, 2.6, 0.08, 0.05, 0.06, 0.04))
    move_end = dur - 1 if dur > 2.5 else dur
    N = 8
    out = []
    note = ""

    def pose(p, look, mm, roll=0):
        return {"p": [r3(x) for x in p], "look": [r3(x) for x in look], "mm": r3(mm), "roll": r3(roll or 0)}

    def at(u, ps):
        out.append(dict({"t": r3(u * move_end)}, **ps))

    def base(az, d, y, look=None, mm=None, roll=None):
        p = [T[0], y, T[2] + 0.01] if f["top"] else _around(T, d, az, y)
        return pose(p, look or T, mm or f["mm"], f["roll"] if roll is None else roll)

    EZ = {"io": _ease, "in": lambda u: u * u, "out": lambda u: u * (2 - u), "lin": lambda u: u}.get(c.get("ease"), _ease)

    def sweep(fn):                        # 緩動（A10，c.ease）；沒帶 ease 時就是原本的 io
        for i in range(N + 1):
            u = i / N
            at(u, fn(EZ(u)))
    mv = c.get("move") or "static"
    d0, y0 = f["d"], f["y"]
    if mv == "dolly_in":
        sweep(lambda e: base(0, d0 * (1 + 0.5 * k) * (1 - e) + d0 * e, y0))
    elif mv == "dolly_out":
        sweep(lambda e: base(0, d0 + d0 * 0.6 * k * e, y0))
    elif mv == "zoom_in":
        sweep(lambda e: base(0, d0 * 1.6, y0, None, f["mm"] * (1 + 0.9 * k * e) / 1))
        note = "變焦：機位不動，只改焦距"
    elif mv == "zoom_out":
        sweep(lambda e: base(0, d0, y0, None, f["mm"] * (1 + 0.9 * k) / (1 + 0.9 * k * e)))
        note = "變焦：機位不動，只改焦距"
    elif mv == "orbit_l":
        sweep(lambda e: base(-60 * k * e, d0, y0))
    elif mv == "orbit_r":
        sweep(lambda e: base(60 * k * e, d0, y0))
    elif mv == "arc":
        sweep(lambda e: base(-45 * k + 90 * k * e, d0, y0))
    elif mv == "orbit_360":
        sweep(lambda e: base(360 * e, d0, y0))
        note = "360 度環繞：旋轉鏡頭要有正反面參考圖（方塊背面是暗色）"
    elif mv == "crane_up":
        sweep(lambda e: base(0, d0, y0 + c24 * k * e, [T[0], T[1] + c04 * e, T[2]]))
    elif mv == "crane_down":
        sweep(lambda e: base(0, d0, y0 + c24 * k * (1 - e), [T[0], T[1] + c04 * (1 - e), T[2]]))
    elif mv == "tilt_up":
        sweep(lambda e: base(0, d0, y0, [T[0], T[1] - c11 * k + c22 * k * e, T[2]]))
    elif mv == "tilt_down":
        sweep(lambda e: base(0, d0, y0, [T[0], T[1] + c11 * k - c22 * k * e, T[2]]))
    elif mv == "drone_rise":
        sweep(lambda e: base(0, d0 * (1 + 1.5 * e * k), y0 + c7 * k * e, [T[0], T[1] * (1 - e * 0.6), T[2]]))
    elif mv in ("pan_l", "pan_r"):
        sgn = -1 if mv == "pan_l" else 1
        P = _around(T, d0, 0, y0)
        L = math.hypot(T[0] - P[0], T[2] - P[2])

        def pan(e):
            a = _rad(sgn * 40 * k * (e - 0.5))
            return pose(P, [P[0] + L * math.sin(a), T[1], P[2] - L * math.cos(a)], f["mm"], f["roll"])
        sweep(pan)
    elif mv in ("truck_l", "truck_r"):
        sgn = -1 if mv == "truck_l" else 1

        def truck(e):
            dx = sgn * c26 * k * (e - 0.5)
            P = _around(T, d0, 0, y0)
            return pose([P[0] + dx, P[1], P[2]], [T[0] + dx, T[1], T[2]], f["mm"], f["roll"])
        sweep(truck)
    elif mv == "track":
        fol = ctx.get("follow")
        moving = bool(fol) and math.hypot(*[fol(dur)[i] - fol(0)[i] for i in range(3)]) > c005
        if moving:
            for i in range(N + 1):
                t = r3(dur * i / N)
                q = fol(t)
                out.append(dict({"t": t}, **pose(_around(q, d0, 0, y0 - T[1] + q[1]), q, f["mm"], f["roll"])))
        else:
            def push(e):
                dz = -c22 * k * e
                P = _around(T, d0, 0, y0)
                return pose([P[0], P[1], P[2] + dz], [T[0], T[1], T[2] + dz], f["mm"], f["roll"])
            sweep(push)
            note = "跟拍：主體還沒有移動的關鍵幀，先做成往前推；角色打好走位之後再按一次「產生」"
    elif mv == "handheld":
        sd = c.get("seed")                # A10：同一個 seed 逐格相同；沒帶時 seed 7、幅度 1（跟以前逐格相同）
        seed = [sd if isinstance(sd, int) and not isinstance(sd, bool) and 1 <= sd < 2147483647 else 7]
        sk = c.get("shake")
        amt = sk if isinstance(sk, (int, float)) and not isinstance(sk, bool) and 0 <= sk <= 3 else 1

        def rnd():
            seed[0] = (seed[0] * 16807) % 2147483647
            return seed[0] / 2147483647 - 0.5
        M = max(4, _jround(dur * 3))
        for i in range(M + 1):
            P = _around(T, d0, 0, y0)
            # JS 參數由左到右求值：p 的三個 rnd()、look 的兩個、最後 roll 的一個
            p = [P[0] + rnd() * c008 * amt, P[1] + rnd() * c005 * amt, P[2] + rnd() * c005 * amt]
            look = [T[0] + rnd() * c006 * amt, T[1] + rnd() * c004 * amt, T[2]]
            out.append(dict({"t": r3(dur * i / M)}, **pose(p, look, f["mm"], f["roll"] + rnd() * 1.6 * amt)))
    elif mv == "dolly_zoom":
        def dz(e):
            d = d0 * (1.8 - 0.9 * e)
            return base(0, d, y0, None, f["mm"] * d / (d0 * 1.8))
        sweep(dz)
        note = "滑動變焦：往前推的同時焦距變廣，主體大小不變、背景拉開"
    elif mv == "whip":
        P = _around(T, d0, 0, y0)
        L = d0
        hold = max(0, dur - 0.6)
        out.append(dict({"t": 0}, **pose(P, T, f["mm"], f["roll"])))
        out.append(dict({"t": r3(hold)}, **pose(P, T, f["mm"], f["roll"])))
        a = _rad(75)
        out.append(dict({"t": r3(dur)}, **pose(P, [P[0] + L * math.sin(a), T[1], P[2] - L * math.cos(a)], f["mm"], f["roll"])))
        note = "甩鏡：最後 0.6 秒快速橫甩（積木預演只表現方向，動態模糊交給模型）"
    elif mv == "roll":
        sweep(lambda e: base(0, d0, y0, None, None, f["roll"] + 28 * k * e))
    elif mv == "rack":
        at(0, base(0, d0, y0))
        note = "移焦在積木預演裡看不出來：機位固定，對焦變化寫在提示詞"
    else:
        at(0, base(0, d0, y0))
    keys = [x for i, x in enumerate(out) if i == 0 or x["t"] - out[i - 1]["t"] > 1e-4]
    return {"keys": keys, "note": note}


POSE_AIM_FLAG = "STUDIO_PREVIS_POSE_AIM"
HEAD_K = 0.93                               # 站姿頭中心的高度（身高的倍數）＝camera_rigs.HEAD


def pose_aim_on(env=None):
    """B2（plan 3d-forma-blender_03503c）：預設機位照姿勢人偶的實際頭部瞄準。開關 STUDIO_PREVIS_POSE_AIM，預設 off。"""
    env = os.environ if env is None else env
    return str(env.get(POSE_AIM_FLAG, "off")).strip().lower() == "on"


def _pose_aim(o, s, aim, t=0.0):
    """有姿勢的角色：從腳下原點往頭中心走 aim÷HEAD_K 的位置（站著時＝身高×aim；坐著、躺著照人偶實際的頭）。"""
    from . import pose
    hd = pose.anchor(pose.parts_at(o, t), "head")            # C1：有 pose_keys 時照 t 的姿勢
    k = aim / HEAD_K
    v = [hd[i] * k * s["s"][i] for i in range(3)]
    M = _rot3(s["r"])
    return [M[i][0] * v[0] + M[i][1] * v[1] + M[i][2] * v[2] + s["p"][i] for i in range(3)]


def _rot3(r):
    """＝core.js eulerM（Euler XYZ，度）。"""
    a, b, c = (math.radians(v) for v in r)
    ca, sa, cb, sb, cc, sc = math.cos(a), math.sin(a), math.cos(b), math.sin(b), math.cos(c), math.sin(c)
    return [[cb * cc, -cb * sc, sb],
            [ca * sc + sa * sb * cc, ca * cc - sa * sb * sc, -sa * cb],
            [sa * sc - ca * sb * cc, sa * cc + ca * sb * sc, ca * cb]]


GROUP_FLAG = "STUDIO_PREVIS_FRAME_GROUP"
GROUP_LINK = 5.0                    # 兩個角色地面距離在這以內就算同一群（一個接一個串起來）


def group_on(env=None):
    """E8（plan 3d-forma-blender_03503c）：自動取景只瞄主要那一群，離群的角色不算。開關 STUDIO_PREVIS_FRAME_GROUP，預設 off。"""
    env = os.environ if env is None else env
    return str(env.get(GROUP_FLAG, "off")).strip().lower() == "on"


def main_group(chars, t):
    """角色 → (主要那一群, 離群的 [(角色, 跟主要那一群最近的距離)])。照 t 秒的地面位置串連（距離 ≤GROUP_LINK 算同一群）；
    人最多的那一群是主要的，一樣多時取有最前面那個角色的。只有一群時原樣回傳。"""
    from .shots import sample
    pos = [sample(o, t or 0)["p"] for o in chars]
    gid = list(range(len(chars)))

    def root(i):
        while gid[i] != i:
            i = gid[i]
        return i
    for i in range(len(chars)):
        for j in range(i + 1, len(chars)):
            if math.hypot(pos[i][0] - pos[j][0], pos[i][2] - pos[j][2]) <= GROUP_LINK:
                gid[root(j)] = root(i)
    groups = {}
    for i in range(len(chars)):
        groups.setdefault(root(i), []).append(i)
    if len(groups) <= 1:
        return chars, []
    best = max(groups.values(), key=lambda g: (len(g), -g[0]))
    out = [(chars[i], min(math.hypot(pos[i][0] - pos[j][0], pos[i][2] - pos[j][2]) for j in best))
           for i in range(len(chars)) if i not in best]
    return [chars[i] for i in best], out


FIT_FLAG = "STUDIO_PREVIS_FRAME_FIT"
FIT_NOTE = "人太散，這個景別裝不下，建議用 ws 或分鏡"


def fit_on(env=None):
    """E9（plan 3d-forma-blender_03503c）：自動取景照入鏡人數拉寬。開關 STUDIO_PREVIS_FRAME_FIT，預設 off。"""
    env = os.environ if env is None else env
    return str(env.get(FIT_FLAG, "off")).strip().lower() == "on"


def _aspect_ratio(aspect):
    a, _, b = str(aspect or "16:9").partition(":")
    try:
        a, b = float(a), float(b)
    except ValueError:
        return 16 / 9
    return a / b if a > 0 and b > 0 else 16 / 9


def view_dir(key):
    """攝影機第一格 → (瞄準點, 從瞄準點指向攝影機的地面單位向量)；正上方往下拍（俯視）時方向是 None。"""
    p, look = key["p"], key["look"]
    dx, dz = p[0] - look[0], p[2] - look[2]
    n = math.hypot(dx, dz)
    return look, ((dx / n, dz / n) if n > 0.05 else None)


def fit_dist(group, T, mm, aspect, t, scale=1.0, u=None):
    """這一群每個人都要在畫面左右留邊時，攝影機離瞄準點 T 最少要多遠（公尺）。邊距 0.3×scale。
    u（從 T 指向攝影機的地面單位向量）給了：逐人算「往攝影機那一側的深度 a」與「左右偏移 b」，要 a＋(b＋邊距)÷tan(水平半視角)；
    沒給（俯視）：r＋(r＋邊距)÷tan(水平半視角)，r＝最遠那個人的地面距離，任何方向都偏保守。"""
    from .shots import sample
    tn = math.tan(math.atan(math.tan(_rad(vfov(mm) / 2)) * _aspect_ratio(aspect)))
    m = 0.3 * scale
    need = 0.0
    for o in group:
        p = sample(o, t or 0)["p"]
        vx, vz = p[0] - T[0], p[2] - T[2]
        if u is None:
            r = math.hypot(vx, vz)
            need = max(need, r + (r + m) / tn)
        else:
            need = max(need, vx * u[0] + vz * u[1] + (abs(vx * u[1] - vz * u[0]) + m) / tn)
    return need


def frame_fit(cam, T, group, aspect, scale=1.0, u=None):
    """→ (d_min, note)：主要那一群 2 人以上、照景別的距離裝不下時，往後退（最多到 2 倍）；退到 2 倍還不夠時給提醒。
    單人或裝得下 → (0, "")。T、u：攝影機第一格的瞄準點與方向（view_dir）。"""
    if len(group) < 2:
        return 0, ""
    f0 = framing(cam, T, scale)
    need = fit_dist(group, T, f0["mm"], aspect, 0, scale, u)
    if need <= f0["d"]:
        return 0, ""
    return min(need, 2 * f0["d"]), (FIT_NOTE if need > 2 * f0["d"] else "")


def subject_target(scene, t, size, pose_aim=False, group=False):
    """＝core.js subjectTarget：角色在 t 的位置平均，高度看景別；沒角色看道具，再沒有看原點。
    pose_aim（B2）：有姿勢的角色照人偶實際的頭算；沒有姿勢的角色、pose_aim 關著時跟以前逐字元相同。"""
    from .shots import sample
    aim = AIM.get(size, 0.8)
    pick = [o for o in scene["objs"] if o["kind"] == "char"]
    if group and len(pick) > 1:         # E8：離群的角色不算進瞄準點
        pick = main_group(pick, t)[0]
    lst = pick or [o for o in scene["objs"] if o["kind"] == "prop"]
    if not lst:
        return [0, 1.2, 0]
    acc = [0.0, 0.0, 0.0]
    for o in lst:
        s = sample(o, t or 0)
        p = s["p"]
        if pose_aim and o["kind"] == "char" and o.get("pose"):
            q = _pose_aim(o, s, aim, t or 0)
            acc[0] += q[0]
            acc[1] += q[1]
            acc[2] += q[2]
            continue
        acc[0] += p[0]
        acc[2] += p[2]
        acc[1] += (o["size"][1] * aim + p[1]) if o["kind"] == "char" else (o["size"][1] * 0.6 + p[1])
    return [r3(v / len(lst)) for v in acc]


def apply(scene):
    """＝編輯器的 genPath(move)：算好攝影機路徑填進場景（回新的 dict，不改原本的）。→ (場景, note)。"""
    from .shots import sample
    cam = dict(scene["cam"])
    plan = dict(cam.get("plan") or {}, move=cam.get("move") or "static")
    ch = [o for o in scene["objs"] if o["kind"] == "char" and o.get("keys")]
    follow = None
    if ch:
        c0 = ch[0]

        def follow(t):
            p = sample(c0, t)["p"]
            return [p[0], c0["size"][1] * 0.8 + p[1], p[2]]
    grp = group_on()
    ctx = {"target": subject_target(scene, 0, plan.get("size"), pose_aim_on(), grp), "dur": scene["dur"], "follow": follow,
           "scale": subject_scale(scene)}
    fit_note = ""
    if fit_on():                               # E9：主要那一群都要入鏡，裝不下就往後退
        chars = [o for o in scene["objs"] if o["kind"] == "char"]
        mg = main_group(chars, 0)[0] if grp and len(chars) > 1 else chars
        res0 = cam_path(plan, ctx)
        if res0["keys"]:
            look, u = view_dir(res0["keys"][0])
            d_min, fit_note = frame_fit(plan, look, mg, scene.get("aspect"), ctx["scale"], u)
        else:
            d_min = 0
        if d_min:
            ctx["d_min"] = d_min
    res = cam_path(plan, ctx)
    if fit_note:
        res = dict(res, note="；".join(t for t in (res["note"], fit_note) if t))
    if grp:
        away = main_group([o for o in scene["objs"] if o["kind"] == "char"], 0)[1]
        extra = "；".join("「%s」離其他人太遠（約 %d 公尺），沒有算進取景" % (o.get("name") or "角色", round(d)) for o, d in away)
        if extra:
            res = dict(res, note="；".join(t for t in (res["note"], extra) if t))
    cam["keys"] = res["keys"] if len(res["keys"]) > 1 else []
    if res["keys"]:
        k0 = res["keys"][0]
        cam["base"] = {"p": k0["p"], "look": k0["look"], "mm": k0["mm"], "roll": k0["roll"]}
    if plan.get("follow"):                     # B3 跟拍（STUDIO_PREVIS_FOLLOW；關著時 scene.compile 不會放這個鍵）
        cam["keys"] = follow_path(cam, scene, plan, pose_aim_on())
        k0 = cam["keys"][0]
        cam["base"] = {"p": k0["p"], "look": k0["look"], "mm": k0["mm"], "roll": k0["roll"]}
    return dict(scene, cam=cam), res["note"]


FOLLOW_FLAG = "STUDIO_PREVIS_FOLLOW"
FOLLOW_RATE = 6                            # 每秒幾個關鍵影格
FOLLOW_MAX = 120


def follow_on(env=None):
    """B3（plan 3d-forma-blender_03503c）：camera.follow 跟拍某個角色。開關 STUDIO_PREVIS_FOLLOW，預設 off。"""
    env = os.environ if env is None else env
    return str(env.get(FOLLOW_FLAG, "off")).strip().lower() == "on"


FOLLOW_UI_FLAG = "STUDIO_PREVIS_FOLLOW_UI"


def follow_ui_on(env=None):
    """F4：預演編輯器的運鏡多一個「跟拍」選單。要 STUDIO_PREVIS_FOLLOW 也開著（build 認得 follow）才算開，預設 off。"""
    env = os.environ if env is None else env
    return follow_on(env) and str(env.get(FOLLOW_UI_FLAG, "off")).strip().lower() == "on"


def follow_path(cam, scene, plan, pose_aim=False):
    """＝core.js followPath：攝影機位置照原本的運鏡走，每一格把注視點對到被跟的角色（Blender 的 Track To）。
    follow_smooth（0–0.9）越大轉得越慢、越穩：注視點每格往角色移動 (1−smooth)；0＝鎖死。"""
    from .shots import sample
    o = next(x for x in scene["objs"] if x["id"] == plan["follow"])
    sm = plan.get("follow_smooth", 0)
    aim = AIM.get(plan.get("size"), 0.8)
    dur = scene["dur"]
    n = max(2, min(FOLLOW_MAX, _jround(dur * FOLLOW_RATE)))
    out, L = [], None
    for i in range(n + 1):
        t = r3(dur * i / n)
        c = sample_cam(cam, t)
        st = sample(o, t)
        if pose_aim and o.get("pose"):
            q = _pose_aim(o, st, aim, t)
        else:
            q = [st["p"][0], o["size"][1] * aim + st["p"][1], st["p"][2]]
        L = q if L is None else [L[j] + (1 - sm) * (q[j] - L[j]) for j in range(3)]
        out.append({"t": t, "p": [r3(v) for v in c["p"]], "look": [r3(v) for v in L], "mm": r3(c["mm"]), "roll": r3(c["roll"])})
    return out


def sample_cam(cam, t):
    """＝core.js sampleCam：攝影機在 t 的 {p, look, mm, roll}（位置與注視點走 Catmull-Rom，不加緩入緩出）。"""
    from .shots import _cr, _segment
    ks = cam.get("keys") or []
    if not ks:
        b = cam["base"]
        return {"p": list(b["p"]), "look": list(b["look"]), "mm": b["mm"], "roll": b.get("roll") or 0}
    i, u = _segment(ks, t)
    last = len(ks) - 1
    if i >= last or u == 0:
        k = ks[i]
        return {"p": list(k["p"]), "look": list(k["look"]), "mm": k["mm"], "roll": k.get("roll") or 0}
    a, b = ks[i], ks[i + 1]

    def spline(f):
        P = [ks[min(max(j, 0), last)][f] for j in (i - 1, i, i + 1, i + 2)]
        return [_cr(P[0][n], P[1][n], P[2][n], P[3][n], u) for n in range(3)]
    return {"p": spline("p"), "look": spline("look"), "mm": a["mm"] + (b["mm"] - a["mm"]) * u,
            "roll": (a.get("roll") or 0) + ((b.get("roll") or 0) - (a.get("roll") or 0)) * u}
