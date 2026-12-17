"""YouTube 上架的共用層：上傳件欄位驗證與錯誤回應的形狀。**純標準庫。**

網頁版（youtube_publish.py：資料庫、S3、背景 worker）與桌面本機模式（local/local_youtube.py：本機檔案、
殼的 keystore）共用這一份；HTTP 那一層在 youtube_api.py。
2026-12-17 從 youtube_publish.py 原樣搬出（行為不變）。
"""
import datetime
import re

import export_spec
import youtube_api

THUMB_MAX = 2 * 1024 * 1024
THUMB_TYPES = ("image/jpeg", "image/png")
PRIVACY = ("private", "unlisted", "public", "scheduled")
PLAYLIST_PRIVACY = ("private", "unlisted", "public")
SCHEDULE_MIN = datetime.timedelta(minutes=15)
REF = re.compile(r"^[A-Za-z0-9_.:-]{1,128}$")
PLAYLIST = re.compile(r"^[A-Za-z0-9_-]{2,64}$")
ASSET = export_spec.ASSET              # 縮圖素材 id（跟 s3_originals.ASSET 同一個形狀）


class PublishError(Exception):
    def __init__(self, code, msg):
        super().__init__(msg)
        self.code, self.msg = code, msg


def _text(v, name, lo, hi):
    if not isinstance(v, str):
        raise PublishError(400, "%s要是文字" % name)
    v = v.strip()
    if not (lo <= len(v) <= hi):
        raise PublishError(400, "%s要 %d～%d 個字" % (name, lo, hi))
    if "<" in v or ">" in v:
        raise PublishError(400, "%s不能有 < 或 >（YouTube 不收）" % name)
    return v


def _bool(v, default):
    if v is None:
        return default
    if not isinstance(v, bool):
        raise PublishError(400, "布林欄位要是 true／false")
    return v


def _when(v, now=None):
    if not isinstance(v, str) or not v.strip():
        raise PublishError(400, "排程要給 publish_at（ISO 8601，含時區）")
    try:
        t = datetime.datetime.fromisoformat(v.strip().replace("Z", "+00:00"))
    except ValueError:
        raise PublishError(400, "publish_at 的格式不對（ISO 8601，含時區）") from None
    if t.tzinfo is None:
        raise PublishError(400, "publish_at 要帶時區")
    now = now or datetime.datetime.now(datetime.timezone.utc)
    if t < now + SCHEDULE_MIN:
        raise PublishError(400, "排程時間要在 15 分鐘以後")
    return t.astimezone(datetime.timezone.utc)


def normalize(body, now=None):
    """請求 → 驗過的欄位。任何不合法拋 PublishError(400)。"""
    if not isinstance(body, dict):
        raise PublishError(400, "body 要是 JSON 物件")
    src = body.get("source")
    if not isinstance(src, dict) or src.get("kind") not in ("video", "export") \
            or not isinstance(src.get("ref"), str) or not REF.match(src["ref"]):
        raise PublishError(400, "source 要是 {kind: video|export, ref}")
    out = {"source_kind": src["kind"], "source_ref": src["ref"],
           "title": _text(body.get("title"), "標題", 1, 100)}
    desc = body.get("description") or ""
    if not isinstance(desc, str):
        raise PublishError(400, "說明要是文字")
    desc = desc.strip()
    if len(desc.encode()) > 5000:
        raise PublishError(400, "說明要在 5000 bytes 以內")
    if "<" in desc or ">" in desc:
        raise PublishError(400, "說明不能有 < 或 >（YouTube 不收）")
    out["description"] = desc
    tags = body.get("tags") or []
    if isinstance(tags, str):
        tags = [t for t in tags.split(",")]
    if not isinstance(tags, list) or not all(isinstance(t, str) for t in tags):
        raise PublishError(400, "標籤要是文字清單")
    tags = [t.strip() for t in tags if t.strip()]
    if any("<" in t or ">" in t for t in tags):
        raise PublishError(400, "標籤不能有 < 或 >")
    # YouTube 的算法：含空白的標籤算上引號，標籤之間的逗號也算
    if sum(len(t) + (2 if " " in t else 0) for t in tags) + max(0, len(tags) - 1) > 500:
        raise PublishError(400, "標籤合計要在 500 字元以內")
    out["tags"] = tags
    privacy = body.get("privacy") or "private"
    if privacy not in PRIVACY:
        raise PublishError(400, "隱私只能是 private／unlisted／public／scheduled")
    out["privacy"] = privacy
    out["publish_at"] = _when(body.get("publish_at"), now) if privacy == "scheduled" else None
    out["synthetic"] = _bool(body.get("synthetic"), True)
    out["made_for_kids"] = _bool(body.get("made_for_kids"), False)
    pl = body.get("playlist_id") or None
    if pl is not None and (not isinstance(pl, str) or not PLAYLIST.match(pl)):
        raise PublishError(400, "playlist_id 不合法")
    out["playlist_id"] = pl
    th = body.get("thumbnail_asset") or None
    if th is not None and (not isinstance(th, str) or not ASSET.match(th)):
        raise PublishError(400, "縮圖素材 id 不合法")
    out["thumbnail_asset"] = th
    return out


def _err(e):
    if isinstance(e, PublishError):
        return e.code, {"error": e.msg}
    if isinstance(e, youtube_api.YouTubeError):
        if e.kind == "auth":
            return 409, {"error": "YouTube 授權失效，請重新連結", "reconnect": True}
        if e.kind == "quota":
            return 503, {"error": "YouTube 今日配額已用完（太平洋時間午夜重置）"}
        return 502, {"error": "YouTube 回應錯誤：%s" % e}
    raise e


