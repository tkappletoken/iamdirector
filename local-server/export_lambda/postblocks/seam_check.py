"""接縫品管（M1，optional＝預設關）：每個接縫量「上一段最後一格 vs 下一段第一格」的 SSIM（11-20 使用回饋 #2-9）。

長片接力（下一段首幀＝上一段尾幀）時，SSIM 低＝模型沒吃到首幀、接縫會跳。只量、不改畫面：
成片照常輸出，結果放進匯出狀態的 qc（跟 filming.qc_report 同一個形狀，Lambda 沒有 filming 套件所以這裡照抄形狀），
不合格的接縫給 redo＝{scope: shot, target: 下一段的段號（1 起算）}，之後 M3 的局部重做直接吃。

量測要跑 ffmpeg，所以**不在 compile 裡**：render.run 在 blocks 模式、pipeline 打開這塊時才呼叫 measure()；
量測壞了只記一筆退回（[postblocks] fallback seam_check:…），成片照常。"""
import re
import subprocess

from .base import Block

# 完全接不上的兩格（不同的雜訊、明暗相反）All: 會是負的；不認負號會被當成「讀不到」，最接不上的接縫反而漏掉
_SSIM = re.compile(r"All:(-?[0-9.]+)")


class SeamCheck(Block):
    id = "seam_check"
    label = "接縫品管"
    stage = "analyze"
    optional = True
    params = {"threshold": {"type": "number", "min": 0, "max": 1, "default": 0.5}}

    @staticmethod
    def ssim(ffmpeg, a, at_a, b, at_b, timeout=60):
        """兩支片各取一格（縮成 320×180 灰階）算 SSIM。讀不到回 None。"""
        argv = [ffmpeg, "-hide_banner", "-nostats", "-ss", "%.3f" % max(0.0, at_a), "-i", a, "-ss", "%.3f" % max(0.0, at_b),
                "-i", b, "-frames:v", "1", "-lavfi",
                "[0:v]scale=320:180,format=gray[x];[1:v]scale=320:180,format=gray[y];[x][y]ssim", "-f", "null", "-"]
        r = subprocess.run(argv, capture_output=True, text=True, timeout=timeout, stdin=subprocess.DEVNULL)
        m = _SSIM.search(r.stderr or "")
        return float(m.group(1)) if (r.returncode == 0 and m) else None

    def measure(self, p, spec, files, ffmpeg, measure=None):
        """→ [報告…]，一個接縫一份。measure(a, at_a, b, at_b) 可注入（測試用），預設 ssim()。"""
        th = float(p.get("threshold", 0.5))
        fps = float(spec["format"]["fps"])
        fn = measure or (lambda a, ta, b, tb: self.ssim(ffmpeg, a, ta, b, tb))
        out = []
        vs = spec["video"]
        for k in range(len(vs) - 1):
            a, b = vs[k], vs[k + 1]
            score = fn(files[a["key"]], a["out"] - 1.0 / fps, files[b["key"]], b["in"])
            seam = "seam%d" % (k + 1)
            if score is None:
                out.append(_report(seam, False, None, ["unreadable"], k + 2, "讀不到接縫畫面"))
                continue
            ok = score >= th
            out.append(_report(seam, ok, score, [] if ok else ["seam_jump"], None if ok else k + 2,
                               "SSIM %.3f（門檻 %.2f）" % (score, th)))
        return out


def _report(subject, ok, score, defects, redo_shot, note):
    return {"block": "seam_check", "subject": subject, "ok": ok, "score": None if score is None else round(score, 3),
            "defects": defects, "redo": None if redo_shot is None else {"scope": "shot", "target": str(redo_shot)},
            "source": "seam_check", "note": note[:120]}
