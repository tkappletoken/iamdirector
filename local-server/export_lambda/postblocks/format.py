"""畫面格式：比例與解析度（M1）。決定整條管線的畫面大小（W×H），其他積木都照它。

參數 from_spec：值一律從規格的 format 欄位來（R7 匯出面板的 01–06 在管），不能經 pipeline 改——
跟字卡內容、白閃時間同一條規則（只有一條驗過的路）。所以 catalog 不列這兩個參數，畫面上也不會出現第二個比例選單。"""
from .base import Block


class Format(Block):
    id = "format"
    label = "畫面格式"
    stage = "source"
    locked = True
    params = {"aspect": {"type": "enum", "values": ["16:9", "9:16", "1:1", "4:3", "3:4", "21:9"], "default": "16:9",
                         "from_spec": True},
              "resolution": {"type": "enum", "values": ["480p", "720p", "1080p"], "default": "1080p", "from_spec": True}}

    def size(self, p):
        import render
        return render.frame_size(p.get("aspect") or "16:9", p.get("resolution") or "1080p")
