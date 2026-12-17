"""studio `/api/*` 的錯誤解析與翻譯。

**錯誤外殼不是固定形狀**，這一點是實際讀 `studio_admin.py` 量到的，不是照文件抄：

    {"error": "沒有登入身分"}                 ← guard 失敗，值是純字串
    {"error": {...上游的 JSON...}}             ← ConsoleError 透傳，值是 dict
    {"error": ..., "notes": ["..."]}           ← /api/estimate 的 503，notes 跟 error 平行
    <h1>404</h1>...                            ← GET/POST 打到白名單外：**是 HTML 不是 JSON**

最後那一種特別容易咬人：`do_GET`/`do_POST` 的 404 回 HTML，
而 `do_DELETE` 的 404 回 JSON。對 HTML 做 `.json()` 會炸在
「Expecting value: line 1 column 1」這種看不出原因的地方。

**不在這裡加重試**：哪些請求可以重試是呼叫端的決定，
因為那取決於「這個請求會不會花錢」，而這一層看不到那件事。
"""

from .redact import redact

# studio 自己那一層的 guard 訊息（`studio_admin.py` 的 `_api_guard`）。
# 這些是**純字串**，不是錯誤碼——所以用狀態碼配訊息來認，不要期待有 code 欄位。
_GUARD_HINTS = {
    401: ("沒有登入身分。三種可能，而 studio 對它們回同一個訊息、分不出來："
          "(1) cookie 沒帶；(2) session 過期——用本站帳號重新登入工作台並更新；"
          "(3) 手上是舊的那顆——studio 已經跟 AppleToken 切割，主站的 "
          "appletoken_session 不再有效，要用本站的 studio_session。"
          "用 at doctor 看它讀到的是哪一個。"),
    403: ("這個帳號不在創作者名單裡。studio 的門由創作者資格控管，"
          "在工作台送出申請，等平台管理後台核准（studio_access_requests）。"),
    503: "studio 那一側的服務或設定有問題（可能是會員資料庫沒設定，也可能是上游暫時不可用）。",
}


_COMING_SOON_HINT = ("導演台目前只開給內部帳號（coming_soon），開放時間另行公告。"
                     "我的作品、下載與上架照常可以用；這一步不必重試。")


class AppleTokenError(Exception):
    """這個工具會丟的所有錯誤的基底。訊息一律經過遮罩。"""

    def __init__(self, message):
        super().__init__(redact(str(message)))


class ConfigError(AppleTokenError):
    """登入身分、設定檔、參數這類在送出請求之前就能發現的問題。"""


class ValidationError(AppleTokenError):
    """在本機就擋下來的參數問題——**沒有送出任何請求**。

    studio 對 id／limit／key 這些都有正則檢查，不合的一律 400。
    在本機先擋掉是為了讓錯誤訊息說得出「哪個參數、要長什麼樣」，
    而不是拿一個上游的 400 回來讓人猜。
    """


class ApiError(AppleTokenError):
    """studio 回了非 2xx。"""

    def __init__(self, status, detail, payload=None, notes=None):
        self.status = status
        self.detail = detail            # 字串或 dict，兩種都可能
        self.payload = payload or {}
        self.notes = list(notes or [])
        # 本機伺服器的開關設定檔讀不到（權限／ACL）時，錯誤回應帶 unreadable（原因）。接在訊息後面，
        # Agent 才知道「主迴圈沒有開」其實是設定檔讀不到，不是沒設定（0.2.37 Windows VM）
        why = self.payload.get("unreadable") if isinstance(self.payload, dict) else None
        if isinstance(why, str) and why.strip():
            self.notes.append("設定檔讀不到：%s" % why.strip()[:200])
        # studio 判定「上游明確沒收件、可以等一下再送」時給的 retry 欄位
        # （studio_admin.retry_info，2026-11-05）。只認 retryable 是 True 的。
        r = self.payload.get("retry") if isinstance(self.payload, dict) else None
        self.retry = r if isinstance(r, dict) and r.get("retryable") is True else None
        parts = ["HTTP %s" % status]
        if detail:
            parts.append(self._flatten(detail))
        # 本機模式（桌面版的本機伺服器）回的 403／503 帶 local:true：那裡沒有創作者名單、也沒有會員資料庫，
        # 訊息本身就說了原因與該怎麼做（0.2.37：匯出的 503 後面曾接上「會員資料庫沒設定」）
        local = isinstance(self.payload, dict) and self.payload.get("local") is True
        hint = None if local and status in (403, 503) else _GUARD_HINTS.get(status)
        # 導演台只開給內部帳號（studio.access=internal，2026-11-21）：403 帶 code coming_soon，
        # 不是「不在創作者名單」——那句會叫人去申請，而現在沒有人會審
        if status == 403 and isinstance(self.payload, dict) and self.payload.get("code") == "coming_soon":
            hint = _COMING_SOON_HINT
        if hint:
            parts.append("→ %s" % hint)
        for n in self.notes:
            parts.append("（%s）" % n)
        super().__init__("：".join(parts[:2]) + ("  " + "  ".join(parts[2:])
                                                 if len(parts) > 2 else ""))

    @staticmethod
    def _flatten(detail):
        """把 error 的值攤成一行。dict 的話優先挑上游常用的訊息欄位。"""
        if isinstance(detail, str):
            return detail.strip()[:400]
        if isinstance(detail, dict):
            # 兩種巢狀深度都會出現：ConsoleError 透傳上游 JSON 時，
            # detail 可能已經是 {code, message}，也可能還包著一層 {"error": {...}}。
            inner = detail.get("error") if isinstance(
                detail.get("error"), dict) else detail
            code, msg = inner.get("code"), inner.get("message")
            if code and msg:
                return "%s（%s）" % (msg, code)
            if msg or code:
                return str(msg or code)
            for k in ("detail", "reason"):
                if isinstance(inner.get(k), str):
                    return inner[k]
            return str(detail)[:400]
        return str(detail)[:400]

    @classmethod
    def from_response(cls, status, body):
        """body 是已解析的 dict，或解不開時的原始字串（可能是 HTML）。"""
        if isinstance(body, dict):
            return cls(status, body.get("error", body), body,
                       body.get("notes"))
        text = (body or "").strip() if isinstance(body, str) else ""
        if text[:1] == "<" or "<h1>" in text[:200]:
            # do_GET / do_POST 的 404 回 HTML。講清楚，不要把 HTML 吐給使用者看。
            return cls(status,
                       "studio 回了一頁 HTML 而不是 JSON——"
                       "這通常代表這條路徑不在它的白名單裡（studio 的 GET/POST 404 是 HTML）。")
        return cls(status, text[:400] or None)


class TransportError(AppleTokenError):
    """連不上、逾時、TLS 之類——**沒有拿到 studio 的回應**。

    這個區分是計費安全的關鍵：拿到回應才知道對方收沒收，
    這一種代表「不知道」，所以花錢的請求絕不能因為它而重送。
    """
