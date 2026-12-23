"""桌面版要打包的伺服器檔（唯一來源）。

    python -I local/server_manifest.py --json      印出 {"files": [...], "not_packed": {...}}（打包腳本照這個讀）

FILES 是逐檔列的；PACKAGES 是整個資料夾的 .py 都帶（新增一支不必回來改這裡），扣掉 NOT_PACKED。
tests/test_server_manifest.py 守：伺服器實際 import 得到的每一支都在清單裡、清單上的檔都存在、
NOT_PACKED 每一項都寫了理由而且沒被列進去。只用標準庫（桌面版附的 Python 沒有第三方套件）。
"""
import json
import os
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))

FILES = (
    "local/studio_local.py", "local/sqlite_store.py", "local/agent_exec.py", "local/ui_profiles.py",
    "local/server_manifest.py", "local/smoke_packaged.py",
    "local/work_frames.py",                          # 作品每一鏡的首尾幀與參考圖（STUDIO_WORK_FRAMES）
    "local/film_settings.py",                        # 長片／交片接縫開關的設定檔
    "local/chat_thread.py",                          # 對話即介面的對話串（STUDIO_UI_V2_CHAT）
    "local/provider_registry.py",                    # 供應商登錄表（STUDIO_PROVIDER_MODULES）
    "local/provider_decl.py", "local/provider_module.schema.json",   # 宣告式供應商模組的直譯器與格式
    "local/provider_flow.py",                        # 用對話建立供應商模組（draft／probe／save，P3）
    "local/comfyui_example.py",                      # ComfyUI 現成範例：使用者的工作流＋欄位對應 → 只連 127.0.0.1 的模組
    "local/provider_route.py",                       # 生成時可以選供應商：送件、查狀態、下載交給存好的模組（P4）
    "local/local_media.py", "local/local_youtube.py", "local/local_pitch.py",   # YouTube 上架與投稿包（STUDIO_LOCAL_YOUTUBE／STUDIO_LOCAL_PITCH）
    "youtube_api.py", "youtube_core.py", "pitch_core.py",                      # 跟網頁版同一份（只用標準庫）
    "upstream.py", "studio_store.py", "agent_tx.py", "scene_spec.py", "studio_tools.py", "storyboard.py", "qc.py", "page_strip.py", "chat_rules.py", "shot_dirctl.py",
    "export_spec.py", "templates.py", "cast_refs.py", "shot_controls.py", "post_fx.py", "takes.py", "gen_retry.py", "approvals.py",
    "text_prop.py",                                  # 打字就生道具（STUDIO_TEXT_PROP_AI，本機 /api/text-prop 用到）
    "outpaint.py",                                   # 畫面外擴（本機 /api/image-outpaint 用到才載入）
    "asr.py",                                        # 語音轉文字的共用層（/api/transcribe，網頁版同一份）
    "job_timings.py",                                # 實際耗時 → 預估等待時間（STUDIO_ETA_HINT）
    "auto_edit.py",                                  # 一鍵粗剪與剪輯指令（STUDIO_AUTO_EDIT）
    "my_sfx.py",                                     # 我的音效（匯入、改名、標籤、刪除）
    "sfx_providers.py",                              # 串接外部音效庫（使用者自己的金鑰）
    "line_timing.py",                                # 分鏡分段秒數與台詞提醒（STUDIO_LINE_TIMING）
    "scene_angles.py",                               # 場景表的多角度與全景（STUDIO_SCENE_ANGLES）
    "sfx_library.py", "sfx_library.json",            # 音效庫與配樂對拍（STUDIO_SFX_LIBRARY）；音檔讀 STUDIO_SFX_DIR，不在這份清單
    "video_edit.py",                                 # 改片（STUDIO_VIDEO_EDIT），跟網頁版同一份
    "export_lambda/render.py", "export_lambda/twist.py", "scripts/export_local.py",
    "ui2.html",
    "previs/editor.js", "previs/core.js", "previs/vendor/three.module.min.js", "previs/vendor/OrbitControls.js",
    "previs/vendor/TransformControls.js", "previs/vendor/mp4-muxer.mjs",
    "fonts/NotoSansTC-Bold.otf", "fonts/OFL.txt", "fonts/README.md",
    # 動作參考的內建模板（STUDIO_MOTION_REF；scripts/render_motion_templates.py 渲染，清單在 cli/appletoken/core/motion_templates.py）
    "motion_templates/walk.mp4", "motion_templates/run.mp4", "motion_templates/turn.mp4",
    "motion_templates/approach.mp4", "motion_templates/pace.mp4",
)
PACKAGES = ("filming", "export_lambda/postblocks", "cli/appletoken")
NOT_PACKED = {
    "local/dev_fake_upstream.py": "開發用，不進 App（手動測試與測試用的假上游；export-oss 另外帶）",
    "cli/appletoken/mcp/server.py": "stdio MCP 伺服器要 MCP SDK，桌面版附的 Python 沒有；本機 /mcp 只用 tools.py",
    "cli/appletoken/cli/__init__.py": "命令列（appletoken 指令），桌面版不用",
    "cli/appletoken/cli/commands.py": "命令列，桌面版不用",
    "cli/appletoken/cli/doctor.py": "命令列，桌面版不用",
    "cli/appletoken/cli/ledger.py": "命令列，桌面版不用",
    "cli/appletoken/cli/main.py": "命令列，桌面版不用",
    "cli/appletoken/cli/output.py": "命令列，桌面版不用",
}


def package_files(root=ROOT):
    out = set()
    for pkg in PACKAGES:
        for base, dirs, names in os.walk(os.path.join(root, pkg)):
            dirs[:] = sorted(d for d in dirs if d != "__pycache__")
            out |= {os.path.relpath(os.path.join(base, n), root).replace(os.sep, "/") for n in names if n.endswith(".py")}
    return out


def server_files(root=ROOT):
    """要打包的檔（相對路徑、/ 分隔、排好序）。"""
    return sorted((set(FILES) | package_files(root)) - set(NOT_PACKED))


if __name__ == "__main__":
    if sys.argv[1:] != ["--json"]:
        sys.exit("用法：python -I local/server_manifest.py --json")
    print(json.dumps({"files": server_files(), "not_packed": NOT_PACKED}, ensure_ascii=False))
