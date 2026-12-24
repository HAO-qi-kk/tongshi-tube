#!/usr/bin/env python3
"""
通事资讯站 · V3 衍生内容构建器（纯 Python 3 标准库，零外部依赖，零 LLM）

读取 data/feeds.json 与 sources.json，生成并注入：
1. 每周硬核周报归档：archive/weekly-YYYY-WXX.md + data/weekly.json + feeds.json["weekly"]
2. 前沿论文定向雷达：feeds.json["papers"]（含 arXiv PDF 直链自动推导）
3. 宏观与重点公司 SEC EDGAR 公告日历：data/sec_cache.json + feeds.json["macro_calendar"]
4. 反向输出去噪 RSS 2.0：site/feed.xml（约 80 条高信噪比去重去软广条目）
并同步写回 data/feeds.json 与 site/feeds-data.js。
"""

import argparse
import datetime as dt
import email.utils
import gzip
import json
import os
import re
import sys
import time
import urllib.error
import urllib.request
import xml.etree.ElementTree as ET
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
UTC = dt.timezone.utc
SHANGHAI = dt.timezone(dt.timedelta(hours=8))

SEC_USER_AGENT = "TongshiTube/1.0 contact@tongshitube.org"
SEC_MAJOR_FORMS = {"8-K", "10-Q", "10-K", "20-F", "6-K", "8-K/A", "10-Q/A", "10-K/A", "20-F/A"}
SEC_CACHE_TTL_SECONDS = 6 * 3600

MACRO_SOURCE_IDS = {
    "bls_cpi", "bls_empsit", "bea_releases",
    "fed_press", "fed_speeches", "ecb_press",
    "sec_press", "ny_fed", "bis_speeches",
}

PAPER_SOURCE_IDS = {
    "arxiv_cs_ai", "arxiv_cs_lg", "arxiv_cs_ar",
    "hf_daily_papers",
    "anthropic_research", "anthropic_news",
    "openai_news", "deepmind_blog", "meta_ai_eng", "hf_blog",
}

_SOFT_AD_RE = re.compile(
    r"(接盘你的|替打工人|扛下所有|告别.{0,6}苦力|震惊|限时优惠|限时免费|免费领|免费送|"
    r"活动报名|报名开启|重磅福利|福利来袭|速抢|薅羊毛|白嫖|抽奖|一键生成|神器来了|"
    r"必看[!！]|赶紧收藏|不看后悔|炸裂|封神|\bsponsored\b|\bgiveaway\b|\bdeal alert\b)",
    re.IGNORECASE,
)

_ARXIV_ID_RE = re.compile(
    r"(?:arxiv\.org/(?:abs|pdf)/|huggingface\.co/papers/)([0-9]{4}\.[0-9]{4,5}(?:v\d+)?)",
    re.IGNORECASE,
)

DEFAULT_SEC_COMPANIES = [
    {"ticker": "NVDA", "name": "NVIDIA", "cik": "0001045810"},
    {"ticker": "AAPL", "name": "Apple", "cik": "0000320193"},
    {"ticker": "MSFT", "name": "Microsoft", "cik": "0000789019"},
    {"ticker": "AMD", "name": "AMD", "cik": "0000002488"},
    {"ticker": "AVGO", "name": "Broadcom", "cik": "0001730168"},
    {"ticker": "META", "name": "Meta Platforms", "cik": "0001326801"},
    {"ticker": "GOOGL", "name": "Alphabet", "cik": "0001652044"},
    {"ticker": "TSM", "name": "TSMC", "cik": "0001046179"},
    {"ticker": "ASML", "name": "ASML", "cik": "0000937966"},
]

SEC_FORM_LABELS = {
    "8-K": "重大事项临时报告",
    "8-K/A": "重大事项临时报告（修订）",
    "10-Q": "季度财务报告",
    "10-Q/A": "季度财务报告（修订）",
    "10-K": "年度财务报告",
    "10-K/A": "年度财务报告（修订）",
    "20-F": "外国发行人年报",
    "20-F/A": "外国发行人年报（修订）",
    "6-K": "外国发行人临时报告",
}

SITE_BASE_URL = "https://hao-qi-kk.github.io/tongshi-tube/site"
REPO_BLOB_BASE = "https://github.com/HAO-qi-kk/tongshi-tube/blob/main"


def atomic_write(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(path.suffix + ".tmp")
    tmp.write_text(text, encoding="utf-8")
    os.replace(tmp, path)


def parse_utc(s: str | None) -> dt.datetime | None:
    if not s:
        return None
    try:
        t = s.strip()
        if t.endswith("Z"):
            t = t[:-1] + "+00:00"
        d = dt.datetime.fromisoformat(t)
        return d.astimezone(UTC) if d.tzinfo else d.replace(tzinfo=UTC)
    except Exception:
        return None


def parse_shanghai(s: str | None) -> dt.datetime | None:
    if not s:
        return None
    try:
        d = dt.datetime.strptime(s.strip(), "%Y-%m-%d %H:%M")
        return d.replace(tzinfo=SHANGHAI).astimezone(UTC)
    except Exception:
        return None


_PLACEHOLDER_SUM_RE = re.compile(r"^(点击查看原文[>》]?|查看原文|阅读原文|read more\.?)$", re.IGNORECASE)


def clean_summary(s: str | None) -> str:
    t = (s or "").strip()
    if not t or _PLACEHOLDER_SUM_RE.match(t):
        return ""
    return t


def item_time_utc(it: dict) -> dt.datetime | None:
    return parse_utc(it.get("published_utc")) or parse_shanghai(it.get("first_seen_shanghai"))


def iso_week_info(now_utc: dt.datetime) -> tuple[str, str]:
    now_sh = now_utc.astimezone(SHANGHAI)
    iso = now_sh.isocalendar()
    week_id = f"{iso.year}-W{iso.week:02d}"
    monday = now_sh.date() - dt.timedelta(days=now_sh.weekday())
    sunday = monday + dt.timedelta(days=6)
    range_label = f"{monday.strftime('%Y-%m-%d')} 至 {sunday.strftime('%Y-%m-%d')}"
    return week_id, range_label


def build_weekly_digest(data: dict, now_utc: dt.datetime, archive_dir: Path, max_per_cat: int = 6) -> tuple[dict, str, str]:
    week_id, range_label = iso_week_info(now_utc)
    cutoff = now_utc - dt.timedelta(days=7)
    items = data.get("items", [])
    categories = data.get("categories", [])

    total_7d = 0
    cat_blocks = []
    md_lines = [
        f"# 通事硬核周报 · {week_id}",
        "",
        f"- 统计周期：{range_label}（上海时间 UTC+8，近 7 天窗口）",
        f"- 更新时间：{now_utc.astimezone(SHANGHAI).strftime('%Y-%m-%d %H:%M')}（上海时间 UTC+8）",
        "- 筛选原则：优先保留跨源多方报道里程碑与高权重一手条目，自动剔除软广与短视频噪音。",
        "",
    ]

    for c in categories:
        cid = c["id"]
        cands = []
        for it in items:
            if it.get("category") != cid:
                continue
            if it.get("is_short") or it.get("clustered_into"):
                continue
            if _SOFT_AD_RE.search(it.get("title") or ""):
                continue
            ts = item_time_utc(it)
            if ts is None or ts < cutoff:
                continue
            total_7d += 1
            cluster_n = int(it.get("cluster_count") or 1)
            summary_clean = clean_summary(it.get("summary"))
            future_penalty = 0.72 if ts > now_utc + dt.timedelta(minutes=30) else 1.0
            sum_penalty = 0.85 if not summary_clean else 1.0
            weekly_score = float(it.get("score") or 0.0) * (1.0 + 0.45 * min(cluster_n - 1, 5)) * future_penalty * sum_penalty
            cands.append((weekly_score, cluster_n, ts, it))

        cands.sort(key=lambda x: (x[0], x[1], x[2]), reverse=True)
        picked = []
        src_used = {}
        for wscore, cluster_n, _ts, it in cands:
            sid = it.get("source_id") or it.get("source_name") or ""
            if src_used.get(sid, 0) >= 2 and len(cands) > max_per_cat:
                continue
            src_used[sid] = src_used.get(sid, 0) + 1
            if len(picked) >= max_per_cat:
                break
            picked.append({
                "id": it["id"],
                "title": it["title"],
                "url": it["url"],
                "source_name": it.get("source_name", ""),
                "category": cid,
                "kind": it.get("kind", "article"),
                "summary": clean_summary(it.get("summary")),
                "published_shanghai": it.get("published_shanghai") or it.get("first_seen_shanghai") or "",
                "cluster_count": cluster_n,
                "related_links": it.get("related_links") or [],
                "weekly_score": round(wscore, 4),
            })

        cat_blocks.append({
            "id": cid,
            "name": c.get("name", cid),
            "short": c.get("short", c.get("name", cid)),
            "count_7d": len(cands),
            "items": picked,
        })

        md_lines.append(f"## {c.get('name', cid)}（精选 {len(picked)} 条 / 近 7 天共 {len(cands)} 条）")
        md_lines.append("")
        if not picked:
            md_lines.append("- 本周暂无符合条件的条目。")
            md_lines.append("")
            continue
        for idx, p in enumerate(picked, 1):
            badge = f"【多源 · {p['cluster_count']} 家报道】" if p["cluster_count"] > 1 else ""
            md_lines.append(f"{idx}. **{p['title']}** {badge}".rstrip())
            md_lines.append(f"   - 来源：{p['source_name']} ｜ 时间：{p['published_shanghai']}")
            if p["summary"]:
                md_lines.append(f"   - 摘要：{p['summary']}")
            md_lines.append(f"   - 链接：{p['url']}")
            if p["related_links"]:
                rels = "；".join(f"[{r.get('source_name', '相关')}]({r.get('url', '')})" for r in p["related_links"][:4])
                md_lines.append(f"   - 关联报道：{rels}")
        md_lines.append("")

    existing = set()
    if archive_dir.exists():
        for fp in archive_dir.glob("weekly-*.md"):
            m = re.match(r"weekly-(\d{4}-W\d{2})\.md$", fp.name)
            if m:
                existing.add(m.group(1))
    existing.add(week_id)
    archives = [
        {
            "week_id": wid,
            "filename": f"weekly-{wid}.md",
            "local_path": f"../archive/weekly-{wid}.md",
            "github_url": f"{REPO_BLOB_BASE}/archive/weekly-{wid}.md",
        }
        for wid in sorted(existing, reverse=True)
    ]

    weekly_doc = {
        "week_id": week_id,
        "range_label": range_label,
        "updated_at_shanghai": now_utc.astimezone(SHANGHAI).strftime("%Y-%m-%d %H:%M"),
        "total_items_7d": total_7d,
        "total_selected": sum(len(b["items"]) for b in cat_blocks),
        "categories": cat_blocks,
        "archives": archives,
    }
    return weekly_doc, "\n".join(md_lines).rstrip() + "\n", week_id


def extract_arxiv_urls(url: str) -> tuple[str | None, str | None, str | None]:
    if not url:
        return None, None, None
    m = _ARXIV_ID_RE.search(url)
    if not m:
        return None, None, None
    aid = m.group(1)
    return aid, f"https://arxiv.org/abs/{aid}", f"https://arxiv.org/pdf/{aid}"


def _compile_topic_patterns(topics: list[dict]) -> list[tuple[str, str, list[re.Pattern]]]:
    compiled = []
    for t in topics:
        pats = []
        for kw in t.get("keywords", []):
            kw = kw.strip()
            if not kw:
                continue
            if kw.isascii():
                pats.append(re.compile(r"(?<![a-z0-9])" + re.escape(kw) + r"(?![a-z0-9])", re.IGNORECASE))
            else:
                pats.append(re.compile(re.escape(kw), re.IGNORECASE))
        compiled.append((t["id"], t["name"], pats))
    return compiled


def build_paper_radar(data: dict, cfg: dict, now_utc: dt.datetime) -> dict:
    topics_cfg = cfg.get("radar_topics") or []
    compiled = _compile_topic_patterns(topics_cfg)
    topic_counts = {t["id"]: 0 for t in topics_cfg}

    scanned = 0
    matched_items = []
    for it in data.get("items", []):
        sid = it.get("source_id", "")
        url = it.get("url", "")
        is_paper_src = sid in PAPER_SOURCE_IDS or it.get("kind") == "paper" or "arxiv.org/" in url
        if not is_paper_src:
            continue
        scanned += 1
        hay = f"{it.get('title', '')} {it.get('summary', '')}"
        matched_ids = []
        matched_names = []
        for tid, tname, pats in compiled:
            if any(p.search(hay) for p in pats):
                matched_ids.append(tid)
                matched_names.append(tname)
                topic_counts[tid] = topic_counts.get(tid, 0) + 1

        if not matched_ids:
            continue

        arxiv_id, arxiv_url, pdf_url = extract_arxiv_urls(url)
        matched_items.append({
            "id": it["id"],
            "title": it["title"],
            "url": it["url"],
            "arxiv_id": arxiv_id,
            "arxiv_url": arxiv_url,
            "pdf_url": pdf_url,
            "source_id": sid,
            "source_name": it.get("source_name", ""),
            "summary": clean_summary(it.get("summary")),
            "published_utc": it.get("published_utc"),
            "published_shanghai": it.get("published_shanghai") or it.get("first_seen_shanghai") or "",
            "score": float(it.get("score") or 0.0),
            "topics": matched_ids,
            "topic_names": matched_names,
        })

    matched_items.sort(
        key=lambda x: (
            1 if x["arxiv_id"] else 0,
            len(x["topics"]),
            x["score"],
            x["published_utc"] or "",
        ),
        reverse=True,
    )

    topics_out = [
        {"id": t["id"], "name": t["name"], "count": topic_counts.get(t["id"], 0)}
        for t in topics_cfg
    ]
    return {
        "updated_at_shanghai": now_utc.astimezone(SHANGHAI).strftime("%Y-%m-%d %H:%M"),
        "total_scanned": scanned,
        "total_matched": len(matched_items),
        "topics": topics_out,
        "items": matched_items[:120],
    }


def parse_sec_submissions(payload: dict, company: dict, max_filings: int = 6) -> list[dict]:
    recent = (payload.get("filings") or {}).get("recent") or {}
    forms = recent.get("form") or []
    dates = recent.get("filingDate") or []
    report_dates = recent.get("reportDate") or []
    accs = recent.get("accessionNumber") or []
    docs = recent.get("primaryDocument") or []
    descs = recent.get("primaryDocDescription") or []
    items_list = recent.get("items") or []

    cik_int = str(int(company["cik"]))
    out = []
    n = min(len(forms), len(dates), len(accs), len(docs))
    for i in range(n):
        form = str(forms[i]).strip()
        if form not in SEC_MAJOR_FORMS:
            continue
        acc = str(accs[i]).strip()
        doc = str(docs[i]).strip()
        if not acc or not doc:
            continue
        acc_nodash = acc.replace("-", "")
        url = f"https://www.sec.gov/Archives/edgar/data/{cik_int}/{acc_nodash}/{doc}"
        raw_desc = str(descs[i]).strip() if i < len(descs) and descs[i] else ""
        label = SEC_FORM_LABELS.get(form, form)
        rdate = str(report_dates[i]).strip() if i < len(report_dates) and report_dates[i] else ""
        if raw_desc and raw_desc.upper() != form.upper():
            desc = f"{label} · {raw_desc}"
        else:
            desc = label
        if rdate and rdate != str(dates[i]).strip():
            desc += f" · 报告期 {rdate}"
        if i < len(items_list) and items_list[i]:
            it_str = ", ".join(str(x) for x in items_list[i][:3]) if isinstance(items_list[i], list) else str(items_list[i])
            if it_str:
                desc += f"（Items: {it_str}）"
        out.append({
            "id": f"sec_{company['ticker']}_{acc_nodash}",
            "ticker": company["ticker"],
            "company": company["name"],
            "cik": company["cik"],
            "form": form,
            "filing_date": str(dates[i]).strip(),
            "report_date": str(report_dates[i]).strip() if i < len(report_dates) and report_dates[i] else "",
            "description": desc,
            "url": url,
            "accession_number": acc,
        })
        if len(out) >= max_filings:
            break
    return out


def fetch_sec_company(company: dict, cache: dict, now_ts: float, timeout: float = 10.0,
                      no_network: bool = False) -> tuple[list[dict], str]:
    cik = company["cik"].zfill(10)
    cached = cache.get(cik)
    if cached and (no_network or (now_ts - float(cached.get("fetched_at", 0))) < SEC_CACHE_TTL_SECONDS):
        return cached.get("filings", []), "cached"
    if no_network:
        return [], "skipped"

    url = f"https://data.sec.gov/submissions/CIK{cik}.json"
    req = urllib.request.Request(
        url,
        headers={
            "User-Agent": SEC_USER_AGENT,
            "Accept": "application/json",
            "Accept-Encoding": "gzip, deflate",
            "Host": "data.sec.gov",
        },
    )
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            raw = resp.read()
            if resp.headers.get("Content-Encoding") == "gzip":
                raw = gzip.decompress(raw)
            payload = json.loads(raw.decode("utf-8", errors="replace"))
        filings = parse_sec_submissions(payload, company)
        cache[cik] = {
            "ticker": company["ticker"],
            "name": company["name"],
            "fetched_at": now_ts,
            "fetched_at_shanghai": dt.datetime.fromtimestamp(now_ts, UTC).astimezone(SHANGHAI).strftime("%Y-%m-%d %H:%M"),
            "filings": filings,
        }
        return filings, "ok"
    except Exception as e:
        if cached and cached.get("filings"):
            return cached["filings"], f"fallback:{type(e).__name__}"
        return [], f"error:{type(e).__name__}"


def build_macro_calendar(data: dict, cfg: dict, sec_cache_path: Path, now_utc: dt.datetime,
                         no_network: bool = False, timeout: float = 10.0) -> tuple[dict, dict]:
    companies = cfg.get("sec_companies") or DEFAULT_SEC_COMPANIES
    cache = {}
    if sec_cache_path.exists():
        try:
            cache = json.loads(sec_cache_path.read_text(encoding="utf-8"))
        except Exception:
            cache = {}

    now_ts = now_utc.timestamp()
    all_filings = []
    sec_ok = 0
    company_stats = []
    for idx, comp in enumerate(companies):
        filings, status = fetch_sec_company(comp, cache, now_ts, timeout=timeout, no_network=no_network)
        if status in ("ok", "cached") or status.startswith("fallback:"):
            if filings:
                sec_ok += 1
        all_filings.extend(filings)
        company_stats.append({
            "ticker": comp["ticker"],
            "name": comp["name"],
            "cik": comp["cik"],
            "count": len(filings),
            "status": status,
        })
        if status == "ok" and idx < len(companies) - 1:
            time.sleep(0.15)

    all_filings.sort(key=lambda x: (x.get("filing_date", ""), x.get("ticker", "")), reverse=True)

    macro_releases = []
    for it in data.get("items", []):
        if it.get("source_id") not in MACRO_SOURCE_IDS:
            continue
        macro_releases.append({
            "id": it["id"],
            "title": it["title"],
            "url": it["url"],
            "source_id": it.get("source_id", ""),
            "source_name": it.get("source_name", ""),
            "summary": clean_summary(it.get("summary")),
            "published_utc": it.get("published_utc"),
            "published_shanghai": it.get("published_shanghai") or it.get("first_seen_shanghai") or "",
        })
    macro_releases.sort(key=lambda x: x.get("published_utc") or "", reverse=True)

    macro_doc = {
        "updated_at_shanghai": now_utc.astimezone(SHANGHAI).strftime("%Y-%m-%d %H:%M"),
        "sec_ok_count": sec_ok,
        "sec_total_count": len(companies),
        "companies": company_stats,
        "sec_filings": all_filings,
        "macro_releases": macro_releases[:60],
    }
    return macro_doc, cache


def build_rss_xml(data: dict, now_utc: dt.datetime, max_items: int = 80) -> str:
    cat_map = {c["id"]: c.get("name", c["id"]) for c in data.get("categories", [])}
    cands = []
    seen_urls = set()
    for it in data.get("items", []):
        if it.get("is_short") or it.get("clustered_into"):
            continue
        title = (it.get("title") or "").strip()
        url = (it.get("url") or "").strip()
        if not title or not url or url in seen_urls:
            continue
        if _SOFT_AD_RE.search(title):
            continue
        seen_urls.add(url)
        cands.append(it)

    cands.sort(key=lambda x: (float(x.get("score") or 0.0), x.get("published_utc") or ""), reverse=True)
    top_items = cands[:max_items]

    ET.register_namespace("atom", "http://www.w3.org/2005/Atom")
    rss = ET.Element("rss", {"version": "2.0"})
    channel = ET.SubElement(rss, "channel")
    ET.SubElement(channel, "title").text = "通事资讯站 · 去噪精选 RSS"
    ET.SubElement(channel, "link").text = SITE_BASE_URL + "/"
    ET.SubElement(channel, "description").text = (
        "通事资讯站自动去重、去软广、跨源聚类后的高信噪比科技、硬科技、地缘、宏观与硬核视频精选。"
    )
    ET.SubElement(channel, "language").text = "zh-CN"
    ET.SubElement(channel, "lastBuildDate").text = email.utils.format_datetime(now_utc)
    ET.SubElement(
        channel,
        "{http://www.w3.org/2005/Atom}link",
        {"href": SITE_BASE_URL + "/feed.xml", "rel": "self", "type": "application/rss+xml"},
    )

    for it in top_items:
        el = ET.SubElement(channel, "item")
        cluster_n = int(it.get("cluster_count") or 1)
        prefix = f"[多源·{cluster_n}家] " if cluster_n > 1 else ""
        ET.SubElement(el, "title").text = prefix + it["title"]
        ET.SubElement(el, "link").text = it["url"]
        guid = ET.SubElement(el, "guid", {"isPermaLink": "true"})
        guid.text = it["url"]
        ts = item_time_utc(it) or now_utc
        ET.SubElement(el, "pubDate").text = email.utils.format_datetime(ts)
        cat_label = cat_map.get(it.get("category", ""), it.get("category", ""))
        if cat_label:
            ET.SubElement(el, "category").text = cat_label
        desc_parts = [f"来源：{it.get('source_name', '')}"]
        if it.get("summary"):
            desc_parts.append(it["summary"])
        if it.get("related_links"):
            rels = "；".join(f"{r.get('source_name', '')}: {r.get('url', '')}" for r in it["related_links"][:3])
            desc_parts.append("关联报道：" + rels)
        ET.SubElement(el, "description").text = " | ".join(desc_parts)

    ET.indent(rss, space="  ")
    xml_bytes = ET.tostring(rss, encoding="utf-8", xml_declaration=True)
    return xml_bytes.decode("utf-8") + "\n"


def run(root: Path = ROOT, no_sec_network: bool = False, sec_timeout: float = 10.0) -> dict:
    now_utc = dt.datetime.now(UTC)
    feeds_path = root / "data/feeds.json"
    feeds_js_path = root / "site/feeds-data.js"
    sources_path = root / "sources.json"
    archive_dir = root / "archive"
    weekly_json_path = root / "data/weekly.json"
    sec_cache_path = root / "data/sec_cache.json"
    rss_path = root / "site/feed.xml"

    data = json.loads(feeds_path.read_text(encoding="utf-8"))
    cfg = json.loads(sources_path.read_text(encoding="utf-8"))

    weekly_doc, weekly_md, week_id = build_weekly_digest(data, now_utc, archive_dir)
    archive_md_path = archive_dir / f"weekly-{week_id}.md"
    atomic_write(archive_md_path, weekly_md)
    atomic_write(weekly_json_path, json.dumps(weekly_doc, ensure_ascii=False, indent=1) + "\n")
    data["weekly"] = weekly_doc

    papers_doc = build_paper_radar(data, cfg, now_utc)
    data["papers"] = papers_doc

    macro_doc, sec_cache = build_macro_calendar(
        data, cfg, sec_cache_path, now_utc, no_network=no_sec_network, timeout=sec_timeout
    )
    atomic_write(sec_cache_path, json.dumps(sec_cache, ensure_ascii=False, indent=1) + "\n")
    data["macro_calendar"] = macro_doc

    rss_xml = build_rss_xml(data, now_utc, max_items=80)
    atomic_write(rss_path, rss_xml)

    atomic_write(feeds_path, json.dumps(data, ensure_ascii=False, indent=1) + "\n")
    js = json.dumps(data, ensure_ascii=False, separators=(",", ":")).replace("</", "<\\/")
    atomic_write(
        feeds_js_path,
        "// 由 scripts/fetch_feeds.py 与 scripts/build_extras.py 自动生成，请勿手工编辑\nwindow.TONGSHI_DATA = "
        + js
        + ";\n",
    )

    rss_count = len(ET.fromstring(rss_xml).findall("./channel/item"))
    print(
        f"[V3 extras] 周报 {week_id}: {weekly_doc['total_selected']} 条（近7天 {weekly_doc['total_items_7d']} 条）"
        f" | 论文雷达: {papers_doc['total_matched']}/{papers_doc['total_scanned']} 篇"
        f" | SEC 公告: {len(macro_doc['sec_filings'])} 条（{macro_doc['sec_ok_count']}/{macro_doc['sec_total_count']} 家公司）"
        f" + 官方宏观 {len(macro_doc['macro_releases'])} 条"
        f" | RSS: {rss_count} 条 -> site/feed.xml"
    )
    return {
        "weekly": weekly_doc,
        "papers": papers_doc,
        "macro_calendar": macro_doc,
        "rss_count": rss_count,
    }


def main(argv=None):
    ap = argparse.ArgumentParser(description="通事资讯站 · V3 衍生内容构建器")
    ap.add_argument("--no-sec-network", action="store_true", help="跳过 SEC 联网抓取，仅使用本地缓存")
    ap.add_argument("--sec-timeout", type=float, default=10.0, help="SEC 请求超时秒数")
    args = ap.parse_args(argv)
    run(ROOT, no_sec_network=args.no_sec_network, sec_timeout=args.sec_timeout)
    return 0


if __name__ == "__main__":
    sys.exit(main())
