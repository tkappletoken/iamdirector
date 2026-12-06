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
MAX_SECONDS = 900
BPM_MIN, BPM_MAX = 60.0, 180.0
WORK_FPS = 50
TEMPO_SECONDS = 60

class SfxError(Exception):
    def __init__(self, code, msg):
        super().__init__(msg)
        self.code = code
        self.msg = msg

def on():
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
    return prefix.strip().strip("/") + "/" + os.path.basename(it["file"])

def cache_dir():
    return os.path.join(tempfile.gettempdir(), "studio-sfx-cache")

def catalog(remote=False):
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
    except OSError as e:
        sys.stderr.write("⚠ 音效暫存失敗：%s\n" % e)

def _remote(it, fetch):
    raw = _cached(it)
    if raw is not None:
        return raw
    try:
        raw = fetch(it)
    except Exception as e:
        sys.stderr.write("⚠ 音效 %s 從 S3 取不到：%s\n" % (it["id"], e))
        raise SfxError(404, "這個音效暫時無法使用")
    if raw is None or hashlib.sha256(raw).hexdigest() != it["sha256"]:
        raise SfxError(404, "這個音效暫時無法使用")
    _keep(it, raw)
    return raw

def read(sid, fetch=None):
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

def onsets_from_wav(raw, fps=50):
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
    xs = _check(onsets, fps)
    if fps != WORK_FPS:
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
        bpm = 60.0 * fps / lag
        s = ac.get(lag, 0.0) * math.exp(-0.5 * math.log2(bpm / 120.0) ** 2)
        if s > best:
            best, best_lag = s, lag
    if best_lag == 0:
        return {"bpm": 0, "beats": [], "strong": []}
    period = float(best_lag)
    y0, y1, y2 = ac.get(best_lag - 1), ac[best_lag], ac.get(best_lag + 1)
    if y0 is not None and y2 is not None and (y0 - 2 * y1 + y2) < 0:
        period += max(-0.5, min(0.5, 0.5 * (y0 - y2) / (y0 - 2 * y1 + y2)))
    best_ph, best_sum = 0, -1.0
    for ph in range(int(math.ceil(period))):
        s, t = 0.0, float(ph)
        while t < n:
            s += xs[int(t)]
            t += period
        if s > best_sum:
            best_sum, best_ph = s, ph
    win = max(1, int(period / 8))
    out, t = [], float(best_ph)
    while t < n:
        c = int(round(t))
        a, b = max(0, c - win), min(n - 1, c + win)
        k = max(range(a, b + 1), key=lambda j: xs[j])
        pos = k if xs[k] > 0 else c
        out.append(pos)
        t = pos + period
    if len(out) >= 2:
        period = (out[-1] - out[0]) / (len(out) - 1)
    grp = max(range(4), key=lambda g: sum(xs[out[i]] for i in range(g, len(out), 4)))
    secs = [round(p / fps, 3) for p in out]
    return {"bpm": round(60.0 * fps / period, 1) if period > 0 else 0,
            "beats": secs,
            "strong": list(range(grp, len(secs), 4))}

def snap(t, beat_times, tol):
    best = None
    for b in beat_times:
        if best is None or abs(b - t) < abs(best - t):
            best = b
    return best if best is not None and abs(best - t) <= tol else t
