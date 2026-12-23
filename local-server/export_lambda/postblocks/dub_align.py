"""配音對齊（M6，optional＝預設關）：配音長過它所在的那一鏡時，加速塞進那一鏡（最多 max_speed 倍），還是塞不下就剪掉尾巴。

只動「配音」：A1 上、不是從影片原聲來的那幾段（from != "video"）。原聲、配樂（A2）一律不碰。
那一鏡＝配音起點（at）落在 V1 的哪一段；窗口＝起點到那一段結尾。配音放得下就什麼都不做（argv 跟沒開一樣）。
mode：
    fit   先加速（atempo，最多 max_speed 倍），還是放不下才剪尾巴
    trim  不加速，直接剪到那一鏡結尾
有加速或剪掉的段落都寫一條 warning（畫面上看得到哪一段被動過）。只用 libavfilter 內建的 atempo／atrim（LGPL ffmpeg 也有）。"""
from .base import Block

SLACK = 0.05                                          # 長出窗口不到 0.05 秒當作放得下（量測誤差）


class DubAlign(Block):
    id = "dub_align"
    label = "配音對齊"
    stage = "audio"
    optional = True
    params = {"mode": {"type": "enum", "values": ["fit", "trim"], "default": "fit"},
              "max_speed": {"type": "number", "min": 1.0, "max": 1.5, "default": 1.25}}

    @staticmethod
    def window(spec, at):
        """配音起點 at 所在那一鏡，從 at 到那一鏡結尾的秒數；起點在全片之後回 None。"""
        end = 0.0
        for v in spec["video"]:
            end += float(v["out"]) - float(v["in"])
            if at < end - 1e-6:
                return round(end - at, 3)
        return None

    def audio_clip(self, p, c, k, a):
        """→ 接在這一段聲音濾鏡鏈裡的字串（空字串＝不動）。"""
        if (a.get("lane") or "A1") != "A1" or a.get("from") == "video":
            return ""
        win = self.window(c.spec, float(a["at"]))
        dur = float(a["dur"])
        if win is None or dur <= win + SLACK:
            return ""
        mode, cap = p.get("mode") or "fit", float(p.get("max_speed") or 1.25)
        if mode == "fit" and dur / win <= cap:
            speed = round(dur / win, 4)
            c.warnings.append("配音第 %d 段比那一鏡長 %.2f 秒，加速 %.2f 倍放進去" % (k + 1, dur - win, speed))
            return "atempo=%s," % speed
        speed = cap if mode == "fit" else 1.0
        cut = round(dur / speed - win, 3)
        c.warnings.append("配音第 %d 段比那一鏡長 %.2f 秒，%s剪掉最後 %.2f 秒" % (
            k + 1, dur - win, ("加速 %.2f 倍之後還是放不下，" % speed) if speed > 1 else "", cut))
        return ("atempo=%s," % speed if speed > 1 else "") + "atrim=end=%s,asetpts=PTS-STARTPTS," % win
