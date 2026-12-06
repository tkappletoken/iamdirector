import os
import re

FLAG = "STUDIO_SCENE_ANGLES"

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
ANGLE_SIZE = "1024x1024"

MAX_NAME = 40
MAX_DESC = 1000
MAX_MODELS = 300
SRC_OK = re.compile(r"^(asset://[A-Za-z0-9_.:-]{1,200}|https://[^\s\"'<>]{1,2000})$")
MODEL_OK = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._:/@+-]{0,159}$")
WXH = re.compile(r"^(\d{3,5})x(\d{3,5})$")
PANO_WORDS = re.compile(r"panoram|equirect|全景", re.I)

def mode():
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
    if key == PANO:
        return {"model": model, "prompt": pano_prompt(name, desc), "size": size or PANO_SIZE, "image": [src]}
    return {"model": model, "prompt": angle_prompt(name, desc, key), "size": ANGLE_SIZE, "image": [src]}

def plan(body):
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
