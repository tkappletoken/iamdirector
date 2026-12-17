"""桌面本機模式的 YouTube 上架（開關 STUDIO_LOCAL_YOUTUBE，預設 off）。

網頁版（youtube_publish.py）用的是本站的 Google 用戶端、資料庫、S3；桌面版開源、不依賴 iamdirector.app，
所以這裡改用**使用者自己的 Google OAuth 用戶端**（Google Cloud 建的「電腦版應用程式」用戶端），
HTTP 那一層與欄位驗證跟網頁版同一份（youtube_api.py、youtube_core.py）。

## 祕密放在殼的 keystore，不放這個資料夾

    來源名稱 youtube，值是緊湊 JSON {"cid": 用戶端 id, "cs": 用戶端密鑰, "rt": refresh token}
    （keystore 只收 [\\x21-\\x7e]{8,512}：不能有空白，所以 separators 不帶空格）。
    殼在 init 經 keys 帶進來；改了就 store_key 回殼。access token 只在記憶體。
    youtube.json（資料夾裡）只記沒有祕密的東西：連到哪個 Google 帳號的顯示名稱、頻道名、授權範圍、上傳件。
    resumable 的 session URI 也只在記憶體：App 關掉重開，沒傳完的件從 0 重傳。

## 授權：系統瀏覽器＋回環

    POST /api/youtube/connect → {url, external: true}；畫面交給殼用系統瀏覽器開（殼不會把它當雲端登入攔下）。
    redirect_uri＝http://127.0.0.1:<這次的連接埠>/youtube/callback（Google 的電腦版用戶端允許任何回環連接埠）。
    系統瀏覽器帶不了 X-Local-Token，所以閘門只對「GET /youtube/callback 而且 state 對得上一筆待完成的授權」放行：
    state 隨機 32 bytes、只能用一次、10 分鐘過期；PKCE verifier 留在伺服器。

## 上傳

    程序內一條背景執行緒，照 youtube_api 的 resumable 一段一段送；來源只收這台電腦上已經有的檔
    （完成的匯出成品、存到本機的成片）。配額用完不算失敗，排到太平洋時間午夜之後自動續傳。
    自動上架（/api/youtube/auto）不在本機模式。
"""
import datetime
import html
import json
import os
import re
import threading
import time
import uuid

import local_media
import youtube_api
import youtube_core
from youtube_core import PublishError

ENV = "STUDIO_LOCAL_YOUTUBE"
SOURCE = "youtube"                     # 殼 keystore 的來源名稱（^[a-z0-9][a-z0-9-]{1,31}$）
CALLBACK_PATH = "/youtube/callback"
STATE_TTL = 600
PENDING_MAX = 8
CLIENT_ID = re.compile(r"^[A-Za-z0-9._-]{10,150}$")
CLIENT_SECRET = re.compile(r"^[A-Za-z0-9._-]{8,80}$")
STATE_RE = re.compile(r"^[A-Za-z0-9_-]{43}$")
SECRET_MAX = 512
MAX_ATTEMPTS = 8
BACKOFF = (30, 60, 120, 240, 480, 960, 1920, 3600)
POLL = 5.0
LIVE = ("queued", "uploading")

# 路由（studio_local 只做分派）。/api/youtube/auto 留在 MISSING：自動上架要接在匯出完成上，本機模式沒有做
GET_ROUTES = ("/api/youtube/status", "/api/youtube/playlists", "/api/youtube/uploads")
POST_ROUTES = ("/api/youtube/connect", "/api/youtube/disconnect", "/api/youtube/playlists",
               "/api/youtube/uploads", "/api/youtube/uploads/cancel", "/api/youtube/uploads/retry")
ROUTES = tuple(sorted(set(GET_ROUTES + POST_ROUTES)))

PAGE = ("<!DOCTYPE html><html lang=\"zh-Hant\"><head><meta charset=\"utf-8\"><title>iamdirector</title>"
        "<meta name=\"viewport\" content=\"width=device-width,initial-scale=1\"></head>"
        "<body style=\"font-family:system-ui,sans-serif;background:#0b0c0e;color:#f0ece2;display:grid;"
        "place-items:center;min-height:90vh;margin:0\"><main style=\"text-align:center;padding:24px\">"
        "<h1 style=\"font-size:22px;margin:0 0 8px\">%s</h1><p style=\"margin:0;color:#a8a49a\">%s</p></main></body></html>")
PAGE_OK = ("YouTube 已連結", "可以關掉這個分頁，回到 iamdirector。")
PAGE_BAD = ("沒有連結成功", "回到 iamdirector 再按一次「連結 YouTube」。")


def on():
    return os.environ.get(ENV, "").strip().lower() in ("1", "on", "true")


def _now():
    return datetime.datetime.now(datetime.timezone.utc)


def _iso(t):
    return t.isoformat(timespec="seconds") if t else None


def _log(msg):
    print("[youtube-local] " + youtube_api.redact(msg), flush=True)


def parse_secret(raw):
    """keystore 的值 → dict（壞掉回 None）。"""
    try:
        d = json.loads(raw) if isinstance(raw, str) else None
    except ValueError:
        return None
    if not isinstance(d, dict) or not CLIENT_ID.match(str(d.get("cid") or "")) \
            or not CLIENT_SECRET.match(str(d.get("cs") or "")):
        return None
    out = {"cid": d["cid"], "cs": d["cs"]}
    if isinstance(d.get("rt"), str) and d["rt"]:
        out["rt"] = d["rt"]
    return out


def pack_secret(d):
    return json.dumps(d, separators=(",", ":"), ensure_ascii=True)


class LocalYouTube:
    """sources：{"export"|"video": local_media.FileSource}；store_secret(值或 None) → 存進殼了沒有；
    read_original(素材 id) → (位元組, mime)。"""

    def __init__(self, data_dir, sources, store_secret, read_original, secret=None):
        self.path = os.path.join(data_dir, "youtube.json")
        self.sources = sources
        self.store_secret = store_secret
        self.read_original = read_original
        self.lock = threading.Lock()
        self.secret = parse_secret(secret)
        self.pending = {}                 # state → (verifier, 時間)
        self.access = None                # (access token, 到期 epoch)
        self.sessions = {}                # 上傳件 id → resumable session URI（只在記憶體）
        self.wake = threading.Event()
        self.started = False
        self.data = self._load()
        if any(u.get("state") in LIVE for u in self.data["uploads"]):
            self.start()

    # ── 存檔（沒有祕密）──
    def _load(self):
        try:
            with open(self.path, encoding="utf-8") as f:
                d = json.load(f)
        except (OSError, ValueError):
            d = {}
        conn = d.get("conn") if isinstance(d.get("conn"), dict) else None
        ups = [u for u in d.get("uploads") or [] if isinstance(u, dict) and u.get("id")]
        for u in ups:
            if u.get("state") == "uploading":     # 上次關 App 時還在傳：session 沒存，從 0 重來
                u.update(state="queued", bytes_sent=0)
        return {"conn": conn, "uploads": ups}

    def _save(self):
        tmp = self.path + ".tmp"
        fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            json.dump(self.data, f, ensure_ascii=False)
        os.replace(tmp, self.path)

    def _put_secret(self, d):
        self.secret = d
        try:
            return bool(self.store_secret(pack_secret(d) if d else None))
        except Exception as e:                                # noqa: BLE001
            _log("存不進 keystore：%s" % type(e).__name__)
            return False

    # ── 狀態 ──
    def connected(self):
        return bool(self.data["conn"] and self.secret and self.secret.get("rt"))

    def status(self):
        has_client = bool(self.secret)
        out = {"enabled": has_client, "reason": None if has_client else "先填你自己的 Google 用戶端",
               "connected": False, "need_client": not has_client, "local": True}
        if has_client:
            out["client_tail"] = self.secret["cid"].split(".")[0][-6:]
        if self.connected():
            c = self.data["conn"]
            scopes = c.get("scopes") or []
            out.update({"connected": True, "channel_id": c.get("channel_id"), "channel_title": c.get("channel_title"),
                        "google_name": c.get("google_name"), "can_upload": youtube_api.SCOPE_UPLOAD in scopes,
                        "can_playlists": youtube_api.SCOPE_MANAGE in scopes, "connected_at": c.get("connected_at")})
        return out

    # ── 連結 ──
    def connect(self, body, port):
        cid, cs = body.get("client_id"), body.get("client_secret")
        if cid is not None or cs is not None:
            cid, cs = str(cid or "").strip(), str(cs or "").strip()
            if not CLIENT_ID.match(cid):
                raise PublishError(400, "用戶端 ID 的格式不對")
            if not CLIENT_SECRET.match(cs):
                raise PublishError(400, "用戶端密鑰的格式不對")
            with self.lock:
                keep = self.secret if self.secret and self.secret["cid"] == cid else None
                d = {"cid": cid, "cs": cs}
                if keep and keep.get("rt"):
                    d["rt"] = keep["rt"]
                if len(pack_secret(dict(d, rt="x" * 200))) > SECRET_MAX:
                    raise PublishError(400, "用戶端 ID 或密鑰太長")
                if not keep:
                    self.data["conn"] = None
                    self.access = None
                self._put_secret(d)
                self._save()
        if not self.secret:
            raise PublishError(409, "先填你自己的 Google 用戶端")
        state, verifier = youtube_api.new_state(), youtube_api.new_verifier()
        with self.lock:
            now = time.time()
            self.pending = {k: v for k, v in self.pending.items() if now - v[1] <= STATE_TTL}
            while len(self.pending) >= PENDING_MAX:
                self.pending.pop(min(self.pending, key=lambda k: self.pending[k][1]))
            self.pending[state] = (verifier, now)
        url = youtube_api.authorize_url(self.secret["cid"], self.redirect_uri(port), state, verifier,
                                        bool(body.get("playlists")))
        return {"url": url, "external": True}

    @staticmethod
    def redirect_uri(port):
        return "http://127.0.0.1:%d%s" % (port, CALLBACK_PATH)

    def peek(self, state):
        """閘門用：這個 state 是不是一筆還沒用過、還沒過期的待完成授權（不消耗它）。"""
        if not isinstance(state, str) or not STATE_RE.match(state):
            return False
        with self.lock:
            got = self.pending.get(state)
            return bool(got and time.time() - got[1] <= STATE_TTL)

    def callback(self, query, port):
        """回 (HTTP 狀態, 頁面標題與說明)。state 先拿掉（只能用一次），**再**碰 code。"""
        state = (query.get("state") or [""])[0]
        with self.lock:
            got = self.pending.pop(state, None) if STATE_RE.match(state or "") else None
        if not got or time.time() - got[1] > STATE_TTL:
            return 400, PAGE_BAD
        code = (query.get("code") or [""])[0]
        if not code or not self.secret:
            return 400, PAGE_BAD
        try:
            tok = youtube_api.exchange_code(self.secret["cid"], self.secret["cs"], code, self.redirect_uri(port), got[0])
        except youtube_api.YouTubeError as e:
            _log("換授權失敗：%s" % e)
            return 400, PAGE_BAD
        if youtube_api.SCOPE_UPLOAD not in tok["scopes"]:
            youtube_api.revoke(tok["refresh_token"])
            return 400, PAGE_BAD
        with self.lock:
            old = self.data["conn"]
            if old and old.get("google_sub") and tok["google_sub"] and old["google_sub"] != tok["google_sub"]:
                # 換了另一個 Google 帳號：還沒傳完的件原本是要傳到舊頻道的，不讓它們改傳到新頻道
                self._fail_live("已改連結另一個 Google 帳號，請重新送出")
            same = bool(old and old.get("google_sub") == tok["google_sub"])
            self.data["conn"] = {"google_sub": tok["google_sub"], "google_name": tok.get("google_name") or None,
                                 "scopes": tok["scopes"], "connected_at": _iso(_now()),
                                 "channel_id": old.get("channel_id") if same else None,
                                 "channel_title": old.get("channel_title") if same else None}
            self.access = (tok["access_token"], time.time() + 3000)
            self._put_secret(dict(self.secret, rt=tok["refresh_token"]))
            self._save()
        return 200, PAGE_OK

    def disconnect(self):
        with self.lock:
            if not self.connected():
                return False
            rt = self.secret.get("rt")
            self._put_secret({"cid": self.secret["cid"], "cs": self.secret["cs"]})
            self.data["conn"] = None
            self.access = None
            self._fail_live("已解除 YouTube 連結")
            self._save()
        youtube_api.revoke(rt)
        return True

    def _fail_live(self, why):
        for u in self.data["uploads"]:
            if u["state"] in LIVE:
                u.update(state="failed", error=why, waiting=None, updated_at=_iso(_now()), finished_at=_iso(_now()))
                self.sessions.pop(u["id"], None)

    # ── access token（只在記憶體）──
    def _token(self, force=False):
        with self.lock:
            if not self.connected():
                raise PublishError(409, "還沒連結 YouTube")
            if not force and self.access and self.access[1] > time.time() + 120:
                return self.access[0]
            cid, cs, rt = self.secret["cid"], self.secret["cs"], self.secret["rt"]
        try:
            access, ttl = youtube_api.refresh(cid, cs, rt)
        except youtube_api.YouTubeError as e:
            if e.kind == "auth":                              # 在 Google 端被撤銷或過期：清掉，畫面會請他重新連結
                with self.lock:
                    if self.secret and self.secret.get("rt") == rt:
                        self._put_secret({"cid": cid, "cs": cs})
                        self.data["conn"] = None
                        self.access = None
                        self._save()
            raise
        with self.lock:
            self.access = (access, time.time() + ttl)
        return access

    def _call(self, fn, *a):
        try:
            return fn(self._token(), *a)
        except youtube_api.YouTubeError as e:
            if e.kind != "auth":
                raise
        return fn(self._token(force=True), *a)

    def _need_manage(self):
        if not self.connected():
            raise PublishError(409, "還沒連結 YouTube")
        if youtube_api.SCOPE_MANAGE not in (self.data["conn"].get("scopes") or []):
            raise PublishError(409, "播放清單需要再授權一次（按「授權播放清單」）")

    # ── 播放清單 ──
    def playlists(self):
        self._need_manage()
        return self._call(youtube_api.list_playlists)

    def create_playlist(self, body):
        title = youtube_core._text(body.get("title"), "播放清單名稱", 1, 150)
        privacy = body.get("privacy") or "private"
        if privacy not in youtube_core.PLAYLIST_PRIVACY:
            raise PublishError(400, "播放清單的隱私只能是 private／unlisted／public")
        self._need_manage()
        return self._call(youtube_api.create_playlist, title, privacy)

    # ── 上傳件 ──
    def _probe(self, kind, ref):
        try:
            return self.sources[kind].info(ref)
        except local_media.MediaMissing as e:
            raise PublishError(e.code, e.msg) from None

    def _thumbnail(self, aid):
        try:
            raw, mime = self.read_original(aid)
        except Exception:                                     # noqa: BLE001
            raise PublishError(404, "找不到這張縮圖素材的原檔") from None
        if mime not in youtube_core.THUMB_TYPES:
            raise PublishError(400, "縮圖要是 JPG 或 PNG")
        if len(raw) > youtube_core.THUMB_MAX:
            raise PublishError(400, "縮圖要在 2 MB 以內")
        return raw, mime

    def create_upload(self, body):
        n = youtube_core.normalize(body)
        if not self.connected():
            raise PublishError(409, "還沒連結 YouTube")
        if n["playlist_id"]:
            self._need_manage()
        info = self._probe(n["source_kind"], n["source_ref"])
        if n["thumbnail_asset"]:
            self._thumbnail(n["thumbnail_asset"])
        now = _iso(_now())
        u = {"id": str(uuid.uuid4()), "source": {"kind": n["source_kind"], "ref": n["source_ref"]},
             "title": n["title"], "description": n["description"], "tags": n["tags"], "privacy": n["privacy"],
             "publish_at": _iso(n["publish_at"]), "synthetic": n["synthetic"], "made_for_kids": n["made_for_kids"],
             "playlist_id": n["playlist_id"], "thumbnail_asset": n["thumbnail_asset"], "state": "queued",
             "size_bytes": info["size"], "mime": info["mime"], "bytes_sent": 0, "attempts": 0,
             "next_attempt_at": now, "waiting": None, "video_id": None, "error": None, "warnings": [],
             "created_at": now, "updated_at": now, "finished_at": None, "trigger": "manual",
             "project_id": None, "episode": None}
        with self.lock:
            self.data["uploads"].insert(0, u)
            del self.data["uploads"][200:]
            self._save()
        self.start()
        self.wake.set()
        return self.public(u)

    @staticmethod
    def public(u):
        out = {k: v for k, v in u.items() if k != "mime"}
        out["url"] = ("https://youtu.be/" + u["video_id"]) if u.get("video_id") else None
        return out

    def _find(self, upload_id):
        for u in self.data["uploads"]:
            if u["id"] == upload_id:
                return u
        raise PublishError(404, "找不到這一件")

    def list_uploads(self):
        with self.lock:
            return [self.public(u) for u in self.data["uploads"][:50]]

    def get_upload(self, upload_id):
        with self.lock:
            return self.public(self._find(str(upload_id or "")))

    def cancel_upload(self, upload_id):
        with self.lock:
            u = self._find(str(upload_id or ""))
            if u["state"] not in LIVE:
                raise PublishError(409, "這一件已經結束，不能取消")
            now = _iso(_now())
            u.update(state="cancelled", waiting=None, updated_at=now, finished_at=now)
            self.sessions.pop(u["id"], None)
            self._save()
            return self.public(u)

    def retry_upload(self, upload_id):
        with self.lock:
            u = self._find(str(upload_id or ""))
            if not self.connected():
                raise PublishError(409, "還沒連結 YouTube")
            if u["state"] != "failed":
                raise PublishError(409, "只有失敗的件可以重試")
            now = _iso(_now())
            u.update(state="queued", attempts=0, error=None, waiting=None, next_attempt_at=now, finished_at=None,
                     updated_at=now, bytes_sent=0)
            self._save()
        self.start()
        self.wake.set()
        return self.get_upload(upload_id)

    # ── 背景上傳 ──
    def start(self):
        with self.lock:
            if self.started:
                return
            self.started = True
        threading.Thread(target=self._loop, name="youtube-local", daemon=True).start()

    def _loop(self):
        while True:
            did = False
            try:
                did = self.run_once()
            except Exception as e:                            # noqa: BLE001
                _log("背景上傳例外：%s" % type(e).__name__)
            if not did:
                self.wake.wait(POLL)
                self.wake.clear()

    def run_once(self):
        """做一件到期的上傳。回 True＝有做事。"""
        now = _iso(_now())
        with self.lock:
            if not self.connected():
                return False
            due = [u for u in self.data["uploads"] if u["state"] in LIVE and (u.get("next_attempt_at") or "") <= now]
            if not due:
                return False
            u = due[-1]                                       # 最早排進來的
            u.update(state="uploading", waiting=None, updated_at=now)
            self._save()
            job = dict(u)
        try:
            self._upload(job)
        except _Gone:
            pass
        except youtube_api.YouTubeError as e:
            self._failed_attempt(job, e)
        except PublishError as e:
            self._finish(job["id"], "failed", error=e.msg)
        except OSError as e:
            self._finish(job["id"], "failed", error="讀不到成品檔：%s" % type(e).__name__)
        return True

    def _progress(self, upload_id, sent):
        with self.lock:
            u = self._find(upload_id)
            if u["state"] != "uploading":
                raise _Gone()
            u.update(bytes_sent=sent, updated_at=_iso(_now()))
            self._save()

    def _meta(self, job):
        pub = job.get("publish_at")
        if pub:
            pub = datetime.datetime.fromisoformat(pub).astimezone(datetime.timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.000Z")
        return {"title": job["title"], "description": job["description"], "tags": list(job["tags"] or []),
                "privacy": job["privacy"], "publish_at": pub, "synthetic": job["synthetic"],
                "made_for_kids": job["made_for_kids"]}

    def _upload(self, job):
        kind, ref = job["source"]["kind"], job["source"]["ref"]
        src = self.sources[kind]
        size = self._probe(kind, ref)["size"]
        session = self.sessions.get(job["id"])
        offset = 0
        if session:
            try:
                k, val = self._call(youtube_api.query_offset, session, size)
            except youtube_api.YouTubeError as e:
                if e.kind != "session":
                    raise
                session = None
            else:
                if k == "done":
                    return self._done(job, val)
                offset = val
        if not session:
            session = self._call(youtube_api.start_session, self._meta(job), size, job.get("mime") or "video/mp4")
            self.sessions[job["id"]] = session
            offset = 0
            self._progress(job["id"], 0)
        while offset < size:
            end = min(offset + youtube_api.CHUNK, size) - 1
            data = src.read(ref, offset, end)
            if len(data) != end - offset + 1:
                raise youtube_api.YouTubeError("retry", 0, "shortRead")
            try:
                k, val = self._call(youtube_api.put_chunk, session, data, offset, size)
            except youtube_api.YouTubeError as e:
                if e.kind == "session":
                    self.sessions.pop(job["id"], None)
                raise
            if k == "done":
                return self._done(job, val)
            offset = val
            self._progress(job["id"], offset)
        k, val = self._call(youtube_api.query_offset, session, size)
        if k == "done":
            return self._done(job, val)
        raise youtube_api.YouTubeError("retry", 308, "incomplete")

    def _done(self, job, video):
        vid = str(video.get("id") or "")[:32]
        snip = video.get("snippet") or {}
        warnings = []
        if job.get("thumbnail_asset"):
            try:
                raw, mime = self._thumbnail(job["thumbnail_asset"])
                self._call(youtube_api.set_thumbnail, vid, raw, mime)
            except (PublishError, youtube_api.YouTubeError) as e:
                warnings.append("縮圖沒有設成功：%s（自訂縮圖需要頻道完成電話驗證）"
                                % (e.msg if isinstance(e, PublishError) else str(e)))
        if job.get("playlist_id"):
            try:
                self._call(youtube_api.add_to_playlist, job["playlist_id"], vid)
            except youtube_api.YouTubeError as e:
                warnings.append("沒有加進播放清單：%s" % e)
        with self.lock:
            self.sessions.pop(job["id"], None)
            if snip.get("channelId") and self.data["conn"]:
                self.data["conn"].update(channel_id=str(snip["channelId"])[:64],
                                         channel_title=str(snip.get("channelTitle") or "")[:200] or None)
        self._finish(job["id"], "done", video_id=vid, warnings=[w[:300] for w in warnings])

    def _finish(self, upload_id, state, error=None, video_id=None, warnings=None):
        with self.lock:
            try:
                u = self._find(upload_id)
            except PublishError:
                return
            if u["state"] != "uploading":
                return
            now = _iso(_now())
            u.update(state=state, error=youtube_api.redact(error)[:300] if error else None, waiting=None,
                     updated_at=now, finished_at=now)
            if state == "done":
                u.update(video_id=video_id, bytes_sent=u["size_bytes"], warnings=warnings or [])
            self.sessions.pop(upload_id, None)
            self._save()

    def _failed_attempt(self, job, e):
        if e.kind == "quota":
            # 不是失敗：排到太平洋時間午夜之後（以 UTC−8 算，夏令時間會晚一小時，仍在重置之後）。attempts 不加
            now = _now()
            nxt = (now - datetime.timedelta(hours=8)).replace(hour=0, minute=5, second=0, microsecond=0) \
                + datetime.timedelta(days=1, hours=8)
            return self._requeue(job["id"], "quota", nxt, None, None)
        if e.kind in ("auth", "fatal"):
            human = "YouTube 授權失效，請重新連結後按重試" if e.kind == "auth" else "YouTube 拒絕了這一件"
            return self._finish(job["id"], "failed", error="%s（%s）" % (human, e))
        attempts = int(job.get("attempts") or 0) + 1
        if attempts >= MAX_ATTEMPTS:
            return self._finish(job["id"], "failed", error="重試 %d 次仍失敗（%s）" % (attempts, e))
        delay = BACKOFF[min(attempts - 1, len(BACKOFF) - 1)]
        self._requeue(job["id"], "retry", _now() + datetime.timedelta(seconds=delay), attempts, str(e)[:300])

    def _requeue(self, upload_id, waiting, when, attempts, error):
        with self.lock:
            try:
                u = self._find(upload_id)
            except PublishError:
                return
            if u["state"] != "uploading":
                return
            u.update(state="queued", waiting=waiting, next_attempt_at=_iso(when), updated_at=_iso(_now()))
            if attempts is not None:
                u.update(attempts=attempts, error=error)
            self._save()

    # ── HTTP 分派（studio_local 呼叫）──
    def handle_get(self, path, query):
        try:
            if path == "/api/youtube/status":
                return 200, self.status()
            if path == "/api/youtube/playlists":
                return 200, {"playlists": self.playlists()}
            if path == "/api/youtube/uploads":
                one = (query.get("id") or [""])[0]
                return 200, (self.get_upload(one) if one else {"uploads": self.list_uploads()})
        except (PublishError, youtube_api.YouTubeError) as e:
            return youtube_core._err(e)
        return 404, {"error": "沒有這個端點"}

    def handle_post(self, path, body, port):
        b = body if isinstance(body, dict) else {}
        try:
            if path == "/api/youtube/connect":
                return 200, self.connect(b, port)
            if path == "/api/youtube/disconnect":
                return 200, {"ok": self.disconnect()}
            if path == "/api/youtube/playlists":
                return 200, self.create_playlist(b)
            if path == "/api/youtube/uploads":
                return 200, self.create_upload(b)
            if path == "/api/youtube/uploads/cancel":
                return 200, self.cancel_upload(b.get("id"))
            if path == "/api/youtube/uploads/retry":
                return 200, self.retry_upload(b.get("id"))
        except (PublishError, youtube_api.YouTubeError) as e:
            return youtube_core._err(e)
        return 404, {"error": "沒有這個端點"}


class _Gone(Exception):
    """這一件在傳的途中被取消或解除連結了（不是錯誤，停手就好）。"""


def page(title_note):
    return PAGE % (html.escape(title_note[0]), html.escape(title_note[1]))
