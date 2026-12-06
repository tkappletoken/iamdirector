import math
import os
import re

import studio_tools
import upstream

CJK_PER_SEC = 4.5
EN_WORDS_PER_SEC = 2.5
ACTION_MIN = 1.5
MAX_SHOTS = 60
MAX_PROMPT = 4000

_QUOTE = re.compile(r"「([^」]*)」|『([^』]*)』|“([^”]*)”|\"([^\"]*)\"")
_CJK = re.compile(r"[぀-ヿ㐀-䶿一-鿿가-힯豈-﫿]")
_WORD = re.compile(r"[A-Za-z0-9]+(?:['’][A-Za-z]+)?")
_SENT = re.compile(r"(?<=[。！？!?；;\n])")
_MENTION = re.compile(r"@([^\s@，。、：:「」『』“”\"！？!?,.;；]+)")
_SAYS = re.compile(r"(?:笑著|輕聲|小聲|大聲|低聲|冷冷地|淡淡地)?(?:回答|說道|說|道|問|答|回|喊|叫|念|唸)|"
                   r"\b(?:says?|said|asks?|asked|repl(?:y|ies|ied)|shouts?|shouted|whispers?|whispered)\b", re.I)

def mode():
    v = (os.environ.get("STUDIO_LINE_TIMING") or "").strip().lower()
    return "on" if v == "on" else "off"

def _half_up(x):
    return math.ceil(x * 2 - 1e-9) / 2

def speech(text):
    cjk = len(_CJK.findall(text or ""))
    words = len(_WORD.findall(_CJK.sub(" ", text or "")))
    unit = "zh" if cjk and not words else "en" if words and not cjk else "mix" if cjk else "zh"
    need = cjk / CJK_PER_SEC + words / EN_WORDS_PER_SEC
    return cjk + words, unit, (_half_up(need) if need > 0 else 0)

def _clean(s):
    t = re.sub(r"\s+", " ", _MENTION.sub(r"\1", s or "")).strip()
    t = re.sub(r"(?<=[\u3000-\u9fff\uac00-\ud7af\uff00-\uffef]) | (?=[\u3000-\u9fff\uac00-\ud7af\uff00-\uffef])", "", t)
    return t.strip(" ，。、：:；;！？!?,.")

def _label(s, n=12):
    t = _clean(s)
    return t if len(t) <= n else t[:n] + "…"

def pieces(prompt):
    out, pos, text = [], 0, str(prompt or "")
    for m in _QUOTE.finditer(text):
        before = text[pos:m.start()]
        sents = [s for s in _SENT.split(before) if s.strip()]
        who = ""
        if sents:
            ms = _MENTION.findall(sents[-1])
            if ms:
                who = ms[-1]
            act = "".join(sents)
            if _clean(_SAYS.sub("", _MENTION.sub("", act))):
                out.append({"kind": "action", "text": act.strip()})
        line = next(g for g in m.groups() if g is not None)
        if line.strip():
            out.append({"kind": "line", "text": line, "who": who})
        pos = m.end()
    rest = text[pos:]
    if _clean(rest):
        out.append({"kind": "action", "text": rest.strip()})
    merged = []
    for p in out:
        if merged and p["kind"] == "action" and merged[-1]["kind"] == "action":
            merged[-1]["text"] += p["text"]
        else:
            merged.append(dict(p))
    return merged

def suggest_seconds(model, need, constraints=None):
    rule = studio_tools.seconds_rule(model, constraints)
    if rule.get("allowed"):
        allow = sorted(rule["allowed"])
        hit = next((v for v in allow if v >= need - 1e-9), None)
        top = allow[-1]
    else:
        lo, top = rule.get("min"), rule.get("max")
        hit = math.ceil(need - 1e-9)
        if lo is not None:
            hit = max(hit, lo)
        if top is not None and hit > top:
            hit = None
    if hit is not None and upstream.bad_seconds({"seconds": hit}):
        hit = None
    return hit, top

def shot(prompt, seconds, model=None, constraints=None):
    if upstream.bad_seconds({"seconds": seconds}) or seconds is None:
        return None
    dur = float(seconds)
    ps = pieces(str(prompt or "")[:MAX_PROMPT])
    if not ps:
        return {"segments": [], "lines": [], "need": 0, "fits": True, "suggest": None, "max": None}
    for p in ps:
        if p["kind"] == "line":
            p["units"], p["unit"], p["need"] = speech(p["text"])
        else:
            p["need"] = ACTION_MIN
    need = sum(p["need"] for p in ps)
    acts = [p for p in ps if p["kind"] == "action"]
    lines = [p for p in ps if p["kind"] == "line"]
    if need <= dur + 1e-9:
        extra = dur - need
        grow = acts or lines
        for p in ps:
            p["have"] = p["need"] + (extra / len(grow) if p in grow else 0)
    else:
        left = max(0.0, dur - ACTION_MIN * len(acts)) if lines else dur
        lneed = sum(p["need"] for p in lines) or 1
        for p in ps:
            if p["kind"] == "action":
                p["have"] = ACTION_MIN if lines else dur / len(acts)
            else:
                p["have"] = left * p["need"] / lneed
    segs, t = [], 0.0
    for i, p in enumerate(ps):
        end = dur if i == len(ps) - 1 else min(dur, round(t + p["have"], 1))
        segs.append({"start": round(t, 1), "end": round(end, 1), "kind": p["kind"],
                     "label": _label(p["text"]), "who": p.get("who", "")})
        p["have"] = round(end - t, 1)
        t = end
    fits = all(p["have"] + 1e-9 >= p["need"] for p in lines)
    sug, top = (None, None)
    if not fits:
        sug, top = suggest_seconds(model, need, constraints)
    return {
        "segments": segs,
        "lines": [{"who": p["who"], "units": p["units"], "unit": p["unit"], "need": p["need"], "have": p["have"],
                   "ok": p["have"] + 1e-9 >= p["need"]} for p in lines],
        "need": need, "fits": fits, "suggest": sug, "max": top,
    }

def analyze(body):
    if not isinstance(body, dict) or not isinstance(body.get("shots"), list):
        return 400, {"error": "要帶 shots"}
    shots = body["shots"][:MAX_SHOTS]
    model = body.get("model") if isinstance(body.get("model"), str) else None
    cons = body.get("constraints") if isinstance(body.get("constraints"), dict) else None
    out = []
    for s in shots:
        s = s if isinstance(s, dict) else {}
        sec = s.get("seconds")
        out.append(shot(s.get("prompt"), sec, model, cons) if isinstance(s.get("prompt"), str) else None)
    return 200, {"shots": out}
