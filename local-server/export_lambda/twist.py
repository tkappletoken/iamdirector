"""反轉點偵測＋字卡／特效時間解析（P2，2026-11-19）。

迷因短片是「前段安靜 → 第 N 秒暴走」：模型不會準時在提示詞寫的秒數演出（「寵物照的真相」提示詞寫第 8 秒，
實際約 9.67 秒），字卡要對齊畫面真的變的那一刻。

**不用 scene score**（scdet／select scene）：2026-11-19 拿那支真片實測，scene score 最高的是 8.46–8.62 秒的
相機閃光（亮度突跳），不是暴走。暴走是**動作量**變大、不是剪接。這裡量的是影格差分：
    scale=180:-2,format=gray,tblend=all_mode=difference,signalstats → 每一格的 YAVG＝跟上一格的平均差（動作量）
    scale=180:-2,format=gray,signalstats                              → 每一格的平均亮度（認閃光）
規則：
    閃光   亮度跟前 0.3 秒的中位數差 > 12、而且 0.6 秒內回到原本的亮度附近（短暫）→ 那一格起 0.45 秒不算
    基準   前 40% 的動作量中位數
    門檻   max(5 × 基準, 基準 + 2.0)
    反轉   動作量（平滑 0.33 秒）過門檻、之後 1 秒（扣掉閃光）都在門檻的 7 成以上的第一格，往回補半個平滑窗
真片實測 9.585 秒（驗收 9.5–9.8；36 組參數掃過都在 9.46–9.59）。scale／format／tblend／signalstats 都是
libavfilter 的基本濾鏡，桌面版附的 LGPL ffmpeg 也有。

v2（2026-11-19 第一批真片，預設）：v1 的門檻是「基準的 5 倍」，微動作的反轉（m03：0.3 → 0.9）過不了，
基準高的片（m02 前段在下雨）也過不了。v2 改成看**相對變化**：
    候選   每一格比較前 2 秒與後 1 秒的動作量中位數：(後+0.15)/(前+0.15)，加上亮度的持續變化（換場、開燈）
           每 10 灰階 +1 分；1.5 秒內只留最高分那一格。分數 ≥ 2.2 才算候選，最多回 3 個
    選哪一個  分數達到最高分一半的候選裡**最早**的那一個（m02：後面 12 秒還有一段更大的暴走，但反轉在 5 秒）
    定時間   那段上升裡，平滑後的動作量第一次到「基準＋0.7 ×（之後 3 秒的峰值−基準）」與「基準 × 8＋0.5」
           較低者的那一格，往回補半個平滑窗。大動作（m01 一下子 0.3 → 10）在前段就到；微動作（m03）要到七成
    把握   選中的那一個分數 ≥ 2.5 才填 at；不到就 at=None，但 candidates 照樣給（畫面把 ▼ 放在第一個、標「候選，請確認」）
第一批真片（人工量）：m01 8.0 → 8.38、m02 t2 5.5–6 → 5.09、m03 9.5 → 9.04（候選）、m04 t2 11.5 → 11.92，
寵物照 9.67 → 9.67。m04 對 0.7 這個比例最敏感：它是先走（10.3 秒）再跳（11.5 秒），0.6 會抓到走、0.8 會到 12.0。
TWIST_ALGO=v1|v2 切換（預設 v2）；v2 丟例外自動退回 v1（回應的 algo 寫實際用的那一個）。

這支在 Lambda 包裡（export_lambda/），也給本機模式（studio_local 把 export_lambda 放進 sys.path）。只用標準庫。
"""
import os
import re
import statistics
import subprocess
import tempfile

FLASH_DELTA = 12.0
FLASH_HOLD = 0.45
FLASH_BACK = 0.6
SMOOTH = 0.33
SUSTAIN = 1.0
MULT, ADD = 5.0, 2.0
TIME_EXPR = re.compile(r"^(twist|end)([+-]\d{1,2}(\.\d{1,3})?)?$")


class TwistError(Exception):
    pass


def _series(path):
    t, out = None, []
    with open(path, encoding="utf-8", errors="replace") as f:
        for line in f:
            a = re.search(r"pts_time:([0-9.]+)", line)
            if a:
                t = float(a.group(1))
            b = re.search(r"YAVG=([0-9.]+)", line)
            if b and t is not None:
                out.append((t, float(b.group(1))))
    return out


def _measure(ffmpeg, src, vf, work, name, env=None):
    meta = os.path.join(work, name)
    # metadata=print 的 file 參數：路徑放在自己建的暫存資料夾裡（沒有冒號、引號），不用跳脫
    cmd = [ffmpeg, "-nostdin", "-hide_banner", "-loglevel", "error", "-i", src, "-an",
           "-vf", vf + ",metadata=print:key=lavfi.signalstats.YAVG:file=" + meta, "-f", "null", "-"]
    r = subprocess.run(cmd, capture_output=True, timeout=300, env=env, stdin=subprocess.DEVNULL)
    if r.returncode != 0:
        raise TwistError("量不到畫面變化（ffmpeg 失敗）：%s" % r.stderr.decode("utf-8", "replace")[-300:])
    return _series(meta)


def analyse(motion, luma):
    """motion／luma：[(秒, 值)]。回 {"at": 秒或 None, "flash": [起, 迄] 或 None, "base", "threshold"}。"""
    if len(motion) < 10:
        return {"at": None, "flash": None, "base": None, "threshold": None}
    ts = [t for t, _ in motion]
    mv = [v for _, v in motion]
    span = ts[-1] - ts[0]
    fps = (len(ts) - 1) / span if span > 0 else 24.0
    lum = dict(luma)
    lv = [lum.get(t, lum.get(round(t, 6), 0.0)) for t in ts]
    flash = [False] * len(ts)
    k = max(1, int(fps * 0.3))
    hold = max(1, int(fps * FLASH_HOLD))
    back = max(1, int(fps * FLASH_BACK))
    for i in range(len(ts)):
        ref = statistics.median(lv[max(0, i - k):i] or [lv[i]])
        # 閃光是**短暫**的亮度突跳：0.6 秒內要回到原本的亮度附近。畫面整個換掉（暴走、換場）不會回去，不算閃光
        if abs(lv[i] - ref) > FLASH_DELTA and any(abs(lv[j] - ref) <= FLASH_DELTA for j in range(i + 1, min(len(ts), i + back + 1))):
            for j in range(i, min(len(ts), i + hold)):
                flash[j] = True
    w = max(1, int(fps * SMOOTH))
    sm = [statistics.mean(mv[max(0, i - w + 1):i + 1]) for i in range(len(mv))]
    base = statistics.median(mv[:max(1, int(len(mv) * 0.4))])
    thr = max(base * MULT, base + ADD)
    win = max(1, int(fps * SUSTAIN))
    at = None
    for i in range(len(ts)):
        if flash[i] or sm[i] < thr:
            continue
        seg = [sm[j] for j in range(i, min(len(ts), i + win)) if not flash[j]]
        if len(seg) >= win * 0.8 and min(seg) >= thr * 0.7:
            at = round(max(0.0, ts[i] - SMOOTH / 2), 3)
            break
    fl = [ts[i] for i in range(len(ts)) if flash[i]]
    return {"at": at, "flash": [round(fl[0], 3), round(fl[-1], 3)] if fl else None,
            "base": round(base, 3), "threshold": round(thr, 3)}


# v2 的參數（第一批真片＋寵物照調的，見檔頭）
V2_PRE, V2_POST, V2_EPS = 2.0, 1.0, 0.15
V2_MIN, V2_CONF, V2_LUMA = 2.2, 2.5, 0.1
V2_FRAC, V2_PEAKWIN, V2_K, V2_KADD = 0.7, 3.0, 8.0, 0.5
V2_EARLY, V2_GAP, V2_MAX = 0.5, 1.5, 3


def _flash_mask(ts, lv, fps):
    flash = [False] * len(ts)
    k = max(1, int(fps * 0.3))
    hold = max(1, int(fps * FLASH_HOLD))
    back = max(1, int(fps * FLASH_BACK))
    for i in range(len(ts)):
        ref = statistics.median(lv[max(0, i - k):i] or [lv[i]])
        if abs(lv[i] - ref) > FLASH_DELTA and any(abs(lv[j] - ref) <= FLASH_DELTA for j in range(i + 1, min(len(ts), i + back + 1))):
            for j in range(i, min(len(ts), i + hold)):
                flash[j] = True
    return flash


def analyse_v2(motion, luma):
    """motion／luma：[(秒, 值)]。回 {"at", "candidates": [{"t", "score"}…]（最多 3 個，第一個＝選中的）, "flash", "algo"}。"""
    out = {"at": None, "candidates": [], "flash": None, "algo": "v2"}
    if len(motion) < 10:
        return out
    ts = [t for t, _ in motion]
    mv = [v for _, v in motion]
    span = ts[-1] - ts[0]
    fps = (len(ts) - 1) / span if span > 0 else 24.0
    lum = dict(luma)
    lv = [lum.get(t, lum.get(round(t, 6), 0.0)) for t in ts]
    flash = _flash_mask(ts, lv, fps)
    n = len(ts)
    w = max(1, int(fps * SMOOTH))
    sm = [statistics.mean(mv[max(0, i - w + 1):i + 1]) for i in range(n)]
    pre_n, post_n, pk_n = int(fps * V2_PRE), int(fps * V2_POST), int(fps * V2_PEAKWIN)
    cands = []
    for i in range(int(fps * 1.0), n - post_n):
        if flash[i]:
            continue
        pre = [j for j in range(max(0, i - pre_n), i) if not flash[j]]
        post = [j for j in range(i, i + post_n) if not flash[j]]
        if len(pre) < pre_n * 0.4 or len(post) < post_n * 0.6:
            continue
        a = statistics.median([sm[j] for j in pre])
        b = statistics.median([sm[j] for j in post])
        shift = abs(statistics.median([lv[j] for j in post]) - statistics.median([lv[j] for j in pre]))
        score = (b + V2_EPS) / (a + V2_EPS) + V2_LUMA * shift
        if score >= V2_MIN:
            cands.append((i, score, a))
    picks = []
    for c in sorted(cands, key=lambda c: -c[1]):
        if all(abs(ts[c[0]] - ts[p[0]]) > V2_GAP for p in picks):
            picks.append(c)

    def onset(i, base):
        peak = max([sm[j] for j in range(i, min(n, i + pk_n)) if not flash[j]] or [sm[i]])
        lvl = min(base + V2_FRAC * (peak - base), base * V2_K + V2_KADD)
        for j in range(max(0, i - int(fps)), min(n, i + pk_n)):
            if not flash[j] and sm[j] >= lvl:
                return round(max(0.0, ts[j] - SMOOTH / 2), 3)
        return round(ts[i], 3)
    if picks:
        top = picks[0][1]
        chosen = min((p for p in picks if p[1] >= V2_EARLY * top), key=lambda p: p[0])
        rest = [p for p in picks if p is not chosen][:V2_MAX - 1]
        out["candidates"] = [{"t": onset(p[0], p[2]), "score": round(p[1], 2)} for p in [chosen] + rest]
        if chosen[1] >= V2_CONF:
            out["at"] = out["candidates"][0]["t"]
    fl = [ts[i] for i in range(n) if flash[i]]
    out["flash"] = [round(fl[0], 3), round(fl[-1], 3)] if fl else None
    return out


def algo_of(env=None):
    v = str(((env or {}).get("TWIST_ALGO") if env else None) or os.environ.get("TWIST_ALGO") or "v2").strip().lower()
    return v if v in ("v1", "v2") else "v2"


def detect(ffmpeg, src, env=None, algo=None):
    """一支影片的反轉點。v2（預設）：{at, candidates, flash, algo}；沒把握時 at=None、candidates 照樣給。
    v1：舊的演算法（at 或 None）。TWIST_ALGO=v1|v2 切換；v2 丟例外自動退回 v1。"""
    with tempfile.TemporaryDirectory(prefix="twist-") as work:
        motion = _measure(ffmpeg, src, "scale=180:-2,format=gray,tblend=all_mode=difference,signalstats", work, "m.txt", env)
        luma = _measure(ffmpeg, src, "scale=180:-2,format=gray,signalstats", work, "l.txt", env)
    return analyse_by(motion, luma, algo or algo_of(env))


def analyse_by(motion, luma, algo="v2"):
    if algo == "v2":
        try:
            return analyse_v2(motion, luma)
        except Exception as e:                                 # noqa: BLE001 —— v2 壞了也不能讓匯出跟著壞
            got = analyse(motion, luma)
            return dict(got, algo="v1", fallback="v2 失敗（%s），改用 v1" % type(e).__name__,
                        candidates=[{"t": got["at"], "score": None}] if got["at"] is not None else [])
    got = analyse(motion, luma)
    return dict(got, algo="v1", candidates=[{"t": got["at"], "score": None}] if got["at"] is not None else [])


def resolve(v, twist, total):
    """字卡／特效的時間：數字、'twist'、'twist+0.3'、'twist-1'、'end'、'end-2' → 絕對秒數（夾在 0–total）。
    用到 twist 卻沒有反轉點 → TwistError（呼叫端要請人手動指定 twist.at，不亂猜）。"""
    if isinstance(v, bool):
        raise TwistError("時間要是數字或 twist／end 的相對寫法")
    if isinstance(v, (int, float)):
        x = float(v)
    else:
        m = TIME_EXPR.match(str(v or ""))
        if not m:
            raise TwistError("時間要是數字或 twist／end 的相對寫法（例如 twist+0.3）：%r" % (v,))
        if m.group(1) == "twist":
            if twist is None:
                raise TwistError("找不到反轉點：請手動指定 twist.at（第幾秒）")
            x = float(twist)
        else:
            x = float(total)
        x += float(m.group(2) or 0)
    return round(min(max(0.0, x), float(total)), 3)


CAPTION_MAX, EFFECT_MAX, CAPTION_TEXT_MAX = 20, 10, 40
POSITIONS, STYLES, SIZES = ("top", "middle", "bottom"), ("meme", "memebox"), ("l", "xl", "xxl")


def _time(v, name):
    if isinstance(v, bool):
        raise TwistError("%s 要是數字或 twist／end 的相對寫法" % name)
    if isinstance(v, (int, float)):
        if v != v or not 0 <= v <= 30 * 60:
            raise TwistError("%s 超出範圍" % name)
        return round(float(v), 3)
    if isinstance(v, str) and TIME_EXPR.match(v):
        return v
    raise TwistError("%s 要是數字或 twist／end 的相對寫法（例如 twist+0.3）" % name)


def clean_meme(spec):
    """匯出規格裡的迷因欄位（captions／effects／twist）→ 整理過的那三個欄位。不合法拋 TwistError。
    export_spec.normalize（網頁版收請求時）與 render.validate（Lambda／本機執行前）都呼叫這一支，規則只有一份。"""
    caps = spec.get("captions") or []
    effs = spec.get("effects") or []
    tw = spec.get("twist") or {}
    if not isinstance(caps, list) or len(caps) > CAPTION_MAX:
        raise TwistError("captions 要是陣列，最多 %d 段（要無字版請用 captions:\"none\"）" % CAPTION_MAX)
    if not isinstance(effs, list) or len(effs) > EFFECT_MAX:
        raise TwistError("effects 要是陣列，最多 %d 個" % EFFECT_MAX)
    if not isinstance(tw, dict) or any(k not in ("auto", "at", "hint") for k in tw):
        raise TwistError("twist 只收 auto／at／hint")
    out_c = []
    for i, q in enumerate(caps, 1):
        if not isinstance(q, dict):
            raise TwistError("第 %d 段字卡要是物件" % i)
        text = q.get("text")
        if not isinstance(text, str) or not text.strip() or len(text.strip()) > CAPTION_TEXT_MAX:
            raise TwistError("第 %d 段字卡的文字要有 1–%d 字" % (i, CAPTION_TEXT_MAX))
        pos = q.get("pos", "top")
        if isinstance(pos, dict):
            y = pos.get("y")
            if set(pos) != {"y"} or isinstance(y, bool) or not isinstance(y, (int, float)) or not 0 <= y <= 1:
                raise TwistError("第 %d 段字卡的 pos 要是 top／middle／bottom 或 {y: 0–1}" % i)
            pos = {"y": round(float(y), 3)}
        elif pos not in POSITIONS:
            raise TwistError("第 %d 段字卡的 pos 要是 top／middle／bottom 或 {y: 0–1}" % i)
        style, size = q.get("style", "meme"), q.get("size", "l")
        if style not in STYLES or size not in SIZES:
            raise TwistError("第 %d 段字卡的 style 要是 meme／memebox、size 要是 l／xl／xxl" % i)
        out_c.append({"text": text.strip(), "start": _time(q.get("start", 0), "第 %d 段字卡的開始" % i),
                      "end": _time(q.get("end", "end"), "第 %d 段字卡的結束" % i), "pos": pos, "style": style, "size": size})
    out_e = []
    for i, e in enumerate(effs, 1):
        if not isinstance(e, dict) or e.get("type") != "white_flash":
            raise TwistError("第 %d 個特效只支援 white_flash" % i)
        out_e.append({"type": "white_flash", "start": _time(e.get("start"), "第 %d 個特效的開始" % i),
                      "end": _time(e.get("end"), "第 %d 個特效的結束" % i)})
    out_t = {}
    if tw.get("auto") is True:
        out_t["auto"] = True
    if tw.get("at") is not None:
        out_t["at"] = _time(tw["at"], "twist.at")
        if not isinstance(out_t["at"], float):
            raise TwistError("twist.at 要是秒數")
    if tw.get("hint") is not None:
        out_t["hint"] = _time(tw["hint"], "twist.hint")
    return {"captions": out_c, "effects": out_e, "twist": out_t}
