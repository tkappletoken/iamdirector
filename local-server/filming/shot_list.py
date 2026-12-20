"""鏡頭清單（plan 3d-forma-blender_03503c E2；開關 STUDIO_PREVIS_SHOT_LIST，預設 off）。

多鏡頭 build（D1）回的是每鏡的場景，要知道「第幾鏡、幾秒到幾秒、什麼景別、誰入鏡」得自己從 scene 推。
分鏡工具的做法是一鏡一列的表（Boords 的 shot list 試算表；Storyboard Pro 每格標長度，時間碼或格數）。
這裡照 build 的結果組出那張表，另外可以轉成 CSV 給試算表。只用標準庫（網頁與桌面共用）。

每一列：
    no        鏡號（1 起算，照 shots 的順序）
    key       鏡頭代號
    start／end  時間碼 HH:MM:SS:FF（24 格）；start_f／end_f／frames 是格數（end 不含）
    dur       秒數
    size／angle／move  景別、角度、運鏡；rig 的鏡頭是固定機位（move＝static），rig 寫類型
    chars     這一鏡中間那一格頭在畫面裡的角色（照名字；沒名字的不列）
    warnings  這一鏡的提醒數（碰撞、出畫、被擋）
"""
import csv
import io
import os

FLAG = "STUDIO_PREVIS_SHOT_LIST"
FPS = 24
COLUMNS = ("no", "key", "start", "end", "start_f", "end_f", "frames", "dur", "size", "angle", "move", "rig", "chars", "warnings")


def enabled(env=None):
    return str((env if env is not None else os.environ).get(FLAG, "off")).strip().lower() in ("on", "1", "true")


def frame(sec):
    return int(round(sec * FPS))


def timecode(f):
    """格數 → HH:MM:SS:FF。"""
    s, ff = divmod(int(f), FPS)
    m, ss = divmod(s, 60)
    h, mm = divmod(m, 60)
    return "%02d:%02d:%02d:%02d" % (h, mm, ss, ff)


def chars_in(scene, t):
    """t 秒那一格頭在畫面裡的角色名字（照物件順序）。"""
    from . import camera_path, camera_rigs
    cam = camera_path.sample_cam(scene["cam"], t)
    out = []
    for o in scene["objs"]:
        if o.get("kind") != "char" or not o.get("name"):
            continue
        xy = camera_rigs.project(cam, camera_rigs._head_pt(o, t), scene.get("aspect"))
        if xy is not None and abs(xy[0]) <= 1 and abs(xy[1]) <= 1:
            out.append(o["name"])
    return out


def _move_name(written, internal):
    """運鏡照描述檔寫的名字（shot_controls 的詞彙）；沒寫時把預演內部代號換回第一個對應的名字。"""
    if isinstance(written, str) and written:
        return written
    from .camera_moves import PREVIS
    return next((k for k, v in PREVIS.items() if v == internal), internal)


def rows(shots_out, rigs, desc_shots):
    """build 的 shots（D1 的形狀）＋每鏡的 rig（正規化過的，沒有就是 None）＋描述檔的 shots → 鏡頭清單。"""
    out = []
    for i, (s, r, ds) in enumerate(zip(shots_out, rigs, desc_shots)):
        sc = s["scene"]
        plan = sc["cam"].get("plan") or {}
        f0, f1 = frame(s["from"]), frame(s["to"])
        out.append({"no": i + 1, "key": s["key"], "start": timecode(f0), "end": timecode(f1),
                    "start_f": f0, "end_f": f1, "frames": f1 - f0, "dur": round(s["to"] - s["from"], 3),
                    "size": r["size"] if r else plan.get("size", "ms"), "angle": "eye" if r else plan.get("angle", "eye"),
                    "move": "static" if r else _move_name((ds.get("camera") or {}).get("move"), sc["cam"].get("move", "static")), "rig": r["type"] if r else "",
                    "chars": chars_in(sc, (s["to"] - s["from"]) / 2), "warnings": len(s.get("warnings") or [])})
    return out


def to_csv(rs):
    """鏡頭清單 → CSV 文字（第一列是欄名；chars 用「、」接起來）。"""
    buf = io.StringIO()
    w = csv.writer(buf, lineterminator="\n")
    w.writerow(COLUMNS)
    for r in rs:
        w.writerow(["、".join(r[c]) if c == "chars" else r[c] for c in COLUMNS])
    return buf.getvalue()
