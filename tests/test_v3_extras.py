import datetime as dt
import json
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "scripts"))

import build_extras as be  # noqa: E402
import health_audit as ha  # noqa: E402


class TestV3Extras(unittest.TestCase):
    NOW = dt.datetime(2026, 12, 24, 6, 0, tzinfo=be.UTC)

    def _sample_data(self):
        return {
            "updated_at_utc": "2026-12-24T06:00:00Z",
            "updated_at_shanghai": "2026-12-24 14:00",
            "categories": [
                {"id": "tech_ai", "name": "前沿科技与学术开源", "short": "科技学术"},
                {"id": "markets_macro", "name": "市场与宏观", "short": "市场宏观"},
            ],
            "items": [
                {
                    "id": "p1",
                    "title": "FlashAttention-4 for HBM GPU Inference Quantization",
                    "url": "https://arxiv.org/abs/2612.12345",
                    "source_id": "arxiv_cs_ar",
                    "source_name": "arXiv cs.AR",
                    "category": "tech_ai",
                    "kind": "paper",
                    "summary": "Fast FP8 quantization and KV-cache compression on GPU.",
                    "published_utc": "2026-12-23T12:00:00Z",
                    "published_shanghai": "2026-12-23 20:00",
                    "score": 1.2,
                },
                {
                    "id": "p2",
                    "title": "Embodied World Model Agents for Humanoid Manipulation",
                    "url": "https://huggingface.co/papers/2612.99999",
                    "source_id": "hf_daily_papers",
                    "source_name": "Hugging Face Daily Papers",
                    "category": "tech_ai",
                    "kind": "paper",
                    "summary": "Vision-language-action robotics benchmark.",
                    "published_utc": "2026-12-23T10:00:00Z",
                    "published_shanghai": "2026-12-23 18:00",
                    "score": 1.1,
                },
                {
                    "id": "n1",
                    "title": "Major multi-source semiconductor breakthrough",
                    "url": "https://example.com/semi",
                    "source_id": "semi_a",
                    "source_name": "Semi Source",
                    "category": "tech_ai",
                    "kind": "article",
                    "summary": "Three independent outlets confirm new lithography milestone.",
                    "published_utc": "2026-12-23T08:00:00Z",
                    "published_shanghai": "2026-12-23 16:00",
                    "score": 1.0,
                    "cluster_count": 3,
                    "related_links": [{"source_name": "Outlet B", "title": "Related", "url": "https://example.org/b"}],
                },
                {
                    "id": "ad1",
                    "title": "接盘你的年终汇报！限时优惠免费领",
                    "url": "https://example.com/ad",
                    "source_id": "ad_src",
                    "source_name": "AdSrc",
                    "category": "tech_ai",
                    "kind": "article",
                    "summary": "Soft ad",
                    "published_utc": "2026-12-24T05:00:00Z",
                    "published_shanghai": "2026-12-24 13:00",
                    "score": 2.0,
                },
                {
                    "id": "m1",
                    "title": "Federal Reserve issues FOMC statement",
                    "url": "https://www.federalreserve.gov/newsevents/pressreleases/monetary20261220a.htm",
                    "source_id": "fed_press",
                    "source_name": "美联储新闻稿",
                    "category": "markets_macro",
                    "kind": "article",
                    "summary": "Official FOMC statement.",
                    "published_utc": "2026-12-22T18:00:00Z",
                    "published_shanghai": "2026-12-23 02:00",
                    "score": 1.3,
                },
            ],
        }

    def test_weekly_digest_and_archive(self):
        with tempfile.TemporaryDirectory() as tmp:
            arc = Path(tmp) / "archive"
            weekly, md, wid = be.build_weekly_digest(self._sample_data(), self.NOW, arc)
            self.assertEqual(wid, "2026-W52")
            self.assertIn("# 通事硬核周报 · 2026-W52", md)
            # Soft ad excluded
            self.assertNotIn("接盘你的年终汇报", md)
            # Clustered item promoted to top of tech_ai
            tech = [c for c in weekly["categories"] if c["id"] == "tech_ai"][0]
            self.assertEqual(tech["items"][0]["id"], "n1")
            self.assertEqual(tech["items"][0]["cluster_count"], 3)
            self.assertEqual(weekly["archives"][0]["week_id"], "2026-W52")

    def test_paper_radar_and_arxiv_pdf(self):
        aid, aurl, purl = be.extract_arxiv_urls("https://arxiv.org/abs/2612.12345")
        self.assertEqual(aid, "2612.12345")
        self.assertEqual(aurl, "https://arxiv.org/abs/2612.12345")
        self.assertEqual(purl, "https://arxiv.org/pdf/2612.12345")
        aid2, _, purl2 = be.extract_arxiv_urls("https://huggingface.co/papers/2612.99999")
        self.assertEqual(aid2, "2612.99999")
        self.assertEqual(purl2, "https://arxiv.org/pdf/2612.99999")

        cfg = json.loads((ROOT / "sources.json").read_text(encoding="utf-8"))
        radar = be.build_paper_radar(self._sample_data(), cfg, self.NOW)
        self.assertEqual(radar["total_matched"], 2)
        by_id = {x["id"]: x for x in radar["items"]}
        self.assertIn("compute_arch", by_id["p1"]["topics"])
        self.assertIn("inference_quant", by_id["p1"]["topics"])
        self.assertEqual(by_id["p1"]["pdf_url"], "https://arxiv.org/pdf/2612.12345")
        self.assertIn("agent_embodied", by_id["p2"]["topics"])
        self.assertEqual(by_id["p2"]["pdf_url"], "https://arxiv.org/pdf/2612.99999")

    def test_sec_edgar_parsing_and_cache(self):
        payload = {
            "filings": {
                "recent": {
                    "form": ["4", "8-K", "10-Q"],
                    "filingDate": ["2026-12-20", "2026-12-19", "2026-11-20"],
                    "reportDate": ["", "2026-12-19", "2026-10-31"],
                    "accessionNumber": ["0001-26-000001", "0001045810-26-000100", "0001045810-26-000090"],
                    "primaryDocument": ["form4.xml", "nvda-8k.htm", "nvda-10q.htm"],
                    "primaryDocDescription": ["", "8-K", "10-Q"],
                    "items": [[], ["5.02"], []],
                }
            }
        }
        comp = {"ticker": "NVDA", "name": "NVIDIA", "cik": "0001045810"}
        filings = be.parse_sec_submissions(payload, comp)
        self.assertEqual(len(filings), 2)
        self.assertEqual(filings[0]["form"], "8-K")
        self.assertEqual(
            filings[0]["url"],
            "https://www.sec.gov/Archives/edgar/data/1045810/000104581026000100/nvda-8k.htm",
        )

        # Cache hit avoids network
        cache = {"0001045810": {"v": 2, "fetched_at": self.NOW.timestamp() - 60, "filings": filings}}
        with mock.patch("urllib.request.urlopen", side_effect=AssertionError("should not call network")):
            got, status = be.fetch_sec_company(comp, cache, self.NOW.timestamp())
        self.assertEqual(status, "cached")
        self.assertEqual(len(got), 2)

    def test_health_audit_consecutive_failures(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "data").mkdir(parents=True)
            # Simulate 6 consecutive cached_fallback runs for s_fb and 1 error for s_err
            for i in range(6):
                h = {
                    "generated_at_utc": f"2026-12-24T0{i}:00:00Z",
                    "generated_at_shanghai": f"2026-12-24 1{i}:00",
                    "sources": [
                        {"id": "s_ok", "name": "OK Src", "category": "tech_ai", "status": "ok", "http_status": 200, "item_count": 10, "error": None},
                        {"id": "s_fb", "name": "FB Src", "category": "youtube", "status": "cached_fallback", "http_status": 503, "item_count": 5, "error": "HTTP 503"},
                        {"id": "s_err", "name": "Err Src", "category": "tech_ai", "status": "error" if i == 5 else "ok", "http_status": 500 if i == 5 else 200, "item_count": 0 if i == 5 else 5, "error": "HTTP 500" if i == 5 else None},
                    ],
                }
                (root / "data/health.json").write_text(json.dumps(h), encoding="utf-8")
                res = ha.audit(root)
            self.assertEqual(res["persistent_count"], 2)
            ids = {p["id"] for p in res["persistent"]}
            self.assertEqual(ids, {"s_fb", "s_err"})
            rep = (root / "data/health_report.md").read_text(encoding="utf-8")
            self.assertIn("FB Src", rep)
            self.assertIn("Err Src", rep)


class TestSecReadableTitles(unittest.TestCase):
    def meta(self, form, ticker="TSM", company="TSMC", items=None, **kw):
        m = {"form": form, "ticker": ticker, "company": company, "items": items or [],
             "filing_date": kw.get("filing_date", "2026-12-10"), "report_date": kw.get("report_date", ""),
             "url": "https://www.sec.gov/x/primary.htm"}
        m.update(kw)
        return m

    def test_periodic_includes_fiscal_period(self):
        r = be.classify_periodic(self.meta("10-Q", "NVDA", "NVIDIA", report_date="2026-10-25"))
        self.assertIn("NVIDIA", r["title"])
        self.assertIn("10-Q", r["title"])
        self.assertIn("2026-10-25", r["title"])
        self.assertEqual(r["event_type"], "季报")

    def test_8k_routine_governance_dropped(self):
        r = be.classify_8k(self.meta("8-K", "NVDA", "NVIDIA", ["5.02", "9.01"]),
                           [("primary.htm", "Item 5.02 Departure of Directors or Certain Officers. The board appointed a director.")])
        self.assertFalse(r["keep"])

    def test_8k_earnings_kept_with_chinese_label(self):
        r = be.classify_8k(self.meta("8-K", "NVDA", "NVIDIA", ["2.02", "9.01"]),
                           [("primary.htm", "Item 2.02 Results of Operations and Financial Condition."),
                            ("ex991.htm", "NVIDIA Announces Financial Results for Third Quarter Fiscal 2027. Revenue was $57.0 billion, up 62% from a year ago.")])
        self.assertTrue(r["keep"])
        self.assertIn("业绩", r["title"])
        self.assertNotIn("Items:", r["title"])

    def test_6k_monthly_revenue_readable(self):
        r = be.classify_6k(self.meta("6-K"),
                           [("primary.htm", "TSMC November 2026 Revenue Report. Consolidated revenue for November 2026 was approximately NT$343,614 million, "
                                            "a decrease of 4.3 percent from October 2026 and an increase of 63.5 percent from November 2025.")])
        self.assertTrue(r["keep"])
        self.assertIn("营收", r["title"])
        self.assertNotIn("外国发行人临时报告", r["title"])

    def test_6k_routine_shareholding_dropped(self):
        r = be.classify_6k(self.meta("6-K"),
                           [("primary.htm", "This is to report 1) the changes in the shareholdings of TSMC board of directors, executive officers and shareholders who own more than 10% of total outstanding common shares of TSMC; 2) the changes in the pledge of TSMC common shares by TSMC board of directors.")])
        self.assertFalse(r["keep"])


if __name__ == "__main__":
    unittest.main()
