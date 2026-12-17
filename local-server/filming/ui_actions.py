"""介面描述檔能引用的動作（M0：只是一張表，ui2 還沒讀它）。

描述檔不准寫網址或程式碼，只能寫這裡的動作名稱。每個動作對到：

    feature   agent_surface.FEATURES 的功能 id（同一套名字，Agent 的能力清單與介面共用）
    call      ui2 既有的對外掛勾「__X__.method」（渲染器之後經這個呼叫，不另寫一份功能）
    spend     none＝不花錢；confirm＝會走到既有的確認單或核准卡（描述檔只能打開它，不能跳過）
    label     預設按鈕文字
    local     True＝只在桌面本機（網頁版的 manifest 不帶這個動作）
    args      這個掛勾要一個參數時，從畫面上的哪個「目前選的」拿（ARG_KINDS）；拿不到時按鈕停用並寫原因，不會無聲失敗

NEVER_FEATURES 是描述檔永遠碰不到的功能：金鑰、錢包、儲值、權杖、登出、Agent 規則。
tests/test_filming_contract.py 雙向比對：功能 id 都在 agent_surface；call 的方法真的出現在 ui2.html 那個掛勾物件裡；
NEVER 的功能一個都不在表裡。
"""

ACTIONS = {
    "export.open":    {"feature": "export",        "call": "__R7__.open",           "spend": "confirm", "label": "匯出"},
    "blocks.move":    {"feature": "post_blocks",   "call": "__BLOCKS__.move",       "spend": "none",    "label": "調整積木順序"},
    "meme.load":      {"feature": "meme",          "call": "__MEME__.load",         "spend": "none",    "label": "迷因字卡",
                       "args": "current_work"},
    "sound.open":     {"feature": "tts",           "call": "__R6__.openSound",      "spend": "confirm", "label": "聲音"},
    "cast.turn":      {"feature": "cast",          "call": "__R6__.openTurn",       "spend": "confirm", "label": "角色多角度",
                       "args": "current_cast"},
    "puppet.open":    {"feature": "puppet",        "call": "__R6__.openPuppet",     "spend": "none",    "label": "人偶預演",
                       "args": "current_shot"},
    "previs.open":    {"feature": "previs",        "call": "__R4__.open",           "spend": "none",    "label": "3D 預演"},
    "takes.open":     {"feature": "retake",        "call": "__R5__.openTakes",      "spend": "none",    "label": "挑版本",
                       "args": "current_clip"},
    # 挑定稿：打開「還在等人挑」的那一格的挑版畫面。不接 __GATE__.pick——那是接力流程用的，會一直等到挑完才回來，
    # 從按鈕呼叫會留下一個沒人等的關卡列
    "gate.pick":      {"feature": "cand_gate",     "call": "__R5__.openTakes",      "spend": "none",    "label": "挑定稿",
                       "args": "pending_clip"},
    "approve.batch":  {"feature": "approval",      "call": "__BATCH_CONFIRM__.run", "spend": "confirm", "label": "一起確認"},
    "youtube.open":   {"feature": "youtube_upload", "call": "__YT__.open",          "spend": "none",    "label": "上架 YouTube"},
    "pitch.open":     {"feature": "pitch_package", "call": "__PITCH__.open",        "spend": "none",    "label": "投稿包"},
    "agent.open":     {"feature": "agent_activity", "call": "__AGENT_PANEL__.open", "spend": "none",    "label": "Agent 協作"},
    "mode.set":       {"feature": "workflow",      "call": "__SIMPLE__.setMode",    "spend": "none",    "label": "切換模式",
                       "args": "toggle_mode"},
    # 生成：只捲到「開拍」、把焦點放上去，不替人按（按下去照舊走報價→確認單／核准卡）
    "generate.open":  {"feature": "video_quote",   "call": "__GENERATE__.open",     "spend": "confirm", "label": "開拍"},
    # Agent 主迴圈面板（11-20）：看目前的拍片進度、回答主迴圈的提問、交片連結。主迴圈只在桌面本機，
    # local＝網頁版的 manifest 不帶（ui_schema.client_actions），網頁不顯示
    "agent.panel":    {"feature": "agent_activity", "call": "__AGENTRUN__.open",    "spend": "none",    "label": "Agent 拍片進度",
                       "local": True},
}
LOCAL_ONLY = tuple(k for k, v in ACTIONS.items() if v.get("local"))
# 參數從哪裡拿（畫面端 uiCtxResolve 照這張表；順序＝先看人目前選的，沒有再用備案）
ARG_KINDS = {
    "current_clip": "時間軸上選中的那一格（要有兩個以上版本）；沒選就用第一個有多個版本的格子",
    "pending_clip": "還在等人挑定稿的那一格；沒有就同 current_clip",
    "current_cast": "正在編輯的角色卡（要有照片）；沒有就用第一張有照片的角色卡",
    "current_shot": "正在編輯的那一鏡（要有參考影片、還沒轉人偶）；沒有就用第一個符合的鏡頭",
    "current_work": "目前打開的作品",
    "toggle_mode": "切到另一個模式（主線 ↔ 進階工作台）",
}

# 元件表（介面描述檔 v2，docs/ui-v2.md 第 6 節）：能放進版面（layout.main 的欄位、之後也能放進面板）的既有元件。
#   mount   inline＝能畫進一個容器；overlay＝全螢幕或對話框，只能當按鈕（用上面的動作表）
#   hook    ui2 既有的對外掛勾（tests/test_ui_v2.py 守：真的在 ui2.html 裡）
#   local   True＝只在桌面本機
# 第一期只列已經能畫進容器的幾個；之後每多一個 inline 元件，就是在掛勾上補 mount(el) 再加一列。
COMPONENTS = {
    "stage":        {"label": "主線目前這一步", "mount": "inline", "hook": "__SIMPLE__"},
    "agent_run":    {"label": "Agent 拍片進度", "mount": "inline", "hook": "__AGENTRUN__", "local": True},
    "film_preview": {"label": "交片預覽",       "mount": "inline", "hook": "__AGENTRUN__", "local": True},
    "approvals":    {"label": "核准卡",         "mount": "inline", "hook": "__APPROVALS__"},
}

NEVER_FEATURES = ("payer_key", "wallet", "topup", "agent_tokens", "logout", "agent_pending")
SPENDS = ("none", "confirm")


def get(name):
    return ACTIONS.get(name)
