import math
import os
import re

FLAG = "STUDIO_PREVIS_PACING"
EPS = 0.01
CJK_RATE, WORD_RATE, PAD = 4.0, 2.5, 0.5
SHOT_MIN, SHOT_MAX = 2, 15
LINE_MAX = 200
CJK = re.compile(r"[㐀-鿿豈-﫿]")
WORD = re.compile(r"[A-Za-z0-9']+")

def enabled(env=None):
    return str((env if env is not None else os.environ).get(FLAG, "off")).strip().lower() in ("on", "1", "true")

def need(line):
    sec = len(CJK.findall(line)) / CJK_RATE + len(WORD.findall(line)) / WORD_RATE + PAD
    return max(SHOT_MIN, math.ceil(sec * 2 - 1e-9) / 2)

def _s(v):
    return ("%.2f" % v).rstrip("0").rstrip(".")

def _len_ok(a, b):
    return SHOT_MIN - EPS <= b - a <= SHOT_MAX + EPS

def check(shots, dur):
    out = []
    order = sorted(shots, key=lambda s: (s["from"], -s["to"]))
    first = order[0]
    if first["from"] > EPS:
        fix = {first["key"]: {"from": 0}} if _len_ok(0, first["to"]) else {}
        out.append({"kind": "start", "shots": [first["key"]], "fix": fix,
                    "text": "開頭 %s 秒沒有鏡頭%s" % (_s(first["from"]), "；可以讓「%s」從 0 秒開始" % first["key"] if fix else "")})
    cover = prev = first
    for b in order[1:]:
        a = cover
        if b["from"] > a["to"] + EPS:
            if _len_ok(a["from"], b["from"]):
                fix, how = {a["key"]: {"to": b["from"]}}, "可以把「%s」拉長到 %s 秒" % (a["key"], _s(b["from"]))
            elif _len_ok(a["to"], b["to"]):
                fix, how = {b["key"]: {"from": a["to"]}}, "可以讓「%s」從 %s 秒開始" % (b["key"], _s(a["to"]))
            else:
                fix, how = {}, ""
            out.append({"kind": "gap", "shots": [a["key"], b["key"]], "fix": fix,
                        "text": "「%s」和「%s」之間有 %s 秒沒有鏡頭（%s–%s 秒）%s" % (a["key"], b["key"], _s(b["from"] - a["to"]),
                                                                    _s(a["to"]), _s(b["from"]), "；" + how if how else "")})
        for a in ([prev] if prev is cover else [prev, cover]):
            if not (b["from"] < a["to"] - EPS and b["to"] > a["to"] + EPS):
                continue
            if _len_ok(a["to"], b["to"]):
                fix, how = {b["key"]: {"from": a["to"]}}, "可以讓「%s」從 %s 秒開始" % (b["key"], _s(a["to"]))
            elif _len_ok(a["from"], b["from"]):
                fix, how = {a["key"]: {"to": b["from"]}}, "可以讓「%s」在 %s 秒結束" % (a["key"], _s(b["from"]))
            else:
                fix, how = {}, ""
            out.append({"kind": "overlap", "shots": [a["key"], b["key"]], "fix": fix,
                        "text": "「%s」和「%s」重疊了 %s 秒，但不是拍同一段%s" % (a["key"], b["key"], _s(a["to"] - b["from"]),
                                                               "；" + how if how else "")})
            break
        if b["to"] > cover["to"]:
            cover = b
        prev = b
    if cover["to"] < dur - EPS:
        fix = {cover["key"]: {"to": dur}} if _len_ok(cover["from"], dur) else {}
        out.append({"kind": "end", "shots": [cover["key"]], "fix": fix,
                    "text": "最後 %s 秒沒有鏡頭（%s–%s 秒）%s" % (_s(dur - cover["to"]), _s(cover["to"]), _s(dur),
                                                         "；可以把「%s」拉長到 %s 秒" % (cover["key"], _s(dur)) if fix else "")})
    for i, s in enumerate(order):
        if not s.get("line"):
            continue
        n = need(s["line"])
        if s["to"] - s["from"] >= n - EPS:
            continue
        to = s["from"] + n
        fix = {}
        if to <= dur + EPS and n <= SHOT_MAX:
            fix = {s["key"]: {"to": to}}
            for t in order[i + 1:]:
                if abs(t["from"] - s["to"]) <= EPS:
                    if _len_ok(to, t["to"]):
                        fix[t["key"]] = {"from": to}
                    else:
                        fix = {}
        out.append({"kind": "line", "shots": [s["key"]], "fix": fix,
                    "text": "「%s」的台詞大約要 %s 秒才唸得完，這一鏡只有 %s 秒%s" % (s["key"], _s(n), _s(s["to"] - s["from"]),
                                                                 "；可以拉長到 %s 秒" % _s(n) if fix else "")})
    return out

def apply_fix(desc, issues):
    import copy
    d = copy.deepcopy(desc)
    by = {s["key"]: s for s in d["shots"]}
    for it in issues:
        for k, v in it["fix"].items():
            by[k].update(v)
    return d
