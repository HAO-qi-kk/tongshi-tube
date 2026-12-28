#!/usr/bin/env python3
"""
通事资讯站 · V3 衍生内容构建器（纯 Python 3 标准库，零外部依赖，零 LLM）

读取 data/feeds.json 与 sources.json，生成并注入：
1. 每周硬核周报归档：archive/weekly-YYYY-WXX.md + data/weekly.json + feeds.json["weekly"]
2. 前沿论文定向雷达：feeds.json["papers"]（含 arXiv PDF 直链自动推导）
3. 宏观与重点公司 SEC EDGAR 公告日历：data/sec_cache.json + feeds.json["macro_calendar"]
并同步写回 data/feeds.json 与 site/feeds-data.js。
"""

import argparse
import datetime as dt
import gzip
import json
import os
import re
import sys
import time
import urllib.error
import urllib.request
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
    # 既有 9 家
    {"ticker": "NVDA", "name": "NVIDIA", "cik": "0001045810", "sector": "AI 芯片与平台"},
    {"ticker": "AAPL", "name": "Apple", "cik": "0000320193", "sector": "消费电子与平台"},
    {"ticker": "MSFT", "name": "Microsoft", "cik": "0000789019", "sector": "云与软件"},
    {"ticker": "AMD", "name": "AMD", "cik": "0000002488", "sector": "AI 芯片与平台"},
    {"ticker": "AVGO", "name": "Broadcom", "cik": "0001730168", "sector": "AI 芯片与平台"},
    {"ticker": "META", "name": "Meta Platforms", "cik": "0001326801", "sector": "云与软件"},
    {"ticker": "GOOGL", "name": "Alphabet", "cik": "0001652044", "sector": "云与软件"},
    {"ticker": "TSM", "name": "TSMC", "cik": "0001046179", "sector": "晶圆代工"},
    {"ticker": "ASML", "name": "ASML", "cik": "0000937966", "sector": "半导体设备与 EDA"},
    # 半导体设备与 EDA
    {"ticker": "AMAT", "name": "Applied Materials", "cik": "0000006951", "sector": "半导体设备与 EDA"},
    {"ticker": "LRCX", "name": "Lam Research", "cik": "0000707549", "sector": "半导体设备与 EDA"},
    {"ticker": "KLAC", "name": "KLA", "cik": "0000319201", "sector": "半导体设备与 EDA"},
    {"ticker": "SNPS", "name": "Synopsys", "cik": "0000883241", "sector": "半导体设备与 EDA"},
    {"ticker": "CDNS", "name": "Cadence", "cik": "0000813672", "sector": "半导体设备与 EDA"},
    # 存储 / 逻辑 / 模拟 / 功率半导体
    {"ticker": "MU", "name": "Micron", "cik": "0000723125", "sector": "存储/逻辑/模拟/功率半导体"},
    {"ticker": "MRVL", "name": "Marvell", "cik": "0001835632", "sector": "存储/逻辑/模拟/功率半导体"},
    {"ticker": "ARM", "name": "Arm Holdings", "cik": "0001973239", "sector": "存储/逻辑/模拟/功率半导体"},
    {"ticker": "INTC", "name": "Intel", "cik": "0000050863", "sector": "存储/逻辑/模拟/功率半导体"},
    {"ticker": "QCOM", "name": "Qualcomm", "cik": "0000804328", "sector": "存储/逻辑/模拟/功率半导体"},
    {"ticker": "TXN", "name": "Texas Instruments", "cik": "0000097476", "sector": "存储/逻辑/模拟/功率半导体"},
    {"ticker": "ADI", "name": "Analog Devices", "cik": "0000006281", "sector": "存储/逻辑/模拟/功率半导体"},
    {"ticker": "ON", "name": "onsemi", "cik": "0001097864", "sector": "存储/逻辑/模拟/功率半导体"},
    {"ticker": "WOLF", "name": "Wolfspeed", "cik": "0000895419", "sector": "存储/逻辑/模拟/功率半导体"},
    {"ticker": "NXPI", "name": "NXP Semiconductors", "cik": "0001413447", "sector": "存储/逻辑/模拟/功率半导体"},
    {"ticker": "MCHP", "name": "Microchip", "cik": "0000827054", "sector": "存储/逻辑/模拟/功率半导体"},
    # 数据中心散热 / 光互联 / 服务器 / 云 / 机器人
    {"ticker": "VRT", "name": "Vertiv", "cik": "0001674101", "sector": "数据中心/光互联/服务器/云"},
    {"ticker": "ANET", "name": "Arista Networks", "cik": "0001596532", "sector": "数据中心/光互联/服务器/云"},
    {"ticker": "COHR", "name": "Coherent", "cik": "0000820318", "sector": "数据中心/光互联/服务器/云"},
    {"ticker": "LITE", "name": "Lumentum", "cik": "0001633978", "sector": "数据中心/光互联/服务器/云"},
    {"ticker": "SMCI", "name": "Supermicro", "cik": "0001375365", "sector": "数据中心/光互联/服务器/云"},
    {"ticker": "DELL", "name": "Dell Technologies", "cik": "0001571996", "sector": "数据中心/光互联/服务器/云"},
    {"ticker": "AMZN", "name": "Amazon", "cik": "0001018724", "sector": "数据中心/光互联/服务器/云"},
    {"ticker": "ORCL", "name": "Oracle", "cik": "0001341439", "sector": "数据中心/光互联/服务器/云"},
    {"ticker": "TSLA", "name": "Tesla", "cik": "0001318605", "sector": "电动车/机器人/能源"},
    {"ticker": "PLTR", "name": "Palantir", "cik": "0001321655", "sector": "云与软件"},
]
SEC_KEEP_PER_COMPANY = 4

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
        for fld in ("upvotes", "comments", "github_stars", "engagement", "corroborated_count"):
            if it.get(fld) is not None:
                matched_items[-1][fld] = it[fld]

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


def parse_sec_submissions(payload: dict, company: dict, max_filings: int = 14) -> list[dict]:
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
        items_here: list[str] = []
        if i < len(items_list) and items_list[i]:
            raw_items = items_list[i] if isinstance(items_list[i], list) else str(items_list[i]).split(",")
            items_here = [str(x).strip() for x in raw_items if str(x).strip()]
        out.append({
            "id": f"sec_{company['ticker']}_{acc_nodash}",
            "items": items_here,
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
    if cached and (no_network or (cached.get("v") == 2 and (now_ts - float(cached.get("fetched_at", 0))) < SEC_CACHE_TTL_SECONDS)):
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
            "v": 2,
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
    subjects = cache.get(SEC_SUBJECT_CACHE_KEY)
    if not isinstance(subjects, dict):
        subjects = {}
    routine_dropped = 0
    for idx, comp in enumerate(companies):
        filings, status = fetch_sec_company(comp, cache, now_ts, timeout=timeout, no_network=no_network)
        if status == "ok" and idx < len(companies) - 1:
            time.sleep(SEC_REQUEST_DELAY)
        readable = []
        for fl in filings:
            fl = dict(fl)
            if not fl.get("items"):
                fl["items"] = parse_sec_items(fl)
            try:
                res = describe_filing(fl, subjects, no_network=no_network, timeout=timeout)
            except Exception:
                res = None
            if res is None:
                # 无法读取正文时：用表格类型 + Item 中文含义兜底，仍不显示代号
                form = fl.get("form", "")
                core = [i for i in fl.get("items", []) if i != "9.01"]
                if form.startswith("8-K") and core and set(core) <= SEC_ROUTINE_8K_ITEMS:
                    routine_dropped += 1
                    continue
                if form.startswith("6-K"):
                    res = {"keep": True, "title": f"{fl.get('company')} 临时报告 6-K", "event_type": "重要公告"}
                else:
                    labels = "、".join(dict.fromkeys(SEC_ITEM_ZH.get(i, "其他事项") for i in core)) or "重要公告"
                    res = {"keep": True, "title": f"{fl.get('company')} {labels}", "event_type": labels.split("、")[0]}
            if not res.get("keep", True):
                routine_dropped += 1
                continue
            res = dict(res)
            try:
                refined = refine_sec_result(res, fl, subjects, no_network=no_network, timeout=timeout)
            except Exception:  # noqa: BLE001
                refined = res
            if refined is not None and not refined.get("keep", True):
                routine_dropped += 1
                continue
            res = dict(refined or res)
            res["title"] = polish_sec_title(res["title"], fl)
            fl["description"] = res["title"]
            fl["title"] = res["title"]
            fl["event_type"] = res.get("event_type", "")
            if res.get("headline"):
                fl["headline"] = res["headline"]
            readable.append(fl)
        if status in ("ok", "cached") or status.startswith("fallback:"):
            if filings:
                sec_ok += 1
        readable.sort(key=lambda x: x.get("filing_date", ""), reverse=True)
        readable = readable[:SEC_KEEP_PER_COMPANY]
        all_filings.extend(readable)
        company_stats.append({
            "ticker": comp["ticker"],
            "name": comp["name"],
            "cik": comp["cik"],
            "sector": comp.get("sector", ""),
            "count": len(readable),
            "status": status,
        })
    cache[SEC_SUBJECT_CACHE_KEY] = subjects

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
        "sec_routine_filtered": routine_dropped,
        "macro_releases": macro_releases[:60],
    }
    return macro_doc, cache


def run(root: Path = ROOT, no_sec_network: bool = False, sec_timeout: float = 10.0) -> dict:
    now_utc = dt.datetime.now(UTC)
    feeds_path = root / "data/feeds.json"
    feeds_js_path = root / "site/feeds-data.js"
    sources_path = root / "sources.json"
    archive_dir = root / "archive"
    weekly_json_path = root / "data/weekly.json"
    sec_cache_path = root / "data/sec_cache.json"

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

    # 中国硬科技公司库 + 巨潮资讯官方公告（失败不影响整体流程）
    try:
        import build_china_hardtech
        build_china_hardtech.run(root, data, no_network=no_sec_network)
    except Exception as e:  # noqa: BLE001
        print(f"[中国硬科技] 构建失败 {type(e).__name__}: {e}，保留已有数据")

    atomic_write(feeds_path, json.dumps(data, ensure_ascii=False, indent=1) + "\n")
    js = json.dumps(data, ensure_ascii=False, separators=(",", ":")).replace("</", "<\\/")
    atomic_write(
        feeds_js_path,
        "// 由 scripts/fetch_feeds.py 与 scripts/build_extras.py 自动生成，请勿手工编辑\nwindow.TONGSHI_DATA = "
        + js
        + ";\n",
    )

    print(
        f"[V3 extras] 周报 {week_id}: {weekly_doc['total_selected']} 条（近7天 {weekly_doc['total_items_7d']} 条）"
        f" | 论文雷达: {papers_doc['total_matched']}/{papers_doc['total_scanned']} 篇"
        f" | SEC 公告: {len(macro_doc['sec_filings'])} 条（{macro_doc['sec_ok_count']}/{macro_doc['sec_total_count']} 家公司）"
        f" + 官方宏观 {len(macro_doc['macro_releases'])} 条"
    )
    return {
        "weekly": weekly_doc,
        "papers": papers_doc,
        "macro_calendar": macro_doc,
    }


def main(argv=None):
    ap = argparse.ArgumentParser(description="通事资讯站 · V3 衍生内容构建器")
    ap.add_argument("--no-sec-network", action="store_true", help="跳过 SEC 联网抓取，仅使用本地缓存")
    ap.add_argument("--sec-timeout", type=float, default=10.0, help="SEC 请求超时秒数")
    args = ap.parse_args(argv)
    run(ROOT, no_sec_network=args.no_sec_network, sec_timeout=args.sec_timeout)
    return 0


# ======================================================================
# SEC 公告可读化：抓取真实事由、8-K Item 翻译、例行公告过滤（纯 Python，零 LLM）
# ======================================================================
SEC_ITEM_ZH = {
    "1.01": "重大协议", "1.02": "终止重大协议", "1.03": "破产或接管",
    "2.01": "并购/资产处置", "2.02": "业绩公布", "2.03": "重大债务", "2.04": "债务加速到期",
    "2.05": "重组/裁员", "2.06": "资产减值", "3.01": "退市或上市规则通知", "3.02": "增发融资",
    "3.03": "股东权利变更", "4.01": "审计变更", "4.02": "此前财报不再可靠", "5.01": "控制权变更",
    "5.02": "高管/董事变动", "5.03": "章程变更", "5.07": "股东投票", "5.08": "股东提名董事",
    "7.01": "监管披露", "8.01": "重要公告", "9.01": "财务报表与附件",
}
SEC_ROUTINE_8K_ITEMS = {"5.02", "5.03", "5.07", "5.08", "3.03"}
SEC_SUBJECT_CACHE_KEY = "_subjects"
SEC_SUBJECT_PARSER_VERSION = 3
SEC_REQUEST_DELAY = 0.15

_MONTHS_EN = {m: i for i, m in enumerate(
    ["january", "february", "march", "april", "may", "june", "july", "august", "september", "october",
     "november", "december"], 1)}
_MONTHS_EN.update({k[:3]: v for k, v in list(_MONTHS_EN.items())})
_MONTHS_EN["sept"] = 9
_QUARTER_WORD = {"first": 1, "second": 2, "third": 3, "fourth": 4}
_QUARTER_ZH = {1: "一", 2: "二", 3: "三", 4: "四"}
_PLACE_ZH = {"Texas": "得克萨斯州", "Arizona": "亚利桑那州", "Japan": "日本", "Germany": "德国", "Kumamoto": "日本熊本"}


def sec_html_to_text(raw: str) -> str:
    from html.parser import HTMLParser

    class P(HTMLParser):
        BLOCK = {"p", "div", "br", "tr", "h1", "h2", "h3", "h4", "h5", "li", "table", "td", "th", "section"}

        def __init__(self):
            super().__init__(convert_charrefs=True)
            self.parts: list[str] = []
            self.skip = 0

        def handle_starttag(self, tag, attrs):
            if tag in ("script", "style", "noscript"):
                self.skip += 1
            if tag in self.BLOCK:
                self.parts.append("\n")

        def handle_endtag(self, tag):
            if tag in ("script", "style", "noscript"):
                self.skip = max(0, self.skip - 1)
            if tag in self.BLOCK:
                self.parts.append("\n")

        def handle_data(self, data):
            if not self.skip:
                self.parts.append(data)

    p = P()
    try:
        p.feed(raw)
    except Exception:
        return re.sub(r"<[^>]+>", " ", raw)
    t = "".join(p.parts).replace("\xa0", " ").replace("\u200b", "").replace("\u2060", "")
    t = re.sub(r"[ \t\r\f\v]+", " ", t)
    return re.sub(r"\n\s*\n+", "\n", t).strip()


def _sec_get(url: str, timeout: float = 12.0) -> bytes:
    req = urllib.request.Request(url, headers={"User-Agent": SEC_USER_AGENT, "Accept-Encoding": "gzip, deflate"})
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            raw = resp.read()
            if resp.headers.get("Content-Encoding") == "gzip":
                raw = gzip.decompress(raw)
            return raw
    finally:
        time.sleep(SEC_REQUEST_DELAY)


def sec_filing_documents(filing: dict, timeout: float = 12.0) -> list[tuple[str, str]]:
    """返回 [(文件名, 纯文本)]，主文档排第一；跳过 XBRL 与非 99.x 编号附件以控制请求量。"""
    base = filing["url"].rsplit("/", 1)[0]
    primary = filing["url"].rsplit("/", 1)[-1]
    try:
        idx = json.loads(_sec_get(base + "/index.json", timeout=timeout).decode("utf-8", "replace"))
        names = [str(i.get("name", "")) for i in (idx.get("directory") or {}).get("item", [])]
    except Exception:
        names = []
    docs = [n for n in names if n.lower().endswith((".htm", ".html")) and "-index" not in n
            and not re.match(r"^R\d+\.htm$", n)]
    if primary not in docs:
        docs.insert(0, primary)

    def keep(n: str) -> bool:
        if n == primary:
            return True
        low = n.lower()
        if re.search(r"(ex|dex|exhibit)[-_]?\d", low):
            return "99" in low
        return True

    docs = sorted([d for d in docs if keep(d)], key=lambda n: (n != primary, n))
    out = []
    for n in docs[:6]:
        try:
            raw = _sec_get(base + "/" + n, timeout=timeout)
        except Exception:
            continue
        out.append((n, sec_html_to_text(raw.decode("utf-8", "replace"))))
    return out


def _lines(text: str) -> list[str]:
    return [ln.strip() for ln in (text or "").split("\n") if ln.strip()]


def _month_num(word: str):
    return _MONTHS_EN.get((word or "").lower().rstrip("."))


def _period_zh_month(month_word: str, year: str) -> str:
    m = _month_num(month_word)
    return f"{year} 年 {m} 月" if m else ""


def _clean_headline(h: str) -> str:
    return re.sub(r"\s+", " ", h or "").strip(" •·-–—")[:220]


def _bn_to_yi(amount: str) -> str:
    """billion → 亿（×10）。"""
    try:
        v = float((amount or "").replace(",", "")) * 10
    except ValueError:
        return amount
    return f"{v:.1f}".rstrip("0").rstrip(".")


def _num(s: str) -> str:
    s = (s or "").rstrip(".")
    return s


def _yi(amount: str, unit_word: str) -> str:
    """把 '11.7 billion' / '500,000,000' 之类转成以亿为单位的数字字符串。"""
    try:
        v = float(amount.replace(",", ""))
    except ValueError:
        return amount
    u = (unit_word or "").lower()
    if u == "million":
        v /= 100.0
    elif u == "billion":
        pass
    elif v >= 1e8:
        v /= 1e8
    txt = f"{v:.2f}".rstrip("0").rstrip(".")
    return txt


def _sixk_body_lines(text: str) -> list[str]:
    lines = _lines(text)
    idx = None
    for i, ln in enumerate(lines):
        if re.match(r"^SIGNATURES?$", ln, re.I):
            idx = i
            break
    body = lines[idx:] if idx is not None else lines
    j = 0
    for k, ln in enumerate(body):
        if re.search(r"(?i)chief financial officer|chief executive officer|/s/", ln):
            j = k + 1
    body = body[j:] if j else body
    return [ln for ln in body if not re.match(
        r"(?i)^(taiwan semiconductor manufacturing company limited|\(?[\"“]tsmc[\"”].*|asml holding n\.v\. \(registrant\)|.*chief executive.*|.*president.*)$", ln)]


def _sixk_headline(body: list[str]) -> str:
    head = []
    for ln in body[:4]:
        if re.match(r"^(?:[A-Z][A-Za-z .]+,\s*)?(?:Taiwan|R\.O\.C|Veldhoven|HSINCHU|Hsinchu)", ln) or \
                re.search(r"\s[–—-]\s.*(?:today announced|today reports)", ln) or ln.startswith(("•", "●")):
            break
        head.append(ln)
        if len(" ".join(head)) > 60 and re.search(r"[a-z]$|[.!]$|\d{4}$", ln) and not ln.endswith(("Semiconductor", "and", "of", "the")):
            break
    return _clean_headline(" ".join(head))


def classify_6k(filing: dict, docs: list[tuple[str, str]]) -> dict:
    """识别 6-K 的真实事由，返回 {keep, title, event_type, headline}。"""
    company = filing.get("company") or filing.get("ticker")
    primary_name = filing["url"].rsplit("/", 1)[-1]
    primary_text = next((t for n, t in docs if n == primary_name), docs[0][1] if docs else "")
    body = _sixk_body_lines(primary_text)
    body_text = " ".join(body)
    all_text = " ".join(" ".join(_lines(t)) for _, t in docs)
    names = (" ".join(n for n, _ in docs) + " " + primary_name).lower()
    headline = _sixk_headline(body)
    if re.match(r"(?i)^(?:name:|/s/|signature|by:)", headline or ""):
        ex_titles = []
        for n, t in docs:
            if n == primary_name:
                continue
            cand = extract_exhibit_headline(t)
            if cand:
                ex_titles.append(cand)
        if ex_titles:
            headline = ex_titles[0]
        else:
            return {"keep": False, "title": f"{company} 例行签名页备案", "event_type": "例行申报", "headline": headline}

    # 封面只有「附件清单」的 6-K（如 TSMC 季报、法说会）：以附件描述与附件正文判断事由
    if re.match(r"(?i)^exhibits?\b", headline or "") or re.match(r"(?i)^exhibits?\b", body_text[:20]):
        ex_desc = " ".join(body)
        mq = re.search(r"Consolidated Financial Statements for the (Three|Six|Nine|Twelve) Months Ended ([A-Za-z]+) (\d{1,2}), (\d{4})", ex_desc, re.I)
        if mq:
            qmap = {"three": "一", "six": "二", "nine": "三", "twelve": "四"}
            q = qmap[mq.group(1).lower()]
            mend = _month_num(mq.group(2))
            return {"keep": True, "event_type": "季报", "headline": mq.group(0),
                    "title": f"{company} 第{q}季度合并财务报表（截至 {mq.group(4)}-{mend:02d}-{int(mq.group(3)):02d}）"}
        exhibits_text = " ".join(" ".join(_lines(t)[:80]) for n, t in docs if n != primary_name)
        me = re.search(r"(\d{4}) (First|Second|Third|Fourth) Quarter Earnings Conference", exhibits_text + " " + ex_desc)
        if me or re.search(r"earnings conference", ex_desc, re.I):
            qn = {"first": 1, "second": 2, "third": 3, "fourth": 4}.get(me.group(2).lower()) if me else None
            yr = me.group(1) if me else ""
            title = f"{company} {yr} 年第{_QUARTER_ZH[qn]}季度业绩与法说会材料" if qn else f"{company} 季度业绩与法说会材料"
            g = re.search(r"Revenue is expected to be between US\$([\d.]+) billion and US\$([\d.]+) billion", exhibits_text)
            if g:
                title += f"；下季营收指引 {g.group(1)}–{g.group(2)} 亿美元"
            return {"keep": True, "event_type": "业绩快报", "headline": me.group(0) if me else "Earnings Conference", "title": title}
        headline = _clean_headline(re.sub(r"(?i)^exhibits?\s+exhibit number\s+exhibit description\s+(?:99\.\d\s*)?", "", ex_desc))

    if re.search(r"changes in the shareholdings of", all_text, re.I) or "monthend" in names:
        m = re.search(r"for the month of ([A-Za-z]+) (\d{4})", all_text, re.I)
        per = _period_zh_month(m.group(1), m.group(2)) if m else ""
        return {"keep": False, "title": f"{company} 月度董监高持股变动例行申报" + (f"（{per}）" if per else ""),
                "event_type": "例行申报", "headline": "Monthly report on shareholding changes"}

    m = re.search(r"reports\s+(€|EUR|US\$|\$)\s?([\d.,]+)\s+billion total net sales and\s+(€|EUR|US\$|\$)\s?([\d.,]+)\s+billion net income in Q([1-4])\s+(\d{4})",
                  all_text, re.I)
    if m:
        q, y = int(m.group(5)), m.group(6)
        cur = "亿欧元" if m.group(1) in ("€", "EUR") else "亿美元"
        title = f"{company} {y} 年第{_QUARTER_ZH[q]}季度业绩：净销售额 {_bn_to_yi(m.group(2))} {cur}，净利润 {_bn_to_yi(m.group(4))} {cur}"
        mo = re.search(r"(?:[Ff]ull[- ]year\s+(\d{4})\s+total net sales (?:are )?expected|(?:now\s+)?expects\s+(\d{4})\s+total net sales)\s+to be between\s+(€|\$)\s?([\d.,]+)\s+billion and\s+(€|\$)\s?([\d.,]+)\s+billion",
                       all_text)
        if mo:
            yr = mo.group(1) or mo.group(2)
            title += f"；{yr} 全年净销售额预期 {mo.group(4)}–{mo.group(6)} {cur}"
        return {"keep": True, "title": title, "event_type": "业绩快报", "headline": m.group(0)}

    m = re.search(r"\b([A-Za-z]+)\s+(\d{4})\s+Revenue Report", all_text, re.I)
    if m and _month_num(m.group(1)):
        per = _period_zh_month(m.group(1), m.group(2))
        rev = re.search(r"revenue for [A-Za-z]+ \d{4} was approximately NT\$([\d.,]+) billion(?:, an? (increase|decrease) of ([\d.]+) percent from [A-Za-z]+ \d{4} and an? (increase|decrease) of ([\d.]+) percent from [A-Za-z]+ \d{4})?",
                        all_text, re.I)
        title = f"{company} {per}营收公告"
        if rev:
            title += f"：合并营收约 {_bn_to_yi(rev.group(1))} 亿新台币"
            if rev.group(5):
                mom = "环比增" if rev.group(2).lower() == "increase" else "环比降"
                yoy = "同比增" if rev.group(4).lower() == "increase" else "同比降"
                title += f"（{mom} {rev.group(3)}%，{yoy} {rev.group(5)}%）"
        return {"keep": True, "title": title, "event_type": "月度营收", "headline": m.group(0)}

    if re.search(r"adjustment to cash dividend|dividend adjustment", all_text + " " + names, re.I):
        return {"keep": False, "title": f"{company} 现金股利每股金额微调（例行）", "event_type": "例行申报",
                "headline": "Adjustment to Cash Dividend Per Share"}

    if re.search(r"\bAGM\b|annual general meeting|shareholders[’'] meeting resolutions", all_text, re.I) or "agm" in names:
        if not re.search(r"acqui|merger|capital (?:expenditure|appropriation)|revenue report|financial results", body_text, re.I):
            return {"keep": False, "title": f"{company} 股东大会例行公告", "event_type": "例行申报",
                    "headline": headline or "AGM"}

    # 董事会决议：提取决议要点（季度业绩、股利、资本预算等）
    if re.search(r"Board of Directors Meeting Resolutions", headline, re.I):
        parts = []
        mr = re.search(r"Approved the (\d{4}) (first|second|third|fourth) quarter Business Report and Financial Statements\.?\s*(?:\w+ quarter )?consolidated revenue was NT\$([\d.,]+) billion and net income was NT\$([\d.,]+) billion", body_text, re.I)
        if mr:
            parts.append(f"通过 {mr.group(1)} 年第{_QUARTER_ZH[_QUARTER_WORD[mr.group(2).lower()]]}季度财报（合并营收 {_bn_to_yi(mr.group(3))} 亿新台币，净利润 {_bn_to_yi(mr.group(4))} 亿新台币）")
        mdv = re.search(r"distribution of a NT\$([\d.]+) per share cash dividend for the (first|second|third|fourth) quarter of (\d{4})", body_text, re.I)
        if mdv:
            parts.append(f"派发第{_QUARTER_ZH[_QUARTER_WORD[mdv.group(2).lower()]]}季度现金股利每股 NT${mdv.group(1)}")
        if re.search(r"capital appropriations?|acquisition of machinery|purchase of equipment", body_text, re.I):
            parts.append("核准资本预算/设备采购")
        title = f"{company} 董事会决议" + ("：" + "；".join(parts) if parts else "")
        return {"keep": True, "title": title, "event_type": "董事会决议", "headline": headline}

    # 数据安全事件声明
    if re.search(r"unauthorized access|data breach|cyber(?:security)? incident", headline + " " + body_text[:300], re.I):
        what = "员工个人资料遭未经授权访问" if re.search(r"employee personal data", headline + body_text[:300], re.I) else "数据安全事件"
        return {"keep": True, "title": f"{company} 声明：{what}", "event_type": "重要公告", "headline": headline}

    if re.search(r"\b(?:build|construct)\b.{0,60}\bfab|new fab|fab in|expansion of|capital appropriations?|acquisition of machinery|purchase of (?:machinery|equipment)",
                 headline + " " + body_text[:600], re.I):
        if re.search(r"capital appropriations?", headline, re.I):
            zh = f"{company} 董事会决议与资本预算"
        elif re.search(r"machinery|equipment", headline, re.I):
            zh = f"{company} 购置机器设备"
        else:
            ctx = headline + " " + body_text[:400]
            place = ""
            for key in ("Texas", "Arizona", "Kumamoto", "Japan", "Germany"):
                if re.search(r"\b" + key + r"\b", ctx):
                    place = _PLACE_ZH[key]
                    break
            if not place:
                mloc = re.search(r"\bfab in ([A-Z][A-Za-z]+)", ctx)
                place = mloc.group(1) + " " if mloc else ""
            place = place.strip()
            zh = f"{company} 宣布在{place}新建并运营先进晶圆厂" if place else f"{company} 扩产/资本开支公告"
        amt = re.search(r"capital expenditure[^.]*?(US\$|NT\$|\$)\s?([\d.,]+)\s+(billion|million)", body_text, re.I)
        if amt:
            unit = "亿美元" if amt.group(1) in ("US$", "$") else "亿新台币"
            zh += f"（预计资本开支约 {_yi(amt.group(2), amt.group(3)) if amt.group(3).lower() == 'million' else _num(amt.group(2))} {unit}）"
        return {"keep": True, "title": zh + (f" · {headline}" if headline else ""),
                "event_type": "扩产/资本开支", "headline": headline}

    if headline and len(headline) >= 12 and not re.match(r"(?i)^(form 6-k|report of foreign private issuer)", headline):
        low = headline.lower()
        if re.search(r"dividend", low):
            return {"keep": False, "title": f"{company} 例行股利公告", "event_type": "例行申报", "headline": headline}
        if re.search(r"acqui|merger|definitive agreement", low):
            et, zh = "并购/资产处置", f"{company} 并购公告"
        elif re.search(r"partner|collaborat|agreement", low):
            et, zh = "重大协议", f"{company} 合作/协议公告"
        elif re.search(r"guidance|outlook", low):
            et, zh = "业绩指引", f"{company} 业绩指引"
        else:
            et, zh = "重要公告", f"{company} 重要公告"
        return {"keep": True, "title": f"{zh} · {headline}", "event_type": et, "headline": headline}
    return {"keep": False, "title": f"{company} 例行行政备案", "event_type": "例行申报", "headline": headline}


def parse_sec_items(filing: dict) -> list[str]:
    items = filing.get("items")
    if isinstance(items, list) and items:
        return [str(x).strip() for x in items if str(x).strip()]
    m = re.search(r"Items?:\s*([0-9.,\s]+)", filing.get("description", "") or "")
    if m:
        return [x.strip() for x in m.group(1).split(",") if x.strip()]
    return []


def _item_section_text(text: str) -> str:
    m = re.search(r"(?i)\bitem\s+\d\.\d\d", text or "")
    return text[m.start():] if m else (text or "")


def _fiscal_quarter_from_text(text: str):
    m = re.search(r"(first|second|third|fourth) (?:fiscal )?quarter(?: of| and fiscal year)?(?: fiscal(?: year)?)? (\d{4})", text or "", re.I)
    if m:
        return _QUARTER_WORD[m.group(1).lower()], m.group(2)
    m = re.search(r"(?:third|second|first|fourth) quarter fiscal(?: year)? (\d{4})", text or "", re.I)
    if m:
        w = re.match(r"(first|second|third|fourth)", m.group(0), re.I).group(1).lower()
        return _QUARTER_WORD[w], m.group(1)
    m = re.search(r"\bQ([1-4])\s+(?:FY\s*)?(\d{4})", text or "")
    if m:
        return int(m.group(1)), m.group(2)
    return None, None


_EXHIBIT_NOISE_RE = re.compile(
    r"^(?:EX-?\d.*|exhibit\s*\d.*|document|\d{1,3}|news release|press release|for immediate release.*|contacts?:?.*|"
    r"investor contacts?.*|media contacts?.*|.*\.(?:htm|html|jpg|png))$|(?-i:^[a-z0-9_\-]{6,40}$)", re.I)

_CONTACT_LINE_RE = re.compile(
    r"(?i)(investor relations|media relations|media contact|press contact|corporate communications|@|\(\d{3}\)\s*\d{3}[-. ]\d{4}|"
    r"\b\d\.\d{3}\.\d{3}\.\d{4}\b|^contacts?\b)")
_PERSON_LINE_RE = re.compile(r"^[A-Z][a-z]+(?: [A-Z]\.)?(?: [A-Z][a-zA-Z'’-]+){0,2}(?:,? (?:CFA|PhD|CPA))?$")
_ROLE_LINE_RE = re.compile(r"(?i)^(?:senior |vice president,? |vp,? |director|global |head of )?(?:director|president|officer)?[, ]*.*(?:investor relations|communications|public relations|external communications)$")


def _skip_contact_block(lines: list[str]) -> list[str]:
    """跳过新闻稿开头的联系人区块（Contacts / 人名 / 邮箱 / 电话），返回其后的正文行。"""
    out = list(lines)
    i = 0
    in_block = False
    while i < len(out) and i < 20:
        ln = out[i]
        if _CONTACT_LINE_RE.search(ln):
            in_block = True
            i += 1
            continue
        if in_block and (_PERSON_LINE_RE.match(ln) or _ROLE_LINE_RE.match(ln) or len(ln) < 4 or re.match(r"(?i)^(?:telephone|tel|phone)", ln)):
            i += 1
            continue
        if not in_block and _PERSON_LINE_RE.match(ln) and i + 1 < len(out) and _CONTACT_LINE_RE.search(out[i + 1]):
            in_block = True
            i += 1
            continue
        break
    return out[i:] if in_block else out


def extract_exhibit_headline(text: str) -> str:
    """从 Exhibit 99.x 新闻稿开头提取标题行（可能跨两行）。"""
    lines = _skip_contact_block(_lines(text)[:30])[:25]
    start = None
    for i, ln in enumerate(lines):
        if _EXHIBIT_NOISE_RE.match(ln) or len(ln) < 8:
            continue
        start = i
        break
    if start is None:
        return ""
    head = lines[start]
    if head.startswith(("•", "●")) or len(head) > 230:
        return ""
    if start + 1 < len(lines):
        nxt = lines[start + 1]
        if (not re.search(r"[.!?]$|:$|\d{4}$", head) and len(nxt) < 90 and not nxt.startswith(("•", "●"))
                and not re.search(r"\b(?:January|February|March|April|May|June|July|August|September|October|November|December)\s+\d{1,2},\s+\d{4}\b", nxt)
                and (head.endswith(("-", "–", "and", "of")) or nxt[:1].islower())):
            head = head + " " + nxt
    return _clean_headline(head)


def _strip_legal_suffix(name: str) -> str:
    return re.sub(r"[,\s]+(?:Inc|Corp|Corporation|Ltd|Limited|LLC|plc|N\.V|Co)\.?$", "", (name or "").strip(), flags=re.I).strip()


_CUR_UNIT = {"C$": "亿加元", "€": "亿欧元", "$": "亿美元", "US$": "亿美元", "£": "亿英镑", "¥": "亿日元"}


def _amount_yi(sym: str, num: str, unit_word) -> str:
    u = (unit_word or "").lower()
    try:
        v = float(num.replace(",", ""))
    except ValueError:
        return num
    if u == "billion":
        v *= 10
    elif u == "million":
        v /= 100.0
    else:
        v /= 1e8
    return f"{v:.2f}".rstrip("0").rstrip(".")


def _classify_notes(company: str, sec_text: str, amend: str) -> dict:
    amount = ""
    pat_a = r"aggregate principal amount of ((?:C\$|€|US\$|\$|£|¥)\s?[\d.,]+\s*(?:billion|million)?)"
    pat_b = r"((?:C\$|€|US\$|\$|£|¥)\s?[\d.,]+\s*(?:billion|million))\s+aggregate principal amount"
    m = re.search(pat_a, sec_text, re.I) or re.search(pat_b, sec_text, re.I)
    if m:
        raw = m.group(1).replace(" ", "")
        sym = re.match(r"(C\$|€|US\$|\$|£|¥)", raw).group(1)
        num = raw[len(sym):]
        unit_m = re.search(r"(billion|million)$", num, re.I)
        num = re.sub(r"(?i)(billion|million)$", "", num)
        amount = f"{_amount_yi(sym, num, unit_m.group(1) if unit_m else None)} {_CUR_UNIT[sym]}"
    else:
        tranches = re.findall(r"(\$|€|C\$|£|¥)\s?([\d,]{7,})\s+aggregate principal amount", sec_text)
        if tranches and len({t[0] for t in tranches}) == 1:
            total = sum(float(t[1].replace(",", "")) for t in tranches)
            amount = f"{_amount_yi(tranches[0][0], str(total), None)} {_CUR_UNIT[tranches[0][0]]}"
    curword = ""
    mc = re.search(r"(Canadian Dollar|U\.S\. Dollar|Euro|Sterling|Japanese Yen)[- ]?(?:Denominated)?", sec_text, re.I)
    if mc:
        curword = {"canadian dollar": "加元", "u.s. dollar": "美元", "euro": "欧元", "sterling": "英镑", "japanese yen": "日元"}[mc.group(1).lower()]
    done = bool(re.search(r"\b(?:closed|completed|consummated)\b", sec_text, re.I))
    title = f"{company} {'完成' if done else '宣布'}{curword}高级票据发行"
    if amount:
        title += f"（合计约 {amount}）"
    return {"keep": True, "title": title + amend, "event_type": "债券融资", "headline": ""}


def classify_8k(filing: dict, docs: list[tuple[str, str]]) -> dict:
    company = filing.get("company") or filing.get("ticker")
    form = filing.get("form", "8-K")
    items = parse_sec_items(filing)
    core = [i for i in items if i != "9.01"]
    primary_name = filing["url"].rsplit("/", 1)[-1]
    primary_text = next((t for n, t in docs if n == primary_name), docs[0][1] if docs else "")
    section = _item_section_text(primary_text)
    sec_text = " ".join(_lines(section))
    exhibits = [(n, t) for n, t in docs if n != primary_name]
    ex_head = ""
    ex_text = ""
    for n, t in exhibits:
        h = extract_exhibit_headline(t)
        if h and not re.search(r"cfo commentary|supplemental financial|presentation|slides", h, re.I):
            ex_head, ex_text = h, " ".join(_lines(t)[:60])
            break
    amend = "（修订）" if form.endswith("/A") else ""

    if core and set(core) <= SEC_ROUTINE_8K_ITEMS:
        labels = "、".join(SEC_ITEM_ZH.get(i, i) for i in core)
        return {"keep": False, "title": f"{company} {labels}（例行治理事项）", "event_type": "例行事项", "headline": ""}

    # 债券发行优先于 1.01/2.03：签订承销协议并完成票据发行
    if re.search(r"notes offering|offering of [^.]{0,120}notes|issuance and sale of [^.]{0,80}notes|senior notes|notes due \d{4}", sec_text, re.I) \
            and "2.02" not in core:
        return _classify_notes(company, sec_text, amend)

    # 业绩
    if "2.02" in core:
        q, y = _fiscal_quarter_from_text(ex_head)
        annual = bool(re.search(r"fiscal year|full[- ]year", ex_head, re.I))
        if not q:
            q, y = _fiscal_quarter_from_text(sec_text)
        if not q:
            # 新闻稿标题只写 "fourth quarter" 而未写年份：从正文 "fiscal 2026 fourth quarter" 等表述补全
            mq = re.search(r"\b(first|second|third|fourth) quarter\b", (ex_head or "") + " " + sec_text[:300], re.I)
            blob = ex_text + " " + sec_text
            my = (re.search(r"\b(20\d\d)\s+(?:first|second|third|fourth)\s+quarter\s+results", blob, re.I)
                  or re.search(r"fiscal(?: year)?\s+(\d{4})\s+(?:first|second|third|fourth)\s+quarter", blob, re.I)
                  or re.search(r"(first|second|third|fourth)\s+(?:fiscal\s+)?quarter\s+(?:of\s+)?(?:fiscal\s+(?:year\s+)?)?(\d{4})", blob, re.I)
                  or re.search(r"fiscal\s+(?:year\s+)?(\d{4})", blob, re.I))
            if mq and my:
                q = _QUARTER_WORD[mq.group(1).lower()]
                y = next(g for g in my.groups() if g and g.isdigit())
        if q and y:
            title = f"{company} {y} 年第{_QUARTER_ZH[q]}季度{'及全年' if annual and q == 4 else ''}业绩快报{amend}"
        else:
            mq = re.search(r"\b(first|second|third|fourth) quarter\b", (ex_head or "") + " " + sec_text[:300], re.I)
            if mq:
                title = f"{company} 第{_QUARTER_ZH[_QUARTER_WORD[mq.group(1).lower()]]}季度业绩快报{amend}"
            else:
                title = f"{company} 季度业绩快报{amend}"
        if ex_head:
            ex_head = re.sub(r"\s+(?:January|February|March|April|May|June|July|August|September|October|November|December)\s+\d{1,2},\s+\d{4}$", "", ex_head)
            title += f" · {ex_head}"
        mrev = re.search(r"(?:Revenue of|revenue of|quarterly revenue of|revenue was|Revenue was)\s+\$([\d.,]+)\s+billion(?:,| for the \w+ quarter,)?\s+(?:and increased\s+)?(up|down|increased|decreased)(?:\s+by)?\s+(\d+(?:\.\d+)?)\s?(?:percent|%)", ex_text, re.I)
        if not mrev:
            mrev = re.search(r"Revenue was \$([\d.,]+)\s+billion and (increased|decreased)\s+(\d+(?:\.\d+)?)%", ex_text, re.I)
        if mrev and mrev.group(2).lower() in ("increased", "decreased"):
            mrev = (mrev.group(1), "up" if mrev.group(2).lower() == "increased" else "down", mrev.group(3))
        if mrev:
            g = mrev if isinstance(mrev, tuple) else (mrev.group(1), mrev.group(2), mrev.group(3))
            mrev = type("M", (), {"group": staticmethod(lambda i: g[i - 1])})
            title += f"（营收 {_bn_to_yi(mrev.group(1))} 亿美元，{'同比增' if mrev.group(2).lower() == 'up' else '同比降'} {mrev.group(3)}%）"
        return {"keep": True, "title": title, "event_type": "业绩快报", "headline": ex_head}

    m = re.search(r"(?:to acquire|acquisition of)\s+(?:all of the equity interests in\s+)?([A-Z][\w.&'’-]*(?:\s+[A-Z][\w.&'’-]*){0,4}?)\s*(?:,|\(|\.| for)", sec_text)
    if m or "2.01" in core:
        target = _strip_legal_suffix(m.group(1)) if m else ""
        title = f"{company} 宣布收购 {target}{amend}" if target else f"{company} 并购/资产交易公告{amend}"
        amt = re.search(r"(?:purchase price of\s+)?(?:approximately\s+)?\$([\d.,]+)\s+(billion|million)", sec_text, re.I)
        if amt and target:
            title += f"（交易金额约 {_yi(amt.group(1), amt.group(2)) if amt.group(2).lower() == 'million' else _bn_to_yi(amt.group(1))} 亿美元）"
        if "3.02" in core and re.search(r"paid in shares|in shares of the Company", sec_text, re.I):
            title += "，以股票支付" if "以股票支付" not in title else ""
        if ex_head:
            title += f" · {ex_head}"
        return {"keep": True, "title": title, "event_type": "并购/资产处置", "headline": ex_head}

    if re.search(r"notes offering|offering of [^.]{0,120}notes|issuance and sale of [^.]{0,80}notes|senior notes|notes due \d{4}", sec_text, re.I):
        amount = ""
        m = re.search(r"aggregate principal amount of ((?:C\$|€|US\$|\$|£)\s?[\d.,]+\s*(?:billion|million)?)", sec_text, re.I)
        if not m:
            m = re.search(r"((?:C\$|€|US\$|\$|£)\s?[\d.,]+\s*(?:billion|million))\s+aggregate principal amount", sec_text, re.I)
        if not m:
            tranches = re.findall(r"(\$|€|C\$|£)\s?([\d,]{7,})\s+aggregate principal amount", sec_text)
            if tranches:
                syms = {t[0] for t in tranches}
                if len(syms) == 1:
                    total = sum(float(t[1].replace(",", "")) for t in tranches)
                    m = (tranches[0][0] + f"{total:.0f}",)
        if m:
            raw = (m[0] if isinstance(m, tuple) else m.group(1)).replace(" ", "")
            sym = re.match(r"(C\$|€|US\$|\$|£)", raw).group(1)
            num = raw[len(sym):]
            unit_m = re.search(r"(billion|million)$", num, re.I)
            num = re.sub(r"(?i)(billion|million)$", "", num)
            unit = {"C$": "亿加元", "€": "亿欧元", "$": "亿美元", "US$": "亿美元", "£": "亿英镑"}[sym]
            amount = f"{_yi(num, unit_m.group(1) if unit_m else '')} {unit}"
        curword = ""
        mc = re.search(r"(Canadian Dollar|U\.S\. Dollar|Euro|Sterling)[- ]Denominated", sec_text, re.I)
        if mc:
            curword = {"canadian dollar": "加元", "u.s. dollar": "美元", "euro": "欧元", "sterling": "英镑"}[mc.group(1).lower()]
        done = bool(re.search(r"\b(?:closed|completed|consummated)\b", sec_text, re.I))
        title = f"{company} {'完成' if done else '宣布'}{curword}高级票据发行"
        if amount:
            title += f"（合计约 {amount}）"
        return {"keep": True, "title": title + amend, "event_type": "债券融资", "headline": ""}

    if "3.02" in core:
        return {"keep": True, "title": f"{company} 增发融资/非注册股份发行{amend}" + (f" · {ex_head}" if ex_head else ""),
                "event_type": "增发融资", "headline": ex_head}

    if re.search(r"revolving credit facility|credit agreement", sec_text, re.I):
        m = re.search(r"(?:provides for an?\s+)?([a-z]+-year|\d+-year),?\s+\$([\d.]+)\s+(billion|million)\s+(?:unsecured\s+)?revolving credit facility", sec_text, re.I)
        title = f"{company} 签订新的循环信贷协议"
        if m:
            yrs = m.group(1).split("-")[0].lower()
            ymap = {"one": 1, "two": 2, "three": 3, "four": 4, "five": 5, "six": 6, "seven": 7}
            yv = ymap.get(yrs, yrs)
            amt = _bn_to_yi(m.group(2)) if m.group(3).lower() == "billion" else _yi(m.group(2), "million")
            title += f"：{yv} 年期、{amt} 亿美元无担保循环信贷额度"
        if re.search(r"replaces the Company.s existing Credit Agreement", sec_text):
            title += "（取代原信贷协议）"
        return {"keep": True, "title": title + amend, "event_type": "重大债务", "headline": ""}

    if ex_head and "1.01" in core and re.search(r"partnership", sec_text, re.I):
        zh = ex_head
        if re.search(r"NVIDIA Guarantees SB Energy's PORTS-Pike Technology Campus in Ohio", ex_head):
            zh = "NVIDIA 为 SB Energy 在俄亥俄州的 PORTS-Pike 科技园区提供担保，专供 NVIDIA AI 算力部署"
        return {"keep": True, "title": f"{company} 签订重大合作协议 · {zh}{amend}", "event_type": "重大协议", "headline": ex_head}

    if "2.03" in core:
        if re.search(r"AI racks", sec_text, re.I):
            zh = f"{company} 安排融资合作方承接部分 AI 机柜采购协议义务"
        else:
            zh = f"{company} 新增大额债务或财务义务"
        return {"keep": True, "title": zh + amend, "event_type": "重大债务", "headline": ""}

    if "1.01" in core or "1.02" in core:
        label = "签订重大协议" if "1.01" in core else "终止重大协议"
        if re.search(r"preferred stock", sec_text, re.I):
            mp = re.search(r"(Mandatory Convertible Preferred Stock|Convertible Preferred Stock|Preferred Stock)", sec_text)
            kind = {"Mandatory Convertible Preferred Stock": "强制可转换优先股"}.get(mp.group(1) if mp else "", "优先股")
            amt = re.search(r"aggregate[^.]*?\$([\d.,]+)\s*(billion|million)?", sec_text, re.I)
            title = f"{company} {label}：{kind}发行承销协议{amend}"
            return {"keep": True, "title": title, "event_type": "重大协议", "headline": mp.group(1) if mp else ""}
        head = ""
        m = re.search(r"Item\s*1\.0[12]\.?\s*(?:Entry into a Material Definitive Agreement\.?|Termination of a Material Definitive Agreement\.?)?\s*([A-Z][^\n]{4,90})", section)
        if m and not re.match(r"On \w+ \d", m.group(1)):
            head = _clean_headline(m.group(1))
        return {"keep": True, "title": f"{company} {label}{amend}" + (f" · {head}" if head else ""),
                "event_type": "重大协议", "headline": head}

    if re.search(r"cash tender offers?", sec_text + " " + ex_head, re.I):
        if re.search(r"pricing terms", sec_text + " " + ex_head, re.I):
            zh = "公布现金要约收购部分已发行债券的定价条款与结果"
        elif re.search(r"launch|commence", sec_text + " " + ex_head, re.I):
            zh = "启动现金要约收购部分已发行债券"
        else:
            zh = "现金要约收购部分已发行债券"
        return {"keep": True, "title": f"{company} {zh}{amend}", "event_type": "债券融资", "headline": ex_head}

    if re.search(r"Long Term Agreement", sec_text) and re.search(r"Tensor Processing Units|TPUs", sec_text):
        m = re.search(r"through up to (\d{4})", sec_text)
        extra = ""
        ma = re.search(r"Anthropic[^.]{0,200}?approximately ([\d.]+) giga", sec_text)
        if ma:
            extra = f"；Anthropic 自 2027 年起经 Broadcom 获得约 {ma.group(1)} GW 算力"
        return {"keep": True, "title": f"{company} 重要公告 · Broadcom 与 Google 签订长期协议，开发供应定制 TPU" + (f"并保障 AI 机柜网络组件供应至 {m.group(1)} 年" if m else "") + extra + amend,
                "event_type": "重要公告", "headline": ""}

    if re.search(r"long-standing technology collaboration|long-term agreements? for", sec_text, re.I):
        m = re.search(r"([A-Z][\w.]*(?: Inc\.)?)\s*(?:\([^)]*\))?\s+and\s+([A-Z][\w.]*(?: Inc\.)?)\s*(?:\([^)]*\))?\s+have agreed to ([^.]{10,160})", sec_text)
        yr = re.search(r"through (\d{4})", sec_text)
        if m:
            a_, b_ = _strip_legal_suffix(m.group(1).replace(" Inc.", "")), _strip_legal_suffix(m.group(2).replace(" Inc.", ""))
            title = f"{a_} 与 {b_} 扩大长期技术合作" + (f"至 {yr.group(1)} 年" if yr else "")
            if re.search(r"custom ASIC", sec_text):
                title += "，由 Broadcom 开发供应定制 ASIC 芯片" if "Broadcom" in (a_, b_) else ""
            return {"keep": True, "title": f"{company} 重要公告 · {title}{amend}", "event_type": "重要公告", "headline": m.group(0)[:200]}
    if re.search(r"recast certain previously reported amounts|segment reporting changes", sec_text, re.I):
        return {"keep": True, "title": f"{company} 因业务分部调整重述此前报告的分部财务数据{amend}", "event_type": "重要公告", "headline": ""}
    if re.search(r"Shareholder Litigation|lawsuits? filed by[^.]*shareholders|Court of Chancery", sec_text, re.I):
        extra = "：诉讼期间暂停发行 C 类股股利" if re.search(r"will not issue any shares of Class C", sec_text, re.I) else ""
        return {"keep": True, "title": f"{company} 披露股东诉讼相关事项{extra}{amend}", "event_type": "重要公告", "headline": ""}
    if re.search(r"declared a (?:quarterly )?cash dividend", sec_text, re.I):
        md = re.search(r"dividend[^.]*?of \$([\d.]+) per share", sec_text, re.I)
        return {"keep": True, "title": f"{company} 董事会宣布季度现金股利" + (f"（每股 ${md.group(1)}）" if md else "") + amend,
                "event_type": "重要公告", "headline": ""}

    head = ex_head
    if not head:
        body = re.sub(r"(?i)^item\s+\d\.\d\d\.?\s*", "", sec_text)
        body = re.sub(r"(?i)^(?:other events|regulation fd disclosure|financial statements and exhibits)\.?\s*", "", body)
        sentences = re.split(r"(?<=[.!?])\s+(?=[A-Z])", body)
        head = _clean_headline(sentences[0] if sentences else "")
        if len(head) > 170:
            cut = max(head.rfind(", ", 0, 170), head.rfind("; ", 0, 170))
            head = head[:cut] if cut > 60 else head[:170].rsplit(" ", 1)[0]
    labels = "、".join(dict.fromkeys(SEC_ITEM_ZH.get(i, "其他事项") for i in core)) or "重要公告"
    return {"keep": True, "title": f"{company} {labels}{amend}" + (f" · {head}" if head else ""),
            "event_type": labels.split("、")[0], "headline": head}


def _usd_to_yi(num: str, unit_word: str) -> str:
    try:
        v = float(num.replace(",", "").rstrip("."))
    except ValueError:
        return num
    yi = v * 10 if unit_word.lower() == "billion" else v / 100
    return (f"{yi:.1f}".rstrip("0").rstrip("."))


def polish_sec_title(title: str, filing: dict) -> str:
    """去掉标题里残留的联系人/签名信息、Item 代号，并把混入的例行治理标签从事件标签中剔除。"""
    t = title or ""
    t = re.sub(r"\s*·\s*(?:Investor Relations(?: Contact)?|Media Relations|Contacts?|Media Contact)\s*:?.*$", "", t, flags=re.I)
    t = re.sub(r"\s*·\s*Name:.*$", "", t, flags=re.I)
    t = re.sub(r"\s*·\s*[A-Z][a-z]+ [A-Z][a-zA-Z'’-]+(?:,? (?:CFA|PhD|CPA))?\s*$", "", t)
    t = re.sub(r"\s*\d?\s*Item\s+\d\.\d\d\.?", "", t)
    t = re.sub(r"\s*·\s*Q\d\s+\d{4}\s+Update\s*\d?\s*(?:Exhibit 99\.\d)?\s*$", "", t)
    # 事件标签里混有股东投票/高管变动等例行项时，去掉例行项
    m = re.match(r"^(.+?)\s+(股东投票|高管/董事变动|章程变更|股东提名董事)(?:、[^·]+)?(\s*·.*)?$", t)
    if m and "、" in t.split(" · ")[0]:
        labels = t.split(" · ")[0]
        comp_part = m.group(1)
        rest = t[len(labels):]
        kept = [x for x in labels[len(comp_part):].strip().split("、") if x not in ("股东投票", "高管/董事变动", "章程变更", "股东提名董事")]
        if kept:
            t = comp_part + " " + "、".join(kept) + rest
    if re.search(r"Submission of Matters to a Vote", t, re.I):
        comp = filing.get("company") or t.split(" ")[0]
        t = f"{comp} 年度股东大会投票结果及其他事项公告"
    return t.strip(" ·")


def classify_periodic(filing: dict) -> dict:
    company = filing.get("company") or filing.get("ticker")
    form = filing.get("form", "")
    base = form.replace("/A", "")
    amend = "（修订）" if form.endswith("/A") else ""
    rdate = filing.get("report_date") or ""
    if base == "10-Q":
        title, et = f"{company} 季度财报 10-Q{amend}", "季报"
    elif base == "10-K":
        title, et = f"{company} 年度财报 10-K{amend}", "年报"
    else:
        title, et = f"{company} 年度财报 20-F{amend}", "年报"
    if rdate:
        title += f"（截至 {rdate}）"
    return {"keep": True, "title": title, "event_type": et, "headline": ""}


REFINE_CACHE_VERSION = 1


def _filing_text_for_refine(filing: dict, subjects: dict, no_network: bool, timeout: float) -> str:
    acc = filing.get("accession_number") or filing.get("id")
    key = "txt:" + str(acc)
    ent = subjects.get(key)
    if isinstance(ent, dict) and ent.get("t") is not None:
        return ent["t"]
    if no_network:
        return ""
    try:
        docs = sec_filing_documents(filing, timeout=timeout)
    except Exception:  # noqa: BLE001
        return ""
    txt = " ".join(" ".join(_lines(t)) for _, t in docs)
    txt = re.sub(r"\s+", " ", txt)[:6000]
    subjects[key] = {"t": txt}
    time.sleep(SEC_REQUEST_DELAY)
    return txt


def refine_sec_result(res: dict, filing: dict, subjects: dict, no_network: bool = False, timeout: float = 12.0) -> dict:
    """对标题仍然笼统的 8-K/6-K 做内容级细化：回购授权、收购、投资者日、终止交易谈判、股权激励等。"""
    if not res or not res.get("keep", True):
        return res
    form = filing.get("form", "")
    if form.replace("/A", "") in ("10-Q", "10-K", "20-F"):
        return res
    title = res.get("title", "")
    company = filing.get("company") or filing.get("ticker")
    items = set(filing.get("items") or [])
    vague = bool(re.search(r"(重要公告|监管披露|股东投票|高管/董事变动|其他事项)(?:、[^·]+)?\s*(?:·|$)", title)) or         "Submission of Matters" in title or "Departure of Directors" in title         or "股东大会投票结果" in title or bool(re.fullmatch(r".+ (?:监管披露|重要公告)(?:、(?:监管披露|重要公告))?(?:（修订）)?", title.strip()))
    if not vague and "5.02" not in items:
        return res
    txt = _filing_text_for_refine(filing, subjects, no_network, timeout)
    if not txt:
        return res
    low = txt.lower()
    out = dict(res)
    m_buy = re.search(r"(?:repurchase|buyback)[^.]{0,200}?\$([\d.,]+)\s*(billion|million)", txt, re.I)
    if "5.02" in items and re.search(r"incentive awards?|performance stock units|compensatory", low) and not re.search(r"resign|retire|appoint", low[:0] or ""):
        if not re.search(r"acquisition|merger|results", low[:3000]):
            out.update(keep=False, event_type="例行事项")
            return out
    if re.search(r"terminated discussions regarding a potential business combination", low):
        out.update(title=f"{company} 宣布终止与 SpaceX 潜在业务合并的谈判" if "spacex" in low else f"{company} 宣布终止潜在业务合并谈判",
                   event_type="并购/资产处置")
        return out
    m_acq = re.search(r"(?:will acquire|to acquire|agreement to acquire|definitive agreement under which the company will acquire)\s+([A-Z][\w.&'’-]*(?:\s+[A-Z][\w.&'’-]*){0,3})", txt)
    if m_acq:
        tgt = re.sub(r"[,.]$", "", m_acq.group(1)).strip()
        out.update(title=f"{company} 宣布收购 {tgt}", event_type="并购/资产处置")
        return out
    m_asr = re.search(r"accelerated share repurchase agreement[^.]{0,160}?\$([\d.,]+)\s*(billion|million)", txt, re.I)
    if m_asr:
        out.update(title=f"{company} 签订加速股票回购协议（约 {_usd_to_yi(m_asr.group(1), m_asr.group(2))} 亿美元）", event_type="回购")
        return out
    m_off = re.search(r"(?:upsized? and pricing of|pricing of|proposed)\s+\$([\d.,]+)\s*(billion|million)\s+(?:common stock|underwritten public)?\s*offering", txt, re.I)         or re.search(r"\$([\d.,]+)\s*(billion|million)\s+(?:underwritten )?public offering of (?:its )?common stock", txt, re.I)
    if m_off and "offering" in low:
        verb = "完成定价" if re.search(r"pricing of|priced", low) else "宣布"
        out.update(title=f"{company} {verb}普通股增发（约 {_usd_to_yi(m_off.group(1), m_off.group(2))} 亿美元）", event_type="增发融资")
        return out
    if m_buy and re.search(r"repurchase (?:program|authorization)|share repurchase", low):
        amt = _usd_to_yi(m_buy.group(1), m_buy.group(2))
        unit = "亿"
        extra = "，并宣布季度股息" if "dividend" in low else ""
        out.update(title=f"{company} 董事会批准股票回购授权（最高约 {amt} {unit}美元）{extra}", event_type="回购")
        return out
    if re.search(r"replenish(?:ment)? of [^.]{0,60}repurchase program", low):
        out.update(title=f"{company} 董事会批准补充股票回购计划额度", event_type="回购")
        return out
    m_day = re.search(r"investor day[^.]{0,80}", txt, re.I)
    if m_day:
        yr = re.search(r"investor day (20\d\d)", txt, re.I)
        out.update(title=f"{company} 举办 {yr.group(1) + ' ' if yr else ''}投资者日".replace("  ", " "), event_type="重要公告")
        return out
    if "5.07" in items and "dividend" in low and "repurchase" in low:
        out.update(title=f"{company} 年度股东大会投票结果；董事会批准股票回购与季度股息", event_type="回购")
        return out
    if "Departure of Directors" in title:
        out.update(keep=False, event_type="例行事项")
        return out
    if "5.07" in items and re.search(r"employee stock purchase plan|equity incentive plan|say-on-pay|advisory vote", low) \
            and not re.search(r"repurchase|acquisition|merger", low):
        out.update(keep=False, event_type="例行事项")
    return out


def describe_filing(filing: dict, subjects: dict, no_network: bool = False, timeout: float = 12.0) -> dict | None:
    """返回可读化结果；例行公告返回 keep=False。结果按 accessionNumber 缓存在 subjects 中。"""
    acc = filing.get("accession_number") or filing.get("id")
    form = filing.get("form", "")
    if form.replace("/A", "") in ("10-Q", "10-K", "20-F"):
        return classify_periodic(filing)

    cached = subjects.get(acc)
    if cached and cached.get("v") == SEC_SUBJECT_PARSER_VERSION and (cached.get("fetched") or no_network):
        return cached
    if no_network:
        return cached  # 可能为 None
    docs = sec_filing_documents(filing, timeout=timeout)
    if not docs:
        return cached
    res = classify_6k(filing, docs) if form.startswith("6-K") else classify_8k(filing, docs)
    res = dict(res, v=SEC_SUBJECT_PARSER_VERSION, fetched=True)
    subjects[acc] = res
    return res


if __name__ == "__main__":
    sys.exit(main())
