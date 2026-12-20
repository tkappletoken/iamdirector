"""伺服器端的作品範本（P2，2026-11-19 核准的設計）。

第一個是「迷因短片」：一鏡到底、鏡頭固定、9:16、11–15 秒；前段情境 → 第 N 秒反轉 → 後段暴走。
提示詞骨架、negative、只用環境音都寫在這裡，使用者（或 Agent）只填三個欄位——Agent 改不掉 negative：
送件的 payload 由伺服器從這裡組（/api/works/quote），不收 Agent 自己寫的。

骨架照兩支已上架的實際作品寫（
「主人不在家的時候」「寵物照的真相」）。後製計畫（字卡、白閃、自動對齊反轉點）跟作品一起存，
匯出時（export_spec 的 captions／effects／twist）照它組。

網頁版與桌面版本機模式共用這一份，只 import 標準庫。
"""
import re

MODEL = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._:/@+-]{0,79}$")
STYLES = ("meme", "memebox")
CAP_SIZES = ("l", "xl", "xxl")        # 跟 twist.SIZES 一致（tests/test_templates 守）
RESOLUTIONS = ("720p", "1080p")
# 專有名字的粗判（只拿來警告）：大寫開頭、不是英文常見的句首字。Max、Luna 會被抓到，The、At 不會
_NAME = re.compile(r"\b[A-Z][a-z]{1,}\b")
_COMMON = {"The", "A", "An", "At", "In", "On", "For", "Then", "When", "They", "He", "She", "It", "We", "His", "Her",
           "Their", "This", "That", "After", "Before", "Suddenly", "Both", "Two", "One", "First", "Finally", "And", "But",
           "Static", "Only", "Photorealistic", "Characters", "Everything", "With", "While", "As", "Its", "Our", "There"}


class TemplateError(Exception):
    def __init__(self, code, msg):
        super().__init__(msg)
        self.code = code
        self.msg = msg


MEME = {
    "id": "meme",
    "name": "迷因短片",
    "aspect_ratio": "9:16",
    "seconds": (11, 15),
    "model": "gputw/minimax-h3",
    # 固定鏡頭、一鏡到底、只要環境音；不要人、不要字（字卡是後製燒上去的）。這一份內建、不能刪，頻道可以用
    # extra_negative 往後接（實測要的 humans／hands／extra animals／collar／leash／text／watermark 都在裡面）
    "negative_prompt": ("humans, hands, extra animals, collar, leash, text, watermark, subtitles, camera movement, "
                        "camera shake, zoom, cuts, scene change, music"),
    # gputw/minimax-h3 照解析度計價：沒帶 resolution 上游回 400 validation_error（11-19 第一次實戰卡住）
    "resolution": "720p",
    "fields": {
        "setup": "前段情境（反轉之前，畫面上在做什麼）",
        "twist_at": "第幾秒反轉",
        "chaos": "後段暴走的內容（反轉之後到結尾）",
        "seconds": "總長 11–15 秒（預設 15）",
        "characters": "角色外觀描述（選填，300 字以內；例如「小白: a fluffy cream-colored toy poodle; 橘子: an orange tabby cat」）",
        "resolution": "解析度（720p 或 1080p，預設 720p；這個模型照解析度計價）",
        "extra_negative": "追加的 negative（選填，200 字以內；接在範本內建的那一份後面，內建的刪不掉）",
        "props": "道具（選填，120 字以內；明確寫進提示詞，例如 she wears a headband and a whistle clearly visible）",
        "visual_cues": "一定要看得見的元素（選填，120 字以內；例如 visible rain streaks and puddles）",
        "allow_cuts": "允許切鏡頭（選填，預設 false＝一鏡到底；true＝提示詞不寫一鏡到底、negative 拿掉 cuts／scene change）",
        "count_animals": "characters 寫了幾個角色就加一句「Only N animals in the entire video」（預設 true；false＝不加；"
                         "1–9 的數字＝直接用這個數，characters 數不出來也加）",
        "cap_setup": "前段字卡（選填，40 字以內）",
        "cap_twist": "反轉之後的字卡（選填，40 字以內）",
        "flash_before": "反轉前幾秒閃一下白光（選填，0.3–3 秒；例如拍照的閃光）",
        "style": "字卡樣式：meme（白字黑描邊，預設）或 memebox（黑字白底）",
        "cap_size": "字卡字級：l（預設，畫面高度 4.1%）、xl（5.5%）、xxl（7.5%，手機上最清楚）",
        "model": "模型（選填，預設 gputw/minimax-h3）",
        "first_frame": "首幀（選填；圖片網址或 asset://，不收 data URI——欄位存在作品裡；長片接力的上一段最後一格）",
        "last_frame": "尾幀（選填；同上。模型能力表沒實測過的寫法會直接擋）",
    },
}
FRAME_MAX = 2000
FRAME_OK = re.compile(r"^(https?://|asset://)\S+$", re.I)


def _model_caps():
    """cli/appletoken/core/model_caps.py（M2：各家吃首尾幀的哪個欄位，只有一份）。用檔案路徑載入，
    不經 appletoken.core 的 __init__；映像（COPY cli/appletoken/）與桌面版（MCP_PACKAGE_FILES）都在同一個相對位置。"""
    import importlib.util
    import os
    p = os.path.join(os.path.dirname(os.path.abspath(__file__)), "cli", "appletoken", "core", "model_caps.py")
    spec = importlib.util.spec_from_file_location("_iamdirector_model_caps", p)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod
TEMPLATES = {"meme": MEME}


def _text(fields, k, limit, required=False):
    v = fields.get(k)
    if v is None or v == "":
        if required:
            raise TemplateError(400, "%s 要填（%s）" % (k, MEME["fields"][k]))
        return ""
    if not isinstance(v, str):
        raise TemplateError(400, "%s 要是字串" % k)
    v = " ".join(v.split())
    if len(v) > limit:
        raise TemplateError(400, "%s 太長（最多 %d 字）" % (k, limit))
    return v


def _num(fields, k, lo, hi, default=None):
    v = fields.get(k, default)
    if v is None:
        return None
    if isinstance(v, bool) or not isinstance(v, (int, float)) or not lo <= v <= hi:
        raise TemplateError(400, "%s 要是 %s–%s 之間的數字" % (k, lo, hi))
    return round(float(v), 2)


def _flag(fields, k, default):
    v = fields.get(k, default)
    if v is None:
        return default
    if not isinstance(v, bool):
        raise TemplateError(400, "%s 要是 true 或 false" % k)
    return v


def count_characters(chars):
    """characters 寫了幾個角色：「小白: …; 橘子: …」這種每一段都是「名字: 描述」的才數得出來（1–9 個）；
    數不出來回 None（那就不加 Only N animals 那一句，不亂猜）。"""
    parts = [p.strip() for p in re.split(r"[;；\n]", chars or "") if p.strip()]
    if not parts or len(parts) > 9 or not all(re.match(r"^[^:：]{1,40}[:：]\s*\S", p) for p in parts):
        return None
    return len(parts)


def meme(fields):
    """迷因短片：欄位 → {"shot": 送件的 payload（伺服器組，不收外面的）, "post": 後製計畫, "prompt": 分鏡文字}。"""
    if not isinstance(fields, dict):
        raise TemplateError(400, "fields 要是物件")
    unknown = sorted(k for k in fields if k not in MEME["fields"])
    if unknown:
        raise TemplateError(400, "迷因短片範本沒有這些欄位：%s" % "、".join(unknown))
    lo, hi = MEME["seconds"]
    seconds = int(_num(fields, "seconds", lo, hi, default=hi))
    setup = _text(fields, "setup", 600, required=True)
    chaos = _text(fields, "chaos", 600, required=True)
    if fields.get("twist_at") is None:
        raise TemplateError(400, "twist_at 要填（%s）" % MEME["fields"]["twist_at"])
    twist_at = _num(fields, "twist_at", 2, seconds - 2)
    chars = _text(fields, "characters", 300)
    res = fields.get("resolution") or MEME["resolution"]
    if res not in RESOLUTIONS:
        raise TemplateError(400, "resolution 只能是 %s" % "／".join(RESOLUTIONS))
    extra_neg = _text(fields, "extra_negative", 200).strip(" ,，")
    props = _text(fields, "props", 120)
    cues = _text(fields, "visual_cues", 120)
    allow_cuts = _flag(fields, "allow_cuts", False)
    ca = fields.get("count_animals")
    if isinstance(ca, int) and not isinstance(ca, bool):        # 使用回饋 #1-8：直接給數字
        if not 1 <= ca <= 9:
            raise TemplateError(400, "count_animals 要是 true／false，或 1–9 的數字")
        n_animals = ca
    else:
        n_animals = count_characters(chars) if _flag(fields, "count_animals", True) else None
    flash = _num(fields, "flash_before", 0.3, 3)
    style = fields.get("style") or "meme"
    if style not in STYLES:
        raise TemplateError(400, "style 只能是 %s" % "／".join(STYLES))
    cap_size = fields.get("cap_size")                      # 11-20 使用回饋：預設字太小；不帶＝跟以前一樣（l）
    if cap_size is not None and cap_size not in CAP_SIZES:
        raise TemplateError(400, "cap_size 只能是 %s" % "／".join(CAP_SIZES))
    model = fields.get("model") or MEME["model"]
    if not isinstance(model, str) or not MODEL.match(model):
        raise TemplateError(400, "model 不合法")

    tw = ("%g" % twist_at)
    # 不帶新欄位時，提示詞與 negative 跟 2026-11-19 第一批真片那一版逐字一樣，只多「Only N animals」這一句
    # （characters 數得出幾個角色才加；count_animals=false 關掉）。tests/test_templates.py 守著逐字相同
    opening = ("Static locked-off camera, %d-second video, full-body wide framing, no camera movement." % seconds
               if allow_cuts else
               "Static locked-off camera, one continuous %d-second shot, full-body wide framing, "
               "no camera movement, no cuts." % seconds)
    prompt = " ".join(x for x in (
        opening,
        ("Characters: %s." % chars.rstrip(".")) if chars else "",
        ("Only %d %s in the entire video." % (n_animals, "animal" if n_animals == 1 else "animals")) if n_animals else "",
        ("Props: %s." % props.rstrip(".")) if props else "",
        ("Clearly visible: %s." % cues.rstrip(".")) if cues else "",
        "For the first %s seconds: %s" % (tw, setup.rstrip(".") + "."),
        ("At %g seconds a bright white camera flash goes off once." % max(0.0, twist_at - flash)) if flash else "",
        "At exactly %s seconds everything suddenly flips: %s, continuing until the end." % (tw, chaos.rstrip(".")),
        "Only natural ambient sound from the scene, no music, no speech.",
        "Photorealistic, funny viral video, no text.") if x)

    builtin = MEME["negative_prompt"]
    if allow_cuts:                                        # 允許切鏡頭：cuts、scene change 從內建的那一份拿掉
        builtin = builtin.replace(", cuts, scene change", "")
    if n_animals:                                         # 數得出幾個角色：多出來的動物一律不要
        builtin += ", third animal"
    negative = builtin + (", " + extra_neg if extra_neg else "")
    shot = {"model": model, "prompt": prompt, "seconds": seconds, "aspect_ratio": MEME["aspect_ratio"],
            "resolution": res, "negative_prompt": negative, "generate_audio": True}
    frames = {}
    for k in ("first_frame", "last_frame"):               # M2（長片接力 fb2-long a）：沒給＝shot 一字不差
        v = fields.get(k)
        if v in (None, ""):
            continue
        if not isinstance(v, str) or len(v) > FRAME_MAX or not FRAME_OK.match(v.strip()):
            raise TemplateError(400, "%s 要是圖片網址或 asset://（%d 字內；不收 data URI，先用 asset_upload）" % (k, FRAME_MAX))
        frames[k] = v.strip()
    if frames:
        mc = _model_caps()
        try:
            extra, notes = mc.frames_payload(model, frames.get("first_frame"), frames.get("last_frame"))
        except mc.CapsError as e:
            raise TemplateError(400, str(e))
        shot.update(extra)
    warnings = []
    if frames and notes:
        warnings.append("%s 的首尾幀還沒實測過（%s）：照工作台預設的寫法送，結果不保證" % (model, "、".join(notes)))
    if not chars:
        names = sorted({w for w in _NAME.findall(setup + " " + chaos) if w not in _COMMON})
        if names:
            warnings.append("提示詞裡有名字（%s），但 characters 是空的：模型不知道這些名字長什麼樣子，"
                            "請在 characters 寫外觀描述（例如 Max: a fluffy cream-colored toy poodle）" % "、".join(names))
    captions = []
    c1, c2 = _text(fields, "cap_setup", 40), _text(fields, "cap_twist", 40)
    if c1:
        captions.append(dict({"text": c1, "start": 0, "end": "twist", "pos": "top", "style": style},
                             **({"size": cap_size} if cap_size else {})))
    if c2:
        captions.append(dict({"text": c2, "start": "twist", "end": "end", "pos": "top", "style": style},
                             **({"size": cap_size} if cap_size else {})))
    effects = []
    if flash:
        effects.append({"type": "white_flash", "start": "twist-%g" % flash, "end": "twist-%g" % max(0.0, flash - 0.15)})
    post = {"captions": captions, "effects": effects, "twist": {"auto": True, "hint": twist_at},
            "format": {"aspect": "9:16", "resolution": "1080p", "fps": 30, "fit": "crop"}}
    return {"template": "meme", "fields": dict(fields), "shot": shot, "post": post,
            "prompt": prompt, "seconds": seconds, "negative_prompt": negative, "builtin_negative": builtin,
            "warnings": warnings}


def clone_plan(src, name=None, fields=None, shots=None):
    """複製一部作品（使用回饋 #1 第 5 條）：src＝studio_store.work_get 的結果。
    範本作品：fields 合併在原本的欄位上（值給 None＝拿掉那一欄），由範本程式重新組；一般作品：shots 不給就沿用原本的。
    回 (名字, 分鏡, meta 或 None, warnings)。"""
    new_name = (name or "").strip() or ((src.get("name") or "作品")[:56] + " 副本")
    if src.get("template"):
        if shots is not None:
            raise TemplateError(400, "範本作品的分鏡由範本組：要改請給 fields")
        merged = dict(src.get("fields") or {})
        for k, v in (fields or {}).items():
            if v is None:
                merged.pop(k, None)
            else:
                merged[k] = v
        tp = build(src["template"], merged)
        return new_name, [{"prompt": tp["prompt"], "seconds": tp["seconds"]}], \
            {"template": tp["template"], "fields": tp["fields"]}, tp["warnings"]
    if fields:
        raise TemplateError(400, "這部作品不是用範本建的，沒有 fields 可以改：要改請給 shots")
    return new_name, shots if shots is not None else src.get("shots") or [], None, []


def build(template, fields):
    t = TEMPLATES.get(template)
    if not t:
        raise TemplateError(400, "沒有這個範本：%s（有 %s）" % (template, "、".join(TEMPLATES)))
    return meme(fields)


# ── 迷因短片一鍵匯出（桌面本機與網頁版共用；11-29 功能分歧報告第 2 條）──
JOB_ID_OK = re.compile(r"^[A-Za-z0-9_-]{1,64}$")


def work_export_request(tp, body):
    """作品的後製計畫（字卡、白閃、反轉點）＋這一支成片 → 匯出的請求（給 /api/export 那條路）。
    tp 是 build() 的結果；body 收 project_id、job_id、overrides（只收 captions／effects／twist）、captions:"none"、pipeline。
    回 (None, 請求) 或 (400, {"error": …})。格式固定照範本（9:16 1080p 裁切填滿）。"""
    jid = body.get("job_id")
    if not isinstance(jid, str) or not JOB_ID_OK.match(jid):
        return 400, {"error": "job_id 不合法"}
    post = dict(tp["post"])
    ov = body.get("overrides") or {}
    if not isinstance(ov, dict) or any(k not in ("captions", "effects", "twist") for k in ov):
        return 400, {"error": "overrides 只收 captions／effects／twist"}
    if ov.get("captions") == "none":                  # 11-20 使用回饋：放錯位置很常見，overrides 裡也認（＝頂層 captions:"none"）
        ov = {k: v for k, v in ov.items() if k != "captions"}
        body = dict(body, captions="none")
    post.update(ov)
    # 無字版（11-20 使用者：「幽默感不是這樣來的」，笑點靠畫面）：captions:"none" 不燒字卡，白閃與反轉點照舊。
    # 沒帶＝跟以前一樣照範本的字卡（預設不變）
    if "captions" in body:
        if body["captions"] != "none":
            return 400, {"error": "captions 只能是 \"none\"（不燒字卡）；要改字卡內容請用 overrides.captions"}
        post["captions"] = []
    req = {"project_id": body.get("project_id"), "format": post["format"],
           "video": [{"job": jid, "in": 0, "out": float(tp["seconds"])}], "audio": [{"lane": "A1", "job": jid, "at": 0, "in": 0,
           "dur": float(tp["seconds"])}], "cues": [], "subtitles": "none", "disclosure": {"on": False},
           "captions": post["captions"], "effects": post["effects"], "twist": post["twist"]}
    # 後製積木（PB2）：可以多帶 pipeline（積木的開關／順序／簡單參數）
    if "pipeline" in body:
        req["pipeline"] = body["pipeline"]
    return None, req
