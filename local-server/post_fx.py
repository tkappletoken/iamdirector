import os
import re

ENV = "STUDIO_POST_FX"
BLOCKS = ("dizzy", "blink", "ripple")

def enabled():
    return os.environ.get(ENV, "").strip().lower() in ("1", "on", "true")

EFFECTS = [
    {"id": "dizzy", "label": "頭暈", "note": "閃一下白＋畫面晃＋心跳聲", "target": "shot"},
    {"id": "blink", "label": "眨眼轉場", "note": "剛醒來、回過神", "target": "seam"},
    {"id": "ripple", "label": "水波轉場", "note": "進入回憶", "target": "seam"},
]

PLACES = [
    (("公車", "巴士", "車上", "車窗", "捷運", "火車", "列車", "車廂"), "車窗外的路燈一盞盞掠過"),
    (("雨",), "雨滴打在玻璃上慢慢滑落"),
    (("海", "沙灘", "海邊", "港"), "海浪一波波打上沙灘"),
    (("山", "森林", "樹林", "山上"), "風吹過樹梢，葉子輕輕晃動"),
    (("街", "路口", "馬路", "城市", "夜市", "巷"), "街口的紅綠燈在夜色裡閃爍"),
    (("咖啡", "餐廳", "店裡", "吧台"), "桌上咖啡冒著熱氣"),
    (("教室", "學校", "操場"), "空教室裡陽光斜照在課桌上"),
    (("辦公室", "公司", "會議"), "辦公室窗外的高樓與天空"),
    (("房間", "臥室", "床"), "窗簾被風吹起，光線透進房間"),
    (("家", "客廳", "廚房"), "客廳牆上的時鐘指針走動"),
    (("醫院", "病房"), "病房窗外的天空慢慢變亮"),
    (("天台", "屋頂", "頂樓"), "頂樓望出去的城市天際線"),
]
OBJECTS = [
    (("手機", "電話", "訊息"), "手機螢幕亮起的特寫"),
    (("信", "照片", "相片"), "桌上一張舊照片的特寫"),
    (("戒指",), "戒指在燈下閃光的特寫"),
    (("鑰匙",), "鑰匙放在桌上的特寫"),
    (("時鐘", "手錶", "時間"), "時鐘秒針走動的特寫"),
    (("咖啡", "茶", "杯"), "杯子冒著熱氣的特寫"),
    (("花",), "花瓣被風吹落的特寫"),
]
TIMES = {"早上": "day", "早晨": "day", "白天": "day", "中午": "day", "下午": "day", "傍晚": "dusk", "黃昏": "dusk",
         "晚上": "night", "夜": "night", "深夜": "night", "末班": "night", "凌晨": "night"}
_AT = re.compile(r"@([^\s@，。、！？,.!?:：「」]+)")
_SEC = 2
EMPTY_MARK = "空鏡頭"

def _text(shot):
    if isinstance(shot, str):
        return shot
    if not isinstance(shot, dict):
        return ""
    parts = [shot.get(k) for k in ("text", "prompt", "desc", "location", "scene", "line")]
    return " ".join(p for p in parts if isinstance(p, str))

def _place(text):
    for words, scenery in PLACES:
        if any(w in text for w in words):
            return words[0], scenery
    return None, None

def _time(text):
    for w, v in TIMES.items():
        if w in text:
            return v
    return None

def _cast(text):
    return {m.group(1)[:2] for m in _AT.finditer(text)}

def _object(text):
    for words, shot in OBJECTS:
        if any(w in text for w in words):
            return shot
    return None

def suggest(shots, limit=8):
    if not isinstance(shots, list):
        return []
    texts = [_text(s)[:2000] for s in shots[:200]]
    out = []
    for i in range(len(texts) - 1):
        a, b = texts[i], texts[i + 1]
        if not a.strip() or not b.strip() or EMPTY_MARK in a or EMPTY_MARK in b:
            continue
        pa, sa = _place(a)
        pb, sb = _place(b)
        ta, tb = _time(a), _time(b)
        ca, cb = _cast(a), _cast(b)
        why = None
        if pa and pb and pa != pb:
            why = "兩鏡的地點不一樣"
        elif ta and tb and ta != tb:
            why = "兩鏡的時間不一樣"
        elif ca and cb and not (ca & cb):
            why = "兩鏡出場的人不一樣"
        if not why:
            continue
        if sb or sa:
            kind, prompt = "scenery", sb or sa
        else:
            obj = _object(b) or _object(a)
            if not obj:
                continue
            kind, prompt = "object", obj
        out.append({"after": i + 1, "seconds": _SEC, "kind": kind, "prompt": prompt,
                    "reason": "這兩鏡接起來有點跳（%s），建議中間插一個 %d 秒的空鏡頭：%s。" % (why, _SEC, prompt)})
        if len(out) >= limit:
            break
    return out

def payload(body):
    shots = (body or {}).get("shots") if isinstance(body, dict) else None
    if not isinstance(shots, list):
        raise ValueError("要帶 shots（分鏡清單）")
    return {"suggestions": suggest(shots), "effects": EFFECTS}

def engine_for(pipeline, engine):
    if not enabled() or not isinstance(pipeline, list):
        return engine
    if any(isinstance(b, dict) and b.get("use") in BLOCKS and b.get("on", True) is not False for b in pipeline):
        return "blocks"
    return engine
