"""輪詢：影片工作與音軌後處理。

節奏照 `ui2.html` 量到的值，不是自己定的——那些數字是工作台實際在用的，
換一組沒有好處，只會多一個跟畫面對不起來的地方。

**逾時不等於失敗，這件事寫在型別裡。** 逾時回 `PollResult(timed_out=True)`，
不丟例外；因為「一直 processing」有一個已知的非故障原因：平台端的上游服務
暫時異常（例如平台上游額度用完——gateway 改判 503、輪詢退避重試），job 會停在
processing 直到恢復。2026-09-23 起上游金鑰是平台共用的，已經沒有「租戶自己那把
上游金鑰沒額度」這回事，所以提示不再叫人去查自己的上游金鑰。
把逾時說成「失敗」，會讓人去重送——那才是真的多花一次錢。
"""

import time

from .api import (PP_POLL_FAST, PP_POLL_FAST_COUNT, PP_POLL_MAX_TRIES,
                  PP_POLL_SLOW, PP_TERMINAL, VIDEO_POLL_429, VIDEO_POLL_FACTOR,
                  VIDEO_POLL_MAX, VIDEO_POLL_START, VIDEO_TERMINAL)
from .errors import ApiError

# 30 秒的成品正常就要 8～14 分鐘，所以預設給得寬。
# 設太短的代價不是「早點知道」，是製造假失敗。
VIDEO_TIMEOUT = 30 * 60

STILL_RUNNING_HINT = (
    "還在跑，不是失敗。可以之後再用同一個 id 查。"
    "如果長時間都不動，通常是平台端的上游服務暫時異常，不是你的描述或帳號設定造成的——"
    "請稍後再查；持續發生請聯絡我們。")


class PollResult:
    def __init__(self, data, timed_out=False, elapsed=0.0, tries=0):
        self.data = data or {}
        self.timed_out = timed_out
        self.elapsed = elapsed
        self.tries = tries

    @property
    def status(self):
        return self.data.get("status")

    @property
    def ok(self):
        return self.status == "completed"

    def __repr__(self):
        return "<PollResult status=%s timed_out=%s tries=%d>" % (
            self.status, self.timed_out, self.tries)


def poll_video(wb, job_id, timeout=VIDEO_TIMEOUT, sleep=time.sleep,
               now=time.monotonic, on_tick=None):
    """輪詢到 completed／failed／逾時。回 PollResult，逾時不丟例外。

    429 的退避跟一般退避是**兩條不同的曲線**（×2 到 60s vs ×1.25 到 20s），
    而且 429 不算一次失敗——這一點跟工作台前端一致。
    """
    started = now()
    delay = VIDEO_POLL_START
    tries = 0
    data = {}
    while True:
        if now() - started > timeout:
            return PollResult(data, timed_out=True, elapsed=now() - started,
                              tries=tries)
        tries += 1
        try:
            data = wb.job_status(job_id, retry=False)
        except ApiError as e:
            if e.status == 429:
                delay = min(delay * 2, VIDEO_POLL_429)
                sleep(delay)
                continue
            raise
        if on_tick:
            on_tick(data, tries)
        if data.get("status") in VIDEO_TERMINAL:
            return PollResult(data, elapsed=now() - started, tries=tries)
        sleep(delay)
        delay = min(delay * VIDEO_POLL_FACTOR, VIDEO_POLL_MAX)


def poll_post_process(wb, pp_id, max_tries=PP_POLL_MAX_TRIES, sleep=time.sleep,
                      now=time.monotonic, on_tick=None):
    """輪詢後處理。次數上限而非時間上限——跟工作台前端一致（60 次，約 2 分鐘）。

    終態是 `completed`／`failed`。**不是 `succeeded`**——那個字在這裡沒有出現過，
    值域出自 `post_processes` 表的 CHECK 約束。
    """
    started = now()
    data = {}
    for i in range(max_tries):
        try:
            data = wb.post_process_status(pp_id, retry=False)
        except ApiError as e:
            if e.status == 429:
                sleep(PP_POLL_SLOW)
                continue
            raise
        if on_tick:
            on_tick(data, i + 1)
        if data.get("status") in PP_TERMINAL:
            return PollResult(data, elapsed=now() - started, tries=i + 1)
        sleep(PP_POLL_FAST if i < PP_POLL_FAST_COUNT else PP_POLL_SLOW)
    return PollResult(data, timed_out=True, elapsed=now() - started,
                      tries=max_tries)
