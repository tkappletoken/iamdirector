"""從影片取首格、尾格（plan_ea79c4 M7；docs/blockout-to-gen.md 第 2、4 節）。

    first(video, out_png)  第一格 → PNG（lock_qc 比生成的第一格用）
    last(video, out_png)   最後一格 → PNG（prev_last：上一段定稿的尾幀當下一段首幀）
    find_ffmpeg()          環境變數 FFMPEG → PATH 的 ffmpeg；找不到回 None

只解碼、輸出 PNG，不用任何影片編碼器（桌面版附的 LGPL ffmpeg 沒有 libx264，這裡用不到它）。
尾格的取法：從結尾往前 1 秒開始解（-sseof），每解一格就覆寫同一個檔（-update 1），解完留下的就是最後一格；
不靠 ffprobe 算格數，可變幀率、時長標錯的檔也取得到。只用標準庫＋ffmpeg。
"""
import os
import shutil
import subprocess


class FramesError(RuntimeError):
    pass


def find_ffmpeg(env=None):
    env = os.environ if env is None else env
    for p in (env.get("FFMPEG"), shutil.which("ffmpeg")):
        if p and os.path.isfile(p) and os.access(p, os.X_OK):
            return p
    return None


def find_ffprobe(ffmpeg=None):
    """跟 ffmpeg 同一個目錄的 ffprobe（桌面版兩支附在一起），再看 PATH；找不到回 None。"""
    if ffmpeg:
        p = os.path.join(os.path.dirname(ffmpeg), "ffprobe")
        if os.path.isfile(p) and os.access(p, os.X_OK):
            return p
    return shutil.which("ffprobe")


def _run(argv, out_png, timeout):
    r = subprocess.run(argv, capture_output=True, text=True, timeout=timeout, stdin=subprocess.DEVNULL)
    if r.returncode != 0 or not os.path.isfile(out_png) or os.path.getsize(out_png) == 0:
        raise FramesError("取格失敗（exit %s）：%s" % (r.returncode, (r.stderr or "")[-300:]))
    return out_png


def first(video, out_png, ffmpeg=None, timeout=60):
    ff = ffmpeg or find_ffmpeg()
    if not ff:
        raise FramesError("找不到 ffmpeg")
    return _run([ff, "-hide_banner", "-loglevel", "error", "-y", "-i", video, "-frames:v", "1", out_png], out_png, timeout)


def last(video, out_png, ffmpeg=None, timeout=60):
    ff = ffmpeg or find_ffmpeg()
    if not ff:
        raise FramesError("找不到 ffmpeg")
    # 不到 1 秒的片也行：-sseof 落在開頭之前時 ffmpeg 會夾到開頭（tests 用 0.5 秒的片守著）
    return _run([ff, "-hide_banner", "-loglevel", "error", "-y", "-sseof", "-1", "-i", video, "-update", "1", out_png],
                out_png, timeout)
