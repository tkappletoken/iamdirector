"""動作參考的內建模板（影片分析 P1，開關 STUDIO_MOTION_REF，預設關）。

模板是灰模（filming blockout，本機 Blender 渲染、不花錢、不用 AI 生成）的短動作片，
當成 reference_video 送：**只用現有的 input_references 槽**，不另開欄位。
畫面與 Agent 在 url 寫 `motion-template://<id>`，伺服器送上游之前換成真的網址：

    網頁版   S3 的預簽網址（studio_admin._motion_template_url；上游報價時就把網址轉存，所以短效就夠）
    桌面版   App 附的檔案（motion_templates/<id>.mp4）換成 data URI（studio_local）

這一支是唯一一份清單：網頁、桌面、MCP 工具都讀這裡。純標準庫、不碰網路與檔案。
模板檔由 scripts/render_motion_templates.py 渲染（同一份清單）。
"""
import os
import re

SCHEME = "motion-template://"

# id、名稱、秒數、說明（給 Agent 與畫面）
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
    """STUDIO_MOTION_REF=on 才開（預設關）。每次現讀。"""
    return os.environ.get("STUDIO_MOTION_REF", "off").strip().lower() == "on"


def listing():
    return [{"id": i, "label": l, "seconds": s, "about": a, "url": SCHEME + i} for i, l, s, a in TEMPLATES]


def video_ref_why(model):
    """這個模型收不收參考影片：收回 ''，不收回原因。跟 ui2.html 的 window.__VIDEO_REF_WHY__ 同一條規則
    （目前只有 Seedance 2.0／2.5 收；tests/test_video_insights.py 拿同一組模型比對兩邊）。"""
    m = str(model or "")
    if re.search(r"seedance-2\.(0|5)", m, re.I):
        return ""
    return "%s 不收參考影片（目前只有 Seedance 2.0／2.5 收）" % (m or "這個模型")


def template_of(url):
    """`motion-template://walk` → 'walk'；不是模板網址回 None。"""
    if isinstance(url, str) and url.startswith(SCHEME):
        return url[len(SCHEME):]
    return None


def resolve(body, url_for):
    """把 input_references 裡的 `motion-template://<id>` 換成 url_for(id)。

    開關關著或沒有模板網址：原樣回傳（同一個物件）。不認得的 id、模型不收參考影片：MotionError(400)。
    url_for 拿不到檔（還沒上架）就自己丟 MotionError（503）。"""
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
