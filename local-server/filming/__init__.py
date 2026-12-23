"""Filming Agent 的積木契約（plan 模組化完整性 plan_ea79c4，M0）。

M0 只新增、不接線：這個套件目前**沒有任何既有程式 import 它**（tests/test_filming_contract.py 的 AST 守衛守著）。
它把三條線（生成、後製、介面）要共用的規則寫成純資料與純函式：

    contract    一塊積木的宣告長什麼樣、怎麼評「Agent 叫得動」(A) 與「結果可以檢查」(B)
    qc_report   統一的品管報告形狀；qc.py 的判定、twist 偵測、投稿包規格檢查、後製積木退回事件都轉得過來
    registry    現有生成步驟登記成積木宣告（只描述、不呼叫），用來算缺口
    ui_actions  介面描述檔能引用的動作：功能 id → ui2 既有的 window.__X__.method
    ui_schema   介面描述檔的驗證器（只准 panel／button／step／text，動作只能用白名單 id）
    inbox       自我優化收件匣：shadow 差異、品管不合格、拍片 Agent 回報的卡點 → 待辦草稿
    dir_controls 導演控制：一鏡的場面調度、表演筆記、運鏡、景別 → 一鏡的生成輸入＋這家模型吃不到的 warnings

只准 import 標準庫與這個套件自己（桌面版附的 Python 沒有第三方套件）。
"""
