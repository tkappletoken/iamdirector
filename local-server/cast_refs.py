"""角色參考圖在後端組（M2 期 2，plan_ea79c4）：Agent 送件時鎖得住臉。

以前只有前端（ui2.html 的 expandCharacters／castRefs／composeShot）會把「@名字」換成角色外觀、
把角色卡的參考圖接進 input_references；Agent 從 MCP／CLI 送件拿不到這一段，生出來的臉每支都不一樣。

這裡照 ui2 r2-04 那一版搬過來（純函式、只用標準庫；正式站與桌面本機共用）：

    expand(text, cards)          @名字 → 外觀描述，長名優先（@小美子 不會先被 @小美 吃掉）
    apply(body, cards, shot)     主體＋換裝（of／range 對到這一鏡）＋自動風格；參考圖照 角色→換裝→場景→道具→風格 排，
                                 去掉重複；有 frame_images（首幀）就不附參考（跟前端一樣互斥）
    prepare(body, load, mode)    送件／報價的入口。body 多收兩欄（都不送上游）：
                                     cast       true＝用角色庫（store 的 characters）；["名字",…]＝角色庫裡這幾個（沒 @ 也附）；
                                                [{name, desc, kind, refs:[{ref, role}], of, range, auto}…]＝直接給卡
                                     cast_shot  第幾鏡（換裝的 range 用；沒給＝1）
                                 沒帶 cast → body 原樣（跟以前一字不差）。

開關 STUDIO_CAST_REFS（保護原則，使用者 11-19）：
    legacy（預設） 收到 cast 也不組，原樣送（cast 欄位拿掉），回應的 cast_refs 寫 applied=false、reason=off
    shadow         照舊送原樣；另外把組好的那份也報價一次（不確認、不花錢），只記「價格一樣／不一樣」的原因代碼
    blocks         送組好的那份
任何一步出錯（卡片壞掉、角色庫讀不到、參考超過模型上限）→ 自動退回原樣送，只記原因代碼，不記內容。

開關 STUDIO_CAST_PROFILE=on|off（預設 off；角色資料、聲音樣本、使用權，plan ovideo-studio-12-05_14462b E1–E3）：
    off  卡片的 profile／voice_sample／rights 一律不看，提示詞與參考包跟以前一字不差
    on   profile 的性別、年齡、身高、體型接在外觀描述後面（「（女，22 歲，身高約 158 公分，纖瘦）」），
         兩個以上有身高的角色同一鏡 → 主體句後面補一句誰比誰高；
         voice_sample 在收音訊參考的模型上當 reference_audio 帶上（不收的模型不帶）；
         rights_check()：用到的角色沒勾使用權 → 擋下報價與送件（不是退回原樣，是錯誤）
"""
import os
import re
import sys

import shot_controls
import studio_tools

MODES = ("legacy", "blocks", "shadow")
SHEET_ORDER = ("char", "outfit", "scene", "prop", "style")
STORE_KEY = "characters"                 # ui2 loadCast()／saveCast() 用的那一個鍵
MAX_CARDS = 50
MAX_NAME = 40
MAX_DESC = 1000
MAX_REFS_PER_CARD = 8
MAX_NOTES = 10                           # 表演筆記（M2 期 2b）：每個角色最多幾條、每條幾字
MAX_NOTE = 200
MAX_VOICE = 80                           # 角色綁定的配音聲音（對嘴第二階段 c）：voice_line 沒給 voice 時用它
REF_OK = re.compile(r"^(asset://|https?://|data:image/)", re.I)
AUDIO_REF_OK = re.compile(r"^(asset://|https?://)", re.I)
GENDERS = ("女", "男", "其他")
BUILDS = ("纖瘦", "勻稱", "結實", "壯碩", "微胖")
MAX_TONE = 80
CN_COUNT = {2: "兩", 3: "三", 4: "四", 5: "五"}


class CastError(ValueError):
    def __init__(self, code):
        super().__init__(code)
        self.code = code


def mode():
    v = os.environ.get("STUDIO_CAST_REFS", "").strip().lower()
    return v if v in MODES else "legacy"


def profile_on():
    """STUDIO_CAST_PROFILE=on|off（預設 off）。只認 on、每次現讀。"""
    return os.environ.get("STUDIO_CAST_PROFILE", "off").strip().lower() == "on"


def _int_in(v, lo, hi):
    if isinstance(v, bool):
        return None
    try:
        n = int(float(v))
    except (TypeError, ValueError):
        return None
    return n if lo <= n <= hi else None


def clean_profile(raw):
    """角色資料：全部選填，不合法的欄位丟掉。沒有任何一欄 → None。"""
    if not isinstance(raw, dict):
        return None
    out = {}
    if raw.get("gender") in GENDERS:
        out["gender"] = raw["gender"]
    age = _int_in(raw.get("age"), 1, 120)
    if age is not None:
        out["age"] = age
    height = _int_in(raw.get("height"), 50, 250)
    if height is not None:
        out["height"] = height
    if raw.get("build") in BUILDS:
        out["build"] = raw["build"]
    if isinstance(raw.get("tone"), str) and raw["tone"].strip():
        out["tone"] = re.sub(r"\s+", " ", raw["tone"]).strip()[:MAX_TONE]
    return out or None


def describe(profile):
    """角色資料 → 「（女，22 歲，身高約 158 公分，纖瘦）」；語氣不進畫面描述。沒有可寫的 → ""。"""
    p = profile or {}
    parts = []
    if p.get("gender"):
        parts.append(p["gender"])
    if p.get("age"):
        parts.append("%d 歲" % p["age"])
    if p.get("height"):
        parts.append("身高約 %d 公分" % p["height"])
    if p.get("build"):
        parts.append(p["build"])
    return "（%s）" % "，".join(parts) if parts else ""


def profiled(cards):
    """角色資料接到外觀描述後面（只動 char）。回新的清單，原卡不改。"""
    out = []
    for c in cards:
        tail = describe(c.get("profile")) if _kind(c) == "char" else ""
        out.append(dict(c, desc=((c.get("desc") or "").strip() or c["name"]) + tail) if tail else c)
    return out


def height_note(used):
    """兩個以上有身高的角色同一鏡：「兩人同框：陳伯比小晴高約 20 公分。」沒有 → ""。"""
    seen, rows = set(), []
    for c in used:
        h = (c.get("profile") or {}).get("height")
        if _kind(c) == "char" and h and c["name"] not in seen:
            seen.add(c["name"])
            rows.append((h, c["name"]))
    if len(rows) < 2:
        return ""
    rows.sort(key=lambda x: -x[0])
    pairs = []
    for (ha, a), (hb, b) in zip(rows, rows[1:]):
        pairs.append("%s和%s差不多高" % (a, b) if ha == hb else "%s比%s高約 %d 公分" % (a, b, ha - hb))
    return "%s人同框：%s。" % (CN_COUNT.get(len(rows), str(len(rows))), "，".join(pairs))


def with_height_note(text, used):
    note = height_note(used)
    if not note:
        return text
    t = (text or "").rstrip()
    return (t + ("" if not t or re.search(r"[。.!！?？]$", t) else "。") + note) if t else note


def audio_cap(model):
    """這個模型最多收幾段音訊參考（0＝不收）。Seedance 2.x 照 studio_tools；minimax-h3 照 12-05 的 /v2/models（references.audio=3）。"""
    lim = studio_tools.reference_limits(model)
    if lim.get("audio"):
        return lim["audio"]
    m = (model or "").lower()
    return 3 if "minimax-h3" in m and not m.startswith("gmi/") else 0


def voice_refs(used, model, have=()):
    """用到的角色的聲音樣本 → reference_audio（模型不收就是空的；超過上限的不帶）。"""
    cap = audio_cap(model) - sum(1 for x in have if isinstance(x, dict) and x.get("type") == "audio")
    out, seen = [], {x.get("url") for x in have if isinstance(x, dict)}
    for c in used:
        vs = c.get("voice_sample") if _kind(c) == "char" else None
        if cap <= len(out) or not vs or vs["ref"] in seen:
            continue
        seen.add(vs["ref"])
        out.append({"type": "audio", "url": vs["ref"], "role": "reference_audio"})
    return out


def _kind(c):
    return c.get("kind") if c.get("kind") in SHEET_ORDER else "char"


def clean_cards(raw):
    """角色卡清單 → 只留認得的欄位與合法的參考圖。不是清單、太多張 → CastError。"""
    if not isinstance(raw, list):
        raise CastError("bad_cards")
    if len(raw) > MAX_CARDS:
        raise CastError("too_many_cards")
    out = []
    for c in raw:
        if not isinstance(c, dict) or not isinstance(c.get("name"), str) or not c["name"].strip():
            continue
        refs = []
        for r in c.get("refs") or []:
            if isinstance(r, dict) and isinstance(r.get("ref"), str) and REF_OK.match(r["ref"].strip()):
                refs.append({"ref": r["ref"].strip(), "role": str(r.get("role") or "")[:20]})
        card = {"name": c["name"].strip()[:MAX_NAME], "desc": str(c.get("desc") or "")[:MAX_DESC],
                "refs": refs[:MAX_REFS_PER_CARD]}
        for k in ("kind", "of", "range"):
            if isinstance(c.get(k), str):
                card[k] = c[k][:MAX_NAME]
        if c.get("auto") is True:
            card["auto"] = True
        if isinstance(c.get("voice"), str) and c["voice"].strip():
            card["voice"] = c["voice"].strip()[:MAX_VOICE]
        notes = [re.sub(r"\s+", " ", n).strip()[:MAX_NOTE] for n in (c.get("notes") or [])
                 if isinstance(n, str) and n.strip()] if isinstance(c.get("notes"), list) else []
        if notes:
            card["notes"] = notes[-MAX_NOTES:]          # 累積的：留最新的幾條
        if profile_on():                                # 開關關著：這三欄一律不留（舊行為一字不差）
            prof = clean_profile(c.get("profile"))
            if prof:
                card["profile"] = prof
            vs = c.get("voice_sample")
            if isinstance(vs, dict) and isinstance(vs.get("ref"), str) and AUDIO_REF_OK.match(vs["ref"].strip()):
                card["voice_sample"] = {"ref": vs["ref"].strip()}
            if c.get("rights") is True:
                card["rights"] = True
        out.append(card)
    return out


def expand(text, cards):
    """ui2 expandCharacters：回 (展開後的字, 用到的卡)。"""
    out = str(text or "")
    used = []
    for c in sorted([c for c in cards if c.get("name")], key=lambda c: -len(c["name"])):
        token = "@" + c["name"]
        if token not in out:
            continue
        used.append(c)
        out = out.replace(token, (c.get("desc") or "").strip() or c["name"])
    return re.sub(r"\s{2,}", " ", out).strip(), used


def in_range(spec, n):
    """ui2 inRange：「2-4,7」包不包含第 n 鏡；空白＝全部。"""
    t = str(spec or "").strip()
    if not t:
        return True
    for part in [p for p in re.split(r"[,，、\s]+", t) if p]:
        m = re.match(r"^(\d+)\s*[-~～–]\s*(\d+)$", part)
        if m and int(m.group(1)) <= n <= int(m.group(2)):
            return True
        if part.isdigit() and int(part) == n:
            return True
    return False


def refs_of(used):
    """ui2 castRefs：角色 → 換裝 → 場景 → 道具 → 風格，同一類照原順序。"""
    order = sorted(enumerate(used), key=lambda x: (SHEET_ORDER.index(_kind(x[1])), x[0]))
    out = []
    for _i, c in order:
        for r in c.get("refs") or []:
            out.append({"type": "image", "url": r["ref"], "role": "reference_image"})
    return out


def apply(body, cards, shot=None, force=()):
    """回 (新的 body, 用到的名字)。force＝沒有 @ 也要附的角色名。"""
    n = shot if isinstance(shot, int) and not isinstance(shot, bool) and shot >= 1 else 1
    prof = profile_on()
    if prof:
        cards = profiled(cards)
    text, used = expand(body.get("prompt"), cards)
    for c in cards:
        if c["name"] in force and c not in used:
            used.append(c)
    if prof:
        text = with_height_note(text, used)
    segs = [text]
    for c in cards:
        if (c.get("kind") == "outfit" and c.get("of") and c not in used and in_range(c.get("range"), n)
                and any(_kind(u) == "char" and u["name"] == c["of"] for u in used)):
            used.append(c)
            d = (c.get("desc") or "").strip()
            if d:
                segs.append("%s wears %s." % (c["of"], re.sub(r"[.。]+$", "", d)))
    for c in used:                           # 表演筆記（M2 期 2b）：用到的角色有筆記才加（舊卡沒有這個欄位＝一字不差）
        if _kind(c) == "char" and c.get("notes"):
            segs.append("Performance (%s): %s." % (c["name"], "; ".join(n.rstrip(".。") for n in c["notes"])))
    for c in cards:
        if c.get("kind") == "style" and c.get("auto") and c not in used:
            used.append(c)
            d = (c.get("desc") or "").strip()
            if d:
                segs.append("Style: " + d)
    out = dict(body, prompt=re.sub(r"\s{2,}", " ", " ".join(s for s in segs if s)).strip())
    refs = refs_of(used)
    if prof and not body.get("frame_images"):
        old = [x for x in body.get("input_references") or [] if isinstance(x, dict)]
        aud = voice_refs(used, body.get("model"), old + refs)
        lim = studio_tools.reference_limits(body.get("model"))
        # 不收純音訊的模型（Seedance 2.0）：沒有任何圖或影片參考就不帶聲音
        if aud and (lim.get("audio_only") is not False or refs or any(x.get("type") in ("image", "video", None) for x in old)):
            refs = refs + aud
    if refs and not body.get("frame_images"):
        old = [x for x in body.get("input_references") or [] if isinstance(x, dict)]
        have = {x.get("url") for x in old}
        add = []
        for r in refs:
            if r["url"] not in have:
                have.add(r["url"])
                add.append(r)
        if add:
            out["input_references"] = old + add
    if refs and labels_on() and not body.get("frame_images"):
        mine = [{"url": r["ref"], "who": c["name"], "kind": _kind(c)} for c in used for r in c.get("refs") or [] if r.get("ref")]
        if mine:
            out[LABEL_FIELD] = [x for x in body.get(LABEL_FIELD) or [] if isinstance(x, dict)] + mine
    return out, [c["name"] for c in used]


# ── 參考圖自動標定（STUDIO_REF_LABELS，預設 off）───────────────────────────────
# 送出前在提示詞最前面寫一句「圖片1 是小晴，圖片2 是場景末班公車，影片1 只參考人物站的位置。」。
# 編號照上游的習慣：圖片、影片各自從 1 數，看的是組好的 input_references 裡的位置（網址對上才算），
# 所以要在角色參考圖、動作模板都接好之後才組。前端（主線第 4 步）在 ref_labels 帶 [{url, who, kind}]；
# Agent／CLI 帶 cast 由後端組參考包的，apply() 自己補上那幾張的標定。關著：ref_labels 一律拿掉、其餘一字不動。
LABEL_FIELD = "ref_labels"
LABEL_KINDS = SHEET_ORDER + ("motion", "previs")
MAX_LABELS = 30


def labels_on():
    """STUDIO_REF_LABELS=on|off（預設 off）。只認 on、每次現讀。"""
    return os.environ.get("STUDIO_REF_LABELS", "off").strip().lower() == "on"


def _label_phrase(kind, who, nums):
    tag = "、".join(nums)
    if kind == "previs":
        return tag + " 只參考人物站的位置"
    if kind == "motion":
        return tag + " 只參考動作"
    if kind == "style":
        return tag + " 只參考畫面風格"
    if not who:
        return ""
    if kind == "outfit":
        return tag + " 是" + who + "的服裝"
    if kind == "scene":
        return tag + " 是場景" + who
    if kind == "prop":
        return tag + " 是道具" + who
    return tag + " 是" + who


def label_line(refs, labels):
    """組好的 input_references ＋ 標定 → 一句中文（沒有對得上的就是空字串）。同一個人、同一種連在一起的併成一段。"""
    by_url = {}
    for x in labels or []:
        if not isinstance(x, dict) or not isinstance(x.get("url"), str) or x.get("kind") not in LABEL_KINDS:
            continue
        who = x.get("who") if isinstance(x.get("who"), str) else ""
        by_url.setdefault(x["url"], (x["kind"], re.sub(r"\s+", " ", who).strip()[:MAX_NAME]))
        if len(by_url) >= MAX_LABELS:
            break
    count = {"image": 0, "video": 0}
    groups = []
    for r in refs or []:
        if not isinstance(r, dict):
            continue
        t = r.get("type") if r.get("type") in count else ("video" if str(r.get("role") or "").endswith("_video")
                                                          else "image" if str(r.get("role") or "").endswith("_image") else None)
        if t is None:
            continue
        count[t] += 1
        hit = by_url.get(r.get("url"))
        if not hit:
            continue
        num = ("圖片" if t == "image" else "影片") + str(count[t])
        if groups and groups[-1][0] == hit and groups[-1][2] == t:
            groups[-1][1].append(num)
        else:
            groups.append((hit, [num], t))
    parts = [p for p in (_label_phrase(k, w, nums) for (k, w), nums, _t in groups) if p]
    return "，".join(parts) + "。" if parts else ""


def with_ref_labels(body):
    """送件與報價都過這一關：拿掉 ref_labels；開著才把標定句接在提示詞最前面。"""
    if not isinstance(body, dict) or LABEL_FIELD not in body:
        return body
    body = dict(body)
    labels = body.pop(LABEL_FIELD)
    if not labels_on() or not isinstance(labels, list) or body.get("frame_images"):
        return body
    line = label_line(body.get("input_references"), labels)
    prompt = body.get("prompt")
    if line and isinstance(prompt, str) and prompt.strip():
        body["prompt"] = line + prompt
    return body


RIGHTS_CODE = "cast_rights_required"


def rights_error(names):
    """沒勾使用權的錯誤（/api 的 error 是給人看的一句話；code、names 給前端認）。"""
    who = "、".join("@" + n for n in names)
    return {"error": "%s 還沒確認使用權，用到%s的鏡頭不能送出。" % (who, "他" if len(names) == 1 else "他們"),
            "code": RIGHTS_CODE, "names": list(names)}


def rights_check(body, load):
    """報價／送件前：用到的角色都勾了使用權才放行。回 (去掉 cast_check 的 body, 錯誤 dict 或 None)。
    要檢查的名字：前端帶的 cast_check（它自己展開了 @名字）＋ cast 欄位指到的角色。開關關著只拿掉 cast_check、不讀庫。"""
    if not isinstance(body, dict):
        return body, None
    body = dict(body)
    check = body.pop("cast_check", None)
    if not profile_on():
        return body, None
    spec = body.get("cast")
    names = [x.strip() for x in check if isinstance(x, str) and x.strip()] if isinstance(check, list) else []
    given = []
    if isinstance(spec, list) and spec and all(isinstance(x, str) for x in spec):
        names += [x.strip() for x in spec if x.strip()]
    elif isinstance(spec, list):
        given = [c for c in spec if isinstance(c, dict)]
    if not names and spec is not True and not given:
        return body, None
    try:
        cards = clean_cards(given) if given else clean_cards(_load(load))
    except CastError:
        return body, {"error": "角色庫讀不到，稍後再試。", "code": RIGHTS_CODE, "names": []}
    if spec is True:
        names += [c["name"] for c in expand(body.get("prompt"), cards)[1]]
    want = set(names) if not given else {c["name"] for c in cards}
    miss = []
    for c in cards:
        if c["name"] in want and _kind(c) == "char" and not c.get("rights") and c["name"] not in miss:
            miss.append(c["name"])
    return body, (rights_error(miss) if miss else None)


def _cards_for(spec, load):
    if spec is True:
        return clean_cards(_load(load)), ()
    if isinstance(spec, list) and spec and all(isinstance(x, str) for x in spec):
        names = {x.strip() for x in spec if x.strip()}
        cards = clean_cards(_load(load))
        if not names <= {c["name"] for c in cards}:
            raise CastError("unknown_name")
        return cards, tuple(names)
    if isinstance(spec, list):
        return clean_cards(spec), ()
    raise CastError("bad_cast")


def _load(load):
    try:
        got = load()
    except Exception:                    # noqa: BLE001 —— 角色庫讀不到：退回原樣送
        raise CastError("store_unavailable")
    return got if isinstance(got, list) else []


def prepare(body, load, mode_now=None):
    """回 (要送的 body, 影子 body 或 None, cast_refs 資訊或 None)。load()＝讀角色庫（store 的 characters）。"""
    body = dict(body)
    spec = body.pop("cast", None)
    shot = body.pop("cast_shot", None)
    controls = body.pop("controls", None)
    if (spec is None or spec is False) and controls is None:
        return body, None, None
    m = mode_now or mode()
    info = {"mode": m, "applied": False}
    if m == "legacy":
        info["reason"] = "off"
        return body, None, info
    try:
        if spec is None or spec is False:
            new, used = dict(body), []
        else:
            cards, force = _cards_for(spec, load)
            new, used = apply(body, cards, shot, force)
        if controls is not None:             # 導演控制＋運鏡積木（shot_controls）：運鏡在最前，其餘欄位接在後面
            try:
                new["prompt"], warn = shot_controls.apply(new.get("prompt"), controls)
            except shot_controls.ControlsError as e:
                raise CastError(e.code)
            if warn:
                info["warnings"] = warn
        # 模型清單會過時（studio_tools 的說法），不拿它擋：只提示，真的不支援時上游會回錯
        if new.get("input_references") != body.get("input_references") and \
                studio_tools.reference_limits(new.get("model")).get("supported") is False:
            info["note"] = "model_may_not_take_refs"
        chk = studio_tools.check_references(new.get("model"), new.get("input_references") or [])
        if chk.get("errors"):
            raise CastError("too_many_refs")
    except CastError as e:
        sys.stderr.write("[cast_refs] fallback=%s\n" % e.code)
        info["reason"] = e.code
        return body, None, info
    except Exception as e:                   # noqa: BLE001 —— 壞了一律退回舊路，只記原因代碼
        sys.stderr.write("[cast_refs] fallback=error:%s\n" % type(e).__name__)
        info["reason"] = "error"
        return body, None, info
    added = len(new.get("input_references") or []) - len(body.get("input_references") or [])
    info.update(used=used, references_added=max(0, added))
    if m == "shadow":
        info["reason"] = "shadow"
        return body, new, info
    info["applied"] = True
    return new, None, info


# 表演筆記在重抽時自動帶入（M3，plan_ea79c4 dir-controls）：重抽／重試沿用原本那張卡的 payload，提示詞是當時組的；
# 這裡把裡面的「Performance (名字): …」換成角色庫現在的筆記（筆記清掉了就拿掉那一段），當時沒有筆記、但提示詞裡
# 有那個角色外觀描述的，補一段。其餘一個字都不動。段落的結尾照 apply／shot_controls 的寫法認：下一段的開頭或字串結尾。
_SEG_END = r"(?= Performance \(| Style: | Lens: | Color: | Light: | Location: | Sound: | Single continuous shot|$)"
MIN_DESC = 8                             # 外觀描述太短（例如只有名字）不拿來比對，免得誤認


def _perf(c):
    return "Performance (%s): %s." % (c["name"], "; ".join(n.rstrip(".。") for n in c["notes"]))


def refresh_notes(body, raw_cards):
    """回 (新的 body, 改到的角色名)。卡片壞掉回原樣（不擋重抽）。"""
    try:
        cards = [c for c in clean_cards(raw_cards if isinstance(raw_cards, list) else []) if _kind(c) == "char"]
    except CastError:
        return body, []
    prompt = body.get("prompt") if isinstance(body, dict) else None
    if not isinstance(prompt, str) or not prompt:
        return body, []
    out, changed = prompt, []
    for c in cards:
        pat = re.compile(r" ?Performance \(%s\): .*?%s" % (re.escape(c["name"]), _SEG_END))
        new = _perf(c) if c.get("notes") else ""
        if pat.search(out):
            got = pat.sub((" " + new) if new else "", out, count=1)
            if got != out:
                out = got
                changed.append(c["name"])
        elif new and len((c.get("desc") or "").strip()) >= MIN_DESC and c["desc"].strip() in out:
            out = out + " " + new
            changed.append(c["name"])
    out = re.sub(r"\s{2,}", " ", out).strip()
    return (dict(body, prompt=out) if changed else body), changed


def price_of(q):
    """報價回應裡可比的那個數（影片確認單的 estimate.points、/quote 的 est_cost 或 price）。"""
    if not isinstance(q, dict):
        return None
    est = q.get("estimate")
    if isinstance(est, dict) and est.get("points") is not None:
        return str(est["points"])
    v = q.get("est_cost", q.get("price"))
    return str(v) if v is not None else None


def shadow_log(old_q, new_q, err=None):
    """shadow 的比對結果：只記原因代碼。"""
    if err is not None:
        code = "error"
    else:
        a, b = price_of(old_q), price_of(new_q)
        code = "price_same" if a == b else "price_diff"
    sys.stderr.write("[cast_refs] shadow=%s\n" % code)
    return code
