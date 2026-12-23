"""Filming Agent 主迴圈端點的純邏輯：桌面本機（local/agent_exec.py）與網頁（web_agent.py）共用同一份。

欄位清單（start／step 收什麼）、payload_extra 與 shot_frames 的清理、規劃時要不要照模型能力表補 caps。
不碰檔案、不打網路、不花錢。只准 import 標準庫與這個套件自己（tests/test_filming_contract.py 守著）。
"""
import os
import re

from . import blockout_frames, dir_controls, executor as fexec

RUN_ID = re.compile(r"^agr_[0-9a-f]{24}$")
# 只給一句話時規劃只是佔位（整句複製成幾段、不拆鏡；docs/agent-first-run.md #4）：明講下一步要 Agent 自己寫鏡頭表
NEXT_DRAFT = ("這只是草稿：你只給了一句需求，規劃把整句平均切段、沒有拆鏡。請先把需求拆成鏡頭表，"
              "寫成 input={\"version\":1,\"segments\":[{\"prompt\":…,\"seconds\":…},…]}（request 只是說明），"
              "再呼叫一次 agent_plan 看預算，確定了才 agent_run(action=start)")
START_KEYS = {"request", "input", "caps", "has_cast_refs", "max_retakes", "target_seconds", "model", "aspect_ratio",
              "resolution", "project_id", "budget", "storyboard", "cast", "payload_extra"}
# 範本作品送件時要多帶的欄位（templates.build 的 shot 裡有、主迴圈的 body 原本沒有的）：只收這兩個
PAYLOAD_EXTRA = ("negative_prompt", "generate_audio")
# STUDIO_WORK_FRAMES 開著時範本作品還多帶這兩個（templates.build 照能力表換好的首尾幀）；關著時 clean_extra 照舊不收
PAYLOAD_EXTRA_FRAMES = ("frame_images", "image_url")
WORK_FRAMES_ENV = "STUDIO_WORK_FRAMES"


def clean_extra(v, frames=False):
    """start 的 payload_extra → 只留 PAYLOAD_EXTRA、型別對的；其他鍵或型別不對丟 ValueError。
    frames（STUDIO_WORK_FRAMES 開著）：多收 frame_images（字串或物件陣列）與 image_url（字串）。"""
    if v is None:
        return {}
    keys = PAYLOAD_EXTRA + (PAYLOAD_EXTRA_FRAMES if frames else ())
    if not isinstance(v, dict) or set(v) - set(keys):
        raise ValueError("payload_extra 只收 %s" % "、".join(keys))
    out = {}
    if frames and v.get("frame_images") is not None:
        fi = v["frame_images"]
        if not isinstance(fi, list) or not 0 < len(fi) <= 2 or not all(isinstance(x, (str, dict)) for x in fi):
            raise ValueError("payload_extra.frame_images 要是 1–2 個的陣列（網址字串或 {frame_type, image_url}）")
        out["frame_images"] = fi
    if frames and v.get("image_url") is not None:
        if not isinstance(v["image_url"], str) or not v["image_url"].strip():
            raise ValueError("payload_extra.image_url 要是字串")
        out["image_url"] = v["image_url"]
    if v.get("negative_prompt") is not None:
        if not isinstance(v["negative_prompt"], str) or len(v["negative_prompt"]) > 2000:
            raise ValueError("payload_extra.negative_prompt 要是 2000 字以內的字串")
        out["negative_prompt"] = v["negative_prompt"]
    if v.get("generate_audio") is not None:
        if not isinstance(v["generate_audio"], bool):
            raise ValueError("payload_extra.generate_audio 要是 true／false")
        out["generate_audio"] = v["generate_audio"]
    return out
# 長片接力（plan_ea79c4 fb2-long／filming-agent_48c0ee long-film），兩個開關都預設關、只看環境變數：
#   STUDIO_LONG_FILM            plan／start 沒帶 caps 時用 model_caps.caps(model) 補（不補就不會接力、也不排接縫）；
#                               只有一句需求、沒有 Agent 的腳本時改用 draft_long（6–10 段）。Agent 寫的腳本永遠優先
#   STUDIO_LONG_FILM_SEAM_REDO  交片前量每個接縫，不合格（SSIM < 門檻）的那一段重做一次（每個接縫最多 1 次，
#                               原因 seam_jump、附分數；重做次數與預估費用寫進交片紀錄 summary.seam_redo）
LONG_FILM_ENV = "STUDIO_LONG_FILM"
SEAM_REDO_ENV = "STUDIO_LONG_FILM_SEAM_REDO"
NEXT_DRAFT_LONG = ("這是長片退路的草稿（STUDIO_LONG_FILM）：照目標秒數切成 6–10 段、每段標上段落位置，內容還是同一句需求。"
                   "你自己寫的分鏡永遠優先：把需求拆成鏡頭表寫成 input，再呼叫一次 agent_plan")


def _clean_shot_frames(v):
    """start 的 shot_frames（只有 STUDIO_WORK_FRAMES 開著才收得進來）→ {鏡號: {first_frame?, last_frame?} 或 {input_references}}。"""
    if v is None:
        return {}
    if not isinstance(v, dict) or len(v) > 30:
        raise ValueError("shot_frames 要是 {鏡號: {…}}（最多 30 鏡）")
    out = {}
    for k, f in v.items():
        if not isinstance(f, dict) or not f or set(f) - {"first_frame", "last_frame", "input_references"}:
            raise ValueError("shot_frames.%s 只能有 first_frame、last_frame 或 input_references" % k)
        if f.get("input_references") and (f.get("first_frame") or f.get("last_frame")):
            raise ValueError("shot_frames.%s：首尾幀跟參考圖只能選一種" % k)
        if any(f.get(x) is not None and not isinstance(f[x], str) for x in ("first_frame", "last_frame")) or \
                (f.get("input_references") is not None and not isinstance(f["input_references"], list)):
            raise ValueError("shot_frames.%s 的型別不對" % k)
        out[str(k)] = f
    return out


def _flag(env, name):
    return str((env if env is not None else os.environ).get(name, "")).strip().lower() in ("1", "on", "true")


def long_film_on(env=None):
    return _flag(env, LONG_FILM_ENV)


def seam_redo_on(env=None):
    return _flag(env, SEAM_REDO_ENV)


def _plan_caps(body, caps_of, env):
    """→ (caps, 要加的警告)。STUDIO_LONG_FILM 沒開、或呼叫端自己給了 caps：原樣（跟以前一樣）。"""
    caps = body.get("caps")
    # 灰模首尾幀真的送（M7-0，STUDIO_BLOCKOUT_SEND）也要照模型能力表規劃：不然 long_plan 不知道這一家收首幀，灰模那幾鏡不會排成 blockout
    if caps is not None or not (long_film_on(env) or blockout_frames.send_on(env)) or caps_of is None:
        return caps, []
    model = body.get("model")
    if not isinstance(model, str) or not model.strip():
        return caps, ["caps_no_model"]                  # 只規劃又沒給 model：補不了，照舊（不接力）
    caps = caps_of(model.strip()) or {}
    warn = ["caps_auto"]
    if (caps.get("first_frame") or {}).get("status") != "ok":
        warn.append("caps_no_first_frame")              # 能力表裡這個模型的首幀沒實測過：不接力
    return caps, warn


STEP_KEYS = {"run", "decision", "event"}
# 呼叫端能送的事件：Agent 自己看片（checked）、按中斷、補好的分鏡（controls）；其他結果只由執行端產生
CALLER_EVENTS = ("checked", "interrupt", "controls")


def gen_body(req, *, model, aspect_ratio, resolution, extra, caps, frames, note):
    """一鏡的 /api/generate body（報價，require_confirmation）。沒有 controls：跟以前一字不差。有：dir_controls.compose(desc, caps) 組
    （提示詞含運鏡／站位／表演；controls、cast 交給伺服器的 cast_refs.prepare；首尾幀照 model_caps 換欄位）。
    note(代碼) 記下沒接上的東西；組不出來丟 executor.ExecutorError。"""
    base = {"model": model, "prompt": req["prompt"], "seconds": int(round(req["seconds"])),
            "aspect_ratio": aspect_ratio, "resolution": resolution, "require_confirmation": True}
    base.update(extra)                          # 沒有附加欄位（一般的 run）：body 跟以前一字不差
    desc = req.get("controls")
    if not desc:
        return base
    try:
        comp = dir_controls.compose(desc, caps)
    except dir_controls.DirControlsError as e:
        raise fexec.ExecutorError("導演控制的描述檔組不出生成輸入：%s" % e) from None
    b = comp["body"]
    for w in comp["warnings"]:
        note("controls:" + w)
    if b.get("model") and b["model"] != model:
        note("controls:model_ignored")         # 這一次拍片的模型固定（報價、上限都照它）
    body = dict(base, prompt=b["prompt"] or base["prompt"])
    if b.get("resolution"):
        body["resolution"] = b["resolution"]
    for k in ("controls", "cast", "cast_shot", "input_references"):
        if k in b:
            body[k] = b[k]
    if b.get("first_frame") or b.get("last_frame"):
        if frames is None:
            raise fexec.ExecutorError("描述檔帶了首尾幀，但沒有 model_caps.frames_payload 可以換欄位")
        try:
            fx, notes = frames(model, b.get("first_frame"), b.get("last_frame"))
        except ValueError as e:                      # model_caps.CapsError：已知會失敗，不送
            raise fexec.ExecutorError(str(e)) from None
        body.update(fx)
        for n in notes:
            note("frames:" + n)
    return body
