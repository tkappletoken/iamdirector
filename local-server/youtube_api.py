"""YouTube Data API v3 與 Google OAuth 的 HTTP 那一層（計畫 youtube_0f9bd1）。**純標準庫。**

這一支只負責「把請求送出去、把回應分類」，不碰資料庫、不碰 cookie、不碰 S3。
狀態（誰連了哪個頻道、上傳到哪裡）在 youtube_publish.py。

## 祕密不外流：錯誤訊息只由狀態碼與 reason 組成

Google 的錯誤 body 會回顯我們送出去的東西（redirect_uri、有時候是 code 或 token 的片段），
而 session URI 本身就是一次上傳的通行證。所以 `YouTubeError` 的訊息**只拼**
HTTP 狀態碼、`error.errors[].reason`、OAuth 的 `error` 代碼——都是 Google 定義的短字，
不含任何我們送出的值。原文一律不轉出去（不進回應、不進 log、不進例外）。
`redact()` 是保險：任何要印出去的字串再過一次，把長得像 token／code／upload_id 的東西遮掉。

## HTTP 可注入

`_http` 是模組層函式，測試把它換成假的 YouTube（記憶體裡模擬 resumable、308、5xx、
配額用完、token 失效）。錯誤路徑才是重點——真網路上很難重現。
"""
import base64
import hashlib
import json
import re
import secrets
import urllib.error
import urllib.parse
import urllib.request

AUTH_URL = "https://accounts.google.com/o/oauth2/v2/auth"
TOKEN_URL = "https://oauth2.googleapis.com/token"
REVOKE_URL = "https://oauth2.googleapis.com/revoke"
UPLOAD_URL = "https://www.googleapis.com/upload/youtube/v3/videos"
API = "https://www.googleapis.com/youtube/v3"
THUMB_URL = "https://www.googleapis.com/upload/youtube/v3/thumbnails/set"

# 最小 scope：連結時只要上傳（videos.insert、thumbnails.set 都收 youtube.upload）；
# 播放清單（playlists.list mine／insert、playlistItems.insert）不收 youtube.upload，
# 最小可用的是 youtube.force-ssl，要用播放清單時才分次加（include_granted_scopes）。
SCOPE_UPLOAD = "https://www.googleapis.com/auth/youtube.upload"
SCOPE_MANAGE = "https://www.googleapis.com/auth/youtube.force-ssl"

TIMEOUT = 60
CHUNK = 8 * 1024 * 1024                 # resumable 每段大小：必須是 256 KiB 的倍數
assert CHUNK % (256 * 1024) == 0

# Google 定義、會出現在 errors[].reason 的配額類代碼
QUOTA_REASONS = ("quotaExceeded", "dailyLimitExceeded", "uploadLimitExceeded")
RATE_REASONS = ("rateLimitExceeded", "userRateLimitExceeded", "backendError")


class YouTubeError(Exception):
    """kind：
        auth     token 失效／被撤銷（invalid_grant、401 refresh 後仍 401）→ 要重新連結
        quota    配額用完 → 排著，等太平洋時間午夜重置
        session  resumable session 不見了（404／410）→ 重開一個 session 從 0 傳
        retry    5xx、429、連線錯誤 → 退避後重試
        fatal    其他 4xx → 這一件失敗
    message 只含狀態碼與 Google 的 reason 代碼（見檔頭）。"""

    def __init__(self, kind, status, reason=""):
        self.kind, self.status, self.reason = kind, status, reason
        super().__init__("YouTube %s（HTTP %s%s）" % (kind, status, "，" + reason if reason else ""))


_REDACT = [
    re.compile(r"ya29\.[A-Za-z0-9._-]+"),                    # access token
    re.compile(r"1//[A-Za-z0-9._-]+"),                       # refresh token
    re.compile(r"(?i)bearer\s+[A-Za-z0-9._~+/=-]+"),
    re.compile(r"(?i)(upload_id|code|access_token|refresh_token|client_secret|id_token)=[^&\s\"']+"),
    re.compile(r"(?i)\"(access_token|refresh_token|id_token|client_secret|code)\"\s*:\s*\"[^\"]*\""),
    re.compile(r"v1a?\.[A-Za-z0-9_-]{40,}"),                 # secretbox 密文
]


def redact(text):
    s = str(text or "")
    for p in _REDACT:
        s = p.sub("[遮蔽]", s)
    return s


def _http(method, url, headers=None, body=None, timeout=TIMEOUT):
    """回 (status, headers（小寫鍵的 dict）, body bytes)。HTTP 錯誤也回（不拋）；連不上拋 YouTubeError(retry)。

    308（resumable 的「還沒傳完」）urllib 會當成轉址去跟，所以關掉轉址處理。"""
    req = urllib.request.Request(url, data=body, headers=headers or {}, method=method)
    opener = urllib.request.build_opener(_NoRedirect)
    try:
        with opener.open(req, timeout=timeout) as r:
            return r.status, {k.lower(): v for k, v in r.headers.items()}, r.read()
    except urllib.error.HTTPError as e:
        try:
            raw = e.read()
        except Exception:                                     # noqa: BLE001
            raw = b""
        return e.code, {k.lower(): v for k, v in (e.headers or {}).items()}, raw
    except Exception as e:                                    # noqa: BLE001
        raise YouTubeError("retry", 0, type(e).__name__) from None


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *a, **k):
        return None


def _reasons(raw):
    """Google 錯誤 body 裡的 reason 代碼（只取代碼，不取 message）。"""
    try:
        j = json.loads(raw or b"{}")
    except ValueError:
        return []
    err = j.get("error") if isinstance(j, dict) else None
    out = []
    if isinstance(err, dict):
        for e in err.get("errors") or []:
            if isinstance(e, dict) and re.match(r"^[A-Za-z]{1,64}$", str(e.get("reason") or "")):
                out.append(e["reason"])
        st = err.get("status")
        if not out and isinstance(st, str) and re.match(r"^[A-Z_]{1,64}$", st):
            out.append(st)
    elif isinstance(err, str) and re.match(r"^[a-z_]{1,64}$", err):   # OAuth：{"error": "invalid_grant"}
        out.append(err)
    return out


def classify(status, raw):
    """把一個非成功的回應變成 YouTubeError。"""
    rs = _reasons(raw)
    reason = ",".join(rs[:3])
    if any(r in QUOTA_REASONS for r in rs):
        return YouTubeError("quota", status, reason)
    if status == 401 or "invalid_grant" in rs:
        return YouTubeError("auth", status, reason)
    if status in (404, 410):
        return YouTubeError("session", status, reason)
    if status >= 500 or status == 429 or any(r in RATE_REASONS for r in rs):
        return YouTubeError("retry", status, reason)
    return YouTubeError("fatal", status, reason)


def _json_ok(status, raw):
    if 200 <= status < 300:
        try:
            return json.loads(raw or b"{}")
        except ValueError:
            raise YouTubeError("retry", status, "badJson") from None
    raise classify(status, raw)


# ───────────────────────────────────────────── OAuth

def new_state():
    return secrets.token_urlsafe(32)


def new_verifier():
    return secrets.token_urlsafe(48)


def challenge(verifier):
    return base64.urlsafe_b64encode(hashlib.sha256(verifier.encode()).digest()).rstrip(b"=").decode()


def authorize_url(client_id, redirect_uri, state, verifier, playlists=False):
    # profile（非敏感）：id_token 帶 Google 帳號顯示名稱，上傳前就能寫出會傳到哪個帳號（審核準備 D2）
    scopes = ["openid", "profile", SCOPE_UPLOAD] + ([SCOPE_MANAGE] if playlists else [])
    q = {"client_id": client_id, "redirect_uri": redirect_uri, "response_type": "code",
         "scope": " ".join(scopes), "state": state,
         "code_challenge": challenge(verifier), "code_challenge_method": "S256",
         # offline＋consent 才拿得到 refresh token；include_granted_scopes 讓之後加授權時保留原本的
         "access_type": "offline", "prompt": "consent", "include_granted_scopes": "true"}
    return AUTH_URL + "?" + urllib.parse.urlencode(q)


def _form(url, fields):
    st, _h, raw = _http("POST", url, {"Content-Type": "application/x-www-form-urlencoded"},
                        urllib.parse.urlencode(fields).encode())
    return st, raw


def _jwt_claims(id_token):
    # id_token 是直接從 Google 的 token 端點（TLS）拿到的，不是從瀏覽器轉來的，所以只解不驗簽
    try:
        part = (id_token or "").split(".")[1]
        j = json.loads(base64.urlsafe_b64decode(part + "=" * (-len(part) % 4)))
        return j if isinstance(j, dict) else {}
    except Exception:                                         # noqa: BLE001
        return {}


def _jwt_sub(id_token):
    return str(_jwt_claims(id_token).get("sub") or "")


def exchange_code(client_id, client_secret, code, redirect_uri, verifier):
    """code → {refresh_token, access_token, scopes, google_sub, google_name}。沒有 refresh_token 視為失敗。"""
    st, raw = _form(TOKEN_URL, {"grant_type": "authorization_code", "code": code,
                                "client_id": client_id, "client_secret": client_secret,
                                "redirect_uri": redirect_uri, "code_verifier": verifier})
    j = _json_ok(st, raw)
    if not j.get("refresh_token") or not j.get("access_token"):
        raise YouTubeError("fatal", st, "noRefreshToken")
    return {"refresh_token": j["refresh_token"], "access_token": j["access_token"],
            "scopes": sorted(set(str(j.get("scope") or "").split())),
            "google_sub": _jwt_sub(j.get("id_token")),
            "google_name": str(_jwt_claims(j.get("id_token")).get("name") or "")[:200]}


def refresh(client_id, client_secret, refresh_token):
    """refresh token → (access_token, 秒數)。invalid_grant → YouTubeError(auth)。"""
    st, raw = _form(TOKEN_URL, {"grant_type": "refresh_token", "refresh_token": refresh_token,
                                "client_id": client_id, "client_secret": client_secret})
    if st == 400 and "invalid_grant" in _reasons(raw):
        raise YouTubeError("auth", st, "invalid_grant")
    j = _json_ok(st, raw)
    if not j.get("access_token"):
        raise YouTubeError("retry", st, "noAccessToken")
    return j["access_token"], int(j.get("expires_in") or 3600)


def revoke(token):
    """盡力撤銷（解除連結時）。失敗不拋——本站這邊照樣清掉。"""
    try:
        st, _raw = _form(REVOKE_URL, {"token": token})
        return 200 <= st < 300
    except YouTubeError:
        return False


# ───────────────────────────────────────────── resumable 上傳

def video_resource(meta):
    """meta（youtube_publish 驗過的欄位）→ videos.insert 的 body。"""
    status = {"privacyStatus": "private" if meta["privacy"] == "scheduled" else meta["privacy"],
              "selfDeclaredMadeForKids": bool(meta.get("made_for_kids")),
              "containsSyntheticMedia": bool(meta.get("synthetic", True))}
    if meta["privacy"] == "scheduled":
        status["publishAt"] = meta["publish_at"]
    snippet = {"title": meta["title"], "description": meta.get("description") or ""}
    if meta.get("tags"):
        snippet["tags"] = list(meta["tags"])
    return {"snippet": snippet, "status": status}


def start_session(access, meta, size, mime="video/mp4"):
    """開一個 resumable session，回 session URI。"""
    body = json.dumps(video_resource(meta), ensure_ascii=False).encode()
    st, h, raw = _http("POST", UPLOAD_URL + "?uploadType=resumable&part=snippet,status",
                       {"Authorization": "Bearer " + access,
                        "Content-Type": "application/json; charset=UTF-8",
                        "X-Upload-Content-Length": str(size), "X-Upload-Content-Type": mime},
                       body)
    if not (200 <= st < 300):
        raise classify(st, raw)
    loc = h.get("location") or ""
    if not loc.startswith("https://"):
        raise YouTubeError("retry", st, "noLocation")
    return loc


def _received(h):
    """308 的 Range: bytes=0-N → 下一個要送的位元組（N+1）；沒有 Range → 0。"""
    m = re.match(r"^bytes=0-(\d+)$", (h.get("range") or "").strip())
    return int(m.group(1)) + 1 if m else 0


def _upload_reply(st, h, raw):
    if st in (200, 201):
        return "done", _json_ok(st, raw)
    if st == 308:
        return "partial", _received(h)
    raise classify(st, raw)


def put_chunk(access, session, data, start, total):
    """送 [start, start+len) 這一段。回 ('done', video) 或 ('partial', 下一個位元組)。"""
    end = start + len(data) - 1
    st, h, raw = _http("PUT", session, {"Authorization": "Bearer " + access,
                                        "Content-Length": str(len(data)),
                                        "Content-Range": "bytes %d-%d/%d" % (start, end, total)},
                       bytes(data))
    return _upload_reply(st, h, raw)


def query_offset(access, session, total):
    """問 YouTube 已經收到哪裡（中斷後續傳的第一步）。"""
    st, h, raw = _http("PUT", session, {"Authorization": "Bearer " + access, "Content-Length": "0",
                                        "Content-Range": "bytes */%d" % total}, b"")
    return _upload_reply(st, h, raw)


# ───────────────────────────────────────────── 上傳之後

def set_thumbnail(access, video_id, raw, mime):
    st, _h, body = _http("POST", THUMB_URL + "?" + urllib.parse.urlencode({"videoId": video_id}),
                         {"Authorization": "Bearer " + access, "Content-Type": mime}, raw)
    _json_ok(st, body)


def list_playlists(access):
    out, page = [], ""
    for _ in range(4):                                         # 最多 200 個，夠選了
        q = {"part": "snippet,status", "mine": "true", "maxResults": "50"}
        if page:
            q["pageToken"] = page
        st, _h, raw = _http("GET", API + "/playlists?" + urllib.parse.urlencode(q),
                            {"Authorization": "Bearer " + access})
        j = _json_ok(st, raw)
        for it in j.get("items") or []:
            out.append({"id": str(it.get("id") or ""),
                        "title": str((it.get("snippet") or {}).get("title") or ""),
                        "privacy": str((it.get("status") or {}).get("privacyStatus") or "")})
        page = j.get("nextPageToken") or ""
        if not page:
            break
    return out


def create_playlist(access, title, privacy):
    body = json.dumps({"snippet": {"title": title}, "status": {"privacyStatus": privacy}},
                      ensure_ascii=False).encode()
    st, _h, raw = _http("POST", API + "/playlists?part=snippet,status",
                        {"Authorization": "Bearer " + access,
                         "Content-Type": "application/json; charset=UTF-8"}, body)
    j = _json_ok(st, raw)
    return {"id": str(j.get("id") or ""), "title": title, "privacy": privacy}


def add_to_playlist(access, playlist_id, video_id):
    body = json.dumps({"snippet": {"playlistId": playlist_id,
                                   "resourceId": {"kind": "youtube#video", "videoId": video_id}}}).encode()
    st, _h, raw = _http("POST", API + "/playlistItems?part=snippet",
                        {"Authorization": "Bearer " + access,
                         "Content-Type": "application/json; charset=UTF-8"}, body)
    _json_ok(st, raw)
