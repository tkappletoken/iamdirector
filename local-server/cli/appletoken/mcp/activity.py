"""把 agent 正在做什麼，寫到使用者的瀏覽器看得到的地方。

**這一層的目的不是稽核，是同場感。** 稽核已經有了（`cli/ledger.py` 寫在
使用者的硬碟上），但那份東西工作台看不到——agent 生了一支影片，使用者
要重整頁面才會發現，而且發現的是「結果」，不是「有人在旁邊做事」。

## 為什麼是 `/api/store` 而不是新開一支端點

`/api/store` 是既有的 KV（GET/PUT/DELETE 都在），走 cookie 認人，
存在 console 那一側的資料庫。所以：

* **`studio_admin.py` 一個字都不用改** —— 那支檔在 Dockerfile 的 COPY 清單裡，
  改它就要重新 build 映像，而那台是 t4g.small，歷史上 build 把整台吃到 OOM 過。
* 天生就是**每個使用者自己的**（cookie 決定 key 落在誰名下）。
* 瀏覽器那一側也早就會讀它（`storeGet`），不需要新的傳輸機制。

代價寫在下面「這個做法的三個限制」。

## 這個做法的三個限制（都是刻意接受的，不是沒想到）

1. **不是推播，是輪詢。** 沒有 SSE 也沒有 WebSocket。理由是伺服器那一側是
   `BaseHTTPRequestHandler`，長連線會一條佔一個執行緒，而前面還隔著
   Cloudflare Tunnel。延遲取決於瀏覽器多久問一次，不是「即時」。

2. **多個 MCP session 同時跑會互相蓋掉。** 環狀緩衝存在記憶體、每次整份 PUT，
   啟動時 GET 一次把別人留下的合併進來，之後就不再讀了。
   兩條 session 併行時後寫的會蓋掉前一條在那之後寫的幾筆。
   **這是顯示用的東西，不是帳本**——真正算數的紀錄在 `ledger.py` 與平台那邊。
   要它可靠就得每次讀-改-寫，那是每個工具呼叫兩趟 HTTP，不值得。

3. **每個工具呼叫多一趟 PUT。** 這是實打實的成本。所以：
   * 寫入失敗**永遠不會讓工具呼叫失敗**（吞掉，只在 stderr 警告一次）。
   * 可以用 `--no-activity` 整個關掉。

## 這個鍵不歸工作台所有

`agent-activity` **不在** `UI_OWNED_STORE_KEYS` 裡，而且不可以被放進去——
那份清單的語意是「工作台自己在寫、agent 不准蓋」，這一支剛好相反：
**agent 寫、工作台只讀**。兩者的方向不同，混在一起的話 agent 會被自己的
守衛擋住而寫不進去，症狀是「功能沒反應」而不是報錯。
釘住這件事的是 `test_cli_contract.py` 的
`test_agent_寫的鍵與工作台寫的鍵不可以重疊`。
"""

import json
import sys
import time

from ..core import redact_obj

# 鍵名要符合 studio 的 `^[a-z0-9_-]{1,32}$`（`studio_admin.py` 的 `STORE_KEY`）。
KEY = "agent-activity"

# 留幾筆。**不是為了省空間**（body 上限 512KB，這裡連 1% 都用不到），
# 是為了讓畫面上那一條有邊界——沒有上限的話它會變成一份沒有人看的紀錄，
# 而使用者要的是「現在在做什麼」。
MAX_EVENTS = 30

# 這一版的形狀。瀏覽器那一側要照它讀，所以改形狀要連號一起改，
# 讓舊的前端讀到新的資料時**看得出來自己讀不懂**，而不是靜默顯示空白。
SCHEMA = 1


def _now():
    return time.strftime("%Y-%m-%dT%H:%M:%S%z")


class Feed:
    """agent 活動的環狀緩衝，整份寫進 `/api/store` 的 `agent-activity`。

    **每一個方法都不可以往外丟例外。** 這一層是裝飾品，它壞掉的時候
    使用者該失去的是那條動態，不是那支工具。
    """

    def __init__(self, wb, session=None, enabled=True, max_events=MAX_EVENTS):
        self.wb = wb
        self.enabled = enabled
        self.max_events = max_events
        # 誰在寫。**存指紋不存 cookie 值**——跟 ledger.py 同一條規則，
        # 而這一份還會被送到伺服器上，所以更不能存原值。
        self.who = getattr(session, "fingerprint", None)
        self.events = []
        self._warned = False
        self._loaded = False

    # ── 內部 ────────────────────────────────────────────────
    def _warn(self, why):
        """只警告一次。每個工具呼叫都印一行的話，真正的輸出會被淹掉。"""
        if self._warned:
            return
        self._warned = True
        print("⚠  動態寫不進工作台（%s）。工具本身不受影響；"
              "要關掉這個功能用 --no-activity。" % why, file=sys.stderr)

    def _load_once(self):
        """啟動後第一次寫之前，把別人留下的合併進來。

        **只做一次。** 每次都讀的話，一個工具呼叫要兩趟 HTTP，
        而換到的只是「多條 session 併行時少掉幾筆顯示用的紀錄」。
        """
        if self._loaded:
            return
        self._loaded = True
        try:
            got = self.wb.store_get(KEY)
        except Exception:                                       # noqa: BLE001
            return          # 讀不到就當空的開始，不警告——寫得進去才要緊
        val = (got or {}).get("value")
        if isinstance(val, dict) and val.get("v") == SCHEMA:
            old = val.get("events")
            if isinstance(old, list):
                self.events = [e for e in old if isinstance(e, dict)][-self.max_events:]

    def _flush(self):
        try:
            self.wb.store_put(KEY, {"v": SCHEMA, "events": self.events})
        except Exception as e:                                  # noqa: BLE001
            self._warn(e)

    # ── 對外 ────────────────────────────────────────────────
    def record(self, tool, ok=True, note=None, ref=None, args=None, result=None):
        """記一筆並送出去。回傳那一筆（關掉時回 None）。

        `note` 是給人看的一句話，不是參數傾印——參數裡可能有 prompt，
        而 prompt 可能很長也可能包含使用者不想留在伺服器上的東西。
        呼叫端自己決定要講什麼，這一層只負責遮罩與送出。
        """
        if not self.enabled:
            return None
        self._load_once()
        row = {"at": _now(), "tool": tool, "ok": bool(ok)}
        if note:
            # 截斷再遮罩：先截斷的話會把遮罩標記切一半。
            row["note"] = redact_obj(str(note))[:200]
        if ref:
            row["ref"] = str(ref)[:80]
        if self.who:
            row["who"] = self.who
        self.events.append(row)
        del self.events[:-self.max_events]
        self._flush()
        return row

    def clear(self):
        """把那條動態清空（使用者說「收工了」的時候用）。"""
        if not self.enabled:
            return
        self.events = []
        self._loaded = True     # 清空是明確的意圖，不要再把舊的合併回來
        self._flush()


def describe(tool, arguments, result):
    """把一次工具呼叫濃縮成一句人看得懂的話。

    **判準是「使用者在旁邊看，想知道的是什麼」**，不是「哪些欄位有值」。
    所以這裡是一張明表而不是通用的傾印：通用傾印會把 prompt 整段送上去，
    而那既吵又可能含有使用者不想留在伺服器上的東西。

    認不出來的工具回工具名本身——**不要回 None 然後在上層變成空白**，
    空白會讓人以為那一筆壞掉了。
    """
    a = arguments or {}
    r = result if isinstance(result, dict) else {}

    def _short(s, n=60):
        s = str(s or "").strip().replace("\n", " ")
        return (s[:n] + "…") if len(s) > n else s

    if tool == "video_quote":
        pts = ((r.get("estimate") or {}).get("points")
               if isinstance(r.get("estimate"), dict) else None)
        return ("報價：%s／%s%s" % (
            a.get("model") or "?", _short(a.get("prompt")),
            "　%s 點" % pts if pts is not None else ""))
    if tool == "video_confirm":
        return "送出影片（確認單 %s）" % _short(a.get("quote_id"), 24)
    if tool == "image_generate":
        return "生成圖片：%s／%s" % (a.get("model") or "?", _short(a.get("prompt")))
    if tool == "post_process":
        return "音軌後處理：%s → %s" % (_short(a.get("job_id"), 24),
                                        a.get("audio_style") or "?")
    if tool in ("video_fetch", "post_process_fetch"):
        return "取件：%s（%s bytes）" % (_short(r.get("path"), 40), r.get("bytes"))
    if tool == "asset_upload":
        return "上傳素材：%s" % _short(a.get("name") or a.get("path") or a.get("url"), 40)
    if tool == "asset_delete":
        return "刪除素材 %s" % _short(a.get("asset_id"), 30)
    if tool == "parse_shots":
        n = len(r.get("shots") or []) if isinstance(r.get("shots"), list) else "?"
        return "拆分鏡：%s 顆" % n
    if tool == "build_captions":
        return "產字幕：%s 句（%s）" % (r.get("cues"), r.get("format") or "?")
    if tool in ("store_put", "store_delete"):
        return "%s KV：%s" % ("寫入" if tool == "store_put" else "刪除",
                              _short(a.get("key"), 32))
    if tool in ("project_create", "project_rename", "project_delete",
                "project_add_item", "project_remove_item"):
        return {"project_create": "建立專案分組：%s" % _short(a.get("name"), 30),
                "project_rename": "專案分組改名：%s" % _short(a.get("name"), 30),
                "project_delete": "刪除專案分組",
                "project_add_item": "把作品放進分組",
                "project_remove_item": "把作品移出分組"}[tool]
    if tool == "wallet_topup_intent":
        return "建立付款頁：%s" % a.get("amount")
    if tool == "session_logout":
        return "登出"
    # 2026-11-03（cli-mcp-agent）：遠端 MCP 的新工具與常用唯讀工具
    if tool == "storyboard_quote":
        n = len(r.get("shots") or []) if isinstance(r.get("shots"), list) else "?"
        tot = r.get("total_points")
        return "分鏡報價：%s 鏡%s" % (n, "，合計 %s 點" % tot if tot is not None else "")
    if tool == "storyboard_ai_quote":
        return "AI 分鏡報價：%s 鏡%s" % (a.get("shots", 6), "，最多 %s 點" % r.get("charge_points")
                                       if r.get("charge_points") is not None else "")
    if tool == "storyboard_ai":
        return "AI 拆成 %s 鏡%s" % (len(r.get("shots") or []) if isinstance(r.get("shots"), list) else "?",
                                  "，實扣 %s 點" % r.get("charged_points") if r.get("charged_points") is not None else "")
    if tool == "shots_confirm":
        return "逐張送出：%s 張送件、%s 張等你核准" % (len(r.get("jobs") or []), len(r.get("pending") or []))
    if tool == "character_angles":
        return "角色多角度：%s（%s 個角度）" % (_short(a.get("name"), 20), len(a.get("angles") or []) or 4)
    plain = {"director_plan": "讀導演工作流與工作台現況", "list_models": "看模型目錄",
             "get_balance": "看額度", "list_assets": "看素材庫", "list_projects": "看專案分組",
             "estimate": "估價（免費）", "payer_state": "看付款方", "agent_pending_status": "查待核准的結果",
             "video_status": "查影片狀態", "video_wait": "等影片完成", "wallet_balance": "看本站點數"}
    if tool in plain:
        return plain[tool]
    return tool
