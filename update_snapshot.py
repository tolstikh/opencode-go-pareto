"""Refresh the dashboard snapshot from the OpenCode Go and Artificial Analysis APIs."""

import argparse
import json
import os
import re
import tempfile
from datetime import UTC, datetime
from pathlib import Path
from urllib.error import HTTPError, URLError
from urllib.parse import urlencode
from urllib.request import HTTPRedirectHandler, Request, build_opener

from generate import PLANS, ROOT, is_finite_number, validate_snapshot

OPENCODE_URL = "https://opencode.ai/inference/go/v1/models"
ARTIFICIAL_ANALYSIS_URL = "https://artificialanalysis.ai/api/v2/language/models/free"
IDENTITY_FIELDS = ("canonical_id", "release_date", "last_updated")
EFFORT_SUFFIX = re.compile(
    r" \((Non-reasoning|None|Minimal|Low|Medium|High|Xhigh|Max)\)$", re.IGNORECASE
)
CREATOR_ALIASES = {"moonshotai": "kimi", "zhipuai": "z-ai", "xai": "spacexai"}


class NoRedirects(HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        # The documented URLs are fixed. Never forward a credential to a redirect target.
        return None


def get_json(provider, url, headers):
    request = Request(
        url,
        headers={
            "Accept": "application/json",
            "User-Agent": "OpenCodeGoPareto/0.1",
            **headers,
        },
    )
    try:
        with build_opener(NoRedirects()).open(request, timeout=30) as response:
            return json.load(response)
    except HTTPError as error:
        raise ValueError(f"{provider} returned HTTP {error.code}") from None
    except (URLError, TimeoutError):
        raise ValueError(f"Could not reach {provider}") from None
    except (UnicodeError, json.JSONDecodeError):
        raise ValueError(f"{provider} returned invalid JSON") from None


def required_key(name):
    value = os.environ.get(name, "").strip()
    if not value:
        raise ValueError(f"Set {name} in the environment before refreshing")
    if not value.isascii() or any(
        character.isspace() or ord(character) < 33 for character in value
    ):
        raise ValueError(f"{name} is not a valid HTTP header value")
    return value


def fetch_benchmarks(key):
    models = {}
    page = 1
    version = total_pages = None
    while True:
        query = urlencode({"page": page})
        response = get_json(
            "Artificial Analysis",
            f"{ARTIFICIAL_ANALYSIS_URL}?{query}",
            {"x-api-key": key},
        )
        pagination = response["pagination"]
        if page == 1:
            total_pages = pagination["total_pages"]
            version = response["intelligence_index_version"]
        if (
            type(total_pages) is not int
            or total_pages < page
            or pagination["page"] != page
            or pagination["total_pages"] != total_pages
            or pagination["has_more"] != (page < total_pages)
            or response["intelligence_index_version"] != version
            or not response["data"]
        ):
            raise ValueError(
                "Artificial Analysis pagination or index version changed during refresh; retry"
            )
        for model in response["data"]:
            slug = model["slug"]
            if slug in models:
                raise ValueError(
                    f"Artificial Analysis repeated {slug} across pages; retry"
                )
            models[slug] = model
        if not pagination["has_more"]:
            break
        page += 1

    if not is_finite_number(version) or version <= 0:
        raise ValueError(
            "Artificial Analysis did not report an Intelligence Index version"
        )
    version_string = str(version)
    return version_string if "." in version_string else version_string + ".0", models


def slugify(value):
    return re.sub(r"[^a-z0-9]+", "-", value.lower()).strip("-")


def split_effort(name):
    match = EFFORT_SUFFIX.search(name)
    if not match:
        return name, None
    effort = match[1].lower()
    return name[: match.start()], "none" if effort == "non-reasoning" else effort


def supported_effort(model, effort):
    reasoning = model.get("capabilities", {}).get("reasoning", {})
    modes = reasoning.get("effort", [])
    if effort == "none":
        return (
            not reasoning.get("supported") or "none" in modes or reasoning.get("toggle")
        )
    return reasoning.get("supported") and (not modes or effort in modes)


def automatic_matches(model, benchmarks):
    canonical_id = model.get("canonical_id")
    release_date = model.get("release_date")
    if (
        not canonical_id
        or not release_date
        or model.get("last_updated") not in (None, release_date)
    ):
        return
    owner, separator, canonical_name = canonical_id.partition("/")
    if not separator:
        return
    owner = slugify(owner)
    expected_creators = {owner, CREATOR_ALIASES.get(owner, owner)}
    base_slug = slugify(canonical_name)
    for slug, benchmark in benchmarks.items():
        if slug != base_slug and not slug.startswith(base_slug + "-"):
            continue
        if (
            benchmark.get("release_date") != release_date
            or slugify(benchmark["model_creator"]["name"]) not in expected_creators
        ):
            continue
        name, effort = split_effort(benchmark["name"])
        if slugify(name) != slugify(model["name"]):
            continue
        modes = model.get("capabilities", {}).get("reasoning", {}).get("effort", [])
        if effort is None and modes:
            if len(modes) != 1:
                continue
            effort = modes[0]
        if effort is not None and not supported_effort(model, effort):
            continue
        yield slug, effort


def match_benchmarks(model, benchmarks, reviewed):
    matches = {}
    if reviewed and all(
        model.get(field) == reviewed[field] for field in IDENTITY_FIELDS
    ):
        for slug, expected in reviewed["benchmarks"].items():
            benchmark = benchmarks.get(slug)
            if (
                not benchmark
                or benchmark.get("release_date") != expected["release_date"]
            ):
                continue
            _, published_effort = split_effort(benchmark["name"])
            effort = expected["effort"]
            if published_effort is not None and published_effort != effort:
                continue
            if effort is None or supported_effort(model, effort):
                matches[slug] = effort
    for slug, effort in automatic_matches(model, benchmarks):
        matches.setdefault(slug, effort)
    return matches


def benchmark_entry(model, benchmark, effort, unmetered):
    score = benchmark["evaluations"]["artificial_analysis_intelligence_index"]
    costs = benchmark["artificial_analysis_intelligence_index_cost"]
    task_cost = (costs or {}).get("cost_per_task") or {}
    cost = task_cost.get("total_cost")
    if score is None:
        return None
    if not is_finite_number(score) or not 0 <= score <= 100:
        raise ValueError(f"Invalid Intelligence Index score for {benchmark['slug']}")
    if cost is not None and (not is_finite_number(cost) or cost < 0):
        raise ValueError(f"Invalid cost per task for {benchmark['slug']}")
    if not unmetered and not cost:
        return None
    return {
        "model_id": model["id"],
        "name": benchmark["name"],
        "slug": benchmark["slug"],
        "effort": effort,
        "score": score,
        "cost": cost,
        "color": benchmark["model_creator"]["color"],
    }


def build_snapshot(catalog, version, benchmarks, reviewed, as_of):
    snapshot = {
        "as_of": as_of,
        "index_version": version,
        "models": [],
        "benchmarks": [],
    }
    if not catalog:
        raise ValueError("OpenCode Go returned an empty model catalog")
    for model in sorted(catalog, key=lambda item: item["id"]):
        go = model["go"]
        usage = go["monthly_usage"]
        unmetered = usage is None
        entry = {
            "id": model["id"],
            "name": model["name"],
            "type": model["type"],
            "allowances": None if unmetered else {plan: usage[plan] for plan in PLANS},
        }
        if unmetered and go.get("limited_regions"):
            entry["note"] = "Availability varies by region."
        if model["type"] == "chat":
            matches = match_benchmarks(model, benchmarks, reviewed.get(model["id"]))
            for slug, effort in sorted(matches.items()):
                benchmark = benchmark_entry(model, benchmarks[slug], effort, unmetered)
                if benchmark is not None:
                    snapshot["benchmarks"].append(benchmark)
        snapshot["models"].append(entry)

    if not snapshot["benchmarks"]:
        raise ValueError(
            "No comparable benchmark results were found; check the API data and model matches"
        )
    validate_snapshot(snapshot)
    return snapshot


def write_snapshot(path, snapshot):
    text = json.dumps(snapshot, ensure_ascii=False, allow_nan=False, indent=2) + "\n"
    path.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.NamedTemporaryFile(
        mode="w",
        encoding="utf-8",
        dir=path.parent,
        prefix=f".{path.name}.",
        delete=False,
    ) as temporary:
        temporary_path = Path(temporary.name)
        try:
            temporary.write(text)
            temporary.close()
            if path.exists():
                temporary_path.chmod(path.stat().st_mode & 0o777)
            temporary_path.replace(path)
        finally:
            temporary_path.unlink(missing_ok=True)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", type=Path, default=ROOT / "data" / "snapshot.json")
    parser.add_argument(
        "--matches", type=Path, default=ROOT / "data" / "model-matches.json"
    )
    parser.add_argument(
        "--dry-run",
        action="store_true",
        help="fetch, join and validate without writing",
    )
    args = parser.parse_args()
    try:
        opencode_key = required_key("OPENCODE_API_KEY")
        analysis_key = required_key("ARTIFICIAL_ANALYSIS_API_KEY")
        reviewed = json.loads(args.matches.read_text(encoding="utf-8"))
        catalog = get_json(
            "OpenCode Go", OPENCODE_URL, {"Authorization": f"Bearer {opencode_key}"}
        )["data"]
        version, benchmarks = fetch_benchmarks(analysis_key)
        snapshot = build_snapshot(
            catalog, version, benchmarks, reviewed, datetime.now(UTC).date().isoformat()
        )
        if not args.dry_run:
            write_snapshot(args.output, snapshot)
    except (OSError, KeyError, TypeError, ValueError, AttributeError) as error:
        parser.exit(1, f"Snapshot refresh failed: {error}\n")

    action = "Validated without writing" if args.dry_run else f"Updated {args.output}"
    matched = {benchmark["model_id"] for benchmark in snapshot["benchmarks"]}
    unmatched = [
        model["id"]
        for model in snapshot["models"]
        if model["type"] == "chat" and model["id"] not in matched
    ]
    print(
        f"{action}. Index v{version}; {len(catalog)} catalog entries, "
        f"{len(snapshot['benchmarks'])} benchmark configurations across {len(matched)} models."
    )
    if unmatched:
        print("Chat models without a comparable benchmark: " + ", ".join(unmatched))


if __name__ == "__main__":
    main()
