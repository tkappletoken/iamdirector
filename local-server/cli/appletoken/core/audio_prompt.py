"""有聲提示詞三欄（影片分析 P2，開關 STUDIO_AUDIO_PROMPT_FIELDS）：對白、音效、配樂接在提示詞後面。

純函式，不碰網路與檔案。格式跟 ui2.html 的 composeAudioPrompt 一樣（tests/test_video_insights.py 拿同一組輸入比對兩邊）：
一欄一行（Dialogue／Sound effects／Music），跟提示詞之間空一行；三欄都空就原樣回傳提示詞。
"""
import os
import re

FIELDS = (("dialogue", "Dialogue"), ("sfx", "Sound effects"), ("music", "Music"))


def enabled():
    """STUDIO_AUDIO_PROMPT_FIELDS=on 才開（預設關）。每次現讀。"""
    return os.environ.get("STUDIO_AUDIO_PROMPT_FIELDS", "off").strip().lower() == "on"


def compose(prompt, dialogue=None, sfx=None, music=None):
    vals = {"dialogue": dialogue, "sfx": sfx, "music": music}
    lines = []
    for key, label in FIELDS:
        v = re.sub(r"\s+", " ", "" if vals[key] is None else str(vals[key])).strip()
        if v:
            lines.append("%s: %s" % (label, v))
    if not lines:
        return prompt
    return (prompt + "\n\n" if prompt else "") + "\n".join(lines)
