"""配樂自動壓低（PB4 新積木）：A1（人聲、原聲）出現的時候，A2（配樂）自動壓低，人聲停了再回來。

用 sidechaincompress（libavfilter 內建，LGPL ffmpeg 也有）：A1 混成一條當觸發訊號，壓 A2 混成的那一條。
A1 或 A2 其中一條是空的就什麼都不做（跟沒開一樣）。"""
from .base import Block


class MusicDuck(Block):
    id = "music_duck"
    label = "配樂自動壓低"
    stage = "audio"
    optional = True
    params = {"amount": {"type": "enum", "values": ["light", "medium", "strong"], "default": "medium"},
              "release": {"type": "number", "min": 50, "max": 2000, "default": 400}}

    RATIO = {"light": 3, "medium": 6, "strong": 12}

    def filter(self, p):
        return "sidechaincompress=threshold=0.03:ratio=%d:attack=20:release=%d" % (
            self.RATIO[p.get("amount") or "medium"], int(p.get("release") or 400))
