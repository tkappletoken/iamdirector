"""畫面用的積木描述（plan_ea79c4 m5-ui-post P1）：只給 catalog() 帶出去，**編譯與渲染完全不讀這支**。

三份資料：

    LABELS          每一塊積木每個參數的名稱，enum 再給每個值的 {label, note}——畫面照這份畫，不在 ui2 寫死
                    （tests/test_post_panel.py 守：每塊積木每個參數都有、enum 的值跟參數表一一對上）
    PANEL           匯出面板（R7）的段落：每一欄是匯出規格的哪個欄位（field）、用什麼控制項、有哪些值
                    field 用匯出規格的路徑（format.fit、subtitles、disclosure.on…）或 client.<積木>／series.<欄位>，
                    ui2 照 field 寫回它自己的狀態，送出的 body 還是同一個 snapshot 組的
    CLIENT_BLOCKS   只在瀏覽器套用的積木（送出前改匯出規格，伺服器沒有對應的編譯掛勾，所以不放進 REGISTRY／blocks）：
                    配樂鋪滿（bedify）、接縫（seamShift）、片頭片尾範本（seriesTitles）

這支只准是資料（不 import 任何東西），Lambda、桌面版、伺服器三邊同一份。
"""

LABELS = {
    "twist_detect": {"twist": {"name": "反轉點"}, "hint_weight": {"name": "提示詞秒數的權重"},
                     "hint_fallback": {"name": "偵測不到時用提示詞的秒數"}},
    "seam_check": {"threshold": {"name": "接縫門檻（SSIM）"}},
    "format": {},
    "clip_trim": {},
    "fps": {"fps": {"name": "影格率", "values": [{"value": 24, "label": "24 fps"}, {"value": 25, "label": "25 fps"},
                                               {"value": 30, "label": "30 fps"}]}},
    "fit": {"mode": {"name": "畫面", "values": [{"value": "pad", "label": "補黑邊", "note": "畫面完整，比例不同時上下或左右補黑"},
                                              {"value": "crop", "label": "裁切填滿", "note": "不留黑邊，邊緣會被裁掉一點"}]}},
    "transition": {"duration": {"name": "轉場長度（秒）"},
                   "style": {"name": "轉場", "values": [
                       {"value": "drop_first", "label": "去掉重複格", "note": "串接的下一鏡去掉跟上一鏡重複的第一格，不加效果"},
                       {"value": "fade", "label": "淡入淡出"}, {"value": "dissolve", "label": "溶接"},
                       {"value": "fadeblack", "label": "經過黑場"}, {"value": "fadewhite", "label": "經過白場"},
                       {"value": "smoothleft", "label": "往左滑"}, {"value": "smoothright", "label": "往右滑"}]}},
    "concat": {},
    "pad_black": {},
    # items 是一串物件：fields 是每一欄的名稱（enum 再給 values），max 是最多幾段（畫面上的字跟 ui2 原本寫死的一字不差）
    "white_flash": {"items": {"name": "白色閃光", "fields": {"start": {"name": "開始"}, "end": {"name": "結束"}}}},
    "meme_captions": {"items": {"name": "迷因字卡", "max": 20, "fields": {
        "text": {"name": "字卡文字", "max": 40, "placeholder": "字卡文字（40 字以內）"},
        "start": {"name": "開始", "note": "秒數，或 twist、twist+0.3、end-1"},
        "end": {"name": "結束", "note": "秒數，或 twist、twist+0.3、end-1"},
        "pos": {"name": "位置", "values": [{"value": "top", "label": "上"}, {"value": "middle", "label": "中"},
                                         {"value": "bottom", "label": "下"}]},
        "style": {"name": "樣式", "values": [{"value": "meme", "label": "白字黑邊"}, {"value": "memebox", "label": "黑字白底"}]}}}},
    "video_fade": {"fade_in": {"name": "淡入（秒）"}, "fade_out": {"name": "淡出（秒）"}},
    "disclosure": {"disclosure": {"name": "AI 揭露片尾"}},
    "subtitles": {"mode": {"name": "字幕", "values": [
                      {"value": "burn", "label": "燒進畫面", "note": "字直接畫在影像上，任何播放器都看得到"},
                      {"value": "srt", "label": "另附 SRT", "note": "影像乾淨；另給一個字幕檔，mp4 裡也帶一條可關的字幕軌"},
                      {"value": "both", "label": "兩種都要", "note": "燒進畫面，同時另附 SRT（上架平台要字幕檔時用）"},
                      {"value": "none", "label": "不加字幕", "note": "只輸出畫面與聲音"}]},
                  "font_scale": {"name": "字級（畫面高度的比例）"}, "margin_v": {"name": "離底邊（畫面高度的比例）"}},
    "titles": {"titles": {"name": "片頭片尾字卡"}},
    "audio_clip": {},
    "audio_fade": {},
    "music_duck": {"amount": {"name": "壓低多少", "values": [{"value": "light", "label": "輕"}, {"value": "medium", "label": "中"},
                                                         {"value": "strong", "label": "重"}]},
                   "release": {"name": "回復時間（毫秒）"}},
    "mix": {},
    "loudness": {"target": {"name": "標準", "values": [{"value": "youtube", "label": "YouTube（-14 LUFS）"},
                                                     {"value": "broadcast", "label": "廣播（-23 LUFS）"},
                                                     {"value": "podcast", "label": "Podcast（-16 LUFS）"}]}},
    "encode": {"container": {"name": "檔案格式", "values": [{"value": "mp4", "label": "MP4"}, {"value": "webm", "label": "WebM"}]},
               "crf": {"name": "畫質（CRF，越小越好）"},
               "audio_bitrate": {"name": "聲音位元率", "values": [{"value": "auto", "label": "自動"}, {"value": "128k", "label": "128k"},
                                                             {"value": "160k", "label": "160k"}, {"value": "192k", "label": "192k"},
                                                             {"value": "256k", "label": "256k"}]}},
    "color_grade": {"preset": {"name": "風格", "values": [{"value": "none", "label": "不套"}, {"value": "warm", "label": "暖色"},
                                                       {"value": "cool", "label": "冷色"}, {"value": "vivid", "label": "鮮豔"},
                                                       {"value": "mono", "label": "黑白"}, {"value": "film", "label": "底片"}]},
                    "brightness": {"name": "亮度"}, "contrast": {"name": "對比"}, "saturation": {"name": "飽和度"},
                    "gamma": {"name": "Gamma"}},
    "watermark": {"kind": {"name": "種類", "values": [{"value": "text", "label": "文字"}, {"value": "image", "label": "圖片 logo"}]},
                  "text": {"name": "文字"}, "logo": {"name": "logo 素材"},
                  "position": {"name": "位置", "values": [{"value": "tl", "label": "左上"}, {"value": "tr", "label": "右上"},
                                                        {"value": "bl", "label": "左下"}, {"value": "br", "label": "右下"},
                                                        {"value": "center", "label": "正中間"}]},
                  "size": {"name": "大小（畫面寬度的比例）"}, "opacity": {"name": "不透明度"},
                  "margin": {"name": "邊距（畫面寬度的比例）"}, "start": {"name": "開始（秒）"}, "end": {"name": "結束（秒，空白＝到片尾）"}},
    "speed": {"factor": {"name": "倍速"}},
    "dub_align": {"mode": {"name": "放不下時", "values": [{"value": "fit", "label": "先加速，還是放不下才剪尾巴"},
                                                     {"value": "trim", "label": "不加速，直接剪到那一鏡結尾"}]},
                  "max_speed": {"name": "最多加速幾倍"}},
    "cover": {"at": {"name": "取第幾秒（空白＝自動挑）"},
              "width": {"name": "寬度", "values": [{"value": 320, "label": "320"}, {"value": 480, "label": "480"},
                                                 {"value": 720, "label": "720"}, {"value": 1080, "label": "1080"}]},
              "format": {"name": "圖檔格式", "values": [{"value": "jpg", "label": "JPG"}, {"value": "png", "label": "PNG"}]},
              "dark": {"name": "太暗的門檻"}, "flat": {"name": "整片同色的門檻"}},
    # P7（開關 STUDIO_POST_FX）：沒開時這三塊不在 REGISTRY，catalog 不會帶出這幾行
    "dizzy": {"shots": {"name": "第幾鏡（逗號分開）"}, "seconds": {"name": "持續幾秒"},
              "shake": {"name": "晃動", "values": [{"value": "light", "label": "輕"}, {"value": "medium", "label": "中"},
                                                 {"value": "strong", "label": "重"}]},
              "flash": {"name": "閃一下白"}, "heartbeat": {"name": "心跳聲"}},
    "blink": {"seams": {"name": "第幾個接縫（逗號分開）"}},
    "ripple": {"seams": {"name": "第幾個接縫（逗號分開）"}, "seconds": {"name": "波動幾秒"}},
}

# 只在瀏覽器套用的積木：送出前改匯出規格（伺服器照常收到改好的 audio／video／titles）
CLIENT_BLOCKS = [
    {"id": "seam_trim", "label": "接縫處理", "stage": "source", "default": True, "locked": True,
     "doc": "串接的下一鏡去掉開頭跟上一鏡重複的那一格，原聲段頭尾淡入淡出（0.15 秒）",
     "params": {}, "labels": {}},
    {"id": "music_bed", "label": "配樂循環鋪滿", "stage": "audio", "default": False, "locked": False,
     "doc": "A2 第一段配樂從 0 鋪到 V1 結尾、循環、結尾淡出 1 秒",
     "params": {"on": {"type": "bool", "default": False}},
     "labels": {"on": {"name": "配樂", "values": [{"value": True, "label": "A2 第一段配樂循環鋪滿全片，結尾淡出"},
                                                 {"value": False, "label": "照時間軸上的配樂"}]}}},
    {"id": "series_titles", "label": "片頭片尾範本", "stage": "text", "default": True, "locked": False,
     "doc": "這一集的節目、季、集、標題 → 片頭字卡（2.5 秒）；片尾台詞＋下集預告 → 片尾字卡（3.5 秒）",
     "params": {"open_seconds": {"type": "number", "default": 2.5}, "end_seconds": {"type": "number", "default": 3.5}},
     "labels": {"open_seconds": {"name": "片頭字卡秒數"}, "end_seconds": {"name": "片尾字卡秒數"}}},
]

# 匯出面板（R7）的段落。control：seg（單選鈕）、cards（大卡片單選）、switch、text、number、area、custom（交給 ui2 原本那一段）
# texts：custom 欄位畫面上的固定字（{n}、{where}、{start}、{end} 由 ui2 代入）；不是新的 control，catValidate 照舊認得
# field：匯出規格的路徑；series.* 是「這一集」的資料（片頭片尾範本的輸入），client.<id> 是瀏覽器積木的開關
PANEL = [
    {"no": "01", "title": "規格", "fields": [
        {"field": "format.aspect", "block": "format", "control": "seg", "label": "比例",
         "values": [{"value": "16:9", "label": "16:9 橫的"}, {"value": "9:16", "label": "9:16 直的"}, {"value": "1:1", "label": "1:1 方的"}]},
        {"field": "format.resolution", "block": "format", "control": "seg", "label": "解析度",
         "values": [{"value": "480p", "label": "480p"}, {"value": "720p", "label": "720p"}, {"value": "1080p", "label": "1080p"}]},
        {"field": "format.fps", "block": "fps", "param": "fps", "control": "seg", "label": "影格率"},
        {"field": "format.fit", "block": "fit", "param": "mode", "control": "seg", "label": "畫面"},
        {"field": "client.music_bed", "block": "music_bed", "param": "on", "control": "switch", "label": "配樂"},
        # 輸出格式：R7 不畫（網頁固定 mp4，桌面版照編碼器能力），但它是匯出面板管的——PB3 的積木清單不該再給一個改的地方
        {"field": "encode.container", "block": "encode", "param": "container", "control": "custom", "label": "輸出格式"}]},
    {"no": "02", "title": "字幕", "fields": [
        {"field": "subtitles", "block": "subtitles", "param": "mode", "control": "cards", "label": "字幕"}]},
    {"no": "03", "title": "AI 揭露片尾", "fields": [
        {"field": "disclosure.on", "block": "disclosure", "control": "switch", "label": "AI 揭露片尾",
         "values": [{"value": True, "label": "加在片尾"}, {"value": False, "label": "不加"}]},
        {"field": "disclosure.text", "block": "disclosure", "control": "text", "label": "揭露文字", "max": 200,
         "placeholder": "只寫中性事實，例如：本片部分畫面使用 AI 生成工具製作。"}]},
    {"no": "04", "title": "授權檢查", "fields": [{"field": "rights", "control": "custom", "label": "授權檢查", "texts": {
        "ok": "沒有問題", "warn": "{n} 項要確認", "where": "V1 第 {where} 段", "ack": "我確認過這些素材可以用在這部片",
        "clean": "用到的參考圖都標了來源，第三方素材都標了可商用。"}}]},
    {"no": "05", "title": "這一集", "fields": [
        {"field": "series.show", "block": "series_titles", "control": "text", "label": "節目", "max": 40, "placeholder": "例：我的頻道名稱"},
        {"field": "series.season", "block": "series_titles", "control": "number", "label": "季", "min": 1, "max": 999},
        {"field": "series.episode", "block": "series_titles", "control": "number", "label": "集", "min": 1, "max": 999},
        {"field": "series.title", "block": "series_titles", "control": "text", "label": "標題", "max": 60,
         "placeholder": "例：追落葉（片頭字卡、上架標題）"},
        {"field": "series.ending", "block": "series_titles", "control": "text", "label": "片尾台詞", "max": 60,
         "placeholder": "例：明天也一起玩吧！"},
        {"field": "series.next", "block": "series_titles", "control": "text", "label": "下集預告", "max": 60,
         "placeholder": "選填，例：南瓜湯大作戰"},
        {"field": "series.openOn", "block": "series_titles", "control": "switch", "label": "片頭字卡"},
        {"field": "series.endOn", "block": "series_titles", "control": "switch", "label": "片尾字卡"},
        {"field": "series.publish", "control": "custom", "label": "上架說明與標籤"}]},
    {"no": "06", "title": "迷因字卡", "fields": [
        {"field": "captions", "block": "meme_captions", "param": "items", "control": "custom", "label": "迷因字卡",
         "texts": {"on": "燒進畫面", "off": "不加", "add": "＋ 加一段字卡", "del": "刪掉這段字卡", "row": "第 {n} 段字卡"}},
        {"field": "effects.white_flash", "block": "white_flash", "param": "items", "control": "custom", "label": "白閃",
         "texts": {"label": "白色閃光（{start} → {end}）"}},
        {"field": "twist", "block": "twist_detect", "param": "twist", "control": "custom", "label": "反轉點",
         "texts": {"redo": "重新偵測", "detecting": "量反轉點中…",
                   "none": "還沒有反轉點：字卡用了 twist 的話要先拖時間軸上的 ▼，或在上面填秒數"}},
        {"field": "meme.one_click", "control": "custom", "label": "一鍵匯出迷因（9:16 1080p）"}]},
]
