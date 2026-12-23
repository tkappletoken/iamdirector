"""現有生成步驟登記成積木宣告（M0：只描述、不呼叫）。

照 release/next 0eb3b55 的程式碼如實寫：有什麼就寫什麼，只在前端的邏輯寫進 front_only。
gaps() 照 contract.grade 算出缺口；tests/test_filming_contract.py 把結果凍結成一張表，
**任何一格補齊了，那支測試會紅、要求更新表格**（也提醒去 plan 勾掉）——缺口清單不會默默過期。

api／mcp／cli 的每一個名字，測試都會去程式碼裡找（WORKBENCH_API∪LOCAL_API、MCP 工具表、CLI parser），
local_agent 跟 local/studio_local.AGENT_ALLOWED ∪ AGENT_FULL 比對（M2：AGENT_FULL 在「Agent 可用全部功能」
開關後面，預設關；這裡寫的是「開了之後叫得到」）。
"""
from . import contract, dialogue

GEN_BLOCKS = (
    {"id": "script", "line": "gen", "stage": "script", "label": "腳本（一句話 → 故事與分句）",
     "spends": False, "preview": "none", "qc": False, "redo": (),
     "api": (("POST", "/api/parse-shots"),), "mcp": ("parse_shots",), "cli": ("shots",), "local_agent": True,
     # M2 期 4：故事切句搬到後端（studio_tools.story_to_script；/api/parse-shots 與 create_work 收 story）
     "front_only": ()},
    {"id": "storyboard", "line": "gen", "stage": "storyboard", "label": "AI 分鏡（故事 → N 鏡）",
     "spends": True, "preview": "quote", "qc": False, "redo": (),
     "api": (("POST", "/api/storyboard/quote"), ("POST", "/api/storyboard")),
     "mcp": ("storyboard_ai_quote", "storyboard_ai"), "cli": ("storyboard",), "local_agent": True,
     "front_only": ()},
    {"id": "cast", "line": "gen", "stage": "cast", "label": "角色一致（角色卡、多角度參考、鎖臉）",
     "spends": True, "preview": "quote", "qc": False, "redo": ("step",),
     "api": (("POST", "/api/image-generate"), ("POST", "/api/check-refs")),
     "mcp": ("character_angles", "check_refs"), "cli": ("image create",), "local_agent": True,
     # M2 期 2：@名字展開與參考圖組裝搬到後端（cast_refs.py，送件帶 cast；開關 STUDIO_CAST_REFS 預設 legacy）
     "front_only": ()},
    {"id": "generate", "line": "gen", "stage": "generate", "label": "報價與送件（確認單、核准卡、預先授權）",
     "spends": True, "preview": "quote", "qc": False, "redo": ("shot",),
     "api": (("POST", "/api/estimate"), ("POST", "/api/generate"), ("POST", "/api/approvals"),
             ("POST", "/api/approvals/submit")),
     "mcp": ("estimate", "video_quote", "video_confirm", "request_approval", "submit_approved"),
     "cli": ("estimate", "video create", "pending"), "local_agent": True, "front_only": ()},
    {"id": "select", "line": "gen", "stage": "select", "label": "選片與重拍（多候選、挑定稿、壞段重抽）",
     "spends": True, "preview": "quote", "qc": False, "redo": (),
     "api": (), "mcp": (), "cli": (), "local_agent": False,
     "front_only": ("ui2 GATE：候選關卡與挑定稿", "ui2 bestOf／bestQc：挑最高分", "ui2 rerollMany／retakeGo：重抽")},
    {"id": "qc", "line": "gen", "stage": "qc", "label": "驗片（抽格評分）",
     "spends": True, "preview": "none", "qc": True, "redo": ("shot",),
     "api": (("POST", "/api/qc"), ("POST", "/api/qc/rate")), "mcp": ("video_qc", "qc_rate"),
     "cli": ("qc check", "qc rate"), "local_agent": True,
     "front_only": ("ui2 qcGate／needRetake：門檻與自動重拍迴圈",)},
    {"id": "sound", "line": "gen", "stage": "sound", "label": "配音與配樂",
     "spends": True, "preview": "quote", "qc": False, "redo": ("line",),
     "api": (("POST", "/api/audio/speech"), ("POST", "/api/audio/music")),
     "mcp": ("audio_speech_quote", "audio_music_quote", "audio_confirm"), "cli": ("audio speech", "audio music"),
     "local_agent": True, "front_only": ("ui2 placeMusic：配樂擺放",)},
    {"id": "publish", "line": "gen", "stage": "publish", "label": "上架準備（投稿包、YouTube）",
     "spends": False, "preview": "dry_run", "qc": True, "redo": ("step",),
     "api": (("POST", "/api/pitch/preview"), ("POST", "/api/youtube/uploads")),
     "mcp": ("pitch_preview", "pitch_create", "youtube_upload"), "cli": ("pitch preview", "youtube upload"),
     "local_agent": False, "front_only": ("ui2 seriesTitles：標題組字",)},
    {"id": "template", "line": "gen", "stage": "template", "label": "片型範本（目前只有迷因）",
     "spends": True, "preview": "quote", "qc": False, "redo": (),
     "api": (("POST", "/api/works/quote"), ("POST", "/api/works/create")),
     "mcp": ("quote_work", "create_work"), "cli": ("work create", "work quote"), "local_agent": True,  # M2 期 3
     "front_only": ()},
)


# 對白長片範本（對嘴第二階段 e）：只會展開成步驟（filming/dialogue.py），配音與對嘴的工具還沒開放，
# 所以 api／mcp／cli 都是空的、local_agent=false。開關 STUDIO_DIALOGUE_TEMPLATE 沒開就不列（不進 GEN_BLOCKS 凍結表）。
DIALOGUE_BLOCK = {
    "id": "dialogue", "line": "gen", "stage": "template", "label": "對白長片範本（台詞 → 配音 → 對嘴）",
    "spends": True, "preview": "dry_run", "qc": False, "redo": ("line",),
    "api": (), "mcp": (), "cli": (), "local_agent": False, "front_only": ()}


def _all():
    return GEN_BLOCKS + ((DIALOGUE_BLOCK,) if dialogue.enabled() else ())


def blocks():
    return [contract.check(b) for b in _all()]


def gaps():
    """{積木 id: {"A", "B", "gaps"}}，順序同 GEN_BLOCKS（開關開著時最後多 dialogue）。"""
    return {b["id"]: contract.grade(b) for b in _all()}
