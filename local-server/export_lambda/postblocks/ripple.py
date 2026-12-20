"""水波轉場（P7 轉場，optional＝預設關；開關 STUDIO_POST_FX）：在指定的接縫前後，畫面像水面一樣波動，
接縫在波動最大的時候切過去，適合進入回憶。

用 geq 畫兩張位移圖（正弦波，強度在接縫那一刻最大、兩邊漸弱）、displace 推動畫面，只處理接縫前後那一小段，
疊回原位置（其他格子原樣通過）。geq／displace 都是 LGPL 濾鏡。總長不變。"""
from .base import Block, PipelineError, number_list, post_fx_enabled, seam_times  # noqa: F401


class Ripple(Block):
    id = "ripple"
    label = "水波轉場"
    stage = "overlay"
    optional = True
    drop_on_fail = True
    params = {"seams": {"type": "text", "max": 64, "default": "1"},
              "seconds": {"type": "number", "min": 0.6, "max": 2.4, "default": 1.2}}

    def validate(self, p):
        number_list(self.id, "seams", p["seams"])
        return p

    def windows(self, p, spec, body):
        seams = seam_times(spec)
        half = float(p["seconds"]) / 2
        out = []
        for k in number_list(self.id, "seams", p["seams"]):
            if k > len(seams):
                raise PipelineError("ripple：沒有第 %d 個接縫" % k)
            T = seams[k - 1]
            out.append((round(max(0.0, T - half), 3), round(min(body, T + half), 3), T))
        return out

    def overlay(self, p, c):
        wins = self.windows(p, c.spec, c.t["body"])
        half = float(p["seconds"]) / 2
        c.graph.append("[%s]split=%d[rpm]%s" % (c.last, len(wins) + 1, "".join("[rps%d]" % i for i in range(len(wins)))))
        cur = "rpm"
        for i, (a, b, T) in enumerate(wins):
            d = round(b - a, 3)
            amp = "%s*max(0,1-abs(T+%s-%s)/%s)" % (max(4, c.H // 22), a, T, round(half, 3))
            for m, wave in (("x", "Y/%d+4*T" % max(8, c.H // 7)), ("y", "X/%d+3*T" % max(8, c.W // 10))):
                c.graph.append("nullsrc=s=%dx%d:r=%d:d=%s,format=gray,geq=lum='128+%s*sin(2*PI*(%s))',format=yuv420p[rp%s%d]"
                               % (c.W, c.H, c.fps, d, amp, wave, m, i))
            c.graph.append("[rps%d]trim=start=%s:end=%s,setpts=PTS-STARTPTS,format=yuv420p[rpc%d]" % (i, a, b, i))
            c.graph.append("[rpc%d][rpx%d][rpy%d]displace=edge=smear,setpts=PTS+%s/TB[rpo%d]" % (i, i, i, a, i))
            c.graph.append("[%s][rpo%d]overlay=eof_action=pass[rpv%d]" % (cur, i, i))
            cur = "rpv%d" % i
        c.last = cur
