"""桌面本機模式的投稿包（開關 STUDIO_LOCAL_PITCH，預設 off）。

規格表、每集事實、AI 使用說明、檢查表、作品資料文字、zip 內容都跟網頁版同一份（pitch_core.py）；
這裡只換掉「東西放在哪」：來源是這台電腦上已經有的檔（完成的匯出成品、存到本機的成片），
封面讀本機素材原檔，打好的 zip 放在資料夾的 pitch/ 底下，下載走本機端點。不收點數、不打上游。

    GET  /api/pitch/platforms          各平台投稿規格（同網頁版）
    POST /api/pitch/preview            {episodes, cover_asset?} → 每集事實＋規格檢查＋AI 使用說明
    POST /api/pitch/packages           建立投稿包（程序內背景執行緒打包）
    GET  /api/pitch/packages[?id=]     投稿包清單或單一件
    GET  /api/pitch/download?id=       → {url}；url 帶 file=1 時直接回 zip（Content-Disposition: attachment）
"""
import datetime
import json
import os
import re
import threading
import uuid

import local_media
import pitch_core
from pitch_core import PitchError

ENV = "STUDIO_LOCAL_PITCH"
GET_ROUTES = ("/api/pitch/platforms", "/api/pitch/packages", "/api/pitch/download")
POST_ROUTES = ("/api/pitch/preview", "/api/pitch/packages")
ROUTES = tuple(sorted(set(GET_ROUTES + POST_ROUTES)))
ID = re.compile(r"^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$")
KEEP = 30


def on():
    return os.environ.get(ENV, "").strip().lower() in ("1", "on", "true")


def _log(msg):
    print("[pitch-local] " + msg, flush=True)


def _iso():
    return datetime.datetime.now(datetime.timezone.utc).isoformat(timespec="seconds")


class _Source:
    """local_media.FileSource → pitch_core 要的來源形狀（probe／read／open，錯誤是 PitchError）。"""

    def __init__(self, fs):
        self.fs = fs

    def _wrap(self, fn, *a):
        try:
            return fn(*a)
        except local_media.MediaMissing as e:
            raise PitchError(e.code, e.msg) from None

    def probe(self, uid, ref):
        info = self._wrap(self.fs.info, ref)
        if info["mime"] != "video/mp4":
            raise PitchError(409, "投稿包只收 MP4 成品，請改匯出 MP4")
        return info

    def read(self, uid, ref, start, end):
        return self._wrap(self.fs.read, ref, start, end)

    def open(self, uid, ref):
        return self._wrap(self.fs.open, ref)


class LocalPitch:
    """sources：{"export"|"video": local_media.FileSource}；read_original(素材 id) → (位元組, mime)；
    charges(job ids) → {job: (種類, 付款方, 時間)}；model_of(uid, job, 付款方) → 模型名或 None；
    project_exists(專案 id) → bool。"""

    def __init__(self, data_dir, sources, read_original, charges, model_of, project_exists):
        self.dir = os.path.join(data_dir, "pitch")
        os.makedirs(self.dir, mode=0o700, exist_ok=True)
        self.index = os.path.join(self.dir, "packages.json")
        self.sources = {k: _Source(v) for k, v in sources.items()}
        self.read_original = read_original
        self.charges = charges
        self.model_of = model_of
        self.project_exists = project_exists
        self.lock = threading.Lock()
        self.pkgs = self._load()

    def _load(self):
        try:
            with open(self.index, encoding="utf-8") as f:
                got = json.load(f)
        except (OSError, ValueError):
            got = []
        out = [p for p in got if isinstance(p, dict) and ID.match(str(p.get("id") or ""))]
        for p in out:
            if p.get("state") in ("queued", "building"):      # 上次關 App 時還沒打完：當失敗，請他重送
                p.update(state="failed", error="打包被中斷，請重新建立")
        return out

    def _save(self):
        tmp = self.index + ".tmp"
        fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            json.dump(self.pkgs, f, ensure_ascii=False)
        os.replace(tmp, self.index)

    def zip_path(self, pkg_id):
        return os.path.join(self.dir, pkg_id + ".zip")

    # ── 共用層的接線 ──
    def _facts(self, episodes):
        return pitch_core.episode_facts_with(self.sources, "local", episodes, _log)

    def _ai(self, facts):
        segs, audio_unmapped = pitch_core.ai_segments(facts)
        jobs = sorted({s["job"] for s in segs})
        charges = self.charges(jobs) if jobs else {}
        return pitch_core.ai_usage_from("local", segs, audio_unmapped, charges, self.model_of, _log)

    def _cover(self, asset):
        if not asset:
            return None, None
        try:
            raw, mime = self.read_original(asset)
        except Exception:                                     # noqa: BLE001
            raise PitchError(404, "找不到這張封面素材的原檔") from None
        if mime not in pitch_core.COVER_TYPES:
            raise PitchError(400, "封面要是 JPG 或 PNG")
        if len(raw) > pitch_core.COVER_MAX:
            raise PitchError(400, "封面要在 10 MB 以內")
        w, h = pitch_core.image_size(raw)
        return (raw, mime), {"w": w, "h": h, "aspect": pitch_core.aspect_of(w, h), "mime": mime}

    # ── 端點 ──
    def preview(self, body):
        eps, cover = pitch_core.preview_args(body)
        facts = self._facts(eps)
        _raw, cinfo = self._cover(cover)
        return pitch_core.preview_result(facts, cinfo, self._ai(facts))

    @staticmethod
    def public(p):
        m = p.get("manifest") or {}
        out = {k: p.get(k) for k in ("id", "project_id", "title", "synopsis", "language", "genres", "episodes",
                                     "cover_asset", "declarations", "declared_at", "state", "size_bytes", "error",
                                     "created_at", "finished_at")}
        out.update(checks=m.get("checks"), ai_usage=m.get("ai_usage"), files=m.get("files"))
        return out

    def create(self, body):
        req = pitch_core.normalize(body)
        self._facts(req["episodes"])                          # 建立時就驗來源在不在
        self._cover(req["cover_asset"])
        if req["project_id"] and not self.project_exists(req["project_id"]):
            raise PitchError(404, "找不到這個專案")
        now = _iso()
        p = dict(req, id=str(uuid.uuid4()), declared_at=now, state="queued", size_bytes=None, error=None,
                 created_at=now, finished_at=None, manifest=None)
        with self.lock:
            self.pkgs.insert(0, p)
            for old in self.pkgs[KEEP:]:
                try:
                    os.remove(self.zip_path(old["id"]))
                except OSError:
                    pass
            del self.pkgs[KEEP:]
            self._save()
        threading.Thread(target=self._build, args=(p["id"],), name="pitch-local", daemon=True).start()
        return self.public(p)

    def _set(self, pkg_id, **kw):
        with self.lock:
            for p in self.pkgs:
                if p["id"] == pkg_id:
                    p.update(kw)
                    self._save()
                    return dict(p)
        return None

    def _build(self, pkg_id):
        p = self._set(pkg_id, state="building")
        if not p:
            return
        out = self.zip_path(pkg_id)
        tmp = out + ".part"
        try:
            facts = self._facts(p["episodes"])
            cover_raw, cinfo = self._cover(p["cover_asset"])
            eps, m, cover_file = pitch_core.manifest_for(p, facts, cover_raw, cinfo, self._ai(facts))
            fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
            with os.fdopen(fd, "wb") as f:
                pitch_core.write_zip(f, "local", facts, eps, self.sources, cover_raw, cover_file, m)
            os.replace(tmp, out)
            self._set(pkg_id, state="done", size_bytes=os.path.getsize(out), manifest=m, finished_at=_iso())
        except PitchError as e:
            self._set(pkg_id, state="failed", error=e.msg[:300], finished_at=_iso())
        except Exception as e:                                # noqa: BLE001 —— 背景執行緒，任何例外都要落成 failed
            _log("%s 打包失敗：%s" % (pkg_id, type(e).__name__))
            self._set(pkg_id, state="failed", error="打包失敗：%s" % type(e).__name__, finished_at=_iso())
        finally:
            if os.path.exists(tmp):
                os.remove(tmp)

    def get(self, pkg_id):
        with self.lock:
            for p in self.pkgs:
                if p["id"] == pkg_id:
                    return dict(p)
        raise PitchError(404, "找不到這個投稿包")

    def download(self, pkg_id):
        p = self.get(pkg_id if ID.match(pkg_id or "") else "")
        if p["state"] != "done" or not os.path.exists(self.zip_path(p["id"])):
            raise PitchError(409, "投稿包還沒打包完成")
        return {"id": p["id"], "expires_in": 900, "url": "/api/pitch/download?id=%s&file=1" % p["id"]}

    def file(self, pkg_id):
        """(路徑, 下載檔名)。"""
        p = self.get(pkg_id if ID.match(pkg_id or "") else "")
        path = self.zip_path(p["id"])
        if p["state"] != "done" or not os.path.exists(path):
            raise PitchError(404, "找不到這個投稿包")
        name = re.sub(r"[^\w\-. ]+", "", p["title"], flags=re.U).strip()[:60] or "pitch"
        return path, name + "_投稿包.zip"

    def handle_get(self, path, query):
        try:
            if path == "/api/pitch/platforms":
                return 200, pitch_core.platforms()
            if path == "/api/pitch/packages":
                one = (query.get("id") or [""])[0]
                if one:
                    return 200, self.public(self.get(one))
                with self.lock:
                    return 200, {"packages": [self.public(p) for p in self.pkgs]}
            if path == "/api/pitch/download":
                return 200, self.download((query.get("id") or [""])[0])
        except PitchError as e:
            return e.code, {"error": e.msg}
        return 404, {"error": "沒有這個端點"}

    def handle_post(self, path, body):
        try:
            if path == "/api/pitch/preview":
                return 200, self.preview(body)
            if path == "/api/pitch/packages":
                return 200, self.create(body)
        except PitchError as e:
            return e.code, {"error": e.msg}
        return 404, {"error": "沒有這個端點"}
