"""Build the OpenCode Go Pareto dashboard from a local benchmark snapshot."""

import argparse
import json
import math
import re
from datetime import date
from pathlib import Path
from string import Template
from typing import TypeGuard

ROOT = Path(__file__).resolve().parent
PLANS = {"go": "Go", "go-plus": "Go Plus", "go-teams": "Go Teams"}
KINDS = {"chat", "decision", "embedding"}


def is_finite_number(value: object) -> TypeGuard[int | float]:
    return (type(value) is int or type(value) is float) and math.isfinite(value)


def load_snapshot(path):
    snapshot = json.loads(path.read_text(encoding="utf-8"))
    return validate_snapshot(snapshot)


def validate_snapshot(snapshot):
    date.fromisoformat(snapshot["as_of"])
    if not re.fullmatch(r"\d+\.\d+(?:\.\d+)?", snapshot["index_version"]):
        raise ValueError("index_version must be a version such as 5.0.2")

    models = {}
    for model in snapshot["models"]:
        model_id = model["id"]
        if model_id in models:
            raise ValueError(f"Duplicate model ID: {model_id}")
        if model["type"] not in KINDS:
            raise ValueError(f"Unknown model type for {model_id}: {model['type']}")
        for field in ("training", "zdr"):
            if type(model.get(field)) is not bool:
                raise ValueError(f"Expected a {field} boolean for {model_id}")
        allowances = model["allowances"]
        if allowances is None:
            if model["type"] != "chat":
                raise ValueError(f"Expected allowances for {model_id}")
        elif allowances.keys() != PLANS.keys() or any(
            not is_finite_number(value) or value <= 0 for value in allowances.values()
        ):
            raise ValueError(
                f"Expected positive USD allowances for all plans on {model_id}"
            )
        models[model_id] = model

    benchmark_keys = set()
    for benchmark in snapshot["benchmarks"]:
        slug = benchmark["slug"]
        model = models.get(benchmark["model_id"])
        if model is None or model["type"] != "chat":
            raise ValueError(f"Benchmark {slug} must reference a chat model")
        key = (model["id"], slug)
        if not re.fullmatch(r"[a-z0-9]+(?:-[a-z0-9]+)*", slug) or key in benchmark_keys:
            raise ValueError(
                f"Invalid or repeated benchmark slug for {model['id']}: {slug}"
            )
        if (
            not is_finite_number(benchmark["score"])
            or not 0 <= benchmark["score"] <= 100
        ):
            raise ValueError(f"Expected a score from 0 to 100 for {slug}")
        cost = benchmark["cost"]
        if model["allowances"] is None:
            if cost is not None and (not is_finite_number(cost) or cost < 0):
                raise ValueError(f"Expected a nonnegative task cost or null for {slug}")
        elif not is_finite_number(cost) or cost <= 0:
            raise ValueError(f"Expected a positive task cost for {slug}")
        if not re.fullmatch(r"#[0-9a-fA-F]{6}", benchmark["color"]):
            raise ValueError(f"Expected a six-digit creator color for {slug}")
        benchmark_keys.add(key)

    return snapshot


def dominates(other, row):
    """Prefer a greater score and more tasks, with a strict gain on either axis."""
    other_tasks = math.inf if other["tasks"] is None else other["tasks"]
    row_tasks = math.inf if row["tasks"] is None else row["tasks"]
    return (
        other["score"] >= row["score"]
        and other_tasks >= row_tasks
        and (other["score"] > row["score"] or other_tasks > row_tasks)
    )


def analyze(snapshot, plan):
    benchmarks_by_model = {}
    for benchmark in snapshot["benchmarks"]:
        benchmarks_by_model.setdefault(benchmark["model_id"], []).append(benchmark)

    rows = []
    for model in snapshot["models"]:
        allowances = model["allowances"]
        allowance = allowances[plan] if allowances is not None else None
        for benchmark in benchmarks_by_model.get(model["id"], [None]):
            tasks = (
                allowance / benchmark["cost"]
                if benchmark and allowance is not None
                else None
            )
            if allowance is None:
                status = "unmetered"
            elif model["type"] != "chat":
                status = model["type"]
            else:
                status = "ranked" if tasks is not None else "unmatched"
            rows.append(
                {
                    **(benchmark or {}),
                    "key": f"benchmark:{model['id']}:{benchmark['slug']}"
                    if benchmark
                    else f"model:{model['id']}",
                    "model_id": model["id"],
                    "model_name": model["name"],
                    "type": model["type"],
                    "training": model["training"],
                    "zdr": model["zdr"],
                    "allowance": allowance,
                    "tasks": tasks,
                    "status": status,
                    "note": model.get("note"),
                }
            )

    ranked = [row for row in rows if row["status"] == "ranked"]
    unmetered = (
        (score, row)
        for row in rows
        if row["status"] == "unmetered" and is_finite_number(score := row.get("score"))
    )
    best_unmetered = max(unmetered, key=lambda candidate: candidate[0], default=None)
    candidates = ranked.copy()
    if best_unmetered is not None:
        _, row = best_unmetered
        row["status"] = "unmetered-frontier"
        candidates.append(row)
    for row in ranked:
        if not any(dominates(other, row) for other in candidates):
            row["status"] = "frontier"

    return rows


def render(snapshot):
    data = {
        "as_of": snapshot["as_of"],
        "index_version": snapshot["index_version"],
        "catalog_size": len(snapshot["models"]),
        "plans": {
            plan: {"name": name, "rows": analyze(snapshot, plan)}
            for plan, name in PLANS.items()
        },
    }
    templates = ROOT / "templates"
    page = Template((templates / "index.html").read_text(encoding="utf-8"))
    return page.substitute(
        styles=(templates / "dashboard.css").read_text(encoding="utf-8"),
        script=(templates / "dashboard.js").read_text(encoding="utf-8"),
        data=json.dumps(
            data, ensure_ascii=True, allow_nan=False, separators=(",", ":")
        ).replace("<", "\\u003c"),
    )


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--data", type=Path, default=ROOT / "data" / "snapshot.json")
    parser.add_argument("--output", type=Path, default=ROOT / "dist" / "index.html")
    args = parser.parse_args()
    try:
        html = render(load_snapshot(args.data))
        args.output.parent.mkdir(parents=True, exist_ok=True)
        args.output.write_text(html, encoding="utf-8")
    except (OSError, TypeError, AttributeError, KeyError, ValueError) as error:
        parser.exit(1, f"Dashboard build failed: {error}\n")
    print(f"Built {args.output}")


if __name__ == "__main__":
    main()
