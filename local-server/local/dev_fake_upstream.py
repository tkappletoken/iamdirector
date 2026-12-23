"""開發用的假上游（相容 AppleToken /v2 的一小部分）：手動測本機伺服器、跑測試用，不打真的 API、不花錢。**不進 App**
（local/server_manifest.py 的 NOT_PACKED），export-oss 另外帶。只用標準庫。

    python3 local/dev_fake_upstream.py [--port 0] [--price 3.00] [--key-file <路徑>]

開好之後在 stdout 印一行 JSON：

    {"ready": true, "port": N, "base": "http://127.0.0.1:N/v2", "key_file": "<路徑>"}

它只認一把自己產生的假金鑰（每次啟動都不同），寫在 key_file（權限 0600；沒給 --key-file 就放暫存資料夾），不印到畫面。
本機伺服器這樣接（docs/desktop-oss-guide.md）：

    python3 -I local/studio_local.py --data-dir <資料夾> --gateway-base <base>
    然後在 stdin 貼一行：{"op": "init", "token": "<自己產生 32 字元以上>", "key": "<key_file 的內容>"}

目錄只有一個影片模型（siraya/Seedance-2.0）；報價預設 3.00；有 ffmpeg 時成片是一支 2 秒的測試畫面（可以接片、匯出）。
測試（tests/test_local_mode.py 與用它的測試）直接 import 這一份的 FakeUpstream／FAKE／SEEN…，不另抄。
只綁 127.0.0.1，Ctrl-C 結束。
"""
import argparse
import datetime
import json
import os
import re
import secrets
import shutil
import subprocess
import tempfile
import threading
import time
import urllib.parse
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

GOOD = "-".join(["at", "local", secrets.token_hex(12)])     # 假上游只認這一把
SEEN = []                                                    # 假上游收到的 (方法, 路徑, body)
RES_PRICED = re.compile(r"(?i)minimax-h3|seedance")          # 照解析度計價的模型（真上游沒帶 resolution 回 400）
# 報價過期與價格變動（核准卡跟報價脫鉤，2026-11-19）：照真上游 quotes.assertUsable，過期的報價確認時回 400
# 「確認單已過期（有效期 15 分鐘）…」。quote_ttl＝報價回應 expires_at 離現在幾秒；expired＝確認時一律當成過期的
# quote_id；price＝之後的報價改用這個價（None＝3.00）。用到的測試自己 reset_fake()
# usage＝GET /v2/usage 回的列；images＝GET /v2/images/{id} 回的內容（生圖逾時後找回，2026-11-20）
# unique_jobs＝確認時每次回不同的 job id（真上游就是這樣；預設 False＝照舊回 job_abc123，既有測試靠它）
# videos＝GET /v2/videos/{id} 改回這份（{job: 狀態 dict}；沒列的照舊 completed）
FAKE = {"quote_ttl": 900, "expired": set(), "price": None, "issued": {}, "usage": [], "images": {}, "unique_jobs": False,
        "videos": {}, "assets": [], "models": None,     # models：測試可以換一份 /v2/models 目錄（None＝下面預設那份）
        "long": False, "long_quotes": {}, "long_jobs": {}, "long_blobs": {}, "verdicts": [],
        "chat": [], "quote_bodies": {}}                                     # chat：/v2/chat/completions（非 long）排好的回覆字串，照順序拿；沒排照舊回分鏡
# long（長片接力驗收用，預設 False＝上面每一條照舊、輸出一模一樣）：打開之後
#   目錄多一個能力表裡首幀實測過的模型（LONG_MODEL）；確認回不同的 job id，記住那張報價的 body
#   每支成片照 body 的 seconds 做（每個 job 一張不同的靜態雜訊畫面＋不同音高的聲音）；body 帶首幀（frame_images／image_url
#   指到這裡上傳過的 asset://）時，成片開頭半秒就是那張圖——接力有沒有生效，量接縫 SSIM 就分得出來
#   /v2/assets 回不同的 id、記住上傳的內容，/v2/assets/{id}/content 回那一份
#   /v2/chat/completions 回驗片判定：verdicts 有排就照順序拿，沒排回合格
LONG_MODEL = "gputw/minimax-h3"
LONG_PASS = {"subjects_ok": True, "colors_ok": True, "defects": "", "overall": 8}


FAKE_SCRIPT = ("【深夜・末班公車車廂】\n車上只剩小晴一個乘客。她靠著車窗，手機螢幕停在一則沒回的訊息。\n"
               "陳伯（從後照鏡看她）：「小姐，再兩站就是終點了，要不要我開慢一點？」\n小晴愣了一下，擦掉眼淚，笑了。\n"
               "小晴：「不用，我想快點到，明天還要上班。」\n公車停靠終點站。小晴下車，把手機收進口袋，沒有回頭。")


def ratio_rejected(body):
    """照真上游（siraya／Seedance，12-06 正式站與 AppleToken v2-upstream-error-mapping 的實例）：改片（reference_mode edit）
    與首幀／首尾幀生成，比例跟著原片或首幀圖，請求帶了 aspect_ratio → 送件時 400。首幀那條只限 siraya／Seedance
    （minimax-h3 等其他家首幀照收比例）。報價照收（平台不預先擋），
    所以確認那一步才拒收、不扣錢。回上游原文；沒問題回 None。"""
    if not body.get("aspect_ratio"):
        return None
    if body.get("reference_mode") == "edit":
        return ("The parameter ratio specified in the request is not valid. You specified the task type video editing. "
                "For this task type, the output ratio and duration follow the input video.")
    if body.get("frame_images") and re.search(r"(?i)^siraya/|seedance", str(body.get("model") or "")):
        return ("The parameter ratio specified in the request is not valid. For first-frame or first-last-frame "
                "generation, the output ratio follows the first-frame image.")
    return None


def _model_caps():
    """cli/appletoken/core/model_caps.py（各家吃首尾幀的哪個欄位，只有那一份）；找不到（單獨帶出去用）就回 None＝不檢查。"""
    import importlib.util
    p = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "cli", "appletoken", "core", "model_caps.py")
    if not os.path.exists(p):
        return None
    spec = importlib.util.spec_from_file_location("_fake_model_caps", p)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def frames_rejected(body):
    """照真上游：model_caps 實測過首幀吃字串陣列（gputw/minimax-h3）或頂層 image_url（sailflow/minimax-h3）的模型，
    frame_images 送成 {frame_type, image_url} 物件 → 報價 400（12-06 u24a 正式站：sailflow 壞段替換）。
    只在測試換過目錄（FAKE["models"]）而且目錄裡有這個模型時才擋：預設目錄不受影響，既有測試照舊。"""
    rows = [m for m in (FAKE.get("models") or []) if isinstance(m, dict)]
    model = body.get("model")
    if not any(model in (m.get("ref"), m.get("slug"), m.get("id")) for m in rows):
        return None
    fi = body.get("frame_images")
    if not isinstance(fi, list) or not any(isinstance(x, dict) for x in fi):
        return None
    mc = _model_caps()
    ff = (mc.caps(model).get("first_frame") or {}) if mc else {}
    if ff.get("status") == "ok" and ff.get("field") in ("frame_images_str", "image_url"):
        return "frame_images 的每一項都要是圖片網址或 data URI"
    return None


def n_rejected(body):
    """照真上游：目錄（FAKE["models"]）寫 constraints.acceptsN false 的生圖模型沒有 n 這個參數，連 n=1 都回 400
    （12-22 u27 正式站：角色頁生參考圖選 Seedream 5.5）。目錄沒寫的不擋（既有測試照舊）。"""
    rows = [m for m in (FAKE.get("models") or []) if isinstance(m, dict)]
    row = next((m for m in rows if body.get("model") in (m.get("ref"), m.get("slug"), m.get("id"))), None)
    if row and "n" in body and (row.get("constraints") or {}).get("acceptsN") is False:
        return "%s 每次固定產生 1 張圖，不接受 n" % str(row.get("ref") or "").split("/")[-1]
    return None


def seconds_rejected(body):
    """照 AppleToken gateway validate.ts：目錄（FAKE["models"]）這個模型有寫秒數規則（allowed_seconds／min_seconds／
    max_seconds，首幀模式再套 modes.first_frame／first_last_frame）時，報價就擋不收的秒數。目錄沒寫的模型不擋
    （預設目錄沒有秒數規則，既有測試照舊）。edit（seconds 跟著原片）與 -1 不擋。回上游的那句話；沒問題回 None。"""
    rows = [m for m in (FAKE.get("models") or []) if isinstance(m, dict)]
    row = next((m for m in rows if body.get("model") in (m.get("ref"), m.get("slug"), m.get("id"))), None)
    secs = body.get("seconds")
    if not row or secs is None or secs == -1 or body.get("reference_mode") == "edit":
        return None
    def keys(o):                                         # /v2/models 是駝峰（minSeconds…），舊形狀是底線：兩種都認
        o = o if isinstance(o, dict) else {}
        return {k: o[k] if o.get(k) is not None else o.get(cm) for k, cm in
                (("allowed_seconds", "allowedSeconds"), ("min_seconds", "minSeconds"), ("max_seconds", "maxSeconds"))
                if (o.get(k) if o.get(k) is not None else o.get(cm)) is not None}
    raw = row.get("constraints") or {}
    c = keys(raw)
    n = len(body.get("frame_images") or [])
    sub = keys((raw.get("modes") or {}).get("first_last_frame" if n >= 2 else "first_frame")) if n else {}
    if sub:
        c.update(sub)
        if sub.get("allowed_seconds"):
            c.pop("min_seconds", None)
            c.pop("max_seconds", None)
        else:
            c.pop("allowed_seconds", None)
    name = row.get("ref") or body.get("model")
    if c.get("allowed_seconds"):
        return None if secs in c["allowed_seconds"] else "%s 只接受 %s 秒" % (name, "/".join(map(str, c["allowed_seconds"])))
    lo, hi = c.get("min_seconds", 1), c.get("max_seconds", 60)
    return None if lo <= secs <= hi else "%s 的長度需在 %s–%s 秒之間" % (name, lo, hi)


def _catalog_res(model):
    """換過的目錄（FAKE["models"]）裡這個模型的 constraints.resolutions；預設目錄沒有這一欄，回 None。"""
    for m in FAKE.get("models") or []:
        if isinstance(m, dict) and model in (m.get("ref"), m.get("slug")):
            r = (m.get("constraints") or {}).get("resolutions")
            return list(r) if isinstance(r, list) and r else None
    return None


def _user_text(body):
    m = [x for x in (body.get("messages") or []) if isinstance(x, dict) and x.get("role") == "user"]
    return str(m[-1].get("content") or "") if m else ""


def _script_ask(body):
    m = [x for x in (body.get("messages") or []) if isinstance(x, dict) and x.get("role") == "system"]
    return bool(m) and "短片編劇" in str(m[0].get("content") or "")


def reset_fake():
    FAKE.update(quote_ttl=900, expired=set(), price=None, issued={}, usage=[], images={}, unique_jobs=False, videos={}, assets=[], models=None,
                long=False, long_quotes={}, long_jobs={}, long_blobs={}, verdicts=[], chat=[], quote_bodies={})
GONE = set()                                                 # 上游已經清掉成品的任務 id（B3）
PNG = bytes.fromhex("89504e470d0a1a0a0000000d49484452000000010000000108060000001f15c4890000000d4944415478da63f8ffff3f0005fe02fea7d6a4c40000000049454e44ae426082")
MEDIA = {"mp4": b"\x00\x00\x00\x18ftypmp42" + b"x" * 100, "mp3": b"ID3" + b"\x00" * 7 + b"\xff\xfb" + b"a" * 400}


def make_media():
    """有 ffmpeg 就做一支真的 2 秒 mp4 與一段 wav，給匯出測試真的拼接用。"""
    ff = shutil.which("ffmpeg")
    if not ff:
        return False
    d = tempfile.mkdtemp(prefix="lm-media-")
    try:
        subprocess.run([ff, "-loglevel", "error", "-y", "-f", "lavfi", "-i", "testsrc2=s=320x240:d=2:r=24",
                        "-pix_fmt", "yuv420p", os.path.join(d, "v.mp4")], check=True, timeout=60)
        subprocess.run([ff, "-loglevel", "error", "-y", "-f", "lavfi", "-i", "sine=f=440:d=1.5",
                        os.path.join(d, "a.wav")], check=True, timeout=60)
        with open(os.path.join(d, "v.mp4"), "rb") as f:
            MEDIA["mp4"] = f.read()
        with open(os.path.join(d, "a.wav"), "rb") as f:
            MEDIA["wav"] = f.read()
        return True
    finally:
        shutil.rmtree(d, ignore_errors=True)


def _long_first(body):
    """報價 body 裡的首幀 → 這裡上傳過的素材內容（沒有就 None）。認 frame_images（字串或物件）與 image_url。"""
    fi = body.get("frame_images")
    ref = None
    if isinstance(fi, list) and fi:
        x = next((f for f in fi if not isinstance(f, dict) or f.get("frame_type") in (None, "first_frame")), None)
        ref = x.get("image_url") if isinstance(x, dict) else x
    ref = ref or body.get("image_url")
    m = re.match(r"^asset://(ast_[0-9a-f]{20})$", str(ref or ""))
    return FAKE["long_blobs"].get(m.group(1)) if m else None


def _long_video(jid):
    """長片模式的成片（做一次就記住）：秒數照報價、每個 job 不同的雜訊畫面與音高；有首幀就把開頭半秒（6 格）蓋成那張圖
    （真的片開頭幾格都跟首幀很像；接縫的 SSIM 量法實際會比到開頭第 2 格，只蓋 1 格會被平均成 0.5 左右）。"""
    job = FAKE["long_jobs"][jid]
    if job.get("mp4"):
        return job["mp4"]
    import random
    ff = shutil.which("ffmpeg")
    if not ff:
        return MEDIA["mp4"]
    body = job["body"]
    sec = max(0.5, float(body.get("seconds") or 2))
    rnd = random.Random(jid)
    d = tempfile.mkdtemp(prefix="fake-long-")
    try:
        noise = os.path.join(d, "n.ppm")
        with open(noise, "wb") as f:                     # 80×60 的雜訊放大成 320×240：每個 job 的畫面結構都不一樣（下面用高品質編碼，接縫才量得準）
            f.write(b"P6 80 60 255\n" + bytes(rnd.randrange(256) for _ in range(80 * 60 * 3)))
        args = [ff, "-loglevel", "error", "-y", "-loop", "1", "-framerate", "12", "-t", str(sec), "-i", noise,
                "-f", "lavfi", "-i", "sine=f=%d:d=%s" % (220 + rnd.randrange(600), sec)]
        first = _long_first(body)
        if first:
            fp = os.path.join(d, "first.png")
            with open(fp, "wb") as f:
                f.write(first)
            args += ["-i", fp, "-filter_complex",
                     "[0:v]scale=320:240:flags=neighbor,setsar=1[b];[2:v]scale=320:240,setsar=1[f];"
                     "[b][f]overlay=enable='lt(n,6)'[v]", "-map", "[v]"]
        else:
            args += ["-vf", "scale=320:240:flags=neighbor,setsar=1", "-map", "0:v"]
        out = os.path.join(d, "v.mp4")
        enc = ["-c:v", "libx264", "-crf", "4"] if _has_x264(ff) else ["-c:v", "h264_videotoolbox", "-b:v", "20M"]
        subprocess.run(args + ["-map", "1:a", "-t", str(sec), "-pix_fmt", "yuv420p"] + enc + ["-c:a", "aac", out],
                       check=True, timeout=120)
        with open(out, "rb") as f:
            job["mp4"] = f.read()
        return job["mp4"]
    finally:
        shutil.rmtree(d, ignore_errors=True)


def _has_x264(ff, _seen={}):
    if ff not in _seen:
        r = subprocess.run([ff, "-hide_banner", "-encoders"], capture_output=True, text=True, timeout=30)
        _seen[ff] = "libx264" in r.stdout
    return _seen[ff]


class FakeUpstream(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"

    def log_message(self, *a):
        pass

    def _out(self, code, obj, ctype="application/json"):
        raw = obj if isinstance(obj, bytes) else json.dumps(obj).encode()
        self.send_response(code)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(raw)))
        self.end_headers()
        self.wfile.write(raw)

    def _auth(self):
        if self.headers.get("Authorization") != "Bearer " + GOOD:
            self._out(401, {"error": {"code": "invalid_api_key", "message": "bad key"}})
            return False
        return True

    def do_GET(self):
        SEEN.append(("GET", self.path, None))
        if not self._auth():
            return
        p = self.path
        if p == "/v2/me":
            return self._out(200, {"available": 12.5})
        if p == "/v2/models" and FAKE.get("models"):
            return self._out(200, {"data": FAKE["models"]})
        if p == "/v2/models":
            data = [{"slug": "siraya/Seedance-2.0", "ref": "siraya/Seedance-2.0", "family": "seedance-2.0",
                     "provider": {"id": "siraya"}, "capabilities": ["video"], "modality": "video", "name": "Seedance-2.0"}]
            if FAKE["long"]:
                data.append({"slug": LONG_MODEL, "ref": LONG_MODEL, "family": "minimax-h3", "provider": {"id": "gputw"},
                             "capabilities": ["video"], "modality": "video", "name": "minimax-h3"})
            return self._out(200, {"data": data})
        if FAKE["long"] and p.startswith("/v2/videos/") and p.endswith("/content") and p.split("/")[3] in FAKE["long_jobs"]:
            return self._out(200, _long_video(p.split("/")[3]), "video/mp4")
        if FAKE["long"] and re.match(r"^/v2/assets/ast_[0-9a-f]{20}/content$", p) and p.split("/")[3] in FAKE["long_blobs"]:
            return self._out(200, FAKE["long_blobs"][p.split("/")[3]], "image/png")
        if p.startswith("/v2/videos/job_tr") and p.endswith("/content"):
            return self._out(200, MEDIA.get("mp4a", MEDIA["mp4"]), "video/mp4")
        if p.startswith("/v2/videos/") and p.endswith("/content"):
            if p.split("/")[3] in GONE:
                return self._out(404, {"error": {"code": "not_found", "message": "gone"}})
            return self._out(200, MEDIA["mp4"], "video/mp4")
        if p.startswith("/v2/videos/"):
            vid = p.rsplit("/", 1)[1]
            if vid in FAKE["videos"]:
                return self._out(200, dict(FAKE["videos"][vid], id=vid))
            return self._out(200, {"id": vid, "status": "completed", "model": "siraya/Seedance-2.0"})
        if p.startswith("/v2/music/") and p.endswith("/content"):
            return self._out(200, MEDIA.get("wav", MEDIA["mp3"]), "audio/wav" if "wav" in MEDIA else "audio/mpeg")
        if p.startswith("/v2/music/"):
            return self._out(200, {"id": p.split("/")[3], "status": "completed"})
        if p == "/v2/images/img_fake1/content/0":
            return self._out(200, PNG, "image/png")
        if p.startswith("/v2/usage"):
            return self._out(200, {"object": "list", "data": FAKE["usage"]})
        if p.startswith("/v2/images/") and p.split("/")[3] in FAKE["images"]:
            if p.count("/") == 5:                        # /v2/images/{id}/content/{i}
                return self._out(200, PNG, "image/png")
            return self._out(200, FAKE["images"][p.split("/")[3]])
        if re.match(r"^/v2/assets/ast_[0-9a-f]{20}/content$", p):     # 素材原檔（要排在下面的清單之前，不然被清單接走、回成 JSON）
            return self._out(200, PNG, "image/png")
        if p.startswith("/v2/assets"):
            tag = (urllib.parse.parse_qs(urllib.parse.urlsplit(self.path).query).get("tag") or [None])[0]       # 跟真的上游一樣：tag 照上游自己的標籤篩
            return self._out(200, {"data": [x for x in (FAKE.get("assets") or []) if not tag or tag in (x.get("tags") or [])]})
        return self._out(404, {"error": "nope"})

    def do_POST(self):
        n = int(self.headers.get("Content-Length") or 0)
        body = json.loads(self.rfile.read(n) or b"{}")
        SEEN.append(("POST", self.path, body))
        if not self._auth():
            return
        p = self.path
        if p == "/v2/videos/generations":
            # 照真上游：依解析度計價的模型（minimax-h3、Seedance）報價沒帶 resolution → 400（11-19 迷因範本第一次實戰卡在這裡，
            # 假上游比真上游寬鬆所以測試沒抓到；kb 的 fake_v24／v28 早就有這條）
            if not body.get("quote_id") and RES_PRICED.search(str(body.get("model") or "")) and not body.get("resolution"):
                return self._out(400, {"error": {"code": "validation_error", "message": "這個模型的計價依解析度區分，請指定 resolution"}})
            why = None if body.get("quote_id") else (frames_rejected(body) or seconds_rejected(body))
            if why:
                return self._out(400, {"error": {"code": "validation_error", "message": why}})
            # 照真上游：目錄（FAKE["models"]）列了 constraints.resolutions，報價帶了清單外的解析度 → 400（u24 驗收：minimax-h3-ref 收到 1080p）
            res_ok = _catalog_res(body.get("model"))
            if not body.get("quote_id") and res_ok and body.get("resolution") and body["resolution"] not in res_ok:
                return self._out(400, {"error": {"code": "validation_error", "message": "支援的解析度為 " + "、".join(res_ok)}})
            if body.get("quote_id"):
                if body.get("confirm") and (body["quote_id"] in FAKE["expired"]
                                            or FAKE["issued"].get(body["quote_id"], 1e18) <= time.time()):
                    return self._out(400, {"error": {"code": "validation_error",
                                                     "message": "確認單已過期（有效期 15 分鐘），請重新送出一次請求"}})
                bad = body.get("confirm") and ratio_rejected(FAKE["quote_bodies"].get(body["quote_id"]) or {})
                if bad:
                    return self._out(400, {"error": {"code": "validation_error", "message": "上游拒絕了這個請求",
                                                     "upstream_message": bad}})
                if body.get("confirm") and FAKE["long"]:
                    jid = "job_" + secrets.token_hex(6)
                    FAKE["long_jobs"][jid] = {"body": FAKE["long_quotes"].get(body["quote_id"]) or {}}
                    return self._out(200, {"id": jid, "status": "queued"})
                if body.get("confirm"):
                    jid = "job_" + secrets.token_hex(6) if FAKE["unique_jobs"] else "job_abc123"
                    return self._out(200, {"id": jid, "status": "queued"})
                return self._out(200, {"quote_id": body["quote_id"], "status": "cancelled"})
            qid, exp = "q_" + secrets.token_hex(4), time.time() + FAKE["quote_ttl"]
            FAKE["issued"][qid] = exp
            FAKE["quote_bodies"][qid] = body
            if FAKE["long"]:
                FAKE["long_quotes"][qid] = body
            # resolved：平台解析後、實際會送出去的參數（全部）。真的 /v2 確認單有這一欄，ui2 讀 resolved.seconds，
            # 沒有它畫面會照規則擋下送出（「確認單缺少秒數或費用」）。形狀照 cli/tests/fake_studio.py（照 studio_admin 量的）
            return self._out(200, {"quote_id": qid, "estimate": {"points": FAKE["price"] or "3.00"},
                                   "expires_at": datetime.datetime.fromtimestamp(exp, datetime.timezone.utc).isoformat(),
                                   "resolved": {k: v for k, v in body.items() if k != "require_confirmation"},
                                   "status": "needs_confirmation"})
        if p in ("/v2/quote", "/v2/images/generations"):
            why = n_rejected(body) or (frames_rejected(body) if p == "/v2/quote" else None)
            if why:
                return self._out(400, {"error": {"code": "validation_error", "message": why}})
        if p == "/v2/quote":
            res_ok = _catalog_res(body.get("model"))
            if res_ok and body.get("resolution") and body["resolution"] not in res_ok:
                return self._out(400, {"error": {"code": "validation_error", "message": "支援的解析度為 " + "、".join(res_ok)}})
            return self._out(200, {"est_cost": "1.20"})
        if p == "/v2/audio/speech":
            return self._out(200, MEDIA.get("wav", MEDIA["mp3"]), "audio/wav" if "wav" in MEDIA else "audio/mpeg")
        if p == "/v2/music/generations":
            return self._out(200, {"id": "mus_abc", "status": "completed"})
        if p == "/v2/assets" and FAKE["long"]:
            import base64 as b64
            aid = "ast_" + secrets.token_hex(10)
            m = re.match(r"^data:[^;,]+;base64,(.*)$", str(body.get("source") or ""), re.S)
            FAKE["long_blobs"][aid] = b64.b64decode(m.group(1)) if m else b""
            return self._out(200, {"id": aid, "status": "ready"})
        if p == "/v2/assets":
            return self._out(200, {"id": "ast_" + "a1" * 10, "status": "ready"})
        if p == "/v2/images/generations":
            if body.get("prompt") == "slow":                 # B6：上游還在輪詢（GMI 生圖在 gateway 裡最多等 600 秒）
                time.sleep(1.5)
            if body.get("prompt") == "drop":                 # 送出去之後連線斷了（nginx 切掉、網路斷）：一個位元組都不回
                self.close_connection = True
                return
            if body.get("response_format") == "b64_json":
                import base64 as b64
                return self._out(200, {"id": "img_fake1", "data": [{"b64_json": b64.b64encode(PNG).decode()}]})
            if body.get("prompt") == "url-only":
                return self._out(200, {"id": "img_fake1", "data": [{"url": "https://example.invalid/x.png"}]})
            return self._out(200, {"data": [{"url": "https://example.invalid/x.png"}]})
        if p == "/v2/audio/transcriptions":
            ok = isinstance(body.get("file"), str) and body["file"].startswith("data:audio/wav;base64,")
            return self._out(200 if ok else 400, {"text": "雨停之前，我會一直在這裡等。"} if ok else
                             {"error": {"code": "validation_error", "message": "file 只接受音訊"}})
        if p == "/v2/chat/completions" and FAKE["long"]:
            v = FAKE["verdicts"].pop(0) if FAKE["verdicts"] else LONG_PASS
            return self._out(200, {"id": "chatcmpl_long", "usage": {"prompt_tokens": 10, "completion_tokens": 20,
                                                                     "total_tokens": 30},
                                   "choices": [{"message": {"content": json.dumps(v)}}]})
        if p == "/v2/chat/completions" and _script_ask(body):     # LibTV P9：先寫成劇本
            return self._out(200, {"id": "chatcmpl_script", "usage": {"prompt_tokens": 10, "completion_tokens": 40,
                                                                       "total_tokens": 50},
                                   "choices": [{"message": {"content": json.dumps({"script": FAKE_SCRIPT},
                                                                                  ensure_ascii=False)}}]})
        if p == "/v2/chat/completions" and "【" in _user_text(body):  # 拿劇本當故事拆鏡：每一行動作／台詞一鏡
            rows = [x for x in _user_text(body).split("\n") if x.strip() and not x.startswith(("<", "【"))]
            shots = [{"prompt": x.strip()[:80], "seconds": 5} for x in rows[:6]]
            return self._out(200, {"id": "chatcmpl_1", "usage": {"prompt_tokens": 10, "completion_tokens": 20,
                                                                  "total_tokens": 30},
                                   "choices": [{"message": {"content": json.dumps({"shots": shots}, ensure_ascii=False)}}]})
        if p == "/v2/chat/completions":
            if FAKE["chat"]:                             # 測試排好的模型回覆（打字就生道具等）：照順序拿一筆
                return self._out(200, {"id": "chatcmpl_1", "usage": {"prompt_tokens": 10, "completion_tokens": 20,
                                                                      "total_tokens": 30},
                                       "choices": [{"message": {"content": FAKE["chat"].pop(0)}}]})
            shots = [{"prompt": "便利店夜景，店員抬頭", "seconds": 5}, {"prompt": "客人推門進來", "seconds": 5}]
            return self._out(200, {"id": "chatcmpl_1", "usage": {"prompt_tokens": 10, "completion_tokens": 20,
                                                                  "total_tokens": 30},
                                   "choices": [{"message": {"content": json.dumps({"shots": shots}, ensure_ascii=False)}}]})
        if p == "/v2/ratings":                           # 驗片評分（/api/qc/rate 轉過來）：同一件重評覆蓋
            return self._out(200, {"id": "rat_" + str(body.get("request_id") or "x")[:40], "score": body.get("score"),
                                   "tags": body.get("tags") or []})
        return self._out(404, {"error": "nope"})


def start_fake():
    srv = ThreadingHTTPServer(("127.0.0.1", 0), FakeUpstream)
    srv.daemon_threads = True
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    return srv


def write_key(path):
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    try:
        os.write(fd, GOOD.encode())
    finally:
        os.close(fd)
    return path


def start(port=0, price=None, key_file=None):
    """單獨跑的設定 → (server, 就緒那一行的 dict)：有 ffmpeg 就做真的測試片、每次確認回不同的 job id。"""
    make_media()
    FAKE["unique_jobs"] = True
    if price is not None:
        FAKE["price"] = price
    srv = ThreadingHTTPServer(("127.0.0.1", port), FakeUpstream)
    key_file = write_key(key_file or os.path.join(tempfile.mkdtemp(prefix="fake-upstream-"), "key"))
    p = srv.server_address[1]
    return srv, {"ready": True, "port": p, "base": "http://127.0.0.1:%d/v2" % p, "key_file": key_file}


def main(argv=None):
    ap = argparse.ArgumentParser(description="開發用的假上游（手動測本機伺服器用）")
    ap.add_argument("--port", type=int, default=0)
    ap.add_argument("--price", help="每次報價的金額（預設 3.00）")
    ap.add_argument("--key-file", help="假金鑰寫到哪裡（0600）")
    a = ap.parse_args(argv)
    srv, ready = start(a.port, a.price, a.key_file)
    print(json.dumps(ready), flush=True)
    try:
        srv.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        srv.server_close()


if __name__ == "__main__":
    main()
