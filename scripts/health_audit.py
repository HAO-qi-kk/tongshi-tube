#!/usr/bin/env python3
"""
通事资讯站 · 信源自动体检与连续异常检测（纯 Python 3 标准库）

- 维护 data/health_history.json（每个信源保留最近 24 次运行记录）
- 识别持续异常信源：
  * 当前处于 error 状态（或连续 >= 2 次 error）
  * 连续 >= 6 次处于 cached_fallback
  * 连续 >= 6 次抓取 0 条目
- 输出 data/health_report.md 与 JSON 摘要供 GitHub Actions 巡检工作流使用。
"""

import argparse
import datetime as dt
import json
import os
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
UTC = dt.timezone.utc
SHANGHAI = dt.timezone(dt.timedelta(hours=8))
HISTORY_LIMIT = 24
FALLBACK_STREAK_THRESHOLD = 6
ZERO_ITEM_STREAK_THRESHOLD = 6


def atomic_write(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(path.suffix + ".tmp")
    tmp.write_text(text, encoding="utf-8")
    os.replace(tmp, path)


def _trailing_streak(records: list[dict], predicate) -> int:
    n = 0
    for r in reversed(records):
        if predicate(r):
            n += 1
        else:
            break
    return n


def audit(root: Path = ROOT) -> dict:
    health_path = root / "data/health.json"
    history_path = root / "data/health_history.json"
    report_path = root / "data/health_report.md"

    health = json.loads(health_path.read_text(encoding="utf-8"))
    if history_path.exists():
        try:
            history = json.loads(history_path.read_text(encoding="utf-8"))
        except Exception:
            history = {"sources": {}, "runs": 0}
    else:
        history = {"sources": {}, "runs": 0}

    sources_hist: dict[str, list[dict]] = history.setdefault("sources", {})
    gen_utc = health.get("generated_at_utc") or dt.datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")
    gen_sh = health.get("generated_at_shanghai") or dt.datetime.now(SHANGHAI).strftime("%Y-%m-%d %H:%M")

    appended = False
    for s in health.get("sources", []):
        sid = s["id"]
        recs = sources_hist.setdefault(sid, [])
        entry = {
            "at_utc": gen_utc,
            "at_shanghai": gen_sh,
            "name": s.get("name", sid),
            "category": s.get("category", ""),
            "status": s.get("status", "unknown"),
            "http_status": s.get("http_status"),
            "item_count": int(s.get("item_count") or 0),
            "error": s.get("error"),
        }
        if not recs or recs[-1].get("at_utc") != gen_utc:
            recs.append(entry)
            appended = True
        if len(recs) > HISTORY_LIMIT:
            del recs[:-HISTORY_LIMIT]

    if appended:
        history["runs"] = int(history.get("runs") or 0) + 1
    history["last_updated_utc"] = gen_utc
    history["last_updated_shanghai"] = gen_sh

    persistent = []
    degraded = []
    current_sources = {s["id"]: s for s in health.get("sources", [])}

    for sid, s in current_sources.items():
        recs = sources_hist.get(sid, [])
        err_streak = _trailing_streak(recs, lambda r: r.get("status") == "error")
        fb_streak = _trailing_streak(recs, lambda r: r.get("status") == "cached_fallback")
        zero_streak = _trailing_streak(recs, lambda r: int(r.get("item_count") or 0) == 0)

        reasons = []
        if err_streak >= 1:
            reasons.append(f"当前报错（连续 {err_streak} 次 error：{s.get('error') or '未知错误'}）")
        if fb_streak >= FALLBACK_STREAK_THRESHOLD:
            reasons.append(f"连续 {fb_streak} 次回退缓存（{s.get('error') or '上游不可达'}）")
        if zero_streak >= ZERO_ITEM_STREAK_THRESHOLD:
            reasons.append(f"连续 {zero_streak} 次返回 0 条目")

        if reasons:
            persistent.append({
                "id": sid,
                "name": s.get("name", sid),
                "category": s.get("category", ""),
                "status": s.get("status"),
                "error_streak": err_streak,
                "fallback_streak": fb_streak,
                "zero_streak": zero_streak,
                "reason": "；".join(reasons),
            })
        elif fb_streak >= 1:
            degraded.append({
                "id": sid,
                "name": s.get("name", sid),
                "category": s.get("category", ""),
                "fallback_streak": fb_streak,
                "error": s.get("error"),
            })

    total = len(current_sources)
    healthy = sum(1 for s in current_sources.values() if s.get("status") in ("ok", "not_modified"))
    bt = chr(96)
    md = [
        "# 通事资讯站 · 信源体检报告",
        "",
        f"- 体检时间：{gen_sh}（上海时间 UTC+8）",
        f"- 累计记录运行次数：{history.get('runs', 0)}（单源保留最近 {HISTORY_LIMIT} 次）",
        f"- 本次健康度：**{healthy}/{total}** 正常，缓存兜底 {len(degraded)} 个，需关注连续异常 **{len(persistent)}** 个",
        "",
    ]

    if persistent:
        md.append("## 持续异常信源（触发告警阈值）")
        md.append("")
        md.append("| 信源 | 分类 | 当前状态 | 异常说明 |")
        md.append("|---|---|---|---|")
        for p in persistent:
            md.append(f"| {p['name']} ({bt}{p['id']}{bt}) | {p['category']} | {p['status']} | {p['reason']} |")
        md.append("")
    else:
        md.append("## 持续异常信源")
        md.append("")
        md.append("当前无触发告警阈值的持续异常信源。")
        md.append("")

    if degraded:
        md.append("## 临时缓存兜底（未达连续告警阈值）")
        md.append("")
        for d in degraded:
            md.append(f"- {d['name']} [{bt}{d['category']}{bt}]：连续 {d['fallback_streak']} 次缓存兜底（{d.get('error') or ''}）")
        md.append("")

    atomic_write(history_path, json.dumps(history, ensure_ascii=False, indent=1) + "\n")
    atomic_write(report_path, "\n".join(md).rstrip() + "\n")

    return {
        "updated_at_shanghai": gen_sh,
        "total": total,
        "healthy": healthy,
        "persistent_count": len(persistent),
        "degraded_count": len(degraded),
        "persistent": persistent,
    }


def main(argv=None):
    ap = argparse.ArgumentParser(description="通事资讯站 · 信源体检与连续异常审计")
    ap.add_argument("--json", action="store_true", help="以 JSON 打印审计结果")
    args = ap.parse_args(argv)
    res = audit(ROOT)
    if args.json:
        print(json.dumps(res, ensure_ascii=False))
    else:
        print(
            f"[health_audit] {res['updated_at_shanghai']} (UTC+8) | 健康 {res['healthy']}/{res['total']} "
            f"| 持续异常 {res['persistent_count']} | 临时兜底 {res['degraded_count']} -> data/health_report.md"
        )
    return 0


if __name__ == "__main__":
    sys.exit(main())
