"""送件前整理影片提示詞（LibTV 研究 P1，2026-12-04 使用者核准 A：兩項都做）。

兩件事，同一個開關 STUDIO_PROMPT_CLEAN（每個請求現讀）：

1. 不要背景音樂、不要字幕：配樂和字幕統一在後製加（時間軸的 A2、S1），生成時各段自己帶的配樂和字幕
   接不起來。提示詞後面補一句「不要背景音樂、不要字幕」。
2. 畫面跟著參考圖走：body 帶 ref_mode="follow" 而且有參考圖時，補一句「構圖、角色長相、場景以參考圖為準」，
   文字只管動作和鏡頭。ref_mode 這一欄不送上游（上游不認得它），開關關著也一樣拿掉。

開關：
    off（預設） 提示詞原樣送出，逐字元跟沒有這支時相同（tests/test_prompt_clean.py 守著）
    shadow      照舊送原樣；另外算出「開著會送什麼」，只記差異（加了哪幾句、為什麼沒加、長度差），不記提示詞內容
    on          送整理過的那份

規則（寫死在這裡，網頁、桌面本機、MCP 都走同一份）：
    語言    跟著提示詞本身的語言走：中日韓字元數 ≥ 拉丁字母單字數 → 中文那一句，否則英文那一句。
            提示詞寫成什麼語言，就是送件的人判斷上游模型吃什麼語言；這裡不另外猜模型。
    不硬加  提示詞已經提到音樂（BGM、配樂、音樂、歌、Music: …）就不加「不要背景音樂」；
            提到字幕或畫面文字（字幕、字卡、文字、subtitle、caption、text…）就不加「不要字幕」。
            兩半各自判斷：寫了「配樂用鋼琴」仍會補「不要字幕」。寧可少加，不要跟創作者寫的打架
            （「不要背景音樂」這種本來就寫了的也算提到，不會重複加）。
    參考圖  input_references 裡有 image（或 frame_images／頂層 image_url 有首幀）才算有參考圖；沒有參考圖時 follow 不加任何字。
    空提示詞 不加（只靠參考圖、沒有文字的送件，不替人寫）。
只用標準庫：桌面版附的 Python 沒有第三方套件。
"""
import os
import re
import sys

MODES = ("off", "shadow", "on")
ENV = "STUDIO_PROMPT_CLEAN"
REF_MODES = ("follow",)

NO_BGM = {"zh": "不要背景音樂。", "en": "No background music."}
NO_SUB = {"zh": "不要字幕。", "en": "No subtitles."}
NO_BOTH = {"zh": "不要背景音樂、不要字幕。", "en": "No background music, no subtitles."}
FOLLOW_REF = {"zh": "畫面構圖、角色長相與場景以參考圖為準，不要改動；文字只描述動作與鏡頭。",
              "en": "Follow the reference images for composition, character appearance and setting; "
                    "do not change them. The text only describes motion and camera."}

_CJK = re.compile(r"[぀-ヿ㐀-䶿一-鿿가-힯]")
_WORD = re.compile(r"[A-Za-z]+")
_MUSIC = re.compile(r"音樂|音乐|配樂|配乐|背景音|樂曲|乐曲|旋律|伴奏|歌|BGM|\bmusic|soundtrack|\bsongs?\b|\bsing(?:s|ing|er|ers)?\b|melody|"
                    r"\bscore\b|\bOST\b", re.I)
_SUB = re.compile(r"字幕|字卡|文字|上字|標語|标语|subtitle|caption|\btext\b|on-screen text|title card|lyrics", re.I)


def mode():
    v = os.environ.get(ENV, "").strip().lower()
    return v if v in MODES else "off"


def lang_of(text):
    """'zh' 或 'en'：中日韓字元數 ≥ 拉丁字母單字數 → zh。"""
    t = str(text or "")
    cjk = len(_CJK.findall(t))
    return "zh" if cjk and cjk >= len(_WORD.findall(t)) else "en"


def has_image_ref(body):
    for r in body.get("input_references") or []:
        if isinstance(r, dict) and (r.get("type") == "image" or str(r.get("role") or "").endswith("_image")):
            return True
    first = body.get("image_url")                             # sailflow 的首幀（model_caps 換好的欄位）
    if isinstance(first, str) and first.strip():
        return True
    fi = body.get("frame_images")
    return bool(fi) and isinstance(fi, (list, dict))


def clean(body, ref_mode=None):
    """→ (新的 body, 說明)。說明只有原因代碼與長度，不含提示詞內容。不改傳進來的 body。"""
    note = {"added": [], "skipped": []}
    prompt = body.get("prompt") if isinstance(body, dict) else None
    if not isinstance(prompt, str) or not prompt.strip():
        note["skipped"].append("no_prompt")
        return body, note
    lang = lang_of(prompt)
    note["lang"] = lang
    extra = []
    if ref_mode == "follow":
        if has_image_ref(body):
            extra.append(FOLLOW_REF[lang])
            note["added"].append("follow_ref")
        else:
            note["skipped"].append("follow_ref_no_image")
    music, sub = bool(_MUSIC.search(prompt)), bool(_SUB.search(prompt))
    if music:
        note["skipped"].append("bgm_mentioned")
    if sub:
        note["skipped"].append("subtitle_mentioned")
    if not music and not sub:
        extra.append(NO_BOTH[lang])
        note["added"] += ["no_bgm", "no_subtitle"]
    elif not music:
        extra.append(NO_BGM[lang])
        note["added"].append("no_bgm")
    elif not sub:
        extra.append(NO_SUB[lang])
        note["added"].append("no_subtitle")
    if not extra:
        return body, note
    # 原文一個字都不動（連結尾的空白也留著），整理的句子另起一行接在後面
    new = prompt + "\n" + ("" if lang == "zh" else " ").join(extra)
    note["chars"] = len(new) - len(prompt)
    return dict(body, prompt=new), note


def prepare(body, mode_now=None):
    """送件／報價的入口 → (要送的 body, 說明或 None)。

    ref_mode 一律從 body 拿掉（不送上游）。off：其餘原樣、說明是 None（回應不多一欄）。
    shadow：送原樣，說明記「開著會怎樣」並寫一行 stderr。on：送整理過的。"""
    if not isinstance(body, dict):
        return body, None
    m = mode_now or mode()
    ref_mode = body.get("ref_mode")
    if "ref_mode" in body:
        body = {k: v for k, v in body.items() if k != "ref_mode"}
    if m == "off":
        return body, None
    ref_mode = ref_mode if ref_mode in REF_MODES else None
    new, note = clean(body, ref_mode)
    note["mode"] = m
    note["applied"] = m == "on" and new is not body
    if m == "shadow":
        sys.stderr.write("[prompt_clean] shadow added=%s skipped=%s chars=%s\n"
                         % (",".join(note["added"]) or "-", ",".join(note["skipped"]) or "-", note.get("chars", 0)))
        return body, note
    return new, note
