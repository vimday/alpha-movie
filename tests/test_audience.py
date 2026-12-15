import json
from datetime import date
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase

from tools.audience import read_plan, review, scout

ROOT = Path(__file__).resolve().parents[1]
FIX = ROOT / "tests/fixtures"
PLAN = ROOT / "templates/audience/experiment.json"


class AudienceTests(TestCase):
    def setUp(self):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.path = Path(tmp.name) / "input.csv"
        self.refs = (FIX / "references.csv").read_text()
        self.results = (FIX / "releases.csv").read_text()

    def scout(self, csv, **options):
        self.path.write_text(csv, encoding="utf-8-sig")
        return scout(self.path, platform="x", niche="短剧", as_of=date(2026, 11, 30), **options)

    def review(self, csv):
        self.path.write_text(csv)
        return review(read_plan(PLAN), self.path)

    def test_exact_threshold_repeat_creators_and_trend_provenance(self):
        d = self.scout(self.refs)
        self.assertEqual([p["multiple"] for p in d["hits"]], [14, 10, 16])
        self.assertEqual([u.split("/")[-1] for u in d["picks"]], ["a5", "b5", "a4"])
        self.assertEqual(
            [(p["label"], p["creators"]) for p in d["patterns"]], [("空位", 2), ("一镜到底", 1)]
        )
        self.assertEqual({t["stage"] for t in d["trends"]}, {"rising", "fresh"})
        self.assertEqual(d["excluded"], {"boosted": 1})
        self.assertEqual(d["skipped"][0]["creator"], "demo-c")

    def test_baseline_includes_other_topics_but_never_paid_other_platform_or_dates(self):
        csv = self.refs.replace("x,短剧,demo-a,930,2026-11-01", "x,生活,demo-a,930,2026-11-01")
        csv += "x,短剧,demo-a,930,2026-10-31,https://example.org/o,organic,99999,,,,,\n"
        csv += "y,短剧,demo-a,930,2026-11-07,https://example.org/y,organic,99999,,,,,\n"
        csv += "x,短剧,demo-a,930,2026-11-07,https://example.org/p,paid,99999,,,,,\n"
        csv += "x,短剧,demo-a,930,2026-11-08,https://example.org/u,unknown,99999,,,,,\n"
        self.assertEqual([p["posts"] for p in self.scout(csv)["hits"]], [5, 5, 5])

    def test_missing_data_caps_floor_and_zero_median(self):
        csv = self.refs.replace(",930,", ",20000,").replace(",4800,", ",,")
        self.assertEqual(self.scout(csv)["hits"], [])
        csv = self.refs.replace(",100,", ",0,").replace(",90,", ",0,")
        d = self.scout(csv)
        self.assertEqual(d["skipped"][0]["reason"], "中位数为零")
        self.assertEqual(len(d["hits"]), 1)
        self.assertFalse(self.scout(self.refs, min_posts=6)["hits"])

    def test_even_batch_and_no_rounded_up_hits(self):
        csv = self.refs + "x,短剧,demo-a,930,2026-11-06,https://example.org/a7,organic,101,,,,,\n"
        hits = [p for p in self.scout(csv)["hits"] if p["creator"] == "demo-a"]
        self.assertEqual([p["median"] for p in hits], [100.5])

    def test_invalid_counts_duplicate_or_non_web_links_stop(self):
        for csv in (
            self.refs.replace("a5,", "a4,"),
            self.refs.replace(",90,", ",-9,"),
            self.refs.replace("https:", "file:"),
        ):
            with self.assertRaises(ValueError):
                self.scout(csv)

    def test_single_variable_contract(self):
        for change in (
            {"variable": "format"},
            {"metric": "likes"},
            {"variants": {"A": "1", "B": {"title": "2"}}},
            {"variants": {"A": "1", "B": "1"}},
        ):
            self.path.write_text(json.dumps(json.loads(PLAN.read_text()) | change))
            with self.assertRaises(ValueError):
                read_plan(self.path)

    def test_title_experiment_requires_a_fixed_opening_and_separate_results(self):
        plan = json.loads(PLAN.read_text())
        plan["experiment"] = "demo-title-01"
        plan["variable"] = "title"
        plan["fixed"]["visual_hook"] = plan["variants"]["A"]
        plan["variants"] = {"A": plan["fixed"].pop("title"), "B": "电梯到了，快递员呢？"}
        path = self.path.with_suffix(".json")
        path.write_text(json.dumps(plan))
        self.path.write_text(self.results)
        with self.assertRaisesRegex(ValueError, "实验编号"):
            review(read_plan(path), self.path)
        self.path.write_text(self.results.replace("demo-elevator-01", plan["experiment"]))
        data = review(read_plan(path), self.path)
        self.assertEqual(data["variable"], "title")
        self.assertEqual(data["summary"]["B"]["median_pp"], 5)

        for change in (
            {"fixed": plan["fixed"] | {"title": "冲突"}},
            {"fixed": plan["fixed"] | {"visual_hook": ""}},
            {"cut": {"openings": {"A": {"shot": "X"}, "B": {"shot": "Y"}}}},
        ):
            path.write_text(json.dumps(plan | change))
            with self.subTest(change=change), self.assertRaises(ValueError):
                read_plan(path)

    def test_matched_rounds_exclude_boosts_and_use_median_of_differences(self):
        data = self.review(self.results)
        self.assertEqual([r["comparable"] for r in data["rounds"]], [True, True, False])
        self.assertEqual(data["summary"]["B"]["median_pp"], 5)
        self.assertEqual(data["summary"]["B"]["wins"], 2)

    def test_missing_comparator_mismatched_window_low_views_and_missing_metric(self):
        csv = self.results.replace("800,520", "800,").replace("48,2000", "24,2000")
        csv = csv.replace("820,500", "450,400")
        data = self.review("\n".join(csv.splitlines()[:-1]))
        self.assertIsNone(data["summary"]["B"]["median_pp"])
        self.assertEqual(data["rounds"][-1]["missing"], ["B"])
        for r in data["rounds"]:
            self.assertTrue(any(e["reasons"] for e in r["entries"].values()))

    def test_mixed_experiments_accounts_duplicates_and_invalid_rates_stop(self):
        for csv in (
            self.results.replace(",demo,", ",other,", 1),
            self.results.replace("01,B,", "01,A,"),
            self.results.replace("800,520", "800,900"),
            self.results.replace("elevator", "stairs"),
        ):
            with self.assertRaises(ValueError):
                self.review(csv)
