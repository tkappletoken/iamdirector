"""我的音效（使用者自己匯入、改名、標籤、刪除）：網頁與桌面共用的規則，只用標準庫。

* 這裡只管「一支音效長什麼樣、怎麼驗、索引怎麼改」。檔案存在哪裡由各自的那一層決定：
  桌面本機模式用 DirStore（使用者資料夾 <data>/sfx/），網頁版之後接 S3（不在這一份）。
* 一支音效：{id, name, tags, file, mime, ext, seconds, bytes, sha256, origin, added_at,
  license?, license_url?, author?, source_url?, provider?}。id ＝ "m_" ＋ sha256 前 12 碼（同內容只存一份）。
  origin 一律 "mine"：自動配音效時同一個動作有好幾支，使用者自己的優先（auto_edit.sfx_pick）。
* 標籤就是自動配音效的觸發詞（auto_edit 用標籤比對動作字詞，至少兩個字才算）。
"""
import datetime
import hashlib
import json
import os
import re
import tempfile
import threading

ENV = "STUDIO_SFX_LIBRARY"            # 跟音效庫同一個開關（桌面開箱由 studio_local.desktop_defaults 補成 on）
MAX_BYTES = 30 * 1024 * 1024          # 單支上限
MAX_ITEMS = 2000
MAX_NAME = 60
MAX_TAG = 20
MAX_TAGS = 12
MIME = {"wav": "audio/wav", "mp3": "audio/mpeg", "ogg": "audio/ogg", "m4a": "audio/mp4"}
ID = re.compile(r"^m_[0-9a-f]{12}$")
LICENSE_KEYS = ("license", "license_url", "author", "source_url", "provider")


class MySfxError(Exception):
    def __init__(self, code, msg):
        super().__init__(msg)
        self.code = code
        self.msg = msg


def on():
    return (os.environ.get(ENV) or "").strip().lower() == "on"


def sniff(raw):
    """看檔頭認格式（不信副檔名）：wav／mp3／ogg／m4a，認不出回 None。"""
    head = bytes(raw[:16])
    if head[:4] == b"RIFF" and head[8:12] == b"WAVE":
        return "wav"
    if head[:4] == b"OggS":
        return "ogg"
    if head[4:8] == b"ftyp":
        return "m4a"
    if head[:3] == b"ID3" or (len(head) > 1 and head[0] == 0xFF and (head[1] & 0xE0) == 0xE0):
        return "mp3"
    return None


def clean_name(name, fallback="音效"):
    s = re.sub(r"\s+", " ", str(name or "")).strip()
    s = re.sub(r"\.(wav|mp3|ogg|m4a)$", "", s, flags=re.I).strip()
    return (s or fallback)[:MAX_NAME]


def clean_tags(tags):
    if isinstance(tags, str):
        tags = re.split(r"[,，、\s]+", tags)
    if not isinstance(tags, (list, tuple)):
        raise MySfxError(400, "標籤格式不對")
    out = []
    for t in tags:
        t = str(t or "").strip()[:MAX_TAG]
        if t and t not in out:
            out.append(t)
    if len(out) > MAX_TAGS:
        raise MySfxError(400, "標籤最多 %d 個" % MAX_TAGS)
    return out


def wav_seconds(raw):
    """WAV 的長度（讀 fmt／data 區塊）；不是 WAV 或讀不出回 None。其他格式由呼叫的那一層用 ffprobe 量。"""
    try:
        if raw[:4] != b"RIFF" or raw[8:12] != b"WAVE":
            return None
        i, rate = 12, None
        while i + 8 <= len(raw):
            cid, size = raw[i:i + 4], int.from_bytes(raw[i + 4:i + 8], "little")
            if cid == b"fmt ":
                rate = int.from_bytes(raw[i + 16:i + 20], "little")     # byte rate
            elif cid == b"data" and rate:
                return round(size / float(rate), 2)
            i += 8 + size + (size & 1)
    except (IndexError, ValueError, ZeroDivisionError):
        return None
    return None


def new_item(raw, filename="", seconds=None, extra=None):
    """一支新匯入的音效。格式認不出、太大、空檔一律 MySfxError(400)。"""
    if not raw:
        raise MySfxError(400, "檔案是空的")
    if len(raw) > MAX_BYTES:
        raise MySfxError(400, "檔案太大（單支最多 %d MB）" % (MAX_BYTES // 1024 // 1024))
    ext = sniff(raw)
    if ext is None:
        raise MySfxError(400, "只收 wav、mp3、ogg、m4a")
    sha = hashlib.sha256(raw).hexdigest()
    if seconds is None:
        seconds = wav_seconds(raw)
    it = {"id": "m_" + sha[:12], "name": clean_name(os.path.basename(str(filename or ""))),
          "tags": [], "file": sha + "." + ext, "ext": ext, "mime": MIME[ext],
          "seconds": round(float(seconds), 2) if isinstance(seconds, (int, float)) and seconds > 0 else None,
          "bytes": len(raw), "sha256": sha, "origin": "mine",
          "added_at": datetime.datetime.now(datetime.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")}
    for k, v in (extra or {}).items():
        if k in LICENSE_KEYS and isinstance(v, str) and v:
            it[k] = v[:300]
    if isinstance((extra or {}).get("tags"), (list, tuple)):
        it["tags"] = clean_tags(list(extra["tags"])[:MAX_TAGS])
    if (extra or {}).get("name"):
        it["name"] = clean_name(extra["name"])
    return it


def public(it):
    """給畫面與自動配音效的形狀（不含存放路徑）。"""
    out = {k: it.get(k) for k in ("id", "name", "tags", "seconds", "bytes", "mime", "origin", "added_at")}
    if it.get("store_id"):                  # 網頁版從商城送進來的（sfx_store）：取回時認得
        out["store_id"] = it["store_id"]
    for k in LICENSE_KEYS:
        if it.get(k):
            out[k] = it[k]
    return out


class DirStore:
    """桌面本機：<root>/index.json ＋ <root>/<sha256>.<ext>。寫入一律先寫暫存檔再換名，壞掉的索引當作空的。"""

    def __init__(self, root):
        self.root = root
        self.lock = threading.Lock()

    def _index_path(self):
        return os.path.join(self.root, "index.json")

    def items(self):
        try:
            with open(self._index_path(), encoding="utf-8") as f:
                got = json.load(f).get("items")
        except (OSError, ValueError, AttributeError):
            return []
        return [it for it in got if isinstance(it, dict) and ID.match(str(it.get("id") or ""))] if isinstance(got, list) else []

    def _save(self, items):
        os.makedirs(self.root, exist_ok=True)
        fd, tmp = tempfile.mkstemp(dir=self.root)
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            json.dump({"items": items}, f, ensure_ascii=False)
        os.replace(tmp, self._index_path())

    def path(self, it):
        return os.path.join(self.root, os.path.basename(it["file"]))

    def get(self, sid):
        for it in self.items():
            if it["id"] == sid:
                return it
        return None

    def read(self, sid):
        """回 (bytes, mime, item)；不認得或檔案對不上 sha256 一律 MySfxError(404)。"""
        it = self.get(sid) if isinstance(sid, str) and ID.match(sid) else None
        if it is None:
            raise MySfxError(404, "找不到這個音效")
        try:
            with open(self.path(it), "rb") as f:
                raw = f.read()
        except OSError:
            raise MySfxError(404, "這個音效的檔案不見了")
        if hashlib.sha256(raw).hexdigest() != it["sha256"]:
            raise MySfxError(404, "這個音效的檔案不見了")
        return raw, it["mime"], it

    def add(self, raw, item):
        """存一支；內容一樣的已經有了就回原本那一支（不重複存）。回 (item, created)。"""
        with self.lock:
            items = self.items()
            for it in items:
                if it["sha256"] == item["sha256"]:
                    return it, False
            if len(items) >= MAX_ITEMS:
                raise MySfxError(400, "音效最多 %d 支" % MAX_ITEMS)
            os.makedirs(self.root, exist_ok=True)
            fd, tmp = tempfile.mkstemp(dir=self.root)
            with os.fdopen(fd, "wb") as f:
                f.write(raw)
            os.replace(tmp, self.path(item))
            items.append(item)
            self._save(items)
            return item, True

    def update(self, sid, name=None, tags=None):
        with self.lock:
            items = self.items()
            for it in items:
                if it["id"] == sid:
                    if name is not None:
                        it["name"] = clean_name(name, it["name"])
                    if tags is not None:
                        it["tags"] = clean_tags(tags)
                    self._save(items)
                    return it
        raise MySfxError(404, "找不到這個音效")

    def remove(self, sid):
        with self.lock:
            items = self.items()
            keep = [it for it in items if it["id"] != sid]
            if len(keep) == len(items):
                raise MySfxError(404, "找不到這個音效")
            gone = [it for it in items if it["id"] == sid][0]
            self._save(keep)
            try:
                os.remove(self.path(gone))
            except OSError:
                pass
            return gone
