"""頭暈（P7 特效，optional＝預設關；開關 STUDIO_POST_FX）：指定的那幾鏡開頭閃一下白、畫面晃動帶點模糊、配一段心跳聲。

只用 LGPL 濾鏡（split／trim／crop／scale／gblur／overlay／drawbox／aevalsrc／adelay／amix），桌面版附的 ffmpeg 也有。
畫面：把那一段複製出來、放大一點再用正弦函數左右上下晃、輕微模糊，疊回原位置（overlay eof_action=pass：
  那一段以外的格子原樣通過）；開頭用 drawbox 閃白 0.1 秒。
聲音：心跳（兩下一組，每 0.8 秒一次）用 aevalsrc 合成，不用素材；在聲音混完之後（finish 掛勾）疊進去，總長不變。
放在 overlay 階段：排在字卡、白閃前面時字卡不會跟著晃。"""
from .base import Block, PipelineError, number_list, post_fx_enabled, shot_spans  # noqa: F401

SHAKE = {"light": (0.92, 0.025), "medium": (0.9, 0.04), "strong": (0.86, 0.06)}
BEAT = ("0.9*sin(2*PI*48*t)*exp(-30*mod(t,0.8))+0.7*sin(2*PI*42*t)*exp(-30*mod(t+0.58,0.8))")


class Dizzy(Block):
    id = "dizzy"
    label = "頭暈"
    stage = "overlay"
    optional = True
    drop_on_fail = True
    params = {"shots": {"type": "text", "max": 64, "default": "1"},
              "seconds": {"type": "number", "min": 0.5, "max": 4, "default": 1.5},
              "shake": {"type": "enum", "values": list(SHAKE), "default": "medium"},
              "flash": {"type": "bool", "default": True},
              "heartbeat": {"type": "bool", "default": True}}

    def validate(self, p):
        number_list(self.id, "shots", p["shots"])
        return p

    def spans(self, p, spec):
        all_ = shot_spans(spec)
        out = []
        for k in number_list(self.id, "shots", p["shots"]):
            if k > len(all_):
                raise PipelineError("dizzy：沒有第 %d 鏡" % k)
            a, b = all_[k - 1]
            out.append((a, round(min(b, a + float(p["seconds"])), 3)))
        return out

    def overlay(self, p, c):
        zoom, amp = SHAKE[p["shake"]]
        spans = self.spans(p, c.spec)
        c.graph.append("[%s]split=%d[dzm]%s" % (c.last, len(spans) + 1, "".join("[dzs%d]" % i for i in range(len(spans)))))
        cur = "dzm"
        for i, (a, b) in enumerate(spans):
            c.graph.append(
                "[dzs%d]trim=start=%s:end=%s,setpts=PTS-STARTPTS,crop=w=iw*%s:h=ih*%s:"
                "x='(iw-ow)/2+iw*%s*sin(2*PI*3*t)':y='(ih-oh)/2+ih*%s*sin(2*PI*2.3*t+1)',"
                "scale=%d:%d,gblur=sigma=1.5,setsar=1,setpts=PTS+%s/TB[dzo%d]" % (i, a, b, zoom, zoom, amp, amp, c.W, c.H, a, i))
            c.graph.append("[%s][dzo%d]overlay=eof_action=pass[dzv%d]" % (cur, i, i))
            cur = "dzv%d" % i
        if p["flash"]:
            fx = ",".join("drawbox=x=0:y=0:w=iw:h=ih:color=white@0.85:t=fill:enable='between(t,%s,%s)'" % (a, round(a + 0.1, 3))
                          for a, _b in spans)
            c.graph.append("[%s]%s[dzf]" % (cur, fx))
            cur = "dzf"
        c.last = cur

    def finish(self, p, c):
        if not p["heartbeat"]:
            return
        spans = self.spans(p, c.spec)
        labs = []
        for i, (a, b) in enumerate(spans):
            c.graph.append("aevalsrc=exprs='0.6*(%s)|0.6*(%s)':s=48000:c=stereo:d=%s,adelay=delays=%d:all=1[dzh%d]"
                           % (BEAT, BEAT, round(b - a, 3), int(round(a * 1000)), i))
            labs.append("[dzh%d]" % i)
        c.graph.append("[%s]%samix=inputs=%d:duration=first:dropout_transition=0:normalize=0[dza]"
                       % (c.alast, "".join(labs), len(labs) + 1))
        c.alast = "dza"
