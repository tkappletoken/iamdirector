"""轉場（M1，optional＝預設關）：給長片接力用的接縫處理（11-20 使用回饋 #2-9）。

style＝drop_first（預設）：下一段去掉第 1 幀再接（接力片的首幀＝上一段尾幀，重複的那一格去掉就不會頓一下）。
其他 style：接縫處交叉淡化（xfade），說明如下。

**總長不變**：每一段（最後一段除外）尾端先用 tpad 複製最後一格補 D 秒，xfade 從原本的接縫時間開始、長 D 秒，
淡完時下一段剛好從它原本的時間點開始播。所以字幕、聲音、片尾、白閃的時間全部照舊，timing() 不用改。
接力片（下一段首幀＝上一段尾幀）時，淡的就是同一格畫面到下一段，接縫最平順。
聲音不在這裡處理：聲音是獨立的 A1／A2 軌，接縫的聲音淡入淡出交給 audio_fade。

只動 concat 那一個節點：沒開這塊、或只有一段，拼接照舊用 concat（argv 一字不差）。"""
from .base import Block

STYLES = ("drop_first", "fade", "dissolve", "fadeblack", "fadewhite", "smoothleft", "smoothright")


class Transition(Block):
    id = "transition"
    label = "轉場"
    stage = "timeline"
    optional = True
    params = {"duration": {"type": "number", "min": 0.05, "max": 1.5, "default": 0.2},
              "style": {"type": "enum", "values": list(STYLES), "default": "drop_first"}}

    def setup(self, p, c):
        c.transition = {"duration": float(p.get("duration") or 0.2), "style": p.get("style") or "drop_first"}

    def chain(self, c, segs):
        if c.transition["style"] == "drop_first":
            return self.drop_first(c, segs)
        return self.xfade(c, segs)

    def drop_first(self, c, segs):
        """接力片的預設（11-20 實測：下一段去掉第 1 幀再接就很乾淨，不用 xfade）：
        第 2 段起去掉第一格（它跟上一段最後一格是同一張），照常 concat，尾端複製最後一格補回少掉的格數——總長不變。"""
        n = len(segs)
        out, labels = [], [c.vlabels[0]]
        for k in range(1, n):
            out.append("%strim=start_frame=1,setpts=PTS-STARTPTS[vd%d]" % (c.vlabels[k], k))
            labels.append("[vd%d]" % k)
        out.append("%sconcat=n=%d:v=1:a=0[vdc]" % ("".join(labels), n))
        out.append("[vdc]tpad=stop_mode=clone:stop_duration=%s,trim=duration=%s,setpts=PTS-STARTPTS[vcat]"
                   % (round((n - 1) / float(c.fps), 3), round(sum(segs), 3)))
        return out

    def xfade(self, c, segs):
        """→ filtergraph 片段（list），輸出標籤 vcat。segs：每段秒數。

        除了最後一段，每段尾端補 D 秒（複製最後一格）。第 k 個接縫的 xfade 從「前 k 段原長的累計」開始：
        輸出長度＝offset＋下一段的長度，下一段有補就剛好多 D 秒給下一個接縫用，最後一段沒補→總長＝原長。
        接縫兩邊有一段短於 2D 就照舊硬切（先把多補的 D 秒裁掉再 concat），寫警告。"""
        d, style = c.transition["duration"], c.transition["style"]
        n = len(segs)
        short = {k for k in range(1, n) if min(segs[k - 1], segs[k]) < 2 * d}
        if short:
            c.warnings.append("轉場 %s 秒比第 %s 個接縫兩邊片段的一半還長，這幾個接縫照舊硬切"
                              % (d, "、".join(str(k) for k in sorted(short))))
        out = []
        pad = []
        for k, lab in enumerate(c.vlabels):
            if k < n - 1:
                out.append("%stpad=stop_mode=clone:stop_duration=%s[vt%d]" % (lab, d, k))
                pad.append("[vt%d]" % k)
            else:
                pad.append(lab)
        acc, cum = pad[0], 0.0
        for k in range(1, n):
            cum = round(cum + segs[k - 1], 3)
            tag = "vx%d" % k
            if k in short:
                out.append("%strim=duration=%s,setpts=PTS-STARTPTS[%sc]" % (acc, cum, tag))
                out.append("[%sc]%sconcat=n=2:v=1:a=0[%s]" % (tag, pad[k], tag))
            else:
                out.append("%s%sxfade=transition=%s:duration=%s:offset=%s[%s]" % (acc, pad[k], style, d, cum, tag))
            acc = "[%s]" % tag
        out.append("%snull[vcat]" % acc)
        return out
