"""3D 預演的燈光預設（plan 3d-forma-blender_03503c A9；開關 STUDIO_PREVIS_LIGHTS，預設 off）。

原本編輯器寫死半球光＋一盞平行光、Blender 用 Workbench 的預設棚燈，兩邊都不能控制，也對不上。
這裡給一份燈光定義，previs/core.js resolveLights() 逐項相同（tests/test_previs_lights.py 用 Node 對照）：

    scene["lights"] = {"preset": "day"|"window"|"night"|"three_point"|"silhouette", "az": 0, "intensity": 1}
      az         整組燈繞 y 軸轉幾度（正＝往 +x 那邊轉）；可省
      intensity  整體亮度倍數 0–3；可省

    resolve(spec) → {"lights": [{"name", "dir": [x,y,z]（從主體指向燈，單位向量，y 朝上）, "color": "#rrggbb", "energy"}],
                     "ambient": {"color", "energy"}}
      方位：az 0＝燈在 +z（預設攝影機那一側、正面打光）；負的 az＝從畫面左邊（−x）來；el＝仰角（度）
      energy 用 Blender 太陽燈的單位（W/m²）；three 的 DirectionalLight 用同一個數字（編輯器那邊不做物理換算，只求方向與相對強弱一致）

沒有 lights 的場景什麼都不變（編輯器照舊半球光＋平行光、Blender 照舊 Workbench）。只用標準庫。
"""
import math
import os

FLAG = "STUDIO_PREVIS_LIGHTS"
PRESETS = {
    # name: (燈 [(名稱, az, el, 顏色, 強度)], 環境光 (顏色, 強度))
    "day": ([("key", -35, 55, "#fff4e0", 3.0)], ("#bcd0ee", 0.6)),
    "window": ([("key", -80, 20, "#fff1d6", 2.6)], ("#7f8796", 0.22)),
    "night": ([("key", 30, 40, "#9fb4ff", 0.6)], ("#1c2438", 0.08)),
    "three_point": ([("key", -45, 35, "#ffffff", 2.6), ("fill", 50, 15, "#ffffff", 0.8), ("back", 180, 45, "#ffffff", 1.8)],
                    ("#9aa0aa", 0.15)),
    "silhouette": ([("back", 180, 12, "#ffe6c2", 4.0)], ("#2a2a30", 0.03)),
}
NAMES = tuple(PRESETS)


class LightsError(ValueError):
    pass


def enabled(env=None):
    env = os.environ if env is None else env
    return str(env.get(FLAG, "off")).strip().lower() == "on"


def _r(v):
    return math.floor(v * 1e6 + 0.5) / 1e6 + 0.0      # ＝JS Math.round(v·1e6)/1e6（.5 往正無限大進位）


def normalize(spec, where="lights"):
    if not isinstance(spec, dict):
        raise LightsError("%s 要是物件" % where)
    extra = set(spec) - {"preset", "az", "intensity"}
    if extra:
        raise LightsError("%s 不認得的欄位 %s" % (where, "、".join(sorted(extra))))
    if spec.get("preset") not in PRESETS:
        raise LightsError("%s.preset 只能是 %s" % (where, "／".join(NAMES)))
    out = {"preset": spec["preset"]}
    for k, lo, hi in (("az", -360, 360), ("intensity", 0, 3)):
        if k in spec:
            v = spec[k]
            if isinstance(v, bool) or not isinstance(v, (int, float)) or not lo <= v <= hi:
                raise LightsError("%s.%s 要是 %s–%s 的數字" % (where, k, lo, hi))
            out[k] = float(v)
    return out


def resolve(spec):
    """{preset, az, intensity} → 燈的方向、顏色、強度（＝core.js resolveLights）。"""
    lights, (amb_c, amb_e) = PRESETS[spec["preset"]]
    rot = spec.get("az", 0.0)
    k = spec.get("intensity", 1.0)
    out = []
    for name, az, el, col, e in lights:
        a, b = math.radians(az + rot), math.radians(el)
        out.append({"name": name, "dir": [_r(math.sin(a) * math.cos(b)), _r(math.sin(b)), _r(math.cos(a) * math.cos(b))],
                    "color": col, "energy": _r(e * k)})
    return {"lights": out, "ambient": {"color": amb_c, "energy": _r(amb_e * k)}}
