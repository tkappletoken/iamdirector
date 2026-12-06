import os
import re

SCHEME = "motion-template://"

TEMPLATES = (
    ("walk", "走路", 4, "從畫面左邊走到右邊，正常速度"),
    ("run", "跑步", 3, "從畫面左邊快速跑到右邊"),
    ("turn", "轉身", 3, "站在原地，從背對鏡頭轉成面對鏡頭"),
    ("approach", "走向鏡頭", 4, "從遠處朝鏡頭走過來，停在近處"),
    ("pace", "來回踱步", 5, "在原地附近左右來回走兩趟"),
)
IDS = tuple(t[0] for t in TEMPLATES)
_ID = re.compile(r"^[a-z][a-z0-9_]{0,31}$")

class MotionError(Exception):
    def __init__(self, code, msg):
        super().__init__(msg)
        self.code, self.msg = code, msg

def enabled():
    return os.environ.get("STUDIO_MOTION_REF", "off").strip().lower() == "on"

def listing():
    return [{"id": i, "label": l, "seconds": s, "about": a, "url": SCHEME + i} for i, l, s, a in TEMPLATES]

def video_ref_why(model):
    m = str(model or "")
    if re.search(r"seedance-2\.(0|5)", m, re.I):
        return ""
    return "%s 不收參考影片（目前只有 Seedance 2.0／2.5 收）" % (m or "這個模型")

def template_of(url):
    if isinstance(url, str) and url.startswith(SCHEME):
        return url[len(SCHEME):]
    return None

def resolve(body, url_for):
    if not enabled() or not isinstance(body, dict) or not isinstance(body.get("input_references"), list):
        return body
    refs = body["input_references"]
    if not any(isinstance(r, dict) and template_of(r.get("url")) is not None for r in refs):
        return body
    why = video_ref_why(body.get("model"))
    if why:
        raise MotionError(400, why + "：動作模板是參考影片，換 Seedance 2.0／2.5 再用")
    out = []
    for r in refs:
        tid = template_of(r.get("url")) if isinstance(r, dict) else None
        if tid is None:
            out.append(r)
            continue
        if not _ID.match(tid) or tid not in IDS:
            raise MotionError(400, "沒有這個動作模板：%s（可用：%s）" % (tid[:40], "、".join(IDS)))
        out.append(dict(r, type="video", url=url_for(tid), role="reference_video"))
    return dict(body, input_references=out)
