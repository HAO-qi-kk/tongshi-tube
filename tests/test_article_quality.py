#!/usr/bin/env python3
import datetime as dt
import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))
import fetch_feeds as ff  # noqa: E402

UTC = dt.timezone.utc
NOW = dt.datetime(2026, 12, 28, 9, 0, tzinfo=UTC)


class HnAuditTests(unittest.TestCase):
    def test_score_and_comments_preserved(self):
        src = {"id": "hn_top", "name": "HN", "category": "tech_ai", "weight": 1.3}
        s = {"id": 9, "type": "story", "title": "Hello", "time": 1797898964, "score": 342, "descendants": 128}
        it = ff.hn_story_to_item(src, 0, s)
        self.assertEqual(it["points"], 342)
        self.assertEqual(it["comments"], 128)
        self.assertEqual(it["engagement"], {"score": 342, "comments": 128})

    def test_thresholds(self):
        old = NOW - dt.timedelta(hours=10)
        fresh = NOW - dt.timedelta(hours=2)
        self.assertIsNone(ff.audit_hn_engagement({"points": 80, "comments": 1, "_published": old}, NOW))
        self.assertIsNone(ff.audit_hn_engagement({"points": 50, "comments": 25, "_published": old}, NOW))
        self.assertEqual(ff.audit_hn_engagement({"points": 50, "comments": 24, "_published": old}, NOW), "low_engagement")
        self.assertIsNone(ff.audit_hn_engagement({"points": 35, "comments": 0, "_published": fresh}, NOW))
        self.assertEqual(ff.audit_hn_engagement({"points": 34, "comments": 0, "_published": fresh}, NOW), "low_engagement")
        self.assertEqual(ff.audit_hn_engagement({"points": 79, "comments": 3, "_published": old}, NOW), "low_engagement")
        self.assertEqual(ff.audit_hn_engagement({"comments": 90, "_published": old}, NOW), "low_engagement")


class GithubAuditTests(unittest.TestCase):
    HTML = '''
<article class="Box-row">
  <h2 class="h3 lh-condensed"><a href="/mlflow/mlflow" class="Link"><span>mlflow /</span> mlflow</a></h2>
  <p class="col-9 color-fg-muted my-1 tmp-pr-4">The open source platform.</p>
  <span itemprop="programmingLanguage">Python</span>
  <a href="/mlflow/mlflow/stargazers" class="Link"><svg aria-label="star"><path d="M8"></path></svg>
        29,609</a>
  <a href="/mlflow/mlflow/forks" class="Link"><svg><path d="M1"></path></svg>
        4,321</a>
  <span>14 stars today</span>
</article>
<article class="Box-row">
  <h2 class="h3 lh-condensed"><a href="/small/repo" class="Link">small / repo</a></h2>
  <p class="col-9 color-fg-muted my-1 tmp-pr-4">tiny</p>
  <a href="/small/repo/stargazers"><svg></svg> 900</a>
  <span>20 stars today</span>
</article>
'''

    def test_parse_total_stars_with_svg(self):
        src = {"id": "github_trending", "name": "GitHub Trending", "category": "tech_ai", "weight": 1.2}
        items = ff.parse_github_trending(src, self.HTML)
        self.assertEqual(items[0]["stars"], 29609)
        self.assertEqual(items[0]["stars_today"], 14)
        self.assertEqual(items[0]["forks"], 4321)
        self.assertEqual(items[0]["engagement"]["stars"], 29609)
        self.assertEqual(items[0]["engagement"]["stars_today"], 14)
        self.assertIn("29,609 stars", items[0]["summary"])
        self.assertEqual(items[1]["stars"], 900)
        self.assertEqual(items[1]["stars_today"], 20)

    def test_threshold(self):
        self.assertEqual(ff.audit_github_engagement({"stars_today": 20, "stars": 900}), "low_engagement")
        self.assertIsNone(ff.audit_github_engagement({"stars_today": 80, "stars": 100}))
        self.assertIsNone(ff.audit_github_engagement({"stars_today": 20, "stars": 1500}))
        self.assertIsNone(ff.audit_github_engagement({"stars_today": 58, "stars": 2104}))
        # 总 star 未知时不把未知当成低于 1500
        self.assertIsNone(ff.audit_github_engagement({"stars_today": 20}))


class HfAuditTests(unittest.TestCase):
    def test_parse_upvotes_comments_stars(self):
        import json
        src = {"id": "hf_daily_papers", "name": "HF", "category": "tech_ai", "weight": 1.2}
        payload = json.dumps([{
            "publishedAt": "2026-12-22T19:00:00.000Z",
            "title": "Paper",
            "summary": "Summary",
            "numComments": 3,
            "paper": {"id": "2612.1", "upvotes": 42, "githubStars": 17},
        }])
        items = ff.parse_hf_daily(src, payload)
        self.assertEqual(items[0]["upvotes"], 42)
        self.assertEqual(items[0]["comments"], 3)
        self.assertEqual(items[0]["github_stars"], 17)
        self.assertEqual(items[0]["engagement"]["upvotes"], 42)

    def test_threshold(self):
        old = NOW - dt.timedelta(hours=30)
        fresh = NOW - dt.timedelta(hours=6)
        self.assertEqual(ff.audit_hf_engagement({"upvotes": 14, "_published": old}, NOW), "low_engagement")
        self.assertIsNone(ff.audit_hf_engagement({"upvotes": 15, "_published": old}, NOW))
        self.assertEqual(ff.audit_hf_engagement({"upvotes": 4, "_published": fresh}, NOW), "low_engagement")
        self.assertIsNone(ff.audit_hf_engagement({"upvotes": 5, "_published": fresh}, NOW))
        self.assertEqual(ff.audit_hf_engagement({"_published": old}, NOW), "low_engagement")


class RssQualityTests(unittest.TestCase):
    def test_deals_dropped_but_business_deals_kept(self):
        drops = [
            "Deal: the Samsung Galaxy Z Fold8 Ultra is £470 off right now",
            "Save $400 on an RTX 5060 Ti 16GB prebuilt gaming PC",
            "Chromebooks are being cleared out at up to 50% off",
            "Apple Watch Ultra 3 Drops to $499 at Best Buy, New All-Time Low",
            "The last-minute gift guide for a tech nerd who already has everything",
            "Sponsored: Data center safety: AI infrastructure risks",
            "Fitbit Air discount cuts the price to $89 with free second band included",
            "限时优惠，领券直降 300",
        ]
        keeps = [
            "Siemens Targets Chipmakers’ Homegrown Verification Burden with Breker Deal",
            "Micron and Wolfspeed Announce $600M Semiconductor Deal",
            "Modi’s mega trade deals could turn India into a $2 trillion export powerhouse",
            "Smithfield Foods: A 6.6% Yield With A Chinese Ownership Discount",
            "派早报：国补带动销售超 2.4 万亿，将优化实施机制",
            "2027 款极氪 001 预售开启！外观六年没变，它还能靠什么赢",
        ]
        for t in drops:
            self.assertTrue(ff.is_deal_or_promo(t), t)
        for t in keeps:
            self.assertFalse(ff.is_deal_or_promo(t), t)

    def test_low_quality(self):
        drops = [
            "Quiz: It's our good news in global health exam! Please, no peeking at your phone!",
            "The week in pictures: Solstice at Stonehenge, a winter supermoon and Santa comes to town",
            "The Best New Tech and Business Podcasts 2026",
            "Watch: Korean food is disappearing across the country - the BBC cooks some to find out why",
            "Got an Apple Gift Card for Christmas? Here Are 10 Ways to Spend Around $50",
        ]
        keeps = [
            "Trump says US has launched ‘precision strike’ on Cuba",
            "An Affordable Youth Sport Becomes a Gold Rush for Private Equity",
            "Federal Reserve cuts interest rates",
        ]
        for t in drops:
            self.assertTrue(ff.is_low_quality_article(t), t)
        for t in keeps:
            self.assertFalse(ff.is_low_quality_article(t), t)


class CorroborationTests(unittest.TestCase):
    def test_independent_publishers_counted(self):
        items = [
            {"id": "a", "kind": "article", "source_id": "ft_world", "source_name": "Financial Times · World",
             "also_in": ["Financial Times"], "cluster_count": 3, "score": 1.0,
             "related_links": [{"source_name": "NYT World"}, {"source_name": "CNBC Top News"}]},
            {"id": "b", "kind": "article", "source_id": "nyt_world", "source_name": "NYT World",
             "_clustered_into": "a", "score": 0.8},
            {"id": "c", "kind": "article", "source_id": "cnbc_top", "source_name": "CNBC Top News",
             "_clustered_into": "a", "score": 0.7},
            {"id": "d", "kind": "article", "source_id": "bbc_world", "source_name": "BBC World",
             "also_in": ["BBC"], "score": 0.6},
        ]
        multi = ff.annotate_corroboration(items)
        by_id = {x["id"]: x for x in items}
        self.assertEqual(by_id["a"]["corroborated_count"], 3)
        self.assertEqual(by_id["d"]["corroborated_count"], 1)
        self.assertEqual(multi, 1)
        self.assertGreater(by_id["a"]["score"], 1.0)

    def test_publisher_aliases(self):
        self.assertEqual(ff.publisher_key("Financial Times · World", "ft_world"),
                         ff.publisher_key("Financial Times", "ft_home"))
        self.assertEqual(ff.publisher_key("CNBC Top News", "cnbc_top"),
                         ff.publisher_key("CNBC Economy", "cnbc_markets"))
        self.assertNotEqual(ff.publisher_key("BBC World", "bbc_world"),
                            ff.publisher_key("NYT World", "nyt_world"))


if __name__ == "__main__":
    unittest.main()
