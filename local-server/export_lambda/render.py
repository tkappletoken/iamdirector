"""時間軸匯出 mp4 的拼接邏輯（計畫 b7eca9 c5／r2-13，2026-11-03）。**純標準庫**。

同一份程式給兩個執行者用，所以「怎麼拼」只有這一份：

    export_lambda/handler.py   AWS Lambda（S3 讀、S3 寫；ffmpeg 在 Lambda layer）
    scripts/export_local.py    本機（假的 S3＝一個資料夾；ffmpeg 用這台的）

伺服器（studio_admin → export_jobs.py）只負責把時間軸整理成「匯出規格」、把素材放進 S3、
叫 Lambda；它**不 import 這支**（這個目錄不進主映像，見 DEPLOY.md）。所以規格在這裡
**再驗一次**——伺服器送來的東西在這裡一樣當成不可信：路徑只准在規格裡那個使用者的前綴底下。

## 匯出規格（version 1）

    {
      "version": 1,
      "id": "exp_…",                      匯出 id（伺服器發的）
      "user": "<user id>",               素材與成品都只准在這個人的前綴底下
      "src_bucket": "…", "out_bucket": "…",
      "format": {"aspect": "16:9", "resolution": "1080p", "fps": 24,
                 "fit": "pad" | "crop"},          選填（d6）：比例不合的片段補黑邊（預設）或裁切填滿
      "titles": {"open": {"text": "…", "seconds": 2.5},   選填（d6／d7）：疊在畫面上的片頭字卡（上方）
                 "end":  {"text": "…", "seconds": 3.5}},          與片尾字卡（下方，本體最後幾秒）。**不改總長**
      "video": [                         V1：照順序接起來（現在用的那個版本＋它的裁切）
        {"key": "originals/<user>/<sha256>", "in": 0.0, "out": 5.0,
         "job": "<上游 id>", "model": "…"}
      ],
      "audio": [                         A1／A2：絕對定位（at＝時間軸上的起點）
        {"lane": "A1", "key": "originals/<user>/<sha256>", "at": 1.0, "in": 0.0, "dur": 3.0,
         "gain": 1.0, "from": "audio" | "video",        from=video：取那支影片自己的音軌
         "fade": 0.15,                                    選填：頭尾淡入淡出秒數（最多 dur 的四分之一）
         "loop": true}                                    選填（d6 統一配樂）：素材比 dur 短就從頭循環
      ],
      "subtitles": {"mode": "burn" | "srt" | "both" | "none",
                    "cues": [{"start": 0.5, "end": 2.0, "text": "…"}]},     絕對秒數
      "disclosure": {"on": true, "text": "…", "models": ["…"], "seconds": 4},
      "models": ["…"]                    這一片實際用到的模型（disclosure 關著也帶）
    }

輸出：
    exports/<user>/<id>.mp4           成片（H.264＋AAC，faststart）
    exports/<user>/<id>.srt           mode 是 srt／both 時另附
    exports/<user>/<id>.status.json   執行者寫的狀態（rendering → done／failed）

## 時間怎麼算（跟工作台的預覽同一套）

* V1 一段接一段，長度是 out−in；A1／A2、字幕是絕對時間。
* 本體長度＝max(V1 總長, 聲音的結尾, 字幕的結尾)——預覽的 total() 也是這樣算。
  V1 比較短時，畫面補黑到本體長度（不是把聲音切掉）。
* AI 揭露片尾（disclosure.on）接在本體後面 seconds 秒，黑底，文字＝設定的那一句＋模型清單。
* **V1 自己的聲音不混進來**：工作台的預覽播放器是靜音的，聲音只來自 A1／A2
  （影片原聲要用的話是放上 A1 的那種段，from=video）。匯出跟看到的一樣。

## 字幕燒錄需要 libass

燒錄（burn／both）與片尾文字都走 ffmpeg 的 subtitles 濾鏡（libass）。Lambda layer 的
靜態版 ffmpeg 有；Homebrew 的 ffmpeg 8 沒有。`caps["libass"]` 為 False 時：
    strict=True（Lambda）   直接失敗，錯誤講清楚缺什麼——**不靜默少燒字幕**
    strict=False（本機）    片尾文字改放進軟字幕軌、燒錄改成軟字幕，並在 warnings 裡寫明
"""
import json
import os
import re
import shutil
import subprocess
import sys

SPEC_VERSION = 1

ASPECTS = ("16:9", "9:16", "1:1", "4:3", "3:4", "21:9")
RESOLUTIONS = {"480p": 480, "720p": 720, "1080p": 1080}
FPS_ALLOWED = (24, 25, 30)
SUB_MODES = ("burn", "srt", "both", "none")
LANES = ("A1", "A2")

MAX_VIDEO = 200
MAX_AUDIO = 200
MAX_CUES = 2000
MAX_TOTAL = 30 * 60          # 秒：一部最長 30 分鐘（Lambda 15 分鐘的執行上限內做得完的量）
MAX_TEXT = 300
MAX_DISCLOSE = 200
MAX_MODELS = 30
MAX_TITLE = 160
FITS = ("pad", "crop")

ID = re.compile(r"^exp_[a-z0-9]{8,40}$")
USER = re.compile(r"^[A-Za-z0-9_-]{1,64}$")
SHA = re.compile(r"^[0-9a-f]{64}$")
MODEL = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._:/@+-]{0,79}$")
BUCKET = re.compile(r"^[a-z0-9][a-z0-9.-]{1,61}[a-z0-9]$")


class SpecError(ValueError):
    pass


class RenderError(RuntimeError):
    pass


# ───────────────────────────────────────────── 規格

def out_keys(user, export_id):
    base = "exports/%s/%s" % (user, export_id)
    return {"mp4": base + ".mp4", "webm": base + ".webm", "srt": base + ".srt", "status": base + ".status.json"}


def frame_size(aspect, resolution):
    """短邊＝解析度，長邊照比例，兩邊都取偶數（yuv420p 要偶數）。"""
    a, b = (int(x) for x in aspect.split(":"))
    short = RESOLUTIONS[resolution]
    if a >= b:
        w, h = short * a / b, short
    else:
        w, h = short, short * b / a
    return int(round(w / 2)) * 2, int(round(h / 2)) * 2


def _num(v, name, lo=0.0, hi=float(MAX_TOTAL)):
    if isinstance(v, bool) or not isinstance(v, (int, float)):
        raise SpecError("%s 要是數字" % name)
    v = float(v)
    if v != v or v < lo or v > hi:
        raise SpecError("%s 超出範圍（%s～%s）：%r" % (name, lo, hi, v))
    return round(v, 3)


def _text(v, name, limit):
    if not isinstance(v, str):
        raise SpecError("%s 要是字串" % name)
    v = v.replace("\r", " ").strip()
    if len(v) > limit:
        raise SpecError("%s 太長（最多 %d 字）" % (name, limit))
    return v


def _src_key(user, key, name):
    """素材只准在 originals/<user>/<sha256>——不是這個人的、不是內容定址的一律不收。"""
    if not isinstance(key, str):
        raise SpecError("%s 的 key 要是字串" % name)
    parts = key.split("/")
    if len(parts) != 3 or parts[0] != "originals" or parts[1] != user or not SHA.match(parts[2]):
        raise SpecError("%s 的 key 不在這個使用者的素材前綴底下：%r" % (name, key))
    return key


def validate(spec):
    """回整理過的規格（數字取到毫秒、預設值補齊）。不合法拋 SpecError。"""
    if not isinstance(spec, dict):
        raise SpecError("規格要是物件")
    if spec.get("version") != SPEC_VERSION:
        raise SpecError("不認得的規格版本：%r" % spec.get("version"))
    eid, user = spec.get("id"), spec.get("user")
    if not isinstance(eid, str) or not ID.match(eid):
        raise SpecError("匯出 id 不合法")
    if not isinstance(user, str) or not USER.match(user):
        raise SpecError("使用者 id 不合法")
    out = {"version": SPEC_VERSION, "id": eid, "user": user}
    for b in ("src_bucket", "out_bucket"):
        v = spec.get(b)
        if not isinstance(v, str) or not BUCKET.match(v):
            raise SpecError("%s 不合法" % b)
        out[b] = v

    fmt = spec.get("format") or {}
    aspect, res = fmt.get("aspect", "16:9"), fmt.get("resolution", "1080p")
    fps = fmt.get("fps", 24)
    if aspect not in ASPECTS:
        raise SpecError("畫面比例只能是 %s" % "／".join(ASPECTS))
    if res not in RESOLUTIONS:
        raise SpecError("解析度只能是 %s" % "／".join(RESOLUTIONS))
    if fps not in FPS_ALLOWED:
        raise SpecError("影格率只能是 %s" % "／".join(map(str, FPS_ALLOWED)))
    fit = fmt.get("fit", "pad")
    if fit not in FITS:
        raise SpecError("畫面填法只能是 %s" % "／".join(FITS))
    out["format"] = {"aspect": aspect, "resolution": res, "fps": fps, "fit": fit}

    vids = spec.get("video")
    if not isinstance(vids, list) or not vids:
        raise SpecError("V1 是空的：至少要有一段影片")
    if len(vids) > MAX_VIDEO:
        raise SpecError("V1 最多 %d 段" % MAX_VIDEO)
    out["video"] = []
    for k, v in enumerate(vids):
        name = "V1 第 %d 段" % (k + 1)
        if not isinstance(v, dict):
            raise SpecError("%s 要是物件" % name)
        a, b = _num(v.get("in", 0), name + " 的入點"), _num(v.get("out"), name + " 的出點")
        if b - a < 0.2:
            raise SpecError("%s 太短（出點要比入點晚至少 0.2 秒）" % name)
        item = {"key": _src_key(user, v.get("key"), name), "in": a, "out": b}
        for f in ("job", "model"):
            if isinstance(v.get(f), str) and MODEL.match(v[f]):
                item[f] = v[f]
        out["video"].append(item)

    auds = spec.get("audio") or []
    if not isinstance(auds, list) or len(auds) > MAX_AUDIO:
        raise SpecError("聲音段最多 %d 段" % MAX_AUDIO)
    out["audio"] = []
    for k, v in enumerate(auds):
        name = "聲音第 %d 段" % (k + 1)
        if not isinstance(v, dict):
            raise SpecError("%s 要是物件" % name)
        lane = v.get("lane", "A1")
        if lane not in LANES:
            raise SpecError("%s 的軌只能是 A1／A2" % name)
        frm = v.get("from", "audio")
        if frm not in ("audio", "video"):
            raise SpecError("%s 的 from 只能是 audio／video" % name)
        dur = _num(v.get("dur"), name + " 的長度", 0.05)
        item = {"lane": lane, "key": _src_key(user, v.get("key"), name),
                "at": _num(v.get("at", 0), name + " 的起點"),
                "in": _num(v.get("in", 0), name + " 的入點"), "dur": dur,
                "gain": _num(v.get("gain", 1.0), name + " 的音量", 0.0, 2.0), "from": frm}
        fade = _num(v.get("fade", 0), name + " 的淡入淡出", 0.0, 1.0)
        if fade:
            item["fade"] = round(min(fade, dur / 4), 3)
        if v.get("loop") is True:
            item["loop"] = True
        out["audio"].append(item)

    subs = spec.get("subtitles") or {}
    mode = subs.get("mode", "none")
    if mode not in SUB_MODES:
        raise SpecError("字幕模式只能是 %s" % "／".join(SUB_MODES))
    cues = subs.get("cues") or []
    if not isinstance(cues, list) or len(cues) > MAX_CUES:
        raise SpecError("字幕最多 %d 句" % MAX_CUES)
    clean = []
    for k, q in enumerate(cues):
        name = "第 %d 句字幕" % (k + 1)
        if not isinstance(q, dict):
            raise SpecError("%s 要是物件" % name)
        s, e = _num(q.get("start"), name + " 的起點"), _num(q.get("end"), name + " 的迄點")
        t = _text(q.get("text", ""), name, MAX_TEXT)
        if e > s and t:
            clean.append({"start": s, "end": e, "text": t})
    clean.sort(key=lambda q: (q["start"], q["end"]))
    out["subtitles"] = {"mode": mode if clean or mode == "none" else "none", "cues": clean}

    models = spec.get("models") or []
    if not isinstance(models, list) or len(models) > MAX_MODELS:
        raise SpecError("模型清單最多 %d 個" % MAX_MODELS)
    seen = []
    for m in models:
        if not isinstance(m, str) or not MODEL.match(m):
            raise SpecError("模型名稱不合法：%r" % (m,))
        if m not in seen:
            seen.append(m)
    out["models"] = seen

    d = spec.get("disclosure") or {}
    on = d.get("on") is True
    dtext = _text(d.get("text", ""), "揭露文字", MAX_DISCLOSE) if on else ""
    dsec = _num(d.get("seconds", 4), "片尾秒數", 2, 8) if on else 0
    dmodels = []
    for m in (d.get("models") or seen) if on else []:
        if not isinstance(m, str) or not MODEL.match(m):
            raise SpecError("片尾的模型名稱不合法：%r" % (m,))
        if m not in dmodels:
            dmodels.append(m)
    out["disclosure"] = {"on": on, "text": dtext, "models": dmodels[:MAX_MODELS], "seconds": dsec}

    titles = spec.get("titles") or {}
    if not isinstance(titles, dict) or any(k not in ("open", "end") for k in titles):
        raise SpecError("titles 只收 open／end")
    out["titles"] = {}
    for k, v in titles.items():
        if not isinstance(v, dict):
            raise SpecError("字卡 %s 要是物件" % k)
        t = _text(v.get("text", ""), "字卡文字", MAX_TITLE)
        if t:
            out["titles"][k] = {"text": t, "seconds": _num(v.get("seconds", 3), "字卡秒數", 1, 8)}

    # 迷因字卡／白閃／反轉點（P2）：規則在 twist.clean_meme（export_spec 收請求時也用同一支）
    import twist as _tw
    try:
        out.update(_tw.clean_meme(spec))
    except _tw.TwistError as e:
        raise SpecError(str(e)) from None
    if timing(out)["total"] > MAX_TOTAL:
        raise SpecError("整部超過 %d 分鐘" % (MAX_TOTAL // 60))
    return out


def timing(spec):
    """{v1, body, card, total}：V1 總長、本體長度、片尾長度、整部長度（秒）。"""
    v1 = round(sum(v["out"] - v["in"] for v in spec["video"]), 3)
    end = v1
    for a in spec.get("audio") or []:
        end = max(end, a["at"] + a["dur"])
    for q in (spec.get("subtitles") or {}).get("cues") or []:
        end = max(end, q["end"])
    card = spec["disclosure"]["seconds"] if spec.get("disclosure", {}).get("on") else 0
    body = round(end, 3)
    return {"v1": v1, "body": body, "card": card, "total": round(body + card, 3)}


# ───────────────────────────────────────────── 字幕檔

def _ts(t, sep):
    ms = int(round(t * 1000))
    h, ms = divmod(ms, 3600000)
    m, ms = divmod(ms, 60000)
    s, ms = divmod(ms, 1000)
    if sep == ",":
        return "%02d:%02d:%02d,%03d" % (h, m, s, ms)
    return "%d:%02d:%02d.%02d" % (h, m, s, ms // 10)


def card_lines(disclosure):
    """片尾的字：設定的那一句＋「使用的 AI 模型」清單。只寫中性事實。"""
    if not disclosure.get("on"):
        return []
    lines = [disclosure.get("text") or ""]
    if disclosure.get("models"):
        lines.append("使用的 AI 模型：" + "、".join(disclosure["models"]))
    return [x for x in lines if x]


def srt(cues, extra=None):
    """cues＋（可選）片尾那一句 → SRT 文字。"""
    rows = list(cues) + ([extra] if extra else [])
    out = []
    for k, q in enumerate(rows, 1):
        out.append("%d\n%s --> %s\n%s\n" % (k, _ts(q["start"], ","), _ts(q["end"], ","),
                                             q["text"].replace("\n", " ")))
    return "\n".join(out)


def _ass_text(t):
    return t.replace("\\", "＼").replace("{", "｛").replace("}", "｝").replace("\n", "\\N")


FONT = "WenQuanYi Zen Hei"     # Lambda layer 裡只放這一套中文字型（見 DEPLOY.md）

# ── 迷因字卡（P2，2026-11-19）──────────────────────────────────────────
# 字型**只**用 fontsdir 裡的 Noto Sans TC Bold（repo 的 fonts/，OFL，唯一來源）：不靠系統字型——桌面版 mac 寫
# PingFang TC 會打不開、Linux 版根本沒有字型來源。找不到字型或字卡裡有字型沒有的字 → 直接失敗，不准靜默換字型。
# 只走 libass（subtitles 濾鏡）：桌面版附的 LGPL ffmpeg 有 libass 但沒有 freetype 的 drawtext。
MEME_FONT = "Noto Sans TC"
MEME_FONT_FILE = "NotoSansTC-Bold.otf"
CAPTION_MAX, EFFECT_MAX = 20, 10
_CMAP = {}


def font_chars(path):
    """OpenType 字型的 cmap → 有字形的 code point 集合（format 4／12）。只用標準庫。"""
    if path in _CMAP:
        return _CMAP[path]
    import struct
    with open(path, "rb") as f:
        data = f.read()
    num = struct.unpack(">H", data[4:6])[0]
    off = None
    for i in range(num):
        tag, _c, o, _l = struct.unpack(">4sIII", data[12 + 16 * i:28 + 16 * i])
        if tag == b"cmap":
            off = o
    if off is None:
        raise RenderError("字型檔沒有 cmap：%s" % os.path.basename(path))
    n = struct.unpack(">H", data[off + 2:off + 4])[0]
    subs = []
    for i in range(n):
        pid, eid, so = struct.unpack(">HHI", data[off + 4 + 8 * i:off + 12 + 8 * i])
        subs.append((pid, eid, off + so))
    chars = set()
    for _pid, _eid, so in subs:
        fmt = struct.unpack(">H", data[so:so + 2])[0]
        if fmt == 12:
            ng = struct.unpack(">I", data[so + 12:so + 16])[0]
            for g in range(ng):
                a, b, _ = struct.unpack(">III", data[so + 16 + 12 * g:so + 28 + 12 * g])
                chars.update(range(a, b + 1))
        elif fmt == 4:
            seg = struct.unpack(">H", data[so + 6:so + 8])[0] // 2
            ends = struct.unpack(">%dH" % seg, data[so + 14:so + 14 + 2 * seg])
            starts = struct.unpack(">%dH" % seg, data[so + 16 + 2 * seg:so + 16 + 4 * seg])
            for a, b in zip(starts, ends):
                if a != 0xFFFF:
                    chars.update(range(a, b + 1))
    _CMAP[path] = chars
    return chars


def meme_font(fontsdir):
    path = os.path.join(fontsdir or "", MEME_FONT_FILE)
    if not fontsdir or not os.path.isfile(path):
        raise RenderError("字卡字型找不到：%s（要 fonts/%s，不改用別的字型）" % (path, MEME_FONT_FILE))
    return path


def check_caption_chars(captions, font_path):
    have = font_chars(font_path)
    miss = sorted({c for q in captions for c in q["text"] if not c.isspace() and ord(c) not in have})
    if miss:
        raise RenderError("字卡裡有字型沒有的字：%s（字型 %s 只含繁中常用字與標點；換個寫法，或換用完整字型）"
                          % ("".join(miss[:20]), MEME_FONT_FILE))


def resolve_meme(spec, files, ffmpeg, body, env=None, detect=None):
    """字卡／白閃的時間解析成絕對秒數：twist.auto 就偵測 V1 第一段（一鏡到底），twist.at 照人給的。
    回 (captions, effects, twist_at)。用到 twist 卻偵測不到 → RenderError（請人手動指定，不亂猜）。"""
    import twist as tw
    caps, effs = spec.get("captions") or [], spec.get("effects") or []
    tcfg = spec.get("twist") or {}
    at = tcfg.get("at")
    if at is None and tcfg.get("auto") and (caps or effs) and spec.get("video"):
        v = spec["video"][0]
        try:
            got = detect(files[v["key"]]) if detect else tw.detect(ffmpeg, files[v["key"]], env=env)
        except tw.TwistError as e:
            raise RenderError("偵測反轉點失敗：%s" % e) from None
        if got.get("at") is not None:
            at = round(got["at"] - v["in"], 3)          # 原片的秒數 → 成片時間軸（第一段從 0 開始）
    try:
        out_c = [dict(q, start=tw.resolve(q["start"], at, body), end=tw.resolve(q["end"], at, body)) for q in caps]
        out_e = [dict(e, start=tw.resolve(e["start"], at, body), end=tw.resolve(e["end"], at, body)) for e in effs]
    except tw.TwistError as e:
        raise RenderError(str(e)) from None
    return ([q for q in out_c if q["end"] > q["start"]], [e for e in out_e if e["end"] > e["start"]], at)


def meme_ass(captions, W, H):
    """迷因字卡的 ASS：Meme＝白字黑描邊（跟已上架的兩支一樣，PingFang 78px／描邊 8px 照 1920 高換算）、
    MemeBox＝黑字白底。位置 top／middle／bottom 或 {y: 0–1}（字卡中心的高度比例）。"""
    def size(q):
        return max(18, int(H * {"xl": 0.055, "xxl": 0.075}.get(q.get("size"), 0.041)))
    base = max(18, int(H * 0.041))
    head = ("[Script Info]\nScriptType: v4.00+\nPlayResX: %d\nPlayResY: %d\nWrapStyle: 0\n"
            "ScaledBorderAndShadow: yes\n\n[V4+ Styles]\n"
            "Format: Name, Fontname, Fontsize, PrimaryColour, SecondaryColour, OutlineColour, BackColour, "
            "Bold, Italic, Underline, StrikeOut, ScaleX, ScaleY, Spacing, Angle, BorderStyle, Outline, Shadow, "
            "Alignment, MarginL, MarginR, MarginV, Encoding\n"
            "Style: Meme,%s,%d,&H00FFFFFF,&H00FFFFFF,&H00000000,&H00000000,-1,0,0,0,100,100,0,0,1,%d,0,8,%d,%d,%d,1\n"
            "Style: MemeBox,%s,%d,&H00000000,&H00000000,&H00FFFFFF,&H00FFFFFF,-1,0,0,0,100,100,0,0,3,%d,0,8,%d,%d,%d,1\n\n"
            "[Events]\nFormat: Layer, Start, End, Style, Name, MarginL, MarginR, MarginV, Effect, Text\n"
            % (W, H, MEME_FONT, base, max(2, round(H / 240)), int(W * 0.06), int(W * 0.06), int(H * 0.12),
               MEME_FONT, base, max(4, round(H / 110)), int(W * 0.06), int(W * 0.06), int(H * 0.12)))
    rows = []
    for q in captions:
        st = "MemeBox" if q.get("style") == "memebox" else "Meme"
        pos = q.get("pos") or "top"
        if isinstance(pos, dict):
            tag = "{\\an5\\pos(%d,%d)\\fs%d}" % (W // 2, int(H * float(pos["y"])), size(q))
        else:
            an = {"top": 8, "middle": 5, "bottom": 2}[pos]
            mv = {"top": int(H * 0.12), "middle": 0, "bottom": int(H * 0.2)}[pos]
            tag = "{\\an%d\\fs%d}" % (an, size(q))
            rows.append("Dialogue: 3,%s,%s,%s,,0,0,%d,,%s%s" % (_ts(q["start"], "."), _ts(q["end"], "."), st, mv, tag,
                                                                _ass_text(q["text"])))
            continue
        rows.append("Dialogue: 3,%s,%s,%s,,0,0,0,,%s%s" % (_ts(q["start"], "."), _ts(q["end"], "."), st, tag,
                                                            _ass_text(q["text"])))
    return head + "\n".join(rows) + ("\n" if rows else "")


def flash_filters(effects):
    """白閃：drawbox 填滿白色（基本濾鏡，不需要 freetype）。"""
    return ["drawbox=x=0:y=0:w=iw:h=ih:color=white@1:t=fill:enable='between(t,%s,%s)'" % (e["start"], e["end"])
            for e in effects if e.get("type") == "white_flash"]


def title_rows(titles, body):
    """片頭／片尾字卡 → [{start, end, text, where}]。片頭從 0 開始，片尾貼著本體結尾；都不超出本體。"""
    out = []
    t = titles or {}
    if t.get("open"):
        out.append({"start": 0.0, "end": round(min(body, t["open"]["seconds"]), 3), "text": t["open"]["text"], "where": "open"})
    if t.get("end"):
        out.append({"start": round(max(0.0, body - t["end"]["seconds"]), 3), "end": round(body, 3),
                    "text": t["end"]["text"], "where": "end"})
    return [x for x in out if x["end"] > x["start"]]


def ass(cues, card, W, H, card_at=0.0, card_dur=0.0, burn_cues=True, titles=None):
    """燒錄用的 ASS：字幕在下方、片尾在正中、片頭字卡在上方、片尾字卡在字幕上面。字級跟著畫面高度走。"""
    size = max(18, int(H * 0.055))
    csize = max(16, int(H * 0.045))
    # 字卡（d6／d7）用短邊算：直式 1080×1920 照高度算會大到一行放不下節目名＋標題
    osize, esize = max(18, int(min(W, H) * 0.062)), max(16, int(min(W, H) * 0.052))
    head = ("[Script Info]\nScriptType: v4.00+\nPlayResX: %d\nPlayResY: %d\nWrapStyle: 0\n"
            "ScaledBorderAndShadow: yes\n\n[V4+ Styles]\n"
            "Format: Name, Fontname, Fontsize, PrimaryColour, SecondaryColour, OutlineColour, BackColour, "
            "Bold, Italic, Underline, StrikeOut, ScaleX, ScaleY, Spacing, Angle, BorderStyle, Outline, Shadow, "
            "Alignment, MarginL, MarginR, MarginV, Encoding\n"
            "Style: Sub,%s,%d,&H00FFFFFF,&H00FFFFFF,&H00000000,&H64000000,0,0,0,0,100,100,0,0,1,%d,0,2,%d,%d,%d,1\n"
            "Style: Card,%s,%d,&H00E6E6E6,&H00E6E6E6,&H00000000,&H00000000,0,0,0,0,100,100,1,0,1,0,0,5,%d,%d,0,1\n"
            "Style: Open,%s,%d,&H00FFFFFF,&H00FFFFFF,&H00000000,&H78000000,1,0,0,0,100,100,1,0,1,%d,0,8,%d,%d,%d,1\n"
            "Style: End,%s,%d,&H00FFFFFF,&H00FFFFFF,&H00000000,&H78000000,1,0,0,0,100,100,0,0,1,%d,0,2,%d,%d,%d,1\n\n"
            "[Events]\nFormat: Layer, Start, End, Style, Name, MarginL, MarginR, MarginV, Effect, Text\n"
            % (W, H, FONT, size, max(1, size // 14), int(W * 0.06), int(W * 0.06), int(H * 0.06),
               FONT, csize, int(W * 0.12), int(W * 0.12),
               FONT, osize, max(2, osize // 10), int(W * 0.06), int(W * 0.06), int(H * 0.08),
               FONT, esize, max(2, esize // 12), int(W * 0.06), int(W * 0.06), int(H * 0.2)))
    rows = []
    if burn_cues:
        for q in cues:
            rows.append("Dialogue: 0,%s,%s,Sub,,0,0,0,,%s" % (_ts(q["start"], "."), _ts(q["end"], "."),
                                                             _ass_text(q["text"])))
    for q in titles or []:
        rows.append("Dialogue: 2,%s,%s,%s,,0,0,0,,%s" % (_ts(q["start"], "."), _ts(q["end"], "."),
                                                        "Open" if q["where"] == "open" else "End", _ass_text(q["text"])))
    if card:
        rows.append("Dialogue: 1,%s,%s,Card,,0,0,0,,%s" % (
            _ts(card_at, "."), _ts(card_at + card_dur, "."), "\\N\\N".join(_ass_text(x) for x in card)))
    return head + "\n".join(rows) + ("\n" if rows else "")


# ───────────────────────────────────────────── ffmpeg

HEAD_MAX = 8 * 1024 * 1024        # ID3 標籤（常帶封面圖）最多讀這麼多來找它後面的 frame sync


def demuxer_of(path):
    """看檔頭決定這個素材要用哪一個 demuxer；認不得回 None（呼叫端要擋下）。

    **不讓 ffmpeg 自己猜格式**（做法同 outpaint.image_demuxer，2026-11-13 t22 加固）：素材有一部分是
    創作者自己上傳的，猜格式的話，一份內容是 HLS／concat 清單的「影片」會讓 ffmpeg 去打內網或讀本機檔。
    所以每一個輸入都強制 demuxer、只准 file 協定（in_args），兩道一起擋。
    ⚠ ffmpeg 探格式時會跳過 ID3 標籤——ID3 開頭不算數，標籤後面要真的是 MPEG frame sync。"""
    try:
        with open(path, "rb") as f:
            h = f.read(16)
            if h.startswith(b"ID3") and len(h) >= 10 and not any(b & 0x80 for b in h[6:10]):
                end = 10 + ((h[6] << 21) | (h[7] << 14) | (h[8] << 7) | h[9]) + (10 if h[5] & 0x10 else 0)
                if end + 2 > HEAD_MAX:
                    return None
                f.seek(end)
                s = f.read(2)
                return "mp3" if len(s) == 2 and s[0] == 0xFF and (s[1] & 0xE0) == 0xE0 else None
    except OSError:
        return None
    if len(h) >= 12 and h[4:8] == b"ftyp":
        return "mov"                      # mp4／mov／m4a
    if h.startswith(b"\x1a\x45\xdf\xa3"):
        return "matroska"                 # webm／mkv
    if h.startswith(b"RIFF") and h[8:12] == b"WAVE":
        return "wav"
    if h.startswith(b"OggS"):
        return "ogg"
    if h.startswith(b"fLaC"):
        return "flac"
    if len(h) >= 2 and h[0] == 0xFF and (h[1] & 0xF6) == 0xF0:
        return "aac"                      # ADTS：sync 12 位元＋layer 00
    if len(h) >= 2 and h[0] == 0xFF and (h[1] & 0xE0) == 0xE0:
        return "mp3"
    return None


def in_args(path, demuxer):
    """一個輸入的 ffmpeg／ffprobe 參數：強制 demuxer、只准讀本機檔。"""
    if not demuxer:
        raise RenderError("素材不是認得的影音格式（只收 mp4／mov／webm／mkv／mp3／wav／ogg／flac／aac）")
    return ["-protocol_whitelist", "file", "-f", demuxer, "-i", path]


def probe(ffprobe, path, demuxer=None):
    """{has_audio, has_video, duration, demuxer}。讀不出來（含認不得格式）回全 False（呼叫端決定要不要擋）。"""
    demuxer = demuxer or demuxer_of(path)
    if not demuxer:
        return {"has_audio": False, "has_video": False, "duration": 0.0, "demuxer": None}
    try:
        r = subprocess.run([ffprobe, "-v", "error", "-protocol_whitelist", "file", "-f", demuxer,
                            "-show_entries", "stream=codec_type:format=duration",
                            "-of", "json", path], capture_output=True, text=True, timeout=60,
                           stdin=subprocess.DEVNULL)
        d = json.loads(r.stdout or "{}")
    except (OSError, ValueError, subprocess.TimeoutExpired):
        return {"has_audio": False, "has_video": False, "duration": 0.0, "demuxer": demuxer}
    kinds = {s.get("codec_type") for s in d.get("streams") or []}
    try:
        dur = float((d.get("format") or {}).get("duration") or 0)
    except ValueError:
        dur = 0.0
    return {"has_audio": "audio" in kinds, "has_video": "video" in kinds, "duration": dur, "demuxer": demuxer}


def ffmpeg_caps(ffmpeg):
    """這支 ffmpeg 有沒有 libass（subtitles 濾鏡），以及有哪幾個 H.264 編碼器。

    encoders 給桌面版本機匯出用（plan_b55614 P3）：桌面版附的是 LGPL 版 ffmpeg，沒有 libx264（GPL），
    macOS 改用系統的 h264_videotoolbox。Lambda 的 ffmpeg 有 libx264，選到的跟以前一樣。"""
    try:
        r = subprocess.run([ffmpeg, "-hide_banner", "-filters"], capture_output=True, text=True, timeout=30,
                           stdin=subprocess.DEVNULL)
    except (OSError, subprocess.TimeoutExpired):
        return {"libass": False}
    caps = {"libass": bool(re.search(r"^\s*\S+\s+subtitles\s", r.stdout, re.M))}
    try:
        e = subprocess.run([ffmpeg, "-hide_banner", "-encoders"], capture_output=True, text=True, timeout=30,
                           stdin=subprocess.DEVNULL)
        caps["encoders"] = set(re.findall(r"^\s*V\S*\s+(\S+)", e.stdout, re.M))
    except (OSError, subprocess.TimeoutExpired):
        pass
    return caps


# H.264 編碼參數。沒有 encoders 資訊（舊的呼叫端、測試）一律當成有 libx264——那是 Lambda 一直以來的行為。
H264_BITRATE = {480: "2500k", 720: "5M", 1080: "10M"}


def video_codec_args(caps, height):
    enc = caps.get("encoders")
    if enc is None or "libx264" in enc:
        return ["-c:v", "libx264", "-preset", "veryfast", "-crf", "20"]
    rate = H264_BITRATE[min(H264_BITRATE, key=lambda h: abs(h - height))]
    if "h264_videotoolbox" in enc:
        return ["-c:v", "h264_videotoolbox", "-b:v", rate, "-allow_sw", "1"]
    if "h264_mf" in enc:            # Windows 內建的 MediaFoundation（桌面版 Windows，0.2.0）
        return ["-c:v", "h264_mf", "-b:v", rate, "-rate_control", "cbr"]
    if "libopenh264" in enc:        # Linux：使用者同意後向 Cisco 下載的 OpenH264（桌面版 Linux，0.2.0）
        return ["-c:v", "libopenh264", "-b:v", rate, "-allow_skip_frames", "0"]
    raise RenderError("這支 ffmpeg 沒有可用的 H.264 編碼器")


# WebM（VP9＋Opus）：Linux 桌面版沒有 H.264 時的替代（使用者不同意下載 OpenH264、或下載失敗）
def webm_codec_args(height):
    rate = H264_BITRATE[min(H264_BITRATE, key=lambda h: abs(h - height))]
    return ["-c:v", "libvpx-vp9", "-b:v", rate, "-deadline", "good", "-cpu-used", "4", "-row-mt", "1"]


def _esc(path):
    """subtitles 濾鏡的檔名參數：冒號、反斜線、引號都要跳脫。"""
    return path.replace("\\", "\\\\").replace(":", "\\:").replace("'", "\\'")


def plan(spec, files, probes, caps, workdir, strict=True, fontsdir=None, container="mp4", caption_fontsdir=None):
    """→ {argv, total, warnings, srt_text}。不執行，讓測試直接看形狀。

    files：{key: 本機路徑}；probes：{key: probe()}；caps：ffmpeg_caps()。"""
    W, H = frame_size(spec["format"]["aspect"], spec["format"]["resolution"])
    fps = spec["format"]["fps"]
    t = timing(spec)
    warnings = []
    mode = spec["subtitles"]["mode"]
    cues = spec["subtitles"]["cues"]
    card = card_lines(spec["disclosure"])
    trows = title_rows(spec.get("titles"), t["body"])
    want_burn = mode in ("burn", "both")
    want_soft = mode in ("srt", "both")
    need_ass = want_burn or bool(card) or bool(trows)
    soft_card = None
    soft_titles = []
    if need_ass and not caps.get("libass"):
        if strict:
            raise RenderError("這支 ffmpeg 沒有 libass（subtitles 濾鏡），燒不了字幕與片尾文字")
        warnings.append("本機 ffmpeg 沒有 libass：字幕改成軟字幕軌，片尾文字放進字幕軌（Lambda 上會燒進畫面）")
        if want_burn:
            want_soft, want_burn = True, False
        if card:
            soft_card = {"start": t["body"], "end": t["total"], "text": " / ".join(card)}
        if trows:
            warnings.append("本機 ffmpeg 沒有 libass：片頭／片尾字卡放進字幕軌")
            soft_titles = [{"start": q["start"], "end": q["end"], "text": q["text"]} for q in trows]
        need_ass = False

    argv = ["-y", "-hide_banner", "-loglevel", "error"]
    graph = []
    idx = 0
    vlabels = []
    for k, v in enumerate(spec["video"]):
        if not (probes.get(v["key"]) or {}).get("has_video"):
            raise RenderError("V1 第 %d 段讀不到影像（素材壞了或不是影片）" % (k + 1))
        argv += in_args(files[v["key"]], (probes.get(v["key"]) or {}).get("demuxer"))
        # 每段一定是宣告的 out−in 秒：素材實際比較短時（上游成片常比要求的秒數短一點）停在最後一格補到宣告長度。
        # 選凍結而不是補黑：缺的是一個鏡頭的尾巴，片中閃一下黑比停格更像出錯；而且後面每一段、
        # A1／A2、字幕與片尾都是照宣告的時間排的，這一段少了就整條往前錯位（2026-11-03 驗收截圖 43）。
        seg = round(v["out"] - v["in"], 3)
        have = (probes.get(v["key"]) or {}).get("duration") or 0
        if have and have - v["in"] < seg - 0.05:
            warnings.append("V1 第 %d 段素材只有 %.2f 秒，比宣告的 %.2f 秒短，停在最後一格補齊"
                            % (k + 1, max(0.0, have - v["in"]), seg))
        # fit=crop（d6）：等比放大到蓋滿再裁中間（704×1280 → 1080×1920 不留黑邊）；pad：等比縮進去補黑邊
        if spec["format"].get("fit") == "crop":
            fitf = "scale=%d:%d:force_original_aspect_ratio=increase,crop=%d:%d" % (W, H, W, H)
        else:
            fitf = "scale=%d:%d:force_original_aspect_ratio=decrease,pad=%d:%d:(ow-iw)/2:(oh-ih)/2:color=black" % (W, H, W, H)
        graph.append("[%d:v]trim=start=%s:end=%s,setpts=PTS-STARTPTS,fps=%d,%s,setsar=1,format=yuv420p,"
                     "tpad=stop_mode=clone:stop_duration=%s,trim=duration=%s,setpts=PTS-STARTPTS[v%d]"
                     % (idx, v["in"], v["out"], fps, fitf, seg, seg, k))
        vlabels.append("[v%d]" % k)
        idx += 1
    graph.append("%sconcat=n=%d:v=1:a=0[vcat]" % ("".join(vlabels), len(vlabels)))
    last = "vcat"
    pad = round(t["body"] - t["v1"], 3)
    if pad > 0.001:
        graph.append("[vcat]tpad=stop_mode=add:stop_duration=%s:color=black[vbody]" % pad)
        last = "vbody"
    # 迷因（P2）：白閃（drawbox）與字卡（第二份 ASS，字型只用 caption_fontsdir 裡的 Noto），疊在本體上
    meme_caps, meme_raw_fx = spec.get("captions") or [], spec.get("effects") or []
    if any(not isinstance(x.get(k), float) for x in meme_caps + meme_raw_fx for k in ("start", "end")):
        # twist／end 的相對時間要先在 run() 解析（resolve_meme）：沒解析就不燒，也不准靜默略過
        raise RenderError("字卡／特效的時間還沒解析成秒數（要先跑 resolve_meme）")
    meme_fx = flash_filters(meme_raw_fx)
    if meme_fx:
        graph.append("[%s]%s[vfx]" % (last, ",".join(meme_fx)))
        last = "vfx"
    if meme_caps:
        if not caps.get("libass"):
            raise RenderError("這支 ffmpeg 沒有 libass（subtitles 濾鏡），燒不了迷因字卡")
        cdir = caption_fontsdir or os.environ.get("CAPTION_FONTS_DIR") or fontsdir
        fpath = meme_font(cdir)
        check_caption_chars(meme_caps, fpath)
        mpath = os.path.join(workdir, "meme.ass")
        with open(mpath, "w", encoding="utf-8") as f:
            f.write(meme_ass(meme_caps, W, H))
        graph.append("[%s]subtitles=filename='%s':fontsdir='%s'[vmeme]" % (last, _esc(mpath), _esc(cdir)))
        last = "vmeme"
    if t["card"]:
        graph.append("color=c=black:s=%dx%d:r=%d:d=%s,format=yuv420p,setsar=1[vcard]" % (W, H, fps, t["card"]))
        graph.append("[%s][vcard]concat=n=2:v=1:a=0[vall]" % last)
        last = "vall"
    ass_path = None
    if need_ass:
        ass_path = os.path.join(workdir, "subs.ass")
        with open(ass_path, "w", encoding="utf-8") as f:
            f.write(ass(cues, card, W, H, t["body"], t["card"], burn_cues=want_burn, titles=trows))
        opt = "subtitles=filename='%s'" % _esc(ass_path)
        if fontsdir:
            opt += ":fontsdir='%s'" % _esc(fontsdir)
        graph.append("[%s]%s[vout]" % (last, opt))
        last = "vout"

    alabels = ["[sil]"]
    graph.append("anullsrc=r=48000:cl=stereo,atrim=duration=%s[sil]" % t["total"])
    for k, a in enumerate(spec["audio"]):
        pr = probes.get(a["key"]) or {}
        if not pr.get("has_audio"):
            warnings.append("聲音第 %d 段沒有音軌，略過" % (k + 1))
            continue
        # loop（d6 統一配樂）：素材比宣告的長度短就從頭循環，atrim 照宣告長度切
        argv += (["-stream_loop", "-1"] if a.get("loop") else []) + in_args(files[a["key"]], pr.get("demuxer"))
        ms = int(round(a["at"] * 1000))
        # 頭尾淡入淡出（串接成片的影片原聲，對照 cut_chain.py 的 0.15 秒）：接縫處不會「啪」一聲
        fade = a.get("fade") or 0
        fl = ("afade=t=in:st=0:d=%s,afade=t=out:st=%s:d=%s," % (fade, round(a["dur"] - fade, 3), fade)) if fade else ""
        graph.append("[%d:a]atrim=start=%s:end=%s,asetpts=PTS-STARTPTS,aresample=48000,"
                     "aformat=sample_fmts=fltp:channel_layouts=stereo,%svolume=%s,adelay=%d|%d[a%d]"
                     % (idx, a["in"], round(a["in"] + a["dur"], 3), fl, a["gain"], ms, ms, k))
        alabels.append("[a%d]" % k)
        idx += 1
    if len(alabels) > 1:
        graph.append("%samix=inputs=%d:duration=first:dropout_transition=0:normalize=0[aout]"
                     % ("".join(alabels), len(alabels)))
    else:
        graph.append("[sil]anull[aout]")

    srt_text = None
    soft_idx = None
    if want_soft or soft_card or soft_titles:
        srt_text = srt(sorted((cues if want_soft else []) + soft_titles, key=lambda q: q["start"]), soft_card)
        srt_path = os.path.join(workdir, "subs.srt")
        with open(srt_path, "w", encoding="utf-8") as f:
            f.write(srt_text)
        argv += in_args(srt_path, "srt")      # 自己寫的檔，一樣強制 demuxer
        soft_idx = idx
        idx += 1

    if container not in ("mp4", "webm"):
        raise RenderError("不支援的輸出格式：%r" % container)
    webm = container == "webm"
    out = os.path.join(workdir, "out." + container)
    argv += ["-filter_complex", ";".join(graph), "-map", "[%s]" % last, "-map", "[aout]"]
    if soft_idx is not None:
        argv += ["-map", "%d:s" % soft_idx, "-c:s", "webvtt" if webm else "mov_text", "-metadata:s:s:0", "language=chi"]
    if webm:
        argv += webm_codec_args(H) + ["-pix_fmt", "yuv420p", "-r", str(fps),
                 "-c:a", "libopus", "-b:a", "160k", "-ar", "48000", "-t", str(t["total"]), out]
    else:
        argv += video_codec_args(caps, H) + ["-pix_fmt", "yuv420p", "-r", str(fps),
                 "-c:a", "aac", "-b:a", "192k", "-ar", "48000", "-t", str(t["total"]),
                 "-movflags", "+faststart", out]
    # 另附的 SRT 只放真的字幕（mode＝srt／both），本機退回時塞進去的片尾不算
    sidecar = srt(cues) if mode in ("srt", "both") and cues else None
    return {"argv": argv, "total": t["total"], "warnings": warnings, "srt_text": sidecar,
            "out": out, "size": [W, H]}


# ───────────────────────────────────────────── 後製積木的切換開關（plan post-blocks_4502ed）
#
# 使用者 11-19：「只是把功能模組化，但要維持原本的運作正常」「每次模組化的時候，要能夠快速地切換跟保護」。
# plan()（上面那支）**一行都沒改、也不准刪**，留到使用者同意移除。POSTBLOCKS_ENGINE 決定走哪條：
#
#   legacy（預設）  只跑 plan()，跟以前完全一樣
#   blocks          用積木（postblocks）編譯；**同時**跑 plan() 當對照：積木丟例外、驗證失敗、或 argv／字幕檔
#                   跟 plan() 不一致 → 用 plan() 的結果，記一筆退回（記原因，不記內容），匯出照常完成
#   shadow          一律用 plan() 的結果；積木照樣編譯、比對，只記差異
#
# 記錄只寫原因代碼（exception:<類別>、pipeline:<積木>、argv、file:<檔名>…），不寫規格、路徑或任何內容。

def _engine_note(event, engine, reason=None):
    print("[postblocks] " + json.dumps({"event": event, "engine": engine, "reason": reason}, ensure_ascii=False),
          file=sys.stderr, flush=True)


def _diff(new, old):
    """積木編譯的結果跟 plan() 的比，回第一個不同的地方（原因代碼），一樣回 None。"""
    for k in ("argv", "total", "warnings", "srt_text", "out", "size"):
        if new.get(k) != old.get(k):
            return k
    for path, text in sorted(new.get("files", {}).items()):
        try:
            with open(path, encoding="utf-8") as f:
                if f.read() != text:
                    return "file:" + os.path.basename(path)
        except OSError:
            return "file:" + os.path.basename(path)
    for name in ("meme.ass", "subs.ass", "subs.srt"):
        path = os.path.join(os.path.dirname(old["out"]), name)
        if os.path.exists(path) and path not in new.get("files", {}):
            return "file:" + name
    return None


def plan_select(spec, files, probes, caps, workdir, strict=True, fontsdir=None, container="mp4",
                caption_fontsdir=None, engine=None, note=None, pipeline=None):
    """照 POSTBLOCKS_ENGINE 選一條路，回跟 plan() 一樣形狀的結果。note(event, engine, reason) 記錄用。

    pipeline（PB2）：請求帶的積木開關／順序／參數。legacy 與 shadow 一律不採用（成片照舊）；
    只有 blocks 才採用——跟預設一樣就照上面的對照規則，不一樣（＝舊的 plan() 做不出來）就直接用積木，
    積木那條路出任何錯都退回 plan()（照原本的欄位，使用者的匯出照常完成）。"""
    note = note or _engine_note
    try:
        import postblocks
        mode = postblocks.engine_of(engine)
    except Exception as e:                              # noqa: BLE001 —— 積木套件本身壞了也不准影響匯出
        note("fallback", engine or "?", "import:%s" % type(e).__name__)
        mode, postblocks = "legacy", None
    kw = dict(strict=strict, fontsdir=fontsdir, container=container, caption_fontsdir=caption_fontsdir)
    if mode == "legacy":
        if pipeline:
            note("pipeline_ignored", mode, None)
        return plan(spec, files, probes, caps, workdir, **kw)
    if pipeline:
        try:
            pipe, custom = postblocks.merge(spec, postblocks.clean_user(pipeline), container)
        except Exception as e:                          # noqa: BLE001
            pipe, custom = None, True
            why0 = "pipeline:%s" % type(e).__name__
        else:
            why0 = None
        if custom:
            if mode == "shadow" or why0:
                note("shadow" if mode == "shadow" else "fallback", mode, why0 or "custom")
                return plan(spec, files, probes, caps, workdir, **kw)
            try:
                # M6：新積木（drop_on_fail）編不過時只拿掉那一塊；沒有新積木時跟 compile_pipeline 完全一樣
                new, dropped = postblocks.compile_custom(pipe, files, probes, caps, workdir, **kw)
            except Exception as e:                      # noqa: BLE001
                note("fallback", mode, "exception:%s" % type(e).__name__)
                return plan(spec, files, probes, caps, workdir, **kw)
            for path, text in new["files"].items():
                with open(path, "w", encoding="utf-8") as f:
                    f.write(text)
            for bid, why in dropped:
                note("dropped", mode, "%s:%s" % (bid, why))
            note("used_custom", mode, None)
            out = {k: v for k, v in new.items() if k != "files"}
            if dropped:
                out["dropped"] = [bid for bid, _w in dropped]
            m6 = [b["use"] for b in pipe["blocks"] if b.get("on", True) and b["use"] not in out.get("dropped", [])
                  and getattr(postblocks.REGISTRY[b["use"]], "drop_on_fail", False)]
            if m6:
                out["m6_blocks"] = m6          # run() 用：ffmpeg 真的跑失敗時退回 plan()（M6 保護）
            return out
    new, why = None, None
    try:
        new = postblocks.compile_spec(spec, files, probes, caps, workdir, **kw)
    except postblocks.PipelineError as e:
        why = "pipeline:%s" % (str(e).split("：")[0].split(".")[0][:40])
    except Exception as e:                              # noqa: BLE001
        why = "exception:%s" % type(e).__name__
    old = plan(spec, files, probes, caps, workdir, **kw)   # 對照（也是退回時用的那一份）；它自己丟的錯照常往上丟
    if why is None:
        why = _diff(new, old)
    if mode == "shadow":
        note("shadow", mode, why or "same")
        return old
    if why is not None:
        note("fallback", mode, why)
        return old
    for path, text in new["files"].items():             # 跟 plan() 寫出來的一模一樣（_diff 剛比過）
        with open(path, "w", encoding="utf-8") as f:
            f.write(text)
    note("used", mode, None)
    return {k: v for k, v in new.items() if k != "files"}


def _resolve_select(spec, files, ffmpeg, body, engine=None, note=None, pipeline=None):
    """字卡／白閃時間的解析（M1）。→ (captions, effects, at, 額外警告)。
        legacy  照舊 resolve_meme（不碰積木）
        shadow  另外用 twist_detect 積木的 analyze 算一次比對，只記一筆；結果一律用 legacy
        blocks  預設參數：比對，一樣才算數，不一樣記退回、用 legacy
                pipeline 改了 twist_detect 的參數（hint_weight／hint_fallback）：用積木的結果；積木壞了退回 legacy
    偵測（兩次 ffmpeg）只跑一次，兩邊共用。legacy 自己丟的錯照常往上丟（跟以前一樣）。"""
    note = note or _engine_note
    try:
        import postblocks
        mode = postblocks.engine_of(engine)
    except Exception as e:                              # noqa: BLE001
        note("fallback", engine or "?", "import:%s" % type(e).__name__)
        return resolve_meme(spec, files, ffmpeg, body) + ([],)
    if mode == "legacy":
        return resolve_meme(spec, files, ffmpeg, body) + ([],)
    import twist as tw
    memo = {}

    def detect(src):
        if src not in memo:
            memo[src] = tw.detect(ffmpeg, src)
        return memo[src]
    new, why = None, None
    try:
        new = postblocks.analyze_spec(spec, files, detect, body, pipeline if mode == "blocks" else None)
    except Exception as e:                              # noqa: BLE001
        why = "analyze:%s" % type(e).__name__
    if new is not None and new[4] and mode == "blocks":
        note("used_custom", mode, "analyze")
        return new[0], new[1], new[2], list(new[3])
    old = resolve_meme(spec, files, ffmpeg, body, detect=detect)
    if why is None and tuple(new[:3]) != tuple(old):
        why = "analyze"
    if mode == "shadow":
        note("shadow", mode, why or "same")
    elif why:
        note("fallback", mode, why)
    return old + ([],)


def _captions_burned(spec, pipeline, engine=None):
    """有字卡（沒被 libass 退回拿掉），而且不是 blocks 模式下 pipeline 把 meme_captions 關掉。"""
    if not spec.get("captions"):
        return False
    try:
        import postblocks
        if postblocks.engine_of(engine) == "blocks" and pipeline:
            off = [b for b in postblocks.clean_user(pipeline) if b["use"] == "meme_captions" and not b.get("on", True)]
            return not off
    except Exception:                                   # noqa: BLE001 —— 只是回報欄位，壞了照舊路的答案
        pass
    return True


def _seam_qc(pipeline, spec, files, ffmpeg, engine=None, note=None):
    """接縫品管（M1）：只在 blocks 模式、pipeline 打開 seam_check 時量；legacy／shadow 不量（成片一律不受影響）。
    量測壞了只記一筆，回 None（匯出照常 done）。"""
    if not pipeline:
        return None
    note = note or _engine_note
    try:
        import postblocks
        if postblocks.engine_of(engine) != "blocks":
            return None
        return postblocks.seam_reports(pipeline, spec, files, ffmpeg)
    except Exception as e:                              # noqa: BLE001
        note("fallback", "blocks", "seam_check:%s" % type(e).__name__)
        return None


def _blocks_on(pipeline, engine):
    """M6 的接線只在 blocks 模式、請求帶了 pipeline 時才走（legacy／shadow 一律不碰）。"""
    if not pipeline:
        return None
    try:
        import postblocks
        return postblocks if postblocks.engine_of(engine) == "blocks" else None
    except Exception:                                   # noqa: BLE001
        return None


def _extra_fetch(pipeline, spec, fetch, workdir, files, probes, engine=None, note=None):
    """M6：圖片浮水印的 logo。抓不到只記一筆（積木編譯時會因為沒有 logo 被拿掉，成片照常）。"""
    pb = _blocks_on(pipeline, engine)
    if pb is None:
        return
    note = note or _engine_note
    try:
        for n, key in enumerate(pb.extra_inputs(pipeline, spec)):
            if key in files:
                continue
            path = os.path.join(workdir, "extra_%03d" % n)
            fetch(spec["src_bucket"], key, path)
            from postblocks.watermark import image_kind
            files[key] = path
            probes[key] = {"image": image_kind(path), "has_video": False, "has_audio": False}
    except Exception as e:                              # noqa: BLE001
        note("fallback", "blocks", "extra_input:%s" % type(e).__name__)


def _cover(pipeline, out_path, container, duration, fps, put, bucket, video_key, ffmpeg, engine=None, note=None):
    """M6：封面縮圖。→ (st 的 cover 欄位或 None, 報告或 None)。壞了只記一筆，成片照常 done。"""
    pb = _blocks_on(pipeline, engine)
    if pb is None:
        return None, None
    note = note or _engine_note
    try:
        dest = os.path.join(os.path.dirname(out_path), "cover.img")
        got = pb.cover_output(pipeline, out_path, "matroska" if container == "webm" else "mov", duration, dest, ffmpeg, fps)
        if got is None:
            return None, None
        path, fmt, rep = got
        if not path or not os.path.exists(path):
            return None, rep
        key = video_key.rsplit(".", 1)[0] + ".cover." + fmt
        put(bucket, key, path, "image/jpeg" if fmt == "jpg" else "image/png")
        return {"key": key, "format": fmt}, rep
    except Exception as e:                              # noqa: BLE001
        note("fallback", "blocks", "cover:%s" % type(e).__name__)
        return None, None


def _run_steps(ffmpeg, p):
    """後製積木切段之後的幾趟 ffmpeg（PB4）。capture＝loudnorm 的那一趟從 stderr 讀量到的值，
    填進後面幾趟 argv 裡的 @@名稱@@。中間檔跟成片在同一個暫存目錄，run() 的呼叫端照常整個刪掉。"""
    vals = {}
    for k, st in enumerate(p["steps"]):
        argv = []
        for a in st["argv"]:
            for name, v in vals.items():
                a = a.replace("@@%s@@" % name, v)
            argv.append(a)
        if any("@@" in a for a in argv):
            raise RenderError("後製積木第 %d 段還有沒填的值" % (k + 1))
        r = subprocess.run([ffmpeg] + argv, capture_output=True, text=True, timeout=14 * 60, stdin=subprocess.DEVNULL)
        if r.returncode != 0:
            raise RenderError("ffmpeg 第 %d 段失敗（%d）：%s" % (k + 1, r.returncode, (r.stderr or "")[-600:]))
        if st.get("capture") == "loudnorm":
            m = re.search(r"\{[^{}]*\"input_i\"[^{}]*\}", r.stderr or "", re.S)
            if not m:
                raise RenderError("量不到響度（loudnorm 沒有回量測值）")
            got = json.loads(m.group(0))
            for name in ("input_i", "input_tp", "input_lra", "input_thresh", "target_offset"):
                v = str(got.get(name, ""))
                if not re.match(r"^-?(\d+(\.\d+)?|inf)$", v):
                    raise RenderError("響度量測值看不懂：%s" % name)
                vals[st.get("prefix", "") + name] = v
    if not os.path.exists(p["out"]):
        raise RenderError("ffmpeg 沒有產生成片")


NO_LIBASS_CAPTIONS = "這支 ffmpeg 沒有 libass（subtitles 濾鏡）：迷因字卡沒有燒進畫面，先輸出無字版（白閃照常）"


def _captions_fallback(spec, caps):
    """迷因字卡要 libass。這支 ffmpeg 沒有 → 不讓整支匯出失敗：拿掉字卡、輸出無字版、記一筆原因（只記代碼）。
    11-20 實測：開發模式吃到 Homebrew 的 ffmpeg 8（沒有 libass），meme_export 4/4 整支 failed。
    plan() 裡「沒有 libass 就丟錯」那一道原樣保留（直接呼叫 plan() 的人照舊拿到錯誤）；run() 在它之前先退回。"""
    if spec.get("captions") and not caps.get("libass"):
        print("[captions] " + json.dumps({"event": "fallback", "reason": "no_libass", "count": len(spec["captions"])}),
              file=sys.stderr, flush=True)
        return dict(spec, captions=[]), [NO_LIBASS_CAPTIONS]
    return spec, []


def run(spec, fetch, put, workdir, ffmpeg=None, ffprobe=None, strict=True, fontsdir=None, status=None,
        container="mp4", caption_fontsdir=None, engine=None):
    # pipeline（PB2）：validate 會丟掉不認得的欄位，所以先拿出來（舊版 Lambda 因此也會忽略它）
    """整趟：驗規格 → 取素材 → ffmpeg → 寫回成品與狀態。回最後一份狀態。

    fetch(bucket, key, 本機路徑)  put(bucket, key, 本機路徑或位元組, content_type)
    status(dict)：每換一個階段叫一次（執行者拿去寫 status.json）。"""
    ffmpeg = ffmpeg or shutil.which("ffmpeg") or "ffmpeg"
    ffprobe = ffprobe or shutil.which("ffprobe") or "ffprobe"
    report = status or (lambda d: None)
    eid = spec.get("id") if isinstance(spec, dict) else None
    pipeline = spec.get("pipeline") if isinstance(spec, dict) and isinstance(spec.get("pipeline"), list) else None
    try:
        spec = validate(spec)
    except SpecError as e:
        st = {"state": "failed", "id": eid, "error": "規格不合法：%s" % e}
        report(st)
        return st
    keys = out_keys(spec["user"], spec["id"])
    report({"state": "rendering", "id": spec["id"]})
    try:
        os.makedirs(workdir, exist_ok=True)
        files, probes = {}, {}
        wanted = [v["key"] for v in spec["video"]] + [a["key"] for a in spec["audio"]]
        for n, key in enumerate(dict.fromkeys(wanted)):
            path = os.path.join(workdir, "src_%03d" % n)
            fetch(spec["src_bucket"], key, path)
            files[key] = path
            probes[key] = probe(ffprobe, path)
        _extra_fetch(pipeline, spec, fetch, workdir, files, probes, engine)
        if spec.get("captions") or spec.get("effects"):
            caps_, effs_, at_, twist_warn = _resolve_select(spec, files, ffmpeg, timing(spec)["body"], engine,
                                                            pipeline=pipeline)
            spec = dict(spec, captions=caps_, effects=effs_, twist=dict(spec.get("twist") or {}, resolved=at_))
        else:
            twist_warn = []
        fcaps = ffmpeg_caps(ffmpeg)
        spec, extra_warn = _captions_fallback(spec, fcaps)
        extra_warn = twist_warn + extra_warn
        p = plan_select(spec, files, probes, fcaps, workdir, strict=strict, fontsdir=fontsdir,
                        container=container, caption_fontsdir=caption_fontsdir, engine=engine, pipeline=pipeline)
        p = dict(p, warnings=list(p["warnings"]) + extra_warn)
        # stdin 一律給 DEVNULL：桌面版的本機伺服器有一條執行緒一直在讀 stdin（跟桌面版的控制管線），
        # Windows 上同一個管線的同步讀寫會排隊——ffmpeg 繼承了它，偵測按鍵時的 PeekNamedPipe 就永遠等不到，
        # 匯出卡在「合成中」（11-17 Windows VM 驗收實測，DEVNULL 後 2.7 秒完成）。Lambda 沒有影響。
        if p.get("steps"):
            # 後製積木的分段（PB4）；plan() 的結果沒有 steps，走下面那條舊路。
            # 分段跑到一半壞了也不讓匯出失敗：記一筆退回，照原本的 plan() 重跑（保護原則）
            try:
                _run_steps(ffmpeg, p)
            except (RenderError, OSError, subprocess.TimeoutExpired) as e:
                _engine_note("fallback", "blocks", "steps:%s" % type(e).__name__)
                p = plan(spec, files, probes, ffmpeg_caps(ffmpeg), workdir, strict=strict, fontsdir=fontsdir,
                         container=container, caption_fontsdir=caption_fontsdir)
        if not p.get("steps"):
            r = subprocess.run([ffmpeg] + p["argv"], capture_output=True, text=True, timeout=14 * 60,
                               stdin=subprocess.DEVNULL)
            if (r.returncode != 0 or not os.path.exists(p["out"])) and p.get("m6_blocks"):
                # M6：新積木編得過、ffmpeg 卻跑不動（例如這支 ffmpeg 少了某個濾鏡）→ 記一筆，照原本的 plan() 重跑，
                # 那幾塊新積木交 blocks_fallback 的品管報告。沒有新積木時不走這裡（跟以前一樣直接失敗）
                _engine_note("fallback", "blocks", "runtime:ffmpeg%d" % r.returncode)
                gone = list(p.get("dropped") or []) + p["m6_blocks"]
                p = plan(spec, files, probes, ffmpeg_caps(ffmpeg), workdir, strict=strict, fontsdir=fontsdir,
                         container=container, caption_fontsdir=caption_fontsdir)
                p = dict(p, warnings=list(p["warnings"]) + extra_warn, dropped=gone)
                r = subprocess.run([ffmpeg] + p["argv"], capture_output=True, text=True, timeout=14 * 60,
                                   stdin=subprocess.DEVNULL)
            if r.returncode != 0 or not os.path.exists(p["out"]):
                raise RenderError("ffmpeg 失敗（%d）：%s" % (r.returncode, (r.stderr or "")[-600:]))
        put(spec["out_bucket"], keys[container], p["out"], "video/" + container)
        if p["srt_text"]:
            put(spec["out_bucket"], keys["srt"], p["srt_text"].encode("utf-8"), "application/x-subrip")
        got = probe(ffprobe, p["out"], "matroska" if container == "webm" else "mov")
        st = {"state": "done", "id": spec["id"], "duration": round(got["duration"], 3),
              "bytes": os.path.getsize(p["out"]), "srt": bool(p["srt_text"]), "size": p["size"],
              "warnings": p["warnings"], "models": spec["models"], "container": container}
        # 字卡有沒有真的燒進畫面（11-20 使用回饋：subtitles 永遠是 none，會被誤讀成沒字卡）。舊欄位不動，多一欄
        st["captions_burned"] = _captions_burned(spec, pipeline, engine)
        qc = _seam_qc(pipeline, spec, files, ffmpeg, engine)
        # M6：被拿掉的新積木、封面縮圖，各交一份品管報告（只有 blocks 模式帶 pipeline 時才可能出現）
        extra_qc = [{"block": bid, "subject": bid, "ok": False, "score": None, "defects": ["blocks_fallback"],
                     "redo": {"scope": "step", "target": bid}, "source": "compile", "note": "編譯失敗，已拿掉"}
                    for bid in p.get("dropped") or []]
        cov, crep = _cover(pipeline, p["out"], container, st["duration"], spec["format"]["fps"], put,
                           spec["out_bucket"], keys[container], ffmpeg, engine)
        if cov is not None:
            st["cover"] = cov
        if crep is not None:
            extra_qc.append(crep)
        if extra_qc:
            qc = (qc or []) + extra_qc
        if qc is not None:
            st["qc"] = qc
    except (RenderError, OSError, subprocess.TimeoutExpired) as e:
        st = {"state": "failed", "id": spec["id"], "error": str(e)[:800]}
    report(st)
    return st
