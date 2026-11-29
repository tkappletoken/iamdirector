import os
import re

import upstream

ENV = "STUDIO_PROVIDER_MODULES"
DEFAULT = "appletoken"
SOURCE_RE = re.compile(r"^[a-z0-9][a-z0-9-]{1,31}$")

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
        pid = getattr(provider, "id", None)
        if not isinstance(pid, str) or not SOURCE_RE.match(pid) or pid == DEFAULT:
            raise ValueError("供應商 id 不對：%r" % (pid,))
        self._by_id[pid] = provider

    def for_payload(self, payload):
        return self._default

    def decls(self):
        return [p for p in self._by_id.values() if p is not self._default and hasattr(p, "owns")]

    def for_call(self, path, payload, at_refs=lambda: set()):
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
        if refs is None:
            raise upstream.ConsoleError(503, {"error": {"code": "catalog_unknown", "message":
                "讀不到 AppleToken 的模型目錄，分不出 %s 是 AppleToken 的還是 %s 這個模組的，所以先不送；等一下再試"
                % (ref, mine[0].label)}})
        return self._default if ref in refs else mine[0]
