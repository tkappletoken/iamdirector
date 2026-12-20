"""後製積木（post blocks，plan post-blocks_4502ed）。

一塊積木一支檔，在這裡的 REGISTRY 登記一行。**刻意不做動態載入**（理由同 providers：桌面版沒有套件管理，
掃使用者目錄＝任意程式執行）。這個套件只准 import 標準庫、postblocks 自己、render／twist。

    REGISTRY             id → 積木類別
    pipeline_from_spec   舊的匯出規格（render.validate 之後的形狀）→ 管線
    normalize            驗管線：積木認得、參數對、階段順序對、必要的積木都在
    compile_spec         舊規格 → 管線 → ffmpeg argv（不寫檔）
    ENGINES／engine_of   POSTBLOCKS_ENGINE 的三個值與解析（render.plan_select 用）

舊的 render.plan() 一行都沒刪：預設（legacy）仍然走它。
"""
import os

from .audio_clip import AudioClip
from .audio_fade import AudioFade
from .base import STAGES, Block, PipelineError  # noqa: F401
from .clip_trim import ClipTrim
from .compile import check_order, compile_pipeline  # noqa: F401
from .concat import Concat
from .disclosure import Disclosure
from .encode import Encode
from .fit import Fit
from .format import Format                   # M1（必要，參數從規格來）
from .transition import Transition           # M1（optional，接縫交叉淡化）
from .seam_check import SeamCheck            # M1（optional，接縫 SSIM 品管；只量不改畫面）
from .fps import Fps
from .meme_captions import MemeCaptions
from .mix import Mix
from .pad_black import PadBlack
from .pure import catalog, clean_user, merge, preview  # noqa: F401
from .subtitles import Subtitles
from .titles import Titles
from .twist_detect import TwistDetect
from .white_flash import WhiteFlash
from .video_fade import VideoFade            # PB4（optional）
from .music_duck import MusicDuck            # PB4（optional）
from .loudness import Loudness               # PB4（optional，兩趟）
from .watermark import Watermark             # M6（optional，浮水印／logo）
from .color_grade import ColorGrade          # M6（optional，調色）
from .speed import Speed                     # M6（optional，變速；混完之後的 finish 掛勾）
from .cover import Cover                     # M6（optional，封面縮圖；成片做好之後才取，不動 argv）
from .dub_align import DubAlign              # M6（optional，配音對齊：長過那一鏡就加速或剪尾）
from . import push_in as _push_in             # M6（optional，裁切推近；開關 STUDIO_POSTBLOCK_PUSH_IN 預設關）
from .dizzy import Dizzy                       # P7（optional，頭暈；開關 STUDIO_POST_FX 預設關）
from .blink import Blink                       # P7（optional，眨眼轉場；同一個開關）
from .ripple import Ripple                     # P7（optional，水波轉場；同一個開關）
from .base import POST_FX_ENV, post_fx_enabled

REGISTRY = {b.id: b for b in (TwistDetect, SeamCheck, Format, ClipTrim, Fps, Fit, Transition, Concat, PadBlack, WhiteFlash, MemeCaptions, VideoFade,
                              Disclosure, Subtitles, Titles, AudioClip, AudioFade, MusicDuck, Mix, Loudness, Encode)}
# M6 的四塊接在後面登記（不插進上面那一串：catalog 的順序＝畫面的順序，既有的積木位置不動）
for _b in (ColorGrade, Watermark, Speed, Cover, DubAlign):
    REGISTRY[_b.id] = _b
del _b
# 開關後面的積木：檔案在、開關沒開就不登記（catalog 一字不差）→ 記在 GATED（id → 開關名），
# 「每一支積木檔都有登記」的守衛把 REGISTRY ∪ GATED 當成有交代（tests/test_postblocks、test_postblocks_m6）。
# 裁切推近：⚠ 要等 Lambda 部署包換成新版才准打開（見 push_in.py 開頭）
GATED = {}
if _push_in.enabled():
    REGISTRY[_push_in.PushIn.id] = _push_in.PushIn
else:
    GATED[_push_in.PushIn.id] = _push_in.ENV
for _b in (Dizzy, Blink, Ripple):                # P7：沒開不登記（catalog 一字不差）；Lambda 要換新部署包、設同一個開關才會有
    if post_fx_enabled():
        REGISTRY[_b.id] = _b
    else:
        GATED[_b.id] = POST_FX_ENV
del _b

# ── 切換開關（使用者 11-19：模組化要能快速切換跟保護）──
#   legacy  預設：照舊走 render.plan()
#   blocks  用積木編譯；丟例外、驗證失敗、或跟 legacy 對照不一致 → 自動退回 legacy 並記一筆
#   shadow  輸出一律用 legacy；同時用積木編譯並比對，只記差異
ENGINES = ("legacy", "blocks", "shadow")
ENGINE_ENV = "POSTBLOCKS_ENGINE"


def engine_of(explicit=None):
    """明確給的值 → 環境變數 → legacy。認不得的值一律當 legacy（寧可走舊路）。"""
    for v in (explicit, os.environ.get(ENGINE_ENV)):
        if isinstance(v, str) and v.strip():
            v = v.strip().lower()
            return v if v in ENGINES else "legacy"
    return "legacy"


def pipeline_from_spec(spec, container="mp4"):
    """render.validate 之後的規格 → 管線。內容一一對應，順序就是 render.plan() 組裝的順序。"""
    fmt = spec["format"]
    blocks = [
        {"use": "twist_detect", "params": {"twist": dict(spec.get("twist") or {})}},
        {"use": "format", "params": {"aspect": fmt["aspect"], "resolution": fmt["resolution"]}},
        {"use": "clip_trim", "params": {}},
        {"use": "fps", "params": {"fps": fmt["fps"]}},
        {"use": "fit", "params": {"mode": "crop" if fmt.get("fit") == "crop" else "pad"}},
        {"use": "concat", "params": {}},
        {"use": "pad_black", "params": {}},
        {"use": "white_flash", "params": {"items": list(spec.get("effects") or [])}},
        {"use": "meme_captions", "params": {"items": list(spec.get("captions") or [])}},
        {"use": "disclosure", "params": {"disclosure": dict(spec.get("disclosure") or {"on": False})}},
        {"use": "subtitles", "params": {"mode": spec["subtitles"]["mode"]}},
        {"use": "titles", "params": {"titles": spec.get("titles")}},
        {"use": "audio_clip", "params": {}},
        {"use": "audio_fade", "params": {}},
        {"use": "mix", "params": {}},
        {"use": "encode", "params": {"container": container}},
    ]
    return {"version": 1, "spec": spec, "blocks": blocks}


def normalize(pipe):
    """驗一份管線，回整理過的（參數補預設）。錯誤訊息帶積木 id 與欄位。"""
    if not isinstance(pipe, dict) or not isinstance(pipe.get("blocks"), list):
        raise PipelineError("管線要有 blocks 陣列")
    out = []
    for i, b in enumerate(pipe["blocks"]):
        if not isinstance(b, dict) or b.get("use") not in REGISTRY:
            raise PipelineError("第 %d 塊積木不認得：%r" % (i + 1, b.get("use") if isinstance(b, dict) else b))
        cls = REGISTRY[b["use"]]
        on = b.get("on", True)
        if not isinstance(on, bool):
            raise PipelineError("%s.on 要是 true／false" % cls.id)
        if cls.locked and not on:
            raise PipelineError("%s（%s）是必要的積木，不能關" % (cls.id, cls.label))
        out.append({"use": cls.id, "on": on, "params": cls().check(b.get("params") or {})})
    used = {b["use"] for b in out}
    missing = [cid for cid, cls in REGISTRY.items() if cls.locked and cid not in used]
    if missing:
        raise PipelineError("缺了必要的積木：%s" % "、".join(missing))
    dup = [u for u in used if sum(1 for b in out if b["use"] == u) > 1]
    if dup:
        raise PipelineError("同一種積木只能放一塊：%s" % "、".join(sorted(dup)))
    check_order(out)
    return dict(pipe, blocks=out)


def compile_spec(spec, files, probes, caps, workdir, strict=True, fontsdir=None, container="mp4",
                 caption_fontsdir=None):
    """舊規格 → 管線 → argv。不寫檔（files 在回傳裡）。"""
    pipe = normalize(pipeline_from_spec(spec, container))
    return compile_pipeline(pipe, files, probes, caps, workdir, strict=strict, fontsdir=fontsdir,
                            container=container, caption_fontsdir=caption_fontsdir)


def analyze_spec(spec, files, detect, body, pipeline=None):
    """執行前的分析（M1）：跑 twist_detect 的 analyze 掛勾。→ (captions, effects, at, warnings, custom)。
    custom＝請求的 pipeline 改了 twist_detect 的參數（跟預設不同＝舊路做不出來的結果）。"""
    params = {}
    for b in clean_user(pipeline or []):
        if b["use"] == "twist_detect":
            params = b.get("params") or {}
    blk = TwistDetect()
    p = blk.check(params)
    custom = any(p.get(k) != v for k, v in TwistDetect.DEFAULTS.items())
    caps, effs, at = blk.analyze(p, spec, files, detect, body)
    return caps, effs, at, blk.warnings, custom


def seam_reports(pipeline, spec, files, ffmpeg):
    """pipeline（請求帶的那一份）打開了 seam_check → 量每個接縫，回報告清單；沒開回 None。"""
    for b in clean_user(pipeline or []):
        if b["use"] == "seam_check" and b.get("on", True):
            cls = REGISTRY["seam_check"]
            return cls().measure(cls().check(b.get("params") or {}), spec, files, ffmpeg)
    return None


# ── M6：新積木的保護（plan_ea79c4：編譯失敗 → 拿掉該塊退回）──

def compile_custom(pipe, files, probes, caps, workdir, **kw):
    """自訂管線的編譯（render.plan_select 的 blocks＋自訂那條路用）。→ (結果, [(拿掉的積木 id, 原因代碼)…])

    先照原樣編譯；失敗了，而且管線裡有開著的 drop_on_fail 積木（M6 的新積木）→ 一次拿掉一塊重試，
    第一個編得過的就用它（拿掉的那塊就是壞的那塊）；一塊一塊都不行再全部拿掉試一次。
    沒有 drop_on_fail 積木、或拿掉也編不過 → 原樣丟出第一個錯（呼叫端照舊退回 plan()）。"""
    try:
        return compile_pipeline(pipe, files, probes, caps, workdir, **kw), []
    except Exception as e:                              # noqa: BLE001
        first = e
    why = type(first).__name__
    cand = [b["use"] for b in pipe["blocks"] if b.get("on", True) and getattr(REGISTRY[b["use"]], "drop_on_fail", False)]
    # P7：好幾塊同時壞時，先找出「單獨開著也編不過」的那幾塊一起拿掉（好的留著）；
    # 只有一塊壞的情況，結果跟逐一拿掉一樣
    bad = []
    if len(cand) > 1:
        for bid in cand:
            alone = dict(pipe, blocks=[b for b in pipe["blocks"] if b["use"] == bid or b["use"] not in cand])
            try:
                compile_pipeline(alone, files, probes, caps, workdir, **kw)
            except Exception:                           # noqa: BLE001
                bad.append(bid)
    tries = [[bid] for bid in cand] + ([bad] if 1 < len(bad) < len(cand) else []) + ([cand] if len(cand) > 1 else [])
    for drop in tries:
        trial = dict(pipe, blocks=[b for b in pipe["blocks"] if b["use"] not in drop])
        try:
            got = compile_pipeline(trial, files, probes, caps, workdir, **kw)
        except Exception:                               # noqa: BLE001
            continue
        got["warnings"] = list(got["warnings"]) + ["%s 沒做成，已拿掉，其他照常" % REGISTRY[bid].label for bid in drop]
        return got, [(bid, why) for bid in drop]
    raise first


def _on(pipeline, bid):
    for b in clean_user(pipeline or []):
        if b["use"] == bid and b.get("on", True):
            cls = REGISTRY[bid]
            return cls, cls().check(b.get("params") or {})
    return None


def extra_inputs(pipeline, spec):
    """pipeline 要另外抓的素材（M6：圖片浮水印的 logo）。只收這個人自己的素材鍵；其他回空。"""
    got = _on(pipeline, "watermark")
    if not got or got[1]["kind"] != "image":
        return []
    key = got[1]["logo"]
    return [key] if key.startswith("originals/%s/" % spec["user"]) else []


def cover_output(pipeline, src, demuxer, duration, dest, ffmpeg, fps=24):
    """pipeline 打開了 cover → (封面路徑或 None, 格式, 報告)；沒開回 None。"""
    got = _on(pipeline, "cover")
    if not got:
        return None
    path, rep = got[0]().extract(got[1], src, demuxer, duration, dest, ffmpeg, fps=fps)
    return path, got[1]["format"], rep
