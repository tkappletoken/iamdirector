"""打 AppleToken 公開 API（/v2）的共用層。

正式站（studio_admin.py）與桌面版本機模式（local/studio_local.py）**import 同一份**，
不各抄一份（2026-11-16，plan_b55614 P2）。這裡只有「怎麼打上游、怎麼讀上游的錯」：

    request()          帶一把金鑰打 base + path（HTTP 那一層，不選金鑰、不記帳）
    ConsoleError       上游失敗的例外（code、body、timed_out、退避標頭）
    Cred               「這一件用哪一把金鑰」——一個 Cred 只裝一把
    retry_info()       哪些拒絕可以重送、等多久
    with_hint()        把上游 503／model_ref_required 翻成人話（原句不動）
    v2_base()          …/v1 → …/v2
    needs_ref()／ref_from_catalog()   /v1 時代的裸模型名稱 → /v2 的 ref

選金鑰、計費、歸屬**都不在這裡**——那些是正式站自己的事，本機模式只有使用者自己那一把。
這支只准 import 標準庫（本機模式打包的 Python 沒有任何第三方套件）。
"""
import json
import os
import re
import urllib.error
import urllib.request

# /v2 不收裸名稱；/v1 對裸名稱的語意是「固定由 Siraya 供應」（詳見 studio_admin.v2_model_ref）。
V1_PROVIDER = "siraya"


class ConsoleError(RuntimeError):
    """打 AppleToken 公開 API（gateway()）失敗。名字是歷史留下的：
    以前 console 內部端點也用它，那條路拆掉了。"""

    def __init__(self, code, body, timed_out=False, headers=None):
        super().__init__(body)
        self.code = code
        self.body = body
        # 上游回應標頭裡跟退避有關的那幾個（Retry-After）。只留這種，不留整包。
        self.headers = headers or {}
        # 逾時＝不知道上游有沒有收到（f10）。跟「上游明確拒絕」是兩回事，呼叫端要分開處理。
        self.timed_out = timed_out


# Gateway 的 503 `service_unavailable` 全是**平台端**的成因：沒有 adapter、金鑰
# 解密失敗、平台上游金鑰沒設／停用、平台上游額度用完（上游 402 改判 503）、
# 上游回 401/403（改寫成「平台上游憑證異常」）。回應上分不出是哪一種，真正的原因
# 只寫進 internal 進 log。所以這裡**不覆寫那句話**，只在後面加一句講清楚方向。
#
# 為什麼不覆寫：其中幾種**真的是模型不可用**，覆寫等於把幾件事講成一件。
# 為什麼要加：Gateway 那句「這個模型暫時無法使用，請聯絡管理者」讓創作者猜不到
# 是不是自己的描述或帳號出了問題。
#
# 2026-09-23 改：原本這句說「通常是這個帳號還沒開通上游服務，請聯絡我們開通」。
# 那個成因已經不會出現在 503：租戶沒有上游金鑰從 2026-09-05 起是 403
# `account_not_provisioned`，改成平台共用上游金鑰（providers.key_mode=platform）
# 之後更根本沒有「租戶開通上游」這件事。平台額度用完時還叫創作者去開通，方向是反的。
UPSTREAM_HINT = ("這是平台端的上游服務暫時異常，不是你的描述或帳號設定造成的——"
                 "請稍後再試；持續發生請聯絡我們。")


# ── 上游拒絕的退避分類（2026-11-05，計畫 appletoken-v2_7100cb v5）──
#
# 本站 /api 的錯誤回應多一個頂層 `retry: {retryable, after, reason}`，前端排隊與 cli 的
# http 層**只讀這一欄**決定要不要等、等多久，不各自解析上游的 error.code（跟量產接續開發
# 11-05 講定的分工）。只有 AppleToken 文件寫明「不扣額度、不建立任務」的拒絕才標 retryable：
#
#   429 rate_limited                 平台每分鐘限流；不帶 retry_after → after=None（自己指數退避）
#   429 upstream_error（其他 429）    上游節流／同時進行件數上限；有 Retry-After 照它，沒有約 60 秒
#   503 reason=circuit_open          熔斷；error.retry_after／Retry-After
#   503 reason=upstream_unavailable  那家上游打不通；Retry-After 300
#   503 code=maintenance             /v2 的維護（/v1 是 service_unavailable＋reason=maintenance，兩種都認）
#
# **逾時不算**：逾時＝不知道上游有沒有收到（f10），重送可能付兩次錢。route_paused、402、
# 一般 503、502 也不算。AppleToken 沒有 Idempotency-Key 機制（查過 gateway 原始碼），
# 所以「能不能重送」只能靠這張表判斷，不能靠標頭兜底。
RETRY_AFTER_DEFAULT = {"upstream_busy": 60, "upstream_unavailable": 300, "maintenance": 120}


def _secs(v):
    try:
        n = int(float(v))
    except (TypeError, ValueError):
        return None
    return n if 0 < n <= 3600 else None


def retry_info(e):
    """ConsoleError → {"retryable": True, "after": 秒數或 None, "reason": …}；不能重送回 None。"""
    if not isinstance(e, ConsoleError) or e.timed_out:
        return None
    inner = e.body.get("error") if isinstance(e.body, dict) else None
    inner = inner if isinstance(inner, dict) else {}
    code, why = inner.get("code"), inner.get("reason")
    after = _secs(inner.get("retry_after")) or _secs((e.headers or {}).get("retry-after"))
    if e.code == 429:
        reason = "rate_limited" if code == "rate_limited" else "upstream_busy"
    elif e.code == 503 and (code == "maintenance" or why == "maintenance"):
        reason = "maintenance"
    elif e.code == 503 and why in ("circuit_open", "upstream_unavailable"):
        reason = why
    else:
        return None
    return {"retryable": True, "after": after or RETRY_AFTER_DEFAULT.get(reason), "reason": reason}


def retry_field(e):
    info = retry_info(e)
    return {"retry": info} if info else {}


def with_hint(e):
    """把上游提示接在 Gateway 那句話後面。**原句一個字都不動。**

    body 可能是 dict（Gateway 的 JSON）也可能是字串（轉址、HTML 錯誤頁之類），
    兩種都要處理——只處理 dict 的話，字串那條會靜靜地把提示丟掉，
    而那正是「最需要提示」的情況（連 JSON 都回不出來時）。
    """
    if isinstance(e.body, dict) and isinstance(e.body.get("error"), dict) \
            and e.body["error"].get("code") == "model_ref_required":
        return model_ref_hint(e.body)
    if e.code != 503:
        return e.body
    if isinstance(e.body, dict):
        out = dict(e.body)
        inner = out.get("error")
        if isinstance(inner, dict) and inner.get("message"):
            inner = dict(inner)
            inner["message"] = "%s（%s）" % (inner["message"], UPSTREAM_HINT)
            out["error"] = inner
        elif out.get("message"):
            out["message"] = "%s（%s）" % (out["message"], UPSTREAM_HINT)
        else:
            out["hint"] = UPSTREAM_HINT
        return out
    return "%s（%s）" % (e.body, UPSTREAM_HINT)


def model_ref_hint(body):
    """上游 400 model_ref_required → 看得懂的一句話。候選照上游給的列出來（原句保留在 upstream_message）。"""
    inner = body.get("error") or {}
    cands = inner.get("candidates") or body.get("candidates") or []
    # 上游（catalog.ts）給的是 {id, slug, ref}：取 ref（送件要填的就是它）；字串也收
    cands = [str(c.get("ref") or c.get("id") or "") if isinstance(c, dict) else str(c)
             for c in cands if isinstance(c, (dict, str))]
    cands = [c for c in cands if c][:6]
    msg = "上游認不得這個模型名稱，需要帶供應商前綴的完整名稱"
    msg += ("，請改用：" + "、".join(cands)) if cands else "（上游沒有給候選，請重新選一次模型）"
    out = dict(inner, message=msg, upstream_message=inner.get("message"))
    return dict(body, error=out)


class Cred:
    """這一次打 Gateway 用哪一把金鑰。**一個 Cred 只裝一把**，所以不存在
    「這把失敗就換那把」的路徑——own_key 的 401 不會變成平台金鑰的重試。

        own_key  創作者自己的金鑰（user_api_keys 解出來的明文）
        points   平台金鑰（STUDIO_PLATFORM_API_KEY）
    """
    __slots__ = ("payer", "key")

    def __init__(self, payer, key=None):
        self.payer = payer
        self.key = key

    def __repr__(self):                       # 不讓金鑰經由 repr 進 log
        return "Cred(%s)" % self.payer


def v2_base(base):
    """結尾是 /v1 的位址換成 /v2；其他形狀原樣回（人刻意指的路，不猜）。"""
    return re.sub(r"/v1$", "/v2", base) if base else base


# ── 送件 body 的共用檢查（正式站與本機模式同一套規則）──
SECONDS_HINT = ("seconds 必須是正數：上游不再接受 -1（帶參考影片時也一樣，報價與凍結都靠它）。"
                "這通常是舊的頁面送出來的，請重新整理後再送")


def has_video_ref(body):
    """payload 有沒有帶參考影片（input_references 裡 type＝video）。"""
    refs = body.get("input_references") if isinstance(body, dict) else None
    return isinstance(refs, list) and any(isinstance(r, dict) and r.get("type") == "video" for r in refs)


def bad_seconds(body):
    """seconds 有帶、但不是正數（-1、0、字串）→ True。沒帶交給上游判斷。"""
    if not isinstance(body, dict) or "seconds" not in body or body["seconds"] is None:
        return False
    v = body["seconds"]
    return isinstance(v, bool) or not isinstance(v, (int, float)) or not v > 0


# ── 配音、配樂的請求規則（正式站與本機模式同一套）──
# 配音／配樂（c7）：上游收的欄位（照 AppleToken gateway 的 domain/speech.ts 與 domain/music.ts）。
# 多帶的欄位上游一律 400，這裡先擋，免得報了價才在確認時失敗。
TTS_FIELDS = ("model", "input", "voice", "response_format", "speed")
MUSIC_FIELDS = ("model", "lyrics", "prompt", "response_format", "lyrics_optimizer")
TTS_MAX_CHARS = 4096                 # 上游 SPEECH_INPUT_MAX_DEFAULT
MODEL_ID = re.compile(r"^[A-Za-z0-9._/:-]{1,128}$")


# 上游 /v2 只收帶供應商前綴的模型 ref（2026-11-03 真實上游實測，計畫 f9b1fe n12 ①）：
# 沒前綴的 id 一律回 400 model_ref_required。/v2/models 列出的配音配樂全部是 gmi/ 開頭。
# 存檔與角色聲音卡裡已經有舊的、沒前綴的值，所以在伺服器這一層補上，不要求畫面先清資料。
AUDIO_MODEL_PREFIX = "gmi/"


def audio_model_ref(model):
    """配音／配樂的模型 id → 上游收的 ref。已經帶前綴（有 /）的原樣回。"""
    if isinstance(model, str) and model and "/" not in model:
        return AUDIO_MODEL_PREFIX + model
    return model


def request(base, path, key, payload=None, method=None, timeout=15.0, raw=False, meta=None,
            stream=False, user_agent="iamdirector/1.0 (+python-urllib)"):
    """帶 key 打 base + path。回 JSON（raw=True 回位元組；stream=True 回還沒讀的回應物件，呼叫端 close）。
    meta：給一個 dict 就把回應的 Content-Type 與 X-AppleToken-* 標頭填進去。
    失敗一律丟 ConsoleError；**不換金鑰重送**——要不要重送由呼叫端看 retry_info() 決定。"""
    data = json.dumps(payload).encode() if payload is not None else None
    req = urllib.request.Request(base + path, data=data,
                                 method=method or ("POST" if data else "GET"))
    req.add_header("Authorization", "Bearer " + key)
    # Cloudflare 會擋掉 python-urllib 的預設 User-Agent（403 error code 1010）。
    # 症狀會是「連 401 都收不到」而不是一個看得懂的錯誤，所以一律換掉。
    req.add_header("User-Agent", user_agent)
    if data:
        req.add_header("Content-Type", "application/json")
    try:
        if stream:
            return urllib.request.urlopen(req, timeout=timeout)
        with urllib.request.urlopen(req, timeout=timeout) as r:
            if meta is not None:
                meta["content_type"] = r.headers.get("Content-Type") or ""
                meta.update({k.lower(): v for k, v in r.headers.items()
                             if k.lower().startswith("x-appletoken-")})
            # raw=True 給成品內容用：那是位元組不是 JSON，硬解會炸在一個
            # 看不出原因的地方（「Expecting value: line 1 column 1」）。
            return r.read() if raw else json.loads(r.read() or b"{}")
    except urllib.error.HTTPError as e:
        body = e.read().decode(errors="replace")[:1200]
        try:
            body = json.loads(body)
        except ValueError:
            pass
        # own_key 的 401 原樣回給呼叫端，**絕不**改用別把金鑰重送。
        ra = e.headers.get("Retry-After") if e.headers is not None else None
        raise ConsoleError(e.code, body, headers={"retry-after": ra} if ra else None) from None
    except (urllib.error.URLError, OSError, ValueError) as e:
        timed_out = isinstance(e, TimeoutError) or isinstance(getattr(e, "reason", None), TimeoutError)
        raise ConsoleError(502, "連不上 Gateway：%s" % e, timed_out=timed_out) from None


def needs_ref(model):
    """這個名稱要不要查目錄換成 /v2 的 ref（已經是 provider/name 或 mdl_ 就不用）。"""
    return bool(model) and "/" not in model and not model.startswith("mdl_")


def ref_from_catalog(model, listing):
    """在 /models 的回應裡找 family＝model、provider＝siraya 的那一列的 ref；對不到原樣回。"""
    rows = listing.get("data") if isinstance(listing, dict) else None
    rows = [m for m in rows if isinstance(m, dict)] if isinstance(rows, list) else []
    if any(m.get("slug") == model for m in rows):
        return model                      # 它本來就是 /v2 的 slug
    for m in rows:
        p = m.get("provider") if isinstance(m.get("provider"), dict) else {}
        if m.get("family") == model and p.get("id") == V1_PROVIDER and m.get("ref"):
            return m["ref"]
    return model


# ─────────────────────── 生圖逾時／斷線後找回（2026-11-20，網頁與本機共用） ───────────────────────
#
# AppleToken 的生圖是同步端點：等不到回應時（逾時、送出去之後連線斷了），只能回頭讀 /v2/usage 的圖片列，
# 用「這次送件的時間窗＋模型」對出那一筆，**剛好一筆**才拿它的 job_id（img_…）打 GET /v2/images/{id}。
# 只讀、絕不重送；零筆、多筆不猜。開關 IMAGE_RECOVER=off|shadow|on（預設 off），語意由呼叫端照做：
#   off 不找；shadow 只記結果、回應不變；on 剛好一筆才拿回。
# AppleToken 補上 client_reference 與 GET /v2/images 清單之後，只換 find_image 的找法（client_ref 參數已留好）。
IMAGE_RECOVER_SLACK = 30          # 兩邊時鐘可能差幾秒：時間窗前後各放寬（放寬只會讓結果變多筆，多筆不猜）
IMG_ID = re.compile(r"^img_[0-9a-f]{1,64}$")     # 照 AppleToken 的 imageParams
IMAGE_LOST_TEXT = ("等不到這張圖（%s 送出的 %s）。可能已經生成了，但用量紀錄裡找不到唯一對得上的一筆，不替你猜；"
                   "請到 AppleToken 的用量頁查 %s 之後的圖片紀錄。")


def with_n(payload, n):
    """生圖要幾張：真的要多張才帶 n（跟 ui2 圖片分頁同一條規則）。目錄 acceptsN false 的模型沒有這個參數，
    連 n=1 都回 400（12-22 正式站：角色頁生參考圖選 Seedream 5.5）。"""
    return dict(payload, n=n) if n > 1 else payload


def image_recover_mode():
    """IMAGE_RECOVER=off|shadow|on（預設 off）。其他值一律當 off。"""
    v = os.environ.get("IMAGE_RECOVER", "off").strip().lower()
    return v if v in ("shadow", "on") else "off"


def dropped(e):
    """送出去之後連線斷了（不是上游回了錯誤）：request() 把 URLError／OSError 包成 502「連不上 Gateway」。"""
    return isinstance(e, ConsoleError) and e.code == 502 and isinstance(e.body, str) \
        and e.body.startswith("連不上 Gateway")


def find_image(get, names, since, until, client_ref=None):
    """這次送件在上游的那一筆圖片生成 → (outcome, id)；outcome 是 found／none／multi／error。
    get(path) 打上游回 JSON（呼叫端帶自己的金鑰）；names 是送件模型的各種寫法（原字串、/v2 的 ref）。
    client_ref：之後 AppleToken 有 client_reference 時改用它精確找；現在還沒有那條端點，傳了也不用。"""
    try:
        got = get("/usage?limit=100")
    except ConsoleError:
        return "error", None
    rows = got.get("data") if isinstance(got, dict) else None
    if not isinstance(rows, list):
        return "error", None
    lo, hi = since - IMAGE_RECOVER_SLACK, until + IMAGE_RECOVER_SLACK
    hits = [r.get("job_id") for r in rows
            if isinstance(r, dict) and r.get("modality") == "image" and r.get("model") in names
            and isinstance(r.get("created_at"), (int, float)) and lo <= r["created_at"] <= hi
            and isinstance(r.get("job_id"), str) and IMG_ID.match(r["job_id"])]
    if len(hits) == 1:
        return "found", hits[0]
    return ("none" if not hits else "multi"), None


def recover_image(get, names, since, until, client_ref=None):
    """find_image ＋ GET /v2/images/{id} → (回應 或 None, outcome, id)。
    找到了但一張網址都沒有（b64_json 那次上游沒落地）算 unfetchable。"""
    outcome, iid = find_image(get, names, since, until, client_ref)
    if outcome != "found":
        return None, outcome, None
    try:
        got = get("/images/" + iid)
    except ConsoleError:
        got = None
    items = got.get("data") if isinstance(got, dict) else None
    if not (isinstance(items, list) and any(isinstance(x, dict) and x.get("url") for x in items)):
        return None, "unfetchable", iid
    return got, "found", iid
