"""送給瀏覽器的 HTML 先拿掉註解（HTML、CSS、JS 三種）。

為什麼：studio-landing.html、studio-login.html、ui2.html 的註解是寫給維護的人看的，
裡面有內部用語（計畫檔名、誰在哪天裁示了什麼、cookie 怎麼設）。原始碼照樣留著註解，
只有**送出去的那一份**沒有。守衛在 tests/test_page_strip.py。

留下來的 HTML 註解只有兩種：
  * 插槽：內容是全大寫加連字號的那種（`<!-- STUDIO-MANIFEST -->`），伺服器之後要換掉它
  * 條件註解（`<!--[if …]>`）

JS 用一個小型的 tokenizer 判斷 `/` 是註解、除號還是正則，字串與模板字串裡的內容一律不動。
它只認得這個 repo 寫得出來的 JS（ES5＋模板字串），不是完整的 JS parser；
改得動它的人請先跑 tests/test_page_strip.py（有用 node 的 acorn 比對 token 的那一項，
沒有 node 時會 skip，不會假裝通過）。
"""

import re

_SLOT = re.compile(r"^\s*[A-Z][A-Z0-9-]*\s*$")
_OPEN = re.compile(r"<!--|<script\b|<style\b", re.I)
_NON_JS = re.compile(r"""\btype\s*=\s*["']?(?!["']?(?:text/javascript|module|application/javascript))""", re.I)

# 這些字後面的 `/` 是正則的開頭，不是除號
_RE_AFTER_WORD = {"return", "typeof", "case", "do", "else", "in", "of", "new", "delete",
                  "void", "throw", "instanceof", "yield", "await"}
_RE_AFTER_CHAR = set("(,=:[!&|?{};+-*%<>~^")


def _whole_line(src, start, end):
    """這段刪除如果獨佔整行（前後只有空白），擴大成連同換行一起刪。"""
    ls = src.rfind("\n", 0, start) + 1
    le = src.find("\n", end)
    le = len(src) if le < 0 else le
    if src[ls:start].strip() == "" and src[end:le].strip() == "":
        return ls, min(le + 1, len(src)), ""
    return None


def _cut(src, ranges):
    """依 (start, end, 替代字) 把 src 重組。ranges 已依位置排序、互不重疊。"""
    out, pos = [], 0
    for s, e, rep in ranges:
        if s < pos:
            continue
        out.append(src[pos:s])
        out.append(rep)
        pos = e
    out.append(src[pos:])
    return "".join(out)


def _comment_range(src, s, e, block):
    """一段註解要怎麼刪：整行就整行刪；行內的區塊註解換成空白（含換行時換成換行，ASI 要它）。"""
    whole = _whole_line(src, s, e)
    if whole:
        return whole
    if block:
        rep = "\n" if "\n" in src[s:e] else " "
        return s, e, rep
    # 行尾的 // 註解：連同它前面的空白一起拿掉
    while s > 0 and src[s - 1] in " \t":
        s -= 1
    return s, e, ""


def strip_css(src):
    ranges, i, n = [], 0, len(src)
    while i < n:
        c = src[i]
        if c in "\"'":
            i = _skip_string(src, i)
            continue
        if src.startswith("/*", i):
            e = src.find("*/", i + 2)
            e = n if e < 0 else e + 2
            ranges.append(_comment_range(src, i, e, True))
            i = e
            continue
        i += 1
    return _cut(src, ranges)


def _skip_string(src, i):
    q, n = src[i], len(src)
    i += 1
    while i < n:
        c = src[i]
        if c == "\\":
            i += 2
            continue
        if c == q or c == "\n":
            return i + 1
        i += 1
    return n


def _skip_regex(src, i):
    n, cls = len(src), False
    i += 1
    while i < n:
        c = src[i]
        if c == "\\":
            i += 2
            continue
        if c == "\n":
            return i
        if cls:
            if c == "]":
                cls = False
        elif c == "[":
            cls = True
        elif c == "/":
            i += 1
            while i < n and (src[i].isalnum() or src[i] in "_$"):
                i += 1
            return i
        i += 1
    return n


def _prev_allows_regex(src, i):
    j = i - 1
    while j >= 0 and src[j] in " \t\r\n":
        j -= 1
    if j < 0:
        return True
    c = src[j]
    if c in _RE_AFTER_CHAR or c == "}":
        return True
    if c.isalnum() or c in "_$":
        k = j
        while k >= 0 and (src[k].isalnum() or src[k] in "_$"):
            k -= 1
        return src[k + 1:j + 1] in _RE_AFTER_WORD
    return False


def strip_js(src):
    ranges = []
    _scan_js(src, 0, ranges, None)
    ranges.sort()
    return _cut(src, ranges)


def _scan_js(src, i, ranges, close_depth):
    """掃 JS；close_depth 不是 None 時表示在模板字串的 ${…} 裡，遇到配對的 } 就回傳位置。"""
    n, depth = len(src), 0
    while i < n:
        c = src[i]
        if c in "\"'":
            i = _skip_string(src, i)
            continue
        if c == "`":
            i = _skip_template(src, i, ranges)
            continue
        if c == "{":
            depth += 1
        elif c == "}":
            if close_depth is not None and depth == 0:
                return i + 1
            depth -= 1
        elif c == "/":
            nx = src[i + 1] if i + 1 < n else ""
            if nx == "/":
                e = src.find("\n", i)
                e = n if e < 0 else e
                ranges.append(_comment_range(src, i, e, False))
                i = e
                continue
            if nx == "*":
                e = src.find("*/", i + 2)
                e = n if e < 0 else e + 2
                ranges.append(_comment_range(src, i, e, True))
                i = e
                continue
            if _prev_allows_regex(src, i):
                i = _skip_regex(src, i)
                continue
        i += 1
    return n


def _skip_template(src, i, ranges):
    n = len(src)
    i += 1
    while i < n:
        c = src[i]
        if c == "\\":
            i += 2
            continue
        if c == "`":
            return i + 1
        if c == "$" and src.startswith("${", i):
            i = _scan_js(src, i + 2, ranges, 0)
            continue
        i += 1
    return n


def strip_html(src):
    """整份 HTML：HTML 註解、<style> 裡的 CSS 註解、<script> 裡的 JS 註解。"""
    out, pos, n = [], 0, len(src)
    while True:
        m = _OPEN.search(src, pos)
        if not m:
            out.append(src[pos:])
            break
        s = m.start()
        tok = m.group(0).lower()
        if tok == "<!--":
            e = src.find("-->", s + 4)
            e = n if e < 0 else e + 3
            body = src[s + 4:e - 3]
            if _SLOT.match(body) or body.startswith("["):
                out.append(src[pos:e])
            else:
                whole = _whole_line(src, s, e)
                if whole:
                    ws, we, _ = whole
                    out.append(src[pos:ws])
                    e = we
                else:
                    out.append(src[pos:s])
            pos = e
            continue
        tag_end = src.find(">", s)
        if tag_end < 0:
            out.append(src[pos:])
            break
        name = "script" if tok.startswith("<script") else "style"
        close = _find_close(src, name, tag_end)
        inner = src[tag_end + 1:close]
        attrs = src[s:tag_end]
        if name == "style":
            inner = strip_css(inner)
        elif not _NON_JS.search(attrs):
            inner = strip_js(inner)
        out.append(src[pos:tag_end + 1])
        out.append(inner)
        pos = close
    return "".join(out)


def _find_close(src, name, start):
    m = re.compile(r"</%s\s*>" % name, re.I).search(src, start)
    return m.start() if m else len(src)
