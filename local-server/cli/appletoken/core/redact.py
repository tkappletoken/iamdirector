"""祕密遮罩。

遮罩做在**序列化這一層**，不是在每個 print 呼叫點——呼叫點會愈長愈多，
而漏掉的那一個不會有人發現。任何要離開這個行程的字串（stdout、stderr、
例外訊息、稽核紀錄）都先過這裡。

**用「已知的值」比對，不用正則猜形狀。** 我們要遮的是主站的 SSO session
cookie，那是一串不透明的 Laravel 加密字串，沒有 `at_live_` 那種可辨識前綴，
猜形狀一定會漏。而這個值我們手上就有明文——精確比對比猜可靠得多。

代價是這裡有一份行程層級的登錄表。那是刻意的：遮罩要能在任何地方生效
（含最外層那個「未預期的例外」處理），把它做成要傳進去的參數，
就等於保證有一天某條路徑忘了傳。
"""

import hashlib
import urllib.parse

MASK = "***"

_secrets = []


def register_secret(value):
    """把一個要遮掉的值登記進來。同時登記它的 URL 編碼形式。

    cookie 值送進 Cookie 標頭時可能被編碼過，兩種形態都要遮——
    只遮原形的話，除錯輸出裡那個 `%3D` 結尾的版本會原樣露出來。
    """
    if not isinstance(value, str) or len(value) < 8:
        return
    for form in (value, urllib.parse.quote(value, safe=""),
                 urllib.parse.quote_plus(value)):
        if form not in _secrets:
            _secrets.append(form)


def clear_secrets():
    """測試用。正式流程不會需要它。"""
    _secrets.clear()


def redact(text):
    """把字串裡所有已登記的祕密換成 ***。非字串原樣回傳。"""
    if not isinstance(text, str):
        return text
    for v in _secrets:
        if v in text:
            text = text.replace(v, MASK)
    return text


def redact_obj(obj):
    """遞迴遮罩 dict/list/字串。用在稽核紀錄與除錯 dump。"""
    if isinstance(obj, str):
        return redact(obj)
    if isinstance(obj, dict):
        return {k: redact_obj(v) for k, v in obj.items()}
    if isinstance(obj, (list, tuple)):
        return [redact_obj(v) for v in obj]
    return obj


def fingerprint(value, n=8):
    """sha256 的前 n 碼，拿來在紀錄裡分辨「那次用的是哪一顆」。

    **不是取值本身的前 n 碼**——那是值的一部分，寫進紀錄就是外洩一小段。
    """
    if not isinstance(value, str) or not value:
        return None
    return hashlib.sha256(value.encode("utf-8")).hexdigest()[:n]


def leak_probe(value, n=12):
    """給 --check-leaks 當搜尋字串用：值的前 n 碼。

    這一個**確實**是值的一部分，而且必須是——要在檔案裡找到這個值，
    搜尋字串就得是它的一段。所以呼叫端有兩個責任：不要把它印出來、
    不要把它寫進任何檔案。命中結果只回報路徑與次數。
    """
    if not isinstance(value, str) or len(value) < n:
        return None
    return value[:n]
