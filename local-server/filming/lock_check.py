"""灰模接進生成之後，量「構圖有沒有鎖住」（M7-0；docs/blockout-to-gen.md）。

兩個數字，都只用 ffmpeg（不裝套件）：

    ssim_first(ffmpeg, 灰模首幀.png, 生成的影片)  → 生成的第一格 vs 灰模首幀的 SSIM（0–1，縮成 320×180 灰階；量法同 seam_check）
    order(ffmpeg, 圖, {名字: 色碼})               → 畫面裡各分色由左到右的順序（灰模裡每個角色是一種分色）
    measure(ffmpeg, 灰模首幀, 生成的影片, 分色)    → {"ssim", "order_ref", "order_gen", "same_order", "ok"}

「站位不換」＝生成的第一格裡，各分色由左到右的順序跟灰模首幀一樣。分色只在灰模（和照首幀做的假上游成片）裡看得到；
真的生成畫面上角色不是分色，要量站位得另外接人物偵測，這裡回 order_gen＝[]、same_order＝None（量不出來，不判）。
"""
import re
import subprocess

_SSIM = re.compile(r"All:([0-9.]+)")
GRID = 96                                               # 找分色時縮成 96×96（只看左右順序，比例變形不影響）
TOL = 32                                                # 每個通道差多少以內算同一色
MIN_PX = GRID * GRID * 3 // 100                         # 一種分色至少佔畫面 3% 才算看得到（雜訊畫面裡零星同色的點不算）
SSIM_MIN = 0.6                                          # ok 的下限：首幀有接上時（同一張圖蓋在開頭）SSIM 接近 1；沒接上時是不相干的畫面


def _run(argv, timeout, binary=False):
    return subprocess.run(argv, capture_output=True, text=not binary, timeout=timeout, stdin=subprocess.DEVNULL)


def ssim_first(ffmpeg, png, video, timeout=60):
    """灰模首幀 vs 生成影片的第一格。讀不到回 None。"""
    argv = [ffmpeg, "-hide_banner", "-nostats", "-i", png, "-i", video, "-frames:v", "1", "-lavfi",
            "[0:v]scale=320:180,format=gray[x];[1:v]scale=320:180,format=gray[y];[x][y]ssim", "-f", "null", "-"]
    try:
        r = _run(argv, timeout)
    except (OSError, subprocess.SubprocessError):
        return None
    m = _SSIM.search(r.stderr or "")
    return min(1.0, float(m.group(1))) if (r.returncode == 0 and m) else None


def _rgb(hexv):
    h = str(hexv).lstrip("#")
    if not re.fullmatch(r"[0-9a-fA-F]{6}", h):
        raise ValueError("色碼要是 #rrggbb：%r" % hexv)
    return tuple(int(h[i:i + 2], 16) for i in (0, 2, 4))


def _pixels(ffmpeg, src, timeout):
    """圖或影片的第一格 → GRID×GRID 的 rgb24 位元組。讀不到回 None。"""
    argv = [ffmpeg, "-hide_banner", "-loglevel", "error", "-i", src, "-frames:v", "1",
            "-vf", "scale=%d:%d:flags=neighbor" % (GRID, GRID), "-f", "rawvideo", "-pix_fmt", "rgb24", "-"]
    try:
        r = _run(argv, timeout, binary=True)
    except (OSError, subprocess.SubprocessError):
        return None
    return r.stdout if r.returncode == 0 and len(r.stdout) == GRID * GRID * 3 else None


def order(ffmpeg, src, colors, timeout=60):
    """→ 看得到的分色名字，依重心由左到右；讀不到圖回 None。colors：{名字: "#rrggbb"}。"""
    px = _pixels(ffmpeg, src, timeout)
    if px is None:
        return None
    want = {k: _rgb(v) for k, v in colors.items()}
    acc = {k: [0, 0] for k in want}                     # 名字 → [x 加總, 格數]
    for i in range(0, len(px), 3):
        p = px[i], px[i + 1], px[i + 2]
        for k, c in want.items():
            if max(abs(p[0] - c[0]), abs(p[1] - c[1]), abs(p[2] - c[2])) <= TOL:
                acc[k][0] += (i // 3) % GRID
                acc[k][1] += 1
                break
    seen = [(s / n, k) for k, (s, n) in acc.items() if n >= MIN_PX]
    return [k for _, k in sorted(seen)]


def measure(ffmpeg, blockout_png, video, colors, timeout=60):
    """→ {"ssim", "order_ref", "order_gen", "same_order", "ok"}。

    same_order：灰模看得到兩個以上分色、生成的第一格也看得到同一組時才判（True／False），否則 None（量不出來）。
    ok：SSIM ≥ SSIM_MIN，而且站位沒有判成換掉。"""
    s = ssim_first(ffmpeg, blockout_png, video, timeout)
    ref = order(ffmpeg, blockout_png, colors, timeout) or []
    gen = order(ffmpeg, video, colors, timeout) or []
    same = (gen == ref) if (len(ref) >= 2 and sorted(gen) == sorted(ref)) else None
    return {"ssim": None if s is None else round(s, 3), "order_ref": ref, "order_gen": gen, "same_order": same,
            "ok": s is not None and s >= SSIM_MIN and same is not False}
