#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""scripts/fetch_feeds.py 的单元测试（标准库 unittest，无网络依赖）。

运行：python3 -m unittest discover -s tests -v
"""
import datetime as dt
import email.message
import gzip
import io
import json
import sys
import tempfile
import unittest
import urllib.error
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "scripts"))

import fetch_feeds as ff  # noqa: E402

UTC = dt.timezone.utc


def headers(**kw):
    m = email.message.Message()
    for k, v in kw.items():
        m[k.replace("_", "-")] = v
    return m


class FakeResp:
    def __init__(self, status, body, hdrs=None):
        self.status = status
        self._body = body if isinstance(body, bytes) else body.encode("utf-8")
        self.headers = hdrs or headers(Content_Type="application/xml; charset=utf-8")

    def read(self):
        return self._body

    def __enter__(self):
        return self

    def __exit__(self, *a):
        return False


def http_error(url, code, hdrs=None):
    return urllib.error.HTTPError(url, code, f"HTTP {code}", hdrs or headers(), io.BytesIO(b""))


RSS2 = """<?xml version="1.0" encoding="UTF-8"?>
<rss version="2.0" xmlns:content="http://purl.org/rss/1.0/modules/content/">
<channel><title>示例 RSS</title>
<item>
  <title>芯片 &amp; AI：<![CDATA[新进展]]></title>
  <link>https://example.com/a?utm_source=rss&amp;id=3</link>
  <pubDate>Wed, 23 Dec 2026 22:19:53 GMT</pubDate>
  <description>&lt;p&gt;第一段 &lt;b&gt;加粗&lt;/b&gt; 内容。&lt;/p&gt;&lt;p&gt;第二段&lt;/p&gt;</description>
</item>
<item>
  <title>36氪式日期</title>
  <link><![CDATA[https://36kr.com/p/1?f=rss]]></link>
  <pubDate>2026-12-24 08:08:37  +0800</pubDate>
  <description>摘要</description>
</item>
</channel></rss>"""

ATOM = """<?xml version="1.0" encoding="utf-8"?>
<feed xmlns="http://www.w3.org/2005/Atom">
  <title>示例 Atom</title>
  <entry>
    <title>Atom 条目</title>
    <link rel="alternate" href="https://example.org/atom/1"/>
    <published>2026-12-23T16:40:44-05:00</published>
    <summary type="html">&lt;p&gt;Atom 摘要&lt;/p&gt;</summary>
  </entry>
</feed>"""

YT = """<?xml version="1.0" encoding="UTF-8"?>
<feed xmlns:yt="http://www.youtube.com/xml/schemas/2015" xmlns:media="http://search.yahoo.com/mrss/" xmlns="http://www.w3.org/2005/Atom">
 <title>Fireship</title>
 <entry>
  <id>yt:video:aPqG5OIbiJo</id>
  <yt:videoId>aPqG5OIbiJo</yt:videoId>
  <yt:channelId>UCsBjURrPoezykLs9EqgamOA</yt:channelId>
  <title>Anthropic model</title>
  <link rel="alternate" href="https://www.youtube.com/watch?v=aPqG5OIbiJo"/>
  <published>2026-12-22T20:12:56+00:00</published>
  <media:group>
   <media:thumbnail url="https://i2.ytimg.com/vi/aPqG5OIbiJo/hqdefault.jpg" width="480" height="360"/>
   <media:description>视频简介 &amp; 链接</media:description>
   <media:community>
    <media:statistics views="1969790"/>
   </media:community>
  </media:group>
 </entry>
 <entry>
  <id>yt:video:Nm6s_3kwdZw</id>
  <yt:videoId>Nm6s_3kwdZw</yt:videoId>
  <title>Short one</title>
  <link rel="alternate" href="https://www.youtube.com/shorts/Nm6s_3kwdZw"/>
  <published>2026-12-21T20:12:56+00:00</published>
  <media:group><media:description>short</media:description></media:group>
 </entry>
</feed>"""

HF = json.dumps([
    {"publishedAt": "2026-12-22T19:00:00.000Z", "title": "Environment-Free Learning", "summary": "<p>Paper summary</p>",
     "thumbnail": "https://cdn.example/x.png",
     "paper": {"id": "2612.38896", "upvotes": 42, "publishedAt": "2026-12-22T01:00:00.000Z"}},
])

GH = """
<article class="Box-row">
  <h2 class="h3 lh-condensed"><a href="/mlflow/mlflow" class="Link"><span>mlflow /</span> mlflow</a></h2>
  <p class="col-9 color-fg-muted my-1 tmp-pr-4">The open source AI engineering platform &amp; more.</p>
  <span itemprop="programmingLanguage">Python</span>
  <a href="/mlflow/mlflow/stargazers">29,609</a>
  <span>14 stars today</span>
</article>"""


class TestParsing(unittest.TestCase):
    def test_rss2(self):
        recs = ff.parse_xml_feed(RSS2)
        self.assertEqual(len(recs), 2)
        self.assertEqual(recs[0]["title"], "芯片 & AI：新进展")
        self.assertEqual(recs[0]["url"], "https://example.com/a?utm_source=rss&id=3")
        self.assertEqual(recs[0]["published"], dt.datetime(2026, 12, 23, 22, 19, 53, tzinfo=UTC))
        self.assertEqual(ff.clean_text(recs[0]["summary_raw"]), "第一段 加粗 内容。 第二段")

    def test_rss_source_items(self):
        src = {"id": "ex", "name": "示例", "category": "tech_ai", "weight": 1.0, "language": "en"}
        items = ff.parse_rss_source(src, RSS2)
        self.assertEqual(items[0]["published_shanghai"], "2026-12-24 06:19")
        self.assertEqual(items[1]["published_shanghai"], "2026-12-24 08:08")  # +0800 保持上海时间

    def test_atom(self):
        recs = ff.parse_xml_feed(ATOM)
        self.assertEqual(len(recs), 1)
        self.assertEqual(recs[0]["url"], "https://example.org/atom/1")
        self.assertEqual(ff.sh_str(recs[0]["published"]), "2026-12-24 05:40")

    def test_youtube_atom(self):
        src = {"id": "yt_x", "name": "Fireship", "category": "youtube", "track": "ai", "channel_id": "UCx", "weight": 1}
        items = ff.parse_youtube_source(src, YT)
        self.assertEqual(len(items), 2)
        v = items[0]
        self.assertEqual(v["video_id"], "aPqG5OIbiJo")
        self.assertEqual(v["views"], 1969790)
        self.assertEqual(v["thumbnail"], "https://i2.ytimg.com/vi/aPqG5OIbiJo/hqdefault.jpg")
        self.assertEqual(v["summary"], "视频简介 & 链接")
        self.assertEqual(v["kind"], "video")
        self.assertFalse(v["is_short"])
        self.assertTrue(items[1]["is_short"])  # /shorts/ 链接
        self.assertEqual(items[1]["url"], "https://www.youtube.com/watch?v=Nm6s_3kwdZw")

    def test_hf_daily_json(self):
        src = {"id": "hf", "name": "HF", "category": "tech_ai", "weight": 1.2}
        items = ff.parse_hf_daily(src, HF)
        self.assertEqual(items[0]["url"], "https://huggingface.co/papers/2612.38896")
        self.assertEqual(items[0]["upvotes"], 42)
        self.assertTrue(items[0]["summary"].startswith("▲ 42 · Paper summary"))
        self.assertEqual(items[0]["published_shanghai"], "2026-12-23 03:00")

    def test_github_trending(self):
        src = {"id": "gh", "name": "GitHub Trending", "category": "tech_ai", "weight": 1.2}
        items = ff.parse_github_trending(src, GH)
        self.assertEqual(items[0]["title"], "mlflow/mlflow")
        self.assertEqual(items[0]["stars_today"], 14)
        self.assertIn("Python · 29,609 stars · 14 stars today", items[0]["summary"])
        self.assertIsNone(items[0]["_published"])

    def test_hn_story(self):
        src = {"id": "hn", "name": "HN", "category": "tech_ai", "weight": 1.3}
        s = {"id": 1, "type": "story", "title": "Hello", "time": 1797898964, "score": 481, "descendants": 738}
        it = ff.hn_story_to_item(src, 0, s)
        self.assertEqual(it["url"], "https://news.ycombinator.com/item?id=1")
        self.assertIn("481 分", it["summary"])
        self.assertIsNone(ff.hn_story_to_item(src, 1, {"id": 2, "type": "comment"}))

    def test_malformed_xml_raises(self):
        with self.assertRaises(Exception):
            ff.parse_xml_feed("<rss><channel><item><title>broken")


class TestTime(unittest.TestCase):
    def test_shanghai_conversion(self):
        d = ff.parse_date("Wed, 23 Dec 2026 20:00:00 GMT")
        self.assertEqual(ff.sh_str(d), "2026-12-24 04:00")
        self.assertEqual(ff.iso_utc(d), "2026-12-23T20:00:00Z")

    def test_various_formats(self):
        self.assertEqual(ff.sh_str(ff.parse_date("2026-12-24T03:39:16Z")), "2026-12-24 11:39")
        self.assertEqual(ff.sh_str(ff.parse_date("2026-12-23T16:40:44-05:00")), "2026-12-24 05:40")
        self.assertEqual(ff.sh_str(ff.parse_date("2026-12-24 08:33:12 +0800")), "2026-12-24 08:33")
        self.assertEqual(ff.sh_str(ff.parse_date("<![CDATA[Thu, 17 Dec 2026 20:30:00 GMT]]>")), "2026-12-18 04:30")
        self.assertIsNone(ff.parse_date("not a date"))
        self.assertIsNone(ff.parse_date(""))


class TestCleaning(unittest.TestCase):
    def test_entities_tags_whitespace(self):
        s = "  <p>Tom &amp; Jerry\n\n  &lt;b&gt;x&lt;/b&gt;</p><script>evil()</script>  <br> end&nbsp; "
        self.assertEqual(ff.clean_text(s), "Tom & Jerry x end")

    def test_truncation(self):
        text = "第一句话很短。第二句话也比较短。" + "很长的内容" * 50
        out = ff.clean_text(text, 30)
        self.assertLessEqual(len(out), 31)
        self.assertTrue(out.endswith("…") or out.endswith("。"))
        eng = "word " * 100
        out2 = ff.clean_text(eng, 40)
        self.assertTrue(out2.endswith("…"))
        self.assertLessEqual(len(out2), 41)
        self.assertEqual(ff.clean_text("short", 40), "short")

    def test_first_sentence(self):
        self.assertEqual(ff.first_sentence("这是第一句。这是第二句。"), "这是第一句。")
        self.assertEqual(ff.first_sentence("This is one. This is two."), "This is one.")


class TestUrlsAndDedup(unittest.TestCase):
    def test_canonical_url(self):
        self.assertEqual(
            ff.canonical_url("http://www.Example.com/path/?utm_source=x&utm_medium=y&id=5&fbclid=abc#frag"),
            "https://example.com/path?id=5")
        self.assertEqual(ff.canonical_url("https://36kr.com/p/123?f=rss"), "https://36kr.com/p/123")
        self.assertEqual(ff.canonical_url("https://a.com/x?gclid=1&ref=homepage&spm=2&source=rss"), "https://a.com/x")
        self.assertEqual(ff.canonical_url("https://youtu.be/aPqG5OIbiJo?si=xyz"), "https://www.youtube.com/watch?v=aPqG5OIbiJo")
        self.assertEqual(ff.canonical_url("https://www.youtube.com/shorts/aPqG5OIbiJo"), "https://www.youtube.com/watch?v=aPqG5OIbiJo")
        self.assertEqual(ff.canonical_url("https://example.com/"), "https://example.com/")

    def _it(self, title, url, src="A", weight=1.0, cat="tech_ai"):
        return {"title": title, "url": url, "source_name": src, "source_id": src, "category": cat,
                "_weight": weight, "_published": None}

    def test_dedupe_by_url_and_title(self):
        items = [
            self._it("OpenAI releases new model for agents", "https://ex.com/a?utm_source=rss", "Low", 0.8),
            self._it("Different title entirely here", "https://www.ex.com/a/", "High", 1.5),
            self._it("英伟达发布新一代芯片，性能提升明显", "https://b.com/1", "B", 1.0),
            self._it("英伟达发布新一代芯片，性能提升明显！", "https://c.com/2", "C", 0.9),
            self._it("Completely unrelated story about markets", "https://d.com/3", "D", 1.0),
        ]
        kept, removed = ff.dedupe(items)
        self.assertEqual(removed, 2)
        self.assertEqual(len(kept), 3)
        high = [k for k in kept if k["source_name"] == "High"][0]
        self.assertIn("Low", high.get("also_in", []))

    def test_similar_titles(self):
        self.assertTrue(ff.similar_titles("Apple announces new MacBook Pro with M5 chip", "Apple announces new MacBook Pro with M5 chip - The Verge"))
        self.assertFalse(ff.similar_titles("Apple announces new MacBook", "Google announces new Pixel phone"))

    def test_scoring_prefers_recent_and_weighted(self):
        now = dt.datetime(2026, 12, 24, tzinfo=UTC)
        recent = {"_sort_time": now - dt.timedelta(hours=1), "_weight": 1.0}
        old = {"_sort_time": now - dt.timedelta(hours=72), "_weight": 1.0}
        heavy = {"_sort_time": now - dt.timedelta(hours=1), "_weight": 1.5}
        self.assertGreater(ff.score_item(recent, now), ff.score_item(old, now))
        self.assertGreater(ff.score_item(heavy, now), ff.score_item(recent, now))


class TestHttp(unittest.TestCase):
    def test_retry_on_503_then_success(self):
        calls = []
        seq = [http_error("u", 503), http_error("u", 503), FakeResp(200, "<rss/>")]

        def fake(req, timeout=None):
            calls.append(req)
            x = seq.pop(0)
            if isinstance(x, Exception):
                raise x
            return x

        sleeps = []
        with mock.patch("urllib.request.urlopen", side_effect=fake):
            r = ff.http_get("https://e.com", retries=4, sleep=sleeps.append)
        self.assertEqual(r["status"], 200)
        self.assertEqual(r["attempts"], 3)
        self.assertEqual(len(sleeps), 2)
        self.assertGreater(sleeps[1], sleeps[0] * 1.2)  # 指数退避

    def test_404_no_retry(self):
        with mock.patch("urllib.request.urlopen", side_effect=http_error("u", 404)) as m:
            with self.assertRaises(ff.FetchError) as cm:
                ff.http_get("https://e.com", retries=5, sleep=lambda s: None)
        self.assertEqual(cm.exception.status, 404)
        self.assertEqual(m.call_count, 1)

    def test_403_fallback_ua(self):
        uas = []

        def fake(req, timeout=None):
            uas.append(req.get_header("User-agent"))
            if len(uas) == 1:
                raise http_error("u", 403)
            return FakeResp(200, "ok")

        with mock.patch("urllib.request.urlopen", side_effect=fake):
            r = ff.http_get("https://e.com", retries=2, sleep=lambda s: None)
        self.assertEqual(r["status"], 200)
        self.assertEqual(uas[1], ff.FALLBACK_UA)

    def test_conditional_304_and_gzip(self):
        captured = {}

        def fake304(req, timeout=None):
            captured.update(dict(req.header_items()))
            raise http_error("u", 304)

        with mock.patch("urllib.request.urlopen", side_effect=fake304):
            r = ff.http_get("https://e.com", etag='"abc"', last_modified="Wed, 23 Dec 2026 00:00:00 GMT")
        self.assertTrue(r["not_modified"])
        self.assertEqual(captured.get("If-none-match"), '"abc"')
        self.assertEqual(captured.get("If-modified-since"), "Wed, 23 Dec 2026 00:00:00 GMT")
        self.assertEqual(captured.get("Accept-encoding"), "gzip")

        body = gzip.compress(RSS2.encode("utf-8"))
        with mock.patch("urllib.request.urlopen", return_value=FakeResp(200, body, headers(Content_Encoding="gzip"))):
            r = ff.http_get("https://e.com")
        self.assertIn("<rss", r["text"])

    def test_timeout_passed_per_request(self):
        seen = {}

        def fake(req, timeout=None):
            seen["timeout"] = timeout
            raise TimeoutError("timed out")

        with mock.patch("urllib.request.urlopen", side_effect=fake):
            with self.assertRaises(ff.FetchError):
                ff.http_get("https://e.com", timeout=7.5, retries=2, sleep=lambda s: None)
        self.assertEqual(seen["timeout"], 7.5)


SRC = {"id": "ex", "name": "示例", "category": "tech_ai", "type": "rss", "url": "https://example.com/feed", "weight": 1.0}


class TestSourceIsolationAndCache(unittest.TestCase):
    def test_ok_writes_cache_entry(self):
        with mock.patch("urllib.request.urlopen", return_value=FakeResp(200, RSS2, headers(ETag='"v1"'))):
            items, health, entry = ff.fetch_source(SRC, None, retries=1)
        self.assertEqual(health["status"], "ok")
        self.assertEqual(health["http_status"], 200)
        self.assertEqual(len(items), 2)
        self.assertEqual(entry["etag"], '"v1"')
        self.assertEqual(len(entry["items"]), 2)

    def test_304_reuses_cache(self):
        with mock.patch("urllib.request.urlopen", return_value=FakeResp(200, RSS2, headers(ETag='"v1"'))):
            _, _, entry = ff.fetch_source(SRC, None, retries=1)
        with mock.patch("urllib.request.urlopen", side_effect=http_error("u", 304)):
            items, health, entry2 = ff.fetch_source(SRC, entry, retries=1)
        self.assertEqual(health["status"], "not_modified")
        self.assertTrue(health["from_cache"])
        self.assertEqual(len(items), 2)
        self.assertIsInstance(items[0]["_published"], dt.datetime)
        self.assertIs(entry2, entry)

    def test_failure_falls_back_to_cache(self):
        now = dt.datetime.now(UTC)
        with mock.patch("urllib.request.urlopen", return_value=FakeResp(200, RSS2)):
            _, _, entry = ff.fetch_source(SRC, None, retries=1, now=now)
        with mock.patch("urllib.request.urlopen", side_effect=http_error("u", 503)):
            items, health, _ = ff.fetch_source(SRC, entry, retries=1, now=now)
        self.assertEqual(health["status"], "cached_fallback")
        self.assertEqual(health["http_status"], 503)
        self.assertEqual(len(items), 2)

    def test_malformed_and_403_isolated(self):
        with mock.patch("urllib.request.urlopen", return_value=FakeResp(200, "<html>not xml")):
            items, health, _ = ff.fetch_source(SRC, None, retries=1)
        self.assertEqual(health["status"], "error")
        self.assertEqual(items, [])
        self.assertTrue(health["error"])
        with mock.patch("urllib.request.urlopen", side_effect=http_error("u", 403)):
            items, health, _ = ff.fetch_source(SRC, None, retries=1)
        self.assertEqual(health["status"], "error")
        self.assertEqual(health["http_status"], 403)

        hf = dict(SRC, type="hf_daily_papers")
        with mock.patch("urllib.request.urlopen", return_value=FakeResp(200, "{bad json")):
            items, health, _ = ff.fetch_source(hf, None, retries=1)
        self.assertEqual(health["status"], "error")


class TestEndToEndMocked(unittest.TestCase):
    def _setup_root(self, tmp):
        root = Path(tmp)
        (root / "data").mkdir()
        (root / "site").mkdir()
        cfg = {
            "site": {"title": "通事资讯站"},
            "categories": [{"id": "tech_ai", "name": "前沿科技与学术开源"}, {"id": "youtube", "name": "精选 YouTube 硬核频道"}],
            "youtube_tracks": [{"id": "ai", "name": "AI 与大模型"}],
            "sources": [
                dict(SRC),
                {"id": "bad", "name": "坏源", "category": "tech_ai", "type": "rss", "url": "https://bad.example/feed", "weight": 1.0},
                {"id": "yt_x", "name": "Fireship", "category": "youtube", "track": "ai", "type": "youtube",
                 "channel_id": "UCx", "url": "https://www.youtube.com/feeds/videos.xml?channel_id=UCx", "weight": 1.0},
            ],
        }
        (root / "sources.json").write_text(json.dumps(cfg, ensure_ascii=False), encoding="utf-8")
        return root

    def _fake_urlopen(self, req, timeout=None):
        url = req.full_url
        if "bad.example" in url:
            raise http_error(url, 500)
        if "feeds/videos.xml" in url:
            return FakeResp(200, YT)
        if "/live/" in url or "watch?v=" in url:
            vid = url.rsplit("/", 1)[-1].split("v=")[-1]
            canon = "shorts" if vid == "Nm6s_3kwdZw" else "watch?v=" + vid
            return FakeResp(200, f'<link rel="canonical" href="https://www.youtube.com/{canon}"><script>"lengthSeconds":"384"</script>')
        return FakeResp(200, RSS2, headers(ETag='"e1"'))

    def test_run_outputs_health_and_brief(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = self._setup_root(tmp)
            args = ff.build_parser().parse_args(["--retries", "1", "--workers", "2"])
            with mock.patch("urllib.request.urlopen", side_effect=self._fake_urlopen), \
                    mock.patch.object(ff._noredirect_opener, "open", side_effect=self._fake_urlopen), \
                    mock.patch.object(ff.time, "sleep", lambda s: None):
                res = ff.run(args, ff.Paths(root))
            ff._watch_blocked.clear()
            for p in ["data/feeds.json", "site/feeds-data.js", "data/morning_brief_candidates.md",
                      "data/health.json", "data/http_cache.json", "data/duration_cache.json"]:
                self.assertTrue((root / p).exists(), p)
            data = json.loads((root / "data/feeds.json").read_text(encoding="utf-8"))
            self.assertEqual(data["stats"]["source_failed"], 1)
            self.assertEqual(data["stats"]["video_count"], 1)  # Shorts 已在入库前剔除
            self.assertEqual(data["stats"]["filtered_shorts"], 1)
            self.assertEqual(data["stats"]["duration_known"], 1)
            vids = {v["video_id"]: v for v in data["videos"]}
            self.assertEqual(vids["aPqG5OIbiJo"]["duration_seconds"], 384)
            health = json.loads((root / "data/health.json").read_text(encoding="utf-8"))
            statuses = {h["id"]: h["status"] for h in health["sources"]}
            self.assertEqual(statuses["bad"], "error")
            self.assertEqual(statuses["ex"], "ok")
            self.assertIn("summary", health)
            self.assertEqual(health["summary"]["error"], 1)
            for h in health["sources"]:
                self.assertIn("latency_ms", h)
                self.assertIn("item_count", h)
            js = (root / "site/feeds-data.js").read_text(encoding="utf-8")
            self.assertTrue(js.startswith("//"))
            self.assertIn("window.TONGSHI_DATA = ", js)
            payload = js.split("window.TONGSHI_DATA = ", 1)[1].strip().rstrip(";")
            self.assertEqual(json.loads(payload)["stats"]["item_count"], data["stats"]["item_count"])
            brief = (root / "data/morning_brief_candidates.md").read_text(encoding="utf-8")
            self.assertIn("# 通事晨报候选", brief)
            self.assertIn("## 前沿科技与学术开源", brief)
            self.assertIn("上海时间", brief)

            # 第二次运行：服务器返回 304，应复用缓存
            def second(req, timeout=None):
                url = req.full_url
                if url == SRC["url"] and req.get_header("If-none-match") == '"e1"':
                    raise http_error(url, 304)
                return self._fake_urlopen(req, timeout)

            with mock.patch("urllib.request.urlopen", side_effect=second), \
                    mock.patch.object(ff._noredirect_opener, "open", side_effect=second), \
                    mock.patch.object(ff.time, "sleep", lambda s: None):
                ff.run(args, ff.Paths(root))
            health = json.loads((root / "data/health.json").read_text(encoding="utf-8"))
            statuses = {h["id"]: h["status"] for h in health["sources"]}
            self.assertEqual(statuses["ex"], "not_modified")

    def test_dry_run_writes_nothing(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = self._setup_root(tmp)
            args = ff.build_parser().parse_args(["--dry-run", "--skip-durations", "--retries", "1"])
            with mock.patch("urllib.request.urlopen", side_effect=self._fake_urlopen), \
                    mock.patch.object(ff._noredirect_opener, "open", side_effect=self._fake_urlopen), \
                    mock.patch.object(ff.time, "sleep", lambda s: None):
                ff.run(args, ff.Paths(root))
            self.assertFalse((root / "data/feeds.json").exists())

    def test_cli_args(self):
        a = ff.build_parser().parse_args(["--category", "youtube", "--hours", "48", "--no-cache", "--skip-durations",
                                          "--timeout", "9", "--workers", "4", "--dry-run"])
        self.assertEqual(a.category, ["youtube"])
        self.assertEqual(a.hours, 48)
        self.assertTrue(a.no_cache and a.skip_durations and a.dry_run)
        self.assertEqual(a.timeout, 9)
        self.assertEqual(a.workers, 4)


class TestMorningBrief(unittest.TestCase):
    def test_brief_window_and_limit(self):
        now = dt.datetime(2026, 12, 24, 4, 0, tzinfo=UTC)
        items = []
        for i in range(10):
            t = now - dt.timedelta(hours=i * 3)
            items.append({"id": str(i), "title": f"标题 {i}", "url": f"https://e.com/{i}", "source_id": f"s{i}",
                          "source_name": f"源{i}", "category": "tech_ai", "summary": f"摘要 {i}。更多", "score": 1 - i / 20,
                          "_sort_time": t, "published_shanghai": ff.sh_str(t)})
        old = dict(items[0], id="old", title="很旧", _sort_time=now - dt.timedelta(hours=50), source_id="old")
        data = {"updated_at_shanghai": ff.sh_str(now), "categories": [{"id": "tech_ai", "name": "前沿科技与学术开源"}],
                "youtube_tracks": []}
        md, total = ff.build_morning_brief(data, items + [old], now, hours=24)
        self.assertEqual(total, 6)
        self.assertNotIn("很旧", md)
        self.assertIn("- 链接：https://e.com/0", md)
        md48, total48 = ff.build_morning_brief(data, items + [old], now, hours=48, per_category=10)
        self.assertGreater(total48, total)




class TestEventClusteringAndTimeout(unittest.TestCase):
    def test_cross_source_clustering_en_and_zh(self):
        now = dt.datetime(2026, 12, 24, 4, 0, tzinfo=UTC)
        items = [
            {"id": "1", "title": "Federal Reserve cuts interest rates by 25 basis points in December",
             "url": "https://wsj.com/fed", "source_id": "wsj", "source_name": "WSJ",
             "category": "markets_macro", "kind": "article", "score": 1.4, "_sort_time": now},
            {"id": "2", "title": "Federal Reserve cuts interest rates by 25 basis points amid inflation",
             "url": "https://cnbc.com/fed", "source_id": "cnbc", "source_name": "CNBC",
             "category": "markets_macro", "kind": "article", "score": 1.1, "_sort_time": now - dt.timedelta(hours=2)},
            {"id": "3", "title": "NVIDIA launches Blackwell Ultra AI datacenter GPU cluster",
             "url": "https://tc.com/nv", "source_id": "tc", "source_name": "TechCrunch",
             "category": "tech_ai", "kind": "article", "score": 1.2, "_sort_time": now},
            {"id": "4", "title": "英伟达发布新一代算力芯片，数据中心能耗大幅下降",
             "url": "https://36kr.com/1", "source_id": "kr36", "source_name": "36氪",
             "category": "vc_hardtech", "kind": "article", "score": 1.1, "_sort_time": now},
            {"id": "5", "title": "英伟达发布新一代算力芯片，数据中心能耗显著降低",
             "url": "https://huxiu.com/2", "source_id": "huxiu", "source_name": "虎嗅",
             "category": "vc_hardtech", "kind": "article", "score": 0.9, "_sort_time": now - dt.timedelta(hours=1)},
        ]
        clustered, merged = ff.cluster_events(items)
        self.assertEqual(merged, 2)
        by_id = {x["id"]: x for x in clustered}
        self.assertEqual(by_id["1"]["cluster_count"], 2)
        self.assertEqual(by_id["1"]["related_links"][0]["source_name"], "CNBC")
        self.assertEqual(by_id["2"]["_clustered_into"], "1")
        self.assertEqual(by_id["3"]["cluster_count"], 1)
        self.assertEqual(by_id["4"]["cluster_count"], 2)
        self.assertEqual(by_id["5"]["_clustered_into"], "4")

    def test_same_source_not_clustered(self):
        now = dt.datetime(2026, 12, 24, 4, 0, tzinfo=UTC)
        items = [
            {"id": "a", "title": "OpenAI announces new reasoning benchmark results for agents",
             "url": "https://ex.com/1", "source_id": "same", "source_name": "Same",
             "category": "tech_ai", "kind": "article", "score": 1.2, "_sort_time": now},
            {"id": "b", "title": "OpenAI announces new reasoning benchmark results for agents part 2",
             "url": "https://ex.com/2", "source_id": "same", "source_name": "Same",
             "category": "tech_ai", "kind": "article", "score": 1.0, "_sort_time": now},
        ]
        _, merged = ff.cluster_events(items)
        self.assertEqual(merged, 0)

    def test_per_source_timeout_cap(self):
        seen = {}
        def fake(req, timeout=None):
            seen["timeout"] = timeout
            return FakeResp(200, RSS2)
        slow_src = dict(SRC, timeout=6)
        with mock.patch("urllib.request.urlopen", side_effect=fake):
            items, health, _ = ff.fetch_source(slow_src, None, timeout=15.0, retries=1)
        self.assertEqual(health["status"], "ok")
        self.assertEqual(seen["timeout"], 6.0)

    def test_morning_brief_folds_clustered_items(self):
        now = dt.datetime(2026, 12, 24, 4, 0, tzinfo=UTC)
        items = [
            {"id": "1", "title": "Federal Reserve cuts interest rates by 25 basis points",
             "url": "https://wsj.com/fed", "source_id": "wsj", "source_name": "WSJ",
             "category": "markets_macro", "kind": "article", "summary": "Fed cut rates.", "score": 1.4,
             "_sort_time": now, "published_shanghai": ff.sh_str(now)},
            {"id": "2", "title": "Federal Reserve cuts interest rates by 25 basis points in Dec",
             "url": "https://cnbc.com/fed", "source_id": "cnbc", "source_name": "CNBC",
             "category": "markets_macro", "kind": "article", "summary": "CNBC coverage.", "score": 1.1,
             "_sort_time": now, "published_shanghai": ff.sh_str(now)},
        ]
        ff.cluster_events(items)
        data = {"updated_at_shanghai": ff.sh_str(now), "categories": [{"id": "markets_macro", "name": "二级市场与美股宏观"}],
                "youtube_tracks": []}
        md, total = ff.build_morning_brief(data, items, now, hours=24)
        self.assertEqual(total, 1)
        self.assertIn("相关报道（共 2 源）：[CNBC](https://cnbc.com/fed)", md)




class TestV2RankingAndHealth(unittest.TestCase):
    NOW = dt.datetime(2026, 12, 24, 4, 0, tzinfo=UTC)

    def test_soft_ad_penalty(self):
        self.assertEqual(ff.soft_ad_penalty("OpenAI releases new model"), 1.0)
        self.assertLess(ff.soft_ad_penalty("接盘你的年终汇报！WPS的这个AI狠角色"), 1.0)
        self.assertLessEqual(ff.soft_ad_penalty("接盘你的年终汇报！替打工人扛下所有"), 0.35)
        base = {"_sort_time": self.NOW, "_weight": 1.0, "title": "普通科技新闻标题"}
        ad = dict(base, title="限时优惠！免费领AI会员")
        self.assertLess(ff.score_item(ad, self.NOW), ff.score_item(base, self.NOW) * 0.6)

    def test_github_trending_star_scaling(self):
        low = {"_sort_time": self.NOW, "_weight": 1.2, "kind": "repo", "stars_today": 14, "title": "mlflow/mlflow"}
        high = dict(low, stars_today=450, title="big/repo")
        news = {"_sort_time": self.NOW, "_weight": 1.2, "kind": "article", "title": "Major AI release"}
        self.assertLess(ff.score_item(low, self.NOW), ff.score_item(high, self.NOW) * 0.75)
        self.assertLess(ff.score_item(low, self.NOW), ff.score_item(news, self.NOW))
        self.assertIsNotNone(ff.score_item(dict(low, stars_today=None), self.NOW))

    def test_strip_f_rss_and_tracking(self):
        self.assertEqual(ff.canonical_url("https://36kr.com/newsflashes/4125792770528009?f=rss"),
                         "https://36kr.com/newsflashes/4125792770528009")
        self.assertEqual(ff.canonical_url("https://36kr.com/p/1?f=rss&from=timeline"), "https://36kr.com/p/1")
        self.assertEqual(ff.canonical_url("https://a.com/x?from_source=rss&rss=1&id=2"), "https://a.com/x?id=2")
        self.assertEqual(
            ff.canonical_url("https://www.bbc.co.uk/news/articles/abc?at_medium=RSS&at_campaign=rss"),
            "https://bbc.co.uk/news/articles/abc")

    def test_health_summary_in_outputs(self):
        e2e = TestEndToEndMocked("test_run_outputs_health_and_brief")
        with tempfile.TemporaryDirectory() as tmp:
            root = e2e._setup_root(tmp)
            args = ff.build_parser().parse_args(["--retries", "1", "--workers", "2"])
            with mock.patch("urllib.request.urlopen", side_effect=e2e._fake_urlopen), \
                    mock.patch.object(ff._noredirect_opener, "open", side_effect=e2e._fake_urlopen), \
                    mock.patch.object(ff.time, "sleep", lambda s: None):
                ff.run(args, ff.Paths(root))
            data = json.loads((root / "data/feeds.json").read_text(encoding="utf-8"))
            hs = data["health_summary"]
            self.assertEqual(hs["total"], 3)
            self.assertEqual(hs["error"], 1)
            self.assertEqual(hs["problems"][0]["name"], "坏源")
            js = (root / "site/feeds-data.js").read_text(encoding="utf-8")
            self.assertIn('"health_summary"', js)


class TestOneSentenceSummary(unittest.TestCase):
    def s(self, summary, title="", **kw):
        return ff.extract_one_sentence_summary(summary, title, **kw)

    def test_strips_chinese_wechat_boilerplate(self):
        out = self.s("本文来自微信公众号：机器之心，作者：张三，大模型推理成本在过去一年下降了 90%。第二句。", "标题")
        self.assertEqual(out, "大模型推理成本在过去一年下降了 90%。")
        self.assertNotIn("本文来自微信公众号", out)

    def test_strips_wire_prefix_and_editor(self):
        out = self.s("36氪获悉，某公司今日宣布完成 3 亿美元融资。编辑：李四", "标题")
        self.assertTrue(out.startswith("某公司今日宣布"), out)

    def test_strips_english_boilerplate(self):
        out = self.s("OpenAI released a new model today with better reasoning. The post OpenAI released appeared first on Example Blog.", "t")
        self.assertEqual(out, "OpenAI released a new model today with better reasoning.")
        out = self.s("By Jane Doe — Nvidia announced a new GPU for data centers this week. Read more", "t")
        self.assertNotIn("Jane Doe", out)
        self.assertNotIn("Read more", out)

    def test_protects_decimals_and_abbreviations(self):
        self.assertEqual(ff.split_sentences("U.S. GDP grew 3.5% in Q3. Dr. Smith agreed."),
                         ["U.S. GDP grew 3.5% in Q3.", "Dr. Smith agreed."])
        out = self.s("The U.S. approved v2.0 of the rule, costing Inc. partners 3.5 billion dollars overall. Next.", "t")
        self.assertIn("3.5 billion", out)
        self.assertTrue(out.endswith("overall."), out)

    def test_short_first_sentence_appends_second(self):
        out = self.s("太强了。这家公司用三个月把推理成本降到原来的十分之一，并开源了全部代码。", "标题")
        self.assertIn("推理成本", out)

    def test_long_sentence_trimmed_at_clause_boundary(self):
        long = ("Researchers introduced a new training method that cuts memory use by half, "
                "while keeping accuracy on par with much larger baseline models across several benchmarks, "
                "and the authors say the approach can be applied to both language and vision models without retraining.")
        out = self.s(long, "t")
        self.assertLessEqual(len(out), 221)
        self.assertTrue(out.endswith("."))
        self.assertNotIn("…", out)
        self.assertNotRegex(out, r"\b(?:and|the|of|to|with)\.$")

    def test_no_mid_sentence_ellipsis(self):
        out = self.s("The company said revenue rose sharply in the quarter, driven by data center demand and …", "Title")
        self.assertFalse(out.endswith(("…", "...")))
        self.assertNotIn("…", out)

    def test_quote_ending_not_double_punctuated(self):
        out = self.s("In an interview, Trump said Cuba has a “beautiful coastline” but “no oil.”", "t")
        self.assertTrue(out.endswith("oil.”"), out)

    def test_read_more_inside_sentence_kept(self):
        out = self.s("Whether you want to read more in the new year, the Kobo Libra Colour is one of the more versatile e-readers you can buy.", "t")
        self.assertIn("read more in the new year", out)

    def test_fallback_to_title_when_empty(self):
        self.assertEqual(self.s("点击查看原文>", "Netflix 发布预览版工具"), "Netflix 发布预览版工具。")


class TestGossipAndClickbaitFilters(unittest.TestCase):
    def test_gossip_titles_dropped(self):
        for t in ["苍井空复出", "AV女星近况", "某女星绯闻曝光", "明星离婚内幕", "celebrity gossip roundup"]:
            self.assertTrue(ff.is_youtube_gossip(t), t)

    def test_serious_titles_kept(self):
        for t in ["The Physics of Drones in Ukraine", "台积电美国厂最新进展", "How NVIDIA Became a Trillion Dollar Company"]:
            self.assertFalse(ff.is_youtube_gossip(t), t)

    def test_clickbait_drop_and_downrank(self):
        self.assertTrue(ff.is_clickbait_or_reprint("震惊！某公司倒闭"))
        self.assertFalse(ff.is_clickbait_or_reprint("台积电公布 11 月营收"))
        self.assertLess(ff.clickbait_penalty("这家公司竟然做到了"), 1.0)
        self.assertEqual(ff.clickbait_penalty("台积电公布 11 月营收"), 1.0)

    def test_low_density_sources_removed(self):
        import json
        from pathlib import Path
        cfg = json.loads((Path(__file__).resolve().parents[1] / "sources.json").read_text(encoding="utf-8"))
        ids = {s["id"] for s in cfg["sources"]}
        names = {s.get("name", "") for s in cfg["sources"]}
        self.assertNotIn("huxiu", ids)
        self.assertNotIn("ithome", ids)
        self.assertFalse(any("M2" in n for n in names))


if __name__ == "__main__":
    unittest.main()
