"""音量標準化（PB4 新積木，兩趟）：先量整部的響度，再照量到的值做一次線性標準化（EBU R128 loudnorm）。

這是第一塊 passes＝2 的積木：編譯器在它這裡切段——第一段照常把整條 filtergraph 輸出成無損中間檔
（ffv1＋pcm 的 mkv，LGPL ffmpeg 內建，不靠 libx264），第二趟量響度，第三趟套用並編碼成成片。"""
from .base import Block


class Loudness(Block):
    id = "loudness"
    label = "音量標準化"
    stage = "output"
    optional = True
    passes = 2
    capture = "loudnorm"
    params = {"target": {"type": "enum", "values": ["youtube", "broadcast", "podcast"], "default": "youtube"}}

    TARGET = {"youtube": (-14, -1.0, 11), "broadcast": (-23, -1.0, 15), "podcast": (-16, -1.5, 11)}

    def measure_filter(self, p):
        i, tp, lra = self.TARGET[p.get("target") or "youtube"]
        return "loudnorm=I=%s:TP=%s:LRA=%s:print_format=json" % (i, tp, lra)

    def apply_filter(self, p):
        i, tp, lra = self.TARGET[p.get("target") or "youtube"]
        return ("loudnorm=I=%s:TP=%s:LRA=%s:measured_I=@@input_i@@:measured_TP=@@input_tp@@:"
                "measured_LRA=@@input_lra@@:measured_thresh=@@input_thresh@@:offset=@@target_offset@@:linear=true"
                % (i, tp, lra))
