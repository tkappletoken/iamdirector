"""後製積木的共通介面（plan post-blocks_4502ed，PB1）。

一塊積木＝一個 Block 子類別，放在 postblocks/<id>.py，在 postblocks/__init__.py 的 REGISTRY 登記一行。
**只准 import 標準庫、postblocks 自己、以及 render／twist**（Lambda、桌面版、伺服器三邊都要跑它）。

積木宣告：
    id      管線裡的名字（{"use": id}）
    label   畫面上的名字
    stage   畫面分組與排序範圍：analyze／source／timeline／overlay／append／text／audio／output
            階段之間的先後固定（STAGES 的順序）；只有 overlay 的積木照管線陣列的順序（使用者可以拖）
    locked  True＝必要（不能刪、不能關，缺了自動補）
    params  參數表：{名字: {"type": time|number|enum|text|bool|list|object, …}}——畫面表單與驗證都從這裡長出來

編譯時呼叫的掛勾（有寫的才呼叫；參數 p＝這塊積木整理過的參數，c＝編譯中的 Ctx）：
    clip(p, c, k, v, chain)   source：往第 k 段 V1 的濾鏡鏈裡填自己那一格（chain 是 dict：head／rate／frame／tail）
    timeline(p, c)            timeline：拼接、補黑
    overlay(p, c)             overlay：疊在本體上（白閃、迷因字卡）
    append(p, c)              append：接在本體後面（AI 揭露片尾）
    text(p, c)                text：交出字幕層要寫的東西（字幕句、片頭片尾、片尾文字）；字幕層由編譯器統一寫一份 ASS
    audio_clip(p, c, k, a)    audio：每一段聲音的濾鏡（回 dict：fade 等）
    output(p, c)              output：輸出參數

PB1 的積木是從 render.plan() 原樣拆出來的：同一份規格，編譯出來的 ffmpeg argv 必須逐字相同
（tests/test_postblocks.py 的對照）。
"""

STAGES = ("analyze", "source", "timeline", "overlay", "append", "text", "audio", "output")


class PipelineError(ValueError):
    """管線不合法（積木不認得、參數不對、放錯階段）。訊息帶積木與欄位。"""


class Block:
    id = ""
    label = ""
    stage = ""
    locked = False
    params = {}
    # optional＝不在舊規格轉出來的預設組合裡（PB4 之後的新積木）：畫面預設關著，要使用者或 Agent 自己打開。
    # 這樣新積木永遠不會讓舊的匯出多做一件事（保護原則：只准多加）。
    optional = False
    # passes＞1＝要整段先算完才能做（例如 loudnorm 兩趟）：編譯器在它那裡切段，中間檔用 ffv1＋pcm（無損、LGPL 內建）
    passes = 1
    # passes＞1 的積木：量測那一趟的 stderr 怎麼讀（render._run_steps 認得的名字，例如 loudnorm）
    capture = None

    def defaults(self):
        return {k: v.get("default") for k, v in self.params.items() if "default" in v}

    def check(self, p):
        """參數表的型別與範圍。細規則子類別覆寫 validate()。回整理過的參數。"""
        out = self.defaults()
        for k, v in (p or {}).items():
            spec = self.params.get(k)
            if spec is None:
                raise PipelineError("%s：不認得的參數 %s" % (self.id, k))
            out[k] = _check_value(self.id, k, spec, v)
        return self.validate(out)

    def validate(self, p):
        return p


def _check_value(bid, name, spec, v):
    t = spec.get("type")
    where = "%s.%s" % (bid, name)
    if v is None and spec.get("nullable"):
        return None
    if t == "bool":
        if not isinstance(v, bool):
            raise PipelineError("%s 要是 true／false" % where)
        return v
    if t == "enum":
        if v not in spec["values"]:
            raise PipelineError("%s 只能是 %s" % (where, "／".join(map(str, spec["values"]))))
        return v
    if t == "number":
        if isinstance(v, bool) or not isinstance(v, (int, float)):
            raise PipelineError("%s 要是數字" % where)
        if ("min" in spec and v < spec["min"]) or ("max" in spec and v > spec["max"]):
            raise PipelineError("%s 要在 %s–%s 之間" % (where, spec.get("min"), spec.get("max")))
        return v
    if t == "text":
        if not isinstance(v, str) or len(v) > spec.get("max", 10000):
            raise PipelineError("%s 要是最多 %d 字的文字" % (where, spec.get("max", 10000)))
        return v
    if t in ("list", "object", "time"):
        # 這三種的內容已經由 render.validate／twist.clean_meme 驗過（PB1 沿用同一份規則，不另寫第二份）
        return v
    raise PipelineError("%s：參數表寫了不認得的型別 %r" % (where, t))


# ── P7 特效與轉場（頭暈、眨眼轉場、水波轉場）：開關 STUDIO_POST_FX 預設關，沒開就不登記（同 push_in 的做法）──
POST_FX_ENV = "STUDIO_POST_FX"


def post_fx_enabled():
    import os
    return os.environ.get(POST_FX_ENV, "").strip().lower() in ("1", "on", "true")


def number_list(bid, name, text, limit=16):
    """'1,3' → [1, 3]（1 起算、去重、照大小排）。格式不對拋 PipelineError。"""
    parts = [x.strip() for x in str(text or "").split(",")]
    if not parts or len(parts) > limit or not all(x.isdigit() and 0 < int(x) < 1000 for x in parts):
        raise PipelineError("%s.%s 要是用逗號分開的編號，例如 1,3" % (bid, name))
    return sorted({int(x) for x in parts})


def seam_times(spec):
    """本體時間軸上每個接縫的秒數（第 k 個接縫＝前 k 段的長度和）。"""
    out, acc = [], 0.0
    for v in spec["video"][:-1]:
        acc = round(acc + v["out"] - v["in"], 3)
        out.append(acc)
    return out


def shot_spans(spec):
    """每一鏡在本體時間軸上的 (開始, 結束)。"""
    out, acc = [], 0.0
    for v in spec["video"]:
        end = round(acc + v["out"] - v["in"], 3)
        out.append((acc, end))
        acc = end
    return out
