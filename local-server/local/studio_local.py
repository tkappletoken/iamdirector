#!/usr/bin/env python3
"""本機模式的後端：桌面版不登入也能用（plan_b55614 P2）。

一台電腦、一個人、一把自己的 AppleToken 金鑰。跟正式站（studio_admin.py）的差別：

    沒有   帳號、登入、資格、點數、錢包、計費預扣、platform_objects、S3、背景對帳
    換成   專案與草稿 → SQLite（local/sqlite_store.py，跑的是正式站那支 studio_store.py）
           素材原檔   → 本機資料夾 <data-dir>/originals/
           金鑰       → 桌面版用系統鑰匙圈保管，啟動時經 stdin 交進來，只放記憶體
    共用   打上游（upstream.py）、分鏡解析與字幕（studio_tools）、AI 分鏡（storyboard、qc）、
           工作台介面（ui2.html，經 page_strip 去註解）——**import 同一份，不抄**

回應形狀照 studio_admin.py 的 own_key 路徑寫，ui2.html 不用分兩套。沒做的端點列在
manifest 的 missing，前端的攔截層會回一個看得懂的 501，不會變成一頁 HTML 404。

## 這支伺服器只給桌面版自己的視窗用

    * 只綁 127.0.0.1，port 由系統挑（--port 0），開好之後在 stdout 印 {"ready":true,"port":N}
    * 每次啟動一組隨機權杖（從 stdin 收到）。**每個請求**都要帶 X-Local-Token，連首頁也是——
      桌面版在 session 層幫自己的視窗補上，其他網頁、其他程式拿不到
    * Host 只收 127.0.0.1:N／localhost:N（擋 DNS rebinding）；有 Origin 就必須是自己
    * stdin 關掉（桌面版結束了）就跟著結束，不會留一支沒人管的伺服器

## 金鑰

金鑰只在記憶體。從 stdin 進來（啟動時或使用者在畫面上貼新的）；畫面上貼的那一把驗證過後，
經 stdout 交給桌面版加密保存（{"op":"store_key"}），桌面版回 store_result。
**不寫進 SQLite、不寫檔、不進任何 log**；回應與 log 只看得到末四碼。

    python3 -I local/studio_local.py --data-dir <資料夾>     （桌面版會幫你帶）
"""
import argparse
import base64
import binascii
import datetime
import hashlib
import hmac
import json
import os
import re
import sys
import secrets
import shutil
import subprocess
import tempfile
import threading
import time
import types
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib import parse

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
# 匯出：export_spec（驗形狀、組規格）＋ Lambda 那一份 render.py ＋ scripts/export_local.py（資料夾當 S3）
for _p in (HERE, ROOT, os.path.join(ROOT, "export_lambda"), os.path.join(ROOT, "scripts")):
    if _p not in sys.path:
        sys.path.insert(0, _p)

import export_local    # noqa: E402
import export_spec     # noqa: E402
import render          # noqa: E402

# 燒字幕的字型：Lambda 用它自己帶的文泉驛；桌面版不另外帶字型，macOS 用系統內建的蘋方
# （附的 ffmpeg 裡 libass 走 CoreText 找字型）。render.ass() 每次都讀這個模組變數。
if sys.platform == "darwin":
    render.FONT = "PingFang TC"
elif os.name == "nt":
    render.FONT = "Microsoft JhengHei"        # libass 走 DirectWrite，Windows 內建的微軟正黑體
else:
    render.FONT = "Noto Sans TC"              # Linux：libass 不靠 fontconfig，字型是桌面版附的（<ffmpeg>/fonts）

# Linux 的 H.264（11-16 決定：比照 Firefox）：安裝檔不附編碼器，桌面版附的 ffmpeg 旁邊只有
# 空殼 libopenh264.so.8。使用者同意後桌面版才向 Cisco 下載官方那一份，經 stdin 把資料夾交給這裡；
# **每次匯出前這裡再比對一次雜湊**，對不上就不用（檔案可能在兩次之間被換掉）。雜湊與 src/openh264.js 那份
# 必須相同（桌面版的 test/openh264.test.js 比對）。
OPENH264_SO = "libopenh264.so.8"
OPENH264_SHA256 = "2f0cde7c6a6abcf5cae76942894ea42897fa677bce4ed6c91a24dd1b041d5f04"   # Cisco libopenh264-2.6.0-linux64.8.so


def sha256_file(path):
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()
import approvals       # noqa: E402
import cast_refs       # noqa: E402
import sfx_library     # noqa: E402  —— 音效庫與配樂對拍（STUDIO_SFX_LIBRARY，預設關；跟網頁版同一份）
import my_sfx          # noqa: E402  —— 我的音效（匯入、改名、標籤、刪除）：桌面版的音效庫只有自己的＋串接，沒有平台音效庫
import sfx_providers   # noqa: E402  —— 串接外部音效庫（使用者自己的金鑰；跟網頁版同一份註冊表）
import post_fx         # noqa: E402  —— LibTV P7：空鏡頭建議與三種效果（跟網頁版同一份；STUDIO_POST_FX 預設關）
import video_edit      # noqa: E402  改片（plan manus-12-02_da9c23）：跟網頁版同一份，開關 STUDIO_VIDEO_EDIT 預設 off
import templates       # noqa: E402
import twist           # noqa: E402
import page_strip      # noqa: E402
import qc              # noqa: E402
import sqlite_store    # noqa: E402
import storyboard      # noqa: E402
import studio_store    # noqa: E402
import agent_tx        # noqa: E402
import scene_spec      # noqa: E402
import text_prop       # noqa: E402
import film_settings   # noqa: E402  —— 長片／交片接縫開關的設定檔（環境變數 > film_settings.json > 預設）
import chat_thread     # noqa: E402  —— 對話即介面的對話串（STUDIO_UI_V2_CHAT，預設關）
import work_frames     # noqa: E402  —— 作品每一鏡的首尾幀與參考圖（STUDIO_WORK_FRAMES，預設關）
import provider_registry  # noqa: E402  —— 供應商登錄表（STUDIO_PROVIDER_MODULES，預設關；關著不碰）
import local_media     # noqa: E402  —— 這台電腦上已經有的成品檔（給 YouTube 上架與投稿包讀）
import local_youtube   # noqa: E402  —— YouTube 上架（STUDIO_LOCAL_YOUTUBE，預設關；使用者自己的 Google 用戶端）
import local_pitch     # noqa: E402  —— 投稿包（STUDIO_LOCAL_PITCH，預設關；規格與打包跟網頁版同一份 pitch_core）
import studio_tools    # noqa: E402
import auto_edit       # noqa: E402  —— 一鍵粗剪與剪輯指令（plan ai_6883c4，STUDIO_AUTO_EDIT，跟網頁版同一份）
import line_timing     # noqa: E402  —— 分鏡分段秒數與台詞提醒（LibTV P3，STUDIO_LINE_TIMING，跟網頁版同一份）
import scene_angles    # noqa: E402  —— 場景表的多角度與全景（LibTV P8，STUDIO_SCENE_ANGLES，跟網頁版同一份）
import takes           # noqa: E402
import gen_retry       # noqa: E402
import job_timings     # noqa: E402  —— 實際耗時 → 預估等待時間（STUDIO_ETA_HINT，預設關）
import upstream        # noqa: E402
from upstream import ConsoleError, Cred, retry_field, with_hint  # noqa: E402

MOTION_DIR = os.path.join(ROOT, "motion_templates")      # 動作模板（P1）：App 附的灰模動作片，scripts/render_motion_templates.py 渲染


def _mt():
    cli = os.path.join(ROOT, "cli")              # 清單跟 /mcp 工具表同一份（cli/appletoken/core/motion_templates.py）
    if cli not in sys.path:
        sys.path.insert(0, cli)
    from appletoken.core import motion_templates
    return motion_templates


def _pc():
    cli = os.path.join(ROOT, "cli")              # 跟網頁版同一份規則（cli/appletoken/core/prompt_clean.py）
    if cli not in sys.path:
        sys.path.insert(0, cli)
    from appletoken.core import prompt_clean
    return prompt_clean


def _motion_resolve(body):
    """input_references 裡的 motion-template://<id> → App 附的那支檔的 data URI（上游收 data URI、會自己轉存）。"""
    mt = _mt()

    def url_for(tid):
        path = os.path.join(MOTION_DIR, tid + ".mp4")
        try:
            with open(path, "rb") as f:
                raw = f.read()
        except OSError:
            raise mt.MotionError(503, "這個版本的 App 沒附動作模板「%s」" % tid)
        return "data:video/mp4;base64," + base64.b64encode(raw).decode("ascii")
    return mt.resolve(body, url_for)


DEFAULT_BASE = "https://appletoken.app/v2"
TIMEOUT = 15
GENERATE_TIMEOUT = 120
# 生圖是同步端點，上游（GMI 等非同步的家）在 gateway 那一趟裡輪詢，經 nginx 最多 600 秒才回。
# 本機先放棄的話額度可能已扣、圖拿不到，而 AppleToken 的生圖沒有可以回頭查的 id（11-18 真實測試 B6）
IMAGE_TIMEOUT = 610
IMAGE_TIMEOUTS_KEPT = 50
# 生圖逾時／斷線後找回（2026-11-20）：IMAGE_RECOVER=off|shadow|on，預設 off＝跟以前一字不差（不讀 usage）。
#   shadow  讀 /v2/usage 的圖片列（送出前到現在、同一個模型），只記「找得到／找不到／多筆」（kv image_recover_log），回應不變
#   on      剛好一筆才拿它的 job_id 打 GET /v2/images/{id} 把圖拿回來；零筆或多筆不猜，只說「可能已生成，到用量頁查」
# 找法在 upstream.py（find_image／recover_image），網頁版的非同步生圖用同一份。只讀、不重送。
IMAGE_RECOVER_KEPT = 50
image_recover_mode = upstream.image_recover_mode
_dropped = upstream.dropped
CONCAT_MAX = 30                        # 一次最多接幾支
# 合併成一部（/api/concat、交片預覽）的引擎：legacy＝原本自己組 ffmpeg（預設，一字不差）、blocks＝走後製積木
# （export_spec → export_local → render 的 concat 那一塊；失敗自動退回 legacy）、shadow＝照舊回 legacy，背景再跑一次
# blocks 比對。設定檔 concat.json 優先，沒設看 STUDIO_LOCAL_CONCAT_ENGINE。只有人能切：設定頁「匯出引擎」那一格的
# 「接片引擎」打 /api/local/concat-engine，不在 AGENT_ALLOWED（Agent 回 403）
CONCAT_ENGINES = ("legacy", "shadow", "blocks")
FILM_SEAM_TRIM_ENV = "STUDIO_FILM_SEAM_TRIM"     # 交片接片：首幀接力的那一段去掉第 1 格（＝上一段最後一格）；沒開＝照舊整段硬接
# 交片接片：每個鏡頭接縫交叉淡化（postblocks transition 的 fade，總長不變）＋每個接縫量 SSIM、出接縫品管報告與對照圖。
# 只量、只報告：不自動重抽、不送任何上游請求（重抽要花錢，由人或 Agent 另外決定）。沒開＝跟以前一模一樣。
# 跟 STUDIO_FILM_SEAM_TRIM 各自獨立，四種組合都能跑（兩個都開＝先去掉接力那一格、再淡接）。
FILM_SEAM_XFADE_ENV = "STUDIO_FILM_SEAM_XFADE"
FILM_SEAM_XFADE_SECONDS_ENV = "STUDIO_FILM_SEAM_XFADE_SECONDS"   # 淡化長度（秒），預設 0.2；超出 0.05–1.5 用預設
FILM_SEAM_XFADE_DEFAULT = 0.2
# 交片接片：每個接縫的聲音淡出淡入（音軌每一段頭尾 afade，長度同 STUDIO_FILM_SEAM_XFADE_SECONDS）。不重疊音軌，
# 所以總長與對嘴時間都不變（真的 acrossfade 要讓兩段重疊，會把後一段的聲音往前推）。沒開＝跟以前一模一樣。
FILM_SEAM_AFADE_ENV = "STUDIO_FILM_SEAM_AFADE"
MUTE_MODEL_AUDIO_ENV = "STUDIO_MUTE_MODEL_AUDIO"   # 合併時影片原聲預設靜音（對嘴：配音另外鋪）；沒開＝照舊保留原聲


def film_seam_afade(env=None):
    """交片接縫聲音淡出淡入的秒數；STUDIO_FILM_SEAM_AFADE 沒開回 None（長度跟畫面淡接同一個設定）。"""
    env = os.environ if env is None else env           # env：film_settings.effective_env()（設定檔補進沒設的鍵）
    if env.get(FILM_SEAM_AFADE_ENV, "").strip().lower() not in ("1", "on", "true"):
        return None
    try:
        d = float(env.get(FILM_SEAM_XFADE_SECONDS_ENV) or FILM_SEAM_XFADE_DEFAULT)
    except ValueError:
        return FILM_SEAM_XFADE_DEFAULT
    return round(d, 3) if 0.05 <= d <= 1.5 else FILM_SEAM_XFADE_DEFAULT


def film_seam_xfade(env=None):
    """交片接縫淡化的秒數；STUDIO_FILM_SEAM_XFADE 沒開回 None。"""
    env = os.environ if env is None else env           # env：film_settings.effective_env()（設定檔補進沒設的鍵）
    if env.get(FILM_SEAM_XFADE_ENV, "").strip().lower() not in ("1", "on", "true"):
        return None
    try:
        d = float(env.get(FILM_SEAM_XFADE_SECONDS_ENV) or FILM_SEAM_XFADE_DEFAULT)
    except ValueError:
        return FILM_SEAM_XFADE_DEFAULT
    return round(d, 3) if 0.05 <= d <= 1.5 else FILM_SEAM_XFADE_DEFAULT


def mute_model_audio(asked):
    """合併要不要把影片原聲換成靜音。開關沒開：一律 False（請求帶什麼都不看，跟以前一模一樣）；
    開了：請求沒帶 mute_model_audio 就是 True，帶 false 才保留原聲。"""
    if os.environ.get(MUTE_MODEL_AUDIO_ENV, "").strip().lower() not in ("1", "on", "true"):
        return False
    return asked is not False


CONCAT_SHADOW_LOAD = 30.0              # shadow 那次重編碼很吃 CPU：1 分鐘負載超過這個就跳過
_CONCAT_SHADOW = threading.Lock()      # shadow 同一時間只跑一支
CONCAT_NAME = re.compile(r"(?:^|/)download\?id=([A-Za-z0-9_-]{1,64})$")
# ui2 的 mergeGo 送 job.file：studioAdapt 的 /api/download 墊片補的 '<id>.mp4'（0.2.9 VM 11-19）。
# 只收純檔名：沒有斜線、沒有 ..、副檔名只能是 .mp4；拿到的 id 照樣走 _cache_job 在本機找。
CONCAT_FILE = re.compile(r"([A-Za-z0-9_-]{1,64})\.mp4")      # 用 fullmatch：$ 會放過結尾的換行
CAST_IMAGE_DEFAULT = "gpt-image-2"     # 角色定裝照的預設（金鑰面板沒選時；MODEL-DEFAULTS 的推薦第一支）
ASR_DEFAULT = "qwen3-asr-flash"        # 字幕辨識的預設（同上）
ASR_MAX = 10 * 1024 * 1024             # AppleToken /v2/audio/transcriptions 的單檔上限
IMAGE_MAGIC = ((b"\x89PNG\r\n\x1a\n", "image/png"), (b"\xff\xd8\xff", "image/jpeg"), (b"GIF8", "image/gif"))
JOB_SRC = re.compile(r"^/api/download\?id=([A-Za-z0-9_-]{1,64})$")
SHA_SRC = re.compile(r"^/api/(?:audio/content|local/media)\?sha=([0-9a-f]{64})$")
CONFIRM_BUDGET = 100
MODELS_TTL = 60.0
SB_QUOTE_TTL = 1800
TEXT_PROP_POST = ("/api/text-prop/quote", "/api/text-prop")
QUOTE_TTL = 3600
BODY_MAX = 512 * 1024
# 表演筆記的語音輸入（/api/transcribe 的 body.audio）：瀏覽器 MediaRecorder 錄的一段音，data URL。
# 解出來的原始錄音上限跟上游一樣是 ASR_MAX；base64 會大 4/3，再留一點給 JSON 包裝
AUDIO_DATA = re.compile(r"^data:audio/(webm|ogg|wav|x-wav|wave)(?:;codecs=[A-Za-z0-9.,\"-]{1,40})?;base64,([A-Za-z0-9+/=]+)$")
AUDIO_EXT = {"webm": ".webm", "ogg": ".ogg", "wav": ".wav", "x-wav": ".wav", "wave": ".wav"}
DRAIN_MAX = 64 * 1024 * 1024             # 提早回應時最多讀掉多少沒用的 body；超過就關線（不替對方把記憶體讀爆）
BODY_LIMITS = {"/api/assets": 24 * 1024 * 1024, "/api/image-generate": 24 * 1024 * 1024,
               "/api/export": 24 * 1024 * 1024, "/api/local/work-import": 2 * 1024 * 1024,
               "/api/qc": 3 * 1024 * 1024,
               "/api/transcribe": 14 * 1024 * 1024,
               "/api/my-sfx/import": 42 * 1024 * 1024}   # 一支音效最多 30MB（my_sfx.MAX_BYTES），base64 之後約 40MB   # body.audio（表演筆記錄音，原始上限 ASR_MAX）；src 那條照舊只有幾十個字
MEDIA_MAX = 4 * 1024 ** 3              # 單一媒體檔的理智上限（跟雲端 cloud_sync.FILE_MAX 一樣；寫入是串流的）
# 本機媒體的型別白名單（安全審查 11-16）：回傳是同源，不收 svg／html 這類會跑腳本的型別
MEDIA_MIME = re.compile(r"^(video/(mp4|quicktime|webm)|audio/(mpeg|mp3|mp4|aac|wav|x-wav|wave|flac|ogg)"
                        r"|image/(png|jpeg|webp|gif))$")
AUDIO_REF = re.compile(r"/api/audio/content\?sha=([0-9a-f]{64})")
IMAGE_INLINE_MAX = 20 * 1024 * 1024
ORIGINAL_MAX = 20 * 1024 * 1024

ID = re.compile(r"^[A-Za-z0-9_-]{1,64}$")
QID = re.compile(r"^[A-Za-z0-9_-]{1,128}$")
ASSET_ID = re.compile(r"^ast_[0-9a-f]{20}$")
UPLOAD_ID = re.compile(r"^upl_[0-9a-f]{32}$")       # 預簽直傳的 id（同 studio_admin）
OUTPAINT_MAX = 20 * 1024 * 1024                    # 外擴的原圖上限（同 s3_originals.MAX_BYTES）
ASSET_MIME = re.compile(r"^(image|video|audio)/[A-Za-z0-9.+-]{1,60}$")
PROJECT_ID = re.compile(r"^[0-9a-fA-F-]{36}$")
ASSET_URI = re.compile(r"^asset\s*:\s*/*\s*(ast_[0-9a-f]{20})$", re.I)
DATA_URI = re.compile(r"^data:([a-z]+/[A-Za-z0-9.+-]{1,60});base64,", re.I)
MANIFEST_SLOT = "<!-- STUDIO-MANIFEST -->"

CAPABILITIES = (("video", "影片"), ("image", "圖片"), ("tts", "配音"), ("music", "配樂"), ("lipsync", "對嘴"))
PROVIDED = ("video", "image", "tts", "music")
ENGINE_CHOICES = ("legacy", "blocks", "shadow")     # 跟 postblocks.ENGINES 同一組（tests/test_postblocks 對照）
NEEDS_KEY = "還沒有可用的模型目錄：到「付款與金鑰」貼上你自己的 AppleToken 金鑰"
NO_KEY = {"error": "還沒有付款方式：請貼上你自己的 AppleToken 金鑰", "need_key": True}

# 這一版做了的端點（其餘都在 MISSING，前端會停用並說明原因）
LOCAL_API = (
    "/api/version", "/api/ffmpeg", "/api/me", "/api/usage",
    "/api/payer", "/api/payer/key", "/api/payer/key/delete", "/api/payer/choice",
    "/api/model-groups", "/api/estimate", "/api/generate", "/api/status", "/api/download",
    "/api/confirm-status", "/api/charges", "/api/image-generate",
    "/api/image", "/api/transcribe",       # 角色庫「生參考圖」、全部轉錄（11-18 真實測試 B7）
    "/api/check-refs",                     # 參考素材計數（純函式，不打上游；11-18 B8）
    "/api/post_fx/suggest",                  # LibTV P7 空鏡頭建議（純規則、不花錢；STUDIO_POST_FX 沒開回 404）
    "/api/concat",                         # 合併勾選的成片（本機 ffmpeg；11-18 真實測試報告「本機模式缺的功能」）
    "/api/assets", "/api/assets/support", "/api/assets/content",
    # 本機版（存 SQLite／不打上游／讀本機的 take 品管紀錄）：改素材名稱與標籤、檢查參考素材、看驗片評分
    "/api/assets/update", "/api/check-asset", "/api/qc/rating",
    "/api/qc/estimate",                    # 驗片查價（免費、唯讀：只查目錄單價算上限，不打 chat）
    # 素材刪除（只給人）、預簽直傳（大檔不經過本機伺服器的 JSON body）：用你自己的金鑰打上游（11-21 本機 100% 可用）
    "/api/assets/delete", "/api/assets/uploads", "/api/assets/uploads/complete",
    # 畫面外擴、後處理（human-only-audit c4）：人用自己的金鑰按下去就算確認；Agent 等使用者決定（agent_surface.LOCAL_PENDING_USER）
    "/api/image-outpaint", "/api/post-process", "/api/post-process-status", "/api/post-process-content",
    "/api/storyboard/quote", "/api/storyboard", "/api/parse-shots", "/api/captions",
    "/api/store", "/api/projects", "/api/projects/create", "/api/projects/delete",
    "/api/projects/rename", "/api/projects/items",
    # P3：聲音與本機匯出
    "/api/audio/speech", "/api/audio/music", "/api/audio/music-status", "/api/audio/music-content",
    "/api/audio/content", "/api/export", "/api/export/config", "/api/export/status", "/api/export/download",
    # 核准卡與 Agent 連線（P1）：卡片在本機 SQLite（approvals.py 與正式站共用），Agent 走 /mcp
    "/api/approvals", "/api/approvals/decide", "/api/approvals/submit", "/api/approvals/limits",
    "/api/works/create", "/api/local/mcp", "/api/local/mcp-token", "/api/local/result",
    # 迷因短片（P2）：範本報價、反轉偵測、一鍵匯出（字卡＋白閃＋對齊反轉點）
    "/api/works/quote", "/api/works/export", "/api/twist",
    # 讀回／複製一部作品（M2，使用回饋）：免費，Agent 也可以用
    "/api/works/get", "/api/works/clone",
    # 精準改一鏡／搬一鏡（遠端 MCP shot_edit／shot_move，網頁版同一份 studio_store）：帶讀到的樣子，被改過就 409
    "/api/works/shot-edit", "/api/works/shot-move",
    # Agent 交易式還原（forma 參考研究 F1，STUDIO_AGENT_TX 預設 off；SQL 在根目錄 agent_tx.py，網頁同一份）：
    # 關著時不在 manifest、POST 照舊 404、Agent 照舊 403
    "/api/agent-tx",
    # 預演場景的規格自述（forma 參考研究 F2，STUDIO_SCENE_SPEC 預設 off；根目錄 scene_spec.py，網頁同一份）：
    # 關著時不在 manifest、POST 照舊 404、Agent 照舊 403
    "/api/scene-spec",
    # 打字就生道具（STUDIO_TEXT_PROP_AI＋STUDIO_TEXT_PROPS 預設 off；根目錄 text_prop.py，網頁同一份）：用你自己的金鑰，只給人。
    # 關著時不在 manifest、POST 照舊 404；Agent 照舊 403（不在 AGENT_ALLOWED／AGENT_FULL）
    "/api/text-prop/quote", "/api/text-prop",
    # 後製積木的開關（plan post-blocks_4502ed）：只給 App 裡的人切（Agent 不在 AGENT_ALLOWED），切了下一次匯出就生效
    "/api/local/engine",
    "/api/local/concat-engine",            # 接片引擎（合併成一部、交片預覽）：只有人能切，跟匯出引擎同一格
    # 後製積木（PB2）：列積木、預覽（dry_run，只編譯、不跑 ffmpeg、不寫檔）——Agent 也可以用（唯讀、不花錢）
    "/api/blocks", "/api/pipeline/preview",
    # 導演控制面板（11-20）：選項表＋預覽送出句。唯讀、不花錢、不送件；畫面在設定開關後面（預設關）。
    # 預覽要 filming/dir_controls，只在有人按「預覽送出句」時才 import（M0 WIRED 有登記）；STUDIO_LOCAL_DIRCTL=off 時回 501
    "/api/dir-controls", "/api/dir-controls/preview",
    # 3D 預演對準角色的機位（11-20）：過肩／反打／雙人，filming/camera_rigs 算、不花錢；
    # 只在有人按「對準角色」時才 import（M0 WIRED 有登記）；STUDIO_LOCAL_PREVIS_RIG=off 時回 501
    "/api/previs-rig",
    # 3D 預演整個場景下載成 .glb（plan 3d-forma-blender_03503c A4）：filming/scene_glb 組檔、不花錢、不寫檔；
    # 只在有人按「下載 .glb」時才 import（M0 WIRED 有登記）；STUDIO_PREVIS_GLB 沒開時在 import 之前就回 501
    "/api/previs-glb",
    # 每一鏡的導演控制給 Agent 寫（dirctl-mcp，使用者 16:08 核心架構：Agent 經 MCP 直接寫、不走允許，安全網是回預設與還原）：
    # POST 寫一鏡的 dc（寫前驗、留 dc_prev 可還原、null＝清掉）；GET 給畫面輪詢（rev 變了才重讀那幾格）
    "/api/works/shot-dirctl",
    # 場面調度（11-28，plan_ea79c4 dir-controls）：
    #   shot-blocking  一鏡的 3D 預演站位 → blocking 草稿（filming/previs_blocking＝previs/core.js blockingOf）。唯讀、不花錢；
    #                  Agent 的 previs_blocking_sync 先拿草稿，要寫入再走 shot-dirctl（dc_prev、undo 照舊）。
    #                  開關 STUDIO_LOCAL_BLOCKING_SYNC 預設關：關著回 501，MCP 工具也不在表上
    #   previs-from-dc 一鏡的 dc → 3D 預演的初始場景（dir_controls.to_scene）。唯讀、不花錢；畫面在 #pvBlocking 開著、
    #                  這一鏡還沒有預演場景時才打（已經有場景一律不覆蓋）
    "/api/works/shot-blocking", "/api/previs-from-dc",
    # 本機 Agent 的範圍開關（M2，plan_ea79c4）：只給 App 裡的人切（Agent 不在 AGENT_ALLOWED）
    "/api/local/agent-scope",
    # 每鏡候選與定稿、長片接力（M3，plan_ea79c4；036）：不花錢、不送件——Agent 也可以用
    "/api/takes", "/api/takes/move", "/api/takes/qc", "/api/takes/pick", "/api/takes/retake-plan",
    "/api/chains", "/api/chains/next", "/api/chains/move",
    # Filming Agent 主迴圈（m2-agent-loop 第三期）：開關 STUDIO_LOCAL_AGENT_LOOP／agent_loop.json，預設 off，
    # 關著時這三支回 501、不 import local/agent_exec 與 filming；開關本身只給 App 裡的人切
    "/api/local/agent/start", "/api/local/agent/step", "/api/local/agent/get", "/api/local/agent-loop", "/api/local/agent/plan",
    "/api/local/agent/runs", "/api/local/agent/film",
    # work_run（一條龍）：從作品一路拍到成片，就是主迴圈的便利入口（同一個開關，關著 501）
    "/api/local/work/run",
    # 首幀接力的開關（frame_relay.json，預設 off）：只有人切得動
    # 主迴圈自動驗片的開關（agent_qc.json，預設 off＝照舊由 Agent 自己看片）：只有人切得動
    "/api/local/agent-qc",
    "/api/local/frame-relay",
    # 長片／交片接縫的開關（film_settings.json；環境變數優先）：Agent 只讀得到，只有人能改
    "/api/local/film-settings",
    # 對話即介面（docs/ui-v2.md 第 11 節 B）：人跟外部 Agent 的對話串；STUDIO_UI_V2_CHAT 預設關，關著回 404
    "/api/local/chat",
    # 先對話、再長出專屬介面（filming-agent m2-adaptive-ui）：開關 STUDIO_LOCAL_UI_PROFILES／ui_profiles.json，預設 off，
    # 關著時 ui-desc 回 501、不 import local/ui_profiles 與 filming；開關只給 App 裡的人切
    "/api/local/ui-desc", "/api/local/ui-profiles",
    # Agent 直送（使用者 11-20）：mcp_direct.json，預設 off；開著時 Agent（MCP 工具與主迴圈）的報價在上限內當場核准、超過直接回錯誤
    "/api/local/mcp-direct",
    # 音效庫與配樂對拍（LibTV P5，STUDIO_SFX_LIBRARY 預設關）：關著時頁面清單拿掉、端點 404。音檔讀本機 STUDIO_SFX_DIR
    "/api/sfx/file", "/api/sfx/place", "/api/sfx/beats",
    # 我的音效＋串接（跟 STUDIO_SFX_LIBRARY 同一個開關；桌面開箱就開）：關著時頁面清單拿掉、端點 404。
    # 路徑不帶 /local：網頁版之後接同一組（畫面兩邊一致），現在網頁版還沒有
    "/api/my-sfx", "/api/my-sfx/import", "/api/my-sfx/update", "/api/my-sfx/delete",
    "/api/sfx-link/key", "/api/sfx-link/key/delete", "/api/sfx-link/search", "/api/sfx-link/add",
    # 用對話建立供應商模組（plan api_fe38d0 P3／P5）：draft／probe／save／export／import，Agent 經 MCP 直接執行；STUDIO_PROVIDER_MODULES 預設關，關著回 404
    "/api/local/providers",
)

# ── 本機的 Agent（P1）──────────────────────────────────────────────
#
# 兩種身分，判斷全在 _gate：
#   人      桌面 App 頁面帶的 X-Local-Token（Electron 在 init 經 stdin 交來，只在 App 裡）
#   Agent   POST /mcp 帶連線檔裡的權杖（Authorization: Bearer iadl_…），只能打 /mcp；
#           /mcp 的工具經回環打本機 /api/*，帶的是程序內的另一個秘密（st.agent_loop，從不落地）
# Agent 只能打下面這份清單（報價、讀取、建作品、送出已核准的卡）。核准、設上限、換權杖、貼金鑰
# 一律是人：Agent 拿到卡片 id 也核准不了（11-19 設計：放行只有人能做）。
AGENT_ALLOWED = {
    ("GET", "/api/version"), ("GET", "/api/model-groups"), ("GET", "/api/status"), ("GET", "/api/me"),
    ("GET", "/api/usage"), ("GET", "/api/payer"), ("GET", "/api/projects"), ("GET", "/api/store"),
    ("GET", "/api/charges"), ("GET", "/api/confirm-status"), ("GET", "/api/approvals"),
    ("GET", "/api/approvals/limits"), ("GET", "/api/local/result"), ("GET", "/api/ffmpeg"),
    ("POST", "/api/generate"), ("POST", "/api/estimate"), ("POST", "/api/approvals/submit"), ("POST", "/api/approvals"),
    ("POST", "/api/works/create"), ("POST", "/api/parse-shots"), ("POST", "/api/check-refs"), ("POST", "/mcp"),
    # P2：範本報價（照樣建卡、要人核准才送）、反轉偵測（唯讀）、本機匯出（不花錢）與它的進度
    ("POST", "/api/works/quote"), ("POST", "/api/works/export"), ("GET", "/api/twist"), ("GET", "/api/export/status"),
    # 後製積木（PB2）：唯讀、不花錢
    ("GET", "/api/blocks"), ("POST", "/api/pipeline/preview"),
    # 讀回／複製作品（M2）：免費、跟 create_work 一樣
    ("GET", "/api/works/get"), ("POST", "/api/works/clone"),
}
# take／接力（M3）：不花錢、不送件，Agent 也可以用（定稿時記成 picked_by=agent）
AGENT_ALLOWED |= set(takes.ROUTES)
# Filming Agent 主迴圈（第三期）：花錢照舊一律走核准卡（gate="cards"），Agent 放行不了、改不了上限；開關關著回 501
# Agent 動態（本機版）：Agent 記 timeline_place／timeline_trim、讀動態；export 只收人（_agent_activity 裡擋）
AGENT_ALLOWED |= {("GET", "/api/agent/activity"), ("POST", "/api/agent/activity")}
AGENT_ALLOWED |= {("POST", "/api/local/agent/start"), ("POST", "/api/local/agent/step"), ("GET", "/api/local/agent/get"),
                  ("POST", "/api/local/agent/plan"), ("GET", "/api/local/agent/runs"), ("GET", "/api/local/agent/film"),
                  ("GET", "/api/local/agent-loop"), ("POST", "/api/local/work/run")}
# 首幀接力：Agent 看得到開沒開（GET），切換只有人（POST 不在清單裡＝_gate 回 403）
AGENT_ALLOWED |= {("GET", "/api/local/frame-relay")}
AGENT_ALLOWED |= {("GET", "/api/local/film-settings")}
# 對話串：Agent 讀（chat_inbox）、寫（chat_post，記成 author=agent、可以夾一張卡）；人寫只收文字
AGENT_ALLOWED |= {("GET", "/api/local/chat"), ("POST", "/api/local/chat")}
# 供應商模組（P3）：Agent 直接 draft／probe／save（使用者 11-28：不做核准卡；試打花錢只靠單件上限）
AGENT_ALLOWED |= {("GET", "/api/local/providers"), ("POST", "/api/local/providers")}
# 介面描述檔：Agent 可以列、讀、存（記成 saved_by=agent）；切換、回預設、刪除由 ui_profiles 檢查身分（只有人）
AGENT_ALLOWED |= {("GET", "/api/local/ui-desc"), ("POST", "/api/local/ui-desc")}
UI_PROFILES_OFF = "介面描述檔沒有開（設定 ui_profiles.json 或 STUDIO_LOCAL_UI_PROFILES=on）"
# Agent 直送：Agent 看得到開沒開（GET），切換只有人（POST 不在清單裡＝_gate 回 403）
AGENT_ALLOWED |= {("GET", "/api/local/mcp-direct")}
# 主迴圈自動驗片：Agent 看得到開沒開（GET），切換只有人（POST 不在清單裡＝_gate 回 403）
AGENT_ALLOWED |= {("GET", "/api/local/agent-qc")}
# 導演控制與 3D 機位（dirctl-mcp）：都不花錢；寫入一鏡的 dc 不走允許（核心架構），安全網是 dc_prev 還原與清掉
AGENT_ALLOWED |= {("GET", "/api/dir-controls"), ("POST", "/api/dir-controls/preview"), ("POST", "/api/previs-rig"),
                  ("POST", "/api/works/shot-dirctl")}
# 場面調度的站位草稿：唯讀、不花錢（寫入照舊走 shot-dirctl）
AGENT_ALLOWED |= {("POST", "/api/works/shot-blocking")}
# 改片（STUDIO_VIDEO_EDIT，預設關＝兩條都 404）：Agent 直接執行，錢只靠每段硬上限（報價×1.5），不建核准卡
AGENT_ALLOWED |= {("POST", p) for p in video_edit.ROUTES}
# 預演場景的規格自述（F2）：唯讀、免費，基本範圍就能用；STUDIO_SCENE_SPEC 關著時閘門當它不存在
AGENT_ALLOWED |= {("POST", "/api/scene-spec")}
# 不花錢、不刪東西的本機動作也給 Agent（核心架構：Agent 直接控制，安全網在別處；刪除與花錢照舊不給）：
#   合併成一部（本機 ffmpeg）、素材的列／上傳（用你自己的金鑰上傳，上傳本身不扣點）、專案的建立／改名／加入移出（刪除不給）、
#   組字幕檔（純計算）、讀各開關的狀態（切換照舊只有你本人：POST 不在清單裡）。docs/human-only-actions.md 的 b1–b6
AGENT_ALLOWED |= {("POST", "/api/concat"), ("GET", "/api/assets"), ("POST", "/api/assets"), ("GET", "/api/assets/support"),
                  ("POST", "/api/projects/create"), ("POST", "/api/projects/rename"), ("POST", "/api/projects/items"),
                  ("POST", "/api/captions"), ("POST", "/api/assets/update"), ("POST", "/api/check-asset"),
                  ("GET", "/api/qc/rating"), ("GET", "/api/qc/estimate"),
                  ("GET", "/api/local/agent-scope"), ("GET", "/api/local/engine"), ("GET", "/api/local/concat-engine"),
                  ("GET", "/api/local/ui-profiles")}
# 首幀接力（docs/agent-executor.md 下一步三）：主迴圈 prev_last 的那一鏡，取上一鏡定稿的最後一格、用自己的金鑰上傳成素材，
# 當這一鏡的首幀。真的會上傳，所以預設 off，只看環境變數（使用者自己打開）。
FRAME_RELAY_ENV = "STUDIO_LOCAL_FRAME_RELAY"


def frame_relay_on():
    """只看環境變數（沒有設定檔時的預設）。實際用 State.frame_relay_on()：frame_relay.json 優先。"""
    return os.environ.get(FRAME_RELAY_ENV, "").strip().lower() in ("on", "1", "true")


def frame_relay(st, video_of, take_id):
    """上一鏡定稿（take）的最後一格 → 上傳（POST /assets，使用者自己的金鑰）→ ("asset://ast_…", None)。
    取不到、取格失敗、上傳失敗 → (None, 原因代碼)，呼叫端照舊送件。"""
    from filming import frames as ffr           # 只在主迴圈開著時才會走到這裡（agent_exec 已經載入 filming）
    try:
        t = st.db.run(lambda c, u: takes.get(c, u, take_id))
    except Exception:                            # noqa: BLE001
        return None, "take_unreadable"
    job = (t or {}).get("job_id")
    if not job:
        return None, "no_job"
    try:
        path = video_of(job)
    except Exception:                            # noqa: BLE001
        return None, "no_video"
    ff = st.ffmpeg or ffr.find_ffmpeg()
    if not ff:
        return None, "no_ffmpeg"
    tmp = tempfile.mkdtemp(prefix="iamd-relay-")
    try:
        png = os.path.join(tmp, "last.png")
        try:
            ffr.last(path, png, ffmpeg=ff)
            with open(png, "rb") as f:
                raw = f.read()
        except (ffr.FramesError, OSError, subprocess.SubprocessError):
            return None, "extract_failed"
        if not raw or len(raw) > 20 * 1024 * 1024:
            return None, "extract_failed"
        try:
            r = st.call("/assets", payload={"source": "data:image/png;base64," + base64.b64encode(raw).decode(),
                                            "name": "relay-%s" % take_id}, timeout=GENERATE_TIMEOUT)
        except ConsoleError:
            return None, "upload_failed"
        aid = r.get("id") if isinstance(r, dict) else None
        if not (isinstance(aid, str) and ASSET_ID.match(aid)):
            return None, "upload_failed"
        return "asset://" + aid, None
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


BLOCKOUT_MIME = {".png": "image/png", ".mp4": "video/mp4"}


def blockout_upload(st, path, name):
    """灰模首尾幀／運鏡片（本機渲染好、blockout.check 驗過）→ 上傳（POST /assets，使用者自己的金鑰）→ ("asset://ast_…", None)。
    讀不到、太大、上傳失敗 → (None, 原因代碼)，呼叫端照舊送件（M7-0，STUDIO_BLOCKOUT_SEND）。"""
    mime = BLOCKOUT_MIME.get(os.path.splitext(str(path or ""))[1].lower())
    if not mime:
        return None, "bad_file"
    try:
        with open(path, "rb") as f:
            raw = f.read()
    except OSError:
        return None, "unreadable"
    if not raw or len(raw) > 18 * 1024 * 1024:           # /api/assets 原檔約 18MB 上限（請求 24MB，base64 會變大）
        return None, "too_big"
    try:
        r = st.call("/assets", payload={"source": "data:%s;base64,%s" % (mime, base64.b64encode(raw).decode()),
                                        "name": name}, timeout=GENERATE_TIMEOUT)
    except ConsoleError:
        return None, "upload_failed"
    aid = r.get("id") if isinstance(r, dict) else None
    if not (isinstance(aid, str) and ASSET_ID.match(aid)):
        return None, "upload_failed"
    return "asset://" + aid, None


def seam_ssim(st, video_of, prev_job, job):
    """接縫分數（主迴圈自動驗片用）：上一鏡定稿的最後一格 vs 這一鏡的第一格，量法跟後製積木 seam_check 同一支
    （postblocks.seam_check.SeamCheck.ssim，縮成 320×180 灰階算 SSIM）。量不出來回 None。"""
    from filming import frames as ffr
    import postblocks.seam_check as sc
    ff = st.ffmpeg or ffr.find_ffmpeg()
    if not ff:
        return None
    tmp = tempfile.mkdtemp(prefix="iamd-seam-")
    try:
        png = os.path.join(tmp, "prev_last.png")
        ffr.last(video_of(prev_job), png, ffmpeg=ff)
        return sc.SeamCheck.ssim(ff, png, 0.0, video_of(job), 0.0)
    except Exception:                            # noqa: BLE001
        return None
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


AGENT_LOOP_OFF = "Filming Agent 主迴圈沒有開（設定 agent_loop.json 或 STUDIO_LOCAL_AGENT_LOOP=on）"
AGENT_RUN = re.compile(r"^agr_[0-9a-f]{24}$")
# 「Agent 可用全部功能」（M2，plan_ea79c4）：設定頁的開關，預設關（basic＝上面那份，跟以前一字不差）。
# 開了（full）才多放行分鏡、配音配樂、生圖、驗片。**花錢的一律變成核准卡**：Agent 的確認（confirm）照舊 409，
# 圖片與驗片沒有報價那一趟，Agent 打下去只建卡、不送上游；人核准（或在預先授權上限內自動核准）後用 submit_approved 送。
# 讀不到、壞掉、值不認得一律當 basic（寧可走舊路）。
AGENT_SCOPES = ("basic", "full")
AGENT_TX_ROUTE = ("POST", "/api/agent-tx")
AGENT_FULL = {
    ("POST", "/api/storyboard/quote"), ("POST", "/api/storyboard"),
    ("POST", "/api/audio/speech"), ("POST", "/api/audio/music"), ("GET", "/api/audio/music-status"),
    ("GET", "/api/audio/music-content"), ("GET", "/api/audio/content"),
    ("POST", "/api/image-generate"), ("POST", "/api/image"), ("POST", "/api/qc"),
    ("POST", "/api/qc/rate"),            # 評分不花錢（改寫上游那一件的評分）
    # 精準改分鏡（shot_edit／shot_move）：寫入作品那一格分鏡，放在「全部功能」這一級，basic 不放行（11-21）
    ("POST", "/api/works/shot-edit"), ("POST", "/api/works/shot-move"),
    # 交易式還原（F1）：rollback／undo 會改寫 KV 與分鏡，跟精準改分鏡同一級；STUDIO_AGENT_TX 關著時閘門當它不存在
    ("POST", "/api/agent-tx"),
}
# 開關只給人切，Agent 只讀得到狀態：AGENT_ALLOWED／AGENT_FULL 都是 (method, path)，這幾支只准 GET；
# POST 的 handler 第一行另有 _human()。tests/test_agent_switch_post.py 從 do_POST 掃「寫設定」的端點守著（不靠這張表）
AGENT_SWITCHES = ("/api/local/agent-loop", "/api/local/mcp-direct", "/api/local/agent-qc", "/api/local/frame-relay",
                  "/api/local/agent-scope", "/api/local/engine", "/api/local/concat-engine", "/api/local/ui-profiles",
                  "/api/local/film-settings")
if {("POST", p) for p in AGENT_SWITCHES} & (AGENT_ALLOWED | AGENT_FULL):
    raise RuntimeError("開關的 POST 不准放進 AGENT_ALLOWED／AGENT_FULL（只有人能切）")
SPEND_TTL = 30 * 60                      # 圖片／驗片的待核准請求在記憶體留多久（App 重開就要重新報價）
# 桌面版 local-server 要打包的 cli/appletoken 檔（只用標準庫；mcp/server.py 會 import MCP SDK、appletoken/cli 是命令列，
# 兩者都不打包）。路徑相對於 repo 根目錄，打包後要保持同樣的相對位置（_mcp_registry 從 ROOT/cli import）。
# tests/test_local_approvals.py 照這份清單複製到空資料夾、用 python -I 真的建一次工具表。
MCP_PACKAGE_FILES = (
    "cli/appletoken/__init__.py",
    "cli/appletoken/core/__init__.py", "cli/appletoken/core/api.py", "cli/appletoken/core/errors.py",
    "cli/appletoken/core/model_caps.py", "cli/appletoken/core/audio_prompt.py", "cli/appletoken/core/motion_templates.py",
    "cli/appletoken/core/http.py", "cli/appletoken/core/poll.py", "cli/appletoken/core/preflight.py",
    "cli/appletoken/core/redact.py", "cli/appletoken/core/session.py",
    "cli/appletoken/mcp/__init__.py", "cli/appletoken/mcp/activity.py", "cli/appletoken/mcp/tools.py",
    "cli/appletoken/mcp/lean.py",                    # MCP 精簡模式（F5，STUDIO_MCP_LEAN）：tools.py 檔頭就 import
)
AGENT_TOKEN_PREFIX = "iadl_"
_AGENT_NO_CONFIRM = "本機的 Agent 不能直接確認：這張報價已經附了核准卡，使用者核准後用 submit_approved 送出"
MCP_FILE = "mcp.json"
JOB_ID_OK = re.compile(r"^[A-Za-z0-9_-]{1,64}$")
_LATER = "本機模式還沒有這一項（之後的版本會補上）"
DIRCTL_OFF = "導演控制的預覽送出句已關閉（STUDIO_LOCAL_DIRCTL=off）"
# 每一鏡的 dc 的形狀與驗證（DC_KEYS、dc_clean、dc_controls、dc_desc）搬到 shot_controls（11-29：網頁版的「從導演控制起預演」也要用，規則只有一份）。這裡照舊用同樣的名字。
from shot_controls import DC_BLOCK_KEYS, DC_BY, DC_KEYS, dc_clean, dc_controls, dc_desc  # noqa: E402,F401


def _shot_index(board, shot):
    if isinstance(shot, int) and not isinstance(shot, bool):
        return shot - 1 if 1 <= shot <= len(board) else None
    if isinstance(shot, str) and shot:
        for i, s in enumerate(board):
            if isinstance(s, dict) and s.get("sid") == shot:
                return i
    return None
PREVIS_RIG_OFF = "3D 預演的對準角色已關閉（STUDIO_LOCAL_PREVIS_RIG=off）"
PREVIS_GLB_OFF = "3D 預演下載 .glb 還沒開"
BLOCKING_SYNC_OFF = "預演站位換算成導演控制還沒開（STUDIO_LOCAL_BLOCKING_SYNC=on 才有，預設關）"
_PREVIS_KEY = re.compile(r"^[a-z0-9_-]{1,32}$")
_PREVIS_SID = re.compile(r"^[a-z0-9]{4,}$")


def blocking_sync_on():
    return os.environ.get("STUDIO_LOCAL_BLOCKING_SYNC", "").strip().lower() in ("1", "on", "true")


def previs_keys(pid, sid):
    """一鏡的預演場景存在哪（＝ui2 STUDIO-R4 的 suffixNow／shotKey）：('previs-<專案前 8 碼>-<sid>' 或 '', 舊的整個專案一鍵)。"""
    seg = re.sub(r"[^0-9a-z]", "", str(pid or ""), flags=re.I)[:8].lower()
    suffix = "-" + seg if seg else ""
    k = "previs" + suffix + "-" + str(sid or "")
    return (k if _PREVIS_KEY.match(k) and _PREVIS_SID.match(str(sid or "")) else ""), "previs" + suffix
_LOGIN = "登入 iamdirector 帳號後才有這一項"
# Agent 動態（本機版）：Agent 經 MCP 的 timeline_place／timeline_trim 記一筆動作，開著的工作台（ui2 的 pollFeed）照做——
# 人看得到、隨時能在畫面上改回來（核心架構）。export（請人匯出）只收人：Agent 那邊等使用者決定（agent_surface.LOCAL_PENDING_USER）
ACTIVITY_MAX = 200
# 工作台開著哪部作品：ui2 輪詢 /api/agent/activity 時帶 open=<作品 id>（首頁帶 open=-）。
# timeline_place 的片屬於別的作品時立刻回 409，不讓工作台一直等（0.2.20 VM 驗收 c）。
# 只有最近 OPEN_FRESH 秒內輪詢過才算數（分頁在背景不輪詢）；不知道的時候照舊記下動作。
OPEN_FRESH = 45
ACTIVITY_TOOLS = {"timeline_place": "place", "timeline_trim": "trim", "export_request": "export"}

MY_SFX_API = tuple(p for p in LOCAL_API if p.startswith(("/api/my-sfx", "/api/sfx-link/")))
SFX_KEY_PREFIX = "sfx-"                 # 串接音效庫的金鑰在 keystore 的來源名稱：sfx-<那一家>（跟供應商模組分開，不會撞名）

MISSING = {
    "/api/upload": "本機素材改用下方的「素材」", "/api/uploads": "本機素材改用下方的「素材」",
    "/api/rates": "費率由 AppleToken 決定", "/api/timing": "測試站自用的生成耗時統計，本機不收集",
    # 非同步生圖的輪詢只在網頁版（瀏覽器到網站中間有 Cloudflare 的 100 秒上限）；本機生圖照樣同步、等 610 秒
    "/api/image-task": "本機生圖不需要輪詢",
    "/api/line-timing": "這個功能還沒開放",       # STUDIO_LINE_TIMING=on 時從這裡拿掉、宣告進 api（同網頁版）
    "/api/auto-edit": "這個功能還沒開放",         # STUDIO_AUTO_EDIT=on 時從這裡拿掉、宣告進 api（同網頁版）
    "/api/scene-angles": "這個功能還沒開放",     # STUDIO_SCENE_ANGLES=on 時從這裡拿掉、宣告進 api（同網頁版）
    "/api/assets/mirror": "本機模式只有你自己的金鑰，不需要複製素材",
    "/api/archive": "雲端封存只在網頁版（作品存在你這台電腦，備份用「同步到雲端」）",
    "/api/youtube/status": _LOGIN, "/api/youtube/connect": _LOGIN, "/api/youtube/disconnect": _LOGIN,
    "/api/youtube/playlists": _LOGIN, "/api/youtube/uploads": _LOGIN,
    "/api/youtube/uploads/cancel": _LOGIN, "/api/youtube/uploads/retry": _LOGIN, "/api/youtube/auto": _LOGIN,
    "/api/pitch/platforms": _LOGIN, "/api/pitch/preview": _LOGIN, "/api/pitch/packages": _LOGIN,
    "/api/pitch/download": _LOGIN,
    "/api/wallet/balance": _LOGIN, "/api/wallet/history": _LOGIN, "/api/wallet/options": _LOGIN,
    "/api/wallet/intent": _LOGIN, "/api/wallet/subscription": _LOGIN, "/api/wallet/subscribe": _LOGIN,
    # 網頁版的 Agent 權杖管理；本機的 Agent 用 MCP 連線檔（設定頁「MCP」那一格：看位置、重新產生權杖）
    "/api/agent/tokens": "本機的 Agent 用 MCP 連線檔，在設定頁「MCP」那一格看或重新產生",
    "/api/agent/tokens/revoke": "本機的 Agent 用 MCP 連線檔，在設定頁「MCP」那一格重新產生權杖就等於撤銷",
    "/api/agent/tokens/update": "本機的 Agent 用 MCP 連線檔，在設定頁「MCP」那一格看或重新產生",
    "/api/agent/pending": "本機花錢一律走核准卡（request_approval／status），沒有網頁版的確認模式",
    "/api/agent/pending/decide": "本機花錢一律走核准卡（request_approval／status），沒有網頁版的確認模式",
    "/api/logout": "本機模式不用登入",
}


# ── 介面描述檔（M4）：跟正式站同一套（filming.ui_schema），用的時候才 import ──
UI_DESC_KEY = "ui-desc"


def ui_desc_value(value):
    try:
        from filming import ui_schema
    except ImportError:
        return None, (503, {"error": "這一版沒有介面描述檔的驗證器，描述檔先不能存"})
    try:
        return ui_schema.store_value(value), None
    except ui_schema.DescError as e:
        return None, (400, {"error": "描述檔不合法：%s" % e})


def ui_desc_actions():
    try:
        from filming import ui_schema
        return ui_schema.client_actions(local=True)
    except Exception:                                  # noqa: BLE001
        return None


def ui_desc_components():
    from filming import ui_schema                      # ui_desc_actions 拿得到才會呼叫這支（同一個模組）
    comps = ui_schema.client_components(local=True)
    if not approvals.cards_on():
        # 使用者 11-28「不要用核准卡」：預設模式核准卡不是能放的元件（chat_post 回 400 並列出能放的；manifest 也不帶）。
        # 舊模式（STUDIO_APPROVAL_CARDS=on）照舊
        comps = {k: v for k, v in comps.items() if k != "approvals"}
    return comps


def last4(key):
    return key[-4:] if isinstance(key, str) and len(key) >= 8 else ""


_BAD_NAME = re.compile(r'[\\/:*?"<>|\x00-\x1f\x7f]+')


def safe_filename(name, limit=80):
    """下載檔名：拿掉 macOS／Windows 不允許的字元與控制字元，去掉頭尾的點與空白，限長（11-16 N4）。"""
    out = _BAD_NAME.sub("_", str(name or "")).strip(" .")
    out = re.sub(r"_+", "_", out)[:limit].strip(" ._")
    if out.upper().split(".")[0] in ("CON", "PRN", "AUX", "NUL") or re.match(r"(?i)^(COM|LPT)[1-9]$", out):
        out = "_" + out
    return out or "iamdirector"


def _uuid4():
    import uuid
    return str(uuid.uuid4())


class _FileResp:
    """把本機檔案包成 _relay 吃的形狀（read／close／headers）。"""

    def __init__(self, f, size):
        self._f = f
        self.headers = {"Content-Length": str(size)}

    def read(self, n):
        return self._f.read(n)

    def close(self):
        self._f.close()


class State:
    """整支伺服器共用的狀態。金鑰只在這裡（記憶體），repr 不帶它。"""

    def __init__(self, data_dir, base, ui_path):
        self.data_dir = data_dir
        self.base = base
        self.ui_path = ui_path
        self.token = None
        self._key = None
        self.key_verified_at = None
        self.lock = threading.Lock()
        self.db = sqlite_store.LocalDB(os.path.join(data_dir, "studio.db"))
        self.originals = os.path.join(data_dir, "originals")
        os.makedirs(self.originals, mode=0o700, exist_ok=True)
        self.models = None                # (取得時間, 回應)
        self._providers = None            # 供應商登錄表（STUDIO_PROVIDER_MODULES 開著才建）
        self._provider_flow = None        # 對話建立供應商模組（P3；開著才建）
        self.port = None                  # 這個伺服器真的連接埠（serve() 設；本機供應商模組不准指向它）
        self._src_keys = {}               # 其他來源的金鑰（appletoken 以外；只在記憶體，開關開著才收）
        self._src_verified = {}
        self.quotes = {}                  # 影片報價：quote_id → {"open_ended", "status", "t"}（也存 SQLite local_quotes）
        self.agent_loop = secrets.token_urlsafe(32)   # /mcp 工具回環用；只在這個程序的記憶體裡
        self.mcp_token = None             # 連線檔裡的 Agent 權杖（明文只在 0600 的連線檔與記憶體）
        self.dirctl_revs = {}             # 分鏡格（sb_<專案>）→ Agent 寫 dc 的次數；畫面輪詢它決定要不要重讀（只在記憶體）
        self.dirctl_writes = {}           # 分鏡格 → {sid: Agent 最後一次寫它時的 rev}（畫面存檔時逐鏡合併用）
        self.dirctl_lock = threading.Lock()
        self.mcp_path = os.path.join(data_dir, MCP_FILE)
        self.sb = {}                      # AI 分鏡報價：ref → {"q", "t", "status", "result"}
        self.sp = {}                      # 打字就生道具的報價：ref → {"q", "t", "status", "result"}
        self.desktop = None               # Controller（有桌面版接在 stdin 時）
        self._page = None
        self.audio = {}                   # 配音／配樂報價：ref → {"kind", "payload", "t", "status"}
        self.spend = {}                   # Agent 的圖片／驗片待核准請求（M2）：ref → {"kind", "body", "t", "status"}
        self.media = os.path.join(data_dir, "media")         # 音檔（內容定址：<sha256>＋.json）
        os.makedirs(self.media, mode=0o700, exist_ok=True)
        self.exports_root = os.path.join(data_dir, "exports")  # export_local 的「資料夾當 S3」
        self.exports = {}                 # exp_… → {"id","state","title","created_at",…}
        self.workbench_open = None        # (作品 id 或 ""＝首頁, time.monotonic())：工作台最近一次輪詢動態時開著哪部
        self.activity = []                # Agent 動態（/api/agent/activity）：放進剪輯軌、裁切、請人匯出；只放記憶體、最多 ACTIVITY_MAX 筆
        self.export_lock = threading.Lock()   # 一次只拼一支（ffmpeg 很吃 CPU）
        self.media_lock = threading.Lock()    # job_media 的讀改寫（背景落地與同步同時進來）
        self.landing = {}                 # 正在落地的成片：job id → Lock（同一支只下載一次）
        self.ffmpeg = None
        self.ffmpeg_dir = None
        self.openh264_dir = None          # 桌面版交來、已驗過雜湊的 Cisco OpenH264 所在資料夾（Linux）
        self.ffprobe = None
        self._my_sfx = None
        self.youtube_secret = None        # 殼 keystore 的 youtube 來源（init 帶來；STUDIO_LOCAL_YOUTUBE 開著才收）
        self._youtube = None              # local_youtube.LocalYouTube（開關開著、第一次用到才建）
        self._pitch = None                # local_pitch.LocalPitch（同上）

    def youtube(self):
        with self.lock:
            if self._youtube is None:
                self._youtube = local_youtube.LocalYouTube(self.data_dir, _media_sources(self), self._store_youtube_secret,
                                                           lambda aid: _read_original(self, aid), self.youtube_secret)
            return self._youtube

    def pitch(self):
        with self.lock:
            if self._pitch is None:
                self._pitch = local_pitch.LocalPitch(self.data_dir, _media_sources(self), lambda aid: _read_original(self, aid),
                                                     lambda jobs: _local_charges(self, jobs),
                                                     lambda _uid, job, _payer: _local_model_of(self, job),
                                                     lambda pid: _local_project_exists(self, pid))
            return self._pitch

    def _store_youtube_secret(self, value):
        """YouTube 的用戶端與授權存進殼的 keystore（來源 youtube）。沒有殼（測試）就只留在記憶體。"""
        if not self.desktop:
            return False
        if value:
            return bool(self.desktop.request({"op": "store_key", "key": value, "source": local_youtube.SOURCE}).get("persisted"))
        return bool(self.desktop.request({"op": "clear_key", "source": local_youtube.SOURCE}).get("ok"))

    def __repr__(self):
        return "State(key=%s)" % ("set" if self._key else "none")

    def mcp_setup(self, port, regenerate=False):
        """Agent 的連線檔（P1）：{url, token}，權限 0600，放在資料夾（桌面版的 userData）裡。
        port 每次開 App 都會變，所以每次啟動都重寫；權杖沿用舊的，除非 regenerate（舊的立刻失效）。
        **絕不進雲端同步、上傳或 log**：雲端同步只傳作品清單與媒體（cloud_*），不碰這個檔。"""
        tok = None
        if not regenerate:
            try:
                with open(self.mcp_path, encoding="utf-8") as f:
                    got = json.load(f).get("token")
                if isinstance(got, str) and got.startswith(AGENT_TOKEN_PREFIX) and len(got) >= 40:
                    tok = got
            except (OSError, ValueError, AttributeError):
                tok = None
        tok = tok or AGENT_TOKEN_PREFIX + secrets.token_urlsafe(32)
        data = json.dumps({"url": "http://127.0.0.1:%d/mcp" % port, "token": tok,
                           "note": "iamdirector 桌面版本機 MCP 的連線設定。權杖等同可以替你報價、送出你核准過的卡，不要分享。"},
                          ensure_ascii=False, indent=2)
        tmp = self.mcp_path + ".tmp"
        fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            f.write(data)
        os.chmod(tmp, 0o600)
        os.replace(tmp, self.mcp_path)
        with self.lock:
            self.mcp_token = tok
        return tok

    def key(self):
        with self.lock:
            return self._key

    # ── 後製積木的開關（plan post-blocks_4502ed）──
    # 存在本機資料夾的 postblocks.json；沒設就看環境變數 POSTBLOCKS_ENGINE，再沒有就是 legacy。
    # 讀不到、壞掉、值不認得一律當沒設（寧可走舊路）。每次匯出都重讀，所以 App 裡切了下一次匯出就生效。
    def engine_setting(self):
        try:
            with open(os.path.join(self.data_dir, "postblocks.json"), encoding="utf-8") as f:
                v = json.load(f).get("engine")
            return v if v in ENGINE_CHOICES else None
        except (OSError, ValueError, AttributeError):
            return None

    def set_engine(self, value):
        path = os.path.join(self.data_dir, "postblocks.json")
        try:
            if value is None:
                if os.path.exists(path):
                    os.remove(path)
                return True
            tmp = path + ".tmp"
            with open(tmp, "w", encoding="utf-8") as f:
                json.dump({"engine": value}, f)
            os.replace(tmp, path)
            return True
        except OSError:
            return False

    def engine_now(self):
        v = self.engine_setting()
        env = os.environ.get("POSTBLOCKS_ENGINE", "").strip().lower()
        return v or (env if env in ENGINE_CHOICES else "legacy")

    def engine_info(self):
        env = os.environ.get("POSTBLOCKS_ENGINE", "").strip().lower() or None
        return {"engine": self.engine_now(), "setting": self.engine_setting(), "env": env,
                "choices": list(ENGINE_CHOICES)}

    # ── 合併成一部的引擎（concat.json 優先，沒設看 STUDIO_LOCAL_CONCAT_ENGINE，再沒有就是 legacy）──
    def concat_engine_setting(self):
        try:
            with open(os.path.join(self.data_dir, "concat.json"), encoding="utf-8") as f:
                v = json.load(f).get("engine")
            return v if v in CONCAT_ENGINES else None
        except (OSError, ValueError, AttributeError):
            return None

    def concat_engine(self):
        v = self.concat_engine_setting()
        env = os.environ.get("STUDIO_LOCAL_CONCAT_ENGINE", "").strip().lower()
        return v or (env if env in CONCAT_ENGINES else "legacy")

    def set_concat_engine(self, value):
        path = os.path.join(self.data_dir, "concat.json")
        try:
            if value is None:
                if os.path.exists(path):
                    os.remove(path)
                return True
            tmp = path + ".tmp"
            with open(tmp, "w", encoding="utf-8") as f:
                json.dump({"engine": value}, f)
            os.replace(tmp, path)
            return True
        except OSError:
            return False

    def concat_engine_info(self):
        env = os.environ.get("STUDIO_LOCAL_CONCAT_ENGINE", "").strip().lower() or None
        return {"engine": self.concat_engine(), "setting": self.concat_engine_setting(), "env": env,
                "choices": list(CONCAT_ENGINES)}

    # ── 開關設定檔（agent_loop.json 這類）：沒有檔＝沒設定；壞的 JSON 照舊當沒設定。
    #    其他讀不到（權限、ACL）不算「沒設定」：記進 unreadable、寫一行 log，info 帶出原因（0.2.37 Windows VM：
    #    Python 3.12.4 起 makedirs(mode=0o700) 會設 ACL，管理員權杖建的檔一般權杖讀不到）。ACL 不放寬。──
    def _switch_file(self, name):
        bad = self.__dict__.setdefault("_unreadable", {})
        try:
            with open(os.path.join(self.data_dir, name), encoding="utf-8") as f:
                d = json.load(f)
        except FileNotFoundError:
            d = None
        except OSError as e:
            why = "%s: %s" % (type(e).__name__, e.strerror or e)
            if bad.get(name) != why:
                sys.stderr.write("[settings] 讀不到 %s：%s\n" % (name, why))
            bad[name] = why
            return None
        except ValueError:
            d = None
        bad.pop(name, None)
        return d if isinstance(d, dict) else None

    def switch_unreadable(self, name):
        """這個設定檔上次讀的時候讀不到的原因；讀得到或沒有檔＝None。"""
        return self.__dict__.get("_unreadable", {}).get(name)

    def _with_unreadable(self, info, name):
        why = self.switch_unreadable(name)
        return dict(info, unreadable=why) if why else info

    # ── 本機 Agent 的範圍（M2）：存在 agent_scope.json；沒設看 STUDIO_LOCAL_AGENT_SCOPE，再沒有就是 basic ──
    def agent_scope_setting(self):
        v = (self._switch_file("agent_scope.json") or {}).get("scope")
        return v if v in AGENT_SCOPES else None

    # ── Filming Agent 主迴圈的開關（第三期）：agent_loop.json 優先，沒設看 STUDIO_LOCAL_AGENT_LOOP，再沒有就是 off ──
    def agentloop_setting(self):
        v = (self._switch_file("agent_loop.json") or {}).get("on")
        return v if isinstance(v, bool) else None

    def agentloop_on(self):
        v = self.agentloop_setting()
        if v is not None:
            return v
        return os.environ.get("STUDIO_LOCAL_AGENT_LOOP", "").strip().lower() in ("on", "1", "true")

    # ── 自動重試讓給主迴圈（11-20）：主迴圈送的件由主迴圈自己決定重做，GEN_RETRY／GEN_RETRY_QC 略過 ──
    # 認法：LocalExecutor 每個動作都把 {card, take, job} 記進 agent_runs/<run>.json 的 ids（agent_exec.py）。
    # 只看 mtime 最新的 AGENT_RUNS_SCAN 個 run；每個檔照 (mtime_ns, size) 快取解析結果，沒變就不重讀。
    AGENT_RUNS_SCAN = 50

    def agent_run_ids(self):
        """最近 AGENT_RUNS_SCAN 個 run 記過的 card／take／job id。目錄不在回空集合；讀檔失敗丟例外（呼叫端決定怎麼辦）。"""
        d = os.path.join(self.data_dir, "agent_runs")
        if not os.path.isdir(d):
            return frozenset()
        ents = [e for e in os.scandir(d) if e.is_file() and e.name.startswith("agr_") and e.name.endswith(".json")]
        ents.sort(key=lambda e: e.stat().st_mtime_ns, reverse=True)
        cache = self.__dict__.setdefault("_run_ids", {})
        out = set()
        for e in ents[:self.AGENT_RUNS_SCAN]:
            stt = e.stat()
            sig = (stt.st_mtime_ns, stt.st_size)
            got = cache.get(e.name)
            if not got or got[0] != sig:
                with open(e.path, encoding="utf-8") as f:
                    rec = json.load(f)
                ids = set()
                for r in ((rec.get("ids") or {}).values() if isinstance(rec, dict) else ()):
                    if isinstance(r, dict):
                        ids.update(str(r[k]) for k in ("card", "take", "job") if r.get(k))
                got = cache[e.name] = (sig, frozenset(ids))
            out |= got[1]
        for gone in set(cache) - {e.name for e in ents}:
            cache.pop(gone, None)
        return frozenset(out)

    def agent_loop_owns(self, take):
        """這支 take 是不是主迴圈送的。開關沒開＝完全不讀檔、一律 False（跟以前一字不差）；
        開著而讀不到（壞檔、權限）＝當成是，寧可少重試一次，也不跟主迴圈搶著重做、重複花錢。"""
        if not take or not self.agentloop_on():
            return False
        if not os.path.isdir(os.path.join(self.data_dir, "agent_runs")):
            return False
        try:
            ids = self.agent_run_ids()
        except Exception as e:                          # noqa: BLE001
            gen_retry.log("agent_runs_unreadable", type(e).__name__)
            return True
        return any(str(take.get(k)) in ids for k in ("id", "job_id", "approval_id") if take.get(k))

    # ── 介面描述檔的開關：ui_profiles.json 優先，沒設看 STUDIO_LOCAL_UI_PROFILES，再沒有就是 off ──
    def uiprofiles_setting(self):
        v = (self._switch_file("ui_profiles.json") or {}).get("on")
        return v if isinstance(v, bool) else None

    def uiprofiles_on(self):
        v = self.uiprofiles_setting()
        if v is not None:
            return v
        return os.environ.get("STUDIO_LOCAL_UI_PROFILES", "").strip().lower() in ("on", "1", "true")

    def uiprofiles_onboarding(self):
        """「先建立客製化 UI 才進入流程」（使用者 11-20 16:08）：ui_profiles.json 的 onboarding，沒設看
        STUDIO_LOCAL_UI_ONBOARDING，預設 off（保護原則）。舊版的 agent_apply 鍵不讀（11-20 16:07「不要走允許」）。"""
        v = (self._switch_file("ui_profiles.json") or {}).get("onboarding")
        if isinstance(v, bool):
            return v
        return os.environ.get("STUDIO_LOCAL_UI_ONBOARDING", "").strip().lower() in ("on", "1", "true")

    def uiprofiles_info(self):
        env = os.environ.get("STUDIO_LOCAL_UI_PROFILES", "").strip().lower() or None
        return self._with_unreadable({"on": self.uiprofiles_on(), "setting": self.uiprofiles_setting(), "env": env,
                                      "onboarding": self.uiprofiles_onboarding()}, "ui_profiles.json")

    _KEEP = object()

    def bump_dirctl(self, key, sid=None):
        with self.dirctl_lock:
            self.dirctl_revs[key] = self.dirctl_revs.get(key, 0) + 1
            if sid:
                self.dirctl_writes.setdefault(key, {})[sid] = self.dirctl_revs[key]
            return self.dirctl_revs[key]

    def dirctl_rev_of(self, key):
        """畫面輪詢：{key, rev}。rev 只在 Agent 經 /api/works/shot-dirctl 寫入時加一；App 重開從 0 算。"""
        key = key if isinstance(key, str) and key.startswith("sb_") and len(key) <= 40 else ""
        with self.dirctl_lock:
            return {"key": key, "rev": self.dirctl_revs.get(key, 0)}

    def set_uiprofiles(self, value=_KEEP, onboarding=_KEEP):
        """ui_profiles.json：value＝True／False／None（None＝拿掉、回到環境變數）；onboarding＝True／False。沒給的保留原值。"""
        path = os.path.join(self.data_dir, "ui_profiles.json")
        try:
            cur = {}
            if os.path.exists(path):
                with open(path, encoding="utf-8") as f:
                    cur = json.load(f)
            cur = cur if isinstance(cur, dict) else {}
            if value is None:
                cur.pop("on", None)
            elif value is not self._KEEP:
                cur["on"] = bool(value)
            cur.pop("agent_apply", None)                                 # 11-20 16:07 拿掉的「允許」閘門：舊鍵順手清掉
            if onboarding is not self._KEEP:
                cur["onboarding"] = bool(onboarding)
            if "on" not in cur and "onboarding" not in cur:              # 什麼都沒設：刪掉檔案，回到環境變數
                if os.path.exists(path):
                    os.remove(path)
                return True
            tmp = path + ".tmp"
            with open(tmp, "w", encoding="utf-8") as f:
                json.dump(cur, f)
            os.replace(tmp, path)
            return True
        except (OSError, ValueError):
            return False

    # ── 首幀接力的開關：frame_relay.json 優先，沒設看 STUDIO_LOCAL_FRAME_RELAY，再沒有就是 off（同 agent_loop.json）──
    def frame_relay_setting(self):
        v = (self._switch_file("frame_relay.json") or {}).get("on")
        return v if isinstance(v, bool) else None

    def frame_relay_on(self):
        v = self.frame_relay_setting()
        return v if v is not None else frame_relay_on()

    # ── 主迴圈自動驗片的開關：agent_qc.json 優先，沒設看 STUDIO_LOCAL_AGENT_QC，再沒有就是 off ──
    def agent_qc_setting(self):
        v = (self._switch_file("agent_qc.json") or {}).get("on")
        return v if isinstance(v, bool) else None

    def agent_qc_on(self):
        v = self.agent_qc_setting()
        if v is not None:
            return v
        return os.environ.get("STUDIO_LOCAL_AGENT_QC", "").strip().lower() in ("on", "1", "true")

    def agent_qc_info(self):
        env = os.environ.get("STUDIO_LOCAL_AGENT_QC", "").strip().lower() or None
        return self._with_unreadable({"on": self.agent_qc_on(), "setting": self.agent_qc_setting(), "env": env}, "agent_qc.json")

    def set_agent_qc(self, value):
        path = os.path.join(self.data_dir, "agent_qc.json")
        try:
            if value is None:
                if os.path.exists(path):
                    os.remove(path)
                return True
            tmp = path + ".tmp"
            with open(tmp, "w", encoding="utf-8") as f:
                json.dump({"on": bool(value)}, f)
            os.replace(tmp, path)
            return True
        except OSError:
            return False

    def set_film_settings(self, updates):
        """長片／交片接縫開關的設定檔（film_settings.json）：不合法丟 SettingsError（什麼都不寫）；寫不進去回 False。"""
        try:
            film_settings.write(self.data_dir, updates)
            return True
        except OSError:
            return False

    def frame_relay_info(self):
        env = os.environ.get(FRAME_RELAY_ENV, "").strip().lower() or None
        return self._with_unreadable({"on": self.frame_relay_on(), "setting": self.frame_relay_setting(), "env": env},
                                     "frame_relay.json")

    def set_frame_relay(self, value):
        path = os.path.join(self.data_dir, "frame_relay.json")
        try:
            if value is None:
                if os.path.exists(path):
                    os.remove(path)
                return True
            tmp = path + ".tmp"
            with open(tmp, "w", encoding="utf-8") as f:
                json.dump({"on": bool(value)}, f)
            os.replace(tmp, path)
            return True
        except OSError:
            return False

    def agentloop_info(self):
        env = os.environ.get("STUDIO_LOCAL_AGENT_LOOP", "").strip().lower() or None
        return self._with_unreadable({"on": self.agentloop_on(), "setting": self.agentloop_setting(), "env": env},
                                     "agent_loop.json")

    def set_agentloop(self, value):
        path = os.path.join(self.data_dir, "agent_loop.json")
        try:
            if value is None:
                if os.path.exists(path):
                    os.remove(path)
                return True
            tmp = path + ".tmp"
            with open(tmp, "w", encoding="utf-8") as f:
                json.dump({"on": bool(value)}, f)
            os.replace(tmp, path)
            return True
        except OSError:
            return False

    # ── Agent 直送（使用者 11-20「不要用核准流程，讓MCP可以直接執行」；MCP 工具與主迴圈都算）：mcp_direct.json 優先，沒設看
    #    STUDIO_LOCAL_MCP_DIRECT，再沒有就是 off。只有人切得動（POST /api/local/mcp-direct 不在 AGENT_ALLOWED）──
    def mcp_direct_setting(self):
        v = (self._switch_file("mcp_direct.json") or {}).get("on")
        return v if isinstance(v, bool) else None

    def mcp_direct_on(self):
        # 開關本身維持預設關（打包冒煙 smoke_packaged.check_switches 守著）。使用者 11-28 之後「直送」由
        # STUDIO_APPROVAL_CARDS 沒開來決定（_decide_card）；這個開關只在舊的核准卡模式才有意義
        v = self.mcp_direct_setting()
        if v is not None:
            return v
        return os.environ.get("STUDIO_LOCAL_MCP_DIRECT", "").strip().lower() in ("on", "1", "true")

    def mcp_direct_info(self):
        env = os.environ.get("STUDIO_LOCAL_MCP_DIRECT", "").strip().lower() or None
        return self._with_unreadable({"on": self.mcp_direct_on(), "setting": self.mcp_direct_setting(), "env": env,
                                      "approval_cards": approvals.cards_on()}, "mcp_direct.json")

    def set_mcp_direct(self, value):
        path = os.path.join(self.data_dir, "mcp_direct.json")
        try:
            if value is None:
                if os.path.exists(path):
                    os.remove(path)
                return True
            tmp = path + ".tmp"
            with open(tmp, "w", encoding="utf-8") as f:
                json.dump({"on": bool(value)}, f)
            os.replace(tmp, path)
            return True
        except OSError:
            return False

    def set_agent_scope(self, value):
        path = os.path.join(self.data_dir, "agent_scope.json")
        try:
            if value is None:
                if os.path.exists(path):
                    os.remove(path)
                return True
            tmp = path + ".tmp"
            with open(tmp, "w", encoding="utf-8") as f:
                json.dump({"scope": value}, f)
            os.replace(tmp, path)
            return True
        except OSError:
            return False

    def agent_scope_now(self):
        v = self.agent_scope_setting()
        env = os.environ.get("STUDIO_LOCAL_AGENT_SCOPE", "").strip().lower()
        return v or (env if env in AGENT_SCOPES else "basic")

    def agent_scope_info(self):
        env = os.environ.get("STUDIO_LOCAL_AGENT_SCOPE", "").strip().lower() or None
        return self._with_unreadable({"scope": self.agent_scope_now(), "setting": self.agent_scope_setting(), "env": env,
                                      "choices": list(AGENT_SCOPES),
                                      "full_adds": sorted("%s %s" % x for x in AGENT_FULL if x != AGENT_TX_ROUTE or agent_tx.on())},
                                     "agent_scope.json")

    def my_sfx(self):
        """我的音效：<資料夾>/sfx/（index.json＋內容定址的音檔）。不在雲端同步的範圍（同步只帶作品用到的媒體）。"""
        if self._my_sfx is None:
            self._my_sfx = my_sfx.DirStore(os.path.join(self.data_dir, "sfx"))
        return self._my_sfx

    def set_key(self, key):
        with self.lock:
            self._key = key or None
            self.key_verified_at = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()) if key else None
            self.models = None

    def key_for(self, source):
        """某個來源的金鑰（plan api_fe38d0 P2）。appletoken 就是原本那一把。"""
        if source == provider_registry.DEFAULT:
            return self.key()
        with self.lock:
            return self._src_keys.get(source)

    def set_source_key(self, source, key, verified=True):
        if source == provider_registry.DEFAULT or not provider_registry.SOURCE_RE.match(source or ""):
            raise ValueError("來源名稱不對")
        with self.lock:
            if key:
                self._src_keys[source] = key
                self._src_verified[source] = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()) if verified else None
            else:
                self._src_keys.pop(source, None)
                self._src_verified.pop(source, None)

    # ── H.264：builtin（mac VideoToolbox／Windows MediaFoundation／系統 ffmpeg）、
    #    openh264（Linux 附的 ffmpeg，要 Cisco 那一份）──
    def needs_openh264(self):
        return bool(self.ffmpeg_dir) and os.path.isfile(os.path.join(self.ffmpeg_dir, OPENH264_SO))

    def set_openh264(self, d):
        ok = isinstance(d, str) and os.path.isabs(d) and os.path.isfile(os.path.join(d, OPENH264_SO))
        try:
            ok = ok and sha256_file(os.path.join(d, OPENH264_SO)) == OPENH264_SHA256
        except OSError:
            ok = False
        with self.lock:
            self.openh264_dir = d if ok else None

    def h264_state(self):
        """builtin／ready／download（還沒有，要問使用者）。"""
        if not self.needs_openh264():
            return "builtin"
        return "ready" if self.openh264_dir else "download"

    def openh264_env(self):
        """匯出前叫：再比對一次雜湊，對得上才回 ffmpeg 要用的環境變數；對不上就停用並回 None。"""
        d = self.openh264_dir
        if not d:
            return None
        try:
            good = sha256_file(os.path.join(d, OPENH264_SO)) == OPENH264_SHA256
        except OSError:
            good = False
        if not good:
            self.set_openh264(None)
            return None
        env = dict(os.environ)
        env["LD_LIBRARY_PATH"] = d + (os.pathsep + env["LD_LIBRARY_PATH"] if env.get("LD_LIBRARY_PATH") else "")
        return env

    def cred(self):
        k = self.key()
        return Cred("own_key", k) if k else None

    def call(self, path, payload=None, method=None, timeout=TIMEOUT, raw=False, meta=None, stream=False, key=None):
        """打上游。payload 的裸模型名稱照正式站的規則換成 /v2 的 ref。"""
        if provider_registry.on():               # P4：存好的供應商模組（用它自己的金鑰；對不上就不送，不改用這一把）
            prov = self.providers().for_call(path, payload, self._at_refs)
            if prov.id != provider_registry.DEFAULT:
                return prov.call(path, payload=payload, method=method, timeout=timeout, raw=raw, meta=meta,
                                 stream=stream)
        key = key or self.key()
        if not key:
            raise ConsoleError(409, NO_KEY)
        if isinstance(payload, dict) and isinstance(payload.get("model"), str) \
                and upstream.needs_ref(payload["model"]):
            try:
                listing, _ = self.models_cached()
                ref = upstream.ref_from_catalog(payload["model"], listing)
                if ref != payload["model"]:
                    payload = dict(payload, model=ref)
            except ConsoleError:
                pass
        if provider_registry.on():
            return self.providers().for_payload(payload).call(
                path, key, payload=payload, method=method, timeout=timeout, raw=raw, meta=meta, stream=stream,
                user_agent="iamdirector-local/1.0")
        return upstream.request(self.base, path, key, payload=payload, method=method, timeout=timeout,
                                raw=raw, meta=meta, stream=stream, user_agent="iamdirector-local/1.0")

    def providers(self):
        """供應商登錄表（只有 STUDIO_PROVIDER_MODULES 開著才會叫到）。base 每次跟著 self.base 走。"""
        if self._providers is None:
            self._providers = provider_registry.Registry(self.base)
            self.provider_flow().register_saved(self._providers)      # 存好的模組（P3）；沒有就什麼都不做
        self._providers.set_base(self.base)
        return self._providers

    def provider_flow(self):
        """對話建立供應商模組（plan api_fe38d0 P3，只有開關開著才會叫到）：草稿、試打、存檔都在 providers/。"""
        if self._provider_flow is None:
            import provider_flow
            self._provider_flow = provider_flow.Flow(self.data_dir, self.key_for, self.all_keys,
                                                     own_port=lambda: self.port)
        return self._provider_flow

    def all_keys(self):
        """所有來源的金鑰（只給模組存檔前的金鑰掃描與輸出遮罩用）。"""
        with self.lock:
            return [k for k in [self._key] + list(self._src_keys.values()) if k]

    def models_cached(self):
        if provider_registry.on():               # P4：AppleToken 目錄＋存好而且金鑰對得上的模組
            if not self.key():                   # 只用模組的人：不打 AppleToken 的目錄
                return self._merge_decl({"data": []}), False
            got, stale = self._models_at()
            return self._merge_decl(got), stale
        return self._models_at()

    def _models_at(self):
        now = time.monotonic()
        hit = self.models
        if hit and now - hit[0] < MODELS_TTL:
            return hit[1], False
        try:
            if provider_registry.on():
                got = self.providers().for_payload(None).call("/models", self.key() or "", timeout=TIMEOUT,
                                                              user_agent="iamdirector-local/1.0")
            else:
                got = upstream.request(self.base, "/models", self.key() or "", timeout=TIMEOUT,
                                       user_agent="iamdirector-local/1.0")
        except ConsoleError:
            if hit:
                return hit[1], True
            raise
        self.models = (now, got)
        return got, False

    def models_peek(self):
        """目錄快取還新鮮就回清單，否則 None。**不打上游**（秒數檢查用：快取過期或還沒抓到就退回 DURATION_RULES）。"""
        hit = self.models
        got = hit[1] if hit and time.monotonic() - hit[0] < MODELS_TTL else None
        if provider_registry.on() and (got is not None or not self.key()):
            return self._merge_decl(got if got is not None else {"data": []})
        return got

    def _at_refs(self):
        """AppleToken 目錄裡的 ref（模組撞名時留給 AppleToken）。沒有 AppleToken 金鑰＝沒有撞名可言（空集合）；
        有金鑰但快取沒有就抓一次，抓不到回 None（呼叫端不送，不假設沒撞名）。"""
        if not self.key():
            return set()
        hit = self.models
        listing = hit[1] if hit else None
        if listing is None:
            try:
                listing, _ = self._models_at()
            except ConsoleError:
                return None
        data = listing.get("data") if isinstance(listing, dict) else None
        return {r.get("ref") for r in data if isinstance(r, dict)} if isinstance(data, list) else None

    def _merge_decl(self, listing):
        data = listing.get("data") if isinstance(listing, dict) else None
        rows = list(data) if isinstance(data, list) else []
        refs = {r.get("ref") for r in rows if isinstance(r, dict)}
        for p in self.providers().decls():
            if p.ready():
                rows += [r for r in p.catalog_rows() if r["ref"] not in refs]
        return dict(listing if isinstance(listing, dict) else {}, data=rows)

    def decl_ready(self):
        """開關開著、而且至少一家存好的模組金鑰對得上（只用模組、沒有 AppleToken 金鑰的人也能選模型、查狀態）。"""
        return provider_registry.on() and any(p.ready() for p in self.providers().decls())

    def routed_elsewhere(self, path, payload=None):
        """這次呼叫會交給存好的模組（不是 AppleToken）。開關關著一律 False。"""
        if not provider_registry.on():
            return False
        try:
            return self.providers().for_call(path, payload, self._at_refs).id != provider_registry.DEFAULT
        except ConsoleError:
            return True

    def model_constraints(self, model):
        listing = self.models_peek()
        if listing is None or not model:
            return None
        try:
            meta = studio_tools.group_models(studio_tools.catalog_from_public(listing)).get("model_meta") or {}
        except Exception:                        # 快取的形狀不對就當沒有目錄（退回表格），不讓檢查本身炸掉
            return None
        return (meta.get(model) or {}).get("constraints")

    def page(self):
        if self._page is None:
            with open(self.ui_path, encoding="utf-8") as f:
                self._page = page_strip.strip_html(f.read())
        return self._page


MCP_VERSIONS = ("2025-06-18", "2025-03-26", "2024-11-05")
# 使用者 11-28：沒有核准卡，Agent 直接執行；STUDIO_APPROVAL_CARDS=on 才用下面舊的那段（mcp_instructions() 挑）
MCP_INSTRUCTIONS_DIRECT = (
    "這是「我是導演」桌面版（本機模式）的 MCP。花錢的規則：先 quote（免費），回應的 approval.status 是 approved 就"
    "直接用 submit_approved 送出，不用等任何人按——只有你設的單支／每日上限會擋，超過會直接回錯誤（照錯誤訊息告訴使用者）。"
    "卡片只能用一次，失敗不要自動重試，要重做就重新 quote。"
    "status 查進度（排隊再久都不是失敗），result 拿成品在這台電腦上的路徑。付款方一律是使用者自己的 AppleToken 額度。"
    "第一次連上：先 ui_onboarding_status，needed=true 就照 ui_actions_list 的訪談題目問使用者、ui_compose 組出介面、ui_apply 套用。"
    "要一路拍到交片：create_work 建作品（帶分鏡），再 work_run 一步一步往下跑，每一步的回應都會寫下一步（next）。")


def mcp_instructions():
    return MCP_INSTRUCTIONS if approvals.cards_on() else MCP_INSTRUCTIONS_DIRECT


MCP_INSTRUCTIONS = (
    "這是「我是導演」桌面版（本機模式）的 MCP。花錢的規則：先 quote（免費，同時建一張核准卡），"
    "把 approval.approve_url（iamdirector://approve/<id>）交給使用者，等他本人在 App 裡按核准——你自己核准不了。"
    "核准之後用 submit_approved 送出；卡片只能用一次，失敗不要自動重試，要重做就重新 quote。"
    "status 查進度（排隊再久都不是失敗），result 拿成品在這台電腦上的路徑。付款方一律是使用者自己的 AppleToken 額度。"
    "第一次連上：先 ui_onboarding_status，needed=true 就照 ui_actions_list 的訪談題目問使用者、ui_compose 組出介面、ui_apply 套用。"
    "要一路拍到交片：create_work 建作品（帶分鏡），再 work_run 一步一步往下跑，每一步的回應都會寫下一步（next）。")


def _rpc_err(mid, code, message):
    return {"jsonrpc": "2.0", "id": mid, "error": {"code": code, "message": message}}


# ── 跟桌面版之間的 stdin／stdout ────────────────────────────────────────

class Controller:
    """讀 stdin 的 JSON 行。init 帶權杖（與已存的金鑰）；store_result／clear_result 回覆我們的請求。"""

    def __init__(self, state, stdin, stdout, on_eof):
        self.state = state
        self.stdin = stdin
        self.stdout = stdout
        self.on_eof = on_eof
        self.ready = threading.Event()
        self._seq = 0
        self._wait = {}
        self._wlock = threading.Lock()

    def send(self, obj):
        with self._wlock:
            self.stdout.write(json.dumps(obj) + "\n")
            self.stdout.flush()

    def request(self, obj, timeout=10):
        ev = threading.Event()
        with self._wlock:
            self._seq += 1
            n = self._seq
            self._wait[n] = [ev, None]
        self.send(dict(obj, id=n))
        ev.wait(timeout)
        got = self._wait.pop(n, [None, None])[1]
        return got or {"ok": False, "reason": "desktop_timeout"}

    def run(self):
        for line in self.stdin:
            try:
                msg = json.loads(line)
            except ValueError:
                continue
            op = msg.get("op") if isinstance(msg, dict) else None
            if op == "init":
                tok = msg.get("token")
                if isinstance(tok, str) and len(tok) >= 32:
                    self.state.token = tok
                    k = msg.get("key")
                    self.state.set_key(k if isinstance(k, str) and k else None)
                    keys = msg.get("keys")
                    if local_youtube.on() and isinstance(keys, dict) and isinstance(keys.get(local_youtube.SOURCE), str):
                        self.state.youtube_secret = keys[local_youtube.SOURCE]       # YouTube 的用戶端與授權（開關開著才收）
                    if isinstance(keys, dict):                               # 其他來源（各自的開關開著才收）
                        for src, v in keys.items():
                            if not (isinstance(src, str) and isinstance(v, str) and v
                                    and not (src == local_youtube.SOURCE and local_youtube.on())
                                    and src != provider_registry.DEFAULT and provider_registry.SOURCE_RE.match(src)):
                                continue
                            sfx_src = src.startswith(SFX_KEY_PREFIX) and src[len(SFX_KEY_PREFIX):] in sfx_providers.PROVIDERS
                            if (sfx_src and sfx_library.on()) or (not sfx_src and provider_registry.on()):
                                self.state.set_source_key(src, v, verified=False)
                    self.state.set_openh264(msg.get("openh264_dir"))
                    self.ready.set()
            elif op == "set_openh264":           # 使用者剛同意並下載好、或在選單裡停用（dir＝null）
                self.state.set_openh264(msg.get("dir"))
                # 回覆收下了沒有（雜湊比對過）：桌面版等到這一句才讓網頁重送匯出，
                # 不然重送可能比這一行先到，又拿到 409（11-16 Linux VM 驗收實測）
                if msg.get("id") is not None:
                    self.send({"op": "openh264_result", "id": msg.get("id"),
                               "ok": (self.state.openh264_dir is not None) == bool(msg.get("dir"))})
            elif op in ("store_result", "clear_result"):
                w = self._wait.get(msg.get("id"))
                if w:
                    w[1] = msg
                    w[0].set()
        self.on_eof()


# ── HTTP ───────────────────────────────────────────────────────────────

class Handler(BaseHTTPRequestHandler):
    server_version = "iamdirector-local"
    sys_version = ""
    protocol_version = "HTTP/1.1"
    state = None          # serve() 設定
    port = None

    def log_message(self, fmt, *args):     # 不寫存取紀錄（網址裡有作品 id 之類的東西，沒必要留）
        pass

    # 閘門：每一個請求都先過這裡
    def _gate(self):
        st = self.state
        host = (self.headers.get("Host") or "").lower()
        if host not in ("127.0.0.1:%d" % self.port, "localhost:%d" % self.port):
            return self._plain(403, "bad host")
        origin = self.headers.get("Origin")
        if origin is not None and origin not in ("http://127.0.0.1:%d" % self.port,
                                                 "http://localhost:%d" % self.port):
            return self._plain(403, "bad origin")
        got = self.headers.get("X-Local-Token") or ""
        self.who = None
        if st.token and got and hmac.compare_digest(got.encode(), st.token.encode()):
            self.who = "human"
            return True
        auth = self.headers.get("Authorization") or ""
        bearer = auth[7:].strip() if auth.startswith("Bearer ") else ""
        path = parse.urlsplit(self.path).path
        if bearer and hmac.compare_digest(bearer.encode(), st.agent_loop.encode()):
            self.who = "agent"                                   # /mcp 工具的回環
        elif bearer and path == "/mcp" and st.mcp_token and hmac.compare_digest(bearer.encode(), st.mcp_token.encode()):
            self.who = "agent"
        elif not bearer and self.command == "GET" and path == local_youtube.CALLBACK_PATH and local_youtube.on() \
                and st.youtube().peek((parse.parse_qs(parse.urlsplit(self.path).query).get("state") or [""])[0]):
            # Google 從系統瀏覽器導回來：帶不了權杖，只放行這一條、而且 state 要對得上一筆待完成的授權
            self.who = "browser"
            return True
        else:
            return self._plain(401, "missing local token")
        full = AGENT_FULL if agent_tx.on() else AGENT_FULL - {AGENT_TX_ROUTE}
        allowed = AGENT_ALLOWED | full if st.agent_scope_now() == "full" else AGENT_ALLOWED
        if not scene_spec.on():
            allowed = allowed - {("POST", "/api/scene-spec")}
        want = (self.command if self.command != "HEAD" else "GET", path)
        if want not in allowed:
            if want in full:                               # 基本範圍擋下、開了全部功能就能用的（0.2.14 VM）
                return self._json(403, {"error": "這一項要到設定開「Agent 可用全部功能」才能用（目前是基本範圍）",
                                        "agent_scope": "basic"})
            return self._json(403, {"error": "本機的 Agent 只能報價、查詢、建作品和送出已核准的卡；"
                                             "核准、設上限、換金鑰要你本人在 App 裡操作"})
        return True

    def _human(self):
        return getattr(self, "who", None) == "human"

    def _drain(self):
        """回應之前把還沒讀的 request body 讀掉（2026-11-19 桌面試跑）：提早回應（401／403／409…）沒讀 body 的話，
        剩下的 bytes 會黏到同一條 keep-alive 連線的下一個請求前面 → 400 Bad request syntax。Node 的 fetch
        預設重用連線，撞一次 401 之後全壞。_send／_plain 統一呼叫；讀過的（_body、媒體上傳）就不再碰。
        太大或讀不完就關線：留著只會讓下一個請求錯位。"""
        if getattr(self, "_req_seen", None) is self.raw_requestline:
            return
        self._req_seen = self.raw_requestline
        try:
            n = int(self.headers.get("Content-Length") or 0)
        except (TypeError, ValueError):
            self.close_connection = True
            return
        if n <= 0:
            return
        if n > DRAIN_MAX:
            self.close_connection = True
            return
        conn = getattr(self, "connection", None)
        try:
            if conn is not None:
                conn.settimeout(10)               # 宣告了 Content-Length 卻不送：不要一直卡著一條執行緒
            left = n
            while left > 0:
                chunk = self.rfile.read(min(left, 64 * 1024))
                if not chunk:
                    break
                left -= len(chunk)
            if left > 0:
                self.close_connection = True
        except OSError:
            self.close_connection = True
        finally:
            if conn is not None:
                try:
                    conn.settimeout(None)
                except OSError:
                    pass

    def _mark_read(self):
        self._req_seen = self.raw_requestline

    def _plain(self, code, text):
        self._drain()
        body = text.encode()
        self.send_response(code)
        self.send_header("Content-Type", "text/plain; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        if self.command != "HEAD":
            self.wfile.write(body)
        return None

    def _send(self, code, body, ctype, extra=None):
        self._drain()
        if isinstance(body, str):
            body = body.encode("utf-8")
        self.send_response(code)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("Referrer-Policy", "same-origin")
        for k, v in (extra or {}).items():
            self.send_header(k, v)
        self.end_headers()
        if self.command != "HEAD":
            self.wfile.write(body)

    def _json(self, code, obj):
        # 本機的 403 都標 local（0.2.14 VM）：cli 看到就不接網頁版那句「不在創作者名單裡…studio_access_requests」
        # 503 也標（0.2.37）：本機的 503 訊息本身就說了原因，不接網頁版「會員資料庫沒設定…」那句
        if code in (403, 503) and isinstance(obj, dict):
            obj = dict(obj, local=True)
        self._send(code, json.dumps(obj, ensure_ascii=False), "application/json; charset=utf-8")

    def _err(self, e, with_hints=True, **extra):
        if e.code == 409 and isinstance(e.body, dict) and e.body.get("need_key"):
            return self._json(409, dict(e.body))
        code = e.code if 400 <= e.code < 600 else 502
        return self._json(code, dict(retry_field(e), error=with_hint(e) if with_hints else e.body, **extra))

    def _body(self, path):
        self._mark_read()                        # 下面不是讀完就是關線，_drain 不要再碰
        n = int(self.headers.get("Content-Length") or 0)
        if n > BODY_LIMITS.get(path, BODY_MAX):
            self._json(413, {"error": "內容太大"})
            self.close_connection = True
            return None
        raw = self.rfile.read(n) if n else b""
        try:
            got = json.loads(raw or b"{}")
        except ValueError:
            self._json(400, {"error": "body 不是 JSON"})
            return None
        if not isinstance(got, dict):
            self._json(400, {"error": "body 要是物件"})
            return None
        return got

    def _relay(self, resp, ctype, extra=None):
        try:
            self.send_response(200)
            self.send_header("Content-Type", ctype)
            cl = resp.headers.get("Content-Length")
            chunked = False
            if cl and cl.isdigit():
                self.send_header("Content-Length", cl)
            else:
                self.send_header("Transfer-Encoding", "chunked")
                chunked = True
            self.send_header("Cache-Control", "no-store")
            self.send_header("X-Content-Type-Options", "nosniff")
            self.send_header("Referrer-Policy", "same-origin")
            for k, v in (extra or {}).items():
                self.send_header(k, v)
            self.end_headers()
            if self.command == "HEAD":
                return
            while True:
                chunk = resp.read(65536)
                if not chunk:
                    break
                if chunked:
                    self.wfile.write(b"%x\r\n%s\r\n" % (len(chunk), chunk))
                else:
                    self.wfile.write(chunk)
            if chunked:
                self.wfile.write(b"0\r\n\r\n")
        except OSError:
            self.close_connection = True
        finally:
            resp.close()

    # ── 頁面 ──
    def _workbench(self):
        st = self.state
        page = st.page()
        if MANIFEST_SLOT not in page:
            return self._plain(503, "ui2.html 裡找不到 STUDIO-MANIFEST 插槽")
        manifest = {
            "email": "", "name": "本機", "login_source": "local", "local": True,
            "has_password": False, "subscription_open": False, "points_enabled": False,
            "api_base": st.base, "api_is_public": st.base == DEFAULT_BASE,
            "api": [p for p in LOCAL_API if (p not in sfx_library.API and p not in MY_SFX_API or sfx_library.on()) and (p != "/api/agent-tx" or agent_tx.on())
                    and (p != "/api/scene-spec" or scene_spec.on()) and (p not in TEXT_PROP_POST or text_prop.on())], "missing": dict(MISSING),
            # 確認單列導演控制時要知道運鏡／六欄會不會真的加進提示詞（cast_refs 在 legacy 會丟掉 controls）
            "cast_refs": cast_refs.mode(),
        }
        # 掛上動作來源時，這一鏡的模型不收參考影片就自動換成收的（F5）：本機預設開，STUDIO_LOCAL_MOTION_PICK=off 關掉；
        # 網頁版的 manifest 不帶這個鍵＝ui2 走舊路
        if os.environ.get("STUDIO_LOCAL_MOTION_PICK", "on").strip().lower() != "off":
            manifest["motion_model_pick"] = True
        acts = ui_desc_actions()                     # M4：介面描述檔的動作表（拿不到＝那一段不動）
        if acts:
            manifest["ui_actions"] = acts
            manifest["ui_components"] = ui_desc_components()   # 介面描述檔 v2 的元件表（layout 用；只在桌面本機）
        if approvals.cards_on():                     # 舊的核准卡模式（STUDIO_APPROVAL_CARDS=on）才畫核准卡鈕；預設沒有（使用者 11-28）
            manifest["approval_cards"] = True
        if chat_thread.on():                         # 對話即介面（STUDIO_UI_V2_CHAT，預設關）：沒帶這個鍵＝畫面不出現對話區
            manifest["ui_v2_chat"] = True
        # 新手步數 S6／S5（跟網頁版 studio_admin 同一個名字、同樣預設關、=on 才帶）。桌面開箱就開是殼決定的
        # （公開 repo src/local-server.js 的 DEFAULT_ON），使用者在設定頁「新手快速上手」可以關。
        # S6 存的是 /api/payer/key → 殼的本機 keystore，不上雲；S5 只報價、跳確認單，不送件、不扣點。
        # S4（FRONT_DOOR=inline_idea → landing_idea）桌面不帶：那是招商頁註冊表單的一格，桌面沒有招商頁
        if os.environ.get("KEY_AUTOSAVE", "off").strip().lower() == "on":
            manifest["key_autosave"] = True
        if os.environ.get("SPINE_AUTO_QUOTE", "off").strip().lower() == "on":
            manifest["spine_auto_quote"] = True
        # 影片分析 P1／P2／P3：跟網頁版同名的開關（預設關），桌面也讀
        for env, key in (("STUDIO_MOTION_REF", "motion_ref"), ("STUDIO_AUDIO_PROMPT_FIELDS", "audio_prompt_fields"),
                         ("STUDIO_ETA_HINT", "eta_hint")):
            if os.environ.get(env, "off").strip().lower() == "on":
                manifest[key] = True
        if cast_refs.labels_on():                 # 參考圖自動標定：跟網頁版同名開關，預設關
            manifest["ref_labels"] = True
        if text_prop.on():                        # 打字就生道具：跟網頁版同名開關（兩個都要開），預設關＝沒有這個鍵
            manifest["text_prop_ai"] = True
        manifest.update(scene_spec.editor_flags())     # 預演編輯器跟 build 共用的開關（E8 自動取景分群…）：關著是空的
        if cast_refs.profile_on():                # 角色資料、聲音樣本、使用權：跟網頁版同名開關，預設關
            manifest["cast_profile"] = True
        if sfx_library.on():                      # 音效庫：桌面版只有「我的音效」＋「串接」（沒有平台音效庫），開關跟網頁版同名
            manifest["sfx"] = self._my_sfx_catalog()
        if video_edit.routes_on(web=False):       # 改片（STUDIO_VIDEO_EDIT）或壞段替換（STUDIO_SEGMENT_FIX），預設關：api 與畫面一字不差
            manifest["api"] += list(video_edit.ROUTES)
        if video_edit.local_on():
            manifest["video_edit"] = True
        if video_edit.segfix_on():
            manifest["segment_fix"] = True
        if manifest.get("motion_ref"):
            manifest["motion_templates"] = _mt().listing()
        if storyboard.script_first_on():         # LibTV P9：同網頁版，關著不放這一欄
            manifest["script_first"] = True
        if _pc().mode() == "on":                 # LibTV P1：同網頁版，只有 on 才出現「畫面跟著參考圖走」
            manifest["prompt_clean"] = True
        if line_timing.mode() == "on":           # LibTV P3：同網頁版，開著才有分段秒數與台詞提醒；關著頁面一字不差
            manifest["missing"].pop("/api/line-timing", None)
            manifest["api"].append("/api/line-timing")
            manifest["line_timing"] = True
        if auto_edit.mode() == "on":             # 一鍵粗剪：同網頁版，開著才有工具列那顆鈕；關著頁面一字不差
            manifest["missing"].pop("/api/auto-edit", None)
            manifest["api"].append("/api/auto-edit")
            manifest["auto_edit"] = True
        if auto_edit.ops_on():                   # 剪輯指令：同網頁版，開著才有「剪輯指令」與 timeline_apply；關著頁面一字不差
            manifest["timeline_ops"] = True
        if auto_edit.anim_on():                  # 剪輯動畫：同網頁版；關著頁面一字不差
            manifest["timeline_anim"] = True
        if scene_angles.mode() == "on":          # LibTV P8：同網頁版，開著才有場景角度格與全景；關著頁面一字不差
            manifest["missing"].pop("/api/scene-angles", None)
            manifest["api"].append("/api/scene-angles")
            manifest["scene_angles"] = True
        if post_fx.enabled():                    # LibTV P7：同網頁版，開著才出現空鏡頭建議與「效果」區
            manifest["post_fx"] = True
        if local_youtube.on():                   # YouTube 上架（使用者自己的 Google 用戶端）；關著頁面一字不差
            for p in local_youtube.ROUTES:
                manifest["missing"].pop(p, None)
            manifest["api"] += list(local_youtube.ROUTES)
            manifest["youtube_local"] = True
        if local_pitch.on():                     # 投稿包（本機檔案打包）；關著頁面一字不差
            for p in local_pitch.ROUTES:
                manifest["missing"].pop(p, None)
            manifest["api"] += list(local_pitch.ROUTES)
            manifest["pitch_local"] = True
        # 網頁版的網址（雲端建的核准卡要到網頁核准）：桌面版設了 STUDIO_PUBLIC_ORIGIN 才帶，ui2 不寫死網域
        web = os.environ.get("STUDIO_PUBLIC_ORIGIN", "").strip().rstrip("/")
        if re.match(r"^https?://[A-Za-z0-9.:-]+$", web):
            manifest["web_origin"] = web
        blob = json.dumps(manifest, ensure_ascii=False).replace("</", "<\\/")
        html = page.replace(MANIFEST_SLOT, "<script>window.__STUDIO__=%s;</script>" % blob, 1)
        return self._send(200, html, "text/html; charset=utf-8")

    def do_HEAD(self):
        return self.do_GET()

    def do_GET(self):
        if not self._gate():
            return
        u = parse.urlsplit(self.path)
        path, q = u.path, parse.parse_qs(u.query)
        one = lambda k: (q.get(k) or [""])[0]   # noqa: E731
        st = self.state
        if self.who == "browser":                 # 閘門只為 YouTube 授權導回來放行（見 _gate）
            return self._youtube_callback(q)
        if path in ("/", "/projects") or path.startswith("/w/") or \
                (path.startswith("/approve/") and approvals.card_or_batch(path[len("/approve/"):])):
            return self._workbench()
        if ("GET", path) in takes.ROUTES:
            return self._takes("GET", path, {}, q)
        if path == "/api/approvals" and one("batch_id"):
            return self._approvals_batch_get(one("batch_id"))
        if path == "/api/approvals":
            return self._approvals_get(one("id"), one("quote_id"), one("status"))
        if path == "/api/approvals/limits":
            return self._approvals_limits(None)
        if path == "/api/local/mcp":
            # 設定頁顯示用：網址、連線檔在哪、權杖末四碼（明文不經過網頁）
            tok = st.mcp_token or ""
            return self._json(200, {"url": "http://127.0.0.1:%d/mcp" % self.port, "file": st.mcp_path,
                                    "token_tail": tok[-4:] if tok else None})
        if path == "/api/local/result":
            return self._local_result(one("id"))
        if path in ("/api/post-process-status", "/api/post-process-content"):
            pid = one("id") or ""
            if not re.match(r"^pp_[A-Za-z0-9]{1,64}$", pid):
                return self._json(400, {"error": "id 不合法"})
            try:
                if path == "/api/post-process-status":
                    return self._json(200, st.call("/post-process/" + pid))
                return self._relay(st.call("/post-process/%s/content" % pid, stream=True, timeout=180), "video/mp4")
            except ConsoleError as e:
                return self._err(e, with_hints=False)
        if path == "/api/agent/activity":
            since, lim = one("since"), one("limit")
            since = since.replace(" ", "+") if since else since    # 沒編碼的 + 被解成空白（時區 +00:00）
            if since and not re.match(r"^[0-9T:.+\- ]{10,40}$", since):
                return self._json(400, {"error": "since 要是 ISO 時間"})
            try:
                lim = max(1, min(200, int(lim or 50)))
            except ValueError:
                return self._json(400, {"error": "limit 要是整數"})
            if "open" in q:                                        # ui2 才會帶（MCP 讀動態不帶，不影響記錄）
                op = one("open")
                if op != "-" and not PROJECT_ID.match(op):
                    return self._json(400, {"error": "open 要是作品 id 或 -"})
                st.workbench_open = ("" if op == "-" else op.lower(), time.monotonic())
            with st.lock:
                items = [dict(x) for x in st.activity if not since or x["at"] > since]
            return self._json(200, {"items": items[-lim:]})
        if path == "/api/local/engine":
            return self._json(200, st.engine_info())
        if path == "/api/local/concat-engine":
            return self._json(200, st.concat_engine_info())
        if path == "/api/local/agent-scope":
            return self._json(200, st.agent_scope_info())
        if path == "/api/local/agent-loop":
            return self._json(200, st.agentloop_info())
        if path == "/api/local/frame-relay":
            return self._json(200, st.frame_relay_info())
        if path == "/api/local/film-settings":
            return self._json(200, film_settings.info(st.data_dir))
        if path == "/api/local/chat":
            return self._chat_get(q)
        if path == "/api/local/providers":
            if not provider_registry.on():
                return self._json(404, {"error": "供應商模組沒有開（STUDIO_PROVIDER_MODULES）"})
            return self._json(200, st.provider_flow().listing())
        if path == "/api/local/agent-qc":
            return self._json(200, st.agent_qc_info())
        if path == "/api/local/ui-profiles":
            return self._json(200, st.uiprofiles_info())
        if path == "/api/local/ui-desc":
            return self._uiprofiles("GET", None, {"name": one("name"), "questions": one("questions"), "catalog": one("catalog"),
                                                  "onboarding": one("onboarding")})
        if path == "/api/local/mcp-direct":
            return self._json(200, st.mcp_direct_info())
        if path == "/api/local/agent/get":
            return self._agentloop("get", {"run": one("run")})
        if path == "/api/local/agent/runs":         # 面板與 Agent 找目前的 run（唯讀）
            return self._agentloop("runs", {})
        if path == "/api/local/agent/film":         # 交片預覽給 Agent（agent_film_preview）：每一鏡的版本、定稿、成片的本機路徑
            return self._agent_film(one("run"))
        if path == "/api/blocks":
            import postblocks
            return self._json(200, postblocks.catalog())
        if path == "/api/dir-controls":
            import shot_controls
            if one("full") == "1":                 # Agent 的 dirctl_catalog：多帶景別、角度、走位、機位（常數只取 filming 那一份）
                return self._dirctl_catalog_full(shot_controls.director_catalog())
            return self._json(200, shot_controls.director_catalog())
        if path == "/api/works/shot-dirctl":
            return self._json(200, self.state.dirctl_rev_of(one("key")))
        if path == "/api/twist":
            return self._twist(one("job"))
        if path == "/favicon.ico":
            return self._send(204, b"", "image/x-icon")
        if path.startswith("/previs/"):
            return self._previs(path[len("/previs/"):])
        if path == "/api/version":
            return self._json(200, {"build": hashlib.sha256(st.page().encode()).hexdigest()[:12]})
        if path == "/api/ffmpeg":
            # 看本機伺服器實際用的那一份（打包版內附在 IAMDIRECTOR_FFMPEG_DIR），不是系統 PATH——
            # 桌面版的 PATH 多半沒有 ffmpeg，「合併成一部」會被錯誤停用（0.2.8 VM 11-19）
            return self._json(200, {"available": bool(st.ffmpeg and st.ffprobe)})
        if path == "/api/payer":
            return self._json(200, self._payer_state())
        if path == "/api/me":
            if not st.key():
                return self._json(409, {"error": "還沒有設定自己的 AppleToken 金鑰；到「付款與金鑰」貼上金鑰後，就查得到額度與用量"})
            try:
                return self._json(200, st.call("/me"))
            except ConsoleError as e:
                return self._err(e, with_hints=False)
        if path == "/api/usage":
            lim = one("limit") or "50"
            if not re.match(r"^[0-9]{1,3}$", lim) or not 1 <= int(lim) <= 500:
                return self._json(400, {"error": "limit 要在 1–500 之間"})
            try:
                return self._json(200, {"items": st.call("/usage?limit=%d" % int(lim))})
            except ConsoleError as e:
                return self._err(e, with_hints=False)
        if path == "/api/model-groups":
            return self._model_groups()
        if path == "/api/status" or path == "/api/download":
            vid = one("id")
            if not ID.match(vid):
                return self._json(400, {"error": "id 不合法"})
            if path == "/api/download":           # 這一支已經存在本機（同步過、或從雲端拉回來）：直接給本機那份
                sha = self._job_media().get(vid)
                if sha and os.path.exists(os.path.join(st.media, sha)):
                    return self._local_file(sha)
            if not st.key() and not st.routed_elsewhere("/videos/" + vid):
                return self._json(404, {"error": "找不到這個任務或素材"})
            try:
                if path == "/api/status":
                    s = st.call("/videos/" + vid)
                    if isinstance(s, dict) and s.get("status") == "completed":
                        self._land_later(vid)     # B3：完成就落地，上游之後清掉作品照樣有片
                        self._eta(lambda c, _u: job_timings.note_local_done(c, vid, s))   # P3：開關關著不碰
                    retry = self._gen_retry_hook(vid, s)          # M3：GEN_RETRY 預設 off＝一字不差
                    if retry is not None:
                        s = dict(s, retry=retry)
                    return self._json(200, s)
                # B3：第一次下載先落地到本機作品資料夾，再給本機那份（以前每次即時從上游串流，上游清掉就沒片）
                return self._local_file(self._cache_job(vid))
            except ConsoleError as e:
                return self._err(e, with_hints=False)
        if path == "/api/confirm-status":
            return self._json(404, {"error": "找不到這張報價"})
        if path == "/api/charges":
            ids = [x for x in one("ids").split(",") if x]
            if len(ids) > 100 or any(not ID.match(x) for x in ids):
                return self._json(400, {"error": "ids 不合法"})
            try:
                return self._json(200, {"items": self._charges(ids)})
            except studio_store.StoreError:
                return self._json(200, {"items": {}, "db": False})
        if path == "/api/assets/support":
            return self._json(200, {"supported": bool(st.key())})
        if path == "/api/assets":
            # 標籤用本機改過的那份比（上游不知道本機改了什麼）：有 tag 時跟上游拿不帶 tag 的，疊上本機的再篩
            qs = "&".join("%s=%s" % (k, parse.quote(one(k))) for k in ("limit", "status", "type") if one(k))
            try:
                got = st.call("/assets" + ("?" + qs if qs else ""))
            except ConsoleError as e:
                return self._err(e, with_hints=False)
            return self._json(200, self._asset_overlay(got, one("tag")))
        if path == "/api/qc/rating":
            return self._qc_rating_local(one("job"))
        if path == "/api/qc/estimate":
            return self._qc_estimate_local(one("frames") or "3")
        if path == "/api/assets/content":
            aid = one("id")
            if not ASSET_ID.match(aid):
                return self._json(400, {"error": "id 不合法"})
            extra = {"Content-Security-Policy": "sandbox"}
            if one("download") == "1":
                extra["Content-Disposition"] = 'attachment; filename="%s"' % aid
            local = os.path.join(st.originals, aid)
            if os.path.exists(local):             # 原檔留在本機的（上傳的、生參考圖的）：先給本機那份
                try:
                    with open(local + ".json", encoding="utf-8") as f:
                        mime = json.load(f).get("mime") or ""
                except (OSError, ValueError):
                    mime = ""
                mime = mime if ASSET_MIME.match(mime) else "application/octet-stream"
                return self._send_file(local, mime, extra)
            try:
                meta = {}
                resp = st.call("/assets/%s/content" % aid, stream=True, meta=meta)
            except ConsoleError as e:
                return self._err(e, with_hints=False)
            mime = (resp.headers.get("Content-Type") or "").split(";")[0].strip()
            mime = mime if ASSET_MIME.match(mime) else "application/octet-stream"
            return self._relay(resp, mime, extra)
        if path == "/api/store":
            return self._store_get(q)
        if path == "/api/audio/content":
            return self._audio_content(one("sha"))
        if path == "/api/sfx/file" and sfx_library.on():
            try:
                raw, mime, _it = self.state.my_sfx().read(one("id"))
            except my_sfx.MySfxError as e:
                return self._json(e.code, {"error": e.msg})
            return self._send(200, raw, mime)
        if path == "/api/my-sfx" and sfx_library.on():
            return self._json(200, self._my_sfx_catalog())
        if path == "/api/local/work-bundle":
            return self._work_bundle(one("project_id"))
        if path == "/api/local/media":
            return self._local_media_get(one("sha"))
        if path in ("/api/audio/music-status", "/api/audio/music-content"):
            return self._music_get(path, one("id"))
        if path == "/api/export/config":
            return self._json(200, self._export_config())
        if path == "/api/export/status":
            return self._export_status(one("id"))
        if path == "/api/export/download":
            return self._export_download(one("id"))
        if path == "/api/export/file":
            return self._export_file(one("id"), one("kind"))
        if path == "/api/projects":
            return self._store(studio_store.list_projects)
        if path == "/api/works/get":
            return self._store(studio_store.work_get, one("project_id"))
        if local_youtube.on() and path in local_youtube.GET_ROUTES:
            return self._json(*st.youtube().handle_get(path, q))
        if local_pitch.on() and path == "/api/pitch/download" and one("file") == "1":
            return self._pitch_file(one("id"))
        if local_pitch.on() and path in local_pitch.GET_ROUTES:
            return self._json(*st.pitch().handle_get(path, q))
        if path in MISSING:
            return self._json(501, {"error": MISSING[path]})
        return self._json(404, {"error": "沒有這個端點"})

    def do_DELETE(self):
        if not self._gate():
            return
        u = parse.urlsplit(self.path)
        if u.path != "/api/store":
            return self._json(404, {"error": "沒有這個端點"})
        key = (parse.parse_qs(u.query).get("key") or [""])[0]
        return self._store(studio_store.kv_delete, key,
                           shape=lambda r: {"ok": True, "deleted": r["deleted"]})

    def do_POST(self):
        if not self._gate():
            return
        u = parse.urlsplit(self.path)
        path = u.path
        if path == "/api/local/media":            # 原始位元組（雲端拉回來的媒體），不是 JSON
            q = parse.parse_qs(u.query)
            return self._local_media_put((q.get("sha") or [""])[0], (q.get("mime") or [""])[0])
        body = self._body(path)
        if body is None:
            return
        st = self.state
        if ("POST", path) in takes.ROUTES:
            return self._takes("POST", path, body, {})
        if path == "/api/agent/activity":
            return self._agent_activity(body)
        if path == "/api/payer/key":
            if not self._human():                # _gate 已經擋了（不在 AGENT_ALLOWED），這裡再守一道
                return self._json(403, {"error": "金鑰要你本人在 App 裡設定"})
            return self._payer_key(body)
        if path == "/api/payer/key/delete":
            if not self._human():                # _gate 已經擋了（不在 AGENT_ALLOWED），這裡再守一道
                return self._json(403, {"error": "刪除金鑰要你本人在 App 裡做"})
            if provider_registry.on() and (body.get("provider") or provider_registry.DEFAULT) != provider_registry.DEFAULT:
                return self._payer_key_delete_source(body.get("provider"))
            st.set_key(None)
            if st.desktop:
                st.desktop.request({"op": "clear_key"})
            return self._json(200, dict(self._payer_state(), removed=True))
        if path == "/api/pipeline/preview":
            return self._pipeline_preview(body)
        if path == "/api/dir-controls/preview":
            return self._dirctl_preview(body)
        if path == "/api/previs-rig":
            return self._previs_rig(body)
        if path in video_edit.ROUTES and video_edit.routes_on(web=False):     # 關著照舊落到最後的 404
            return self._video_edit(path, body)
        if path == "/api/previs-glb":
            return self._previs_glb(body)
        if path == "/api/works/shot-dirctl":
            return self._shot_dirctl(body)
        if path == "/api/works/shot-blocking":
            return self._shot_blocking(body)
        if path == "/api/previs-from-dc":
            return self._previs_from_dc(body)
        if path == "/api/local/ui-profiles":           # 不在 AGENT_ALLOWED：_gate 已經只讓人切
            if not self._human():                # _gate 已經擋了（不在 AGENT_ALLOWED），這裡再守一道
                return self._json(403, {"error": "介面描述檔的開關要你本人在 App 裡切"})
            v, ob = body.get("on"), body.get("onboarding")
            if v is not None and not isinstance(v, bool):
                return self._json(400, {"error": "on 要是 true／false，或 null（回到預設）"})
            if ob is not None and not isinstance(ob, bool):
                return self._json(400, {"error": "onboarding 要是 true／false"})
            kw = {}
            if "on" in body:
                kw["value"] = v
            if ob is not None:
                kw["onboarding"] = ob
            if not st.set_uiprofiles(**kw):
                return self._json(500, {"error": "設定寫不進本機資料夾"})
            return self._json(200, st.uiprofiles_info())
        if path == "/api/local/ui-desc":
            return self._uiprofiles("POST", body, None)
        if path == "/api/local/agent-loop":
            if not self._human():                # _gate 已經擋了（不在 AGENT_ALLOWED），這裡再守一道
                return self._json(403, {"error": "Agent 主迴圈的開關要你本人在 App 裡切"})
            v = body.get("on")
            if v is not None and not isinstance(v, bool):
                return self._json(400, {"error": "on 要是 true／false，或 null（回到預設）"})
            if not st.set_agentloop(v):
                return self._json(500, {"error": "設定寫不進本機資料夾"})
            return self._json(200, st.agentloop_info())
        if path == "/api/local/mcp-direct":
            if not self._human():                # _gate 已經擋了（不在 AGENT_ALLOWED），這裡再守一道
                return self._json(403, {"error": "Agent 直送要你本人在 App 裡切"})
            v = body.get("on")
            if v is not None and not isinstance(v, bool):
                return self._json(400, {"error": "on 要是 true／false，或 null（回到預設）"})
            if not st.set_mcp_direct(v):
                return self._json(500, {"error": "設定寫不進本機資料夾"})
            out = st.mcp_direct_info()
            if not out["on"] and approvals.cards_on():   # 關掉：Agent 手上直送核准、還沒送出的卡一律收回（同 auto 卡）
                try:
                    out["revoked"] = st.db.run(lambda c, u: approvals.revoke_direct(c, u))
                except Exception as e:           # noqa: BLE001 —— 收不回也有第二道：claim_for_submit 驗開關
                    sys.stderr.write("[mcp_direct] revoke_failed %s\n" % type(e).__name__)
            return self._json(200, out)
        if path == "/api/local/agent-qc":
            if not self._human():                # _gate 已經擋了（不在 AGENT_ALLOWED），這裡再守一道
                return self._json(403, {"error": "主迴圈自動驗片（每鏡多一張驗片卡）要你本人在 App 裡切"})
            v = body.get("on")
            if v is not None and not isinstance(v, bool):
                return self._json(400, {"error": "on 要是 true／false，或 null（回到預設）"})
            if not st.set_agent_qc(v):
                return self._json(500, {"error": "設定寫不進本機資料夾"})
            return self._json(200, st.agent_qc_info())
        if path == "/api/local/frame-relay":
            if not self._human():                # _gate 已經擋了（不在 AGENT_ALLOWED），這裡再守一道
                return self._json(403, {"error": "首幀接力（會用你的金鑰上傳）要你本人在 App 裡切"})
            v = body.get("on")
            if v is not None and not isinstance(v, bool):
                return self._json(400, {"error": "on 要是 true／false，或 null（回到預設）"})
            if not st.set_frame_relay(v):
                return self._json(500, {"error": "設定寫不進本機資料夾"})
            return self._json(200, st.frame_relay_info())
        if path == "/api/local/film-settings":
            if not self._human():                # _gate 已經擋了（不在 AGENT_ALLOWED），這裡再守一道
                return self._json(403, {"error": "長片與接縫的開關（會影響花費與成片）要你本人在 App 裡切"})
            try:
                if not st.set_film_settings(body):
                    return self._json(500, {"error": "設定寫不進本機資料夾"})
            except film_settings.SettingsError as e:
                return self._json(400, {"error": str(e)})
            return self._json(200, film_settings.info(st.data_dir))
        if path == "/api/local/chat":
            return self._chat_post(body)
        if path == "/api/local/providers":
            return self._providers_post(body)
        if path in ("/api/local/agent/start", "/api/local/agent/step", "/api/local/agent/plan"):
            return self._agentloop(path.rsplit("/", 1)[1], body)
        if path == "/api/local/work/run":
            return self._work_run(body)
        if path == "/api/local/engine":
            if not self._human():                # _gate 已經擋了（不在 AGENT_ALLOWED），這裡再守一道
                return self._json(403, {"error": "匯出引擎要你本人在 App 裡切"})
            v = body.get("engine")
            if v is not None and v not in ENGINE_CHOICES:
                return self._json(400, {"error": "engine 只能是 %s，或 null（回到預設）" % "／".join(ENGINE_CHOICES)})
            if not st.set_engine(v):
                return self._json(500, {"error": "設定寫不進本機資料夾"})
            return self._json(200, st.engine_info())
        if path == "/api/local/concat-engine":
            if not self._human():                # _gate 已經擋了（不在 AGENT_ALLOWED），這裡再守一道
                return self._json(403, {"error": "接片引擎要你本人在 App 裡切"})
            v = body.get("engine")
            if v is not None and v not in CONCAT_ENGINES:
                return self._json(400, {"error": "engine 只能是 %s，或 null（回到預設）" % "／".join(CONCAT_ENGINES)})
            if not st.set_concat_engine(v):
                return self._json(500, {"error": "設定寫不進本機資料夾"})
            return self._json(200, st.concat_engine_info())
        if path == "/api/local/agent-scope":
            if not self._human():                # _gate 已經擋了（不在 AGENT_ALLOWED），這裡再守一道
                return self._json(403, {"error": "Agent 範圍要你本人在 App 裡切"})
            v = body.get("scope")
            if v is not None and v not in AGENT_SCOPES:
                return self._json(400, {"error": "scope 只能是 %s，或 null（回到預設）" % "／".join(AGENT_SCOPES)})
            if not st.set_agent_scope(v):
                return self._json(500, {"error": "設定寫不進本機資料夾"})
            return self._json(200, st.agent_scope_info())
        # 驗片與評分：人一律可用（11-21 本機 100% 可用）；Agent 照範圍（AGENT_FULL，basic 時 _gate 已經回 403）
        if path == "/api/qc" and (self._human() or st.agent_scope_now() == "full"):
            return self._qc(body)
        if path == "/api/qc/rate" and (self._human() or st.agent_scope_now() == "full"):
            return self._qc_rate(body)
        if path == "/api/payer/choice":
            return self._json(200, self._payer_state())
        if path == "/api/estimate":
            return self._estimate(body)
        if path == "/api/generate":
            return self._generate(body)
        if path == "/mcp":
            return self._mcp(body)
        if path == "/api/approvals":
            # 一批一張卡（035）：只合成、不核准——Agent 也打得到
            def batch(c, u):
                bid = approvals.make_batch(c, u, approvals.ids_for_batch(c, u, body))
                return approvals.batch_public(approvals.batch_cards(c, u, bid), self._card_link(bid), self._card_link)
            return self._approvals_run(batch)
        if path == "/api/approvals/decide":
            if not self._human():
                return self._json(403, {"error": "核准要你本人在 App 裡按"})
            if body.get("batch_id"):
                return self._approvals_run(lambda c, u: approvals.batch_public(
                    approvals.decide_batch(c, u, body["batch_id"], bool(body.get("approve"))),
                    self._card_link(body["batch_id"]), self._card_link))
            return self._approvals_run(lambda c, u: self._pub(approvals.decide(c, u, body.get("id"), bool(body.get("approve")))))
        if path == "/api/approvals/limits":
            if not self._human():
                return self._json(403, {"error": "上限要你本人在 App 裡設"})
            return self._approvals_limits(body)
        if path == "/api/approvals/submit":
            return self._approval_submit(body)
        if path == "/api/works/create":
            if body.get("template"):
                try:
                    tp = templates.build(body["template"], body.get("fields") or {})
                except templates.TemplateError as e:
                    return self._json(e.code, {"error": e.msg})
                meta = {"template": tp["template"], "fields": tp["fields"]}
                if body.get("dry_run"):           # 主線首頁「預覽提示詞」：只組、不建
                    return self._json(200, {"template": tp["template"], "prompt": tp["prompt"], "seconds": tp["seconds"],
                                            "shot": tp["shot"], "post": tp["post"], "negative_prompt": tp["negative_prompt"],
                                            "builtin_negative": tp["builtin_negative"], "warnings": tp["warnings"]})
                return self._store(studio_store.create_work, body.get("name"),
                                   [{"prompt": tp["prompt"], "seconds": tp["seconds"]}], meta)
            shots = body.get("shots")
            if shots is None and isinstance(body.get("script"), str):
                shots = studio_tools.parse_shots(body["script"], body.get("model"))
            if shots is None and isinstance(body.get("story"), str):      # M2 腳本積木：故事照句子拆
                shots = studio_tools.parse_shots(studio_tools.story_to_script(body["story"]), body.get("model"))
            if work_frames.on() and isinstance(shots, list):
                try:                                     # 先驗完才建：不合法的首尾幀不會留下一部半成品
                    per = work_frames.clean(shots)
                except work_frames.FramesError as e:
                    return self._json(400, {"error": str(e)})
                if any(per):
                    return self._work_create_framed(body.get("name"), shots, per)
            return self._store(studio_store.create_work, body.get("name"), shots)
        if path == "/api/agent-tx" and agent_tx.on():   # 關著：落到最後的 404，跟以前一樣
            # 本機 Agent 不能 POST /api/store，只能經精準改分鏡寫分鏡：還原也只准碰分鏡（sb_），其他鍵只有人能還原
            may = None if self._human() else (lambda k: k.startswith("sb_"))
            return self._store(agent_tx.api, body, may)
        if path == "/api/scene-spec" and scene_spec.on():   # 關著：落到最後的 404，跟以前一樣
            if scene_spec.build_on() and "build" in body and body.get("save") is not None:
                # A6 build＋save（STUDIO_PREVIS_BUILD）：只寫得到預演鍵（save_key 守著）；Agent 要「全部功能」範圍才能存
                if not self._human() and self.state.agent_scope_now() != "full":
                    return self._json(403, {"error": "這一項要到設定開「Agent 可用全部功能」才能用（目前是基本範圍）",
                                            "agent_scope": "basic"})
                try:
                    scene_spec.save_key(body)
                except scene_spec.SpecError as e:
                    return self._json(e.code, {"error": {"code": e.kind, "message": e.message}})
                return self._store(lambda c, u: scene_spec.api(body, save=lambda k, v: studio_store.kv_put(c, u, k, v))[1])
            return self._json(*scene_spec.api(body))
        if path in ("/api/works/shot-edit", "/api/works/shot-move"):
            pid = str(body.get("project_id") or "")
            try:
                if path == "/api/works/shot-edit":
                    kw = {k: body[k] for k in ("prompt", "seconds") if k in body}
                    out = self.state.db.run(lambda c, u: studio_store.shot_edit(c, u, pid, body.get("shot"), body.get("expect"), **kw))
                    tool, args, note = "shot_edit", {"project_id": pid, "sids": [out["sid"]]}, "改了第 %d 鏡" % out["shot"]
                else:
                    out = self.state.db.run(studio_store.shot_move, pid, body.get("shot"), body.get("to"), body.get("expect_order"))
                    tool, args, note = "shot_move", {"project_id": pid, "order": out["order"]}, "第 %d 鏡搬到第 %d 鏡" % (out["from"], out["to"])
            except studio_store.StoreError as e:
                return self._json(e.code, e.body)
            if not self._human():
                # Agent 改的：記一筆動態，開著的分鏡（ui2 的 __MAINLINE_SHOT_SYNC__）重讀那一格、只換動到的鏡，不拿舊的蓋回去
                self._activity_record(tool, note, out.get("sid"), args)
            return self._json(200, out)
        if path == "/api/works/clone":
            def go(c, u):
                src = studio_store.work_get(c, u, str(body.get("project_id") or ""))
                name, shots, meta, warn = templates.clone_plan(src, body.get("name"), body.get("fields"), body.get("shots"))
                return dict(studio_store.create_work(c, u, name, shots, meta), cloned_from=src["project_id"], warnings=warn)
            try:
                return self._json(200, self.state.db.run(go))
            except studio_store.StoreError as e:
                return self._json(e.code, e.body)
            except templates.TemplateError as e:
                return self._json(e.code, {"error": e.msg})
        if path == "/api/works/quote":
            tp = self._work_template(body.get("project_id"))
            if not isinstance(tp, dict):
                return tp
            # 送件的 payload 一律由範本程式從欄位重新組（negative、固定鏡頭、只用環境音都在裡面），不讀存下來的，
            # 也不收請求帶的：Agent 改不掉。之後跟一般報價一樣建核准卡、要人核准才送
            sent = {}

            def capture(code, obj):
                sent["code"], sent["obj"] = code, obj
            self._json = capture                       # 攔下報價的應答：補上 negative 與警告（agent 看得到內建的那一份）
            try:
                self._generate(dict(tp["shot"], require_confirmation=True, approval_card=True))
            finally:
                del self._json
            out = sent.get("obj") if isinstance(sent.get("obj"), dict) else {"data": sent.get("obj")}
            out = dict(out, negative_prompt=tp["negative_prompt"], builtin_negative=tp["builtin_negative"],
                       warnings=tp["warnings"], resolution=tp["shot"]["resolution"], aspect_ratio=tp["shot"]["aspect_ratio"])
            return self._json(sent.get("code", 500), out)
        if path == "/api/works/export":
            return self._work_export(body)
        if path == "/api/local/mcp-token":
            if not self._human():
                return self._json(403, {"error": "權杖要你本人在 App 裡重新產生"})
            tok = st.mcp_setup(self.port, regenerate=True)
            return self._json(200, {"ok": True, "file": st.mcp_path, "token_tail": tok[-4:],
                                    "message": "已重新產生，舊的權杖立刻失效。把新的連線檔重新設定給你的 Agent。"})
        if path == "/api/image-generate":
            return self._image_generate(body)
        if path == "/api/assets":
            return self._asset_upload(body)
        if path == "/api/image":
            return self._cast_image(body)
        if path == "/api/concat":
            return self._concat(body)
        if path == "/api/post_fx/suggest":
            if not post_fx.enabled():
                return self._json(404, {"error": "這個功能還沒開放"})
            try:
                return self._json(200, post_fx.payload(body))
            except ValueError as e:
                return self._json(400, {"error": str(e)})
        if path == "/api/check-refs":
            refs = body.get("input_references")
            return self._json(200, studio_tools.check_references(body.get("model"), refs if isinstance(refs, list) else []))
        if path == "/api/transcribe":
            if "audio" in body:                       # 表演筆記的語音輸入（錄好的一段音）；沒帶 audio 的照舊走成片／音檔那條
                return self._transcribe_audio(body)
            return self._transcribe(body)
        if path == "/api/storyboard/quote":
            return self._storyboard_quote(body)
        if path == "/api/storyboard":
            return self._storyboard(body)
        if path in TEXT_PROP_POST and text_prop.on():   # 關著：落到最後的 404，跟以前一樣
            if not self._human():                # _gate 已經擋了（不在 AGENT_ALLOWED／AGENT_FULL），這裡再守一道
                return self._json(403, {"error": "這一項只給你本人在預演編輯器裡用"})
            return self._text_prop_quote(body) if path == "/api/text-prop/quote" else self._text_prop(body)
        if path == "/api/audio/speech":
            return self._audio(body, "tts")
        if path == "/api/audio/music":
            return self._audio(body, "music")
        if path in ("/api/sfx/place", "/api/sfx/beats") and sfx_library.on():
            try:
                if path == "/api/sfx/beats":
                    return self._json(200, sfx_library.beats(body.get("onsets"), body.get("fps")))
                raw, mime, it = self.state.my_sfx().read(body.get("id"))
            except (sfx_library.SfxError, my_sfx.MySfxError) as e:
                return self._json(e.code, {"error": e.msg})
            secs = it.get("seconds") or self._sfx_seconds(raw, it.get("ext") or "") or 1.0   # 時間軸那一段要有長度
            return self._json(200, {"id": it["id"], "name": it["name"], "seconds": secs,
                                    "audio": self._store_audio(raw, mime)})
        if path in MY_SFX_API and path != "/api/my-sfx" and sfx_library.on():
            return self._my_sfx_post(path, body)
        if path == "/api/export":
            return self._export_start(body)
        if path == "/api/local/work-import":
            return self._work_import(body)
        if path == "/api/auto-edit" and auto_edit.mode() == "on":       # 只算剪輯指令：不打上游、不花錢、不寫庫
            # 第 3 項：桌面的可用音效＝我的音效（標籤就是觸發詞）；沒有任何音效就不放
            items = self._my_sfx_catalog()["mine_items"] if auto_edit.sfx_on() and sfx_library.on() else None
            return self._json(*auto_edit.rough_cut(body, items))
        if path == "/api/line-timing" and line_timing.mode() == "on":   # 只做計算：不打上游、不花錢、不寫庫
            return self._json(*line_timing.analyze(body))
        if path == "/api/scene-angles" and scene_angles.mode() == "on":   # 只組 body：不打上游、不花錢、不寫庫
            return self._json(*scene_angles.plan(body))
        if path == "/api/parse-shots":
            text = body.get("text") or ""
            if not text and isinstance(body.get("story"), str):           # M2 腳本積木：故事照句子拆（ui2 storyToScript）
                text = studio_tools.story_to_script(body["story"])
            return self._json(200, {"shots": studio_tools.parse_shots(text, body.get("model"))})
        if path == "/api/assets/update":
            return self._asset_update(body)
        if path in ("/api/assets/delete", "/api/assets/uploads", "/api/assets/uploads/complete"):
            return self._asset_upstream(path, body)
        if path in ("/api/image-outpaint", "/api/post-process"):
            if not self._human():                # _gate 已經擋了（不在 AGENT_ALLOWED）：Agent 那邊等使用者決定（c4）
                return self._json(403, {"error": "畫面外擴、後處理的 Agent 版還沒開放：等使用者決定；請人在 App 裡按"})
            if path == "/api/post-process":
                try:
                    return self._json(200, st.call("/post-process", payload=body if isinstance(body, dict) else {},
                                                   timeout=GENERATE_TIMEOUT))
                except ConsoleError as e:
                    return self._err(e)
            return self._image_outpaint(body)
        if path == "/api/check-asset":             # 跟網頁版同一支（studio_tools.check_asset），不打上游
            return self._json(200, studio_tools.check_asset(body.get("url") or "", body.get("kind") or "image"))
        if path == "/api/captions":
            try:
                return self._json(200, studio_tools.build_captions(body))
            except studio_tools.ApiError as e:
                return self._json(e.code, {"error": str(e)})
        if path == "/api/store":
            key = (parse.parse_qs(u.query).get("key") or [""])[0]
            if "value" not in body:
                return self._json(400, {"error": "缺少 value"})
            value = body["value"]
            if key == UI_DESC_KEY:                 # M4：介面描述檔寫入前驗一次（跟正式站同一個驗證器）
                value, bad = ui_desc_value(value)
                if bad:
                    return self._json(*bad)
            if key.startswith("sb_") and isinstance(body.get("dirctl"), dict) and isinstance(value, list):
                if self._board_merge(key, value, body["dirctl"]):   # 畫面存分鏡時帶 rev：Agent 在這之間寫過才逐鏡合併
                    return
            return self._store(studio_store.kv_put, key, value,
                               shape=lambda r: {"ok": True, "bytes": r["bytes"]})
        if path == "/api/projects/create":
            name = (body.get("name") or "").strip() if isinstance(body.get("name"), str) else ""
            if not name:
                return self._json(400, {"error": "缺少 name"})
            return self._store(studio_store.create_project, name)
        if path in ("/api/projects/delete", "/api/projects/rename", "/api/projects/items"):
            pid = body.get("project_id")
            if not isinstance(pid, str) or not PROJECT_ID.match(pid):
                return self._json(400, {"error": "project_id 不合法"})
            if path == "/api/projects/delete":
                return self._store(studio_store.delete_project, pid)
            if path == "/api/projects/rename":
                return self._store(studio_store.rename_project, pid, body.get("name") or "")
            item = body.get("item_id")
            if not isinstance(item, str) or not ID.match(item):
                return self._json(400, {"error": "item_id 不合法"})
            action = body.get("action") or "add"
            if action not in ("add", "remove"):
                return self._json(400, {"error": "action 只能是 add 或 remove"})
            fn = studio_store.attach_item if action == "add" else studio_store.detach_item
            return self._store(fn, pid, item)
        if local_youtube.on() and path in local_youtube.POST_ROUTES:
            return self._json(*st.youtube().handle_post(path, body, self.port))
        if local_pitch.on() and path in local_pitch.POST_ROUTES:
            return self._json(*st.pitch().handle_post(path, body))
        if path in MISSING:
            return self._json(501, {"error": MISSING[path]})
        return self._json(404, {"error": "沒有這個端點"})

    # ── 專案與草稿：正式站的 studio_store 跑在 SQLite 上 ──
    def _store(self, fn, *args, shape=None):
        try:
            r = self.state.db.run(fn, *args)
        except studio_store.StoreError as e:
            return self._json(e.code, e.body)
        return self._json(200, shape(r) if shape else r)

    def _store_get(self, q):
        if "keys" in q:
            keys = [k for k in (q.get("keys") or [""])[0].split(",") if k]
            if not 1 <= len(keys) <= 64:
                return self._json(400, {"error": "keys 要有 1–64 個"})
            return self._store(studio_store.kv_get_many, keys, shape=lambda r: {"values": r})
        key = (q.get("key") or [""])[0]
        return self._store(studio_store.kv_get, key, shape=lambda r: {"value": r["value"]})

    # ── 付款方：本機只有自己那一把 ──
    def _payer_state(self):
        st = self.state
        k = st.key()
        caps = []
        for cid, label in CAPABILITIES:
            prov = ["appletoken"] if cid in PROVIDED else []
            caps.append({
                "id": cid, "label": label, "open": bool(prov), "providers": prov,
                "own_key": {"has_key": bool(k) and bool(prov), "provider": "appletoken" if k else None,
                            "last4": last4(k) if prov else "", "verified_at": st.key_verified_at,
                            "available": bool(prov)},
                "points": False, "default": "own_key" if (k and prov) else None, "last_choice": None,
            })
        # 11-17：金鑰以來源為單位。本機模式只有 AppleToken 一個來源、一把金鑰；沒有平台點數。
        sources = [{"id": "appletoken", "name": "AppleToken", "has_key": bool(k),
                    "last4": last4(k) if k else "", "verified_at": st.key_verified_at,
                    "available": True}]
        if provider_registry.on():               # 其他登記過的來源（plan api_fe38d0 P2；只有 AppleToken 時一模一樣）
            for p in st.providers().providers():
                if p.id == provider_registry.DEFAULT:
                    continue
                sk = st.key_for(p.id)
                sources.append({"id": p.id, "name": p.label, "has_key": bool(sk), "last4": last4(sk) if sk else "",
                                "verified_at": st._src_verified.get(p.id), "available": True})
        return {"capabilities": caps,
                "sources": sources,
                "payer_choice": {"value": "own_key" if k else None, "mixed": False},
                "providers": {"appletoken": {"name": "AppleToken", "capabilities": list(PROVIDED)}},
                "points": {"available": False, "reason": "本機模式不使用點數", "enabled": False,
                           "provider": "appletoken"}}

    def _payer_key_source(self, body):
        """設定 AppleToken 以外某個來源的金鑰（STUDIO_PROVIDER_MODULES 開著才走到）：交給那一家的 verify_key 驗，
        驗過只放記憶體，並請桌面版存進 keystore 的 secrets/<source>.bin。不回上游原文（可能回顯金鑰）。"""
        st = self.state
        pid = body.get("provider")
        prov = st.providers().get(pid) if isinstance(pid, str) else None
        if prov is None and isinstance(pid, str) and pid != provider_registry.DEFAULT:
            prov = st.provider_flow().draft_provider(pid)                 # 還在草稿的那一家也能先填金鑰（P3 模組卡）
        if prov is None:
            if len(st.providers().providers()) == 1:          # 只有 AppleToken 一家：跟開關關著時同一句
                return self._json(400, {"error": "目前只支援 AppleToken"})
            return self._json(400, {"error": "還沒有串接這個供應商（%s）" % str(pid)[:40]})
        key = body.get("key")
        key = key.strip() if isinstance(key, str) else ""
        if not 8 <= len(key) <= 256 or re.search(r"\s", key):
            return self._json(400, {"error": "金鑰格式不對（8–256 個字元、中間不能有空白）"})
        mod = getattr(prov, "mod", None)
        if isinstance(mod, dict):              # 宣告式模組（P3）：只收人在模組卡上看到的那一版，被換掉就不驗不存
            import provider_flow
            if body.get("fingerprint") != provider_flow.fingerprint(mod):
                return self._json(409, {"error": "%s 的模組在你輸入金鑰時改過了：請看過最新的模組卡再輸入一次" % prov.label})
        try:
            prov.verify_key(key, timeout=TIMEOUT, user_agent="iamdirector-local/1.0")
        except ConsoleError as e:
            if e.code in (401, 403):
                return self._json(400, {"error": "%s 不認得這把金鑰（%d），沒有儲存" % (prov.label, e.code)})
            return self._json(502, {"error": "現在驗證不了這把金鑰（%s 回 %d），沒有儲存" % (prov.label, e.code)})
        st.set_source_key(prov.id, key)
        if isinstance(mod, dict):                                      # 宣告式模組：金鑰綁在人確認過的這一版（P3）
            st.provider_flow().bind_key(prov.id, mod)
        stored = {"ok": False, "reason": "no_desktop"}
        if st.desktop:
            stored = st.desktop.request({"op": "store_key", "key": key, "source": prov.id})
        out = dict(self._payer_state(), persisted=bool(stored.get("persisted")))
        if not stored.get("persisted"):
            out["persist_note"] = {
                "no_keyring": "這台電腦沒有可用的系統鑰匙圈，金鑰只在這次開著時有效，關掉後要重新貼上",
                "encryption_unavailable": "系統的加密服務不能用，金鑰只在這次開著時有效",
            }.get(stored.get("reason"), "金鑰只在這次開著時有效")
        return self._json(200, out)

    def _payer_key_delete_source(self, pid):
        st = self.state
        if not isinstance(pid, str) or not provider_registry.SOURCE_RE.match(pid):
            return self._json(400, {"error": "來源名稱不對"})
        st.set_source_key(pid, None)
        if st.desktop:
            st.desktop.request({"op": "clear_key", "source": pid})
        return self._json(200, dict(self._payer_state(), removed=True))

    def _payer_key(self, body):
        st = self.state
        cap = body.get("capability") or "video"      # 舊的呼叫帶 capability；金鑰只有一把（AppleToken）
        if cap not in PROVIDED:
            return self._json(400, {"error": "「%s」還沒有可用的供應商串接" % cap})
        if provider_registry.on() and (body.get("provider") or provider_registry.DEFAULT) != provider_registry.DEFAULT:
            return self._payer_key_source(body)
        if (body.get("provider") or "appletoken") != "appletoken":
            return self._json(400, {"error": "目前只支援 AppleToken"})
        key = body.get("key")
        key = key.strip() if isinstance(key, str) else ""
        if not 8 <= len(key) <= 256 or re.search(r"\s", key):
            return self._json(400, {"error": "金鑰格式不對（8–256 個字元、中間不能有空白）"})
        try:
            if provider_registry.on():
                st.providers().get(provider_registry.DEFAULT).verify_key(
                    key, timeout=TIMEOUT, user_agent="iamdirector-local/1.0")
            else:
                upstream.request(st.base, "/me", key, timeout=TIMEOUT, user_agent="iamdirector-local/1.0")
        except ConsoleError as e:
            # 不回上游原文：上游可能把收到的金鑰回顯出來。
            if e.code in (401, 403):
                return self._json(400, {"error": "AppleToken 不認得這把金鑰（%d），沒有儲存" % e.code})
            return self._json(502, {"error": "現在驗證不了這把金鑰（AppleToken 回 %d），沒有儲存" % e.code})
        st.set_key(key)
        stored = {"ok": False, "reason": "no_desktop"}
        if st.desktop:
            stored = st.desktop.request({"op": "store_key", "key": key})
        out = dict(self._payer_state(), persisted=bool(stored.get("persisted")))
        if not stored.get("persisted"):
            out["persist_note"] = {
                "no_keyring": "這台電腦沒有可用的系統鑰匙圈，金鑰只在這次開著時有效，關掉後要重新貼上",
                "encryption_unavailable": "系統的加密服務不能用，金鑰只在這次開著時有效",
            }.get(stored.get("reason"), "金鑰只在這次開著時有效")
        return self._json(200, out)

    # ── 目錄、報價、送件 ──
    def _model_groups(self):
        st = self.state
        if not st.key() and not st.decl_ready():
            return self._json(200, {"video": [], "image": [], "text": [], "audio": [], "model_meta": {},
                                    "fallback": True, "needs_key": True, "error_text": NEEDS_KEY})
        try:
            listing, stale = st.models_cached()
        except ConsoleError as e:
            return self._err(e, with_hints=False)
        out = studio_tools.group_models(studio_tools.catalog_from_public(listing))
        if stale:
            out = dict(out, stale=True)
        return self._json(200, out)

    def _cast_prepare(self, body):
        """角色參考圖在後端組（M2 期 2）：body 帶 cast 才有事，角色庫讀本機的 store（characters）。"""
        if body.get("cast") is None and "cast_shot" not in body and "controls" not in body:
            return body, None, None
        return cast_refs.prepare(body, self._cast_load)

    def _cast_load(self):
        return self.state.db.run(lambda c, u: studio_store.kv_get(c, u, cast_refs.STORE_KEY))["value"]

    def _cast_shadow(self, shadow, got, path):
        try:
            pl = dict(shadow, require_confirmation=True) if path == "/videos/generations" else shadow
            q = self.state.call(path, payload=pl, timeout=GENERATE_TIMEOUT)
        except Exception as e:                   # noqa: BLE001 —— shadow 壞了不影響輸出
            return cast_refs.shadow_log(got, None, err=type(e).__name__)
        return cast_refs.shadow_log(got, q)

    def _estimate(self, body):
        body = dict(body)
        body.pop("payer", None)
        if upstream.bad_seconds(body):
            return self._json(400, {"error": upstream.SECONDS_HINT})
        body, rights_err = cast_refs.rights_check(body, self._cast_load)
        if rights_err:
            return self._json(400, rights_err)
        body, shadow, cast_info = self._cast_prepare(body)
        try:
            body = _motion_resolve(body)          # P1 動作模板（STUDIO_MOTION_REF，預設關＝原樣）
        except Exception as e:                    # noqa: BLE001 —— MotionError 帶 code／msg
            if not hasattr(e, "msg"):
                raise
            return self._json(e.code, {"error": e.msg})
        body = cast_refs.with_ref_labels(body)    # 參考圖自動標定（STUDIO_REF_LABELS，預設關＝只拿掉 ref_labels）
        try:
            r = self.state.call("/quote", payload=body)
        except ConsoleError as e:
            out = dict(retry_field(e), error=e.body)
            if e.code == 503:
                out["notes"] = [upstream.UPSTREAM_HINT]
            return self._json(e.code if 400 <= e.code < 600 else 502, out)
        out = dict(r) if isinstance(r, dict) else {"data": r}
        out["payer"] = "own_key"
        if "_source" in out:                     # P4：存好的供應商模組報的價（美元）
            out["provider"] = out.pop("_source")
        if body.get("include_video_url") or upstream.has_video_ref(body):
            out["open_ended"] = True
        if cast_info is not None:
            if shadow is not None:
                cast_info["shadow"] = self._cast_shadow(shadow, r, "/quote")
            out["cast_refs"] = cast_info
        if out.get("est_seconds") is None:
            # P3：預估等待時間只照這台電腦已完成件的實際耗時（樣本不夠就不給）；開關關著不碰
            est = self._eta(lambda c, _u: job_timings.estimate(c, body, local=True))
            if est:
                out["est_seconds"] = est["est_seconds"]
                out["time_basis"] = job_timings.basis(est)
        return self._json(200, out)

    def _eta(self, fn):
        """job_timings 的讀寫（P3，STUDIO_ETA_HINT，預設關）：關著不碰；壞了只記一行，不擋查進度與報價。"""
        if os.environ.get("STUDIO_ETA_HINT", "off").strip().lower() != "on":
            return None
        try:
            return self.state.db.run(fn)
        except Exception as e:                          # noqa: BLE001
            sys.stderr.write("[timings] %s\n" % type(e).__name__)
            return None

    def _generate(self, body):
        st = self.state
        body = dict(body)
        requested = body.pop("payer", None)
        if requested not in (None, "", "own_key"):
            return self._json(409, {"error": "本機模式只能用你自己的金鑰付款"})
        want_card = bool(body.pop("approval_card", False))
        if body.get("quote_id") and "confirm" in body:
            if not self._human() and body.get("confirm"):
                return self._json(409, {"error": "本機的 Agent 不能直接確認：用 quote 建核准卡，使用者核准後用 submit_approved 送出"})
            return self._confirm(str(body.get("quote_id") or "").strip(), bool(body.get("confirm")))
        if not self._human():
            if not body.get("require_confirmation"):
                return self._json(403, {"error": "本機的 Agent 只能報價（require_confirmation）"})
            want_card = True                     # Agent 的報價一律建卡：沒有卡就送不出去
        if upstream.bad_seconds(body):
            return self._json(400, {"error": upstream.SECONDS_HINT})
        body, rights_err = cast_refs.rights_check(body, self._cast_load)
        if rights_err:
            return self._json(400, rights_err)
        body, shadow, cast_info = self._cast_prepare(body)
        try:
            body = _motion_resolve(body)          # P1 動作模板（STUDIO_MOTION_REF，預設關＝原樣）
        except Exception as e:                    # noqa: BLE001 —— MotionError 帶 code／msg
            if not hasattr(e, "msg"):
                raise
            return self._json(e.code, {"error": e.msg})
        body = cast_refs.with_ref_labels(body)    # 參考圖自動標定（STUDIO_REF_LABELS，預設關＝只拿掉 ref_labels）
        body, clean_info = _pc().prepare(body)   # LibTV P1（STUDIO_PROMPT_CLEAN，預設 off＝逐字元原樣）
        want_sheet = bool(body.get("require_confirmation"))
        try:
            sheet = st.call("/videos/generations", payload=dict(body, require_confirmation=True),
                            timeout=GENERATE_TIMEOUT)
        except ConsoleError as e:
            return self._err(e)
        if shadow is not None:
            cast_info["shadow"] = self._cast_shadow(shadow, sheet, "/videos/generations")
        src = sheet.pop("_source", None) if isinstance(sheet, dict) else None     # P4：哪一家報的價（AppleToken 沒有這一欄）
        if not (isinstance(sheet, dict) and sheet.get("quote_id") and isinstance(sheet.get("estimate"), dict)):
            out = dict(sheet) if isinstance(sheet, dict) else {"data": sheet}
            out["payer"] = "own_key"
            return self._json(200, out)
        qid = str(sheet["quote_id"])
        open_ended = upstream.has_video_ref(body)
        with st.lock:
            now = time.monotonic()
            for k in [k for k, v in st.quotes.items() if now - v["t"] > QUOTE_TTL]:
                st.quotes.pop(k, None)
            st.quotes[qid] = {"open_ended": open_ended, "status": "quoted", "t": now}
        cost = (sheet.get("estimate") or {}).get("usd" if src else "points")    # P4：模組那一家用它報的美元
        try:                                     # App 重開之後核准卡還送得出去
            st.db.run(lambda c, u: c.cursor().execute(
                "INSERT INTO local_quotes (quote_id, payload, upstream_cost) VALUES (%s, %s, %s) ON CONFLICT (quote_id) DO NOTHING",
                (qid, json.dumps({"open_ended": open_ended}), str(cost) if cost is not None else None)))
        except Exception:                        # noqa: BLE001 —— 存不下只影響重開後的卡片，不擋報價
            pass
        if want_sheet:
            out = dict(sheet, payer="own_key", provider=src or "appletoken")
            if cast_info is not None:
                out["cast_refs"] = cast_info
            if clean_info is not None:                   # off 不放這一欄：回應一字不差
                out["prompt_clean"] = clean_info
            if want_card:
                out["approval"] = self._card_for_quote(qid, cost, open_ended, body, sheet, src=src)
                if self._direct_refused(out["approval"]):
                    return None
                if out["approval"].get("direct"):
                    out["direct"] = True
            if open_ended:
                out["open_ended"] = True
                out["billing_note"] = ("帶參考影片：上游按參考影片秒數＋成品秒數計費，實際可能較高，"
                                       "從你自己的 AppleToken 額度照實際扣。")
            return self._json(200, out)
        return self._confirm(qid, True)

    def _video_edit(self, path, body):
        """改片（跟網頁版 studio_admin._video_edit 同一份 video_edit.py）。本機只有你自己的金鑰：
        報價超過上限就取消、不送出；上限內就直接送出（不建核准卡，錢只靠硬上限）。"""
        if path == "/api/video-edit/plan":
            try:
                return self._json(200, video_edit.plan(body.get("text")))
            except video_edit.EditError as e:
                return self._json(e.code, {"error": e.msg})
        st = self.state
        kinds = video_edit.kinds_on(web=False)
        measured = None
        aid = video_edit.needs_source(body) if set(video_edit.KINDS) & kinds else None
        if aid is not None and ASSET_ID.match(aid):
            # 原片秒數由這裡量（本機那份，沒有再問上游素材內容，唯讀）；客戶端帶的只比對。量不到就不報價
            try:
                secs = video_edit.mp4_seconds(self._original(aid)[0])
            except (ConsoleError, OSError) as e:
                sys.stderr.write("[video-edit] 量原片秒數失敗 %s：%s\n" % (aid, type(e).__name__))
                secs = None
            measured = (secs, "original") if secs else None
        srule = None
        seg = video_edit.segment_model(body) if video_edit.SEGMENT in kinds else None
        if seg:
            # 壞段替換：補生秒數照目錄（首幀模式）對齊，報價就用對齊後的秒數。目錄問不到退回 DURATION_RULES
            try:
                listing, _stale = st.models_cached()
            except ConsoleError:
                listing = None
            srule = studio_tools.seconds_rule(seg[0], video_edit.catalog_row(listing, seg[0]), frames=seg[1])
        try:
            payload, info = video_edit.build(body, catalog=None, kinds=kinds, measured=measured, segment_rule=srule,
                                             frames_fn=templates._model_caps().frames_payload if seg else None)
            max_points = video_edit._dec(body.get("max_points"))
            quoted = video_edit._dec(body.get("quoted_points"))
        except video_edit.EditError as e:
            return self._json(e.code, {"error": e.msg})
        try:
            sheet = st.call("/videos/generations", payload=dict(payload, require_confirmation=True),
                            timeout=GENERATE_TIMEOUT)
        except ConsoleError as e:
            return self._err(e)
        if not (isinstance(sheet, dict) and sheet.get("quote_id") and isinstance(sheet.get("estimate"), dict)):
            out = dict(sheet) if isinstance(sheet, dict) else {"data": sheet}
            return self._json(502, dict(out, error="拿不到報價，沒有送出"))
        qid = str(sheet["quote_id"])
        pts = sheet["estimate"].get("points")
        with st.lock:
            st.quotes[qid] = {"open_ended": True, "status": "quoted", "t": time.monotonic()}

        def cancel():
            with st.lock:
                q = st.quotes.get(qid)
                if q:
                    q["status"] = "cancelled"
            try:
                st.call("/videos/generations", payload={"quote_id": qid, "confirm": False},
                        timeout=min(GENERATE_TIMEOUT, CONFIRM_BUDGET))
            except ConsoleError as e:            # 取消失敗：報價照期限過期，不扣錢
                sys.stderr.write("[video-edit] 取消報價失敗 %s：%s\n" % (qid, e.code))
        try:
            cap = video_edit.cap_for(pts, max_points, quoted)
            points = video_edit.check_cap(pts, cap)
        except video_edit.EditError as e:
            cancel()
            return self._json(e.code, {"error": e.msg, "points": str(pts) if pts is not None else None,
                                       "edit": info, "sent": False})
        out = {"edit": info, "points": str(points), "cap_points": str(cap), "payer": "own_key"}
        if body.get("quote_only"):
            cancel()
            return self._json(200, dict(out, quoted=True))
        card = None
        if not self._human():
            # Agent（MCP、主迴圈）：送出前先過使用者設定頁的單支／每日硬上限（安全審查 12-07，網頁版同一支）
            try:
                # 本機只有自己的金鑰：上游照實際收，cap 夾不住結算 → 標 open_ended（設了上限就保證不了、擋下；沒設照舊送）
                card, stop = st.db.run(lambda c, u: approvals.direct_cap_gate(
                    c, u, qid, "own_key", cap, info, require_limits=approvals.cards_on(), open_ended=True))
            except Exception as e:                # noqa: BLE001 —— 判不了上限就不送
                sys.stderr.write("[video-edit] 上限判不了 %s：%s\n" % (qid, type(e).__name__))
                card, stop = None, (503, "改片暫時不能用，請稍後再試")
            if stop:
                cancel()
                return self._json(stop[0], dict(out, error=stop[1], direct=True, sent=False))
        sent = {}

        def capture(code, obj, set_cookie=None):
            sent["code"], sent["obj"] = code, obj
        self._json = capture
        self._via_card = card is not None         # 上限已經在 direct_cap_gate 判過：卡片不擋這一次確認
        try:
            self._confirm(qid, True)
        finally:
            del self._json
            self._via_card = False
        r = sent.get("obj") if isinstance(sent.get("obj"), dict) else {"data": sent.get("obj")}
        code = sent.get("code", 500)
        if card is not None:
            try:
                ok = 200 <= code < 300
                st.db.run(lambda c, u: approvals.mark_result(
                    c, u, card["id"], job_id=r.get("id") if ok else None,
                    error=None if ok else (r.get("error") or "HTTP %s" % code)))
            except Exception as e:                # noqa: BLE001
                sys.stderr.write("[video-edit] 卡片結果記不下來 %s：%s\n" % (qid, type(e).__name__))
        return self._json(code, dict(r, **out))

    def _confirm(self, qid, confirm):
        st = self.state
        if not QID.match(qid):
            return self._json(400, {"error": "quote_id 不合法"})
        if confirm and not getattr(self, "_via_card", False):
            try:
                carded = st.db.run(lambda c, u: approvals.by_quote(c, u, qid)) is not None
            except Exception:                    # noqa: BLE001
                carded = False
            if carded:
                return self._json(409, {"error": "這張報價有核准卡：在卡片上按核准之後用 submit_approved 送出"})
        with st.lock:
            q = st.quotes.get(qid)
        if q is None:
            q = self._restore_quote(qid)
        with st.lock:
            q = st.quotes.get(qid) or q
            if q is None:
                return self._json(409, {"error": "找不到這張報價，請重新報價"})
            if q["status"] != "quoted":
                return self._json(409, {"error": "這張報價已經送出過了，不能再送一次"})
            q["status"] = "sent" if confirm else "cancelled"
        try:
            r = st.call("/videos/generations", payload={"quote_id": qid, "confirm": confirm},
                        timeout=min(GENERATE_TIMEOUT, CONFIRM_BUDGET))
        except ConsoleError as e:
            if not e.timed_out and confirm and e.code >= 400:
                with st.lock:                     # 上游明確拒絕：可以再確認一次
                    q["status"] = "quoted"
            return self._err(e)
        if not confirm:
            return self._json(200, r)
        out = dict(r) if isinstance(r, dict) else {"data": r}
        out.update(payer="own_key", provider=out.pop("_source", None) or "appletoken")
        self._record_charge(out.get("id"), qid)
        self._auto_take(out.get("id"), qid)              # STUDIO_AUTO_TAKES 預設 off＝什麼都不做
        return self._json(200, out)

    def _record_charge(self, job_id, qid):
        """送出成功的影片記一筆（對帳用）：job id、報價、上游報價金額（取自 local_quotes）。寫不進去只略過，不影響送件。"""
        if not (isinstance(job_id, str) and JOB_ID_OK.match(job_id)):
            return

        def put(c, _u):
            with c.cursor() as cur:
                cur.execute("SELECT upstream_cost FROM local_quotes WHERE quote_id = %s", (qid,))
                row = cur.fetchone()
                cur.execute("INSERT INTO local_charges (job_id, quote_id, upstream_cost) VALUES (%s, %s, %s) "
                            "ON CONFLICT (job_id) DO NOTHING", (job_id, qid, row[0] if row else None))
        try:
            self.state.db.run(put)
        except Exception as e:                          # noqa: BLE001
            sys.stderr.write("[charges] record_failed %s\n" % type(e).__name__)

    def _charges(self, ids):
        """/api/charges 的本機版：這幾件花了多少。只有自己的金鑰，所以 payer 一律 own_key、沒有點數（points 等欄位是 None，
        畫面照 own_key 顯示「—」）；upstream_cost 是送出時的上游報價。送過核准卡的件，狀態照卡片（failed＝沒送成）。"""
        if not ids:
            return {}
        marks = ",".join(["%s"] * len(ids))

        def get(c, _u):
            with c.cursor() as cur:
                cur.execute("SELECT job_id, upstream_cost FROM local_charges WHERE job_id IN (%s)" % marks, tuple(ids))
                rows = {r[0]: r[1] for r in cur.fetchall()}
                cur.execute("SELECT job_id, status FROM approval_cards WHERE job_id IN (%s)" % marks, tuple(ids))
                cards = {r[0]: r[1] for r in cur.fetchall()}
            return rows, cards
        rows, cards = self.state.db.run(get)
        out = {}
        for j in ids:
            if j not in rows and j not in cards:
                continue
            st = {"failed": "released", "rejected": "released", "expired": "released"}.get(cards.get(j), "charged")
            out[j] = {"points": None, "status": st, "payer": "own_key", "upstream_cost": rows.get(j),
                      "reserved": None, "hold_status": None, "charged": None, "refunded": None}
        return out

    def _auto_take(self, job_id, qid):
        """人送的件送出後自動記一支 take（網頁版 _auto_take 同一套）。Agent 的請求（含主迴圈）不建：它們自己記，
        搶先建了會拿回這支、shot_key 不是它的；主迴圈的件再照 agent_runs 判斷一次。例外一律吞掉。"""
        m = gen_retry.auto_mode()
        if m == "off" or not isinstance(job_id, str) or not job_id:
            return
        if not self._human():
            gen_retry.log("auto_take skipped:agent", job_id)
            return
        st = self.state
        try:
            card = st.db.run(lambda c, u: approvals.by_quote(c, u, qid))
            cid = (card or {}).get("id")
            if st.agent_loop_owns({"job_id": job_id, "approval_id": cid}):
                gen_retry.log("auto_take skipped:agent_loop", job_id)
                return
            r = st.db.run(lambda c, u: gen_retry.auto_take(c, u, job_id, cid, None, apply=(m == "on")))
        except Exception as e:                          # noqa: BLE001
            gen_retry.log("auto_take error", type(e).__name__)
            return
        gen_retry.log("auto_take " + " ".join("%s=%s" % kv for kv in sorted(r.items())), job_id)

    # ── 核准卡（P1；approvals.py 與正式站共用，本機的擁有者就是這台機器的使用者）──
    def _restore_quote(self, qid):
        def get(c, u):
            with c.cursor() as cur:
                cur.execute("SELECT payload FROM local_quotes WHERE quote_id = %s", (qid,))
                return cur.fetchone()
        try:
            row = self.state.db.run(get)
        except Exception:                        # noqa: BLE001
            row = None
        if not row:
            return None
        pl = row[0] if isinstance(row[0], dict) else {}
        q = {"open_ended": bool(pl.get("open_ended")), "status": "quoted", "t": time.monotonic()}
        with self.state.lock:
            self.state.quotes.setdefault(qid, q)
        return q

    def _prov_summary(self, src):
        """模組那一家的件，卡片 summary 記下是哪一家（P4）；AppleToken 的件什麼都不加。"""
        if not src or src == provider_registry.DEFAULT:
            return {}
        p = self.state.providers().get(src)
        return {"provider": src, "provider_label": getattr(p, "label", None) or src}

    def _pub(self, card, link=None):
        """approvals.public 的本機包裝（plan api_fe38d0 P4）：模組那一家的件寫「你自己的 <那一家> 額度」、金額單位是美元。
        approvals.public 本身一字不改（網頁那條也用它，tests/test_provider_route 守著）。"""
        out = approvals.public(card, link)
        lab = (card.get("summary") or {}).get("provider_label") if isinstance(card, dict) else None
        if lab and card.get("payer") == "own_key":
            pt = "你自己的 %s 額度" % lab
            out.update(payer_text=pt, unit="美元",
                       text=out["text"].replace("付款方：" + approvals.payer_text("own_key"), "付款方：" + pt, 1)
                                       .replace(" AppleToken 額度", " 美元", 1))
        return out

    def _card_link(self, cid):
        return "iamdirector://approve/%s" % cid

    def _decide_card(self, c, u, card):
        """建卡之後：Agent 的卡在 Agent 直送（mcp_direct=on）時當場判定，其餘照舊走預先授權（try_auto）。
        → 卡片（dict）；直送被拒時多一欄 _direct_stop＝(code, 原因)，呼叫端照原話回錯誤。"""
        # 使用者 11-28：沒有核准卡（STUDIO_APPROVAL_CARDS 沒開）時誰建的卡都當場直送（範本報價、品管重抽也算）
        if not approvals.cards_on() or (not self._human() and self.state.mcp_direct_on()):
            got, stop = approvals.try_direct(c, u, card, require_limits=approvals.cards_on())
            return dict(got, _direct_stop=stop) if stop else dict(got, _direct=True)
        return approvals.try_auto(c, u, card) or approvals.get(c, u, card["id"])

    def _card_public(self, card):
        out = dict(self._pub(card, self._card_link(card["id"])), enabled=True)
        if card.get("_direct_stop"):
            out["direct_stop"] = list(card["_direct_stop"])
        elif card.get("_direct"):
            out["direct"] = True
        return out

    def _direct_refused(self, card):
        """Agent 直送被拒（沒設上限 409／超過上限 402）：照原話回錯誤（已寫出回應），不留卡等人。→ True＝已回應。"""
        stop = (card or {}).get("direct_stop") if isinstance(card, dict) else None
        if not stop:
            return False
        self._json(stop[0], {"error": stop[1], "direct": True,
                             "approval": {k: v for k, v in card.items() if k != "direct_stop"}})
        return True

    def _card_for_quote(self, qid, cost, open_ended, body, sheet, src=None):
        # 卡片 24 小時有效、跟上游報價脫鉤（035）：payload 記在卡上，送出時報價過期就重新報價（_approval_requote）
        charge = {"id": None, "quote_ref": qid, "kind": "video", "payer": "own_key", "points": None, "upstream_cost": cost}
        summ = dict(approvals.summary_of(body), **({"open_ended": True} if open_ended else {}), **self._prov_summary(src))
        pl, q_exp = approvals.payload_for_card(body), approvals.quote_expiry(sheet)
        try:
            def go(c, u):
                card = approvals.create(c, user_id=u, charge=charge, summary=summ, payload=pl, quote_expires_at=q_exp)
                # 預先授權（預設關）：開著而且在上限內就自動核准；沒開或超過照舊 pending（Agent 直送另見 _decide_card）
                return self._decide_card(c, u, card)
            card = self.state.db.run(go)
        except Exception as e:                   # noqa: BLE001
            return {"enabled": False, "error": "核准卡建不起來（%s），請重新報價" % type(e).__name__}
        return self._card_public(card)

    # ── Agent 範圍 full（M2）：分鏡／配音配樂／生圖／驗片也走核准卡 ──
    def _agent_card(self, kind, ref, cost, ttl, summary):
        """跟 _card_for_quote 同一套（預先授權開著而且在上限內就自動核准），只是 kind 不是 video、沒有 payload
        （不重新報價：報價在記憶體裡，卡片的期限跟著報價，過期就要重新報價）。"""
        charge = {"id": None, "quote_ref": ref, "kind": kind, "payer": "own_key", "points": None, "upstream_cost": cost}
        exp = datetime.datetime.now(datetime.timezone.utc) + datetime.timedelta(seconds=ttl)
        summ = {k: v for k, v in (summary or {}).items() if v not in (None, "")}
        try:
            def go(c, u):
                card = approvals.create(c, user_id=u, charge=charge, summary=summ, expires_at=exp)
                return self._decide_card(c, u, card)
            card = self.state.db.run(go)
        except Exception as e:                   # noqa: BLE001
            return {"enabled": False, "error": "核准卡建不起來（%s），請重新報價" % type(e).__name__}
        return self._card_public(card)

    def _spend_hold(self, kind, body, cost=None, summary=None):
        """圖片與驗片沒有報價那一趟：Agent 打下去只把請求記在記憶體、建一張卡，不送上游。"""
        st = self.state
        routed = st.routed_elsewhere("/%ss/generations" % kind, body)
        if not st.key() and not routed:
            return self._json(409, NO_KEY)
        src = None
        if routed and cost is None:              # P4：模組那一家先報價（美元），讓使用者設的上限照常算；報不出價就不建卡
            try:
                q = st.call("/quote", payload=body)
            except ConsoleError as e:
                return self._err(e)
            src, cost = q.get("_source"), (q.get("estimate") or {}).get("usd")
        ref = "sp_" + secrets.token_hex(12)
        with st.lock:
            now = time.monotonic()
            for k in [k for k, v in st.spend.items() if now - v["t"] > SPEND_TTL]:
                st.spend.pop(k, None)
            st.spend[ref] = {"kind": kind, "body": body, "t": now, "status": "quoted"}
        summ = dict(summary or {"model": body.get("model"), "prompt": str(body.get("prompt") or "")[:280],
                                "n": body.get("n")}, **self._prov_summary(src))
        card = self._agent_card(kind, ref, cost, SPEND_TTL, summ)
        if self._direct_refused(card):
            with st.lock:
                st.spend.pop(ref, None)
            return None
        out = {"object": "%s.confirmation" % kind, "status": "needs_confirmation", "quote_id": ref,
               "kind": kind, "payer": "own_key", "expires_in": SPEND_TTL,
               "estimate": {"upstream_cost": str(cost) if cost is not None else None},
               "approval": card,
               "note": "要使用者核准這張卡（或在預先授權上限內），再用 submit_approved 送出"}
        if card.get("direct"):
            out["direct"] = True
            out["note"] = "Agent 直送：已核准（只有你設的上限會擋），直接用 submit_approved 送出"
        return self._json(200, out)

    def _spend_run(self, ref, kind):
        st = self.state
        with st.lock:
            got = st.spend.get(ref)
            if got is None or got["kind"] != kind or time.monotonic() - got["t"] > SPEND_TTL:
                return self._json(409, {"error": "找不到這張請求（或它已逾時、App 重開過），請重新報價"})
            if got["status"] != "quoted":
                return self._json(409, {"error": "這張請求已經送出過了，不能再送一次"})
            got["status"] = "sent"
        body = got["body"]
        if kind == "image":
            return self._image_generate(body)
        if kind == "cast_image":
            return self._cast_image(body)
        return self._qc_send(body)

    def _qc_frames(self, jid):
        """伺服器取格（M2）：成片的 15%／50%／90% 三格，最長邊 512 的 JPEG。回 (frames, None) 或 (None, 原因代碼)。"""
        st = self.state
        if not (st.ffmpeg and st.ffprobe):
            return None, "no_ffmpeg"
        try:
            path = os.path.join(st.media, self._cache_job(jid))
        except ConsoleError:
            return None, "no_video"
        env = st.openh264_env()
        try:
            r = subprocess.run([st.ffprobe, "-v", "error", "-show_entries", "format=duration", "-of", "json", path],
                               capture_output=True, timeout=60, env=env, stdin=subprocess.DEVNULL)
            dur = float((json.loads(r.stdout or b"{}").get("format") or {}).get("duration") or 0)
        except (OSError, ValueError, TypeError, subprocess.SubprocessError):
            dur = 0
        if dur <= 0:
            return None, "no_duration"
        frames = []
        for t in (0.15, 0.5, 0.9):
            try:
                r = subprocess.run([st.ffmpeg, "-nostdin", "-loglevel", "error", "-ss", "%.3f" % (dur * t), "-i", path,
                                    "-frames:v", "1", "-vf", "scale=512:512:force_original_aspect_ratio=decrease",
                                    "-q:v", "5", "-f", "image2pipe", "-vcodec", "mjpeg", "-"],
                                   capture_output=True, timeout=60, env=env, stdin=subprocess.DEVNULL)
            except (OSError, subprocess.SubprocessError):
                return None, "ffmpeg_failed"
            if r.returncode != 0 or not r.stdout:
                return None, "ffmpeg_failed"
            f = "data:image/jpeg;base64," + base64.b64encode(r.stdout).decode()
            if len(f) > qc.MAX_FRAME_BYTES:
                return None, "frame_too_big"
            frames.append(f)
        return frames, None

    def _qc(self, body):
        """本機驗片（M2，只在 Agent 範圍 full 時有這一支）：付款方只有自己的金鑰。沒給 frames 就由這裡取格；
        取不到 → 回原本「frames 要 1～4 格」的錯誤（qc.check_request 的那一句），多一欄 frames_auto 寫原因代碼。"""
        body = dict(body) if isinstance(body, dict) else {}
        auto = None
        if "frames" not in body and isinstance(body.get("job"), str) and qc.JOB.match(body["job"]):
            frames, why = self._qc_frames(body["job"])
            if frames:
                body["frames"], auto = frames, "ok"
            else:
                sys.stderr.write("[qc] frames_auto=%s\n" % why)
                auto = why
        try:
            job, frames, expect = qc.check_request(body)
            cuts = qc.allow_cuts_of(body)
            count = qc.count_of(body)           # M3：數動物（沒帶＝跟以前一字不差）
        except qc.QCError as e:
            out = {"error": e.message}
            if auto:
                out["frames_auto"] = auto
            return self._json(e.code, out)
        send = {"job": job, "frames": frames, "expect": expect, "allow_cuts": cuts}
        if count:
            send["count"] = count
        if not self._human() and not getattr(self, "_via_card", False):
            cap = None
            try:
                listing, _ = self.state.models_cached()
                cap = qc.price_cap(qc.find_entry(listing, qc.MODEL), len(frames))
            except ConsoleError:
                pass
            return self._spend_hold("qc", send, cap, {"model": qc.MODEL, "prompt": "驗片 %s（%d 格）" % (job, len(frames)),
                                                      "frames": len(frames)})
        return self._qc_send(send)

    def _qc_rate(self, body):
        try:
            job, score, tags, comment = qc.check_rating(body)
        except qc.QCError as e:
            return self._json(e.code, {"error": e.message})
        send = {"request_id": job, "score": score, "tags": list(tags or [])}
        if comment:
            send["comment"] = comment
        try:
            got = self.state.call("/ratings", payload=send)
        except ConsoleError as e:
            return self._err(e)
        return self._json(200, {"job": job, "payer": "own_key", "rating": got})

    def _qc_send(self, send):
        st = self.state
        if not st.key():
            return self._json(409, NO_KEY)
        try:
            resp = st.call("/chat/completions", payload=qc.chat_payload(send["frames"], send["expect"],
                                                                        allow_cuts=send["allow_cuts"],
                                                                        count=send.get("count")),
                           timeout=GENERATE_TIMEOUT)
        except ConsoleError as e:
            return self._err(e, payer="own_key")
        v = qc.check_count(qc.parse_verdict(resp), send.get("count"))
        out = {"job": send["job"], "payer": "own_key", "model": qc.MODEL, "verdict": v}
        if v.get("ok"):
            out["rating"] = qc.to_rating(v)
        usage = resp.get("usage") if isinstance(resp, dict) and isinstance(resp.get("usage"), dict) else None
        if usage:
            out["usage"] = {k: usage.get(k) for k in ("prompt_tokens", "completion_tokens", "total_tokens")}
        actual = qc.charged_of(resp)
        if actual is not None:
            out["upstream_cost"] = str(actual)
        retry = self._qc_retry_hook(send["job"], v)          # fb1-gen #4：GEN_RETRY_QC 預設 off＝一字不差
        if retry is not None:
            out["retry"] = retry
        return self._json(200, out)

    def _takes(self, method, path, body, q):
        """每鏡候選與定稿、長片接力（M3）：網頁版同一份分派（takes.handle）。本機的表開庫時就建好，一定可用。"""
        picker = "human" if self._human() else "agent"
        code, out = self.state.db.run(lambda c, u: takes.handle(c, u, method, path, body, q, picker))
        return self._json(code, out)

    # ── 導演控制的預覽送出句：組句只有 filming/dir_controls 一份，畫面不另抄 ──
    def _dirctl_preview(self, body):
        if os.environ.get("STUDIO_LOCAL_DIRCTL", "on") == "off":
            return self._json(501, {"error": DIRCTL_OFF})
        import shot_controls                      # 組句在 shot_controls（網頁版共用同一份）；不打上游、不花錢
        return self._json(*shot_controls.dirctl_preview(body))

    # ── 導演控制給 Agent 用（dirctl-mcp）──
    def _dirctl_catalog_full(self, base):
        from filming import dir_controls as D      # 只在 Agent 要完整選項表時載入
        base = dict(base, director={
            "sizes": dict(D.SIZE_IDS), "angles": dict(D.ANGLES), "xs": dict(D.XS), "depths": dict(D.DEPTHS),
            "facings": dict(D.FACINGS), "rigs": {k: list(v) for k, v in D.RIG_SIZES.items()},
            "limits": {"name": D.MAX_NAME, "note": D.MAX_NOTE, "notes": D.MAX_NOTES, "actors": D.MAX_ACTORS,
                       "prompt": D.MAX_PROMPT},
            "dc_keys": list(DC_KEYS), "blocking_keys": list(DC_BLOCK_KEYS)})
        return self._json(200, base)

    def _shot_dirctl(self, body):
        """寫一鏡的 dc（作品那一格分鏡 sb_<專案>）：讀、驗、改、寫在同一個交易。dc=None 清掉；undo 換回 dc_prev。"""
        from filming import dir_controls as D
        import shot_controls
        body = body if isinstance(body, dict) else {}
        pid, shot = body.get("project_id"), body.get("shot")
        undo = body.get("undo") is True
        if not undo and "dc" not in body:
            return self._json(400, {"error": "要給 dc（物件，或 null＝清掉），或 undo: true"})
        new = body.get("dc")
        if not undo and new is not None:
            try:
                new = dict(dc_clean(new), by="agent")     # 經這支寫進來的就是 Agent 寫的，不收呼叫端自稱
                D.check(dc_desc(new))                  # 跟送件時組句同一道驗證
                shot_controls.check(dc_controls(new))
            except (ValueError, shot_controls.ControlsError) as e:
                return self._json(400, {"error": "dc 不合法：%s" % e})

        def tx(conn, uid):
            studio_store._check_pid(pid)
            key = studio_store.board_key(pid)
            board = studio_store.kv_get(conn, uid, key).get("value")
            if not isinstance(board, list) or not board:
                raise studio_store.StoreError(404, "not_found", "找不到這部作品的分鏡")
            idx = _shot_index(board, shot)
            if idx is None:
                raise studio_store.StoreError(404, "no_shot", "這部作品沒有這一鏡（shot 用 1 起算的第幾鏡，或 sid）")
            sh = dict(board[idx])
            prev = sh.get("dc")
            nxt = sh.get("dc_prev") if undo else new
            sh.pop("dc", None)
            sh.pop("dc_prev", None)
            if nxt:
                sh["dc"] = nxt
            if prev:
                sh["dc_prev"] = prev
            board = list(board)
            board[idx] = sh
            studio_store.kv_put(conn, uid, key, board)
            return {"key": key, "shot": idx + 1, "sid": sh.get("sid"), "dc": sh.get("dc"), "prev": prev}
        try:
            out = self.state.db.run(tx)
        except studio_store.StoreError as e:
            return self._json(e.code, e.body)
        out["rev"] = self.state.bump_dirctl(out["key"], out.get("sid"))
        out["note"] = "已寫入這一鏡；送件時有 dc 就帶（跟畫面開關無關）。開著的導演台幾秒內自動重讀這一格"
        return self._json(200, out)

    def _shot_blocking(self, body):
        """一鏡的 3D 預演站位 → blocking 草稿（不寫入）。回 {shot, sid, scene_key, t, blocking, notes, dc, prev[, error]}：
        dc＝原本的 dc＋合併後的 blocking（mergeBlocking 同一份規則；不含 by），照 shot-dirctl 同一道驗證；不合法時 dc 是 null、error 說原因。"""
        if not blocking_sync_on():
            return self._json(501, {"error": BLOCKING_SYNC_OFF})
        from filming import dir_controls as D, previs_blocking as PB
        import shot_controls
        body = body if isinstance(body, dict) else {}
        pid, shot, t = body.get("project_id"), body.get("shot"), body.get("t", 0)
        if isinstance(t, bool) or not isinstance(t, (int, float)) or not 0 <= t <= 30:
            return self._json(400, {"error": "t 是第幾秒（0–30）"})

        def tx(conn, uid):
            studio_store._check_pid(pid)
            board = studio_store.kv_get(conn, uid, studio_store.board_key(pid)).get("value")
            if not isinstance(board, list) or not board:
                raise studio_store.StoreError(404, "not_found", "找不到這部作品的分鏡")
            idx = _shot_index(board, shot)
            if idx is None:
                raise studio_store.StoreError(404, "no_shot", "這部作品沒有這一鏡（shot 用 1 起算的第幾鏡，或 sid）")
            sh = board[idx] if isinstance(board[idx], dict) else {}
            key, legacy = previs_keys(pid, sh.get("sid"))
            scene = studio_store.kv_get(conn, uid, key).get("value") if key else None
            if not isinstance(scene, dict):
                old = studio_store.kv_get(conn, uid, legacy).get("value")
                scene = old.get(sh.get("sid")) if isinstance(old, dict) and sh.get("sid") else None
                key = legacy if isinstance(scene, dict) else key
            return idx, sh, key, scene
        try:
            idx, sh, key, scene = self.state.db.run(tx)
        except studio_store.StoreError as e:
            return self._json(e.code, e.body)
        if not isinstance(scene, dict):
            return self._json(404, {"error": "這一鏡還沒有 3D 預演場景（先在畫面上開 3D 預演擺好人偶）", "sid": sh.get("sid")})
        res = PB.blocking_from_scene(scene, t)
        prev = sh.get("dc") if isinstance(sh.get("dc"), dict) else None
        out = {"shot": idx + 1, "sid": sh.get("sid"), "scene_key": key, "t": t, "blocking": res["blocking"],
               "notes": res["notes"], "dc": None, "prev": prev}
        if not res["blocking"]:
            out["error"] = "預演裡沒有看得到、有名字的人偶" + ("：" + "、".join(res["notes"]) if res["notes"] else "")
            return self._json(200, out)
        dc = {k: v for k, v in (prev or {}).items() if k != "by"}
        dc["blocking"] = PB.merge((prev or {}).get("blocking"), PB.flat(res["blocking"]))
        try:
            dc = dc_clean(dc)
            D.check(dc_desc(dc))                       # 跟 shot-dirctl、送件時組句同一道驗證
            shot_controls.check(dc_controls(dc))
        except (ValueError, shot_controls.ControlsError) as e:
            out["error"] = "合併後的導演控制不合法：%s" % e
            return self._json(200, out)
        out["dc"] = dc
        return self._json(200, out)

    def _previs_from_dc(self, body):
        """一鏡的 dc → 3D 預演的初始場景。算法在 shot_controls.previs_from_dc（網頁版共用同一份）。"""
        import shot_controls
        return self._json(*shot_controls.previs_from_dc(body))

    def _board_merge(self, key, value, meta):
        """畫面存整份分鏡時，Agent 在畫面上次同步之後寫過 dc 的那幾鏡逐鏡合併（dirctl-mcp）。
        回 False＝沒有競態（還沒回應，呼叫端照原本的寫法存）；True＝已經合併並回應。

        meta＝{rev: 畫面讀到的 rev, touched: [人在那之後改過 dc 的 sid]}。
          人沒動那一鏡的 dc → 留伺服器上 Agent 寫的 dc（與 dc_prev）
          人也改了同一鏡     → 以人為準，Agent 那份存進 dc_prev"""
        st = self.state
        sent = meta.get("rev")
        touched = {x for x in (meta.get("touched") or []) if isinstance(x, str)}
        with st.dirctl_lock:
            cur = st.dirctl_revs.get(key, 0)
            written = dict(st.dirctl_writes.get(key) or {})
        if not isinstance(sent, int) or isinstance(sent, bool) or sent >= cur:
            return False
        late = {sid for sid, r in written.items() if r > sent}

        def tx(conn, uid):
            srv = studio_store.kv_get(conn, uid, key).get("value")
            # 逐鏡合併的核心在 studio_store.merge_shots（網頁版存分鏡也用同一份）
            out, merged = studio_store.merge_shots(value, srv, late, touched, studio_store.DC_FIELDS, studio_store.DC_PREV)
            r = studio_store.kv_put(conn, uid, key, out)
            return {"ok": True, "bytes": r["bytes"], "rev": cur, "merged": merged}
        try:
            self._json(200, st.db.run(tx))
        except studio_store.StoreError as e:
            self._json(e.code, e.body)
        return True

    # ── 3D 預演的機位：算法只有 filming/camera_rigs 一份，編輯器不另抄 ──
    def _previs_rig(self, body):
        if os.environ.get("STUDIO_LOCAL_PREVIS_RIG", "on") == "off":
            return self._json(501, {"error": PREVIS_RIG_OFF})
        import shot_controls                      # 純計算在 shot_controls（網頁版共用同一份）
        return self._json(*shot_controls.previs_rig(body))

    # ── 3D 預演整個場景下載成 .glb（A4）：組檔只有 filming/scene_glb 一份 ──
    def _previs_glb(self, body):
        if os.environ.get("STUDIO_PREVIS_GLB", "off").strip().lower() != "on":
            return self._json(501, {"error": PREVIS_GLB_OFF})
        from filming import scene_glb               # 驗場景與組檔：網頁版同一份（scene_glb.respond）
        code, out = scene_glb.respond(body)
        if code != 200:
            return self._json(code, out)
        return self._send(200, out, "model/gltf-binary", {"Content-Disposition": 'attachment; filename="previs.glb"'})

    # ── Filming Agent 主迴圈（第三期）：開關關著不 import agent_exec／filming ──
    def _uiprofiles(self, method, body, query):
        st = self.state
        if not st.uiprofiles_on():
            return self._json(501, {"error": UI_PROFILES_OFF})
        import ui_profiles                       # 只在開著的時候載入（它再載入 filming）
        code, out = ui_profiles.handle(method, body, who="human" if self._human() else "agent", data_dir=st.data_dir,
                                       put=lambda k, v: st.db.run(studio_store.kv_put, k, v),
                                       get=lambda k: st.db.run(studio_store.kv_get, k)["value"],
                                       query=query, onboarding=st.uiprofiles_onboarding())
        if code == 200 and (query or {}).get("catalog") and not approvals.cards_on() and isinstance(out, dict):
            # 使用者 11-28「不要用核准卡」：預設模式 ui_actions_list 的版面元件不列 approvals（同 ui_desc_components()；
            # 元件表本身不動，舊模式 STUDIO_APPROVAL_CARDS=on 照舊）
            lay = out.get("layout")
            if isinstance(lay, dict) and isinstance(lay.get("components"), list):
                out = dict(out, layout=dict(lay, components=[c for c in lay["components"] if c != "approvals"]))
        return self._json(code, out)

    def _agentloop(self, op, body):
        if not self.state.agentloop_on():
            return self._json(501, self.state._with_unreadable({"error": AGENT_LOOP_OFF}, "agent_loop.json"))
        return self._json(*self._agentloop_call(op, body))

    def _agentloop_call(self, op, body):
        code, out = self._agentloop_call0(op, body)
        if code == 200 and isinstance(out, dict):
            self._check_media(out.get("action"))
            if (out.get("summary") or {}).get("phase") == "done" and out.get("run"):
                self._film_sync_run(out)
        return code, out

    def _film_sync_run(self, out):
        """迴圈做完（phase＝done）就把定稿寫回主線；結果放在 out["mainline"]（面板看得到「有 N 鏡沒對上」）。
        出任何錯都不影響迴圈本身的回應。"""
        try:
            got = self._film_picks(out["run"])
            if got:
                sync = self._film_sync(got[0], got[2], got[1])
                if sync:
                    out["mainline"] = sync
        except Exception as e:                   # noqa: BLE001 — 寫回失敗只記下來
            out["mainline"] = {"synced": 0, "unmatched": 0, "error": "寫回主線失敗：%s" % e}

    def _check_media(self, act):
        """check 動作多帶 job_id 與本機檔案路徑（docs/agent-first-run.md #2：以前只給 take id，Agent 要繞 take_list → result）。
        取不到就不帶，不影響主迴圈。"""
        if not (isinstance(act, dict) and act.get("do") == "check" and isinstance(act.get("take"), str)):
            return
        try:
            t = self.state.db.run(lambda c, u: takes.get(c, u, act["take"]))
            job = (t or {}).get("job_id")
            if not (isinstance(job, str) and JOB_ID_OK.match(job)):
                return
            act["job_id"] = job
            act["path"] = self._media_named(self._cache_job(job))[0]     # 帶副檔名（同 result，#9）
        except Exception as e:                           # noqa: BLE001 —— 路徑只是方便，拿不到照常
            sys.stderr.write("[agent] check_media %s\n" % type(e).__name__)

    def _agentloop_call0(self, op, body):
        """主迴圈的一步 → (HTTP 狀態碼, JSON)，不寫回應（/api/local/agent/* 與 work_run 共用）。開關由呼叫端先檢查。
        plan／start 帶 model 時先逐鏡檢查秒數（_seconds_gate）。"""
        if op in ("plan", "start") and isinstance(body, dict) and isinstance(body.get("model"), str) and body["model"].strip():
            if op == "plan":
                code, out = self._agentloop_raw("plan", body)
                return (self._seconds_gate(body["model"].strip(), out) if code == 200 else (code, out))
            code, out = self._agentloop_raw("plan", {k: v for k, v in body.items() if k not in ("payload_extra", "shot_frames")})
            if code == 200:
                code2, gated = self._seconds_gate(body["model"].strip(), out)
                if code2 != 200:
                    return code2, gated
                body, made = self._agent_project(body)
                code, out = self._agentloop_raw("start", body)
                if code == 200 and made:
                    out = dict(out, project_id=made, project_created=True)
                if code == 200 and gated.get("seconds_warning"):
                    out = dict(out, seconds_rule=gated["seconds_rule"], seconds_warning=gated["seconds_warning"])
                return code, out
            return code, out
        return self._agentloop_raw(op, body)

    def _agent_project(self, body):
        """開拍沒帶 project_id → 自動建一部作品（名字取需求的前 30 字），take 才記得進作品、交片預覽才讀得到
        （docs/agent-first-run.md #1：照文件範例沒帶 project_id，交片預覽是空的）。→ (body, 新作品 id 或 None)。建不起來照舊開拍。"""
        if isinstance(body.get("project_id"), str) and body["project_id"].strip():
            return body, None
        stamp = datetime.datetime.now().strftime("%m-%d %H:%M:%S")      # 同一句需求再拍一次不撞名（作品名稱不准重複）
        name = "Agent 拍片：%s（%s）" % (str(body.get("request") or "").strip()[:30] or "未命名", stamp)
        try:
            got = self.state.db.run(studio_store.create_project, name)
        except studio_store.StoreError as e:
            sys.stderr.write("[agent] project_create_failed %s\n" % type(e).__name__)
            return body, None
        pid = (got or {}).get("id") if isinstance(got, dict) else None
        return (dict(body, project_id=pid), pid) if pid else (body, None)

    def _seconds_gate(self, model, planned):
        """規劃出來的每一鏡秒數 × 這個模型收的秒數（studio_tools.check_seconds：目錄快取優先、不打上游，退回 DURATION_RULES）。
        不收 → 400「第 N 鏡 X 秒：…」＋seconds_rule；規則只是 table-default（查不到這個模型）→ 照常、附 seconds_warning。"""
        cons = self.state.model_constraints(model)
        bad, rule = [], None
        for i, seg in enumerate(planned.get("segments") or [], 1):
            why, rule = studio_tools.check_seconds(model, seg.get("seconds"), cons)
            if why:
                bad.append("第 %d 鏡 %g 秒：%s" % (i, float(seg["seconds"]), why))
        rule = rule or studio_tools.seconds_rule(model, cons)
        if bad:
            return 400, {"error": "；".join(bad), "seconds_rule": rule}
        out = dict(planned, seconds_rule=rule)
        if rule["source"] == "table-default":
            out["seconds_warning"] = "目錄裡讀不到 %s 收幾秒，先照一般的 4–15 秒；送件時上游會再檢查一次" % model
        return 200, out

    def _agentloop_raw(self, op, body):
        st = self.state
        import agent_exec                        # 只在開著的時候載入（它再載入 filming）
        cli = os.path.join(ROOT, "cli")          # model_caps 跟 /mcp 工具表同一份（桌面版已打包，只用標準庫）
        if cli not in sys.path:
            sys.path.insert(0, cli)
        from appletoken.core import model_caps
        try:
            vid_of = lambda job: os.path.join(st.media, self._cache_job(job))   # noqa: E731
            code, out = agent_exec.handle(op, body if isinstance(body, dict) else {}, data_dir=st.data_dir,
                                          env=film_settings.effective_env(st.data_dir),
                                          port=self.port, secret=st.agent_loop, caps_of=model_caps.caps,
                                          frames=model_caps.frames_payload, ffmpeg=st.ffmpeg, video_of=vid_of,
                                          relay=(lambda take: frame_relay(st, vid_of, take)) if st.frame_relay_on() else None,
                                          auto_qc=st.agent_qc_on(), seam=lambda prev, job: seam_ssim(st, vid_of, prev, job),
                                          upload=lambda path, name: blockout_upload(st, path, name))
        except agent_exec.fexec.ExecutorError as e:
            return 502, {"error": str(e).replace(st.agent_loop, "…")}
        return code, out

    # ── work_run：從一部作品一路拍到成片（主迴圈的便利入口；狀態機就是主迴圈，不另寫一份）──
    WORK_RUN_STEPS = 6                       # 一次呼叫最多往下跑幾步就回應（每一步最多輪詢一次），不讓 MCP 呼叫卡太久

    def _work_run(self, body):
        st = self.state
        if not st.agentloop_on():
            return self._json(501, self.state._with_unreadable({"error": AGENT_LOOP_OFF}, "agent_loop.json"))
        b = body if isinstance(body, dict) else {}
        bad = set(b) - {"project_id", "model", "run", "event", "decision"}
        if bad:
            return self._json(400, {"error": "work_run 不收這些欄位：%s" % "、".join(sorted(bad))})
        if b.get("run"):
            if b.get("project_id") or b.get("model"):
                return self._json(400, {"error": "續跑只帶 run（和 event 或 decision），不再帶 project_id／model"})
            if b.get("event") is not None and b.get("decision") is not None:
                return self._json(400, {"error": "event 與 decision 一次只給一個"})
            step = {k: b[k] for k in ("run", "event", "decision") if b.get(k) is not None}
            code, out = self._agentloop_call("step", step)
        else:
            start, why = self._work_start_body(b)
            if why:
                return self._json(*why)
            code, out = self._agentloop_call("start", start)
            if code == 400 and isinstance(out.get("error"), str):     # 主迴圈的分段驗證（秒數範圍…）：換成第幾鏡
                out = dict(out, error=re.sub(r"segments\[(\d+)\]", lambda m: "第 %d 鏡" % (int(m.group(1)) + 1), out["error"]))
        if code != 200:
            return self._json(code, out)
        for _ in range(self.WORK_RUN_STEPS):
            if (out.get("action") or {}).get("do") not in ("generate", "wait_refund", "wait_blockout"):
                break
            code, nxt = self._agentloop_call("step", {"run": out["run"]})
            if code != 200:
                return self._json(code, dict(nxt, run=out["run"]))
            out = nxt
        return self._json(200, self._work_reply(out))

    def _work_create_framed(self, name, shots, per):
        """create_work＋把每一鏡的首尾幀／參考圖以 sid 存在 work_frames.key(pid)（同一個交易）。回應多 frames（帶了幾鏡）。"""
        def go(c, u):
            out = studio_store.create_work(c, u, name, shots)
            board = studio_store.kv_get(c, u, out["board_key"]).get("value")
            got = work_frames.by_sid(board, per)
            studio_store.kv_put(c, u, work_frames.key(out["project_id"]), got)
            return dict(out, frames=len(got))
        try:
            return self._json(200, self.state.db.run(go))
        except studio_store.StoreError as e:
            return self._json(e.code, e.body)

    def _work_start_body(self, b):
        """作品 → 主迴圈 start 的 body。範本作品照 templates.build 組（model／解析度／比例／附加欄位都從範本來）；
        一般作品把分鏡轉成腳本，秒數先用 upstream.bad_seconds 擋（跟送件同一條），其餘交給主迴圈的分段驗證。
        → (body, None) 或 (None, (code, obj))。"""
        pid = b.get("project_id")
        if not isinstance(pid, str) or not pid:
            return None, (400, {"error": "要給 project_id（作品）或 run（續跑）"})
        try:
            work = self.state.db.run(lambda c, u: studio_store.work_get(c, u, pid))
        except studio_store.StoreError as e:
            return None, (e.code, e.body)
        name = work.get("name") or "作品"
        if work.get("template"):
            try:
                tp = templates.build(work["template"], work.get("fields") or {})
            except templates.TemplateError as e:
                return None, (e.code, {"error": e.msg})
            shot = tp["shot"]
            extra = {k: shot[k] for k in ("negative_prompt", "generate_audio") if shot.get(k) is not None}
            if work_frames.on():                         # 範本組好的首尾幀（frame_images／image_url）：以前在這裡被丟掉
                extra.update({k: shot[k] for k in work_frames.FRAME_KEYS if shot.get(k) is not None})
            return {"request": "拍「%s」" % name, "project_id": pid, "model": shot["model"],
                    "resolution": shot.get("resolution"), "aspect_ratio": shot.get("aspect_ratio"),
                    "input": {"version": 1, "segments": [{"prompt": shot["prompt"], "seconds": shot["seconds"]}]},
                    "payload_extra": extra}, None
        model = b.get("model")
        if not isinstance(model, str) or not model.strip():
            return None, (400, {"error": "這部作品不是範本作品：要給 model（模型 ref，例如 list_models 列出來的）"})
        shots = work.get("shots") or []
        if not shots:
            return None, (400, {"error": "這部作品還沒有分鏡"})
        segs = []
        for i, s in enumerate(shots, 1):
            if not str(s.get("prompt") or "").strip():
                return None, (400, {"error": "第 %d 鏡沒有提示詞" % i})
            if s.get("seconds") is None or upstream.bad_seconds({"seconds": s.get("seconds")}):
                return None, (400, {"error": "第 %d 鏡的秒數不對（%r）" % (i, s.get("seconds"))})
            segs.append({"prompt": s["prompt"], "seconds": s["seconds"]})
        out = {"request": "拍「%s」" % name, "project_id": pid, "model": model.strip(),
               "input": {"version": 1, "segments": segs}}
        if work_frames.on():                             # 每一鏡存的首尾幀／參考圖（以 sid 對應，搬過鏡也跟著那一鏡）
            try:
                stored = self.state.db.run(lambda c, u: studio_store.kv_get(c, u, work_frames.key(pid))).get("value")
            except studio_store.StoreError as e:
                return None, (e.code, e.body)
            frames = work_frames.for_run(shots, stored)
            if frames:
                out["shot_frames"] = frames
        return out, None

    def _work_reply(self, out):
        """主迴圈的回應 → 現在在哪（phase）、為什麼停（reason）、下一步（next）。done 時附交片預覽（既有的 _agent_film）。"""
        run, act = out.get("run"), out.get("action") or {}
        do = act.get("do")
        rep = {"run": run, "summary": out.get("summary"), "notes": out.get("notes") or []}
        if do == "done":
            code, film = self._capture(self._agent_film, run)
            rep.update(phase="done", next="拍完了：每一鏡的版本、定稿與接好的成片在 film（換定稿用 agent_pick）")
            rep["film"] = film if code == 200 else {"error": film.get("error")}
        elif do == "stopped":
            rep.update(phase="failed", reason="stopped", next="這一次拍片停了；要重來就用 project_id 再開一次")
        elif do == "check":
            rep.update({k: act[k] for k in ("job_id", "path") if act.get(k)})
            rep.update(phase="needs_check", reason="check", shot_key=act.get("shot_key"),
                       next="看這一鏡的片（take %s）之後回報：work_run(run, event={type:'checked', reports:[{block:'qc', ok:true／false, "
                            "defects:[…]}]})；或請使用者打開自動驗片" % act.get("take"))
        elif do == "ask":
            reason = act.get("reason")
            rep.update(phase="waiting_human", reason=reason, options=act.get("options"))
            if act.get("approve_url"):
                rep["approve_url"] = act["approve_url"]
            if reason == "card_pending":
                rep["next"] = "請使用者在 App 核准這張卡（approve_url）之後，再呼叫 work_run(run, decision='resume')"
            elif reason == "over_limit":
                rep["next"] = "Agent 直送被上限擋下：把原因（detail）原話轉給使用者，請他到設定調高上限，再 work_run(run, decision='resume')"
            elif reason == "retakes_exhausted":
                rep["next"] = "這一鏡重做用完了：work_run(run, decision='accept_best') 用最好的那一版，或 decision='stop'"
            else:
                rep["next"] = "照 options 回覆：work_run(run, decision=…)"
            rep["detail"] = act.get("detail")
        else:
            reason = {"wait_refund": "waiting_refund", "wait_blockout": "waiting_blockout"}.get(do, "generating")
            rep.update(phase="running", reason=reason, next="還在跑：過一會兒再呼叫 work_run(run) 繼續")
        return rep

    def _capture(self, fn, *args):
        """呼叫一支會寫回應的處理函式，攔下 (code, obj) 不寫出去（做完把外面那一層原樣放回）。"""
        sent = {}
        saved = self.__dict__.pop("_json", None)
        self._json = lambda code, obj, *a, **k: sent.update(code=code, obj=obj)
        try:
            fn(*args)
        finally:
            del self._json
            if saved is not None:
                self._json = saved
        return sent.get("code", 500), sent.get("obj") or {}

    def _approvals_run(self, fn):
        try:
            return self._json(200, self.state.db.run(fn))
        except approvals.ApprovalError as e:
            return self._json(e.code, {"error": e.message})

    def _approvals_get(self, cid, qref, status):
        def go(c, u):
            if cid or qref:
                card = approvals.get(c, u, cid) if cid else approvals.by_quote(c, u, qref)
                if not card:
                    raise approvals.ApprovalError(404, "找不到這張核准卡")
                card = approvals.try_auto(c, u, card) or card      # 預先授權開著時，之前建的 pending 卡也照上限自動核准
                return self._pub(card, self._card_link(card["id"]))
            if status and status not in approvals.STATUSES:
                raise approvals.ApprovalError(400, "status 不合法")
            items = approvals.reapply_auto(c, u, approvals.list_cards(c, u, status or None))
            return {"items": [self._pub(x, self._card_link(x["id"])) for x in items]}
        return self._approvals_run(go)

    def _approvals_batch_get(self, bid):
        def go(c, u):
            cards = approvals.batch_cards(c, u, bid)
            if not cards:
                raise approvals.ApprovalError(404, "找不到這一批")
            return approvals.batch_public(cards, self._card_link(bid), self._card_link)
        return self._approvals_run(go)

    def _approvals_limits(self, body):
        def go(c, u):
            lim = approvals.limits_set(c, u, body) if body is not None else approvals.limits_get(c, u)
            return dict(lim, used_today_points=approvals.fmt(approvals.used_today(c, u, "points")),
                        used_today_upstream=approvals.fmt(approvals.used_today(c, u, "upstream")),
                        auto_today_points=approvals.fmt(approvals.used_today_auto(c, u, "points")),
                        auto_today_upstream=approvals.fmt(approvals.used_today_auto(c, u, "upstream")))
        return self._approvals_run(go)

    def _approval_submit(self, body):
        """佔住卡片再走原本的確認路徑（_confirm）。不自動重試：失敗就標 failed，要重新報價、重新核准。"""
        st = self.state
        try:
            card = st.db.run(lambda c, u: approvals.claim_for_submit(c, u, body.get("id"), body.get("expect_amount"),
                                                                      direct_on=st.mcp_direct_on() or not approvals.cards_on()))
        except approvals.ApprovalError as e:
            return self._json(e.code, {"error": e.message})
        # 報價過期（或快過期）就用卡上的 payload 重新報價：不超過核准金額才送，漲了退回要人重新核准（035）
        if card.get("payload") and approvals.quote_stale(card):
            card, stop = self._approval_requote(card)
            if stop is not None:
                return self._json(*stop)
        code, obj = self._approval_confirm(card)
        if card.get("payload") and approvals.upstream_says_expired(code, obj):
            card, stop = self._approval_requote(card)
            if stop is not None:
                return self._json(*stop)
            code, obj = self._approval_confirm(card)
        ok = 200 <= code < 300
        jid = obj.get("id") if isinstance(obj, dict) else None
        card = st.db.run(lambda c, u: (approvals.mark_result(c, u, card["id"], job_id=jid) if ok else
                                      approvals.mark_result(c, u, card["id"], error=(obj or {}).get("error") or "HTTP %s" % code),
                                      approvals.get(c, u, card["id"]))[1])
        out = dict(obj) if isinstance(obj, dict) else {"data": obj}
        out["approval"] = self._pub(card, self._card_link(card["id"]))
        return self._json(code, out)

    # ── generation_failed 自動重試（M3，gen_retry.py；GEN_RETRY 預設 off）：本機的 take 表開庫時就建好 ──
    def _gen_retry_hook(self, vid, s):
        m = gen_retry.mode()
        if m == "off" or not gen_retry.terminal(s):
            return None
        try:
            # 本機只有自己的金鑰（own_key）：本站沒有扣款紀錄，上游明講 price_charged＝0 才算退了
            cs = "released" if gen_retry.own_key_refunded(s) else None
            if self._agent_loop_skip(vid):
                return None
            p = self.state.db.run(lambda c, u: gen_retry.plan(c, u, vid, s, cs))
        except Exception as e:                          # noqa: BLE001 —— 這支不准讓 /api/status 壞掉
            gen_retry.log("error", type(e).__name__)
            return None
        return self._gen_retry_after(m, p)

    def _gen_retry_after(self, m, p):
        if p is None:
            return None
        if not p.get("retake"):
            gen_retry.log("stop=" + p["stop"], p.get("take") or "")
            return gen_retry.public(dict(p, state="stopped")) if m == "on" else None
        if m == "shadow":
            gen_retry.log("shadow would_retry", "%s %s" % (p["take"]["id"], p.get("reason") or ""))
            return None
        try:
            out = self._gen_retry_send(p)
        except Exception as e:                          # noqa: BLE001
            gen_retry.log("error", type(e).__name__)
            return None
        gen_retry.log("state=" + out.get("state", "?"), p["take"]["id"])
        return gen_retry.public(out)

    def _agent_loop_skip(self, job):
        """主迴圈送的件：自動重試一律略過，只記 skipped:agent_loop（開關沒開時連 take 都不查）。"""
        st = self.state
        if not st.agentloop_on():
            return False
        t = st.db.run(lambda c, u: takes.by_job(c, u, job))
        if st.agent_loop_owns(t):
            gen_retry.log("skipped:agent_loop", t["id"])
            return True
        return False

    def _qc_retry_hook(self, job, verdict):
        """/api/qc 拿到判定之後（品管不合格自動重抽，GEN_RETRY_QC 預設 off）。例外一律吞掉，不讓 /api/qc 壞掉。"""
        m = gen_retry.qc_mode()
        if m == "off":
            return None
        try:
            if self._agent_loop_skip(job):
                return None
            p = self.state.db.run(lambda c, u: gen_retry.qc_plan(c, u, job, verdict))
        except Exception as e:                          # noqa: BLE001
            gen_retry.log("error", type(e).__name__)
            return None
        # Agent 範圍 full 的驗片是經核准卡送的（_approval_confirm 正攔著 _json）：重抽那一段要用自己的攔截，
        # 做完把外面那一層原樣放回，不然外面的卡片拿不到驗片的結果
        saved = {k: self.__dict__.pop(k) for k in ("_json", "_via_card") if k in self.__dict__}
        try:
            return self._gen_retry_after(m, p)
        finally:
            self.__dict__.update(saved)

    def _gen_retry_send(self, p):
        st = self.state
        sent = {}

        def capture(code, obj):
            sent["code"], sent["obj"] = code, obj
        self._json = capture
        try:
            self._generate(dict(p["payload"], require_confirmation=True, approval_card=True))
        finally:
            del self._json
        card = (sent.get("obj") or {}).get("approval") if isinstance(sent.get("obj"), dict) else None
        if not (isinstance(card, dict) and card.get("id")):
            return {"state": "stopped", "stop": "quote_failed", "take": p["take"]["id"]}
        jid = None
        if card.get("status") == "approved":            # 預先授權上限內：submit_approved 的零件，但不寫回應
            try:
                c = st.db.run(lambda cn, u: approvals.claim_for_submit(cn, u, card["id"], card.get("amount"),
                                                                       direct_on=st.mcp_direct_on() or not approvals.cards_on()))
                stop = None
                if c.get("payload") and approvals.quote_stale(c):
                    c, stop = self._approval_requote(c)
                code, obj = stop if stop is not None else self._approval_confirm(c)
                ok = 200 <= code < 300 and stop is None
                jid = obj.get("id") if ok and isinstance(obj, dict) else None
                if ok:
                    st.db.run(lambda cn, u: approvals.mark_result(cn, u, c["id"], job_id=jid))
                elif stop is None:
                    st.db.run(lambda cn, u: approvals.mark_result(cn, u, c["id"], error=(obj or {}).get("error") or "HTTP %s" % code))
                card = self._pub(st.db.run(lambda cn, u: approvals.get(cn, u, c["id"])), self._card_link(c["id"]))
            except approvals.ApprovalError as e:
                gen_retry.log("submit_refused", str(e.code))
        t = st.db.run(lambda cn, u: gen_retry.record(cn, u, p["take"], card["id"], jid, p.get("reason") or gen_retry.GEN_REASON))
        return {"state": "resubmitted" if jid else "waiting_approval", "take": t["id"], "reason": p.get("reason"),
                "approval_id": card["id"],
                "approval_status": card.get("status"), "job_id": jid, "approve_url": card.get("approve_url")}

    def _approval_confirm(self, card):
        sent = {}

        def capture(code, obj):
            sent["code"], sent["obj"] = code, obj

        self._json = capture
        self._via_card = True
        kind = card.get("kind") or "video"
        try:
            if kind == "video":
                self._confirm(card["quote_ref"], True)
            elif kind == "storyboard":               # M2：Agent 範圍 full 建的卡
                self._storyboard({"quote_id": card["quote_ref"], "confirm": True})
            elif kind in ("tts", "music"):
                self._audio_confirm(card["quote_ref"], True, kind)
            elif kind in ("image", "cast_image", "qc"):
                self._spend_run(card["quote_ref"], kind)
            else:
                capture(409, {"error": "本機不認得這種核准卡（%s）" % kind})
        finally:
            del self._json
            self._via_card = False
        return sent.get("code", 500), sent.get("obj") or {"error": "送件沒有回應"}

    def _approval_requote(self, card):
        """卡片（submitted）的報價過期了：同一份 payload 重新報價（本機只有 own_key，就是卡片鎖定的那一個）。
        回 (card, None)＝照新報價送；(card, (code, obj))＝不送（漲價退回 pending、或重報失敗標 failed）。"""
        st = self.state

        def fail(code, msg):
            msg = approvals.err_text(msg)
            c = st.db.run(lambda c, u: (approvals.mark_result(c, u, card["id"], error="重新報價失敗：" + msg),
                                        approvals.get(c, u, card["id"]))[1])
            return c, (code, {"error": "報價過期了，重新報價失敗：" + msg,
                              "approval": self._pub(c, self._card_link(c["id"]))})
        if card["payer"] != "own_key":
            return fail(409, "本機模式只能用你自己的金鑰付款")
        pl = card["payload"]
        try:
            sheet = st.call("/videos/generations", payload=dict(pl, require_confirmation=True), timeout=GENERATE_TIMEOUT)
        except ConsoleError as e:
            return fail(e.code if 400 <= e.code < 600 else 502, getattr(e, "body", None) or str(e))
        if not (isinstance(sheet, dict) and sheet.get("quote_id") and isinstance(sheet.get("estimate"), dict)):
            return fail(502, "上游沒有回確認單")
        qid, cost = str(sheet["quote_id"]), (sheet.get("estimate") or {}).get("usd" if sheet.get("_source") else "points")
        open_ended = upstream.has_video_ref(pl)
        with st.lock:
            st.quotes[qid] = {"open_ended": open_ended, "status": "quoted", "t": time.monotonic()}
            old = st.quotes.get(card["quote_ref"])
            if old is not None and old["status"] == "quoted":
                old["status"] = "cancelled"          # 舊報價放掉（沒送出的報價不花錢，上游照期限作廢）
        charge = {"id": None, "quote_ref": qid, "kind": "video", "payer": "own_key", "points": None, "upstream_cost": cost}

        def go(c, u):
            c.cursor().execute("INSERT INTO local_quotes (quote_id, payload, upstream_cost) VALUES (%s, %s, %s)"
                               " ON CONFLICT (quote_id) DO NOTHING",
                               (qid, json.dumps({"open_ended": open_ended}), str(cost) if cost is not None else None))
            return approvals.apply_requote(c, u, card, charge, approvals.quote_expiry(sheet))
        c, why = st.db.run(go)
        if why:
            return c, (409, {"error": why, "repriced": True, "approval": self._pub(c, self._card_link(c["id"]))})
        return c, None

    # ── 迷因短片（P2）──
    def _work_template(self, pid):
        """這部作品的範本，**從欄位重新組**（回 templates.build 的結果）；不是範本建的回已經寫好的錯誤回應。"""
        if not isinstance(pid, str) or not PROJECT_ID.match(pid):
            return self._json(400, {"error": "project_id 不合法"})
        try:
            meta = self.state.db.run(lambda c, u: studio_store.work_meta(c, u, pid))
            return templates.build(meta.get("template"), meta.get("fields") or {})
        except studio_store.StoreError as e:
            return self._json(e.code, e.body)
        except templates.TemplateError as e:
            return self._json(e.code, {"error": e.msg})

    def _twist(self, jid):
        st = self.state
        if not JOB_ID_OK.match(jid or ""):
            return self._json(400, {"error": "job id 不合法"})
        if not st.ffmpeg:
            return self._json(409, {"error": "這台找不到 ffmpeg，量不了畫面變化"})
        try:
            path = os.path.join(st.media, self._cache_job(jid))
            got = twist.detect(st.ffmpeg, path, env=st.openh264_env())
        except ConsoleError as e:
            return self._err(e, with_hints=False)
        except twist.TwistError as e:
            return self._json(500, {"error": str(e)})
        got["job"] = jid
        if got["at"] is None and got.get("candidates"):
            got["note"] = ("沒把握：最可能是 %.2f 秒（candidates 第一個），請讓使用者確認，匯出時用 overrides.twist.at 指定"
                           % got["candidates"][0]["t"])
        elif got["at"] is None:
            got["note"] = "找不到明顯的反轉點：匯出時請手動指定 twist.at（第幾秒）"
        return self._json(200, got)

    def _work_export(self, body):
        """一個指令輸出迷因短片：作品的後製計畫（字卡、白閃、自動對齊反轉點）＋這一支成片 → 本機匯出 mp4（不花錢）。
        overrides 可以改字卡、特效、twist（例如 {"twist": {"at": 9.6}}），格式固定 9:16 1080p 裁切填滿。
        組請求在 templates.work_export_request（網頁版共用同一份）。"""
        tp = self._work_template(body.get("project_id"))
        if not isinstance(tp, dict):
            return tp
        err, req = templates.work_export_request(tp, body)
        if err:
            return self._json(err, req)
        if body.get("dry_run") is True:                # dry_run＝只預覽，不匯出
            req.pop("project_id", None)
            return self._pipeline_preview(req)
        return self._export_start(req)

    def _local_result(self, jid):
        if not JOB_ID_OK.match(jid or ""):
            return self._json(400, {"error": "job id 不合法"})
        try:
            name = self._cache_job(jid)
        except ConsoleError as e:
            return self._err(e, with_hints=False)
        path, ctype = self._media_named(name)
        return self._json(200, {"path": path, "content_type": ctype, "src": "/api/download?id=" + jid})

    MEDIA_EXT = {"video/mp4": ".mp4", "audio/mpeg": ".mp3", "audio/wav": ".wav", "audio/x-wav": ".wav", "image/png": ".png",
                 "image/jpeg": ".jpg", "image/webp": ".webp"}

    def _media_named(self, sha):
        """內容定址的檔（media/<sha>）→ 帶副檔名的路徑（給外部工具：很多播放器、ffmpeg 以外的程式靠副檔名認型態）。
        做法是在旁邊建一個硬連結 <sha>.<ext>：不多佔空間、原本的 <sha> 照舊（其他地方都只認它）。
        mime 讀旁邊那份 <sha>.json，讀不到當 video/mp4（成片）；連結建不起來就回原本的路徑。→ (path, content_type)"""
        base = os.path.join(self.state.media, sha)
        ctype = "video/mp4"
        try:
            with open(base + ".json", encoding="utf-8") as f:
                ctype = json.load(f).get("mime") or ctype
        except (OSError, ValueError, AttributeError):
            pass
        ext = self.MEDIA_EXT.get(ctype)
        if not ext:
            return base, ctype
        named = base + ext
        try:
            if not os.path.exists(named):
                os.link(base, named)
        except FileExistsError:                   # 兩個請求同時建：另一個已經建好了
            pass
        except OSError:
            return base, ctype
        return named, ctype

    def _mcp(self, payload):
        """本機的 MCP（Streamable HTTP，JSON-RPC 2.0，只回 application/json）。只 import cli/appletoken 的
        core 與 mcp/tools.py（桌面版只打包這幾支，mcp/server.py 會 import MCP SDK，不打包也不 import）。"""
        if isinstance(payload, list):
            if not payload or len(payload) > 10 or sum(1 for m in payload if isinstance(m, dict) and m.get("method") == "tools/call") > 1:
                return self._json(400, _rpc_err(None, -32600, "批次最多 10 則、其中最多 1 個 tools/call"))
            outs = [r for r in (self._mcp_one(m) for m in payload) if r is not None]
            return self._json(200, outs) if outs else self._send(202, b"", "application/json")
        out = self._mcp_one(payload)
        return self._send(202, b"", "application/json") if out is None else self._json(200, out)

    def _mcp_registry(self):
        cli = os.path.join(ROOT, "cli")
        if cli not in sys.path:
            sys.path.insert(0, cli)
        from appletoken.core import Client
        from appletoken.core.session import Session
        from appletoken.mcp import tools as mtools
        sess = Session(self.state.agent_loop, base_url="http://127.0.0.1:%d" % self.port, kind="token",
                       source="local-mcp", register=False)
        sess.public_url = sess.base_url
        return mtools, mtools.Registry(sess, allow_spend=True, allow_delete=False, allow_topup=False,
                                       allow_logout=False, max_spend_points=None,
                                       client=Client(sess, timeout=150), remote=True, local=True)

    def _mcp_one(self, msg):
        if not isinstance(msg, dict) or msg.get("jsonrpc") != "2.0" or not isinstance(msg.get("method"), str):
            return _rpc_err(msg.get("id") if isinstance(msg, dict) else None, -32600, "不是合法的 JSON-RPC 2.0 請求")
        mid, method, params = msg.get("id"), msg["method"], msg.get("params") or {}
        if method.startswith("notifications/") or "id" not in msg:
            return None
        if method == "initialize":
            want = params.get("protocolVersion") if isinstance(params, dict) else None
            ver = want if want in MCP_VERSIONS else MCP_VERSIONS[0]
            return {"jsonrpc": "2.0", "id": mid, "result": {
                "protocolVersion": ver, "capabilities": {"tools": {"listChanged": False}},
                "serverInfo": {"name": "iamdirector-local", "version": "dev"}, "instructions": mcp_instructions()}}
        if method == "ping":
            return {"jsonrpc": "2.0", "id": mid, "result": {}}
        if method not in ("tools/list", "tools/call"):
            return _rpc_err(mid, -32601, "不支援的方法：%s" % method)
        try:
            mtools, reg = self._mcp_registry()
        except ImportError:
            return _rpc_err(mid, -32603, "這個版本沒有附 MCP 工具（cli/appletoken 沒有打包進來）")
        if method == "tools/list":
            return {"jsonrpc": "2.0", "id": mid, "result": {"tools": [
                {"name": t.name, "description": t.description, "inputSchema": t.schema}
                for t in sorted(reg.list_tools(), key=lambda t: t.name)]}}
        if not isinstance(params, dict) or not isinstance(params.get("name"), str):
            return _rpc_err(mid, -32602, "tools/call 要有 name")
        args = params.get("arguments") or {}
        if not isinstance(args, dict):
            return _rpc_err(mid, -32602, "arguments 要是物件")
        try:
            out = reg.call(params["name"], args)
            # error 有值才算錯：核准卡（request_approval）本身就帶 "error": null（tests/test_local_mcp_iserror.py）
            bad = isinstance(out, dict) and bool(out.get("error"))
        except Exception as e:                   # noqa: BLE001
            out, bad = {"error": str(e) or type(e).__name__}, True
        text = json.dumps(out, ensure_ascii=False, default=str).replace(self.state.agent_loop, "…")
        res = {"content": [{"type": "text", "text": text}], "isError": bool(bad)}
        if isinstance(out, dict) and not bad:
            res["structuredContent"] = json.loads(text)
        return {"jsonrpc": "2.0", "id": mid, "result": res}

    # ── 圖片 ──
    def _original(self, aid):
        """素材原檔：先找本機資料夾，沒有再問上游（上限 20MB）。回 (位元組, mime)。"""
        p = os.path.join(self.state.originals, aid)
        try:
            with open(p + ".json", encoding="utf-8") as f:
                mime = json.load(f).get("mime") or "application/octet-stream"
            with open(p, "rb") as f:
                return f.read(), mime
        except (OSError, ValueError):
            pass
        meta = {}
        resp = self.state.call("/assets/%s/content" % aid, stream=True, meta=meta)
        try:
            raw = resp.read(ORIGINAL_MAX + 1)
            mime = (resp.headers.get("Content-Type") or "").split(";")[0].strip()
        finally:
            resp.close()
        if len(raw) > ORIGINAL_MAX:
            raise ConsoleError(413, "參考圖 %s 超過 20MB" % aid)
        return raw, mime

    def _inline(self, send):
        """image 欄裡的 asset://ast_… 換成 data URI（上游的圖片生成不認 asset 參照）。"""
        refs = send.get("image")
        lst = refs if isinstance(refs, list) else [refs] if isinstance(refs, str) else []
        out, total = [], 0
        for r in lst:
            m = ASSET_URI.match(r.strip()) if isinstance(r, str) else None
            if m:
                raw, mime = self._original(m.group(1))
                r = "data:%s;base64,%s" % (mime or "application/octet-stream", base64.b64encode(raw).decode())
            total += len(r) if isinstance(r, str) else 0
            out.append(r)
        if total > IMAGE_INLINE_MAX:
            raise ConsoleError(413, "參考圖合計太大（超過 20MB）")
        if lst:
            send["image"] = out if isinstance(refs, list) else out[0]
        return send

    def _image_generate(self, body):
        st = self.state
        body = dict(body)
        body.pop("payer", None)
        if not self._human() and not getattr(self, "_via_card", False):
            return self._spend_hold("image", body)
        started = int(time.time())
        try:
            send = self._inline(dict(body))
            r = st.call("/images/generations", payload=send, timeout=IMAGE_TIMEOUT)
        except ConsoleError as e:
            lost = e.timed_out or e.code == 504
            if lost or _dropped(e):
                got, outcome = self._image_recover(body, started)
                if got is None:
                    return self._image_lost(body, started, outcome) if lost or outcome else self._err(e)
                r = dict(got, recovered=True)
            else:
                return self._err(e)
        out = dict(r) if isinstance(r, dict) else {"data": r}
        out["payer"] = "own_key"
        if "_source" in out:                     # P4：存好的供應商模組生的圖
            out["provider"] = out.pop("_source")
        return self._json(200, out)

    def _cast_image(self, body):
        """角色庫的「生參考圖」：生一張圖 → 上傳成素材（角色參考送件要 asset://）→ 原檔留本機。
        回跟角色分頁 addCastRefs() 吃的形狀：images[{ref, src}]，src 是本機原檔的網址（會跟著角色存進
        /api/store，不能是整張 data URI）。"""
        st = self.state
        prompt = body.get("prompt")
        if not isinstance(prompt, str) or not prompt.strip():
            return self._json(400, {"error": "先寫外觀描述，或寫要生什麼"})
        if not self._human() and not getattr(self, "_via_card", False):
            return self._spend_hold("cast_image", dict(body))
        n = body.get("n") if isinstance(body.get("n"), int) and 1 <= body.get("n") <= 4 else 1
        model = body.get("model") if isinstance(body.get("model"), str) and body["model"].strip() else CAST_IMAGE_DEFAULT
        name = str(body.get("name") or "ref").strip()[:60] or "ref"
        send = {"model": model.strip(), "prompt": prompt.strip(), "n": n, "response_format": "b64_json"}
        started = int(time.time())
        try:
            r = st.call("/images/generations", payload=send, timeout=IMAGE_TIMEOUT)
        except ConsoleError as e:
            lost = e.timed_out or e.code == 504
            if lost or _dropped(e):
                r, outcome = self._image_recover(send, started)
                if r is None:
                    return self._image_lost(send, started, outcome) if lost or outcome else self._err(e)
            else:
                return self._err(e)
        items = r.get("data") if isinstance(r, dict) else None
        if not isinstance(items, list) or not items:
            return self._json(502, {"error": "上游沒有回圖片"})
        out = []
        try:
            for i, it in enumerate(items[:n]):
                raw = None
                if isinstance(it, dict) and isinstance(it.get("b64_json"), str):
                    raw = base64.b64decode(it["b64_json"])
                elif isinstance(r.get("id"), str) and ID.match(r["id"]):     # 只回網址：帶金鑰跟上游拿那一張
                    raw = st.call("/images/%s/content/%d" % (r["id"], i), raw=True, timeout=60)
                if not raw or len(raw) > ORIGINAL_MAX:
                    continue
                mime = next((m for sig, m in IMAGE_MAGIC if raw.startswith(sig)),
                            "image/webp" if raw[:4] == b"RIFF" and raw[8:12] == b"WEBP" else "")
                if not mime:
                    continue
                src = "data:%s;base64,%s" % (mime, base64.b64encode(raw).decode())
                a = st.call("/assets", payload={"source": src, "name": "%s-%d" % (name, i + 1)},
                            timeout=GENERATE_TIMEOUT)
                aid = a.get("id") if isinstance(a, dict) else None
                if not (isinstance(aid, str) and ASSET_ID.match(aid)):
                    continue
                self._keep_original(aid, src)
                out.append({"id": aid, "ref": a.get("reference") or "asset://" + aid,
                            "src": "/api/assets/content?id=" + aid})
        except (ConsoleError, ValueError) as e:
            if out:                       # 生好的已經扣了：有幾張就回幾張
                return self._json(200, {"images": out, "payer": "own_key", "partial": True})
            return self._err(e) if isinstance(e, ConsoleError) else self._json(502, {"error": "上游回的圖片解不開"})
        if not out:
            return self._json(502, {"error": "上游回的不是看得懂的圖片"})
        return self._json(200, {"images": out, "payer": "own_key"})

    def _transcribe(self, body):
        """全部轉錄：成片（或本機音檔）→ ffmpeg 抽成 16kHz 單聲道 wav（上游只收音訊，wav 不需要任何編碼器）
        → /v2/audio/transcriptions。只認本機的網址，不去抓外面的。"""
        st = self.state
        src = body.get("src") if isinstance(body.get("src"), str) else ""
        m, ms = JOB_SRC.match(src), SHA_SRC.match(src)
        if not (m or ms):
            return self._json(400, {"error": "只能轉錄這台電腦裡的成片或音檔"})
        if not st.ffmpeg:
            return self._json(409, {"error": "轉錄要先把音軌抽出來，這台找不到 ffmpeg"})
        model = body.get("model") if isinstance(body.get("model"), str) and body["model"].strip() else ASR_DEFAULT
        try:
            sha = self._cache_job(m.group(1)) if m else ms.group(1)
        except ConsoleError as e:
            return self._err(e, with_hints=False)
        path = os.path.join(st.media, sha)
        if not os.path.exists(path):
            return self._json(404, {"error": "本機沒有這個檔案"})
        work = tempfile.mkdtemp(prefix="asr-", dir=st.data_dir)
        try:
            wav = os.path.join(work, "a.wav")
            p = subprocess.run([st.ffmpeg, "-nostdin", "-loglevel", "error", "-y", "-i", path, "-vn", "-ac", "1",
                                "-ar", "16000", "-c:a", "pcm_s16le", wav], capture_output=True, timeout=120)
            if p.returncode != 0 or not os.path.exists(wav) or os.path.getsize(wav) <= 44:
                return self._json(200, {"text": "", "note": "這支沒有音軌"})
            if os.path.getsize(wav) > ASR_MAX:
                return self._json(413, {"error": "音軌太長（超過上游 10MB 的上限，約 5 分鐘）"})
            with open(wav, "rb") as f:
                data = "data:audio/wav;base64," + base64.b64encode(f.read()).decode()
        except (OSError, subprocess.SubprocessError):
            return self._json(500, {"error": "抽音軌失敗"})
        finally:
            shutil.rmtree(work, ignore_errors=True)
        try:
            r = st.call("/audio/transcriptions", payload={"model": model.strip(), "file": data,
                                                          "response_format": "json"}, timeout=GENERATE_TIMEOUT)
        except ConsoleError as e:
            return self._err(e)
        text = r.get("text") if isinstance(r, dict) else None
        return self._json(200, {"text": text if isinstance(text, str) else "", "payer": "own_key"})

    def _transcribe_audio(self, body):
        """表演筆記的語音輸入：瀏覽器錄的一段音（body.audio：data URL，audio/webm、ogg 或 wav）→ 跟全部轉錄同一條：
        ffmpeg 轉成 16kHz 單聲道 wav、ASR_MAX 上限 → /v2/audio/transcriptions（用使用者自己的金鑰）。
        錄音只在這台的暫存資料夾裡待到轉完，不留檔。"""
        st = self.state
        m = AUDIO_DATA.match(body["audio"]) if isinstance(body.get("audio"), str) else None
        if not m:
            return self._json(400, {"error": "錄音要是 audio/webm、audio/ogg 或 audio/wav 的 data URL"})
        try:
            raw = base64.b64decode(m.group(2), validate=True)
        except (binascii.Error, ValueError):
            return self._json(400, {"error": "錄音的內容解不開"})
        if not raw:
            return self._json(400, {"error": "錄音是空的"})
        if len(raw) > ASR_MAX:
            return self._json(413, {"error": "錄音太長（超過上游 10MB 的上限，約 5 分鐘）"})
        if not st.ffmpeg:
            return self._json(409, {"error": "轉錄要先把錄音轉成 wav，這台找不到 ffmpeg"})
        model = body.get("model") if isinstance(body.get("model"), str) and body["model"].strip() else ASR_DEFAULT
        work = tempfile.mkdtemp(prefix="asr-", dir=st.data_dir)
        try:
            src = os.path.join(work, "in" + AUDIO_EXT[m.group(1)])
            with open(src, "wb") as f:
                f.write(raw)
            wav = os.path.join(work, "a.wav")
            p = subprocess.run([st.ffmpeg, "-nostdin", "-loglevel", "error", "-y", "-i", src, "-vn", "-ac", "1",
                                "-ar", "16000", "-c:a", "pcm_s16le", wav], capture_output=True, timeout=120)
            if p.returncode != 0 or not os.path.exists(wav):
                return self._json(400, {"error": "錄音讀不出來（格式不對或檔案壞了）"})
            if os.path.getsize(wav) <= 44:
                return self._json(200, {"text": "", "note": "錄音裡沒有聲音"})
            if os.path.getsize(wav) > ASR_MAX:
                return self._json(413, {"error": "錄音太長（超過上游 10MB 的上限，約 5 分鐘）"})
            with open(wav, "rb") as f:
                data = "data:audio/wav;base64," + base64.b64encode(f.read()).decode()
        except (OSError, subprocess.SubprocessError):
            return self._json(500, {"error": "處理錄音失敗"})
        finally:
            shutil.rmtree(work, ignore_errors=True)
        try:
            r = st.call("/audio/transcriptions", payload={"model": model.strip(), "file": data,
                                                          "response_format": "json"}, timeout=GENERATE_TIMEOUT)
        except ConsoleError as e:
            return self._err(e)
        text = r.get("text") if isinstance(r, dict) else None
        return self._json(200, {"text": text if isinstance(text, str) else "", "payer": "own_key"})

    def _place_blocked(self, ids):
        """timeline_place 的片放不上去就立刻說（0.2.20 VM 驗收 c）：工作台只放得進開著那部作品的片，
        其他作品的片前端會一直等。最近輪詢過、而且片屬於別的作品（或工作台在首頁）→ {error, project_id, project_name}；
        不知道工作台開著哪部、片不屬於任何作品、或讀不到資料 → None（照舊記下動作）。"""
        st = self.state
        seen = st.workbench_open
        if not seen or time.monotonic() - seen[1] > OPEN_FRESH:
            return None
        open_pid = seen[0]
        try:
            kv = st.db.run(studio_store.kv_get_many, ["simple_works", "jobs"])
            projects = st.db.run(studio_store.list_projects)
        except studio_store.StoreError:
            return None
        uids = {}
        for j in kv.get("jobs") or []:
            if isinstance(j, dict) and j.get("id") and j.get("uid"):
                uids.setdefault(str(j["id"]), set()).add(str(j["uid"]))
        owners = {}
        for pid, w in (kv.get("simple_works") or {}).items():
            for x in (w.get("jobs") if isinstance(w, dict) and isinstance(w.get("jobs"), list) else []):
                if isinstance(x, dict) and x.get("uid"):
                    owners.setdefault(str(x["uid"]), set()).add(str(pid).lower())
        names = {str(p.get("id", "")).lower(): p.get("name") or "未命名" for p in projects.get("projects") or [] if isinstance(p, dict)}
        for jid in ids:
            pids = set().union(*[owners.get(u, set()) for u in uids.get(jid, ())])
            if not pids or open_pid in pids:
                continue
            pid = sorted(pids)[0]
            name = names.get(pid, "未命名")
            where = "工作台現在沒有開著作品" if not open_pid else "工作台現在開著的是另一部作品"
            return {"error": "這支片（%s）屬於作品「%s」，%s：請先開啟「%s」再放進剪輯軌" % (jid, name, where, name),
                    "project_id": pid, "project_name": name}
        return None

    def _agent_activity(self, body):
        """記一筆 Agent 動態（本機版）。只收 timeline_place（place）、timeline_trim（trim）、export_request（export）；
        export 只收人（Agent 等使用者決定）。工具名和 action 要對得上，參數照工具驗。"""
        tool, action = body.get("tool"), body.get("action")
        if tool == auto_edit.OPS_TOOL and auto_edit.ops_on():    # 剪輯指令（同網頁版，驗證是同一支）
            try:
                return self._activity_put(body, tool, None, auto_edit.activity_args(body))
            except auto_edit.OpsError as e:
                return self._json(400, {"error": e.msg})
        if ACTIVITY_TOOLS.get(tool) != action:
            return self._json(400, {"error": "只收 %s" % "、".join("%s（action=%s）" % kv for kv in ACTIVITY_TOOLS.items())})
        if action == "export" and not self._human():
            return self._json(403, {"error": "Agent 請人匯出（export_request）在桌面本機還沒開放：等使用者決定；"
                                             "要匯出請人在工作台按「匯出」"})
        a = body.get("args") if isinstance(body.get("args"), dict) else {}
        if action == "place":
            ids = a.get("job_ids")
            if not isinstance(ids, list) or not 1 <= len(ids) <= 50 or not all(isinstance(x, str) and JOB_ID_OK.match(x) for x in ids):
                return self._json(400, {"error": "job_ids 要是 1–50 個成片 id"})
            blocked = self._place_blocked(ids)
            if blocked:
                return self._json(409, blocked)
            args = {"job_ids": ids}
        elif action == "trim":
            if not (isinstance(a.get("job_id"), str) and JOB_ID_OK.match(a["job_id"])):
                return self._json(400, {"error": "要給 job_id"})
            args = {"job_id": a["job_id"]}
            for k in ("in_seconds", "out_seconds"):
                v = a.get(k)
                if v is None:
                    continue
                if isinstance(v, bool) or not isinstance(v, (int, float)) or not 0 <= v <= 3600:
                    return self._json(400, {"error": "%s 要是 0–3600 的秒數" % k})
                args[k] = v
            if "in_seconds" in args and "out_seconds" in args and args["out_seconds"] <= args["in_seconds"]:
                return self._json(400, {"error": "out_seconds 要大於 in_seconds"})
        else:
            args = {"title": str(a.get("title") or "")[:80]}
        return self._activity_put(body, tool, action, args)

    def _activity_put(self, body, tool, action, args):
        st = self.state
        it = {"id": "act_" + secrets.token_hex(8), "at": None,
              "tool": tool, "ok": True, "note": str(body.get("note") or "")[:200], "ref": body.get("ref") if isinstance(body.get("ref"), str) else None,
              "action": action, "args": args, "token_name": "你" if self._human() else "Agent"}
        with st.lock:
            # at 一定遞增（ui2 用 since＝最後一筆的 at 輪詢，同一時刻的兩筆會漏掉第二筆）
            now = datetime.datetime.now(datetime.timezone.utc)
            if st.activity:
                last = datetime.datetime.fromisoformat(st.activity[-1]["at"])
                if now <= last:
                    now = last + datetime.timedelta(microseconds=1)
            it["at"] = now.isoformat(timespec="microseconds")
            st.activity.append(it)
            del st.activity[:-ACTIVITY_MAX]
        return self._json(200, {"id": it["id"], "at": it["at"]})

    def _activity_record(self, tool, note, ref, args):
        """伺服器自己記的一筆動態（沒有 action：ui2 的 bridge 只認伺服器記的列）。at 遞增的理由同 _agent_activity。"""
        st = self.state
        it = {"id": "act_" + secrets.token_hex(8), "at": None, "tool": tool, "ok": True, "note": str(note or "")[:200],
              "ref": ref if isinstance(ref, str) else None, "action": None, "args": args, "token_name": "Agent"}
        with st.lock:
            now = datetime.datetime.now(datetime.timezone.utc)
            if st.activity:
                last = datetime.datetime.fromisoformat(st.activity[-1]["at"])
                if now <= last:
                    now = last + datetime.timedelta(microseconds=1)
            it["at"] = now.isoformat(timespec="microseconds")
            st.activity.append(it)
            del st.activity[:-ACTIVITY_MAX]

    def _concat(self, body):
        """合併勾選的成片（工作台「合併成一部」）。每支先落地到本機（_cache_job），ffmpeg 先試串流複製；
        參數不一致（解析度、編碼、有沒有聲音）才逐支重新編碼成同一個規格再接。成品存成本機媒體，回
        {src, file, lossless}（ui2 的 mergeGo 吃的形狀）。編碼器照 render.py 依這支 ffmpeg 的能力挑。"""
        files = body.get("files")
        if not isinstance(files, list) or not 2 <= len(files) <= CONCAT_MAX:
            return self._json(400, {"error": "要勾 2 到 %d 支" % CONCAT_MAX})
        ids = []
        for f in files:
            m = (CONCAT_NAME.search(f) or CONCAT_FILE.fullmatch(f)) if isinstance(f, str) else None
            if not m:
                return self._json(400, {"error": "只能合併這台電腦裡的成片"})
            ids.append(m.group(1))
        try:
            code, out = self._concat_jobs(ids, body.get("name") or "合併", mute=mute_model_audio(body.get("mute_model_audio")))
        except ConsoleError as e:
            return self._err(e, with_hints=False)
        return self._json(code, out)

    def _concat_jobs(self, ids, name, mute=False):
        """把幾支 job（照順序）接成一支本機成片 → (狀態碼, {src, file, lossless, path} 或 {error})。
        取片失敗丟 ConsoleError（呼叫端決定怎麼回）。/api/concat 與交片預覽（_agent_film）共用。
        引擎照 concat_engine()：legacy 回應跟以前一字不差；blocks 多帶 engine 欄位（退回時是 "legacy(fallback)"）。
        mute（mute_model_audio() 決定）：影片原聲換成整段靜音、回應多 muted=true；False 時兩條路都跟以前一樣。"""
        code, out = self._concat_engines(ids, name, mute)
        return (code, dict(out, muted=True)) if mute and code == 200 else (code, out)

    def _concat_engines(self, ids, name, mute):
        eng = self.state.concat_engine()
        if eng == "blocks":
            try:
                code, out = self._concat_blocks(ids, name, mute)
                reason = None if code == 200 else "status_%d" % code
            except ConsoleError:
                raise                                    # 取不到片：兩條路都一樣取不到，照舊交給呼叫端
            except Exception as e:                       # noqa: BLE001 —— 積木任何失敗都退回舊路
                code, out, reason = 0, None, "error:" + type(e).__name__
            if reason is None:
                return code, dict(out, engine="blocks")
            sys.stderr.write("[postblocks] %s\n" % json.dumps({"event": "fallback", "what": "concat", "engine": "blocks",
                                                               "reason": reason}))
            code, out = self._concat_legacy(ids, name, mute)
            return code, (dict(out, engine="legacy(fallback)") if code == 200 else out)
        code, out = self._concat_legacy(ids, name, mute)
        if eng == "shadow" and code == 200:
            self._concat_shadow(ids, out.get("path"), out.get("lossless"), mute)
        return code, out

    def _concat_shadow(self, ids, legacy_path, lossless=False, mute=False):
        """背景再走一次積木，跟 legacy 的成品比總長、比例、有沒有聲音、影格數；不一致寫一行 [postblocks] shadow。
        影格數只在 legacy 也重新編碼時比（兩邊都是 24fps）：legacy 無損串流複製時保留原片影格率，積木一律 24fps。
        等前景回應完才開始（Timer）、同一時間只跑一支、負載超過 CONCAT_SHADOW_LOAD 就跳過。"""
        def log(ev):
            sys.stderr.write("[postblocks] %s\n" % json.dumps(dict(ev, what="concat"), ensure_ascii=False))

        def go():
            try:
                load = os.getloadavg()[0]
            except OSError:
                load = 0.0
            if load > CONCAT_SHADOW_LOAD:
                return log({"event": "shadow_skipped", "reason": "load", "load": round(load, 1)})
            if not _CONCAT_SHADOW.acquire(blocking=False):
                return log({"event": "shadow_skipped", "reason": "busy"})
            work = None
            try:
                work, path = self._concat_blocks_render(ids, mute)
                a, b = self._concat_probe(legacy_path), self._concat_probe(path)
                diffs = [k for k in ("audio", "aspect") if a.get(k) != b.get(k)]
                if abs((a.get("duration") or 0) - (b.get("duration") or 0)) > 0.1:
                    diffs.append("duration")
                if not lossless and a.get("frames") != b.get("frames"):
                    diffs.append("frames")
                log({"event": "shadow", "reason": "+".join(diffs) or "same", "legacy": a, "blocks": b})
            except Exception as e:                       # noqa: BLE001 —— 背景比對失敗只記一行，不影響任何人
                log({"event": "shadow", "reason": "blocks_error:" + type(e).__name__})
            finally:
                _CONCAT_SHADOW.release()
                if work:
                    shutil.rmtree(work, ignore_errors=True)
        t = threading.Timer(1.0, go)
        t.daemon = True
        t.start()
        return t

    def _concat_probe(self, path):
        """→ {duration, frames, aspect（寬÷高，取 3 位）, audio}。"""
        st = self.state
        r = subprocess.run([st.ffprobe, "-v", "error", "-count_packets", "-show_entries",
                            "format=duration:stream=codec_type,width,height,nb_read_packets", "-of", "json", path],
                           capture_output=True, timeout=120, stdin=subprocess.DEVNULL)
        d = json.loads(r.stdout or b"{}")
        ss = d.get("streams") or []
        v = next((x for x in ss if x.get("codec_type") == "video"), {})
        w, h = int(v.get("width") or 0), int(v.get("height") or 0)
        return {"duration": round(float((d.get("format") or {}).get("duration") or 0), 3),
                "frames": int(v.get("nb_read_packets") or 0), "aspect": round(w / h, 3) if h else None,
                "audio": any(x.get("codec_type") == "audio" for x in ss)}

    def _concat_spec_body(self, ids, paths, mute=False, drop=(), xfade=None, afade=None):
        """這幾支片照順序全長接起來、各自保留原聲 → 匯出請求（export_spec.normalize 吃的形狀）。
        畫面規格照第一支：比例取最接近的 ASPECTS、解析度取短邊最接近的、影格率 24（跟 legacy 一樣）。
        xfade（秒）：多一個 pipeline，接縫交叉淡化（transition style=fade，總長不變）；None 時沒有 pipeline 這個鍵。"""
        infos = [self._concat_probe(p) for p in paths]
        st = self.state
        r = subprocess.run([st.ffprobe, "-v", "error", "-select_streams", "v:0", "-show_entries", "stream=width,height",
                            "-of", "json", paths[0]], capture_output=True, timeout=60, stdin=subprocess.DEVNULL)
        v0 = (json.loads(r.stdout or b"{}").get("streams") or [{}])[0]
        w, h = int(v0.get("width") or 1080), int(v0.get("height") or 1920)
        # 組法在 export_spec.concat_body（網頁版的合併成一部用同一份，那邊的長度從 mp4 檔頭讀）
        return export_spec.concat_body(ids, infos, (w, h), mute=mute, drop=drop, xfade=xfade, afade=afade)

    def _concat_blocks_render(self, ids, mute=False, drop=(), xfade=None, afade=None):
        """走後製積木接成一支 → (暫存資料夾, 成品路徑)；呼叫端負責刪暫存資料夾。片子硬連結（不行就複製）進匯出用的
        「資料夾當 S3」，規格由 export_spec 組，render 由 export_local.run（engine="blocks"）跑。"""
        st = self.state
        if not (st.ffmpeg and st.ffprobe):
            raise render.RenderError("這台找不到 ffmpeg，沒辦法合併")
        paths = [os.path.join(st.media, self._cache_job(j)) for j in ids]
        req = export_spec.normalize(self._concat_spec_body(ids, paths, mute, drop, xfade, afade))
        eid = "exp_" + secrets.token_hex(10)
        work = tempfile.mkdtemp(prefix="concat-blocks-", dir=st.data_dir)
        try:
            s3 = os.path.join(work, "s3")
            src_dir = os.path.join(s3, self.SRC_BUCKET, "originals", self.USER)
            os.makedirs(src_dir)
            keys = {}
            for j, p in zip(ids, paths):
                k = os.path.basename(p)
                dst = os.path.join(src_dir, k)
                if not os.path.exists(dst):
                    try:
                        os.link(p, dst)
                    except OSError:
                        shutil.copyfile(p, dst)
                keys[j] = "originals/%s/%s" % (self.USER, k)
            audio_keys = [(keys[a["job"]], "video") for a in req["audio"]]
            spec = export_spec.build_spec(self.USER, eid, req, keys, {}, audio_keys, self.SRC_BUCKET, self.OUT_BUCKET)
            r = os.path.join(work, "render")
            os.makedirs(r)
            with ffmpeg_env(st.openh264_env() if st.needs_openh264() else None):
                done = export_local.run(spec, s3, r, strict=False, ffmpeg=st.ffmpeg, ffprobe=st.ffprobe,
                                        container="mp4", engine="blocks")
            if done.get("state") not in (None, "done"):
                raise render.RenderError(done.get("error") or "積木沒有跑完")
            out = os.path.join(s3, self.OUT_BUCKET, render.out_keys(self.USER, eid)["mp4"])
            if not os.path.exists(out):
                raise render.RenderError("積木沒有產出成品")
            return work, out
        except BaseException:
            shutil.rmtree(work, ignore_errors=True)
            raise

    def _concat_blocks(self, ids, name, mute=False, drop=(), xfade=None, afade=None):
        """blocks 引擎：走積木接好 → 存進媒體庫＋merged/ 留一份有名字的檔，回應形狀跟 legacy 一樣（lossless 一律 false）。"""
        st = self.state
        name = safe_filename(name, 60) or "合併"
        work, out = self._concat_blocks_render(ids, mute, drop, xfade, afade)
        try:
            with open(out, "rb") as f:
                sha = self._store_blob(f.read(), "video/mp4")
            kept_dir = os.path.join(st.data_dir, "merged")
            os.makedirs(kept_dir, mode=0o700, exist_ok=True)
            kept = os.path.join(kept_dir, "%s-%s.mp4" % (name, sha[:8]))
            if not os.path.exists(kept):
                shutil.copyfile(out, kept)
        finally:
            shutil.rmtree(work, ignore_errors=True)
        return 200, {"src": "/api/local/media?sha=" + sha, "file": name + ".mp4", "lossless": False, "path": kept}

    def _concat_legacy(self, ids, name, mute=False):
        """原本的做法（一字不差）：規格一致就串流複製、不一致逐支重新編碼再接。
        mute：接好之後畫面串流複製、音軌換成同長度的靜音（mute=False 時這一步不存在）。"""
        st = self.state
        if not (st.ffmpeg and st.ffprobe):
            return 409, {"error": "這台找不到 ffmpeg，沒辦法合併"}
        paths = [os.path.join(st.media, self._cache_job(j)) for j in ids]
        name = safe_filename(name, 60) or "合併"
        work = tempfile.mkdtemp(prefix="concat-", dir=st.data_dir)
        env = st.openh264_env()
        run = lambda args, t=600: subprocess.run(args, capture_output=True, timeout=t, env=env, stdin=subprocess.DEVNULL)
        try:
            out = os.path.join(work, "out.mp4")

            def concat(parts):
                lst = os.path.join(work, "list-%d.txt" % len(os.listdir(work)))
                with open(lst, "w", encoding="utf-8") as f:
                    for x in parts:
                        f.write("file '%s'\n" % x.replace("'", "'\\''"))
                return run([st.ffmpeg, "-nostdin", "-loglevel", "error", "-y", "-f", "concat", "-safe", "0", "-i", lst,
                            "-c", "copy", "-movflags", "+faststart", out]).returncode == 0

            def streams(x):
                r = run([st.ffprobe, "-v", "error", "-show_entries", "stream=codec_type,codec_name,width,height,"
                         "pix_fmt,sample_rate,channels", "-of", "json", x], 60)
                try:
                    return json.loads(r.stdout or b"{}").get("streams") or []
                except ValueError:
                    return []
            info = [streams(x) for x in paths]
            sig = lambda ss: json.dumps(sorted([sorted(d.items()) for d in ss]))
            lossless = len({sig(x) for x in info}) == 1 and any(d.get("codec_type") == "video" for d in info[0])
            if not (lossless and concat(paths)):
                lossless = False
                v0 = next((d for d in info[0] if d.get("codec_type") == "video"), {})
                W, H = int(v0.get("width") or 1080), int(v0.get("height") or 1920)
                W, H = W - W % 2, H - H % 2
                vc = render.video_codec_args(render.ffmpeg_caps(st.ffmpeg), H)
                norm = []
                for i, (x, ss) in enumerate(zip(paths, info)):
                    y = os.path.join(work, "n%02d.mp4" % i)
                    has_a = any(d.get("codec_type") == "audio" for d in ss)
                    args = [st.ffmpeg, "-nostdin", "-loglevel", "error", "-y", "-i", x]
                    if not has_a:          # 沒聲音的那支補一段靜音，接起來才不會整條音軌錯位
                        args += ["-f", "lavfi", "-i", "anullsrc=r=48000:cl=stereo"]
                    args += ["-map", "0:v:0", "-map", "0:a:0" if has_a else "1:a:0",
                             "-vf", "scale=%d:%d:force_original_aspect_ratio=decrease,pad=%d:%d:(ow-iw)/2:(oh-ih)/2,fps=24,"
                             "format=yuv420p" % (W, H, W, H)] + vc + ["-c:a", "aac", "-ar", "48000", "-ac", "2", "-shortest", y]
                    if run(args).returncode != 0:
                        return 500, {"error": "第 %d 支重新編碼失敗" % (i + 1)}
                    norm.append(y)
                if not concat(norm):
                    return 500, {"error": "合併失敗"}
            if mute:
                quiet = os.path.join(work, "muted.mp4")
                if run([st.ffmpeg, "-nostdin", "-loglevel", "error", "-y", "-i", out, "-f", "lavfi", "-i",
                        "anullsrc=r=48000:cl=stereo", "-map", "0:v:0", "-map", "1:a:0", "-c:v", "copy",
                        "-c:a", "aac", "-ar", "48000", "-ac", "2", "-shortest", "-movflags", "+faststart",
                        quiet]).returncode != 0:
                    return 500, {"error": "影片原聲靜音失敗"}
                out = quiet
            with open(out, "rb") as f:
                sha = self._store_blob(f.read(), "video/mp4")
            # 桌面版「在 Finder 中顯示」要一個有名字的檔（媒體庫裡是用雜湊命名的）：跟匯出一樣放在資料夾裡，回 path。
            # 0.2.10 VM：以前用 window.open 開，桌面版把它丟給系統的 Safari，顯示 missing local token
            kept_dir = os.path.join(st.data_dir, "merged")
            os.makedirs(kept_dir, mode=0o700, exist_ok=True)
            kept = os.path.join(kept_dir, "%s-%s.mp4" % (name, sha[:8]))
            if not os.path.exists(kept):
                shutil.copyfile(out, kept)
        except render.RenderError as e:
            return 409, {"error": str(e)}
        except (OSError, subprocess.SubprocessError):
            return 500, {"error": "合併失敗（ffmpeg 沒跑完）"}
        finally:
            shutil.rmtree(work, ignore_errors=True)
        return 200, {"src": "/api/local/media?sha=" + sha, "file": name + ".mp4", "lossless": lossless, "path": kept}

    def _agent_film(self, run):
        """交片預覽（agent_film_preview）：這一次拍的每一鏡有哪些版本、哪一版是定稿（以資料庫為準：人或 Agent 改挑過就照改的）、
        誰挑的；每一鏡都有定稿就接成一支（本機 ffmpeg、不花錢），回本機路徑。只讀這一次拍的 take，不碰別次。"""
        st = self.state
        if not st.agentloop_on():
            return self._json(501, self.state._with_unreadable({"error": AGENT_LOOP_OFF}, "agent_loop.json"))
        got = self._film_picks(run)
        if not got:
            return self._json(404, {"error": "沒有這一次拍片"})
        plan, rows, shots, files, missing = got
        out = {"run": run, "phase": plan["phase"], "project_id": plan["project_id"], "shots": shots, "film": None,
               "missing": missing}
        sync = self._film_sync(plan, shots, rows)
        if sync:
            out["mainline"] = sync
        if plan.get("seam_redo") is not None:           # 交片紀錄：接縫重做了幾次、預估花多少（STUDIO_LONG_FILM_SEAM_REDO）
            out["seam_redo"] = plan["seam_redo"]
            warn = ["%s 跟上一鏡 %s 的接縫沒有接上（SSIM %s）：因為你指定了首幀，所以沒有接上，也沒有自動重做；要接上就換掉那張首幀再拍這一鏡"
                    % (x["key"], x["after"], "—" if x.get("score") is None else "%.3f" % x["score"])
                    for x in plan["seam_redo"].get("skipped") or [] if x.get("reason") == "user_frame"]
            if warn:
                out["seam_warnings"] = warn
        if files and not missing:
            try:
                if len(files) == 1:
                    path, ctype = self._media_named(self._cache_job(files[0]))
                    out["film"] = {"src": "/api/download?id=" + files[0], "path": path, "content_type": ctype}
                else:
                    eff = film_settings.effective_env(st.data_dir)
                    mute, xf, af = mute_model_audio(None), film_seam_xfade(eff), film_seam_afade(eff)
                    code, f = (self._film_trimmed(files, plan, shots, mute, xf, af, env=eff)
                               or self._concat_jobs(files, "agent-film", mute=mute))
                    if code == 200 and xf is not None:
                        qc_rep = self._film_seam_qc(files, shots, f)
                        f = dict(f, seam_qc=qc_rep) if qc_rep else f
                    if code == 200:
                        out["film"] = f
                    else:
                        out["film_error"] = f.get("error")
            except ConsoleError as e:
                out["film_error"] = str(e)
        return self._json(200, out)

    def _film_trimmed(self, files, plan, shots, mute, xfade=None, afade=None, env=None):
        """交片接片去掉接力重複的那一格、接縫淡化 → (狀態碼, 回應)，或 None（呼叫端照舊 _concat_jobs）。
        STUDIO_FILM_SEAM_TRIM 沒開、或沒有一段是真的接力送的：不去格。開了：真的帶接力首幀送出的定稿（plan["relayed"]），開頭那一格就是上一段的最後一格，接起來會頓一下——
        走積木接、那幾段去掉第 1 格（postblocks transition 的 drop_first），回應多 seams_trimmed（鏡號）。
        xfade（film_seam_xfade() 的秒數，STUDIO_FILM_SEAM_XFADE 沒開是 None）：走積木接、每個接縫淡化，回應多 seam_xfade。
        兩樣都不做：None（xfade 是 None 時跟以前一模一樣）。
        積木失敗回 None（＝退回整段硬接），寫一行 [postblocks] fallback what=film_seam，回應沒有 seams_trimmed／seam_xfade。"""
        relayed = set(plan.get("relayed") or ())
        picked = [s for s in shots if s.get("picked")]
        drop = [i for i, s in enumerate(picked) if i and s["picked"] in relayed]
        if (os.environ if env is None else env).get(FILM_SEAM_TRIM_ENV, "").strip().lower() not in ("1", "on", "true"):
            drop = []
        if not drop and xfade is None and afade is None:
            return None
        try:
            code, out = self._concat_blocks(files, "agent-film", mute, drop, xfade, afade)
            reason = None if code == 200 else "status_%d" % code
        except ConsoleError:
            raise
        except Exception as e:                           # noqa: BLE001 —— 積木任何失敗都退回整段硬接
            code, out, reason = 0, None, "error:" + type(e).__name__
        if reason is None:
            out = dict(out, engine="blocks")
            if drop:
                out["seams_trimmed"] = [picked[i]["key"] for i in drop]
            if xfade is not None:
                out["seam_xfade"] = xfade
            if afade is not None:
                out["seam_afade"] = afade
            return code, (dict(out, muted=True) if mute else out)
        sys.stderr.write("[postblocks] %s\n" % json.dumps({"event": "fallback", "what": "film_seam", "reason": reason}))
        return None

    def _film_seam_qc(self, files, shots, film):
        """接縫品管報告（STUDIO_FILM_SEAM_XFADE 開著才量）：每個接縫「上一鏡用到的最後一格 vs 下一鏡用到的第一格」的 SSIM
        （postblocks.seam_check 的量法與門檻），加一張對照圖：上一鏡最後一格｜成品接縫中間那一格｜下一鏡第一格。
        **只量、只報告**：不合格的接縫只標 seam_jump，不重抽、不送任何上游請求（重抽要花錢，由人或 Agent 另外決定）。
        對照圖放在成品旁邊的「<成品>-seams/」資料夾。整個量不出來回 None（交片照常），寫一行 [postblocks] fallback what=seam_qc。"""
        import postblocks.seam_check as sc
        st = self.state
        try:
            picked = [s for s in shots if s.get("picked")]
            drop = [i for i in range(1, len(files)) if picked[i]["key"] in (film.get("seams_trimmed") or ())]
            xf = film.get("seam_xfade")
            paths = [os.path.join(st.media, self._cache_job(j)) for j in files]
            video = self._concat_spec_body(files, paths, drop=drop)["video"]
            frames = [self._concat_probe(p)["frames"] for p in paths]
            th = float(sc.SeamCheck.params["threshold"]["default"])
            img_dir = os.path.splitext(film["path"])[0] + "-seams"
            os.makedirs(img_dir, mode=0o700, exist_ok=True)
            seams, at = [], 0.0
            for k in range(len(files) - 1):
                a, b = video[k], video[k + 1]
                at += a["out"] - a["in"]
                last = max(0.0, a["out"] - (a["out"] / frames[k] if frames[k] else 1.0 / 24))
                score = sc.SeamCheck.ssim(st.ffmpeg, paths[k], last, paths[k + 1], b["in"])
                name = "seam%d" % (k + 1)
                img = os.path.join(img_dir, name + ".png")
                mid = at + (xf / 2.0 if xf else 0.0)
                r = subprocess.run([st.ffmpeg, "-hide_banner", "-loglevel", "error", "-y",
                                    "-ss", "%.3f" % last, "-i", paths[k], "-ss", "%.3f" % mid, "-i", film["path"],
                                    "-ss", "%.3f" % b["in"], "-i", paths[k + 1], "-filter_complex",
                                    "[0:v]scale=-2:180,setsar=1[a];[1:v]scale=-2:180,setsar=1[m];[2:v]scale=-2:180,setsar=1[b];"
                                    "[a][m][b]hstack=inputs=3", "-frames:v", "1", img],
                                   capture_output=True, timeout=60, stdin=subprocess.DEVNULL)
                ok = score is not None and score >= th
                seams.append({"seam": name, "from": picked[k]["key"], "to": picked[k + 1]["key"],
                              "ssim": None if score is None else round(score, 3), "ok": ok,
                              "defects": [] if ok else (["unreadable"] if score is None else ["seam_jump"]),
                              "image": img if r.returncode == 0 and os.path.exists(img) else None})
            return {"threshold": th, "xfade": xf, "seams": seams, "redo": "none",
                    "note": "只量不重抽：不合格的接縫只列出來，要不要重拍由人或 Agent 另外決定"}
        except Exception as e:                           # noqa: BLE001 —— 品管量不出來不影響交片
            sys.stderr.write("[postblocks] %s\n" % json.dumps({"event": "fallback", "what": "seam_qc",
                                                               "reason": "error:" + type(e).__name__}))
            return None

    def _film_picks(self, run):
        """這一次拍的每一鏡有哪些版本、哪一版是定稿 → (plan, rows, shots, files, missing)；沒有這一次 → None。
        交片預覽與迴圈做完時的寫回主線共用。"""
        st = self.state
        import agent_exec
        plan = agent_exec.film_shots(st.data_dir, run)
        if not plan:
            return None
        mine = {t for s in plan["shots"] for t in s["takes"]}
        rows = []
        if plan["project_id"] and mine:
            rows = [r for r in st.db.run(lambda c, u: takes.list_takes(c, u, plan["project_id"], limit=500)) if r["id"] in mine]
        shots, files, missing = [], [], []
        for n, s in enumerate(plan["shots"], 1):
            ts = sorted((r for r in rows if r["shot_key"] == s["key"]), key=lambda r: r.get("attempt") or 0)
            vs = [{"take": r["id"], "attempt": r.get("attempt"), "status": r["status"], "qc_ok": r.get("qc_ok"),
                   "picked": bool(r.get("picked")), "picked_by": r.get("picked_by") if r.get("picked") else None,
                   "job_id": r.get("job_id"),
                   "src": "/api/download?id=" + r["job_id"] if r.get("job_id") and r["status"] == "ready" else None}
                  for r in ts]
            pick = next((v for v in vs if v["picked"] and v["src"]), None)
            shots.append({"n": n, "key": s["key"], "picked": pick and pick["take"], "picked_by": pick and pick["picked_by"],
                          "versions": vs})
            if pick:
                files.append(pick["job_id"])
            else:
                missing.append(s["key"])
        return plan, rows, shots, files, missing

    def _film_sync(self, plan, shots, rows):
        """Agent 拍好的片接進主線（0.2.18 VM F1）：每一鏡的定稿合併寫回作品的分鏡（sb_<作品>）、ui2 的片子清單（jobs）
        與進度（simple_works[作品]），人才能在主線接著改鏡、配音、匯出。**先讀再合併**：人自己拍的片一支都不動；
        已經有同一個 job 的不重複加；改挑定稿只把 applied 換到新的那支，舊的 agent_ 那支留著（舊的不刪）。
        寫回的都是已經送過、付過的件，主線第 4 步看到每一鏡都有完成的片就不會再報價。
        分鏡鏡數對不上時不硬對：unmatched＝沒對上的鏡數，message 給面板顯示。寫不進去只回 error，不影響交片預覽。
        → {"synced", "unmatched", "message"?, "error"?} 或 None（沒有作品、或還沒有任何定稿）"""
        pid = plan.get("project_id")
        picks = [(n, s, next((r for r in rows if r["id"] == s.get("picked")), None)) for n, s in enumerate(shots)]
        picks = [(n, s, r) for n, s, r in picks if r and r.get("job_id")]
        if not pid or not picks:
            return None
        segs = plan.get("shots") or []
        request, model = str(plan.get("request") or ""), str(plan.get("model") or "")

        def run_sync(c, u):
            bkey = studio_store.board_key(pid)
            board = studio_store.kv_get(c, u, bkey).get("value")
            made = False
            if not (isinstance(board, list) and board):
                board = studio_store.normalize_shots([{"prompt": str(g.get("prompt") or request or "（Agent 拍片）")[:studio_store.WORK_PROMPT_MAX],
                                                        "seconds": g.get("seconds")} for g in segs])
                studio_store.kv_put(c, u, bkey, board)
                made = True
            matched = len(board) == len(segs)
            jobs = studio_store.kv_get(c, u, "jobs").get("value")
            jobs = jobs if isinstance(jobs, list) else []
            works = studio_store.kv_get(c, u, "simple_works").get("value")
            works = works if isinstance(works, dict) else {}
            w = works.get(pid) if isinstance(works.get(pid), dict) else {"v": 2, "step": 1, "story": "", "aspect": "9:16",
                                                                          "shots": [], "jobs": [], "exported": False, "done": {}}
            wj = w.get("jobs") if isinstance(w.get("jobs"), list) else []
            before = json.dumps([board, jobs, works.get(pid)], sort_keys=True, ensure_ascii=False, default=str)
            synced = 0
            for n, s, r in (picks if matched else []):
                sid = board[n].get("sid") if isinstance(board[n], dict) else None
                if not sid:
                    continue
                job, uid = r["job_id"], "agent_" + r["id"]
                for j in jobs:                   # 同一鏡舊的 agent_ 定稿：只把 applied 拿掉（換到新的那支），整筆留著
                    if isinstance(j, dict) and str(j.get("uid", "")).startswith("agent_") and j.get("uid") != uid \
                            and (j.get("applied") or {}).get("sid") == sid:
                        j.pop("applied", None)
                hit = next((j for j in jobs if isinstance(j, dict) and j.get("id") == job), None)
                if hit is None:
                    g = segs[n] if n < len(segs) else {}
                    jobs.insert(0, {"uid": uid, "id": job, "status": "completed", "src": "/api/download?id=" + job,
                                    "file": job + ".mp4", "model": model,
                                    "payload": {"model": model, "prompt": g.get("prompt") or "", "seconds": g.get("seconds")},
                                    "ts": int(time.time() * 1000), "applied": {"sid": sid},
                                    "agent": {"run": plan.get("run"), "take": r["id"]}})
                elif str(hit.get("uid", "")).startswith("agent_"):
                    hit["applied"] = {"sid": sid}      # 人自己拍的那一支（不是 agent_）不改它的 applied
                    uid = hit["uid"]
                else:
                    uid = hit.get("uid") or uid
                if not any(isinstance(x, dict) and x.get("uid") == uid and x.get("sid") == sid for x in wj):
                    wj.insert(0, {"uid": uid, "sid": sid})
                synced += 1
            w["jobs"] = wj
            if not str(w.get("story") or "").strip() and request:
                w["story"] = request
            if synced and isinstance(w.get("step"), int) and w["step"] < 5:
                w["step"] = 5                    # 生成做完了：停在第 5 步（聲音）；已經更後面就不往回改
            works[pid] = w
            changed = made or before != json.dumps([board, jobs, w], sort_keys=True, ensure_ascii=False, default=str)
            if changed:                          # 沒有變動就不寫（交片預覽會被重複呼叫）
                studio_store.kv_put(c, u, "jobs", jobs)
                studio_store.kv_put(c, u, "simple_works", works)
            return synced, (0 if matched else len(segs)), made, changed
        try:
            synced, unmatched, made, changed = self.state.db.run(run_sync)
        except studio_store.StoreError as e:
            return {"synced": 0, "unmatched": 0, "error": "寫回主線失敗：%s" % e}
        out = {"synced": synced, "unmatched": unmatched}
        if made:
            out["board_created"] = True
        if unmatched:
            out["message"] = "有 %d 鏡沒對上分鏡（這部作品的分鏡鏡數跟 Agent 拍的不一樣），請到主線第 4 步手動指定" % unmatched
        if changed:                              # 開著的工作台：重讀這三個 KV 再合併（ui2 那一段由畫面接）
            st = self.state
            with st.lock:
                now = datetime.datetime.now(datetime.timezone.utc)
                if st.activity and datetime.datetime.fromisoformat(st.activity[-1]["at"]) >= now:
                    now = datetime.datetime.fromisoformat(st.activity[-1]["at"]) + datetime.timedelta(microseconds=1)
                st.activity.append({"id": "act_" + secrets.token_hex(8), "at": now.isoformat(timespec="microseconds"),
                                    "tool": "agent_film", "ok": True, "note": "Agent 拍的 %d 鏡接進主線" % synced, "ref": pid,
                                    "action": "film_sync", "args": {"project_id": pid, "run": plan.get("run")},
                                    "token_name": "Agent"})
                del st.activity[:-ACTIVITY_MAX]
        return out

    def _image_names(self, model):
        """送件模型的各種寫法：原字串，加上 call() 會換成的 /v2 ref（usage 的 model 是 ref）。"""
        names = {model}
        if upstream.needs_ref(model):
            try:
                names.add(upstream.ref_from_catalog(model, self.state.models_cached()[0]))
            except ConsoleError:
                pass
        return names

    def _image_recover(self, body, started):
        """生圖逾時或斷線：照 IMAGE_RECOVER 去上游找這一張 → (找回的回應 或 None, outcome 或 None)。
        off 不讀 usage、回 (None, None)；shadow 只記結果、回 (None, None)（回應跟 off 一樣）；
        on 剛好一筆而且拿得到網址才回那份回應。只讀、不重送。"""
        mode = image_recover_mode()
        if mode == "off":
            return None, None
        model = str(body.get("model") or "")[:120]
        got, outcome, iid = upstream.recover_image(lambda p: self.state.call(p, timeout=TIMEOUT),
                                                   self._image_names(model), started, int(time.time()))
        rec = {"at": started, "model": model, "mode": mode, "outcome": outcome}
        if iid:
            rec["id"] = iid
        try:
            with self.state.media_lock:
                old = self.state.db.run(studio_store.kv_get, "image_recover_log")["value"]
                lst = (old if isinstance(old, list) else []) + [rec]
                self.state.db.run(studio_store.kv_put, "image_recover_log", lst[-IMAGE_RECOVER_KEPT:])
        except studio_store.StoreError:
            pass
        if mode != "on":
            return None, None
        return (got, None) if got is not None else (None, outcome)

    def _image_lost(self, body, started, outcome=None):
        """生圖等不到回應：圖拿不回來（上游沒有可查的 id），但要能對帳——
        記下時間與模型（不記 prompt、不記金鑰），告訴使用者去「用量」對那個時間點有沒有扣。
        outcome（IMAGE_RECOVER=on 找過但沒有唯一一筆）：改說「可能已生成，到 AppleToken 用量頁查」。"""
        model = str(body.get("model") or "")[:120]
        rec = {"at": started, "model": model, "n": body.get("n") if isinstance(body.get("n"), int) else 1}
        try:
            with self.state.media_lock:
                got = self.state.db.run(studio_store.kv_get, "image_timeouts")["value"]
                lst = (got if isinstance(got, list) else []) + [rec]
                self.state.db.run(studio_store.kv_put, "image_timeouts", lst[-IMAGE_TIMEOUTS_KEPT:])
        except studio_store.StoreError:
            pass
        when = time.strftime("%H:%M", time.localtime(started))
        if outcome:
            return self._json(504, {
                "error": ("等不到這張圖（%s 送出的 %s）。可能已經生成了，但用量紀錄裡找不到唯一對得上的一筆，不替你猜；"
                          "請到 AppleToken 的用量頁查 %s 之後的圖片紀錄。" % (when, model or "圖片", when)),
                "maybe_billed": True, "submitted_at": started, "model": model, "recover": outcome})
        return self._json(504, {
            "error": ("等不到這張圖（%s 送出的 %s）。AppleToken 的生圖沒有可以回頭查的編號，圖拿不回來；"
                      "額度可能已經扣了，請到 AppleToken 的用量紀錄對 %s 之後的圖片那一筆，扣了的話請聯絡 AppleToken。"
                      % (when, model or "圖片", when)),
            "maybe_billed": True, "submitted_at": started, "model": model})

    def _asset_upload(self, body):
        st = self.state
        src = body.get("source")
        if not isinstance(src, str) or not src:
            return self._json(400, {"error": "缺少 source"})
        payload = {"source": src}
        for k in ("name", "type"):
            if isinstance(body.get(k), str) and body[k].strip():
                payload[k] = body[k].strip()
        if isinstance(body.get("tags"), list):
            payload["tags"] = body["tags"]
        try:
            r = st.call("/assets", payload=payload, timeout=GENERATE_TIMEOUT)
        except ConsoleError as e:
            return self._err(e, with_hints=False)
        out = dict(r) if isinstance(r, dict) else {"data": r}
        out["original"] = self._keep_original(out.get("id"), src)
        return self._json(200, out)

    # ── 素材的名稱與標籤（本機版）：上游那份不動，改的值存在 SQLite 的 local_asset_meta，列的時候疊上去 ──
    ASSET_TAGS_MAX, ASSET_TAG_LEN, ASSET_NAME_LEN = 20, 40, 120

    def _image_outpaint(self, body):
        """畫面外擴（本機版，同網頁版的形狀；付款方只有自己的金鑰，人按下去就算確認）：
        原圖置中補白 → 上游 /images/edits（遮罩只蓋補的地方）→ 原圖整塊蓋回 → 存成新素材。quote:true 只回價錢與尺寸。"""
        import outpaint                          # 用到才載入（網頁版也用同一份）
        st = self.state
        if st.ffmpeg and st.ffprobe:
            outpaint.FFMPEG, outpaint.FFPROBE = st.ffmpeg, st.ffprobe
        body = dict(body) if isinstance(body, dict) else {}
        body.pop("payer", None)
        try:
            req = outpaint.check_request(body)
        except outpaint.OutpaintError as e:
            return self._json(e.code, {"error": e.message})
        if not outpaint.available():
            return self._json(503, {"error": "這台找不到 ffmpeg，外擴做不了"})
        try:
            listing, _stale = st.models_cached()
            entry = qc.find_entry(listing, outpaint.MODEL)
        except ConsoleError:
            entry = None
        if entry is None:
            return self._json(503, {"error": "目前可用的模型裡沒有畫面外擴（%s），所以沒有送出" % outpaint.MODEL,
                                    "payer": "own_key"})
        cost = outpaint.request_price(entry)
        try:
            if req["asset_id"]:
                resp = st.call("/assets/%s/content" % req["asset_id"], stream=True, timeout=60)
                try:
                    src_raw = resp.read(OUTPAINT_MAX + 1)
                finally:
                    resp.close()
            else:
                m = re.match(r"^data:image/(?:png|jpe?g);base64,(.*)$", req["source"], re.S | re.I)
                src_raw = base64.b64decode(m.group(1)) if m else b""
            if not src_raw or len(src_raw) > OUTPAINT_MAX:
                return self._json(413 if src_raw else 400, {"error": "原圖讀不出來或太大（上限 %d MB）" % (OUTPAINT_MAX >> 20)})
            geo, canvas, mask = outpaint.prepare(src_raw, req["aspect"])
        except ConsoleError as e:
            return self._json(e.code if 400 <= e.code < 600 else 502, {"error": "原圖拿不到：%s" % e.body})
        except (binascii.Error, ValueError):
            return self._json(400, {"error": "原圖讀不出來（要是 PNG 或 JPEG 的 data URI）"})
        except outpaint.OutpaintError as e:
            return self._json(e.code, {"error": e.message})
        shape = {"aspect": req["aspect"], "model": outpaint.MODEL, "sides": geo["sides"],
                 "source_size": {"w": geo["w"], "h": geo["h"]}, "canvas": {"w": geo["W"], "h": geo["H"]},
                 "offset": {"x": geo["x"], "y": geo["y"]}, "payer": "own_key"}
        if body.get("quote"):
            return self._json(200, dict(shape, est_cost=cost, unit="request"))
        uri = lambda raw: "data:image/png;base64," + base64.b64encode(raw).decode()    # noqa: E731
        try:
            out = st.call("/images/edits", payload=dict(req["extra"], model=outpaint.MODEL, prompt=req["prompt"],
                                                         image=uri(canvas), mask=uri(mask)), timeout=GENERATE_TIMEOUT)
        except ConsoleError as e:
            return self._err(e)
        it = (out.get("data") or [None])[0] if isinstance(out, dict) else None
        it = it if isinstance(it, dict) else {}
        try:
            if isinstance(it.get("b64_json"), str) and it["b64_json"]:
                result = base64.b64decode(it["b64_json"])
            elif isinstance(it.get("url"), str) and it["url"].startswith("data:"):
                result = base64.b64decode(it["url"].split(",", 1)[1])
            else:
                return self._json(502, {"error": "上游沒有回圖片", "payer": "own_key"})
            final = outpaint.paste_back(result, src_raw, geo)
        except (binascii.Error, ValueError):
            return self._json(502, {"error": "上游回的圖片解不開", "payer": "own_key"})
        except outpaint.OutpaintError as e:
            return self._json(502, {"error": "外擴已完成，但貼回原圖失敗：%s" % e.message, "payer": "own_key"})
        payload = {"source": uri(final), "name": outpaint.asset_name(req["aspect"], req["asset_id"]),
                   "tags": outpaint.asset_tags(req["aspect"], req["asset_id"])}
        try:
            try:
                asset = st.call("/assets", payload=payload, timeout=GENERATE_TIMEOUT)
            except ConsoleError as e:
                if e.code != 400:
                    raise
                payload.pop("tags")                 # 標籤被上游的規則擋下：名字裡已經帶著原圖 id
                asset = st.call("/assets", payload=payload, timeout=GENERATE_TIMEOUT)
        except ConsoleError as e:
            return self._json(502, {"error": "外擴已完成，但存成素材失敗：%s" % with_hint(e), "payer": "own_key"})
        aid = str(asset.get("id") or "") if isinstance(asset, dict) else ""
        res = dict(shape, asset=asset, reference="asset://" + aid if aid else "")
        if isinstance(out.get("id"), str):
            res["upstream_id"] = out["id"]
        res["from"] = {"asset": req["asset_id"], "reference": "asset://" + req["asset_id"] if req["asset_id"] else "",
                       "sha256": hashlib.sha256(src_raw).hexdigest()}
        return self._json(200, res)

    def _asset_upstream(self, path, body):
        """素材刪除與預簽直傳（同網頁版的形狀；本機只有自己的金鑰，不用挑付款方）。刪除只給人。"""
        st = self.state
        try:
            if path == "/api/assets/delete":
                if not self._human():            # _gate 已經擋了（不在 AGENT_ALLOWED），這裡再守一道：刪了找不回來
                    return self._json(403, {"error": "刪除素材要你本人在 App 裡按"})
                aid = str(body.get("id") or "").strip()
                if not ASSET_ID.match(aid):      # 比對過才接進網址（id 帶 ../ 就會指到別的地方）
                    return self._json(400, {"error": "素材 id 的格式不對"})
                st.call("/assets/" + aid, method="DELETE")

                def drop(c, _u):
                    with c.cursor() as cur:
                        cur.execute("DELETE FROM local_asset_meta WHERE asset_id = %s", (aid,))
                try:
                    st.db.run(drop)              # 本機改過的名稱、標籤一起拿掉（上游已經沒有這個素材）
                except studio_store.StoreError:
                    pass
                return self._json(200, {"ok": True, "id": aid})
            if path == "/api/assets/uploads":
                mime = body.get("mime")
                if not isinstance(mime, str) or not mime.strip() or len(mime) > 100:
                    return self._json(400, {"error": "缺少 mime（例如 image/png、video/mp4）"})
                payload = {"mime": mime.strip()}
                if isinstance(body.get("name"), str) and body["name"].strip():
                    payload["name"] = body["name"].strip()[:self.ASSET_NAME_LEN]
                if isinstance(body.get("tags"), list):
                    payload["tags"] = [t for t in body["tags"] if isinstance(t, str)][:self.ASSET_TAGS_MAX]
                r = st.call("/assets/uploads", payload=payload)
                if not (isinstance(r, dict) and UPLOAD_ID.match(str(r.get("id") or ""))):
                    raise ConsoleError(502, "上游沒回直傳 id")
                return self._json(201, r)
            upid = str(body.get("id") or "").strip()
            if not UPLOAD_ID.match(upid):
                return self._json(400, {"error": "直傳 id 的格式不對"})
            return self._json(200, st.call("/assets/uploads/%s/complete" % upid, payload={}))
        except ConsoleError as e:
            return self._err(e, with_hints=False)

    def _asset_update(self, body):
        aid = str(body.get("id") or "").strip()
        if not ASSET_ID.match(aid):
            return self._json(400, {"error": "素材 id 的格式不對"})
        patch = {}
        if "name" in body and (body["name"] is None or isinstance(body["name"], str)):
            patch["name"] = None if body["name"] is None else body["name"].strip()[:self.ASSET_NAME_LEN]
        if isinstance(body.get("tags"), list):
            tags = [t.strip() for t in body["tags"] if isinstance(t, str) and t.strip()]
            if len(tags) > self.ASSET_TAGS_MAX or any(len(t) > self.ASSET_TAG_LEN for t in tags):
                return self._json(400, {"error": "標籤最多 %d 個、每個 %d 字以內" % (self.ASSET_TAGS_MAX, self.ASSET_TAG_LEN)})
            patch["tags"] = list(dict.fromkeys(tags))
        if not patch:
            return self._json(400, {"error": "要帶 name 或 tags"})

        def put(c, _u):
            with c.cursor() as cur:
                cur.execute("SELECT patch FROM local_asset_meta WHERE asset_id = %s", (aid,))
                row = cur.fetchone()
                merged = dict((row[0] if row else None) or {}, **patch)
                cur.execute("INSERT INTO local_asset_meta (asset_id, patch) VALUES (%s, %s) ON CONFLICT (asset_id) DO UPDATE "
                            "SET patch = excluded.patch, updated_at = now()",
                            (aid, json.dumps(merged, ensure_ascii=False)))
                return merged
        merged = self.state.db.run(put)
        return self._json(200, dict({"id": aid, "local": True}, **merged))

    # ── 對話即介面（local/chat_thread.py；STUDIO_UI_V2_CHAT，預設關）──
    #    GET  ?after=<id>&author=human|agent  讀對話串（Agent 的 chat_inbox 帶 author=human）
    #    POST {text}                          人在 App 裡說話（只收文字）
    #    POST {text?, card?}                  Agent 經 chat_post 說話（文字＋最多一張卡；卡片只收元件表裡 inline 的 id）
    def _chat_get(self, q):
        if not chat_thread.on():
            return self._json(404, {"error": chat_thread.OFF})
        try:
            after = int((q.get("after") or ["0"])[0] or 0)
            limit = int((q.get("limit") or [str(chat_thread.LIST_MAX)])[0] or chat_thread.LIST_MAX)
        except ValueError:
            return self._json(400, {"error": "after、limit 要是整數"})
        author = (q.get("author") or [""])[0] or None
        if author and author not in chat_thread.AUTHORS:
            return self._json(400, {"error": "author 只收 human 或 agent"})
        return self._json(200, dict(chat_thread.listing(self.state.db, after, author, limit), on=True))

    def _providers_post(self, body):
        if not provider_registry.on():
            return self._json(404, {"error": "供應商模組沒有開（STUDIO_PROVIDER_MODULES）"})
        st = self.state
        import provider_flow
        try:
            return self._json(200, st.provider_flow().handle(body, st.providers()))
        except provider_flow.FlowError as e:
            return self._json(e.status, e.body)

    def _chat_post(self, body):
        if not chat_thread.on():
            return self._json(404, {"error": chat_thread.OFF})
        human = self._human()
        try:
            if human:
                if body.get("card") is not None:
                    return self._json(400, {"error": "卡片只有 Agent 能放（chat_post）；你在 App 裡只送文字"})
                text, card = chat_thread.clean_text(body.get("text")), None
            else:
                comps = ui_desc_components() if ui_desc_actions() else {}
                card = chat_thread.clean_card(body.get("card"), comps)
                text = chat_thread.clean_text(body.get("text"), required=card is None)
        except chat_thread.ChatError as e:
            return self._json(400, {"error": str(e)})
        msg = chat_thread.add(self.state.db, "human" if human else "agent", text, card)
        return self._json(200, {"message": msg})

    def _asset_overlay(self, got, tag=None):
        """上游的素材清單疊上本機改過的名稱與標籤；tag 照疊過的標籤篩。"""
        if not isinstance(got, dict) or not isinstance(got.get("data"), list):
            return got

        def read(c, _u):
            with c.cursor() as cur:
                cur.execute("SELECT asset_id, patch FROM local_asset_meta")
                return {r[0]: r[1] for r in cur.fetchall()}
        meta = self.state.db.run(read)
        items = [dict(x, **meta[x["id"]]) if isinstance(x, dict) and x.get("id") in meta else x for x in got["data"]]
        if tag:
            items = [x for x in items if isinstance(x, dict) and tag in (x.get("tags") or [])]
        return dict(got, data=items)

    def _qc_estimate_local(self, frames):
        """驗片查價（feat/qc-estimate）：免費、唯讀。本機只有自己的金鑰（own_key）：回 qc.price_cap 的 USD 上限，
        跟 _qc 的預扣上限同一個數；查不到單價回 503（畫面退回「會產生費用」那句，不擋驗片）。"""
        n = qc.estimate_frames(frames)
        if n is None:
            return self._json(400, {"error": "frames 要 1～%d" % qc.MAX_FRAMES})
        try:
            listing, _ = self.state.models_cached()
            cap = qc.price_cap(qc.find_entry(listing, qc.MODEL), n)
        except ConsoleError:
            cap = None
        if cap is None:
            return self._json(503, {"error": "查不到驗片模型 %s 的單價" % qc.MODEL, "payer": "own_key"})
        return self._json(200, {"payer": "own_key", "model": qc.MODEL, "frames": n, "cap_usd": cap, "upper_bound": True})

    def _qc_rating_local(self, job):
        """驗片評分（本機版，唯讀）：這支 job 的 take 在本機記的品管報告；不打上游、不花錢。"""
        if not isinstance(job, str) or not ID.match(job):
            return self._json(400, {"error": "job 不合法（上游的影片 id）"})
        t = self.state.db.run(lambda c, u: takes.by_job(c, u, job))
        if not t:
            return self._json(404, {"error": "本機沒有這支片的品管紀錄（還沒驗過，或不是在這台拍的）"})
        return self._json(200, {"job": job, "source": "local", "take": t["id"], "shot_key": t.get("shot_key"),
                                "rating": {"ok": t.get("qc_ok"), "reports": t.get("qc") or []}})

    def _keep_original(self, aid, src):
        """原檔留一份在本機資料夾（之後當參考圖用，不用再跟上游拿）。"""
        m = DATA_URI.match(src)
        if not (isinstance(aid, str) and ASSET_ID.match(aid) and m):
            return "off"
        try:
            raw = base64.b64decode(src[m.end():], validate=True)
        except (ValueError, TypeError):
            return "off"
        if len(raw) > ORIGINAL_MAX:
            return "off"
        p = os.path.join(self.state.originals, aid)
        with open(p, "wb") as f:
            f.write(raw)
        with open(p + ".json", "w", encoding="utf-8") as f:
            json.dump({"mime": m.group(1), "sha256": hashlib.sha256(raw).hexdigest(), "bytes": len(raw)}, f)
        return "local"

    # ── AI 分鏡（報價→確認），計價規則與解析共用 storyboard／qc ──
    def _storyboard_quote(self, body):
        st = self.state
        try:
            q = storyboard.check_quote(body)
        except storyboard.SBError as e:
            return self._json(e.code, {"error": str(e)})
        if not st.key():
            return self._json(409, NO_KEY)
        cap = None
        try:
            listing, _ = st.models_cached()
            entry = qc.find_entry(listing, storyboard.model_of(q))
            if not storyboard.text_entry_ok(entry) and body.get("text_model"):
                return self._json(400, {"error": "目錄裡沒有你選的文字模型 %s，請到「付款與金鑰」重新選" % storyboard.model_of(q)})
            cap = storyboard.price_cap(entry, q) if entry else None
        except ConsoleError:
            pass
        if body.get("dry_run"):
            return self._json(200, {"object": "storyboard.estimate", "payer": "own_key",
                                    "model": storyboard.model_of(q), "shots": q.get("shots")})
        ref = storyboard.new_ref()
        with st.lock:
            now = time.monotonic()
            for k in [k for k, v in st.sb.items() if now - v["t"] > SB_QUOTE_TTL * 2]:
                st.sb.pop(k, None)
            st.sb[ref] = {"q": q, "t": now, "status": "quoted", "result": None}
        out = {
            "object": "storyboard.confirmation", "status": "needs_confirmation", "quote_id": ref,
            "payer": "own_key", "model": storyboard.model_of(q), "shots": q.get("shots"),
            "expires_in": SB_QUOTE_TTL,
            "estimate": {"upstream_cost_max": str(cap) if cap is not None else None},
            "note": "用你自己的 AppleToken 金鑰，AppleToken 依實際用量收費"}
        if not self._human():                    # 只有開了 full 的 Agent 到得了這裡（_gate）
            out["approval"] = self._agent_card("storyboard", ref, cap, SB_QUOTE_TTL, {
                "model": storyboard.model_of(q), "prompt": str(q.get("story") or "")[:280], "shots": q.get("shots")})
            if self._direct_refused(out["approval"]):
                return None
            if out["approval"].get("direct"):
                out["direct"] = True
        return self._json(200, out)

    def _storyboard(self, body):
        st = self.state
        qid = body.get("quote_id")
        if not isinstance(qid, str) or not storyboard.QUOTE_ID.match(qid):
            return self._json(400, {"error": "quote_id 不合法"})
        with st.lock:
            s = st.sb.get(qid)
            if s is None:
                return self._json(409, {"error": "找不到這張報價，請重新報價"})
            if s["status"] == "done":
                return self._json(200, dict(s["result"], cached=True))
            if not body.get("confirm"):
                s["status"] = "cancelled"
                return self._json(200, {"status": "cancelled", "quote_id": qid})
            if not self._human() and not getattr(self, "_via_card", False):
                return self._json(409, {"error": _AGENT_NO_CONFIRM})
            if time.monotonic() - s["t"] > SB_QUOTE_TTL:
                return self._json(409, {"error": "這張報價已逾時，請重新報價"})
            if s["status"] != "quoted":
                return self._json(409, {"error": "這張報價已經送出過了"})
            s["status"] = "running"
        q = s["q"]
        shots, usage, cost = None, {}, None
        try:
            for _ in range(2):
                resp = st.call("/chat/completions", payload=storyboard.chat_payload(q), timeout=GENERATE_TIMEOUT)
                u = resp.get("usage") if isinstance(resp, dict) and isinstance(resp.get("usage"), dict) else {}
                for k in ("prompt_tokens", "completion_tokens", "total_tokens"):
                    if isinstance(u.get(k), int):
                        usage[k] = usage.get(k, 0) + u[k]
                c = qc.charged_of(resp)
                if c is not None:
                    cost = (cost or 0) + c
                shots = storyboard.parse_result(resp, q)
                if shots:
                    break
        except ConsoleError as e:
            with st.lock:
                s["status"] = "quoted"
            if e.timed_out:
                return self._json(504, {"error": "AI 分鏡逾時，請再報價一次", "payer": "own_key", "timed_out": True})
            return self._err(e, payer="own_key")
        if not shots:
            with st.lock:
                s["status"] = "failed"
            return self._json(502, {"error": "AI 這次沒有" + storyboard.fail_what(q) + "（試了兩次）；用的是你自己的金鑰，"
                                             "AppleToken 可能已照用量收費，請換個說法再試",
                                    "payer": "own_key", "invalid_output": True})
        result = {"object": "storyboard.result", "quote_id": qid, "payer": "own_key",
                  "model": storyboard.model_of(q), **storyboard.result_fields(shots, q)}
        if usage:
            result["usage"] = usage
        if cost is not None:
            result["upstream_cost"] = str(cost)
        with st.lock:
            s.update(status="done", result=result)
        return self._json(200, result)

    # ── 打字就生道具（報價→確認），提示詞、解析、上限共用 text_prop（網頁同一份）；只給人、用你自己的金鑰 ──
    def _text_prop_quote(self, body):
        st = self.state
        try:
            q = text_prop.check_quote(body)
        except text_prop.TPError as e:
            return self._json(e.code, {"error": e.message})
        if not st.key():
            return self._json(409, NO_KEY)
        cap = typ = None
        try:
            listing, _ = st.models_cached()
            prices = qc.unit_prices(qc.find_entry(listing, text_prop.MODEL))
            cap, typ = text_prop.price_cap(prices, q), text_prop.typical_cost(prices, q)
        except ConsoleError:
            pass
        ref = text_prop.new_ref()
        with st.lock:
            now = time.monotonic()
            for k in [k for k, v in st.sp.items() if now - v["t"] > SB_QUOTE_TTL * 2]:
                st.sp.pop(k, None)
            st.sp[ref] = {"q": q, "t": now, "status": "quoted", "result": None}
        return self._json(200, {
            "object": "text_prop.confirmation", "status": "needs_confirmation", "quote_id": ref,
            "payer": "own_key", "expires_in": SB_QUOTE_TTL,
            "estimate": {"upstream_cost_max": str(cap) if cap is not None else None,
                         "upstream_cost_typical": str(typ) if typ is not None else None}})

    def _text_prop(self, body):
        st = self.state
        qid = body.get("quote_id")
        if not isinstance(qid, str) or not text_prop.QUOTE_ID.match(qid):
            return self._json(400, {"error": "這張報價不對，請重新報價"})
        with st.lock:
            s = st.sp.get(qid)
            if s is None:
                return self._json(409, {"error": "找不到這張報價，請重新報價"})
            if s["status"] == "done":
                return self._json(200, dict(s["result"], cached=True))
            if not body.get("confirm"):
                s["status"] = "cancelled"
                return self._json(200, {"status": "cancelled", "quote_id": qid})
            if time.monotonic() - s["t"] > SB_QUOTE_TTL:
                return self._json(409, {"error": "這張報價已逾時，請重新報價"})
            if s["status"] != "quoted":
                return self._json(409, {"error": "這張報價已經送出過了"})
            s["status"] = "running"
        q = s["q"]                                      # 只用報價時存的字，不吃這一趟帶來的
        if not st.key():
            with st.lock:
                s["status"] = "quoted"
            return self._json(409, NO_KEY)
        prop, usage, cost = None, {}, None
        try:
            for _ in range(2):                          # 輸出不合法重試一次
                resp = st.call("/chat/completions", payload=text_prop.chat_payload(q), timeout=GENERATE_TIMEOUT)
                u = resp.get("usage") if isinstance(resp, dict) and isinstance(resp.get("usage"), dict) else {}
                for k in ("prompt_tokens", "completion_tokens", "total_tokens"):
                    if isinstance(u.get(k), int):
                        usage[k] = usage.get(k, 0) + u[k]
                c = qc.charged_of(resp)
                if c is not None:
                    cost = (cost or 0) + c
                prop = text_prop.parse_prop(resp, q)
                if prop:
                    break
        except ConsoleError as e:
            with st.lock:
                s["status"] = "quoted"
            if e.timed_out:
                return self._json(504, {"error": "逾時了，請再試一次", "payer": "own_key", "timed_out": True})
            return self._err(e, payer="own_key")
        if not prop:
            with st.lock:
                s["status"] = "failed"
            return self._json(502, {"error": "這次沒做出來（試了兩次）；用的是你自己的金鑰，可能已照用量收費，換個說法再試",
                                    "payer": "own_key", "invalid_output": True})
        result = {"object": "text_prop.result", "quote_id": qid, "payer": "own_key", "prop": prop}
        if usage:
            result["usage"] = usage
        if cost is not None:
            result["upstream_cost"] = str(cost)
        with st.lock:
            s.update(status="done", result=result)
        return self._json(200, result)

    # ── 聲音：配音（/audio/speech，同步回音檔）、配樂（/music/generations）──
    # 上游沒有確認單，報價→確認由這裡自己做（跟正式站同一套，只是暫存在記憶體、沒有扣點）。
    def _audio(self, body, kind):
        st = self.state
        body = dict(body)
        body.pop("payer", None)
        if body.get("quote_id"):
            return self._audio_confirm(str(body.get("quote_id") or "").strip(), bool(body.get("confirm")), kind)
        fields = upstream.TTS_FIELDS if kind == "tts" else upstream.MUSIC_FIELDS
        extra = sorted(set(body) - set(fields))
        if extra:
            return self._json(400, {"error": "%s不收這些欄位：%s" % ("配音" if kind == "tts" else "配樂", "、".join(extra))})
        if kind == "tts":
            text = body.get("input")
            if not isinstance(text, str) or not text.strip():
                return self._json(400, {"error": "缺少要念的台詞（input）"})
            if len(text) > upstream.TTS_MAX_CHARS:
                return self._json(400, {"error": "一次最多 %d 個字" % upstream.TTS_MAX_CHARS})
        if not isinstance(body.get("model"), str) or not upstream.MODEL_ID.match(body["model"]):
            return self._json(400, {"error": "缺少%s模型（model）" % ("配音" if kind == "tts" else "配樂")})
        if kind == "music" and not (isinstance(body.get("lyrics"), str) and body["lyrics"].strip()):
            return self._json(400, {"error": "缺少 lyrics（純配樂請帶 [Instrumental]）"})
        body["model"] = upstream.audio_model_ref(body["model"])
        if not st.key():
            return self._json(409, NO_KEY)
        cost, note = None, None
        try:
            q = st.call("/quote", payload=body)
            cost = q.get("est_cost", q.get("price")) if isinstance(q, dict) else None
        except ConsoleError as e:
            if 400 <= e.code < 500:
                return self._err(e)
            note = ("無法預先報價（上游這次沒回價格：%s）。確認送出後照 AppleToken 實際計費，"
                    "從你自己的 AppleToken 額度扣。" % e.code)
        ref = "au_" + secrets.token_hex(12)
        with st.lock:
            now = time.monotonic()
            for k in [k for k, v in st.audio.items() if now - v["t"] > 15 * 60]:
                st.audio.pop(k, None)
            st.audio[ref] = {"kind": kind, "payload": body, "t": now, "status": "quoted"}
        out = {"object": "audio.confirmation", "status": "needs_confirmation", "quote_id": ref, "kind": kind,
               "payer": "own_key", "provider": "appletoken",
               "estimate": {"upstream_cost": str(cost) if cost is not None else None}, "expires_in": 15 * 60}
        if kind == "tts":
            out["characters"] = len(body["input"])
        if note:
            out.update(quote_unavailable=True, note=note)
        if not self._human():                    # 只有開了 full 的 Agent 到得了這裡（_gate）
            summ = {"model": body["model"], "prompt": str(body.get("input") or body.get("prompt") or body.get("lyrics") or "")[:280]}
            out["approval"] = self._agent_card(kind, ref, cost, 15 * 60, summ)
            if self._direct_refused(out["approval"]):
                return None
            if out["approval"].get("direct"):
                out["direct"] = True
        return self._json(200, out)

    def _audio_confirm(self, qid, confirm, kind):
        st = self.state
        if not QID.match(qid):
            return self._json(400, {"error": "quote_id 不合法"})
        with st.lock:
            a = st.audio.get(qid)
            if a is None or a["kind"] != kind:
                return self._json(409, {"error": "找不到這張報價（或它已逾時），請重新報價"})
            if not confirm:
                st.audio.pop(qid, None)
                return self._json(200, {"status": "cancelled", "quote_id": qid})
            if a["status"] != "quoted":
                return self._json(409, {"error": "這張報價已經送出過了，不能再送一次"})
            if not self._human() and not getattr(self, "_via_card", False):
                return self._json(409, {"error": _AGENT_NO_CONFIRM})
            if time.monotonic() - a["t"] > 15 * 60:
                st.audio.pop(qid, None)
                return self._json(409, {"error": "這張報價已逾時，請重新報價"})
            a["status"] = "sent"
        try:
            if kind == "tts":
                meta = {}
                raw = st.call("/audio/speech", payload=a["payload"], raw=True, timeout=GENERATE_TIMEOUT, meta=meta)
                if not raw:
                    return self._json(502, {"error": "上游沒回音檔", "payer": "own_key"})
                audio = self._store_audio(raw, meta.get("content_type"))
                return self._json(200, {"payer": "own_key", "provider": "appletoken", "quote_id": qid, "audio": audio,
                                        "characters": meta.get("x-appletoken-characters"),
                                        "seconds": self._audio_seconds(audio)})
            r = st.call("/music/generations", payload=a["payload"], timeout=GENERATE_TIMEOUT)
        except ConsoleError as e:
            return self._err(e, payer="own_key")
        if not (isinstance(r, dict) and r.get("id")) or str(r.get("status")) in ("failed", "cancelled"):
            why = (r or {}).get("status") if isinstance(r, dict) and r.get("id") else "沒回 id"
            return self._json(502, {"error": "上游沒有生成配樂（%s）" % why, "payer": "own_key"})
        out = dict(r, payer="own_key", provider="appletoken", kind="music", quote_id=qid)
        if r.get("status") == "completed":
            try:
                meta = {}
                raw = st.call("/music/%s/content" % r["id"], raw=True, timeout=GENERATE_TIMEOUT, meta=meta)
                out["audio"] = self._store_audio(raw, meta.get("content_type"))
            except ConsoleError as e:
                out["audio_error"] = str(e.body)[:200]
        return self._json(200, out)

    def _music_get(self, path, mid):
        st = self.state
        if not ID.match(mid or ""):
            return self._json(400, {"error": "id 不合法"})
        try:
            if path == "/api/audio/music-status":
                return self._json(200, st.call("/music/" + mid))
            meta = {}
            raw = st.call("/music/%s/content" % mid, raw=True, timeout=GENERATE_TIMEOUT, meta=meta)
        except ConsoleError as e:
            return self._err(e, with_hints=False)
        if not raw:
            return self._json(502, {"error": "上游沒回音檔"})
        return self._json(200, {"id": mid, "audio": self._store_audio(raw, meta.get("content_type"))})

    AUDIO_TYPES = ("audio/mpeg", "audio/mp3", "audio/wav", "audio/x-wav", "audio/wave", "audio/flac",
                   "audio/ogg", "audio/aac", "audio/mp4", "application/octet-stream")

    def _audio_seconds(self, audio):
        """存好的音檔有幾秒（ffprobe 量，取 3 位）→ 對嘴一鏡的秒數照它算（voice_line → lipsync_shot）。量不到回 None，不猜。"""
        st = self.state
        m = re.search(r"sha=([0-9a-f]{64})$", str((audio or {}).get("url") or ""))
        if not (m and st.ffprobe):
            return None
        try:
            r = subprocess.run([st.ffprobe, "-v", "error", "-show_entries", "format=duration", "-of", "csv=p=0",
                                os.path.join(st.media, m.group(1))], capture_output=True, text=True, timeout=30,
                               stdin=subprocess.DEVNULL)
            v = float(r.stdout.strip())
        except (OSError, ValueError, subprocess.SubprocessError):
            return None
        return round(v, 3) if v > 0 else None

    # ── 我的音效＋串接（桌面版的音效庫；共用規則在 my_sfx.py／sfx_providers.py）──────────────
    def _my_sfx_catalog(self):
        st = self.state
        items = [my_sfx.public(it) for it in st.my_sfx().items()]
        return {"categories": [], "items": [], "mine": True, "mine_items": items,
                "providers": sfx_providers.listing(lambda pid: last4(st.key_for(SFX_KEY_PREFIX + pid) or "") or "")}

    def _sfx_seconds(self, raw, ext):
        """時長：WAV 自己讀；其他格式有 ffprobe 才量（量不到留空，不猜）。"""
        got = my_sfx.wav_seconds(raw)
        st = self.state
        if got is not None or not st.ffprobe:
            return got
        fd, tmp = tempfile.mkstemp(suffix="." + ext)
        try:
            with os.fdopen(fd, "wb") as f:
                f.write(raw)
            r = subprocess.run([st.ffprobe, "-v", "error", "-show_entries", "format=duration", "-of", "csv=p=0", tmp],
                               capture_output=True, text=True, timeout=20, stdin=subprocess.DEVNULL)
            return float(r.stdout.strip()) if r.returncode == 0 and r.stdout.strip() else None
        except (OSError, ValueError, subprocess.SubprocessError):
            return None
        finally:
            try:
                os.remove(tmp)
            except OSError:
                pass

    def _my_sfx_post(self, path, body):
        st = self.state
        store = st.my_sfx()
        try:
            if path == "/api/my-sfx/import":
                data = body.get("data")
                if not isinstance(data, str) or not data:
                    raise my_sfx.MySfxError(400, "沒有收到檔案")
                if data.startswith("data:"):
                    data = data.split(",", 1)[-1]
                try:
                    raw = base64.b64decode(data, validate=False)
                except (ValueError, TypeError):
                    raise my_sfx.MySfxError(400, "檔案內容讀不出來")
                ext = my_sfx.sniff(raw)
                it = my_sfx.new_item(raw, body.get("name"), self._sfx_seconds(raw, ext) if ext else None)
                it, created = store.add(raw, it)
                return self._json(200, {"item": my_sfx.public(it), "created": created})
            if path == "/api/my-sfx/update":
                it = store.update(body.get("id"), name=body.get("name"), tags=body.get("tags"))
                return self._json(200, {"item": my_sfx.public(it)})
            if path == "/api/my-sfx/delete":
                store.remove(body.get("id"))
                return self._json(200, {"removed": True})
            prov = sfx_providers.get(body.get("provider"))
            src = SFX_KEY_PREFIX + prov.id
            if path == "/api/sfx-link/key/delete":
                st.set_source_key(src, None)
                if st.desktop:
                    st.desktop.request({"op": "clear_key", "source": src})
                return self._json(200, self._my_sfx_catalog())
            if path == "/api/sfx-link/key":
                key = body.get("key")
                key = key.strip() if isinstance(key, str) else ""
                if not 8 <= len(key) <= 256 or re.search(r"\s", key):
                    raise my_sfx.MySfxError(400, "金鑰格式不對（8–256 個字元、中間不能有空白）")
                prov.search("door", key)                       # 驗一次：不認得的金鑰不存
                st.set_source_key(src, key)
                stored = st.desktop.request({"op": "store_key", "key": key, "source": src}) if st.desktop else {}
                out = dict(self._my_sfx_catalog(), persisted=bool(stored.get("persisted")))
                if not stored.get("persisted"):
                    out["persist_note"] = "金鑰只在這次開著時有效，關掉後要重新貼上"
                return self._json(200, out)
            key = st.key_for(src)
            if not key:
                raise my_sfx.MySfxError(400, "還沒有設定 %s 的金鑰" % prov.label)
            if path == "/api/sfx-link/search":
                return self._json(200, {"results": prov.search(body.get("q"), key)})
            if path == "/api/sfx-link/add":
                raw, row = prov.fetch(str(body.get("pid") or ""), key)
                ext = my_sfx.sniff(raw)
                it = my_sfx.new_item(raw, row["name"], row.get("seconds") or (self._sfx_seconds(raw, ext) if ext else None),
                                     extra=dict(row, tags=[t for t in row.get("tags") or [] if len(t) >= 2][:my_sfx.MAX_TAGS]))
                it, created = store.add(raw, it)
                return self._json(200, {"item": my_sfx.public(it), "created": created})
        except (my_sfx.MySfxError, sfx_providers.ProviderError) as e:
            return self._json(e.code, {"error": e.msg})
        return self._json(404, {"error": "not found"})

    def _store_audio(self, raw, ctype):
        """音檔存到本機（內容定址），回跟正式站同一個形狀：url 一定是 /api/audio/content?sha=
        （匯出的 normalize 只認這個形狀；data: 網址前端會標成「重新整理就聽不到」）。"""
        mime = ((ctype or "").split(";")[0].strip().lower()) or "audio/mpeg"
        mime = mime if mime in self.AUDIO_TYPES else "application/octet-stream"
        sha = hashlib.sha256(raw).hexdigest()
        p = os.path.join(self.state.media, sha)
        if not os.path.exists(p):
            with open(p + ".part", "wb") as f:
                f.write(raw)
            os.replace(p + ".part", p)
            with open(p + ".json", "w", encoding="utf-8") as f:
                json.dump({"mime": mime, "bytes": len(raw)}, f)
        return {"mime": mime, "bytes": len(raw), "ref": "sha256:" + sha,
                "url": "/api/audio/content?sha=" + sha, "storage": "local"}

    def _audio_content(self, sha):
        if not export_spec.SHA.match(sha or ""):
            return self._json(400, {"error": "sha 不合法"})
        p = os.path.join(self.state.media, sha)
        try:
            with open(p + ".json", encoding="utf-8") as f:
                mime = json.load(f).get("mime") or "application/octet-stream"
            with open(p, "rb") as f:
                raw = f.read()
        except (OSError, ValueError):
            return self._json(404, {"error": "找不到這段音檔"})
        if hashlib.sha256(raw).hexdigest() != sha:
            return self._json(404, {"error": "找不到這段音檔"})
        return self._send(200, raw, mime)

    # ── 本機匯出：規格照正式站（export_spec），拼接用 Lambda 那一份 render.py，在這台跑 ffmpeg ──
    SRC_BUCKET, OUT_BUCKET, USER = "local-src", "local-out", "local"

    def _export_config(self):
        st = self.state
        ok = bool(st.ffmpeg and st.ffprobe)
        return {"enabled": ok, "reason": None if ok else "這台電腦沒有影片轉檔工具，暫時不能匯出，可以先預覽。",
                "h264": st.h264_state(), "containers": ["mp4", "webm"] if st.needs_openh264() else ["mp4"],
                "price_points": "0", "preview": True, "aspects": list(export_spec.ASPECTS),
                "resolutions": list(export_spec.RESOLUTIONS), "fps": list(export_spec.FPS_ALLOWED),
                "subtitle_modes": list(export_spec.SUB_MODES), "max_seconds": export_spec.MAX_TOTAL}

    def _pipeline_preview(self, body):
        """後製積木的預覽（PB2）：跟 /api/export 同一份請求，只編譯——不碰素材、不跑 ffmpeg、不寫檔。
        跟網頁版同一支 postblocks.preview（兩邊的結果一模一樣）。"""
        import postblocks
        body = dict(body)
        body.pop("project_id", None)
        container = body.pop("container", None) or "mp4"
        if container not in ("mp4", "webm"):
            return self._json(400, {"error": "container 只能是 mp4／webm"})
        body, stop = self._resolve_logos(body)            # 圖片 logo 收素材 id：跟 /api/export 同一道（取不到＝404）
        if stop:
            return self._json(*stop)
        try:
            req = export_spec.normalize(body)
        except export_spec.ExportError as e:
            return self._json(e.code, {"error": e.msg})
        try:
            got = postblocks.preview(export_spec.preview_spec(req), req.get("pipeline"),
                                     container=container, caption_fontsdir=os.path.join(ROOT, "fonts"))
        except postblocks.PipelineError as e:
            # 組合不合法（例如積木放錯階段）：回 400 講清楚是哪一塊。以前沒接住，連線直接被關掉（0.2.14 VM）
            return self._json(400, {"error": str(e)})
        return self._json(200, got)

    def _export_start(self, body):
        st = self.state
        body = dict(body)
        pid = body.pop("project_id", None)   # 雲端拿來排自動上架；本機拿來取作品名稱當檔名（11-16 N4）
        container = body.pop("container", None) or "mp4"
        cfg = self._export_config()
        if not cfg["enabled"]:
            return self._json(503, {"error": cfg["reason"], "preview": True})
        if container not in cfg["containers"]:
            return self._json(400, {"error": "這台電腦不支援匯出成 %s" % str(container)[:8]})
        if container == "mp4" and cfg["h264"] == "download":
            # 前端看到 h264_needed 就請桌面版問使用者要不要向 Cisco 下載；不同意或失敗改匯 WebM
            return self._json(409, {"error": "匯出 MP4 需要 H.264 編碼器", "h264_needed": True})
        body, stop = self._resolve_logos(body)            # M6：圖片 logo 收素材 id（取不到＝不是你的，404）
        if stop:
            return self._json(*stop)
        # 接縫淡接／原聲淡出淡入（film_settings：環境變數 > 設定檔 > 關）：都沒開時請求一個鍵都不動
        body, seam_applied = film_settings.export_body(body, film_settings.effective_env(st.data_dir))
        try:
            req = export_spec.normalize(body)
        except export_spec.ExportError as e:
            return self._json(e.code, {"error": e.msg})
        if export_spec.refs(req) and not st.key():
            return self._json(409, NO_KEY)
        eid = "exp_" + secrets.token_hex(10)
        name = req.get("title") or self._project_name(pid) or "作品"
        job = {"id": eid, "state": "staging", "title": req.get("title") or "", "subtitles": req["subtitles"],
               "filename": safe_filename("%s-%s" % (name, time.strftime("%Y%m%d"))),
               "disclosure": bool(req["disclosure"]["on"]), "created_at": int(time.time()), "container": container}
        with st.lock:
            st.exports[eid] = job
        threading.Thread(target=self._export_run, args=(eid, req, container), daemon=True).start()
        out = {"id": eid, "state": "staging"}
        if seam_applied:
            out["film_settings"] = seam_applied
        try:                                     # n10：pipeline 沒照做要講（只多欄位；驗不了也不擋匯出）
            note = export_spec.pipeline_note(req, post_fx.engine_for(req.get("pipeline"), st.engine_now()), container,
                                             os.path.join(ROOT, "fonts"))
        except Exception as e:                   # noqa: BLE001
            note = {"pipeline_ignored": "unchecked", "pipeline_error": type(e).__name__} if req.get("pipeline") else None
        if note:
            out.update(note)
        return self._json(202, out)

    def _resolve_logos(self, body):
        """匯出請求裡 watermark 的 logo 填素材 id（ast_…）→ 用自己的金鑰向上游取原檔（上游取不到＝不是你的，404），
        確認是 png／jpeg，存進本機的原檔資料夾，換成 originals/local/<sha256>。→ (body, None) 或 (None, (code, obj))。"""
        st = self.state
        aids = export_spec.logo_assets(body)
        if not aids:
            return body, None
        if not st.key():
            return None, (409, NO_KEY)
        src_dir = os.path.join(st.exports_root, self.SRC_BUCKET, "originals", self.USER)
        os.makedirs(src_dir, exist_ok=True)
        keys = {}
        for aid in aids:
            try:
                resp = st.call("/assets/%s/content" % aid, stream=True, timeout=60)
            except ConsoleError as e:
                if e.code in (403, 404):
                    return None, (404, {"error": "找不到這個素材（logo）：%s" % aid})
                return None, (e.code if 400 <= e.code < 600 else 502, {"error": "取不到 logo（AppleToken 回 %s）" % e.code})
            try:
                raw = resp.read(export_spec.LOGO_MAX + 1)
            finally:
                resp.close()
            if len(raw) > export_spec.LOGO_MAX or export_spec.image_kind(raw[:8]) is None:
                return None, (400, {"error": "logo 要是 png 或 jpeg，而且小於 20 MB（%s）" % aid})
            sha = hashlib.sha256(raw).hexdigest()
            dst = os.path.join(src_dir, sha)
            if not os.path.exists(dst):
                tmp = os.path.join(src_dir, ".part-" + secrets.token_hex(6))
                with open(tmp, "wb") as f:
                    f.write(raw)
                os.replace(tmp, dst)
            keys[aid] = "originals/%s/%s" % (self.USER, sha)
        return export_spec.with_logo_keys(body, keys), None

    def _project_name(self, pid):
        if not isinstance(pid, str) or not PROJECT_ID.match(pid):
            return None
        try:
            got = self.state.db.run(studio_store.list_projects)
        except studio_store.StoreError:
            return None
        return next((p["name"] for p in got["projects"] if p["id"] == pid), None)

    def _export_set(self, eid, **kw):
        with self.state.lock:
            self.state.exports[eid].update(kw)

    def _stage(self, path_up, dst, want):
        """從上游串流取一個檔到 dst，回 (sha256, 檔頭種類)。"""
        resp = self.state.call(path_up, stream=True, timeout=180)
        h = hashlib.sha256()
        try:
            with open(dst, "wb") as f:
                head = b""
                while True:
                    chunk = resp.read(65536)
                    if not chunk:
                        break
                    if len(head) < export_spec.HEAD_MAX:
                        head += chunk[:export_spec.HEAD_MAX - len(head)]
                    h.update(chunk)
                    f.write(chunk)
        finally:
            resp.close()
        kind = export_spec.media_kind(head)
        if kind not in want:
            raise export_spec.ExportError(422, "%s 不是可以用的%s檔" % (os.path.basename(path_up.split("/content")[0]),
                                                                    "影片" if want == ("video",) else "影音"))
        return h.hexdigest(), kind

    def _export_run(self, eid, req, container="mp4"):
        st = self.state
        s3 = os.path.join(st.exports_root)
        src_dir = os.path.join(s3, self.SRC_BUCKET, "originals", self.USER)
        os.makedirs(src_dir, exist_ok=True)
        try:
            refs = export_spec.refs(req)
            video_keys, video_models, staged = {}, {}, 0
            total = len(refs) + len(req["audio"])
            for r in refs:
                tmp = os.path.join(src_dir, ".part-" + secrets.token_hex(6))
                if r.startswith("ast_"):
                    want = ("video",) if any(export_spec._ref(v) == r for v in req["video"]) else ("video", "audio")
                    sha, kind = self._stage("/assets/%s/content" % r, tmp, want)
                else:
                    stv = st.call("/videos/" + r)
                    if str(stv.get("status")) in ("failed", "cancelled", "canceled", "expired", "error"):
                        raise export_spec.ExportError(409, "成片 %s 生成失敗，不能匯出" % r)
                    if stv.get("model"):
                        video_models[r] = str(stv["model"])
                    sha, kind = self._stage("/videos/%s/content" % r, tmp, ("video",))
                os.replace(tmp, os.path.join(src_dir, sha))
                video_keys[r] = "originals/%s/%s" % (self.USER, sha)
                staged += 1
                self._export_set(eid, staged=staged, of=total)
            audio_keys = []
            for a in req["audio"]:
                ref = export_spec._ref(a)
                if ref:
                    audio_keys.append((video_keys[ref], "video" if not ref.startswith("ast_") else "audio"))
                else:
                    if a.get("sha"):
                        p = os.path.join(st.media, a["sha"])
                        if not os.path.exists(p):
                            raise export_spec.ExportError(404, "找不到一段配音／配樂的音檔，請重新生成那一段")
                        with open(p, "rb") as f:
                            raw = f.read()
                    else:
                        raw = base64.b64decode(a["data"].split(",", 1)[1])
                    sha = hashlib.sha256(raw).hexdigest()
                    with open(os.path.join(src_dir, sha), "wb") as f:
                        f.write(raw)
                    audio_keys.append(("originals/%s/%s" % (self.USER, sha), "audio"))
                staged += 1
                self._export_set(eid, staged=staged, of=total)
            spec = export_spec.build_spec(self.USER, eid, req, video_keys, video_models, audio_keys,
                                          self.SRC_BUCKET, self.OUT_BUCKET)
            self._export_set(eid, state="queued", models=spec["models"])
            with st.export_lock:
                self._export_set(eid, state="rendering")
                env = None
                if container == "mp4" and st.needs_openh264():
                    env = st.openh264_env()
                    if env is None:
                        raise export_spec.ExportError(409, "H.264 編碼器的檔案比對不符，已停用；請重新下載或改匯出 WebM")
                fontsdir = os.path.join(st.ffmpeg_dir, "fonts") if st.ffmpeg_dir else None
                work = tempfile.mkdtemp(prefix="iamd-export-")
                try:
                    with ffmpeg_env(env):
                        done = export_local.run(spec, s3, work, strict=False, ffmpeg=st.ffmpeg, ffprobe=st.ffprobe,
                                                fontsdir=fontsdir if fontsdir and os.path.isdir(fontsdir) else None,
                                                container=container,
                                                # 迷因字卡（P2）只用 repo 的 fonts/（Noto Sans TC，OFL），不靠系統字型
                                                caption_fontsdir=os.path.join(ROOT, "fonts"),
                                                # App 設定頁切的值；每次匯出都重讀。LibTV P7：點名了效果的這一件走積木
                                                engine=post_fx.engine_for(req.get("pipeline"), st.engine_now()))
                finally:
                    shutil.rmtree(work, ignore_errors=True)
            keep = ("state", "error", "duration", "bytes", "srt", "size", "warnings", "models", "captions_burned", "qc")
            self._export_set(eid, **{k: done[k] for k in keep if k in done})
            if local_pitch.on() and done.get("state") == "done":   # 投稿包的 AI 使用說明要讀（同網頁版的 .spec.json）
                _write_json(self._export_paths(eid)[0].rsplit(".", 1)[0] + ".spec.json", spec)
        except export_spec.ExportError as e:
            self._export_set(eid, state="failed", error=e.msg)
        except ConsoleError as e:
            self._export_set(eid, state="failed", error="取不到成片或素材（AppleToken 回 %s）" % e.code)
        except Exception as e:                     # noqa: BLE001 —— 背景執行緒，任何例外都要落成 failed
            self._export_set(eid, state="failed", error="匯出失敗：%s" % type(e).__name__)

    def _export_status(self, eid):
        if not export_spec.ID.match(eid or ""):
            return self._json(400, {"error": "匯出 id 不合法"})
        with self.state.lock:
            job = self.state.exports.get(eid)
            job = dict(job) if job else None
        if not job:
            return self._json(404, {"error": "找不到這個匯出"})
        job.pop("filename", None)
        out = self._export_paths(eid, job.get("container"))[0]
        if job.get("state") == "done" and os.path.exists(out):
            job["path"] = out                 # 本機模式：成品就在這台電腦（11-16 N3）
        return self._json(200, job)

    def _export_paths(self, eid, container=None):
        base = os.path.join(self.state.exports_root, self.OUT_BUCKET, "exports", self.USER, eid)
        return base + "." + (container if container == "webm" else "mp4"), base + ".srt"

    def _export_download(self, eid):
        if not export_spec.ID.match(eid or ""):
            return self._json(400, {"error": "匯出 id 不合法"})
        with self.state.lock:
            job = self.state.exports.get(eid)
        if not job:
            return self._json(404, {"error": "找不到這個匯出"})
        if job.get("state") != "done":
            return self._json(409, {"error": "還沒匯出完成"})
        kind = "webm" if job.get("container") == "webm" else "mp4"
        out = {"id": eid, "expires_in": 900, "url": "/api/export/file?id=%s&kind=%s" % (eid, kind), "container": kind}
        if os.path.exists(self._export_paths(eid)[1]):
            out["srt_url"] = "/api/export/file?id=%s&kind=srt" % eid
        return self._json(200, out)

    def _export_file(self, eid, kind):
        if not export_spec.ID.match(eid or "") or kind not in ("mp4", "webm", "srt"):
            return self._json(400, {"error": "參數不合法"})
        with self.state.lock:
            job = self.state.exports.get(eid)
        if not job or job.get("state") != "done":
            return self._json(404, {"error": "找不到這個匯出"})
        if kind in ("mp4", "webm") and kind != (job.get("container") or "mp4"):
            return self._json(404, {"error": "找不到這個檔案"})
        path = self._export_paths(eid, job.get("container"))[0 if kind != "srt" else 1]
        if not os.path.exists(path):
            return self._json(404, {"error": "找不到這個檔案"})
        name = "%s.%s" % (job.get("filename") or eid, kind)
        disp = "attachment; filename=\"%s.%s\"; filename*=UTF-8''%s" % (eid, kind, parse.quote(name))
        ctype = "video/" + kind if kind != "srt" else "application/x-subrip; charset=utf-8"
        f = open(path, "rb")
        resp = _FileResp(f, os.path.getsize(path))
        return self._relay(resp, ctype, {"Content-Disposition": disp})

    # ── YouTube 授權導回來（系統瀏覽器）與投稿包下載（local_youtube／local_pitch，兩個開關預設關）──
    def _youtube_callback(self, q):
        code, note = self.state.youtube().callback(q, self.port)
        return self._send(code, local_youtube.page(note), "text/html; charset=utf-8",
                          {"Content-Security-Policy": "default-src 'none'; style-src 'unsafe-inline'"})

    def _pitch_file(self, pid):
        try:
            path, name = self.state.pitch().file(pid)
        except local_pitch.PitchError as e:
            return self._json(e.code, {"error": e.msg})
        disp = "attachment; filename=\"pitch.zip\"; filename*=UTF-8''%s" % parse.quote(name)
        return self._relay(_FileResp(open(path, "rb"), os.path.getsize(path)), "application/zip",
                           {"Content-Disposition": disp})

    # ── 跟雲端串連（P4）：作品包、媒體、匯入。只給桌面版主程序用（它帶著權杖、也帶著雲端的登入）──
    # 一部主線作品＝simple_works[pid]＋sb_<pid>＋canvas-<pid8>＋canvas-hidden-<pid8>＋jobs 裡屬於它的那幾支。
    # 媒體（成片、配音配樂）照 sha256 內容定址；雲端只收沒有的 sha。
    @staticmethod
    def _keys_of(pid):
        p8 = pid.replace("-", "")[:8].lower()
        return {"board": "sb_" + pid.replace("-", "")[:29], "canvas": "canvas-" + p8,
                "canvas_hidden": "canvas-hidden-" + p8}

    def _job_media(self):
        try:
            return self.state.db.run(studio_store.kv_get, "job_media")["value"] or {}
        except studio_store.StoreError:
            return {}

    def _store_blob(self, raw, mime):
        mime = mime if MEDIA_MIME.match(mime or "") else "application/octet-stream"
        sha = hashlib.sha256(raw).hexdigest()
        p = os.path.join(self.state.media, sha)
        if not os.path.exists(p):
            with open(p + ".part", "wb") as f:
                f.write(raw)
            os.replace(p + ".part", p)
            with open(p + ".json", "w", encoding="utf-8") as f:
                json.dump({"mime": mime, "bytes": len(raw)}, f)
        return sha

    def _cache_job(self, job_id):
        """把一支成片存進本機（內容定址），回 sha。已經存過就直接回。
        邊收邊寫暫存檔、邊算 sha256（成片不整支進記憶體）；同一支同時只下載一次。"""
        st = self.state
        if not ID.match(job_id or ""):          # 先比形狀再接進上游網址（安全審查 11-16）
            raise ConsoleError(400, "成片 id 不合法")
        with st.lock:
            gate = st.landing.setdefault(job_id, threading.Lock())
        with gate:
            sha = self._job_media().get(job_id)
            if sha and os.path.exists(os.path.join(st.media, sha)):
                return sha
            resp = st.call("/videos/%s/content" % job_id, stream=True, timeout=180)
            tmp = os.path.join(st.media, "job-%s.part-%s" % (job_id, secrets.token_hex(4)))
            h, n = hashlib.sha256(), 0
            try:
                with open(tmp, "wb") as f:
                    while True:
                        block = resp.read(1024 * 1024)
                        if not block:
                            break
                        n += len(block)
                        if n > MEDIA_MAX:
                            raise ConsoleError(502, "成片 %s 太大" % job_id)
                        h.update(block)
                        f.write(block)
                if not n:
                    raise ConsoleError(502, "成片 %s 取不回來" % job_id)
                sha = h.hexdigest()
                dest = os.path.join(st.media, sha)
                if not os.path.exists(dest):
                    with open(dest + ".json", "w", encoding="utf-8") as f:
                        json.dump({"mime": "video/mp4", "bytes": n}, f)
                    os.replace(tmp, dest)
            except OSError:
                raise ConsoleError(500, "成片寫不進本機磁碟") from None
            finally:
                resp.close()
                if os.path.exists(tmp):
                    os.remove(tmp)
            with st.media_lock:
                known = self._job_media()
                known[job_id] = sha
                st.db.run(studio_store.kv_put, "job_media", known)
            return sha

    def _land_later(self, job_id):
        """背景落地（輪詢到完成時）。失敗不要緊：第一次下載時會再落地一次。"""
        def run():
            try:
                self._cache_job(job_id)
            except (ConsoleError, studio_store.StoreError, OSError):
                pass
        if self._job_media().get(job_id) is None:
            threading.Thread(target=run, daemon=True).start()

    def _local_file(self, sha):
        p = os.path.join(self.state.media, sha)
        try:
            with open(p + ".json", encoding="utf-8") as f:
                mime = json.load(f).get("mime") or "application/octet-stream"
        except (OSError, ValueError):
            mime = "application/octet-stream"
        return self._send_file(p, mime, {"Content-Security-Policy": "sandbox"})

    def _send_file(self, path, mime, extra=None):
        """本機檔案，支援 Range（11-18 真實測試 B17）：後製預覽的 <video> 拖到中段、最後一格要 206，
        只回 200 整支的話，還沒緩衝到的位置跳不過去，預覽整塊黑掉。"""
        size = os.path.getsize(path)
        extra = dict(extra or {}, **{"Accept-Ranges": "bytes"})
        rng = (self.headers.get("Range") or "").strip()
        m = re.match(r"^bytes=(\d*)-(\d*)$", rng) if rng else None
        if not m or not (m.group(1) or m.group(2)):
            return self._relay(_FileResp(open(path, "rb"), size), mime, extra)
        if m.group(1):
            start = int(m.group(1))
            end = min(int(m.group(2)), size - 1) if m.group(2) else size - 1
        else:                                      # bytes=-N：最後 N 個位元組
            start, end = max(0, size - int(m.group(2))), size - 1
        if start >= size or start > end:
            self.send_response(416)
            self.send_header("Content-Range", "bytes */%d" % size)
            self.send_header("Content-Length", "0")
            self.end_headers()
            return None
        f = open(path, "rb")
        f.seek(start)
        n = end - start + 1
        try:
            self.send_response(206)
            self.send_header("Content-Type", mime)
            self.send_header("Content-Length", str(n))
            self.send_header("Content-Range", "bytes %d-%d/%d" % (start, end, size))
            self.send_header("Cache-Control", "no-store")
            self.send_header("X-Content-Type-Options", "nosniff")
            self.send_header("Referrer-Policy", "same-origin")
            for k, v in extra.items():
                self.send_header(k, v)
            self.end_headers()
            if self.command == "HEAD":
                return None
            while n > 0:
                chunk = f.read(min(n, 65536))
                if not chunk:
                    break
                self.wfile.write(chunk)
                n -= len(chunk)
        except OSError:
            self.close_connection = True
        finally:
            f.close()
        return None

    def _work_bundle(self, pid):
        st = self.state
        if not PROJECT_ID.match(pid or ""):
            return self._json(400, {"error": "project_id 不合法"})
        projects = st.db.run(studio_store.list_projects)
        proj = next((p for p in projects["projects"] if p["id"] == pid), None)
        if proj is None:
            return self._json(404, {"error": "找不到這部作品"})
        k = self._keys_of(pid)
        kv = st.db.run(studio_store.kv_get_many, ["simple_works", "jobs", k["board"], k["canvas"], k["canvas_hidden"]])
        work = (kv.get("simple_works") or {}).get(pid)
        uids = {j.get("uid") for j in ((work or {}).get("jobs") or []) if isinstance(j, dict)}
        jobs = [j for j in (kv.get("jobs") or []) if isinstance(j, dict) and j.get("uid") in uids]
        media = []
        jobs = [j for j in jobs if not j.get("id") or ID.match(str(j["id"]))]
        try:
            for j in jobs:
                if j.get("id") and j.get("status") == "completed":
                    media.append({"sha": self._cache_job(str(j["id"])), "kind": "video", "job": str(j["id"]),
                                  "mime": "video/mp4"})
        except ConsoleError as e:
            return self._json(502, {"error": "整理作品時取不回成片（AppleToken 回 %s）" % e.code})
        canvas = json.dumps(kv.get(k["canvas"]) or {})
        for sha in dict.fromkeys(AUDIO_REF.findall(canvas)):
            meta = os.path.join(st.media, sha + ".json")
            if os.path.exists(meta):
                with open(meta, encoding="utf-8") as f:
                    mime = json.load(f).get("mime") or "audio/mpeg"
                media.append({"sha": sha, "kind": "audio", "mime": mime})
        items = sorted(i for i, ps in projects["items"].items() if pid in ps)
        manifest = {"version": 1, "pid": pid, "name": proj["name"], "work": work, "jobs": jobs, "items": items,
                    "kv": {"board": kv.get(k["board"]), "canvas": kv.get(k["canvas"]),
                           "canvas_hidden": kv.get(k["canvas_hidden"])},
                    "media": media}
        return self._json(200, {"local_id": pid.replace("-", ""), "name": proj["name"], "manifest": manifest})

    def _local_media_get(self, sha):
        if not export_spec.SHA.match(sha or "") or not os.path.exists(os.path.join(self.state.media, sha)):
            return self._json(404, {"error": "本機沒有這個檔案"})
        return self._local_file(sha)

    def _local_media_put(self, sha, mime):
        self._mark_read()
        n = int(self.headers.get("Content-Length") or 0)
        if not export_spec.SHA.match(sha or ""):
            return self._json(400, {"error": "sha 不合法"})
        if not 0 < n <= MEDIA_MAX:
            self.close_connection = True
            return self._json(413, {"error": "檔案是空的或太大"})
        # 邊收邊寫暫存檔、邊算 sha256（大檔不整個進記憶體），對了才換名成內容定址的檔
        mime = (mime or "").split(";")[0].strip().lower()
        mime = mime if MEDIA_MIME.match(mime) else "application/octet-stream"
        dest = os.path.join(self.state.media, sha)
        tmp = dest + ".part-" + secrets.token_hex(4)
        h, left = hashlib.sha256(), n
        try:
            with open(tmp, "wb") as f:
                while left:
                    block = self.rfile.read(min(left, 1024 * 1024))
                    if not block:
                        break
                    h.update(block)
                    f.write(block)
                    left -= len(block)
            if left or h.hexdigest() != sha:
                os.remove(tmp)
                self.close_connection = bool(left)
                return self._json(400, {"error": "檔案沒傳完整或內容跟 sha256 對不上"})
            if not os.path.exists(dest):
                os.replace(tmp, dest)
                with open(dest + ".json", "w", encoding="utf-8") as f:
                    json.dump({"mime": mime, "bytes": n}, f)
            else:
                os.remove(tmp)
        except OSError:
            if os.path.exists(tmp):
                os.remove(tmp)
            return self._json(500, {"error": "寫不進本機磁碟"})
        return self._json(200, {"sha": sha, "bytes": n})

    def _work_import(self, body):
        """雲端那份寫回本機（「留雲端版」或在新電腦拿回來）；as_new＝另存成一部新作品（「兩份都留」）。"""
        st = self.state
        man = body.get("manifest")
        if not isinstance(man, dict) or man.get("version") != 1 or not PROJECT_ID.match(str(man.get("pid") or "")):
            return self._json(400, {"error": "作品清單格式不對"})
        for m in man.get("media") or []:
            if not (isinstance(m, dict) and export_spec.SHA.match(str(m.get("sha") or ""))
                    and os.path.exists(os.path.join(st.media, m["sha"]))):
                return self._json(409, {"error": "還有媒體沒拉回本機", "missing_media": True})
        pid = man["pid"]
        name = str(man.get("name") or "雲端作品")[:50]
        if body.get("as_new"):
            pid = _uuid4()
            name = (name + "（雲端版）")[:60]
        name = st.db.run(sqlite_store.ensure_project, pid, name)
        k = self._keys_of(pid)
        kv = st.db.run(studio_store.kv_get_many, ["simple_works", "jobs", "job_media"])
        works = kv.get("simple_works") or {}
        if man.get("work") is not None:
            works[pid] = man["work"]
        st.db.run(studio_store.kv_put, "simple_works", works)
        mk = man.get("kv") if isinstance(man.get("kv"), dict) else {}
        for key in ("board", "canvas", "canvas_hidden"):
            if mk.get(key) is not None:
                st.db.run(studio_store.kv_put, k[key], mk[key])
        have = {j.get("uid") for j in (kv.get("jobs") or []) if isinstance(j, dict)}
        jobs = [j for j in (man.get("jobs") or []) if isinstance(j, dict) and j.get("uid") not in have
                and (not j.get("id") or ID.match(str(j["id"])))]      # 雲端來的資料一樣先比形狀
        st.db.run(studio_store.kv_put, "jobs", (jobs + list(kv.get("jobs") or []))[:60])
        jm = kv.get("job_media") or {}
        for m in man.get("media") or []:
            if m.get("job") and ID.match(str(m["job"])):
                jm[str(m["job"])] = m["sha"]
        st.db.run(studio_store.kv_put, "job_media", jm)
        for item in man.get("items") or []:
            if isinstance(item, str) and ID.match(item):
                st.db.run(studio_store.attach_item, pid, item)
        return self._json(200, {"project_id": pid, "name": name})

    # ── 3D 預演的靜態檔：明確列舉，不從網址拼路徑 ──
    PREVIS_FILES = ("editor.js", "core.js", "vendor/three.module.min.js", "vendor/OrbitControls.js",
                    "vendor/TransformControls.js", "vendor/mp4-muxer.mjs")

    def _previs(self, name):
        if name not in self.PREVIS_FILES:
            return self._json(404, {"error": "沒有這個檔案"})
        try:
            with open(os.path.join(ROOT, "previs", name), "rb") as f:
                raw = f.read()
        except OSError:
            return self._json(404, {"error": "沒有這個檔案"})
        return self._send(200, raw, "text/javascript; charset=utf-8")


_env_lock = threading.Lock()


class ffmpeg_env:
    """匯出那一段讓 render 的 subprocess 帶上 LD_LIBRARY_PATH（render.run 不收 env，改動它會牽動 Lambda）。
    export_lock 已經保證一次只拼一支；這把鎖再保證換環境變數時不和別的執行緒交錯。"""

    def __init__(self, env):
        self.env, self.old = env, None

    def __enter__(self):
        if self.env is not None:
            _env_lock.acquire()
            self.old = os.environ.get("LD_LIBRARY_PATH")
            os.environ["LD_LIBRARY_PATH"] = self.env["LD_LIBRARY_PATH"]

    def __exit__(self, *exc):
        if self.env is not None:
            if self.old is None:
                os.environ.pop("LD_LIBRARY_PATH", None)
            else:
                os.environ["LD_LIBRARY_PATH"] = self.old
            _env_lock.release()


def find_ffmpeg(ffmpeg_dir=None):
    """桌面版附的 LGPL ffmpeg（--ffmpeg-dir）優先；沒給就找系統的（開發用）。"""
    if ffmpeg_dir:
        ff, fp = os.path.join(ffmpeg_dir, "ffmpeg"), os.path.join(ffmpeg_dir, "ffprobe")
        if os.name == "nt":
            ff, fp = ff + ".exe", fp + ".exe"
        return (ff, fp) if os.path.isfile(ff) and os.path.isfile(fp) else (None, None)
    ff = shutil.which("ffmpeg")
    fp = shutil.which("ffprobe")
    return (ff, fp) if ff and fp else (None, None)


# ── YouTube 上架與投稿包的接線（local_youtube／local_pitch）：只讀這台電腦上已經有的檔，不打上游下載成品 ──

def _write_json(path, obj):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    tmp = path + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(obj, f, ensure_ascii=False)
    os.replace(tmp, path)


def _media_sources(st):
    """{"export": 完成的匯出成品, "video": 存到本機的成片}（local_media.FileSource）。"""
    H = Handler

    def export(ref):
        if not export_spec.ID.match(ref or ""):
            raise local_media.MediaMissing(404, "找不到這個匯出")
        base = os.path.join(st.exports_root, H.OUT_BUCKET, "exports", H.USER, ref)
        with st.lock:
            job = dict(st.exports.get(ref) or {})
        status = job
        if not status:                                        # App 重開過：記憶體沒有，看資料夾裡的 status.json
            try:
                with open(base + ".status.json", encoding="utf-8") as f:
                    status = json.load(f)
            except (OSError, ValueError):
                status = {}
        found = [(base + ext, mime) for ext, mime in ((".mp4", "video/mp4"), (".webm", "video/webm"))
                 if os.path.exists(base + ext)]
        if not found and not status:
            raise local_media.MediaMissing(404, "找不到這個匯出")
        if status.get("state") != "done" or not found:
            raise local_media.MediaMissing(409, "這個匯出還沒完成")
        spec = None
        try:
            with open(base + ".spec.json", encoding="utf-8") as f:
                spec = json.load(f)
        except (OSError, ValueError):
            spec = None
        return {"path": found[0][0], "mime": found[0][1], "title": job.get("title") or status.get("title") or "",
                "duration": status.get("duration"), "srt_path": base + ".srt" if os.path.exists(base + ".srt") else None,
                "spec": spec if isinstance(spec, dict) else None}

    def video(ref):
        if not ID.match(ref or ""):
            raise local_media.MediaMissing(404, "找不到這支成片")
        try:
            sha = (st.db.run(studio_store.kv_get, "job_media")["value"] or {}).get(ref)
        except studio_store.StoreError:
            sha = None
        path = os.path.join(st.media, sha) if isinstance(sha, str) and re.match(r"^[0-9a-f]{64}$", sha) else None
        if not path or not os.path.exists(path):
            raise local_media.MediaMissing(404, "這支成片還沒存到這台電腦（先在作品裡播放一次）")
        try:
            with open(path + ".json", encoding="utf-8") as f:
                mime = json.load(f).get("mime") or "video/mp4"
        except (OSError, ValueError):
            mime = "video/mp4"
        return {"path": path, "mime": mime}

    return {"export": local_media.FileSource(export), "video": local_media.FileSource(video)}


def _read_original(st, aid):
    """縮圖／封面：素材原檔（本機資料夾，沒有再問上游；跟送件時讀參考圖同一條）。"""
    if not export_spec.ASSET.match(aid or ""):
        raise ValueError("素材 id 不合法")
    return Handler._original(types.SimpleNamespace(state=st), aid)


def _local_jobs(st):
    try:
        got = st.db.run(studio_store.kv_get, "jobs")["value"] or []
    except studio_store.StoreError:
        return {}
    return {str(j["id"]): j for j in got if isinstance(j, dict) and j.get("id")}


def _local_charges(st, jobs):
    """投稿包的 AI 使用說明：本機的生成紀錄（自己的金鑰）。{job: (種類, 付款方, 時間)}。"""
    known = _local_jobs(st)
    out = {}
    for j in jobs:
        rec = known.get(j)
        if rec is not None:
            at = rec.get("created_at") or rec.get("created")
            out[j] = ("video", "own_key", at if isinstance(at, str) else None)
    return out


def _local_model_of(st, job):
    rec = _local_jobs(st).get(job) or {}
    pay = rec.get("payload") if isinstance(rec.get("payload"), dict) else {}
    m = rec.get("model") or pay.get("model")
    return m if isinstance(m, str) else None


def _local_project_exists(st, pid):
    try:
        got = st.db.run(studio_store.list_projects)
    except studio_store.StoreError:
        return False
    return any(str(p.get("id", "")).lower() == str(pid).lower() for p in got.get("projects") or [] if isinstance(p, dict))


def serve(data_dir, base=DEFAULT_BASE, port=0, ui_path=None, stdin=None, stdout=None, ffmpeg_dir=None):
    """開伺服器並回 (httpd, state)。stdin／stdout 給 None 就不接桌面版（測試用）。"""
    os.makedirs(data_dir, mode=0o700, exist_ok=True)
    st = State(data_dir, upstream.v2_base(base.rstrip("/")), ui_path or os.path.join(ROOT, "ui2.html"))
    st.ffmpeg, st.ffprobe = find_ffmpeg(ffmpeg_dir)
    st.ffmpeg_dir = ffmpeg_dir if st.ffmpeg else None
    handler = type("LocalHandler", (Handler,), {"state": st})
    httpd = ThreadingHTTPServer(("127.0.0.1", port), handler)
    httpd.daemon_threads = True
    handler.port = httpd.server_address[1]
    st.port = handler.port
    st.mcp_setup(handler.port)
    if stdin is not None:
        ctl = Controller(st, stdin, stdout, on_eof=lambda: threading.Thread(target=httpd.shutdown, daemon=True).start())
        st.desktop = ctl
        threading.Thread(target=ctl.run, daemon=True).start()
        if not ctl.ready.wait(15):
            raise SystemExit("沒有收到桌面版的 init（權杖）")
    return httpd, st


# 網頁正式站已經開著、桌面本機也跑得動的開關（功能對齊，plan_0455e0 ①，使用者 12-17「全部照建議」）。
# 桌面殼只傳 SERVER_FLAGS 那幾個名字，其餘開關在桌面一直是關的；這裡讓桌面開箱跟網頁一樣。
# 不在這組：STUDIO_SFX_LIBRARY（桌面的音效庫是「我的音效＋串接」，在 desktop_defaults 跟 DESKTOP_ON 一起開，不受 PARITY=off 影響）、
# STUDIO_VIDEO_EDIT_WEB（網頁專用的名字，桌面看 STUDIO_VIDEO_EDIT）。
# 整組退回舊行為：STUDIO_DESKTOP_PARITY=off（tests/test_desktop_parity.py 守著清單與退回）。
DESKTOP_PARITY_ON = (
    "STUDIO_CAST_PROFILE", "STUDIO_PROMPT_CLEAN",
    "STUDIO_MOTION_REF", "STUDIO_AUDIO_PROMPT_FIELDS", "STUDIO_ETA_HINT",
    "STUDIO_REF_LABELS", "STUDIO_LINE_TIMING", "STUDIO_SCENE_ANGLES", "STUDIO_SCRIPT_FIRST",
    "STUDIO_POST_FX", "STUDIO_VIDEO_EDIT", "STUDIO_SEGMENT_FIX",
    "STUDIO_AGENT_TX", "STUDIO_SCENE_SPEC", "STUDIO_MCP_LEAN",
    "STUDIO_PREVIS_BUILD", "STUDIO_PREVIS_CAM2", "STUDIO_PREVIS_CLEARANCE", "STUDIO_PREVIS_DRAFT",
    "STUDIO_PREVIS_FOLLOW", "STUDIO_PREVIS_GLB", "STUDIO_PREVIS_LIGHTS", "STUDIO_PREVIS_LINT",
    "STUDIO_PREVIS_PLACE", "STUDIO_PREVIS_POSE", "STUDIO_PREVIS_POSE_AIM", "STUDIO_PREVIS_PRIMS",
    "STUDIO_PREVIS_TABLE_LEGS", "STUDIO_PREVIS_FIX_UI",
    "STUDIO_TEXT_PROPS", "STUDIO_TEXT_PROP_AI",
    # YouTube 上架與投稿包（使用者 12-21 決定桌面預設開，同網頁）。殼的設定頁關掉時明寫 off 傳進來，setdefault 不蓋
    "STUDIO_LOCAL_YOUTUBE", "STUDIO_LOCAL_PITCH",
)


def desktop_defaults(environ):
    """桌面版開箱就開的開關（auto_edit.DESKTOP_ON、音效庫＋DESKTOP_PARITY_ON）：沒設才補 on，明寫的值不動。只在 main() 呼叫——
    測試在程序內起伺服器（serve()），不經過這裡，所以照舊預設關。"""
    for k in auto_edit.DESKTOP_ON + (my_sfx.ENV,):    # my_sfx.ENV＝STUDIO_SFX_LIBRARY：桌面的音效庫是「我的音效＋串接」
        environ.setdefault(k, "on")
    if environ.get("STUDIO_DESKTOP_PARITY", "on").strip().lower() == "off":
        return
    for k in DESKTOP_PARITY_ON:
        environ.setdefault(k, "on")


def main(argv=None):
    desktop_defaults(os.environ)
    ap = argparse.ArgumentParser(description="iamdirector 本機模式後端")
    ap.add_argument("--data-dir", required=True)
    ap.add_argument("--port", type=int, default=0)
    ap.add_argument("--ffmpeg-dir", help="桌面版附的 ffmpeg／ffprobe 所在目錄（沒給就找系統的）")
    ap.add_argument("--gateway-base", default=DEFAULT_BASE,
                    help="AppleToken API 位址（只給測試用假上游；不是 https 時只收 127.0.0.1）")
    a = ap.parse_args(argv)
    base = a.gateway_base.rstrip("/")
    u = parse.urlsplit(base)
    if not (u.scheme == "https" or (u.scheme == "http" and u.hostname == "127.0.0.1")):
        raise SystemExit("--gateway-base 只接受 https 或 http://127.0.0.1")
    httpd, st = serve(a.data_dir, base, a.port, stdin=sys.stdin, stdout=sys.stdout, ffmpeg_dir=a.ffmpeg_dir)
    st.desktop.send({"ready": True, "port": httpd.server_address[1]})
    try:
        httpd.serve_forever()
    finally:
        httpd.server_close()


if __name__ == "__main__":
    main()
