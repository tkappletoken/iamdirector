"""場景表的多角度與 720° 全景（LibTV P8，開關 STUDIO_SCENE_ANGLES，預設 off）。

網頁 studio_admin 與桌面 local/studio_local 都 import 這一份（只用標準庫）。
POST /api/scene-angles 只做「組要送的東西」：每個角度的提示詞與 /api/image-generate 的 body、
目錄裡哪些圖片模型做得出全景。**不打上游、不花錢、不寫庫**——報價與生成照舊走
/api/estimate 與 /api/image-generate（預扣、帳本、誰付錢都在那兩支），畫面上先報價、按了才送。

全景模型怎麼認（2026-12-05 唯讀查過正式目錄 /v2/models：463 個模型、89 個圖片模型，
沒有任何一個宣告全景，也沒有任何一個列出 2:1 的尺寸——所以正式站上「做全景」不會出現）：
    1. constraints.sizes 裡有寬剛好是高兩倍的 WxH（例 2048x1024）→ 用那個尺寸
    2. constraints.aspectRatios 有 "2:1" → 用 2048x1024
    3. 模型名稱、顯示名稱或說明寫了 panorama／equirectangular／全景 → 有 2:1 尺寸用它，沒有用 2048x1024
只給像素範圍、沒宣告比例的模型（sizes 是空的）**不算**：沒講就不猜，免得送出去才 400。
"""
import os
import re

FLAG = "STUDIO_SCENE_ANGLES"

# (key, 畫面上的名字, 給模型的那一句)。key 也是存在場景卡 refs[].role 的值。
ANGLES = (
    ("front", "正面", "front view: the camera faces the main side of the location"),
    ("reverse", "反打", "reverse angle: the camera is turned 180 degrees and looks back toward where the front view was taken"),
    ("left", "左側", "left side view: the camera is turned 90 degrees to the left of the front view"),
    ("right", "右側", "right side view: the camera is turned 90 degrees to the right of the front view"),
    ("top", "俯視", "high overhead view looking straight down on the whole location, showing its floor layout"),
)
KEYS = tuple(a[0] for a in ANGLES)
LABEL = {a[0]: a[1] for a in ANGLES}
PANO = "pano"
PANO_LABEL = "全景"
PANO_SIZE = "2048x1024"
ANGLE_SIZE = "1024x1024"          # 比照角色卡的 AI 補角度（每個圖片模型都收的那一格）

MAX_NAME = 40
MAX_DESC = 1000
MAX_MODELS = 300
SRC_OK = re.compile(r"^(asset://[A-Za-z0-9_.:-]{1,200}|https://[^\s\"'<>]{1,2000})$")
MODEL_OK = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._:/@+-]{0,159}$")
WXH = re.compile(r"^(\d{3,5})x(\d{3,5})$")
PANO_WORDS = re.compile(r"panoram|equirect|全景", re.I)


def mode():
    """只認 on；每次現讀（改環境變數不用重開）。"""
    return "on" if os.environ.get(FLAG, "off").strip().lower() == "on" else "off"


def angle_prompt(name, desc, key):
    view = dict((a[0], a[2]) for a in ANGLES)[key]
    out = ("Location reference, single view of the same place as the reference image: " + view + ". "
           "Keep the identical architecture, layout, materials, colours, lighting and time of day; "
           "it is the same location seen from another camera position. Empty set, no people, no text, wide shot.")
    return out + (" Location: " + desc if desc else (" Location: " + name if name else ""))


def pano_prompt(name, desc):
    out = ("Equirectangular 360-degree panorama of the same location as the reference image, 2:1 projection that covers "
           "the full 360 degrees around and 180 degrees up and down, horizon in the vertical centre, the left and right "
           "edges join seamlessly. Keep the identical architecture, materials, colours, lighting and time of day. "
           "Empty set, no people, no text.")
    return out + (" Location: " + desc if desc else (" Location: " + name if name else ""))


def _two_to_one(sizes):
    hits = []
    for s in sizes if isinstance(sizes, list) else []:
        m = WXH.match(str(s).strip())
        if m and int(m.group(1)) == 2 * int(m.group(2)):
            hits.append((abs(int(m.group(1)) - 2048), str(s).strip()))
    return min(hits)[1] if hits else None


def pano_size(model):
    """一個目錄項目 {id, label?, desc?, constraints?} 做不做得出全景：做得出回尺寸，做不出回 None。"""
    if not isinstance(model, dict):
        return None
    cons = model.get("constraints") if isinstance(model.get("constraints"), dict) else {}
    size = _two_to_one(cons.get("sizes"))
    if size:
        return size
    ratios = cons.get("aspectRatios") if isinstance(cons.get("aspectRatios"), list) else []
    if "2:1" in [str(r).strip() for r in ratios]:
        return PANO_SIZE
    words = " ".join(str(model.get(k) or "") for k in ("id", "label", "desc"))
    if PANO_WORDS.search(words):
        return PANO_SIZE
    return None


def pano_models(models):
    out = []
    for m in (models if isinstance(models, list) else [])[:MAX_MODELS]:
        mid = m.get("id") if isinstance(m, dict) else None
        if isinstance(mid, str) and MODEL_OK.match(mid):
            size = pano_size(m)
            if size:
                out.append({"id": mid, "size": size})
    return out


def body_for(key, name, desc, src, model, size=None):
    """/api/image-generate（與 /api/estimate）要的 body。key 是五個角度之一或 pano。"""
    if key == PANO:
        return {"model": model, "prompt": pano_prompt(name, desc), "size": size or PANO_SIZE, "image": [src]}
    return {"model": model, "prompt": angle_prompt(name, desc, key), "size": ANGLE_SIZE, "image": [src]}


def plan(body):
    """POST /api/scene-angles → (狀態碼, 回應)。

    收 {name, desc, src, model, have:[role…], want:[key…], models:[{id,label,desc,constraints}], panorama, pano_model}
    回 {angles:[{key,label,have}], missing:[key…], jobs:[{key,label,body}], panorama:{models:[{id,size}]}, pano_job?}
    jobs 只在給了 src 與 model 時才組（畫面先拿全景模型清單時兩者都可以不給）。
    """
    if not isinstance(body, dict):
        return 400, {"error": "格式不對"}
    name = body.get("name") if isinstance(body.get("name"), str) else ""
    desc = body.get("desc") if isinstance(body.get("desc"), str) else ""
    name, desc = name.strip()[:MAX_NAME], re.sub(r"\s+", " ", desc).strip()[:MAX_DESC]
    have = set(r for r in body.get("have") or [] if isinstance(r, str)) if isinstance(body.get("have"), list) else set()
    missing = [k for k in KEYS if k not in have]
    out = {"angles": [{"key": k, "label": LABEL[k], "have": k in have} for k in KEYS], "missing": missing,
           "panorama": {"models": pano_models(body.get("models"))}}
    src, model = body.get("src"), body.get("model")
    if src is None and model is None:
        return 200, out
    if not isinstance(src, str) or not SRC_OK.match(src.strip()):
        return 400, {"error": "先選一張這個場景的照片"}
    if not isinstance(model, str) or not MODEL_OK.match(model.strip()):
        return 400, {"error": "先挑一個圖片模型"}
    src, model = src.strip(), model.strip()
    want = body.get("want")
    keys = [k for k in KEYS if k in want] if isinstance(want, list) else missing
    out["jobs"] = [{"key": k, "label": LABEL[k], "body": body_for(k, name, desc, src, model)} for k in keys]
    if body.get("panorama") is True:
        pm = body.get("pano_model") if isinstance(body.get("pano_model"), str) else model
        hit = next((m for m in out["panorama"]["models"] if m["id"] == pm), None)
        if not hit:
            return 400, {"error": "這個模型做不出全景，換一個"}
        out["pano_job"] = {"key": PANO, "label": PANO_LABEL, "body": body_for(PANO, name, desc, src, pm, hit["size"])}
    return 200, out
