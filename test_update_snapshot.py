import unittest

from update_snapshot import (
    automatic_matches,
    build_snapshot,
    match_benchmarks,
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

    def test_missing_release_date_is_discouraged(self):
        self.assertEqual(
            slug_relation("deepseek-v4-1-flash-1017", "deepseek-v4-1-flash"),
            0.65,
        )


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
            [("qwen3-8-max-0803", None)],
        )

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
                "Step 5",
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
            {"step-5": None},
        )


if __name__ == "__main__":
    unittest.main()
