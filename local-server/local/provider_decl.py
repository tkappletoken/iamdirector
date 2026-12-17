"""宣告式供應商模組的直譯器（plan api_fe38d0 P1；STUDIO_PROVIDER_MODULES 預設關，P4 之前沒有任何地方接上它）。

模組是一份 JSON（格式見 provider_module.schema.json），**不含程式碼、不含金鑰**：
    load(doc, allow_local=False, known_keys=())   靜態檢查：schema → 網域白名單 → 金鑰掃描；不過就丟 ModuleError
    DeclProvider(mod, transport, resolver)       verify／list_models／submit／poll／fetch／run
直譯器只會對白名單網域發 https 請求，做欄位對應；每一次連線（含回應裡給的輪詢網址、下載網址、轉址）都重新檢查。

欄位對應的小語言（不支援運算式）：
    "$.a.b[0]"  從資料取值；"$.*" 取第一個對得到的子項；結尾 "?" 表示可以沒有（沒有就整個欄位拿掉）
    "$model.x"  從模型那一列取值（params 裡的範本、upstream 名稱）
    "{name}"    換成之前 capture 下來的變數（id、status_url…）；path 裡會逸出，不准出現 . 或 .. 這種段
金鑰只用 auth 宣告的方式帶（header 的 format 裡唯一的 {key}，或 query 參數），**下載成品時不帶金鑰**。

只用標準庫（桌面版附的 Python 沒有第三方套件）。
"""
import functools
import http.client
import ipaddress
import json
import os
import re
import socket
import ssl
import time
import urllib.error
import urllib.parse
import urllib.request

from upstream import ConsoleError

SCHEMA_ID = "iamdirector.provider/1"
SCHEMA_PATH = os.path.join(os.path.dirname(os.path.abspath(__file__)), "provider_module.schema.json")
STATUSES = ("queued", "processing", "completed", "failed")
TERMINAL = ("completed", "failed")
MAX_BODY = 512 * 1024 * 1024                       # 單件成品上限（記憶體裡）
USER_AGENT = "iamdirector-local/1.0"


class ModuleError(ValueError):
    def __init__(self, errors):
        super().__init__("; ".join(errors))
        self.errors = list(errors)


# ───────────────────────── JSON Schema（只做 schema 檔用到的那幾個關鍵字） ─────────────────────────

_TYPES = {"object": dict, "array": list, "string": str, "boolean": bool}


def _type_ok(v, t):
    if t == "integer":
        return isinstance(v, int) and not isinstance(v, bool)
    if t == "number":
        return isinstance(v, (int, float)) and not isinstance(v, bool)
    return isinstance(v, _TYPES[t])


def schema_errors(doc, schema, root=None, at="$"):
    root = schema if root is None else root
    out = []
    if "$ref" in schema:
        node = root
        for part in schema["$ref"].lstrip("#/").split("/"):
            node = node[part]
        out += schema_errors(doc, node, root, at)
    for sub in schema.get("allOf", ()):
        out += schema_errors(doc, sub, root, at)
    if "const" in schema and doc != schema["const"]:
        out.append("%s 必須是 %r" % (at, schema["const"]))
    if "enum" in schema and doc not in schema["enum"]:
        out.append("%s 只能是 %s" % (at, "／".join(map(str, schema["enum"]))))
    if "type" in schema:
        ts = schema["type"] if isinstance(schema["type"], list) else [schema["type"]]
        if not any(_type_ok(doc, t) for t in ts):
            return out + ["%s 型別要是 %s" % (at, "／".join(ts))]
    if isinstance(doc, str):
        if len(doc) < schema.get("minLength", 0) or len(doc) > schema.get("maxLength", 1 << 30):
            out.append("%s 長度不對" % at)
        if "pattern" in schema and not re.search(schema["pattern"], doc):
            out.append("%s 格式不對" % at)
    if isinstance(doc, (int, float)) and not isinstance(doc, bool):
        if doc < schema.get("minimum", float("-inf")) or doc > schema.get("maximum", float("inf")):
            out.append("%s 超出範圍" % at)
    if isinstance(doc, list):
        if len(doc) < schema.get("minItems", 0) or len(doc) > schema.get("maxItems", 1 << 30):
            out.append("%s 項目數不對" % at)
        if "items" in schema:
            for i, v in enumerate(doc):
                out += schema_errors(v, schema["items"], root, "%s[%d]" % (at, i))
    if isinstance(doc, dict):
        if len(doc) < schema.get("minProperties", 0) or len(doc) > schema.get("maxProperties", 1 << 30):
            out.append("%s 欄位數不對" % at)
        for k in schema.get("required", ()):
            if k not in doc:
                out.append("%s 少了 %s" % (at, k))
        props, pats = schema.get("properties", {}), schema.get("patternProperties", {})
        for k, v in doc.items():
            hit = False
            if k in props:
                hit = True
                out += schema_errors(v, props[k], root, "%s.%s" % (at, k))
            for p, sub in pats.items():
                if re.search(p, k):
                    hit = True
                    out += schema_errors(v, sub, root, "%s.%s" % (at, k))
            extra = schema.get("additionalProperties", True)
            if not hit and extra is False:
                out.append("%s 不認得的欄位 %s" % (at, k))
            elif not hit and isinstance(extra, dict):
                out += schema_errors(v, extra, root, "%s.%s" % (at, k))
    return out


def _schema():
    with open(SCHEMA_PATH, encoding="utf-8") as f:
        return json.load(f)


# ───────────────────────── 網域白名單 ─────────────────────────

_HOST = re.compile(r"^(?=.{1,253}$)[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?(?:\.[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?)+$")
LOOPBACK_NAMES = ("127.0.0.1", "localhost")


def _ip(host):
    try:
        return ipaddress.ip_address(host.strip("[]"))
    except ValueError:
        return None


def _public_ip(ip):
    if ip.version == 6 and ip.ipv4_mapped:
        ip = ip.ipv4_mapped
    return ip.is_global and not (ip.is_private or ip.is_loopback or ip.is_link_local or ip.is_multicast
                                 or ip.is_reserved or ip.is_unspecified)


def host_errors(doc, allow_local=False):
    out = []
    local = doc.get("local") is True
    hosts = [h.lower() for h in doc.get("allow_hosts") or []]
    for h in hosts:
        if local and h.split(":")[0] in LOOPBACK_NAMES:
            continue
        if _ip(h) is not None:
            out.append("allow_hosts 不准寫 IP（%s）" % h)
        elif not _HOST.match(h):
            out.append("allow_hosts 不是合法網域（%s）" % h)
    if local:
        if not allow_local:
            out.append("本機供應商（local）預設不放行")
        if any(h.split(":")[0] not in LOOPBACK_NAMES for h in hosts):
            out.append("local 模組只准連 127.0.0.1／localhost")
        if any(not re.fullmatch(r"[^:]+:\d{1,5}", h) for h in hosts):
            out.append("local 模組的 allow_hosts 要寫明連接埠（例如 127.0.0.1:8188），不准整台電腦放行")
    base = urllib.parse.urlsplit(doc.get("base") or "")
    if not local and base.scheme != "https":
        out.append("base 只准 https")
    if base.netloc.lower() not in hosts and (base.hostname or "") not in hosts:
        out.append("base 的網域不在 allow_hosts 裡")
    return out


def check_url(url, mod, resolver=socket.getaddrinfo):
    """直譯器每一次連線前都過這關：https、網域在白名單、解析出來的位址都是公網。不過就丟 ConsoleError(403)。"""
    def no(why):
        raise ConsoleError(403, {"error": {"code": "host_not_allowed", "message": why}})
    try:
        u = urllib.parse.urlsplit(url)
        host, port = (u.hostname or "").lower().rstrip("."), u.port
    except ValueError:
        no("網址格式不對")
    if u.username or u.password:
        no("網址不准帶帳號密碼")
    local = mod.get("local") is True and mod.get("_allow_local") is True
    hosts = [h.lower() for h in mod["allow_hosts"]]
    if local and host in LOOPBACK_NAMES:
        if u.scheme not in ("http", "https") or "%s:%s" % (host, port) not in hosts:   # 只認完全相符的 host:port
            no("不在白名單：%s" % url)
        if str(port) in {str(p) for p in mod.get("_deny_ports") or ()}:
            no("不准連本機伺服器自己：%s" % url)
        return url
    if u.scheme != "https":
        no("只准 https：%s" % url)
    if host not in hosts or port not in (None, 443):
        no("不在白名單：%s" % host)
    public_addrs(host, resolver)
    return url


def _no_host(why):
    raise ConsoleError(403, {"error": {"code": "host_not_allowed", "message": why}})


def public_addrs(host, resolver=socket.getaddrinfo, port=443):
    """解析 host；每一個位址都要是公網，否則 403。回排好序的位址清單（連線時就只連這些，見 PinnedHTTPSConnection）。"""
    try:
        addrs = {a[4][0].split("%")[0] for a in resolver(host, port, proto=socket.IPPROTO_TCP)}
    except OSError as e:
        raise ConsoleError(502, {"error": {"code": "dns_failed", "message": "查不到 %s：%s" % (host, e)}},
                           timed_out=False) from None
    if not addrs:
        _no_host("%s 查不到位址" % host)
    for a in addrs:
        ip = _ip(a)
        if ip is None or not _public_ip(ip):
            _no_host("%s 解析到非公網位址" % host)
    return sorted(addrs)


# ── DNS rebinding：檢查時解析一次、連線時又解析一次，兩次可能拿到不同位址（第二次換成內網）。
# 所以連線不交給 http.client 自己解析：當場解析、檢查、**直接連那個 IP**，TLS 仍用網域名稱驗憑證（SNI＋主機名），
# 連上之後再比對一次 peer 位址。本機供應商（local 模組）只准 peer 是 loopback。

class PinnedHTTPSConnection(http.client.HTTPSConnection):
    def __init__(self, host, *, resolver=socket.getaddrinfo, **kw):
        super().__init__(host, **kw)
        self._resolver = resolver

    def connect(self):
        addrs = public_addrs(self.host, self._resolver, self.port)
        last = None
        for a in addrs:
            try:
                sock = socket.create_connection((a, self.port), self.timeout, self.source_address)
            except OSError as e:
                last = e
                continue
            peer = sock.getpeername()[0].split("%")[0]
            ip = _ip(peer)
            if peer not in addrs or ip is None or not _public_ip(ip):
                sock.close()
                _no_host("%s 連到的位址（%s）不是剛才檢查過的公網位址" % (self.host, peer))
            self.sock = self._context.wrap_socket(sock, server_hostname=self.host)
            return
        raise last or OSError("連不上 %s" % self.host)


class PinnedLoopbackConnection(http.client.HTTPConnection):
    """local 模組（ComfyUI）用：連上之後 peer 一定要是 loopback。"""

    def connect(self):
        sock = socket.create_connection((self.host, self.port), self.timeout, self.source_address)
        ip = _ip(sock.getpeername()[0].split("%")[0])
        if ip is None or not ip.is_loopback:
            sock.close()
            _no_host("本機供應商連到的不是這台電腦")
        self.sock = sock


# ───────────────────────── 金鑰掃描 ─────────────────────────

_SECRETISH = (
    re.compile(r"sk-[A-Za-z0-9_-]{16,}"),
    re.compile(r"r8_[A-Za-z0-9]{20,}"),
    re.compile(r"[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}:[0-9a-f]{16,}"),
    re.compile(r"(?i)\b(?:bearer|key|token)\s+(?!\{key\})[A-Za-z0-9._:-]{16,}"),
    re.compile(r"(?=[A-Za-z0-9_-]*[0-9])(?=[A-Za-z0-9_-]*[A-Za-z])[A-Za-z0-9_-]{40,}"),
)
_SECRET_NAMES = re.compile(r"(?i)^(api[_-]?key|apikey|token|secret|password|passwd|authorization|access[_-]?token)$")


def _strings(node, at="$", name=None):
    """走過整份模組，吐出 (位置, 所在欄位名, 字串值)；欄位名本身也當字串檢查。"""
    if isinstance(node, dict):
        for k, v in node.items():
            yield "%s.%s" % (at, k), None, k
            yield from _strings(v, "%s.%s" % (at, k), k)
    elif isinstance(node, list):
        for i, v in enumerate(node):
            yield from _strings(v, "%s[%d]" % (at, i), name)
    elif isinstance(node, str):
        yield at, name, node


def secret_errors(doc, known_keys=()):
    """模組裡只准出現 {key} 佔位，而且只准在 auth.format。像金鑰的字串、等於使用者任何一把金鑰的字串一律擋；
    叫 api_key／token／secret 之類的欄位只准放取值式（$…）或變數（{…}），不准寫死值。"""
    out = []
    known = [k for k in known_keys if isinstance(k, str) and len(k) >= 8]
    for at, name, s in _strings(doc):
        if "{key}" in s and at != "$.auth.format":
            out.append("%s：{key} 只准出現在 auth.format" % at)
        if any(k in s for k in known):
            out.append("%s：內容是一把金鑰" % at)
        elif any(p.search(s) for p in _SECRETISH):
            out.append("%s：看起來像金鑰" % at)
        elif name and _SECRET_NAMES.match(name) and not at.startswith("$.auth.") and s \
                and not s.startswith(("$", "{")):
            out.append("%s：金鑰欄位不准寫死值" % at)
    a = doc.get("auth") or {}
    if a.get("type") == "header" and (a.get("format") or "").count("{key}") != 1:
        out.append("auth.format 要剛好一個 {key}")
    if a.get("type") in ("header", "query") and not a.get("name"):
        out.append("auth.name 必填")
    return out


def load(doc, allow_local=False, known_keys=()):
    """靜態檢查一份模組；過了回一份可以交給 DeclProvider 的 dict。"""
    if not isinstance(doc, dict):
        raise ModuleError(["模組要是 JSON 物件"])
    errs = schema_errors(doc, _schema())
    if errs:
        raise ModuleError(errs)
    errs = host_errors(doc, allow_local) + secret_errors(doc, known_keys)
    for i, e in enumerate(doc.get("errors") or ()):
        if e.get("on", "http") == "http" and "status" not in e:
            errs.append("errors[%d]：HTTP 錯誤（on 沒寫或寫 http）要寫 status" % i)
    pid = doc["id"]
    for m in doc["models"]:
        if not m["ref"].startswith(pid + "/"):
            errs.append("模型 %s 的 ref 要以 %s/ 開頭" % (m["ref"], pid))
        if m["modality"] not in doc["ops"]:
            errs.append("模型 %s 的 %s 沒有對應的 ops" % (m["ref"], m["modality"]))
    for kind, op in doc["ops"].items():
        if ("from" in op["poll"]["status"]) == ("exists" in op["poll"]["status"]):
            errs.append("ops.%s.poll.status 要剛好寫 from 或 exists 其中一個" % kind)
        for step in ("submit", "poll"):
            if ("path" in op[step]) == ("url" in op[step]):
                errs.append("ops.%s.%s 要剛好寫 path 或 url 其中一個" % (kind, step))
        f = op["fetch"]
        if "path" in f and "url" in f or not ("path" in f or "url" in f or f.get("download")):
            errs.append("ops.%s.fetch 要寫 path／url／download 其中一種" % kind)
    if errs:
        raise ModuleError(errs)
    return dict(doc, _allow_local=bool(allow_local))


# ───────────────────────── 欄位對應 ─────────────────────────

_MISSING = object()
_TOKEN = re.compile(r"\.([^.\[\]]+)|\[(\d+)\]")


def _walk(node, toks):
    if not toks:
        return node
    name, idx = toks[0]
    if name == "*":
        kids = node.values() if isinstance(node, dict) else node if isinstance(node, list) else ()
        for k in kids:
            got = _walk(k, toks[1:])
            if got is not _MISSING:
                return got
        return _MISSING
    if name:
        return _walk(node[name], toks[1:]) if isinstance(node, dict) and name in node else _MISSING
    i = int(idx)
    return _walk(node[i], toks[1:]) if isinstance(node, list) and i < len(node) else _MISSING


def jget(expr, data, vars_=None):
    """"$.a.b[0]"（可含 {var}）→ 值；對不到回 _MISSING。"""
    expr = fill(expr, vars_ or {}, quote=False)
    rest = expr[1:]
    toks = _TOKEN.findall(rest)
    if "".join("." + a if a else "[%s]" % b for a, b in toks) != rest:
        raise ConsoleError(500, {"error": {"code": "bad_module", "message": "看不懂的取值式 %s" % expr}})
    return _walk(data, toks)


_VAR = re.compile(r"\{([a-z][a-z0-9_]{0,31})\}")


def fill(tpl, vars_, quote=True):
    def sub(m):
        if m.group(1) not in vars_:
            raise ConsoleError(500, {"error": {"code": "bad_module", "message": "沒有這個變數 {%s}" % m.group(1)}})
        v = str(vars_[m.group(1)])
        return urllib.parse.quote(v, safe="/") if quote else v
    return _VAR.sub(sub, tpl)


def render(tpl, payload, model):
    """送件 body 範本 → 實際 body。整串是 "$.x"／"$model.x" 才取值，其他原樣。
    {"$from": "$.x", "default": v}：payload 有 x 就用它，沒有就用 v（ComfyUI 工作流的欄位對應：沒給的欄位保留工作流原本的值）。"""
    if isinstance(tpl, dict) and set(tpl) == {"$from", "default"} and isinstance(tpl["$from"], str) \
            and tpl["$from"].startswith("$."):
        got = jget(tpl["$from"], payload)
        return tpl["default"] if got is _MISSING or got is None else got
    if isinstance(tpl, dict):
        out = {}
        for k, v in tpl.items():
            got = render(v, payload, model)
            if got is not _MISSING:
                out[k] = got
        return out
    if isinstance(tpl, list):
        return [g for g in (render(v, payload, model) for v in tpl) if g is not _MISSING]
    if isinstance(tpl, str) and (tpl.startswith("$.") or tpl.startswith("$model.")):
        optional = tpl.endswith("?")
        expr = tpl[:-1] if optional else tpl
        from_model = expr.startswith("$model.")
        if from_model and model is None:
            raise ConsoleError(500, {"error": {"code": "bad_module", "message": "模型範本裡不准再引用 $model"}})
        got = jget("$" + expr[6:], model) if from_model else jget(expr, payload)
        if got is _MISSING and not optional:
            raise ConsoleError(400, {"error": {"code": "missing_field", "message": "缺少欄位 %s" % expr[2:]}})
        # 從模型那一列拿出來的範本（例如 ComfyUI 的工作流圖）再用 payload 展開一次，但不能再引用 $model
        return render(got, payload, None) if from_model and isinstance(got, (dict, list)) else got
    return tpl


# ───────────────────────── 連線 ─────────────────────────

def redirect_handler(mod, resolver=socket.getaddrinfo):
    """轉址也要過 check_url；換了網域就拿掉金鑰標頭。"""
    auth_name = ((mod.get("auth") or {}).get("name") or "Authorization").capitalize()

    class _Redirect(urllib.request.HTTPRedirectHandler):
        def redirect_request(self, req, fp, code, msg, headers, newurl):
            check_url(newurl, mod, resolver)
            new = super().redirect_request(req, fp, code, msg, headers, newurl)
            if new is not None and urllib.parse.urlsplit(newurl).hostname != urllib.parse.urlsplit(req.full_url).hostname:
                new.headers.pop(auth_name, None)
                new.unredirected_hdrs.pop(auth_name, None)
            return new
    return _Redirect()


def urllib_transport(mod, resolver=socket.getaddrinfo, context=None):
    """真的連線：每一次轉址都重新過 check_url；連線釘在檢查過的 IP（PinnedHTTPSConnection）；不走環境變數的代理
    （走代理就是代理去解析，釘選等於沒做）。（DeclProvider 的測試換成假的 transport；這一層的測試用 socketpair，不打網路。）"""
    ctx = context or ssl.create_default_context()

    class _HTTPS(urllib.request.HTTPSHandler):
        def https_open(self, req):
            return self.do_open(functools.partial(PinnedHTTPSConnection, resolver=resolver), req, context=ctx)

    class _HTTP(urllib.request.HTTPHandler):
        def http_open(self, req):
            return self.do_open(PinnedLoopbackConnection, req)

    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}), _HTTPS(), _HTTP(),
                                         redirect_handler(mod, resolver))

    def send(method, url, headers, data, timeout):
        req = urllib.request.Request(url, data=data, method=method, headers=headers)
        try:
            with opener.open(req, timeout=timeout) as r:
                return r.status, {k.lower(): v for k, v in r.headers.items()}, r.read(MAX_BODY + 1)
        except urllib.error.HTTPError as e:
            return e.code, {k.lower(): v for k, v in (e.headers or {}).items()}, e.read(64 * 1024)
    return send


class DeclProvider:
    def __init__(self, mod, transport=None, resolver=socket.getaddrinfo, sleep=time.sleep, clock=time.monotonic):
        if "_allow_local" not in mod:
            raise ModuleError(["要先經過 load() 檢查"])
        self.mod = mod
        self.id = mod["id"]
        self.label = mod["label"]
        self.resolver = resolver
        self.transport = transport or urllib_transport(mod, resolver)
        self.sleep, self.clock = sleep, clock
        self._models = {m["ref"]: m for m in mod["models"]}

    # ── 低階 ──
    def _authed(self, url, key, data=None, auth=True):
        """帶上金鑰（照 auth 宣告）與固定標頭；回 (網址, 標頭)。"""
        headers = {"User-Agent": USER_AGENT}
        a = self.mod["auth"]
        if auth and a["type"] == "header":
            headers[a["name"]] = a["format"].replace("{key}", key or "")
        elif auth and a["type"] == "query":
            u = urllib.parse.urlsplit(url)
            q = urllib.parse.urlencode([(a["name"], key or "")])
            url = urllib.parse.urlunsplit(u._replace(query=(u.query + "&" if u.query else "") + q))
        if data is not None:
            headers["Content-Type"] = "application/json"
        return url, headers

    def _send(self, method, url, key, data=None, auth=True, timeout=60):
        check_url(url, self.mod, self.resolver)
        url, headers = self._authed(url, key, data, auth)
        try:
            status, hdrs, body = self.transport(method, url, headers, data, timeout)
        except (OSError, urllib.error.URLError) as e:
            timed_out = isinstance(e, TimeoutError) or isinstance(getattr(e, "reason", None), TimeoutError)
            if self.mod.get("local") is True:            # 本機工具（ComfyUI 這類）多半是沒開：直接講要做什麼
                where = urllib.parse.urlsplit(url).netloc
                raise ConsoleError(502, {"error": {"code": "local_unreachable", "provider": self.id,
                                                   "message": "連不到本機 %s（%s），請先開啟 %s" % (self.label, where, self.label)}},
                                   timed_out=timed_out) from None
            raise ConsoleError(502, "連不上 %s：%s" % (self.label, type(e).__name__), timed_out=timed_out) from None
        if len(body) > MAX_BODY:
            raise ConsoleError(502, {"error": {"code": "too_large", "message": "回應太大"}})
        if status >= 400:
            raise self.translate_error(status, body, hdrs)
        return hdrs, body

    def _request(self, spec, key, vars_, body=None):
        method, url, data = self._target(spec, vars_, body)
        hdrs, raw = self._send(method, url, key, data)
        return hdrs, raw

    def _target(self, spec, vars_, body=None):
        if "url" in spec:
            url = fill(spec["url"], vars_, quote=False)
        else:
            path = fill(spec["path"], vars_)
            if any(seg in (".", "..") for seg in path.split("?")[0].split("/")):
                raise ConsoleError(500, {"error": {"code": "bad_path", "message": "路徑不准有 . 或 .."}})
            url = self.mod["base"] + path
        if spec.get("query"):
            q = urllib.parse.urlencode([(k, fill(v, vars_, quote=False)) for k, v in spec["query"].items()])
            url += ("&" if "?" in url else "?") + q
        data = json.dumps(body, ensure_ascii=False).encode() if body is not None else None
        return spec.get("method") or ("POST" if data else "GET"), url, data

    @staticmethod
    def _json(raw):
        try:
            return json.loads(raw or b"{}")
        except ValueError:
            raise ConsoleError(502, {"error": {"code": "bad_response", "message": "上游回的不是 JSON"}}) from None

    def _capture(self, spec, data, vars_):
        for name, expr in (spec.get("capture") or {}).items():
            got = jget(expr, data, vars_) if expr.startswith("$") else fill(expr, vars_, quote=False)
            if got is not _MISSING and got is not None:
                vars_[name] = got

    def _error_for(self, on, data, vars_=None, status=None):
        """errors 裡第一條對得上的（on：http＝上游回的 HTTP 錯誤、failed＝輪詢回報失敗、timeout＝輪詢逾時）。
        match 是相等；contains 是「字串裡有這一段」（不分大小寫）。"""
        for e in self.mod.get("errors") or ():
            if e.get("on", "http") != on or (on == "http" and e.get("status") != status):
                continue
            if not all(jget(p, data, vars_) == v for p, v in (e.get("match") or {}).items()):
                continue
            hit = True
            for p, v in (e.get("contains") or {}).items():
                got = jget(p, data, vars_)
                hit = hit and isinstance(got, str) and v.lower() in got.lower()
            if hit:
                return e
        return None

    def translate_error(self, status, body, headers):
        try:
            data = json.loads(body)
        except (ValueError, TypeError):
            data = None
        e = self._error_for("http", data, status=status)
        if e:
            code, msg = e["code"], e["msg"]
        else:
            code, msg = "upstream_error", "%s 回 HTTP %d" % (self.label, status)
        ra = (headers or {}).get("retry-after")
        return ConsoleError(status, {"error": {"code": code, "message": msg, "provider": self.id}},
                            headers={"retry-after": ra} if ra else None)

    # ── 介面 ──
    def verify(self, key):
        spec = self.mod.get("verify")
        if not spec:
            return {"ok": True, "account": None}
        _, raw = self._request(spec, key, {})
        got = jget(spec["ok"], self._json(raw))
        return {"ok": got is not _MISSING and got is not None, "account": None if got is _MISSING else got}

    def verify_key(self, key, timeout=None, user_agent=None):
        """給 studio_local._payer_key_source 用（P2 的介面）：金鑰不對就丟 ConsoleError(401)。"""
        got = self.verify(key)
        if not got["ok"]:
            raise ConsoleError(401, {"error": {"code": "bad_key", "message": "%s 不認這把金鑰" % self.label,
                                               "provider": self.id}})
        return got

    def list_models(self):
        rows = []
        for m in self.mod["models"]:
            rows.append({"ref": m["ref"], "slug": m["ref"].split("/", 1)[1], "family": m["ref"].split("/", 1)[1],
                         "label": m.get("label") or m["ref"], "modality": m["modality"],
                         "provider": {"id": self.id, "label": self.label},
                         "pricing": m.get("pricing") or {}, "constraints": m.get("constraints") or {}})
        return {"data": rows}

    def _model(self, payload):
        ref = payload.get("model") if isinstance(payload, dict) else None
        m = self._models.get(ref)
        if m is None:
            raise ConsoleError(400, {"error": {"code": "unknown_model", "message": "%s 沒有模型 %s" % (self.label, ref)}})
        return m

    def _submit_parts(self, kind, payload):
        m = self._model(payload)
        if m["modality"] != kind:
            raise ConsoleError(400, {"error": {"code": "wrong_kind", "message": "%s 不是 %s 模型" % (m["ref"], kind)}})
        spec = self.mod["ops"][kind]["submit"]
        vars_ = {"model": m["upstream"]}
        body = render(spec["body"], payload, m) if "body" in spec else None
        return spec, vars_, body

    def preview(self, kind, payload, key):
        """dry-run：組出真正會送的那個請求（過同一道白名單檢查），**不送出**。金鑰只留末四碼。"""
        spec, vars_, body = self._submit_parts(kind, payload)
        method, url, data = self._target(spec, vars_, body)
        check_url(url, self.mod, self.resolver)
        masked = "…" + key[-4:] if key else ""
        url, headers = self._authed(url, masked, data)
        return {"method": method, "url": url, "headers": headers, "body": body}

    def submit(self, kind, payload, key):
        spec, vars_, body = self._submit_parts(kind, payload)
        _, raw = self._request(spec, key, vars_, body)
        self._capture(spec, self._json(raw), vars_)
        if "id" not in vars_:
            raise ConsoleError(502, {"error": {"code": "bad_response", "message": "%s 沒有回任務 id" % self.label}})
        return {"id": str(vars_["id"]), "kind": kind, "vars": vars_, "status": "queued"}

    def poll(self, handle, key):
        spec = self.mod["ops"][handle["kind"]]["poll"]
        vars_ = handle["vars"]
        _, raw = self._request(spec, key, vars_)
        data = self._json(raw)
        st = spec["status"]
        if "exists" in st:
            status = "completed" if jget(st["exists"], data, vars_) is not _MISSING else "processing"
        else:
            got = jget(st["from"], data, vars_)
            got = got if isinstance(got, str) else None
            status = (st.get("map") or {}).get(got, got if got in STATUSES else "processing")
        if status == "completed":
            self._capture(spec, data, vars_)
        out = {"id": handle["id"], "status": status}
        if status == "failed":
            e = self._error_for("failed", data, vars_)
            err = jget(spec["error"], data, vars_) if spec.get("error") else _MISSING
            out["error"] = e["msg"] if e else str(err)[:300] if err not in (_MISSING, None) else "%s 回報失敗" % self.label
            if e:
                out["code"] = e["code"]
        handle["status"] = status
        return out

    def fetch(self, handle, key):
        spec = self.mod["ops"][handle["kind"]]["fetch"]
        vars_ = handle["vars"]
        dl = spec.get("download")
        if "path" in spec or "url" in spec:
            hdrs, raw = self._request(spec, key, vars_)
            if not dl:
                return raw, hdrs.get("content-type") or ""
            target = jget(dl, self._json(raw), vars_) if dl.startswith("$") else fill(dl, vars_, quote=False)
        elif dl:
            target = fill(dl, vars_, quote=False)
        else:
            raise ConsoleError(500, {"error": {"code": "bad_module", "message": "fetch 沒有寫怎麼取回"}})
        if not isinstance(target, str) or target is _MISSING:
            raise ConsoleError(502, {"error": {"code": "bad_response", "message": "%s 沒有給成品網址" % self.label}})
        hdrs, raw = self._send("GET", target, None, auth=False)       # 下載成品不帶金鑰
        return raw, hdrs.get("content-type") or ""

    def run(self, kind, payload, key):
        """送件 → 輪詢到結束 → 取回。回 (位元組, content_type, handle)。"""
        return self.finish(self.submit(kind, payload, key), key)

    def finish(self, h, key):
        """已經送出的那一件：輪詢到結束 → 取回。回 (位元組, content_type, handle)。"""
        spec = self.mod["ops"][h["kind"]]["poll"]
        every, limit = spec.get("every_s", 5), spec.get("max_s", 900)
        t0 = self.clock()
        while True:
            got = self.poll(h, key)
            if got["status"] == "failed":
                raise ConsoleError(502, {"error": {"code": got.get("code") or "generation_failed", "message": got["error"],
                                                   "provider": self.id}})
            if got["status"] == "completed":
                break
            if self.clock() - t0 > limit:
                e = self._error_for("timeout", None)
                raise ConsoleError(504, {"error": {"code": e["code"] if e else "poll_timeout",
                                                   "message": "%s（等了 %d 秒）" % (e["msg"], limit) if e
                                                   else "%s 超過 %d 秒還沒做完" % (self.label, limit)}})
            self.sleep(every)
        raw, ctype = self.fetch(h, key)
        return raw, ctype, h
