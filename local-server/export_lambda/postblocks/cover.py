"""封面縮圖輸出（M6，optional＝預設關）：成片做好之後，從成片取一格存成封面圖，附一份品管報告。

不動成片的 argv（沒有編譯掛勾）：跟接縫品管一樣，render.run 在 blocks 模式、pipeline 打開這塊時才呼叫
extract()；取圖或量測壞了只記一筆，成片照常 done。
    at=null  自動：從成片 30% 的地方起，用 thumbnail 濾鏡在 2 秒內挑最有代表性的一格
    at=秒數  指定那一格
品管：signalstats 量平均亮度（YAVG）與亮暗範圍（YHIGH−YLOW）。太暗＝cover_dark，太平（整片同一個顏色，
例如剛好抓到白閃或黑場）＝cover_flat；不合格給 redo＝{scope: step, target: cover}，換一格重取就好、不用重算成片。"""
import re
import subprocess

from .base import Block

_STAT = re.compile(r"lavfi\.signalstats\.(YAVG|YLOW|YHIGH)=([0-9.]+)")


class Cover(Block):
    id = "cover"
    label = "封面縮圖"
    stage = "output"
    optional = True
    params = {"at": {"type": "number", "min": 0, "max": 3600, "nullable": True, "default": None},
              "width": {"type": "enum", "values": [320, 480, 720, 1080], "default": 720},
              "format": {"type": "enum", "values": ["jpg", "png"], "default": "jpg"},
              "dark": {"type": "number", "min": 0, "max": 255, "default": 24},
              "flat": {"type": "number", "min": 0, "max": 255, "default": 16}}

    def argv(self, p, src, demuxer, duration, dest, fps=24):
        """→ ffmpeg 參數（不含 ffmpeg 本身）。src 是成片（我們自己產生的），照樣強制 demuxer、只准 file。"""
        import render
        if p.get("at") is None:
            at = round(max(0.0, duration * 0.3), 3)
            vf = "thumbnail=%d," % max(2, int(fps * 2))
        else:
            at = round(min(float(p["at"]), max(0.0, duration - 0.05)), 3)
            vf = ""
        vf += "scale=%d:-2,signalstats,metadata=mode=print" % int(p["width"])
        enc = ["-c:v", "mjpeg", "-q:v", "2"] if p["format"] == "jpg" else ["-c:v", "png"]
        return (["-y", "-hide_banner", "-nostats", "-ss", "%.3f" % at] + render.in_args(src, demuxer)
                + ["-frames:v", "1", "-vf", vf] + enc + ["-f", "image2", "-update", "1", dest]), at

    def extract(self, p, src, demuxer, duration, dest, ffmpeg, fps=24, run=None, timeout=120):
        """→ (封面路徑或 None, 報告)。run(argv) 可注入（測試用），回 (returncode, stderr)。"""
        argv, at = self.argv(p, src, demuxer, duration, dest, fps)

        def real(a):
            r = subprocess.run([ffmpeg] + a, capture_output=True, text=True, timeout=timeout, stdin=subprocess.DEVNULL)
            return r.returncode, r.stderr or ""
        code, err = (run or real)(argv)
        stats = {k: float(v) for k, v in _STAT.findall(err or "")}
        where = "auto" if p.get("at") is None else "%.3f" % at
        if code != 0 or not {"YAVG", "YLOW", "YHIGH"} <= set(stats):
            return None, report(False, None, ["unreadable"], "取不到封面（%s）" % where)
        defects = []
        if stats["YAVG"] < float(p["dark"]):
            defects.append("cover_dark")
        if stats["YHIGH"] - stats["YLOW"] < float(p["flat"]):
            defects.append("cover_flat")
        score = min(1.0, (stats["YHIGH"] - stats["YLOW"]) / 255.0)
        return dest, report(not defects, score, defects, "亮度 %.0f、範圍 %.0f（%s）"
                            % (stats["YAVG"], stats["YHIGH"] - stats["YLOW"], where))


def report(ok, score, defects, note):
    """形狀同 filming.qc_report.report（Lambda 沒有 filming 套件，照抄形狀；同 seam_check）。"""
    return {"block": "cover", "subject": "cover", "ok": ok, "score": None if score is None else round(score, 3),
            "defects": list(defects), "redo": None if ok else {"scope": "step", "target": "cover"},
            "source": "cover", "note": note[:120]}
