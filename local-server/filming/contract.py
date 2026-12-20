"""積木契約：生成、後製、介面三條線的每一塊積木都照這份宣告。

一塊積木的宣告是一個 dict（純資料，Agent 讀得懂、測試比得了）：

    id          積木名字（kebab 或 snake，全小寫）
    line        gen（生成）／post（後製）／ui（介面）
    stage       該線上的階段（GEN_STAGES／後製沿用 postblocks.STAGES）
    label       畫面上的名字
    spends      會不會花錢（True 的一律要有預覽／報價，執行要過確認單或預先授權）
    preview     怎麼預覽：quote（報價，免費）／dry_run（只編譯不執行）／none
    qc          執行後交不交品管報告（qc_report 的形狀）
    redo        能局部重做的範圍：shot（單鏡）／line（單句）／step（單一步）；空＝只能整條重跑
    api         [(method, path)]：網頁版或本機有的 HTTP 端點
    mcp         MCP 工具名
    cli         CLI 指令（'video create' 這種全名）
    local_agent 桌面本機的 Agent 叫不叫得到（AGENT_ALLOWED 有放行）
    front_only  只存在前端（ui2）的關鍵邏輯，Agent 叫不到——寫出來才看得到缺口

grade() 照兩把尺打分：
    A Agent 叫得動     有 api、mcp、cli，而且本機 Agent 也叫得到，花錢的有預覽（沒有就記 no_preview），
                       沒有只在前端的關鍵邏輯
    B 結果可以檢查     交品管報告，而且至少能重做一種局部範圍
"""

GEN_STAGES = ("script", "storyboard", "cast", "generate", "select", "qc", "sound", "publish", "template")
POST_STAGES = ("analyze", "source", "timeline", "overlay", "append", "text", "audio", "output")
UI_STAGES = ("panel",)
LINES = {"gen": GEN_STAGES, "post": POST_STAGES, "ui": UI_STAGES}
PREVIEWS = ("quote", "dry_run", "none")
REDO_SCOPES = ("shot", "line", "step")
METHODS = ("GET", "POST")
KEYS = ("id", "line", "stage", "label", "spends", "preview", "qc", "redo", "api", "mcp", "cli",
        "local_agent", "front_only")


class ContractError(ValueError):
    """宣告不合法。訊息帶積木 id 與欄位。"""


def _need(cond, bid, msg):
    if not cond:
        raise ContractError("%s：%s" % (bid or "?", msg))


def check(spec):
    """驗一份積木宣告，回整理過的（tuple 化、補預設）。"""
    _need(isinstance(spec, dict), None, "宣告要是 dict")
    bid = spec.get("id")
    _need(isinstance(bid, str) and bid and bid == bid.lower() and len(bid) <= 40
          and all(c.isalnum() or c in "_-" for c in bid), bid, "id 要是小寫英數、_ 或 -")
    extra = set(spec) - set(KEYS)
    _need(not extra, bid, "不認得的欄位 %s" % "、".join(sorted(extra)))
    line = spec.get("line")
    _need(line in LINES, bid, "line 只能是 %s" % "／".join(LINES))
    _need(spec.get("stage") in LINES[line], bid, "stage 不在 %s 線的階段表裡" % line)
    _need(isinstance(spec.get("label"), str) and spec["label"].strip(), bid, "要有 label")
    for k in ("spends", "qc", "local_agent"):
        _need(isinstance(spec.get(k, False), bool), bid, "%s 要是 true／false" % k)
    prev = spec.get("preview", "none")
    _need(prev in PREVIEWS, bid, "preview 只能是 %s" % "／".join(PREVIEWS))
    redo = tuple(spec.get("redo") or ())
    _need(all(r in REDO_SCOPES for r in redo), bid, "redo 只能是 %s" % "／".join(REDO_SCOPES))
    api = tuple(tuple(a) for a in spec.get("api") or ())
    _need(all(len(a) == 2 and a[0] in METHODS and isinstance(a[1], str) and a[1].startswith("/")
              for a in api), bid, "api 要是 (GET|POST, /路徑)")
    for k in ("mcp", "cli", "front_only"):
        v = spec.get(k) or ()
        _need(isinstance(v, (list, tuple)) and all(isinstance(x, str) and x.strip() for x in v),
              bid, "%s 要是字串清單" % k)
    out = dict(spec, spends=bool(spec.get("spends")), preview=prev, qc=bool(spec.get("qc")), redo=redo, api=api,
               mcp=tuple(spec.get("mcp") or ()), cli=tuple(spec.get("cli") or ()),
               local_agent=bool(spec.get("local_agent")), front_only=tuple(spec.get("front_only") or ()))
    return out


def grade(spec):
    """回 {"A": ok|part|no, "B": ok|part|no, "gaps": [原因代碼…]}。原因代碼穩定，測試與 plan 都引用。"""
    s = check(spec)
    gaps = []
    if not s["api"]:
        gaps.append("no_api")
    if not s["mcp"]:
        gaps.append("no_mcp")
    if not s["cli"]:
        gaps.append("no_cli")
    if not s["local_agent"]:
        gaps.append("no_local_agent")
    if s["front_only"]:
        gaps.append("front_only")
    if s["spends"] and s["preview"] == "none":
        gaps.append("no_preview")
    a_gaps = list(gaps)
    if not s["qc"]:
        gaps.append("no_qc")
    if not s["redo"]:
        gaps.append("no_redo")
    b_gaps = [g for g in gaps if g in ("no_qc", "no_redo")]
    have_any = bool(s["api"] or s["mcp"] or s["cli"])
    a = "ok" if not a_gaps else ("part" if have_any else "no")
    b = "ok" if not b_gaps else ("part" if len(b_gaps) == 1 else "no")
    return {"A": a, "B": b, "gaps": gaps}
