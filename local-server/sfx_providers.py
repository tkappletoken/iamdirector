"""串接外部音效庫（使用者用自己的金鑰）：網頁與桌面共用的來源註冊表，只用標準庫。

* 每一家一個類別，放進 PROVIDERS：search(query, key) → 結果清單；fetch(pid, key) → (bytes, 授權資訊)。
  之後加別家＝加一個類別，畫面與兩邊的伺服器照註冊表列出來，不必改。
* 金鑰存在哪裡由各自的那一層決定（桌面：殼的本機 keystore；網頁：user_api_keys），這裡只拿來用，
  不寫檔、不進 log、錯誤訊息裡也不帶。
* 只收允許散布的授權（CC0、CC BY）；每一支都帶授權、作者、來源網址，存進「我的音效」時一起留著。
* 下載網址不信任呼叫端給的：fetch 只收結果 id，回頭問那一家拿網址，而且網址的主機要在那一家的白名單裡。
* 位址可以換成測試用的假上游（STUDIO_FREESOUND_BASE），只收 https 或 http://127.0.0.1。
"""
import json
import os
import re
import urllib.error
import urllib.parse
import urllib.request

TIMEOUT = 20
MAX_DOWNLOAD = 30 * 1024 * 1024
MAX_QUERY = 80


class ProviderError(Exception):
    def __init__(self, code, msg):
        super().__init__(msg)
        self.code = code
        self.msg = msg


def _safe_base(url, default):
    u = urllib.parse.urlsplit(url or default)
    if u.scheme == "https" or (u.scheme == "http" and u.hostname == "127.0.0.1"):
        return (url or default).rstrip("/")
    return default


def _license(url):
    """授權網址 → (代號, 正規網址)；不允許散布的（NC、Sampling+ 等）回 None。"""
    u = str(url or "").lower()
    if "publicdomain/zero" in u:
        return "CC0-1.0", "https://creativecommons.org/publicdomain/zero/1.0/"
    m = re.search(r"creativecommons\.org/licenses/by/(\d\.\d)", u)
    if m:
        return "CC-BY-" + m.group(1), "https://creativecommons.org/licenses/by/%s/" % m.group(1)
    return None


class Freesound:
    id = "freesound"
    label = "Freesound"
    site = "https://freesound.org"
    key_hint = "到 freesound.org 的 API 設定申請一把 API key"
    DEFAULT = "https://freesound.org"
    MEDIA_HOSTS = ("freesound.org", "cdn.freesound.org")
    FIELDS = "id,name,tags,duration,license,username,url,previews"
    FILTER = 'license:("Creative Commons 0" OR "Attribution")'

    def base(self):
        return _safe_base(os.environ.get("STUDIO_FREESOUND_BASE", "").strip(), self.DEFAULT)

    def _get(self, path, key, params=None):
        if not isinstance(key, str) or not key.strip():
            raise ProviderError(400, "還沒有設定 %s 的金鑰" % self.label)
        url = self.base() + path + ("?" + urllib.parse.urlencode(params) if params else "")
        req = urllib.request.Request(url, headers={"Authorization": "Token " + key.strip(), "Accept": "application/json"})
        try:
            with urllib.request.urlopen(req, timeout=TIMEOUT) as r:
                return json.loads(r.read(2 * 1024 * 1024).decode("utf-8"))
        except urllib.error.HTTPError as e:
            if e.code in (401, 403):
                raise ProviderError(400, "%s 不認得這把金鑰" % self.label)
            if e.code == 404:
                raise ProviderError(404, "%s 找不到這個音效" % self.label)
            if e.code == 429:
                raise ProviderError(429, "%s 暫時限制查詢次數，請稍後再試" % self.label)
            raise ProviderError(502, "%s 暫時連不上（%d）" % (self.label, e.code))
        except (urllib.error.URLError, OSError, ValueError):
            raise ProviderError(502, "%s 暫時連不上" % self.label)

    def _row(self, s):
        lic = _license(s.get("license"))
        if not lic or not isinstance(s.get("id"), int):
            return None
        return {"pid": str(s["id"]), "name": str(s.get("name") or "")[:80],
                "tags": [str(t)[:20] for t in (s.get("tags") or [])][:12],
                "seconds": round(float(s.get("duration") or 0), 2) or None,
                "license": lic[0], "license_url": lic[1], "author": str(s.get("username") or "")[:60],
                "source_url": str(s.get("url") or "")[:300], "provider": self.id}

    def search(self, query, key):
        q = str(query or "").strip()[:MAX_QUERY]
        if not q:
            raise ProviderError(400, "請輸入要搜尋的字")
        d = self._get("/apiv2/search/text/", key, {"query": q, "fields": self.FIELDS, "filter": self.FILTER,
                                                    "page_size": 20})
        return [r for r in (self._row(s) for s in (d.get("results") or []) if isinstance(s, dict)) if r]

    def _media_ok(self, url):
        u = urllib.parse.urlsplit(url or "")
        b = urllib.parse.urlsplit(self.base())
        if b.scheme == "http":                               # 測試用的假上游：只准同一台
            return u.scheme == "http" and u.hostname == "127.0.0.1" and u.port == b.port
        return u.scheme == "https" and (u.hostname or "") in self.MEDIA_HOSTS

    def fetch(self, pid, key):
        """下載一支（試聽版 hq mp3）→ (bytes, 授權資訊)。pid 不合法、授權不允許、網址不在白名單一律拒絕。"""
        if not isinstance(pid, str) or not re.match(r"^\d{1,12}$", pid):
            raise ProviderError(400, "音效 id 不對")
        s = self._get("/apiv2/sounds/%s/" % pid, key, {"fields": self.FIELDS})
        row = self._row(s) if isinstance(s, dict) else None
        if not row:
            raise ProviderError(400, "這個音效的授權不允許散布")
        url = ((s.get("previews") or {}).get("preview-hq-mp3") or "")
        if not self._media_ok(url):
            raise ProviderError(502, "%s 給的下載網址不對" % self.label)
        try:
            with urllib.request.urlopen(urllib.request.Request(url), timeout=TIMEOUT) as r:
                raw = r.read(MAX_DOWNLOAD + 1)
        except (urllib.error.URLError, OSError):
            raise ProviderError(502, "%s 暫時連不上" % self.label)
        if len(raw) > MAX_DOWNLOAD:
            raise ProviderError(400, "檔案太大")
        return raw, row


PROVIDERS = {p.id: p for p in (Freesound(),)}


def listing(has_key):
    """畫面用：每一家的名稱、網站、申請金鑰的提示，以及有沒有存金鑰（has_key(id) → 末四碼或空字串）。"""
    return [{"id": p.id, "label": p.label, "site": p.site, "key_hint": p.key_hint, "last4": has_key(p.id) or ""}
            for p in PROVIDERS.values()]


def get(pid):
    p = PROVIDERS.get(pid)
    if p is None:
        raise ProviderError(404, "沒有這個音效來源")
    return p
