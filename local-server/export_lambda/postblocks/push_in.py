"""裁切推近（M6 運鏡的後製補強，optional＝預設關）：整個本體從原尺寸慢慢放大到 amount 倍、裁回中間，假裝鏡頭往前推。

濾鏡只用 scale（eval=frame，每格重算尺寸）＋crop，不用 zoompan（慢，而且會改掉影格率）；兩個都是 LGPL，
桌面版附的 ffmpeg 也有。放在 overlay 階段：照管線陣列的順序，排在字卡、白閃前面時字卡不會跟著放大；
AI 揭露片尾（append）接在本體後面，不受影響。軟字幕軌是另一條軌，不受影響。

⚠ 開關 STUDIO_POSTBLOCK_PUSH_IN（預設關）沒開就不進 REGISTRY，catalog 一字不差（tests/test_postblock_push_in.py 守著）。
  **開關要等 Lambda 部署包換成新版之後才准打開**：網頁匯出在 Lambda 上跑，舊的部署包不認得這塊積木，畫面又列得出它，
  匯出就會失敗。跟 21h 一起進網頁映像時開關維持關；Lambda 的部署包更新是動正式站，要當次去問使用者。
"""
import os

from .base import Block, PipelineError

ENV = "STUDIO_POSTBLOCK_PUSH_IN"


def enabled():
    return os.environ.get(ENV, "").strip().lower() in ("1", "on", "true")


class PushIn(Block):
    id = "push_in"
    label = "裁切推近"
    stage = "overlay"
    optional = True
    drop_on_fail = True
    params = {"amount": {"type": "number", "min": 1.02, "max": 1.3, "default": 1.1},
              "ease": {"type": "enum", "values": ["linear", "in_out"], "default": "linear"}}

    def validate(self, p):
        return p

    @staticmethod
    def zoom(p, body):
        """t 秒的放大倍率（ffmpeg 運算式）：0 秒 1 倍，本體最後 amount 倍。"""
        a = round(float(p["amount"]) - 1, 4)
        u = "min(t/%s\\,1)" % round(float(body), 3)
        if p["ease"] == "in_out":
            u = "(0.5-0.5*cos(PI*%s))" % u
        return "(1+%s*%s)" % (a, u)

    def filters(self, p, W, H, body):
        if not body or body <= 0:
            raise PipelineError("push_in：本體長度是 0，沒辦法推近")
        z = self.zoom(p, body)
        return ("scale=w='trunc(%d*%s/2)*2':h='trunc(%d*%s/2)*2':eval=frame,crop=%d:%d:(iw-%d)/2:(ih-%d)/2,setsar=1"
                % (W, z, H, z, W, H, W, H))

    def overlay(self, p, c):
        c.graph.append("[%s]%s[vpush]" % (c.last, self.filters(p, c.W, c.H, c.t["body"])))
        c.last = "vpush"
