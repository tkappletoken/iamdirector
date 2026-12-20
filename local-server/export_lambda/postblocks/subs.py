"""字幕層（ASS／SRT）的產生（M1：從 render 搬進積木；render 那份原樣保留給 legacy）。

預設參數產生的內容跟 render.ass()／render.srt() **逐字相同**（tests/test_postblocks.py 的 300 組對照連字幕檔一起比）。
字型名稱在呼叫時才讀 render.FONT：桌面版在 import 時依平台改寫它（studio_local），積木要跟著同一個值。

    SUB_STYLE   字幕（Sub）樣式的可調參數與預設值；Subtitles 積木的參數表從這裡長出來
"""

SUB_STYLE = {"font_scale": 0.055, "margin_v": 0.06}


def esc(path):
    """subtitles 濾鏡的檔名參數：冒號、反斜線、引號都要跳脫。"""
    return path.replace("\\", "\\\\").replace(":", "\\:").replace("'", "\\'")


def ts(t, sep):
    ms = int(round(t * 1000))
    h, ms = divmod(ms, 3600000)
    m, ms = divmod(ms, 60000)
    s, ms = divmod(ms, 1000)
    if sep == ",":
        return "%02d:%02d:%02d,%03d" % (h, m, s, ms)
    return "%d:%02d:%02d.%02d" % (h, m, s, ms // 10)


def ass_text(t):
    return t.replace("\\", "＼").replace("{", "｛").replace("}", "｝").replace("\n", "\\N")


def srt(cues, extra=None):
    """cues＋（可選）片尾那一句 → SRT 文字。"""
    rows = list(cues) + ([extra] if extra else [])
    out = []
    for k, q in enumerate(rows, 1):
        out.append("%d\n%s --> %s\n%s\n" % (k, ts(q["start"], ","), ts(q["end"], ","), q["text"].replace("\n", " ")))
    return "\n".join(out)


def ass(cues, card, W, H, card_at=0.0, card_dur=0.0, burn_cues=True, titles=None, style=None, font=None):
    """燒錄用的 ASS：字幕在下方、片尾在正中、片頭字卡在上方、片尾字卡在字幕上面。字級跟著畫面高度走。"""
    if font is None:
        import render
        font = render.FONT
    st = dict(SUB_STYLE, **(style or {}))
    size = max(18, int(H * st["font_scale"]))
    csize = max(16, int(H * 0.045))
    osize, esize = max(18, int(min(W, H) * 0.062)), max(16, int(min(W, H) * 0.052))
    head = ("[Script Info]\nScriptType: v4.00+\nPlayResX: %d\nPlayResY: %d\nWrapStyle: 0\n"
            "ScaledBorderAndShadow: yes\n\n[V4+ Styles]\n"
            "Format: Name, Fontname, Fontsize, PrimaryColour, SecondaryColour, OutlineColour, BackColour, "
            "Bold, Italic, Underline, StrikeOut, ScaleX, ScaleY, Spacing, Angle, BorderStyle, Outline, Shadow, "
            "Alignment, MarginL, MarginR, MarginV, Encoding\n"
            "Style: Sub,%s,%d,&H00FFFFFF,&H00FFFFFF,&H00000000,&H64000000,0,0,0,0,100,100,0,0,1,%d,0,2,%d,%d,%d,1\n"
            "Style: Card,%s,%d,&H00E6E6E6,&H00E6E6E6,&H00000000,&H00000000,0,0,0,0,100,100,1,0,1,0,0,5,%d,%d,0,1\n"
            "Style: Open,%s,%d,&H00FFFFFF,&H00FFFFFF,&H00000000,&H78000000,1,0,0,0,100,100,1,0,1,%d,0,8,%d,%d,%d,1\n"
            "Style: End,%s,%d,&H00FFFFFF,&H00FFFFFF,&H00000000,&H78000000,1,0,0,0,100,100,0,0,1,%d,0,2,%d,%d,%d,1\n\n"
            "[Events]\nFormat: Layer, Start, End, Style, Name, MarginL, MarginR, MarginV, Effect, Text\n"
            % (W, H, font, size, max(1, size // 14), int(W * 0.06), int(W * 0.06), int(H * st["margin_v"]),
               font, csize, int(W * 0.12), int(W * 0.12),
               font, osize, max(2, osize // 10), int(W * 0.06), int(W * 0.06), int(H * 0.08),
               font, esize, max(2, esize // 12), int(W * 0.06), int(W * 0.06), int(H * 0.2)))
    rows = []
    if burn_cues:
        for q in cues:
            rows.append("Dialogue: 0,%s,%s,Sub,,0,0,0,,%s" % (ts(q["start"], "."), ts(q["end"], "."), ass_text(q["text"])))
    for q in titles or []:
        rows.append("Dialogue: 2,%s,%s,%s,,0,0,0,,%s" % (ts(q["start"], "."), ts(q["end"], "."),
                                                        "Open" if q["where"] == "open" else "End", ass_text(q["text"])))
    if card:
        rows.append("Dialogue: 1,%s,%s,Card,,0,0,0,,%s" % (
            ts(card_at, "."), ts(card_at + card_dur, "."), "\\N\\N".join(ass_text(x) for x in card)))
    return head + "\n".join(rows) + ("\n" if rows else "")
