"""作品每一鏡的首尾幀與參考圖（plan_ea79c4 fb2-long a；開關 STUDIO_WORK_FRAMES，預設關，只在桌面本機）。

開著時：
    create_work（一般分鏡）  shots 的每一鏡可以多帶 first_frame／last_frame（圖片網址或 asset://）或 input_references
                            （[{type, url, role?}]，首尾幀與參考圖擇一，跟 video_quote 同一條規則）。分鏡表本身不變
                            （studio_store.normalize_shots 照舊只留 sid／prompt／seconds），這些另外存在 key(pid)，以 sid 對應，
                            所以人在導演台搬鏡、改提示詞之後還是跟著那一鏡
    work_run                一般作品：每一鏡有存的就帶進主迴圈（agent_exec 的 shot_frames）；
                            範本作品：templates.build 組好的 frame_images／image_url 經 payload_extra 帶進主迴圈（以前會被丟掉）
關著時：create_work 照舊忽略這些鍵、work_run 照舊不帶，跟以前一模一樣。

只用標準庫（桌面版附的 Python 沒有第三方套件）。
"""
import os
import re

ENV = "STUDIO_WORK_FRAMES"
URL_MAX = 2000
REFS_MAX = 9
REF_TYPES = ("image", "video", "audio")
URL_OK = re.compile(r"^(https?://|asset://)\S+$", re.I)
FRAME_KEYS = ("frame_images", "image_url")            # model_caps.frames_payload 換出來的欄位（範本作品走 payload_extra）


class FramesError(ValueError):
    pass


def on(env=None):
    return str((env if env is not None else os.environ).get(ENV, "")).strip().lower() in ("1", "on", "true")


def key(pid):
    """存放的 kv 鍵（跟分鏡表 sb_、範本 tp_ 同一個形狀）。"""
    return "wf_" + str(pid).replace("-", "")[:29]


def _url(v, where):
    if not isinstance(v, str) or not v.strip() or len(v) > URL_MAX or not URL_OK.match(v.strip()):
        raise FramesError("%s 要是圖片網址或 asset://（%d 字內；不收 data URI，先用 asset_upload）" % (where, URL_MAX))
    return v.strip()


def one(s, where):
    """一鏡 → {"first_frame"?, "last_frame"?} 或 {"input_references": [...]}；這一鏡沒帶回 None。"""
    if not isinstance(s, dict):
        return None
    out = {}
    for k in ("first_frame", "last_frame"):
        if s.get(k) not in (None, ""):
            out[k] = _url(s[k], "%s的 %s" % (where, k))
    refs = s.get("input_references")
    if refs not in (None, []):
        if out:
            raise FramesError("%s：首尾幀（first_frame／last_frame）跟參考圖（input_references）只能選一種" % where)
        if not isinstance(refs, list) or len(refs) > REFS_MAX:
            raise FramesError("%s的 input_references 要是最多 %d 個的陣列" % (where, REFS_MAX))
        clean = []
        for i, r in enumerate(refs, 1):
            w = "%s的第 %d 個參考" % (where, i)
            if not isinstance(r, dict) or r.get("type") not in REF_TYPES or set(r) - {"type", "url", "role"}:
                raise FramesError("%s 要是 {type: image／video／audio, url, role?}" % w)
            x = {"type": r["type"], "url": _url(r.get("url"), w)}
            if r.get("role") is not None:
                if not isinstance(r["role"], str) or not 0 < len(r["role"]) <= 40:
                    raise FramesError("%s的 role 要是 40 字以內的字串" % w)
                x["role"] = r["role"]
            clean.append(x)
        out["input_references"] = clean
    return out or None


def clean(shots):
    """create_work 的 shots → [每一鏡的 one() 或 None]（跟 shots 同長度）。不合法丟 FramesError（還沒建作品）。"""
    if not isinstance(shots, list):
        return []
    return [one(s, "第 %d 鏡" % i) for i, s in enumerate(shots, 1)]


def by_sid(board, per_shot):
    """剛建好的分鏡表（normalize_shots 給了 sid）＋clean() → {sid: 這一鏡的}，只留有帶的。"""
    return {b["sid"]: f for b, f in zip(board or [], per_shot) if f and isinstance(b, dict) and b.get("sid")}


def for_run(shots, stored):
    """work_get 的 shots（照現在的順序）＋存的 {sid: …} → 主迴圈的 {鏡號 seg1…: …}（work_run 一般作品的鏡號就是 seg 加順序）。"""
    if not isinstance(stored, dict):
        return {}
    return {"seg%d" % i: stored[s["sid"]] for i, s in enumerate(shots, 1)
            if isinstance(s, dict) and s.get("sid") in stored}
