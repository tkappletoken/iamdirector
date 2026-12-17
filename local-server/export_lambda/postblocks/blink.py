"""眨眼轉場（P7 轉場，optional＝預設關；開關 STUDIO_POST_FX）：在指定的接縫上，上下兩片黑色「眼皮」合起來再張開，
像剛醒來、回過神：接縫前 0.55 秒先半閉一下，接縫那一刻全閉（剛好蓋住硬切），再張開看到下一鏡。

只用 color／overlay（eval=frame，位置照時間算），LGPL ffmpeg 也有；不改任何一鏡的長度，總長不變。"""
from .base import Block, PipelineError, number_list, post_fx_enabled, seam_times  # noqa: F401


class Blink(Block):
    id = "blink"
    label = "眨眼轉場"
    stage = "overlay"
    optional = True
    drop_on_fail = True
    params = {"seams": {"type": "text", "max": 64, "default": "1"}}

    def validate(self, p):
        number_list(self.id, "seams", p["seams"])
        return p

    def closure(self, p, spec):
        """眼皮合起來的程度（0＝張開、1＝全閉）：ffmpeg 運算式，t 是本體時間。"""
        seams = seam_times(spec)
        terms = []
        for k in number_list(self.id, "seams", p["seams"]):
            if k > len(seams):
                raise PipelineError("blink：沒有第 %d 個接縫" % k)
            T = seams[k - 1]
            terms.append("max(0,1-abs(t-%s)/0.18)+0.6*max(0,1-abs(t-%s)/0.15)" % (T, round(T - 0.55, 3)))
        return "min(1,%s)" % "+".join(terms)

    def overlay(self, p, c):
        f = self.closure(p, c.spec)
        half = c.H // 2 + c.H % 2
        d = c.t["body"]
        c.graph.append("color=c=black:s=%dx%d:r=%d:d=%s[bkt]" % (c.W, half, c.fps, d))
        c.graph.append("color=c=black:s=%dx%d:r=%d:d=%s[bkb]" % (c.W, half, c.fps, d))
        c.graph.append("[%s][bkt]overlay=x=0:y='-h+h*%s':eval=frame:eof_action=pass[bkv]" % (c.last, f))
        c.graph.append("[bkv][bkb]overlay=x=0:y='H-h*%s':eval=frame:eof_action=pass[bkw]" % f)
        c.last = "bkw"
