"""MCP 工具表與處理函式。

**這一層是純 Python，不 import 任何 MCP SDK**，所以它測得動。
SDK 綁定在 `server.py`，那一層薄到不需要測。

計費安全的三道閘全在這裡（第四道——平台側的限額憑證——在 studio 這條路上
不存在，因為 `/api/*` 不吃金鑰、憑證由 studio 自己挑）：

1. **沒開 --allow-spend 時，會花錢的工具根本不在工具表裡。**
   不是呼叫時回錯誤，是 agent 看不到它們。看不到的東西不會被順手試一下。
2. **影片的花錢路徑一定經過人看得到的地方。**
   `video_quote` 免費，回一張確認單（含金額）；
   `video_confirm` **只收 quote_id**，不收任何生成參數——
   所以 agent 沒辦法一步花錢，價格數字一定先出現在對話紀錄裡。
   圖片與後處理沒有平台層的兩階段，改成**必填 max_points**：
   agent 得自己說出上限，我們拿它跟報價比。
3. **本機支出上限與稽核。** 擋得住失控迴圈，擋不住刻意繞過——
   agent 手上有 shell，可以直接 curl。這一點不能講成安全機制。

還有一條跟計費無關但同樣重要的：
**cookie 永遠不是工具參數。** server 啟動時從 env／檔案讀進記憶體；
工具 schema 出現 session／cookie 欄位就是設計錯誤——
agent 一旦把它當參數傳，明文就進了對話紀錄。
"""

import base64
import hashlib
import math
import mimetypes
import os
import re
from pathlib import Path

from ..core import (STILL_RUNNING_HINT, ApiError, ValidationError, Workbench, is_confirmation,
                    poll_post_process, poll_video)
from .activity import Feed, describe
from . import lean
from ..core.api import AUDIO_STYLES, PP_POLL_MAX_TRIES, PP_POLL_SLOW
from ..core import audio_prompt, motion_templates
from ..core import model_caps
try:
    from ..cli import ledger
except ImportError:            # 桌面版本機只打包 core＋mcp/tools.py（不含 appletoken/cli）；本機走 remote＝_NoLedger
    ledger = None

# MCP 的 tool 不能阻塞十分鐘。這是 video_wait 的硬上限——
# 逾時回 still_processing 而不是丟錯誤：丟錯誤會讓 agent 以為壞了然後重送。
MAX_WAIT_SECONDS = 60

# ── 工作台自己在用的 KV 鍵 ────────────────────────────────
#
# `/api/store` 是一個沒有命名空間的 KV：agent 寫進去的東西跟工作台前端寫的
# 東西**在同一個平面上**，同名就是覆蓋，而覆蓋沒有 undo。這幾個鍵是
# `ui2.html` 自己在讀寫的（storeGet／storeSet 的呼叫點，2026-09-08 量的）：
#
#     presets     ui2.html:2192,2211,2218,2230    使用者存的參數組
#     jobs        ui2.html:2986,8823              作品清單（最近 60 筆）
#     characters  ui2.html:3560,3564              角色卡
#     shots       ui2.html:3824,8826              分鏡草稿
#     canvas      ui2.html:7839,7843,8213         畫布座標＋剪輯軌
#     canvas-hidden ui2.html（HIDDEN／saveHidden）  從畫布移除的節點 id
#
# ⚠ canvas-hidden 是 2026-09-10 加的，**故意不併進 canvas**：那個鍵的守衛
#   （test_只有畫布自己擁有的狀態被寫進儲存）釘住它只能有 pos/clips/ink 三樣，
#   而那個命題很緊，不該為一個檢視偏好放寬。對這裡的意義是「多一個要顧的鍵」，
#   而下面那條守衛就是為了讓「多一個」不會被忘記。
#
# **讀是免費的、寫要閘。** 讀這些鍵對 agent 很有用（看得到人排好的分鏡、
# 已經有哪些作品）；寫進去則會在使用者的畫面上把東西換掉，而他不會收到任何
# 通知——下次重整才發現分鏡變了。所以覆蓋這幾個鍵歸在 --allow-delete 底下：
# 那道閘的語意是「會毀掉既有資料」，覆蓋一個沒有版本的值就是毀掉它。
#
# ⚠ **這份清單是抄下來的，抄下來的東西會漂。** 綁著它的是
#   test_cli_contract.py 的 test_保留鍵清單跟_ui2_實際在用的一致，
#   那一條直接從 ui2.html 解 storeGet／storeSet 的參數來比。
UI_OWNED_STORE_KEYS = ("presets", "jobs", "characters", "shots", "canvas",
                       "canvas-hidden",
                       # 2026-11-03 製作規格層（b7eca9 r2-03／r2-05）：專案固定規則、上傳時量到的參考圖規格
                       "fixed-rules", "asset-meta",
                       # 2026-11-03 送件輔助層（897779 P2／P3，b7eca9 r2-10／r2-13／r2-16）：專案送件守則、素材來源
                       "r3-project", "asset-rights",
                       # 2026-11-03 3D 預演（897779 P5）：每一鏡的場景。'previs' 是 all 那份，
                       # 其他專案是 'previs-none'／'previs-<uuid 前 8 碼>'（同畫布，見下面的前綴）。
                       # 897779 n4 起每一鏡一個鍵 'previs[-<專案>]-<sid>'，也都落在 'previs-' 前綴裡；
                       # 舊的單鍵唯讀相容，所以 'previs' 本身仍要列
                       "previs",
                       # 2026-11-03 多模型試拍（b7eca9 r2-08）：試拍勝出的模型，{專案: {鏡頭目的: {model…}}}
                       "shoot-prefs",
                       # 2026-11-03 素材卡版本鎖定（b7eca9 r2-12）：{專案: {卡片 id: 版本}}
                       "card-locks",
                       # 2026-11-03 配音配樂（b7eca9 c7）：還在生成中的配樂工作（重新整理後接著等）
                       "r6-pending",
                       # 2026-11-05 念法替換表（ai_91630b A）：{專案: [[原文, 念法], …]}，送配音用、字幕不變
                       "tts-say",
                       # 2026-11-03 匯出 mp4（b7eca9 c5）：這台瀏覽器送出過的匯出（id、標題、狀態）
                       "r7-exports",
                       # 2026-11-05 系列管理（dudu-nini d7）：{專案: {節目、季、集、標題、片尾台詞、下集預告、上架說明、標籤、畫面填法、統一配樂}}
                       "series",
                       # 2026-11-13 簡易模式（plan_b13483 第 3／4 階段）：畫面模式偏好、每部作品的簡易進度
                       "ui_mode", "simple_works",
                       # 2026-11-14 進階模式「一次確認全部」開關（使用者「進階合併 上」）
                       "batch-confirm",
                       # 2026-11-03 Agent 協作（cli-mcp-agent a10）：「CDP 能不能替人按確認」。
                       # ⚠ 伺服器端更嚴：權杖不管有沒有 delete 都寫不了它（agent_tokens.TOKEN_NEVER_KEYS）
                       "agent-policy")
# 畫布的存檔**跟著專案走**（2026-09-13）：'canvas' 是 all 那份，其他專案是
# 'canvas-none'／'canvas-<uuid 前 8 碼>'，'canvas-hidden' 同形。鍵名在前端是
# `'canvas' + projSuffix()` 動態拼出來的，上面那份清單只列得出字面的底鍵，
# 所以閘要多認一個前綴。ui2.html 的 projSuffix() 宣告處留了同一句話。
# 2026-11-16 七步主線第 2 階段：主線作品的分鏡各自一格 'sb_<專案 id 去連字號前 29 碼>'
# （ui2.html 的 boardKey()；工作台 saveShots 經 __SHOTS_KEY__ 寫進去），跟 'shots' 同等要閘。
UI_OWNED_STORE_KEY_PREFIXES = ("canvas-", "previs-", "sb_")


def ui_owned_key(key):
    """這個鍵是不是工作台前端自己在用的（字面清單 ∪ 前綴）。"""
    return key in UI_OWNED_STORE_KEYS or key.startswith(UI_OWNED_STORE_KEY_PREFIXES)

# ── agent 自己擁有的鍵 ────────────────────────────────────
#
# **方向跟上面那份剛好相反**：上面是「工作台寫、agent 不准蓋」，
# 這裡是「agent 寫、工作台只讀」。混在一起的話 agent 會被自己的閘擋住，
# 而症狀是「功能沒反應」不是報錯——那種東西查起來特別久。
#
# 這份表存在的第二個理由是**擋住一種靜默的權限擴張**：
# 守衛把「ui2.html 只讀不寫的鍵」跟這份表比對，所以哪天有人在前端加一個
# 只讀的鍵而沒想清楚誰該寫它，測試會紅，而不是預設變成 agent 寫得進去。
AGENT_OWNED_STORE_KEYS = ("agent-activity",)

# 「這一趟要花幾點」查不到時用的哨兵。**不可以用 0 或 None 代替**——
# 原本 `_charge` 寫成 `float(points or 0)`，於是 `_charge(None)` 靜默變成
# 「這趟不用錢」，影片那條路的本機上限**從來沒有生效過**
# （實測：上限 0.01 點、送 5 次、0 次被擋、5 次真的送出 POST /api/generate）。
UNKNOWN_COST = object()

# 禁止出現在任何 tool schema 裡的欄位名。由測試釘住。
FORBIDDEN_PARAMS = ("session", "cookie", "api_key", "apikey", "token",
                    "authorization", "base_url")


class SpendBlocked(Exception):
    """本機支出閘擋下來了。**沒有送出任何請求。**"""


class Tool:
    def __init__(self, name, description, schema, handler, spends=False):
        self.name = name
        self.description = description
        self.schema = schema
        self.handler = handler
        self.spends = spends


def _obj(props, required=()):
    return {"type": "object", "properties": props,
            "required": list(required), "additionalProperties": False}


class Registry:
    """依授權狀態決定「哪些工具存在」。"""

    def __init__(self, session, allow_spend=False, max_spend_points=None,
                 download_dir=".", client=None, allow_delete=False,
                 allow_logout=False, allow_topup=False, activity=False,
                 remote=False, feed=None, local=False):
        from ..core import Client
        self.session = session
        # 遠端模式（2026-11-03，計畫 cli-mcp-agent a2）：這張工具表跑在**伺服器裡**
        # （studio_mcp.py 的 POST /mcp），不是使用者的電腦上。所以：
        #   * 會讀寫「這台機器」檔案的工具全部拿掉——在伺服器上那是伺服器的磁碟。
        #     取片改回下載網址（帶同一把權杖去拿），asset_upload 不收 path。
        #   * 本機 ledger（~/.appletoken/*.jsonl）關掉：伺服器自己有帳本與稽核列。
        #   * 動態由伺服器寫進 agent_activity（feed 由呼叫端給），不寫 /api/store。
        #   * 支出上限由伺服器在鎖報價的交易裡算（權杖的每日上限），這裡不另外算。
        self.remote = remote
        # 本機模式（桌面版的 /mcp，P1）：跑在使用者自己的電腦上、打本機伺服器。成品給本機路徑而不是下載網址。
        self.local = local
        self.ledger = _NoLedger if remote else ledger
        self.wb = Workbench(client or Client(session))
        self.allow_spend = allow_spend
        # 第二道獨立的閘。**刪除不是花錢**，所以不共用 --allow-spend：
        # 共用的話，「我要讓 agent 生影片」就順帶給了它刪東西的權限。
        self.allow_delete = allow_delete
        # 第三、第四道閘。**四道閘不是為了對稱，是因為它們毀掉的東西不同**，
        # 而每一種都有人會想單獨授權：
        #
        #   --allow-spend    花掉已經有的額度（點數變少）
        #   --allow-delete   毀掉既有資料（素材、分組、KV 的值）
        #   --allow-logout   毀掉**這把憑證本身**，而且連人正開著的瀏覽器一起
        #   --allow-topup    在 Stripe 那邊產生一筆待付款（金流方向跟 spend 相反）
        #
        # 合併任何兩道，就是讓「我要它生影片」順帶給出另一件事的權限。
        self.allow_logout = allow_logout
        self.allow_topup = allow_topup
        self.max_spend_points = max_spend_points
        self.spent = 0.0
        # quote_id -> 這張確認單的點數（來自 sheet["estimate"]["points"]，
        # 欄位名跟工作台前端逐字一致：ui2.html 的 `(sheet.estimate || {}).points`）。
        # video_confirm 只收 quote_id，金額只在**出單的那一趟**看得到，
        # 所以要在那時候記下來，否則扣款時沒有數字可以比。
        self._quoted = {}
        # 平台沒回確認單、工作被直接建立時設成 True：那一趟花掉的錢
        # **金額不可知**（平台沒告訴我們；假伺服器的 price_reserved 在
        # ui2.html 與 studio_admin.py 都找不到，是它自己發明的欄位）。
        # 一旦發生，這個 session 就再也保證不了上限，所以之後一律拒絕。
        self._spent_unknown = False
        self.download_dir = Path(download_dir)
        # 使用者看得到的那條動態。**它壞掉不可以讓工具壞掉**——
        # 見 activity.py 的檔頭：這一層是裝飾品，不是帳本。
        #
        # ⚠ **預設關閉**，三個理由，最後一個最重要：
        #   1. 開著會讓每個工具呼叫多一趟 PUT。
        #   2. 它會往使用者的伺服器端 KV 寫東西，那是他的資料。
        #   3. **這個功能本身還沒有使用者裁示過。** 預設開啟等於替他決定了
        #      「agent 的動作要留在伺服器上」這件事。
        #   第 1、2 點是成本，第 3 點是分界。
        #
        # 副作用也是實的：改成預設開啟時，兩條既有測試會紅
        #   （test_擋下來的時候一個位元組都沒有送出去、test_讀不到檔案的時候不送出去）
        #   ——它們斷言的是「這一次呼叫沒有送出任何請求」，而動態列會送。
        #   那兩條紅燈**不是它們過時**，是它們正確地測到了行為改變。
        self.feed = feed or Feed(self.wb, session, enabled=activity)
        self._tools = self._build()
        if remote:
            self._go_remote()

    # ── 支出閘 ────────────────────────────────────────────
    def _charge(self, points, what):
        """在送出之前呼叫。超過上限就丟 SpendBlocked——**不送出**。

        ⚠ `points` 是 `None`／`UNKNOWN_COST` 時**一律拒絕**，不可以當成 0。
        原本寫的是 `float(points or 0)`，而 `_h_confirm` 傳的正是 `None`，
        於是影片那條（最貴的一條，一支 5 秒 0.11～3.00 點）從來沒被擋過，
        `spent` 也永遠停在 0.0。當時的測試走的是圖片那條路，所以一直是綠的。
        """
        if self.max_spend_points is None:
            return
        if self._spent_unknown:
            raise SpendBlocked(
                "這個 session 先前有一趟花了錢但**金額不可知**"
                "（平台沒回確認單、直接把工作建掉了），"
                "上限 %.4f 點已經保證不了。沒有送出任何請求。"
                % self.max_spend_points)
        if points is None or points is UNKNOWN_COST:
            raise SpendBlocked(
                "%s 查不到這一趟要花多少點，而你設了上限 %.4f 點。"
                "看不到金額就不能保證不超過——沒有送出任何請求。"
                "（影片請先用 video_quote 拿確認單，金額在那上面。）"
                % (what, self.max_spend_points))
        p = float(points)
        if self.spent + p > self.max_spend_points:
            raise SpendBlocked(
                "%s 要花 %.4f 點，加上這個 session 已花的 %.4f 點會超過上限 %.4f 點。"
                "沒有送出任何請求。" % (what, p, self.spent, self.max_spend_points))
        self.spent += p

    # ── 工具 ──────────────────────────────────────────────
    def list_tools(self):
        if lean.on():                                   # 精簡模式（F5，STUDIO_MCP_LEAN）：只露幾個入口，底下的表不動
            return lean.entry_tools(self, Tool)
        return list(self._tools.values())

    def all_tools(self):
        """底下完整的工具表（不管精簡模式）：給說明頁與目錄用。"""
        return list(self._tools.values())

    def names(self):
        return sorted(self._tools)

    def call(self, name, arguments=None):
        t = self._tools.get(name)
        if t is None and name in lean.ENTRY and lean.on():
            # 入口只是分派：act／tx 裡面走 self.call，那一層才記動態（這裡再記就重複一筆）
            e = next((x for x in lean.entry_tools(self, Tool) if x.name == name), None)
            if e is not None:
                return e.handler(arguments or {})
        if t is None:
            # ⚠ **早退的這幾條也要記進動態列。** 第一版漏了，而漏掉的正好是
            #   旁邊的人最需要看到的一種訊號：「它剛才想刪東西／想花錢，
            #   被閘擋下來了」。那比成功的呼叫更值得出現在畫面上。
            #   （抓到這件事的是 test_被閘擋下的呼叫也看得到。）
            out = self._refuse(name)
            self.feed.record(name, ok=False, note=out["error"])
            return out
        return self._call_and_tell(t, arguments or {})

    def _go_remote(self):
        """遠端模式的工具表調整（見 __init__ 的說明）。"""
        for name in _LOCAL_FILE_TOOLS:
            self._tools.pop(name, None)
        if not self.local:                              # 雙保險：網頁版的 MCP 一定沒有介面與主迴圈工具（_build 本來就只在 local 加）
            for name in _LOCAL_UI_TOOLS + _LOCAL_AGENT_TOOLS + _LOCAL_MEDIA_TOOLS + _LOCAL_CHAT_GATED + _LOCAL_PROVIDER_GATED:
                self._tools.pop(name, None)
        self._tools.pop("session_logout", None)
        # 給 Agent 的下載網址要是對外的網址；回環的 127.0.0.1 只有伺服器自己連得到。
        base = getattr(self.session, "public_url", None) or self.session.base_url

        def url_tool(name, desc, key, path, param):
            self._tools[name] = Tool(
                name, desc, _obj({key: {"type": "string"}}, [key]),
                lambda a: {"url": "%s%s?%s=%s" % (base, path, param, a[key]),
                           "auth": "GET 這個網址時帶同一把權杖：Authorization: Bearer <你的權杖>",
                           "note": "伺服器不替你存檔；要落地就自己下載。"})
        url_tool("video_download_url", "影片成品的下載網址（mp4）。帶同一把權杖 GET 它。",
                 "job_id", "/api/download", "id")
        url_tool("post_process_download_url", "後處理成品的下載網址（mp4，pp_ 開頭的 id）。",
                 "pp_id", "/api/post-process-content", "id")
        url_tool("asset_download_url", "素材原檔的下載網址（ast_ 開頭的 id）。帶同一把權杖 GET 它。",
                 "asset_id", "/api/assets/content", "id")
        url_tool("audio_music_download_url",
                 "配樂的取檔資訊（JSON，裡面的 audio.url 帶同一把權杖再 GET 一次）。",
                 "job_id", "/api/audio/music-content", "id")
        t = self._tools["asset_upload"]
        self._tools["asset_upload"] = Tool(
            "asset_upload",
            "把素材放進素材庫，回一個 asset:// 參照，可以直接放進 video_quote 的 input_references。"
            "**不扣點數。** 遠端模式給 url（http(s)，平台自己去抓）或 data_uri（data:image/png;base64,…）"
            "**二選一**；這個 MCP 跑在伺服器上，讀不到你電腦的檔案。",
            _obj({"url": {"type": "string"}, "data_uri": {"type": "string"},
                  "name": {"type": "string"}, "type": {"type": "string"},
                  "tags": {"type": "array", "items": {"type": "string"}}}),
            self._h_asset_upload_remote, t.spends)
        if not self.local:                              # 雙保險：網頁版的 MCP 一定沒有導演控制工具（_build 本來就只在 local 加）
            for name in _LOCAL_DIRCTL_TOOLS + _LOCAL_DIRCTL_GATED:
                self._tools.pop(name, None)
            if _web_dirctl_on():                        # 網頁版的導演控制與場面調度（STUDIO_WEB_DIRCTL_MCP，預設關＝工具表一支不差）
                self._web_dc = _WebDirctl(self.wb)

                def _add_dc(name, desc, schema, handler, spends=False):
                    self._tools[name] = Tool(name, desc, schema, handler, spends)
                self._add_dirctl_tools(_add_dc, web=True)
                if not self.allow_delete:               # 寫一鏡的導演控制要 delete 那一級（同 shot_edit；站位草稿照樣能讀）
                    self._tools.pop("shot_dirctl_set", None)
            if _web_ui_mcp_on():                        # 網頁版的介面描述檔（STUDIO_WEB_UI_MCP，預設關＝工具表一支不差）
                self._web_ui = _WebUiDesc(self.wb)

                def _add_ui(name, desc, schema, handler, spends=False):
                    self._tools[name] = Tool(name, desc, schema, handler, spends)
                self._add_ui_tools(_add_ui)
            if _web_chat_on():                          # 網頁版的對話即介面（STUDIO_WEB_CHAT，預設關＝工具表一支不差）
                self._add_web_chat_tools()
            if _web_agent_loop_on():                    # 網頁版的 Filming Agent 主迴圈（STUDIO_WEB_AGENT_LOOP，預設關＝工具表一支不差）
                self._add_web_agent_tools()
            if _web_concat_on():                        # 網頁版的合併成一部（STUDIO_WEB_CONCAT，預設關＝工具表一支不差）
                wb = self.wb
                self._tools["video_concat"] = Tool(
                    "video_concat",
                    "把幾支拍好的片（job id，照順序，2–30 支）接成一部 mp4：伺服器把每一支搬進雲端、讀出長度，交給匯出服務接起來，"
                    "**不花錢**（跟匯出一樣）。直接執行，回 {id: exp_…, state}；用 export_status 查到 done 之後，"
                    "export_download 拿下載網址。只能接自己的片（別人的回 404）。mute_model_audio＝true 時不放影片原聲。",
                    _obj({"jobs": {"type": "array", "items": {"type": "string"}, "minItems": 2, "maxItems": 30},
                          "name": {"type": "string"}, "mute_model_audio": {"type": "boolean"}}, ["jobs"]),
                    lambda a: wb.concat(a["jobs"], a.get("name"), a.get("mute_model_audio")))
                self._tools["agent_settings"] = Tool(
                    "agent_settings",
                    "讀網頁這幾項 Agent 功能開了沒（拍片主迴圈、介面描述檔、對話、導演控制、合併成一部），以及使用者設的"
                    "單支／每日花費上限與今天用了多少。只能讀：開關由平台設定，上限只有使用者本人在設定頁改。"
                    "送件被上限擋下時，把原因和這裡的數字告訴使用者。免費。",
                    _obj({}), lambda a: wb.web_agent_settings())
            if _web_long_film_on():                     # 網頁版的長片（STUDIO_WEB_LONG_FILM，預設關＝工具表一支不差）
                wb = self.wb
                self._tools["frame_relay"] = Tool(
                    "frame_relay",
                    "首幀接力：把上一鏡拍好的片（job id）的最後一格變成素材，回 {ref: asset://…}。下一鏡送件時把 ref 當首幀"
                    "（video_quote 的 frame_images=[{frame_type: first_frame, image_url: ref}]），兩鏡就接得上。"
                    "**不花錢**（只上傳素材）；直接執行。只能接自己的片（別人的回 404）。",
                    _obj({"job": {"type": "string"}}, ["job"]),
                    lambda a: wb.frame_relay(a["job"]))
                self._tools["film_settings"] = Tool(
                    "film_settings",
                    "讀使用者的接縫設定：合併成一部（video_concat）與匯出時，鏡頭接縫要不要淡接、聲音要不要淡出淡入、淡接幾秒。"
                    "只能讀；要改請使用者本人到設定頁改。免費。",
                    _obj({}), lambda a: wb.film_settings())
        else:                                           # 桌面本機：在本機一定撞 403 的工具不給，免得 Agent 一直撞牆
            for name in _LOCAL_UNREACHABLE:
                self._tools.pop(name, None)

    def _h_asset_upload_remote(self, a):
        url, data = a.get("url"), a.get("data_uri")
        if bool(url) == bool(data):
            return {"error": "asset_upload 要給 url 或 data_uri **其中一個**（%s）。"
                             % ("兩個都給了，我不會替你挑" if url else "一個都沒給")}
        if data and not re.match(r"^data:[a-z0-9.+-]+/[a-z0-9.+-]+;base64,", data, re.I):
            return {"error": "data_uri 要長得像 data:image/png;base64,…"}
        if url:
            # 只收 http(s)。Workbench.asset_upload 本身不開檔（只把字串轉給 /api/assets），
            # 但遠端入口明說只收網址，file://、相對路徑、asset:// 一律在這裡擋（安全審查）。
            from urllib.parse import urlparse
            p = urlparse(str(url))
            if p.scheme not in ("http", "https") or not p.hostname:
                return {"error": "url 只收 http(s):// 開頭的網址"}
        return self.wb.asset_upload(url or data, name=a.get("name"), type=a.get("type"), tags=a.get("tags"))

    def _refuse(self, name):
        """工具不在表上時的那句話。**「不存在」跟「沒開權限」是兩件事。**"""
        out = self._refuse_local(name)
        if self.remote and name in _SPENDING_NAMES + _DESTRUCTIVE_NAMES + _TOPUP_NAMES + _LOGOUT_NAMES:
            # 遠端沒有命令列旗標：對應的是權杖的 scope（spend／delete／topup）。
            flag = {"--allow-spend": "spend", "--allow-delete": "delete",
                    "--allow-topup": "topup", "--allow-logout": "logout"}
            for k, v in flag.items():
                out["error"] = out["error"].replace(k, "權杖的「%s」權限" % v)
            out["error"] += "（遠端 MCP：到工作台「Agent 協作」發一把有這個權限的權杖。）"
        return out

    def _refuse_local(self, name):
        if name in _SPENDING_NAMES:
            return {"error": "工具 %s 需要 --allow-spend 才會啟用。"
                             "這是刻意的：預設的工具表裡沒有任何能花錢的東西。" % name}
        if name in _DESTRUCTIVE_NAMES:
            return {"error": "工具 %s 需要 --allow-delete 才會啟用。"
                             "這是另一道閘，不是 --allow-spend——"
                             "刪除不花錢，但也救不回來。" % name}
        if name in _LOGOUT_NAMES:
            return {"error": "工具 %s 需要 --allow-logout 才會啟用。"
                             "**這是第三道閘，跟 --allow-delete 也是分開的。**"
                             "登出殺掉的是共用的 SSO session：這個 MCP server "
                             "自己接下來每一次呼叫都會 401，而且使用者正開著的"
                             "瀏覽器分頁也會一起被登出。" % name}
        if name in _TOPUP_NAMES:
            return {"error": "工具 %s 需要 --allow-topup 才會啟用。"
                             "**這是第四道閘，不是 --allow-spend。**"
                             "--allow-spend 是花掉已經有的額度，這一支是反方向："
                             "它會在 Stripe 那邊產生一筆真的待付款。" % name}
        return {"error": "沒有這個工具：%s" % name}

    def _call_and_tell(self, t, args):
        """跑工具，順便把「agent 正在做什麼」寫到使用者看得到的地方。

        ⚠ **三件事的順序是刻意的**：

        1. 動態在**工具跑完之後**才寫。跑之前寫的話，一支花 150 秒的送件會
           在畫面上顯示成「已完成」而它其實還在跑——那比不顯示更糟。
           代價是慢的工具在完成前畫面上什麼都沒有；那是誠實的。
        2. **失敗也要記**，而且要在 re-raise 之前記。被閘擋下、被上游拒絕，
           正是旁邊的人最需要看到的東西——「它剛才想做 X 但做不到」。
        3. 記錄本身的例外**一律吞掉**（`Feed.record` 自己保證），
           所以這裡不需要再包一層 try。包了反而會把工具真正的例外吃掉。
        """
        try:
            out = t.handler(args)
        except Exception as e:                                  # noqa: BLE001
            self.feed.record(t.name, ok=False, note="失敗：%s" % e)
            raise
        # handler 用 dict 回錯誤的那幾條路（閘、參數二選一）也算失敗。
        ok = not (isinstance(out, dict) and "error" in out)
        note = (out.get("error") if not ok and isinstance(out, dict)
                else describe(t.name, args, out))
        ref = out.get("id") if isinstance(out, dict) else None
        self.feed.record(t.name, ok=ok, note=note, ref=ref, args=args, result=out)
        return out

    def _build(self):
        wb = self.wb
        tools = {}

        def add(name, desc, schema, handler, spends=False):
            tools[name] = Tool(name, _direct_desc(name, desc), schema, handler, spends)

        # ── 唯讀：預設就有 ────────────────────────────────
        add("workbench_health",
            "檢查 studio 服務層是否正常。這一支不需要創作者資格，"
            "所以它是「服務掛了」與「身分有問題」的分離器。",
            _obj({}), lambda a: wb.version())

        add("list_models",
            "列出工作台可用的模型（依 modality 分組）。"
            "constraints 是空的代表目錄還沒填，不代表不支援。",
            _obj({}), lambda a: wb.model_groups())

        add("get_balance",
            "查 **AppleToken 帳戶**的額度（總額／已用／保留／可用），單位是**點**。"
            "這是生成影片與圖片實際扣的那一筆。"
            "⚠ 跟 wallet_balance **不是同一筆錢**，而且兩者欄位名一模一樣——"
            "那一支是使用者付給這個站的錢（幣別金額）。兩個數字不可以相減。",
            _obj({}), lambda a: wb.me())

        add("list_usage", "最近的扣款明細。",
            _obj({"limit": {"type": "integer", "minimum": 1, "maximum": 9999}}),
            lambda a: wb.usage(a.get("limit", 50)))

        add("list_assets", "列出素材庫。tag 只列有這個標籤的。",
            _obj({"limit": {"type": "string"}, "status": {"type": "string"},
                  "type": {"type": "string"}, "tag": {"type": "string"}}),
            lambda a: wb.assets(a.get("limit"), a.get("status"), a.get("type"), a.get("tag")))

        add("asset_update",
            "改素材的名稱或標籤（沒給的欄位不動；tags 給了就整組換掉，[] 是清空）。"
            "**不扣點數、不影響引用與計費**，只方便整理。標籤最多 20 個、每個 40 字以內。",
            _obj({"asset_id": {"type": "string"}, "name": {"type": "string"},
                  "tags": {"type": "array", "items": {"type": "string"}}}, ["asset_id"]),
            lambda a: wb.asset_update(a["asset_id"], **({"name": a["name"]} if "name" in a else {}),
                                      tags=a.get("tags")))

        add("asset_fetch",
            "把素材原檔寫成檔案，回檔案路徑與 sha256。**不回位元組**。",
            _obj({"asset_id": {"type": "string"}, "filename": {"type": "string"}}, ["asset_id"]),
            self._h_asset_fetch)

        add("video_status", "查一支影片工作的狀態。便宜、可以重複呼叫。",
            _obj({"job_id": {"type": "string"}}, ["job_id"]),
            lambda a: wb.job_status(a["job_id"]))

        add("qc_rating", "讀回一支影片在 AppleToken 的評分（沒評過是 null）。",
            _obj({"job_id": {"type": "string"}}, ["job_id"]),
            lambda a: wb.qc_rating(a["job_id"]))

        add("video_confirm_status",
            "video_confirm 回 status=pending_confirm（上游確認逾時、點數已預扣）時用這個查結果："
            "state=submitted 帶 id（接著用 video_status／video_wait）、released＝上游沒收到、點數已退回、"
            "pending＝還在對帳。**不要重送 video_confirm**。",
            _obj({"quote_id": {"type": "string"}}, ["quote_id"]),
            lambda a: wb.confirm_status(a["quote_id"]))

        add("video_archive_status",
            "成片存檔狀態：每支生成完成後伺服器在背景存進 S3（不花錢、唯讀）。給 job_id 查一件"
            "（status=waiting／saving／saved／failed／gave_up／gone／no_output；url=true 且 saved 時附預簽網址），"
            "不給列出自己最近 50 件。kind 是 video（預設）或 image。",
            _obj({"job_id": {"type": "string"}, "kind": {"type": "string", "enum": ["video", "image"]},
                  "url": {"type": "boolean"}}),
            lambda a: wb.archive_status(a.get("job_id"), a.get("kind", "video"), bool(a.get("url"))))

        add("video_wait",
            "等一支影片工作，最多 %d 秒。逾時回 still_processing——"
            "那**不是失敗**，用 video_status 繼續查即可。" % MAX_WAIT_SECONDS,
            _obj({"job_id": {"type": "string"},
                  "timeout_seconds": {"type": "integer", "minimum": 1,
                                      "maximum": MAX_WAIT_SECONDS}},
                 ["job_id"]),
            self._h_wait)

        add("video_fetch",
            "把成品 mp4 寫成檔案，回檔案路徑與 sha256。"
            "**不回位元組**——那會把 agent 的上下文塞爆。",
            _obj({"job_id": {"type": "string"}, "filename": {"type": "string"}},
                 ["job_id"]),
            self._h_fetch)

        # ── 核准卡（P1）：報價 → 人核准 → submit_approved。不自動重抽。──
        add("create_work",
            "建一部作品：新的專案＋它自己的分鏡（主線打開就看得到）。**免費**。"
            "shots 是 [{prompt, seconds?}]（1–30 鏡）；或給 script（「Shot 1｜0-3s …」那種腳本）讓伺服器拆鏡；或給 story（一段故事，照句子拆）；"
            "或給 template='meme'（迷因短片：一鏡到底、固定鏡頭、9:16、11–15 秒）＋fields"
            "（setup 前段情境、twist_at 第幾秒反轉、chaos 後段暴走；選填 seconds、resolution＝720p／1080p（預設 720p）、"
            "characters＝角色外觀描述（提示詞裡用到名字就要寫，不然模型不知道長什麼樣子）、extra_negative＝追加的 negative"
            "（接在內建的後面，內建的刪不掉）、first_frame／last_frame＝首尾幀（網址或 asset://，依模型能力表換欄位）、props＝道具（120 字內，明確寫進提示詞）、visual_cues＝一定要看得見的元素（120 字內）、"
            "allow_cuts＝允許切鏡頭（預設 false＝一鏡到底）、count_animals（預設 true：characters 寫成「名字: 描述; …」"
            "就自動加 Only N animals in the entire video）、cap_setup、cap_twist、flash_before、style＝meme／memebox）。"
            "範本的 negative 與「只用環境音」由伺服器寫，報價用 quote_work；回應的 warnings 要看。"
            "dry_run=true（只限 template）＝只驗欄位、回組好的提示詞與警告，不建作品。count_animals 也可以給 1–9 的數字。"
            + ("一般分鏡的每一鏡也可以帶 first_frame／last_frame（網址或 asset://）或 input_references"
               "（[{type: image／video／audio, url, role?}]，跟首尾幀擇一）；work_run 開拍時照它送"
               "（那一鏡不做首幀接力），範本作品的首尾幀也會帶進 work_run。"
               if self.local and os.environ.get("STUDIO_WORK_FRAMES", "").strip().lower() in ("1", "on", "true") else ""),
            _obj({"name": {"type": "string", "minLength": 1},
                  "shots": {"type": "array", "items": {"type": "object"}},
                  "script": {"type": "string"}, "model": {"type": "string"},
                  "template": {"type": "string", "enum": ["meme"]}, "fields": {"type": "object"},
                  "dry_run": {"type": "boolean"}, "story": {"type": "string"}}, ["name"]),
            lambda a: _work_create(wb, a))

        if self.local:
            self._add_ui_tools(add)
            self._add_agent_tools(add)
            self._add_local_media_tools(add)
            self._add_chat_tools(add)
            self._add_provider_tools(add)

        # ── 每鏡候選與定稿、長片接力（M3，plan_ea79c4）：都不花錢、不送件。要重抽照舊走 quote → request_approval →
        #    submit_approved，送出之後用 take_add 記下新的那支（parent_take＋reason）
        add("take_list",
            "列一鏡（shot_key）或整個專案的候選（take）：狀態、品管報告、是不是定稿；best＝品管最好的那支。免費。",
            _obj({"project_id": {"type": "string"}, "shot_key": {"type": "string"}, "take_id": {"type": "string"}}),
            lambda a: wb.takes_list(a.get("project_id"), a.get("shot_key"), a.get("take_id")))
        add("take_add",
            "記一支候選：送件之後把 job_id 記在那一鏡底下；重抽的帶 parent_take（重抽哪一支）＋reason（品管缺點代碼、"
            "seam_jump、generation_failed、manual）。同一個 job_id 只會有一支。免費。",
            _obj({"shot_key": {"type": "string"}, "project_id": {"type": "string"}, "job_id": {"type": "string"},
                  "parent_take": {"type": "string"}, "reason": {"type": "string"}, "approval_id": {"type": "string"},
                  "status": {"type": "string", "enum": ["queued", "generating", "ready"]}}, ["shot_key"]),
            lambda a: wb.take_add(a["shot_key"], a.get("project_id"), a.get("job_id"), a.get("parent_take"),
                                  a.get("reason"), a.get("approval_id"), a.get("status") or "queued"))
        add("take_update",
            "候選的狀態往前走：queued → generating → ready／failed → refunded（只能往前，不合法回 409）。免費。",
            _obj({"take_id": {"type": "string"}, "status": {"type": "string",
                  "enum": ["generating", "ready", "failed", "refunded"]}, "error": {"type": "string"},
                  "job_id": {"type": "string"}}, ["take_id", "status"]),
            lambda a: wb.take_update(a["take_id"], a["status"], a.get("error"), a.get("job_id")))
        add("take_qc",
            "存一支候選的品管報告（video_qc 的判定、接縫 SSIM…：每份要有 ok，可帶 score 0–1、defects、redo）。"
            "qc_ok＝全部過才 true。免費。",
            _obj({"take_id": {"type": "string"}, "reports": {"type": "array", "items": {"type": "object"}}},
                 ["take_id", "reports"]),
            lambda a: wb.take_qc(a["take_id"], a["reports"]))
        add("take_pick",
            "定稿：這一鏡用這一支（同一鏡最多一支，換人選會把舊的取消）。只有 ready 的能定稿；記成 picked_by=agent。免費。",
            _obj({"take_id": {"type": "string"}}, ["take_id"]),
            lambda a: wb.take_pick(a["take_id"]))
        add("take_retake_plan",
            "該不該重抽這一鏡（不花錢、不送件）：回 retake＋attempt＋parent，或 stop 的原因（retakes_exhausted、"
            "already_ok、already_picked）。生成失敗的帶 failed_take＋charge_status：錢退了（refunded／released／"
            "cancelled）才准重送，沒退回 waiting_refund。要重抽就照舊報價→核准卡（上限照算）→送件，再 take_add。",
            _obj({"shot_key": {"type": "string"}, "reason": {"type": "string"}, "project_id": {"type": "string"},
                  "max_retakes": {"type": "integer", "minimum": 0, "maximum": 5}, "failed_take": {"type": "string"},
                  "charge_status": {"type": "string"}}, ["shot_key"]),
            lambda a: wb.take_retake_plan(a["shot_key"], a.get("reason") or "manual", a.get("project_id"),
                                          a.get("max_retakes", 1), a.get("failed_take"), a.get("charge_status")))
        add("chain_create",
            "開一次長片接力（例如 4 段 × 15 秒 = 1 分鐘）：segments＝[{prompt, seconds 2–15, model?, shot_key?}]。"
            "之後一直叫 chain_next 照它說的做。免費。",
            _obj({"segments": {"type": "array", "items": {"type": "object"}}, "project_id": {"type": "string"},
                  "max_retakes": {"type": "integer", "minimum": 0, "maximum": 5}}, ["segments"]),
            lambda a: wb.chain_create(a["segments"], a.get("project_id"), a.get("max_retakes", 1)))
        add("chain_next",
            "接力的下一步（不花錢、不送件，只告訴你該做什麼）：generate（first_frame_from＝上一段定稿的 take，"
            "拿它的最後一幀當首幀）、wait、pick、retake（附重抽計畫）、stop（停下來要人決定，附原因）、export。",
            _obj({"chain_id": {"type": "string"}}, ["chain_id"]),
            lambda a: wb.chain_next(a["chain_id"]))
        add("chain_update",
            "改接力的狀態：running、done（帶 export_id）、failed、stopped（帶 stop_reason 代碼）。免費。",
            _obj({"chain_id": {"type": "string"}, "status": {"type": "string",
                  "enum": ["running", "done", "failed", "stopped"]}, "stop_reason": {"type": "string"},
                  "export_id": {"type": "string"}}, ["chain_id", "status"]),
            lambda a: wb.chain_update(a["chain_id"], a["status"], a.get("stop_reason"), a.get("export_id")))

        add("work_get",
            "讀回一部作品：名字、分鏡（prompt、seconds）；範本作品再帶 template 與 fields（create_work 時給的那一份）。免費。",
            _obj({"project_id": {"type": "string"}}, ["project_id"]),
            lambda a: wb.work_get(a["project_id"]))

        add("work_clone",
            "複製一部作品成新的一部（新專案、自己的分鏡）。免費。範本作品給 fields＝只改這幾欄（值給 null 拿掉那一欄），"
            "伺服器用範本重新組（negative、固定鏡頭照舊），回 warnings；一般作品可以給 shots 換掉分鏡。"
            "用來做「同一支迷因換一個 twist」「長片接力換首幀（fields.first_frame）」。name 不給＝原名＋「副本」。",
            _obj({"project_id": {"type": "string"}, "name": {"type": "string"}, "fields": {"type": "object"},
                  "shots": {"type": "array", "items": {"type": "object"}}}, ["project_id"]),
            lambda a: wb.work_clone(a["project_id"], a.get("name"), a.get("fields"), a.get("shots")))

        add("quote_work",
            "用範本建的作品**只報價，不扣款**：送件的 payload 由伺服器照範本組（你改不掉 negative 與環境音），"
            "同時建一張核准卡，跟 quote 一樣回 approval.approve_url——等使用者本人核准後用 submit_approved 送出。",
            _obj({"project_id": {"type": "string"}}, ["project_id"]),
            lambda a: wb.work_quote(a["project_id"]))

        add("twist_detect",
            "量一支成片的反轉點（畫面突然暴走的那一刻，秒數）與閃光的位置。唯讀、不花錢。"
            "at 是 null＝沒把握：看 candidates（最多 3 個 {t, score}，第一個是建議），請使用者確認之後用 "
            "overrides.twist.at 指定。只在桌面版本機模式。",
            _obj({"job_id": {"type": "string"}}, ["job_id"]),
            lambda a: wb.twist(a["job_id"]))

        add("meme_export",
            "迷因短片一鍵匯出 mp4（桌面版本機，不花錢）：作品的字卡＋白閃，自動對齊反轉點，裁成 1080×1920、faststart。"
            "overrides 可改 captions／effects／twist（例如 {\"twist\": {\"at\": 9.6}}）。"
            "captions=\"none\"＝無字版（不燒字卡，白閃與反轉點照常；不帶＝照範本的字卡）。"
            "這支 ffmpeg 沒有 libass 時會自動輸出無字版並在 warnings 說明，不會整支失敗。回匯出 id，用 result(export_id) 拿檔案。",
            _obj({"project_id": {"type": "string"}, "job_id": {"type": "string"}, "overrides": {"type": "object"},
                  "captions": {"type": "string", "enum": ["none"]}},
                 ["project_id", "job_id"]),
            lambda a: wb.work_export(a["project_id"], a["job_id"], a.get("overrides"), captions=a.get("captions")))

        add("blocks_list",
            "後製積木目錄（唯讀、不花錢）：每一塊的 id、名稱、階段（stage）、必要與否（locked）、"
            "能不能換順序（sortable，只有 overlay 階段）、參數表，以及 templates（範本的預設組合）。",
            _obj({}),
            lambda a: wb.blocks())

        add("pipeline_from_template",
            "範本的預設積木組合（例如 meme）：回一份 pipeline 陣列，可以直接改開關／順序／參數後交給 "
            "pipeline_preview／pipeline_export。字卡內容、白閃時間照舊來自作品（create_work 的範本）。",
            _obj({"template": {"type": "string", "enum": ["meme"]}}, ["template"]),
            lambda a: {"template": a["template"], "pipeline": (wb.blocks().get("templates") or {}).get(a["template"])})

        add("pipeline_validate",
            "驗一份積木組合（不匯出、不花錢）：放錯階段、必要的積木被關掉、參數不對都會回錯誤並說明是哪一塊。"
            "沒錯就回 ok 與整理過的組合。",
            _obj({"project_id": {"type": "string"}, "job_id": {"type": "string"}, "snapshot": {"type": "object"},
                  "pipeline": {"type": "array", "items": {"type": "object"}}, "overrides": {"type": "object"}},
                 ["pipeline"]),
            lambda a: {"ok": True, "blocks": self._pipeline_dry(a).get("blocks")})

        add("pipeline_preview",
            "預覽一份積木組合（dry_run：只編譯、不跑 ffmpeg、不下載素材、不花錢）：回 filtergraph、總長、警告、"
            "每塊積木在成片上的位置（placements）。custom＝true 表示跟範本預設不同。"
            "給 project_id＋job_id（作品，桌面版）或 snapshot（跟匯出同一份請求，網頁版與桌面版都可以）。",
            _obj({"project_id": {"type": "string"}, "job_id": {"type": "string"}, "snapshot": {"type": "object"},
                  "pipeline": {"type": "array", "items": {"type": "object"}}, "overrides": {"type": "object"}}),
            self._pipeline_dry)

        add("pipeline_export",
            "照一份積木組合匯出 mp4（桌面版本機，不花錢；網頁版請用 export_request 請導演按匯出）。"
            "回匯出 id，用 result(export_id) 拿檔案。開關 POSTBLOCKS_ENGINE 不是 blocks 時會照原本的流程匯出（積木的自訂不採用）。",
            _obj({"project_id": {"type": "string"}, "job_id": {"type": "string"},
                  "pipeline": {"type": "array", "items": {"type": "object"}}, "overrides": {"type": "object"}},
                 ["project_id", "job_id", "pipeline"]),
            lambda a: wb.work_export(a["project_id"], a["job_id"], a.get("overrides"), a["pipeline"]))

        add("quote",
            "**只報價，不扣款、不建工作**。同時建一張卡片（流水帳）：回 quote_id、金額、付款方、approval.id。"
            "approval.status 是 approved（預設：不用等人，只有使用者設的單支／每日上限會擋，超過直接回錯誤）就"
            "直接用 submit_approved 送出；只有 pending 時才要把 approve_url 交給使用者等他按"
            "（伺服器開了舊的核准卡模式才會出現）。" + _SHOT_INPUTS_DOC + _audio_doc() + _motion_doc(),
            _obj(dict({"model": {"type": "string"}, "prompt": {"type": "string"},
                       "seconds": {"type": "integer"}, "resolution": {"type": "string"},
                       "aspect_ratio": {"type": "string"}, "negative_prompt": {"type": "string"},
                       "generate_audio": {"type": "boolean"}}, **_SHOT_INPUTS, **_audio_props()),
                 ["model", "prompt"]),
            lambda a: wb.approval_quote(_shot_payload(a)))

        add("request_approval",
            "取得一張報價的核准卡：卡片 id、給人點的連結（approve_url）、付款方、金額、模型、秒數、狀態。"
            "狀態 pending＝還沒有人核准；approved＝可以 submit_approved；rejected／expired＝重新報價。"
            "卡片 24 小時有效，跟上游報價脫鉤：人晚一點才核准也沒關係，送出時報價過期會自動重新報價"
            "（不超過核准金額才送，漲了卡片退回 pending、note 寫原因，要使用者重新核准）。"
            "一次報了好幾支：給 quote_ids（2–50 個）合成**一批一張卡**（回 batch id、每一件與總額、一個 approve_url），"
            "人一次核准全部；之後用 batch_id 查進度，送出還是每一件各自 submit_approved。"
            "使用者若開了自動核准（預先授權，只有他本人能開），上限內的卡一報價就是 approved（decided_by＝auto:…），"
            "直接 submit_approved；超過上限的照舊 pending、note 寫原因，要他本人核准。",
            _obj({"quote_id": {"type": "string"}, "approval_id": {"type": "string"},
                  "quote_ids": {"type": "array", "items": {"type": "string"}}, "batch_id": {"type": "string"}}),
            lambda a: (wb.approval_batch(a["quote_ids"]) if a.get("quote_ids") else
                       wb.approval_get(a.get("approval_id"), a.get("quote_id"), a.get("batch_id"))))

        add("status",
            "查一張核准卡或一支影片的進度。**排隊再久都不是失敗**：queued／processing 就繼續查，"
            "只有 failed 才是失敗（而且不會自動重抽，要重做請重新 quote）。",
            _obj({"approval_id": {"type": "string"}, "job_id": {"type": "string"}}),
            self._h_status)

        add("result",
            "取得成品：本機模式回這台電腦上的檔案路徑，網頁版回下載網址（帶同一把權杖 GET）。還沒好就回 still_processing。",
            _obj({"job_id": {"type": "string"}, "approval_id": {"type": "string"}, "export_id": {"type": "string"}}),
            self._h_result)

        add("video_quote",
            "**免費**取得一張官方確認單：解析後的參數、要花幾點、餘額夠不夠、有效期限。"
            "不建工作、不扣款。要真的送出，把回傳的 quote_id 交給 video_confirm。" + _SHOT_INPUTS_DOC + _audio_doc() + _motion_doc(),
            _obj({"model": {"type": "string"}, "prompt": {"type": "string"},
                  "seconds": {"type": "integer"},
                  "resolution": {"type": "string"},
                  "aspect_ratio": {"type": "string"},
                  "negative_prompt": {"type": "string"},
                  "generate_audio": {"type": "boolean"}, **_SHOT_INPUTS, **_audio_props()},
                 ["model", "prompt"]),
            lambda a: self._h_quote(_shot_payload(a)))

        # 改片（plan manus-12-02_da9c23）：桌面本機看 STUDIO_VIDEO_EDIT、網頁看 STUDIO_VIDEO_EDIT_WEB，預設關＝不在工具表上
        if _video_edit_on(self.local):
            add("video_edit_plan",
                "**免費**：把一句白話（例如「把手上的火換成可樂，再讓鏡頭繞人物一圈」）拆成幾段改片，"
                "每段標出類別（angle 改鏡位、effect 特效或換物件、outfit 換裝、scene 換場景）。不打上游、不花錢。",
                _obj({"text": {"type": "string"}}, ["text"]),
                lambda a: wb.video_edit_plan(a["text"]))
            add("video_edit",
                "改一段已經生成的影片，不整段重生。source 是那段影片的 asset://（長度由伺服器從檔案量，量不到就不報價；source_seconds 可不帶，帶了只拿來比對），"
                "instruction 寫一段改法（kind 可省，照 video_edit_plan 的類別）。預設先出 480p 草稿；"
                "滿意再帶 resolution=1080p 出正式版。改鏡位可帶 look_images（定裝圖 asset://，最多 4 張）。"
                "**花錢，只靠硬上限**：伺服器先報價，上限＝報價×1.5（max_points 可以更低），報價超過上限就不送出；"
                "預扣與結算都不超過上限。quote_only=true 只回價格與上限、不花錢。"
                "kind=segment 是壞段替換：只補生壞掉的那幾秒，帶原鏡的 model、prompt、first_frame（壞段前一格，"
                "asset:// 或 data:image）、可選 last_frame（壞段後一格）、bad_seconds（壞段長度）、seconds（要生幾秒，≥ 壞段長度）。",
                _obj({"source": {"type": "string"}, "source_seconds": {"type": "number"},
                      "instruction": {"type": "string"},
                      "kind": {"type": "string", "enum": ["angle", "effect", "outfit", "scene", "segment"]},
                      "model": {"type": "string"}, "prompt": {"type": "string"},
                      "first_frame": {"type": "string"}, "last_frame": {"type": "string"},
                      "bad_seconds": {"type": "number"}, "seconds": {"type": "integer"},
                      "resolution": {"type": "string", "enum": ["480p", "720p", "1080p"]},
                      "look_images": {"type": "array", "items": {"type": "string"}, "maxItems": 4},
                      "locked": {"type": "array", "items": {"type": "string"}, "maxItems": 5},
                      "aspect_ratio": {"type": "string"}, "seed": {"type": "integer"},
                      "max_points": {"type": "number"}, "quote_only": {"type": "boolean"}}),
                self._h_video_edit, spends=True)

        # 動作參考的內建模板（影片分析 P1；開關 STUDIO_MOTION_REF，預設關＝不在工具表上）：唯讀、不打伺服器
        if motion_templates.enabled():
            add("motion_templates",
                "列出內建的動作參考模板（灰模動作片：走路、跑步、轉身…，本站渲染、不花錢）。"
                "要用哪一支，就在 quote／video_quote 的 input_references 放 "
                "{type: \"video\", url: \"motion-template://<id>\", role: \"reference_video\"}，伺服器送出前換成真的檔案；"
                "只取動作與走位，外觀照提示詞與參考圖。只有收參考影片的模型能用（目前 Seedance 2.0／2.5），"
                "給 model 時每一支會附 usable 與原因。",
                _obj({"model": {"type": "string"}}),
                lambda a: {"templates": [dict(t, usable=not motion_templates.video_ref_why(a.get("model")),
                                              why=motion_templates.video_ref_why(a.get("model")))
                                         if a.get("model") else t for t in motion_templates.listing()]})

        # 對嘴一鏡（對嘴第二階段 b；開關 STUDIO_LIPSYNC_SHOT，預設關）：定裝圖＋配音當參考，秒數照配音長度。只報價、不花錢
        if gate_on("lipsync_shot"):
            add("lipsync_shot",
                "**免費**替一鏡對嘴影片報價：定裝圖 keyframe（asset:// 或網址）＋配音 audio（voice_line 回的音檔）當參考，"
                "seconds 照 audio_seconds 無條件進位（不到模型下限就用下限）；配音比這個模型一鏡的上限還長就回錯、不截音"
                "（先把台詞拆短）。cast=[\"名字\"] 沒給 keyframe 時用角色卡的參考圖（換裝那張優先）。回確認單，"
                "要生成交給 video_confirm。",
                _obj({"model": {"type": "string"}, "prompt": {"type": "string"}, "keyframe": {"type": "string"},
                      "audio": {"type": "string"}, "audio_seconds": {"type": "number", "exclusiveMinimum": 0},
                      "resolution": {"type": "string"}, "aspect_ratio": {"type": "string"},
                      "cast": {"type": "array", "items": {"type": "string"}}},
                     ["model", "prompt", "audio", "audio_seconds"]),
                self._h_lipsync_shot)

        # ── 配音與配樂（studio 的 /api/audio/*，2026-11-03 c7）：報價免費，確認在 --allow-spend 後面 ──
        add("audio_speech_quote",
            "**免費**替一句台詞報價（配音）：回 quote_id、要花幾點、付款方。不送件、不扣款。"
            "要真的生成，把 quote_id 交給 audio_confirm（kind=tts）。報價 15 分鐘內有效。",
            _obj({"model": {"type": "string"}, "input": {"type": "string"},
                  "voice": {"type": "string"}, "speed": {"type": "number"},
                  "response_format": {"type": "string"}},
                 ["model", "input"]),
            lambda a: self._h_audio_quote(a, "tts"))

        add("audio_music_quote",
            "**免費**替一段配樂取得確認單：回 quote_id 與點數，不建工作。"
            "純配樂的 lyrics 帶 \"[Instrumental]\"。要送出交給 audio_confirm（kind=music）。",
            _obj({"model": {"type": "string"}, "lyrics": {"type": "string"},
                  "prompt": {"type": "string"}, "response_format": {"type": "string"}},
                 ["model", "lyrics"]),
            lambda a: self._h_audio_quote(a, "music"))

        add("audio_music_status", "查一段配樂的狀態。便宜、可以重複呼叫。",
            _obj({"job_id": {"type": "string"}}, ["job_id"]),
            lambda a: wb.music_status(a["job_id"]))

        add("audio_music_fetch",
            "配樂完成後取檔：studio 先存進 S3，這支再把位元組下載到本機。回路徑、大小與 sha256。",
            _obj({"job_id": {"type": "string"}, "filename": {"type": "string"}}, ["job_id"]),
            self._h_audio_fetch)

        add("post_process_status", "查一筆音軌後處理的狀態。便宜、可以重複呼叫。",
            _obj({"pp_id": {"type": "string"}}, ["pp_id"]),
            lambda a: wb.post_process_status(a["pp_id"]))

        # ⚠ 這兩支原本不存在，而 post_process **會扣款**——
        #   agent 花得掉錢、看得到狀態，卻拿不回成品。
        #   函式庫裡 `post_process_content()` 一直是實作好的，只是沒開成工具；
        #   `poll_post_process` 也一直被 import 而從未使用，那是沒寫完的痕跡。
        add("post_process_wait",
            "等一筆音軌後處理，最多 %d 秒。逾時回 still_processing——"
            "那**不是失敗**，用 post_process_status 繼續查即可。" % MAX_WAIT_SECONDS,
            _obj({"pp_id": {"type": "string"},
                  "timeout_seconds": {"type": "integer", "minimum": 1,
                                      "maximum": MAX_WAIT_SECONDS}},
                 ["pp_id"]),
            self._h_pp_wait)

        add("post_process_fetch",
            "把後處理完的 mp4 寫成檔案，回檔案路徑與 sha256。"
            "**不回位元組**——那會把 agent 的上下文塞爆。"
            "（這是 post-process 那條路的取件，跟 video_fetch 不是同一支："
            "後處理的 id 是 pp_ 開頭，餵給 video_fetch 會打到影片的下載端點。）",
            _obj({"pp_id": {"type": "string"}, "filename": {"type": "string"}},
                 ["pp_id"]),
            self._h_pp_fetch)

        # ── 專案分組：不花錢，所以預設就有 ──────────────────
        #
        # 分組只是標籤。加入、移出、建立都免費且可逆，唯一不可逆的是
        # 刪整個專案（分組沒了，作品還在），那一支在下面的閘裡。
        add("list_projects",
            "列出所有專案分組，以及每個分組裡有哪些作品。"
            "回傳的 projects 與 items 在**同一個回應**裡——"
            "拿到歸屬關係不需要再打第二次。",
            _obj({}), lambda a: wb.projects())

        add("project_create",
            "開一個新的專案分組。免費。名稱會被 strip，空白字串會被拒絕。",
            _obj({"name": {"type": "string", "minLength": 1}}, ["name"]),
            lambda a: wb.project_create(a["name"]))

        add("project_rename",
            "改專案分組（＝簡易模式的一部作品）的名稱。免費、可逆（再改回來就好）。"
            "名稱會被 strip，1–60 字；同一個帳號底下不分大小寫不能重名（重名回 409）。",
            _obj({"project_id": {"type": "string"},
                  "name": {"type": "string", "minLength": 1}}, ["project_id", "name"]),
            lambda a: wb.project_rename(a["project_id"], a["name"]))

        # **刻意拆成兩個工具而不是一個 action 參數。**
        # studio 原本寫成「== remove 就移除、否則加入」，於是任何拼錯的值
        # 都靜默變成加入（送 "detach" 就中招）。那個 bug 修好了（現在回 400），
        # 但拆成兩個工具之後，agent 連拼錯的地方都沒有——
        # 這比「靠對方擋」更靠得住。
        add("project_add_item",
            "把一件作品放進專案分組。免費、可逆（用 project_remove_item 移出）。"
            "重複加入不會出錯（那一側是 insertOrIgnore）。",
            _obj({"project_id": {"type": "string"}, "item_id": {"type": "string"}},
                 ["project_id", "item_id"]),
            lambda a: wb.project_items(a["project_id"], a["item_id"], "add"))

        add("project_remove_item",
            "把一件作品移出專案分組。**只解除歸屬，作品本身不會被刪。**"
            "免費、可逆。",
            _obj({"project_id": {"type": "string"}, "item_id": {"type": "string"}},
                 ["project_id", "item_id"]),
            lambda a: wb.project_items(a["project_id"], a["item_id"], "remove"))

        # ── 這個部署做得到什麼：不花錢，預設就有 ──────────────
        #
        # 兩支端點包成一個工具，因為它們分開沒有下一步、合起來才有：
        # agent 在 estimate／generate 拿到 503 的時候，唯一能自己走的下一步
        # 就是問「這個部署到底有沒有裝好」。assets_supported 是 false 就代表
        # 這個帳號的租戶還沒掛上游憑證——那句話 agent 講得出來，
        # 「它失敗了」講不出來。
        #
        # ⚠ ffmpeg_on_server 是**伺服器**有沒有 ffmpeg，不是你這台。而且要
        #   知道：它回 true 也**合併不了影片**——/api/concat 是 501，合併邏輯
        #   留在影片站那個 repo（ui2.html:8136）。它現在唯一的意思是
        #   「這台機器上有那支執行檔」。
        add("workbench_capabilities",
            "問這個部署做得到什麼：租戶有沒有掛上游憑證（assets_supported）、"
            "伺服器上有沒有 ffmpeg。**估價或送件回 503 時先打這一支**——"
            "assets_supported 是 false 就是這個帳號還沒開通，不是服務掛了。",
            _obj({}), self._h_capabilities)

        # ── 素材：檢查 → 上傳 → 列出 → （閘）刪除，一整條 ────
        #
        # check_asset／check_refs 原本沒開，理由寫著「上傳沒開，只開檢查沒有
        # 意義」——那句話是對的，所以這次是把**整條路**一起開，不是把檢查
        # 單獨開出來湊數。
        add("check_asset",
            "上傳前先驗一個素材網址：拿得到嗎、是什麼型別、多大。"
            "只認 http(s)、data: 與 asset://。"
            "ok 是 false 時 reason 會說為什麼。下一步是 asset_upload。",
            _obj({"url": {"type": "string"},
                  "kind": {"type": "string", "enum": ["image", "video", "audio"]}},
                 ["url"]),
            lambda a: wb.check_asset(a["url"], a.get("kind")))

        add("check_refs",
            "送件前先驗參考素材的組成：這個模型最多收幾張圖／幾段影片／幾段音訊。"
            "回 errors 非空就是會被拒，先修再 video_quote。"
            "**errors 空而 warnings 非空**代表清單裡沒有這個模型，不是它不支援——"
            "那種情況照送，真正不支援時上游才會回錯。",
            _obj({"model": {"type": "string"},
                  "input_references": {"type": "array", "items": {"type": "object"}}},
                 ["model", "input_references"]),
            lambda a: wb.check_refs(a["model"], a["input_references"]))

        add("asset_upload",
            "把素材放進素材庫，回一個 asset:// 參照，可以直接放進 "
            "video_quote 的 input_references。**不扣點數。**"
            "給 path（這台機器上的檔案，會讀進來轉成 data URI）"
            "或 url（http(s) 網址，交給平台自己抓）**二選一**。"
            "檔案有大小上限：整個請求 24MB，而 base64 會膨脹約 1/3，"
            "所以本機檔案大約 18MB 以內。"
            "給 path 時可加 direct=true 走預簽直傳（檔案直接傳到上游儲存，不轉 base64，上限 20MB）。",
            _obj({"path": {"type": "string"}, "url": {"type": "string"},
                  "name": {"type": "string"},
                  "type": {"type": "string"},
                  "tags": {"type": "array", "items": {"type": "string"}},
                  "direct": {"type": "boolean"}}),
            self._h_asset_upload)

        # ── 分鏡與字幕：兩支都不打上游、不花錢 ────────────────
        #
        # parse_shots 原本的排除理由是「輸出接不到任何後續動作」——**那句話
        # 是錯的**。它回的每一顆 shot 帶著 prompt 與 seconds，那正好就是
        # video_quote 的必填參數：腳本 → parse_shots → video_quote → 確認單。
        add("storyboard_ai_quote",
            "AI 產生分鏡的**報價**（不花錢）：把故事或一句話構想交給文字模型拆成 N 鏡（1–12），先回確認單"
            "（quote_id、payer、charge_points＝預扣上限）。要真的拆，開 --allow-spend 用 storyboard_ai。"
            "dry_run=true 只試算、不鎖單。director=true＝每鏡多給導演控制七欄（cast、style、lens、color、light、location、sound），"
            "可以直接當 video_quote 的 controls。",
            _obj({"story": {"type": "string"}, "shots": {"type": "integer", "minimum": 1, "maximum": 12},
                  "style": {"type": "string"}, "video_model": {"type": "string"},
                  "project_id": {"type": "string"}, "dry_run": {"type": "boolean"},
                  "director": {"type": "boolean"}}, ["story"]),
            lambda a: wb.storyboard_ai_quote(a["story"], a.get("shots", 6), a.get("style"), a.get("video_model"),
                                             a.get("project_id"), dry_run=bool(a.get("dry_run")),
                                             director=a.get("director") is True))

        add("model_caps",
            "模型能力表（實測過的才算）：哪個模型真的吃首幀、尾幀、參考圖，各家吃哪個欄位、首幀時鏡頭會不會漂移、"
            "證據（job id、接縫 SSIM）與日期。報價收下參數不代表上游會吃。給 model 只回那一列。不花錢、不打伺服器。",
            _obj({"model": {"type": "string"}}),
            lambda a: ({"model": a["model"], **{k: (model_caps.caps(a["model"]).get(k) or {"status": "untested"})
                                                 for k in model_caps.KINDS}} if a.get("model") else
                       {"models": model_caps.table()}))

        add("parse_shots",
            "把一整段分鏡腳本切成一顆一顆鏡頭。**純字串處理，不叫 AI、不花錢。**"
            "每顆會回 prompt 與 seconds，那兩個直接就是 video_quote 的參數。"
            "⚠ **seconds 只有在那一顆自己寫了時間範圍時才有值**"
            "（例如「鏡頭1 00:00-00:05」），沒寫的話是 null——"
            "那時候不要把 null 送給 video_quote，讓平台自己決定長度。"
            "帶 model 的話 seconds 會先對齊那個模型收得下的長度，"
            "被調整過時 adjust_note 會說明。"
            "沒有腳本只有故事：給 story（一段話），伺服器先照句子拆成「鏡頭 N」（每句或幾句一鏡、最多約 6 鏡）再切，"
            "跟工作台主線「依照故事拆」一樣；要 AI 拆用 storyboard_ai_quote。text 與 story 給一個。",
            _obj({"text": {"type": "string"}, "model": {"type": "string"}, "story": {"type": "string"}}),
            lambda a: _parse_shots(wb, a))

        add("build_captions",
            "把每顆鏡頭的台詞組成 SRT 或 VTT，回在 body 欄位。"
            "**純字串組裝，不叫 ASR、不花錢**（名字聽起來像會，實際不會）。"
            "cues 兩種寫法：{text, seconds} 依序接龍，或 {text, start, end} 絕對時間。",
            _obj({"cues": {"type": "array", "items": {"type": "object"}},
                  "format": {"type": "string", "enum": ["srt", "vtt"]}},
                 ["cues"]),
            lambda a: wb.captions(a["cues"], a.get("format", "srt")))

        # ── KV：讀免費，寫工作台自己的鍵要閘 ──────────────────
        add("store_get",
            "讀工作台的 KV。沒存過回 {\"value\": null}，**那不是錯誤**。"
            "工作台自己在用的鍵讀得到而且很有用："
            "shots（人排好的分鏡）、jobs（作品清單）、characters（角色卡）、"
            "presets（參數組）、canvas（畫布與剪輯軌）。",
            _obj({"key": {"type": "string"}}, ["key"]),
            lambda a: wb.store_get(a["key"]))

        add("store_put",
            "寫工作台的 KV。**沒有版本、沒有 undo，同名就是覆蓋。**"
            "工作台自己在用的那五個鍵（%s）預設寫不進去——"
            "覆蓋它們會在使用者的畫面上把東西換掉而他不會收到通知。"
            "真的要覆蓋請開 --allow-delete。"
            % "、".join(UI_OWNED_STORE_KEYS),
            _obj({"key": {"type": "string"}, "value": {}}, ["key", "value"]),
            self._h_store_put)

        # ── 本站錢包：唯讀三支，不花錢 ────────────────────────
        #
        # ⚠ 這三支跟 get_balance／list_usage 是**兩本帳**，欄位名卻一模一樣。
        #   每一支的說明都要自己講清楚是哪一本——只寫在其中一支的話，
        #   agent 從另一支進來就看不到。
        add("wallet_subscription",
            "月度訂閱的狀態與方案：這個部署有沒有開訂閱（configured）、"
            "每期給多少點（points_per_period）、方案名稱，以及使用者目前的訂閱。"
            "**`active` 這個布林值是服務端算好的，直接用它**——不要自己比對 "
            "status 字串：Stripe 的狀態不只 active／canceled，還有 trialing／"
            "past_due／incomplete，兩邊各自判會分岔。沒訂過時 subscription 是 null。",
            _obj({}), lambda a: wb.wallet_subscription())

        add("payer_state",
            "這個帳號能用哪些付款方：own_key（創作者自己的 AppleToken 金鑰，"
            "扣他自己的 AppleToken 額度）與 points（本站點數）。回自帶金鑰的末四碼"
            "與預設付款方，**永遠不含金鑰明文**。報價時可以在 payload 帶 payer 指定；"
            "確認那一趟沿用報價時鎖定的付款方，不能更改。"
            "回應帶 points_only: true 時是網頁版只用點數：每一項都只剩 points，"
            "存金鑰、記付款方會回 403（code points_only），要用自己的金鑰請改用開源桌面版。",
            _obj({}), lambda a: wb.payer_state())

        add("wallet_balance",
            "查**這個站自己的錢包**：使用者付錢給 studio 的餘額。"
            "金額是**字串**（後端是 NUMERIC(18,6)，轉成 JSON 數字會失真），"
            "而且一定要跟著回傳的 currency 一起解讀。"
            "⚠ 跟 get_balance **不是同一筆錢**：那一支是 AppleToken 帳戶的**點數**，"
            "這一支是使用者儲值進來的**錢**。四個欄位名一模一樣，不要相減。"
            "503＝這個部署沒開儲值，409＝這個帳號在本站還沒有身分，兩者都不是故障。",
            _obj({}), lambda a: wb.wallet_balance())

        add("wallet_history",
            "本站錢包的異動明細（加值與消耗合在一條時間軸，新到舊）。"
            "kind 是 grant（加值）或 usage（消耗），amount 是字串、消耗是負數。"
            "points 是同一筆換算成本站點數的字串（跟餘額同一條換算），沒設換算率時是 null。"
            "⚠ 跟 list_usage 不是同一份帳：那一支是 gateway 的扣點明細，"
            "這一支是本站帳本，兩邊的數字不會相等也不該相減。"
            "limit 超過 500 不會出錯，會被**靜默夾**成 500。",
            _obj({"limit": {"type": "integer", "minimum": 1}}),
            lambda a: wb.wallet_history(a.get("limit")))

        add("wallet_options",
            "查儲值方案：幣別、快捷金額、單筆上下限。"
            "**上下限是這個部署設的環境變數，不是固定值**——"
            "要儲值就得先問這一支，不能把金額範圍寫死。"
            "不是 200 就代表這個部署沒開儲值（前端也是這樣 fail closed 的）。"
            "⚠ 那種部署上這三支 wallet 工具**每一次都要等約 12 秒才失敗**："
            "503 在 client 這一層是可重試的狀態，會退避三次。"
            "而 wallet 的 503 只有一個來源（部署沒設定），重試一定得到同樣的答案——"
            "所以先打這一支，不是 200 就別再打另外兩支了。",
            _obj({}), lambda a: wb.wallet_options())

        # ── YouTube 一鍵上架（2026-11-13，youtube_0f9bd1）：唯讀與取消預設就有 ──
        # 連結頻道不開成工具（只收 cookie，要人在瀏覽器對 Google 按同意）。
        add("youtube_status",
            "查 YouTube 連結狀態：有沒有連、頻道名、能不能用播放清單（can_playlists）。"
            "沒連的話請導演在工作台「上架 YouTube」按「連結 YouTube」。",
            _obj({}), lambda a: wb.youtube_status())
        add("youtube_uploads",
            "查上傳佇列：不給 id 回最近 50 件（可用 project_id 篩）；給 id 回那一件。"
            "state：awaiting（自動上架在等匯出完成）／queued／uploading／done（url 是影片連結）／failed／cancelled；"
            "waiting=quota 表示 YouTube 今日配額用完，next_attempt_at（太平洋時間午夜後）會自動續傳。",
            _obj({"id": {"type": "string"}, "project_id": {"type": "string"}}),
            lambda a: wb.youtube_uploads(a.get("id"), a.get("project_id")))
        add("youtube_cancel", "取消一件還沒傳完的上傳（awaiting／queued／uploading）。",
            _obj({"id": {"type": "string"}}, ["id"]), lambda a: wb.youtube_cancel(a["id"]))
        add("youtube_playlists", "列出導演頻道的播放清單（要先在工作台授權播放清單）。",
            _obj({}), lambda a: wb.youtube_playlists())
        add("youtube_auto_get",
            "查專案的自動上架設定（預設關）。開著時，這個專案的匯出一完成就自動排入上傳；單鏡生成不觸發。",
            _obj({"project_id": {"type": "string"}}, ["project_id"]),
            lambda a: wb.youtube_auto(a["project_id"]))

        # ── 投稿包匯出（2026-11-14）：規格、預覽、查詢、下載唯讀；建立掛 --allow-spend ──
        _eps = {"type": "array", "items": {"type": "object", "properties": {
            "kind": {"type": "string", "enum": ["export", "video"]}, "ref": {"type": "string"}},
            "required": ["kind", "ref"]}}
        add("pitch_platforms",
            "各短劇／影音平台的投稿規格（單集長度、集數、比例）與出處；官方查不到的照實標「無法判定」。",
            _obj({}), lambda a: wb.pitch_platforms())
        add("pitch_preview",
            "投稿包預覽（不打包）：每集長度、寬高、比例、有沒有字幕，各平台規格檢查表，以及從生成紀錄帶出的"
            " AI 使用說明。episodes 依集數排序：kind=export（ref=exp_…，匯出成品）或 video（ref=上游 job id，成片存檔）。",
            _obj({"episodes": _eps, "cover_asset": {"type": "string"}}, ["episodes"]),
            lambda a: wb.pitch_preview(a["episodes"], a.get("cover_asset")))
        add("pitch_packages",
            "查投稿包：不給 id 回最近 30 件；給 id 回那一件（state queued／building／done／failed，"
            "done 時有 checks、ai_usage、files）。",
            _obj({"id": {"type": "string"}}), lambda a: wb.pitch_packages(a.get("id")))
        add("pitch_download", "打好的投稿包 zip → 15 分鐘的下載網址（給導演本人）。",
            _obj({"id": {"type": "string"}}, ["id"]), lambda a: wb.pitch_download(a["id"]))

        # ── 會花錢：沒開閘就**不存在** ──────────────────────
        if self.allow_spend:
            # 一句台詞配音（對嘴第二階段 a；開關 STUDIO_VOICE_LINE，預設關）：報價＋確認一次做完，回音檔與秒數
            if gate_on("voice_line"):
                add("voice_line",
                    "替一句台詞配音（報價＋送出一次做完），回 {audio, seconds}——seconds 給 lipsync_shot 的 audio_seconds。"
                    "**會花錢**：本站點數件報價要在 max_points 以內才送；自帶金鑰件扣自己的 AppleToken 額度。"
                    "桌面本機要人核准時回核准卡（quote_id、approval，不是失敗、不要重送），核准後用 submit_approved(approval_id=approval.id) 送出。"
                    "cast=true＋speaker：沒給 voice 時用角色卡的 voice（伺服器 STUDIO_CAST_REFS=blocks 才套）。"
                    "**model 必填**，要寫供應商（provider/name）：沒寫供應商的名稱伺服器會補成 gmi/，那一家目前不能配音，"
                    "送之前就擋（看補完之後實際送出的名稱），錯誤訊息會附一個目錄裡可用的模型。",
                    _obj({"model": {"type": "string"}, "text": {"type": "string"}, "voice": {"type": "string"},
                          "speed": {"type": "number"}, "speaker": {"type": "string"}, "cast": {"type": "boolean"},
                          "max_points": {"type": "number", "exclusiveMinimum": 0}},
                         ["model", "text"]),
                    self._h_voice_line, spends=True)
            # 先配音再生對嘴（自我優化報告 missing_step:sound；開關 STUDIO_TTS_FIRST，預設關）：
            # 配音（mp3）→ 上傳成 asset://（本站音檔網址上游抓不到）→ 秒數 → 定裝圖＋配音報價。只到報價，影片由 video_confirm 送
            # （桌面本機的說明改寫 request_approval → submit_approved；網頁版那句一字不動，tests/test_server_flags.py 守著）
            if gate_on("dub_lipsync_shot"):
                add("dub_lipsync_shot",
                    "先配音、再替對嘴影片報價，一次做完：text 用 tts_model 配音（要 mp3，**會花錢**，同 voice_line 的規則與"
                    " max_points）→ 音檔上傳成 asset:// → 秒數照配音長度無條件進位 → 定裝圖 keyframe＋這段配音當參考報價"
                    "（免費）。回 {stage, audio_ref, seconds, quote}；"
                    + ("stage=quoted 時（桌面本機）用 request_approval(quote_id=quote.quote_id) 取得核准卡，"
                       "人核准或預先授權之後用 submit_approved(approval_id=approval.id) 生成。"
                       if self.local else
                       "stage=quoted 時把 quote 交給 video_confirm 生成。")
                    + "其他 stage 都沒有報影片價：voice_pending（桌面本機配音要人核准：核准後 submit_approved 會回 audio，"
                    "再呼叫一次並帶 audio＝那個 audio.url，不會重配）、upload_failed／need_seconds／too_long"
                    "（配音已經做好、交回 audio 或 audio_ref，帶回來續跑就好，不要重配）。"
                    "已經有配音時帶 audio（asset://、網址或 /api/audio/content?sha=）與 audio_seconds，就不再配音。"
                    "cast=true＋speaker：沒給 voice 用角色卡的 voice、沒給 keyframe 用角色卡的參考圖（STUDIO_CAST_REFS=blocks 才套）。",
                    _obj({"model": {"type": "string"}, "prompt": {"type": "string"}, "keyframe": {"type": "string"},
                          "tts_model": {"type": "string"}, "text": {"type": "string"}, "voice": {"type": "string"},
                          "speed": {"type": "number"}, "speaker": {"type": "string"}, "cast": {"type": "boolean"},
                          "max_points": {"type": "number", "exclusiveMinimum": 0},
                          "audio": {"type": "string"}, "audio_seconds": {"type": "number", "exclusiveMinimum": 0},
                          "resolution": {"type": "string"}, "aspect_ratio": {"type": "string"}},
                         ["model", "prompt"]),
                    self._h_dub_lipsync_shot, spends=True)
            # 投稿包（2026-11-14）：不花錢，但聲明是導演署名的法律陳述——**先問過導演**每一項怎麼勾、
            # 聲明人寫誰；伺服器端 agent_tokens 也把它歸 spend，確認模式下會停在待確認等人核准。
            add("pitch_create",
                "建立投稿包（背景打包成 zip：分集 mp4、字幕、封面、作品資料、AI 使用說明、授權聲明、規格檢查表）。"
                "聲明要導演本人確認：likeness=none（沒有可辨識的真人肖像）或 consented（已取得書面同意，"
                "要寫 likeness_note）；materials_ok 與 ai_disclosure_ok 必須是 true；signer 是聲明人。"
                "language 用語言代碼（zh-Hant、ja、en）。AI 使用說明由伺服器從紀錄帶出，不用填。用 pitch_packages 查進度。",
                _obj({"title": {"type": "string"}, "episodes": _eps, "language": {"type": "string"},
                      "synopsis": {"type": "string"}, "genres": {"type": "array", "items": {"type": "string"}},
                      "cover_asset": {"type": "string"}, "project_id": {"type": "string"},
                      "likeness": {"type": "string", "enum": ["none", "consented"]},
                      "likeness_note": {"type": "string"}, "materials_ok": {"type": "boolean"},
                      "materials_note": {"type": "string"}, "ai_disclosure_ok": {"type": "boolean"},
                      "signer": {"type": "string"}},
                     ["title", "episodes", "language", "likeness", "materials_ok", "ai_disclosure_ok", "signer"]),
                lambda a: wb.pitch_create(a["title"], a["episodes"], a["language"], a["likeness"], a["signer"],
                                          a["materials_ok"], a["ai_disclosure_ok"], a.get("synopsis") or "",
                                          a.get("genres"), a.get("cover_asset"), a.get("project_id"),
                                          a.get("likeness_note") or "", a.get("materials_note") or ""))
            # YouTube 上架寫入面（youtube_0f9bd1）：不花錢，但**對外發布收不回來**，跟花錢同一道閘
            # （伺服器端 agent_tokens 也把這四支歸 spend，確認模式下會停在待確認等人核准）。
            add("youtube_upload",
                "把成片（kind=video，ref=上游 job id）或匯出成品（kind=export，ref=exp_…）上傳到導演自己的 YouTube。"
                "**對外發布**：privacy 預設 private；public／scheduled（要給 publish_at，ISO 8601 含時區、15 分鐘以後）"
                "請先跟導演確認。synthetic（AI 揭露 containsSyntheticMedia）預設 true。回那一件，用 youtube_uploads 查進度。",
                _obj({"kind": {"type": "string", "enum": ["video", "export"]}, "ref": {"type": "string"},
                      "title": {"type": "string"}, "description": {"type": "string"},
                      "tags": {"type": "array", "items": {"type": "string"}},
                      "privacy": {"type": "string", "enum": ["private", "unlisted", "public", "scheduled"]},
                      "publish_at": {"type": "string"}, "playlist_id": {"type": "string"},
                      "synthetic": {"type": "boolean"}, "made_for_kids": {"type": "boolean"},
                      "thumbnail_asset": {"type": "string"}}, ["kind", "ref", "title"]),
                lambda a: wb.youtube_upload(a["kind"], a["ref"], a["title"], a.get("description") or "",
                                            a.get("tags"), a.get("privacy") or "private", a.get("publish_at"),
                                            a.get("playlist_id"), a.get("synthetic", True),
                                            a.get("made_for_kids", False), a.get("thumbnail_asset")))
            add("youtube_retry", "重試一件失敗的上傳。",
                _obj({"id": {"type": "string"}}, ["id"]), lambda a: wb.youtube_retry(a["id"]))
            add("youtube_playlist_create", "在導演頻道建一個播放清單（多集用）。",
                _obj({"title": {"type": "string"},
                      "privacy": {"type": "string", "enum": ["private", "unlisted", "public"]}}, ["title"]),
                lambda a: wb.youtube_playlist_create(a["title"], a.get("privacy") or "private"))
            add("youtube_auto_set",
                "開關專案的自動上架（匯出完成即上傳）。privacy 預設 private；public／scheduled 要 confirm_public=true，"
                "**先問過導演**。scheduled 用 schedule_delay_hours（匯出完成後幾小時公開）。"
                "標題／說明範本可用 {project} {episode} {title} {date}。",
                _obj({"project_id": {"type": "string"}, "enabled": {"type": "boolean"},
                      "privacy": {"type": "string", "enum": ["private", "unlisted", "public", "scheduled"]},
                      "schedule_delay_hours": {"type": "integer", "minimum": 1, "maximum": 720},
                      "confirm_public": {"type": "boolean"}, "playlist_id": {"type": "string"},
                      "synthetic": {"type": "boolean"}, "made_for_kids": {"type": "boolean"},
                      "title_template": {"type": "string"}, "description_template": {"type": "string"},
                      "tags": {"type": "array", "items": {"type": "string"}}}, ["project_id", "enabled"]),
                lambda a: wb.youtube_auto_set(
                    a["project_id"], a["enabled"], a.get("privacy") or "private", a.get("schedule_delay_hours"),
                    a.get("confirm_public", False), a.get("playlist_id"), a.get("synthetic", True),
                    a.get("made_for_kids", False), a.get("title_template"), a.get("description_template"),
                    a.get("tags")))
            # 評分不花錢，但會**改寫上游**那一件的評分（同一件重評會覆蓋），所以跟寫入類放在同一道閘
            # 後面（伺服器端 agent_tokens 也把 POST /api/qc/rate 歸成 spend，2026-11-05 安全審查）。
            # 驗片（d4，2026-11-05 起權杖可用）：打視覺模型，付款方照那一支影片；點數件依上限預扣、照實收結算，
            # 計入權杖每日上限。畫面要自己先取（例如 ffmpeg 取 15%／50%／90% 三格，最長邊 512）。
            add("video_qc",
                "驗一支影片：給 1–4 格畫面（data:image/jpeg;base64,…，同一支影片依時間取）與預期角色，"
                "回 verdict（subjects_ok、colors_ok、defects、overall 1–10）與建議評分。**會花錢**："
                "付款方跟那一支影片一樣，本站點數件照實收扣點（每支約 0.3 點），自帶金鑰件扣自己的 AppleToken 額度。"
                "同一支、同樣畫面重送回同一筆結果，不重扣。"
                "作品是允許切鏡頭的（迷因範本 fields.allow_cuts=true）才帶 allow_cuts=true：切鏡頭不算瑕疵；預設不帶。"
                "桌面本機可以不帶 frames，由本機取 15%／50%／90% 三格；網頁版一定要帶。"
                "要數動物就帶 count（英文物種 → 預期幾隻，例如 {\"dog\": 1, \"cat\": 1}）：數量不對或多了別的動物，"
                "verdict.count_ok=false 並算不合格（實測案例：畫面裡多出一隻同樣的角色）。",
                _obj({"job_id": {"type": "string"},
                      "frames": {"type": "array", "items": {"type": "string"}},
                      "expect": {"type": "array", "items": {"type": "object"}},
                      "allow_cuts": {"type": "boolean"},
                      "count": {"type": "object", "additionalProperties": {"type": "integer", "minimum": 0, "maximum": 9}}},
                     ["job_id"]),
                lambda a: wb.qc(a["job_id"], a.get("frames"), a.get("expect"), a.get("allow_cuts") is True, a.get("count")),
                spends=True)

            add("qc_rate",
                "把一支影片的評分寫回 AppleToken（/v2/ratings；同一件重評會覆蓋）。score 1–5；"
                "tags 例：accurate、character_mismatch、artifacts。評分本身不花錢，金鑰由伺服器照那一件的付款方決定。",
                _obj({"job_id": {"type": "string"}, "score": {"type": "integer"},
                      "tags": {"type": "array", "items": {"type": "string"}}, "comment": {"type": "string"}},
                     ["job_id", "score"]),
                lambda a: wb.qc_rate(a["job_id"], a["score"], a.get("tags"), a.get("comment")), spends=True)

            add("submit_approved",
                "送出一張 approved 的卡片（quote 建的那張；預設報價當下就是 approved，不用等人）。**這一步會扣款。**"
                "只收 approved 的卡；卡片只能送一次；帶 expect_amount 時金額要跟卡片一致，對不上就拒絕。"
                "報價過期會先自動重新報價（付款方不變）；漲價就不送、回 repriced，卡片退回 pending 等使用者重新核准。"
                "被拒或失敗都**不要自動重試**：重做請重新 quote、讓使用者再核准一次。",
                _obj({"approval_id": {"type": "string"}, "expect_amount": {"type": "string"}}, ["approval_id"]),
                lambda a: _submit_approved(wb, a), spends=True)

            add("video_confirm",
                "把一張確認單正式送出。**這一步會扣款。**"
                "只收 quote_id——生成參數在確認單裡已經定死了。",
                _obj({"quote_id": {"type": "string"}}, ["quote_id"]),
                self._h_confirm, spends=True)

            add("image_generate",
                "生成圖片。**送出即扣款，沒有兩階段。**"
                "必須帶 max_points 作為你願意付的上限。",
                _obj({"model": {"type": "string"}, "prompt": {"type": "string"},
                      "size": {"type": "string"},
                      "n": {"type": "integer", "minimum": 1},
                      "max_points": {"type": "number", "exclusiveMinimum": 0}},
                     ["model", "prompt", "max_points"]),
                self._h_image, spends=True)

            add("image_outpaint",
                "改比例只外擴兩邊：把一張圖（asset://ast_… 或 PNG／JPEG data URI）補成 9:16 或 16:9，"
                "只補兩側、中間原圖一個像素不變，產出一份新素材（回 reference 與原圖 from）。"
                "**送出即扣款，沒有兩階段。** 必須帶 max_points 作為你願意付的上限（先估價，超過就不送）。",
                _obj({"source": {"type": "string"},
                      "aspect": {"type": "string", "enum": ["9:16", "16:9"]},
                      "prompt": {"type": "string"},
                      "max_points": {"type": "number", "exclusiveMinimum": 0}},
                     ["source", "aspect", "max_points"]),
                self._h_outpaint, spends=True)

            # AI 產生分鏡（2026-11-14 體檢 t23 M2）：報價→確認，文字模型拆鏡；本站點數件依上限預扣、照實收結算，
            # 計入權杖每日上限。max_points 是你願意付的上限：預扣上限超過它就取消報價、不送。
            add("storyboard_ai",
                "用 AI 把故事拆成 N 鏡（1–12），回 shots[{prompt, seconds, shot_size, camera}]。**會花錢**："
                "本站點數件先依上限預扣、完成照實際用量結算（6 鏡約 0.3 點），失敗或輸出不合法全額退回；"
                "自帶金鑰件扣自己的 AppleToken 額度。必須帶 max_points。",
                _obj({"story": {"type": "string"}, "shots": {"type": "integer", "minimum": 1, "maximum": 12},
                      "style": {"type": "string"}, "video_model": {"type": "string"},
                      "project_id": {"type": "string"}, "director": {"type": "boolean"},
                      "max_points": {"type": "number", "exclusiveMinimum": 0}},
                     ["story", "max_points"]),
                self._h_storyboard_ai, spends=True)

            add("shots_confirm",
                "把 storyboard_quote 的確認單**逐張**送出（每一張都是一次 video_confirm）。**這一步會扣款。**"
                "只收 quote_id 清單；確認模式下每一張都會變成待人核准。回每一張的結果，失敗的不重送。",
                _obj({"quote_ids": {"type": "array", "minItems": 1, "maxItems": 12,
                                    "items": {"type": "string"}}}, ["quote_ids"]),
                self._h_shots_confirm, spends=True)

            add("character_angles",
                "角色多角度參考圖：每一個角度各自一次 image_generate（文生圖，只靠提示詞描述同一個角色，"
                "不拿前一張當參考，所以長相不保證一致，生好要自己看過）。沒帶 angles 預設 front、side、back、three-quarter"
                "（正面／側面／背面／四分之三）；另外可選 close-up、full-body。"
                + ("桌面本機：不估價、不扣本站點數，每一張只建一張核准卡（回 quote_id 與 approval，不是失敗、不要重送），"
                   "人核准或預先授權之後用 submit_approved(approval_id=approval.id) 送出；錢由核准卡的上限把關。"
                   "max_points_each 仍然必填，但本機不拿它擋。"
                   if self.local else
                   "**會扣款**，每一張都要在 max_points_each 以內（先估價，超過就不送）：某一張超過就停在那一張，"
                   "後面的角度不送、也不會出現在回傳裡；其他錯誤記在那一張、繼續下一張。開了確認模式時那一張回 pending_id（待人核准）。")
                + "這支只回每個角度的圖片網址（urls），不存角色庫、也不放進素材庫。要當 video_quote／quote 的 input_references，"
                "先用 asset_upload 拿 asset://（[{type: image, url: asset://ast_…, role: reference_image}]）；"
                "要給送件時的 cast=true 用，另外把它寫進角色庫。",
                _obj({"model": {"type": "string"}, "name": {"type": "string"},
                      "description": {"type": "string"},
                      "angles": {"type": "array", "minItems": 1, "maxItems": 6,
                                 "items": {"type": "string", "enum": ["front", "side", "back", "three-quarter",
                                                                      "close-up", "full-body"]}},
                      "size": {"type": "string"},
                      "max_points_each": {"type": "number", "exclusiveMinimum": 0}},
                     ["model", "name", "description", "max_points_each"]),
                self._h_character_angles, spends=True)

            add("audio_confirm",
                "把配音（kind=tts）或配樂（kind=music）的報價正式送出。**這一步會扣款。**"
                "只收 quote_id——參數在報價時已經定死了。",
                _obj({"quote_id": {"type": "string"},
                      "kind": {"type": "string", "enum": ["tts", "music"]}},
                     ["quote_id", "kind"]),
                self._h_audio_confirm, spends=True)

            add("post_process",
                "對一支已完成的影片套用音軌風格。必須帶 max_points。",
                _obj({"job_id": {"type": "string"},
                      "audio_style": {"type": "string",
                                      "enum": list(AUDIO_STYLES)},
                      "intensity": {"type": "integer", "minimum": 1,
                                    "maximum": 5},
                      "max_points": {"type": "number", "exclusiveMinimum": 0}},
                     ["job_id", "audio_style", "max_points"]),
                self._h_post_process, spends=True)

        # ── 會刪東西：沒開閘就**不存在** ────────────────────
        if self.allow_delete:
            add("project_delete",
                "刪掉一個專案分組。**分組沒了，但裡面的作品都還在**——"
                "這一支不會刪任何成品，也不是清理成品的手段。"
                "刪掉之後救不回來：要復原得重新建立並逐件加回去。",
                _obj({"project_id": {"type": "string"}}, ["project_id"]),
                lambda a: wb.project_delete(a["project_id"]))

            add("asset_delete",
                "把一個素材從素材庫刪掉。**救不回來。**"
                "⚠ 它可能正被別的作品當參考素材引用——這一支不會檢查，"
                "也沒有任何東西會告訴你哪些作品用到它。"
                "先用 list_assets 看清楚再刪。",
                _obj({"asset_id": {"type": "string"}}, ["asset_id"]),
                lambda a: wb.asset_delete(a["asset_id"]))

            add("store_delete",
                "刪掉一個 KV 的鍵。**救不回來。**"
                "鍵本來就不存在也回 ok（deleted 會是 false）——"
                "那不是錯誤，「本來就沒有」跟「刪掉了」對呼叫端是同一件事。"
                "工作台自己在用的鍵（%s）刪掉會讓使用者的分鏡／角色卡／畫布"
                "在下次重整時消失。"
                % "、".join(UI_OWNED_STORE_KEYS),
                _obj({"key": {"type": "string"}}, ["key"]),
                lambda a: wb.store_delete(a["key"]))

        # ── 會登出：**自己一道閘** ──────────────────────────
        #
        # 為什麼不併進 --allow-delete：爆炸半徑不一樣。
        # 2026-11-03 切割之後這顆 cookie 是本站的 `studio_session`，登出只結束
        # **這一個** session（不再連主站一起殺）。但後果仍然往外：
        #
        #   1. 這個 MCP server 自己接下來每一支工具都 401——**包含還沒取件的
        #      影片**。花了錢、工作在跑、然後拿不回來。
        #   2. 如果這顆 session 是從使用者的瀏覽器複製來的，那個分頁也一起失效，
        #      而他沒有按任何東西。
        #
        # 它仍然有一個真的用途，所以不是「永遠不給」：借用來的帳號用完要還。
        if self.allow_logout:
            add("session_logout",
                "結束登入。**這會結束這顆 session 本身，不只是這個工具的連線。**"
                "按下去之後：這個 server 接下來每一支工具都會 401（還沒取件的"
                "影片也拿不回來了）；這顆 session 若是從瀏覽器複製來的，那個工作台"
                "分頁也會一起被登出。"
                "只有在「借用的帳號用完要還」這種情況下才用它，"
                "而且要放在所有取件動作**之後**。",
                _obj({}), lambda a: wb.logout())

        # ── 會產生付款：**自己一道閘** ──────────────────────
        if self.allow_topup:
            add("wallet_topup_intent",
                "建立一張 Stripe 付款頁，回 checkout_url。"
                "**這一趟不會扣任何卡**——卡號不經過這個網域，"
                "要有人用瀏覽器打開那個網址、自己輸入付款資訊，錢才會動。"
                "但它**確實在外部產生了東西**：一個真的 Stripe checkout session "
                "與一列 payments，所以它不是唯讀的。"
                "金額的合法範圍是這個部署設的，**先用 wallet_options 問**，不要寫死。"
                "入帳靠 webhook，可能比付完款晚幾秒——付完之後用 wallet_balance 確認。",
                _obj({"amount": {"type": ["number", "string"]}}, ["amount"]),
                lambda a: wb.wallet_intent(a["amount"]))

            add("wallet_subscribe",
                "建立一張**月度訂閱**的 Stripe 付款頁，回 checkout_url。"
                "跟 wallet_topup_intent 同一道閘、同一個性質（這一趟不扣卡，"
                "但確實在外部建立了一個真的 Stripe session）。"
                "**差別是後果更重：付款完成之後每個月會自動扣款**，直到使用者"
                "自己取消——一次性儲值不會。所以要按之前先用 wallet_subscription "
                "確認他還沒有訂閱，並且讓使用者知道這是週期性扣款。"
                "已經在訂閱中時服務端回 409，不會建出第二張單。",
                _obj({}), lambda a: wb.wallet_subscribe())

        # ── Agent 協作（2026-11-03，計畫 cli-mcp-agent a4／a5／a10）──────────
        #
        # 這幾支不打上游、不花錢：都是「請工作台那一側做一件事」或「問人核准了沒」。
        # 放進剪輯軌、裁切、匯出**由開著的工作台執行**（它收到動態就照做），
        # 所以人看得到、也隨時可以在畫面上改回來——Agent 不直接改畫布的存檔
        # （那幾個鍵是工作台自己的，見 UI_OWNED_STORE_KEYS）。
        add("agent_pending_status",
            "查一張待確認（確認模式下花錢的請求）的狀態：pending／approved／rejected／expired／failed，"
            "approved 時 result 裡就是送件的結果（job id 等）。人在工作台按核准之前一直是 pending。",
            _obj({"pending_id": {"type": "string"}}, ["pending_id"]),
            lambda a: wb.agent_pending(a["pending_id"]))
        add("timeline_place",
            "請開著的工作台把幾支作品放進下排剪輯軌（照順序接在最後）。"
            "工作台沒開時會等到下次打開才放。回這一筆動態的 id。",
            _obj({"job_ids": {"type": "array", "items": {"type": "string"}, "minItems": 1, "maxItems": 50}},
                 ["job_ids"]),
            lambda a: wb.agent_activity("timeline_place", ref=a["job_ids"][0], action="place",
                                        args={"job_ids": a["job_ids"]},
                                        note="放進剪輯軌：%d 支" % len(a["job_ids"])))
        add("timeline_trim",
            "請工作台裁切剪輯軌上某一支的入點／出點（秒）。只改剪輯軌，不動原片。",
            _obj({"job_id": {"type": "string"}, "in_seconds": {"type": "number", "minimum": 0},
                  "out_seconds": {"type": "number", "minimum": 0}}, ["job_id"]),
            lambda a: wb.agent_activity("timeline_trim", ref=a["job_id"], action="trim",
                                        args={k: a[k] for k in ("job_id", "in_seconds", "out_seconds") if k in a},
                                        note="裁切 %s" % a["job_id"]))
        if gate_on("timeline_apply"):
            # 剪輯指令（plan ai_6883c4 第 2 項，STUDIO_TIMELINE_OPS）：一次送一整串，工作台照順序套、人看得到也改得回來。
            # 驗證在伺服器（auto_edit.check_ops，網頁與桌面同一支）；這裡只擋形狀
            add("timeline_apply",
                "請開著的工作台照一串剪輯指令排時間軸（不花錢）。時間一律是整條時間軸的秒數。指令：\n"
                "add_shot {uid, in?, out?}：照順序排上 V1（uid 是作品 id；已在 V1 的整格搬過來，不在的補一格）\n"
                "add_text {start, end, text}：一句字幕（掛在那個時間點的那一段底下）\n"
                "add_sfx {id, at, lane?}：一支音效（音效庫要開著；lane 是 A1／A2）\n"
                "trim {index, in, out}：裁切 V1 第 index 段（0 起，in／out 是原片秒數）\n"
                "move {from, to}：把 V1 第 from 段搬到第 to 段\n"
                "工作台沒開時會等到下次打開才套。回這一筆動態的 id。",
                _obj({"ops": {"type": "array", "minItems": 1, "maxItems": 2000,
                              "items": {"type": "object", "required": ["op"],
                                        "properties": {"op": {"type": "string", "enum": list(TIMELINE_OPS)}}}}},
                     ["ops"]),
                lambda a: wb.agent_activity("timeline_apply", args={"ops": a["ops"]},
                                            note="剪輯指令：%d 條" % len(a["ops"])))
        # ── 匯出狀態與下載、精準改分鏡（遠端 MCP 補缺口，11-21）──
        add("export_status",
            "查一次匯出的狀態（export_id＝exp_…）：state 是 staging／processing／done／failed，done 時有長度與大小。免費。",
            _obj({"export_id": {"type": "string"}}, ["export_id"]),
            lambda a: wb.export_status(a["export_id"]))
        add("export_download",
            "拿匯出好的成片下載網址（export_id＝exp_…）：回 {url, srt_url?, expires_in}，預簽網址 15 分鐘內有效；"
            "還沒匯出完成回 409。免費。",
            _obj({"export_id": {"type": "string"}}, ["export_id"]),
            lambda a: wb.export_download(a["export_id"]))
        add("shot_edit",
            "精準改作品分鏡的一鏡（prompt 或 seconds），**不整份覆蓋**。先用 work_get 讀分鏡，把讀到的這一鏡 prompt 原樣放進 expect；"
            "這一鏡在你讀過之後被人或別的 Agent 改過就回 409 conflict（current 是它現在的樣子），什麼都不寫——照 current 重新決定再改。"
            "shot＝1 起算的第幾鏡或 sid。免費。",
            _obj({"project_id": {"type": "string"}, "shot": {"type": ["integer", "string"]}, "expect": {"type": "string"},
                  "prompt": {"type": "string"}, "seconds": {"type": ["number", "null"]}}, ["project_id", "shot", "expect"]),
            lambda a: _shot_conflict(lambda: wb.shot_edit(a["project_id"], a["shot"], a["expect"], a.get("prompt"), a.get("seconds"),
                                                         set_seconds="seconds" in a)))
        add("shot_move",
            "把作品分鏡的一鏡搬到第 to 鏡（1 起算），**不整份覆蓋**。expect_order＝你用 work_get 讀到的每一鏡 sid（照順序）；"
            "順序在你讀過之後變了就回 409 conflict（current.order 是現在的順序），什麼都不搬。免費。",
            _obj({"project_id": {"type": "string"}, "shot": {"type": ["integer", "string"]}, "to": {"type": "integer", "minimum": 1},
                  "expect_order": {"type": "array", "items": {"type": "string"}}}, ["project_id", "shot", "to", "expect_order"]),
            lambda a: _shot_conflict(lambda: wb.shot_move(a["project_id"], a["shot"], a["to"], a["expect_order"])))
        if gate_on("project_tx"):
            add("project_tx",
                "改 KV 或分鏡前後的還原點（交易式還原）。op：checkpoint＝把 keys（KV 鍵）或 project_id（那部作品的分鏡）"
                "現在的樣子記成 label 這個還原點；rollback＝把 label 那個還原點寫回去（寫回本身也能再 undo）；"
                "undo＝把 key 退回上 steps 個版本（預設 1，可以連退）；list＝列還原點，給 key 時也列它的版本。"
                "開著時每次覆蓋或刪除 KV 前都會自動留一份舊版本（每個鍵 10 份）。大改之前先 checkpoint。免費。",
                _obj({"op": {"type": "string", "enum": ["checkpoint", "rollback", "undo", "list"]},
                      "label": {"type": "string"}, "keys": {"type": "array", "items": {"type": "string"}, "maxItems": 32},
                      "project_id": {"type": "string"}, "key": {"type": "string"},
                      "steps": {"type": "integer", "minimum": 1, "maximum": 10}}, ["op"]),
                lambda a: wb.agent_tx(dict(a)))
        if gate_on("scene_spec"):
            add("scene_spec",
                "寫 3D 預演的場景描述檔或鏡頭描述檔之前先讀：回規格（JSON Schema）。topic：index（目錄、上限、最小範例，預設）、"
                "scene、shots、camera（運鏡 id 與預演做不到的）、props（道具與佈景的預設尺寸）。"
                "給 check＝描述檔時改成用送出時同一份驗證先驗一次，回 ok 或帶位置的錯誤。只算不寫、免費。",
                _obj({"topic": {"type": "string", "enum": ["index", "scene", "shots", "camera", "props"]},
                      "check": {"type": "object"}}),
                lambda a: wb.scene_spec(a.get("topic"), a.get("check")))
        if gate_on("previs_build"):
            add("previs_build",
                "一次建好 3D 預演場景：給 desc＝場景描述檔（規格先用 scene_spec 拿），會驗、排攝影機路徑、查碰撞與出畫，"
                "回 scene 與 warnings（哪兩樣東西在幾秒重疊、誰出畫）。給 save＝這一鏡的預演鍵（previs-<專案>-<鏡頭 id>）就存進去，"
                "預演編輯器打開那一鏡就看得到。回應有 rev 時，下次改完再建可以給 since＝那個 rev，只回改過的物件（delta）。"
                "要平面圖或立面圖時給 views（floor_plan、elevation；多鏡頭要整場分鏡板給 board），不給就不附圖、回應比較小。不花錢。",
                _obj({"desc": {"type": "object"}, "save": {"type": "string"}, "since": {"type": "string"},
                      "views": {"type": "array", "items": {"type": "string", "enum": ["floor_plan", "elevation", "board"]}}}, ["desc"]),
                lambda a: wb.previs_build(a.get("desc"), a.get("save"), a.get("since"), a.get("views")))
        add("export_request",
            "請導演匯出剪輯軌成 mp4。**Agent 不直接送匯出**：工作台會打開匯出面板、列出授權警告"
            "（第三方素材、沒標可商用的），由人看過再按送出（r2-13）。回這一筆動態的 id。",
            _obj({"title": {"type": "string"}}),
            lambda a: wb.agent_activity("export_request", action="export",
                                        args={"title": a.get("title") or ""},
                                        note="請導演匯出：%s" % (a.get("title") or "剪輯軌")))
        # ── 導演工作流（2026-11-03，cli-mcp-agent a7）────────────────────
        #
        # 對應 AI 導演的流程：分鏡 → 角色多角度 → 預演 → 逐鏡生成 → 剪輯 → 匯出。
        # **高階工具只是把低階工具串起來**：每一鏡仍然各自 video_quote（鎖付款方）、
        # 各自 video_confirm（伺服器端的 scope、確認模式、每日上限、payload 歸屬照走），
        # 沒有任何一支繞過單件的那條路。花錢的兩支掛在 --allow-spend／spend scope 底下。
        add("director_plan",
            "**先呼叫這一支**：回導演工作流的步驟、每一步用哪支工具，以及工作台現在的狀態"
            "（分鏡草稿、角色卡、剪輯軌有幾段）。唯讀、免費。",
            _obj({}), self._h_director_plan)
        add("storyboard_quote",
            "**免費**替整份分鏡逐鏡報價（每一鏡一張確認單、鎖定付款方）：給 shots=[{prompt, seconds?, model?}]，"
            "回每一鏡的 quote_id 與點數，以及合計。不建工作、不扣款。"
            "把合計告訴使用者，再交給 shots_confirm。最多 12 鏡。",
            _obj({"model": {"type": "string"},
                  "shots": {"type": "array", "minItems": 1, "maxItems": 12, "items": _obj(
                      {"prompt": {"type": "string"}, "seconds": {"type": "integer"},
                       "model": {"type": "string"}, "resolution": {"type": "string"},
                       "aspect_ratio": {"type": "string"}}, ["prompt"])},
                  "resolution": {"type": "string"}, "aspect_ratio": {"type": "string"}},
                 ["model", "shots"]),
            self._h_storyboard_quote)
        add("estimate",
            "**免費**估價（不鎖付款方、不建確認單）：給一組生成參數，回點數與秒數。"
            "要送件仍然要 video_quote → video_confirm。",
            _obj({"model": {"type": "string"}, "prompt": {"type": "string"},
                  "seconds": {"type": "integer"}, "resolution": {"type": "string"},
                  "size": {"type": "string"}, "n": {"type": "integer"}}, ["model"]),
            lambda a: wb.estimate(dict(a)))
        if self.local:
            self._add_dirctl_tools(add)
        return tools

    # ── handlers ──────────────────────────────────────────
    def _h_capabilities(self, a):
        """兩支端點合成一個答案。

        **不要用 try/except 把錯誤吞掉。** 這是一支診斷工具——它自己失敗的時候
        講不出話，就等於把「我問不到」偽裝成「這個功能沒有」。所以失敗的那一欄
        回一句錯誤字串，另一欄照樣回答。
        """
        out = {}
        try:
            out["assets_supported"] = bool(self.wb.assets_support().get("supported"))
        except Exception as e:                                  # noqa: BLE001
            out["assets_supported"] = None
            out["assets_error"] = str(e)
        try:
            out["ffmpeg_on_server"] = bool(self.wb.ffmpeg().get("available"))
        except Exception as e:                                  # noqa: BLE001
            out["ffmpeg_on_server"] = None
            out["ffmpeg_error"] = str(e)
        if out.get("assets_supported") is False:
            # supported 只看部署設定（studio_admin 的 /api/assets/support：
            # GATEWAY_BASE 有設且啟用每租戶憑證），跟帳號的上游金鑰無關。
            out["hint"] = ("assets_supported 是 false：這個部署沒有接上 gateway"
                           "（或沒啟用每租戶憑證），是平台端的設定，不是你的描述或帳號設定造成的。"
                           "估價與送件走同一個 gateway，多半也不能用——請聯絡我們。")
        if out.get("ffmpeg_on_server"):
            out["ffmpeg_note"] = ("伺服器上有 ffmpeg，但**合併影片這件事仍然做不到**："
                                  "/api/concat 回 501，合併邏輯不在這個部署裡。"
                                  "這一欄現在唯一的意思是「那支執行檔存在」。")
        if out.get("ffmpeg_on_server") is not None and _web_concat_on() and not self.local:
            out["ffmpeg_note"] = "合併影片不看這一欄：網頁版的合併成一部用 video_concat（在雲端接，不用伺服器的 ffmpeg）。"
        return out

    def _h_asset_upload(self, a):
        """path 與 url 二選一。**兩個都給或都不給都是錯誤，不要自己挑一個。**"""
        path, url = a.get("path"), a.get("url")
        if bool(path) == bool(url):
            return {"error": "asset_upload 要給 path 或 url **其中一個**："
                             "path 是這台機器上的檔案，url 是讓平台自己去抓的網址。"
                             "%s" % ("兩個都給了，我不會替你挑。" if path
                                     else "一個都沒給。")}
        if url:
            return self.wb.asset_upload(url, name=a.get("name"), type=a.get("type"), tags=a.get("tags"))
        f = Path(path)
        if not f.is_file():
            return {"error": "讀不到檔案：%s（要的是這台機器上的路徑，"
                             "不是工作台裡的素材 id）" % path}
        blob = f.read_bytes()
        mime = mimetypes.guess_type(str(f))[0] or "application/octet-stream"
        if a.get("direct"):
            return self.wb.asset_upload_direct(blob, mime, name=a.get("name") or f.name, tags=a.get("tags"))
        source = "data:%s;base64,%s" % (mime, base64.b64encode(blob).decode())
        # 大小由 api.py 的 _check_body 擋（BODY_LIMIT_ASSETS）——**不要在這裡
        # 再抄一份數字**，那會變成兩個會漂的上限。
        return self.wb.asset_upload(source, name=a.get("name") or f.name,
                                    type=a.get("type"), tags=a.get("tags"))

    def _h_store_put(self, a):
        """工作台自己在用的鍵要 --allow-delete 才寫得進去。

        ⚠ 擋在**送出之前**。擋下來時「沒有寫進去任何東西」必須是真的，
        跟 `_charge` 同一個形狀。
        """
        key = a["key"]
        if ui_owned_key(key) and not self.allow_delete:
            return {"error": "`%s` 是工作台前端自己在用的鍵，覆蓋它會直接改掉"
                             "使用者畫面上的東西（分鏡／角色卡／作品清單／參數組／"
                             "畫布），而且沒有版本可以退回去。"
                             "⚠ 更糟的一種：即使開了閘寫進去了，**多數情況下它會"
                             "靜默消失**——工作台的 saveAll() 是 900ms debounce 而"
                             "/api/store 是整包覆寫不是合併，所以使用者只要拖曳"
                             "任何一個節點，你寫的整包就被蓋回去，而且沒有任何訊號。"
                             "（2026-09-11 由工作台那條線獨立驗過。）"
                             "要覆蓋請開 --allow-delete。**沒有寫進去任何東西。**"
                             "（工作台自己在用的鍵：%s）"
                             % (key, "、".join(UI_OWNED_STORE_KEYS))}
        return self.wb.store_put(key, a["value"])

    def _h_wait(self, a):
        t = min(int(a.get("timeout_seconds") or MAX_WAIT_SECONDS), MAX_WAIT_SECONDS)
        r = poll_video(self.wb, a["job_id"], timeout=t)
        if r.timed_out:
            return {"status": "still_processing", "job_id": a["job_id"],
                    "hint": STILL_RUNNING_HINT}
        return r.data

    def _h_pp_wait(self, a):
        t = min(int(a.get("timeout_seconds") or MAX_WAIT_SECONDS), MAX_WAIT_SECONDS)
        # poll_post_process 的上限是**次數**不是時間（跟工作台前端一致），
        # 所以這裡把秒數換算成次數，再夾在它自己的上限之內。
        tries = max(1, min(PP_POLL_MAX_TRIES, int(t / PP_POLL_SLOW) + 1))
        r = poll_post_process(self.wb, a["pp_id"], max_tries=tries)
        if r.timed_out:
            return {"status": "still_processing", "pp_id": a["pp_id"],
                    "hint": STILL_RUNNING_HINT}
        return r.data

    def _dl_path(self, name):
        """下載的寫入位置：檔名只取最後一段，而且一定要在下載目錄裡（不收 ../ 與絕對路徑）。
        在打網路之前就驗：壞的檔名不該先花一趟下載。"""
        if not isinstance(name, str) or not name or Path(name).name != name or name in (".", ".."):
            raise ValueError("filename 只能是檔名，不能帶路徑：%r" % (name,))
        path = (self.download_dir / name).resolve()
        if not path.is_relative_to(self.download_dir.resolve()):
            raise ValueError("filename 會寫到下載目錄外面：%r" % name)
        return path

    def _h_pp_fetch(self, a):
        path = self._dl_path(a.get("filename") or "%s.mp4" % a["pp_id"])
        blob = self.wb.post_process_content(a["pp_id"])
        self.download_dir.mkdir(parents=True, exist_ok=True)
        path.write_bytes(blob)
        return {"path": str(path), "bytes": len(blob),
                "sha256": hashlib.sha256(blob).hexdigest()}

    def _h_asset_fetch(self, a):
        path = self._dl_path(a.get("filename") or a["asset_id"])
        blob = self.wb.asset_content(a["asset_id"])
        self.download_dir.mkdir(parents=True, exist_ok=True)
        path.write_bytes(blob)
        return {"path": str(path), "bytes": len(blob),
                "sha256": hashlib.sha256(blob).hexdigest()}

    def _h_fetch(self, a):
        path = self._dl_path(a.get("filename") or "%s.mp4" % a["job_id"])
        blob = self.wb.download(a["job_id"])
        self.download_dir.mkdir(parents=True, exist_ok=True)
        path.write_bytes(blob)
        return {"path": str(path), "bytes": len(blob),
                "sha256": hashlib.sha256(blob).hexdigest()}

    def _price_of(self, quote_id):
        """這張確認單要花幾點。不知道就回 UNKNOWN_COST，**不要回 0**。"""
        return self._quoted.get(quote_id, UNKNOWN_COST)

    def _pipeline_dry(self, a):
        """後製積木的預覽：有 snapshot 就照它（加上 pipeline），否則照作品（project_id＋job_id）。"""
        wb = self.wb
        if isinstance(a.get("snapshot"), dict):
            snap = dict(a["snapshot"])
            if a.get("pipeline") is not None:
                snap["pipeline"] = a["pipeline"]
            return wb.pipeline_preview(snap)
        if not (a.get("project_id") and a.get("job_id")):
            raise ValueError("要給 snapshot，或 project_id＋job_id")
        return wb.work_export(a["project_id"], a["job_id"], a.get("overrides"), a.get("pipeline"), dry_run=True)

    def _h_status(self, a):
        out = {}
        jid = a.get("job_id")
        if a.get("approval_id"):
            card = self.wb.approval_get(a["approval_id"])
            out["approval"] = card
            jid = jid or (card.get("job_id") if isinstance(card, dict) else None)
        if jid:
            st = self.wb.job_status(jid)
            out["job"] = st
            s = str((st or {}).get("status") or "").lower() if isinstance(st, dict) else ""
            out["state"] = "failed" if s == "failed" else "done" if s in ("completed", "succeeded", "done") else "processing"
        elif not out:
            return {"error": "給 approval_id 或 job_id"}
        else:
            out["state"] = (out["approval"] or {}).get("status")
        return out

    def _h_result(self, a):
        if a.get("export_id"):
            st = self.wb.export_status(a["export_id"])
            state = (st or {}).get("state") if isinstance(st, dict) else None
            if state == "done":
                return {"state": "done", "path": st.get("path"), "duration": st.get("duration"), "export": st}
            if state == "failed":
                return {"state": "failed", "error": st.get("error"), "export": st}
            return {"state": state or "processing", "still_processing": True, "export": st}
        jid = a.get("job_id")
        if not jid and a.get("approval_id"):
            card = self.wb.approval_get(a["approval_id"])
            jid = card.get("job_id") if isinstance(card, dict) else None
            if not jid:
                return {"state": (card or {}).get("status"), "still_processing": True,
                        "note": "這張卡還沒送出或還沒拿到工作 id"}
        if not jid:
            return {"error": "給 job_id 或 approval_id"}
        st = self.wb.job_status(jid)
        s = str((st or {}).get("status") or "").lower() if isinstance(st, dict) else ""
        if s == "failed":
            return {"state": "failed", "job": st}
        if s not in ("completed", "succeeded", "done"):
            return {"state": "processing", "still_processing": True, "job": st}
        if self.local:
            return dict(self.wb.local_result(jid), state="done")
        base = getattr(self.session, "public_url", None) or self.session.base_url
        return {"state": "done", "url": "%s/api/download?id=%s" % (base, jid),
                "auth": "GET 這個網址時帶同一把權杖：Authorization: Bearer <你的權杖>"}

    # ── 對話即介面（桌面本機才有、STUDIO_UI_V2_CHAT 開了才有；docs/ui-v2.md 第 11 節 B）──
    #    打本機 /api/local/chat。都不花錢；卡片只是在對話裡打開一個既有元件，核准卡照舊要人按核准
    def _add_chat_tools(self, add):
        wb = self.wb
        if gate_on("chat_post"):
            add("chat_post",
                "在 App 的對話區對使用者說話：text 是要說的話，card 可以夾一張能操作的卡（{component, args?}）。"
                "component 只收 ui_actions_list 的元件表裡 mount=inline 的 id（stage 主線目前這一步、agent_run 拍片進度、"
                "film_preview 交片預覽、approvals 核准卡）；args 是平的小物件（短字串、數字、布林）。不收 CSS、網址、程式碼。"
                "要花錢的事照舊走 quote → request_approval → 人核准 → submit_approved；放一張 approvals 卡只是讓人在對話裡看得到、按得到。"
                "text 與 card 至少給一個。免費。",
                _obj({"text": {"type": "string"},
                      "card": {"type": "object", "properties": {"component": {"type": "string"}, "args": {"type": "object"}},
                               "required": ["component"], "additionalProperties": False}}),
                lambda a: wb.chat_post({k: a[k] for k in ("text", "card") if k in a}))
        if gate_on("chat_inbox"):
            add("chat_inbox",
                "讀使用者在 App 對話區說的話（舊到新）。after＝上次讀到的最後一則 id（回應的 last_id），只回比它新的；"
                "不給就回最近的。all=true 連自己（Agent）說過的也一起回。免費。",
                _obj({"after": {"type": "integer"}, "all": {"type": "boolean"}, "limit": {"type": "integer"}}),
                lambda a: wb.chat_get(a.get("after") or 0, None if a.get("all") else "human", a.get("limit")))

    # ── 用對話建立供應商模組（桌面本機才有、STUDIO_PROVIDER_MODULES 開了才有；plan api_fe38d0 P3）──
    #    打本機 /api/local/providers。直接執行、不做核准卡；會花錢的只有 provider_probe 的試打，只靠單件上限擋
    def _add_provider_tools(self, add):
        wb = self.wb

        def call(body):
            try:
                return wb.providers_post(body)
            except ApiError as e:
                out = {"error": str(e)}
                for k in ("errors", "need_setting"):
                    if isinstance(e.payload, dict) and e.payload.get(k):
                        out[k] = e.payload[k]
                return out
        if not gate_on("provider_draft"):
            return
        add("provider_draft",
            "把一份供應商模組（宣告式 JSON，格式 iamdirector.provider/1：base、allow_hosts、auth、models、ops 的 submit／poll／fetch、errors）"
            "存成草稿。伺服器先過 schema、網域白名單（只准 https、不准 IP 與私有位址）與金鑰掃描；"
            "本機供應商（ComfyUI 這類，local=true，只准 127.0.0.1／localhost）要使用者先到設定打開「允許連本機生成工具」，"
            "沒開時回 need_setting——**要明確告訴使用者去設定打開那一列、重新開啟 App**，不要自己換別的做法；"
            "沒過回 errors 逐條列出，照著改再送。模組裡**不准放金鑰**，auth.format 只寫 {key} 佔位。"
            "過了回模組卡（網域、認證方式、模型、送件形狀）；key_set=false 時請使用者在模組卡上輸入金鑰（不要叫他貼在對話裡）。免費。",
            _obj({"module": {"type": "object"}}, ["module"]),
            lambda a: call({"op": "draft", "module": a["module"]}))
        add("provider_probe",
            "試打一家草稿：驗金鑰（免費）→ dry-run（組出真正的送件請求、不送，金鑰只留末四碼）→ "
            "試打：選模型清單裡最便宜的那個、參數取最小，報價在單件上限內（使用者沒設就是 1 美元）才**真的送一件**、"
            "用使用者自己的金鑰付費，背景跑完送件→輪詢→取回；報不出價、超過上限、或這家已經真送 3 次，就只做 dry-run 並說原因。"
            "同一版草稿只真送一次，再叫一次只回結果（trial.state：running／done／failed／skipped）。"
            "**回應的 spent_line 要原樣告訴使用者**（這次試打花了多少）。失敗就照 verify／dry_run／trial 的錯誤改草稿再 provider_draft，最多 3 輪。",
            _obj({"id": {"type": "string"}}, ["id"]),
            lambda a: call({"op": "probe", "id": a["id"]}), spends=True)
        add("provider_save",
            "把 provider_probe 通過（金鑰驗證與 dry-run 都過）的那一版草稿存成正式模組（存檔前再掃一次金鑰）。"
            "存好之後這家就能填金鑰、出現在付款方狀態；金鑰對得上之後，它的模型會出現在模型目錄（ref 以模組 id 開頭），"
            "送件時 model 填那個 ref 就送到這一家、用它自己的金鑰（不會改用 AppleToken 的金鑰）。"
            "報不出美元價、或超過單件上限（providers/limits.json，沒設是 1 美元）都不送。這一步免費。",
            _obj({"id": {"type": "string"}}, ["id"]),
            lambda a: call({"op": "save", "id": a["id"]}))
        add("provider_export",
            "匯出一家存好的供應商模組給別人用：回模組 JSON 原樣（不含金鑰——輸出前再掃一次；也不含單件上限、金鑰綁定這些個人設定）。免費。",
            _obj({"id": {"type": "string"}}, ["id"]),
            lambda a: call({"op": "export", "id": a["id"]}))
        add("provider_import",
            "匯入別人分享的供應商模組 JSON：伺服器重跑 schema、網域白名單（不准私有位址）與金鑰掃描，過了存成**草稿**（預設停用，不會出現在模型目錄）。"
            "**回應的 hosts_line（這個模組會連到哪些網域）要原樣告訴使用者**；之後請使用者在模組卡上輸入金鑰，再 provider_probe → provider_save 才啟用。"
            "同 id 已經有模組而且綁了金鑰會回 409、不覆蓋：要改 id（模型 ref 的前綴一起改）再匯入，或照實告訴使用者。免費。",
            _obj({"module": {"type": "object"}}, ["module"]),
            lambda a: call({"op": "import", "module": a["module"]}))
        if not gate_on("provider_comfyui"):              # 本機工具還要「允許連本機生成工具」（STUDIO_PROVIDER_LOCAL）
            return
        add("provider_comfyui",
            "ComfyUI 現成範例：把使用者自己的 ComfyUI 工作流接成一家供應商（只連這台電腦 127.0.0.1，不用金鑰、不花錢）。"
            "workflow 是 ComfyUI 用「Export (API)」存出來的 **API 格式** JSON（{節點 id: {class_type, inputs}}）；"
            "map 指定哪個節點的哪個欄位對應 prompt（必填）、image（參考圖，填 ComfyUI input 資料夾裡的檔名）、seconds、seed，"
            "寫成「節點 id.欄位」，例如 {\"prompt\": \"6.text\", \"seed\": \"3.seed\"}；沒給的欄位送件時保留工作流原本的值。"
            "port 是 ComfyUI 的連接埠（預設 8188）。只改 port 或 map 時可以不帶 workflow（沿用草稿裡那一份）。"
            "過了存成草稿、預設停用；**回應的 hosts_line 與 license_note 要原樣告訴使用者**（開源模型授權各家不同，商用前要先確認）。"
            "接著 provider_probe 試打（真的送一件到本機 ComfyUI），trial.state＝done 才能 provider_save 啟用；"
            "失敗時照 trial.error 的說明告訴使用者（ComfyUI 沒開、缺模型、缺節點、顯存不足、佇列等太久）。",
            _obj({"workflow": {"type": "object"}, "map": {"type": "object"}, "port": {"type": "integer"},
                  "modality": {"type": "string", "enum": ["image", "video"]}, "id": {"type": "string"}}, []),
            lambda a: call(dict({k: a[k] for k in ("workflow", "map", "port", "modality", "id") if k in a}, op="comfyui")))

    # ── 介面 MCP 工具組（桌面本機才有；filming-agent m2-adaptive-ui，使用者 11-20 15:50「用MCP做控制撰寫介面」）──
    #    打本機 /api/local/ui-desc（ui_profiles 開關關著回 501）。Agent 的工作稿叫 draft；都不花錢。
    def _add_ui_tools(self, add):
        wb = self._ui_wb()
        s = lambda v: {"type": "string"} if v is None else v          # noqa: E731
        add("ui_actions_list",
            "列出介面上可以擺的積木：動作（action、按鈕文字、會不會花錢）、項目種類（text／step／button）、上限、"
            "prefs 能設的鍵，以及 ui_edit 能用的 op。先看這個再組介面。免費。",
            _obj({}), lambda a: self._ui_catalog())
        add("ui_get",
            "讀介面描述檔。沒給 name：目前正在用的那份（desc、prefs）、所有 profile（誰存的、何時）、"
            "「允許 Agent 直接套用介面」開了沒。給 name：讀那一份（含文字預覽）。免費。",
            _obj({"name": s(None)}), self._h_ui_get)
        add("ui_compose",
            "用訪談的 8 題答案組出起點（answers 可以只給一部分，缺的用預設補、notes 會寫），存成工作稿（預設 name=draft）。"
            "題目：genre（meme／short／long／ad／other）、steps（script／storyboard／cast／generate／select／post／sound／publish）、"
            "budget、previs、agent（true／false）、publish（youtube／pitch／none）、density（simple／standard／pro）、lang（zh-TW／en）。免費。",
            _obj({"answers": {"type": "object"}, "name": s(None), "title": s(None)}),
            lambda a: wb.ui_desc_post({"op": "save", "name": a.get("name") or "draft", "answers": a.get("answers") or {},
                                       **({"title": a["title"]} if a.get("title") else {})}))
        add("ui_edit",
            "細部編輯一份介面（預設 draft）：ops 照順序套用，每一步都過驗證器，任何一步不合法就整批不套用（回 op_index）。"
            "op：add_panel {id,title,items,at?}、remove_panel {panel}、add_item {panel,item,at?}、remove_item {panel,index|action}、"
            "move {panel,to}／{panel,item,to,to_panel?}、rename {name}／{panel,title}／{panel,item,label}、set_pref {key,value}；"
            "版面（桌面版）：set_layout {panel,dock?,size?,collapsible?,collapsed?}（dock＝left／right／bottom／float、size＝s／m／l）、"
            "set_main {split,slots}（split＝single／two／three，slots 數量要等於欄數、第一欄是 {component:'stage'}；能放的元件看 ui_actions_list 的 layout）。"
            "版面的 op 會把 v1 描述檔升成 v2（回應帶 upgraded）。免費。",
            _obj({"ops": {"type": "array", "items": {"type": "object"}}, "name": s(None)}, ["ops"]), self._h_ui_edit)
        add("ui_preview",
            "一份介面的文字預覽（由上往下：面板 → 按鈕，花錢的標出來，最後是偏好）。截圖要等 e2e（還沒開放）。免費。",
            _obj({"name": s(None)}),
            lambda a: self._ui_preview(a.get("name") or "draft"))
        add("ui_save",
            "把工作稿（from，預設 draft）存成一份正式的介面（name）；或直接給一份完整的描述檔（desc，可以是 version 2，"
            "帶 layout／theme／flow，格式見 docs/ui-v2.md），伺服器照同一個驗證器整份驗過才存。記成 Agent 存的。免費。",
            _obj({"name": s(None), "from": s(None), "desc": {"type": "object"}}, ["name"]),
            lambda a: wb.ui_desc_post({"op": "save", "name": a["name"], "desc": a["desc"]}) if isinstance(a.get("desc"), dict)
            else wb.ui_desc_post({"op": "copy", "name": a["name"], "from": a.get("from") or "draft"}))
        add("ui_apply",
            "套用一份介面：直接生效（描述檔面板開著時 5 秒內重畫），不需要使用者另外允許。套用前會自動存一份上一版的快照，"
            "所以隨時可以 ui_undo 還原、ui_reset 回預設。免費。",
            _obj({"name": s(None)}, ["name"]),
            lambda a: wb.ui_desc_post({"op": "activate", "name": a["name"]}))
        add("ui_reset",
            "回預設框架（清掉自訂的介面與偏好）。使用者說「回預設」「回原本的樣子」就用這個；之後可以 ui_undo 回到剛才那一版。免費。",
            _obj({}), lambda a: wb.ui_desc_post({"op": "reset"}))
        add("ui_undo",
            "還原到上一版介面（每次套用、回預設、還原之前都會留快照；連按兩次就回到原本那一版）。免費。",
            _obj({}), lambda a: wb.ui_desc_post({"op": "undo"}))
        add("ui_onboarding_status",
            "使用者是不是還沒建自己的介面（第一次進導演台要先「打造你的介面」）。needed=true 時請主動開始對話："
            "問他想怎麼拍、常用哪些步驟，用 ui_compose／ui_edit／ui_apply 建好。他也可以在畫面上按「先用預設框架」跳過。免費。",
            _obj({}), lambda a: wb.ui_desc_get(onboarding=True))

    # ── Filming Agent 主迴圈（桌面本機才有；docs/agent-executor.md 第 3 節，照核心架構：不走 HMAC、錢照直送與上限）──
    def _add_agent_tools(self, add):
        wb = self.wb
        S = {"type": "string"}
        plan_props = {"request": S, "input": {"type": "object"}, "storyboard": {"type": "array", "items": {"type": "object"}},
                      "cast": {"type": "array"}, "budget": {"type": "object"}, "model": S, "caps": {"type": "object"},
                      "has_cast_refs": {"type": "boolean"}, "max_retakes": {"type": "integer", "minimum": 0, "maximum": 5},
                      "target_seconds": {"type": "number"}}
        add("agent_plan",
            "Filming Agent 只規劃、不花錢：一句需求（request）＋分鏡（storyboard，可省；或 input＝腳本／鏡頭表）→ 每一鏡的計畫、"
            "接縫、總秒數、預算（totals）、要先問人的缺口（must_ask／controls_gaps）。要開拍再用 agent_run。",
            _obj(plan_props, ["request"]), lambda a: wb.agent_plan(dict(a)))
        add("agent_run",
            "Filming Agent 主迴圈。action=start：開拍（request＋model，可帶 storyboard／input／budget／project_id）→ run id；"
            "action=step：往下跑一步（Agent 自己看片的話帶 event={type:'checked', reports:[品管報告]}）；action=get：讀整份狀態；action=list：最近的 run（新的在前，最多 20 筆），找回「目前那一次」用。"
            "錢照既有規則：Agent 直送開著就在上限內直接送，超過上限或沒有預先授權就停下來（ask），等人處理後用 agent_answer 續跑。"
            "Agent 不能自己改上限。",
            _obj(dict(plan_props, action={"type": "string", "enum": ["start", "step", "get", "list"]}, run=S,
                      event={"type": "object"}, project_id=S, resolution=S, aspect_ratio=S), ["action"]),
            self._h_agent_run, spends=True)
        add("agent_answer",
            "回覆主迴圈的提問（動作是 ask 時）：decision＝resume（人處理好了，例如在 App 裡核准了卡）／stop（停）／"
            "accept_best（重做用完了，挑最好的那支）；或 controls＝{storyboard, cast} 補好分鏡的缺口（controls_gap）。"
            "不收 approve／raise：放行與改上限只有人在 App 裡能做。",
            _obj({"run": S, "decision": {"type": "string", "enum": ["resume", "stop", "accept_best"]},
                  "controls": {"type": "object"}}, ["run"]), self._h_agent_answer, spends=True)
        add("agent_film_preview",
            "交片預覽（不花錢）：這一次拍片每一鏡有哪些版本（versions：第幾版、品管、狀態、能不能播）、哪一版是定稿、誰挑的"
            "（picked_by：agent／human），以及每一鏡定稿依序接好的成片（film.path＝這台電腦上的檔案；本機 ffmpeg 接）。"
            "有一鏡還沒定稿就不接（missing 列出鏡號）。人在 App 的「Agent 拍片進度」面板上看得到同一份。",
            _obj({"run": S}, ["run"]), lambda a: wb.agent_film(a["run"]))
        add("agent_pick",
            "替人挑一鏡的定稿（不花錢）：take 要是 agent_film_preview 列出的這一次拍片、這一鏡的版本。直接生效，記成 Agent 挑的"
            "（面板上寫「Agent 挑的」）；原本的定稿自動取消。挑錯了人可以在面板上再挑回來。回挑完之後的交片預覽（成片照新定稿重接）。",
            _obj({"run": S, "shot_key": S, "take": S}, ["run", "shot_key", "take"]), self._h_agent_pick)
        add("work_run",
            "一條龍：從一部作品一路拍到成片（報價 → 送件 → 等片 → 品管 → 交片），就是 Filming Agent 主迴圈的便利入口。"
            "開拍給 project_id（範本作品的模型、解析度、送件設定照範本；一般作品要給 model）；續跑給 run（自己看片的話帶 "
            "event={type:'checked', reports}；回覆提問帶 decision＝resume／stop／accept_best）。每次呼叫往下跑幾步就回："
            "phase（done／running／needs_check／waiting_human／failed）、reason、next（下一步怎麼做，例如要人核准哪張卡：approve_url）；"
            "done 時附交片預覽。錢照既有規則（核准卡、預先授權、Agent 直送和上限），Agent 改不了上限。",
            _obj({"project_id": S, "model": S, "run": S, "event": {"type": "object"},
                  "decision": {"type": "string", "enum": ["resume", "stop", "accept_best"]}}),
            lambda a: wb.work_run(dict(a)), spends=True)

    def _h_agent_run(self, a):
        act = a.get("action")
        if act == "list":
            return self.wb.agent_runs()
        if act == "get":
            if not a.get("run"):
                return {"error": "get 要帶 run"}
            return self.wb.agent_get(a["run"])
        if act == "step":
            if not a.get("run"):
                return {"error": "step 要帶 run"}
            return self.wb.agent_step({"run": a["run"], **({"event": a["event"]} if a.get("event") is not None else {})})
        if act == "start":
            body = {k: v for k, v in a.items() if k not in ("action", "run", "event")}
            return self.wb.agent_start(body)
        return {"error": "action 只能是 start／step／get／list"}

    def _h_agent_answer(self, a):
        if (a.get("decision") is None) == (a.get("controls") is None):
            return {"error": "decision 與 controls 要給其中一個"}
        if a.get("decision") is not None:                # approve／raise 由伺服器拒收（cards gate：放行與改上限只有人在 App 裡）
            return self.wb.agent_step({"run": a["run"], "decision": a["decision"]})
        c = a["controls"] if isinstance(a["controls"], dict) else {}
        return self.wb.agent_step({"run": a["run"], "event": dict({"type": "controls"},
                                   **{k: c[k] for k in ("storyboard", "cast") if k in c})})

    def _h_agent_pick(self, a):
        """只准挑這一次拍片、這一鏡的版本：別的 take id（別的作品、別次拍的、別鏡的）一律不送。"""
        cur = self.wb.agent_film(a["run"])
        shot = next((s for s in cur.get("shots") or [] if s.get("key") == a["shot_key"]), None)
        if shot is None:
            return {"error": "這一次拍片沒有 %s 這一鏡" % a["shot_key"]}
        v = next((x for x in shot.get("versions") or [] if x.get("take") == a["take"]), None)
        if v is None:
            return {"error": "%s 不是這一次拍片 %s 的版本（先用 agent_film_preview 看清單）" % (a["take"], a["shot_key"])}
        if not v.get("src"):
            return {"error": "這一版沒有生成好的片（%s），不能當定稿" % v.get("status")}
        self.wb.take_pick(a["take"])
        return dict(self.wb.agent_film(a["run"]), picked={"shot_key": a["shot_key"], "take": a["take"], "by": "agent"},
                    undo="挑錯了：人在 App 的「Agent 拍片進度」面板上按「用這一版當定稿」就改回來")

    # ── 網頁版的 Filming Agent 主迴圈（功能對齊 ④A，plan agent_b38981；只在 remote 分支、開關開著才加）──
    #    打 /api/agent/run/*；名字跟桌面本機那 6 支一樣，說明換成網頁的（沒有核准卡、沒有本機檔案）。
    #    錢：伺服器用這把權杖回環送件，權杖範圍、每日點數上限、使用者的單支／每日硬上限都照舊判；超過就停下來，Agent 改不了上限。
    def _add_web_chat_tools(self):
        wb = self.wb

        def add(name, desc, schema, handler):
            self._tools[name] = Tool(name, desc, schema, handler, False)
        add("chat_post",
            "在工作台的對話區對使用者說話：text 是要說的話，card 可以夾一張能操作的卡（{component, args?}）。"
            "component 只收網頁有的卡（目前是 stage：主線目前這一步）；args 是平的小物件（短字串、數字、布林）。"
            "不收 CSS、網址、程式碼。text 與 card 至少給一個。免費。",
            _obj({"text": {"type": "string"},
                  "card": {"type": "object", "properties": {"component": {"type": "string"}, "args": {"type": "object"}},
                           "required": ["component"], "additionalProperties": False}}),
            lambda a: wb.web_chat_post({k: a[k] for k in ("text", "card") if k in a}))
        add("chat_inbox",
            "讀使用者在工作台對話區說的話（舊到新）。after＝上次讀到的最後一則 id（回應的 last_id），只回比它新的；"
            "不給就回最近的。all=true 連自己（Agent）說過的也一起回。免費。",
            _obj({"after": {"type": "integer"}, "all": {"type": "boolean"}, "limit": {"type": "integer"}}),
            lambda a: wb.web_chat_get(a.get("after") or 0, None if a.get("all") else "human", a.get("limit")))

    def _add_web_agent_tools(self):
        wb = self.wb
        S = {"type": "string"}

        def add(name, desc, schema, handler, spends=False):
            self._tools[name] = Tool(name, desc, schema, handler, spends)

        plan_props = {"request": S, "input": {"type": "object"}, "storyboard": {"type": "array", "items": {"type": "object"}},
                      "cast": {"type": "array"}, "budget": {"type": "object"}, "model": S, "caps": {"type": "object"},
                      "has_cast_refs": {"type": "boolean"}, "max_retakes": {"type": "integer", "minimum": 0, "maximum": 5},
                      "target_seconds": {"type": "number"}}
        add("agent_plan",
            "Filming Agent 只規劃、不花錢：一句需求（request）＋分鏡（storyboard，可省；或 input＝腳本／鏡頭表）→ 每一鏡的計畫、"
            "接縫、總秒數、預算（totals）、要先問人的缺口（must_ask／controls_gaps）。要開拍再用 agent_run。",
            _obj(plan_props, ["request"]), lambda a: wb.web_agent_plan(dict(a)))
        add("agent_film_preview",
            "交片預覽（不花錢）：這一次拍片每一鏡有哪些版本（versions：第幾版、品管、狀態、下載網址）、哪一版是定稿、誰挑的"
            "（picked_by：agent／human）。有一鏡還沒定稿時 missing 列出鏡號。要接成一部用 video_concat（開著才有）。",
            _obj({"run": S}, ["run"]), lambda a: wb.web_agent_film(a["run"]))
        add("agent_pick",
            "替人挑一鏡的定稿（不花錢）：take 要是 agent_film_preview 列出的這一次拍片、這一鏡的版本。直接生效，記成 Agent 挑的；"
            "原本的定稿自動取消。挑錯了人可以在工作台再挑回來。回挑完之後的交片預覽。",
            _obj({"run": S, "shot_key": S, "take": S}, ["run", "shot_key", "take"]), self._h_web_agent_pick)
        if not self.allow_spend:
            return
        add("agent_run",
            "Filming Agent 主迴圈。action=start：開拍（request＋model，可帶 storyboard／input／budget／project_id；沒帶 project_id "
            "會自動建一部作品）→ run id；action=step：往下跑一步（自己看片的話帶 event={type:'checked', reports:[品管報告]}）；"
            "action=get：讀整份狀態；action=list：最近的 run（新的在前，最多 20 筆）。"
            "錢：直接送出，只有使用者設的單支／每日上限、權杖的每日點數上限與點數餘額會擋；擋下時停下來（ask），detail 是原因——"
            "照原話告訴使用者，他調好之後用 agent_answer 續跑。你改不了上限。",
            _obj(dict(plan_props, action={"type": "string", "enum": ["start", "step", "get", "list"]}, run=S,
                      event={"type": "object"}, project_id=S, resolution=S, aspect_ratio=S), ["action"]),
            self._h_web_agent_run, spends=True)
        add("agent_answer",
            "回覆主迴圈的提問（動作是 ask 時）：decision＝resume（使用者處理好了，例如調高上限或加了點數）／stop（停）／"
            "accept_best（重做用完了，挑最好的那支）；或 controls＝{storyboard, cast} 補好分鏡的缺口（controls_gap）。",
            _obj({"run": S, "decision": {"type": "string", "enum": ["resume", "stop", "accept_best"]},
                  "controls": {"type": "object"}}, ["run"]), self._h_web_agent_answer, spends=True)
        add("work_run",
            "一條龍：從一部作品一路拍到交片（報價 → 送件 → 等片 → 品管 → 定稿），就是 Filming Agent 主迴圈的便利入口。"
            "開拍給 project_id（範本作品的模型、解析度、送件設定照範本；一般作品要給 model）；續跑給 run（自己看片的話帶 "
            "event={type:'checked', reports}；回覆提問帶 decision＝resume／stop／accept_best）。每次呼叫往下跑幾步就回："
            "phase（done／running／needs_check／waiting_human／failed）、reason、next（下一步怎麼做）、detail（被擋下的原因）；"
            "done 時附交片預覽。錢：直接送出，只有使用者設的上限、權杖每日上限與點數餘額會擋（超過就停下來說明），你改不了上限。",
            _obj({"project_id": S, "model": S, "run": S, "event": {"type": "object"},
                  "decision": {"type": "string", "enum": ["resume", "stop", "accept_best"]}}),
            lambda a: wb.web_agent_work(dict(a)), spends=True)

    def _h_web_agent_run(self, a):
        act = a.get("action")
        if act == "list":
            return self.wb.web_agent_runs()
        if act in ("get", "step") and not a.get("run"):
            return {"error": "%s 要帶 run" % act}
        if act == "get":
            return self.wb.web_agent_get(a["run"])
        if act == "step":
            return self.wb.web_agent_step({"run": a["run"], **({"event": a["event"]} if a.get("event") is not None else {})})
        if act == "start":
            return self.wb.web_agent_start({k: v for k, v in a.items() if k not in ("action", "run", "event")})
        return {"error": "action 只能是 start／step／get／list"}

    def _h_web_agent_answer(self, a):
        if (a.get("decision") is None) == (a.get("controls") is None):
            return {"error": "decision 與 controls 要給其中一個"}
        if a.get("decision") is not None:
            return self.wb.web_agent_step({"run": a["run"], "decision": a["decision"]})
        c = a["controls"] if isinstance(a["controls"], dict) else {}
        return self.wb.web_agent_step({"run": a["run"], "event": dict({"type": "controls"},
                                       **{k: c[k] for k in ("storyboard", "cast") if k in c})})

    def _h_web_agent_pick(self, a):
        """只准挑這一次拍片、這一鏡、已經生成好的版本（同桌面 _h_agent_pick 的檢查）。"""
        cur = self.wb.web_agent_film(a["run"])
        shot = next((s for s in cur.get("shots") or [] if s.get("key") == a["shot_key"]), None)
        if shot is None:
            return {"error": "這一次拍片沒有 %s 這一鏡" % a["shot_key"]}
        v = next((x for x in shot.get("versions") or [] if x.get("take") == a["take"]), None)
        if v is None:
            return {"error": "%s 不是這一次拍片 %s 的版本（先用 agent_film_preview 看清單）" % (a["take"], a["shot_key"])}
        if not v.get("src"):
            return {"error": "這一版沒有生成好的片（%s），不能當定稿" % v.get("status")}
        self.wb.take_pick(a["take"])
        return dict(self.wb.web_agent_film(a["run"]), picked={"shot_key": a["shot_key"], "take": a["take"], "by": "agent"})

    # ── 桌面本機才有、不花錢的兩支（docs/human-only-actions.md b1、b6）──
    def _add_local_media_tools(self, add):
        wb = self.wb
        add("video_concat",
            "把幾支拍好的片（job id，照順序，2–30 支）接成一支，用這台電腦的 ffmpeg，**不花錢**。回 path（這台電腦上的檔案）"
            "與 lossless（規格一致時無損直接接）。要接「這一次拍片的定稿」用 agent_film_preview 比較方便。",
            _obj({"jobs": {"type": "array", "items": {"type": "string"}, "minItems": 2, "maxItems": 30},
                  "name": {"type": "string"}, "mute_model_audio": {"type": "boolean"}}, ["jobs"]),
            lambda a: wb.concat(a["jobs"], a.get("name"), a.get("mute_model_audio")))
        add("agent_settings",
            "讀這台 App 的各個開關現在是什麼（主迴圈、Agent 直送、自動驗片、首幀接力、Agent 範圍、匯出引擎、接片引擎、介面描述檔）。"
            "只能讀；切換只有使用者本人在 App 的設定頁「Agent」區塊裡做（打不開的功能就請他去那裡打開）。免費。",
            _obj({}), self._h_agent_settings)

    def _h_agent_settings(self, _a):
        out = {}
        for name in self.wb.LOCAL_SWITCHES:
            try:
                out[name] = self.wb.local_switch(name)
            except Exception as e:                       # noqa: BLE001 —— 舊版後端沒有某一支：那一項記原因，其他照列
                out[name] = {"error": str(e)[:200]}
        return {"switches": out, "how_to_change": "只有使用者本人能切：請他打開 App 的設定頁，在「Agent」區塊或「匯出引擎」那一格改。"}

    def _ui_wb(self):
        """介面描述檔打哪一支：本機 /api/local/ui-desc（self.wb）；網頁版開了 STUDIO_WEB_UI_MCP 時是 /api/agent/ui-desc。"""
        return getattr(self, "_web_ui", None) or self.wb

    def _ui_catalog(self):
        return self._ui_wb().ui_desc_get(catalog=True)      # 伺服器那份（filming.ui_edit.actions_catalog＋訪談題目）是權威，不抄

    def _h_ui_get(self, a):
        if a.get("name"):
            return self._ui_wb().ui_desc_get(name=a["name"])
        lst = self._ui_wb().ui_desc_get()
        out = {"profiles": lst.get("items"), "active": lst.get("active"), "can_undo": lst.get("can_undo")}
        if lst.get("active"):
            rec = self._ui_wb().ui_desc_get(name=lst["active"])
            out.update(desc=rec.get("desc"), prefs=rec.get("prefs"), preview=rec.get("preview"))
        else:
            out["preview"] = "（預設框架：沒有自訂面板）"
        return out

    def _h_ui_edit(self, a):
        try:
            return self._ui_wb().ui_desc_post({"op": "edit", "name": a.get("name") or "draft", "ops": a["ops"]})
        except ApiError as e:
            p = e.payload if isinstance(e.payload, dict) else {}
            if "op_index" in p:
                return {"error": p.get("error"), "op_index": p["op_index"], "unchanged": True}
            raise

    def _ui_preview(self, name):
        rec = self._ui_wb().ui_desc_get(name=name)
        return {"name": name, "text": rec.get("preview"), "screenshot": None,
                "note": "截圖要起瀏覽器，等 e2e 的 A／B 決定後才開放；文字預覽就是面板由上往下的樣子"}

    def _h_quote(self, a):
        sheet = self.wb.request_confirmation(dict(a))
        if not is_confirmation(sheet):
            # 帳戶沒開確認模式：工作已經被建立、錢已經花了。**要講出來。**
            jid = sheet.get("id") if isinstance(sheet, dict) else None
            if jid:
                self.ledger.record_job(jid, "video", self.session,
                                  {"via": "no-confirmation"})
                self.ledger.record_spend("video", self.session, ref=jid)
            # **錢已經花了，而且金額我們看不到。** 不標記的話，接下來每一次
            # 扣款都會以為自己還在上限之內——那比沒有上限更糟，
            # 因為畫面上還顯示著一個數字。
            self._spent_unknown = True
            return {"warning": "平台沒有回確認單——工作已經被直接建立，"
                               "這一趟就扣款了。要讓它先出確認單，"
                               "請在後台為這個帳戶開啟確認模式。",
                    "job": sheet}
        qid = sheet.get("quote_id")
        if qid is not None:
            pts = (sheet.get("estimate") or {}).get("points")
            # 拿不到就存 None——存 0 等於把「不知道」講成「免費」。
            self._quoted[qid] = pts if isinstance(pts, (int, float)) else None
        return sheet

    def _h_video_edit(self, a):
        """先 quote_only 拿價格與上限，過 session 的支出閘（照上限算，最壞情況），再帶 quoted_points 送出——
        伺服器那一次重新報價若超過這個上限就不送。"""
        a = dict(a)
        if a.get("quote_only"):
            return self.wb.video_edit(a)
        q = self.wb.video_edit(dict(a, quote_only=True))
        if not isinstance(q, dict) or q.get("error") or q.get("cap_points") is None:
            return q
        self._charge(float(q["cap_points"]), "video_edit")
        r = self.wb.video_edit(dict(a, quoted_points=q["points"]))
        if isinstance(r, dict) and r.get("id"):
            self.ledger.record_job(r["id"], "video", self.session, {"via": "video_edit"})
            self.ledger.record_spend("video", self.session, ref=r["id"])
        return r

    def _h_confirm(self, a):
        # 支出閘要在送出之前——擋下來時「沒有送出任何請求」必須是真的。
        # 金額來自出單那一趟記下來的數字；沒有的話 _price_of 回 UNKNOWN_COST，
        # 而 _charge 對它是拒絕不是放行。
        self._charge(self._price_of(a["quote_id"]), "video_confirm")
        data = self.wb.confirm(a["quote_id"])
        jid = data.get("id") if isinstance(data, dict) else None
        if jid:
            self.ledger.record_job(jid, "video", self.session,
                              {"quote_id": a["quote_id"], "via": "mcp"})
        self.ledger.record_spend("video", self.session, quote_id=a["quote_id"], ref=jid)
        return data

    _ANGLE_TEXT = {"front": "front view", "side": "side profile view", "back": "back view",
                   "three-quarter": "three-quarter view", "close-up": "close-up portrait",
                   "full-body": "full-body view"}

    def _h_director_plan(self, a):
        state = {}
        try:
            vals = (self.wb.store_get_many(["shots", "characters", "canvas"]) or {}).get("values") or {}
            shots, chars, canvas = vals.get("shots"), vals.get("characters"), vals.get("canvas")
            state = {"shots": len(shots) if isinstance(shots, list) else 0,
                     "characters": len(chars) if isinstance(chars, list) else 0,
                     "timeline_clips": len((canvas or {}).get("clips") or []) if isinstance(canvas, dict) else 0}
        except Exception as e:                                  # noqa: BLE001
            state = {"error": "讀不到工作台狀態：%s" % e}
        steps = [
            ("1 分鏡", "把劇本拆成鏡頭：parse_shots（或自己寫好 shots），想讓人在工作台看到就 store_put shots"),
            ("2 角色", "角色多角度參考圖：character_angles（扣款）→ asset_upload 放進素材庫"),
            ("3 預演", "3D 預演在工作台的編輯器裡做（store_get previs-* 讀得到存檔）；運鏡寫進每一鏡的 prompt"),
            ("4 報價", "storyboard_quote（免費）→ 把合計點數告訴使用者"),
            ("5 生成", "shots_confirm（扣款；確認模式下等人核准，用 agent_pending_status 查）→ video_wait"),
            ("6 剪輯", "timeline_place 依序放進剪輯軌 → timeline_trim 修入出點；人在工作台可以直接接手重抽"),
            ("7 匯出", "export_request：工作台打開匯出面板，授權警告由人看過再按匯出"),
        ]
        return {"state": state, "steps": [{"step": k, "how": v} for k, v in steps],
                "rules": ["花錢的每一步先報價、把金額告訴使用者",
                          "付款方在報價那一刻鎖定，確認時不能改",
                          "pending_confirmation 不是失敗，不要重送"]}

    # ── 導演控制與 3D 機位（dirctl-mcp，桌面本機才有；使用者 16:08 核心架構：Agent 經 MCP 直接寫、不走允許，
    #    安全網是回預設與還原）。都不花錢；算法都在伺服器（filming/dir_controls、camera_rigs），這裡不抄 ──
    def _add_dirctl_tools(self, add, web=False):
        wb = self._dc_wb()
        add("dirctl_catalog",
            "導演控制的選項表：運鏡 id（30 種，含中文與冷門標記）、速度、六欄（lens／style／color／light／location／sound）、"
            "景別、角度、走位（x：left／center／right，depth：front／mid／back，facing）、對準角色的機位與景別、各欄上限，"
            "以及 shot_dirctl_set 的 dc 欄位。先看這個再填。免費。",
            _obj({}), lambda a: wb.dir_controls_get(full=True))
        add("dirctl_compose",
            "導演控制描述檔（dir_controls version 1：{version:1, prompt, camera:{move,speed,direction,end,size,angle,allow_cuts,rig}, "
            "blocking:[{name, at:{x,depth}, facing, to, action}], performance:[{name, notes:[…]}], lens…sound}）→ "
            "送件時組出來的完整提示詞與 warnings。只預覽、不送件。免費。",
            _obj({"desc": {"type": "object"}}, ["desc"]), lambda a: wb.dir_controls_preview(a["desc"]))
        add("previs_rig",
            "3D 預演的對準角色機位：spec＝{rig: ots|two_shot, over/at（過肩：越過 over 看 at；反打＝兩個對調）或 a/b（雙人）, "
            "size（ots：cu／mcu／ms；two_shot：ms／ws）, t（取第幾秒的站位）, side（front／back）}。"
            "場景給 scene（previs v1 物件）或 scene_key（store 裡 previs- 開頭的鍵）。回固定機位 cam 與 notes；只算不寫。免費。",
            _obj({"spec": {"type": "object"}, "scene": {"type": "object"}, "scene_key": {"type": "string"}}, ["spec"]),
            self._h_previs_rig)
        add("shot_dirctl_set",
            "寫一部作品某一鏡的導演控制（dc）：直接生效、不需要使用者允許；送件時這一鏡有 dc 就帶（跟畫面開關無關），"
            "開著的導演台幾秒內自動重讀這一格。dc 欄位：move、speed、direction、end、allow_cuts、lens、style、color、light、"
            "location、sound、blocking[{name,x,depth,facing,tox,todepth,action}]、perf[{name,notes}]（見 dirctl_catalog）。"
            "安全網：dc=null 清掉（回預設）；undo=true 換回上一版（每次寫入前都留一份）。shot 是第幾鏡（1 起算）或 sid。免費。",
            _obj({"project_id": {"type": "string"}, "shot": {"type": ["integer", "string"]},
                  "dc": {"type": ["object", "null"]}, "undo": {"type": "boolean"}}, ["project_id", "shot"]),
            self._h_shot_dirctl)
        if web or gate_on("previs_blocking_sync"):        # 網頁版（④D）跟著 STUDIO_WEB_DIRCTL_MCP 一起開
            add("previs_blocking_sync",
                "場面調度：把某一鏡的 3D 預演裡人偶擺在哪（左中右、前中後、面向、走到哪）換算成這一鏡導演控制的 blocking。"
                "換算規則跟畫面上「放進動作來源」同一份。預設只回草稿（blocking、notes、合併後的 dc、原本的 prev）；"
                "apply=true 才寫入（走 shot_dirctl_set 同一條：留上一版，undo=true 退回）。同名角色的 action 留著，預演裡沒有的角色原樣留著。"
                "t＝取第幾秒的站位（預設 0）。這一鏡沒有預演場景回 404。免費。",
                _obj({"project_id": {"type": "string"}, "shot": {"type": ["integer", "string"]},
                      "t": {"type": "number"}, "apply": {"type": "boolean"}}, ["project_id", "shot"]),
                self._h_previs_blocking_sync)

    def _dc_wb(self):
        """導演控制打哪一支：桌面本機的 /api/dir-controls*、/api/works/shot-*（self.wb）；網頁版開了 STUDIO_WEB_DIRCTL_MCP 時是 /api/agent/dirctl/*。"""
        return getattr(self, "_web_dc", None) or self.wb

    def _h_previs_rig(self, a):
        scene = a.get("scene")
        if scene is None:
            key = a.get("scene_key") or ""
            if not key.startswith("previs"):
                raise ValidationError("要給 scene，或 scene_key（previs- 開頭的 store 鍵）")
            scene = self._dc_wb().store_get(key).get("value")
            if not isinstance(scene, dict):
                raise ValidationError("store 裡沒有這個預演場景：%s" % key)
        return self._dc_wb().previs_rig(scene, a["spec"])

    def _h_previs_blocking_sync(self, a):
        body = {"project_id": a["project_id"], "shot": a["shot"]}
        if a.get("t") is not None:
            body["t"] = a["t"]
        r = self._dc_wb().work_shot_blocking(body)
        if a.get("apply") is not True:
            return dict(r, applied=False)
        if r.get("error") or not r.get("dc"):
            return dict(r, applied=False)
        w = self._dc_wb().work_shot_dirctl({"project_id": a["project_id"], "shot": a["shot"], "dc": r["dc"]})
        return dict(r, applied=True, written=w)

    def _h_shot_dirctl(self, a):
        body = {"project_id": a["project_id"], "shot": a["shot"]}
        if a.get("undo") is True:
            body["undo"] = True
        elif "dc" in a:
            body["dc"] = a["dc"]
        else:
            raise ValidationError("要給 dc（物件，或 null＝清掉），或 undo: true")
        return self._dc_wb().work_shot_dirctl(body)

    def _h_storyboard_quote(self, a):
        out, total, unknown = [], 0.0, False
        for i, sh in enumerate(a["shots"]):
            body = {k: v for k, v in sh.items() if v not in (None, "")}
            body.setdefault("model", a["model"])
            for k in ("resolution", "aspect_ratio"):
                if a.get(k) and k not in body:
                    body[k] = a[k]
            model_caps.with_res_default(body)                 # 這一鏡跟整體都沒給 resolution、照解析度計價：補 720p
            try:
                sheet = self._h_quote(body)
            except Exception as e:                              # noqa: BLE001
                out.append({"shot": i + 1, "error": str(e)})
                continue
            if "warning" in sheet:          # 平台沒回確認單、直接建了工作：停下來，不要再往下報
                out.append({"shot": i + 1, **sheet})
                return {"shots": out, "stopped": "平台沒有回確認單，已直接建立工作；後面幾鏡沒有送"}
            pts = sheet.get("charge_points") or (sheet.get("estimate") or {}).get("points")
            try:
                total += float(pts)
            except (TypeError, ValueError):
                unknown = True
            out.append({"shot": i + 1, "quote_id": sheet.get("quote_id"), "points": pts,
                        "payer": sheet.get("payer"), "model": body["model"],
                        "seconds": (sheet.get("resolved") or {}).get("seconds", body.get("seconds"))})
        return {"shots": out, "total_points": None if unknown else round(total, 2),
                "next": "把合計告訴使用者，同意後 shots_confirm(quote_ids)"}

    def _h_shots_confirm(self, a):
        res = []
        for qid in a["quote_ids"]:
            try:
                res.append({"quote_id": qid, **(self._h_confirm({"quote_id": qid}) or {})})
            except SpendBlocked as e:
                res.append({"quote_id": qid, "error": str(e)})
                break                       # 本機上限擋下：後面的一定也超過
            except Exception as e:                              # noqa: BLE001
                res.append({"quote_id": qid, "error": str(e)})
        return {"results": res,
                "pending": [w.get("pending_id") or w.get("quote_id") for w in map(needs_human, res) if w],
                "jobs": [r.get("id") for r in res if r.get("id")]}

    def _h_character_angles(self, a):
        angles = a.get("angles") or ["front", "side", "back", "three-quarter"]
        out = []
        for ang in angles:
            prompt = "character reference sheet, %s, %s. %s. neutral grey background, consistent design" % (
                a["name"], self._ANGLE_TEXT.get(ang, ang), a["description"])
            body = {"model": a["model"], "prompt": prompt, "max_points": a["max_points_each"]}
            if a.get("size"):
                body["size"] = a["size"]
            try:
                r = self._h_image(body)
            except SpendBlocked as e:
                out.append({"angle": ang, "error": str(e)})
                break
            except Exception as e:                              # noqa: BLE001
                out.append({"angle": ang, "error": str(e)})
                continue
            wait = needs_human(r)
            if wait:                                    # 要人確認：原樣交回（不是失敗，也不能長得像「成功、沒有圖」）
                out.append(dict(wait, angle=ang))
                continue
            urls = [d.get("url") for d in (r or {}).get("data") or [] if isinstance(d, dict)]
            out.append({"angle": ang, "urls": urls, "charged_points": (r or {}).get("charged_points"),
                        "payer": (r or {}).get("payer")})
        return {"name": a["name"], "angles": out,
                "next": "要當參考圖：asset_upload(url=…) 拿 asset://，再放進 video_quote 的 input_references"}

    def _cast_cards(self):
        """角色庫（store 的 characters，跟 cast_refs.STORE_KEY 同一個鍵）→ 卡片清單；讀不到回 []。"""
        try:
            got = self.wb.store_get("characters")
        except Exception:                                       # noqa: BLE001
            return []
        v = got.get("value") if isinstance(got, dict) and "value" in got else got
        return [c for c in v if isinstance(c, dict) and isinstance(c.get("name"), str)] if isinstance(v, list) else []

    def _tts_alternatives(self):
        """目錄裡可以拿來配音的模型（補完前綴之後不在封鎖清單）：名字帶 speech／tts 的排前面。讀不到目錄回 []。"""
        try:
            ids = (self.wb.model_groups() or {}).get("audio") or []
        except Exception:                                       # noqa: BLE001
            return []
        ok = [m for m in ids if isinstance(m, str) and m and not model_caps.tts_blocked(m)]
        return sorted(ok, key=lambda m: not any(k in m.lower() for k in ("speech", "tts")))

    def _h_voice_line(self, a, fmt=None):
        # fmt：只有 dub_lipsync_shot 會給（要 mp3）；voice_line 本身不帶，body 跟以前一字不差
        model = str(a.get("model") or "").strip()
        if not model or model_caps.tts_blocked(model):
            alt = self._tts_alternatives()
            hint = ("請改用 %s" % alt[0]) if alt else "目錄裡目前沒有可用的配音模型（請使用者到設定頁確認金鑰與目錄）"
            if not model:
                raise ValidationError("voice_line 的 model 必填：沒寫供應商的名稱會補成 %s，那一家目前不能用來配音。%s。"
                                      "沒有送出任何請求。" % (model_caps.AUDIO_MODEL_PREFIX, hint))
            sent = model_caps.tts_effective(model)
            prov = sent.split("/", 1)[0] + "/"
            via = ("在伺服器會補成 %s、走 %s 供應商" % (sent, prov)) if sent != model else ("走 %s 供應商" % prov)
            raise ValidationError("%s %s，這一家目前不能用來配音，%s。沒有送出任何請求。" % (model, via, hint))
        body = {"model": model, "input": a["text"]}
        for k in ("voice", "speed"):
            if a.get(k) is not None:
                body[k] = a[k]
        if fmt:
            body["response_format"] = fmt
        cast_note = None
        if a.get("cast") is True and not body.get("voice"):
            card = next((c for c in self._cast_cards() if c["name"] == a.get("speaker")), None)
            voice = card.get("voice") if card and isinstance(card.get("voice"), str) and card["voice"].strip() else None
            mode = cast_mode()
            if mode == "blocks" and voice:
                body["voice"] = voice.strip()
            cast_note = {"mode": mode, "applied": mode == "blocks" and bool(voice)}
            if mode == "shadow":                        # 照舊送原樣（不帶 voice），只記角色卡的 voice 跟這一次一不一樣
                cast_note["reason"] = "voice_diff" if voice else "voice_same"
        sheet = self._h_audio_quote(body, "tts")
        wait = needs_human(sheet)
        qid = (sheet or {}).get("quote_id") if isinstance(sheet, dict) else None
        if not qid:
            return sheet
        if wait:                                        # 桌面本機的核准卡：Agent 不能自己確認，交回去等人核准
            return dict(wait, next=("請使用者核准這張配音卡，再用 submit_approved(approval_id=approval.id) 送出" if cards_mode() else
                                    "approval.status 是 approved 就直接用 submit_approved(approval_id=approval.id) 送出"),
                        cast_voice=cast_note)
        if a.get("max_points") is not None and sheet.get("payer") != "own_key":
            price = self._quoted.get(qid)
            if price is None or price > float(a["max_points"]):
                self.wb.speech_confirm(qid, confirm=False)
                raise SpendBlocked("配音報價 %s 點超過（或看不到）你給的 max_points %.4f。沒有送出任何請求。"
                                   % (price, float(a["max_points"])))
        data = self._h_audio_confirm({"quote_id": qid, "kind": "tts"}) or {}
        out = {"quote_id": qid, "audio": data.get("audio"), "seconds": data.get("seconds"), "payer": data.get("payer")}
        if cast_note:
            out["cast_voice"] = cast_note
        return out

    def _h_lipsync_shot(self, a):
        kf = a.get("keyframe")
        if not kf and a.get("cast") and cast_mode() == "blocks":
            names = [n for n in a["cast"] if isinstance(n, str)]
            for c in [c for c in self._cast_cards() if c["name"] in names]:
                refs = [r for r in c.get("refs") or [] if isinstance(r, dict) and r.get("ref")]
                pick = next((r for r in refs if r.get("role") == "outfit"), refs[0] if refs else None)
                if pick:
                    kf = pick["ref"]
                    break
        if not kf:
            raise ValidationError("對嘴要一張定裝圖（keyframe）：只有音訊、沒有臉，模型對不了嘴。沒有送出任何請求。")
        secs = float(a["audio_seconds"])
        rule = _duration_rule(a["model"])
        if secs > rule["max"]:
            raise ValidationError("配音 %.2f 秒比這個模型一鏡的上限 %d 秒還長：先把台詞拆成幾句、各拍一鏡（不截音）。"
                                  "沒有送出任何請求。" % (secs, rule["max"]))
        body = {"model": a["model"], "prompt": a["prompt"], "seconds": max(int(rule["min"]), int(math.ceil(secs - 1e-9))),
                "input_references": [{"type": "image", "url": kf, "role": "reference_image"},
                                     {"type": "audio", "url": a["audio"], "role": "reference_audio"}]}
        for k in ("resolution", "aspect_ratio"):
            if a.get(k):
                body[k] = a[k]
        return self._h_quote(_shot_payload(body))

    # ── 先配音再生對嘴（STUDIO_TTS_FIRST）：舊的 voice_line／lipsync_shot 不動，這支只是照順序呼叫它們 ──
    def _dub_keyframe(self, keyframe, cast, speaker):
        """配音之前先確定有臉可對（沒有就還沒花錢就擋）。跟 lipsync_shot 同一條規則：blocks 才從角色卡拿，換裝那張優先。"""
        if keyframe or not (cast and speaker and cast_mode() == "blocks"):
            return keyframe
        for c in [c for c in self._cast_cards() if c["name"] == speaker]:
            refs = [r for r in c.get("refs") or [] if isinstance(r, dict) and r.get("ref")]
            pick = next((r for r in refs if r.get("role") == "outfit"), refs[0] if refs else None)
            if pick:
                return pick["ref"]
        return None

    def _dub_upload(self, audio):
        """配音 → (上游抓得到的參考, 音檔位元組或 None)。asset:// 與 http(s) 原樣用；本站音檔網址與 data: 先上傳成 asset://。"""
        url = audio.get("url") if isinstance(audio, dict) else audio
        url = str(url or "").strip()
        if url.startswith("asset://") or re.match(r"^https?://", url):
            return url, None
        m = re.match(r"^/api/audio/content\?sha=([0-9a-f]{64})$", url)
        d = re.match(r"^data:(audio/[A-Za-z0-9.+-]+)?(?:;[^,]*)?;base64,(.*)$", url, re.S)
        if m:
            raw = self.wb.audio_content(m.group(1))
        elif d:
            raw = base64.b64decode(d.group(2))
        else:
            raise ValidationError("audio 要是 asset://、網址、/api/audio/content?sha= 或 data: 音檔。沒有送出任何請求。")
        if not isinstance(raw, (bytes, bytearray)) or not raw:
            raise ApiError(502, "讀不到配音的音檔")
        got = self.wb.asset_upload("data:%s;base64,%s" % (_audio_mime(raw, d and d.group(1)),
                                                          base64.b64encode(raw).decode()), name="voice_line")
        aid = got.get("id") if isinstance(got, dict) else None
        if not aid:
            raise ApiError(502, "上傳配音沒有回素材 id")
        return "asset://" + aid, bytes(raw)

    def _h_dub_lipsync_shot(self, a):
        keyframe = self._dub_keyframe(a.get("keyframe"), a.get("cast"), a.get("speaker"))
        if not keyframe:
            raise ValidationError("對嘴要一張定裝圖（keyframe）：只有音訊、沒有臉，模型對不了嘴。還沒配音，沒有花錢。")
        audio, secs, voice = a.get("audio"), a.get("audio_seconds"), None
        if not audio:
            if not (a.get("text") and a.get("tts_model")):
                raise ValidationError("沒帶 audio 時 text 與 tts_model 必填（要先配音）。沒有送出任何請求。")
            voice = self._h_voice_line({"model": a.get("tts_model"), "text": a.get("text"), "voice": a.get("voice"),
                                        "speed": a.get("speed"), "speaker": a.get("speaker"), "cast": a.get("cast"),
                                        "max_points": a.get("max_points")}, fmt="mp3")
            if isinstance(voice, dict) and voice.get("approval"):
                return dict(voice, stage="voice_pending",
                            next=("請使用者核准這張配音卡；" if cards_mode() else "approval.status 是 approved 就直接送出：")
                                 + "submit_approved(approval_id=approval.id) 會回 audio，"
                                 "再呼叫 dub_lipsync_shot 帶 audio=那個 audio.url（不會重配）")
            audio = (voice or {}).get("audio")
            secs = (voice or {}).get("seconds")
            if not audio:
                return {"stage": "voice_failed", "voice": voice}
        try:
            ref, raw = self._dub_upload(audio)
        except ApiError as e:
            return {"stage": "upload_failed", "audio": audio, "seconds": secs, "error": str(e),
                    "next": "配音已經做好：之後帶 audio=這個音檔再呼叫一次就好，不要重配"}
        if not secs and raw:
            secs = _audio_seconds(raw)
        out = {"audio_ref": ref, "seconds": secs}
        if voice:
            out["voice"] = {k: voice[k] for k in ("quote_id", "payer", "cast_voice") if voice.get(k) is not None}
        if not secs:
            return dict(out, stage="need_seconds", next="量不到配音秒數：帶 audio=audio_ref 與 audio_seconds 再呼叫一次")
        rule = _duration_rule(a["model"])
        if float(secs) > rule["max"]:
            return dict(out, stage="too_long", next="配音 %.2f 秒比這個模型一鏡的上限 %d 秒還長：把台詞拆短再配（不截音）"
                                                     % (float(secs), rule["max"]))
        args = {"model": a["model"], "prompt": a["prompt"], "keyframe": keyframe, "audio": ref, "audio_seconds": secs}
        for k in ("resolution", "aspect_ratio"):
            if a.get(k):
                args[k] = a[k]
        sheet = self._h_lipsync_shot(args)
        # 桌面本機寫 request_approval → submit_approved；網頁版那句一字不動（tests/test_server_flags.py 守著）
        nxt = ("要生成就用 request_approval(quote_id=quote.quote_id) 取得核准卡，人核准或預先授權之後用 "
               "submit_approved(approval_id=approval.id) 送出" if self.local and cards_mode() else
               "要生成就用 request_approval(quote_id=quote.quote_id) 取得卡片，approved 就直接用 "
               "submit_approved(approval_id=approval.id) 送出" if self.local else "要生成就把 quote 交給 video_confirm")
        return dict(out, stage="quoted", quote=sheet, next=nxt)

    def _h_image(self, a):
        payload = {k: v for k, v in a.items() if k != "max_points"}
        if self.local:
            # 桌面本機（M2）：本機沒有點數、估價不回 points；伺服器收到 Agent 的生圖只建核准卡、不送上游，
            # 錢由核准卡（人核准或預先授權上限）把關，送出用 submit_approved
            return self.wb.image_generate(payload)
        quote = None
        try:
            quote = self.wb.estimate(payload)
        except Exception:                                       # noqa: BLE001
            quote = None
        # ⚠ 點數在 `points`（studio 的 _with_retail_points 加的，字串）。`price`／`est_cost`
        #   是上游的**美元**——原本這裡讀 price，單位不對，而且真的 studio 圖片報價多半只回
        #   est_cost，於是 price 是 None、max_points 閘整個沒作用（2026-11-03 遠端 MCP 實測：
        #   max_points 0.01 照樣扣了 39 點）。看不到點數就不送：不知道多少錢就保證不了上限。
        pts = (quote or {}).get("points")
        try:
            price = float(pts) if pts is not None else None
        except (TypeError, ValueError):
            price = None
        if price is None:
            raise SpendBlocked("估價沒有回本站點數，max_points %.4f 保證不了。沒有送出任何請求。"
                               % float(a["max_points"]))
        if price > float(a["max_points"]):
            raise SpendBlocked(
                "報價 %.4f 點超過你給的 max_points %.4f。沒有送出任何請求。"
                % (price, float(a["max_points"])))
        self._charge(price, "image_generate")
        data = self.wb.image_generate(payload)
        self.ledger.record_spend("image", self.session,
                            points=(data or {}).get("charged_points"),
                            ref=(data or {}).get("id"))
        return data

    def _h_outpaint(self, a):
        # 只轉白名單欄位：quote／payer 不轉（報價由這裡自己加，付款方由 studio 決定）
        payload = {k: a[k] for k in ("source", "aspect", "prompt") if k in a}
        try:
            quote = self.wb.image_outpaint(dict(payload, quote=True))
        except Exception:                                       # noqa: BLE001
            quote = None
        pts = (quote or {}).get("points")                       # 本站點數（字串）；est_cost 是美元
        try:
            price = float(pts) if pts is not None else None
        except (TypeError, ValueError):
            price = None
        if price is None:
            raise SpendBlocked("外擴的估價沒有回本站點數，max_points %.4f 保證不了。沒有送出任何請求。"
                               % float(a["max_points"]))
        if price > float(a["max_points"]):
            raise SpendBlocked("報價 %.4f 點超過你給的 max_points %.4f。沒有送出任何請求。"
                               % (price, float(a["max_points"])))
        self._charge(price, "image_outpaint")
        data = self.wb.image_outpaint(payload)
        self.ledger.record_spend("image", self.session,
                                 points=(data or {}).get("charged_points"),
                                 ref=(data or {}).get("upstream_id"))
        return data

    def _h_storyboard_ai(self, a):
        sheet = self.wb.storyboard_ai_quote(a["story"], a.get("shots", 6), a.get("style"), a.get("video_model"),
                                            a.get("project_id"), director=a.get("director") is True)
        qid = (sheet or {}).get("quote_id")
        if not qid:
            return sheet
        pts = (sheet or {}).get("charge_points")
        try:
            price = float(pts) if pts is not None else None
        except (TypeError, ValueError):
            price = None
        try:
            if price is None and sheet.get("payer") != "own_key":
                raise SpendBlocked("AI 分鏡的報價沒有回本站點數，max_points %.4f 保證不了。沒有送出任何請求。"
                                   % float(a["max_points"]))
            if price is not None and price > float(a["max_points"]):
                raise SpendBlocked("預扣上限 %.4f 點超過你給的 max_points %.4f。沒有送出任何請求。"
                                   % (price, float(a["max_points"])))
            self._charge(price, "storyboard_ai")
        except SpendBlocked:
            self.wb.storyboard_ai_confirm(qid, confirm=False)
            raise
        data = self.wb.storyboard_ai_confirm(qid)
        self.ledger.record_spend("storyboard", self.session, quote_id=qid,
                                 points=(data or {}).get("charged_points"))
        return data

    _AUDIO_QUOTE_KEYS = {"tts": ("model", "input", "voice", "speed", "response_format"),
                         "music": ("model", "lyrics", "prompt", "response_format")}

    def _h_audio_quote(self, a, kind):
        # 只轉白名單欄位：帶 quote_id／confirm 的話同一支端點會變成「確認並扣款」，
        # 那等於在沒開 --allow-spend 的工具表裡繞過支出閘。payer 也不轉（付款方由 studio 決定）。
        body = {k: a[k] for k in self._AUDIO_QUOTE_KEYS[kind] if k in a}
        sheet = (self.wb.speech_quote if kind == "tts" else self.wb.music_quote)(body)
        qid = sheet.get("quote_id") if isinstance(sheet, dict) else None
        if qid is None and kind == "music":
            # 平台沒回確認單、直接建了工作（同 _h_quote）：錢已經花了而且金額看不到
            jid = sheet.get("id") if isinstance(sheet, dict) else None
            if jid:
                self.ledger.record_job(jid, "music", self.session, {"via": "no-confirmation"})
                self.ledger.record_spend("music", self.session, ref=jid)
            self._spent_unknown = True
            return {"warning": "平台沒有回確認單——配樂工作已經被直接建立，這一趟就扣款了。",
                    "job": sheet}
        if qid is not None:
            pts = sheet.get("charge_points")
            if pts is None:
                pts = (sheet.get("estimate") or {}).get("points")
            try:
                self._quoted[qid] = float(pts) if pts is not None else None
            except (TypeError, ValueError):
                self._quoted[qid] = None          # 不知道就是不知道，不當成 0
        return sheet

    def _h_audio_confirm(self, a):
        self._charge(self._price_of(a["quote_id"]), "audio_confirm")
        if a["kind"] == "tts":
            data = self.wb.speech_confirm(a["quote_id"])
        else:
            data = self.wb.music_confirm(a["quote_id"])
            jid = data.get("id") if isinstance(data, dict) else None
            if jid:
                self.ledger.record_job(jid, "music", self.session,
                                  {"quote_id": a["quote_id"], "via": "mcp"})
        self.ledger.record_spend(a["kind"], self.session, quote_id=a["quote_id"],
                            ref=(data or {}).get("id") if isinstance(data, dict) else None)
        return data

    def _h_audio_fetch(self, a):
        got = self.wb.music_content(a["job_id"])
        url = ((got or {}).get("audio") or {}).get("url") or ""
        m = re.match(r"^/api/audio/content\?sha=([0-9a-f]{64})$", url)
        if not m:
            # 沒開 S3 的部署回 data URI：照樣解出來寫檔，不要把一大串 base64 塞回對話
            if url.startswith("data:"):
                blob = base64.b64decode(url.split(",", 1)[1])
            else:
                return {"error": "studio 沒回可下載的音檔", "detail": got}
        else:
            blob = self.wb.audio_content(m.group(1))
        self.download_dir.mkdir(parents=True, exist_ok=True)
        path = self._dl_path(a.get("filename") or "%s.mp3" % a["job_id"])
        path.write_bytes(blob)
        return {"path": str(path), "bytes": len(blob),
                "sha256": hashlib.sha256(blob).hexdigest()}

    def _h_post_process(self, a):
        self._charge(a["max_points"], "post_process")
        data = self.wb.post_process(a["job_id"], a["audio_style"],
                                    a.get("intensity"))
        pid = data.get("id") if isinstance(data, dict) else None
        if pid:
            self.ledger.record_job(pid, "post-process", self.session,
                              {"of": a["job_id"], "via": "mcp"})
        self.ledger.record_spend("post-process", self.session, ref=pid)
        return data


def _shot_conflict(call):
    """shot_edit／shot_move 撞到 409 conflict（讀過之後被改了）時把 current 原樣交回：那一鏡現在的樣子、或現在的鏡序。
    不然 Agent 只拿到一行「HTTP 409 …被改過了」，還要再打一次 work_get 才看得到（0.2.21 VM 驗收）。其他錯誤照舊拋。"""
    try:
        return call()
    except ApiError as e:
        p = e.payload if isinstance(e.payload, dict) else {}
        err = p.get("error") if isinstance(p.get("error"), dict) else {}
        if e.status == 409 and err.get("code") == "conflict" and "current" in p:
            return {"error": err.get("message") or "被改過了，沒有寫入", "code": "conflict", "current": p["current"], "written": False}
        raise


def _submit_approved(wb, a):
    """submit_approved。重新報價漲價被擋（409 repriced）時把卡片原樣交回：新金額、note（為什麼要重新核准）、approve_url，
    Agent 才拿得到要給使用者的連結——不然只剩一行「HTTP 409」。"""
    try:
        return wb.approval_submit(a["approval_id"], a.get("expect_amount"))
    except ApiError as e:
        if e.status == 409 and isinstance(e.payload, dict) and e.payload.get("repriced"):
            return dict(e.payload)
        raise


# 一鏡的生成輸入（M2 期 2；長片接力 fb2-long）：video_quote 與 quote 共用。
_SHOT_INPUTS = {
    "first_frame": {"type": "string"},           # 首幀（依模型能力表換成那一家吃的欄位）
    "image_url": {"type": "string"},             # 首幀（舊名，同 first_frame）
    "last_frame": {"type": "string"},            # 尾幀
    "input_references": {"type": "array", "items": {"type": "object"}},
    "cast": {"anyOf": [{"type": "boolean"}, {"type": "array", "items": {}}]},
    "cast_shot": {"type": "integer", "minimum": 1},
    "controls": {"type": "object"},
}
_SHOT_INPUTS_DOC = (
    "首幀 first_frame（或 image_url）、尾幀 last_frame（圖片網址、data URI 或 asset://）：依 model_caps 換成那一家吃的欄位"
    "（gputw 是 frame_images 字串陣列、sailflow 是 image_url；沒實測的照工作台預設送、回應的 frames_note 會寫 untested）；"
    "參考圖 input_references＝[{type: image|video|audio, url, role}]。首尾幀跟參考圖互斥（跟工作台一樣），兩種都帶會回錯。"
    "cast=true＝用角色庫：提示詞裡的 @名字 換成外觀描述、角色卡的參考圖接進 input_references（鎖臉）；"
    "cast=[\"名字\",…]＝角色庫裡這幾個（沒 @ 也附）；cast_shot＝第幾鏡（換裝的範圍用）。"
    "controls＝導演控制：camera_move（static、pan_left、pan_right、tilt_up、tilt_down、dolly_in、dolly_out、zoom_in、zoom_out、truck_left、truck_right、pedestal_up、pedestal_down、arc、tracking、handheld、whip_pan、crane_up、crane_down、aerial、tiny_planet、orbit_360、bullet_time、camera_roll、dolly_zoom、rack_focus、crash_zoom、fpv_drone、top_down_drop、bolt_cam 其中一個；一鏡只放一種）、speed（slow／medium／fast）、direction、end（停在哪）、"
    "lens、color、light、location、sound、style、allow_cuts；運鏡寫在提示詞最前面，有運鏡就加一鏡到底。"
    "角色卡的 notes（表演筆記）在 cast 時自動帶進提示詞。"
    "回應的 cast_refs 會寫有沒有套上（applied）與原因代碼；伺服器的 STUDIO_CAST_REFS 沒開時 applied=false。")


def _work_create(wb, a):
    if a.get("dry_run") and not a.get("template"):
        raise ValidationError("dry_run 只給範本作品用（template）：一般分鏡沒有預覽，會真的建作品")
    return wb.work_create(a["name"], a.get("shots"), a.get("script"), a.get("model"),
                          a.get("template"), a.get("fields"), dry_run=a.get("dry_run") is True, story=a.get("story"))


def _parse_shots(wb, a):
    if bool(a.get("text")) == bool(a.get("story")):
        raise ValidationError("text（腳本）與 story（故事）給一個")
    return wb.parse_shots(a.get("text"), a.get("model"), story=a.get("story"))


def _audio_props():
    """有聲提示詞三欄（影片分析 P2）：開關 STUDIO_AUDIO_PROMPT_FIELDS 開著才出現在 quote／video_quote 的參數裡；關著（預設）工具表一字不差。"""
    if not audio_prompt.enabled():
        return {}
    return {"dialogue": {"type": "string"}, "sfx": {"type": "string"}, "music": {"type": "string"}}


def _motion_doc():
    if not motion_templates.enabled():
        return ""
    return ("動作參考：input_references 可以放內建模板 {type: \"video\", url: \"motion-template://walk\", role: \"reference_video\"}"
            "（motion_templates 列出全部），只有收參考影片的模型能用。")


def _audio_doc():
    if not audio_prompt.enabled():
        return ""
    return ("有聲提示詞：generate_audio=true 時可以另外給 dialogue（對白）、sfx（音效）、music（配樂），"
            "會一欄一行接在 prompt 後面（Dialogue:／Sound effects:／Music:）；三個都空就跟沒給一樣。沒開 generate_audio 卻給了會回錯。")


def _shot_payload(a):
    """工具參數 → /api/generate 的 body：首尾幀轉 frame_images。"""
    body = dict(a)
    if audio_prompt.enabled():
        f = {k: body.pop(k, None) for k, _ in audio_prompt.FIELDS}
        if any(v not in (None, "") for v in f.values()):
            if body.get("generate_audio") is not True:
                raise ValidationError("dialogue／sfx／music 要搭配 generate_audio=true（沒有音軌的影片用不到）")
            body["prompt"] = audio_prompt.compose(body.get("prompt") or "", **f)
    first = body.pop("first_frame", None) or body.pop("image_url", None)
    body.pop("image_url", None)
    last = body.pop("last_frame", None)
    if (first or last) and body.get("input_references"):
        raise ValidationError("首尾幀（first_frame／last_frame）跟參考圖（input_references）只能選一種")
    try:
        extra, _notes = model_caps.frames_payload(body.get("model"), first, last)
    except model_caps.CapsError as e:
        raise ValidationError(str(e))
    body.update(extra)
    # Agent 沒給 resolution、模型又照解析度計價（Seedance 這類）：補 720p，不然報價直接 400。有給的原樣照送；報價／確認／上限照舊
    return model_caps.with_res_default(body)


# 開關後面的工具（預設關）：沒開就不在工具表上。gate_on() 是唯一的判斷；守衛測試照這張表略過沒開的
# 剪輯指令的種類：跟 auto_edit.OPS 同一份（這個套件不 import 根目錄的模組，test_timeline_ops 守兩邊一致）
TIMELINE_OPS = ("add_shot", "add_text", "add_sfx", "trim", "move")

_GATED_TOOLS = {"timeline_apply": "STUDIO_TIMELINE_OPS",                             # 剪輯指令：網頁與桌面都有
                "voice_line": "STUDIO_VOICE_LINE", "lipsync_shot": "STUDIO_LIPSYNC_SHOT",
                "dub_lipsync_shot": "STUDIO_TTS_FIRST",
                "previs_blocking_sync": "STUDIO_LOCAL_BLOCKING_SYNC",     # 只在桌面本機（_add_dirctl_tools）
                "chat_post": "STUDIO_UI_V2_CHAT", "chat_inbox": "STUDIO_UI_V2_CHAT",   # 只在桌面本機（_add_chat_tools）
                # 改片：這裡記桌面那一個；網頁（遠端）看 STUDIO_VIDEO_EDIT_WEB，實際判斷在 _video_edit_on
                "video_edit": "STUDIO_VIDEO_EDIT", "video_edit_plan": "STUDIO_VIDEO_EDIT",
                "project_tx": "STUDIO_AGENT_TX",                                    # 交易式還原（F1）：網頁與桌面都有
                "scene_spec": "STUDIO_SCENE_SPEC",                                   # 規格自述（F2）：網頁與桌面都有
                "previs_build": "STUDIO_PREVIS_BUILD",                               # 建預演場景（A6）：網頁與桌面都有
                # 只在桌面本機（_add_provider_tools）：用對話建立供應商模組（plan api_fe38d0 P3）
                "provider_draft": "STUDIO_PROVIDER_MODULES", "provider_probe": "STUDIO_PROVIDER_MODULES",
                "provider_save": "STUDIO_PROVIDER_MODULES", "provider_export": "STUDIO_PROVIDER_MODULES",
                "provider_import": "STUDIO_PROVIDER_MODULES",
                "provider_comfyui": "STUDIO_PROVIDER_LOCAL"}        # 還在 provider_draft（STUDIO_PROVIDER_MODULES）那道閘後面

_MP3_BITRATE = {1: (0, 32, 40, 48, 56, 64, 80, 96, 112, 128, 160, 192, 224, 256, 320),
                2: (0, 8, 16, 24, 32, 40, 48, 56, 64, 80, 96, 112, 128, 144, 160)}
_MP3_RATE = {3: (44100, 48000, 32000), 2: (22050, 24000, 16000), 0: (11025, 12000, 8000)}


def _audio_mime(raw, hint=None):
    if raw[:4] == b"RIFF":
        return "audio/wav"
    if raw[:3] == b"ID3" or (len(raw) > 1 and raw[0] == 0xFF and raw[1] & 0xE0 == 0xE0):
        return "audio/mpeg"
    return hint or "audio/mpeg"


def _audio_seconds(raw):
    """音檔幾秒（wav 或 mp3 Layer III；只用標準庫，網頁版的配音確認不回 seconds 時用）。量不到回 None，不猜。"""
    raw = bytes(raw or b"")
    if raw[:4] == b"RIFF" and raw[8:12] == b"WAVE":
        i, rate, size = 12, None, None
        while i + 8 <= len(raw):
            cid, n = raw[i:i + 4], int.from_bytes(raw[i + 4:i + 8], "little")
            if cid == b"fmt " and n >= 12:
                rate = int.from_bytes(raw[i + 16:i + 20], "little")        # byte rate
            elif cid == b"data":
                size = min(n, len(raw) - i - 8)
                break
            i += 8 + n + (n & 1)
        return round(size / rate, 3) if rate and size else None
    i = 0
    if raw[:3] == b"ID3" and len(raw) >= 10:
        i = 10 + ((raw[6] & 0x7F) << 21 | (raw[7] & 0x7F) << 14 | (raw[8] & 0x7F) << 7 | (raw[9] & 0x7F))
        i += 10 if raw[5] & 0x10 else 0
    total = 0.0
    while i + 4 <= len(raw):
        h = int.from_bytes(raw[i:i + 4], "big")
        ver, layer = (h >> 19) & 3, (h >> 17) & 3
        br_i, sr_i, pad = (h >> 12) & 15, (h >> 10) & 3, (h >> 9) & 1
        if (h >> 21) != 0x7FF or ver == 1 or layer != 1 or br_i in (0, 15) or sr_i == 3:
            break                                        # 不是 Layer III 的格頭（或到了結尾的 ID3v1）：量到這裡
        br = _MP3_BITRATE[1 if ver == 3 else 2][br_i] * 1000
        rate = _MP3_RATE[ver][sr_i]
        samples = 1152 if ver == 3 else 576
        total += samples / rate
        i += samples // 8 * br // rate + pad
    return round(total, 3) if total else None


def _video_edit_on(local):
    """改片的開關：桌面本機 STUDIO_VIDEO_EDIT、網頁（遠端 MCP 跑在伺服器裡）STUDIO_VIDEO_EDIT_WEB；同 video_edit.local_on／web_on。"""
    name = "STUDIO_VIDEO_EDIT" if local else "STUDIO_VIDEO_EDIT_WEB"
    on = lambda n: os.environ.get(n, "off").strip().lower() == "on"   # noqa: E731
    return on(name) or on("STUDIO_SEGMENT_FIX")                         # 壞段替換（kind=segment）走同一支工具


def _web_ui_mcp_on():
    """網頁版的介面描述檔（studio_admin.web_ui_mcp_on 同一個開關）。"""
    return os.environ.get("STUDIO_WEB_UI_MCP", "").strip().lower() in ("1", "on", "true")


class _WebUiDesc:
    """_add_ui_tools 用的 wb：ui_desc_get／ui_desc_post 改打網頁版那一支（參數與回應同一份）。"""

    def __init__(self, wb):
        self.wb = wb

    def ui_desc_get(self, **kw):
        return self.wb.web_ui_desc_get(**kw)

    def ui_desc_post(self, body):
        return self.wb.web_ui_desc_post(body)


def _web_dirctl_on():
    """網頁版的導演控制與場面調度（studio_admin.web_dirctl_on 同一個開關）。"""
    return os.environ.get("STUDIO_WEB_DIRCTL_MCP", "").strip().lower() in ("1", "on", "true")


class _WebDirctl:
    """_add_dirctl_tools 用的 wb：導演控制那幾支改打網頁版 /api/agent/dirctl/*（參數與回應同一份）；store_get 照舊。"""

    def __init__(self, wb):
        self.wb = wb

    def dir_controls_get(self, full=False):
        return self.wb.web_dirctl_catalog()

    def dir_controls_preview(self, desc):
        return self.wb.web_dirctl_post("preview", desc)

    def previs_rig(self, scene, spec):
        return self.wb.web_dirctl_post("rig", {"scene": scene, "spec": spec})

    def work_shot_dirctl(self, body):
        return self.wb.web_dirctl_post("shot", body)

    def work_shot_blocking(self, body):
        return self.wb.web_dirctl_post("blocking", body)

    def store_get(self, key):
        return self.wb.store_get(key)


def _web_chat_on():
    """網頁版的對話即介面（studio_admin.web_chat_on 同一個開關）。"""
    return os.environ.get("STUDIO_WEB_CHAT", "").strip().lower() in ("1", "on", "true")


def _web_agent_loop_on():
    """網頁版的 Filming Agent 主迴圈（studio_admin.web_agent_loop_on 同一個開關）。"""
    return os.environ.get("STUDIO_WEB_AGENT_LOOP", "").strip().lower() in ("1", "on", "true")


def _web_long_film_on():
    """網頁版的長片（studio_admin.web_long_film 同一個開關）：遠端 MCP 跑在伺服器裡，讀得到伺服器的環境變數。"""
    return os.environ.get("STUDIO_WEB_LONG_FILM", "").strip().lower() in ("1", "on", "true")


def _web_concat_on():
    """網頁版的合併成一部（studio_admin.web_concat 同一個開關）：遠端 MCP 跑在伺服器裡，讀得到伺服器的環境變數。"""
    return os.environ.get("STUDIO_WEB_CONCAT", "").strip().lower() in ("1", "on", "true")


def cards_mode():
    """伺服器開著舊的核准卡模式（STUDIO_APPROVAL_CARDS=on，同 approvals.cards_on；這支在 cli 套件裡，不 import 根目錄的 approvals）。"""
    return os.environ.get("STUDIO_APPROVAL_CARDS", "").strip().lower() in ("1", "on", "true")


# 使用者 11-28「不要用核准卡」之後的工具說明（0.2.29 VM 驗收）：預設模式把「等人核准」那幾句換掉，
# 舊模式（cards_mode()）一字不改。每一句舊字串都要真的在某一份說明裡（tests/test_agent_direct_wording.py 守著：說明改了這裡會跟著紅）。
_DIRECT_FULL = {
    "request_approval":
        "取得一張報價的卡片：卡片 id、付款方、金額、模型、秒數、狀態。預設報價當下就決定，不用等任何人："
        "approved＝直接 submit_approved；rejected＝超過使用者設的單支／每日上限（note 寫原因，照原話告訴使用者）；"
        "expired＝重新報價。卡片 24 小時有效，送出時報價過期會自動重新報價（新價格還在上限內才送）。",
}
_DIRECT_TEXT = (
    ("agent_run", "錢照既有規則：Agent 直送開著就在上限內直接送，超過上限或沒有預先授權就停下來（ask），等人處理後用 agent_answer 續跑。",
     "錢：直接送出，只有使用者設的單支／每日上限會擋；超過就停下來（ask），告訴使用者，他調好上限後用 agent_answer 續跑。"),
    ("character_angles", "每一張只建一張核准卡（回 quote_id 與 approval，不是失敗、不要重送），"
                         "人核准或預先授權之後用 submit_approved(approval_id=approval.id) 送出；錢由核准卡的上限把關。",
     "每一張建一張卡片（回 quote_id 與 approval，不是失敗、不要重送），approval.status 是 approved 就直接用 "
     "submit_approved(approval_id=approval.id) 送出；錢由使用者設的上限把關，超過直接回錯誤。"),
    ("character_angles", "開了確認模式時那一張回 pending_id（待人核准）。",
     "超過上限的那一張回 error（照原話告訴使用者），不會等人確認。"),
    ("chat_post", "film_preview 交片預覽、approvals 核准卡）", "film_preview 交片預覽）"),
    ("chat_post", "要花錢的事照舊走 quote → request_approval → 人核准 → submit_approved；放一張 approvals 卡只是讓人在對話裡看得到、按得到。",
     "要花錢的事直接做：quote 之後 approval.status 是 approved 就 submit_approved，只有使用者設的上限會擋。"),
    ("quote_work", "同時建一張核准卡，跟 quote 一樣回 approval.approve_url——等使用者本人核准後用 submit_approved 送出。",
     "同時建一張卡片，跟 quote 一樣回 approval；approval.status 是 approved 就直接用 submit_approved 送出"
     "（只有使用者設的上限會擋，超過直接回錯誤）。"),
    ("shots_confirm", "確認模式下每一張都會變成待人核准。", "不用等人按；只有權杖的每日上限會擋，超過直接回錯誤。"),
    ("submit_approved", "漲價就不送、回 repriced，卡片退回 pending 等使用者重新核准。",
     "新價格還在上限內就照送，超過上限就不送、回錯誤。"),
    ("submit_approved", "重做請重新 quote、讓使用者再核准一次。", "重做請重新 quote。"),
    ("work_run", "next（下一步怎麼做，例如要人核准哪張卡：approve_url）", "next（下一步怎麼做）"),
    ("work_run", "錢照既有規則（核准卡、預先授權、Agent 直送和上限），Agent 改不了上限。",
     "錢：直接送出，只有使用者設的單支／每日上限會擋（超過就停下來說明），Agent 改不了上限。"),
    ("take_retake_plan", "要重抽就照舊報價→核准卡（上限照算）→送件，再 take_add。",
     "要重抽就報價→直接送件（只有使用者設的上限會擋，超過直接回錯誤），再 take_add。"),
    ("status", "查一張核准卡或一支影片的進度。", "查一筆報價／任務或一支影片的進度。"),
    ("agent_pending_status", "人在工作台按核准之前一直是 pending。", "預設不會再產生待確認件（伺服器開著舊的核准卡模式才有）。"),
    ("voice_line", "桌面本機要人核准時回核准卡（quote_id、approval，不是失敗、不要重送），核准後用 submit_approved(approval_id=approval.id) 送出。",
     "桌面本機回卡片（quote_id、approval，不是失敗、不要重送），approval.status 是 approved 就直接用 "
     "submit_approved(approval_id=approval.id) 送出。"),
    ("dub_lipsync_shot", "stage=quoted 時（桌面本機）用 request_approval(quote_id=quote.quote_id) 取得核准卡，"
                         "人核准或預先授權之後用 submit_approved(approval_id=approval.id) 生成。",
     "stage=quoted 時（桌面本機）用 request_approval(quote_id=quote.quote_id) 取得卡片，approved 就直接用 "
     "submit_approved(approval_id=approval.id) 生成。"),
    ("dub_lipsync_shot", "voice_pending（桌面本機配音要人核准：核准後 submit_approved 會回 audio，",
     "voice_pending（桌面本機配音建了卡片：submit_approved 會回 audio，"),
)


def _direct_desc(name, desc):
    if cards_mode():
        return desc
    if name in _DIRECT_FULL:
        return _DIRECT_FULL[name]
    for n, old, new in _DIRECT_TEXT:
        if n != name or old not in desc:
            continue
        desc = desc.replace(old, new)
    return desc


def gate_on(name):
    return os.environ.get(_GATED_TOOLS[name], "").strip().lower() in ("1", "on", "true")


def cast_mode():
    """跟 cast_refs.mode() 同一個開關（STUDIO_CAST_REFS）與同一組值；這個套件不 import 根目錄的模組，照讀環境變數。"""
    v = os.environ.get("STUDIO_CAST_REFS", "").strip().lower()
    return v if v in ("legacy", "blocks", "shadow") else "legacy"


def _duration_rule(model):
    """一鏡秒數的上下限：跟 studio_tools.duration_rule 同一份（伺服器與桌面本機都有那支）；
    單獨裝的 CLI 沒有根目錄的模組，退回 studio_tools 的預設 4–15 秒。"""
    try:
        import studio_tools
    except ImportError:
        return {"min": 4, "max": 15}
    return studio_tools.duration_rule(model)


def needs_human(r):
    """送出的回應是不是「要人確認」→ 交回給 Agent 的那幾個欄位，不是就 None。character_angles 與 shots_confirm 共用。
    兩種形狀：網頁 202 {pending_confirmation, pending_id}（照舊只回 pending_id）；
    桌面本機 {status: needs_confirmation, quote_id, approval}（核准卡：quote_id 與 approval 原樣交回，送出用 submit_approved(approval.id)）。
    只有 needs_confirmation 沒有 approval 的（網頁的報價單）不算：那是一般的兩段式報價，照舊由呼叫端確認。"""
    if not isinstance(r, dict):
        return None
    if r.get("pending_confirmation"):
        return {"pending_id": r.get("pending_id")}
    if r.get("status") == "needs_confirmation" and r.get("quote_id") and r.get("approval"):
        out = {"status": "needs_confirmation", "quote_id": r["quote_id"], "approval": r.get("approval")}
        if r.get("note"):
            out["note"] = r["note"]
        return out
    return None


_SPENDING_NAMES = ("video_confirm", "submit_approved", "image_generate", "audio_confirm", "post_process",
                   "video_edit",                                       # 開關 STUDIO_VIDEO_EDIT／_WEB（_video_edit_on）
                   "shots_confirm", "character_angles", "storyboard_ai",
                   "voice_line",                                       # 開關 STUDIO_VOICE_LINE（_GATED_TOOLS）
                   "dub_lipsync_shot",                                 # 開關 STUDIO_TTS_FIRST（_GATED_TOOLS）
                   # 對外發布（youtube_0f9bd1）：不花錢但收不回來，同一道閘
                   "youtube_upload", "youtube_retry", "youtube_playlist_create", "youtube_auto_set",
                   # 投稿包（2026-11-14）：導演署名的授權聲明，同一道閘
                   "pitch_create")
_DESTRUCTIVE_NAMES = ("project_delete", "asset_delete", "store_delete")
# 導演控制與 3D 機位（dirctl-mcp）：只在桌面本機的 /mcp（Registry(local=True)）；網頁版與 CLI 一律沒有
_LOCAL_DIRCTL_TOOLS = ("dirctl_catalog", "dirctl_compose", "previs_rig", "shot_dirctl_set")
# 同一組、但在開關後面（_GATED_TOOLS，預設關）：場面調度的站位換算
_LOCAL_DIRCTL_GATED = ("previs_blocking_sync",)
# 桌面本機的 /mcp 拿掉的工具（docs/human-only-actions.md b7～b9）：
#   timeline_place／timeline_trim 有本機版了（/api/agent/activity），照常給；
#   export_request 本機的 Agent 等使用者決定（agent_surface.LOCAL_PENDING_USER）；agent_pending_status 打的是網頁版才有的 /api/agent/pending
#   （本機一律 403；花錢確認的本機等價是核准卡 request_approval／status）；
#   *_download_url 回的網址 Agent 自己打不到（本機 MCP 權杖只對 /mcp 有效），本機用 result 拿檔案路徑。
# 網頁版的 MCP 照舊有這幾支。
#   export_download 本機回的是本機相對網址（/api/export/file），而且本機的 AGENT_ALLOWED 不收它；本機用 result 拿檔案路徑。
_LOCAL_UNREACHABLE = ("export_request", "agent_pending_status", "export_download",
                      # c4：畫面外擴、後處理的 Agent 版等使用者決定（agent_surface.LOCAL_PENDING_USER；端點對 Agent 回 403）
                      "image_outpaint", "post_process", "post_process_status", "post_process_fetch",
                      "video_download_url", "post_process_download_url", "asset_download_url", "audio_music_download_url")
_LOGOUT_NAMES = ("session_logout",)
_TOPUP_NAMES = ("wallet_topup_intent",)
# 遠端模式拿掉的工具：它們讀寫「這台機器」的檔案，在伺服器上那是伺服器的磁碟。
_LOCAL_FILE_TOOLS = ("video_fetch", "post_process_fetch", "audio_music_fetch", "asset_fetch")
# 介面 MCP 工具組：只在桌面本機的 /mcp（Registry(local=True)）；網頁版（remote=True、local=False）與 CLI 一律沒有
_LOCAL_UI_TOOLS = ("ui_actions_list", "ui_get", "ui_compose", "ui_edit", "ui_preview", "ui_save", "ui_apply", "ui_reset",
                   "ui_undo", "ui_onboarding_status")
# Filming Agent 主迴圈：只在桌面本機的 /mcp（打本機 /api/local/agent/*；狀態存在 agent_runs/，用 run id 定位、不走 HMAC）
_LOCAL_AGENT_TOOLS = ("agent_plan", "agent_run", "agent_answer", "agent_film_preview", "agent_pick", "work_run")
# 桌面本機才有、不花錢：合併成一部（本機 ffmpeg）、讀各開關的狀態（網頁版與 CLI 一律沒有）
_LOCAL_MEDIA_TOOLS = ("video_concat", "agent_settings")
# 對話即介面（docs/ui-v2.md 第 11 節 B）：只在桌面本機，而且在開關後面（_GATED_TOOLS 的 STUDIO_UI_V2_CHAT，預設關）
_LOCAL_CHAT_GATED = ("chat_post", "chat_inbox")
# 用對話建立供應商模組（plan api_fe38d0 P3）：只在桌面本機，而且在開關後面（STUDIO_PROVIDER_MODULES，預設關）
_LOCAL_PROVIDER_GATED = ("provider_draft", "provider_probe", "provider_save", "provider_export", "provider_import",
                         "provider_comfyui")



class _NoLedger:
    """遠端模式的 ledger：伺服器有自己的帳本與稽核，不在容器的家目錄寫 jsonl。"""

    @staticmethod
    def record_job(*a, **k):
        return None

    @staticmethod
    def record_spend(*a, **k):
        return None
