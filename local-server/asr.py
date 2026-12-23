"""語音轉文字（/api/transcribe）的共用層：網頁版（studio_admin）與桌面本機（local/studio_local）同一份。

兩邊只差「音檔從哪裡來」與「誰付錢」：
  桌面   成片或音檔在本機、用你自己的金鑰（上游照實際收）
  網頁   成片向上游拿、本站點數或你自己的金鑰（點數照目錄單價 × 秒數先算上限、預扣，送完照上限結算）

這裡只做不碰儲存、不碰錢的部分：錄音解碼、ffmpeg 轉成 16kHz 單聲道 wav、組上游 payload、讀回文字、
從 /v2/models 那一列的單價算這段音的價格上限。只准 import 標準庫（桌面版附的 Python 沒有第三方套件）。
"""
import base64
import binascii
import math
import os
import re
import subprocess

ASR_MAX = 10 * 1024 * 1024             # AppleToken /v2/audio/transcriptions 的單檔上限
ASR_DEFAULT = "qwen3-asr-flash"        # 字幕辨識的預設（金鑰面板沒選時）
WAV_RATE = 16000                        # 16kHz、單聲道、16 bit：每秒 32000 位元組
WAV_HEADER = 44
# 瀏覽器 MediaRecorder 錄的一段音（表演筆記的語音輸入），data URL
AUDIO_DATA = re.compile(r"^data:audio/(webm|ogg|wav|x-wav|wave)(?:;codecs=[A-Za-z0-9.,\"-]{1,40})?;base64,([A-Za-z0-9+/=]+)$")
AUDIO_EXT = {"webm": ".webm", "ogg": ".ogg", "wav": ".wav", "x-wav": ".wav", "wave": ".wav"}
# 按秒或按分鐘計價的單位名稱（上游目錄的寫法不只一種）；request＝每次固定價。其他單位（token 等）算不出上限
PER_SECOND = ("second", "seconds", "per_second", "audio_seconds")
PER_MINUTE = ("minute", "minutes", "per_minute", "audio_minutes")


class AsrError(Exception):
    def __init__(self, code, msg):
        super().__init__(msg)
        self.code, self.msg = code, msg


def decode_recording(value):
    """body.audio（data URL）→ (原始位元組, 副檔名)。不合法丟 AsrError。"""
    m = AUDIO_DATA.match(value) if isinstance(value, str) else None
    if not m:
        raise AsrError(400, "錄音要是 audio/webm、audio/ogg 或 audio/wav 的 data URL")
    try:
        raw = base64.b64decode(m.group(2), validate=True)
    except (binascii.Error, ValueError):
        raise AsrError(400, "錄音的內容解不開")
    if not raw:
        raise AsrError(400, "錄音是空的")
    if len(raw) > ASR_MAX:
        raise AsrError(413, "錄音太長（超過上游 10MB 的上限，約 5 分鐘）")
    return raw, AUDIO_EXT[m.group(1)]


def to_wav(ffmpeg, src, work):
    """src（檔案路徑）→ work 裡的 16kHz 單聲道 wav 路徑。ffmpeg 失敗回 None（多半是沒有音軌或檔案壞了）。"""
    wav = os.path.join(work, "a.wav")
    p = subprocess.run([ffmpeg, "-nostdin", "-loglevel", "error", "-y", "-i", src, "-vn", "-ac", "1",
                        "-ar", str(WAV_RATE), "-c:a", "pcm_s16le", "-fs", str(ASR_MAX + 1), wav],   # -fs：超過上限就停，不先轉完整段
                       capture_output=True, timeout=120)
    if p.returncode != 0 or not os.path.exists(wav):
        return None
    return wav


def wav_seconds(wav):
    return max(0.0, (os.path.getsize(wav) - WAV_HEADER) / float(WAV_RATE * 2))


def is_silent(wav):
    return os.path.getsize(wav) <= WAV_HEADER


def wav_data_uri(wav, too_long="音軌太長（超過上游 10MB 的上限，約 5 分鐘）"):
    if os.path.getsize(wav) > ASR_MAX:
        raise AsrError(413, too_long)
    with open(wav, "rb") as f:
        return "data:audio/wav;base64," + base64.b64encode(f.read()).decode()


def model_of(body):
    m = body.get("model") if isinstance(body, dict) else None
    return m.strip() if isinstance(m, str) and m.strip() else ASR_DEFAULT


def payload(model, data_uri):
    return {"model": model, "file": data_uri, "response_format": "json"}


def text_of(resp):
    t = resp.get("text") if isinstance(resp, dict) else None
    return t if isinstance(t, str) else ""


def price_cap(entry, seconds):
    """/v2/models 那一列 → 這段音最多花多少 USD。讀不出、單位不認得 → None（不能當成 0：0 是免費）。
    from≠to 時取 to（往貴的算）；按分鐘計價的不足一分鐘算一分鐘。"""
    pr = entry.get("pricing") if isinstance(entry, dict) else None
    if not isinstance(pr, dict):
        return None
    v = pr.get("to") if pr.get("to") is not None else pr.get("from")
    if isinstance(v, bool) or not isinstance(v, (int, float)) or v < 0:
        return None
    unit = pr.get("unit")
    if unit == "request":
        return round(float(v), 6)
    if unit in PER_SECOND:
        return round(float(v) * max(1, math.ceil(seconds)), 6)
    if unit in PER_MINUTE:
        return round(float(v) * max(1, math.ceil(seconds / 60.0)), 6)
    return None
