"""音效庫與配樂對拍（LibTV P5，開關 STUDIO_SFX_LIBRARY，預設 off）。

網頁（studio_admin）與桌面本機模式（local/studio_local）import 同一份，只用標準庫。

* 音效清單在 sfx_library.json（每一支的來源網址、作者、授權都記在裡面，全部 CC0）。
  音檔本身**不進 git**：從 STUDIO_SFX_DIR 讀（沒設就用 repo 旁的 sfx_files/），
  scripts/fetch_sfx.py 照清單下載並核對 sha256。讀檔時再核一次 sha256，對不上就當沒有。
* 網頁版的音檔在 S3（全域規則：正式站的檔案放 S3）：studio_admin 在有 STUDIO_SFX_S3_PREFIX 與 bucket 時
  把 fetch 傳進 read()／catalog(remote=True)，這裡不 import 任何 S3 的東西（桌面版附的 Python 只有標準庫）。
  從 S3 取回的檔核過 sha256 後暫存在本機 cache_dir()，之後試聽與放上時間軸都讀暫存。
  本機模式不傳 fetch，走的是跟以前一模一樣的那條路。上傳用 scripts/upload_sfx_s3.py。
* 對拍：前端把配樂解碼成能量曲線（每秒 FPS 格的「起音強度」），這裡算出速度與每一拍的時間。
  算法只用標準庫：自相關找拍長 → 掃相位找第一拍 → 每拍在附近找最近的起音微調。
  WAV 可以直接用 onsets_from_wav() 算曲線（測試與沒有瀏覽器的場合用）。

關著時兩支伺服器都不放 manifest 的 sfx 欄、端點回 404：畫面與匯出一字不差。
"""
import array
import hashlib
import io
import json
import math
import os
import re
import sys
import tempfile
import wave

HERE = os.path.dirname(os.path.abspath(__file__))
MANIFEST = os.path.join(HERE, "sfx_library.json")

API = ("/api/sfx/file", "/api/sfx/place", "/api/sfx/beats")

CATEGORIES = (("ambience", "環境"), ("action", "動作"), ("transition", "轉場"), ("emotion", "情緒"))

ID = re.compile(r"^[a-z0-9][a-z0-9-]{0,40}$")
SHA = re.compile(r"^[0-9a-f]{64}$")

FPS_MIN, FPS_MAX = 20, 200
MAX_SECONDS = 900                      # 一段配樂最多算 15 分鐘
BPM_MIN, BPM_MAX = 60.0, 180.0
WORK_FPS = 50                          # 運算一律降到每秒 50 格：輸入的 fps 再高，工作量也不跟著漲
TEMPO_SECONDS = 60                     # 速度只用前 60 秒算自相關（O(n×拍長)）；逐拍追蹤是線性的，照舊跑整段


# 自動配音效的觸發詞（auto_edit 的「可用音效清單」裡每支的 cues）：動作文字出現這些詞才配那一支。
# 音效庫的標籤是給人搜尋用的，太寬（「街燈在玻璃上」會配到玻璃碎裂），所以另外列。只收動作與情緒類，
# id 一定要在 sfx_library.json（tests/test_auto_sfx.py 守）。這份是平台音效庫自己的；共用的 auto_edit 不寫死任何來源
CUES = {
    "door-open": ("推門", "推開門", "開門", "打開門", "推開店門"),
    "door-close": ("關門", "關上門", "甩上門"),
    "door-knock": ("敲門", "敲了敲門"),
    "running": ("奔跑", "跑步", "跑向", "跑過", "衝向"),
    "car-skid": ("急剎", "急煞", "緊急煞車"),
    "car-horn": ("按喇叭", "喇叭聲"),
    "bus-brake": ("公車剎車", "公車煞車", "公車停下"),
    "glass-break": ("打破玻璃", "玻璃碎", "摔碎", "打碎", "砸碎"),
    "punch": ("揮拳", "一拳", "出拳", "打了他"),
    "body-fall": ("跌倒", "摔倒", "倒在地", "倒地"),
    "page-turn": ("翻書", "翻頁", "翻開書"),
    "phone-vibrate": ("手機震動", "收到訊息", "訊息通知"),
    "phone-ring": ("電話響", "鈴聲響", "手機響"),
    "water-pour": ("倒水", "倒茶", "倒咖啡"),
    "light-switch": ("開燈", "關燈"),
    "camera-shutter": ("拍照", "按下快門"),
    "typing": ("打字", "敲鍵盤"),
    "heartbeat": ("心跳",),
    "gasp": ("倒抽一口氣", "驚呼"),
    "sigh": ("嘆氣", "嘆了口氣"),
    "ding": ("門鈴",),
    "applause": ("歡呼",),
    "cheer": ("鼓掌",),
}


def auto_items(items):
    """給 auto_edit.rough_cut 的可用音效清單：catalog 的 items 補上 CUES（沒列觸發詞的那幾支 cues 是空的＝不自動配）。"""
    return [dict(it, cues=list(CUES.get(it.get("id"), ()))) for it in items or ()]


class SfxError(Exception):
    def __init__(self, code, msg):
        super().__init__(msg)
        self.code = code
        self.msg = msg


def on():
    """STUDIO_SFX_LIBRARY=on 才開；其他值（含沒設）一律當 off。每次呼叫都重讀。"""
    return os.environ.get("STUDIO_SFX_LIBRARY", "off").strip().lower() == "on"


def files_dir():
    d = os.environ.get("STUDIO_SFX_DIR", "").strip()
    return d or os.path.join(HERE, "sfx_files")


def load_manifest(path=None):
    with open(path or MANIFEST, encoding="utf-8") as f:
        m = json.load(f)
    items = m.get("items") or []
    cats = {k for k, _ in CATEGORIES}
    seen = set()
    for it in items:
        if not ID.match(it.get("id") or "") or it["id"] in seen:
            raise ValueError("音效 id 不合法或重複：%r" % it.get("id"))
        seen.add(it["id"])
        if it.get("category") not in cats:
            raise ValueError("%s 的分類不合法" % it["id"])
        if not SHA.match(it.get("sha256") or ""):
            raise ValueError("%s 缺 sha256" % it["id"])
        if it.get("license") != "CC0-1.0":
            raise ValueError("%s 不是 CC0" % it["id"])
        for k in ("source_url", "license_url", "author", "file", "name"):
            if not it.get(k):
                raise ValueError("%s 缺 %s" % (it["id"], k))
    return m


_cache = {}


def _manifest():
    st = os.stat(MANIFEST)
    key = (st.st_mtime_ns, st.st_size)
    if _cache.get("key") != key:
        _cache["m"] = load_manifest()
        _cache["key"] = key
    return _cache["m"]


def _item(sid):
    if not isinstance(sid, str) or not ID.match(sid):
        return None
    for it in _manifest()["items"]:
        if it["id"] == sid:
            return it
    return None


def _path(it):
    return os.path.join(files_dir(), os.path.basename(it["file"]))


def s3_key(it, prefix):
    """S3 上的 key：<前綴>/<檔名>。上傳腳本與讀取用同一條。"""
    return prefix.strip().strip("/") + "/" + os.path.basename(it["file"])


def cache_dir():
    """從 S3 取回的音檔暫存在這裡，檔名是 sha256（內容定址，讀的時候照樣再核一次）。"""
    return os.path.join(tempfile.gettempdir(), "studio-sfx-cache")


def catalog(remote=False):
    """給畫面的清單（manifest 的 sfx 欄）：只放畫面用得到的欄位。檔案不在的那幾支不列。

    remote=True（網頁版走 S3）：不逐支去問 S3，整份清單都列；真的缺檔時 read() 回 404。"""
    out = []
    for it in _manifest()["items"]:
        if not remote and not os.path.isfile(_path(it)):
            continue
        out.append({"id": it["id"], "name": it["name"], "cat": it["category"],
                    "seconds": it["seconds"], "tags": it.get("tags") or [],
                    "author": it["author"], "source": it["source_url"]})
    return {"categories": [{"key": k, "label": v} for k, v in CATEGORIES], "items": out}


def _cached(it):
    try:
        with open(os.path.join(cache_dir(), it["sha256"]), "rb") as f:
            raw = f.read()
    except OSError:
        return None
    return raw if hashlib.sha256(raw).hexdigest() == it["sha256"] else None


def _keep(it, raw):
    d = cache_dir()
    try:
        os.makedirs(d, exist_ok=True)
        fd, tmp = tempfile.mkstemp(dir=d)
        with os.fdopen(fd, "wb") as f:
            f.write(raw)
        os.replace(tmp, os.path.join(d, it["sha256"]))
    except OSError as e:                                       # 暫存不了只是下次再取一次，不擋這一次
        sys.stderr.write("⚠ 音效暫存失敗：%s\n" % e)


def _remote(it, fetch):
    raw = _cached(it)
    if raw is not None:
        return raw
    try:
        raw = fetch(it)
    except Exception as e:                                     # noqa: BLE001
        sys.stderr.write("⚠ 音效 %s 從 S3 取不到：%s\n" % (it["id"], e))
        raise SfxError(404, "這個音效暫時無法使用")
    if raw is None or hashlib.sha256(raw).hexdigest() != it["sha256"]:
        raise SfxError(404, "這個音效暫時無法使用")
    _keep(it, raw)
    return raw


def read(sid, fetch=None):
    """回 (bytes, mime, item)；id 不認得、檔案不在、sha256 對不上一律 SfxError(404)。

    fetch（網頁版走 S3 時才給）：fetch(item) → bytes，沒有那個物件回 None。先看暫存，沒有才取。"""
    it = _item(sid)
    if it is None:
        raise SfxError(404, "找不到這個音效")
    if fetch is not None:
        return _remote(it, fetch), it.get("mime") or "audio/mpeg", it
    try:
        with open(_path(it), "rb") as f:
            raw = f.read()
    except OSError:
        raise SfxError(404, "這個音效暫時無法使用")
    if hashlib.sha256(raw).hexdigest() != it["sha256"]:
        raise SfxError(404, "這個音效暫時無法使用")
    return raw, it.get("mime") or "audio/mpeg", it


# ── 對拍 ─────────────────────────────────────────────────────────────


def onsets_from_wav(raw, fps=50):
    """16-bit PCM WAV → 起音強度曲線（每秒 fps 格）。只給測試與沒有瀏覽器解碼的場合用。"""
    with wave.open(io.BytesIO(raw)) as w:
        ch, width, rate, n = w.getnchannels(), w.getsampwidth(), w.getframerate(), w.getnframes()
        if width != 2:
            raise SfxError(400, "只收 16-bit 的 WAV")
        pcm = array.array("h", w.readframes(n))
    hop = max(1, int(rate // fps))
    energy = []
    step = hop * ch
    for i in range(0, len(pcm) - step + 1, step):
        seg = pcm[i:i + step]
        s = 0.0
        for v in seg:
            s += v * v
        energy.append(math.sqrt(s / len(seg)) / 32768.0)
    return onsets_from_energy(energy)


def onsets_from_energy(energy):
    """能量 → 起音強度：log 能量的正向差分。前端算的是同一件事（ui2 SFX-LIB 段）。"""
    out, prev = [], None
    for e in energy:
        v = math.log1p(1000.0 * max(0.0, e))
        out.append(0.0 if prev is None else max(0.0, v - prev))
        prev = v
    return out


def _check(onsets, fps):
    if not isinstance(fps, (int, float)) or isinstance(fps, bool) or not (FPS_MIN <= fps <= FPS_MAX):
        raise SfxError(400, "fps 要在 %d～%d 之間" % (FPS_MIN, FPS_MAX))
    if not isinstance(onsets, list) or not onsets:
        raise SfxError(400, "onsets 要是非空陣列")
    if len(onsets) > fps * MAX_SECONDS:
        raise SfxError(400, "配樂太長（最多 %d 分鐘）" % (MAX_SECONDS // 60))
    xs = []
    for v in onsets:
        if not isinstance(v, (int, float)) or isinstance(v, bool) or v != v or v in (float("inf"), float("-inf")):
            raise SfxError(400, "onsets 只能放數字")
        xs.append(max(0.0, float(v)))
    return xs


def beats(onsets, fps):
    """起音強度曲線 → {"bpm", "beats": [秒…], "strong": [重拍在 beats 的索引…]}。

    太短或幾乎沒有起音（例如一段長音）就回空的 beats：畫面不畫刻線、拖曳不吸附，不硬湊。"""
    xs = _check(onsets, fps)
    if fps != WORK_FPS:                 # 降（或升）到固定格數：每格取那段時間裡最大的起音
        m = max(1, int(len(xs) * WORK_FPS / fps))
        xs = [max(xs[int(i * fps / WORK_FPS):max(int(i * fps / WORK_FPS) + 1, int((i + 1) * fps / WORK_FPS))] or [0.0])
              for i in range(m)]
        fps = WORK_FPS
    n = len(xs)
    mean = sum(xs) / n
    if n < fps * 2 or mean <= 1e-9:
        return {"bpm": 0, "beats": [], "strong": []}
    w = min(n, fps * TEMPO_SECONDS)
    wm = sum(xs[:w]) / w
    x = [v - wm for v in xs[:w]]
    lo = max(1, int(round(fps * 60.0 / BPM_MAX)))
    hi = min(w // 2, int(round(fps * 60.0 / BPM_MIN)))
    if hi <= lo:
        return {"bpm": 0, "beats": [], "strong": []}
    ac = {}
    for lag in range(max(1, lo - 1), hi + 2):
        if lag >= w:
            break
        s = 0.0
        for i in range(w - lag):
            s += x[i] * x[i + lag]
        ac[lag] = s / (w - lag)
    best_lag, best = 0, 0.0
    for lag in range(lo, hi + 1):
        # 往 120 BPM 附近輕推一點：同一段音樂的半速／倍速分數接近時，選人比較會跟著打拍子的那個
        bpm = 60.0 * fps / lag
        s = ac.get(lag, 0.0) * math.exp(-0.5 * math.log2(bpm / 120.0) ** 2)
        if s > best:
            best, best_lag = s, lag
    if best_lag == 0:
        return {"bpm": 0, "beats": [], "strong": []}
    # 拍長取小數：自相關峰值兩側做拋物線內插。只取整數格的話，一格的誤差每拍累積，長一點的曲子會越對越偏
    period = float(best_lag)
    y0, y1, y2 = ac.get(best_lag - 1), ac[best_lag], ac.get(best_lag + 1)
    if y0 is not None and y2 is not None and (y0 - 2 * y1 + y2) < 0:
        period += max(-0.5, min(0.5, 0.5 * (y0 - y2) / (y0 - 2 * y1 + y2)))
    # 相位：哪個起點讓每一拍落點的起音總和最大
    best_ph, best_sum = 0, -1.0
    for ph in range(int(math.ceil(period))):
        s, t = 0.0, float(ph)
        while t < n:
            s += xs[int(t)]
            t += period
        if s > best_sum:
            best_sum, best_ph = s, ph
    # 每一拍在 ±1/8 拍長內找最近的起音峰微調（真的鼓點常常不在格子上）
    win = max(1, int(period / 8))
    out, t = [], float(best_ph)
    while t < n:
        c = int(round(t))
        a, b = max(0, c - win), min(n - 1, c + win)
        k = max(range(a, b + 1), key=lambda j: xs[j])
        pos = k if xs[k] > 0 else c
        out.append(pos)
        t = pos + period
    # 拍長用實際落點重新估：平均間隔
    if len(out) >= 2:
        period = (out[-1] - out[0]) / (len(out) - 1)
    # 重拍：四拍一組，哪一組相位的起音總和最大，那組就是每小節第一拍
    grp = max(range(4), key=lambda g: sum(xs[out[i]] for i in range(g, len(out), 4)))
    secs = [round(p / fps, 3) for p in out]
    return {"bpm": round(60.0 * fps / period, 1) if period > 0 else 0,
            "beats": secs,
            "strong": list(range(grp, len(secs), 4))}


def snap(t, beat_times, tol):
    """給測試與伺服器端用的同一條規則（前端 ui2 SFX-LIB 段照這個寫）：
    離 t 最近的一拍在 tol 秒內就回那一拍，否則原樣。"""
    best = None
    for b in beat_times:
        if best is None or abs(b - t) < abs(best - t):
            best = b
    return best if best is not None and abs(best - t) <= tol else t
