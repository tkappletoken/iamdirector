"""送出前的提醒。**只警告，不阻擋，也不改寫使用者的參數。**

這裡每一條都是「會讓人白花錢、而且失敗訊息不會指向真正原因」的情況。
刻意不做的事同樣重要：

* **不自動把 `seconds` 改成 -1。** 工作台前端在有影片參考時會自己送 -1，
  但那是它的選擇；gateway 的 `buildVideoPayload` **本來就會自己改成 -1**，
  租戶不需要也不應該送。跟著學會讓估價與送件用不同的 seconds，
  兩邊就對不起來了。
* **不在客戶端算參考素材數量上限。** 權威值在 gateway 的 `reference-limits.ts`
  （正則比對對外 catalog id），而工作台那份 `studio_tools.reference_limits()`
  用子字串比對、而且多了 gateway 沒有的規則——兩份不一致。
  客戶端再抄第三份只會製造一個一定會漂走的重複實作。
  要嘛看 `/v2/models` 的 constraints，要嘛就讓 400 回來。
"""

REF_SECONDS_NOTE = (
    "參考素材裡有影片：成品長度由參考影片決定，而平台用你給的 seconds 估價預扣。"
    "已知這兩者會對不上（實測過報價 0.697 點、結算 3.88 點的案例），"
    "而且結算不夾制、餘額可能被扣成負值。"
    "送正數就好——gateway 自己會把送給上游的值改成 -1，不要跟著工作台前端送 -1。")

FACE_ASSET_NOTE = (
    "有參考素材是直接給網址或 data URI。"
    "**含可辨識真人臉孔的素材一定要先上傳成 asset://**——"
    "直接給網址的話任務會失敗，而且額度照扣。"
    "先跑 `at assets upload <檔案>`，再用回傳的 reference。")

PROCESSING_ASSET_NOTE = (
    "有素材還在 processing。引用還沒 active 的素材會被擋成 400——"
    "先等它變 active 再送。")


def _refs(payload):
    r = payload.get("input_references")
    return r if isinstance(r, list) else []


def has_video_reference(payload):
    for ref in _refs(payload):
        if isinstance(ref, dict) and str(ref.get("type", "")).lower() == "video":
            return True
    return False


def has_inline_reference(payload):
    """有沒有不是 `asset://` 的參考來源。"""
    for ref in _refs(payload):
        if not isinstance(ref, dict):
            continue
        url = str(ref.get("url") or "")
        if url and not url.startswith("asset://"):
            return True
    return False


def warnings_for(payload, assets_by_id=None):
    """回一串提醒字串。空的代表沒有已知地雷。"""
    notes = []
    if has_video_reference(payload):
        notes.append(REF_SECONDS_NOTE)
    if has_inline_reference(payload):
        notes.append(FACE_ASSET_NOTE)
    if assets_by_id:
        for ref in _refs(payload):
            if not isinstance(ref, dict):
                continue
            url = str(ref.get("url") or "")
            if url.startswith("asset://"):
                a = assets_by_id.get(url[len("asset://"):])
                if a and a.get("status") and a["status"] != "active":
                    notes.append(PROCESSING_ASSET_NOTE)
                    break
    return notes
