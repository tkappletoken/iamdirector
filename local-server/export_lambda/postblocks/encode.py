"""輸出：mp4（H.264＋AAC＋faststart）或 webm（VP9＋Opus），軟字幕軌照容器選 mov_text／webvtt。

M1：輸出參數由這塊積木自己組（原本寫在 compile.py），開成參數：
    crf            libx264 的畫質（預設 20＝原本的值；硬體編碼器用碼率，不受影響）
    audio_bitrate  auto＝原本的值（mp4 192k、webm 160k）
編碼器的選擇（libx264 → videotoolbox → h264_mf → openh264）仍然問 render.video_codec_args：那是三平台的基礎設施。"""
from .base import Block


class Encode(Block):
    id = "encode"
    label = "輸出"
    stage = "output"
    locked = True
    params = {"container": {"type": "enum", "values": ["mp4", "webm"], "default": "mp4"},
              "crf": {"type": "number", "min": 14, "max": 32, "default": 20},
              "audio_bitrate": {"type": "enum", "values": ["auto", "128k", "160k", "192k", "256k"], "default": "auto"}}

    def subtitle_map(self, p, c, idx, webm, at=None):
        return ["-map", "%d:s" % (idx if at is None else at), "-c:s", "webvtt" if webm else "mov_text",
                "-metadata:s:s:0", "language=chi"]

    def codec_args(self, p, c, webm):
        """影像＋聲音的編碼參數（不含 -t 與輸出檔）。"""
        import render
        ab = p.get("audio_bitrate") or "auto"
        if webm:
            return render.webm_codec_args(c.H) + ["-pix_fmt", "yuv420p", "-r", str(c.fps),
                                                  "-c:a", "libopus", "-b:a", "160k" if ab == "auto" else ab, "-ar", "48000"]
        v = list(render.video_codec_args(c.caps, c.H))
        crf = p.get("crf", 20)
        if "-crf" in v and crf != 20:
            v[v.index("-crf") + 1] = str(int(crf))
        return v + ["-pix_fmt", "yuv420p", "-r", str(c.fps), "-c:a", "aac", "-b:a", "192k" if ab == "auto" else ab,
                    "-ar", "48000"]

    def tail(self, p, c, webm, out):
        return ["-t", str(c.t["total"]), out] if webm else ["-t", str(c.t["total"]), "-movflags", "+faststart", out]
