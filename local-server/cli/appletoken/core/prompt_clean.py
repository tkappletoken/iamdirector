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
    t = str(text or "")
    cjk = len(_CJK.findall(t))
    return "zh" if cjk and cjk >= len(_WORD.findall(t)) else "en"

def has_image_ref(body):
    for r in body.get("input_references") or []:
        if isinstance(r, dict) and (r.get("type") == "image" or str(r.get("role") or "").endswith("_image")):
            return True
    fi = body.get("frame_images")
    return bool(fi) and isinstance(fi, (list, dict))

def clean(body, ref_mode=None):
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
    new = prompt + "\n" + ("" if lang == "zh" else " ").join(extra)
    note["chars"] = len(new) - len(prompt)
    return dict(body, prompt=new), note

def prepare(body, mode_now=None):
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
