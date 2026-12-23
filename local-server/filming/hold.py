"""手持道具（plan 3d-forma-blender_03503c C2；開關 STUDIO_PREVIS_HOLD，預設 off）。

手機、杯子、包包拿在角色手上。描述檔 props 多兩個欄位：
    hold   拿著它的角色（actors 的 name 或 who）
    hand   "r"（預設）或 "l"
編譯後的道具帶 "hold": {"id": 角色 id, "hand": "r"|"l"}，道具的中心每一格都在那隻手的前臂末端（Blender 的 Child Of 約束）。
做法是把道具「烘」成關鍵幀：角色會動時照它的時間軸取樣（0 秒到它最後一個關鍵幀，每秒 RATE 格，最多 MAX_KEYS 個），不動時只改 base。
這樣 previs、Blender、.glb 讀的都是一般的關鍵幀，不用各自認得 hold。
拿著它的那個角色跟它不算穿模（clearance._pair_ok）。

    enabled()          開關
    hand_local(c, h)   角色自己座標系裡手的位置（照 pose.parts 的前臂末端；沒有姿勢照站姿）
    bake(scene)        有 hold 的道具重新算 base／keys（就地改；回 scene）

＝previs/core.js handLocal／bakeHolds（tests/test_previs_hold.py 用 Node 對照）。只用標準庫。
"""
import math
import os

from . import clearance, pose as posing, shots

FLAG = "STUDIO_PREVIS_HOLD"
HANDS = ("r", "l")
RATE = 6                    # 每秒幾個關鍵幀（角色會動時；彎來彎去的走位誤差 0.3 公分，12 格是 0.07 但關鍵幀數加倍，.glb 全場上限 600）
MAX_KEYS = 200              # ＝core.js MAX_KEYS（normalize 只留前 200 個）


def enabled(env=None):
    env = os.environ if env is None else env
    return str(env.get(FLAG, "off")).strip().lower() == "on"


def _r(v):
    return [round(x, 5) + 0.0 for x in v]


def hand_local(c, hand, t=0.0):
    """前臂那塊的中心往它自己的下方走半個長度＝手（C1：有 pose_keys 時照 t 的姿勢）。"""
    ps = posing.parts_at(c, t)
    f = next(q for q in ps if q["name"] == ("l" if hand == "l" else "r") + "_farm")
    a = math.radians(f["rot"][0])
    h = f["size"][1] / 2
    return [f["at"][0], f["at"][1] - h * math.cos(a), f["at"][2] - h * math.sin(a)]


def _world(s, v):
    R = clearance._rot(s["r"])
    return [sum(R[i][j] * (v[j] * s["s"][j]) for j in range(3)) + s["p"][i] for i in range(3)]


def bake(scene):
    by = {o["id"]: o for o in scene.get("objs") or []}
    dur = float(scene.get("dur") or 5)
    for o in scene.get("objs") or []:
        h = o.get("hold")
        c = by.get(h.get("id")) if isinstance(h, dict) else None
        if not c or c["kind"] != "char" or o["kind"] != "prop":
            continue
        half = o["size"][1] * o["base"]["s"][1] / 2
        sc = list(o["base"]["s"])

        def at(t):
            s = shots.sample(c, t)
            w = _world(s, hand_local(c, h.get("hand"), t))
            return _r([w[0], w[1] - half, w[2]]), [0.0, round(s["r"][1], 4) + 0.0, 0.0]   # base.p 是底部中心
        p, r = at(0)
        o["base"] = {"p": p, "r": r, "s": sc}
        o["keys"] = []
        if c.get("keys") or c.get("pose_keys"):
            end = min(dur, max(float(k["t"]) for k in (c.get("keys") or []) + (c.get("pose_keys") or [])))
            n = max(1, min(MAX_KEYS - 1, int(math.floor(end * RATE + 0.5))))
            for i in range(n + 1):
                t = round(end * i / n, 3) + 0.0
                p, r = at(t)
                o["keys"].append({"t": t, "p": p, "r": r, "s": list(sc), "e": "lin"})
    return scene
