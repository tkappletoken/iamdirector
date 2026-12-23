"""桌面本機的介面描述檔（好幾份、切換、一鍵回預設）：/api/local/ui-desc（filming-agent m2-adaptive-ui；docs/ui-compose.md）。

開關 STUDIO_LOCAL_UI_PROFILES／ui_profiles.json，預設 off；關著時 studio_local 不 import 這支（也就不 import filming）。

    <data_dir>/ui/<name>.json   {"name", "desc", "prefs", "answers", "notes", "saved_by": agent|human, "saved_at"}
    <data_dir>/ui/_active.json  {"name": 目前用的那一份, "by", "at"}（沒有＝預設框架）

    GET  /api/local/ui-desc            列出每一份（誰存的、何時、幾個面板、是不是現在用的）
    GET  /api/local/ui-desc?name=x     讀那一份
    GET  /api/local/ui-desc?questions=1   訪談題目（filming.ui_compose.questions）
    POST {op: "preview", answers}      只組不存（給「設定我的介面」預覽）
    POST {op: "save", name, answers}   用 filming.ui_compose 組出來再存；或 {op: "save", name, desc, prefs?} 直接存（一定先驗）
    POST {op: "edit", name, ops}       細部編輯（filming.ui_edit：每一步都驗，任一步不合法整批不套用）；Agent 可以
    POST {op: "copy", name, from}      把一份（例如 Agent 的工作稿 draft）存成另一個名字；Agent 可以
    POST {op: "activate", name}        人或 Agent：desc 寫進 /api/store 的 ui-desc、prefs 寫進 ui-prefs（M4 渲染器讀的鍵，5 秒內熱生效）
    POST {op: "reset"}                 人或 Agent：ui-desc、ui-prefs 都寫 null＝預設框架（M4 的語意）
    POST {op: "undo"}                  人或 Agent：回到上一版（每次 activate／reset／undo 之前都存一份 _prev 快照）
    POST {op: "delete", name}          **只有人**（刪了找不回來）；正在用的那份不能刪
    GET  ?onboarding=1                 第一次進來要不要先「打造你的介面」（引導開關開著、還沒套用過、也沒按跳過）
    POST {op: "skip_onboarding"}       「先用預設框架」：之後不再擋

核心架構（使用者 11-20 16:07「不要走允許」「我希望這就是核心架構」；docs/core-architecture.md）：
介面就是描述檔，Agent 經 MCP 直接寫、直接套用；安全網是「隨時回預設、還原上一步」，不是事前允許。
驗證跟 M0 同一個（filming.ui_schema.validate）。
只用標準庫與 filming。
"""
import json
import os

from filming import ui_profiles as _core
from filming.ui_profiles import (NAME_RE, MAX_PROFILES, HUMAN_ONLY, STORE_KEY, PREFS_KEY,  # noqa: F401
                                 _rec_out, _stamp, _now, _onboarding_hint, _applied_note)

# 邏輯在 filming/ui_profiles.py（網頁版共用同一份，④B）；這裡只留「存成 <data_dir>/ui/<name>.json」那一層。


def _dir(data_dir):
    d = os.path.join(data_dir, "ui")
    os.makedirs(d, mode=0o700, exist_ok=True)
    return d


def _write(path, obj):
    tmp = path + ".tmp"
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w", encoding="utf-8") as f:
        json.dump(obj, f, ensure_ascii=False)
    os.replace(tmp, path)


def _read(path):
    try:
        with open(path, encoding="utf-8") as f:
            return json.load(f)
    except (OSError, ValueError):
        return None


class FileStore:
    def __init__(self, data_dir):
        self.data_dir = data_dir

    def _p(self, name):
        return os.path.join(_dir(self.data_dir), name + ".json")

    def read(self, name):
        return _read(self._p(name))

    def write(self, name, obj):
        _write(self._p(name), obj)

    def exists(self, name):
        return os.path.exists(self._p(name))

    def remove(self, name):
        try:
            os.remove(self._p(name))
            return True
        except FileNotFoundError:
            return False

    def names(self):
        return [f[:-5] for f in os.listdir(_dir(self.data_dir)) if f.endswith(".json")]


def _names(data_dir):
    return _core._names(FileStore(data_dir))


def active(data_dir):
    return _core.active(FileStore(data_dir))


def onboarding_status(data_dir, enabled):
    return _core.onboarding_status(FileStore(data_dir), enabled)


def handle(method, body, *, who, data_dir, put, get=None, query=None, onboarding=False):
    """→ (HTTP 狀態碼, JSON)。put(key, value)／get(key) 讀寫 /api/store（studio_local 注入）。"""
    return _core.handle(method, body, who=who, store=FileStore(data_dir), put=put, get=get, query=query, onboarding=onboarding)
