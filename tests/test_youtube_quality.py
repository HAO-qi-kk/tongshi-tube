#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""YouTube 点赞解析、质量/互动审核、Shorts 过滤与限速回退的单元测试（无网络）。"""
import datetime as dt
import json
import sys
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "scripts"))
sys.path.insert(0, str(Path(__file__).resolve().parent))

import fetch_feeds as ff  # noqa: E402
from test_fetch_feeds import FakeResp, http_error  # noqa: E402

UTC = dt.timezone.utc
NOW = dt.datetime(2026, 12, 28, 8, 0, tzinfo=UTC)

YT_LIKES = """<?xml version="1.0" encoding="UTF-8"?>
<feed xmlns:yt="http://www.youtube.com/xml/schemas/2015" xmlns:media="http://search.yahoo.com/mrss/" xmlns="http://www.w3.org/2005/Atom">
 <entry>
  <yt:videoId>so5AeaU7srU</yt:videoId>
  <title>Looking Back at 2026</title>
  <link rel="alternate" href="https://www.youtube.com/watch?v=so5AeaU7srU"/>
  <published>2026-12-27T23:00:31+00:00</published>
  <media:group>
   <media:community>
    <media:starRating count="1740" average="5.00" min="1" max="5"/>
    <media:statistics views="30917"/>
   </media:community>
  </media:group>
 </entry>
</feed>"""


def vid(**kw):
    base = {"title": "How TSMC makes chips", "url": "https://www.youtube.com/watch?v=abcdefghijk",
            "views": 50000, "likes": 1500, "duration_seconds": 600, "is_short": False,
            "_published": NOW - dt.timedelta(days=3)}
    base.update(kw)
    return base


class TestLikesParsing(unittest.TestCase):
    def test_star_rating_count_is_likes(self):
        src = {"id": "yt_x", "name": "Asianometry", "category": "youtube", "track": "hardtech", "channel_id": "UCx"}
        items = ff.parse_youtube_source(src, YT_LIKES)
        self.assertEqual(items[0]["views"], 30917)
        self.assertEqual(items[0]["likes"], 1740)

    def test_watch_meta_exact_numbers(self):
        html = ('<link rel="canonical" href="https://www.youtube.com/watch?v=so5AeaU7srU">'
                '"lengthSeconds":"517","viewCount":"31107","likeCount":"1748",'
                '"publishDate":"2026-12-27T15:00:31-08:00","isShortsEligible":false')
        meta = ff._extract_watch_meta(html)
        self.assertEqual(meta["views"], 31107)
        self.assertEqual(meta["likes"], 1748)
        self.assertEqual(meta["duration_seconds"], 517)
        self.assertEqual(meta["published_utc"], "2026-12-27T23:00:31Z")


class TestEngagementAudit(unittest.TestCase):
    def test_fresh_gentle_floor(self):
        fresh = NOW - dt.timedelta(hours=5)
        self.assertIsNone(ff.audit_video_engagement(vid(views=1600, likes=45, _published=fresh), NOW, "broad"))
        self.assertEqual(ff.audit_video_engagement(vid(views=900, likes=45, _published=fresh), NOW, "broad"), "low_engagement")
        self.assertEqual(ff.audit_video_engagement(vid(views=5000, likes=10, _published=fresh), NOW, "broad"), "low_engagement")

    def test_niche_vs_broad(self):
        v = vid(views=8000, likes=300)
        self.assertIsNone(ff.audit_video_engagement(dict(v), NOW, "niche_hardcore"))
        self.assertEqual(ff.audit_video_engagement(dict(v), NOW, "broad"), "low_engagement")
        self.assertIsNone(ff.audit_video_engagement(vid(views=20000, likes=600), NOW, "broad"))

    def test_low_like_ratio_rejected(self):
        # 播放量与点赞数都过线，但点赞率 200/20000 = 1.0% < 1.5%
        self.assertEqual(ff.audit_video_engagement(vid(views=20000, likes=200 + 0), NOW, "broad"), None if 200 / 20000 >= 0.015 else "low_engagement")
        self.assertEqual(ff.audit_video_engagement(vid(views=100000, likes=1000), NOW, "broad"), "low_engagement")
        self.assertEqual(ff.audit_video_engagement(vid(views=100000, likes=1100), NOW, "niche_hardcore"), "low_engagement")

    def test_missing_stats(self):
        self.assertEqual(ff.audit_video_engagement(vid(views=None, likes=None), NOW, "broad"), "unverified")
        v = vid(views=30000, likes=None)
        self.assertIsNone(ff.audit_video_engagement(v, NOW, "broad"))
        self.assertEqual(v["engagement_audit"], "views_only")
        self.assertEqual(ff.audit_video_engagement(vid(views=3000, likes=None), NOW, "broad"), "low_engagement")


class TestQualityFilters(unittest.TestCase):
    def test_shorts(self):
        self.assertEqual(ff.classify_video(vid(duration_seconds=90), NOW), "shorts")
        self.assertEqual(ff.classify_video(vid(url="https://www.youtube.com/shorts/abcdefghijk"), NOW), "shorts")
        self.assertIsNone(ff.classify_video(vid(duration_seconds=91), NOW))

    def test_low_quality_titles(self):
        for t in ["Official Trailer", "iPhone unboxing", "Huge Giveaway!", "Reacting to the keynote", "新品开箱", "直播预告"]:
            self.assertEqual(ff.classify_video(vid(title=t), NOW), "low_quality", t)
        self.assertEqual(ff.classify_video(vid(duration_seconds=0), NOW), "shorts")  # 时长 0 的直播等待页按时长规则剔除
        self.assertIsNone(ff.classify_video(vid(title="台积电 2nm 量产进展"), NOW))


class TestChannelListingAndFallback(unittest.TestCase):
    def test_parse_lockup(self):
        data = {"contents": [{"lockupViewModel": {
            "contentId": "so5AeaU7srU", "contentType": "LOCKUP_CONTENT_TYPE_VIDEO",
            "contentImage": {"thumbnailViewModel": {"overlays": [{"thumbnailBadgeViewModel": {"text": "8:37"}}]}},
            "metadata": {"lockupMetadataViewModel": {"title": {"content": "Looking Back at 2026"}}}}}]}
        out = ff.parse_channel_videos_json(data)
        self.assertEqual(out, [{"video_id": "so5AeaU7srU", "title": "Looking Back at 2026",
                                "duration_seconds": 517, "is_short": False}])

    def test_rss_503_falls_back_to_channel_page(self):
        src = {"id": "yt_x", "name": "Asianometry", "category": "youtube", "track": "hardtech", "type": "youtube",
               "channel_id": "UC1LpsuAUaKoMzzJSEt5WImw", "url": "https://www.youtube.com/feeds/videos.xml?channel_id=UC1LpsuAUaKoMzzJSEt5WImw"}
        page = '<script>var ytInitialData = ' + json.dumps({"x": [{"lockupViewModel": {
            "contentId": "so5AeaU7srU", "contentType": "LOCKUP_CONTENT_TYPE_VIDEO",
            "metadata": {"lockupMetadataViewModel": {"title": {"content": "Looking Back at 2026"}}}}}]}) + ';</script>'

        def fake(req, timeout=None):
            url = req.full_url
            if "feeds/videos.xml" in url:
                raise http_error(url, 503)
            if "/videos" in url:
                return FakeResp(200, page)
            raise http_error(url, 404)

        with mock.patch("urllib.request.urlopen", side_effect=fake), \
                mock.patch.object(ff.time, "sleep", lambda s: None):
            items, health, _ = ff.fetch_source(src, None, retries=1)
        self.assertEqual(health["status"], "ok")
        self.assertEqual(health["via"], "channel_page")
        self.assertEqual(health["rss_http_status"], 503)
        self.assertEqual(items[0]["video_id"], "so5AeaU7srU")
        self.assertTrue(items[0]["needs_watch_meta"])

    def test_pacer_spaces_requests(self):
        pacer = ff._Pacer(0.4, 0.4)
        slept = []
        with mock.patch.object(ff.time, "monotonic", side_effect=[0.0, 0.1, 0.9]):
            pacer.wait(slept.append)
            pacer.wait(slept.append)
            pacer.wait(slept.append)
        # 第 1 次立即放行；第 2 次在 0.1s 到达，需等到 0.4s；第 3 次在 0.9s 到达，已超过 0.8s 无需等待
        self.assertEqual(len(slept), 1)
        self.assertAlmostEqual(slept[0], 0.3, places=6)

    def test_youtube_workers_low(self):
        self.assertLessEqual(ff.YT_WORKERS, 2)
        self.assertGreaterEqual(ff.YT_PACE_RANGE[0], 0.4)


class TestSourcesAudit(unittest.TestCase):
    def test_low_signal_channels_removed(self):
        cfg = json.loads((ROOT / "sources.json").read_text(encoding="utf-8"))
        names = {s["name"] for s in cfg["sources"] if s.get("type") == "youtube"}
        for n in ["电影最TOP", "Every Frame a Painting", "Nerdwriter1", "Thomas Flight", "JerryRigEverything"]:
            self.assertNotIn(n, names)
        for s in cfg["sources"]:
            if s.get("type") == "youtube":
                self.assertIn(s.get("engagement_tier"), ("niche_hardcore", "broad"))


if __name__ == "__main__":
    unittest.main()
