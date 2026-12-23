"""每一鏡的導演控制給 Agent 寫（dirctl-mcp）：完整選項表、寫一鏡的 dc（留上一版、null＝清掉、undo 換回）、
3D 預演站位換算成 blocking 草稿。桌面本機（local/studio_local.py）與網頁版（studio_admin，STUDIO_WEB_DIRCTL_MCP）共用
（功能對齊 ④D，plan agent_b38981；從 studio_local 搬出來，行為一行不變）。

核心架構（使用者 11-20 16:08）：Agent 經 MCP 直接寫、不走允許；安全網是回預設（dc=null）與還原（undo）。都不花錢。
作品那一格分鏡存在 /api/store 的 sb_<專案>（studio_store.board_key）；呼叫端給同一個交易的 conn。
只用標準庫、shot_controls、studio_store；filming 在函式裡才載入（studio_local 開關關著時不 import filming）。
"""
import re

import shot_controls
import studio_store
from shot_controls import DC_BLOCK_KEYS, DC_KEYS, dc_clean, dc_controls, dc_desc

_PREVIS_KEY = re.compile(r"^[a-z0-9_-]{1,32}$")
_PREVIS_SID = re.compile(r"^[a-z0-9]{4,}$")
NEED_DC = "要給 dc（物件，或 null＝清掉），或 undo: true"
WRITTEN_NOTE = "已寫入這一鏡；送件時有 dc 就帶（跟畫面開關無關）。開著的導演台幾秒內自動重讀這一格"


def shot_index(board, shot):
    if isinstance(shot, int) and not isinstance(shot, bool):
        return shot - 1 if 1 <= shot <= len(board) else None
    if isinstance(shot, str) and shot:
        for i, s in enumerate(board):
            if isinstance(s, dict) and s.get("sid") == shot:
                return i
    return None


def previs_keys(pid, sid):
    """一鏡的預演場景存在哪（＝ui2 STUDIO-R4 的 suffixNow／shotKey）：('previs-<專案前 8 碼>-<sid>' 或 '', 舊的整個專案一鍵)。"""
    seg = re.sub(r"[^0-9a-z]", "", str(pid or ""), flags=re.I)[:8].lower()
    suffix = "-" + seg if seg else ""
    k = "previs" + suffix + "-" + str(sid or "")
    return (k if _PREVIS_KEY.match(k) and _PREVIS_SID.match(str(sid or "")) else ""), "previs" + suffix


def catalog_full(base):
    """Agent 的 dirctl_catalog：導演台選項表再多帶景別、角度、走位、機位（常數只取 filming 那一份）。"""
    from filming import dir_controls as D      # 只在 Agent 要完整選項表時載入
    return dict(base, director={
        "sizes": dict(D.SIZE_IDS), "angles": dict(D.ANGLES), "xs": dict(D.XS), "depths": dict(D.DEPTHS),
        "facings": dict(D.FACINGS), "rigs": {k: list(v) for k, v in D.RIG_SIZES.items()},
        "limits": {"name": D.MAX_NAME, "note": D.MAX_NOTE, "notes": D.MAX_NOTES, "actors": D.MAX_ACTORS,
                   "prompt": D.MAX_PROMPT},
        "dc_keys": list(DC_KEYS), "blocking_keys": list(DC_BLOCK_KEYS)})


def parse_write(body):
    """→ (pid, shot, new, undo) 或 (None, (狀態碼, body))。new 已驗過、記成 Agent 寫的。"""
    from filming import dir_controls as D
    body = body if isinstance(body, dict) else {}
    pid, shot = body.get("project_id"), body.get("shot")
    undo = body.get("undo") is True
    if not undo and "dc" not in body:
        return None, (400, {"error": NEED_DC})
    new = body.get("dc")
    if not undo and new is not None:
        try:
            new = dict(dc_clean(new), by="agent")     # 經這支寫進來的就是 Agent 寫的，不收呼叫端自稱
            D.check(dc_desc(new))                  # 跟送件時組句同一道驗證
            shot_controls.check(dc_controls(new))
        except (ValueError, shot_controls.ControlsError) as e:
            return None, (400, {"error": "dc 不合法：%s" % e})
    return (pid, shot, new, undo), None


def write(conn, uid, pid, shot, new, undo):
    """寫一鏡的 dc：讀、改、寫在同一個交易。dc=None 清掉；undo 換回 dc_prev。
    → (回應, 寫之前的 {dc, dc_prev}, 寫之後的 {dc, dc_prev})；後兩個給網頁版存檔時三方比對（studio_store.AgentWrites）。"""
    studio_store._check_pid(pid)
    key = studio_store.board_key(pid)
    board = studio_store.kv_get(conn, uid, key).get("value")
    if not isinstance(board, list) or not board:
        raise studio_store.StoreError(404, "not_found", "找不到這部作品的分鏡")
    idx = shot_index(board, shot)
    if idx is None:
        raise studio_store.StoreError(404, "no_shot", "這部作品沒有這一鏡（shot 用 1 起算的第幾鏡，或 sid）")
    sh = dict(board[idx])
    before = {"dc": sh.get("dc"), "dc_prev": sh.get("dc_prev")}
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
    return ({"key": key, "shot": idx + 1, "sid": sh.get("sid"), "dc": sh.get("dc"), "prev": prev}, before,
            {"dc": sh.get("dc"), "dc_prev": sh.get("dc_prev")})


def parse_t(body):
    t = (body if isinstance(body, dict) else {}).get("t", 0)
    if isinstance(t, bool) or not isinstance(t, (int, float)) or not 0 <= t <= 30:
        return None
    return t


def blocking_read(conn, uid, pid, shot):
    """→ (idx, 那一鏡, 場景鍵, 場景或 None)。"""
    studio_store._check_pid(pid)
    board = studio_store.kv_get(conn, uid, studio_store.board_key(pid)).get("value")
    if not isinstance(board, list) or not board:
        raise studio_store.StoreError(404, "not_found", "找不到這部作品的分鏡")
    idx = shot_index(board, shot)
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


def blocking_draft(idx, sh, key, scene, t):
    """一鏡的 3D 預演站位 → blocking 草稿（不寫入）。→ (狀態碼, {shot, sid, scene_key, t, blocking, notes, dc, prev[, error]})：
    dc＝原本的 dc＋合併後的 blocking（mergeBlocking 同一份規則；不含 by），照寫入同一道驗證；不合法時 dc 是 null、error 說原因。"""
    from filming import dir_controls as D, previs_blocking as PB
    if not isinstance(scene, dict):
        return 404, {"error": "這一鏡還沒有 3D 預演場景（先在畫面上開 3D 預演擺好人偶）", "sid": sh.get("sid")}
    res = PB.blocking_from_scene(scene, t)
    prev = sh.get("dc") if isinstance(sh.get("dc"), dict) else None
    out = {"shot": idx + 1, "sid": sh.get("sid"), "scene_key": key, "t": t, "blocking": res["blocking"],
           "notes": res["notes"], "dc": None, "prev": prev}
    if not res["blocking"]:
        out["error"] = "預演裡沒有看得到、有名字的人偶" + ("：" + "、".join(res["notes"]) if res["notes"] else "")
        return 200, out
    dc = {k: v for k, v in (prev or {}).items() if k != "by"}
    dc["blocking"] = PB.merge((prev or {}).get("blocking"), PB.flat(res["blocking"]))
    try:
        dc = dc_clean(dc)
        D.check(dc_desc(dc))                       # 跟 shot-dirctl、送件時組句同一道驗證
        shot_controls.check(dc_controls(dc))
    except (ValueError, shot_controls.ControlsError) as e:
        out["error"] = "合併後的導演控制不合法：%s" % e
        return 200, out
    out["dc"] = dc
    return 200, out
