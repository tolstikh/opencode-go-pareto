import json
import os
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace

from update_snapshot import (
    automatic_matches,
    build_snapshot,
    latest_cache,
    load_cache,
    load_reviewed,
    match_benchmarks,
    refresh,
    report_issues,
    slug_relation,
)


def make_model(
    model_id,
    name,
    canonical_id,
    release_date,
    modes,
    *,
    input_price=1,
    output_price=1,
    last_updated=None,
):
    return {
        "id": model_id,
        "name": name,
        "canonical_id": canonical_id,
        "type": "chat",
        "release_date": release_date,
        "last_updated": last_updated or release_date,
        "capabilities": {"reasoning": {"supported": True, "effort": modes}},
        "cost": {
            "text": {
                "input": {"price": input_price},
                "output": {"price": output_price},
            }
        },
    }


def make_benchmark(
    slug,
    name,
    creator,
    release_date,
    *,
    score=None,
    input_price=1,
    output_price=1,
    cost=1,
):
    return {
        "slug": slug,
        "name": name,
        "release_date": release_date,
        "model_creator": {"name": creator, "color": "#000000"},
        "evaluations": {"artificial_analysis_intelligence_index": score},
        "artificial_analysis_intelligence_index_cost": {
            "cost_per_task": {"total_cost": cost}
        },
        "pricing": {
            "price_1m_input_tokens": input_price,
            "price_1m_output_tokens": output_price,
        },
    }


class SlugRelationTests(unittest.TestCase):
    def test_parameter_suffixes_are_compatible(self):
        self.assertEqual(slug_relation("qwen3-8-max", "qwen3-8-max-0902"), 0.9)
        self.assertEqual(slug_relation("beam-1-0-501b-a23b", "beam-1-0"), 0.84)

    def test_model_tiers_are_not_compatible(self):
        self.assertEqual(slug_relation("hy4", "hy4-flash"), 0.0)
        self.assertEqual(slug_relation("hy4-flash", "hy4"), 0.0)
        self.assertEqual(slug_relation("qwen3-8-flash", "qwen3-8-flash-next"), 0.0)

    def test_version_suffixes_are_not_compatible(self):
        for version in ("foo-1-1", "foo-1-1-2", "foo-1-v2"):
            with self.subTest(version=version):
                self.assertEqual(slug_relation("foo-1", version), 0.0)
                self.assertEqual(slug_relation(version, "foo-1"), 0.0)

    def test_missing_release_date_is_discouraged(self):
        self.assertEqual(
            slug_relation("deepseek-v4-1-flash-1017", "deepseek-v4-1-flash"),
            0.65,
        )

    def test_full_and_packed_dates_are_compatible(self):
        self.assertEqual(slug_relation("foo-1", "foo-1-20260803"), 0.9)
        self.assertEqual(slug_relation("foo-1", "foo-1-2026-08-03"), 0.9)
        self.assertEqual(slug_relation("foo-1-20260803", "foo-1"), 0.65)


class AutomaticMatchTests(unittest.TestCase):
    def test_matches_access_tier_and_one_day_drift(self):
        model = make_model(
            "muse-ember-1.1-free",
            "Muse Ember 1.1 Free",
            "meta/muse-ember-1.1",
            "2026-12-09",
            ["minimal", "low", "medium", "high", "xhigh", "max"],
            input_price=0,
            output_price=0,
        )
        benchmarks = {
            "muse-ember-1-1": make_benchmark(
                "muse-ember-1-1",
                "Muse Ember 1.1 (Max)",
                "Meta",
                "2026-12-08",
                score=41,
                input_price=0.07,
                output_price=0.35,
            )
        }

        self.assertEqual(
            list(automatic_matches(model, benchmarks)),
            [("muse-ember-1-1", "max")],
        )

    def test_chooses_the_nearest_release_group(self):
        model = make_model(
            "qwen3.8-max",
            "Qwen3.8 Max",
            "alibaba/qwen3.8-max",
            "2026-08-03",
            ["low", "medium", "xhigh"],
            input_price=2,
            output_price=6,
        )
        model["capabilities"]["reasoning"]["default"] = {
            "type": "effort",
            "value": "xhigh",
        }
        benchmarks = {
            "qwen3-8-max-0803": make_benchmark(
                "qwen3-8-max-0803",
                "Qwen3.8 Max",
                "Alibaba",
                "2026-08-03",
                input_price=2,
                output_price=6,
            ),
            "qwen3-8-max": make_benchmark(
                "qwen3-8-max",
                "Qwen3.8 Max (0902)",
                "Alibaba",
                "2026-09-02",
                score=34,
                input_price=2,
                output_price=6,
            ),
        }

        self.assertEqual(
            list(automatic_matches(model, benchmarks)),
            [("qwen3-8-max-0803", "xhigh")],
        )

    def test_does_not_match_a_different_model_version(self):
        model = make_model("foo-1", "Foo 1", "acme/foo-1", "2026-01-01", ["high"])
        benchmarks = {
            "foo-1-1": make_benchmark(
                "foo-1-1", "Foo 1.1 (High)", "Acme", "2026-01-01", score=50
            ),
        }

        self.assertEqual(list(automatic_matches(model, benchmarks)), [])

    def test_skips_unresolved_effort_but_keeps_published_effort(self):
        model = make_model(
            "foo-1", "Foo 1", "acme/foo-1", "2026-01-01", ["low", "high"]
        )
        benchmarks = {
            "foo-1": make_benchmark("foo-1", "Foo 1", "Acme", "2026-01-01", score=50),
            "foo-1-high": make_benchmark(
                "foo-1-high", "Foo 1 (High)", "Acme", "2026-01-01", score=45
            ),
            "foo-1-max": make_benchmark(
                "foo-1-max", "Foo 1 (Max)", "Acme", "2026-01-01", score=55
            ),
        }

        self.assertEqual(
            list(automatic_matches(model, benchmarks)), [("foo-1-high", "high")]
        )

    def test_unsuffixed_benchmark_without_effort_choices(self):
        model = make_model("foo-1", "Foo 1", "acme/foo-1", "2026-01-01", ["high"])
        benchmarks = {
            "foo-1": make_benchmark("foo-1", "Foo 1", "Acme", "2026-01-01", score=50),
        }
        reasoning = model["capabilities"]["reasoning"]

        self.assertEqual(
            list(automatic_matches(model, benchmarks)), [("foo-1", "high")]
        )
        reasoning["toggle"] = True
        self.assertEqual(list(automatic_matches(model, benchmarks)), [])
        reasoning.clear()
        self.assertEqual(list(automatic_matches(model, benchmarks)), [("foo-1", None)])

    def test_does_not_match_a_different_model_tier(self):
        model = make_model(
            "hy4",
            "Hy4",
            "tencent/hy4",
            "2026-11-04",
            ["none", "high"],
            input_price=0.83,
            output_price=2.5,
        )
        benchmarks = {
            "tencent-hy4-flash": make_benchmark(
                "tencent-hy4-flash",
                "Tencent Hy4 Flash",
                "Tencent",
                "2026-11-03",
                score=24,
                input_price=0.07,
                output_price=0.28,
            )
        }

        self.assertEqual(list(automatic_matches(model, benchmarks)), [])

    def test_exact_identity_survives_stale_release_date(self):
        model = make_model("foo-1", "Foo 1", "acme/foo-1", "2026-12-01", ["high"])
        benchmarks = {
            "foo-1": make_benchmark(
                "foo-1", "Foo 1 (High)", "Acme", "2026-01-01", score=50
            ),
        }

        self.assertEqual(
            list(automatic_matches(model, benchmarks)), [("foo-1", "high")]
        )

    def test_merges_release_editions_of_one_family(self):
        model = make_model("foo-1", "Foo 1", "acme/foo-1", "2026-01-01", ["high"])
        benchmarks = {
            "foo-1-0101": make_benchmark(
                "foo-1-0101", "Foo 1 (High)", "Acme", "2026-01-01", score=50
            ),
            "foo-1-0102": make_benchmark(
                "foo-1-0102", "Foo 1 (High)", "Acme", "2026-01-02", score=49
            ),
        }

        self.assertEqual(
            list(automatic_matches(model, benchmarks)), [("foo-1-0101", "high")]
        )

    def test_infers_creator_when_canonical_id_is_missing(self):
        model = make_model("kimi-k3", "Kimi K3", None, "2026-07-16", ["max"])
        benchmarks = {
            "kimi-k3": make_benchmark(
                "kimi-k3", "Kimi K3 (Max)", "Kimi", "2026-07-16", score=50
            ),
        }

        self.assertEqual(
            list(automatic_matches(model, benchmarks)), [("kimi-k3", "max")]
        )


class SnapshotPolicyTests(unittest.TestCase):
    def test_snapshot_includes_training_and_zdr(self):
        model = make_model(
            "foo-1",
            "Foo 1",
            "acme/foo-1",
            "2026-01-01",
            ["max"],
        )
        model["go"] = {
            "monthly_usage": {"go": 10, "go-plus": 20, "go-teams": 30},
            "training": True,
            "zdr": False,
        }
        benchmarks = {
            "foo-1": make_benchmark(
                "foo-1",
                "Foo 1 (Max)",
                "Acme",
                "2026-01-01",
                score=50,
            )
        }

        snapshot = build_snapshot([model], "5.0", benchmarks, {}, "2026-01-01")

        self.assertIs(snapshot["models"][0]["training"], True)
        self.assertIs(snapshot["models"][0]["zdr"], False)


class ReviewedMatchTests(unittest.TestCase):
    def test_empty_reviewed_override_disables_automatic_matching(self):
        model = make_model("foo-1", "Foo 1", "acme/foo-1", "2026-01-01", ["high"])
        benchmarks = {
            "foo-1": make_benchmark(
                "foo-1", "Foo 1 (High)", "Acme", "2026-01-01", score=50
            ),
        }
        reviewed = {"canonical_id": "acme/foo-1", "benchmarks": {}}

        self.assertEqual(match_benchmarks(model, benchmarks, reviewed), {})

    def test_reviewed_entries_replace_an_automatic_release(self):
        model = make_model("foo-1", "Foo 1", "acme/foo-1", "2026-01-01", ["high"])
        benchmarks = {
            "foo-old": make_benchmark(
                "foo-old", "Foo 1 (High)", "Acme", "2025-12-01", score=40
            ),
            "foo-new": make_benchmark(
                "foo-new", "Foo 1 (High)", "Acme", "2026-01-01", score=50
            ),
        }
        reviewed = {
            "canonical_id": "acme/foo-1",
            "benchmarks": {"foo-old": {"release_date": "2025-12-01", "effort": "high"}},
        }

        self.assertEqual(match_benchmarks(model, benchmarks, {}), {"foo-new": "high"})
        self.assertEqual(
            match_benchmarks(model, benchmarks, reviewed), {"foo-old": "high"}
        )

        reviewed["benchmarks"]["foo-old"]["release_date"] = "2025-12-02"
        self.assertEqual(
            match_benchmarks(model, benchmarks, reviewed), {"foo-new": "high"}
        )

    def test_canonical_id_keeps_exception_valid_when_dates_change(self):
        model = make_model(
            "step-5",
            "Step 5",
            "stepfun/step-5",
            "2026-12-01",
            ["low", "medium", "high", "xhigh", "max"],
        )
        benchmarks = {
            "step-5": make_benchmark(
                "step-5",
                "Step 5",
                "StepFun",
                "2026-11-30",
                score=40,
            )
        }
        reviewed = {
            "canonical_id": "stepfun/step-5",
            "release_date": "2026-11-30",
            "last_updated": "2026-11-30",
            "benchmarks": {"step-5": {"release_date": "2026-11-30", "effort": None}},
        }

        self.assertEqual(
            match_benchmarks(model, benchmarks, reviewed),
            {"step-5": None},
        )

    def test_stale_exception_does_not_block_automatic_match(self):
        model = make_model(
            "step-5",
            "Step 5",
            "stepfun/step-5",
            "2026-12-01",
            ["low", "medium", "high", "xhigh", "max"],
        )
        benchmarks = {
            "step-5": make_benchmark(
                "step-5",
                "Step 5 (High)",
                "StepFun",
                "2026-11-30",
                score=40,
            )
        }
        reviewed = {
            "canonical_id": None,
            "release_date": "2026-11-30",
            "last_updated": "2026-11-30",
            "benchmarks": {"step-5": {"release_date": "2026-11-30", "effort": None}},
        }

        self.assertEqual(
            match_benchmarks(model, benchmarks, reviewed),
            {"step-5": "high"},
        )


class ReviewedFileTests(unittest.TestCase):
    def test_rejects_override_without_canonical_id(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "matches.json"
            path.write_text(
                json.dumps({"foo-1": {"canonical_id": None, "benchmarks": {}}}),
                encoding="utf-8",
            )
            with self.assertRaises((TypeError, ValueError)):
                load_reviewed(path)

    def test_normalizes_effort_and_allows_empty_override(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "matches.json"
            path.write_text(
                json.dumps(
                    {
                        "foo-1": {
                            "canonical_id": "acme/foo-1",
                            "benchmarks": {
                                "foo-1": {
                                    "release_date": "2026-01-01",
                                    "effort": "Non-reasoning",
                                }
                            },
                        }
                    }
                ),
                encoding="utf-8",
            )
            loaded = load_reviewed(path)
            self.assertEqual(loaded["foo-1"]["benchmarks"]["foo-1"]["effort"], "none")

            path.write_text(
                json.dumps({"foo-1": {"canonical_id": "acme/foo-1", "benchmarks": {}}}),
                encoding="utf-8",
            )
            self.assertEqual(load_reviewed(path)["foo-1"]["benchmarks"], {})


class CacheTests(unittest.TestCase):
    def cache_data(self):
        model = make_model("foo-1", "Foo 1", "acme/foo-1", "2026-01-01", ["max"])
        model["go"] = {
            "monthly_usage": {"go": 10, "go-plus": 20, "go-teams": 30},
            "training": False,
            "zdr": True,
        }
        benchmark = make_benchmark(
            "foo-1", "Foo 1 (Max)", "Acme", "2026-01-01", score=50
        )
        return {
            "downloaded_at": "2026-01-01T12:00:00Z",
            "as_of": "2026-01-01",
            "opencode": {"data": [model]},
            "artificial_analysis": {
                "version": "5.0",
                "models": {"foo-1": benchmark},
            },
        }

    def test_load_cache_returns_blocks(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "cache.json"
            path.write_text(json.dumps(self.cache_data()), encoding="utf-8")

            catalog, version, benchmarks, as_of = load_cache(path)

            self.assertEqual(catalog[0]["id"], "foo-1")
            self.assertEqual(version, "5.0")
            self.assertIn("foo-1", benchmarks)
            self.assertEqual(as_of, "2026-01-01")

    def test_load_cache_derives_as_of_from_downloaded_at(self):
        data = self.cache_data()
        del data["as_of"]
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "cache.json"
            path.write_text(json.dumps(data), encoding="utf-8")

            self.assertEqual(load_cache(path)[3], "2026-01-01")

    def test_latest_cache_chooses_newest_file(self):
        with tempfile.TemporaryDirectory() as directory:
            first = Path(directory) / "first.json"
            second = Path(directory) / "second.json"
            first.write_text("{}", encoding="utf-8")
            second.write_text("{}", encoding="utf-8")
            os.utime(first, (1, 1))
            os.utime(second, (2, 2))

            self.assertEqual(latest_cache(Path(directory)), second)

    def test_refresh_builds_from_cache_without_writing(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            cache_path = root / "cache.json"
            cache_path.write_text(json.dumps(self.cache_data()), encoding="utf-8")
            matches_path = root / "matches.json"
            matches_path.write_text("{}", encoding="utf-8")
            output_path = root / "snapshot.json"
            args = SimpleNamespace(
                input=cache_path,
                output=output_path,
                matches=matches_path,
                dry_run=True,
            )

            snapshot, version, _, catalog_size, used_cache = refresh(args)

            self.assertEqual(snapshot["as_of"], "2026-01-01")
            self.assertEqual(version, "5.0")
            self.assertEqual(catalog_size, 1)
            self.assertEqual(used_cache, cache_path)
            self.assertEqual(len(snapshot["benchmarks"]), 1)
            self.assertFalse(output_path.exists())


class SnapshotReportTests(unittest.TestCase):
    def test_reports_matched_but_unusable_benchmarks(self):
        foo = make_model("foo-1", "Foo 1", "acme/foo-1", "2026-01-01", ["max"])
        bar = make_model("bar-1", "Bar 1", "acme/bar-1", "2026-01-01", ["max"])
        for model in (foo, bar):
            model["go"] = {
                "monthly_usage": {"go": 10, "go-plus": 20, "go-teams": 30},
                "training": False,
                "zdr": True,
            }
        benchmarks = {
            "foo-1": make_benchmark(
                "foo-1", "Foo 1 (Max)", "Acme", "2026-01-01", score=50
            ),
            "bar-1": make_benchmark(
                "bar-1", "Bar 1 (Max)", "Acme", "2026-01-01", score=None
            ),
        }
        report = {}

        snapshot = build_snapshot(
            [foo, bar], "5.0", benchmarks, {}, "2026-01-01", report=report
        )

        self.assertEqual(
            [benchmark["slug"] for benchmark in snapshot["benchmarks"]],
            ["foo-1"],
        )
        self.assertEqual(report["outcomes"]["bar-1"].matches, {"bar-1": "max"})
        self.assertEqual(
            report["outcomes"]["bar-1"].unusable,
            [("bar-1", "no Intelligence Index score")],
        )
        categories, warnings, skipped = report_issues(snapshot, report)
        self.assertEqual(
            categories["Matched but no usable benchmark data"],
            ["bar-1 (bar-1: no Intelligence Index score)"],
        )
        self.assertEqual(warnings, [])
        self.assertEqual(skipped, ["bar-1/bar-1: no Intelligence Index score"])


if __name__ == "__main__":
    unittest.main()
