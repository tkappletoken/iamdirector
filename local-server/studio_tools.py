"""不帶版面、不帶路由、不帶模組狀態的共用工具。

## 這支檔為什麼存在

創作者後台（`studio_admin.py`）要用到 V2 工作台的幾支功能，但它檔頭明文
**不 import `serve` 也不 import `serve2`**——理由是「繼承先把門全開了，
再一扇一扇關回去」。那條原則防的是**繼承路由面**，讓沒列出的路徑預設可達。

所以判準不是「有沒有 import」，是兩問：

    ① 這個 import 會不會讓某條路徑變成可達的？   ← 防路由面
    ② 這個 import 有沒有帶進一個失敗時會放行的函式？ ← 防行為面

這支檔對兩問都是「不會」：它**不開任何路由**，也**沒有任何 fail-open 的預設值**。

## 硬性規定：不要把有退路的東西放進來

`serve2.tenant_dir()` 是反例，它不能進來：

    base = os.path.join(OUTDIR, "t", u["id"]) if (AUTH_ON and u) else OUTDIR
                                                                     ^^^^^^ 沒有租戶就用共用根目錄

那個 `else` 是 CLAUDE.md 記的那次事故的機制（未登入時退回產出根目錄，
知道路徑就抓得到別人的影片）。把它放進共用模組，等於把那條退路發給第二個
呼叫端——而且不會報錯，因為那是它的設計行為。

**任何需要「根目錄」「租戶」「使用者」的函式，都把它做成必填位置參數，
不給預設值。** 這樣「忘了供給」從靜默的資料外洩變成呼叫端 TypeError。
純函式不代表安全，**沒有退路的函式才安全**。

## 誰在用

    serve.py        v1 工作台（at-video-test）
    serve2.py       v2 工作台（at-video-test2）
    studio_admin.py 創作者後台（at-studio）

搬移自 serve.py 與 serve2.py，行為一個位元組都沒變——只換了住址。
"""
import http.client
import ipaddress
import re
import shutil
import socket
import sys
import urllib.error
import urllib.parse
import urllib.request

class ApiError(Exception):
    def __init__(self, code, body):
        super().__init__(body)
        self.code = code
        self.body = body


# 各模型允許的 seconds：range 為整數區間，allowed 為離散值清單。前綴比對，長的優先。
DURATION_RULES = [
    ("SIRAYA-Seedance-2.5", {"min": 4, "max": 30}),
    ("NSFW-Seedance-2.5",   {"min": 4, "max": 30}),
    ("SIRAYA-Seedance-2",   {"min": 4, "max": 15}),
    ("NSFW-Seedance-2",     {"min": 4, "max": 15}),
    ("ByteDance-Seedance",  {"min": 4, "max": 15}),
    ("NSFW-Seedance-1",     {"min": 4, "max": 15}),
    # /v2 的 ref 名稱沒有 SIRAYA- 前綴（siraya/Seedance-2.0、sailflow/seedance-2.0，family 相同＝同一個模型）
    ("Seedance-2.5",        {"min": 4, "max": 30}),
    ("Seedance-2",          {"min": 4, "max": 15}),
    ("veo",                 {"allowed": [4, 6, 8]}),
    ("sora",                {"allowed": [4, 8, 12]}),
    ("happyhorse",          {"min": 3, "max": 10}),
]


SHOT_HEAD = re.compile(
    r"^[\s*#>\-]*"                                     # 前綴的 markdown 記號
    r"(?:shot|scene|cut|鏡頭|镜头|場景|场景|分鏡|分镜)"    # 關鍵字
    r"\s*#?\s*(\d+)"                                   # 編號
    r"\s*(?:[｜|:：\-–—、.]\s*(.*?))?"                  # 分隔符後的其餘內容（時間等）
    r"[\s*#]*$",
    re.IGNORECASE)


TIME_RANGE = re.compile(
    r"(?:(\d{1,2}):)?(\d{1,3}(?:\.\d+)?)\s*(?:s|秒)?"   # 起
    r"\s*[-–—~〜到至]\s*"
    r"(?:(\d{1,2}):)?(\d{1,3}(?:\.\d+)?)\s*(?:s|秒)?",  # 迄
    re.IGNORECASE)


OK_IMAGE = {"image/jpeg", "image/png"}


RISKY_IMAGE = {"image/webp", "image/gif", "image/avif", "image/svg+xml", "image/heic", "image/heif"}


OK_VIDEO = {"video/mp4", "video/quicktime", "video/webm"}


OK_AUDIO = {"audio/mpeg", "audio/wav", "audio/mp4", "audio/x-wav", "audio/aac"}


def duration_rule(model):
    # 「上游/模型」寫法（siraya/SIRAYA-Seedance-2.5）只拿斜線後面那段比對前綴——
    # 整串拿去 startswith 永遠對不到，會靜默落到下面的 4–15 秒預設。
    # 模型 ID（mdl_…）這裡解不出來，要查目錄才知道是哪個上游模型（2026-09-23）。
    name = (model or "").rsplit("/", 1)[-1].lower()
    for prefix, rule in sorted(DURATION_RULES, key=lambda x: -len(x[0])):
        if name.startswith(prefix.lower()):
            return rule
    return {"min": 4, "max": 15}


def _pos(v):
    try:
        f = float(v)
    except (TypeError, ValueError):
        return None
    return f if f > 0 and not isinstance(v, bool) else None


_SECONDS_KEYS = (("allowed_seconds", "allowedSeconds"), ("min_seconds", "minSeconds"),
                 ("max_seconds", "maxSeconds"), ("default_seconds", "defaultSeconds"))


def seconds_constraints(constraints, frames=None):
    """目錄 constraints → 只留秒數規則、統一成底線寫法。跟 ui2 的 __ALIGN_SECONDS__ 同一套解析：

        /v2/models 回駝峰（minSeconds／maxSeconds／allowedSeconds，AppleToken catalog.parseConstraints），
        舊目錄是底線；兩種都認，同一個鍵兩種都有時底線優先。
        frames（1／2）給了就再套首幀／首尾幀模式的子規則（modes.first_frame／first_last_frame），照上游
        validate.ts 的 effective()：子規則用列舉就只留列舉，用區間就只留區間（沒寫的那一端沿用頂層）。

    12-06 之前只認底線：正式目錄的規則一條都讀不到，「目錄優先」與桌面 Agent 的秒數檢查都退回表格。"""
    def keys(o):
        o = o if isinstance(o, dict) else {}
        out = {}
        for snake, camel in _SECONDS_KEYS:
            v = o.get(snake) if o.get(snake) is not None else o.get(camel)
            if v is not None:
                out[snake] = v
        return out
    raw = constraints if isinstance(constraints, dict) else {}
    c = keys(raw)
    modes = raw.get("modes") if isinstance(raw.get("modes"), dict) else {}
    sub = keys(modes.get("first_last_frame" if frames and frames >= 2 else "first_frame")) if frames else {}
    if sub.get("allowed_seconds"):
        return dict(sub)
    if sub.get("min_seconds") is not None or sub.get("max_seconds") is not None:
        out = dict(c, **sub)
        out.pop("allowed_seconds", None)
        return out
    return c


def seconds_rule(model, constraints=None, frames=None):
    """這個模型收幾秒（Agent 規劃與送件前檢查用）。來源的優先順序：
        目錄（/v2/models 的 constraints：allowed／min／max／default 秒數，駝峰或底線都認）→ source "catalog"
        DURATION_RULES 有這個模型的明確規則                                                         → source "table"
        都沒有（duration_rule 的「查不到就 4–15」）                                                → source "table-default"
    default 照 ui2 的 __MODEL_DEFAULT_SECONDS__：default_seconds → 允許值最小 → min_seconds → 5。
    目錄那一段的判斷跟 ui2 的 __ALIGN_SECONDS__ 同一套（tests/test_seconds_rule 用 node 逐筆對照）。
    frames：首幀（1）／首尾幀（2）模式，套 modes 子規則（見 seconds_constraints）。"""
    c = seconds_constraints(constraints, frames)
    allow = sorted({int(x) if float(x).is_integer() else x for x in (_pos(v) for v in (c.get("allowed_seconds") or []))
                    if x is not None}) if isinstance(c.get("allowed_seconds"), list) else []
    mn, mx, df = _pos(c.get("min_seconds")), _pos(c.get("max_seconds")), _pos(c.get("default_seconds"))
    if allow or mn is not None or mx is not None:
        out = {"source": "catalog"}
        if allow:
            out["allowed"] = allow
        else:
            if mn is not None:
                out["min"] = mn
            if mx is not None:
                out["max"] = mx
        out["default"] = df if df is not None else (allow[0] if allow else (mn if mn is not None else 5))
        return out
    name = (model or "").rsplit("/", 1)[-1].lower()
    for prefix, rule in sorted(DURATION_RULES, key=lambda x: -len(x[0])):
        if name.startswith(prefix.lower()):
            out = dict(rule, source="table")
            out["default"] = out["allowed"][0] if "allowed" in out else out["min"]
            return out
    return {"source": "table-default", "min": 4, "max": 15, "default": 5}


def seconds_text(rule):
    if rule.get("allowed"):
        return "只收 %s 秒" % "／".join("%g" % v for v in rule["allowed"])
    lo, hi = rule.get("min"), rule.get("max")
    if lo is not None and hi is not None:
        return "收 %g–%g 秒" % (lo, hi)
    return ("最短 %g 秒" % lo) if lo is not None else ("最長 %g 秒" % hi)


def check_seconds(model, seconds, constraints=None):
    """→ (None 或一句話, 規則)。秒數照送件時的取法比（int(round(seconds))，同主迴圈的執行端）。
    規則是 table-default（目錄讀不到、表裡也沒有這個模型）時**不擋**：呼叫端只附警告，免得 4–30 秒的模型被誤擋。"""
    rule = seconds_rule(model, constraints)
    if rule["source"] == "table-default":
        return None, rule
    try:
        s = int(round(float(seconds)))
    except (TypeError, ValueError):
        return "秒數不是數字", rule
    sent = "" if float(seconds) == s else "（%g 秒送出去是 %d 秒）" % (float(seconds), s)
    if rule.get("allowed"):
        ok = s in rule["allowed"]
    else:
        ok = (rule.get("min") is None or s >= rule["min"]) and (rule.get("max") is None or s <= rule["max"])
    return (None if ok else "%s %s%s" % (model or "這個模型", seconds_text(rule), sent)), rule


def align_seconds(model, wanted):
    """把解析出的秒數對齊到該模型接受的值，並說明調整原因。"""
    rule = duration_rule(model)
    if wanted is None:
        return None, None
    if "allowed" in rule:
        best = min(rule["allowed"], key=lambda v: (abs(v - wanted), v))
        note = None if best == wanted else "%s 只接受 %s 秒，%g → %d" % (
            model or "此模型", "/".join(map(str, rule["allowed"])), wanted, best)
        return best, note
    lo, hi = rule["min"], rule["max"]
    best = max(lo, min(hi, int(round(wanted))))
    note = None
    if best != wanted:
        if wanted < lo:
            note = "最短 %d 秒，%g → %d" % (lo, wanted, best)
        elif wanted > hi:
            note = "最長 %d 秒，%g → %d" % (hi, wanted, best)
        else:
            note = "秒數需為整數，%g → %d" % (wanted, best)
    return best, note


def parse_time_range(text):
    """從 '0-3.5s' / '00:03-00:07' 這類文字取出時長（秒）。"""
    if not text:
        return None, None, None
    m = TIME_RANGE.search(text)
    if not m:
        return None, None, None
    h1, s1, h2, s2 = m.groups()
    start = float(s1) + (int(h1) * 60 if h1 else 0)
    end = float(s2) + (int(h2) * 60 if h2 else 0)
    if end <= start:
        return start, end, None
    return start, end, round(end - start, 3)


def parse_shots(text, model=None):
    """把一段分鏡腳本切成多個鏡頭。認不出標題就當成單一鏡頭。"""
    lines = (text or "").splitlines()
    shots, cur = [], None
    for line in lines:
        m = SHOT_HEAD.match(line.strip())
        if m:
            if cur:
                shots.append(cur)
            num, rest = m.group(1), (m.group(2) or "").strip()
            start, end, dur = parse_time_range(rest)
            # 時間片段之外若還有文字，那是寫在標題同一行的描述
            inline = TIME_RANGE.sub("", rest, count=1) if dur else rest
            inline = inline.strip(" 　｜|:：、.-–—*#") or None
            label = re.sub(r"[｜|]", " ", rest).strip(" *#-–—") or None
            cur = {"index": int(num), "label": label, "start": start, "end": end,
                   "duration": dur, "inline": inline, "lines": []}
        elif cur is not None:
            cur["lines"].append(line)
        elif line.strip():
            cur = {"index": 1, "label": None, "start": None, "end": None,
                   "duration": None, "lines": [line]}
    if cur:
        shots.append(cur)

    out = []
    for i, sh in enumerate(shots, 1):
        body = "\n".join(sh.pop("lines")).strip()
        body = re.sub(r"\n{3,}", "\n\n", body)
        inline = sh.pop("inline", None)
        if not body and inline:
            body = inline     # 描述寫在標題同一行
            sh["label"] = None
        if not body:
            continue          # 標題與同一行都沒有描述，跳過
        # 時間範圍也可能寫在內文第一行
        if sh["duration"] is None:
            first = body.splitlines()[0]
            st, en, du = parse_time_range(first)
            if du:
                sh.update(start=st, end=en, duration=du)
                rest = "\n".join(body.splitlines()[1:]).strip()
                if rest:
                    body = rest
        secs, note = align_seconds(model, sh["duration"])
        sh.update(id="shot%02d" % i, prompt=body, seconds=secs, adjust_note=note)
        out.append(sh)
    return out


def ffmpeg_path():
    return shutil.which("ffmpeg")


def reference_limits(model):
    """input_references 的數量上限，出自 Seedance 文件的「Reference limits by model」。"""
    m = (model or "").lower()
    if "seedance-2.5" in m:
        return {"total": 50, "image": 30, "video": 10, "audio": 10, "audio_only": True,
                "source": "SIRAYA-Seedance-2.5"}
    if "seedance-2" in m:
        return {"total": 15, "image": 9, "video": 3, "audio": 3, "audio_only": False,
                "source": "Seedance 2.0 家族"}
    if "veo" in m:
        return {"total": None, "supported": True, "source": "Veo（文件未列上限）"}
    return {"total": None, "supported": False,
            "source": "此模型不支援 input_references（僅 Seedance 2.0/2.5 與 Veo）"}


def story_to_script(story):
    """腳本積木（M2）：一段故事 → 「鏡頭 N」腳本，照 ui2.html 的 storyToScript 逐字搬（node 對照，tests/test_m2_works.py）。
    中文句號、驚嘆號、問號、分號切句；英文句點後面接空白才切（3.5 秒不切）；最多約 6 鏡（句子多就幾句併一鏡）。"""
    parts = [x.strip() for x in re.split(r"(?<=[。！？!?；;])|(?<=\.)\s+|\n+", str(story or "").replace("\r", "")) if x and x.strip()]
    per = max(1, -(-len(parts) // 6))
    out = []
    for i in range(0, len(parts), per):
        acc = ""
        for b in parts[i:i + per]:
            acc += (" " if acc and re.search(r"[\x21-\x7E]$", acc) and re.match(r"[\x21-\x7E]", b) else "") + b
        out.append(acc)
    return "\n\n".join("鏡頭 %d\n%s" % (i + 1, t) for i, t in enumerate(out))


def check_references(model, refs):
    """依模型限制檢查參考素材組成，回傳計數與（若有）超限原因。"""
    lim = reference_limits(model)
    counts = {"image": 0, "video": 0, "audio": 0}
    for r in refs or []:
        t = (r.get("type") or "image") if isinstance(r, dict) else "image"
        if t in counts:
            counts[t] += 1
    total = sum(counts.values())
    out = {"counts": counts, "total": total, "limits": lim, "errors": [], "warnings": []}
    if not refs:
        return out
    if lim.get("supported") is False:
        # 清單會過時，不拿它擋使用者，只提示；真正不支援時上游會回錯
        out["warnings"].append(lim["source"])
        return out
    if lim.get("total") and total > lim["total"]:
        out["errors"].append("最多 %d 筆參考，目前 %d 筆" % (lim["total"], total))
    for kind in ("image", "video", "audio"):
        cap = lim.get(kind)
        if cap is not None and counts[kind] > cap:
            out["errors"].append("%s 最多 %d 筆，目前 %d 筆" % (kind, cap, counts[kind]))
    if lim.get("audio_only") is False and counts["audio"] and not (counts["image"] or counts["video"]):
        out["errors"].append("%s 不支援純音訊參考，至少要有一張圖或一段影片" % lim["source"])
    return out


def _judge(ct, kind, size, source):
    out = {"content_type": ct, "bytes": size or None, "source": source}
    if ct in ("text/html", "application/xhtml+xml"):
        out.update(ok=False, reason="這是網頁不是檔案",
                   hint="在圖片上按右鍵→「複製圖片網址」，取得直接指向 .jpg/.png 的連結")
        return out
    ok_set = {"image": OK_IMAGE, "video": OK_VIDEO, "audio": OK_AUDIO}.get(kind, OK_IMAGE)
    if ct in ok_set:
        out.update(ok=True)
        return out
    if kind == "image" and ct in RISKY_IMAGE:
        out.update(ok=False, reason="格式是 %s，影片模型通常只吃 JPEG / PNG" % ct,
                   hint="轉存成 .jpg 或 .png 再試")
        return out
    if not ct.startswith(kind + "/"):
        out.update(ok=False, reason="型別是 %s，不是 %s" % (ct or "(未知)", kind),
                   hint="確認這個網址直接指向檔案本身")
        return out
    out.update(ok=True, note="型別 %s 不在已知清單內，可能可用也可能被上游拒絕" % ct)
    return out


# ── check_asset 的對外請求只准打公開網路（2026-11-04，Fable 審查 f03：SSRF）──────────
#
# 它替登入者對任意網址發 HEAD/GET，回應又帶狀態碼與型別——不擋的話可以拿來逐埠掃容器
# 所在的內網（host.docker.internal、172.18.0.1:5432、169.254.169.254 中繼資料）。
# 三道：①只准 80/443 ②**連上之後**看對方的實際 IP（getpeername），不是公開位址就斷——
# 檢查的是真正連到的那一端，DNS 第二次解析成別的位址（rebinding）也躲不掉 ③不跟隨轉址
# （公開網址 302 到內網一樣會被擋），也不走環境變數裡的 proxy。錯誤訊息用固定文案，原文進 log。

class BlockedTarget(OSError):
    pass


def _public_ip(ip):
    try:
        a = ipaddress.ip_address(ip.split("%", 1)[0])
    except ValueError:
        return False
    if getattr(a, "ipv4_mapped", None):
        a = a.ipv4_mapped
    return a.is_global and not a.is_multicast


def _check_peer(sock):
    ip = sock.getpeername()[0]
    if not _public_ip(ip):
        try:
            sock.close()
        except OSError:
            pass
        raise BlockedTarget("對方位址 %s 不是公開網路" % ip)


class _PublicHTTPConnection(http.client.HTTPConnection):
    def connect(self):
        super().connect()
        _check_peer(self.sock)


class _PublicHTTPSConnection(http.client.HTTPSConnection):
    def connect(self):
        super().connect()
        _check_peer(self.sock)


class _PublicHTTPHandler(urllib.request.HTTPHandler):
    def http_open(self, req):
        return self.do_open(_PublicHTTPConnection, req)


class _PublicHTTPSHandler(urllib.request.HTTPSHandler):
    def https_open(self, req):
        return self.do_open(_PublicHTTPSConnection, req, context=self._context)


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None                      # 不跟：urllib 會把 30x 當成 HTTPError 丟出來


_PUBLIC_OPENER = urllib.request.build_opener(
    urllib.request.ProxyHandler({}), _PublicHTTPHandler, _PublicHTTPSHandler, _NoRedirect)


def _precheck_target(url):
    """送出前先擋明顯的：埠不是 80/443、主機名解析出任何非公開位址。回 None＝可以送。"""
    try:
        u = urllib.parse.urlsplit(url)
        port = u.port
    except ValueError:
        return "網址格式不對"
    if port not in (None, 80, 443):
        return "只接受 80／443 埠的網址"
    host = u.hostname or ""
    if not host:
        return "網址缺少主機名"
    try:
        infos = socket.getaddrinfo(host, port or (443 if u.scheme == "https" else 80),
                                   proto=socket.IPPROTO_TCP)
    except (socket.gaierror, UnicodeError):
        return "找不到這個網址的主機"
    if not infos or not all(_public_ip(i[4][0]) for i in infos):
        return "這個網址指向內部網路，不能預檢"
    return None


def _fetch_failed(e, what):
    sys.stderr.write("check_asset：%s（%s: %s）\n" % (what, type(e).__name__, e))
    if isinstance(e, BlockedTarget) or isinstance(getattr(e, "reason", None), BlockedTarget):
        return {"ok": False, "reason": "這個網址指向內部網路，不能預檢"}
    return {"ok": False, "reason": "%s，請確認網址是公開可下載的檔案" % what}


def check_asset(url, kind="image"):
    """送出前預檢參考素材：確認它真的是該型別的檔案，而不是網頁或不支援的格式。"""
    url = (url or "").strip()
    if not url:
        return {"ok": False, "reason": "沒有填 URL"}
    if url.startswith("asset://"):
        return {"ok": True, "note": "asset:// 由上游解析，這裡無法預檢"}
    if url.startswith("local://"):
        return {"ok": False, "reason": "local:// 是工作台(serve2.py)的本機素材，這個介面不支援"}
    if url.startswith("data:"):
        m = re.match(r"^data:([\w/+.-]+)(;base64)?,", url)
        ct = (m.group(1) if m else "").lower()
        if not ct:
            return {"ok": False, "reason": "data URI 缺少 MIME 型別"}
        return _judge(ct, kind, len(url), source="data URI")
    if not url.lower().startswith(("http://", "https://")):
        return {"ok": False, "reason": "只接受 http(s) 網址、data: 或 asset://"}

    blocked = _precheck_target(url)
    if blocked:
        return {"ok": False, "reason": blocked}

    req = urllib.request.Request(url, method="HEAD")
    req.add_header("User-Agent", "Mozilla/5.0")
    try:
        with _PUBLIC_OPENER.open(req, timeout=15) as r:
            ct = (r.headers.get("Content-Type") or "").split(";")[0].strip().lower()
            size = int(r.headers.get("Content-Length") or 0)
    except urllib.error.HTTPError as e:
        if 300 <= e.code < 400:
            return {"ok": False, "reason": "這個網址會轉址，請貼轉址後的檔案網址"}
        if e.code not in (400, 403, 405, 501, 502):
            return {"ok": False, "reason": "抓不到這個網址（HTTP %s）" % e.code}
        ct, size = "", 0          # 有些站擋 HEAD，改用 GET 取開頭
    except Exception as e:
        return _fetch_failed(e, "連不上這個網址")

    if not ct:
        try:
            req = urllib.request.Request(url)
            req.add_header("User-Agent", "Mozilla/5.0")
            req.add_header("Range", "bytes=0-1023")
            with _PUBLIC_OPENER.open(req, timeout=15) as r:
                ct = (r.headers.get("Content-Type") or "").split(";")[0].strip().lower()
                size = int(r.headers.get("Content-Range", "/0").split("/")[-1] or 0)
        except urllib.error.HTTPError as e:
            if 300 <= e.code < 400:
                return {"ok": False, "reason": "這個網址會轉址，請貼轉址後的檔案網址"}
            return {"ok": False, "reason": "抓不到這個網址（HTTP %s）" % e.code}
        except Exception as e:
            return _fetch_failed(e, "抓不到這個網址")
    return _judge(ct, kind, size, source="伺服器回報")


def _stamp(t, comma=True):
    ms = int(round(t * 1000))
    h, ms = divmod(ms, 3600000)
    m, ms = divmod(ms, 60000)
    sec, ms = divmod(ms, 1000)
    return "%02d:%02d:%02d%s%03d" % (h, m, sec, "," if comma else ".", ms)


def build_captions(payload):
    """cues 兩種寫法都吃：
       {text, seconds}      —— 依序接龍（每顆一句，時間由鏡頭長度決定）
       {text, start, end}   —— 明確的絕對時間（一顆切多句、手動調整過的）
    ASR 端點沒有逐句時間戳，但每一鏡多長是我們自己決定的，所以邊界是準的。"""
    cues = payload.get("cues") or []
    if not isinstance(cues, list) or not cues:
        raise ApiError(400, "缺少 cues")
    fmt = (payload.get("format") or "srt").lower()
    if fmt not in ("srt", "vtt"):
        raise ApiError(400, "format 只支援 srt 或 vtt")

    timed, t = [], 0.0
    for c in cues:
        c = c or {}
        text = str(c.get("text") or "").strip()
        if c.get("start") is not None and c.get("end") is not None:
            a, b = float(c["start"]), float(c["end"])
            if b <= a:
                raise ApiError(400, "字幕的結束時間要大於開始時間：%.3f → %.3f" % (a, b))
            t = max(t, b)
        else:
            a = t
            b = t = t + (float(c.get("seconds") or 0) or 5.0)
        if text:
            timed.append((a, b, text))

    if not timed:
        raise ApiError(400, "cues 裡沒有任何文字")
    timed.sort(key=lambda x: (x[0], x[1]))

    lines = []
    for i, (a, b, text) in enumerate(timed, 1):
        sa, sb = _stamp(a, fmt == "srt"), _stamp(b, fmt == "srt")
        if fmt == "srt":
            lines.append("%d\n%s --> %s\n%s\n" % (i, sa, sb, text))
        else:
            lines.append("%s --> %s\n%s\n" % (sa, sb, text))
    body = ("WEBVTT\n\n" if fmt == "vtt" else "") + "\n".join(lines)
    return {"format": fmt, "cues": len(timed),
            "total_seconds": round(max(t, timed[-1][1]), 3), "body": body}


def group_models(catalog):
    """把平台目錄依 modality 分組，給介面的模型選單用。

    輸入是 console `/internal/video/catalog` 的回應（`{"models": [...]}`），
    **不是上游的 /models**。差別很重要：

      上游的      會變、可能沒有某個端點、id 是上游的（不能外洩）
      平台目錄的  一定回得出來、已經白牌、constraints 與 pricing 都在裡面

    所以這裡**沒有** V2 那套容錯（FALLBACK_GROUPS、caps 探測、
    「那一類上游沒給就用內建清單墊著」）。那套存在的理由是「上游會變」，
    而那個前提在這裡不成立——照搬會把一個不存在的問題的解法一起帶進來。

    不認得的 modality 收進 `other` 而不是丟掉：目錄多一種型別時，
    症狀要是「多一組沒人用的」而不是「東西不見了」。
    """
    models = (catalog or {}).get("models") or []
    groups = {"video": [], "image": [], "text": [], "audio": [], "other": []}
    meta = {}
    for m in models:
        if not isinstance(m, dict):
            continue
        mid = str(m.get("id") or "").strip()
        if not mid:
            continue
        kind = m.get("modality") if m.get("modality") in groups else "other"
        groups[kind].append(mid)
        # `from`／`to` 是平台目錄算好的售價區間（PublicCatalog::present()），介面的
        # priceTag() 只認這兩個欄位。少了它們的症狀不是壞掉，是**選單上沒有價格**，
        # 而測試站有——同一份 ui2.html，兩邊長得不一樣。`upstream_id` 刻意不帶：白牌。
        meta[mid] = {"label": m.get("label"), "desc": m.get("desc"),
                     "family": m.get("family"), "provider": m.get("provider"),
                     "constraints": m.get("constraints") or {},
                     "unit": m.get("unit"), "unit_label": m.get("unit_label"),
                     "from": m.get("from"), "to": m.get("to"), "multi_unit": m.get("multi_unit"),
                     "tiers": m.get("tiers"), "pricing_pending": bool(m.get("pricing_pending"))}
    return {**groups, "total": len(meta), "model_meta": meta}


# 計價單位 → 畫面上的「每 …」。照 console 的 lang/zh_TW/catalog.php（basis）抄；
# 圖片的 request 計的是張數（console 的 PublicCatalog 有同一條特例）。
UNIT_BASIS = {"video_seconds": "每秒", "input_tokens": "每百萬 token",
              "output_tokens": "每百萬 token", "request": "每次"}


def catalog_from_public(models):
    """把公開 API `/v2/models` 的回應轉成 `group_models()` 吃的形狀。

    2026-11-03（計畫 P4）：模型目錄不再問 console 的 `/internal/video/catalog`，
    改用付款方那把金鑰打公開 API。2026-11-05 起是 `/v2/models`（計畫 appletoken-v2_7100cb）：

        /v2/models                         這裡
        ref（provider/name）                id——送件、報價直接用它（/v2 不收裸名稱）
        family（頂層）                      family；/v1 時代在 constraints.family
        provider.label                     provider；同一個 family 有兩家以上時接在 label 後面
        description                        desc
        pricing.from／to／unit／components   from／to／unit／multi_unit
        pricing.from 是 null                pricing_pending

    **id 用 ref 不用 mdl_**：ref 一樣永久不變、一樣可以直接送，而且看得出模型名——
    duration_rule()、reference_limits()、ui2 的 modelCaps() 都靠名字判斷能力，
    拿不透明的 mdl_ 會讓那些判斷全部落到預設值（量產接續開發 11-05 提醒）。
    沒有 ref 的列（舊形狀的 /v1 回應）退回 id，讓舊的假上游與舊快取不至於整份消失。

    形狀不對就回空目錄（不是拋例外）：呼叫端要的是「選單空著」，不是 500。
    """
    rows = []
    data = models.get("data") if isinstance(models, dict) else None
    for m in data if isinstance(data, list) else []:
        if isinstance(m, dict) and (m.get("ref") or m.get("id")):
            rows.append(m)
    def fam(m):
        cons = m.get("constraints") if isinstance(m.get("constraints"), dict) else {}
        return m.get("family") or cons.get("family")
    def prov(m):
        p = m.get("provider")
        return (p.get("label") or p.get("id")) if isinstance(p, dict) else None
    makers = {}
    for m in rows:
        makers.setdefault(fam(m), set()).add(prov(m))
    out = []
    for m in rows:
        pr = m.get("pricing") if isinstance(m.get("pricing"), dict) else {}
        cons = m.get("constraints") if isinstance(m.get("constraints"), dict) else {}
        unit = pr.get("unit")
        label = UNIT_BASIS.get(unit)
        if unit == "request" and m.get("modality") == "image":
            label = "每張"
        name, who = m.get("label"), prov(m)
        if who and fam(m) and len(makers.get(fam(m)) or ()) > 1:
            name = "%s · %s" % (name or m.get("ref") or m.get("id"), who)
        out.append({
            "id": m.get("ref") or m["id"], "label": name, "desc": m.get("description"),
            "modality": m.get("modality"), "family": fam(m), "provider": who,
            "constraints": cons, "unit": unit, "unit_label": label,
            "from": pr.get("from"), "to": pr.get("to"),
            "multi_unit": bool(pr.get("components")),
            "pricing_pending": pr.get("from") is None,
        })
    return {"models": out}
