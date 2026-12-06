import decimal
import os
import re
import struct
import sys

KINDS = ("angle", "effect", "outfit", "scene")
MODE_OF = {"angle": "reference", "effect": "edit", "outfit": "edit", "scene": "edit"}
SEGMENT = "segment"
FRAME_OK = re.compile(r"^(asset://[A-Za-z0-9_.:-]{1,200}|data:image/(png|jpeg|webp);base64,[A-Za-z0-9+/=]+)$")
MAX_FRAME_CHARS = 2 * 1024 * 1024
RATIO_FOLLOWS_FRAME = re.compile(r"(?i)^siraya/|seedance")
MODEL_OK = re.compile(r"^[A-Za-z0-9_.:/-]{1,120}$")
MAX_PROMPT = 2000
RESOLUTIONS = ("480p", "720p", "1080p")
DRAFT_RESOLUTION = "480p"
FINAL_RESOLUTION = "1080p"
CAP_FACTOR = decimal.Decimal("1.5")
MAX_INSTRUCTION = 300
MAX_SEGMENTS = 8
MAX_LOOK_IMAGES = 4
MAX_LOCKED = 5
REF_MIN, REF_MAX = 4, 30
ASSET = re.compile(r"^asset://[A-Za-z0-9_.:-]{1,200}$")

PROVIDERS = {
    "appletoken": {"enabled": True, "payer": "points", "default_model": "siraya/Seedance-2.5",
                   "models": ("siraya/Seedance-2.5",)},
    "runway": {"enabled": False, "payer": "own_key", "default_model": "aleph-2", "models": ("aleph-2",)},
    "kling": {"enabled": False, "payer": "own_key", "default_model": "kling-o1-edit", "models": ("kling-o1-edit",)},
}

class EditError(ValueError):
    def __init__(self, code, msg):
        super().__init__(msg)
        self.code = code
        self.msg = msg

def _on(name):
    return os.environ.get(name, "off").strip().lower() == "on"

def local_on():
    return _on("STUDIO_VIDEO_EDIT")

def web_on():
    return _on("STUDIO_VIDEO_EDIT_WEB")

def segfix_on():
    return _on("STUDIO_SEGMENT_FIX")

def kinds_on(web):
    out = set(KINDS) if (web_on() if web else local_on()) else set()
    if segfix_on():
        out.add(SEGMENT)
    return out

def routes_on(web):
    return bool(kinds_on(web))

_RULES = (
    ("angle", re.compile(r"環繞|繞.{0,8}(一圈|半圈|圈)|360|俯視|仰視|俯拍|仰拍|鏡位|角度|機位|從(左|右|上|下|後|側)面?(拍|看)|側拍|特寫|拉遠|推近")),
    ("outfit", re.compile(r"穿上|換上|換裝|衣服|上衣|外套|西裝|裙|褲|制服|服裝")),
    ("scene", re.compile(r"背景|場景|瞬移|移到|搬到|(到|在)(海邊|海灘|草地|森林|城市|街上|室內|室外|沙漠|雪地)")),
    ("effect", re.compile(r"換成|變成|改成|替換|加上|加入|拿掉|去掉|移除|特效|火|煙|光|爆")),
)
_SPLIT = re.compile(r"[。；;！!\n]|，?(?:然後|接著|再來|之後|最後)，?")

def classify(text):
    t = str(text or "")
    for kind, rx in _RULES:
        if rx.search(t):
            return kind
    return None

def plan(text):
    t = str(text or "").strip()
    if not t:
        raise EditError(400, "請寫下要怎麼改")
    if len(t) > MAX_INSTRUCTION * MAX_SEGMENTS:
        raise EditError(400, "說明太長了，請分幾次改")
    segs, unknown = [], []
    for part in _SPLIT.split(t):
        part = (part or "").strip(" ，,、")
        if not part:
            continue
        kind = classify(part)
        if kind is None:
            unknown.append(part)
            continue
        segs.append({"kind": kind, "mode": MODE_OF[kind], "instruction": part[:MAX_INSTRUCTION]})
    if len(segs) > MAX_SEGMENTS:
        raise EditError(400, "一次最多改 %d 處" % MAX_SEGMENTS)
    return {"segments": segs, "unknown": unknown}

_EDIT_BANNED = re.compile(r"參考|reference", re.I)
_REF_BANNED = re.compile(r"替換|換成|延長|extend|replace", re.I)

def _locked_line(locked):
    items = [str(x).strip()[:80] for x in (locked or []) if str(x).strip()][:MAX_LOCKED]
    return ("保持不變：" + "、".join(items) + "。") if items else ""

def prompt_for(kind, instruction, locked=None):
    ins = str(instruction or "").strip()
    if not ins:
        raise EditError(400, "請寫下要怎麼改")
    if len(ins) > MAX_INSTRUCTION:
        raise EditError(400, "說明太長了，請縮短到 %d 字以內" % MAX_INSTRUCTION)
    lock = _locked_line(locked)
    if MODE_OF[kind] == "edit":
        if _EDIT_BANNED.search(ins):
            raise EditError(400, "這類修改請直接寫「把什麼換成什麼」")
        p = "編輯 <Video_1>：%s。人物的臉、動作、運鏡和其他沒提到的地方都不變。%s" % (ins.rstrip("。"), lock)
    else:
        if _REF_BANNED.search(ins):
            raise EditError(400, "改鏡位時請寫想看到的角度，例如「鏡頭繞人物一圈」")
        p = "以 <Video_1> 的人物、服裝、場景和動作重拍：%s。人物外觀和動作不變。%s" % (ins.rstrip("。"), lock)
    return p.strip()

def check_mode(prompt, mode):
    p = str(prompt or "")
    if mode == "edit" and ("<Video_1>" not in p or re.search(r"參考\s*<Video_1>|reference\s*<Video_1>", p, re.I)):
        return "edit_prompt_shape"
    if mode == "reference" and re.search(r"替換|延長", p):
        return "reference_prompt_shape"
    return None

SECONDS_TOLERANCE = 0.5

def mp4_seconds(raw):
    if not isinstance(raw, (bytes, bytearray)):
        return None
    UNKNOWN = (0xFFFFFFFF, 0xFFFFFFFFFFFFFFFF)

    def boxes(start, end):
        i = start
        while i + 8 <= end:
            size, typ = struct.unpack(">I4s", raw[i:i + 8])
            hdr = 8
            if size == 1:
                if i + 16 > end:
                    raise ValueError("box")
                size, hdr = struct.unpack(">Q", raw[i + 8:i + 16])[0], 16
            elif size == 0:
                size = end - i
            if size < hdr or i + size > end:
                raise ValueError("box")
            yield typ, i + hdr, i + size
            i += size

    def child(start, end, want):
        return [(c, d) for t, c, d in boxes(start, end) if t == want]

    def full(c, v0, v1):
        fmt = v1 if raw[c] == 1 else v0
        return struct.unpack(fmt, raw[c:c + struct.calcsize(fmt)])

    try:
        top = list(boxes(0, len(raw)))
        moovs = [(a, b) for t, a, b in top if t == b"moov"]
        if len(moovs) != 1 or any(t == b"moof" for t, _a, _b in top):
            return None
        ma, mb = moovs[0]
        if child(ma, mb, b"mvex"):
            return None
        mv = child(ma, mb, b"mvhd")
        if len(mv) != 1:
            return None
        _vf, mts, mdu = full(mv[0][0], ">I8xII", ">I16xIQ")
        if mts <= 0:
            return None
        found = [mdu / mts] if mdu not in UNKNOWN else []
        traks = child(ma, mb, b"trak")
        if not traks:
            return None
        for ta, tb in traks:
            for c, _d in child(ta, tb, b"tkhd"):
                _vf, tdu = full(c, ">I16xI", ">I24xQ")
                if tdu not in UNKNOWN:
                    found.append(tdu / mts)
            for ea, eb in child(ta, tb, b"edts"):
                for c, d in child(ea, eb, b"elst"):
                    v1 = raw[c] == 1
                    n = struct.unpack(">I", raw[c + 4:c + 8])[0]
                    size = 20 if v1 else 12
                    if 8 + n * size > d - c:
                        return None
                    total = 0
                    for k in range(n):
                        at = c + 8 + k * size
                        seg = struct.unpack(">Q" if v1 else ">I", raw[at:at + (8 if v1 else 4)])[0]
                        if seg in UNKNOWN:
                            return None
                        total += seg
                    found.append(total / mts)
            for da, db in child(ta, tb, b"mdia"):
                md = child(da, db, b"mdhd")
                if len(md) != 1:
                    return None
                _vf, ts, du = full(md[0][0], ">I8xII", ">I16xIQ")
                if ts <= 0:
                    return None
                if du not in UNKNOWN:
                    found.append(du / ts)
                for ia, ib in child(da, db, b"minf"):
                    for sa, sb in child(ia, ib, b"stbl"):
                        for c, d in child(sa, sb, b"stts"):
                            n = struct.unpack(">I", raw[c + 4:c + 8])[0]
                            if 8 + n * 8 > d - c:
                                return None
                            total = 0
                            for k in range(n):
                                count, delta = struct.unpack(">II", raw[c + 8 + k * 8:c + 16 + k * 8])
                                total += count * delta
                            found.append(total / ts)
        best = max(found) if found else 0
        return best if best > 0 else None
    except (struct.error, IndexError, ValueError):
        return None

def seconds_shadow(client_value, measured, source):
    try:
        c = float(client_value)
    except (TypeError, ValueError):
        return None if client_value in (None, "") else {"client": str(client_value)[:20], "server": measured,
                                                         "from": source}
    if abs(c - measured) <= SECONDS_TOLERANCE:
        return None
    sys.stderr.write("[video-edit] shadow 原片秒數不一致：客戶端 %.3f、伺服器 %.3f（%s），以伺服器為準\n"
                     % (c, measured, source))
    return {"client": c, "server": measured, "from": source}

def seconds_for(mode, source_seconds, want=None):
    try:
        src = float(source_seconds)
    except (TypeError, ValueError):
        src = 0.0
    if src <= 0:
        raise EditError(400, "找不到這段影片的長度，請重新選一段")
    if mode == "edit":
        if src < REF_MIN or src > REF_MAX:
            raise EditError(400, "要改的影片長度需在 %d 到 %d 秒之間" % (REF_MIN, REF_MAX))
        return int(-(-src // 1))
    try:
        s = float(want) if want is not None else src
    except (TypeError, ValueError):
        s = src
    return int(min(REF_MAX, max(REF_MIN, -(-s // 1))))

def _model_modes(model, catalog):
    for it in catalog or ():
        if not isinstance(it, dict):
            continue
        if model in (it.get("ref"), it.get("send"), it.get("id")):
            c = it.get("constraints") or (it.get("meta") or {}).get("constraints") or {}
            m = c.get("modes") if isinstance(c, dict) else None
            return m if isinstance(m, dict) else None
    return None

def align_seconds(secs, rule):
    if not isinstance(rule, dict) or rule.get("source") == "table-default":
        return secs, None
    allow = sorted(float(x) for x in rule.get("allowed") or ())
    if allow:
        hit = [a for a in allow if a >= secs - 1e-6]
        return (int(-(-hit[0] // 1)) if hit else None), int(allow[-1])
    out = secs
    if rule.get("min") is not None:
        out = max(out, int(-(-float(rule["min"]) // 1)))
    mx = int(float(rule["max"])) if rule.get("max") is not None else None
    if mx is not None and out > mx:
        return None, mx
    return out, mx

def build_segment(req, rule=None, frames_fn=None):
    model = str(req.get("model") or "")
    if not MODEL_OK.match(model):
        raise EditError(400, "原鏡少了模型，沒辦法補生")
    prompt = str(req.get("prompt") or "").strip()
    if not prompt:
        raise EditError(400, "原鏡少了提示詞，沒辦法補生")
    if len(prompt) > MAX_PROMPT:
        raise EditError(400, "提示詞太長了")
    got = {}
    for key in ("first_frame", "last_frame"):
        v = req.get(key)
        if v in (None, ""):
            continue
        if not isinstance(v, str) or len(v) > MAX_FRAME_CHARS or not FRAME_OK.match(v):
            raise EditError(400, "銜接的畫格讀不到，請重新標一次")
        got[key] = v
    if "first_frame" not in got:
        raise EditError(400, "壞段在片頭，沒有前一格可以接，請改用重抽")
    if frames_fn is None:
        raise EditError(503, "壞段替換暫時不能用，請稍後再試")
    try:
        bad = float(req.get("bad_seconds"))
        secs = int(req.get("seconds"))
    except (TypeError, ValueError):
        raise EditError(400, "先標壞段的起點與迄點") from None
    if bad < 0.2:
        raise EditError(400, "壞段至少要 0.2 秒")
    if secs < bad - 1e-6 or secs < 1 or secs > REF_MAX:
        raise EditError(400, "補生的秒數不對，請重新標一次")
    asked = secs
    secs, mx = align_seconds(secs, rule)
    if secs is None:
        raise EditError(400, "壞段 %g 秒超過這個模型單支上限 %d 秒，請分成兩段" % (bad, mx))
    dropped = False
    try:
        fields, _notes = frames_fn(model, got.get("first_frame"), got.get("last_frame"))
    except ValueError:
        fields, _notes = frames_fn(model, got.get("first_frame"), None)
        dropped = True
    payload = dict({"model": model, "prompt": prompt, "seconds": secs}, **fields)
    for k in ("resolution", "aspect_ratio"):
        if req.get(k):
            payload[k] = str(req[k])[:10]
    if RATIO_FOLLOWS_FRAME.search(model):
        payload.pop("aspect_ratio", None)
    info = {"kind": SEGMENT, "mode": "first_frame", "provider": "appletoken", "model": model, "seconds": secs,
            "bad_seconds": round(bad, 3), "resolution": payload.get("resolution"), "draft": False}
    if secs != asked:
        info["aligned_from"] = asked
    if dropped:
        info["last_frame_dropped"] = True
    return payload, info

def build(req, catalog=None, kinds=None, measured=None, segment_rule=None, frames_fn=None):
    if not isinstance(req, dict):
        raise EditError(400, "格式不對")
    if str(req.get("kind") or "").strip() == SEGMENT:
        if kinds is not None and SEGMENT not in kinds:
            raise EditError(404, "沒有這一項")
        return build_segment(req, segment_rule, frames_fn)
    if kinds is not None and not (set(KINDS) & kinds):
        raise EditError(404, "沒有這一項")
    kind = str(req.get("kind") or "").strip()
    if kind not in KINDS:
        kind = classify(req.get("instruction")) or ""
    if kind not in KINDS:
        raise EditError(400, "看不出要怎麼改，請寫成「把什麼換成什麼」或「從哪個角度拍」")
    mode = MODE_OF[kind]
    prov = str(req.get("provider") or "appletoken")
    p = PROVIDERS.get(prov)
    if not p:
        raise EditError(400, "沒有這個來源")
    if not p["enabled"]:
        raise EditError(400, "這個來源還不能用")
    model = str(req.get("model") or p["default_model"])
    if model not in p["models"]:
        raise EditError(400, "這個模型不能改片")
    modes = _model_modes(model, catalog)
    if modes is not None and ("video_" + mode) not in modes:
        raise EditError(400, "這個模型不能這樣改")
    src = str(req.get("source") or "").strip()
    if not ASSET.match(src):
        raise EditError(400, "請先選一段已經生成的影片")
    looks = req.get("look_images") or []
    if not isinstance(looks, list) or len(looks) > MAX_LOOK_IMAGES:
        raise EditError(400, "定裝圖最多 %d 張" % MAX_LOOK_IMAGES)
    for u in looks:
        if not isinstance(u, str) or not ASSET.match(u):
            raise EditError(400, "定裝圖要先上傳成素材")
    if looks and mode != "reference":
        raise EditError(400, "定裝圖只用在改鏡位")
    res = "%s" % (req.get("resolution") or (DRAFT_RESOLUTION if req.get("draft", True) else FINAL_RESOLUTION))
    if res not in RESOLUTIONS:
        raise EditError(400, "解析度只能選 480p、720p 或 1080p")
    if not measured or not measured[0] or measured[0] <= 0:
        raise EditError(400, "讀不到這段影片的長度，請重新上傳這段影片再試一次")
    src_secs, src_from = float(measured[0]), str(measured[1])
    shadow = seconds_shadow(req.get("source_seconds"), src_secs, src_from)
    secs = seconds_for(mode, src_secs, req.get("seconds"))
    prompt = prompt_for(kind, req.get("instruction"), req.get("locked"))
    bad = check_mode(prompt, mode)
    if bad:
        raise EditError(400, "這句改法和改片方式對不上，請換個說法")
    refs = [{"type": "video", "url": src}] + [{"type": "image", "url": u} for u in looks]
    payload = {"model": model, "prompt": prompt, "input_references": refs, "reference_mode": mode,
               "seconds": secs, "resolution": res}
    if mode == "reference" and req.get("aspect_ratio"):
        payload["aspect_ratio"] = str(req["aspect_ratio"])[:10]
    if req.get("seed") is not None:
        try:
            payload["seed"] = int(req["seed"])
        except (TypeError, ValueError):
            raise EditError(400, "種子要是整數") from None
    info = {"kind": kind, "mode": mode, "provider": prov, "model": model, "seconds": secs, "resolution": res,
            "draft": res == DRAFT_RESOLUTION, "source_seconds": round(src_secs, 3), "seconds_from": src_from}
    if shadow:
        info["shadow"] = shadow
    return payload, info

def segment_model(req):
    if not isinstance(req, dict) or str(req.get("kind") or "").strip() != SEGMENT:
        return None
    return str(req.get("model") or ""), (2 if req.get("last_frame") else 1)

def catalog_row(listing, model):
    data = listing.get("data") if isinstance(listing, dict) else None
    rows = [it for it in (data if isinstance(data, list) else ()) if isinstance(it, dict)]
    hit = [it for it in rows if model and model in (it.get("ref"), it.get("id"))]
    if not hit:
        return None
    c = hit[0].get("constraints")
    return c if isinstance(c, dict) else {}

def needs_source(req):
    if not isinstance(req, dict) or str(req.get("kind") or "").strip() == SEGMENT:
        return None
    src = str(req.get("source") or "").strip()
    return src[len("asset://"):] if ASSET.match(src) else None

def _dec(v):
    if v is None or v == "":
        return None
    try:
        d = decimal.Decimal(str(v))
    except (decimal.InvalidOperation, ValueError):
        raise EditError(400, "上限要是數字") from None
    if not d.is_finite() or d <= 0:
        raise EditError(400, "上限要大於 0")
    return d

def cap_for(points, max_points=None, quoted_points=None):
    base = _dec(points)
    if base is None:
        raise EditError(502, "拿不到報價，沒有送出")
    q = lambda v: (v * CAP_FACTOR).quantize(decimal.Decimal("0.01"), rounding=decimal.ROUND_DOWN)
    caps = [q(base)]
    if _dec(quoted_points) is not None:
        caps.append(q(_dec(quoted_points)))
    if _dec(max_points) is not None:
        caps.append(_dec(max_points))
    return min(caps)

def check_cap(points, cap):
    p = _dec(points)
    if p is None:
        raise EditError(502, "拿不到報價，沒有送出")
    if p > cap:
        raise EditError(402, "這段要 %s 點，超過上限 %s 點，沒有送出" % (p.normalize(), cap.normalize()))
    return p

def clamp(points, cap):
    if cap is None or points is None:
        return points
    return min(decimal.Decimal(str(points)), decimal.Decimal(str(cap)))

ROUTES = ("/api/video-edit/plan", "/api/video-edit")

def cap_save(conn, user_id, quote_ref, cap, kind, info=None):
    info = info or {}
    sh = info.get("shadow") or {}
    client = sh.get("client") if isinstance(sh.get("client"), (int, float)) else None
    with conn.cursor() as cur:
        cur.execute("INSERT INTO video_edit_caps (quote_ref, user_id, cap_points, kind, server_seconds, seconds_from,"
                    " client_seconds, seconds_mismatch) VALUES (%s, %s::uuid, %s, %s, %s, %s, %s, %s)",
                    (str(quote_ref), str(user_id), cap, kind, info.get("source_seconds"), info.get("seconds_from"),
                     client, bool(sh) if info.get("seconds_from") else None))

def cap_clamped(conn, user_id, quote_ref, actual_points, job_id):
    with conn.cursor() as cur:
        cur.execute("UPDATE video_edit_caps SET clamped_actual_points = %s, clamped_job_id = %s, clamped_at = now()"
                    " WHERE quote_ref = %s AND user_id = %s::uuid",
                    (actual_points, str(job_id or "")[:200] or None, str(quote_ref), str(user_id)))

def cap_get(conn, user_id, quote_ref):
    with conn.cursor() as cur:
        cur.execute("SELECT cap_points FROM video_edit_caps WHERE quote_ref = %s AND user_id = %s::uuid",
                    (str(quote_ref), str(user_id)))
        row = cur.fetchone()
    return decimal.Decimal(str(row[0])) if row else None
