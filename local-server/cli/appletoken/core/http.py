"""打 https://iamdirector.app（舊網址 studio.appletoken.app） 的 /api/* 的 HTTP 層。只用 stdlib。

三個不是預設值、但這裡刻意選成這樣的行為：

1. **自訂 User-Agent。** Cloudflare 會擋掉 python-urllib 的預設 UA（403，
   error code 1010）。症狀是「連 401 都收不到」，而不是一個看得懂的錯誤。

2. **預設不跟隨轉址；要跟隨時，跨 host 就把 Cookie 拿掉。**
   `/api/download` 是回原始位元組不是 302（`studio_admin.py` 的註解明講
   「不落地：studio 沒有 volume」，直接回 video/mp4），所以這條路上不會遇到轉址。
   但哪天改成簽名網址，改的是伺服器端、我們不會收到通知——
   而預設跟隨的話，**整顆登入 cookie** 就跟著送去別人的 host 了。

3. **會花錢的請求不盲目重試。** timeout / 5xx / 連線中斷都無法分辨
   平台收到了沒有，重試就是可能扣兩次。呼叫端用 spending=True 標記，
   這一層據此關掉那一類重試。

   **唯一的例外是 studio 明說可以重送的拒絕**（回應帶 `retry.retryable: true`，
   2026-11-05 起）：那是 AppleToken 文件寫明「不扣額度、不建立任務」的 429／503
   （限流、上游同時進行件數滿、熔斷）。照 `retry.after` 等，沒有就指數退避，
   最多 UPSTREAM_RETRY_MAX 次；要等超過 UPSTREAM_WAIT_MAX 秒（上游整家掛掉、維護）
   就不等了，直接把錯誤交給呼叫端——那時該做的是換模型或晚點再來，不是卡在這裡。
   AppleToken 沒有 Idempotency-Key，所以這張表就是唯一的依據。
"""

import json
import time
import urllib.error
import urllib.parse
import urllib.request

from .errors import ApiError, TransportError

USER_AGENT = "appletoken-cli/0.1 (+python-urllib)"

DEFAULT_TIMEOUT = 60
# 唯讀請求的重試節奏。429 另外處理——文件明說沒有 retry_after 標頭。
RETRY_STATUSES = (500, 502, 503, 504)
RETRY_BACKOFF = (1.0, 3.0, 8.0)
RATE_LIMIT_BACKOFF = 60.0
# studio 回 retry.retryable 時（上游沒收件）的重試：次數、沒給秒數時的退避、願意等的上限。
UPSTREAM_RETRY_MAX = 3
UPSTREAM_BACKOFF = (5.0, 15.0, 45.0)
UPSTREAM_WAIT_MAX = 180.0


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    """不跟隨轉址：redirect_request 回 None 會讓 urllib 直接拋 HTTPError。"""

    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


class _StripAuthOnCrossHost(urllib.request.HTTPRedirectHandler):
    """跟隨轉址，但換了 host 就把身分標頭拿掉。

    這裡要拿掉的是 Cookie——而 cookie 比 Authorization 更容易被忽略，
    因為瀏覽器對它有 domain 規則、程式碼沒有。urllib 會原樣帶過去。
    """

    def redirect_request(self, req, fp, code, msg, headers, newurl):
        new = super().redirect_request(req, fp, code, msg, headers, newurl)
        if new is None:
            return None
        if urllib.parse.urlsplit(newurl).netloc != urllib.parse.urlsplit(req.full_url).netloc:
            for h in list(new.headers):
                if h.lower() in ("authorization", "cookie"):
                    del new.headers[h]
        return new


class Client:
    def __init__(self, session, timeout=DEFAULT_TIMEOUT, sleep=time.sleep):
        self.session = session
        self.timeout = timeout
        self._sleep = sleep          # 測試用：把等待換掉，不要真的睡
        self.last_status = None

    # ---------- 對外 ----------

    def get(self, path, params=None, raw=False, **kw):
        return self.request("GET", path, params=params, raw=raw, **kw)

    def post(self, path, payload=None, spending=False, **kw):
        return self.request("POST", path, payload=payload, spending=spending, **kw)

    def delete(self, path, **kw):
        return self.request("DELETE", path, **kw)

    def request(self, method, path, payload=None, params=None, raw=False,
                spending=False, follow_redirects=False, timeout=None,
                retry=True):
        """回 dict（raw=False）或 bytes（raw=True）。非 2xx 一律拋 ApiError。

        spending=True 代表這一次可能扣錢——關掉所有重試。
        retry=False 給**自己就是重試迴圈**的呼叫端用（輪詢）：
        兩層各自退避的話，一次 429 會變成 HTTP 層 3×60s 再加上輪詢自己的退避，
        而且外層完全看不到 429 發生過。
        """
        url = self.session.base_url + path
        if params:
            clean = {k: v for k, v in params.items() if v is not None}
            if clean:
                url += "?" + urllib.parse.urlencode(clean)

        # 「可不可以重試」只在這一行決定，別處一律看 retryable。
        # 原本這裡與底下的 except 各判一次 spending，結果是把守衛拿掉一處
        # 另一處還在擋——紅線測試因此照樣綠，而那種綠什麼都證明不了。
        retryable = retry and not spending
        attempts = len(RETRY_BACKOFF) + 1 if retryable else 1
        last = None
        upstream_tries = 0
        i = 0
        while i < attempts:
            try:
                return self._once(method, url, payload, raw, follow_redirects,
                                  timeout or self.timeout)
            except ApiError as e:
                last = e
                wait = self._upstream_wait(e, upstream_tries) if retry else None
                if wait is not None:
                    # 上游明確沒收件：花錢的請求也可以重送（見檔頭第 3 點）。不佔一般重試的次數。
                    upstream_tries += 1
                    self._sleep(wait)
                    continue
                if not retryable or i == attempts - 1:
                    raise
                if e.status == 429:
                    self._sleep(RATE_LIMIT_BACKOFF)
                    i += 1
                    continue
                if e.status in RETRY_STATUSES:
                    self._sleep(RETRY_BACKOFF[i])
                    i += 1
                    continue
                raise
            except TransportError as e:
                last = e
                # 送不出去或沒收到回應——**這一種最不能重試**：
                # 不知道平台收到了沒有，重送就是可能扣兩次。
                if not retryable or i == attempts - 1:
                    raise
                self._sleep(RETRY_BACKOFF[i])
                i += 1
        raise last

    @staticmethod
    def _upstream_wait(e, tries):
        """studio 說可以重送時要等幾秒；不重送回 None。"""
        info = getattr(e, "retry", None)
        if not info or tries >= UPSTREAM_RETRY_MAX:
            return None
        after = info.get("after")
        wait = float(after) if isinstance(after, (int, float)) and after > 0 \
            else UPSTREAM_BACKOFF[min(tries, len(UPSTREAM_BACKOFF) - 1)]
        return wait if wait <= UPSTREAM_WAIT_MAX else None

    # ---------- 內部 ----------

    def _once(self, method, url, payload, raw, follow_redirects, timeout):
        data = json.dumps(payload).encode("utf-8") if payload is not None else None
        req = urllib.request.Request(url, data=data, method=method)
        # 認證：Agent 權杖（Authorization: Bearer iad_…，2026-11-03 起的預設）
        # 或舊的本站 session cookie。兩種都由 Session 決定，這裡只照著帶。
        for k, v in self.session.auth_headers().items():
            req.add_header(k, v)
        req.add_header("User-Agent", USER_AGENT)
        req.add_header("Accept", "application/json")
        if data is not None:
            req.add_header("Content-Type", "application/json")

        handler = _StripAuthOnCrossHost() if follow_redirects else _NoRedirect()
        opener = urllib.request.build_opener(handler)
        try:
            with opener.open(req, timeout=timeout) as r:
                self.last_status = r.status
                body = r.read()
                return body if raw else self._decode(body)
        except urllib.error.HTTPError as e:
            self.last_status = e.code
            with e:
                body = e.read()
            if e.code in (301, 302, 303, 307, 308) and not follow_redirects:
                raise ApiError(
                    e.code, "unexpected_redirect",
                    "平台回了轉址（Location: %s）。這條路徑原本預期是直接回內容，"
                    "形狀變了就該有人知道，所以這裡不自動跟隨。"
                    % (e.headers.get("Location") or "?"))
            raise ApiError.from_response(e.code, self._decode(body, soft=True))
        except urllib.error.URLError as e:
            raise TransportError("連不上 %s：%s" % (url, e.reason))
        except TimeoutError:
            raise TransportError("等 %s 逾時（%ss）" % (url, timeout))

    @staticmethod
    def _decode(body, soft=False):
        if not body:
            return {}
        try:
            return json.loads(body)
        except (ValueError, UnicodeDecodeError):
            if soft:
                return body.decode("utf-8", "replace")
            raise TransportError(
                "回應不是 JSON（前 120 bytes：%r）。取二進位內容要用 raw=True。"
                % body[:120])
