"""登入身分從哪裡來。

2026-11-03（計畫 iamdirector-appletoken_f9b1fe P3／P5）：studio 與 AppleToken 切割，
登入改成**本站帳號**。認證是 studio 自己發的 session cookie（`studio_session`，
`membership_web.SESSION_COOKIE`），client 要做的就是把那顆 cookie 帶上。
以前那顆主站的 `appletoken_session` 現在 studio 一概不認（回 401）。

順序：IAMDIRECTOR_TOKEN > APPLETOKEN_SESSION > ~/.appletoken/session.toml > 錯誤。

**2026-11-03 起預設用 Agent 權杖**（`iad_…`，在工作台「Agent 協作」發）：`at login` 貼一次，
存進設定檔的 `token = "…"`。權杖可撤銷、可限 scope、可設每日上限；cookie 等於整個登入身分。
舊的 `session = "<studio_session cookie>"` 照樣能用（相容），但不再是建議做法。

**刻意沒有 --session 這種命令列參數。** 原本 API Key 有 `--api-key`（附警告），
但這個值的爆炸半徑是整個帳號，而命令列參數會進 shell history。
少一條路，就少一個之後要解釋為什麼當初留著的地方。

設定檔長這樣（多組用 profile）：

    default = "me"

    [profiles.me]
    session = "<在瀏覽器登入工作台後，那顆 studio_session cookie 的值>"
    cookie_name = "studio_session"                      # 省略就是這個
    base_url = "https://iamdirector.app"                # 省略就是這個
"""

import os
import stat
import tomllib
from pathlib import Path

from .errors import ConfigError
from .redact import fingerprint, register_secret

# 2026-11-03（cli-mcp-agent a6）：站搬到 iamdirector.app。舊網址用 --base-url 或設定檔的 base_url 指定。
DEFAULT_BASE_URL = "https://iamdirector.app"
# 本站 session cookie 的名字。**照 membership_web.SESSION_COOKIE 抄**——
# tests/test_cli_contract.py 拿兩邊比對，對不上會紅（名字送錯的症狀是 401
# 「沒有登入身分」，讀起來像過期，不像用錯名字）。
DEFAULT_COOKIE_NAME = "studio_session"
# Agent 權杖的前綴（studio_admin 那側 agent_tokens.PREFIX，test_cli_contract 比對）。
TOKEN_PREFIX = "iad_"
# 切割之前（SSO 時代）的 cookie 名。只拿來在 401 時提醒「你手上是舊的那顆」。
LEGACY_COOKIE_NAME = "appletoken_session"

CONFIG_DIR = Path(os.environ.get("APPLETOKEN_HOME", str(Path.home() / ".appletoken")))
CONFIG_PATH = CONFIG_DIR / "session.toml"

_HOWTO = (
    "跑 `at login`，貼上工作台「Agent 協作」發的權杖（iad_…）；或 export IAMDIRECTOR_TOKEN。"
    "（舊做法：把 %s cookie 寫進 %s 的 session，或 export APPLETOKEN_SESSION。）"
    "權杖與 cookie 都等於你的身分，不要貼進聊天視窗或任何會被記錄的地方。"
    % (DEFAULT_COOKIE_NAME, CONFIG_PATH)
)


class Session:
    def __init__(self, value, base_url=DEFAULT_BASE_URL,
                 cookie_name=DEFAULT_COOKIE_NAME, source="?", profile=None, kind=None,
                 register=True):
        self.value = value
        # "token"（Agent 權杖，iad_ 開頭）或 "cookie"（舊的 studio_session）。沒指定就看值的形狀。
        self.kind = kind or ("token" if str(value).startswith(TOKEN_PREFIX) else "cookie")
        self.base_url = base_url.rstrip("/")
        self.cookie_name = cookie_name
        self.source = source
        self.profile = profile
        # 一登記進來，之後所有輸出都會自動遮掉它——包含最外層那個
        # 「未預期的例外」處理，那正是最容易漏的地方。
        # register=False 只給伺服器端的遠端 MCP：那邊每個請求一把別人的權杖，
        # 登記進這張全域表會讓它無限長大、把每一把明文留在記憶體裡（2026-11-03 安全審查）。
        # 那條路改成請求範圍內自己遮（studio_mcp._content）。
        if register:
            register_secret(value)

    @property
    def fingerprint(self):
        """sha256 前 8 碼。用來說「我讀到的是這一顆」而不用把值講出來。"""
        return fingerprint(self.value)

    def cookie_header(self):
        return "%s=%s" % (self.cookie_name, self.value)

    def auth_headers(self):
        """這一個身分要帶哪些標頭。權杖走 Authorization，cookie 走 Cookie——**只帶一種**。"""
        if self.kind == "token":
            return {"Authorization": "Bearer %s" % self.value}
        return {"Cookie": self.cookie_header()}

    def __repr__(self):
        # 刻意不含 value：repr 會出現在 traceback 裡。
        return "<Session %s source=%s>" % (self.fingerprint, self.source)


def _read_config():
    if not CONFIG_PATH.exists():
        return None, None
    try:
        data = tomllib.loads(CONFIG_PATH.read_text(encoding="utf-8"))
    except (OSError, tomllib.TOMLDecodeError) as e:
        raise ConfigError("讀不開 %s：%s" % (CONFIG_PATH, e))
    mode = stat.S_IMODE(CONFIG_PATH.stat().st_mode)
    warning = None
    if mode & 0o077:
        warning = ("%s 的權限是 %o，同機器上的其他使用者讀得到——"
                   "而這個檔案裡放的是你的登入身分。請 chmod 600。" % (CONFIG_PATH, mode))
    return data, warning


def resolve(profile=None, base_url=None):
    """回 (Session, warnings)。warnings 是給人看的字串清單，不是錯誤。"""
    warnings = []

    tok = os.environ.get("IAMDIRECTOR_TOKEN", "").strip()
    if tok and not profile:
        return Session(tok, base_url or os.environ.get("APPLETOKEN_BASE_URL", DEFAULT_BASE_URL),
                       source="環境變數 IAMDIRECTOR_TOKEN", kind="token"), warnings

    env = os.environ.get("APPLETOKEN_SESSION", "").strip()
    if env and not profile:
        return Session(env,
                       base_url or os.environ.get("APPLETOKEN_BASE_URL", DEFAULT_BASE_URL),
                       os.environ.get("APPLETOKEN_SESSION_COOKIE", DEFAULT_COOKIE_NAME),
                       "環境變數 APPLETOKEN_SESSION"), warnings

    data, warn = _read_config()
    if warn:
        warnings.append(warn)
    if data:
        name = profile or data.get("default")
        profiles = data.get("profiles") or {}
        if not name:
            if len(profiles) == 1:
                name = next(iter(profiles))
            else:
                raise ConfigError(
                    "%s 有 %d 組 profile 但沒設 default，用 --profile 指定一組。"
                    % (CONFIG_PATH, len(profiles)))
        entry = profiles.get(name)
        if entry is None:
            raise ConfigError("%s 裡沒有 profile「%s」（有的是：%s）"
                              % (CONFIG_PATH, name, "、".join(sorted(profiles)) or "無"))
        value = (entry.get("token") or entry.get("session") or "").strip()
        if not value:
            raise ConfigError("profile「%s」沒有 token（也沒有舊的 session）。%s" % (name, _HOWTO))
        return Session(value,
                       base_url or entry.get("base_url", DEFAULT_BASE_URL),
                       entry.get("cookie_name", DEFAULT_COOKIE_NAME),
                       "%s [%s]" % (CONFIG_PATH, name), name), warnings

    if profile:
        raise ConfigError("指定了 --profile %s，但 %s 不存在。%s"
                          % (profile, CONFIG_PATH, _HOWTO))
    raise ConfigError("找不到登入身分。%s" % _HOWTO)


def save_token(token, base_url=None, profile="me"):
    """`at login` 用：把權杖寫進設定檔的一個 profile，chmod 600。回寫入的路徑。

    只改這一個 profile，其他 profile 原樣保留（tomllib 只讀不寫，所以這裡自己組 TOML——
    值只會是 iad_ 權杖與 http(s) 網址，兩者都沒有需要跳脫的字元，照樣檢查一次）。
    """
    if not str(token).startswith(TOKEN_PREFIX):
        raise ConfigError("這不是工作台發的權杖（要 %s 開頭）" % TOKEN_PREFIX)
    for v in (token, base_url or ""):
        if any(c in v for c in '"\\\n\r'):
            raise ConfigError("權杖或網址裡有不該出現的字元")
    data = {}
    if CONFIG_PATH.exists():
        try:
            data = tomllib.loads(CONFIG_PATH.read_text(encoding="utf-8"))
        except (OSError, tomllib.TOMLDecodeError) as e:
            raise ConfigError("讀不開 %s：%s（不覆寫，先手動修好）" % (CONFIG_PATH, e))
    profiles = dict(data.get("profiles") or {})
    entry = {k: v for k, v in (profiles.get(profile) or {}).items() if k not in ("session", "token")}
    entry["token"] = token
    if base_url:
        entry["base_url"] = base_url
    profiles[profile] = entry
    lines = ['default = "%s"' % (data.get("default") or profile), ""]
    for name, ent in profiles.items():
        lines.append("[profiles.%s]" % name)
        for k, v in ent.items():
            if isinstance(v, str):
                lines.append('%s = "%s"' % (k, v))
        lines.append("")
    CONFIG_DIR.mkdir(parents=True, exist_ok=True)
    tmp = CONFIG_PATH.with_suffix(".tmp")
    fd = os.open(str(tmp), os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w", encoding="utf-8") as f:
        f.write("\n".join(lines))
    os.chmod(tmp, 0o600)
    os.replace(tmp, CONFIG_PATH)
    return CONFIG_PATH


def forget(profile="me"):
    """`at logout`：從設定檔拿掉這個 profile 的 token／session。回有沒有拿掉東西。"""
    if not CONFIG_PATH.exists():
        return False
    data = tomllib.loads(CONFIG_PATH.read_text(encoding="utf-8"))
    profiles = dict(data.get("profiles") or {})
    ent = profiles.get(profile)
    if not ent or not (ent.get("token") or ent.get("session")):
        return False
    profiles[profile] = {k: v for k, v in ent.items() if k not in ("token", "session")}
    lines = ['default = "%s"' % (data.get("default") or profile), ""]
    for name, e in profiles.items():
        lines.append("[profiles.%s]" % name)
        lines += ['%s = "%s"' % (k, v) for k, v in e.items() if isinstance(v, str)]
        lines.append("")
    CONFIG_PATH.write_text("\n".join(lines), encoding="utf-8")
    os.chmod(CONFIG_PATH, 0o600)
    return True
