"""投稿包的共用層：規格表、mp4／圖片探測、每集事實、AI 使用說明、規格檢查表、請求驗證、作品資料文字、zip 內容。

網頁版（pitch_package.py：S3、資料庫、背景 worker）與桌面本機模式（local/local_pitch.py：本機檔案）共用這一份，
**只用標準庫**（桌面版附的 Python 沒有第三方套件）。這裡不碰 S3、資料庫、檔案系統：
來源（讀片、開片）、生成紀錄、zip 寫到哪裡都由呼叫端交進來。
2026-12-17 從 pitch_package.py 原樣搬出（行為不變），桌面本機投稿包用同一份。
"""
import datetime
import json
import re
import time
import zipfile

import export_spec

UUID = re.compile(r"^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$")
REF = re.compile(r"^[A-Za-z0-9_.:-]{1,128}$")
KINDS = ("export", "video")
MAX_EPISODES = 200
LANGS = re.compile(r"^[A-Za-z]{2,3}(-[A-Za-z0-9]{2,8}){0,2}$")      # BCP 47 的常見形狀：zh-Hant-TW、ja、en-US
MAX_GENRES, GENRE_MAX = 10, 20
LIKENESS = ("none", "consented")
COVER_TYPES = ("image/jpeg", "image/png")
COVER_MAX = 10 * 1024 * 1024
READ_CHUNK = 1024 * 1024
MOOV_MAX = 32 * 1024 * 1024
ASSET = export_spec.ASSET              # 封面素材 id（跟 s3_originals.ASSET 同一個形狀）


class PitchError(Exception):
    def __init__(self, code, msg):
        super().__init__(msg)
        self.code, self.msg = code, msg


def _nolog(msg):
    pass


# ───────────────────────────────────────────── 各平台投稿規格（出處：plan_30a53d 第三、四節）
#
# 只放報告裡查得到的數字；查不到的平台照實寫「官方規格查不到」，檢查表對它只做「直式」這種
# 報告裡明寫的項目，其他一律 unknown，不猜。「本站建議」那一列是本站自己的建議值，畫面與檢查表都標明。

def _p(pid, name, source, episode_seconds=None, min_episodes=None, aspects=None, note=""):
    return {"id": pid, "name": name, "source": source, "episode_seconds": episode_seconds,
            "min_episodes": min_episodes, "aspects": aspects, "note": note}


PLATFORMS = (
    _p("bump", "BUMP（日本）", "BUMP Creative Challenge 比賽條件（調查報告 plan_30a53d 第三節）",
       episode_seconds=(60, 180), min_episodes=25, aspects=None,
       note="比賽條件：每集約 1～3 分鐘、25 集以上，直式橫式都可；是否為常設投稿要求待商務確認"),
    _p("iqiyi", "愛奇藝微短劇", "2022 舊規（界面新聞 11924326），現在是否沿用不確定",
       episode_seconds=(120, 900), note="舊規單集 2～15 分鐘；2026-02 起改收入分帳，規格未見新版"),
    _p("holywater", "Holywater（My Drama／My Muse）", "Holywater 公開資料（直式）",
       aspects=("9:16",), note="只確定是直式；其他規格查不到"),
    _p("fb_reels", "Facebook Reels", "Meta Reels Publishing API 文件",
       episode_seconds=(3, 90), aspects=("9:16",), note="9:16、3～90 秒"),
    _p("tiktok", "TikTok", "TikTok Content Posting API 文件（範例上限）",
       episode_seconds=(1, 300), note="文件範例上限 300 秒"),
    _p("dramabox", "DramaBox／ReelShort／ShortMax", "官方規格查不到（報告第三節）",
       note="官方投稿規格查不到，只能洽談時取得；檢查表不判定"),
)
SITE_ADVICE = {"min_short_side": 1080, "cover_aspects": ("3:4", "9:16"), "cover_min_short_side": 720}


def platforms():
    return {"platforms": [dict(p, episode_seconds=list(p["episode_seconds"]) if p["episode_seconds"] else None,
                               aspects=list(p["aspects"]) if p["aspects"] else None) for p in PLATFORMS],
            "site_advice": dict(SITE_ADVICE, cover_aspects=list(SITE_ADVICE["cover_aspects"])),
            "report": "plan_30a53d（2026-11-13 短劇平台與一鍵上架調查）"}


# ───────────────────────────────────────────── 比例

_RATIOS = (("9:16", 9 / 16), ("3:4", 3 / 4), ("1:1", 1.0), ("4:3", 4 / 3), ("16:9", 16 / 9), ("21:9", 21 / 9))


def aspect_of(w, h):
    """寬高 → 最接近的標準比例（差 2% 以內）；對不上回 'W:H' 原樣。"""
    if not w or not h:
        return None
    r = w / h
    for name, v in _RATIOS:
        if abs(r - v) / v <= 0.02:
            return name
    return "%d:%d" % (w, h)


# ───────────────────────────────────────────── mp4 探測（只讀 moov，不讀整支）

def _box_header(buf, off):
    size = int.from_bytes(buf[off:off + 4], "big")
    typ = buf[off + 4:off + 8].decode("latin-1")
    hdr = 8
    if size == 1:
        size = int.from_bytes(buf[off + 8:off + 16], "big")
        hdr = 16
    return size, typ, hdr


def _parse_moov(moov):
    """moov 內容（不含 moov 自己的表頭）→ (秒數, 寬, 高)。"""
    seconds, w, h = None, None, None

    def walk(buf, start, end):
        nonlocal seconds, w, h
        off = start
        while off + 8 <= end:
            size, typ, hdr = _box_header(buf, off)
            if size == 0:
                size = end - off
            if size < hdr or off + size > end:
                return
            body = off + hdr
            if typ == "mvhd" and seconds is None:
                ver = buf[body]
                if ver == 1:
                    ts = int.from_bytes(buf[body + 20:body + 24], "big")
                    du = int.from_bytes(buf[body + 24:body + 32], "big")
                else:
                    ts = int.from_bytes(buf[body + 12:body + 16], "big")
                    du = int.from_bytes(buf[body + 16:body + 20], "big")
                if ts:
                    seconds = du / ts
            elif typ == "tkhd" and w is None:
                at = body + (88 if buf[body] == 1 else 76)
                tw = int.from_bytes(buf[at:at + 4], "big") >> 16
                th = int.from_bytes(buf[at + 4:at + 8], "big") >> 16
                if tw and th:
                    w, h = tw, th
            elif typ in ("trak",):
                walk(buf, body, off + size)
            off += size

    walk(moov, 0, len(moov))
    return seconds, w, h


def probe_mp4(read, size):
    """read(start, end) → 位元組（含 end）。走頂層 box 找 moov，只讀 moov。

    回 {"seconds", "width", "height"}；不是 mp4 或讀不到 moov 回 None。"""
    off = 0
    while off + 8 <= size:
        head = read(off, min(size - 1, off + 15))
        if len(head) < 8:
            return None
        bsize, typ, hdr = _box_header(head, 0)
        if bsize == 0:
            bsize = size - off
        if bsize < hdr:
            return None
        if typ == "moov":
            if bsize > MOOV_MAX:
                return None
            moov = read(off + hdr, off + bsize - 1)
            s, w, h = _parse_moov(moov)
            return {"seconds": round(s, 3) if s is not None else None, "width": w, "height": h}
        off += bsize
    return None


def image_size(raw):
    """PNG／JPEG 的寬高（只讀表頭）；認不得回 (None, None)。"""
    if raw[:8] == b"\x89PNG\r\n\x1a\n" and len(raw) >= 24:
        return int.from_bytes(raw[16:20], "big"), int.from_bytes(raw[20:24], "big")
    if raw[:3] == b"\xff\xd8\xff":
        i = 2
        while i + 9 < len(raw):
            if raw[i] != 0xFF:
                i += 1
                continue
            marker = raw[i + 1]
            if marker in (0xD8, 0x01) or 0xD0 <= marker <= 0xD7:
                i += 2
                continue
            seg = int.from_bytes(raw[i + 2:i + 4], "big")
            if marker in (0xC0, 0xC1, 0xC2, 0xC3, 0xC5, 0xC6, 0xC7, 0xC9, 0xCA, 0xCB, 0xCD, 0xCE, 0xCF):
                return int.from_bytes(raw[i + 7:i + 9], "big"), int.from_bytes(raw[i + 5:i + 7], "big")
            i += 2 + seg
    return None, None


def _read_all(f, want, chunk=None):
    out = bytearray()
    while len(out) < want:
        b = f.read(min(chunk or READ_CHUNK, want - len(out)))
        if not b:
            break
        out += b
    return bytes(out)


# ───────────────────────────────────────────── 每集事實

def _episodes_arg(v):
    if not isinstance(v, list) or not v:
        raise PitchError(400, "至少要有一集")
    if len(v) > MAX_EPISODES:
        raise PitchError(400, "最多 %d 集" % MAX_EPISODES)
    out, seen = [], set()
    for i, e in enumerate(v, 1):
        if not isinstance(e, dict) or e.get("kind") not in KINDS or not isinstance(e.get("ref"), str) \
                or not REF.match(e["ref"]):
            raise PitchError(400, "第 %d 集的來源不合法（kind 只收 export／video）" % i)
        if set(e) - {"kind", "ref"}:
            raise PitchError(400, "第 %d 集只收 kind、ref" % i)
        key = (e["kind"], e["ref"])
        if key in seen:
            raise PitchError(400, "第 %d 集跟前面重複" % i)
        seen.add(key)
        out.append({"kind": e["kind"], "ref": e["ref"]})
    return out


def _srt_time(t):
    ms = int(round(float(t) * 1000))
    return "%02d:%02d:%02d,%03d" % (ms // 3600000, ms // 60000 % 60, ms // 1000 % 60, ms % 1000)


def srt_from_cues(cues):
    out = []
    for i, q in enumerate(cues or [], 1):
        out.append("%d\n%s --> %s\n%s\n" % (i, _srt_time(q["start"]), _srt_time(q["end"]), q["text"]))
    return "\n".join(out).encode("utf-8") if out else None


def episode_facts_with(sources, uid, episodes, log=None):
    """sources＝{kind: 來源（probe／read）}。→ [{n, kind, ref, size, seconds, width, height, aspect, srt, srt_from, spec}]。別人的 ref 在這裡就 404。"""
    facts = []
    for n, e in enumerate(episodes, 1):
        src = sources[e["kind"]]
        info = src.probe(uid, e["ref"])
        size = int(info["size"] or 0)
        if size <= 0:
            raise PitchError(404, "第 %d 集的成品檔是空的" % n)
        got = None
        try:
            got = probe_mp4(lambda a, b, s=src, r=e["ref"]: s.read(uid, r, a, b), size)
        except PitchError:
            raise
        except Exception as ex:                                 # noqa: BLE001
            (log or _nolog)("第 %d 集讀 moov 失敗：%s" % (n, type(ex).__name__))
        got = got or {}
        seconds = got.get("seconds")
        if seconds is None and info.get("duration") is not None:
            seconds = float(info["duration"])
        srt, srt_from = info.get("srt"), ("export" if info.get("srt") else None)
        spec = info.get("spec") or None
        if srt is None and spec:
            srt = srt_from_cues(((spec.get("subtitles") or {}).get("cues")) or [])
            srt_from = "cues" if srt else None
        facts.append({"n": n, "kind": e["kind"], "ref": e["ref"], "size": size,
                      "seconds": round(seconds, 2) if seconds is not None else None,
                      "width": got.get("width"), "height": got.get("height"),
                      "aspect": aspect_of(got.get("width"), got.get("height")),
                      "title": info.get("title") or "", "srt": srt, "srt_from": srt_from, "spec": spec})
    return facts


# ───────────────────────────────────────────── AI 使用說明（只從紀錄）

def ai_segments(facts):
    """每集的生成片段 → (segs, 對不到模型的音訊段數)。匯出＝spec.video[]；成片＝那一支本身。"""
    segs, audio_unmapped = [], 0
    for f in facts:
        if f["kind"] == "export":
            spec = f.get("spec") or {}
            for v in spec.get("video") or []:
                if isinstance(v, dict) and isinstance(v.get("job"), str):
                    segs.append({"episode": f["n"], "job": v["job"], "model": v.get("model"), "from": "spec"})
            audio_unmapped += sum(1 for a in spec.get("audio") or [] if isinstance(a, dict) and a.get("from") == "audio")
        else:
            segs.append({"episode": f["n"], "job": f["ref"], "model": None, "from": "archive"})
    return segs, audio_unmapped


def ai_usage_from(uid, segs, audio_unmapped, charges, model_of, log=None):
    """片段＋生成紀錄 → {"stages", "segments", "notes", "source"}。

    charges：{job: (種類, 付款方, 時間)}（呼叫端只查本人的紀錄）；model_of(uid, job, 付款方) → 模型名或 None。"""
    for s in segs:
        ch = charges.get(s["job"])
        if s["model"] is None and model_of and ch:          # 只為有本人生成紀錄的那一段去問上游
            try:
                m = model_of(uid, s["job"], ch[1])
            except Exception as e:                              # noqa: BLE001
                (log or _nolog)("查模型失敗：%s" % type(e).__name__)
                m = None
            if isinstance(m, str) and export_spec.MODEL.match(m):
                s["model"] = m
        s["kind"] = ch[0] if ch else None
        s["payer"] = ch[1] if ch else None
        s["generated_at"] = (ch[2] if isinstance(ch[2], str) else ch[2].isoformat()) if ch and ch[2] else None
        s["recorded"] = bool(ch)
    by_model = {}
    for s in segs:
        by_model.setdefault(s["model"] or "（紀錄查不到模型）", []).append(s)
    stages = [{"stage": "影片生成", "model": m, "segments": len(v),
               "episodes": sorted({x["episode"] for x in v})} for m, v in sorted(by_model.items())]
    notes = ["剪輯、字幕、拼接、片頭片尾字卡：iamdirector 匯出（非生成式處理）"]
    if audio_unmapped:
        notes.append("配音／配樂或上傳的音檔共 %d 段：本站紀錄對不到模型，請人工補充" % audio_unmapped)
    missing = sorted({s["job"] for s in segs if not s["recorded"]})
    if missing:
        notes.append("有 %d 段在本站沒有生成紀錄（可能是匯入或自帶的影片），模型以上游紀錄為準" % len(missing))
    return {"stages": stages, "segments": segs, "notes": notes,
            "source": "generation_charges＋匯出規格（spec.json）／上游生成紀錄；不收畫面填寫"}


# ───────────────────────────────────────────── 規格檢查表

def _chk(item, status, detail):
    return {"item": item, "status": status, "detail": detail}


def check_platforms(facts, cover, decl_ok):
    """facts：每集 {n, seconds, width, height, aspect, srt}；cover：{w, h, aspect} 或 None。

    → [{platform, name, source, verdict, checks:[{item, status ok/fail/unknown, detail}]}]。純函式。"""
    out = []
    n_eps = len(facts)
    for p in PLATFORMS:
        checks = []
        lo_hi = p["episode_seconds"]
        if lo_hi:
            lo, hi = lo_hi
            unknown = [f["n"] for f in facts if f["seconds"] is None]
            bad = [f["n"] for f in facts if f["seconds"] is not None and not (lo <= f["seconds"] <= hi)]
            if bad:
                checks.append(_chk("單集長度 %d～%d 秒" % (lo, hi), "fail",
                                   "第 %s 集不符（%s）" % ("、".join(map(str, bad)), "、".join(
                                       "%.1f 秒" % facts[i - 1]["seconds"] for i in bad))))
            elif unknown:
                checks.append(_chk("單集長度 %d～%d 秒" % (lo, hi), "unknown",
                                   "第 %s 集讀不到長度" % "、".join(map(str, unknown))))
            else:
                checks.append(_chk("單集長度 %d～%d 秒" % (lo, hi), "ok", "全部 %d 集都在範圍內" % n_eps))
        if p["min_episodes"]:
            checks.append(_chk("集數至少 %d 集" % p["min_episodes"],
                               "ok" if n_eps >= p["min_episodes"] else "fail", "目前 %d 集" % n_eps))
        if p["aspects"]:
            want = "／".join(p["aspects"])
            unknown = [f["n"] for f in facts if not f["aspect"]]
            bad = [f["n"] for f in facts if f["aspect"] and f["aspect"] not in p["aspects"]]
            if bad:
                checks.append(_chk("畫面比例 " + want, "fail", "第 %s 集是 %s" % (
                    "、".join(map(str, bad)), "、".join(sorted({facts[i - 1]["aspect"] for i in bad})))))
            elif unknown:
                checks.append(_chk("畫面比例 " + want, "unknown", "第 %s 集讀不到寬高" % "、".join(map(str, unknown))))
            else:
                checks.append(_chk("畫面比例 " + want, "ok", "全部 %s" % want))
        if not checks:
            checks.append(_chk("官方規格", "unknown", p["note"]))
        verdict = "fail" if any(c["status"] == "fail" for c in checks) else \
            "unknown" if any(c["status"] == "unknown" for c in checks) else "ok"
        out.append({"platform": p["id"], "name": p["name"], "source": p["source"], "note": p["note"],
                    "verdict": verdict, "checks": checks})

    # 本站建議（不是任何平台的官方規格）
    adv, checks = SITE_ADVICE, []
    ms = adv["min_short_side"]
    bad = [f["n"] for f in facts if f["width"] and min(f["width"], f["height"]) < ms]
    unknown = [f["n"] for f in facts if not f["width"]]
    checks.append(_chk("解析度短邊至少 %d" % ms, "fail" if bad else "unknown" if unknown else "ok",
                       ("第 %s 集不足（%s）" % ("、".join(map(str, bad)), "、".join(
                           "%d×%d" % (facts[i - 1]["width"], facts[i - 1]["height"]) for i in bad))) if bad
                       else ("第 %s 集讀不到寬高" % "、".join(map(str, unknown))) if unknown
                       else "全部 %d 集達標" % n_eps))
    aspects = sorted({f["aspect"] for f in facts if f["aspect"]})
    checks.append(_chk("各集比例一致", "ok" if len(aspects) <= 1 else "fail",
                       "、".join(aspects) if aspects else "讀不到"))
    no_srt = [f["n"] for f in facts if not f["srt"]]
    checks.append(_chk("每集都有字幕 SRT", "fail" if no_srt else "ok",
                       ("第 %s 集沒有字幕" % "、".join(map(str, no_srt))) if no_srt else "全部有"))
    if cover is None:
        checks.append(_chk("封面直式 3:4 或 9:16", "fail", "沒有選封面"))
    else:
        ok_aspect = cover.get("aspect") in adv["cover_aspects"]
        short = min(cover["w"], cover["h"]) if cover.get("w") else 0
        status = "ok" if ok_aspect and short >= adv["cover_min_short_side"] else "fail"
        checks.append(_chk("封面直式 3:4 或 9:16，短邊至少 %d" % adv["cover_min_short_side"], status,
                           "%s×%s（%s）" % (cover.get("w"), cover.get("h"), cover.get("aspect") or "讀不到")))
    checks.append(_chk("肖像與素材授權聲明", "ok" if decl_ok else "fail", "已勾選並署名" if decl_ok else "還沒填"))
    verdict = "fail" if any(c["status"] == "fail" for c in checks) else \
        "unknown" if any(c["status"] == "unknown" for c in checks) else "ok"
    out.append({"platform": "site", "name": "本站建議（投稿通用）", "source": "iamdirector 建議值，不是平台官方規格",
                "note": "", "verdict": verdict, "checks": checks})
    return out


# ───────────────────────────────────────────── 請求驗證

def _text(v, name, lo, hi):
    if v is None:
        v = ""
    if not isinstance(v, str):
        raise PitchError(400, "%s 要是字串" % name)
    v = v.strip()
    if not (lo <= len(v) <= hi):
        raise PitchError(400, "%s 長度要在 %d～%d 字" % (name, lo, hi))
    return v


def _declarations(d):
    if not isinstance(d, dict):
        raise PitchError(400, "要填肖像與素材授權聲明")
    bad = sorted(set(d) - {"likeness", "likeness_note", "materials_ok", "materials_note", "ai_disclosure_ok",
                           "signer"})
    if bad:
        raise PitchError(400, "聲明不收這些欄位：%s" % "、".join(bad))
    if d.get("likeness") not in LIKENESS:
        raise PitchError(400, "肖像聲明要選「沒有可辨識的真人肖像」或「已取得當事人書面同意」")
    out = {"likeness": d["likeness"], "likeness_note": _text(d.get("likeness_note"), "肖像授權說明", 0, 1000),
           "materials_ok": d.get("materials_ok") is True,
           "materials_note": _text(d.get("materials_note"), "素材來源說明", 0, 1000),
           "ai_disclosure_ok": d.get("ai_disclosure_ok") is True,
           "signer": _text(d.get("signer"), "聲明人", 1, 80)}
    if out["likeness"] == "consented" and not out["likeness_note"]:
        raise PitchError(400, "有真人肖像時要寫明是誰、怎麼取得同意")
    if not out["materials_ok"]:
        raise PitchError(400, "要勾選「素材皆為自有、AI 生成或已取得授權」")
    if not out["ai_disclosure_ok"]:
        raise PitchError(400, "要勾選「同意在投稿時揭露 AI 使用」")
    return out


CREATE_FIELDS = {"title", "synopsis", "language", "genres", "episodes", "cover_asset", "project_id",
                 "declarations"}
PREVIEW_FIELDS = {"episodes", "cover_asset"}


def normalize(body):
    if not isinstance(body, dict):
        raise PitchError(400, "要是 JSON 物件")
    bad = sorted(k for k in body if k not in CREATE_FIELDS)
    if bad:
        # 特別點名：AI 使用說明是伺服器從紀錄帶的，畫面不能填
        raise PitchError(400, "投稿包不收這些欄位：%s（AI 使用說明由伺服器從生成紀錄帶出）" % "、".join(bad))
    g = body.get("genres") or []
    if not isinstance(g, list) or len(g) > MAX_GENRES:
        raise PitchError(400, "類型標籤最多 %d 個" % MAX_GENRES)
    genres = []
    for t in g:
        t = _text(t, "類型標籤", 1, GENRE_MAX)
        if t not in genres:
            genres.append(t)
    lang = _text(body.get("language"), "語言", 2, 35)
    if not LANGS.match(lang):
        raise PitchError(400, "語言請用語言代碼，例如 zh-Hant、ja、en")
    pid = body.get("project_id") or None
    if pid is not None and (not isinstance(pid, str) or not UUID.match(pid)):
        raise PitchError(400, "project_id 不合法")
    cover = body.get("cover_asset") or None
    if cover is not None and (not isinstance(cover, str) or not ASSET.match(cover)):
        raise PitchError(400, "封面素材 id 不合法")
    return {"title": _text(body.get("title"), "片名", 1, 100),
            "synopsis": _text(body.get("synopsis"), "簡介", 0, 2000),
            "language": lang, "genres": genres, "episodes": _episodes_arg(body.get("episodes")),
            "cover_asset": cover, "project_id": pid, "declarations": _declarations(body.get("declarations"))}


def _public_facts(facts):
    return [{k: f[k] for k in ("n", "kind", "ref", "size", "seconds", "width", "height", "aspect", "title")}
            | {"srt": bool(f["srt"]), "srt_from": f["srt_from"]} for f in facts]


# ───────────────────────────────────────────── 作品資料文字、zip

LIKENESS_TXT = {"none": "作品中沒有可辨識的真人肖像", "consented": "作品含真人肖像，已取得當事人書面同意"}
VERDICT_TXT = {"ok": "符合", "fail": "不符合", "unknown": "無法判定"}


def _fmt_secs(s):
    if s is None:
        return "讀不到"
    return "%d 分 %04.1f 秒" % (int(s // 60), s % 60) if s >= 60 else "%.1f 秒" % s


def manifest_text(m):
    L = ["作品資料表", "=" * 20, "",
         "片名：%s" % m["title"], "語言：%s" % m["language"],
         "類型：%s" % ("、".join(m["genres"]) or "（未填）"),
         "集數：%d 集" % len(m["episodes"]),
         "總長度：%s" % _fmt_secs(sum(e["seconds"] or 0 for e in m["episodes"])), "",
         "簡介：", m["synopsis"] or "（未填）", "", "各集", "-" * 20]
    for e in m["episodes"]:
        L.append("第 %d 集  %s  %s  %s  字幕：%s" % (
            e["n"], e["file"], _fmt_secs(e["seconds"]),
            "%s×%s（%s）" % (e["width"], e["height"], e["aspect"]) if e["width"] else "寬高讀不到",
            e["srt_file"] or "無"))
    L += ["", "AI 使用說明（伺服器從生成紀錄帶出）", "-" * 20]
    for s in m["ai_usage"]["stages"]:
        L.append("%s：%s，%d 段（第 %s 集）" % (s["stage"], s["model"], s["segments"],
                                         "、".join(map(str, s["episodes"]))))
    L += ["・" + n for n in m["ai_usage"]["notes"]]
    d = m["declarations"]
    L += ["", "肖像與素材授權聲明", "-" * 20,
          "肖像：" + LIKENESS_TXT[d["likeness"]] + ("（%s）" % d["likeness_note"] if d["likeness_note"] else ""),
          "素材：皆為自有、AI 生成或已取得授權" + ("（%s）" % d["materials_note"] if d["materials_note"] else ""),
          "AI 揭露：同意在投稿時揭露 AI 使用",
          "聲明人：%s　聲明時間：%s" % (d["signer"], m["declared_at"]), "",
          "產生時間：%s（iamdirector 投稿包）" % m["generated_at"]]
    return "\n".join(L) + "\n"


def checks_text(m):
    L = ["各平台投稿規格檢查表", "=" * 20,
         "規格來源：2026-11-13 短劇平台調查（plan_30a53d）。查不到的照實寫「無法判定」，投稿前請以平台官方條款為準。", ""]
    for p in m["checks"]:
        L.append("【%s】%s" % (p["name"], VERDICT_TXT[p["verdict"]]))
        L.append("  出處：%s" % p["source"])
        for c in p["checks"]:
            L.append("  %s %s：%s" % ({"ok": "○", "fail": "×", "unknown": "？"}[c["status"]], c["item"], c["detail"]))
        L.append("")
    return "\n".join(L)


def _write_stream(z, name, src_file, chunk=None):
    zi = zipfile.ZipInfo(name, date_time=time.localtime()[:6])
    zi.compress_type = zipfile.ZIP_STORED
    with z.open(zi, "w", force_zip64=True) as w:
        while True:
            b = src_file.read(chunk or READ_CHUNK)
            if not b:
                break
            w.write(b)


def episode_files(facts):
    """每集在 zip 裡的檔名與資料（EP01.mp4、EP01.srt…）。"""
    width = max(2, len(str(len(facts))))
    eps = []
    for f in facts:
        tag = "EP%0*d" % (width, f["n"])
        eps.append({"n": f["n"], "file": tag + ".mp4", "srt_file": (tag + ".srt") if f["srt"] else None,
                    "seconds": f["seconds"], "width": f["width"], "height": f["height"], "aspect": f["aspect"],
                    "source": {"kind": f["kind"], "ref": f["ref"]}, "srt_from": f["srt_from"]})
    return eps


def manifest_for(pkg, facts, cover_raw, cinfo, ai):
    """一件投稿包的 metadata（寫進 zip 的 metadata.json）。回 (eps, manifest, 封面檔名)。"""
    eps = episode_files(facts)
    files = [e["file"] for e in eps] + [e["srt_file"] for e in eps if e["srt_file"]]
    cover_file = None
    if cover_raw:
        cover_file = "cover_%s.%s" % ((cinfo["aspect"] or "x").replace(":", "x"),
                                       "png" if cover_raw[1] == "image/png" else "jpg")
        files.append(cover_file)
    files += ["metadata.json", "metadata.txt", "spec-check.txt"]
    m = {"version": 1, "id": pkg["id"], "title": pkg["title"], "synopsis": pkg["synopsis"],
         "language": pkg["language"], "genres": pkg["genres"], "episodes": eps,
         "episode_count": len(eps), "total_seconds": round(sum(e["seconds"] or 0 for e in eps), 2),
         "cover": dict(cinfo, file=cover_file) if cinfo else None,
         "ai_usage": ai, "declarations": pkg["declarations"],
         "declared_at": pkg["declared_at"], "checks": check_platforms(facts, cinfo, decl_ok=True),
         "generated_at": datetime.datetime.now(datetime.timezone.utc).isoformat(timespec="seconds"),
         "files": files}
    return eps, m, cover_file


def write_zip(sink, uid, facts, eps, sources, cover_raw, cover_file, m, chunk=None):
    """把一件投稿包寫進 sink（可寫的檔案物件；不需要 seek）。sources＝{kind: 來源（open）}；chunk＝每次讀來源幾個位元組。"""
    with zipfile.ZipFile(sink, "w", compression=zipfile.ZIP_DEFLATED, allowZip64=True) as z:
        for f, e in zip(facts, eps):
            src = sources[f["kind"]].open(uid, f["ref"])
            try:
                _write_stream(z, e["file"], src, chunk)
            finally:
                src.close()
            if f["srt"]:
                z.writestr(e["srt_file"], f["srt"])
        if cover_raw:
            z.writestr(cover_file, cover_raw[0])
        z.writestr("metadata.json", json.dumps(m, ensure_ascii=False, indent=2))
        z.writestr("metadata.txt", manifest_text(m))
        z.writestr("spec-check.txt", checks_text(m))


def preview_args(body):
    """預覽請求 → (episodes, cover_asset)。"""
    if not isinstance(body, dict):
        raise PitchError(400, "要是 JSON 物件")
    bad = sorted(k for k in body if k not in PREVIEW_FIELDS)
    if bad:
        raise PitchError(400, "預覽不收這些欄位：%s" % "、".join(bad))
    eps = _episodes_arg(body.get("episodes"))
    cover = body.get("cover_asset") or None
    if cover is not None and (not isinstance(cover, str) or not ASSET.match(cover)):
        raise PitchError(400, "封面素材 id 不合法")
    return eps, cover


def preview_result(facts, cinfo, ai):
    return {"episodes": _public_facts(facts), "cover": cinfo, "ai_usage": ai,
            "checks": check_platforms(facts, cinfo, decl_ok=False)}
