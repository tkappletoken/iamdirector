"""變速（M6，optional＝預設關）：整部（含 AI 揭露片尾）畫面與聲音一起加速或放慢，聲音不變調（atempo）。

在聲音混完之後才做（finish 掛勾）：畫面 setpts、聲音 atempo，總長變成 原長÷倍率，輸出的 -t 跟著改。
燒進畫面的字幕、字卡、白閃都在畫面裡，跟著一起變；**軟字幕軌的時間不會跟著變，所以有軟字幕就不做**
（PipelineError → 這塊被拿掉、其他照常）。倍率只收 0.5–2（atempo 一節的範圍，不串接）。"""
from .base import Block, PipelineError


class Speed(Block):
    id = "speed"
    label = "變速"
    stage = "output"
    optional = True
    drop_on_fail = True
    params = {"factor": {"type": "number", "min": 0.5, "max": 2, "default": 1.25}}

    def validate(self, p):
        if p["factor"] == 1:
            raise PipelineError("speed.factor 是 1，等於沒變速")
        return p

    def finish(self, p, c):
        if c.soft:
            raise PipelineError("speed：有軟字幕軌時不能變速（字幕時間不會跟著變）")
        f = round(float(p["factor"]), 4)
        c.graph.append("[%s]setpts=PTS/%s[vspd]" % (c.last, f))
        c.graph.append("[%s]atempo=%s[aspd]" % (c.alast, f))
        c.last, c.alast = "vspd", "aspd"
        c.t = dict(c.t, total=round(c.t["total"] / f, 3))
