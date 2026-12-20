"""對準角色的機位（plan_ea79c4 M7；導演控制的 camera 欄位叫它）：過肩、正反打、雙人鏡。

24 種運鏡詞彙（shot_controls）講的是「鏡頭怎麼動」，沒有「對準誰」：過肩、正反打要知道兩個角色站哪裡、誰在前景。
這裡用場景裡角色在 t 秒的位置（shots.sample，跟預演編輯器同一套內插）算出固定機位，回 previs v1 的 cam：

    {"move": "static", "base": {"p", "look", "mm", "roll"}, "keys": [], "notes": [...]}   ← 不帶 plan：blender.prepare 照這個機位拍
    notes：ots_weak_fg＝前景的人拉不到畫面邊上（例如 16:9 中景、兩人站很近），機位照給，建議換 mcu／cu 或站開一點

    ots(scene, over, at)        過肩：攝影機在 over 的肩後，at 的臉落在畫面三分線上（x＝±1/3），over 在另一側前景
    project(cam, 點, aspect)    世界座標 → 畫面 (x, y)，−1..1（導演控制驗站位用同一支）
    reverse(scene, a, b)        正反打：[越過 a 看 b, 越過 b 看 a]，兩支都在 180 度線的同一側
    two_shot(scene, a, b)       雙人鏡：兩個人都入鏡，攝影機在同一側、對著兩人中點
    rig(scene, spec)            給導演控制用的入口：spec＝{"rig": "ots"|"two_shot", "over"/"at" 或 "a"/"b", "size", "t", "side"}

**180 度線**：兩人連成一條線，所有機位都在線的同一側（side＝"front" 預設是靠預設攝影機 +z 那一側），
所以正反打切過去時 A 一直在畫面同一邊、B 在另一邊（tests/test_filming_rigs.py 投影到畫面上驗）。
角色用 name、who 或 id 指定。scene 有 subject_height（主角身高）時，景別畫面高與距離照「身高÷1.7」等比例縮
（camera_path.subject_scale；沒給跟以前一樣）。只用標準庫。
"""
import math

from . import camera_path
from .shots import sample

SIZE_H = {"cu": 0.5, "mcu": 0.95, "ms": 1.7}       # 景別 → 畫面高度（公尺），同 core.js SIZE_FRAME
HEAD = 0.93                                       # 頭的中心高度（身高的倍數；core.js figureParts）
EYE = 0.9
HEIGHT_RATIO = 1.15                                # 兩人身高比超過這個才調機位高度（真人 1.72 對 1.62 是 1.06：不動）
UPPER_W, HEAD_W = 0.27, 0.14                       # 上半身、頭的寬度（身高的倍數；core.js FIG）
FIT = 0.95                                         # 「頭在畫面內」＝投影的 |x|、|y| 都不超過這個
BACK = 0.9                                        # 過肩：攝影機在前景角色後方多遠（公尺；0.6 時前景的頭佔掉半個畫面）
MM_MIN, MM_MAX = 18, 300                          # 上限同 core.js normalize（8–300）：小角色拍特寫要比 135mm 更長


class RigError(ValueError):
    pass


def _find(scene, who):
    chars = [o for o in scene.get("objs", []) if o.get("kind") == "char"]
    for o in chars:
        if who in (o.get("name"), o.get("who"), o.get("id")) and who:
            return o
    raise RigError("場景裡找不到角色 %r（用 name、who 或 id；有 %s）" % (who, "、".join(o.get("name") or o["id"] for o in chars)))


def _pos(o, t):
    p = sample(o, t)["p"]
    return p, o["size"][1]


def _head_pt(o, t):
    """頭的中心（世界座標）。有姿勢的角色（A8 pose，坐、躺時頭不在 身高×HEAD）照姿勢人偶的頭那一塊算，
    跟出畫檢查（clearance）同一套：零件中心 × 縮放 → 轉向 → 加位置。沒有 pose 的角色跟以前逐字元相同。"""
    if not o.get("pose"):
        p, h = _pos(o, t)
        return [p[0], p[1] + h * HEAD, p[2]]
    from . import clearance, pose               # clearance 會 import 這支：延後到用的時候
    s = sample(o, t)
    a = pose.anchor(pose.parts(o["size"][1], o["pose"], o.get("hip"), o.get("rest")), "head")
    M = clearance._rot(s["r"])
    return [sum(M[i][j] * a[j] * s["s"][j] for j in range(3)) + s["p"][i] for i in range(3)]


def _at_head(o, t, k):
    """頭附近的一點：頭中心往上（k＞HEAD）或往下（k＜HEAD）(k−HEAD)×身高。站著＝p.y＋身高×k。"""
    if not o.get("pose"):
        p, h = _pos(o, t)
        return [p[0], p[1] + h * k, p[2]]
    c = _head_pt(o, t)
    return [c[0], c[1] + o["size"][1] * (k - HEAD), c[2]]


def _side(pa, pb, side, min_gap=0.2):
    """180 度線的那一側：兩人連線的法向量（xz 平面），一律轉成朝 +z（front）或 −z（back）：誰當 over 都同一側。"""
    dx, dz = pb[0] - pa[0], pb[2] - pa[2]
    L = math.hypot(dx, dz)
    if L < min_gap:
        raise RigError("兩個角色站得太近（%.2f 公尺，至少 %.2f），分不出 180 度線" % (L, min_gap))
    n = [-dz / L, dx / L]
    if (n[1] < 0) or (n[1] == 0 and n[0] < 0):        # front：朝預設攝影機（+z）那一側
        n = [-n[0], -n[1]]
    return n if side == "front" else [-n[0], -n[1]]


def _mm_for(distance, frame_h):
    """畫面高度 frame_h 在 distance 公尺外 → 焦距（35mm 全片幅，垂直 24mm）。"""
    return round(min(MM_MAX, max(MM_MIN, camera_path.SENSOR_H * distance / frame_h)), 3)


def _cam(p, look, mm):
    r3 = camera_path.r3
    return {"move": "static", "base": {"p": [r3(v) for v in p], "look": [r3(v) for v in look], "mm": r3(mm), "roll": 0},
            "keys": []}


def _check_size(size, allowed):
    if size not in allowed:
        raise RigError("size 只能是 %s" % "／".join(allowed))


def project(cam, point, aspect="16:9"):
    """世界座標的一點 → 畫面座標 (x, y)，都是 −1..1（中心 0；x 往右、y 往上）；在攝影機後面回 None。

    跟預演編輯器的 shotCam 同一套：lookAt＋up(0,1,0)、roll 繞視線、垂直視角＝core.js vfov(mm)。"""
    b = cam["base"] if "base" in cam else cam
    p, look = b["p"], b["look"]
    f = [look[i] - p[i] for i in range(3)]
    fl = math.sqrt(sum(v * v for v in f))
    f = [v / fl for v in f]
    r = [-f[2], 0.0, f[0]]                                   # f × (0,1,0)
    rl = math.hypot(r[0], r[2]) or 1.0
    r = [v / rl for v in r]
    u = [r[1] * f[2] - r[2] * f[1], r[2] * f[0] - r[0] * f[2], r[0] * f[1] - r[1] * f[0]]
    d = [point[i] - p[i] for i in range(3)]
    z = sum(d[i] * f[i] for i in range(3))
    if z <= 1e-6:
        return None
    x, y = sum(d[i] * r[i] for i in range(3)) / z, sum(d[i] * u[i] for i in range(3)) / z
    roll = math.radians(b.get("roll") or 0)
    x, y = x * math.cos(roll) + y * math.sin(roll), -x * math.sin(roll) + y * math.cos(roll)
    tv = math.tan(math.radians(camera_path.vfov(b["mm"])) / 2)
    return (x / (tv * _aspect(aspect)), y / tv)


def head(scene, who, t=0.0):
    """角色頭的中心（世界座標）。"""
    return _head_pt(_find(scene, who), t)


def ots(scene, over, at, t=0.0, size="mcu", side="front", third=1 / 3, fg=0.75):
    """過肩：越過 over 的肩膀看 at。at 的臉落在三分線（x＝±third），over 的頭在另一側前景（x≈∓fg，還在畫面裡）。

    攝影機在 over 身後 BACK 公尺、肩膀高度；往 180 度線那一側偏多少，用搜尋找出讓 over 的頭落在 ∓fg 的那個（9:16、16:9 都一樣）。"""
    _check_size(size, tuple(SIZE_H))
    a, b = _find(scene, over), _find(scene, at)
    if a is b:
        raise RigError("over 和 at 要是兩個不同的角色")
    pa, ha = _pos(a, t)
    pb, hb = _pos(b, t)
    n = _side(pa, pb, side, 0.2 * camera_path.subject_scale(scene))     # 最小間距照主角比例（0.45 m 的角色＝5 公分）
    dx, dz = pb[0] - pa[0], pb[2] - pa[2]
    L = math.hypot(dx, dz)
    u = [dx / L, dz / L]
    target = _at_head(b, t, EYE)                    # 有姿勢（坐著）時照實際的頭；站著＝[pb.x, pb.y＋hb×EYE, pb.z]
    over_head = _head_pt(a, t)
    sc = camera_path.subject_scale(scene)            # 主角身高÷1.7（沒給＝1）：景別畫面高、退後距離、側偏一起縮
    back = BACK * sc
    # 身高差很多（小白 0.45 對 橘子 0.3）時，矮的那個頭會掉出畫面：放不下才把焦距放廣（見下面）。
    # 試過把機位放在前景肩高與主角眼高的中間：焦距反而要放得更廣（小白→橘子 近景 81.6mm → 29.6mm），所以不動機位高度
    uneven = max(ha, hb) / min(ha, hb) > HEIGHT_RATIO
    if a.get("pose") or b.get("pose"):              # 有姿勢：一坐一站也算高低差很多（看兩個頭的實際高度）
        ya, yb = over_head[1], _head_pt(b, t)[1]
        uneven = uneven or max(ya, yb) / max(1e-6, min(ya, yb)) > HEIGHT_RATIO
    cam_y = _at_head(a, t, 0.97)[1]                 # 前景的肩後、頭頂附近（坐著的前景跟著放低）
    aspect = scene.get("aspect")

    def search(mm_fixed=None):
        """側偏 0.01–1.20 公尺（×主角比例）裡，找讓 over 的頭最接近 ∓fg 的那個。→ (誤差, cam) 或 None。"""
        best = None
        for i in range(1, 121):
            off = i / 100 * sc
            cam = [pa[0] - u[0] * back + n[0] * off, cam_y, pa[2] - u[1] * back + n[1] * off]
            mm = mm_fixed or _mm_for(math.dist(cam, target), SIZE_H[size] * sc)
            rc = _aim(cam, target, over_head, mm, aspect, third)
            po, pt = project(rc, over_head, aspect), project(rc, target, aspect)
            if po is None or pt is None:
                continue
            if uneven and not _clear(rc, over_head, ha, target, hb, aspect):
                continue                                  # 前景比較高又很近：身體會整個擋住 at
            err = abs(abs(po[0]) - fg)
            if best is None or err < best[0]:
                best = (err, rc)
        return best

    best = search()
    if best is None and not uneven:
        raise RigError("排不出過肩：%s 跟 %s 在畫面上投影不到" % (over, at))
    notes = []
    if uneven and (best is None or not _both_in(best[1], (target, over_head), aspect)):
        # 景別太緊、兩個頭放不下：焦距一步步放廣（每一步重找側偏，前景照樣在畫面邊上），到兩個頭都入鏡為止
        mm = best[1]["base"]["mm"] if best else _mm_for(BACK * sc + L, SIZE_H[size] * sc)
        while mm > MM_MIN:
            mm = max(MM_MIN, mm * 0.92)
            cand = search(mm)
            if cand is not None:
                best = cand
                if _both_in(best[1], (target, over_head), aspect):
                    break
        notes = ["ots_widened"]
    if best is None:
        raise RigError("排不出過肩：%s 擋住 %s，放廣到 %dmm 也一樣" % (over, at, MM_MIN))
    cam = best[1]
    # 前景的人拉不到畫面邊上（例如 16:9 中景、兩人站很近）：照樣回機位，但標出來讓導演控制轉成建議（換 mcu／cu 或站開一點）
    cam["notes"] = (["ots_weak_fg"] if best[0] > 0.2 else []) + notes
    return cam


def _clear(cam, over_head, ho, target, ht, aspect):
    """前景的上半身（寬 UPPER_W×身高）跟主角的頭（寬 HEAD_W×身高）在畫面上不重疊。"""
    b = cam["base"]
    po, pt = project(cam, over_head, aspect), project(cam, target, aspect)
    if po is None or pt is None:
        return False
    tw = math.tan(math.radians(camera_path.vfov(b["mm"])) / 2) * _aspect(aspect)   # 水平半視角的 tan
    half = lambda w, p: (w / 2) / max(1e-6, math.dist(b["p"], p)) / tw              # noqa: E731
    return abs(po[0] - pt[0]) > half(UPPER_W * ho, over_head) + half(HEAD_W * ht, target)


def _both_in(cam, points, aspect):
    for pt in points:
        xy = project(cam, pt, aspect)
        if xy is None or abs(xy[0]) > FIT or abs(xy[1]) > FIT:
            return False
    return True


def _aim(cam, target, over_head, mm, aspect, third):
    """視線偏 δ 讓 target 落在三分線，而且跟 over 在畫面的不同側：tan(δ)＝third × tan(水平半視角)。"""
    straight = _cam(cam, target, mm)
    po = project(straight, over_head, aspect)
    want = -1 if (po is None or po[0] > 0) else 1          # target 要去 over 的另一側
    th = math.tan(math.radians(camera_path.vfov(mm)) / 2) * _aspect(aspect)
    delta = math.atan(third * th)
    vx, vz = target[0] - cam[0], target[2] - cam[2]
    for s in (1, -1):
        c, si = math.cos(s * delta), math.sin(s * delta)
        rc = _cam(cam, [cam[0] + vx * c - vz * si, target[1], cam[2] + vx * si + vz * c], mm)
        pt = project(rc, target, aspect)
        if pt and pt[0] * want > 0:
            return rc
    return straight


def reverse(scene, a, b, t=0.0, size="mcu", side="front"):
    """正反打：[越過 a 看 b, 越過 b 看 a]，同一側。"""
    return [ots(scene, a, b, t, size, side), ots(scene, b, a, t, size, side)]


def two_shot(scene, a, b, t=0.0, size="ms", side="front", mm=35):
    """雙人鏡：兩個人都入鏡（橫向放得下兩人＋留白、縱向放得下景別的高度）。"""
    _check_size(size, ("ms", "ws"))
    oa, ob = _find(scene, a), _find(scene, b)
    if oa is ob:
        raise RigError("a 和 b 要是兩個不同的角色")
    pa, ha = _pos(oa, t)
    pb, hb = _pos(ob, t)
    n = _side(pa, pb, side, 0.2 * camera_path.subject_scale(scene))
    mid = [(pa[0] + pb[0]) / 2, (pa[2] + pb[2]) / 2]
    sep = math.hypot(pb[0] - pa[0], pb[2] - pa[2])
    aspect = _aspect(scene.get("aspect"))
    v = math.radians(camera_path.vfov(mm)) / 2
    h = math.atan(math.tan(v) * aspect)
    frame_h = {"ms": max(ha, hb) * 1.0, "ws": max(ha, hb) * 1.8}[size]
    sc = camera_path.subject_scale(scene)
    d = max((sep + 0.9 * sc) / 2 / math.tan(h), frame_h / 2 / math.tan(v))
    eye = max(ha, hb) * 0.75
    if oa.get("pose") or ob.get("pose"):           # 有姿勢：視線高度照兩人實際的頭（坐著的人頭比較低），站著的不動
        eye = max(_head_pt(oa, t)[1], _head_pt(ob, t)[1]) / HEAD * 0.75
    cam = [mid[0] + n[0] * d, eye + 0.1 * sc, mid[1] + n[1] * d]
    look = [mid[0], eye - (0.25 if size == "ms" else 0.35) * max(ha, hb), mid[1]]
    return dict(_cam(cam, look, mm), notes=[])


def _aspect(a):
    try:
        w, h = (int(x) for x in str(a or "16:9").split(":"))
        return w / h
    except (ValueError, ZeroDivisionError):
        return 16 / 9


def rig(scene, spec):
    """導演控制的入口。spec 不合法拋 RigError。"""
    if not isinstance(spec, dict):
        raise RigError("spec 要是物件")
    kind = spec.get("rig")
    t = spec.get("t", 0.0)
    if isinstance(t, bool) or not isinstance(t, (int, float)) or not 0 <= t <= float(scene.get("dur", 30)):
        raise RigError("t 要在 0 到場景長度之間")
    side = spec.get("side", "front")
    if side not in ("front", "back"):
        raise RigError("side 只能是 front／back")
    if kind == "ots":
        extra = set(spec) - {"rig", "over", "at", "size", "t", "side"}
        if extra:
            raise RigError("ots 不認得的欄位 %s" % "、".join(sorted(extra)))
        return ots(scene, spec.get("over"), spec.get("at"), t, spec.get("size", "mcu"), side)
    if kind == "two_shot":
        extra = set(spec) - {"rig", "a", "b", "size", "t", "side"}
        if extra:
            raise RigError("two_shot 不認得的欄位 %s" % "、".join(sorted(extra)))
        return two_shot(scene, spec.get("a"), spec.get("b"), t, spec.get("size", "ms"), side)
    raise RigError("rig 只能是 ots／two_shot（正反打＝兩支 ots，over 和 at 對調）")


def place(scene, cam):
    """把 rig 算出來的 cam 放進場景（回新的場景，不改原本的）：拿掉 plan，blender.prepare 就照這個機位拍。"""
    return dict(scene, cam=dict(cam))
