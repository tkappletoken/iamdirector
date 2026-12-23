"""對話即介面（docs/ui-v2.md 第 11 節，B 第一期）：人跟外部 Agent 的對話串，存在本機 SQLite 的 local_chat_messages。

    開關     STUDIO_UI_V2_CHAT（1／on／true），預設關。關著時 /api/local/chat 回 404、MCP 沒有 chat_post／chat_inbox、
             畫面不出現對話區
    誰寫     人在 App 裡打字（X-Local-Token）→ author=human，只收文字；
             Agent 經 MCP chat_post（本機回環權杖）→ author=agent，文字＋最多一張卡
    卡片     {component, args?}：component 只收元件表（ui_schema.client_components(local=True)）裡 mount=inline 的 id；
             args 只收平的小物件（鍵是小寫英數底線、值是短字串／數字／布林）。不收 CSS、網址、程式碼——
             卡片只是「在這裡把那個既有元件打開」，會花錢的元件（核准卡）照舊要人核准，這裡沒有跳過確認的方法
只用標準庫（桌面版附的 Python 沒有第三方套件）。
"""
import json
import os

from chat_rules import (TEXT_MAX, LIST_MAX, ARGS_MAX, ARG_LEN, AUTHORS, ChatError,  # noqa: F401  （規則跟網頁版同一份）
                        clean_text, clean_card)

ENV = "STUDIO_UI_V2_CHAT"
OFF = "對話區沒有開（STUDIO_UI_V2_CHAT=on 才有）"


def on(env=None):
    env = os.environ if env is None else env
    return str(env.get(ENV, "")).strip().lower() in ("1", "on", "true")


def add(db, author, text, card=None):
    if author not in AUTHORS:
        raise ChatError("author 不對")

    def put(c, _u):
        with c.cursor() as cur:
            cur.execute("INSERT INTO local_chat_messages (author, text, card) VALUES (%s, %s, %s)",
                        (author, text, json.dumps(card, ensure_ascii=False) if card else None))
            cur.execute("SELECT id, author, text, card, created_at FROM local_chat_messages ORDER BY id DESC LIMIT 1")
            return _row(cur.fetchone())
    return db.run(put)


def listing(db, after=0, author=None, limit=LIST_MAX):
    """id 大於 after 的訊息（舊到新）；沒給 after 時是最後 limit 則。"""
    limit = max(1, min(int(limit or LIST_MAX), LIST_MAX))

    def read(c, _u):
        with c.cursor() as cur:
            where, params = ["id > %s"], [int(after or 0)]
            if author:
                where.append("author = %s")
                params.append(author)
            cur.execute("SELECT id, author, text, card, created_at FROM local_chat_messages WHERE " + " AND ".join(where)
                        + " ORDER BY id DESC LIMIT %d" % limit, tuple(params))
            rows = [_row(r) for r in cur.fetchall()]
            cur.execute("SELECT COALESCE(MAX(id), 0) FROM local_chat_messages")
            last = cur.fetchone()[0]
        return {"messages": rows[::-1], "last_id": int(last or 0)}
    return db.run(read)


def _row(r):
    card = r[3]
    if isinstance(card, str):
        card = json.loads(card)
    return {"id": int(r[0]), "author": r[1], "text": r[2], "card": card or None, "at": r[4]}
