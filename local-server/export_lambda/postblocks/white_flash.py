"""白閃：drawbox 填滿白色（基本濾鏡，不需要 freetype）。同一塊裡的每一次白閃串成一個節點。

M1：濾鏡由這塊積木自己產生（render.flash_filters 原樣留給 legacy；預設輸出逐字相同）。"""
from .base import Block


def flash_filters(effects):
    return ["drawbox=x=0:y=0:w=iw:h=ih:color=white@1:t=fill:enable='between(t,%s,%s)'" % (e["start"], e["end"])
            for e in effects if e.get("type") == "white_flash"]


class WhiteFlash(Block):
    id = "white_flash"
    label = "白閃"
    stage = "overlay"
    params = {"items": {"type": "list", "default": []}}

    def overlay(self, p, c):
        fx = flash_filters(p.get("items") or [])
        if fx:
            c.graph.append("[%s]%s[vfx]" % (c.last, ",".join(fx)))
            c.last = "vfx"
