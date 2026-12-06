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
