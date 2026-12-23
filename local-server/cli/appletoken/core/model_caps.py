"""模型能力表（M2，長片接力 fb2-long d）：哪個模型**真的**吃首幀、尾幀、參考圖，各家吃哪個欄位。

**只收實際生成過的結果**：報價收下參數不算（2026-11-20 實測：gputw/minimax-h3 的報價接受 image_url，
送出後 upstream generation_failed）。每一格寫狀態、欄位形狀、證據（job id、SSIM）與日期。

    status   ok＝實測成功；fail＝實測失敗；untested＝沒測過（照工作台的預設送，回應帶 untested 提醒）
    field    frame_images_str  frame_images: ["data:…"]（一個元素，沒有 frame_type 包裝）
             image_url         頂層 image_url
             frame_images_obj  frame_images: [{frame_type, image_url}]（工作台 ui2 現在送的形狀）
    drift    首幀接力時鏡頭會不會漂移（寫了 static locked-off 照樣往前推）：yes／no／None（沒測）
    success  實際送件的成功次數／總次數（上游偶發 generation_failed 也算進去；成功率跟能不能吃分開記）

放在 cli/appletoken/core：MCP 工具（本機與遠端）、CLI 都在送出前用它把 first_frame／last_frame 換成那一家吃的欄位，
使用者不用記每家吃哪個欄位（11-20 使用回饋）。只用標準庫。
"""

DEFAULT_FIELD = "frame_images_obj"

# 照解析度計價的模型系列：報價沒帶 resolution（也沒帶 size）上游直接 400「這個模型的計價依解析度區分，請指定 resolution」
# （0.2.12 VM）。**跟 ui2.html modelCaps 的 res_priced 同一份**（m.includes('…')）——tests/test_res_priced_parity.py 比對兩邊，
# 不讓兩份手抄的清單漂掉。ui2 另外認目錄價格檔裡的解析度條件；這裡沒有目錄，只認系列名
RES_PRICED_MARKERS = ("minimax-h3", "hailuo", "seedance")
RES_DEFAULT = "720p"
# 配音（voice_line）不收的供應商：對嘴第一階段盤點列為不能當對嘴配音的這幾家，送之前就擋（不報價、不花錢）
TTS_BLOCKED_PREFIXES = ("gmi/",)
# 沒寫供應商的配音／配樂模型名稱，伺服器（網頁與桌面本機都是 upstream.audio_model_ref）補的前綴。
# **跟 upstream.AUDIO_MODEL_PREFIX 同一個值**（tests/test_lipsync_abc 比對兩邊）：判斷要不要擋，看的是補完之後實際送出的名稱
AUDIO_MODEL_PREFIX = "gmi/"

CAPS = {
    "gputw/minimax-h3": {
        "first_frame": {"status": "ok", "field": "frame_images_str", "drift": "yes",
                        "evidence": "job_2e34c9802390ea1a490a；60 秒四段接力的接縫 SSIM 0.976／0.974／0.977"
                                    "（實測）",
                        "date": "2026-11-20",
                        # 偶發 upstream generation_failed（已全額退款），同樣內容重送就成功：不是參數錯
                        "success": {"ok": 3, "tries": 5},
                        "notes": ["兩個角色身體接觸的動作（抱、扭打）短暫融在一起約 0.5 秒",
                                  "接片：後一段去掉第 1 幀再 concat，不做 xfade，接縫肉眼看不出來"],
                        "also": {"image_url": "fail：upstream generation_failed 1/1（已全額退款）",
                                 "frame_images_obj": "untested"}},
        "last_frame": {"status": "untested"},
        "input_references": {"status": "untested"},
        "resolutions": ("720p",),
    },
    "sailflow/minimax-h3": {
        "first_frame": {"status": "ok", "field": "image_url", "drift": "yes",
                        "evidence": "接縫 SSIM 0.979（實測）", "date": "2026-11-20",
                        "success": {"ok": 1, "tries": 1}},
        "last_frame": {"status": "untested"},
        "input_references": {"status": "untested"},
    },
    "minimax/minimax-h3": {"first_frame": {"status": "untested", "note": "720p 回 400，只收 768p／2k／1440p"},
                           "resolutions": ("768p", "2k", "1440p")},
    "gmi/minimax-h3": {"first_frame": {"status": "untested", "note": "只收 768p／1440p"},
                       "resolutions": ("768p", "1440p")},
    "minimax/minimax-h3-lite": {"first_frame": {"status": "untested"}, "resolutions": ("480p", "768p")},
}

KINDS = ("first_frame", "last_frame", "input_references")


class CapsError(ValueError):
    """這樣送已知會失敗（或沒實測、會白花錢），沒有送出任何請求。"""


def caps(model):
    """一個模型的能力（沒登記的回空 dict：全部 untested）。"""
    return CAPS.get(str(model or "").strip(), {})


def status(model, kind):
    return (caps(model).get(kind) or {}).get("status", "untested")


def frames_payload(model, first=None, last=None):
    """(要合併進 body 的欄位 dict, 提醒清單)。first／last 是圖片網址、data URI 或 asset://。

    已知欄位照表換；沒登記的照工作台的預設（frame_images 物件陣列）送並提醒 untested。
    首幀用字串陣列的那一家，尾幀沒有實測過的寫法 → CapsError（不猜、不白花錢）。"""
    first = first.strip() if isinstance(first, str) and first.strip() else None
    last = last.strip() if isinstance(last, str) and last.strip() else None
    if not (first or last):
        return {}, []
    c = caps(model)
    ff = c.get("first_frame") or {}
    field = ff.get("field") if ff.get("status") == "ok" else None
    notes = []
    if first and ff.get("status") != "ok":
        notes.append("first_frame_untested")
    if last and status(model, "last_frame") != "ok":
        notes.append("last_frame_untested")
    if field == "frame_images_str":
        if last:
            raise CapsError("%s 的尾幀還沒實測過（首幀要用 frame_images 字串陣列，尾幀的寫法不知道）：先只給首幀" % model)
        return {"frame_images": [first]}, notes
    if field == "image_url":
        if last:
            raise CapsError("%s 的尾幀還沒實測過：先只給首幀" % model)
        return {"image_url": first}, notes
    frames = [{"frame_type": t, "image_url": u} for t, u in (("first_frame", first), ("last_frame", last)) if u]
    return {"frame_images": frames}, notes


def with_frame_field(body):
    """畫面一律把首幀送成 frame_images 物件；實測過要別的欄位的模型照表換（sailflow＝image_url、gputw＝字串陣列）。
    沒登記的、帶尾幀的（這幾家沒實測過寫法）原樣回傳，不猜。網頁與桌面的報價、送件都過這一支。"""
    fi = body.get("frame_images") if isinstance(body, dict) else None
    if not (isinstance(fi, list) and len(fi) == 1 and isinstance(fi[0], dict)
            and fi[0].get("frame_type") == "first_frame" and fi[0].get("image_url")):
        return body
    ff = caps(body.get("model")).get("first_frame") or {}
    if ff.get("status") != "ok" or ff.get("field") not in ("frame_images_str", "image_url"):
        return body
    extra = frames_payload(body["model"], fi[0]["image_url"])[0]
    if not extra:                                             # 內容不合法、換不出欄位：原樣交給上游判斷，不默默拿掉首幀
        return body
    return dict({k: v for k, v in body.items() if k != "frame_images"}, **extra)


def res_priced(model):
    """這個模型是不是照解析度計價（系列名比對，大小寫不分；跟 ui2 modelCaps 的 res_priced 同一份清單）。"""
    m = str(model or "").lower()
    return any(k in m for k in RES_PRICED_MARKERS)


def with_res_default(body):
    """照解析度計價的模型、而且沒帶 resolution 也沒帶 size → 補 RES_DEFAULT（720p）。有給的原樣照送；就地改、回同一個 dict。"""
    if isinstance(body, dict) and res_priced(body.get("model")) and not body.get("resolution") and not body.get("size"):
        body["resolution"] = RES_DEFAULT
    return body


def tts_effective(model):
    """配音模型實際送出的名稱：沒寫供應商（沒有 /）的補 AUDIO_MODEL_PREFIX，跟伺服器同一條規則。"""
    m = str(model or "").strip()
    return AUDIO_MODEL_PREFIX + m if m and "/" not in m else m


def tts_blocked(model):
    """配音模型**補完前綴之後**是不是在 TTS_BLOCKED_PREFIXES 裡（大小寫不分）：只寫 speech-xx 的也會補成 gmi/、一樣擋。"""
    return tts_effective(model).lower().startswith(TTS_BLOCKED_PREFIXES)


def table():
    """給 Agent 讀的整張表（model_caps 工具）。"""
    out = []
    for m, c in sorted(CAPS.items()):
        row = {"model": m}
        for k in KINDS:
            row[k] = dict(c.get(k) or {"status": "untested"})
        if c.get("resolutions"):
            row["resolutions"] = list(c["resolutions"])
        out.append(row)
    return out
