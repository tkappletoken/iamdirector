"""對話即介面的規則：人跟外部 Agent 的對話串收什麼字、什麼卡。桌面本機（local/chat_thread.py，SQLite）與網頁版
（web_agent，studio_kv）共用（功能對齊 ④C，plan agent_b38981；從 local/chat_thread.py 搬出來，行為一行不變）。

    卡片 {component, args?}：component 只收元件表（filming.ui_schema.client_components）裡 mount=inline 的 id；
    args 只收平的小物件（鍵是小寫英數底線、值是短字串／數字／布林）。不收 CSS、網址、程式碼。
只用標準庫（桌面版附的 Python 沒有第三方套件）。
"""
import re

TEXT_MAX = 4000
LIST_MAX = 200
ARGS_MAX = 8
ARG_LEN = 200
_ARG_KEY = re.compile(r"^[a-z][a-z0-9_]{0,31}$")
AUTHORS = ("human", "agent")


class ChatError(ValueError):
    pass


def clean_text(text, required=True):
    if text is None:
        text = ""
    if not isinstance(text, str):
        raise ChatError("text 要是字串")
    text = text.strip()
    if required and not text:
        raise ChatError("text 不能是空的")
    if len(text) > TEXT_MAX:
        raise ChatError("text 最多 %d 字" % TEXT_MAX)
    return text


def clean_card(card, components):
    """回整理過的卡片或 None。components＝{id: {label, mount}}（元件表）。"""
    if card is None:
        return None
    if not isinstance(card, dict):
        raise ChatError("card 要是物件 {component, args?}")
    extra = set(card) - {"component", "args"}
    if extra:
        raise ChatError("card 只收 component 與 args，不認得：%s" % "、".join(sorted(extra)))
    cid = card.get("component")
    comp = (components or {}).get(cid) if isinstance(cid, str) else None
    if not comp or comp.get("mount") != "inline":
        ok = sorted(k for k, v in (components or {}).items() if v.get("mount") == "inline")
        raise ChatError("card.component 要是元件表裡能放進卡片的其中一個：%s" % "、".join(ok))
    args = card.get("args", {})
    if args is None:
        args = {}
    if not isinstance(args, dict) or len(args) > ARGS_MAX:
        raise ChatError("card.args 要是物件、最多 %d 個鍵" % ARGS_MAX)
    for k, v in args.items():
        if not _ARG_KEY.match(k):
            raise ChatError("card.args 的鍵只收小寫英數與底線：%s" % k)
        if isinstance(v, bool) or v is None:
            continue
        if isinstance(v, (int, float)):
            continue
        if not isinstance(v, str) or len(v) > ARG_LEN or "<" in v or "://" in v:
            raise ChatError("card.args.%s 要是 %d 字以內的短字串、數字或布林（不收網址、標籤）" % (k, ARG_LEN))
    return {"component": cid, "args": args}
