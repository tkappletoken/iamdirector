"""桌面本機模式：這台電腦上已經有的成品檔（匯出成品、存到本機的成片），給 YouTube 上架與投稿包讀。

只讀本機檔案，**不打上游、不下載**：成片要先存到這台電腦（播過或匯出過就會存），匯出要已經完成。
解析 ref → 檔案路徑的規則由 studio_local 交進來（resolve），這裡只負責「量大小、讀一段、整支打開」。
只用標準庫。
"""
import os


class MediaMissing(Exception):
    def __init__(self, code, msg):
        super().__init__(msg)
        self.code, self.msg = code, msg


class FileSource:
    """resolve(ref) → {"path", "mime", "title"?, "duration"?, "srt_path"?, "spec"?}；找不到拋 MediaMissing。"""

    def __init__(self, resolve):
        self.resolve = resolve

    def info(self, ref):
        rec = self.resolve(ref)
        try:
            size = os.path.getsize(rec["path"])
        except OSError:
            raise MediaMissing(404, "成品檔不在這台電腦") from None
        if size <= 0:
            raise MediaMissing(409, "成品檔是空的")
        srt = None
        if rec.get("srt_path"):
            try:
                with open(rec["srt_path"], "rb") as f:
                    srt = f.read()
            except OSError:
                srt = None
        return {"size": size, "mime": rec.get("mime") or "video/mp4", "title": rec.get("title") or "",
                "duration": rec.get("duration"), "srt": srt, "spec": rec.get("spec")}

    def read(self, ref, start, end):
        with open(self.resolve(ref)["path"], "rb") as f:
            f.seek(start)
            return f.read(end - start + 1)

    def open(self, ref):
        return open(self.resolve(ref)["path"], "rb")
