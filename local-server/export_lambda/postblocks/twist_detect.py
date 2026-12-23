"""反轉偵測（分析積木）：主渲染之前找出反轉點，給 twist／end 寫法的時間用。

PB1：偵測在 render.run() 的 resolve_meme 裡跑，這塊只帶參數；編譯時不產生濾鏡。
M1：多一個執行前掛勾 analyze()：解析字卡／白閃的相對時間（twist／end）。偵測函式由呼叫端注入——
render.run 傳進來的是跟 legacy 共用、只跑一次的那一份，所以 shadow／blocks 不會多跑一次 ffmpeg。
跟 render.resolve_meme 輸出逐字相同（tests/test_postblocks.py 對照）；它原樣留給 legacy。"""
from .base import Block


class TwistDetect(Block):
    id = "twist_detect"
    label = "反轉點"
    stage = "analyze"
    # 11-20 使用回饋 #1-2／#1-3（預設值＝原本的行為，legacy 一字不差）：
    #   hint_weight    allow_cuts 的片子第一個硬切常被當成反轉：候選分數除以 (1＋權重×|候選−作品的 twist_at|)
    #   hint_fallback  偵測不到反轉點時，改用作品設定的 twist_at（hint），並在 warnings 講清楚；不讓整支匯出失敗
    params = {"twist": {"type": "object", "default": {}},
              "hint_weight": {"type": "number", "min": 0, "max": 5, "default": 0},
              "hint_fallback": {"type": "bool", "default": False}}
    DEFAULTS = {"hint_weight": 0, "hint_fallback": False}

    def analyze(self, p, spec, files, detect, body):
        """→ (captions, effects, twist_at)。detect(src) → twist.detect 的結果。偵測不到又用到 twist → RenderError。"""
        import render
        import twist as tw
        self.warnings = []
        caps, effs = spec.get("captions") or [], spec.get("effects") or []
        tcfg = spec.get("twist") or {}
        at = tcfg.get("at")
        if at is None and tcfg.get("auto") and (caps or effs) and spec.get("video"):
            v = spec["video"][0]
            try:
                got = detect(files[v["key"]])
            except tw.TwistError as e:
                raise render.RenderError("偵測反轉點失敗：%s" % e) from None
            pick = got.get("at")
            hint = tcfg.get("hint")
            w = float(p.get("hint_weight") or 0)
            if w > 0 and hint is not None and got.get("candidates"):
                src_hint = float(hint) + v["in"]
                best = max(got["candidates"], key=lambda q: (q.get("score") or 0) / (1 + w * abs(q["t"] - src_hint)))
                pick = best["t"]
            if pick is not None:
                at = round(pick - v["in"], 3)
            elif p.get("hint_fallback") and hint is not None:
                at = round(float(hint), 3)
                self.warnings.append("偵測不到反轉點，改用作品設定的 %s 秒（source: fallback）" % at)
        try:
            out_c = [dict(q, start=tw.resolve(q["start"], at, body), end=tw.resolve(q["end"], at, body)) for q in caps]
            out_e = [dict(e, start=tw.resolve(e["start"], at, body), end=tw.resolve(e["end"], at, body)) for e in effs]
        except tw.TwistError as e:
            raise render.RenderError(str(e)) from None
        return ([q for q in out_c if q["end"] > q["start"]], [e for e in out_e if e["end"] > e["start"]], at)
