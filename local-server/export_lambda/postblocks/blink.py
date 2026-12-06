from .base import Block, PipelineError, number_list, post_fx_enabled, seam_times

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
