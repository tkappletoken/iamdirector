"""剪輯表匯出（plan 3d-forma-blender_03503c E6；開關 STUDIO_PREVIS_EDL，預設 off）。

多鏡頭的切點只存在 build 回應與 .blend／.glb 的標記裡，剪輯軟體讀不到。Storyboard Pro 的做法是匯出 EDL／XML／AAF，
保留每格的長度。這裡照多鏡頭 build（D1）的結果寫 CMX3600 EDL：一鏡一個事件，來源與錄製時間碼都照 from／to（24 格、
不丟格），片段名是鏡頭代號。時間碼的換算跟鏡頭清單（E2）同一套。只用標準庫（網頁與桌面共用）。

    cmx3600(shots_out, title="PREVIS") → EDL 文字
"""
import os

from .shot_list import frame, timecode

FLAG = "STUDIO_PREVIS_EDL"
REEL = "AX"


def enabled(env=None):
    return str((env if env is not None else os.environ).get(FLAG, "off")).strip().lower() in ("on", "1", "true")


def cmx3600(shots_out, title="PREVIS"):
    lines = ["TITLE: %s" % title, "FCM: NON-DROP FRAME", ""]
    for i, s in enumerate(shots_out):
        a, b = timecode(frame(s["from"])), timecode(frame(s["to"]))
        lines.append("%03d  %-8s V     C        %s %s %s %s" % (i + 1, REEL, a, b, a, b))
        lines.append("* FROM CLIP NAME: %s" % " ".join(str(s["key"]).split()))
        lines.append("")
    return "\n".join(lines)
