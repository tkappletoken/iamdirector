"""匯出 mp4 的規格：收時間軸快照、驗形狀、組 render.py 吃的規格、認檔頭（2026-11-16，plan_b55614 P3）。

從 export_jobs.py 抽出來的**純函式**部分：正式站（export_jobs → Lambda）與桌面版本機模式
（local/studio_local.py → 本機 ffmpeg）import 同一份，不各抄一份。這裡只准 import 標準庫
（桌面版附的 Python 沒有第三方套件，也不帶 S3、寄信那些正式站的模組）。

名字照舊掛在 export_jobs 上（`from export_spec import …`），呼叫端與測試不用改。
"""
import os
import re
import sys

try:                                    # 迷因欄位的規則只有一份（export_lambda/twist.py，Lambda 與本機也用它）
    import twist as _twist
except ImportError:                     # 原始碼目錄裡跑（測試、本機）：twist.py 在 export_lambda/
    sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "export_lambda"))
    import twist as _twist

ASPECTS = ("16:9", "9:16", "1:1", "4:3", "3:4", "21:9")
RESOLUTIONS = ("480p", "720p", "1080p")
FPS_ALLOWED = (24, 25, 30)
SUB_MODES = ("burn", "srt", "both", "none")
MAX_VIDEO, MAX_AUDIO, MAX_CUES, MAX_TEXT = 200, 200, 2000, 300
MAX_TOTAL = 30 * 60
DISCLOSE_MAX = 200
ID = re.compile(r"^exp_[a-z0-9]{8,40}$")
JOB = re.compile(r"^[A-Za-z0-9_-]{1,64}$")
SHA = re.compile(r"^[0-9a-f]{64}$")
MODEL = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._:/@+-]{0,79}$")
AUDIO_URL = re.compile(r"^/api/audio/content\?sha=([0-9a-f]{64})$")
# 創作者上傳的素材（ast_…，t22）：V1／聲音段可以用它代替 job。s3_originals.ASSET 也是這一個。
ASSET = re.compile(r"^ast_[A-Za-z0-9_-]{1,124}$")


class ExportError(Exception):
    def __init__(self, code, msg):
        super().__init__(msg)
        self.code = code
        self.msg = msg


def _num(v, name, lo=0.0, hi=float(MAX_TOTAL)):
    if isinstance(v, bool) or not isinstance(v, (int, float)):
        raise ExportError(400, "%s 要是數字" % name)
    v = float(v)
    if v != v or v < lo or v > hi:
        raise ExportError(400, "%s 超出範圍" % name)
    return round(v, 3)


def _str(v, name, limit):
    if v is None:
        return ""
    if not isinstance(v, str):
        raise ExportError(400, "%s 要是字串" % name)
    v = v.strip()
    if len(v) > limit:
        raise ExportError(400, "%s 太長（最多 %d 字）" % (name, limit))
    return v


def normalize(body):
    """工作台送來的時間軸快照 → 驗過的請求。形狀見 ui2.html 的 STUDIO-R7（snapshot()）。"""
    if not isinstance(body, dict):
        raise ExportError(400, "要是 JSON 物件")
    # 不收 models：片尾的模型清單取自上游的生成紀錄（stage），畫面帶的不算（r2-13 驗收③）
    allowed = {"title", "format", "video", "audio", "cues", "subtitles", "disclosure", "titles",
               "captions", "effects", "twist",          # 這三個：迷因字卡／白閃／反轉點（P2）
               "pipeline"}                              # 後製積木（plan post-blocks_4502ed PB2）：只改開關、順序、簡單參數
    bad = sorted(k for k in body if k not in allowed)
    if bad:
        raise ExportError(400, "匯出不收這些欄位：%s" % "、".join(bad))
    fmt = body.get("format") or {}
    if not isinstance(fmt, dict):
        raise ExportError(400, "format 要是物件")
    out = {"title": _str(body.get("title"), "標題", 80),
           "format": {"aspect": fmt.get("aspect", "16:9"), "resolution": fmt.get("resolution", "1080p"),
                      "fps": fmt.get("fps", 24)}}
    if out["format"]["aspect"] not in ASPECTS:
        raise ExportError(400, "畫面比例只能是 %s" % "／".join(ASPECTS))
    if out["format"]["resolution"] not in RESOLUTIONS:
        raise ExportError(400, "解析度只能是 %s" % "／".join(RESOLUTIONS))
    if out["format"]["fps"] not in FPS_ALLOWED:
        raise ExportError(400, "影格率只能是 %s" % "／".join(map(str, FPS_ALLOWED)))
    # d6：比例不合的片段補黑邊（pad，預設）或裁切填滿（crop）
    fit = fmt.get("fit", "pad")
    if fit not in ("pad", "crop"):
        raise ExportError(400, "畫面填法只能是 pad／crop")
    out["format"]["fit"] = fit

    vids = body.get("video")
    if not isinstance(vids, list) or not vids:
        raise ExportError(400, "V1 是空的：至少要有一段拍好的影片")
    if len(vids) > MAX_VIDEO:
        raise ExportError(400, "V1 最多 %d 段" % MAX_VIDEO)
    out["video"] = []
    for k, v in enumerate(vids):
        name = "V1 第 %d 段" % (k + 1)
        if not isinstance(v, dict):
            raise ExportError(400, "%s 要是物件" % name)
        # job（生成的成片）與 asset（自己上傳的影片，t22）二擇一
        if isinstance(v.get("job"), str) and JOB.match(v["job"]) and "asset" not in v:
            ref = {"job": v["job"]}
        elif isinstance(v.get("asset"), str) and ASSET.match(v["asset"]) and "job" not in v:
            ref = {"asset": v["asset"]}
        else:
            raise ExportError(400, "%s 沒有拍好的影片（缺上游 id）" % name)
        a, b = _num(v.get("in", 0), name + " 的入點"), _num(v.get("out"), name + " 的出點")
        if b - a < 0.2:
            raise ExportError(400, "%s 太短" % name)
        out["video"].append(dict(ref, **{"in": a, "out": b}))

    auds = body.get("audio") or []
    if not isinstance(auds, list) or len(auds) > MAX_AUDIO:
        raise ExportError(400, "聲音段最多 %d 段" % MAX_AUDIO)
    out["audio"] = []
    for k, v in enumerate(auds):
        name = "聲音第 %d 段" % (k + 1)
        if not isinstance(v, dict):
            raise ExportError(400, "%s 要是物件" % name)
        item = {"lane": v.get("lane") if v.get("lane") in ("A1", "A2") else "A1",
                "at": _num(v.get("at", 0), name + " 的起點"), "in": _num(v.get("in", 0), name + " 的入點"),
                "dur": _num(v.get("dur"), name + " 的長度", 0.05),
                "gain": _num(v.get("gain", 1.0), name + " 的音量", 0.0, 2.0)}
        if v.get("fade") is not None:     # 頭尾淡入淡出秒數（d2：串接成片的影片原聲）
            item["fade"] = _num(v.get("fade"), name + " 的淡入淡出", 0.0, 1.0)
        if v.get("loop") is True:         # d6 統一配樂：素材短於長度就循環
            item["loop"] = True
        src, job = v.get("src"), v.get("job")
        if isinstance(src, str) and src:
            m = AUDIO_URL.match(src)
            if m:
                item["sha"] = m.group(1)
            elif src.startswith("data:audio/") and len(src) < 28 * 1024 * 1024:
                item["data"] = src
            else:
                raise ExportError(400, "%s 的音檔來源不認得（只收本站存的音檔）" % name)
        elif isinstance(job, str) and JOB.match(job):
            item["job"] = job
        elif isinstance(v.get("asset"), str) and ASSET.match(v["asset"]):
            item["asset"] = v["asset"]
        else:
            raise ExportError(400, "%s 沒有音檔來源" % name)
        if isinstance(v.get("model"), str) and MODEL.match(v["model"]):
            item["model"] = v["model"]
        out["audio"].append(item)

    cues = body.get("cues") or []
    if not isinstance(cues, list) or len(cues) > MAX_CUES:
        raise ExportError(400, "字幕最多 %d 句" % MAX_CUES)
    out["cues"] = []
    for k, q in enumerate(cues):
        if not isinstance(q, dict):
            raise ExportError(400, "第 %d 句字幕要是物件" % (k + 1))
        s, e = _num(q.get("start"), "字幕起點"), _num(q.get("end"), "字幕迄點")
        t = _str(q.get("text"), "第 %d 句字幕" % (k + 1), MAX_TEXT)
        if e > s and t:
            out["cues"].append({"start": s, "end": e, "text": t})
    mode = body.get("subtitles", "none")
    if mode not in SUB_MODES:
        raise ExportError(400, "字幕只能是 %s" % "／".join(SUB_MODES))
    out["subtitles"] = mode

    d = body.get("disclosure") or {}
    if not isinstance(d, dict):
        raise ExportError(400, "disclosure 要是物件")
    # d6／d7 片頭／片尾字卡（疊在畫面上，不改總長）
    ti = body.get("titles") or {}
    if not isinstance(ti, dict) or any(k not in ("open", "end") for k in ti):
        raise ExportError(400, "titles 只收 open／end")
    out["titles"] = {}
    for k, v in ti.items():
        if not isinstance(v, dict):
            raise ExportError(400, "字卡要是物件")
        t = _str(v.get("text"), "字卡文字", 160)
        if t:
            out["titles"][k] = {"text": t, "seconds": _num(v.get("seconds", 3), "字卡秒數", 1, 8)}

    out["disclosure"] = {"on": d.get("on") is True,
                         "text": _str(d.get("text"), "揭露文字", DISCLOSE_MAX),
                         "seconds": _num(d.get("seconds", 4), "片尾秒數", 2, 8)}
    if out["disclosure"]["on"] and not out["disclosure"]["text"]:
        raise ExportError(400, "AI 揭露片尾開著，但沒有文字")
    try:
        out.update(_twist.clean_meme(body))
    except _twist.TwistError as e:
        raise ExportError(400, str(e)) from None
    # 不帶 pipeline 時，out 跟以前一個鍵都不差（保護原則：只准多加）
    if "pipeline" in body:
        import postblocks
        try:
            out["pipeline"] = postblocks.clean_user(body["pipeline"])
        except postblocks.PipelineError as e:
            raise ExportError(400, str(e)) from None
    return out


def concat_body(ids, infos, size, mute=False, drop=(), xfade=None, afade=None):
    """「合併成一部」：這幾支片照順序全長接起來、各自保留原聲 → 匯出請求（normalize 吃的形狀）。
    桌面（local/studio_local 的 _concat_spec_body，ffprobe 量）與網頁（export_jobs.start_concat，mp4_info 讀檔頭）共用這一份。

    infos：每一支 {duration（秒）, frames（影格數，drop 用）, audio（有沒有聲音軌）}；size：第一支的 (寬, 高)，None＝1080×1920。
    畫面規格照第一支：比例取最接近的 ASPECTS、解析度取短邊最接近的、影格率 24。
    drop：這幾段（0 起算）去掉第 1 格（交片的首幀接力）；mute：不鋪原聲段（render 只剩整段靜音底）；
    xfade（秒）：多一個 pipeline，接縫交叉淡化（transition style=fade，總長不變），None 時沒有 pipeline 這個鍵；
    afade（秒）：每段原聲頭尾淡出淡入，None 時聲音段沒有 fade 這個鍵。"""
    w, h = size or (1080, 1920)
    ratio = lambda a: int(a.split(":")[0]) / int(a.split(":")[1])     # noqa: E731
    aspect = min(ASPECTS, key=lambda a: abs(ratio(a) - w / h))
    short = min(w, h)
    res = min(RESOLUTIONS, key=lambda x: abs(int(x[:-1]) - short))
    video, audio, at = [], [], 0.0
    for k, (j, info) in enumerate(zip(ids, infos)):
        dur = info["duration"]
        cut = round(dur / info["frames"], 3) if k in drop and info["frames"] else 0
        video.append({"job": j, "in": cut, "out": dur})
        if info["audio"] and not mute:
            a = {"lane": "A1", "job": j, "at": round(at, 3), "in": cut, "dur": round(dur - cut, 3), "gain": 1.0}
            if afade is not None:
                a["fade"] = afade
            audio.append(a)
        at += dur - cut
    body = {"format": {"aspect": aspect, "resolution": res, "fps": 24, "fit": "pad"}, "video": video, "audio": audio,
            "subtitles": "none", "disclosure": {"on": False}}
    if xfade is not None:
        body["pipeline"] = [{"use": "transition", "params": {"duration": xfade, "style": "fade"}}]
    return body


def build_spec(uid, eid, req, video_keys, video_models, audio_keys, src_bucket, out_bucket):
    """→ 匯出規格（render.py 檔頭那一份格式）。

    video_keys／video_models：{上游 job id 或素材 id: S3 key／模型}（模型取自上游的生成紀錄，不信畫面帶的；
    上傳的素材沒有模型，不進片尾清單）
    audio_keys：跟 req["audio"] 同順序的 (key, from)。"""
    models = []
    for v in req["video"]:
        m = video_models.get(v.get("job"))
        if m and m not in models:
            models.append(m)
    for a in req["audio"]:
        m = a.get("model")
        if m and m not in models:
            models.append(m)
    spec = {"version": 1, "id": eid, "user": str(uid),
            "src_bucket": src_bucket, "out_bucket": out_bucket,
            "format": dict(req["format"]),
            "video": [dict({"key": video_keys[_ref(v)], "in": v["in"], "out": v["out"]},
                           **({"job": v["job"]} if v.get("job") else {}),
                           **({"model": video_models[v["job"]]} if video_models.get(v.get("job")) else {}))
                      for v in req["video"]],
            "audio": [dict({"lane": a["lane"], "key": k, "at": a["at"], "in": a["in"], "dur": a["dur"],
                            "gain": a["gain"], "from": frm}, **({"fade": a["fade"]} if a.get("fade") else {}),
                           **({"loop": True} if a.get("loop") else {}))
                      for a, (k, frm) in zip(req["audio"], audio_keys)],
            "titles": dict(req.get("titles") or {}),
            "subtitles": {"mode": req["subtitles"], "cues": req["cues"]},
            "disclosure": {"on": req["disclosure"]["on"], "text": req["disclosure"]["text"],
                           "seconds": req["disclosure"]["seconds"], "models": models},
            "models": models}
    for k in ("captions", "effects", "twist"):          # 迷因（P2）：時間的 twist／end 相對寫法由 render 解析
        if req.get(k):
            spec[k] = req[k]
    if req.get("pipeline"):                             # 後製積木（PB2）：render.run 在 validate 之前拿走；舊版 Lambda 會忽略
        spec["pipeline"] = req["pipeline"]
    return spec


# ── 浮水印的圖片 logo 收素材 id（M6 畫面只拿得到 ast_…；積木要的是 originals/<本人>/<sha256>）──
# 伺服器在 normalize 之前把 ast_ 換成原檔鍵：先驗歸屬（不是本人的 404），再找／存原檔。原本直接填鍵的寫法照舊。
LOGO_ASSET = re.compile(r"^ast_[A-Za-z0-9_-]{1,124}$")
LOGO_MAX = 20 * 1024 * 1024


def logo_assets(body):
    """請求的 pipeline 裡，watermark 的 logo 填素材 id 的那幾個（不重複、照出現順序）。"""
    pl = body.get("pipeline") if isinstance(body, dict) else None
    out = []
    for b in (pl if isinstance(pl, list) else []):
        p = b.get("params") if isinstance(b, dict) and b.get("use") == "watermark" else None
        v = p.get("logo") if isinstance(p, dict) else None
        if isinstance(v, str) and LOGO_ASSET.match(v) and v not in out:
            out.append(v)
    return out


def with_logo_keys(body, keys):
    """logo 換成原檔鍵（keys：素材 id → originals/<本人>/<sha>）。回新的 body，不改傳進來的那份。"""
    out = dict(body)
    out["pipeline"] = []
    for b in body["pipeline"]:
        if isinstance(b, dict) and b.get("use") == "watermark" and isinstance(b.get("params"), dict) \
                and b["params"].get("logo") in keys:
            b = dict(b, params=dict(b["params"], logo=keys[b["params"]["logo"]]))
        out["pipeline"].append(b)
    return out


def image_kind(head):
    """logo 的檔頭 → 'png'／'jpeg'，其他 None（跟 postblocks.watermark.image_kind 同一條規則）。"""
    if head[:8] == b"\x89PNG\r\n\x1a\n":
        return "png"
    if head[:3] == b"\xff\xd8\xff":
        return "jpeg"
    return None


def pipeline_note(req, engine=None, container="mp4", fontsdir=None):
    """匯出請求帶了 pipeline 時，這次的成片會不會照它做（plan_ea79c4 n10：以前 legacy 悄悄忽略，Agent 以為積木套用了）。
    → None（沒帶，或 blocks 引擎會照它做）／{"pipeline_ignored": "invalid", "pipeline_error": 預覽會回的那句}
      ／{"pipeline_ignored": "engine_legacy"}（合法，但引擎是 legacy／shadow，成片照原本的流程）。
    驗法跟 /api/pipeline/preview 同一支（postblocks.preview：只編譯、不跑 ffmpeg）。只給回應多加欄位，匯出照舊進行。"""
    if not req.get("pipeline"):
        return None
    import postblocks
    try:
        postblocks.preview(preview_spec(req), req["pipeline"], container=container, caption_fontsdir=fontsdir)
    except postblocks.PipelineError as e:
        return {"pipeline_ignored": "invalid", "pipeline_error": str(e)[:300]}
    if postblocks.engine_of(engine) != "blocks":
        return {"pipeline_ignored": "engine_legacy"}
    return None


def preview_spec(req, uid="preview"):
    """normalize 之後的請求 → render 形狀的規格，給後製積木的預覽（dry_run）用：素材用假的 key，不碰 S3、不打上游。"""
    vkeys = {_ref(v): "originals/%s/%064x" % (uid, i + 1) for i, v in enumerate(req["video"])}
    akeys = [("originals/%s/%064x" % (uid, 1000 + i), "preview") for i, _a in enumerate(req["audio"])]
    return build_spec(uid, "exp_preview0000", req, vkeys, {}, akeys, "preview-src", "preview-out")


def _ref(v):
    """一段影片／聲音引用的上游物件：生成的成片（job）或上傳的素材（asset）。"""
    return v.get("job") or v.get("asset")


def refs(req):
    """這一次匯出引用到的上游物件（照出現順序、不重複）：每一個都要先驗過歸屬。"""
    return list(dict.fromkeys([_ref(v) for v in req["video"]] +
                              [_ref(a) for a in req["audio"] if _ref(a)]))


HEAD_MAX = 8 * 1024 * 1024        # ID3 標籤（常帶封面圖）最多讀這麼多來找它後面的 frame sync


def _frame_sync(h, i=0):
    return len(h) >= i + 2 and h[i] == 0xFF and (h[i + 1] & 0xE0) == 0xE0


def id3_end(h):
    """ID3v2 標籤的結尾位置（10 位元組標頭＋synchsafe 長度＋選填的 footer）；不是 ID3 回 None。"""
    if len(h) < 10 or not h.startswith(b"ID3") or any(b & 0x80 for b in h[6:10]):
        return None
    size = (h[6] << 21) | (h[7] << 14) | (h[8] << 7) | h[9]
    return 10 + size + (10 if h[5] & 0x10 else 0)


def media_kind(head):
    """看檔頭的魔術位元組認容器：'video'、'audio' 或 None（不認得）。

    上傳的素材會原樣交給 Lambda 的 ffmpeg。**型別標頭不算數**：m3u8／concat 這類文字清單
    掛著 video/* 送進 ffmpeg，就能讓它去開別的網址或本機檔（SSRF／讀檔）。所以只放行認得的
    二進位容器，其餘一律不進 S3、不進規格。
    ⚠ ffmpeg 探格式時會**跳過 ID3 標籤**再看後面——所以 ID3 開頭不算數，標籤之後要真的接著
    MPEG 的 frame sync（head 要讀到那裡，見 HEAD_MAX）。"""
    h = bytes(head)
    if h.startswith(b"ID3"):
        end = id3_end(h)
        return "audio" if end is not None and _frame_sync(h, end) else None
    h = h[:16]
    if len(h) >= 12 and h[4:8] == b"ftyp":
        return "video"                      # mp4／mov／m4a（m4a 也當影片容器處理：ffmpeg 一樣只取音軌）
    if h.startswith(b"\x1a\x45\xdf\xa3"):
        return "video"                      # webm／mkv
    if h.startswith(b"RIFF") and h[8:12] in (b"WAVE",):
        return "audio"
    if h.startswith((b"OggS", b"fLaC")):
        return "audio"
    if _frame_sync(h):
        return "audio"                      # 沒有 ID3 的 mp3／aac（ADTS）
    return None


class _Head:
    """先讀掉的檔頭接回去：read(n) 先吐 head，再讀原本的回應。"""

    def __init__(self, head, src):
        self.head, self.src = head, src

    def read(self, n=-1):
        if self.head:
            out, self.head = self.head[:n] if n and n > 0 else self.head, self.head[n:] if n and n > 0 else b""
            return out
        return self.src.read(n)
