"""P7：特效與轉場、空鏡頭建議（LibTV P7，使用者 12-05 選 A）。網頁（studio_admin）與桌面本機（local/studio_local）
都 import 這一份；**只准 import 標準庫**（桌面版附的 Python 沒有第三方套件）。

    ENV／enabled()     開關 STUDIO_POST_FX，預設關。關著時兩邊都不下發、端點回 404，畫面與匯出規格一個字都不變
    EFFECTS            畫面上「效果」那一區的三張卡（對應 export_lambda/postblocks 的 dizzy／blink／ripple）
    suggest(shots)     看相鄰兩鏡的內容，接得太跳的接縫建議插一個 2 秒的空鏡頭（風景或物件特寫），附生成用的描述
                       純規則、不呼叫任何模型、不花錢；要不要加、加了要不要生成，都由使用者決定（生成照常先報價）
"""
import os
import re

ENV = "STUDIO_POST_FX"
BLOCKS = ("dizzy", "blink", "ripple")        # export_lambda/postblocks 裡對應的積木 id


def enabled():
    return os.environ.get(ENV, "").strip().lower() in ("1", "on", "true")


# 畫面文字只寫給使用者看（名稱＋一句感覺）；target：shot＝放在某一鏡上，seam＝放在兩鏡中間
EFFECTS = [
    {"id": "dizzy", "label": "頭暈", "note": "閃一下白＋畫面晃＋心跳聲", "target": "shot"},
    {"id": "blink", "label": "眨眼轉場", "note": "剛醒來、回過神", "target": "seam"},
    {"id": "ripple", "label": "水波轉場", "note": "進入回憶", "target": "seam"},
]

# 場景字 → 那個地方常見的空鏡頭（風景）。照順序比對，先比到的算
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
# 物件字 → 物件特寫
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
EMPTY_MARK = "空鏡頭"                     # ui2 加空鏡時寫進描述的字（「…。空鏡頭，畫面裡沒有人物。」）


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
    # @名字後面常常直接接動作（「@小美在咖啡店」），整串切不出名字；只比前兩個字，同一個人就認得出來
    return {m.group(1)[:2] for m in _AT.finditer(text)}


def _object(text):
    for words, shot in OBJECTS:
        if any(w in text for w in words):
            return shot
    return None


def suggest(shots, limit=8):
    """→ [{after, seconds, kind, prompt, reason}]。after＝第幾鏡之後（1 起算；插在第 after 與 after+1 鏡中間）。

    判斷「接得太跳」：兩鏡的地點不同、時間（白天／黃昏／晚上）不同、或出場人物完全換了一批，滿足任一條就建議。
    建議的畫面優先用下一鏡的地點（讓觀眾先看到「到了哪裡」），沒有地點就用上一鏡的；都沒有改成下一鏡提到的物件特寫。
    reason 只寫給使用者看。"""
    if not isinstance(shots, list):
        return []
    texts = [_text(s)[:2000] for s in shots[:200]]
    out = []
    for i in range(len(texts) - 1):
        a, b = texts[i], texts[i + 1]
        if not a.strip() or not b.strip() or EMPTY_MARK in a or EMPTY_MARK in b:
            continue                                  # 已經是空鏡頭的那一邊不再建議（加了之後不會一直冒出來）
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
    """/api/post_fx/suggest 的請求 → 回應（兩邊共用，形狀一樣）。body：{shots:[…]}。"""
    shots = (body or {}).get("shots") if isinstance(body, dict) else None
    if not isinstance(shots, list):
        raise ValueError("要帶 shots（分鏡清單）")
    return {"suggestions": suggest(shots), "effects": EFFECTS}


def engine_for(pipeline, engine):
    """這次匯出要用哪個後製引擎。開關開著、而且 pipeline 點名了 P7 的效果（開著的）→ blocks（效果只有積木做得出來；
    積木那條路出錯會自動退回舊路，匯出照常完成）；其他情況原樣回傳 engine。"""
    if not enabled() or not isinstance(pipeline, list):
        return engine
    if any(isinstance(b, dict) and b.get("use") in BLOCKS and b.get("on", True) is not False for b in pipeline):
        return "blocks"
    return engine
