"""桌子是桌面加四隻腳，不是實心方盒（plan 3d-forma-blender_03503c B1；開關 STUDIO_PREVIS_TABLE_LEGS，預設 off）。

預設道具全部是實心方盒。坐在桌邊時，人偶的大腿和小腿伸進桌面下方，碰撞檢查一定判成穿模
（椅子離桌子中心 0.6 公尺的正常咖啡桌距離就報 5–14 公分）。Blender、forma 的桌子都是桌面＋桌腳，
這裡也一樣：開關打開時，table／cafe 預設帶 parts（跟 A2 基本形狀道具同一種格式），
所以碰撞（clearance）、Blender、.glb、previs 畫面都讀同一份零件，不用各自再定義一次。

    parts(preset, size)   size＝[寬, 高, 深]（公尺）→ 零件串；不是桌類回 None
    enabled()             開關（STUDIO_PREVIS_TABLE_LEGS=on 才開）

B5：椅子（chair）也一樣是零件：椅面＋椅背＋四腳，椅面高 45 公分（＝scene.SEAT_CM），坐上去仍然 0 筆重疊、
椅子塞到桌面下也不撞。

previs/core.js furnitureParts() 逐項相同（tests/test_previs_table_legs.py 用 Node 對照）。只用標準庫。
"""
import os

FLAG = "STUDIO_PREVIS_TABLE_LEGS"
TABLES = ("table", "cafe")
KINDS = TABLES + ("chair",)
SEAT = 0.45       # 椅面高（公尺）＝scene.SEAT_CM["chair"]
TOP = 0.04        # 桌面厚（公尺）；矮桌最多佔高度的 3 成
LEG = 0.05        # 桌腳粗（方柱邊長）；窄桌最多佔寬、深的 2 成
INSET = 0.04      # 桌腳離桌邊；窄桌最多佔寬、深的 1 成
COLOR = "#9ea3aa"  # ＝core.js NEUTRAL.prop，畫出來的顏色跟以前的方盒相同


def enabled(env=None):
    env = os.environ if env is None else env
    return str(env.get(FLAG, "off")).strip().lower() == "on"


def _r(v):
    return round(v, 4) + 0.0


def _legs(w, d, lh, leg):
    ix = min(INSET, w * 0.1) + leg / 2
    iz = min(INSET, d * 0.1) + leg / 2
    return [{"shape": "box", "size": [_r(leg), _r(lh), _r(leg)],
             "at": [_r(sx * (w / 2 - ix)), _r(lh / 2), _r(sz * (d / 2 - iz))], "rot": [0, 0, 0], "color": COLOR}
            for sx, sz in ((-1, -1), (1, -1), (1, 1), (-1, 1))]


def parts(preset, size):
    if preset not in KINDS:
        return None
    w, h, d = (float(c) for c in size)
    if preset == "chair":                 # 椅面＋四腳＋椅背（椅背在 −z：人坐上去面向 +z）
        s = min(SEAT, h)
        t = min(TOP, s * 0.3)
        leg = min(LEG, w * 0.2, d * 0.2)
        out = [{"shape": "box", "size": [_r(w), _r(t), _r(d)], "at": [0.0, _r(s - t / 2), 0.0], "rot": [0, 0, 0], "color": COLOR}]
        out += _legs(w, d, s - t, leg)
        if h - s > 0.01:
            bd = min(TOP, d * 0.2)
            out.append({"shape": "box", "size": [_r(w), _r(h - s), _r(bd)], "at": [0.0, _r(s + (h - s) / 2), _r(-(d / 2 - bd / 2))],
                        "rot": [0, 0, 0], "color": COLOR})
        return out
    t = min(TOP, h * 0.3)
    leg = min(LEG, w * 0.2, d * 0.2)
    out = [{"shape": "box", "size": [_r(w), _r(t), _r(d)], "at": [0.0, _r(h - t / 2), 0.0], "rot": [0, 0, 0], "color": COLOR}]
    return out + _legs(w, d, h - t, leg)
