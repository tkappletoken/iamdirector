"""供應商登錄表（STUDIO_PROVIDER_MODULES，預設關；plan api_fe38d0）。

桌面版本機模式的上游呼叫都經過 studio_local.State.call()／models_cached()。開關開著時那兩處改成
「Registry.for_payload(payload) 挑出供應商 → provider.call(...)」；關著時照舊直接呼叫 upstream.request，
連這支都不碰。

P0 只有 AppleTokenProvider 一家：把每個參數**原樣**轉給 upstream.request（upstream.py 一行不改），
所以開著跟關著送出去的請求位元組完全一樣（tests/test_provider_registry.py 的 shadow 守著）。
之後的宣告式供應商模組（P1 起）實作同一個 call() 介面，回應翻成 AppleToken 的形狀。

只用標準庫（桌面版附的 Python 沒有第三方套件）。
"""
import os
import re

import upstream

ENV = "STUDIO_PROVIDER_MODULES"
DEFAULT = "appletoken"
SOURCE_RE = re.compile(r"^[a-z0-9][a-z0-9-]{1,31}$")    # 跟模組 id、桌面版 keystore 的來源名稱同一個格式


def on(env=None):
    return str((env if env is not None else os.environ).get(ENV, "")).strip().lower() in ("1", "on", "true")


class AppleTokenProvider:
    id = "appletoken"
    label = "AppleToken"

    def __init__(self, base):
        self.base = base

    def call(self, path, key, payload=None, method=None, timeout=15.0, raw=False, meta=None, stream=False,
             user_agent="iamdirector/1.0 (+python-urllib)"):
        return upstream.request(self.base, path, key, payload=payload, method=method, timeout=timeout,
                                raw=raw, meta=meta, stream=stream, user_agent=user_agent)

    def verify_key(self, key, timeout=15.0, user_agent="iamdirector/1.0 (+python-urllib)"):
        """驗金鑰＝打 /me（跟以前 _payer_key 直接打的那一個請求一樣）。失敗丟 ConsoleError。"""
        return upstream.request(self.base, "/me", key, timeout=timeout, user_agent=user_agent)


class Registry:
    def __init__(self, base):
        self._default = AppleTokenProvider(base)
        self._by_id = {self._default.id: self._default}

    def set_base(self, base):
        self._default.base = base

    def providers(self):
        return list(self._by_id.values())

    def get(self, pid):
        return self._by_id.get(pid)

    def register(self, provider):
        """登記一家（P3 起由宣告式模組來）。不准蓋掉 AppleToken，名稱要合格式。"""
        pid = getattr(provider, "id", None)
        if not isinstance(pid, str) or not SOURCE_RE.match(pid) or pid == DEFAULT:
            raise ValueError("供應商 id 不對：%r" % (pid,))
        self._by_id[pid] = provider

    def for_payload(self, payload):
        """這次呼叫要交給哪一家。P0 一律 AppleToken（之後依模型 ref 的來源挑）。"""
        return self._default

    def decls(self):
        """存好的模組（provider_route.Routed）；AppleToken 不算。"""
        return [p for p in self._by_id.values() if p is not self._default and hasattr(p, "owns")]

    def for_call(self, path, payload, at_refs=lambda: set()):
        """P4：這次呼叫交給哪一家。路徑或 payload 帶本機 id（pq_／pj_）→ 那一家（不在了就 404）；
        模型 ref 是存好的模組的（以它的 id 開頭）而且 AppleToken 目錄沒有同名的 → 那一家；其他一律 AppleToken。
        金鑰沒填、指紋不符也照樣交給那一家，由它講清楚為什麼不送——不准因此改送 AppleToken。"""
        import provider_route
        pid = provider_route.owner(path, payload)
        if pid is not None:
            p = self._by_id.get(pid)
            if p is None or p is self._default:
                raise upstream.ConsoleError(404, {"error": {"code": "not_found",
                                                            "message": "找不到這個任務：%s 這個供應商模組不在了" % pid}})
            return p
        ref = payload.get("model") if isinstance(payload, dict) else None
        mine = [p for p in self.decls() if p.owns(ref)]
        if not mine:
            return self._default
        refs = at_refs()
        if refs is None:                         # 有 AppleToken 金鑰卻讀不到它的目錄：分不出撞名，寧可不送（安全審查 11-30）
            raise upstream.ConsoleError(503, {"error": {"code": "catalog_unknown", "message":
                "讀不到 AppleToken 的模型目錄，分不出 %s 是 AppleToken 的還是 %s 這個模組的，所以先不送；等一下再試"
                % (ref, mine[0].label)}})
        return self._default if ref in refs else mine[0]
