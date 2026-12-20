"""ComfyUI 現成範例（影片分析報告 P4，使用者 11-30 選 C）：把使用者自己的工作流組成一份供應商模組。

使用者在 ComfyUI 用「Export (API)」存出工作流 JSON（API 格式：{"節點 id": {"class_type", "inputs"}}），
再指定哪個節點的哪個欄位對應提示詞、參考圖、秒數、種子（例如 {"prompt": "6.text", "seed": "3.seed"}）。
對應到的欄位換成 {"$from": "$.prompt", "default": 原本的值}：送件有給就用給的，沒給就保留工作流原本的值。

組出來的模組只連 127.0.0.1:<連接埠>（local＝true、不用金鑰），送件 /prompt、查結果 /history、取回 /view；
之後照 P5 的匯入規則走（provider_flow.Flow.comfyui → import_）：存成草稿、預設停用，試打成功才能存。
只用標準庫。
"""
import copy

from provider_decl import ModuleError

FIELDS = ("prompt", "image", "seconds", "seed")
DEFAULT_PORT = 8188
LABEL = "ComfyUI"
DOCS = "https://docs.comfy.org/development/comfyui-server/comms_routes"
LICENSE_NOTE = ("開源模型的授權各家不同（有的不准商用、有的要標示出處）：作品要商用前，"
                "請先確認工作流用到的每一個模型（checkpoint、LoRA、VAE 等）的授權。")
_FAIL_MSG = "$.{id}.status.messages.*[1].exception_message"
ERRORS = [
    {"status": 400, "match": {"$.node_errors.*.errors[0].type": "value_not_in_list"}, "code": "comfyui_missing_model",
     "msg": "ComfyUI 找不到工作流用到的模型檔（或選項不在清單裡）：請把模型放進 ComfyUI 的 models 資料夾、檔名跟工作流一致，再試一次"},
    {"status": 400, "match": {"$.error.type": "missing_node_type"}, "code": "comfyui_missing_node",
     "msg": "ComfyUI 缺少工作流用到的節點：請用 ComfyUI Manager 安裝對應的自訂節點，重新開啟 ComfyUI 再試"},
    {"status": 400, "contains": {"$.error.message": "does not exist"}, "code": "comfyui_missing_node",
     "msg": "ComfyUI 缺少工作流用到的節點：請用 ComfyUI Manager 安裝對應的自訂節點，重新開啟 ComfyUI 再試"},
    {"on": "failed", "contains": {_FAIL_MSG: "out of memory"}, "code": "comfyui_out_of_memory",
     "msg": "ComfyUI 顯存不足：請降低解析度、秒數或一次的張數，或關掉其他用顯卡的程式再試"},
    {"on": "failed", "contains": {"$.{id}.status.messages.*[1].exception_type": "OutOfMemory"},
     "code": "comfyui_out_of_memory",
     "msg": "ComfyUI 顯存不足：請降低解析度、秒數或一次的張數，或關掉其他用顯卡的程式再試"},
    {"on": "timeout", "code": "comfyui_queue_timeout",
     "msg": "ComfyUI 的佇列等太久還沒做完：可能前面還有別的工作或卡住了，請到 ComfyUI 的佇列（Queue）看一下"},
]


def _ops(modality):
    out = "$.{id}.outputs.*.*[0]."
    return {modality: {
        "submit": {"method": "POST", "path": "/prompt", "body": {"prompt": "$model.params.workflow", "client_id": "iamdirector"},
                   "capture": {"id": "$.prompt_id"}},
        "poll": {"method": "GET", "path": "/history/{id}", "every_s": 2, "max_s": 1800 if modality == "video" else 600,
                 "status": {"from": "$.{id}.status.status_str", "map": {"success": "completed", "error": "failed"}},
                 "error": _FAIL_MSG,
                 "capture": {"filename": out + "filename", "subfolder": out + "subfolder", "type": out + "type"}},
        "fetch": {"method": "GET", "path": "/view",
                  "query": {"filename": "{filename}", "subfolder": "{subfolder}", "type": "{type}"}}}}


def build(workflow, mapping, port=DEFAULT_PORT, pid="comfyui", modality="image"):
    """工作流＋欄位對應＋連接埠 → 模組 JSON。寫錯就丟 ModuleError（逐條列出）。不改呼叫端的工作流。"""
    errs = []
    if not (isinstance(port, int) and not isinstance(port, bool) and 1 <= port <= 65535):
        errs.append("連接埠要是 1–65535 的整數（ComfyUI 預設 %d）" % DEFAULT_PORT)
    if modality not in ("image", "video"):
        errs.append("modality 只能是 image 或 video")
    if not isinstance(workflow, dict) or not workflow or not all(
            isinstance(n, dict) and isinstance(n.get("class_type"), str) and isinstance(n.get("inputs"), dict)
            for n in workflow.values()):
        raise ModuleError(errs + ["工作流要是 ComfyUI 的 API 格式（在 ComfyUI 用「Export (API)」存出來的 JSON，"
                                  "每個節點都有 class_type 與 inputs）"])
    if not isinstance(mapping, dict) or "prompt" not in mapping:
        raise ModuleError(errs + ["欄位對應一定要有 prompt（提示詞放進哪個節點的哪個欄位，例如 \"6.text\"）"])
    wf = copy.deepcopy(workflow)
    for field, at in mapping.items():
        if field not in FIELDS:
            errs.append("欄位對應只收 %s，不收 %s" % ("／".join(FIELDS), field))
            continue
        node, _, name = at.partition(".") if isinstance(at, str) else ("", "", "")
        if not name:
            errs.append("%s 的對應 %r 要寫成「節點 id.欄位」，例如 6.text" % (field, at))
        elif node not in wf:
            errs.append("%s 的對應 %s：工作流裡沒有節點 %s" % (field, at, node))
        elif name not in wf[node]["inputs"]:
            errs.append("%s 的對應 %s：節點 %s（%s）沒有欄位 %s" % (field, at, node, wf[node]["class_type"], name))
        elif isinstance(wf[node]["inputs"][name], (list, dict)):
            errs.append("%s 的對應 %s 是接線（連到別的節點），不能對應" % (field, at))
        else:
            wf[node]["inputs"][name] = {"$from": "$." + field, "default": wf[node]["inputs"][name]}
    if errs:
        raise ModuleError(errs)
    return {"schema": "iamdirector.provider/1", "id": pid, "label": LABEL, "docs": DOCS, "local": True,
            "base": "http://127.0.0.1:%d" % port, "allow_hosts": ["127.0.0.1:%d" % port], "auth": {"type": "none"},
            "verify": {"method": "GET", "path": "/system_stats", "ok": "$.system"},
            "models": [{"ref": pid + "/workflow", "upstream": "workflow",
                        "label": "我的 ComfyUI 工作流（%s）" % ("影片" if modality == "video" else "圖片"),
                        "modality": modality, "params": {"workflow": wf}}],
            "ops": _ops(modality), "errors": copy.deepcopy(ERRORS)}


def unmap(doc):
    """build 的反向：{"workflow", "map", "port", "modality"}；不是 ComfyUI 範例組出來的回 None。"""
    try:
        m = doc["models"][0]
        wf = copy.deepcopy(m["params"]["workflow"])
        port = int(doc["allow_hosts"][0].rsplit(":", 1)[1])
    except (KeyError, IndexError, TypeError, ValueError, AttributeError):
        return None
    if not doc.get("local") or not isinstance(wf, dict):
        return None
    mapping = {}
    for nid, node in wf.items():
        for name, v in ((node or {}).get("inputs") or {}).items():
            if isinstance(v, dict) and set(v) == {"$from", "default"} and str(v["$from"]).startswith("$."):
                mapping[v["$from"][2:]] = "%s.%s" % (nid, name)
                node["inputs"][name] = v["default"]
    if not mapping:
        return None
    return {"workflow": wf, "map": mapping, "port": port, "modality": m.get("modality")}
