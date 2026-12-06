import os
import re

FIELDS = (("dialogue", "Dialogue"), ("sfx", "Sound effects"), ("music", "Music"))

def enabled():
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
