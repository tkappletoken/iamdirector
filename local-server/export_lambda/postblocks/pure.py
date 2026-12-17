"""伺服器也能用的純函式（PB2，導演 11-19 選 A：伺服器只編譯、不渲染）。

    catalog()          列出所有積木：id、名稱、階段、必要與否、參數表
    clean_user(blocks) 驗請求帶的 pipeline（只准改開關、順序、簡單參數；list／object 參數一律從原本的欄位來）
    merge(spec, user)  舊規格轉出來的預設管線，套上使用者的開關／順序／參數
    preview(spec, …)   dry_run：只編譯、不跑 ffmpeg、不下載素材、不寫檔

**這支不准呼叫 render.run／probe／ffmpeg_caps／resolve_meme／demuxer_of／plan／plan_select 與 twist.detect**，
也不准 import subprocess（tests/test_postblocks.py 用 ast 守著）。
"""
from .base import STAGES, PipelineError
from .compile import compile_pipeline

SIMPLE = ("bool", "enum", "number", "text")

# 範本的預設組合（只寫開關、順序、簡單參數；字卡內容與白閃時間照舊在作品的後製計畫 templates.py 的 post 裡）
TEMPLATE_PIPELINES = {
    # 順序要照階段（STAGES）：disclosure（append）在 subtitles（text）前面——反了的話自己的驗證器（check_order）不收
    # （0.2.14 VM 實測：pipeline_from_template 回的組合交回 preview 被拒絕；tests/test_postblocks 每份範本都過一次 merge）
    "meme": [{"use": "fit", "params": {"mode": "crop"}}, {"use": "fps", "params": {"fps": 30}},
             {"use": "white_flash"}, {"use": "meme_captions"}, {"use": "disclosure", "on": False},
             {"use": "subtitles", "params": {"mode": "none"}}],
}


def catalog():
    import copy
    from . import REGISTRY
    from .panel import CLIENT_BLOCKS, LABELS, PANEL        # m5-ui-post P1：畫面用的描述（只多欄位，編譯不讀）
    out = []
    for cls in REGISTRY.values():
        params = {k: dict(v) for k, v in cls.params.items() if not v.get("from_spec")}
        out.append({"id": cls.id, "label": cls.label, "stage": cls.stage, "locked": cls.locked,
                    "sortable": cls.stage == "overlay", "optional": cls.optional, "passes": cls.passes,
                    "params": params,
                    "doc": (cls.__doc__ or "").strip().split("\n")[0],
                    "labels": copy.deepcopy({k: v for k, v in LABELS.get(cls.id, {}).items() if k in params})})
    return {"stages": list(STAGES), "blocks": out,
            "templates": {k: [dict(b) for b in v] for k, v in TEMPLATE_PIPELINES.items()},
            "client_blocks": copy.deepcopy(CLIENT_BLOCKS), "panel": copy.deepcopy(PANEL)}


def clean_user(blocks):
    """請求帶的 pipeline → [{use, on, params}]。不合法拋 PipelineError。"""
    from . import REGISTRY
    if not isinstance(blocks, list) or len(blocks) > 64:
        raise PipelineError("pipeline 要是最多 64 塊積木的陣列")
    out, seen = [], set()
    for i, b in enumerate(blocks):
        if not isinstance(b, dict) or set(b) - {"use", "on", "params"}:
            raise PipelineError("第 %d 塊積木只能有 use、on、params" % (i + 1))
        cls = REGISTRY.get(b.get("use"))
        if cls is None:
            raise PipelineError("第 %d 塊積木不認得：%r" % (i + 1, b.get("use")))
        if cls.id in seen:
            raise PipelineError("同一種積木只能放一塊：%s" % cls.id)
        seen.add(cls.id)
        on = b.get("on", True)
        if not isinstance(on, bool):
            raise PipelineError("%s.on 要是 true／false" % cls.id)
        if cls.locked and not on:
            raise PipelineError("%s（%s）是必要的積木，不能關" % (cls.id, cls.label))
        params = b.get("params") or {}
        if not isinstance(params, dict):
            raise PipelineError("%s.params 要是物件" % cls.id)
        for k in params:
            spec = cls.params.get(k)
            if spec is None:
                raise PipelineError("%s：不認得的參數 %s" % (cls.id, k))
            if spec.get("type") not in SIMPLE or spec.get("from_spec"):
                # 字卡內容、白閃、片尾設定這類 list／object 參數，照舊從 captions／effects／disclosure… 欄位來，
                # 那些欄位有自己的驗證（twist.clean_meme、export_spec）——這裡不開第二條沒驗過的路
                raise PipelineError("%s.%s 請用原本的欄位設定（不能經 pipeline 改）" % (cls.id, k))
        cls().check(params)
        out.append({"use": cls.id, "on": on, "params": dict(params)})
    return out


def merge(spec, user, container="mp4"):
    """→ (管線, 是不是跟預設不同)。沒提到的積木照預設的位置補回去。"""
    from . import REGISTRY, normalize, pipeline_from_spec
    default = pipeline_from_spec(spec, container)
    if not user:
        return default, False
    base = {b["use"]: b for b in default["blocks"]}
    rank = {s: i for i, s in enumerate(STAGES)}
    out = []
    for u in user:
        d = base.get(u["use"], {"use": u["use"], "params": {}})
        out.append({"use": u["use"], "on": u.get("on", True), "params": dict(d["params"], **(u.get("params") or {}))})
    mentioned = {b["use"] for b in out}
    for d in default["blocks"]:
        if d["use"] in mentioned:
            continue
        r = rank[REGISTRY[d["use"]].stage]
        at = next((i for i, b in enumerate(out) if rank[REGISTRY[b["use"]].stage] > r), len(out))
        out.insert(at, dict(d, on=True))
    pipe = normalize(dict(default, blocks=out))
    plain = normalize(default)
    return pipe, pipe["blocks"] != plain["blocks"]


def preview(spec, user=None, caps=None, container="mp4", caption_fontsdir=None, fontsdir=None):
    """dry_run。spec 是 render 形狀的規格（export_spec.preview_spec 組的）；不碰素材、不跑 ffmpeg、不寫檔。

    → {blocks, custom, total, warnings, filtergraph, placements}"""
    import twist as tw
    pipe, custom = merge(spec, user, container)
    warnings = []
    body = None
    try:
        import render
        body = render.timing(spec)["body"]
    except Exception:                                   # noqa: BLE001
        pass
    # 反轉點：預覽不偵測（那要跑 ffmpeg），用人給的 at，沒有就用 hint；都沒有就不畫字卡、講清楚
    tcfg = spec.get("twist") or {}
    at = tcfg.get("at") if tcfg.get("at") is not None else tcfg.get("hint")
    placements = []
    blocks = []
    for b in pipe["blocks"]:
        p = dict(b["params"])
        if b["use"] in ("meme_captions", "white_flash") and p.get("items"):
            try:
                p["items"] = [dict(x, start=tw.resolve(x["start"], at, body), end=tw.resolve(x["end"], at, body))
                              for x in p["items"]]
                p["items"] = [x for x in p["items"] if x["end"] > x["start"]]
            except tw.TwistError:
                warnings.append("反轉點要偵測之後才知道，預覽先不放字卡與白閃")
                p["items"] = []
            if b.get("on", True):
                placements += [{"use": b["use"], "start": x["start"], "end": x["end"],
                                "text": x.get("text")} for x in p["items"]]
        blocks.append(dict(b, params=p))
    files = {}
    probes = {}
    for v in spec["video"] + spec["audio"]:
        files[v["key"]] = "/preview/" + v["key"].replace("/", "_")
        probes[v["key"]] = {"has_video": True, "has_audio": True, "demuxer": "mov", "duration": 0}
    from . import extra_inputs
    for k in extra_inputs(user, spec):                  # M6：圖片浮水印的 logo（預覽不抓檔，給假的路徑）
        files[k] = "/preview/" + k.replace("/", "_")
        probes[k] = {"image": "png", "has_video": False, "has_audio": False}
    caps = caps if caps is not None else {"libass": True, "encoders": {"libx264"}}
    try:
        got = compile_pipeline(dict(pipe, blocks=blocks), files, probes, caps, "/preview", strict=False,
                               fontsdir=fontsdir, container=container, caption_fontsdir=caption_fontsdir)
    except Exception as e:                              # noqa: BLE001
        msg = str(e) if isinstance(e, PipelineError) or type(e).__name__ == "RenderError" else type(e).__name__
        return {"blocks": pipe["blocks"], "custom": custom, "total": None, "warnings": warnings + [msg],
                "filtergraph": None, "placements": placements}
    argv = got["argv"]
    graph = argv[argv.index("-filter_complex") + 1] if "-filter_complex" in argv else None
    t = got["total"]
    for b in pipe["blocks"]:
        if b["use"] == "disclosure" and b.get("on", True) and body is not None and t and t > body:
            placements.append({"use": "disclosure", "start": body, "end": t})
    return {"blocks": pipe["blocks"], "custom": custom, "total": t, "warnings": warnings + got["warnings"],
            "filtergraph": graph, "placements": placements}

