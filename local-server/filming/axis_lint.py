"""跨鏡頭 180 度線檢查（plan 3d-forma-blender_03503c D2；開關 STUDIO_PREVIS_AXIS_LINT）。

相鄰兩鏡切過去時，同一對角色如果都在畫面裡，攝影機要留在兩人連線的同一側；跳到另一側（跳軸），
兩人在畫面上會左右對調，觀眾以為他們換了位置。這裡只提醒、不改機位（有時候是刻意的）。

判斷左右用 camera_rigs._side（跟過肩、正反打排機位同一套）：連線的法向量一律轉成朝 +z 那一側，
攝影機在法向量那一邊＝front，另一邊＝back，誰當 A 誰當 B 都一樣。
攝影機離連線不到 NEAR 公尺（幾乎站在線上）不判，兩人站得太近分不出連線也不判。只用標準庫。
"""
import os

from . import camera_rigs
from .shots import sample

FLAG = "STUDIO_PREVIS_AXIS_LINT"
NEAR = 0.05                 # 公尺：攝影機離連線比這個近就不判（站在線上，往哪邊都說得通）


def enabled(env=None):
    return str((env if env is not None else os.environ).get(FLAG, "off")).strip().lower() in ("on", "1", "true")


def _cam_point(cam, end):
    """攝影機在這一鏡開頭（end=False）或結尾（end=True）的位置與機位。"""
    ks = cam.get("keys") or []
    if ks:
        k = ks[-1] if end else ks[0]
        return {"p": k["p"], "look": k["look"], "mm": k["mm"], "roll": k.get("roll", 0)}
    return cam["base"]


def _in_frame(b, scene, o, t):
    xy = camera_rigs.project(b, camera_rigs._head_pt(o, t), scene.get("aspect"))
    return xy is not None and abs(xy[0]) <= 1 and abs(xy[1]) <= 1


def _side_of(b, pa, pb):
    """攝影機在連線的哪一側：1＝front、−1＝back、0＝分不出來。"""
    try:
        n = camera_rigs._side(pa, pb, "front")
    except camera_rigs.RigError:
        return 0
    d = (b["p"][0] - pa[0]) * n[0] + (b["p"][2] - pa[2]) * n[1]
    return 0 if abs(d) < NEAR else (1 if d > 0 else -1)


def _chars(scene):
    return {o.get("name") or o["id"]: o for o in scene["objs"] if o.get("kind") == "char"}


def jumps(shots):
    """shots：[{key, scene}]（build 排好機位的場景，照剪接順序）。→ [{from, to, pair, text}]。"""
    out = []
    for prev, cur in zip(shots, shots[1:]):
        a_sc, b_sc = prev["scene"], cur["scene"]
        ca, cb = _cam_point(a_sc["cam"], True), _cam_point(b_sc["cam"], False)
        ta, tb = a_sc["dur"], 0.0
        A, B = _chars(a_sc), _chars(b_sc)
        names = sorted(set(A) & set(B))
        for i, n1 in enumerate(names):
            for n2 in names[i + 1:]:
                if not all(_in_frame(ca, a_sc, A[n], ta) for n in (n1, n2)):
                    continue
                if not all(_in_frame(cb, b_sc, B[n], tb) for n in (n1, n2)):
                    continue
                s1 = _side_of(ca, sample(A[n1], ta)["p"], sample(A[n2], ta)["p"])
                s2 = _side_of(cb, sample(B[n1], tb)["p"], sample(B[n2], tb)["p"])
                if s1 * s2 < 0:
                    out.append({"from": prev["key"], "to": cur["key"], "pair": [n1, n2],
                                "text": "%s→%s：攝影機跳到「%s」「%s」連線的另一邊，兩人在畫面上會左右對調"
                                        % (prev["key"], cur["key"], n1, n2)})
    return out
