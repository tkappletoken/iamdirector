"""介面描述檔的驗證器（M0：純函式，還沒有任何地方讀描述檔）。

Agent 跟使用者討論後寫一份描述檔，之後（M4）渲染器照它組出專屬導演台。M0 先把「能寫什麼」定死：

    {"version": 1, "name": "我的迷因工作台",
     "panels": [
        {"id": "main", "title": "今天要做的",
         "items": [{"type": "text", "text": "先挑範本"},
                   {"type": "step", "label": "1. 範本", "action": "meme.load"},
                   {"type": "button", "label": "匯出", "action": "export.open"}]}]}

規則（仿 postblocks.pure.clean_user：白名單，不認得一律拒絕）：
    * 元素只有 panel／text／step／button；欄位只准下面表裡的，多一個就拒絕（所以 url、html、script、style 都進不來）
    * action 只能是 ui_actions.ACTIONS 的名字；金鑰、錢包、權杖那些功能根本不在表裡
    * 字串一律純文字（渲染時用 textContent），有長度上限；層數固定兩層
    * 花錢的動作（spend=confirm）可以放，但只會打開既有確認單；驗證結果會列出來讓人看見
空描述檔或 None＝預設框架（現在的導演台）。
"""
from . import ui_actions, ui_v2

STORE_KEY = "ui-desc"          # M4：描述檔存在 /api/store 的這一個鍵（每個人一份）
VERSION = 1
MAX_PANELS = 12
MAX_ITEMS = 40
MAX_TEXT = 200
MAX_LABEL = 40
MAX_ID = 32
PANEL_KEYS = {"id", "title", "items"}
ITEM_KEYS = {"text": {"type", "text"}, "step": {"type", "label", "action"}, "button": {"type", "label", "action"}}
TOP_KEYS = {"version", "name", "panels"}
VERSION_V2 = 2                 # v2：多三個選填區塊 layout／theme／flow（filming/ui_v2.py，docs/ui-v2.md）
TOP_KEYS_V2 = TOP_KEYS | set(ui_v2.SECTIONS)


class DescError(ValueError):
    """描述檔不合法。訊息帶位置（panels[0].items[2].action 這種）。"""


def _str(v, where, limit, empty_ok=False):
    if not isinstance(v, str) or (not empty_ok and not v.strip()) or len(v) > limit:
        raise DescError("%s 要是 1–%d 字的文字" % (where, limit))
    if any(ord(c) < 32 and c not in "\n\t" for c in v):
        raise DescError("%s 不准有控制字元" % where)
    return v


def _keys(d, allowed, where):
    if not isinstance(d, dict):
        raise DescError("%s 要是物件" % where)
    extra = set(d) - allowed
    if extra:
        raise DescError("%s 不認得的欄位 %s" % (where, "、".join(sorted(extra))))


def is_default(desc):
    if isinstance(desc, dict) and desc.get("version") == VERSION_V2 and any(k in desc for k in ui_v2.SECTIONS):
        return False                                   # v2：只有主題或流程、沒有面板也算一份描述檔
    return desc is None or desc == {} or (isinstance(desc, dict) and not desc.get("panels"))


def store_value(value):
    """M4：/api/store 寫 ui-desc 之前跑一次（網頁與本機都是）。回要存的那一份（整理過的；預設框架存 null）。
    不合法拋 DescError——寫入擋下，舊的那一份不動。"""
    clean, _summary = validate(value)
    return clean


def strip_local(desc):
    """網頁版寫入前：拿掉只在桌面本機的動作（ui_actions.LOCAL_ONLY，例如 agent.panel）；拿掉之後沒有可按的面板整個不留。
    v2 的 layout／theme／flow 也只在桌面本機：網頁版存成 v1（只留面板）。desc 是 validate 整理過的那一份（或 None）。"""
    if not desc:
        return desc
    if desc.get("version") == VERSION_V2:
        desc = {"version": VERSION, "name": desc["name"], "panels": desc["panels"]}
    panels = []
    for p in desc["panels"]:
        items = [it for it in p["items"] if it.get("action") not in ui_actions.LOCAL_ONLY]
        if any(it["type"] != "text" for it in items):
            panels.append(dict(p, items=items))
    return dict(desc, panels=panels) if panels else None


def client_actions(local=False):
    """給前端渲染器的動作表（manifest 帶過去）：只有 call／spend／label，前端照它呼叫既有掛勾、不另寫一份。
    local＝桌面本機才帶 local 動作（ui_actions.LOCAL_ONLY）；網頁版不帶。"""
    return {k: dict({"call": v["call"], "spend": v["spend"], "label": v["label"]}, **({"args": v["args"]} if v.get("args") else {}))
            for k, v in ui_actions.ACTIONS.items() if local or not v.get("local")}


def client_components(local=False):
    """給前端的元件表（介面描述檔 v2 的 layout 用）：只有 label／mount。v2 只在桌面本機，網頁版不帶。"""
    return {k: {"label": v["label"], "mount": v["mount"]} for k, v in ui_actions.COMPONENTS.items()
            if local or not v.get("local")}


def validate(desc):
    """回 (整理過的描述檔, 摘要)。摘要：{"actions": [...], "confirm_actions": [...]}。預設框架回 (None, 空摘要)。"""
    if is_default(desc):
        return None, {"actions": [], "confirm_actions": []}
    v2 = isinstance(desc, dict) and type(desc.get("version")) is int and desc.get("version") == VERSION_V2
    _keys(desc, TOP_KEYS_V2 if v2 else TOP_KEYS, "描述檔")
    if not v2 and desc.get("version") != VERSION:
        raise DescError("version 要是 %d 或 %d" % (VERSION, VERSION_V2))
    name = _str(desc.get("name", ""), "name", MAX_LABEL, empty_ok=True)
    panels = desc.get("panels")
    if not isinstance(panels, list) or len(panels) > MAX_PANELS:
        raise DescError("panels 要是最多 %d 個的陣列" % MAX_PANELS)
    out, ids, used = [], set(), []
    for i, p in enumerate(panels):
        w = "panels[%d]" % i
        _keys(p, PANEL_KEYS, w)
        pid = _str(p.get("id"), w + ".id", MAX_ID)
        if not all(c.isalnum() or c in "_-" for c in pid) or pid in ids:
            raise DescError("%s.id 要是英數、_、-，而且不重複" % w)
        ids.add(pid)
        items = p.get("items")
        if not isinstance(items, list) or not items or len(items) > MAX_ITEMS:
            raise DescError("%s.items 要是 1–%d 個的陣列" % (w, MAX_ITEMS))
        clean = []
        for j, it in enumerate(items):
            wi = "%s.items[%d]" % (w, j)
            t = it.get("type") if isinstance(it, dict) else None
            if t not in ITEM_KEYS:
                raise DescError("%s.type 只能是 %s" % (wi, "／".join(ITEM_KEYS)))
            _keys(it, ITEM_KEYS[t], wi)
            if t == "text":
                clean.append({"type": t, "text": _str(it.get("text"), wi + ".text", MAX_TEXT)})
                continue
            act = it.get("action")
            if t == "step" and act is None:
                clean.append({"type": t, "label": _str(it.get("label"), wi + ".label", MAX_LABEL)})
                continue
            if not isinstance(act, str) or ui_actions.get(act) is None:
                raise DescError("%s.action 不在動作表裡：%r" % (wi, act))
            used.append(act)
            clean.append({"type": t, "label": _str(it.get("label"), wi + ".label", MAX_LABEL), "action": act})
        out.append({"id": pid, "title": _str(p.get("title"), w + ".title", MAX_LABEL), "items": clean})
    acts = list(dict.fromkeys(used))
    top = {"version": VERSION, "name": name, "panels": out}
    if v2:
        top["version"] = VERSION_V2
        for sec in ui_v2.SECTIONS:                     # 寫入時嚴格：任何一塊不合法整份不存（讀的時候畫面端只忽略那一塊）
            if sec in desc:
                try:
                    top[sec] = ui_v2.validate_section(sec, desc[sec], ids)
                except ui_v2.V2Error as e:
                    raise DescError("%s（%s）" % (e, e.code)) from None
    return (top,
            {"actions": acts, "confirm_actions": [a for a in acts if ui_actions.ACTIONS[a]["spend"] == "confirm"]})


# ── 偏好（prefs，M4 第二期；filming.ui_compose 產、ui2 的 uiPrefsValidate 渲染前再驗，tests 用 node 逐筆對照）──
# 描述檔只管「有哪些面板與按鈕」；prefs 放旁邊（不改描述檔格式）：密度、語言、要不要顯示花費、隱藏哪些進階動作。
PREFS_KEY = "ui-prefs"                                   # /api/store 的鍵（跟 ui-desc 並排）
PREFS_DEFAULT = {"version": 1, "density": "standard", "lang": "zh-TW", "show_budget": True, "previs": False,
                 "agent_panel": True, "hide": [], "confirm_actions": []}
PREFS_ENUM = {"density": ("simple", "standard", "pro"), "lang": ("zh-TW", "en")}
PREFS_BOOL = ("show_budget", "previs", "agent_panel")
PREFS_LISTS = ("hide", "confirm_actions")


def validate_prefs(prefs):
    """prefs → 整理過的（缺的用 PREFS_DEFAULT 補）；None／{}＝None（沒有偏好＝照預設框架）。不合法拋 DescError。"""
    if prefs is None or prefs == {}:
        return None
    _keys(prefs, set(PREFS_DEFAULT), "prefs")
    out = dict(PREFS_DEFAULT, hide=[], confirm_actions=[])
    v = prefs.get("version", 1)
    if isinstance(v, bool) or v != 1:                   # True == 1 在 Python 成立；JS 的 === 不會（兩份驗證器要逐筆相同）
        raise DescError("prefs.version 要是 1")
    for k, allowed in PREFS_ENUM.items():
        if k in prefs:
            if prefs[k] not in allowed:
                raise DescError("prefs.%s 只能是 %s" % (k, "／".join(allowed)))
            out[k] = prefs[k]
    for k in PREFS_BOOL:
        if k in prefs:
            if not isinstance(prefs[k], bool):
                raise DescError("prefs.%s 要是 true／false" % k)
            out[k] = prefs[k]
    for k in PREFS_LISTS:
        if k in prefs:
            v = prefs[k]
            if not isinstance(v, list) or len(v) > len(ui_actions.ACTIONS) or \
                    any(not isinstance(x, str) or ui_actions.get(x) is None for x in v):
                raise DescError("prefs.%s 要是動作表裡的動作名稱" % k)
            out[k] = list(dict.fromkeys(v))
    return out

