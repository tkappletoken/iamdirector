"""灰模首幀進生成的本機那一半（docs/blockout-to-gen.md；plan_ea79c4 M7）：開關、渲染＋驗收、lock_qc 的量測接口。

這裡不上傳、不送件、不花錢：只準備好檔案、量好分數，並決定送哪幾樣（slots／bind）。上傳由呼叫端做
（桌面本機 local/agent_exec.py＋studio_local.blockout_upload，STUDIO_BLOCKOUT_SEND 開著才做；M7-0）。

    STUDIO_BLOCKOUT_FRAMES  legacy（預設）／shadow／on；認不得的值當 legacy
        legacy  什麼都不做（long_plan 的 blockout 段落由呼叫端當成不能用，退回參考圖）
        shadow  本機渲染＋blockout.check；結果只拿來量 lock_qc（生成照舊、首幀照舊）
        on      同 shadow，另外回 upload＝驗過的首幀路徑，交給呼叫端上傳
    STUDIO_BLOCKOUT_SEND    off（預設）／on：on 模式才看。off＝照舊只做 shadow（mode 記 on→shadow）；
                            on＝M7-0：結果多帶 uploads（首幀、尾幀、運鏡片），呼叫端上傳後用 bind() 填進送件
    STUDIO_PREVIS_LOCK_UI   off（預設）／on：3D 預演編輯器多一顆「用灰模當首尾幀」（網頁與桌面同一份 ui2，瀏覽器裡算畫面、上傳、
                            放進 shot.first；跟這裡的 Agent 路徑共用 slots() 這條規則，previs/core.js 的 lockSlots）
    STUDIO_PREVIS_DRAFT     off（預設）／on：shadow 模式改用草稿渲染（blender.render(draft=True)，快 3 倍以上；
                            只量構圖用，所以 on 模式要上傳的首幀永遠用一般模式）
    STUDIO_LOCK_QC          measure（預設）／gate
    STUDIO_LOCK_QC_MIN      0–1；gate 沒設門檻時當成 measure

    prepare(scene, workdir, env=…, render=…) → 這一鏡的灰模首幀準備好了沒有
    measure(shot_key, prepared, generated_video, env=…) → lock_qc 報告（qc_report 形狀，直接進 takes.record_qc）

壞了只降一級：渲染失敗、驗收不合 → fallback 寫原因、stderr 記一行 [blockout] fallback=<代碼>，呼叫端照舊路送。
"""
import os
import sys

from . import blender, blockout, lock_qc

MODES = ("legacy", "shadow", "on")
LOCK_MODES = ("measure", "gate")


def mode(env=None):
    env = os.environ if env is None else env
    v = str(env.get("STUDIO_BLOCKOUT_FRAMES") or "").strip().lower()
    return v if v in MODES else "legacy"


def draft_on(env=None):
    env = os.environ if env is None else env
    return str(env.get("STUDIO_PREVIS_DRAFT") or "").strip().lower() == "on"


def use_draft(env=None):
    """shadow 而且 STUDIO_PREVIS_DRAFT=on 才用草稿渲染（on 模式的首幀之後要上傳，永遠用一般模式）。"""
    return mode(env) == "shadow" and draft_on(env)


def lock_threshold(env=None):
    """gate 而且門檻合法 → 門檻；其他（measure、沒設、壞值）→ None＝只量不判。"""
    env = os.environ if env is None else env
    if str(env.get("STUDIO_LOCK_QC") or "").strip().lower() != "gate":
        return None
    try:
        v = float(env.get("STUDIO_LOCK_QC_MIN"))
    except (TypeError, ValueError):
        return None
    return v if 0 <= v <= 1 else None


SEND_ENV = "STUDIO_BLOCKOUT_SEND"
LOCK_UI_ENV = "STUDIO_PREVIS_LOCK_UI"


def lock_ui_on(env=None):
    """3D 預演編輯器的「用灰模當首尾幀」按鈕（網頁與桌面同一份 ui2；scene_spec.editor_flags → manifest previs_lock_ui）。預設 off。"""
    env = os.environ if env is None else env
    return str(env.get(LOCK_UI_ENV) or "").strip().lower() in ("on", "1", "true")


def send_on(env=None):
    """M7-0：灰模首尾幀真的上傳、填進送件。要 STUDIO_BLOCKOUT_FRAMES=on 而且 STUDIO_BLOCKOUT_SEND=on 兩個都開。"""
    env = os.environ if env is None else env
    return mode(env) == "on" and str(env.get(SEND_ENV) or "").strip().lower() in ("on", "1", "true")


def slots(caps):
    """這一家收哪幾樣灰模 → 依送出順序的清單（previs/core.js 的 lockSlots 是同一條規則，tests/test_blockout_send.py 對照）。

    caps：{first_frame, last_frame, input_references}，值是 True／False（網頁 modelCaps）或 ok／untested／fail（model_caps）。
    首尾幀優先（鎖構圖最直接）；首尾幀跟參考影片不能一起送（伺服器有 frame_images 就不附參考，MCP 也規定擇一），
    所以只有吃不了首幀、但收參考影片的模型才送運鏡片。尾幀只有確定收（True／ok）才送。"""
    def yes(k, strict):
        v = (caps or {}).get(k)
        return v is True or v == "ok" or (not strict and v == "untested")
    if yes("first_frame", False):
        return ["first_frame"] + (["last_frame"] if yes("last_frame", True) else [])
    if yes("input_references", False):
        return ["ref_video"]
    return []


def bind(model, refs, frames_payload, pin_last=False):
    """上傳好的灰模（{kind: "asset://…"}）→ (送件要加的欄位, 提醒代碼)。這一家一樣都吃不了 → raise ValueError。

    frames_payload＝model_caps.frames_payload（照那一家換欄位）。尾幀換不過（那一家只收首幀）就只送首幀、記 last_dropped。"""
    first, last = refs.get("first_frame"), refs.get("last_frame") if pin_last else None
    if first:
        try:
            extra, notes = frames_payload(model, first, last)
            return extra, list(notes)
        except ValueError:
            if not last:
                raise
        extra, notes = frames_payload(model, first, None)
        return extra, list(notes) + ["last_dropped"]
    if refs.get("ref_video"):
        return {"input_references": [{"type": "video", "url": refs["ref_video"], "role": "reference_video"}]}, []
    raise ValueError("沒有可以送的灰模")


def _fallback(out, code):
    out["fallback"] = code
    print("[blockout] fallback=%s" % code, file=sys.stderr)
    return out


def prepare(scene, workdir, env=None, render=None, caps=None, ffprobe=None):
    """→ {"mode", "first_frame": 驗過的灰模首幀路徑或 None, "upload": on 模式才有的上傳候選, "check", "fallback"}。

    render(scene, outdir) 回 {"files": {kind: 路徑}}（預設 blender.render，只用 -b）。workdir 由呼叫端給、由呼叫端清。"""
    m = mode(env)
    out = {"mode": m, "first_frame": None, "upload": None, "check": None, "fallback": None}
    if m == "legacy":
        return out
    if render is None:
        render = (lambda sc, wd: blender.render(sc, wd, draft=True)) if use_draft(env) else blender.render
    try:
        r = render(scene, workdir)
    except Exception as e:                           # noqa: BLE001 — 渲染壞了只降級（Blender、ffmpeg、逾時都算）
        out["error"] = str(e)[:200]
        return _fallback(out, "render")
    sp = blockout.spec(scene, caps or {})
    chk = blockout.check(sp, r.get("files") or {}, ffprobe)
    out["check"] = chk
    if not chk["ok"]:
        return _fallback(out, "check:%s" % chk["problems"][0]["code"])
    out["first_frame"] = r["files"]["first_frame"]
    if m == "on":
        out["upload"] = out["first_frame"]
        if send_on(env):                                 # M7-0：三樣都驗過了，交給呼叫端上傳（形狀只在開關開著時多這一鍵）
            out["uploads"] = {k: r["files"][k] for k in ("first_frame", "last_frame", "ref_video")}
    return out


def preparer(workdir, env=None, render=None, caps=None, ffprobe=None):
    """給 agent_loop.start(blockout=…) 的函式：每一鏡在 workdir/<shot_key> 底下準備。legacy → None（主迴圈什麼都不做）。

    STUDIO_BLOCKOUT_SEND 沒開時主迴圈只拿 first_frame 量 lock_qc、不用 upload，所以實際上就是 shadow
    （結果的 mode 寫 on→shadow，看 log 就知道開關是 on 但只做了 shadow）。開了才是真的 on（帶 uploads）。"""
    env = os.environ if env is None else env
    m = mode(env)
    if m == "legacy":
        return None

    def prepare_shot(shot_key, scene):
        r = prepare(scene, os.path.join(workdir, shot_key), env, render, caps, ffprobe)
        if m == "on" and not send_on(env):
            r["mode"] = "on→shadow"
        return r
    return prepare_shot


def measure(shot_key, prepared, generated_video, env=None, ffmpeg="ffmpeg", aspect_size=None, score=None):
    """生成好之後：生成的第一格 vs 灰模首幀 → lock_qc 報告。沒有灰模首幀（legacy／降級）回 None。"""
    if not prepared or not prepared.get("first_frame"):
        return None
    return lock_qc.measure(shot_key, prepared["first_frame"], generated_video, ffmpeg, lock_threshold(env), aspect_size,
                           score)
