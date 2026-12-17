"""MCP 精簡模式（forma 參考研究 F5，開關 STUDIO_MCP_LEAN，預設 off）。

工具表有一百多支，每支的說明與 schema 每一輪都要塞進 Agent 的上下文。forma 整個 MCP 只露 4 個入口，
要什麼規格再去拿（漸進揭露），重複觀察只回有變的部分。這裡照那個做法自己寫：開著時工具表只露出

    plan     工具目錄：分組與名字（不帶說明），可以用 query 找
    inspect  一支工具的完整說明與輸入 schema（要用哪支再看哪支）
    act      呼叫任一支工具（{tool, args}）：走原本的 Registry.call，花錢的閘、刪除的閘、動態列、上限一個不少；
             同一個呼叫（同工具同參數）第二次起只回變動的部分（{"delta": true, "changed"/"removed"/"unchanged"}），
             要整份就帶 full: true
    tx       交易式還原（工具表裡有 project_tx 才有；＝act project_tx）

底下的工具表（registry）完全不動；入口只是分派。關著時 Registry.list_tools／call 一字不差（tests/test_mcp_lean.py 守著）。
網頁（studio_mcp）、桌面本機（studio_local 的 /mcp）、命令列的 at-mcp 用的都是同一個 Registry，所以三邊一起有。

增量的基準記在這個程序的記憶體（每把權杖分開、最多 CACHE_MAX 筆、最舊的先丟）；程序重啟就回整份，不會回錯的增量。
只用標準庫。
"""
import collections
import hashlib
import json
import os
import re
import threading

ENTRY = ("plan", "inspect", "act", "tx")
CACHE_MAX = 512
_CACHE = collections.OrderedDict()
_LOCK = threading.Lock()


def on(env=None):
    return str((env if env is not None else os.environ).get("STUDIO_MCP_LEAN", "")).strip().lower() in ("1", "on", "true")


def _group(name):
    return name.split("_", 1)[0]


def _summary(desc, limit=60):
    first = re.split(r"[。\n]", desc or "", 1)[0].replace("**", "")
    return first[:limit]


def _obj(props, required=None):
    d = {"type": "object", "properties": props, "additionalProperties": False}
    if required:
        d["required"] = required
    return d


def entry_tools(reg, Tool):
    """精簡模式的工具（Tool 由 tools.py 傳進來，免得互相 import）。"""
    names = sorted(reg._tools)
    out = [
        Tool("plan",
             "先呼叫這一支：回所有工具的分組與名字（%d 支，不帶說明）。給 query 只回名字或說明含那幾個字的工具，附一句摘要。"
             "要用哪一支，先 inspect 看它的參數，再 act 呼叫。免費。" % len(names),
             _obj({"query": {"type": "string", "maxLength": 40}}),
             lambda a: plan(reg, a.get("query"))),
        Tool("inspect",
             "看一支工具的完整說明與輸入參數（JSON Schema）。tool＝plan 列出來的名字。免費。",
             _obj({"tool": {"type": "string"}}, ["tool"]),
             lambda a: inspect(reg, a["tool"])),
        Tool("act",
             "呼叫一支工具：tool＝名字，args＝照 inspect 的參數。跟直接呼叫那支工具完全一樣（花錢、刪除照原本的規則）。"
             "同一個呼叫第二次起只回有變的欄位（delta）；要整份就帶 full: true。",
             _obj({"tool": {"type": "string"}, "args": {"type": "object"}, "full": {"type": "boolean"}}, ["tool"]),
             lambda a: act(reg, a["tool"], a.get("args") or {}, bool(a.get("full")))),
    ]
    if "project_tx" in reg._tools:
        t = reg._tools["project_tx"]
        out.append(Tool("tx", "交易式還原，跟 act 呼叫 project_tx 一樣：" + (t.description or ""), t.schema,
                        lambda a: reg.call("project_tx", a)))
    return out


def plan(reg, query=None):
    names = sorted(reg._tools)
    if query:
        q = str(query).strip().lower()
        hit = [n for n in names if q in n.lower() or q in (reg._tools[n].description or "").lower()]
        return {"query": query, "tools": {n: _summary(reg._tools[n].description) for n in hit}}
    groups = {}
    for n in names:
        groups.setdefault(_group(n), []).append(n)
    return {"count": len(names), "groups": groups, "next": "inspect 看參數 → act 呼叫"}


def inspect(reg, name):
    t = reg._tools.get(name)
    if t is None:
        return {"error": "沒有這支工具：%s（plan 列得出全部名字）" % name}
    return {"tool": t.name, "description": t.description, "input_schema": t.schema, "spends": bool(t.spends)}


def _who(reg):
    s = reg.session
    raw = "%s|%s" % (getattr(s, "value", "") or "", getattr(s, "base_url", ""))
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()[:16]


def _canon(v):
    return json.dumps(v, ensure_ascii=False, sort_keys=True, separators=(",", ":"), default=str)


def diff(old, new, path=""):
    """(changed {路徑: 新值}, removed [路徑])。只往物件裡走；陣列與純量整個比。"""
    changed, removed = {}, []
    if isinstance(old, dict) and isinstance(new, dict):
        for k in new:
            p = "%s.%s" % (path, k) if path else str(k)
            if k not in old:
                changed[p] = new[k]
            elif _canon(old[k]) != _canon(new[k]):
                c, r = diff(old[k], new[k], p)
                changed.update(c)
                removed.extend(r)
        removed.extend(("%s.%s" % (path, k) if path else str(k)) for k in old if k not in new)
        return changed, removed
    if _canon(old) != _canon(new):
        changed[path or "$"] = new
    return changed, removed


def act(reg, name, args, full=False):
    if name in ENTRY:
        return {"error": "act 不能呼叫入口工具（%s）；直接呼叫它" % name}
    out = reg.call(name, args)
    if not isinstance(out, dict) or "error" in out:
        return out                                      # 錯誤一律整份回，不做增量
    key = "%s|%s|%s" % (_who(reg), name, _canon(args))
    with _LOCK:
        prev = _CACHE.pop(key, None)
        _CACHE[key] = _canon(out)
        while len(_CACHE) > CACHE_MAX:
            _CACHE.popitem(last=False)
    if full or prev is None:
        return out
    changed, removed = diff(json.loads(prev), out)
    if not changed and not removed:
        return {"delta": True, "unchanged": True}
    d = {"delta": True}
    if changed:
        d["changed"] = changed
    if removed:
        d["removed"] = removed
    return d


def reset_cache():
    with _LOCK:
        _CACHE.clear()
