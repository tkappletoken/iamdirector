"""鎖位品管（plan_ea79c4 M7-6）：生成出來的第一格，構圖有沒有照灰模首幀（角色、道具、地平線在不在原位）。

灰模是中性灰加分色方塊，生成的是真實畫面：直接比像素（SSIM）分不出好壞——顏色、明暗甚至會反過來
（灰模裡比背景暗的角色，生成出來可能比背景亮）。所以比的是**輪廓在哪裡**：兩邊都縮成 36×64 灰階、
算梯度強度（不管亮暗方向），再算兩張梯度圖的相關係數（負的當 0）。
11-20 合成畫面實測：位置對、顏色材質雜訊全不同 0.60；主體換位＋地平線跑掉 0.03（模糊後 SSIM 只有 0.76 對 0.71，分不開）。

**門檻還沒用真實生成校準，預設只量不判**（threshold=None：ok 照讀不讀得到，分數照記）；
校準後由呼叫端給 threshold，低於門檻 → framing_drift、redo＝重抽這一鏡（M3 takes.retake_plan 吃）。
報告是 filming.qc_report 的形狀。只用標準庫＋ffmpeg。
"""
import math
import subprocess

from . import qc_report

W, H = 36, 64               # 比較的解析度（直式；橫式呼叫端給 size=(64, 36)）
BLUR = 0.8


def _gray(ffmpeg, path, at, size, timeout):
    w, h = size
    argv = [ffmpeg, "-v", "error"] + (["-ss", "%.3f" % at] if at else []) + [
        "-i", path, "-frames:v", "1", "-vf", "scale=%d:%d:flags=area,format=gray,gblur=sigma=%s" % (w, h, BLUR),
        "-f", "rawvideo", "-"]
    r = subprocess.run(argv, capture_output=True, timeout=timeout, stdin=subprocess.DEVNULL)
    return list(r.stdout) if r.returncode == 0 and len(r.stdout) == w * h else None


def gradient(g, size):
    """灰階 → 每格的梯度強度（中央差分，邊界夾住）。"""
    w, h = size
    out = []
    for y in range(h):
        for x in range(w):
            gx = g[y * w + min(x + 1, w - 1)] - g[y * w + max(x - 1, 0)]
            gy = g[min(y + 1, h - 1) * w + x] - g[max(y - 1, 0) * w + x]
            out.append(math.hypot(gx, gy))
    return out


def correlate(a, b):
    """相關係數，負的與沒有變化的當 0。"""
    ma, mb = sum(a) / len(a), sum(b) / len(b)
    da = math.sqrt(sum((x - ma) ** 2 for x in a))
    db = math.sqrt(sum((y - mb) ** 2 for y in b))
    if not da or not db:
        return 0.0
    return max(0.0, sum((x - ma) * (y - mb) for x, y in zip(a, b)) / (da * db))


def score(ffmpeg, blockout_png, generated, at=0.0, size=(W, H), timeout=60):
    """灰模首幀 vs 生成影片（或圖）在 at 秒那一格的構圖相似度 0–1。讀不到回 None。"""
    a = _gray(ffmpeg, blockout_png, 0.0, size, timeout)
    b = _gray(ffmpeg, generated, at, size, timeout)
    if a is None or b is None:
        return None
    return round(correlate(gradient(a, size), gradient(b, size)), 3)


def measure(shot_key, blockout_png, generated, ffmpeg="ffmpeg", threshold=None, aspect_size=None, measure=None):
    """→ qc_report。measure(blockout_png, generated) 可注入（測試用），預設 score()。"""
    size = (W, H) if aspect_size is None else aspect_size
    fn = measure or (lambda a, b: score(ffmpeg, a, b, size=size))
    s = fn(blockout_png, generated)
    redo = {"scope": "shot", "target": shot_key}
    if s is None:
        return qc_report.report("lock_qc", shot_key, False, None, ["unreadable"], redo, "lock_qc", "讀不到畫面")
    s = max(0.0, min(1.0, s))
    if threshold is None:
        return qc_report.report("lock_qc", shot_key, True, s, (), None, "lock_qc",
                                "構圖相似度 %.3f（門檻未校準，只量不判）" % s)
    ok = s >= threshold
    return qc_report.report("lock_qc", shot_key, ok, s, () if ok else ["framing_drift"], None if ok else redo,
                            "lock_qc", "構圖相似度 %.3f（門檻 %.2f）" % (s, threshold))
