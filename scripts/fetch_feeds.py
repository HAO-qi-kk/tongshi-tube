#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
通事资讯站 · 多源抓取与更新脚本
================================

纯 Python 3 标准库实现（零第三方依赖，不调用任何 AI/LLM 接口）。

特性
----
* 并发抓取 sources.json 中所有启用信源；每个信源独立超时，瞬时错误（网络异常 / 5xx / 429）
  按指数退避 + 随机抖动重试；任何单个信源失败、403 或返回畸形 XML/JSON 都不会中断整体运行。
* 兼容 RSS 2.0 / RDF / Atom 1.0 / YouTube Atom（yt:videoId、media:group、media:statistics）、
  Hacker News Firebase API、Hugging Face Daily Papers API、GitHub Trending 页面。
* 礼貌请求头（自定义 UA、Accept、Accept-Encoding: gzip）+ 条件请求（ETag / Last-Modified）。
  验证信息与上次解析结果保存在 data/http_cache.json：HTTP 304 时直接复用缓存条目；
  抓取失败时回退到近期缓存条目（在 health.json 中标记为 cached_fallback）。
* URL 规范化（去除 utm_* / fbclid / gclid / ref / spm / source 等追踪参数）、
  规范化链接 + 标题相似度双重去重、来源权重 × 时间衰减的加权排序。
* YouTube 视频时长补全并缓存于 data/duration_cache.json。
* 所有时间统一输出为 Asia/Shanghai（UTC+8）。

产出
----
    data/feeds.json                   完整结构化数据
    site/feeds-data.js                window.TONGSHI_DATA = {...}（支持 file:// 双击离线打开）
    data/morning_brief_candidates.md  过去 N 小时（默认 24）高权重候选，供每日晨报直接读取
    data/health.json                  各信源健康状态（状态、HTTP 码、错误原因、耗时、条目数）
    data/http_cache.json              ETag / Last-Modified 与上次解析条目缓存
    data/duration_cache.json          YouTube 时长缓存

用法
----
    python3 scripts/fetch_feeds.py
    python3 scripts/fetch_feeds.py --category youtube --category tech_ai
    python3 scripts/fetch_feeds.py --hours 48 --skip-durations
    python3 scripts/fetch_feeds.py --no-cache --dry-run
"""
from __future__ import annotations

import argparse
import concurrent.futures as cf
import datetime as dt
import email.utils
import gzip
import hashlib
import html
import json
import math
import os
import random
import re
import sys
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
import xml.etree.ElementTree as ET
from pathlib import Path
from zoneinfo import ZoneInfo

__version__ = "2.0.0"

ROOT = Path(__file__).resolve().parent.parent
SH = ZoneInfo("Asia/Shanghai")
UTC = dt.timezone.utc

UA = "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/124.0 Safari/537.36"
# 少数站点（如 Stratechery）会对浏览器 UA 返回 403，遇到 403 时改用朴素 UA 再试一次
FALLBACK_UA = "tongshi-tube/1.0 (rss reader; python-urllib)"
BASE_HEADERS = {
    "User-Agent": UA,
    "Accept": "application/rss+xml, application/atom+xml, application/xml;q=0.9, text/xml;q=0.9, "
              "application/json;q=0.9, text/html;q=0.8, */*;q=0.7",
    "Accept-Language": "en-US,en;q=0.9,zh-CN;q=0.8",
    "Accept-Encoding": "gzip",
}

MAX_AGE_DAYS = 30            # 超过 30 天的旧条目不收录
FALLBACK_MAX_AGE_DAYS = 7    # 失败回退只使用 7 天内的缓存
SHORTS_THRESHOLD = 90        # 时长不超过 90 秒视为 Shorts（含等于）
# YouTube RSS 在 GitHub Actions 机房 IP 上易被 503 限流：低并发 + 节流 + 指数退避，仍失败则回退频道页
MAX_DELAY = 2.5              # 其他信源重试最大间隔（秒）

_print_lock = threading.Lock()


def log(*a):
    with _print_lock:
        print(*a, flush=True)


class Paths:
    """输出路径集合，便于测试时指向临时目录。"""

    def __init__(self, root: Path):
        self.root = Path(root)
        self.sources = self.root / "sources.json"
        self.data = self.root / "data"
        self.site = self.root / "site"
        self.feeds_json = self.data / "feeds.json"
        self.feeds_js = self.site / "feeds-data.js"
        self.brief_md = self.data / "morning_brief_candidates.md"
        self.health = self.data / "health.json"
        self.http_cache = self.data / "http_cache.json"
        self.duration_cache = self.data / "duration_cache.json"
        self.first_seen = self.data / "first_seen_cache.json"


# ======================================================================
# HTTP 层：超时、指数退避重试、条件请求、gzip
# ======================================================================
class FetchError(Exception):
    def __init__(self, message, status=None):
        super().__init__(message)
        self.status = status


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *a, **k):
        return None


_noredirect_opener = urllib.request.build_opener(_NoRedirect)


def _decode_body(raw: bytes, headers) -> str:
    enc = (headers.get("Content-Encoding") or "").lower() if headers else ""
    if "gzip" in enc or raw[:2] == b"\x1f\x8b":
        try:
            raw = gzip.decompress(raw)
        except OSError:
            pass
    charset = None
    try:
        charset = headers.get_content_charset()
    except Exception:
        charset = None
    if not charset:
        m = re.search(rb'encoding=["\']([\w-]+)["\']', raw[:200])
        charset = m.group(1).decode("ascii", "ignore") if m else "utf-8"
    try:
        return raw.decode(charset, errors="replace")
    except LookupError:
        return raw.decode("utf-8", errors="replace")


def _retry_after_seconds(headers):
    if not headers:
        return None
    ra = headers.get("Retry-After")
    if not ra:
        return None
    try:
        return max(0.0, min(float(ra), 30.0))
    except ValueError:
        d = parse_date(ra)
        if d:
            return max(0.0, min((d - dt.datetime.now(UTC)).total_seconds(), 30.0))
    return None


def http_get(url, timeout=15.0, retries=3, backoff=0.6, etag=None, last_modified=None,
             conditional=True, follow_redirects=True, sleep=time.sleep, max_delay=MAX_DELAY, ua=None):
    """GET 请求。

    返回 dict：status, text, headers, attempts, not_modified。
    - 304：not_modified=True
    - 瞬时错误（网络异常、超时、429、5xx）按指数退避 + 抖动重试
    - 403 时换用备用 UA 再试一次；404/410 等永久错误不重试
    失败抛出 FetchError（带最后一次 HTTP 状态码）。
    """
    headers = dict(BASE_HEADERS)
    if ua:
        headers["User-Agent"] = ua
    if conditional:
        if etag:
            headers["If-None-Match"] = etag
        if last_modified:
            headers["If-Modified-Since"] = last_modified
    opener = urllib.request.urlopen if follow_redirects else _noredirect_opener.open
    last_err, last_status = None, None
    attempts = 0
    used_fallback_ua = False
    attempt = 0
    while attempt < retries:
        attempts += 1
        wait = None
        try:
            req = urllib.request.Request(url, headers=headers)
            with opener(req, timeout=timeout) as resp:
                raw = resp.read()
                return {"status": resp.status, "text": _decode_body(raw, resp.headers), "headers": resp.headers,
                        "attempts": attempts, "not_modified": False}
        except urllib.error.HTTPError as e:
            code = e.code
            last_status = code
            if code == 304:
                return {"status": 304, "text": "", "headers": e.headers, "attempts": attempts, "not_modified": True}
            if not follow_redirects and code in (301, 302, 303, 307, 308):
                return {"status": code, "text": "", "headers": e.headers, "attempts": attempts,
                        "not_modified": False, "location": e.headers.get("Location") if e.headers else None}
            last_err = f"HTTP {code}"
            if code == 403 and not used_fallback_ua:
                used_fallback_ua = True
                headers["User-Agent"] = FALLBACK_UA
                continue  # 立即用备用 UA 重试，不计入退避
            if code == 429 or 500 <= code < 600:
                wait = _retry_after_seconds(e.headers)
            else:
                break  # 永久性错误
        except Exception as e:  # URLError、timeout、ConnectionReset 等
            reason = getattr(e, "reason", e)
            last_err = f"{type(e).__name__}: {reason}"[:160]
            last_status = None
        attempt += 1
        if attempt < retries:
            delay = wait if wait is not None else min(backoff * (2 ** (attempt - 1)), max_delay)
            sleep(delay + random.uniform(0, backoff * 0.5))
    raise FetchError(last_err or "unknown error", last_status)


# ======================================================================
# 文本清洗
# ======================================================================
_BLOCK_BREAK_RE = re.compile(r"(?i)<br\s*/?>|</p\s*>|</h\d\s*>|</li\s*>|</div\s*>|</blockquote\s*>")
_SCRIPT_RE = re.compile(r"(?is)<(script|style|noscript)\b.*?</\1\s*>")
_TAG_RE = re.compile(r"<[^>]+>")
_WS_RE = re.compile(r"\s+")


def clean_text(s, limit=None) -> str:
    """反转义 HTML 实体、去除标签、合并空白，并可按句末/词边界优雅截断。"""
    if not s:
        return ""
    if not isinstance(s, str):
        s = str(s)
    s = html.unescape(s)
    if "<" in s and ">" in s:  # 双重转义的 HTML（如 &lt;p&gt;）
        s = html.unescape(s)
    s = _SCRIPT_RE.sub(" ", s)
    s = _BLOCK_BREAK_RE.sub(" ", s)
    s = _TAG_RE.sub(" ", s)
    s = s.replace("\xa0", " ").replace("\u200b", "")
    s = _WS_RE.sub(" ", s).strip()
    if limit and len(s) > limit:
        s = truncate(s, limit)
    return s


def truncate(s: str, limit: int) -> str:
    cut = s[:limit]
    best = max(cut.rfind("。"), cut.rfind("！"), cut.rfind("？"), cut.rfind(". "), cut.rfind("! "), cut.rfind("? "))
    if best >= limit * 0.5:
        return cut[: best + 1].strip()
    sp = cut.rfind(" ")
    if sp >= limit * 0.6:
        cut = cut[:sp]
    return cut.rstrip(" ,，;；:：、-") + "…"


def first_sentence(s, limit=140) -> str:
    s = clean_text(s)
    if not s:
        return ""
    m = re.search(r"(.+?[。！？!?])|.+?\.(?:\s|$)", s)
    if m and not m.group(1):
        m = None
        sent_en = re.match(r"(.+?\.)(?:\s|$)", s)
    else:
        sent_en = None
    sent = m.group(1) if m else (sent_en.group(1) if sent_en else s)
    return clean_text(sent, limit)


# ======================================================================
# 时间处理（统一 Asia/Shanghai）
# ======================================================================
def parse_date(s):
    """解析 RFC 822 / RFC 1123 / ISO 8601 / 常见自定义日期，返回 UTC datetime；失败返回 None。"""
    if not s:
        return None
    if isinstance(s, dt.datetime):
        return (s if s.tzinfo else s.replace(tzinfo=UTC)).astimezone(UTC)
    s = str(s).strip()
    s = re.sub(r"<!\[CDATA\[|\]\]>", "", s).strip()
    try:
        d = email.utils.parsedate_to_datetime(s)
        if d is not None:
            if d.tzinfo is None:
                d = d.replace(tzinfo=UTC)
            return d.astimezone(UTC)
    except (TypeError, ValueError, IndexError, OverflowError):
        pass
    iso = s.replace("Z", "+00:00").replace("z", "+00:00")
    iso = re.sub(r"\s+", " ", iso)
    iso = re.sub(r"\s*([+-]\d{2}):?(\d{2})$", r"\1:\2", iso)
    iso = re.sub(r"^(\d{4}-\d{2}-\d{2}) (\d{2}:\d{2}(:\d{2})?)", r"\1T\2", iso)
    try:
        d = dt.datetime.fromisoformat(iso)
        if d.tzinfo is None:
            d = d.replace(tzinfo=UTC)
        return d.astimezone(UTC)
    except ValueError:
        pass
    for fmt in ("%Y-%m-%d %H:%M:%S", "%Y-%m-%d", "%d %b %Y %H:%M:%S", "%Y/%m/%d %H:%M:%S"):
        try:
            return dt.datetime.strptime(s, fmt).replace(tzinfo=UTC)
        except ValueError:
            continue
    return None


def iso_utc(d):
    return d.astimezone(UTC).strftime("%Y-%m-%dT%H:%M:%SZ") if d else None


def sh_str(d, fmt="%Y-%m-%d %H:%M"):
    return d.astimezone(SH).strftime(fmt) if d else None


def parse_sh(s):
    try:
        return dt.datetime.strptime(s, "%Y-%m-%d %H:%M").replace(tzinfo=SH).astimezone(UTC)
    except (TypeError, ValueError):
        return None


# ======================================================================
# URL 规范化与去重
# ======================================================================
_TRACKING_PARAM_RE = re.compile(
    r"^(utm_.*|fbclid|gclid|dclid|msclkid|yclid|igshid|mc_cid|mc_eid|ref|ref_.*|referrer|spm|source|src|from|from_.*|"
    r"cmpid|ncid|ocid|ito|smid|partner|f|rss|_rss|feed|_hsenc|_hsmi|mkt_tok|oly_.*|vero_.*|s|feature|si|share_.*|"
    r"at_medium|at_campaign|traffic_source)$", re.I)


def youtube_id_from_url(url):
    m = re.search(r"(?:v=|youtu\.be/|/shorts/|/embed/|/live/|/v/)([\w-]{11})", url or "")
    return m.group(1) if m else None


def canonical_url(url: str) -> str:
    """规范化 URL：https、去掉 www.、去掉追踪参数与 fragment、去掉末尾斜杠；YouTube 统一为 watch?v=ID。"""
    if not url:
        return ""
    url = html.unescape(url.strip())
    try:
        p = urllib.parse.urlsplit(url)
    except ValueError:
        return url
    host = (p.hostname or "").lower()
    if host.startswith("www."):
        host = host[4:]
    if host in ("youtube.com", "m.youtube.com", "youtu.be", "youtube-nocookie.com"):
        vid = youtube_id_from_url(url)
        if vid:
            return "https://www.youtube.com/watch?v=" + vid
    if p.port and p.port not in (80, 443):
        host = f"{host}:{p.port}"
    q = [(k, v) for k, v in urllib.parse.parse_qsl(p.query, keep_blank_values=True) if not _TRACKING_PARAM_RE.match(k)]
    q.sort()
    path = re.sub(r"/{2,}", "/", p.path or "/")
    if len(path) > 1:
        path = path.rstrip("/")
    return urllib.parse.urlunsplit(("https", host, path, urllib.parse.urlencode(q), ""))


def norm_title(t: str) -> str:
    t = html.unescape(t or "").lower()
    t = re.sub(r"\s+[-|–—]\s+[^-|–—]{2,30}$", "", t)  # 去掉 " - 来源名" 后缀
    return re.sub(r"[\W_]+", "", t)


def title_tokens(t: str):
    t = html.unescape(t or "").lower()
    toks = set(re.findall(r"[a-z0-9]+", t))
    cjk = re.findall(r"[\u4e00-\u9fff]", t)
    toks.update(a + b for a, b in zip(cjk, cjk[1:]))
    return toks


def similar_titles(a: str, b: str, threshold: float = 0.85) -> bool:
    na, nb = norm_title(a), norm_title(b)
    if not na or not nb:
        return False
    if na == nb:
        return True
    if min(len(na), len(nb)) < 12:
        return False
    ta, tb = title_tokens(a), title_tokens(b)
    if not ta or not tb:
        return False
    return len(ta & tb) / len(ta | tb) >= threshold


def item_id(url, title) -> str:
    return hashlib.sha1((canonical_url(url) or title or "").encode("utf-8")).hexdigest()[:16]


def dedupe(items):
    """按规范化 URL + 规范化标题 / 标题相似度去重。权重高者优先保留，其余来源记入 also_in。"""
    kept, by_url, by_title = [], {}, {}
    by_cat = {}
    removed = 0
    epoch = dt.datetime.min.replace(tzinfo=UTC)
    order = sorted(items, key=lambda x: (-x.get("_weight", 1.0), -(x.get("_published") or epoch).timestamp()))
    for it in order:
        cu = canonical_url(it.get("url", ""))
        nt = norm_title(it.get("title", ""))
        cat = it.get("category")
        dup = None
        if cu and cu in by_url:
            dup = by_url[cu]
        elif nt and (cat, nt) in by_title:
            dup = by_title[(cat, nt)]
        else:
            for k in by_cat.get(cat, []):
                if similar_titles(k["title"], it["title"]):
                    dup = k
                    break
        if dup is not None:
            removed += 1
            others = dup.setdefault("also_in", [])
            if it.get("source_name") != dup.get("source_name") and it.get("source_name") not in others:
                others.append(it.get("source_name"))
            if dup.get("_published") is None and it.get("_published") is not None:
                dup["_published"] = it["_published"]
            if cu:
                by_url.setdefault(cu, dup)
            continue
        kept.append(it)
        by_cat.setdefault(cat, []).append(it)
        if cu:
            by_url[cu] = it
        if nt:
            by_title[(cat, nt)] = it
    return kept, removed


def score_item(it, now) -> float:
    """来源权重 × 时间衰减（半衰期约 25 小时）× 热度加成。"""
    pub = it.get("_sort_time")
    age_h = max(0.0, (now - pub).total_seconds() / 3600.0) if pub else 24.0
    recency = math.exp(-age_h / 36.0)
    s = float(it.get("_weight", 1.0)) * (0.25 + 0.75 * recency)
    if it.get("points"):
        s *= 1.0 + min(int(it["points"]), 1000) / 2000.0
    if it.get("upvotes"):
        try:
            s *= 1.0 + min(int(it["upvotes"]), 300) / 600.0
        except (TypeError, ValueError):
            pass
    if it.get("is_short"):
        s *= 0.6
    if it.get("kind") == "repo":
        # GitHub Trending 没有发布时间，first_seen 会把低星仓库抬得过高：
        # 按当日新增 star 缩放，并对「首次收录」时间推断的新鲜度做衰减
        stars = it.get("stars_today")
        stars = int(stars) if isinstance(stars, (int, float)) else 0
        if stars < 50:
            star_factor = 0.45 + 0.25 * (stars / 50.0)
        elif stars < 200:
            star_factor = 0.70 + 0.30 * ((stars - 50) / 150.0)
        else:
            star_factor = min(1.15, 1.0 + (stars - 200) / 2000.0)
        s *= star_factor * 0.85
    noise = soft_ad_penalty(it.get("title", ""))
    if noise < 1.0:
        s *= noise
    if it.get("kind") != "video":
        s *= clickbait_penalty(it.get("title", ""))
    return round(s, 4)


_SOFT_AD_RE = re.compile(
    "|".join([
        r"接盘你的", r"替打工人", r"扛下所有", r"告别.{0,6}苦力", r"震惊", r"限时优惠", r"限时免费", r"免费领",
        r"免费送", r"活动报名", r"报名开启", r"重磅福利", r"福利来袭", r"速抢", r"薅羊毛", r"白嫖", r"抽奖",
        r"一键生成", r"神器来了", r"必看[!！]", r"赶紧收藏", r"不看后悔", r"炸裂", r"封神",
        r"\bsponsored\b", r"\bgiveaway\b", r"\bdeal alert\b",
    ]), re.I)


# 中文转载 / 标题党模式：直接过滤（纯标题党、无信息量）或降权
_CLICKBAIT_DROP_RE = re.compile(r"(震惊[！!]|不看后悔|速看[！!]|赶紧收藏|删前速看|出大事了)")
_CLICKBAIT_DOWNRANK_RE = re.compile(
    r"(本文来自微信公众号|这家公司|这家巨头|竟然|居然|吓坏|刷屏|疯了|赢麻了|杀疯了|慌了|坐不住了|"
    r"彻底爆发|终于出手|太[狠猛]了|[？?]{1}$|[！!]{2,}|[?？]！|[！!]？)"
)


def is_clickbait_or_reprint(title: str) -> bool:
    return bool(_CLICKBAIT_DROP_RE.search(title or ""))


def clickbait_penalty(title: str) -> float:
    """标题党 / 转载措辞降权：命中 ×0.6。"""
    return 0.6 if _CLICKBAIT_DOWNRANK_RE.search(title or "") else 1.0


def soft_ad_penalty(title: str) -> float:
    """标题营销 / 软文 / 标题党措辞惩罚：命中 1 个 ×0.55，命中 2 个及以上 ×0.35。"""
    hits = len(set(m.group(0).lower() for m in _SOFT_AD_RE.finditer(title or "")))
    if hits == 0:
        return 1.0
    return 0.55 if hits == 1 else 0.35



# ======================================================================
# 跨信源事件聚类（纯 Python 关键词/实体重叠，零 LLM）
# ======================================================================
_EN_STOP = frozenset({
    "the", "and", "for", "with", "that", "this", "from", "are", "was", "were", "will", "has", "have", "had",
    "its", "not", "but", "can", "may", "new", "how", "why", "what", "when", "who", "over", "into", "about",
    "after", "before", "more", "most", "out", "off", "all", "one", "two", "now", "says", "said", "report",
    "news", "update", "updates", "top", "best", "first", "last", "next", "year", "years", "day", "days",
    "week", "month", "make", "makes", "made", "get", "gets", "set", "sets", "big", "high", "low", "back",
    "could", "would", "should", "just", "than", "their", "they", "them", "been", "being", "also", "very",
    "via", "under", "amid", "as", "on", "in", "of", "to", "at", "by", "up", "is", "be", "or", "an", "no",
})
_ZH_STOP = frozenset({
    "我们", "你们", "他们", "什么", "怎么", "为什么", "如何", "可以", "已经", "正在", "即将", "正式",
    "发布", "宣布", "推出", "曝光", "消息", "报道", "最新", "今日", "今年", "明年", "全球", "中国",
    "美国", "公司", "市场", "行业", "技术", "产品", "升级", "更新", "开始", "完成", "实现", "突破",
})
_EN_TOKEN_RE = re.compile(r"[a-z0-9][a-z0-9.+-]{1,}")
_ZH_RUN_RE = re.compile(r"[一-鿿]{2,}")


def event_tokens(title: str) -> set[str]:
    """提取用于跨信源事件聚类的关键词与实体集合（中英文兼容）。"""
    t = html.unescape(title or "")
    t = re.sub(r"\s+[-|–—]\s+[^-|–—]{2,30}$", "", t)
    toks: set[str] = set()
    for w in _EN_TOKEN_RE.findall(t.lower()):
        if len(w) >= 3 and w not in _EN_STOP and not w.isdigit():
            toks.add(w)
        elif w in ("ai", "ml", "uk", "us", "eu", "q1", "q2", "q3", "q4", "5g", "6g", "m4", "m5", "r1", "v3", "v4"):
            toks.add(w)
    for run in _ZH_RUN_RE.findall(t):
        for i in range(len(run) - 1):
            bg = run[i:i + 2]
            if bg not in _ZH_STOP:
                toks.add(bg)
    return toks


def cluster_events(items: list[dict], window_hours: float = 48.0) -> tuple[list[dict], int]:
    """对不同信源报道的同一重大事件进行轻量聚类。

    规则：
    - 仅合并不同 source_id、发布时间相差 <= window_hours、且标题关键词重叠度高的非视频条目；
    - 保留得分最高的条目作为主条目（cluster leader），在其上挂载 cluster_count 和 related_links（最多 4 条），
      并给予轻微的多源印证权重加成；
    - 被折叠的从属条目在 items 中仍保留（标记 _clustered_into），但在晨报候选中不再重复占坑。
    返回 (items, merged_count)。
    """
    candidates = [it for it in items if it.get("kind") != "video"]
    candidates.sort(key=lambda x: (-x.get("score", 0.0), -(x.get("_sort_time").timestamp() if x.get("_sort_time") else 0.0)))
    leaders: list[tuple[dict, set[str]]] = []
    merged = 0
    for it in candidates:
        toks = event_tokens(it.get("title", ""))
        if len(toks) < 3:
            it["cluster_count"] = 1
            continue
        t_it = it.get("_sort_time")
        matched = None
        best_sim = 0.0
        for ldr, ltoks in leaders:
            if ldr.get("source_id") == it.get("source_id"):
                continue
            t_ldr = ldr.get("_sort_time")
            if t_it and t_ldr and abs((t_it - t_ldr).total_seconds()) > window_hours * 3600:
                continue
            inter = toks & ltoks
            if len(inter) < 3:
                continue
            overlap = len(inter) / min(len(toks), len(ltoks))
            jaccard = len(inter) / len(toks | ltoks)
            if (overlap >= 0.55 and len(inter) >= 3) or jaccard >= 0.42:
                if overlap > best_sim:
                    best_sim = overlap
                    matched = ldr
        if matched is not None:
            merged += 1
            it["_clustered_into"] = matched["id"]
            matched["cluster_count"] = matched.get("cluster_count", 1) + 1
            rel = matched.setdefault("related_links", [])
            if len(rel) < 4 and not any(r["source_name"] == it["source_name"] for r in rel):
                rel.append({"source_name": it["source_name"], "title": it["title"], "url": it.get("canonical_url") or it["url"]})
            matched["score"] = round(matched["score"] * (1.0 + min(matched["cluster_count"] - 1, 5) * 0.04), 4)
        else:
            it["cluster_count"] = 1
            leaders.append((it, toks))
    return items, merged


# ======================================================================
# 解析器
# ======================================================================
def _local(tag) -> str:
    return tag.rsplit("}", 1)[-1] if isinstance(tag, str) and "}" in tag else str(tag)


def _child_text(el, *names) -> str:
    for c in el:
        if _local(c.tag) in names:
            txt = "".join(c.itertext()).strip()
            if txt:
                return txt
    return ""


def parse_xml_feed(text: str):
    """解析 RSS 2.0 / RDF / Atom 1.0 / YouTube Atom，返回原始条目 dict 列表。畸形 XML 抛出异常。"""
    text = (text or "").lstrip("\ufeff \r\n\t")
    text = re.sub(r"[\x00-\x08\x0b\x0c\x0e-\x1f]", "", text)
    root = ET.fromstring(text.encode("utf-8"))
    entries = [e for e in root.iter() if _local(e.tag) in ("item", "entry")]
    out = []
    for e in entries:
        title = clean_text(_child_text(e, "title"), 300)
        link = ""
        for c in e:
            if _local(c.tag) == "link":
                href = c.get("href")
                rel = c.get("rel", "alternate")
                if href and rel == "alternate":
                    link = href.strip()
                    break
                if (c.text or "").strip() and not href:
                    link = c.text.strip()
                    break
        if not link:
            guid = _child_text(e, "guid", "id")
            if guid.startswith("http"):
                link = guid
        desc = _child_text(e, "description", "summary")
        content = _child_text(e, "encoded", "content")
        if not desc:  # YouTube Atom：media:group/media:description
            for c in e.iter():
                if _local(c.tag) == "description" and c is not e:
                    desc = "".join(c.itertext()).strip()
                    if desc:
                        break
        if not desc:
            desc = content
        date = parse_date(_child_text(e, "pubDate", "published", "date", "updated", "created"))
        rec = {"title": title, "url": html.unescape(link), "summary_raw": desc, "published": date}
        for c in e.iter():
            ln = _local(c.tag)
            if ln == "videoId" and c.text:
                rec["video_id"] = c.text.strip()
            elif ln == "channelId" and c.text and "channel_id" not in rec:
                rec["channel_id"] = c.text.strip()
            elif ln == "statistics" and c.get("views"):
                try:
                    rec["views"] = int(c.get("views"))
                except ValueError:
                    pass
            elif ln == "starRating" and c.get("count") is not None:
                # YouTube Atom：<media:starRating count="..."> 的 count 即公开点赞数（已与 watch 页 likeCount 实测一致）
                try:
                    rec["likes"] = int(c.get("count"))
                except ValueError:
                    pass
            elif ln == "thumbnail" and c.get("url") and "thumbnail" not in rec:
                rec["thumbnail"] = c.get("url")
        if "thumbnail" not in rec:
            m = re.search(r"<img[^>]+src=[\"']([^\"']+)", desc or content or "")
            if m:
                rec["thumbnail"] = html.unescape(m.group(1))
        out.append(rec)
    return out


def base_item(src, title, url, published, summary="", **extra):
    it = {
        "id": item_id(url, title),
        "title": title,
        "url": url,
        "source_id": src["id"],
        "source_name": src["name"],
        "category": src["category"],
        "track": src.get("track"),
        "language": src.get("language", "en"),
        "kind": "article",
        "summary": summary,
        "published_utc": iso_utc(published),
        "published_shanghai": sh_str(published),
        "_published": published,
        "_weight": float(src.get("weight", 1.0)),
    }
    it.update(extra)
    if it.get("track") is None:
        it.pop("track")
    return it


def parse_rss_source(src, text):
    recs = parse_xml_feed(text)
    if not recs:
        raise ValueError("feed 中没有条目")
    limit = int(src.get("max_items", 30))
    items = []
    for r in recs:
        if not r["title"] or not r["url"]:
            continue
        raw = r.get("summary_raw", "")
        kind = "article"
        if src.get("arxiv_new_only"):
            if "Announce Type:" in raw and not re.search(r"Announce Type:\s*(new|cross)", raw):
                continue
            raw = re.sub(r"^.*?Abstract:\s*", "", raw, flags=re.S)
            kind = "paper"
        if is_clickbait_or_reprint(r["title"]):
            continue
        items.append(base_item(src, r["title"], r["url"], r["published"], clean_text(raw, 1500), kind=kind,
                               thumbnail=r.get("thumbnail")))
        if len(items) >= limit:
            break
    return items


def parse_youtube_source(src, text):
    if "<feed" not in text[:3000]:
        raise ValueError("返回内容不是 YouTube Atom feed")
    recs = parse_xml_feed(text)
    items = []
    for r in recs[: int(src.get("max_items", 15))]:
        vid = r.get("video_id") or youtube_id_from_url(r["url"])
        if not vid or not r["title"]:
            continue
        if is_youtube_gossip(r["title"]):
            continue
        items.append(base_item(
            src, r["title"], f"https://www.youtube.com/watch?v={vid}", r["published"],
            clean_text(r.get("summary_raw", ""), 320), kind="video", video_id=vid,
            channel_id=src.get("channel_id"),
            thumbnail=r.get("thumbnail") or f"https://i.ytimg.com/vi/{vid}/hqdefault.jpg",
            views=r.get("views"), likes=r.get("likes"), duration_seconds=None,
            is_short="/shorts/" in (r["url"] or "")))
    if not items:
        raise ValueError("频道 feed 中没有视频")
    return items


def parse_hf_daily(src, text):
    data = json.loads(text)
    if not isinstance(data, list):
        raise ValueError("HF Daily Papers 返回格式异常")
    items = []
    for p in data[: int(src.get("max_items", 40))]:
        if not isinstance(p, dict):
            continue
        paper = p.get("paper") or {}
        pid = paper.get("id")
        title = clean_text(p.get("title") or paper.get("title"), 300)
        if not pid or not title:
            continue
        published = parse_date(p.get("publishedAt") or paper.get("submittedOnDailyAt") or paper.get("publishedAt"))
        up = paper.get("upvotes")
        comments = p.get("numComments")
        gh_stars = paper.get("githubStars")
        summ = clean_text(p.get("summary") or paper.get("summary"), 1500)
        if isinstance(up, int):
            summ = f"▲ {up} · " + summ
        eng = {}
        if isinstance(up, int):
            eng["upvotes"] = up
        if isinstance(comments, int):
            eng["comments"] = comments
        if isinstance(gh_stars, int):
            eng["github_stars"] = gh_stars
        extra = {"upvotes": up, "thumbnail": p.get("thumbnail")}
        if isinstance(comments, int):
            extra["comments"] = comments
        if isinstance(gh_stars, int):
            extra["github_stars"] = gh_stars
        if eng:
            extra["engagement"] = eng
        items.append(base_item(src, title, f"https://huggingface.co/papers/{pid}", published, summ, kind="paper",
                               **extra))
    if not items:
        raise ValueError("HF Daily Papers 未返回论文")
    return items



def _gh_link_count(article_html: str, repo: str, kind: str):
    """从 Trending 卡片链接中读取真实 star / fork 数。数字前可能夹着 SVG，不能假设紧跟在 > 后面。"""
    m = re.search(r'href="/' + re.escape(repo) + r'/' + kind + r'"[^>]*>(.*?)</a>', article_html, re.S)
    if not m:
        return None
    num = re.search(r'([\d,]+)', re.sub(r'<[^>]+>', ' ', m.group(1)))
    if not num:
        return None
    try:
        return int(num.group(1).replace(",", ""))
    except ValueError:
        return None


def parse_github_trending(src, text):
    arts = re.findall(r'<article class="Box-row">(.*?)</article>', text, re.S)
    items = []
    for rank, a in enumerate(arts[: int(src.get("max_items", 25))]):
        m = re.search(r'<h2[^>]*>\s*<a[^>]*href="/([^"/]+/[^"/]+)"', a, re.S)
        if not m:
            continue
        repo = m.group(1)
        dm = re.search(r'<p class="col-9[^"]*"[^>]*>(.*?)</p>', a, re.S)
        desc = clean_text(dm.group(1), 280) if dm else ""
        lang = re.search(r'itemprop="programmingLanguage">([^<]+)<', a)
        stars_n = _gh_link_count(a, repo, "stargazers")
        forks_n = _gh_link_count(a, repo, "forks")
        today = re.search(r'([\d,]+)\s+stars\s+(today|this week|this month)', a)
        today_n = int(today.group(1).replace(",", "")) if today else None
        meta = []
        if lang:
            meta.append(clean_text(lang.group(1)))
        if stars_n is not None:
            meta.append(f"{stars_n:,} stars")
        if today:
            meta.append(f"{today.group(1)} stars {today.group(2)}")
        summary = (" · ".join(meta) + ("　" if meta and desc else "") + desc).strip()
        eng = {}
        if stars_n is not None:
            eng["stars"] = stars_n
        if today_n is not None:
            eng["stars_today"] = today_n
        if forks_n is not None:
            eng["forks"] = forks_n
        it = base_item(src, repo, "https://github.com/" + repo, None, summary, kind="repo",
                       stars=stars_n, stars_today=today_n, forks=forks_n, trending_rank=rank + 1,
                       engagement=eng or None)
        if it.get("engagement") is None:
            it.pop("engagement", None)
        if it.get("stars") is None:
            it.pop("stars", None)
        if it.get("forks") is None:
            it.pop("forks", None)
        it["_weight"] *= 1.0 + max(0, 10 - rank) / 40.0
        items.append(it)
    if not items:
        raise ValueError("GitHub Trending 页面结构变化，未能解析")
    return items


def parse_hn_ids(text, limit):
    ids = json.loads(text)
    if not isinstance(ids, list):
        raise ValueError("HN topstories 返回格式异常")
    return ids[:limit]


def hn_story_to_item(src, rank, s):
    if not isinstance(s, dict) or s.get("type") != "story" or s.get("dead") or s.get("deleted") or not s.get("title"):
        return None
    discuss = f"https://news.ycombinator.com/item?id={s['id']}"
    url = s.get("url") or discuss
    published = dt.datetime.fromtimestamp(s.get("time", 0), UTC)
    pts, cm = int(s.get("score", 0) or 0), int(s.get("descendants", 0) or 0)
    it = base_item(src, clean_text(s["title"], 300), url, published,
                   f"HN 热榜第 {rank + 1} 位 · {pts} 分 · {cm} 条讨论",
                   points=pts, comments=cm, discussion_url=discuss, hn_rank=rank + 1,
                   engagement={"score": pts, "comments": cm})
    it["_weight"] *= 1.0 + max(0, 20 - rank) / 50.0
    return it


# ======================================================================
# 单信源抓取（故障隔离）
# ======================================================================
def _cache_entry_items(entry):
    """从缓存条目恢复内部字段。"""
    out = []
    for p in (entry or {}).get("items", []):
        q = dict(p)
        q["_published"] = parse_date(q.get("published_utc")) if q.get("published_utc") else None
        out.append(q)
    return out


def _serialize_for_cache(items):
    return [{k: v for k, v in it.items() if not k.startswith("_")} for it in items]


# ======================================================================
# YouTube 限速、退避与频道页回退（应对 GitHub Actions 机房 IP 的 RSS 503 限流）
# ======================================================================
YT_WORKERS = 2                 # YouTube 专用低并发
YT_PACE_RANGE = (0.45, 0.9)    # 相邻两次 YouTube 请求之间的随机间隔（秒）
YT_FEED_RETRIES = 3            # RSS 最多尝试次数
YT_BACKOFF = 1.5               # 503/429 指数退避基础间隔（秒）
YT_MAX_DELAY = 6.0
YT_CHANNEL_PAGE = "https://www.youtube.com/channel/{cid}/videos"
YT_INNERTUBE = "https://www.youtube.com/youtubei/v1/browse?prettyPrint=false"
YT_VIDEOS_TAB_PARAMS = "EgZ2aWRlb3PyBgQKAjoA"   # 频道「视频」标签页


class _Pacer:
    """全局节流器：保证相邻请求起点间隔在给定随机范围内（跨线程共享）。"""

    def __init__(self, lo, hi):
        self.lo, self.hi = lo, hi
        self._lock = threading.Lock()
        self._next_at = 0.0

    def wait(self, sleep=time.sleep):
        with self._lock:
            now = time.monotonic()
            start = max(now, self._next_at)
            self._next_at = start + random.uniform(self.lo, self.hi)
        if start > now:
            sleep(start - now)


YT_PACER = _Pacer(*YT_PACE_RANGE)


def _paced_get(url, **kw):
    YT_PACER.wait()
    return http_get(url, **kw)


def _json_after(text, marker):
    i = text.find(marker)
    if i < 0:
        return None
    j = text.find("{", i)
    if j < 0:
        return None
    try:
        obj, _ = json.JSONDecoder().raw_decode(text[j:])
        return obj
    except ValueError:
        return None


def _walk(obj):
    if isinstance(obj, dict):
        yield obj
        for v in obj.values():
            yield from _walk(v)
    elif isinstance(obj, list):
        for v in obj:
            yield from _walk(v)


def _badge_seconds(txt):
    if not txt or not re.fullmatch(r"\d{1,2}(?::\d{2}){1,2}", txt.strip()):
        return None
    secs = 0
    for part in txt.strip().split(":"):
        secs = secs * 60 + int(part)
    return secs


def parse_channel_videos_json(data, limit=30):
    """从频道「视频」页 ytInitialData 或 innertube browse JSON 提取视频列表。

    频道页只给出缩写播放量（如 31K）与相对时间（如 9 hours ago），因此这里只取
    video_id、标题与时长角标；精确播放量、点赞数与发布时间随后由 watch 页元数据补全。
    """
    out, seen = [], set()
    for node in _walk(data):
        lv = node.get("lockupViewModel")
        if isinstance(lv, dict) and lv.get("contentType") in (None, "LOCKUP_CONTENT_TYPE_VIDEO"):
            vid = lv.get("contentId")
            title = None
            try:
                title = lv["metadata"]["lockupMetadataViewModel"]["title"]["content"]
            except (KeyError, TypeError):
                pass
            dur = None
            for sub in _walk(lv.get("contentImage", {})):
                b = sub.get("thumbnailBadgeViewModel")
                if isinstance(b, dict) and _badge_seconds(b.get("text")) is not None:
                    dur = _badge_seconds(b.get("text"))
                    break
            if vid and title and vid not in seen and re.fullmatch(r"[\w-]{11}", vid):
                seen.add(vid)
                out.append({"video_id": vid, "title": clean_text(title, 300), "duration_seconds": dur,
                            "is_short": False})
        vr = node.get("videoRenderer") or node.get("gridVideoRenderer")
        if isinstance(vr, dict) and vr.get("videoId") and vr["videoId"] not in seen:
            vid = vr["videoId"]
            title = ""
            t = vr.get("title") or {}
            if isinstance(t, dict):
                title = t.get("simpleText") or "".join(r.get("text", "") for r in t.get("runs", []))
            dur = _badge_seconds(((vr.get("lengthText") or {}).get("simpleText")))
            seen.add(vid)
            out.append({"video_id": vid, "title": clean_text(title, 300), "duration_seconds": dur,
                        "is_short": False})
    return out[:limit]


def fetch_channel_listing(src, timeout=12.0):
    """RSS 被限流时的回退：频道 /videos 页 HTML → innertube browse。返回 (列表, 方式, http状态)。"""
    cid = src.get("channel_id")
    if not cid:
        raise FetchError("缺少 channel_id，无法回退频道页")
    errors = []
    status = None
    try:
        resp = _paced_get(YT_CHANNEL_PAGE.format(cid=cid), timeout=timeout, retries=2, conditional=False,
                          backoff=1.5, max_delay=5.0)
        status = resp["status"]
        data = _json_after(resp["text"], "ytInitialData")
        vids = parse_channel_videos_json(data) if data else []
        if vids:
            return vids, "channel_page", status
        errors.append("频道页无视频列表")
    except FetchError as e:
        status = e.status
        errors.append(f"频道页 {e}")
    key = None
    try:
        YT_PACER.wait()
        body = json.dumps({"context": {"client": {"clientName": "WEB", "clientVersion": "2.20251222.00.00",
                                                  "hl": "en", "gl": "US"}},
                           "browseId": cid, "params": YT_VIDEOS_TAB_PARAMS}).encode("utf-8")
        req = urllib.request.Request(YT_INNERTUBE, data=body, headers={
            "User-Agent": UA, "Content-Type": "application/json", "Accept-Language": "en-US,en;q=0.9"})
        with urllib.request.urlopen(req, timeout=timeout) as r:
            data = json.loads(_decode_body(r.read(), r.headers))
        vids = parse_channel_videos_json(data)
        if vids:
            return vids, "innertube", 200
        errors.append("innertube 无视频列表")
    except Exception as e:
        errors.append(f"innertube {type(e).__name__}")
    raise FetchError("；".join(errors) or "频道页回退失败", status)


def fetch_source(src, cache_entry=None, *, timeout=15.0, retries=3, use_cache=True, workers=8, now=None):
    """抓取单个信源，永不抛出异常。返回 (items, health, new_cache_entry)。"""
    now = now or dt.datetime.now(UTC)
    t0 = time.monotonic()
    typ = src.get("type", "rss")
    health = {"id": src["id"], "name": src["name"], "category": src["category"], "type": typ,
              "status": "error", "http_status": None, "error": None, "latency_ms": None,
              "item_count": 0, "attempts": 0, "from_cache": False}
    new_entry = cache_entry
    retries_eff = max(retries, YT_FEED_RETRIES) if typ == "youtube" else retries
    timeout_eff = min(timeout, float(src["timeout"])) if src.get("timeout") else timeout
    etag = (cache_entry or {}).get("etag") if use_cache else None
    last_mod = (cache_entry or {}).get("last_modified") if use_cache else None
    try:
        getter = _paced_get if typ == "youtube" else http_get
        urls = [src["url"]] + [u for u in (src.get("fallback_urls") or []) if u and u != src["url"]]
        resp = None
        primary_err = None
        for ui, url in enumerate(urls):
            try:
                resp = getter(url, timeout=timeout_eff, retries=retries_eff if ui == 0 else 2,
                              etag=etag if ui == 0 else None, last_modified=last_mod if ui == 0 else None,
                              conditional=use_cache and ui == 0,
                              **({"backoff": YT_BACKOFF, "max_delay": YT_MAX_DELAY} if typ == "youtube" else {}))
                if ui > 0:
                    health["via"] = "fallback_url"
                break
            except FetchError as e:
                primary_err = primary_err or e
                if ui == len(urls) - 1:
                    raise primary_err
        health["http_status"] = resp["status"]
        health["attempts"] = resp["attempts"]
        if resp["not_modified"]:
            items = _cache_entry_items(cache_entry)
            if not items:
                raise FetchError("HTTP 304 但本地无缓存条目", 304)
            for it in items:
                it["_weight"] = float(src.get("weight", 1.0))
            health.update(status="not_modified", item_count=len(items), from_cache=True)
            return items, health, cache_entry

        text = resp["text"]
        if typ == "rss":
            items = parse_rss_source(src, text)
        elif typ == "youtube":
            items = parse_youtube_source(src, text)
        elif typ == "hf_daily_papers":
            items = parse_hf_daily(src, text)
        elif typ == "github_trending":
            items = parse_github_trending(src, text)
        elif typ == "hn_api":
            ids = parse_hn_ids(text, int(src.get("max_items", 40)))

            def one(pair):
                rank, sid = pair
                try:
                    r = http_get(f"https://hacker-news.firebaseio.com/v0/item/{sid}.json", timeout=min(timeout, 10),
                                 retries=2, conditional=False)
                    return rank, json.loads(r["text"])
                except Exception:
                    return rank, None

            with cf.ThreadPoolExecutor(max(2, min(8, workers))) as ex:
                stories = list(ex.map(one, enumerate(ids)))
            items = [x for x in (hn_story_to_item(src, rk, s) for rk, s in stories) if x]
            if not items:
                raise ValueError("HN 未返回任何故事")
        else:
            raise ValueError(f"未知信源类型 {typ}")

        hdrs = resp["headers"]
        new_entry = {
            "url": src["url"],
            "etag": hdrs.get("ETag") if hdrs else None,
            "last_modified": hdrs.get("Last-Modified") if hdrs else None,
            "fetched_at_utc": iso_utc(now),
            "items": _serialize_for_cache(items),
        }
        health.update(status="ok", item_count=len(items))
        return items, health, new_entry
    except Exception as e:  # 故障隔离：任何异常都只影响本信源
        if isinstance(e, FetchError) and e.status is not None:
            health["http_status"] = e.status
        health["error"] = (f"{type(e).__name__}: {e}" if not isinstance(e, FetchError) else str(e))[:200]
        items = []
        if typ == "youtube":
            try:
                listing, via, st = fetch_channel_listing(src, timeout=timeout_eff)
                items = []
                for r in listing[: int(src.get("max_items", 15))]:
                    if is_youtube_gossip(r["title"]):
                        continue
                    vid = r["video_id"]
                    items.append(base_item(
                        src, r["title"], f"https://www.youtube.com/watch?v={vid}", None,
                        "", kind="video", video_id=vid, channel_id=src.get("channel_id"),
                        thumbnail=f"https://i.ytimg.com/vi/{vid}/hqdefault.jpg",
                        views=None, likes=None, duration_seconds=r.get("duration_seconds"),
                        is_short=bool(r.get("is_short")), needs_watch_meta=True))
                if items:
                    health.update(status="ok", item_count=len(items), via=via, from_cache=False,
                                  error=(health["error"] or "") + f"；已改用{via}回退")
                    health["rss_http_status"] = health["http_status"]
                    health["http_status"] = st
                    return items, health, cache_entry
            except Exception as fe:
                health["error"] = (health["error"] + f"；频道页回退失败：{fe}")[:240]
        fetched_at = parse_date((cache_entry or {}).get("fetched_at_utc"))
        if cache_entry and fetched_at and (now - fetched_at).days < FALLBACK_MAX_AGE_DAYS:
            items = _cache_entry_items(cache_entry)
            for it in items:
                it["_weight"] = float(src.get("weight", 1.0))
        if items:
            health.update(status="cached_fallback", item_count=len(items), from_cache=True)
        else:
            health.update(status="error", item_count=0)
        return items, health, cache_entry
    finally:
        health["latency_ms"] = int((time.monotonic() - t0) * 1000)


# ======================================================================
# YouTube 时长补全
# ======================================================================
LEN_RE = re.compile(r'"lengthSeconds":"(\d+)"')
CANON_RE = re.compile(r'<link rel="canonical" href="([^"]+)"')
SHORTS_RE = re.compile(r'"isShortsEligible":true')


DURATION_FALLBACK_UA = "Mozilla/5.0 (compatible; Googlebot/2.1; +http://www.google.com/bot.html)"

# 本轮运行中，浏览器 UA 访问 watch 页是否已被重定向到反爬验证页（一旦发现，后续直接走备用入口）
_watch_blocked = threading.Event()


VIEWCOUNT_RE = re.compile(r'"viewCount":"(\d+)"')
LIKECOUNT_RE = re.compile(r'"likeCount":"?(\d+)')
PUBDATE_RE = re.compile(r'"publishDate":"([^"]+)"')
LIVE_RE = re.compile(r'"isLive(?:Content)?":true|"isUpcoming":true')


def _extract_watch_meta(text):
    """从 watch 页公开数据提取时长、Shorts 标记、精确播放量、点赞数、发布时间。全部取页面原文数字。"""
    if not text or "google.com/sorry" in text[:3000] or '"status":"LOGIN_REQUIRED"' in text:
        return None
    m = LEN_RE.search(text)
    if not m:
        return None
    secs = int(m.group(1))
    canon = CANON_RE.search(text)
    short = secs <= SHORTS_THRESHOLD or bool(canon and "/shorts/" in canon.group(1))
    meta = {"duration_seconds": secs, "is_short": short}
    mv = VIEWCOUNT_RE.search(text)
    if mv:
        meta["views"] = int(mv.group(1))
    ml = LIKECOUNT_RE.search(text)
    if ml:
        meta["likes"] = int(ml.group(1))
    mp = PUBDATE_RE.search(text)
    if mp:
        d = parse_date(mp.group(1))
        if d:
            meta["published_utc"] = iso_utc(d)
    if '"isLive":true' in text or '"isUpcoming":true' in text:
        meta["is_live_or_upcoming"] = True
    return meta


def _extract_duration(text):
    meta = _extract_watch_meta(text)
    if not meta:
        return None
    return meta["duration_seconds"], meta["is_short"]


def fetch_watch_meta(vid, timeout=8.0):
    """返回 (vid, meta)；失败返回 (vid, None)。请求经 YouTube 全局节流。

    1. 首选 watch 页 https://www.youtube.com/watch?v=<id>；
    2. 若 watch 页被重定向到反爬验证页，改读 https://www.youtube.com/live/<id>（同一份公开页面数据）；
    3. 若该页面对浏览器 UA 返回 LOGIN_REQUIRED，则用公开爬虫 UA 再读一次同一页面。
    """
    attempts = []
    if not _watch_blocked.is_set():
        attempts.append((f"https://www.youtube.com/watch?v={vid}", None))
    attempts.append((f"https://www.youtube.com/live/{vid}", None))
    attempts.append((f"https://www.youtube.com/live/{vid}", DURATION_FALLBACK_UA))
    for url, ua in attempts:
        try:
            resp = _paced_get(url, timeout=timeout, retries=1, conditional=False, follow_redirects=False, ua=ua)
        except Exception:
            continue
        if resp["status"] != 200:
            if "watch?v=" in url and resp["status"] in (301, 302, 303, 307, 308):
                _watch_blocked.set()
            continue
        meta = _extract_watch_meta(resp["text"])
        if meta:
            return vid, meta
    return vid, None


def fetch_duration(vid, timeout=8.0):
    vid, meta = fetch_watch_meta(vid, timeout)
    if not meta:
        return vid, None, None
    return vid, meta["duration_seconds"], meta["is_short"]


def _cache_complete(c, need_engagement):
    if not c or c.get("duration_seconds") is None:
        return False
    if need_engagement and (c.get("views") is None or c.get("likes") is None or not c.get("published_utc")):
        return False
    return True


def enrich_durations(videos, cache, enabled=True, workers=2, timeout=8.0):
    """补全时长；对缺少播放量/点赞/发布时间的视频（如频道页回退所得）同时补全互动数据。"""
    by_id = {}
    for v in videos:
        by_id.setdefault(v["video_id"], []).append(v)

    def needs_eng(vid):
        return any(x.get("views") is None or x.get("likes") is None or x.get("_published") is None
                   for x in by_id[vid])

    ids = sorted(by_id)
    todo = [v for v in ids if not _cache_complete(cache.get(v), needs_eng(v))]
    fetched = 0
    if enabled and todo:
        log(f"· 补全 YouTube 时长与互动数据：{len(todo)} 个视频待查询（缓存完整 {len(ids) - len(todo)}）")
        with cf.ThreadPoolExecutor(max(1, min(YT_WORKERS, workers))) as ex:
            for vid, meta in ex.map(lambda v: fetch_watch_meta(v, timeout), todo):
                if meta:
                    old = dict(cache.get(vid) or {})
                    old.update(meta)
                    cache[vid] = old
                    fetched += 1
    for v in videos:
        c = cache.get(v["video_id"]) or {}
        if c.get("duration_seconds") is not None and v.get("duration_seconds") is None:
            v["duration_seconds"] = c.get("duration_seconds")
        if c:
            v["is_short"] = bool(v.get("is_short")) or bool(c.get("is_short"))
        if v.get("views") is None and c.get("views") is not None:
            v["views"] = c["views"]
        if v.get("likes") is None and c.get("likes") is not None:
            v["likes"] = c["likes"]
        if v.get("_published") is None and c.get("published_utc"):
            d = parse_date(c["published_utc"])
            if d:
                v["_published"] = d
        if c.get("is_live_or_upcoming"):
            v["is_live_or_upcoming"] = True
        if v.get("duration_seconds") is not None and v["duration_seconds"] <= SHORTS_THRESHOLD:
            v["is_short"] = True
    return fetched, len(todo)


def public_item(it):
    out = {k: v for k, v in it.items() if not k.startswith("_")}
    if it.get("_clustered_into"):
        out["clustered_into"] = it["_clustered_into"]
    return out


def md_escape(s):
    return (s or "").replace("|", "\\|").replace("[", "\\[").replace("]", "\\]")


def build_morning_brief(data, items, now, hours=24, per_category=6) -> tuple[str, int]:
    track_names = {t["id"]: t["name"] for t in data.get("youtube_tracks", [])}
    cutoff = now - dt.timedelta(hours=hours)
    lines = ["# 通事晨报候选 · 过去 %s 小时高权重条目" % (int(hours) if float(hours).is_integer() else hours), ""]
    lines.append(f"- 生成时间：{sh_str(now)}（上海时间 UTC+8）")
    lines.append(f"- 数据更新：{data['updated_at_shanghai']}（上海时间 UTC+8）")
    lines.append(f"- 说明：按「来源权重 × 时效 × 热度」排序，每个板块取 4–{per_category} 条，同一来源最多 2 条；"
                 "已按链接与标题去重，已过滤 Shorts。纯程序生成，未经 AI 改写。")
    lines.append("")
    total = 0
    for c in data["categories"]:
        pool = []
        for it in items:
            if it["category"] != c["id"] or it.get("is_short") or it.get("_clustered_into"):
                continue
            t = it.get("_sort_time")
            if t is None or t < cutoff or t > now + dt.timedelta(hours=2):
                continue
            pool.append(it)
        pool.sort(key=lambda x: -x["score"])
        picked, per_src = [], {}
        for it in pool:
            if per_src.get(it["source_id"], 0) >= 2:
                continue
            picked.append(it)
            per_src[it["source_id"]] = per_src.get(it["source_id"], 0) + 1
            if len(picked) >= per_category:
                break
        lines.append(f"## {c['name']}（{len(picked)} 条 / {int(hours) if float(hours).is_integer() else hours}h 内共 {len(pool)} 条）")
        lines.append("")
        if not picked:
            lines.append(f"_过去 {int(hours) if float(hours).is_integer() else hours} 小时暂无新条目。_")
            lines.append("")
            continue
        for i, it in enumerate(picked, 1):
            if it.get("published_shanghai"):
                when = it["published_shanghai"]
            else:
                when = f"{it.get('first_seen_shanghai', '')} 首次收录".strip()
            track = f" · {track_names.get(it['track'], it['track'])}" if it.get("track") else ""
            title = it["title"]
            if it.get("kind") == "video" and it.get("duration_seconds"):
                d = int(it["duration_seconds"])
                title += f"（{d // 3600}:{d % 3600 // 60:02d}:{d % 60:02d}）" if d >= 3600 else f"（{d // 60}:{d % 60:02d}）"
            lines.append(f"{i}. **{md_escape(title)}**")
            lines.append(f"   - 来源：{it['source_name']}{track} ｜ 时间：{when}")
            summ = first_sentence(it.get("summary", ""), 150)
            if summ and norm_title(summ) != norm_title(it["title"]):
                lines.append(f"   - 摘要：{summ}")
            link = it["url"]
            if it.get("discussion_url") and it["discussion_url"] != link:
                link += f" ｜ 讨论：{it['discussion_url']}"
            lines.append(f"   - 链接：{link}")
            rel = it.get("related_links") or []
            if rel:
                rel_str = " · ".join(f"[{md_escape(r['source_name'])}]({r['url']})" for r in rel[:4])
                lines.append(f"   - 相关报道（共 {it.get('cluster_count', len(rel) + 1)} 源）：{rel_str}")
            total += 1
        lines.append("")
    lines.append(f"---\n候选合计：{total} 条。")
    return "\n".join(lines) + "\n", total


def atomic_write(path: Path, text: str):
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(path.suffix + ".tmp")
    tmp.write_text(text, encoding="utf-8")
    os.replace(tmp, path)


def load_json(path: Path, default):
    try:
        return json.loads(Path(path).read_text(encoding="utf-8"))
    except Exception:
        return default


def build_health(healths, now, elapsed, extra=None):
    counts = {"ok": 0, "not_modified": 0, "cached_fallback": 0, "error": 0}
    for h in healths:
        counts[h["status"]] = counts.get(h["status"], 0) + 1
    by_cat = {}
    for h in healths:
        c = by_cat.setdefault(h["category"], {"total": 0, "ok": 0, "not_modified": 0, "cached_fallback": 0, "error": 0})
        c["total"] += 1
        c[h["status"]] = c.get(h["status"], 0) + 1
    healthy = counts["ok"] + counts["not_modified"]
    summary = {
        "source_count": len(healths),
        **counts,
        "healthy": healthy,
        "success_rate": round(healthy / len(healths), 4) if healths else 0,
        "avg_latency_ms": int(sum(h["latency_ms"] or 0 for h in healths) / len(healths)) if healths else 0,
        "elapsed_seconds": round(elapsed, 1),
        "by_category": by_cat,
        "problem_sources": [{"id": h["id"], "name": h["name"], "status": h["status"],
                             "http_status": h["http_status"], "error": h["error"]}
                            for h in healths if h["status"] in ("cached_fallback", "error")],
    }
    if extra:
        summary.update(extra)
    return {
        "generated_at_utc": iso_utc(now),
        "generated_at_shanghai": sh_str(now),
        "timezone": "Asia/Shanghai (UTC+8)",
        "summary": summary,
        "sources": sorted(healths, key=lambda h: (h["category"], h["name"].lower())),
    }


# ======================================================================
# YouTube 视频质量与播放量/点赞量审核（纯规则，阈值公开透明）
# ======================================================================
_YT_LOW_QUALITY_RE = re.compile(
    r"(?:#shorts\b|\bshorts\b|\btrailer\b|\bteaser\b|\bclips?\b|\bhighlights\b|"
    r"live\s*stream(?:ing)?\s+(?:soon|starting)|waiting\s+room|\bpremiere\b|"
    r"\bunboxing\b|\bgiveaway\b|\bsweepstakes\b|\breaction\b|\breacts?\s+to\b|\breacting\s+to\b|"
    r"开箱|開箱|抽奖|抽獎|预告片|預告片|直播预告|直播預告|即将直播|即將直播|"
    r"震惊|震驚|不看后悔|不看後悔)",
    re.I,
)

ENGAGEMENT_RULES = {
    "fresh": {"max_age_hours": 24, "views": 1500, "likes": 40, "like_ratio": None},
    "niche_hardcore": {"views": 5000, "likes": 150, "like_ratio": 0.012},
    "broad": {"views": 15000, "likes": 400, "like_ratio": 0.015},
}


def is_youtube_low_quality(title: str) -> bool:
    return is_youtube_gossip(title) or bool(_YT_LOW_QUALITY_RE.search(title or ""))


def audit_video_engagement(v, now, tier="broad"):
    """返回 None 表示通过，否则返回拒绝原因。

    - 发布 ≤ 24h：views >= 1500 且 likes >= 40（点赞缺失时只看播放量，标记 views_only）
    - 发布 > 24h，niche_hardcore：views >= 5000、likes >= 150、点赞率 >= 1.2%
    - 发布 > 24h，broad：views >= 15000、likes >= 400、点赞率 >= 1.5%
    - 播放量缺失：无法核验，拒绝（unverified）
    - 点赞缺失但播放量达标：保留并标记 engagement_audit=views_only（点赞被隐藏的视频不误杀）
    """
    views = v.get("views")
    likes = v.get("likes")
    if views is None:
        return "unverified"
    pub = v.get("_published") or (parse_date(v.get("published_utc")) if v.get("published_utc") else None)
    age_h = (now - pub).total_seconds() / 3600 if pub else 1e9
    fresh = age_h <= 24
    rule = ENGAGEMENT_RULES["fresh"] if fresh else ENGAGEMENT_RULES.get(tier, ENGAGEMENT_RULES["broad"])
    if views < rule["views"]:
        return "low_engagement"
    if likes is None:
        v["engagement_audit"] = "views_only"
        return None
    ratio = (likes / views) if views > 0 else 0.0
    v["like_ratio"] = round(ratio, 4)
    if likes < rule["likes"]:
        return "low_engagement"
    if rule["like_ratio"] is not None and ratio < rule["like_ratio"]:
        return "low_engagement"
    v["engagement_audit"] = "passed"
    return None


def classify_video(v, now, tier="broad"):
    """返回 None 保留，或 shorts / low_quality / low_engagement。"""
    url = v.get("url") or ""
    dur = v.get("duration_seconds")
    if v.get("is_short") or "/shorts/" in url or (dur is not None and dur <= SHORTS_THRESHOLD):
        return "shorts"
    if v.get("is_live_or_upcoming") or dur == 0:
        return "low_quality"
    if is_youtube_low_quality(v.get("title", "")):
        return "low_quality"
    if v.get("_published") is None and not v.get("published_utc"):
        return "low_quality"
    reason = audit_video_engagement(v, now, tier)
    if reason:
        return "low_engagement"
    return None


# ======================================================================
# 主流程
# ======================================================================

# ======================================================================
# 非 YouTube 版面：真实互动审核 + 标准 RSS 质量审核（纯规则，不编造浏览/点赞）
# ======================================================================
ARTICLE_ENGAGEMENT_RULES = {
    "hn": {
        "score_min": 80,
        "discussion_score_min": 50,
        "discussion_comments_min": 25,
        "fresh_hours": 4,
        "fresh_score_min": 35,
    },
    "github_trending": {"stars_today_min": 80, "stars_min": 1500},
    "hf_daily_papers": {"upvotes_min": 15, "fresh_hours": 12, "fresh_upvotes_min": 5},
}

_DEAL_PROMO_RE = re.compile(
    r"(?:"
    r"^\s*deals?\s*[:：]"
    r"|\bdeals?\s*[:：]"
    r"|\b\d{1,3}\s*%\s*off\b"
    r"|\bsave\s+(?:up\s+to\s+)?\$\s*\d"
    r"|\$\s*\d[\d,]*\s+off\b"
    r"|\bpromo\s+code\b|\bcoupons?\b|\bcoupon\s+code\b"
    r"|\bgift\s+guide\b"
    r"|\bwhere\s+to\s+buy\b"
    r"|\blowest\s+price\b|\ball[- ]time\s+low\b"
    r"|\bprice\s+cut\b|\bprice\s+drop\b"
    r"|\bflash\s+sale\b"
    r"|\b(?:is|are|gets?|got)\s+(?:already\s+)?discounted\b"
    r"|\bdiscount(?:ed)?\s+cuts\b"
    r"|\bcleared\s+out\b"
    r"|\bcnbc\s+select\b"
    r"|^\s*sponsored\s*[:：]"
    r"|\bsponsored\s+(?:content|post)\b"
    r"|\bgiveaway\b|\bsweepstakes\b"
    r"|好价|直降|立减|领券|国补好价|促销|限时优惠|优惠券|到手价"
    r")",
    re.I,
)
_BESTBUY_RE = re.compile(r"\bbest\s+buy\b", re.I)
_BESTBUY_PRICE_RE = re.compile(r"\b(?:save|off|drops?|deal|low|discount(?:ed)?|price|cut)\b|\$", re.I)
_AMAZON_DEAL_RE = re.compile(r"\bamazon\b.{0,40}\b(?:deal|discount|%\s*off|coupon)\b|\b(?:deal|discount).{0,40}\bamazon\b", re.I)

_LOW_QUALITY_ARTICLE_RE = re.compile(
    r"(?:"
    r"^\s*(?:quiz|horoscopes?|crossword)\s*[:：]"
    r"|\bhoroscopes?\b|\bcrossword\b"
    r"|\bthe\s+week\s+in\s+pictures\b|^\s*in\s+pictures\s*[:：]"
    r"|^\s*watch\s*[:：].*\b(?:cooks?|recipe|food)\b"
    r"|\brecipe\s+of\s+the\s+(?:day|week)\b"
    r"|\bcelebrity\s+gossip\b"
    r"|\bbest\s+(?:new\s+)?(?:tech\s+and\s+business\s+)?podcasts\b"
    r"|\bpodcasts?\s+(?:picks|recommendations|roundup)\b"
    r"|^\s*(?:pr\s*newswire|globe\s*newswire|business\s*wire)\b"
    r"|\bgift\s+card\b.*\b(?:ways\s+to\s+spend|how\s+to)\b"
    r"|\bhow\s+to\s+(?:send|collect)\b.*\bgift\b"
    r"|\bjust\s+got\s+a\b.*\bchristmas\b"
    r"|\breaders\s+got\s+for\s+christmas\b"
    r"|娱乐八卦|明星八卦|星座运势|抽奖活动"
    r")",
    re.I,
)

_PUBLISHER_RULES = (
    (re.compile(r"financial\s*times|^ft\b", re.I), "financial times"),
    (re.compile(r"^cnbc\b", re.I), "cnbc"),
    (re.compile(r"^wsj\b|wall\s+street\s+journal", re.I), "wsj"),
    (re.compile(r"^nyt\b|new\s+york\s+times", re.I), "nyt"),
    (re.compile(r"^bbc\b", re.I), "bbc"),
    (re.compile(r"techcrunch", re.I), "techcrunch"),
    (re.compile(r"hugging\s*face", re.I), "hugging face"),
    (re.compile(r"^arxiv\b", re.I), "arxiv"),
)


def publisher_key(name: str | None, source_id: str | None = None) -> str:
    """把同一媒体的不同栏目归一成独立信源键，避免把 FT World / FT 算成两家。"""
    raw = (name or "").strip()
    sid = (source_id or "").strip().lower()
    blob = raw + " " + sid.replace("_", " ")
    for pat, key in _PUBLISHER_RULES:
        if pat.search(raw) or pat.search(sid.replace("_", " ")):
            return key
    base = re.split(r"\s*[·|]\s*", raw)[0].strip().lower()
    base = re.sub(r"\s+", " ", base)
    return base or sid


def _as_int(v):
    if isinstance(v, bool) or v is None:
        return None
    if isinstance(v, int):
        return v
    if isinstance(v, float) and v.is_integer():
        return int(v)
    if isinstance(v, str):
        s = v.replace(",", "").strip()
        if re.fullmatch(r"-?\d+", s):
            return int(s)
    return None


def audit_hn_engagement(it, now) -> str | None:
    """HN：score>=80 通过；或 score>=50 且 comments>=25；或发布不足 4 小时且 score>=35。"""
    pts = _as_int(it.get("points"))
    if pts is None and isinstance(it.get("engagement"), dict):
        pts = _as_int(it["engagement"].get("score"))
    comments = _as_int(it.get("comments"))
    if comments is None and isinstance(it.get("engagement"), dict):
        comments = _as_int(it["engagement"].get("comments"))
    if pts is None:
        return "low_engagement"
    comments = comments or 0
    rule = ARTICLE_ENGAGEMENT_RULES["hn"]
    if pts >= rule["score_min"]:
        return None
    if pts >= rule["discussion_score_min"] and comments >= rule["discussion_comments_min"]:
        return None
    pub = it.get("_published") or (parse_date(it.get("published_utc")) if it.get("published_utc") else None)
    age_h = (now - pub).total_seconds() / 3600.0 if pub else 1e9
    if age_h < rule["fresh_hours"] and pts >= rule["fresh_score_min"]:
        return None
    return "low_engagement"


def audit_github_engagement(it) -> str | None:
    """GitHub Trending：今日新增 star < 80 且总 star < 1500 才丢弃。缺总 star 时不把未知当成 0。"""
    today = _as_int(it.get("stars_today"))
    stars = _as_int(it.get("stars"))
    eng = it.get("engagement") if isinstance(it.get("engagement"), dict) else {}
    if today is None:
        today = _as_int(eng.get("stars_today"))
    if stars is None:
        stars = _as_int(eng.get("stars"))
    rule = ARTICLE_ENGAGEMENT_RULES["github_trending"]
    if today is not None and today >= rule["stars_today_min"]:
        return None
    if stars is not None and stars >= rule["stars_min"]:
        return None
    if today is None and stars is None:
        return None
    if stars is None and today is not None and today < rule["stars_today_min"]:
        # 总 star 未知，不能确认 < 1500，保留以免误杀高星低日增仓库
        return None
    if today is None and stars is not None and stars < rule["stars_min"]:
        return "low_engagement"
    return "low_engagement"


def audit_hf_engagement(it, now) -> str | None:
    """HF Daily Papers：超过 12 小时要求 upvotes>=15；12 小时内要求 upvotes>=5。"""
    up = _as_int(it.get("upvotes"))
    if up is None and isinstance(it.get("engagement"), dict):
        up = _as_int(it["engagement"].get("upvotes"))
    if up is None:
        return "low_engagement"
    pub = it.get("_published") or (parse_date(it.get("published_utc")) if it.get("published_utc") else None)
    age_h = (now - pub).total_seconds() / 3600.0 if pub else 1e9
    rule = ARTICLE_ENGAGEMENT_RULES["hf_daily_papers"]
    floor = rule["fresh_upvotes_min"] if age_h <= rule["fresh_hours"] else rule["upvotes_min"]
    if up < floor:
        return "low_engagement"
    return None


def is_deal_or_promo(title: str) -> bool:
    t = title or ""
    if _DEAL_PROMO_RE.search(t):
        return True
    if _BESTBUY_RE.search(t) and _BESTBUY_PRICE_RE.search(t):
        return True
    if _AMAZON_DEAL_RE.search(t):
        return True
    return False


def is_low_quality_article(title: str, summary: str = "") -> bool:
    t = (title or "").strip()
    if not t or len(t) <= 2:
        return True
    if is_clickbait_or_reprint(t):
        return True
    if _LOW_QUALITY_ARTICLE_RE.search(t):
        return True
    return False


def annotate_corroboration(items: list[dict]) -> int:
    """按独立媒体统计 48h 跨源印证数，写入 corroborated_count。返回 corroborated_count>=2 的主条目数。"""
    members: dict[str, list[dict]] = {}
    for it in items:
        parent = it.get("_clustered_into") or it.get("clustered_into")
        if parent:
            members.setdefault(parent, []).append(it)
    multi = 0
    for it in items:
        if it.get("kind") == "video":
            continue
        if it.get("_clustered_into") or it.get("clustered_into"):
            it["corroborated_count"] = 1
            continue
        pubs = set()
        pubs.add(publisher_key(it.get("source_name"), it.get("source_id")))
        for n in it.get("also_in") or []:
            pubs.add(publisher_key(n))
        for m in members.get(it.get("id"), []):
            pubs.add(publisher_key(m.get("source_name"), m.get("source_id")))
            for n in m.get("also_in") or []:
                pubs.add(publisher_key(n))
        pubs.discard("")
        n = max(1, len(pubs))
        it["corroborated_count"] = n
        if n >= 2:
            multi += 1
            it["score"] = round(float(it.get("score") or 0.0) * (1.0 + min(n - 1, 4) * 0.06), 4)
    return multi


def run(args, paths: Paths | None = None) -> dict:
    paths = paths or Paths(ROOT)
    t_start = time.monotonic()
    now = dt.datetime.now(UTC)
    cfg = json.loads(paths.sources.read_text(encoding="utf-8"))
    sources = [s for s in cfg["sources"] if s.get("enabled", True)]
    cats_filter = set(args.category or [])
    if cats_filter:
        unknown = cats_filter - {c["id"] for c in cfg["categories"]}
        if unknown:
            raise SystemExit(f"未知分类：{', '.join(sorted(unknown))}")
        sources = [s for s in sources if s["category"] in cats_filter]
    paths.data.mkdir(parents=True, exist_ok=True)
    paths.site.mkdir(parents=True, exist_ok=True)

    http_cache = {} if args.no_cache else load_json(paths.http_cache, {})
    if not isinstance(http_cache, dict):
        http_cache = {}
    prev = load_json(paths.feeds_json, {})
    prev_items = prev.get("items", []) if isinstance(prev, dict) else []
    first_seen = load_json(paths.first_seen, {})
    duration_cache = load_json(paths.duration_cache, {})

    log(f"通事资讯站 · 开始更新 {sh_str(now)}（上海时间），共 {len(sources)} 个启用信源"
        + (f"（仅分类：{', '.join(sorted(cats_filter))}）" if cats_filter else ""))

    results = {}

    def do(src):
        return src, fetch_source(src, http_cache.get(src["id"]), timeout=args.timeout, retries=args.retries,
                                 use_cache=not args.no_cache, workers=args.workers, now=now)

    others = [s for s in sources if s.get("type") != "youtube"]
    yts = [s for s in sources if s.get("type") == "youtube"]

    def fetch_youtube_all():
        # YouTube 单独低并发（最多 2 线程），请求由 YT_PACER 全局节流，避免机房 IP 突发触发 503
        def do_yt(src):
            return do(src)
        with cf.ThreadPoolExecutor(YT_WORKERS) as ex:
            for src, res in ex.map(do_yt, yts):
                results[src["id"]] = res

    # 新闻类信源与 YouTube 频道并行抓取，缩短整体耗时
    with cf.ThreadPoolExecutor(2) as outer:
        yt_future = outer.submit(fetch_youtube_all) if yts else None
        with cf.ThreadPoolExecutor(max(1, args.workers)) as ex:
            for src, res in ex.map(do, others):
                results[src["id"]] = res
        if yt_future:
            yt_future.result()

    all_items, healths = [], []
    for src in sources:
        items, health, entry = results[src["id"]]
        if entry is not None:
            http_cache[src["id"]] = entry
        # 兼容旧数据：没有 http 缓存时，失败则沿用上次 feeds.json 中该源的条目
        if health["status"] == "error" and prev_items:
            kept = []
            for p in prev_items:
                if p.get("source_id") != src["id"]:
                    continue
                pu = parse_date(p.get("published_utc")) if p.get("published_utc") else None
                if pu is None or (now - pu).days <= MAX_AGE_DAYS:
                    q = dict(p)
                    q["_published"] = pu
                    q["_weight"] = float(src.get("weight", 1.0))
                    kept.append(q)
            if kept:
                items = kept
                health.update(status="cached_fallback", item_count=len(kept), from_cache=True)
        healths.append(health)
        if health["status"] in ("error", "cached_fallback"):
            log(f"  ✗ {src['name']}: {health['error']}（{health['status']}，{health['item_count']} 条）")
        all_items.extend(items)

    # --category 局部更新时保留其他分类的旧条目
    if cats_filter:
        for p in prev_items:
            if p.get("category") in cats_filter:
                continue
            q = dict(p)
            q["_published"] = parse_date(p.get("published_utc")) if p.get("published_utc") else None
            src_w = next((s.get("weight", 1.0) for s in cfg["sources"] if s["id"] == p.get("source_id")), 1.0)
            q["_weight"] = float(src_w)
            all_items.append(q)

    # 频道页回退得到的视频没有精确发布时间：优先沿用上次数据或时长缓存中的真实发布时间与互动数
    prev_by_vid = {p.get("video_id"): p for p in prev_items if p.get("kind") == "video" and p.get("video_id")}
    for it in all_items:
        if it.get("kind") != "video" or not it.get("needs_watch_meta"):
            continue
        old_v = prev_by_vid.get(it.get("video_id")) or {}
        dc = duration_cache.get(it.get("video_id")) or {}
        if it.get("_published") is None:
            d = parse_date(old_v.get("published_utc")) if old_v.get("published_utc") else None
            if d is None and dc.get("published_utc"):
                d = parse_date(dc["published_utc"])
            if d is not None:
                it["_published"] = d
        for fld in ("views", "likes"):
            if it.get(fld) is None:
                val = old_v.get(fld) if old_v.get(fld) is not None else dc.get(fld)
                if val is not None:
                    it[fld] = val

    fresh = []
    for it in all_items:
        p = it.get("_published")
        if p is not None and ((now - p).days > MAX_AGE_DAYS or p > now + dt.timedelta(days=2)):
            continue
        fresh.append(it)

    kept_fresh = []
    video_filter_counts = {"filtered_shorts": 0, "filtered_low_quality": 0, "filtered_low_engagement": 0,
                           "filtered_unverified_engagement": 0}
    article_filter_counts = {
        "filtered_low_engagement_articles": 0,
        "filtered_deals_promo": 0,
        "filtered_low_quality_articles": 0,
        "filtered_low_engagement_hn": 0,
        "filtered_low_engagement_github": 0,
        "filtered_low_engagement_hf": 0,
    }
    for it in fresh:
        if it.get("kind") == "video":
            if is_youtube_gossip(it.get("title", "")) or is_youtube_low_quality(it.get("title", "")):
                video_filter_counts["filtered_low_quality"] += 1
                continue
        else:
            sid = it.get("source_id")
            if sid == "hn_top":
                if audit_hn_engagement(it, now):
                    article_filter_counts["filtered_low_engagement_articles"] += 1
                    article_filter_counts["filtered_low_engagement_hn"] += 1
                    continue
            elif sid == "github_trending":
                if audit_github_engagement(it):
                    article_filter_counts["filtered_low_engagement_articles"] += 1
                    article_filter_counts["filtered_low_engagement_github"] += 1
                    continue
            elif sid == "hf_daily_papers":
                if audit_hf_engagement(it, now):
                    article_filter_counts["filtered_low_engagement_articles"] += 1
                    article_filter_counts["filtered_low_engagement_hf"] += 1
                    continue
            elif it.get("kind") != "paper":
                if is_deal_or_promo(it.get("title", "")):
                    article_filter_counts["filtered_deals_promo"] += 1
                    continue
                if is_low_quality_article(it.get("title", ""), it.get("summary", "")):
                    article_filter_counts["filtered_low_quality_articles"] += 1
                    continue
            elif is_clickbait_or_reprint(it.get("title", "")):
                article_filter_counts["filtered_low_quality_articles"] += 1
                continue
        kept_fresh.append(it)
    fresh = kept_fresh

    deduped, removed = dedupe(fresh)

    for it in deduped:
        fs = first_seen.get(it["id"]) or it.get("first_seen_shanghai")
        if not fs:
            fs = sh_str(now)
        first_seen[it["id"]] = fs
        it["first_seen_shanghai"] = fs
        if it.get("_published") is None:
            it["_sort_time"] = parse_sh(fs) or now
            it["published_utc"] = None
            it["published_shanghai"] = None
        else:
            it["_sort_time"] = it["_published"]
            it["published_utc"] = iso_utc(it["_published"])
            it["published_shanghai"] = sh_str(it["_published"])

    videos = [it for it in deduped if it.get("kind") == "video"]
    enrich_durations(videos, duration_cache, enabled=not args.skip_durations,
                     workers=YT_WORKERS, timeout=min(args.timeout, 8.0))

    tier_by_source = {s["id"]: s.get("engagement_tier", "broad") for s in cfg["sources"]}
    rejected_ids = set()
    for v in videos:
        if v.get("_published") is not None:
            v["published_utc"] = iso_utc(v["_published"])
            v["published_shanghai"] = sh_str(v["_published"])
            v["_sort_time"] = v["_published"]
        if v.get("views") and v.get("likes") is not None:
            v["like_ratio"] = round(v["likes"] / v["views"], 4)
        verdict = classify_video(v, now, tier_by_source.get(v.get("source_id"), "broad"))
        if verdict == "shorts":
            video_filter_counts["filtered_shorts"] += 1
        elif verdict == "low_quality":
            video_filter_counts["filtered_low_quality"] += 1
        elif verdict == "low_engagement":
            if v.get("views") is None:
                video_filter_counts["filtered_unverified_engagement"] += 1
            video_filter_counts["filtered_low_engagement"] += 1
        if verdict:
            rejected_ids.add(v["id"])
        v.pop("needs_watch_meta", None)
    if rejected_ids:
        videos = [v for v in videos if v["id"] not in rejected_ids]
        deduped = [it for it in deduped if it["id"] not in rejected_ids]

    for it in deduped:
        kind = it.get("kind")
        if kind != "video" and it.get("source_id") != "hn_top":
            it["summary"] = extract_one_sentence_summary(it.get("summary", ""), it.get("title", ""),
                                                         source_id=it.get("source_id", ""))
        elif kind != "video" and it.get("source_id") == "hn_top":
            it["summary"] = _finish(it.get("summary", ""), True) if it.get("summary") else ""
        it["score"] = score_item(it, now)
        it["canonical_url"] = canonical_url(it.get("url", ""))
    for it in deduped:
        cu = it.get("canonical_url")
        if cu and it.get("kind") != "video":
            it["url"] = cu  # 去掉 ?f=rss 等追踪参数后的干净链接
    deduped, clustered_count = cluster_events(deduped)
    corroborated_multi = annotate_corroboration(deduped)

    live_ids = {it["id"] for it in deduped}
    first_seen = {k: v for k, v in first_seen.items() if k in live_ids}

    deduped.sort(key=lambda x: x["_sort_time"], reverse=True)
    videos.sort(key=lambda x: x["_sort_time"], reverse=True)

    def within(it, hours):
        return it.get("_sort_time") is not None and (now - it["_sort_time"]).total_seconds() <= hours * 3600

    status_by_id = {h["id"]: h for h in healths}
    prev_status = {s["id"]: s for s in (prev.get("sources", []) if isinstance(prev, dict) else [])}
    src_status = []
    for s in cfg["sources"]:
        if not s.get("enabled", True):
            continue
        st = {"id": s["id"], "name": s["name"], "category": s["category"], "type": s.get("type", "rss"),
              "url": s["url"], "weight": s.get("weight", 1.0), "language": s.get("language", "en")}
        if s.get("track"):
            st.update(track=s["track"], channel_id=s.get("channel_id"), tagline=s.get("tagline", ""))
        h = status_by_id.get(s["id"])
        if h:
            st.update(ok=h["status"] in ("ok", "not_modified"), status=h["status"], item_count=h["item_count"],
                      error=h["error"])
        elif s["id"] in prev_status:  # 局部更新中未抓取的分类，沿用上次状态
            ps = prev_status[s["id"]]
            st.update(ok=ps.get("ok", True), status=ps.get("status", "ok"), item_count=ps.get("item_count", 0),
                      error=ps.get("error"))
        else:
            st.update(ok=True, status="skipped", item_count=0, error=None)
        src_status.append(st)

    cat_stats = []
    for c in cfg["categories"]:
        ci = [it for it in deduped if it["category"] == c["id"]]
        cs = [s for s in src_status if s["category"] == c["id"]]
        cat_stats.append({**c, "source_count": len(cs), "source_ok": sum(1 for s in cs if s.get("ok")),
                          "item_count": len(ci), "items_24h": sum(1 for it in ci if within(it, 24)),
                          "items_48h": sum(1 for it in ci if within(it, 48))})

    enabled_sources = [s for s in cfg["sources"] if s.get("enabled", True)]
    dur_known = sum(1 for v in videos if v.get("duration_seconds") is not None)
    hcount = lambda st: sum(1 for h in healths if h["status"] == st)  # noqa: E731
    failed = [{"id": h["id"], "name": h["name"], "category": h["category"], "status": h["status"],
               "http_status": h["http_status"], "error": h["error"], "item_count": h["item_count"]}
              for h in healths if h["status"] in ("error", "cached_fallback")]
    stats = {
        "source_count": len(enabled_sources),
        "source_fetched": len(healths),
        "source_ok": hcount("ok") + hcount("not_modified"),
        "source_not_modified": hcount("not_modified"),
        "source_cached_fallback": hcount("cached_fallback"),
        "source_failed": hcount("error") + hcount("cached_fallback"),
        "news_source_count": sum(1 for s in enabled_sources if s.get("type") != "youtube"),
        "youtube_channel_count": sum(1 for s in enabled_sources if s.get("type") == "youtube"),
        "item_count": len(deduped),
        "video_count": len(videos),
        "items_24h": sum(1 for it in deduped if within(it, 24)),
        "items_48h": sum(1 for it in deduped if within(it, 48)),
        "videos_48h": sum(1 for v in videos if within(v, 48)),
        "duplicates_removed": removed,
        "events_clustered": clustered_count,
        "duration_known": dur_known,
        "duration_coverage": round(dur_known / len(videos), 4) if videos else 0,
        "shorts_count": sum(1 for v in videos if v.get("is_short")),
        **video_filter_counts,
        **article_filter_counts,
        "corroborated_multi_source": corroborated_multi,
        "videos_with_likes": sum(1 for v in videos if v.get("likes") is not None),
        "videos_views_only": sum(1 for v in videos if v.get("engagement_audit") == "views_only"),
        "elapsed_seconds": round(time.monotonic() - t_start, 1),
    }

    data = {
        "site": cfg.get("site", {}),
        "updated_at_utc": iso_utc(now),
        "updated_at_shanghai": sh_str(now),
        "timezone": "Asia/Shanghai (UTC+8)",
        "stats": stats,
        "categories": cat_stats,
        "youtube_tracks": cfg.get("youtube_tracks", []),
        "sources": src_status,
        "failed_sources": failed,
        "items": [public_item(it) for it in deduped],
        "videos": [public_item(v) for v in videos],
    }
    data["health_summary"] = {
        "total": len(healths),
        "ok": sum(1 for h in healths if h["status"] == "ok"),
        "not_modified": sum(1 for h in healths if h["status"] == "not_modified"),
        "healthy": sum(1 for h in healths if h["status"] in ("ok", "not_modified")),
        "cached_fallback": sum(1 for h in healths if h["status"] == "cached_fallback"),
        "error": sum(1 for h in healths if h["status"] == "error"),
        "problems": [{"name": h["name"], "category": h["category"], "status": h["status"],
                      "http_status": h["http_status"], "reason": h["error"]}
                     for h in healths if h["status"] in ("cached_fallback", "error")],
    }

    health_doc = build_health(healths, now, time.monotonic() - t_start,
                              {"item_count": len(deduped), "video_count": len(videos),
                               "duplicates_removed": removed, "duration_known": dur_known,
                               **video_filter_counts,
                               **article_filter_counts,
                               "corroborated_multi_source": corroborated_multi,
                               "engagement_rules": ARTICLE_ENGAGEMENT_RULES,
                               "videos_with_likes": stats["videos_with_likes"],
                               "youtube_via": {h["id"]: h.get("via", "rss") for h in healths
                                               if h.get("type") == "youtube" and h["status"] in ("ok", "not_modified")}})
    brief_md, brief_total = build_morning_brief(data, deduped, now, hours=args.hours)

    if not args.dry_run:
        atomic_write(paths.feeds_json, json.dumps(data, ensure_ascii=False, indent=1) + "\n")
        js = json.dumps(data, ensure_ascii=False, separators=(",", ":")).replace("</", "<\\/")
        atomic_write(paths.feeds_js, "// 由 scripts/fetch_feeds.py 自动生成，请勿手工编辑\nwindow.TONGSHI_DATA = " + js + ";\n")
        atomic_write(paths.brief_md, brief_md)
        atomic_write(paths.health, json.dumps(health_doc, ensure_ascii=False, indent=1) + "\n")
        if not args.no_cache:
            atomic_write(paths.http_cache, json.dumps(http_cache, ensure_ascii=False, separators=(",", ":")) + "\n")
        atomic_write(paths.duration_cache, json.dumps(duration_cache, ensure_ascii=False, indent=0, sort_keys=True) + "\n")
        atomic_write(paths.first_seen, json.dumps(first_seen, ensure_ascii=False, indent=0, sort_keys=True) + "\n")

    log("")
    log("=" * 66)
    log(f"更新完成：{data['updated_at_shanghai']}（上海时间 UTC+8）  用时 {stats['elapsed_seconds']}s"
        + ("  [dry-run：未写入文件]" if args.dry_run else ""))
    log(f"信源：健康 {stats['source_ok']}/{len(healths)}（其中 304 复用缓存 {stats['source_not_modified']}），"
        f"失败回退缓存 {stats['source_cached_fallback']}，彻底失败 {hcount('error')}")
    for c in cat_stats:
        log(f"  - {c['name']}: 信源 {c['source_ok']}/{c['source_count']}，条目 {c['item_count']}，"
            f"24h {c['items_24h']}，48h {c['items_48h']}")
    log(f"条目总数 {stats['item_count']}（去重移除 {removed}，跨源聚类 {clustered_count}），其中 24h {stats['items_24h']}，48h {stats['items_48h']}")
    log(f"YouTube 视频 {stats['video_count']}，48h 内 {stats['videos_48h']}，时长覆盖 {dur_known}/{len(videos)}"
        f"（{stats['duration_coverage'] * 100:.1f}%），Shorts {stats['shorts_count']}")
    log(f"晨报候选 {brief_total} 条（{args.hours}h 窗口）")
    if not args.dry_run:
        log("输出：data/feeds.json，site/feeds-data.js，data/morning_brief_candidates.md，data/health.json")
    if failed:
        log("异常信源：")
        for f in failed:
            log(f"  - {f['name']} [{f['category']}] {f['status']}: {f['error']}")
    log("=" * 66)
    return {"data": data, "health": health_doc, "brief": brief_md, "brief_total": brief_total}


def build_parser():
    ap = argparse.ArgumentParser(description="通事资讯站 · 多源数据更新（纯 Python 标准库）")
    ap.add_argument("--category", action="append", metavar="ID",
                    help="只更新指定分类（可重复），如 tech_ai / vc_hardtech / geopolitics / markets_macro / gadgets_mobile / youtube")
    ap.add_argument("--hours", type=float, default=24, help="晨报候选时间窗口（小时），默认 24")
    ap.add_argument("--no-cache", action="store_true", help="不发送条件请求，也不写入 http_cache.json")
    ap.add_argument("--skip-durations", "--no-duration", dest="skip_durations", action="store_true",
                    help="跳过 YouTube 时长补全（快速运行）")
    ap.add_argument("--timeout", type=float, default=10.0, help="单次请求超时（秒），默认 10")
    ap.add_argument("--retries", type=int, default=3, help="单个请求最大尝试次数，默认 3（YouTube 频道至少 8 次快速重试）")
    ap.add_argument("--workers", type=int, default=12, help="并发线程数，默认 12")
    ap.add_argument("--dry-run", action="store_true", help="抓取并打印摘要，但不写入任何文件")
    ap.add_argument("--version", action="version", version=f"%(prog)s {__version__}")
    return ap


def main(argv=None):
    args = build_parser().parse_args(argv)
    run(args)
    return 0



# ======================================================================
# 一句话核心摘要（纯 Python，零 LLM）：去样板 → 切句 → 选一句完整事实句
# ======================================================================
_SUMMARY_BOILERPLATE_RES = [
    # 中文
    re.compile(r"本文来自微信公众号\s*[：:]?\s*[^，。\s]+\s*[，、\s]*"),
    re.compile(r"原文标题\s*[：:]\s*《[^》]*》\s*"),
    re.compile(r"(?:^|(?<=[\s，。；]))(?:作者|编辑|編譯|编译|撰文|责编|責編|校对|审校)\s*[丨|｜/：:]\s*[^，。\s]+\s*[，、\s]*"),
    re.compile(r"(?:^|(?<=[\s，。；]))(?:作者|编辑|編譯|编译|来源|來源|出品)\s*[：:]\s*[^，。\s]+\s*[，、\s]*"),
    re.compile(r"出品\s*[|｜/]\s*[^，。\s]+\s*"),
    re.compile(r"题图来自[^。]*。?"),
    re.compile(r"^(?:IT之家|36氪|36氪获悉|虎嗅|钛媒体|界面新闻|界面|财联社|快科技|机器之心|品玩|量子位|雷峰网)\s*"
               r"(?:\d{1,2}\s*月\s*\d{1,2}\s*日)?(?:讯|消息|获悉)?\s*[，,:：\s]*"),
    re.compile(r"^(?:IT之家援引博文介绍|IT之家注)[，,:：\s]*"),
    re.compile(r"^(?:据)?(?:科技媒体|外媒|媒体)\s*[^，。]{0,20}?(?:发布博文|报道|称|透露)\s*[，,:：\s]*"),
    re.compile(r"^Matrix\s*首页推荐\s*Matrix\s*是少数派的写作社区[^。]*。(?:[^。]*。)?\s*文章代表作者个人观点\s*"),
    re.compile(r"[（(](?:新华社|央视新闻|央视|中新社|路透社|彭博社|财联社)[）)]\s*"),
    re.compile(r"点击查看原文.*$|查看全文\s*$|阅读全文\s*$|阅读原文\s*$"),
    # arXiv
    re.compile(r"^arXiv:\S+\s+Announce Type:\s*\S+\s*(?:Abstract:\s*)?"),
    re.compile(r"^Announce Type:\s*\S+\s*(?:Abstract:\s*)?"),
    # 英文
    re.compile(r"^By\s+[A-Z][^\n—|\-]{1,40}?(?:—|\||\s-\s)\s*"),
    re.compile(r"The post\s+.+?\s+appeared first on\s+.+?\.?\s*$", re.S),
    re.compile(r"(?:\s*(?:…|\.\.\.|\[…\]|\[\.\.\.\]))?\s*\b(?:Read more|Continue reading|Read the full(?: story| article)?)\b\s*(?:[\[\]›>→»]*|about .{0,80})\s*$", re.I | re.S),
    re.compile(r"\s*(?:Article URL:|Comments URL:).*$|\s*\bContinue reading\b.*$", re.I | re.S),
    re.compile(r"\s*\b(?:more|More)\s*(?:…|\.\.\.)\s*$"),
    re.compile(r"^<!--.*?-->\s*", re.S),
    re.compile(r"^-->\s*"),
    re.compile(r"^(?:TL;DR|TLDR|摘要)\s*[:：]?\s*", re.I),
    re.compile(r"^▲\s*\d+\s*·\s*"),
    re.compile(r"\s*(?:Get our breaking news email|Sign up for (?:our|the|climate)|Download the Guardian)\b.*$", re.S),
    re.compile(r"\s*•\s*Warning:.*$", re.S),
    re.compile(r"\s*#?欢迎关注.*$|#更多精彩.*$"),
    re.compile(r"^Matrix\s*首页推荐.*$", re.S),
]

_CAPTION_SENTENCE_RE = re.compile(
    r"^(?:Figure|Fig\.?|Epoch|Table)\s*\d+\b|^Results from before and after\b|"
    r"^(?:An?\s+)?(?:\w+\s+){0,3}?(?:image|banner|collage|logo|graphic|illustration|photo|photograph|"
    r"screenshot|artwork|video)\b(?:\s+\w+){0,4}?\s+(?:showing|of|with|featuring|on|in|beside|cycling)\b|"
    r"\b(?:logo|graphic|banner|collage) (?:on|with|of|showing)\b|^(?:Text|Abstract)\b.*\b(?:over|featuring)\b|"
    r"^(?:Scrolling|Animated|Minimal)\b|^a video showing\b|^an? [\w\s]{0,40}\b(?:field|background|sky|landscape)\.?$",
    re.I)
_GOOGLE_ALT_RE = re.compile(
    r"\b(?:graphic|banner|collage|logo|illustration|artwork)\b|\bthe text\b|^Text\s+[\"\u201c]|"
    r"\bAt the (?:top|bottom) (?:right|left)\b|^a video showing\b|^An? \w+ in a \w+ \w+", re.I)
_CONTINUATION_RE = re.compile(r"^(?:And|But|Or|So|Yet|Nor)\b")

_META_SENTENCE_RE = re.compile(
    r"^(?:查看全文|阅读全文|阅读原文|点击查看.*|更多精彩.*|欢迎关注.*|扫码.*|"
    r"greetings from a world where[…. ]*|文章代表作者个人观点。?|matrix首页推荐.*)$", re.I)

_ABBREV = {"u.s", "u.k", "u.n", "e.u", "inc", "dr", "mr", "mrs", "ms", "prof", "no", "vs", "etc",
           "st", "jr", "sr", "co", "corp", "ltd", "e.g", "i.e", "approx", "dept", "govt", "sen", "rep",
           "gen", "jan", "feb", "mar", "apr", "jun", "jul", "aug", "sep", "sept", "oct", "nov", "dec",
           "ph.d", "a.m", "p.m", "mt", "ft"}


def strip_summary_boilerplate(s: str) -> str:
    s = clean_text(s)
    for _ in range(4):
        before = s
        for rx in _SUMMARY_BOILERPLATE_RES:
            s = rx.sub("", s).strip()
        s = s.lstrip("…·|-—:：,， ").strip()
        if s == before:
            break
    return s


# 部分英文媒体（如 The Guardian）的摘要是「无句号导语 + 正文首句」直接拼接，
# 例如 "... low public debt The pursuit of ..."：在「小写词 + 空格 + 大写开头的新句」处补切分。
def split_guardian_standfirst(s: str) -> str:
    """The Guardian 的 RSS 摘要是「无句末标点的导语 + 正文首句」直接拼接；取导语部分作为一句话摘要。"""
    m = re.search(r"[.!?](?:\s|$)", s)
    first_end = m.start() if m else len(s)
    for mm in re.finditer(r"(?<!\w)([A-Za-z0-9]+)\s+(?=[A-Z](?:[a-z]|\s+[A-Z]))", s):
        pos = mm.end(1)
        if not mm.group(1)[0].islower() and not mm.group(1)[0].isdigit() and s[mm.start(1) - 1: mm.start(1)] != "-":
            continue  # 前一个词是大写开头的专名（如 La Paz / Jimmy Lai），不是导语结尾
        if pos >= first_end:
            break
        if pos < 40:
            continue
        if mm.group(1).lower() in _RUNON_SKIP_PREV or (mm.group(1).isdigit() and len(mm.group(1)) < 4):
            continue
        # 前一个词必须是小写普通词，且不能紧跟在逗号之后的列举里
        if not (mm.group(1)[-1].islower() or mm.group(1)[-1].isdigit()):
            continue
        return s[:pos].strip()
    return s


_RUNON_SKIP_PREV = {"said", "says", "say", "told", "tell", "tells", "asked", "warns", "warned", "and", "of", "in",
                    "at", "to", "on", "for", "with", "by", "from", "as", "until", "before", "after", "since", "while",
                    "north", "south", "east", "west", "new", "mr", "mrs", "dr",
                    "under", "over", "against", "amid", "into", "onto", "than", "via", "near", "between", "during"}
_RUNON_SOURCES = {"guardian_world"}


def split_sentences(s: str) -> list[str]:
    """按中英文句末标点切句，保护小数、缩写、版本号。"""
    out, buf, i, n = [], [], 0, len(s)
    while i < n:
        ch = s[i]
        buf.append(ch)
        if ch in "。！？":
            # 连续标点（如 ？！）并入
            while i + 1 < n and s[i + 1] in "。！？…\"”’」』）)":
                i += 1
                buf.append(s[i])
            out.append("".join(buf).strip())
            buf = []
        elif ch in ".!?":
            nxt = s[i + 1] if i + 1 < n else ""
            prev = s[i - 1] if i > 0 else ""
            end_ok = (nxt == "" or nxt.isspace() or nxt in "\"”’)")
            if ch == ".":
                if prev.isdigit() and nxt.isdigit():
                    end_ok = False
                elif nxt == ".":  # 省略号
                    end_ok = False
                else:
                    m = re.search(r"([A-Za-z][A-Za-z.]*)$", "".join(buf[:-1]))
                    word = m.group(1).lower() if m else ""
                    if word in _ABBREV or (len(word) == 1 and word.isalpha()):
                        end_ok = False
                    elif nxt and not nxt.isspace() and nxt not in "\"”’)":
                        end_ok = False  # v2.0 / No.5 之类
            if ch == "." and not end_ok and nxt.isupper() and not prev.isdigit():
                m2 = re.search(r"([A-Za-z][A-Za-z.]*)$", "".join(buf[:-1]))
                w2 = m2.group(1).lower() if m2 else ""
                if w2 and w2 not in _ABBREV and len(w2) > 1:
                    end_ok = True
            if end_ok:
                while i + 1 < n and s[i + 1] in "\"”’)":
                    i += 1
                    buf.append(s[i])
                out.append("".join(buf).strip())
                buf = []
        i += 1
    tail = "".join(buf).strip()
    if tail:
        out.append(tail)
    return [x for x in out if x]


def _is_cjk_text(s: str) -> bool:
    cjk = sum(1 for c in s if "\u4e00" <= c <= "\u9fff")
    return cjk >= max(2, len(s) * 0.2)


def _norm_cmp(s: str) -> str:
    return re.sub(r"[\W_]+", "", (s or "").lower())


def _finish(sent: str, cjk: bool) -> str:
    sent = sent.strip().rstrip("…").rstrip()
    sent = re.sub(r"\.{3,}$", "", sent).rstrip()
    if not sent:
        return ""
    sent = re.sub(r"\s+([,.!?;:。，；：！？])", r"\1", sent)
    if re.search(r"[。！？!?.][\"”’」』）)]+$", sent):
        return sent
    if sent[-1] in "。！？!?":
        return sent
    if sent[-1] in "." and not sent.endswith(".."):
        return sent
    sent = sent.rstrip("，,；;：:、 ")
    return sent + ("。" if cjk else ".")


def _trim_long(sent: str, cjk: bool) -> str:
    limit = 110 if cjk else 220
    if len(sent) <= limit:
        return sent
    head = sent[:limit]
    best = max(head.rfind("。"), head.rfind("！"), head.rfind("？"))
    clause = max(head.rfind("，"), head.rfind("；"), head.rfind(", "), head.rfind("; "),
                 head.rfind(" — "), head.rfind(" – "), head.rfind("—"), head.rfind(" –"))
    if clause >= limit * 0.45:
        return _finish(_strip_dangling(head[:clause], cjk), cjk)
    if not cjk:
        sp = head.rfind(" ")
        if sp >= limit * 0.5:
            return _finish(_strip_dangling(head[:sp], cjk), cjk)
    return _finish(_strip_dangling(head, cjk), cjk)


_DANGLING_EN = {"a", "an", "the", "and", "or", "but", "of", "to", "in", "on", "by", "for", "with", "at", "from",
                "as", "that", "which", "is", "are", "was", "were", "be", "been", "its", "their", "his", "her",
                "this", "these", "those", "into", "than", "while", "who", "whom", "whose", "it", "has", "have",
                "had", "will", "would", "can", "could", "such", "including", "like", "about", "over", "under",
                "between", "through", "after", "before", "because", "if", "when", "where", "also", "not", "so"}


def _strip_dangling(text: str, cjk: bool) -> str:
    """去掉截断后悬在末尾的虚词 / 连接词，避免 '… and.' 这类残句。"""
    text = text.rstrip(" ,;:—–-")
    if cjk:
        return text.rstrip("的了和与及或在对为把被将")
    for _ in range(6):
        m = re.search(r"\s+([A-Za-z']+)$", text)
        if not m or m.group(1).lower() not in _DANGLING_EN:
            break
        text = text[:m.start()].rstrip(" ,;:—–-")
    return text


def extract_one_sentence_summary(summary: str, title: str = "", fallback_to_title: bool = True,
                                source_id: str = "") -> str:
    """从原始摘要中提取一句干净、完整的核心事实句；无可用摘要时回退为标题。"""
    raw = summary or ""
    truncated = bool(re.search(r"(?:…|\.\.\.)\s*(?:\[?\s*(?:read more|continue reading|more)\s*\]?|\+)?\s*$", raw.rstrip(), re.I)
                     or re.search(r"\b(?:read more|continue reading)\b\s*[\]›>→»]*\s*$", raw.rstrip(), re.I)
                     or re.search(r"\bRead more\b", raw))
    s = strip_summary_boilerplate(raw).replace("⁠", "")
    if re.search(r"(?:…|\.\.\.)\s*$", s):
        truncated = True  # 去掉 “The post … appeared first on …” 后仍以省略号结尾
    if source_id in _RUNON_SOURCES:
        s2 = split_guardian_standfirst(s)
        if s2 != s:
            truncated = False  # 导语本身是完整的
        elif not re.search(r"[.!?](?:\s|$)", s):
            truncated = False  # 整段就是无句号导语，末尾词是完整的
        s = s2
    if source_id == "google_ai_blog" and _GOOGLE_ALT_RE.search(s or ""):
        # Google AI 博客的 RSS 摘要常是配图 alt 文本，不是正文
        return _finish(clean_text(title), _is_cjk_text(title)) if title else ""
    cjk = _is_cjk_text(s or title)
    title_n = _norm_cmp(title)
    sents = split_sentences(s) if s else []
    picked: list[str] = []
    skip_caption_tail = False
    for idx, sent in enumerate(sents):
        st = sent.strip()
        if not st or _META_SENTENCE_RE.match(st) or not re.search(r"[\w\u4e00-\u9fff]", st):
            continue
        if _CAPTION_SENTENCE_RE.search(st) and not _is_cjk_text(st):
            if re.match(r"^(?:Figure|Fig\.?|Table)\s*\d+\.?$", st.strip(), re.I):
                skip_caption_tail = True  # 「Figure 1.」之后紧跟的短图注标题也跳过
            continue  # 图片说明 / 图注不是正文摘要
        if skip_caption_tail:
            skip_caption_tail = False
            if len(st) < 60 and not re.search(r"\b(?:is|are|was|were|has|have|we|our|the)\b", st, re.I):
                continue
        if not picked and _CONTINUATION_RE.match(st) and idx + 1 < len(sents):
            continue  # 承接上文的碎片句，优先取后面的完整句
        # 末尾被截断的残句：没有句末标点且原文以省略号结束
        is_last = idx == len(sents) - 1
        complete = st[-1] in "。！？!?.\"”’」』）)"
        if is_last and truncated and not complete:
            # 原文被截断的末句：本身已足够长就在分句边界干净收尾；否则丢弃，交给前面已选句子或标题
            st2 = st.rstrip("… .")
            cjk2 = _is_cjk_text(st2)
            if len(st2) >= (18 if cjk2 else 40):
                if len(st2) > (110 if cjk2 else 220):
                    picked.append(_trim_long(st2, cjk2))
                else:
                    # 截断处往往是半个词，回退到最近的分句/空格边界，但不得丢掉超过 1/4 的内容
                    cut = max(st2.rfind("，"), st2.rfind("；"), st2.rfind(", "), st2.rfind("; "))
                    if not cjk2:
                        cut = max(cut, st2.rfind(" "))
                    if cut >= len(st2) * 0.75:
                        st2 = st2[:cut]
                    st2 = _strip_dangling(st2, cjk2)
                    picked.append(_finish(st2, cjk2))
            break
        sn = _norm_cmp(st)
        if title_n and sn and (sn == title_n or (len(sn) > 6 and sn in title_n and len(sn) >= len(title_n) * 0.8)):
            continue
        picked.append(st)
        short = (len(st) < 18) if _is_cjk_text(st) else (len(st) < 40)
        if not short:
            break
        if len(picked) >= 2:
            break
    if not picked:
        if fallback_to_title and title:
            return _finish(clean_text(title), _is_cjk_text(title))
        return ""
    out = " ".join(picked) if not _is_cjk_text(picked[0]) else "".join(picked)
    if truncated and (out.rstrip().endswith(("…", "..."))
                      or not re.search(r"[。！？!?][\"”’」』）)]?$|(?<!\.)\.[\"”’)]?$", out.rstrip())):
        out = _strip_dangling(out.rstrip(" …."), _is_cjk_text(out))
    out = _trim_long(out, _is_cjk_text(out))
    res = _finish(out, _is_cjk_text(out))
    if not re.search(r"[\w\u4e00-\u9fff]", res):
        if fallback_to_title and title:
            return _finish(clean_text(title), _is_cjk_text(title))
        return ""
    return res


# YouTube 标题娱乐 / 八卦 / 成人内容过滤（防止严肃频道偶发夹带小报内容）
_YT_GOSSIP_RE = re.compile(
    r"(?:AV\s*女[优優星]|AV\s*男[优優]|苍井空|蒼井空|苍老师|蒼老師|波多野结衣|三上悠亚|吉泽明步|"
    r"女明星|男明星|女星|男星|绯闻|緋聞|出轨|出軌|离婚|離婚|婚变|婚變|恋情|戀情|劈腿|小三|"
    r"八卦|狗仔|塌房|艳照|豔照|艳照门|豔照門|娱乐圈|娛樂圈|选秀偶像|偶像塌房|私生子|"
    r"celebrity\s+gossip|sex\s+tape|nude\s+leak|onlyfans|porn\s*star|adult\s+film\s+(?:star|actress|actor)|"
    r"dating\s+rumou?rs?|affair\s+rumou?rs?)",
    re.I,
)


def is_youtube_gossip(title: str) -> bool:
    return bool(_YT_GOSSIP_RE.search(title or ""))


if __name__ == "__main__":
    sys.exit(main())
