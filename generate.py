#!/usr/bin/env python3
"""Build the OpenCode Go Pareto dashboard from a local benchmark snapshot."""

import argparse
from datetime import date
import json
import math
from pathlib import Path
import re
from string import Template

ROOT = Path(__file__).resolve().parent
PLANS = {"go": "Go", "go-plus": "Go Plus", "go-teams": "Go Teams"}
KINDS = {"chat", "decision", "embedding"}


def is_finite_number(value):
    return type(value) in (int, float) and math.isfinite(value)


def load_snapshot(path):
    snapshot = json.loads(path.read_text(encoding="utf-8"))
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
        allowances = model["allowances"]
        if allowances is None:
            if model["type"] != "chat":
                raise ValueError(f"Expected allowances for {model_id}")
        elif allowances.keys() != PLANS.keys() or any(
            not is_finite_number(value) or value <= 0 for value in allowances.values()
        ):
            raise ValueError(f"Expected positive USD allowances for all plans on {model_id}")
        models[model_id] = model

    slugs = set()
    for benchmark in snapshot["benchmarks"]:
        slug = benchmark["slug"]
        model = models.get(benchmark["model_id"])
        if model is None or model["type"] != "chat":
            raise ValueError(f"Benchmark {slug} must reference a chat model")
        if not re.fullmatch(r"[a-z0-9]+(?:-[a-z0-9]+)*", slug) or slug in slugs:
            raise ValueError(f"Invalid or repeated benchmark slug: {slug}")
        if not is_finite_number(benchmark["score"]) or not 0 <= benchmark["score"] <= 100:
            raise ValueError(f"Expected a score from 0 to 100 for {slug}")
        if not is_finite_number(benchmark["cost"]) or benchmark["cost"] <= 0:
            raise ValueError(f"Expected a positive task cost for {slug}")
        if not re.fullmatch(r"#[0-9a-fA-F]{6}", benchmark["color"]):
            raise ValueError(f"Expected a six-digit creator color for {slug}")
        slugs.add(slug)

    return snapshot


def dominates(other, row):
    """Prefer a greater score and more tasks, with a strict gain on either axis."""
    return (
        other["score"] >= row["score"]
        and other["tasks"] >= row["tasks"]
        and (other["score"] > row["score"] or other["tasks"] > row["tasks"])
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
            tasks = allowance / benchmark["cost"] if benchmark and allowance is not None else None
            if allowance is None:
                status = "unmetered"
            elif model["type"] != "chat":
                status = model["type"]
            else:
                status = "ranked" if tasks is not None else "unmatched"
            rows.append({
                **(benchmark or {}),
                "key": f"benchmark:{benchmark['slug']}" if benchmark else f"model:{model['id']}",
                "model_id": model["id"],
                "model_name": model["name"],
                "allowance": allowance,
                "tasks": tasks,
                "status": status,
                "note": model.get("note"),
            })

    ranked = [row for row in rows if row["status"] == "ranked"]
    for row in ranked:
        if not any(dominates(other, row) for other in ranked):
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
        data=json.dumps(data, ensure_ascii=True, allow_nan=False, separators=(",", ":")).replace(
            "<", "\\u003c"
        ),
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
