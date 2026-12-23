"""iamdirector.app（舊網址 studio.appletoken.app） 的 `/api/*` 表面。

這一層就是 `WORKBENCH_API` 白名單，**不多不少**——工作台畫面上按得到的才做。
每一支的參數規則、逾時、body 上限、輪詢節奏，都是照 `studio_admin.py` 與
`ui2.html` 實際量到的值寫的，不是照文件語感猜的。

兩件這一層刻意做、而工作台前端沒做的事：

1. **參數在本機先檢查一次。** studio 對 id／limit／key 都有正則，不合回 400。
   本機先擋是為了讓錯誤訊息說得出「哪個參數、要長什麼樣」，
   而不是拿一個上游的 400 回來讓人猜。這不是重複驗證——
   伺服器那一份仍然是權威，這一份只負責把話講清楚。

2. **`/api/download` 真的去把位元組拿回來。** 工作台前端沒有這麼做：
   它的 `fetch` 覆寫攔在請求送出之前，直接偽造一個
   `{src, file}` 的 Response，真正的 GET 從來沒發出去，
   位元組是靠 `<video src>` 讓瀏覽器原生去抓的。
   CLI 沒有瀏覽器，所以這一段要自己接。
"""

import json
import re
import urllib.error
import urllib.request
import uuid

from .errors import ValidationError

# ── 參數規則：全部出自 studio_admin.py 的實際檢查，不是猜的 ──────────────
JOB_ID_RE = re.compile(r"^[A-Za-z0-9_-]{1,64}$")        # /api/status、/api/download
QUOTE_REF_RE = re.compile(r"^[A-Za-z0-9_-]{1,128}$")   # studio_admin.py 的 /api/confirm-status
PP_ID_RE = re.compile(r"^pp_[A-Za-z0-9]{1,64}$")        # /api/post-process-*
ASSET_ID_RE = re.compile(r"^ast_[0-9a-f]{20}$")         # /api/assets/delete、/content、/update
UPLOAD_ID_RE = re.compile(r"^upl_[0-9a-f]{32}$")        # /api/assets/uploads/complete（studio_admin.UPLOAD_ID）
STORE_KEY_RE = re.compile(r"^[a-z0-9_-]{1,32}$")        # /api/store
STORE_KEYS_MAX = 64                                     # /api/store?keys= 的上限（studio_admin.STORE_KEYS_MAX）
USAGE_LIMIT_RE = re.compile(r"^[0-9]{1,4}$")            # /api/usage（studio 那層的形狀檢查）
# **不是標準 UUID 正則**：studio 那層寫的是 `^[0-9a-fA-F-]{36}$`，
# 只管長度與字元集，不管連字號的位置。照抄它——比它嚴的話，
# 我們會擋掉 studio 收得下的 id，而症狀是「工作台做得到、CLI 說格式錯」。
PROJECT_ID_RE = re.compile(r"^[0-9a-fA-F-]{36}$")        # /api/projects/*
SB_QUOTE_RE = re.compile(r"^sb_[0-9a-f]{24}$")             # /api/storyboard（storyboard.QUOTE_ID）
SP_QUOTE_RE = re.compile(r"^sp_[0-9a-f]{24}$")             # /api/text-prop（text_prop.QUOTE_ID）
TEXT_PROP_MAX = 60                                         # /api/text-prop/quote 的 text 上限（text_prop.MAX_TEXT）
PROJECT_ACTIONS = ("add", "remove")
# 網頁版只用點數（studio_admin.web_points_only，STUDIO_WEB_POINTS_ONLY=on；預設 off）：
#   這三支 POST 回 403 {"error": payer.POINTS_ONLY_MSG, "code": "points_only"}（studio_admin.POINTS_ONLY_POST）；
#   花錢的路遇到自帶金鑰回 409 同一個 code；GET /api/payer 多一欄 points_only: true、每項只剩 points。
PAYER_POINTS_ONLY_POST = ("/api/payer/key", "/api/payer/key/delete", "/api/payer/choice")
PAYER_POINTS_ONLY_CODE = "points_only"
# 角色使用權（cast_refs.rights_check，STUDIO_CAST_PROFILE=on；預設 off）：/api/estimate 與 /api/generate 的
#   body 可多帶 cast_check（角色名清單，不送上游）；用到的角色沒勾使用權 → 400
#   {"error": "@名字 還沒確認使用權…", "code": "cast_rights_required", "names": [...]}。帶 cast（角色名或 true）時也會檢查。
CAST_CHECK_FIELD = "cast_check"
CAST_RIGHTS_CODE = "cast_rights_required"
# 參考圖自動標定（cast_refs.with_ref_labels，STUDIO_REF_LABELS=on；預設 off）：/api/estimate 與 /api/generate 的
#   body 可多帶 ref_labels（[{url, who, kind}]，kind＝char／outfit／scene／prop／style／motion／previs，不送上游）；
#   開著時後端照組好的 input_references 編號，在 prompt 最前面寫「圖片1 是小晴，…」。關著只拿掉這一欄。
REF_LABELS_FIELD = "ref_labels"
# 場景表的多角度與全景（scene_angles.py，STUDIO_SCENE_ANGLES=on；預設 off＝工作台的 missing 裡有 /api/scene-angles）：
#   場景卡（characters 裡 kind 為 scene 的卡）refs[].role 多了這五個角度與 pano（等距長方投影的全景）。
#   送件照舊走 cast 參考包，這些圖跟乾淨版一樣整卡帶上。/api/scene-angles 只組 body、不花錢，CLI 不接；
#   要補角度直接 image_generate（帶場景圖），role 照這張表寫，工作台才認得是哪一格。
SCENE_ANGLE_ROLES = ("front", "reverse", "left", "right", "top")
SCENE_PANO_ROLE = "pano"

# /api/wallet/history 的 limit。**studio 那一層只檢查 `str(v).isdigit()`**
# （wallet_web.py:131），沒有範圍檢查——真正的夾在更下面：
# `wallet.history()` 是 `max(1, min(int(limit), 500))`，**靜默夾**不是拒絕。
# 這跟 /api/usage 的行為相反（那邊超過會 400），所以兩者不可以共用檢查：
# 在這裡照 usage 的寫法擋掉 9999，會擋掉一個 studio 收得下的值。
WALLET_LIMIT_RE = re.compile(r"^[0-9]+$")
WALLET_HISTORY_CLAMP = 500

# ⚠ **usage 與 assets 的 limit 是兩組不同的範圍，不要共用常數。**
#   /v2/usage   min(1).max(500).default(100)   ← gateway 的 limitSchema
#   /v2/assets  min(1).max(100).default(50)    ← gateway 的 assetListSchema
#
# 而且 studio 那一層擋不住超出的值：它的正則是 ^[0-9]{1,4}$（到 9999），
# 旁邊的註解寫「limit 由 gateway 夾在 1–1000」——**那句話兩個地方都錯**：
# 數字是 500 不是 1000，而且 zod 的 .max() 是**拒絕**不是夾，超過會 400。
# 所以本機先擋，訊息才說得出真正的上限；照那句註解寫的人會拿到一個看不懂的 400。
USAGE_LIMIT_MAX = 500
ASSETS_LIMIT_MAX = 100

# body 上限：studio 預設 512KB，只有 /api/assets 放寬到 24MB。
BODY_LIMIT_DEFAULT = 512 * 1024
BODY_LIMIT_ASSETS = 24 * 1024 * 1024

# 逾時：studio 內部呼叫 15s；送件類 120s。我們的 client 要比它寬一點，
# 否則會在它還在等上游時自己先斷，然後我們分不出「它沒收到」還是「它還在跑」——
# 而那個分不出來，正是花錢請求不能重試的原因。
TIMEOUT_DEFAULT = 30
TIMEOUT_GENERATE = 150

# 輪詢節奏：出自 ui2.html 的 poll()，不是自己定的。
VIDEO_POLL_START = 4.0
VIDEO_POLL_FACTOR = 1.25
VIDEO_POLL_MAX = 20.0
VIDEO_POLL_429 = 60.0
VIDEO_TERMINAL = ("completed", "failed")

# post-process：前 5 次 1500ms、之後 3000ms、最多 60 次（約 2 分鐘）。
PP_POLL_FAST = 1.5
PP_POLL_SLOW = 3.0
PP_POLL_FAST_COUNT = 5
PP_POLL_MAX_TRIES = 60
# 值域出自 post_processes 表的 CHECK 約束。**完成態是 completed，不是 succeeded**——
# 工作台在這裡踩過：輪詢認 succeeded、自己寫的 mock 也回 succeeded，
# 955 項測試全綠而真實環境一路等到逾時。
PP_STATUSES = ("queued", "processing", "completed", "failed")
PP_TERMINAL = ("completed", "failed")

AUDIO_STYLES = ("phone", "walkie", "radio", "vinyl", "muffled",
                "hall", "lofi_16k", "lofi_24k", "mute")


def _check(value, pattern, what, shape):
    if not isinstance(value, str) or not pattern.match(value):
        raise ValidationError("%s 不合規則：要符合 %s，拿到的是 %r"
                              % (what, shape, value))
    return value


def _check_body(payload, limit, what):
    n = len(json.dumps(payload).encode("utf-8"))
    if n > limit:
        raise ValidationError(
            "%s 的 body 是 %d bytes，超過 studio 的上限 %d bytes。"
            % (what, n, limit))
    return payload


def is_confirmation(d):
    """這個回應是不是一張確認單？判準跟工作台前端逐字一致。

    **不是確認單就代表工作已經被建立了、錢已經花了**——
    這個判斷錯一邊的後果不對稱，所以三個條件一個都不能少。
    """
    return isinstance(d, dict) and (
        d.get("object") == "video.confirmation"
        or d.get("status") == "needs_confirmation"
        or d.get("status") == "cancelled")



def _no_confirm(payload):
    """報價的 payload 不准帶 quote_id／confirm：那會讓「只報價」變成「確認並扣款」。"""
    if isinstance(payload, dict) and ({"quote_id", "confirm"} & set(payload)):
        raise ValidationError("報價不收 quote_id／confirm——要送出請用 *_confirm")


_UNSET = object()


def post_form(url, fields, blob, mime, filename, timeout=TIMEOUT_GENERATE):
    """S3 POST policy 的 multipart/form-data：fields 原樣放前面，檔案放最後一個欄位 file
    （AppleToken 文件「預簽直傳」）。**不帶任何本站的憑證**——這是上游的儲存，不是 studio。"""
    if not str(url).startswith("https://"):
        raise ValidationError("直傳網址要是 https：%s" % url)
    b = "----at%s" % uuid.uuid4().hex
    parts = []
    for k, v in fields.items():
        parts.append(('--%s\r\nContent-Disposition: form-data; name="%s"\r\n\r\n%s\r\n' % (b, k, v)).encode())
    safe = re.sub(r'[^A-Za-z0-9._-]', "_", filename)[:80] or "file"
    parts.append(('--%s\r\nContent-Disposition: form-data; name="file"; filename="%s"\r\n'
                  'Content-Type: %s\r\n\r\n' % (b, safe, mime)).encode() + blob + b"\r\n")
    parts.append(("--%s--\r\n" % b).encode())
    req = urllib.request.Request(url, data=b"".join(parts), method="POST",
                                 headers={"Content-Type": "multipart/form-data; boundary=" + b})
    try:
        with urllib.request.urlopen(req, timeout=timeout) as r:
            return r.status
    except urllib.error.HTTPError as e:
        raise ValidationError("上游儲存拒收這個檔案（HTTP %d）：%s"
                              % (e.code, e.read().decode(errors="replace")[:300])) from None

class Workbench:
    """把 `/api/*` 包成方法。這一層不做 I/O 政策決定（不問人、不決定擋不擋）。"""

    def __init__(self, client):
        self.c = client

    # ── 不需要創作者資格的兩支 ────────────────────────────────────
    # studio 刻意讓這兩支不掛任何 guard。對 CLI 很有用：
    # 它們是「服務層通不通」與「登入身分有沒有問題」的**分離器**——
    # 這兩支通、/api/me 401，就是身分的事，不是 studio 掛了。

    def version(self):
        return self.c.get("/api/version")

    def healthz(self):
        return self.c.get("/healthz")

    # ── 唯讀 ──────────────────────────────────────────────────
    def model_groups(self):
        return self.c.get("/api/model-groups")

    def me(self):
        return self.c.get("/api/me")

    def usage(self, limit=50):
        limit = str(limit)
        _check(limit, USAGE_LIMIT_RE, "usage 的 limit", "^[0-9]{1,4}$")
        if not 1 <= int(limit) <= USAGE_LIMIT_MAX:
            raise ValidationError(
                "usage 的 limit 要在 1–%d 之間，拿到 %s。"
                "（上限是 gateway 定的，超過會被拒絕而不是縮到上限。）"
                % (USAGE_LIMIT_MAX, limit))
        return self.c.get("/api/usage", params={"limit": limit})

    def assets(self, limit=None, status=None, type=None, tag=None):
        # studio 只挑這四個參數重組（limit／status／type／tag），其餘丟棄——多送沒有意義，所以這裡也只收這四個。
        # limit 的上限是 100，**跟 usage 的 500 不一樣**——共用常數會讓其中一支錯。
        if limit is not None and not 1 <= int(limit) <= ASSETS_LIMIT_MAX:
            raise ValidationError(
                "assets 的 limit 要在 1–%d 之間，拿到 %s。"
                "（注意這跟 usage 的 %d 不是同一個上限。）"
                % (ASSETS_LIMIT_MAX, limit, USAGE_LIMIT_MAX))
        return self.c.get("/api/assets", params={
            "limit": limit, "status": status, "type": type, "tag": tag})

    def assets_support(self):
        return self.c.get("/api/assets/support")

    # ── 專案分組 ────────────────────────────────────────────
    # 分組表在 console 那一側（不是影片站的庫），studio 只是轉發。
    # **刪專案不會刪作品**——studio 的前端訊息就寫著「作品都還在」，
    # 這一點要寫進工具說明裡，否則 agent 會以為 delete 會毀掉成品而不敢用，
    # 或反過來以為它會清理成品而拿它當清理手段。
    def projects(self):
        """回 {"projects": [...], "items": {item_id: [project_id, ...]}}。

        ⚠ **`items` 的鍵是作品，不是專案。** 反過來寫的話，依專案篩選會
        對每個專案都篩出空的，而畫面上跟「這個專案真的沒東西」一模一樣。

        判準是消費端：`ui2.html` 是唯一讀它的地方，四處一致 ——
            7201  let PROJ_ITEMS = {};   // {job_id: [project_id, ...]}
            7389  !(j.id && (PROJ_ITEMS[j.id] || []).length)      未分類
            7391  (PROJ_ITEMS[j.id] || []).includes(projFilter)   依專案篩
            7420  const mine = PROJ_ITEMS[job.id] || []
            7457  const mine = new Set(PROJ_ITEMS[job.id] || [])
        而那段在正式站跑著。

        這一行 2026-09-08 之前是反的，跟假伺服器、CLI 的件數、
        工作台的專案管理頁一共錯在四個地方；前三個都有測試守著了，
        **這一個沒有** —— 而 `CLAUDE.md` 明寫「回應形狀寫死在
        `cli/appletoken/core/api.py`」，下一個人查形狀第一站就是它。

        兩個欄位在**同一個回應**裡——不要為了拿歸屬關係再打一次。
        """
        return self.c.get("/api/projects")

    def project_create(self, name):
        # studio 那層 strip 之後才判斷空字串，所以我們也要 strip 之後才判斷，
        # 否則 "   " 會在這裡過關、在那裡回 400。
        n = (name or "").strip() if isinstance(name, str) else ""
        if not n:
            raise ValidationError("專案名稱不可以是空的（studio 會 strip 之後才判斷）")
        return self.c.post("/api/projects/create", {"name": n})

    def project_rename(self, project_id, name):
        """改專案名稱（2026-11-15 起 studio 才有 /api/projects/rename）。

        規則照 studio_store.rename_project：strip 後 1–60 字、同一個人底下不分大小寫不能重名
        （重名回 409 duplicate_name）。空字串在這裡先擋，理由同 project_create。
        """
        _check(project_id, PROJECT_ID_RE, "project id", "^[0-9a-fA-F-]{36}$")
        n = (name or "").strip() if isinstance(name, str) else ""
        if not n:
            raise ValidationError("專案名稱不可以是空的（studio 會 strip 之後才判斷）")
        return self.c.post("/api/projects/rename", {"project_id": project_id, "name": n})

    def project_delete(self, project_id):
        """**只刪分組，作品都還在。**"""
        _check(project_id, PROJECT_ID_RE, "project id", "^[0-9a-fA-F-]{36}$")
        return self.c.post("/api/projects/delete", {"project_id": project_id})

    def project_items(self, project_id, item_id, action="add"):
        """把一件作品加入或移出分組。

        ⚠ `action` **只收 add／remove**，其餘一律 400。studio 的原始碼在這裡
        留了一段給我們的話：它原本寫成「== remove 就移除、否則加入」，於是
        任何拼錯的值都靜默變成**加入**，而且回 200 ok:true。那個 bug 已經修好
        （現在回 400），但 CLI 這一側仍然自己擋一次——理由是錯誤訊息：
        在這裡擋，說得出「你送的是 detach」；讓它飛到 studio，agent 只會拿到
        一句沒有上下文的 400。
        """
        _check(project_id, PROJECT_ID_RE, "project id", "^[0-9a-fA-F-]{36}$")
        _check(item_id, JOB_ID_RE, "item id", "^[A-Za-z0-9_-]{1,64}$")
        if action not in PROJECT_ACTIONS:
            raise ValidationError(
                "action 只收 %s，拿到 %r。"
                "（console 那側的方法名叫 detach，很容易混——但這裡不收。）"
                % ("／".join(PROJECT_ACTIONS), action))
        return self.c.post("/api/projects/items", {
            "project_id": project_id, "item_id": item_id, "action": action})

    def ffmpeg(self):
        return self.c.get("/api/ffmpeg")

    def job_status(self, job_id, retry=True):
        """retry=False 給輪詢用——它自己就是重試迴圈，429 要讓它看得到。"""
        _check(job_id, JOB_ID_RE, "job id", "^[A-Za-z0-9_-]{1,64}$")
        return self.c.get("/api/status", params={"id": job_id}, retry=retry)

    def charges(self, job_ids):
        """這幾件各扣了多少點（studio_admin.py 的 /api/charges，2026-11-03）。
        回 {"items": {job_id: {points, status, payer, upstream_cost, reserved, hold_status, charged, refunded}}}；
        不是自己的 id 不會出現。後四欄是對帳用（2026-11-05 dudu-nini d3）：預扣／實扣／退點的點數，
        0 是 "0.00"、沒有那一筆（own_key 不預扣）是 null。
        ids 逗號分隔、每個照 JOB_ID_RE、最多 100 個（照 studio 的檢查量）。"""
        ids = list(job_ids or [])
        if not ids or len(ids) > 100:
            raise ValidationError("job_ids 要 1～100 個")
        for j in ids:
            _check(j, JOB_ID_RE, "job id", "^[A-Za-z0-9_-]{1,64}$")
        return self.c.get("/api/charges", params={"ids": ",".join(ids)})

    # ── 自動驗片與評分回傳（studio_admin.py 的 /api/qc*，2026-11-05 dudu-nini d4）──
    # 規則照 qc.py：用哪把金鑰由伺服器照那一件鎖定的付款方決定，這裡不帶 payer。
    def qc(self, job_id, frames, expect=None, allow_cuts=False, count=None):
        """驗片：frames 是 1–4 個 data:image/... 的畫面（本機用 ffmpeg 取），expect＝[{name, desc}]。
        只開給自帶金鑰的件（本站點數的件回 409）；扣的是創作者自己的 AppleToken 額度。"""
        _check(job_id, JOB_ID_RE, "job id", "^[A-Za-z0-9_-]{1,64}$")
        body = {"job": job_id, "expect": list(expect or [])}
        if frames is not None:                       # 不帶＝請伺服器取格（桌面本機 M2；網頁版回「frames 要 1～4 格」）
            fr = list(frames)
            if not 1 <= len(fr) <= 4 or not all(isinstance(f, str) and f.startswith("data:image/") for f in fr):
                raise ValidationError("frames 要 1～4 個 data:image/… 畫面")
            body["frames"] = fr
        if allow_cuts is True:                       # 允許切鏡頭的作品才帶（沒帶＝品管說明跟以前一樣）
            body["allow_cuts"] = True
        if count:                                    # 數動物（M3）：{"dog": 1, "cat": 1}；沒帶＝跟以前一樣
            body["count"] = dict(count)
        return self.c.post("/api/qc", body)

    # ── AI 產生分鏡（studio_admin.py 的 /api/storyboard*，2026-11-14 體檢 t23 M2）──
    # 規則照 storyboard.check_quote：story ≤3000 字、shots 1–12、style ≤80 字；不收其他欄位（多帶回 400）。
    # 報價（quote）不花錢但會鎖付款方；確認（confirm=True）才扣點。
    def storyboard_ai_quote(self, story, shots=6, style=None, video_model=None, project_id=None,
                            payer=None, dry_run=False, director=False, script=False):
        if not isinstance(story, str) or not story.strip() or len(story.strip()) > 3000:
            raise ValidationError("story 要 1～3000 字")
        if isinstance(shots, bool) or not isinstance(shots, int) or not 1 <= shots <= 12:
            raise ValidationError("shots 要是 1～12 的整數")
        body = {"story": story.strip(), "shots": shots}
        if style:
            if len(style) > 80:
                raise ValidationError("style 最多 80 字")
            body["style"] = style
        if video_model:
            body["video_model"] = video_model
        if project_id:
            _check(project_id, PROJECT_ID_RE, "project id", "^[0-9a-fA-F-]{36}$")
            body["project_id"] = project_id
        if payer:
            body["payer"] = payer
        if dry_run:
            body["dry_run"] = True
        if director:                                 # M2 期 2b：每鏡多給導演控制七欄（cast／style／lens／color／light／location／sound）
            body["director"] = True
        if script:                                   # LibTV P9：先寫成劇本、不拆鏡（伺服器 STUDIO_SCRIPT_FIRST=on 才收）
            body["script"] = True
        return self.c.post("/api/storyboard/quote", body)

    def storyboard_ai_confirm(self, quote_id, confirm=True):
        _check(quote_id, SB_QUOTE_RE, "quote id", "^sb_[0-9a-f]{24}$")
        return self.c.post("/api/storyboard", {"quote_id": quote_id, "confirm": bool(confirm)})

    # ── 打字就生道具（studio_admin.py 的 /api/text-prop*；STUDIO_TEXT_PROP_AI＋STUDIO_TEXT_PROPS 都開才有，關著 404）──
    # 規則照 text_prop.check_quote：text 1–60 字；只收 text、payer。只給人：權杖會被 403（agent_tokens.COOKIE_ONLY），
    # 要用登入的 studio_session。報價不花錢但會鎖付款方；確認（confirm=True）才扣點，回 {"prop": {name, parts, size}}。
    def text_prop_quote(self, text, payer=None):
        if not isinstance(text, str) or not text.strip() or len(text.strip()) > TEXT_PROP_MAX:
            raise ValidationError("text 要 1～%d 字" % TEXT_PROP_MAX)
        body = {"text": text.strip()}
        if payer:
            body["payer"] = payer
        return self.c.post("/api/text-prop/quote", body)

    def text_prop_confirm(self, quote_id, confirm=True):
        _check(quote_id, SP_QUOTE_RE, "quote id", "^sp_[0-9a-f]{24}$")
        return self.c.post("/api/text-prop", {"quote_id": quote_id, "confirm": bool(confirm)})

    def qc_rate(self, job_id, score, tags=None, comment=None):
        """評分寫回上游（/v2/ratings；同一件重評會覆蓋）。score 1–5，tags ≤10 個 ^[a-z0-9_-]{1,32}$。"""
        _check(job_id, JOB_ID_RE, "job id", "^[A-Za-z0-9_-]{1,64}$")
        if isinstance(score, bool) or not isinstance(score, int) or not 1 <= score <= 5:
            raise ValidationError("score 要是 1–5 的整數")
        tg = list(tags or [])
        if len(tg) > 10 or not all(isinstance(t, str) and re.match(r"^[a-z0-9_-]{1,32}$", t) for t in tg):
            raise ValidationError("tags 最多 10 個，每個只能是小寫英數、底線、連字號（1–32 字）")
        body = {"job": job_id, "score": score, "tags": tg}
        if comment:
            if len(comment) > 500:
                raise ValidationError("comment 最多 500 字")
            body["comment"] = comment
        return self.c.post("/api/qc/rate", body)

    def qc_rating(self, job_id):
        """讀回上游評分；沒評過 rating 是 null。"""
        _check(job_id, JOB_ID_RE, "job id", "^[A-Za-z0-9_-]{1,64}$")
        return self.c.get("/api/qc/rating", params={"job": job_id})

    def qc_estimate(self, job_id, frames=3):
        """驗片查價（免費、唯讀，不打 chat、不扣）：驗一次的上限 cap_usd（points 件另有 cap_points）。
        出處：studio_admin._qc_estimate／studio_local._qc_estimate_local（GET /api/qc/estimate?job=&frames=，frames 1–4；
        本機不看 job）。查不到單價回 503——那是「不知道多少」，不是「不用錢」"""
        _check(job_id, JOB_ID_RE, "job id", "^[A-Za-z0-9_-]{1,64}$")
        if isinstance(frames, bool) or not isinstance(frames, int) or not 1 <= frames <= 4:
            raise ValidationError("frames 要是 1–4 的整數")
        return self.c.get("/api/qc/estimate", params={"job": job_id, "frames": str(frames)})

    def download(self, job_id):
        """回原始 mp4 位元組。**這裡回的是 bytes，不是 JSON。**"""
        _check(job_id, JOB_ID_RE, "job id", "^[A-Za-z0-9_-]{1,64}$")
        return self.c.get("/api/download", params={"id": job_id}, raw=True)

    def post_process_status(self, pp_id, retry=True):
        """retry=False 給輪詢用。"""
        _check(pp_id, PP_ID_RE, "post-process id", "^pp_[A-Za-z0-9]{1,64}$")
        return self.c.get("/api/post-process-status", params={"id": pp_id},
                          retry=retry)

    def post_process_content(self, pp_id):
        """回原始 mp4 位元組。"""
        _check(pp_id, PP_ID_RE, "post-process id", "^pp_[A-Za-z0-9]{1,64}$")
        return self.c.get("/api/post-process-content", params={"id": pp_id},
                          raw=True)

    # ── KV（preset／分鏡草稿／角色卡）────────────────────────────
    def store_get(self, key):
        _check(key, STORE_KEY_RE, "store key", "^[a-z0-9_-]{1,32}$")
        return self.c.get("/api/store", params={"key": key})

    def store_get_many(self, keys):
        """合併讀取：回 {"values": {key: value|None}}（studio_admin 的 /api/store?keys=）。"""
        keys = list(keys)
        if not 1 <= len(keys) <= STORE_KEYS_MAX:
            raise ValidationError("store keys 要 1–%d 個（現在 %d 個）" % (STORE_KEYS_MAX, len(keys)))
        for k in keys:
            _check(k, STORE_KEY_RE, "store key", "^[a-z0-9_-]{1,32}$")
        return self.c.get("/api/store", params={"keys": ",".join(keys)})

    def store_put(self, key, value):
        _check(key, STORE_KEY_RE, "store key", "^[a-z0-9_-]{1,32}$")
        body = _check_body({"value": value}, BODY_LIMIT_DEFAULT, "/api/store")
        return self.c.post("/api/store", body, params={"key": key})

    def store_delete(self, key):
        _check(key, STORE_KEY_RE, "store key", "^[a-z0-9_-]{1,32}$")
        return self.c.delete("/api/store", params={"key": key})

    # ── studio 本機算的（不花錢、不碰上游）────────────────────────
    def parse_shots(self, text, model=None, story=None):
        """story（M2 腳本積木）：一段故事，伺服器先照句子拆成「鏡頭 N」腳本（ui2 storyToScript 那一套）再切。"""
        body = {"text": text} if text or story is None else {"story": story}
        if model:
            body["model"] = model
        return self.c.post("/api/parse-shots",
                           _check_body(body, BODY_LIMIT_DEFAULT, "/api/parse-shots"))

    def check_refs(self, model, input_references):
        return self.c.post("/api/check-refs", _check_body(
            {"model": model, "input_references": input_references},
            BODY_LIMIT_DEFAULT, "/api/check-refs"))

    def check_asset(self, url, kind=None):
        body = {"url": url}
        if kind:
            body["kind"] = kind
        return self.c.post("/api/check-asset", body)

    def captions(self, cues, fmt="srt"):
        if fmt not in ("srt", "vtt"):
            raise ValidationError("captions 的格式只收 srt 或 vtt，拿到 %r" % fmt)
        return self.c.post("/api/captions", _check_body(
            {"cues": cues, "format": fmt}, BODY_LIMIT_DEFAULT, "/api/captions"))

    # ── 報價（免費，不扣額度不凍結）──────────────────────────────
    def estimate(self, payload):
        return self.c.post("/api/estimate",
                           _check_body(payload, BODY_LIMIT_DEFAULT, "/api/estimate"))

    # ── 素材 ──────────────────────────────────────────────────
    def asset_upload(self, source, name=None, type=None, tags=None):
        body = {"source": source}
        if name:
            body["name"] = name
        if type:
            body["type"] = type
        if tags is not None:
            body["tags"] = list(tags)
        _check_body(body, BODY_LIMIT_ASSETS, "/api/assets")
        return self.c.post("/api/assets", body, timeout=TIMEOUT_GENERATE)

    # ── /v2 才有的素材功能（2026-11-05）：原檔下載、預簽直傳、改名稱標籤 ──
    def asset_content(self, asset_id):
        """回素材原檔的位元組（studio 從上游串流轉送）。**回的是 bytes，不是 JSON。**"""
        _check(asset_id, ASSET_ID_RE, "asset id", "^ast_[0-9a-f]{20}$")
        return self.c.get("/api/assets/content", params={"id": asset_id}, raw=True,
                          timeout=TIMEOUT_GENERATE)

    def asset_update(self, asset_id, name=_UNSET, tags=None):
        """改名稱或標籤（沒給的不動；name=None 是清掉名稱）。規則（數量、長度）由上游驗。"""
        _check(asset_id, ASSET_ID_RE, "asset id", "^ast_[0-9a-f]{20}$")
        body = {"id": asset_id}
        if name is not _UNSET:
            body["name"] = name
        if tags is not None:
            body["tags"] = list(tags)
        if len(body) == 1:
            raise ValidationError("asset_update 要給 name 或 tags")
        return self.c.post("/api/assets/update", body)

    def asset_upload_start(self, mime, name=None, tags=None):
        """預簽直傳第一步：回 {id: upl_…, upload_url, fields, max_bytes, expires_at}。不建素材。"""
        body = {"mime": mime}
        if name:
            body["name"] = name
        if tags is not None:
            body["tags"] = list(tags)
        return self.c.post("/api/assets/uploads", body)

    def asset_upload_complete(self, upload_id):
        """預簽直傳第二步：上游驗檔並建成素材。還沒傳上去回 400，可以傳完再呼叫（重複呼叫回同一個素材）。"""
        _check(upload_id, UPLOAD_ID_RE, "upload id", "^upl_[0-9a-f]{32}$")
        return self.c.post("/api/assets/uploads/complete", {"id": upload_id}, timeout=TIMEOUT_GENERATE)

    def asset_upload_direct(self, blob, mime, name=None, tags=None, post=None):
        """三步一次做完：簽名 → 檔案直接 POST 到上游的儲存（**不經過 studio**）→ complete。

        檔案不轉 base64、不受 24 MB 的 JSON body 上限；大小上限是簽名裡的 max_bytes。
        post：測試用，換掉真正送表單的那一步。"""
        up = self.asset_upload_start(mime, name=name, tags=tags)
        if len(blob) > int(up.get("max_bytes") or len(blob)):
            raise ValidationError("檔案 %d bytes 超過直傳上限 %s bytes" % (len(blob), up.get("max_bytes")))
        (post or post_form)(up["upload_url"], up.get("fields") or {}, blob, mime, name or "file")
        return self.asset_upload_complete(up["id"])

    def asset_mirror(self, to, items, from_=None):
        """把素材複製到另一個付款方的帳戶（studio_admin._assets_mirror，2026-11-03 n8 ①）。

        items：[{"id": "ast_…", "source"?: data URI, "name"?, "type"?}]。沒帶 source 的
        只問狀態（same／mapped／need_source），帶了才上傳。每份原檔受 /api/assets 同一個上限。
        """
        if to not in ("own_key", "points"):
            raise ValueError("to 要是 own_key 或 points")
        body = {"to": to, "items": list(items)}
        if from_:
            body["from"] = from_
        _check_body(body, BODY_LIMIT_ASSETS, "/api/assets/mirror")
        return self.c.post("/api/assets/mirror", body, timeout=TIMEOUT_GENERATE)

    def asset_delete(self, asset_id):
        _check(asset_id, ASSET_ID_RE, "asset id", "^ast_[0-9a-f]{20}$")
        return self.c.post("/api/assets/delete", {"id": asset_id})

    # ── 送件：兩階段 ─────────────────────────────────────────────
    def request_confirmation(self, payload):
        """第一趟：要一張確認單。**這一趟不建工作、不扣款。**

        但要注意「不是確認單」的那條分支：帳戶沒開確認模式時，
        studio 會直接把工作建起來——錢在這一趟就花了。
        呼叫端一定要用 is_confirmation() 檢查回應，不能假設拿到的是單子。
        因此這一趟仍然標記為 spending：它有可能真的花錢。
        """
        body = dict(payload)
        body["require_confirmation"] = True
        _check_body(body, BODY_LIMIT_DEFAULT, "/api/generate")
        return self.c.post("/api/generate", body, spending=True,
                           timeout=TIMEOUT_GENERATE)

    def confirm(self, quote_id):
        """第二趟：只送 quote_id 與 confirm。**這一趟一定花錢。**

        body 只有兩個鍵——不重送原始參數。這跟工作台前端一致：
        原參數已經在確認單的 payload_digest 裡定死了，重送只會製造不一致的可能。
        """
        return self.c.post("/api/generate", {"quote_id": quote_id, "confirm": True},
                           spending=True, timeout=TIMEOUT_GENERATE)

    # ── 改片（plan manus-12-02_da9c23；studio_admin／studio_local 的 _video_edit，開關 STUDIO_VIDEO_EDIT_WEB／
    #    STUDIO_VIDEO_EDIT 預設關＝404）。錢只靠硬上限：伺服器報價超過上限就不送出 ──
    def video_edit_plan(self, text):
        return self.c.post("/api/video-edit/plan", {"text": text})

    def video_edit(self, payload):
        """一段改片。payload 帶 quote_only=True 只報價（不花錢）；其餘報價後當場送出（**花錢**，上限內）。"""
        body = dict(payload)
        _check_body(body, BODY_LIMIT_DEFAULT, "/api/video-edit")
        return self.c.post("/api/video-edit", body, spending=not body.get("quote_only"),
                           timeout=TIMEOUT_GENERATE)

    # ── 導演控制與 3D 機位（dirctl-mcp；桌面本機才有，studio_local 的 /api/dir-controls*、/api/previs-rig、
    #    /api/works/shot-dirctl）。只有 Registry(local=True) 的工具會叫到這幾支 ──
    def dir_controls_get(self, full=False):
        return self.c.get("/api/dir-controls", params={"full": "1"} if full else None)

    def dir_controls_preview(self, desc):
        return self.c.post("/api/dir-controls/preview", desc)

    def previs_rig(self, scene, spec):
        return self.c.post("/api/previs-rig", {"scene": scene, "spec": spec})

    def post_fx_suggest(self, shots):
        """LibTV P7：相鄰兩鏡接得太跳時建議插的空鏡頭（純規則、不花錢）。shots＝分鏡清單（每鏡的 prompt 文字或 {prompt}）。
        開關 STUDIO_POST_FX 沒開時伺服器回 404。"""
        return self.c.post("/api/post_fx/suggest", {"shots": shots})

    def web_agent_settings(self):
        # studio_admin._web_agent_settings：STUDIO_WEB_CONCAT 開著才有（關著回 404）
        return self.c.get("/api/agent/settings")

    # 網頁版的導演控制與場面調度（studio_admin._web_dirctl；STUDIO_WEB_DIRCTL_MCP 預設關，關著回 404）
    def web_dirctl_catalog(self):
        return self.c.get("/api/agent/dirctl/catalog")

    def web_dirctl_post(self, what, body):
        path = {"preview": "/api/agent/dirctl/preview", "rig": "/api/agent/dirctl/rig",
                "shot": "/api/agent/dirctl/shot", "blocking": "/api/agent/dirctl/blocking"}[what]
        return self.c.post(path, body)

    def work_shot_dirctl(self, body):
        return self.c.post("/api/works/shot-dirctl", body)

    def work_shot_blocking(self, body):
        # local/studio_local.py _shot_blocking：只在桌面本機、開關 STUDIO_LOCAL_BLOCKING_SYNC（預設關）
        return self.c.post("/api/works/shot-blocking", body)

    # ── 核准卡（P1）：報價建卡 → 人核准 → submit_approved ─────────────
    # 端點：studio_admin.py／local/studio_local.py 的 /api/approvals*、/api/works/create（2026-11-19）

    def work_get(self, project_id):
        """讀回一部作品（M2，使用回饋 #1-5）：名字、分鏡；範本作品再帶 template 與 fields。免費。"""
        _check(project_id, PROJECT_ID_RE, "project id", "^[0-9a-fA-F-]{36}$")
        return self.c.get("/api/works/get", params={"project_id": project_id})

    # ── 每鏡候選與定稿、長片接力（M3，plan_ea79c4；036）：都不花錢、不送件 ──
    def takes_list(self, project_id=None, shot_key=None, take_id=None):
        """一鏡（或整個專案）的候選；best＝品管最好的那支。take_id＝只讀一支。"""
        params = {k: v for k, v in (("project_id", project_id), ("shot_key", shot_key), ("id", take_id)) if v}
        return self.c.get("/api/takes", params=params)

    # ── Filming Agent 主迴圈（桌面本機才有：/api/local/agent/*；docs/agent-executor.md 第 3 節）──
    def agent_plan(self, body):
        return self.c.post("/api/local/agent/plan", body)

    def agent_start(self, body):
        return self.c.post("/api/local/agent/start", body)

    def agent_step(self, body):
        return self.c.post("/api/local/agent/step", body)

    def agent_get(self, run):
        return self.c.get("/api/local/agent/get", params={"run": run})

    def agent_runs(self):
        """最近改過的 run（新的在前、最多 20 筆）：{items:[{run, request, phase, pause_reason, updated}]}。"""
        return self.c.get("/api/local/agent/runs")

    def work_run(self, body):
        """一條龍（主迴圈的便利入口）：{project_id, model?} 開拍，或 {run, event?／decision?} 續跑 → {run, phase, reason, next, …}。"""
        return self.c.post("/api/local/work/run", body)

    def agent_film(self, run):
        """交片預覽：{shots:[{key, picked, picked_by, versions:[…]}], film:{path, src}|None, missing:[鏡號]}（本機 ffmpeg 接，不花錢）。"""
        return self.c.get("/api/local/agent/film", params={"run": run})

    # ── Filming Agent 主迴圈（網頁版：/api/agent/run/*，studio_admin 的 STUDIO_WEB_AGENT_LOOP；plan agent_b38981 ④A）──
    def web_agent_plan(self, body):
        return self.c.post("/api/agent/run/plan", body)

    def web_agent_start(self, body):
        return self.c.post("/api/agent/run/start", body, spending=True, timeout=TIMEOUT_GENERATE)

    def web_agent_step(self, body):
        return self.c.post("/api/agent/run/step", body, spending=True, timeout=TIMEOUT_GENERATE)

    def web_agent_work(self, body):
        return self.c.post("/api/agent/run/work", body, spending=True, timeout=TIMEOUT_GENERATE)

    def web_agent_get(self, run):
        return self.c.get("/api/agent/run/get", params={"run": run})

    def web_agent_runs(self):
        return self.c.get("/api/agent/run/runs")

    def web_agent_film(self, run):
        return self.c.get("/api/agent/run/film", params={"run": run})

    # ── 介面描述檔（桌面本機才有：/api/local/ui-desc；filming-agent m2-adaptive-ui）──
    def ui_desc_get(self, name=None, questions=False, catalog=False, onboarding=False):
        flag = "questions" if questions else "catalog" if catalog else "onboarding" if onboarding else None
        params = {"name": name} if name else ({flag: "1"} if flag else None)
        return self.c.get("/api/local/ui-desc", params=params)

    def ui_desc_post(self, body):
        return self.c.post("/api/local/ui-desc", body)

    # 網頁版的介面描述檔（studio_admin._web_ui_desc；STUDIO_WEB_UI_MCP 預設關，關著回 404）：參數與回應跟本機那支同一份（filming.ui_profiles）
    def web_ui_desc_get(self, name=None, questions=False, catalog=False, onboarding=False):
        flag = "questions" if questions else "catalog" if catalog else "onboarding" if onboarding else None
        params = {"name": name} if name else ({flag: "1"} if flag else None)
        return self.c.get("/api/agent/ui-desc", params=params)

    def web_ui_desc_post(self, body):
        return self.c.post("/api/agent/ui-desc", body)

    # 網頁版的對話即介面（studio_admin._web_chat；STUDIO_WEB_CHAT 預設關，關著回 404）：參數與回應跟本機那支同一個形狀
    def web_chat_get(self, after=0, author=None, limit=None):
        params = {"after": str(int(after or 0))}
        if author:
            params["author"] = author
        if limit:
            params["limit"] = str(int(limit))
        return self.c.get("/api/agent/chat", params=params)

    def web_chat_post(self, body):
        return self.c.post("/api/agent/chat", body)

    # ── 對話即介面（桌面本機才有：/api/local/chat；STUDIO_UI_V2_CHAT 預設關，關著回 404）──
    def chat_get(self, after=0, author=None, limit=None):
        params = {"after": str(int(after or 0))}
        if author:
            params["author"] = author
        if limit:
            params["limit"] = str(int(limit))
        return self.c.get("/api/local/chat", params=params)

    def chat_post(self, body):
        return self.c.post("/api/local/chat", body)

    # ── 用對話建立供應商模組（桌面本機才有：/api/local/providers；STUDIO_PROVIDER_MODULES 預設關，關著回 404）──
    def providers_post(self, body):
        return self.c.post("/api/local/providers", body)

    def take_add(self, shot_key, project_id=None, job_id=None, parent_take=None, reason=None, approval_id=None,
                 status="queued"):
        """記一支候選（重抽的要帶 parent_take＋reason）。同一個 job_id 只會有一支。"""
        body = {"shot_key": shot_key, "status": status}
        for k, v in (("project_id", project_id), ("job_id", job_id), ("parent_take", parent_take), ("reason", reason),
                     ("approval_id", approval_id)):
            if v:
                body[k] = v
        return self.c.post("/api/takes", body)

    def take_update(self, take_id, status, error=None, job_id=None):
        """候選的狀態往前走：queued → generating → ready／failed → refunded。"""
        body = {"id": take_id, "status": status}
        if error:
            body["error"] = error
        if job_id:
            body["job_id"] = job_id
        return self.c.post("/api/takes/move", body)

    def take_qc(self, take_id, reports):
        """存品管報告（qc_report 的形狀：ok、score、defects、redo…），qc_ok＝全部過才 true。"""
        return self.c.post("/api/takes/qc", {"id": take_id, "reports": reports})

    def take_pick(self, take_id):
        """定稿（同一鏡最多一支）。用權杖呼叫會記成 picked_by=agent。"""
        return self.c.post("/api/takes/pick", {"id": take_id})

    def take_retake_plan(self, shot_key, reason="manual", project_id=None, max_retakes=1, failed_take=None,
                         charge_status=None):
        """該不該重抽、第幾次、接在哪一支後面。failed_take＝生成失敗的那支（錢退了才准重送）。不花錢。"""
        body = {"shot_key": shot_key, "reason": reason, "max_retakes": max_retakes}
        for k, v in (("project_id", project_id), ("failed_take", failed_take), ("charge_status", charge_status)):
            if v:
                body[k] = v
        return self.c.post("/api/takes/retake-plan", body)

    def chain_create(self, segments, project_id=None, max_retakes=1):
        """開一次長片接力：segments＝[{prompt, seconds, model?, shot_key?}]（1–12 段）。"""
        body = {"segments": segments, "max_retakes": max_retakes}
        if project_id:
            body["project_id"] = project_id
        return self.c.post("/api/chains", body)

    def chain_next(self, chain_id):
        """接力的下一步：generate（附 first_frame_from）／wait／pick／retake／stop／export。"""
        return self.c.post("/api/chains/next", {"id": chain_id})

    def chain_update(self, chain_id, status, stop_reason=None, export_id=None):
        """接力的狀態：running／done／failed／stopped（stopped 要帶 stop_reason）。"""
        body = {"id": chain_id, "status": status}
        if stop_reason:
            body["stop_reason"] = stop_reason
        if export_id:
            body["export_id"] = export_id
        return self.c.post("/api/chains/move", body)

    def work_clone(self, project_id, name=None, fields=None, shots=None):
        """複製一部作品（M2）：範本作品給 fields 只改那幾欄（值 None＝拿掉），伺服器重新組；一般作品可以換 shots。免費。"""
        _check(project_id, PROJECT_ID_RE, "project id", "^[0-9a-fA-F-]{36}$")
        body = {"project_id": project_id}
        if name:
            body["name"] = name
        if fields is not None:
            body["fields"] = fields
        if shots is not None:
            body["shots"] = shots
        _check_body(body, BODY_LIMIT_DEFAULT, "/api/works/clone")
        return self.c.post("/api/works/clone", body)

    def shot_edit(self, project_id, shot, expect, prompt=None, seconds=None, set_seconds=False):
        """精準改一鏡（studio_admin 的 /api/works/shot-edit）：expect＝你讀到的這一鏡 prompt，被別人改過回 409（附 current）。
        shot＝1 起算的第幾鏡或 sid。seconds 要清掉（null）時 set_seconds=True、seconds=None。"""
        _check(project_id, PROJECT_ID_RE, "project id", "^[0-9a-fA-F-]{36}$")
        body = {"project_id": project_id, "shot": shot, "expect": expect}
        if prompt is not None:
            body["prompt"] = prompt
        if seconds is not None or set_seconds:
            body["seconds"] = seconds
        _check_body(body, BODY_LIMIT_DEFAULT, "/api/works/shot-edit")
        return self.c.post("/api/works/shot-edit", body)

    def agent_tx(self, body):
        """Agent 交易式還原（/api/agent-tx，STUDIO_AGENT_TX 開著才有）：op＝checkpoint／rollback／undo／list。"""
        if not isinstance(body, dict) or body.get("op") not in ("checkpoint", "rollback", "undo", "list"):
            raise ValidationError("op 只能是 checkpoint／rollback／undo／list")
        _check_body(body, BODY_LIMIT_DEFAULT, "/api/agent-tx")
        return self.c.post("/api/agent-tx", body)

    def scene_spec(self, topic=None, check=None):
        """預演場景的規格自述（/api/scene-spec，STUDIO_SCENE_SPEC 開著才有）：topic 拿那一段規格；check＝描述檔就先驗。"""
        body = {"check": check} if check is not None else {"topic": topic or "index"}
        _check_body(body, BODY_LIMIT_DEFAULT, "/api/scene-spec")
        return self.c.post("/api/scene-spec", body)

    def previs_build(self, desc, save=None, since=None, views=None):
        """建預演場景（/api/scene-spec 的 build，STUDIO_PREVIS_BUILD 開著才有）：驗、排攝影機、查碰撞與出畫；save＝previs 鍵就存進那一鏡。
        since＝上一次回的 rev（STUDIO_PREVIS_DELTA 開著時）：scene 換成只列差異的 delta（scene_spec.apply_delta 還原）。
        views＝要附的圖（STUDIO_PREVIS_LEAN 開著時才看）：["floor_plan", "elevation"]，多鏡頭另有 "board"（分鏡板，STUDIO_PREVIS_BOARD 開著才收）；沒點名就不附。"""
        if not isinstance(desc, dict):
            raise ValidationError("desc 要是場景描述檔（物件）")
        if save is not None and not (isinstance(save, str) and re.match(r"^previs(-[0-9a-z]{1,8}|-none)?-[0-9a-z]{4,}$", save) and len(save) <= 32):
            raise ValidationError("save 要是這一鏡的預演鍵（previs-<專案>-<鏡頭 id>）")
        if since is not None and not (isinstance(since, str) and re.match(r"^[0-9a-f]{16}$", since)):    # ＝scene_spec.REV_RE
            raise ValidationError("since 要是上一次 build 回的 rev")
        if views is not None and not (isinstance(views, list) and all(v in ("floor_plan", "elevation", "board") for v in views)):    # ＝scene_spec.VIEW_NAMES＋board（E4，伺服器沒開會回 400）
            raise ValidationError("views 只能列 floor_plan、elevation、board")
        body = {"build": desc, **({"save": save} if save is not None else {}), **({"since": since} if since is not None else {}),
                **({"views": views} if views is not None else {})}
        _check_body(body, BODY_LIMIT_DEFAULT, "/api/scene-spec")
        return self.c.post("/api/scene-spec", body)

    def shot_move(self, project_id, shot, to, expect_order):
        """把一鏡搬到第 to 鏡（/api/works/shot-move）：expect_order＝你讀到的整份 sid 順序，變過回 409（附 current.order）。"""
        _check(project_id, PROJECT_ID_RE, "project id", "^[0-9a-fA-F-]{36}$")
        body = {"project_id": project_id, "shot": shot, "to": to, "expect_order": list(expect_order or [])}
        _check_body(body, BODY_LIMIT_DEFAULT, "/api/works/shot-move")
        return self.c.post("/api/works/shot-move", body)

    def work_create(self, name, shots=None, script=None, model=None, template=None, fields=None, dry_run=False,
                    story=None):
        """建一部作品（新專案＋它自己的分鏡）。免費。shots 是 [{prompt, seconds?}]，或給 script 讓伺服器拆鏡；
        或給 template（例如 'meme'）＋fields，由伺服器照範本組那一鏡與後製計畫（P2）。"""
        body = {"name": name}
        if template:
            body["template"] = template
            body["fields"] = fields or {}
        if shots is not None:
            body["shots"] = shots
        if script is not None:
            body["script"] = script
        if story is not None:                        # M2 腳本積木：伺服器照句子拆
            body["story"] = story
        if model:
            body["model"] = model
        if dry_run:                                  # M2：只驗欄位、回組好的那一鏡，不建作品（studio_store 不寫）
            body["dry_run"] = True
        _check_body(body, BODY_LIMIT_DEFAULT, "/api/works/create")
        return self.c.post("/api/works/create", body)

    def approval_quote(self, payload):
        """報價（不扣款、不建工作）＋建一張核准卡。回確認單，approval 欄是卡片（id、approve_url、付款方、金額）。"""
        body = dict(payload)
        body["require_confirmation"] = True
        body["approval_card"] = True
        _check_body(body, BODY_LIMIT_DEFAULT, "/api/generate")
        return self.c.post("/api/generate", body, timeout=TIMEOUT_GENERATE)

    def approval_get(self, approval_id=None, quote_id=None, batch_id=None):
        if batch_id:
            return self.c.get("/api/approvals", params={"batch_id": batch_id})
        params = {"id": approval_id} if approval_id else {"quote_id": quote_id}
        return self.c.get("/api/approvals", params=params)

    def approval_list(self, status=None):
        """核准卡清單（GET /api/approvals，不帶 id）。status：pending／approved／rejected／expired／submitted／failed。"""
        return self.c.get("/api/approvals", params={"status": status} if status else None)

    def approval_batch(self, quote_ids):
        """把幾張報價的核准卡合成一批（一張卡、顯示每一件與總額、人一次核准全部）。不花錢、不核准。
        送出還是逐件 submit_approved。端點：POST /api/approvals（2026-11-19，035）。"""
        ids = [str(q) for q in (quote_ids or [])]
        if not 2 <= len(ids) <= 50:
            raise ValueError("quote_ids 要 2–50 件")
        return self.c.post("/api/approvals", {"quote_ids": ids})

    def approval_submit(self, approval_id, expect_amount=None):
        """送出人已核准的卡。**這一趟一定花錢。** 卡片只能送一次；金額跟卡片對不上就拒絕。"""
        body = {"id": approval_id}
        if expect_amount not in (None, ""):
            body["expect_amount"] = str(expect_amount)
        return self.c.post("/api/approvals/submit", body, spending=True, timeout=TIMEOUT_GENERATE)

    def work_quote(self, project_id):
        """範本作品的報價（P2）：送件的 payload 由伺服器照範本組（negative、固定鏡頭、只用環境音），同時建核准卡。"""
        return self.c.post("/api/works/quote", {"project_id": project_id}, timeout=TIMEOUT_GENERATE)

    def twist(self, job_id):
        """一支成片的反轉點（畫面突然暴走的那一刻）。本機模式才有（網頁版在匯出時自動偵測）。"""
        _check(job_id, JOB_ID_RE, "job id", "^[A-Za-z0-9_-]{1,64}$")
        return self.c.get("/api/twist", params={"job": job_id}, timeout=TIMEOUT_GENERATE)

    def work_export(self, project_id, job_id, overrides=None, pipeline=None, dry_run=False, captions=None):
        """迷因短片一鍵匯出（本機，不花錢）：字卡＋白閃＋對齊反轉點，1080×1920 faststart mp4。回匯出 id。

        pipeline（後製積木 PB2）：積木的開關／順序／簡單參數；dry_run=True＝只預覽（不匯出、不跑 ffmpeg）。
        captions="none"：無字版（不燒字卡，白閃照常）；不帶＝照範本的字卡。"""
        body = {"project_id": project_id, "job_id": job_id}
        if captions is not None:
            body["captions"] = captions
        if overrides:
            body["overrides"] = overrides
        if pipeline is not None:
            body["pipeline"] = pipeline
        if dry_run:
            body["dry_run"] = True
        return self.c.post("/api/works/export", body)

    def blocks(self):
        """後製積木目錄：每一塊的 id、名稱、階段、必要與否、參數表，以及範本的預設組合。唯讀。"""
        return self.c.get("/api/blocks")

    def pipeline_preview(self, snapshot):
        """後製積木的預覽（dry_run）：跟 export_start 同一份請求（可帶 pipeline），只編譯、不跑 ffmpeg、不花錢。"""
        if not isinstance(snapshot, dict):
            raise ValidationError("預覽的內容要是物件（跟匯出同一份請求）")
        return self.c.post("/api/pipeline/preview", snapshot)

    def export_status(self, export_id):
        return self.c.get("/api/export/status", params={"id": export_id})

    # 本機才有的開關（GET 讀狀態；切換只有人本人在 App 裡）
    LOCAL_SWITCHES = {"agent-loop": "/api/local/agent-loop", "mcp-direct": "/api/local/mcp-direct",
                      "agent-qc": "/api/local/agent-qc", "frame-relay": "/api/local/frame-relay",
                      "agent-scope": "/api/local/agent-scope", "engine": "/api/local/engine",
                      "concat-engine": "/api/local/concat-engine", "ui-profiles": "/api/local/ui-profiles"}

    def local_switch(self, name):
        if name not in self.LOCAL_SWITCHES:
            raise ValueError("沒有這個開關：%s" % name)
        return self.c.get(self.LOCAL_SWITCHES[name])

    def concat(self, job_ids, name=None, mute_model_audio=None):
        """本機模式：幾支片（job id，照順序）接成一支，本機 ffmpeg、不花錢 → {src, file, lossless, path}。
        mute_model_audio：None＝不送（交給本機的 STUDIO_MUTE_MODEL_AUDIO 決定）；True／False 原樣送。"""
        for j in job_ids:
            _check(j, JOB_ID_RE, "job id", "^[A-Za-z0-9_-]{1,64}$")
        body = {"files": ["/api/download?id=%s" % j for j in job_ids]}
        if name:
            body["name"] = name
        if mute_model_audio is not None:
            body["mute_model_audio"] = bool(mute_model_audio)
        return self.c.post("/api/concat", body)

    def frame_relay(self, job_id):
        """網頁版（STUDIO_WEB_LONG_FILM）：上一鏡成片的最後一格變成素材 → {ref: "asset://ast_…", id, from_job}，
        下一鏡送件時當首幀。不花錢（只上傳素材）；用它送件時照舊報價、扣點、硬上限。"""
        _check(job_id, JOB_ID_RE, "job id", "^[A-Za-z0-9_-]{1,64}$")
        return self.c.post("/api/frame-relay", {"job": job_id})

    def film_settings(self):
        """網頁版（STUDIO_WEB_LONG_FILM）：這個人的接縫設定（合併成一部、匯出時淡接與聲音淡出淡入）。只能讀。"""
        return self.c.get("/api/film-settings")

    def local_result(self, job_id):
        """本機模式：成品落地到這台電腦，回 {path, src}。"""
        _check(job_id, JOB_ID_RE, "job id", "^[A-Za-z0-9_-]{1,64}$")
        return self.c.get("/api/local/result", params={"id": job_id})

    def confirm_status(self, quote_id):
        """confirm 回 202 status=pending_confirm（上游確認逾時、點數已預扣）之後輪詢這裡
        （studio_admin.py 的 /api/confirm-status，2026-11-04）。回 {"state": "pending"}、
        {"state": "submitted", "id": job_id}（接著用 job_status）或 {"state": "released"}（已退點）。
        **不要因為 202 就重送 confirm**——同一張報價第二次確認只會 409。"""
        _check(quote_id, QUOTE_REF_RE, "quote_id", "^[A-Za-z0-9_-]{1,128}$")
        return self.c.get("/api/confirm-status", params={"quote_id": quote_id})

    def archive_status(self, job_id=None, kind="video", url=False):
        """成片存檔（studio_admin.py 的 /api/archive，2026-11-13 t25）：每支生成完成後伺服器在背景
        存進 S3。給 job_id 查一件（{"status": "waiting"|"saving"|"saved"|"failed"|"gave_up"|"gone"|
        "no_output", ...}；url=True 且 saved 時多回預簽網址 url 與 expires_in），不給列出自己最近 50 件
        （{"items": [...]}）。kind 是 "video" 或 "image"。沒有紀錄回 404。"""
        if job_id is None:
            return self.c.get("/api/archive")
        _check(job_id, JOB_ID_RE, "job_id", "^[A-Za-z0-9_-]{1,64}$")
        if kind not in ("video", "image"):
            raise ValueError("kind 只能是 video 或 image")
        params = {"id": job_id, "kind": kind}
        if url:
            params["url"] = "1"
        return self.c.get("/api/archive", params=params)

    def cancel(self, quote_id):
        """放棄一張確認單。best-effort——失敗不影響任何事，因為還沒扣款。"""
        return self.c.post("/api/generate", {"quote_id": quote_id, "confirm": False},
                           spending=True, timeout=TIMEOUT_GENERATE)

    # ── 圖片與後處理 ──────────────────────────────────────────
    def image_generate(self, payload):
        """**同步扣款，沒有兩階段。** 圖片這條路平台沒有確認單機制。"""
        _check_body(payload, BODY_LIMIT_DEFAULT, "/api/image-generate")
        return self.c.post("/api/image-generate", payload, spending=True,
                           timeout=TIMEOUT_GENERATE)

    def image_outpaint(self, payload):
        """改比例只外擴兩邊（studio_admin.py 的 /api/image-outpaint，2026-11-06）。
        payload：source（asset://ast_… 或 PNG／JPEG data URI）、aspect（"9:16"／"16:9"）、可選 prompt。
        帶 quote=True 只算價（不鎖不送）；其餘**同步扣款**，回新素材 reference 與原圖 from。
        body 上限照素材（原圖可以是 data URI）。"""
        _check_body(payload, BODY_LIMIT_ASSETS, "/api/image-outpaint")
        quote = isinstance(payload, dict) and bool(payload.get("quote"))
        return self.c.post("/api/image-outpaint", payload, spending=not quote,
                           timeout=TIMEOUT_GENERATE)

    # ── 配音與配樂（studio_admin.py 的 /api/audio/*，2026-11-03 c7）──────────
    # ⚠ 報價與確認打的是同一支端點：報價的 payload 帶了 quote_id／confirm 就會變成確認，
    #   所以 *_quote 一律拒收那兩個欄位（_no_confirm），確認只走 *_confirm。
    # 兩者都是兩階段：第一次只報價（回 quote_id），帶 quote_id＋confirm 才扣款送件。
    # 配音的報價由 studio 暫存 15 分鐘（AUDIO_QUOTE_TTL），逾時回 409 要重新報價。
    def speech_quote(self, payload):
        _no_confirm(payload)
        _check_body(payload, BODY_LIMIT_DEFAULT, "/api/audio/speech")
        return self.c.post("/api/audio/speech", payload, spending=True, timeout=TIMEOUT_GENERATE)

    def speech_confirm(self, quote_id, confirm=True):
        """confirm=True 才扣款並回音檔（audio.url）；False 放棄這張報價。"""
        return self.c.post("/api/audio/speech", {"quote_id": quote_id, "confirm": bool(confirm)},
                           spending=True, timeout=TIMEOUT_GENERATE)

    def music_quote(self, payload):
        """純配樂的 lyrics 帶 "[Instrumental]"（上游 lyrics 必填）。"""
        _no_confirm(payload)
        _check_body(payload, BODY_LIMIT_DEFAULT, "/api/audio/music")
        return self.c.post("/api/audio/music", payload, spending=True, timeout=TIMEOUT_GENERATE)

    def music_confirm(self, quote_id, confirm=True):
        return self.c.post("/api/audio/music", {"quote_id": quote_id, "confirm": bool(confirm)},
                           spending=True, timeout=TIMEOUT_GENERATE)

    def music_status(self, job_id, retry=True):
        _check(job_id, JOB_ID_RE, "job id", "^[A-Za-z0-9_-]{1,64}$")
        return self.c.get("/api/audio/music-status", params={"id": job_id}, retry=retry)

    def music_content(self, job_id):
        """完成後取檔：studio 存進 S3，回 {"audio": {url, ref, mime, storage}}（不是位元組）。"""
        _check(job_id, JOB_ID_RE, "job id", "^[A-Za-z0-9_-]{1,64}$")
        return self.c.get("/api/audio/music-content", params={"id": job_id})

    def audio_content(self, sha):
        """回音檔位元組（只讀自己的）。"""
        if not re.match(r"^[0-9a-f]{64}$", str(sha or "")):
            raise ValidationError("sha 要是 64 個十六進位字元")
        return self.c.get("/api/audio/content", params={"sha": sha}, raw=True)

    # ── 音效庫與配樂對拍（sfx_library.py，LibTV P5；STUDIO_SFX_LIBRARY 預設關，關著三支都 404）──
    #    不花錢、不打上游。id 規則照 sfx_library.ID；fps 範圍照 FPS_MIN／FPS_MAX。
    SFX_ID_RE = re.compile(r"^[a-z0-9][a-z0-9-]{0,40}$")

    def sfx_file(self, sfx_id):
        """音效庫一支的音檔位元組（試聽用）。"""
        _check(sfx_id, self.SFX_ID_RE, "音效 id", "小寫英數與 -")
        return self.c.get("/api/sfx/file", params={"id": sfx_id}, raw=True)

    def sfx_place(self, sfx_id):
        """把音效庫的一支複製進自己的音檔存放，回 {id, name, seconds, audio: {url, ...}}；url 可以直接放進匯出的音軌。"""
        _check(sfx_id, self.SFX_ID_RE, "音效 id", "小寫英數與 -")
        return self.c.post("/api/sfx/place", {"id": sfx_id})

    def sfx_beats(self, onsets, fps):
        """起音強度曲線（每秒 fps 格，20～200）→ {bpm, beats: [秒…], strong: [每小節第一拍的索引…]}。"""
        return self.c.post("/api/sfx/beats", {"onsets": list(onsets), "fps": fps})

    # ── 匯出 mp4（studio_admin.py 的 /api/export*，2026-11-03 c5）──────────────
    # 拼接在 studio 那邊的 Lambda；studio 沒開通時 export_start 回 503（config 的 reason 說明原因）。
    # 匯出預設不收費（config 的 price_points）；所以 export_start 不標 spending。
    EXPORT_ID_RE = re.compile(r"^exp_[a-z0-9]{8,40}$")

    def export_config(self):
        return self.c.get("/api/export/config")

    def export_start(self, snapshot):
        """snapshot 的形狀見 export_jobs.normalize。回 {id, state}。

        video／audio 每一項用 job（生成的成片，上游 id）或 asset（自己上傳的素材 ast_…）二擇一；
        平台帳戶底下不是你名下的素材，伺服器一律回 404（t22，2026-11-13）。"""
        _check_body(snapshot, BODY_LIMIT_DEFAULT, "/api/export")
        return self.c.post("/api/export", snapshot, timeout=TIMEOUT_GENERATE)

    def export_status(self, export_id, retry=True):
        _check(export_id, self.EXPORT_ID_RE, "export id", "^exp_[a-z0-9]{8,40}$")
        return self.c.get("/api/export/status", params={"id": export_id}, retry=retry)

    def export_download(self, export_id):
        """回 {url, srt_url?, expires_in}：S3 預簽網址，15 分鐘內有效。"""
        _check(export_id, self.EXPORT_ID_RE, "export id", "^exp_[a-z0-9]{8,40}$")
        return self.c.get("/api/export/download", params={"id": export_id})

    # ── YouTube 一鍵上架（studio_admin 的 /api/youtube/*，2026-11-13 計畫 youtube_0f9bd1）──
    # 常數照 youtube_publish.py 量：隱私四種、source.kind 兩種、ref 正則 REF、上傳件 id 是 UUID。
    # 連結（youtube_connect）只收 cookie：回一個網址，**要人用瀏覽器打開**對 Google 按同意；權杖打會 403。
    # 上傳、重試、建播放清單、自動上架設定在 studio 那側對權杖算 spend（對外發布收不回來）。
    YT_PRIVACY = ("private", "unlisted", "public", "scheduled")
    YT_SOURCES = ("video", "export")
    YT_REF_RE = re.compile(r"^[A-Za-z0-9_.:-]{1,128}$")
    YT_ID_RE = re.compile(r"^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$")

    def youtube_status(self):
        return self.c.get("/api/youtube/status")

    def youtube_connect(self, playlists=False):
        """回 {url}：用瀏覽器打開、在 Google 按同意。只收 cookie（權杖 403）。"""
        return self.c.post("/api/youtube/connect", {"playlists": bool(playlists)})

    def youtube_disconnect(self):
        return self.c.post("/api/youtube/disconnect", {})

    def youtube_playlists(self):
        return self.c.get("/api/youtube/playlists")

    def youtube_playlist_create(self, title, privacy="private"):
        if privacy not in ("private", "unlisted", "public"):
            raise ValidationError("播放清單隱私只收 private／unlisted／public")
        return self.c.post("/api/youtube/playlists", {"title": title, "privacy": privacy}, spending=True)

    def youtube_upload(self, kind, ref, title, description="", tags=None, privacy="private",
                       publish_at=None, playlist_id=None, synthetic=True, made_for_kids=False,
                       thumbnail_asset=None):
        """建一件上傳（排進 studio 的 worker）。kind＝video（成片的上游 job id）或 export（exp_…）。"""
        if kind not in self.YT_SOURCES:
            raise ValidationError("kind 只收 video／export")
        _check(ref, self.YT_REF_RE, "ref", "^[A-Za-z0-9_.:-]{1,128}$")
        if privacy not in self.YT_PRIVACY:
            raise ValidationError("privacy 只收 %s" % "／".join(self.YT_PRIVACY))
        if (privacy == "scheduled") != bool(publish_at):
            raise ValidationError("排程（scheduled）一定要給 publish_at，其他隱私不要給")
        body = {"source": {"kind": kind, "ref": ref}, "title": title, "description": description or "",
                "tags": list(tags or []), "privacy": privacy, "synthetic": bool(synthetic),
                "made_for_kids": bool(made_for_kids)}
        for k, v in (("publish_at", publish_at), ("playlist_id", playlist_id), ("thumbnail_asset", thumbnail_asset)):
            if v:
                body[k] = v
        return self.c.post("/api/youtube/uploads", body, spending=True)

    def youtube_uploads(self, upload_id=None, project_id=None):
        """沒給 id 回 {uploads:[…]}（最近 50 件，可用 project_id 篩）；給 id 回那一件。"""
        params = {}
        if upload_id:
            _check(upload_id, self.YT_ID_RE, "upload id", "UUID")
            params["id"] = upload_id
        if project_id:
            _check(project_id, PROJECT_ID_RE, "project id", "^[0-9a-fA-F-]{36}$")
            params["project_id"] = project_id
        return self.c.get("/api/youtube/uploads", params=params or None)

    def youtube_cancel(self, upload_id):
        _check(upload_id, self.YT_ID_RE, "upload id", "UUID")
        return self.c.post("/api/youtube/uploads/cancel", {"id": upload_id})

    def youtube_retry(self, upload_id):
        _check(upload_id, self.YT_ID_RE, "upload id", "UUID")
        return self.c.post("/api/youtube/uploads/retry", {"id": upload_id}, spending=True)

    def youtube_auto(self, project_id):
        _check(project_id, PROJECT_ID_RE, "project id", "^[0-9a-fA-F-]{36}$")
        return self.c.get("/api/youtube/auto", params={"project_id": project_id})

    def youtube_auto_set(self, project_id, enabled, privacy="private", schedule_delay_hours=None,
                         confirm_public=False, playlist_id=None, synthetic=True, made_for_kids=False,
                         title_template=None, description_template=None, tags=None):
        """專案的自動上架：開著時，這個專案的匯出一完成就自動排入上傳（單鏡生成不觸發）。
        公開或排程要 confirm_public=True。"""
        _check(project_id, PROJECT_ID_RE, "project id", "^[0-9a-fA-F-]{36}$")
        if privacy not in self.YT_PRIVACY:
            raise ValidationError("privacy 只收 %s" % "／".join(self.YT_PRIVACY))
        body = {"project_id": project_id, "enabled": bool(enabled), "privacy": privacy,
                "confirm_public": bool(confirm_public), "synthetic": bool(synthetic),
                "made_for_kids": bool(made_for_kids), "tags": list(tags or [])}
        for k, v in (("schedule_delay_hours", schedule_delay_hours), ("playlist_id", playlist_id),
                     ("title_template", title_template), ("description_template", description_template)):
            if v is not None:
                body[k] = v
        return self.c.post("/api/youtube/auto", body, spending=True)

    # ── 投稿包匯出（studio_admin 的 /api/pitch/*，2026-11-14）──
    # 常數照 pitch_package.py 量：episodes[i].kind 兩種、ref 正則 REF、最多 200 集、投稿包 id 是 UUID、
    # 封面 ast_…、語言是語言代碼（zh-Hant、ja、en-US）、聲明的 likeness 兩種。
    # **AI 使用說明不收**：伺服器從 generation_charges 與模型紀錄帶出，帶了會 400。
    # 建立投稿包在 studio 那側對權杖算 spend（裡面是創作者署名的授權聲明，要人看過再核准）。
    PITCH_KINDS = ("export", "video")
    PITCH_REF_RE = re.compile(r"^[A-Za-z0-9_.:-]{1,128}$")
    PITCH_ID_RE = re.compile(r"^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$")
    PITCH_COVER_RE = re.compile(r"^ast_[A-Za-z0-9_-]{1,124}$")
    PITCH_LIKENESS = ("none", "consented")
    PITCH_MAX_EPISODES = 200

    def _pitch_episodes(self, episodes):
        if not isinstance(episodes, (list, tuple)) or not episodes:
            raise ValidationError("至少要有一集（episodes）")
        if len(episodes) > self.PITCH_MAX_EPISODES:
            raise ValidationError("最多 %d 集" % self.PITCH_MAX_EPISODES)
        out = []
        for i, e in enumerate(episodes, 1):
            if isinstance(e, str) and ":" in e:              # CLI 的 "export:exp_…" 寫法
                k, r = e.split(":", 1)
                e = {"kind": k, "ref": r}
            if not isinstance(e, dict) or e.get("kind") not in self.PITCH_KINDS:
                raise ValidationError("第 %d 集：kind 只收 export／video" % i)
            _check(e.get("ref"), self.PITCH_REF_RE, "第 %d 集的 ref" % i, "^[A-Za-z0-9_.:-]{1,128}$")
            out.append({"kind": e["kind"], "ref": e["ref"]})
        return out

    def pitch_platforms(self):
        """各平台投稿規格（出處寫在每一列；查不到的照實標）。"""
        return self.c.get("/api/pitch/platforms")

    def pitch_preview(self, episodes, cover_asset=None):
        """不打包，只回每集事實（長度、寬高、比例、有沒有字幕）、規格檢查表、AI 使用說明。"""
        body = {"episodes": self._pitch_episodes(episodes)}
        if cover_asset:
            _check(cover_asset, self.PITCH_COVER_RE, "cover asset", "^ast_…")
            body["cover_asset"] = cover_asset
        return self.c.post("/api/pitch/preview", body)

    def pitch_create(self, title, episodes, language, likeness, signer, materials_ok, ai_disclosure_ok,
                     synopsis="", genres=None, cover_asset=None, project_id=None, likeness_note="",
                     materials_note=""):
        """建立投稿包（背景打包成 zip）。聲明要創作者本人確認：likeness＝none（沒有可辨識真人肖像）
        或 consented（已取得書面同意，要寫 likeness_note）；materials_ok、ai_disclosure_ok 都要 True。"""
        if likeness not in self.PITCH_LIKENESS:
            raise ValidationError("likeness 只收 none／consented")
        if likeness == "consented" and not likeness_note:
            raise ValidationError("有真人肖像（consented）時要寫 likeness_note：是誰、怎麼取得同意")
        if not (materials_ok and ai_disclosure_ok):
            raise ValidationError("要確認素材授權（materials_ok）與 AI 揭露（ai_disclosure_ok）")
        if not signer:
            raise ValidationError("要有聲明人（signer）")
        body = {"title": title, "synopsis": synopsis or "", "language": language,
                "genres": list(genres or []), "episodes": self._pitch_episodes(episodes),
                "declarations": {"likeness": likeness, "likeness_note": likeness_note or "",
                                 "materials_ok": True, "materials_note": materials_note or "",
                                 "ai_disclosure_ok": True, "signer": signer}}
        if cover_asset:
            _check(cover_asset, self.PITCH_COVER_RE, "cover asset", "^ast_…")
            body["cover_asset"] = cover_asset
        if project_id:
            _check(project_id, PROJECT_ID_RE, "project id", "^[0-9a-fA-F-]{36}$")
            body["project_id"] = project_id
        return self.c.post("/api/pitch/packages", body, spending=True)

    def pitch_packages(self, package_id=None):
        """沒給 id 回 {packages:[…]}（最近 30 件）；給 id 回那一件（state：queued／building／done／failed）。"""
        if package_id:
            _check(package_id, self.PITCH_ID_RE, "package id", "UUID")
            return self.c.get("/api/pitch/packages", params={"id": package_id})
        return self.c.get("/api/pitch/packages")

    def pitch_download(self, package_id):
        """打好的 zip → 15 分鐘的預簽網址（只給本人）。還沒打好 409。"""
        _check(package_id, self.PITCH_ID_RE, "package id", "UUID")
        return self.c.get("/api/pitch/download", params={"id": package_id})

    def post_process(self, job_id, audio_style, intensity=None):
        if audio_style not in AUDIO_STYLES:
            raise ValidationError("audio_style 只收 %s，拿到 %r"
                                  % ("／".join(AUDIO_STYLES), audio_style))
        body = {"job_id": job_id, "audio_style": audio_style}
        if intensity is not None:
            # studio 的訊息明講「只接受 1 到 5 的整數（JSON 數字，不是字串）」。
            if isinstance(intensity, bool) or not isinstance(intensity, int):
                raise ValidationError("intensity 要是 1–5 的整數（JSON 數字不是字串），"
                                      "拿到 %r" % (intensity,))
            if not 1 <= intensity <= 5:
                raise ValidationError("intensity 要在 1–5 之間，拿到 %d" % intensity)
            body["intensity"] = intensity
        return self.c.post("/api/post-process", body, spending=True,
                           timeout=TIMEOUT_GENERATE)

    # ── 本站錢包（**第一層帳，跟 /api/me 不是同一筆錢**）────────────
    #
    # ⚠ 這四支跟 /api/me、/api/usage 是**兩本不同的帳**，而且欄位名一模一樣
    #   （granted／used／reserved／available）——這是這一族最危險的地方。
    #
    #     /api/me           gateway("/me", tid)          AppleToken 租戶餘額，單位是**點**
    #     /api/wallet/*     本站 Postgres account_balances 使用者付給這個站的錢，單位是 **billing.CURRENCY**
    #
    #   ui2.html:5866 那段註解與畫面上第 6006 行的字都寫著「不要合併顯示」。
    #   兩個 88.5 放在一起相減是沒有意義的，所以呼叫端拿到的每一個金額
    #   都要帶著 currency 一起走。
    #
    # ⚠ **金額全部是字串。** wallet_web._money() 是 format(Decimal, "f")，
    #   因為 NUMERIC(18,6) 進 JSON 的 double 會失真——而失真的是錢。
    #   這一層**不轉成 float**：轉了就是把它們刻意避開的那個精度損失做回來。
    #
    # 三種非 200 是**預期會發生**的，不是故障：
    #   503  這個部署沒開儲值（沒有 DB 或沒設 Stripe）
    #   409  這個帳號在本站還沒有身分（SSO 使用者的 JIT 身分沒建起來）
    #   403  帳號被停用，不能儲值

    # ── 付款方（studio_admin.py 的 /api/payer*，2026-11-03）──────────
    # 這一件由誰付：自帶 AppleToken 金鑰（own_key）或本站點數（points）。
    # 付款方在報價那一刻由 studio 鎖定；request_confirmation／image_generate／
    # estimate 的 payload 可以帶 "payer"，confirm 那一趟不必（也不能）改。
    # 金鑰是**按能力**存的（video／image／tts／music／lipsync），每項各選一家供應商；
    # 沒設定的能力一律用本站點數（來源是 AppleToken）。
    def payer_state(self):
        """每項能力能用哪些付款方、自帶金鑰的供應商與末四碼、預設是哪個。**永遠不含明文。**"""
        return self.c.get("/api/payer")

    def payer_key_set(self, key, capability="video", provider="appletoken"):
        """貼上或更換某項能力的自帶金鑰。studio 會先向供應商驗證，失敗就不存（400）。"""
        if not isinstance(key, str) or not key.strip():
            raise ValidationError("金鑰不能是空的")
        return self.c.post("/api/payer/key", {"key": key.strip(), "capability": capability,
                                              "provider": provider})

    def payer_key_delete(self, capability="video"):
        return self.c.post("/api/payer/key/delete", {"capability": capability})

    def payer_choice(self, capability, payer):
        """記住這項能力上次選的付款方（存在伺服器、跨裝置；2026-11-03）。
        只改預設選項，不改任何一件已經報過價的付款方。"""
        if payer not in ("own_key", "points"):
            raise ValidationError("payer 只能是 own_key 或 points")
        return self.c.post("/api/payer/choice", {"capability": capability, "payer": payer})

    # ── Agent 協作（studio_admin.py 的 /api/agent/*，2026-11-03 cli-mcp-agent）──
    # 權杖管理（tokens／revoke／update）與核准（pending/decide）伺服器只收 cookie；
    # 函式庫照樣接著，給還在用 cookie 的人（或測試）用——權杖打它們會拿到 403。
    def agent_tokens(self):
        return self.c.get("/api/agent/tokens")

    def agent_token_create(self, name, scopes=("read",), confirm_spend=True,
                           daily_points_limit=None, expires_days=90):
        return self.c.post("/api/agent/tokens", {
            "name": name, "scopes": list(scopes), "confirm_spend": confirm_spend,
            "daily_points_limit": daily_points_limit, "expires_days": expires_days})

    def agent_token_revoke(self, token_id):
        return self.c.post("/api/agent/tokens/revoke", {"id": token_id})

    def agent_token_update(self, token_id, **fields):
        return self.c.post("/api/agent/tokens/update", dict(fields, id=token_id))

    def agent_activity_list(self, since=None, limit=50):
        return self.c.get("/api/agent/activity", params={"since": since, "limit": limit})

    def agent_activity(self, tool, ok=True, note="", ref=None, action=None, args=None):
        """報一筆動態給工作台（權杖才能用）。action＝place／trim／export 時工作台會照做。"""
        return self.c.post("/api/agent/activity", {"tool": tool, "ok": ok, "note": note,
                                                    "ref": ref, "action": action, "args": args})

    def agent_pending(self, pending_id=None, status="pending"):
        if pending_id:
            return self.c.get("/api/agent/pending", params={"id": pending_id})
        return self.c.get("/api/agent/pending", params={"status": status})

    def agent_pending_decide(self, pending_id, approve):
        return self.c.post("/api/agent/pending/decide", {"id": pending_id, "approve": bool(approve)},
                           spending=bool(approve))

    def wallet_balance(self):
        """本站錢包餘額。回 granted／used／reserved／available／currency，**金額是字串**。"""
        return self.c.get("/api/wallet/balance")

    def wallet_history(self, limit=None):
        """加值與消耗的合併明細（credit_grants UNION usage_ledger），新到舊。

        **它含「花掉的那一側」**，但那是本站帳本，跟 /api/usage（gateway 帳本）
        不是同一份資料，兩者的數字不會相等也不該相減。
        """
        params = {}
        if limit is not None:
            limit = str(limit)
            _check(limit, WALLET_LIMIT_RE, "wallet history 的 limit", "^[0-9]+$")
            params["limit"] = limit
        return self.c.get("/api/wallet/history", params=params or None)

    def wallet_options(self):
        """儲值方案：幣別、快捷金額、上下限。

        **上下限是這個部署的環境變數**（STUDIO_TOPUP_MIN／MAX，預設 10／2000），
        不是固定值——所以 wallet_intent 的金額範圍只能問這一支，不能寫死。
        """
        return self.c.get("/api/wallet/options")

    def wallet_subscription(self):
        """月度訂閱的狀態與方案。唯讀。

        回 configured（這個部署有沒有開訂閱）、points_per_period、plan_name，
        以及 subscription（沒訂過是 None）。

        ⚠ **`active` 是服務端算好的，不要自己比對 status 字串。**
        Stripe 的狀態不只 active／canceled（還有 trialing／past_due／
        incomplete…），兩邊各自判會分岔，而分岔的症狀是「畫面說你在訂閱中、
        CLI 說沒有」。
        """
        return self.c.get("/api/wallet/subscription")

    def wallet_subscribe(self):
        """開一張訂閱的 Stripe Checkout Session，回 checkout_url。

        跟 wallet_intent 同一個性質：**這一趟不會扣任何卡**，它產生的是一個
        待付款網址；但它確實在外部建立了一個真的 Stripe session，所以不是
        唯讀的，MCP 那一層跟 wallet_intent 掛同一道閘。

        差別在於它建立的是**週期性**扣款：付款完成之後每個月會自動扣，
        直到使用者取消。這比一次性儲值的後果重，命令列入口尤其要說清楚。

        已經在訂閱中時服務端回 409（不會建出第二張單）——那是刻意擋在我們
        這側的，Stripe 樂意讓同一個人訂兩份，而那時他每個月被扣兩次錢。
        """
        return self.c.post("/api/wallet/subscribe", {})

    def wallet_intent(self, amount):
        """建立一張 Stripe Checkout Session，回 checkout_url。

        **這一趟不會扣任何卡。** 它產生的是一個待付款網址，卡號不經過這個
        網域（wallet_web.py 的註解與 ui2.html:6025 都寫明了），要有人用瀏覽器
        開那個網址、輸入付款資訊，錢才會動；入帳還要再等 Stripe 的 webhook。

        但它**確實在外部產生了東西**：一個真的 Stripe session 與一列 payments。
        所以它不是唯讀的，MCP 那一層給了它自己的閘。

        金額的範圍在服務端（billing.quote 用 STUDIO_TOPUP_MIN／MAX），
        這裡只擋「根本不是數字」——把範圍抄過來的話，換一個部署就會擋掉
        對方收得下的金額，而症狀是「畫面上按得動、CLI 說金額不合法」。
        """
        if isinstance(amount, bool) or not isinstance(amount, (int, float, str)):
            raise ValidationError(
                "儲值金額要是數字（或數字字串），拿到 %r" % (amount,))
        try:
            n = float(amount)
        except (TypeError, ValueError):
            raise ValidationError("儲值金額不是數字：%r" % (amount,))
        if not n > 0 or n != n or n in (float("inf"), float("-inf")):
            raise ValidationError("儲值金額要大於 0，拿到 %r" % (amount,))
        # 送**原樣**過去，不送 float(n)：wallet_web._num() 刻意走
        # Decimal(str(v)) 保精度，我們先轉成 float 等於把那個保護做掉。
        return self.c.post("/api/wallet/intent", {"amount": amount})

    def logout(self):
        """注意：殺掉的是整個 SSO 共用 session，不只是 studio。"""
        return self.c.post("/api/logout", {})
