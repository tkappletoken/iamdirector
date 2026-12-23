"""長片與交片接縫的開關：環境變數之外，也能從本機設定檔讀（plan_ea79c4 fb2-long 第 5 項後端）。

優先序：**環境變數 > 設定檔 > 預設（關）**。環境變數「有設」＝值不是空字串（設成 off 也算有設，會蓋過設定檔的 on）。

    設定檔   <資料夾>/film_settings.json，例如 {"seam_xfade": true, "seam_xfade_seconds": 0.3}
             沒有這個檔、讀不到、某一項型別不對：那一項當作沒設（不擋開機、不擋送件）

    名稱                 環境變數                         型別
    seam_xfade           STUDIO_FILM_SEAM_XFADE           布林   交片／匯出：接縫畫面淡接（＋交片的接縫品管報告）
    seam_xfade_seconds   STUDIO_FILM_SEAM_XFADE_SECONDS   數字   淡接（與聲音淡出淡入）的秒數，0.05–1.5，預設 0.2
    seam_afade           STUDIO_FILM_SEAM_AFADE           布林   交片／匯出：每段原聲頭尾淡出淡入
    seam_trim            STUDIO_FILM_SEAM_TRIM            布林   交片：首幀接力的那一段去掉第 1 格
    seam_redo            STUDIO_LONG_FILM_SEAM_REDO       布林   交片前接縫不合格只重做那一段（每個接縫最多 1 次）
    long_film            STUDIO_LONG_FILM                 布林   caps 從能力表補、一句話切 6–10 段

讀取介面（給設定頁用，見 docs/agent-executor.md 第 9 節）：
    GET  /api/local/film-settings          → {"items": {名稱: {"on"|"value", "setting", "env", "source", "env_name"}}}
    POST /api/local/film-settings（只有人）  body {名稱: 值 或 null}；null＝刪掉設定檔裡那一項（回到環境變數／預設）
                                           body {"on": null}＝整份設定檔清掉（跟其他開關「on: null 回到預設」同一個寫法）

實際生效的判斷一律走 effective_env()：把設定檔的值補進「環境變數沒設」的那幾個鍵，交給原本只讀環境變數的判斷
（film_seam_xfade／agent_exec.long_film_on…），所以那些判斷本身一行不改，沒有設定檔時跟以前一模一樣。
只用標準庫。
"""
import json
import os

FILE = "film_settings.json"
ON = ("1", "on", "true")
ITEMS = {
    "seam_xfade": ("STUDIO_FILM_SEAM_XFADE", "bool"),
    "seam_xfade_seconds": ("STUDIO_FILM_SEAM_XFADE_SECONDS", "seconds"),
    "seam_afade": ("STUDIO_FILM_SEAM_AFADE", "bool"),
    "seam_trim": ("STUDIO_FILM_SEAM_TRIM", "bool"),
    "seam_redo": ("STUDIO_LONG_FILM_SEAM_REDO", "bool"),
    "long_film": ("STUDIO_LONG_FILM", "bool"),
}
SECONDS_RANGE = (0.05, 1.5)
SECONDS_DEFAULT = 0.2


class SettingsError(ValueError):
    pass


def _path(data_dir):
    return os.path.join(data_dir, FILE)


def _valid(kind, v):
    if kind == "bool":
        return isinstance(v, bool)
    return (not isinstance(v, bool) and isinstance(v, (int, float)) and SECONDS_RANGE[0] <= v <= SECONDS_RANGE[1])


def read(data_dir):
    """設定檔 → {名稱: 值}，只留認得而且型別對的。讀不到回 {}。"""
    if not data_dir:
        return {}
    try:
        with open(_path(data_dir), encoding="utf-8") as f:
            raw = json.load(f)
    except (OSError, ValueError):
        return {}
    return clean(raw)


def clean(raw):
    """存下來的設定（檔案或網頁版每個人的 kv）→ {名稱: 值}，只留認得而且型別對的。"""
    if not isinstance(raw, dict):
        return {}
    return {k: v for k, v in raw.items() if k in ITEMS and _valid(ITEMS[k][1], v)}


def _env_str(kind, v):
    return ("on" if v else "off") if kind == "bool" else str(v)


def effective_env(data_dir, base=None):
    """環境變數（base，預設 os.environ）＋設定檔補上環境變數沒設的鍵 → 新的 dict（不改 os.environ）。"""
    return effective_env_of(read(data_dir), base)


def effective_env_of(setting, base=None):
    """同 effective_env，設定直接給（網頁版：每個人存在 kv 的那一份，clean() 過）。"""
    env = dict(os.environ if base is None else base)
    for k, v in clean(setting).items():
        name, kind = ITEMS[k]
        if not str(env.get(name, "")).strip():
            env[name] = _env_str(kind, v)
    return env


def info(data_dir, base=None):
    """給設定頁：每一項現在生效的值、設定檔的值、環境變數的值、來源（env／file／default）。"""
    return info_of(read(data_dir), base)


def info_of(setting, base=None, only=None):
    """同 info，設定直接給；only：只回這幾項（網頁版只列合併／匯出用得到的接縫設定）。"""
    base = os.environ if base is None else base
    setting = clean(setting)
    out = {}
    for k, (name, kind) in ITEMS.items():
        if only is not None and k not in only:
            continue
        raw = str(base.get(name, "")).strip()
        if raw:
            src = "env"
        elif k in setting:
            src = "file"
        else:
            src = "default"
        row = {"setting": setting.get(k), "env": raw or None, "source": src, "env_name": name}
        if kind == "bool":
            row["on"] = (raw.lower() in ON) if raw else bool(setting.get(k, False))
        else:
            try:
                v = float(raw) if raw else setting.get(k, SECONDS_DEFAULT)
            except ValueError:
                v = SECONDS_DEFAULT
            row["value"] = round(v, 3) if SECONDS_RANGE[0] <= v <= SECONDS_RANGE[1] else SECONDS_DEFAULT
        out[k] = row
    return {"items": out}


def write(data_dir, updates):
    """POST 的 body {名稱: 值 或 None} → 寫回設定檔（None＝刪掉那一項）。不認得或型別不對丟 SettingsError，什麼都不寫。"""
    if updates == {"on": None}:                         # 跟其他開關一樣：on: null＝全部回到預設
        if os.path.exists(_path(data_dir)):
            os.remove(_path(data_dir))
        return
    cur = merged(read(data_dir), updates)
    path = _path(data_dir)
    if not cur:
        if os.path.exists(path):
            os.remove(path)
        return
    tmp = path + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(cur, f)
    os.replace(tmp, path)


def merged(cur, updates, only=None):
    """現在的設定＋POST 的 body {名稱: 值 或 None} → 新的設定（None＝刪掉那一項）。不認得或型別不對丟 SettingsError。
    {"on": None}＝全部清掉。only：只認這幾項（網頁版）。"""
    names = tuple(only) if only is not None else tuple(ITEMS)
    if updates == {"on": None}:
        return {}
    if not isinstance(updates, dict) or not updates:
        raise SettingsError("要給 {名稱: 值}，值是 true／false（秒數是 0.05–1.5 的數字），或 null 回到預設")
    for k, v in updates.items():
        if k not in names:
            raise SettingsError("不認得的設定 %s（認得：%s）" % (k, "、".join(names)))
        if v is not None and not _valid(ITEMS[k][1], v):
            raise SettingsError("%s 要是 %s，或 null 回到預設" % (k, "true／false" if ITEMS[k][1] == "bool"
                                                              else "%s–%s 的數字" % SECONDS_RANGE))
    out = clean(cur)
    for k, v in updates.items():
        if v is None:
            out.pop(k, None)
        else:
            out[k] = v
    return out


def seams(env):
    """合併成一部用的接縫秒數 → (xfade, afade)，沒開的是 None（跟桌面 film_seam_xfade／film_seam_afade 同一條規則）。"""
    xf = str(env.get(ITEMS["seam_xfade"][0], "")).strip().lower() in ON
    af = str(env.get(ITEMS["seam_afade"][0], "")).strip().lower() in ON
    if not (xf or af):
        return None, None
    try:
        d = float(env.get(ITEMS["seam_xfade_seconds"][0]) or SECONDS_DEFAULT)
    except ValueError:
        d = SECONDS_DEFAULT
    d = round(d, 3) if SECONDS_RANGE[0] <= d <= SECONDS_RANGE[1] else SECONDS_DEFAULT
    return (d if xf else None), (d if af else None)


def export_body(body, env):
    """導演台的匯出請求 → (請求, 套了什麼)。seam_xfade 開著、兩段以上、請求裡還沒有轉場積木：pipeline 後面補一塊
    transition（style=fade，總長不變）；seam_afade 開著：影片原聲（有 job 的音軌段）沒有 fade 的補上淡出淡入。
    都沒開（或沒有要補的）：原樣回同一個 dict，請求一個鍵都不差。"""
    xf = str(env.get(ITEMS["seam_xfade"][0], "")).strip().lower() in ON
    af = str(env.get(ITEMS["seam_afade"][0], "")).strip().lower() in ON
    if not (xf or af) or not isinstance(body, dict):
        return body, {}
    try:
        d = float(env.get(ITEMS["seam_xfade_seconds"][0]) or SECONDS_DEFAULT)
    except ValueError:
        d = SECONDS_DEFAULT
    d = round(d, 3) if SECONDS_RANGE[0] <= d <= SECONDS_RANGE[1] else SECONDS_DEFAULT
    out, applied = dict(body), {}
    video = body.get("video") if isinstance(body.get("video"), list) else []
    pipe = body.get("pipeline") if isinstance(body.get("pipeline"), list) else None
    has_tr = any(isinstance(b, dict) and b.get("use") == "transition" for b in pipe or [])
    if xf and len(video) > 1 and not has_tr and (pipe is not None or "pipeline" not in body):
        out["pipeline"] = list(pipe or []) + [{"use": "transition", "params": {"duration": d, "style": "fade"}}]
        applied["seam_xfade"] = d
    if af and isinstance(body.get("audio"), list):
        audio, n = [], 0
        for a in body["audio"]:
            if isinstance(a, dict) and a.get("job") and not a.get("fade"):
                a = dict(a, fade=d)
                n += 1
            audio.append(a)
        if n:
            out["audio"] = audio
            applied["seam_afade"] = d
    return (out, applied) if applied else (body, {})
