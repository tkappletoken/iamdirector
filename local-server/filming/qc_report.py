"""統一的品管報告形狀（積木契約的 B：結果可以檢查）。

每一塊積木執行後交一份：

    {"block": 積木 id, "subject": 被檢查的東西（job_id、鏡號、平台…）,
     "ok": bool, "score": 0–1 或 None, "defects": [缺點代碼…], "redo": {"scope", "target"} 或 None,
     "source": 哪一種檢查, "note": 一句話（≤120 字，不放內容原文）}

只放代碼與摘要：不放畫面、不放字幕原文、不放金鑰（自我優化收件匣直接吃這份）。
下面的 from_* 把既有的檢查結果轉成這個形狀——**只轉換、不改原本的函式**。
"""

DEFECTS = (
    "unreadable",            # 判定讀不出來
    "character_mismatch",    # 角色不對（qc.subjects_ok=False）
    "color_mismatch",        # 顏色不對（qc.colors_ok=False）
    "artifacts",             # 畫面瑕疵（qc.defects 有字）
    "low_score",             # 分數沒到門檻
    "twist_not_found",       # 反轉點偵測不到
    "platform_spec",         # 平台規格不合（pitch check_platforms 的 fail）
    "platform_unknown",      # 平台規格查不到（unknown）
    "blocks_fallback",       # 後製積木退回舊路
    "blocks_shadow_diff",    # 後製積木 shadow 比對不一致
    "count_mismatch",        # 動物數量不對（qc.check_count：count_ok=False，例如多出一隻橘貓）
    "seam_jump",             # 接縫跳動（postblocks.seam_check：上一段尾格 vs 下一段首格 SSIM 低於門檻）
    "framing_drift",         # 構圖沒照灰模（filming.lock_qc：生成第一格 vs 灰模首幀的輪廓相關低於門檻）
    "cover_dark",            # 封面太暗（postblocks.cover：YAVG 低於門檻，M6）
    "cover_flat",            # 封面整片同一個顏色（postblocks.cover：YHIGH−YLOW 太小，抓到黑場或白閃，M6）
)
SCOPES = ("shot", "line", "step")
NOTE_MAX = 120


class ReportError(ValueError):
    pass


def report(block, subject, ok, score=None, defects=(), redo=None, source="", note=""):
    if not isinstance(block, str) or not block:
        raise ReportError("要有 block")
    if score is not None:
        if isinstance(score, bool) or not isinstance(score, (int, float)) or not 0 <= score <= 1:
            raise ReportError("score 要是 0–1")
        score = round(float(score), 3)
    bad = [d for d in defects if d not in DEFECTS]
    if bad:
        raise ReportError("不認得的缺點代碼 %s" % "、".join(bad))
    if redo is not None:
        if not isinstance(redo, dict) or redo.get("scope") not in SCOPES:
            raise ReportError("redo.scope 只能是 %s" % "／".join(SCOPES))
        redo = {"scope": redo["scope"], "target": str(redo.get("target", ""))[:64]}
    return {"block": block, "subject": str(subject)[:64], "ok": bool(ok), "score": score,
            "defects": list(dict.fromkeys(defects)), "redo": redo, "source": str(source)[:32],
            "note": str(note or "")[:NOTE_MAX]}


def from_qc_verdict(v, job_id, shot=None, threshold=7):
    """qc.parse_verdict 的結果 → 報告。門檻與 qc.passed 相同（overall ≥ threshold、角色對、沒瑕疵）。"""
    target = {"scope": "shot", "target": shot if shot is not None else job_id}
    if not isinstance(v, dict) or not v.get("ok"):
        return report("qc", job_id, False, None, ["unreadable"], target, "qc")
    defects = []
    if not v.get("subjects_ok"):
        defects.append("character_mismatch")
    if v.get("colors_ok") is False:
        defects.append("color_mismatch")
    if v.get("defects"):
        defects.append("artifacts")
    if v.get("count_ok") is False:
        defects.append("count_mismatch")
    overall = int(v.get("overall") or 0)
    if overall < threshold:
        defects.append("low_score")
    passed = bool(v.get("subjects_ok") and not v.get("defects") and overall >= threshold and v.get("count_ok", True))
    return report("qc", job_id, passed, overall / 10.0, defects, None if passed else target, "qc",
                  "overall %d/10" % overall)


def from_twist(result, subject):
    """twist.detect／analyse 的結果 → 報告。偵測不到反轉點＝不合格（迷因片要人手指定或重拍結尾）。"""
    at = (result or {}).get("at")
    if at is None:
        return report("twist_detect", subject, False, None, ["twist_not_found"],
                      {"scope": "step", "target": "twist_detect"}, "twist")
    return report("twist_detect", subject, True, None, (), None, "twist", "at %.2fs" % float(at))


def from_pitch_platform(row):
    """pitch_package.check_platforms 的一列 → 報告。fail＝不合格，unknown 只標記不擋。"""
    checks = row.get("checks") or []
    defects = []
    if any(c.get("status") == "fail" for c in checks):
        defects.append("platform_spec")
    if any(c.get("status") == "unknown" for c in checks):
        defects.append("platform_unknown")
    ok = row.get("verdict") != "fail"
    return report("pitch", row.get("platform", "?"), ok, None, defects,
                  None if ok else {"scope": "step", "target": "pitch"}, "pitch",
                  "%d 項檢查" % len(checks))


def from_postblocks_event(ev, subject=""):
    """render 的 [postblocks] 事件 → 報告；只有退回與 shadow 不一致算不合格，其餘回 None。"""
    event, reason = (ev or {}).get("event"), (ev or {}).get("reason")
    if event == "fallback":
        return report("postblocks", subject, False, None, ["blocks_fallback"], None, "postblocks",
                      "reason %s" % reason)
    if event == "shadow" and reason not in (None, "same"):
        return report("postblocks", subject, False, None, ["blocks_shadow_diff"], None, "postblocks",
                      "reason %s" % reason)
    return None


def merge(reports):
    """多份報告 → 總結：全部過才 ok；redo 依序去重；score 取最低。"""
    rs = [r for r in reports if r]
    scores = [r["score"] for r in rs if r["score"] is not None]
    redo, seen = [], set()
    for r in rs:
        if r["redo"] and (r["redo"]["scope"], r["redo"]["target"]) not in seen:
            seen.add((r["redo"]["scope"], r["redo"]["target"]))
            redo.append(r["redo"])
    return {"ok": all(r["ok"] for r in rs), "count": len(rs), "failed": sum(1 for r in rs if not r["ok"]),
            "score": min(scores) if scores else None,
            "defects": sorted({d for r in rs for d in r["defects"]}), "redo": redo}
