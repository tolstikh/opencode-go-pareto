"""Refresh the dashboard snapshot from the OpenCode Go and Artificial Analysis APIs."""

import argparse
import json
import math
import os
import re
import tempfile
from datetime import UTC, date, datetime
from pathlib import Path
from urllib.error import HTTPError, URLError
from urllib.parse import urlencode
from urllib.request import HTTPRedirectHandler, Request, build_opener

from generate import PLANS, ROOT, is_finite_number, validate_snapshot

OPENCODE_URL = "https://opencode.ai/inference/go/v1/models"
ARTIFICIAL_ANALYSIS_URL = "https://artificialanalysis.ai/api/v2/language/models/free"
# Reviewed exceptions stay valid when only catalog metadata dates change.
IDENTITY_FIELDS = ("canonical_id",)
EFFORT_SUFFIX = re.compile(
    r" \((Non-reasoning|None|Minimal|Low|Medium|High|Xhigh|Max)\)$", re.IGNORECASE
)
ACCESS_TIER = {"contributor", "free"}
CREATOR_ALIASES = {
    "meituan": "longcat",
    "moonshotai": "kimi",
    "xai": "spacexai",
    "zhipuai": "z-ai",
}
AUTO_MATCH_THRESHOLD = 0.72
AUTO_MATCH_MARGIN = 0.05
MAX_AUTO_RELEASE_DAYS = 90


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


def strip_access_tier(name):
    words = name.split()
    while words and words[-1].casefold() in ACCESS_TIER:
        words.pop()
    return " ".join(words)


def is_parameter_token(token):
    return re.fullmatch(r"a?[0-9]+[bm]", token) is not None


def is_date_token(token):
    return (
        re.fullmatch(r"(?:0[1-9]|1[0-2])(?:0[1-9]|[12][0-9]|3[01])", token) is not None
    )


def slug_relation(reference, candidate):
    """Score whether an AA slug describes the same model as a Go model slug."""
    if not reference or not candidate:
        return 0.0
    if reference == candidate:
        return 1.0
    reference_tokens = reference.split("-")
    candidate_tokens = candidate.split("-")
    if (
        len(candidate_tokens) > len(reference_tokens)
        and candidate_tokens[: len(reference_tokens)] == reference_tokens
    ):
        extra = candidate_tokens[len(reference_tokens) :]
        if len(extra) == 1 and is_date_token(extra[0]):
            return 0.9
        if all(is_parameter_token(token) for token in extra):
            return 0.9
        return 0.0
    if (
        len(reference_tokens) > len(candidate_tokens)
        and reference_tokens[: len(candidate_tokens)] == candidate_tokens
    ):
        missing = reference_tokens[len(candidate_tokens) :]
        if len(missing) == 1 and is_date_token(missing[0]):
            return 0.65
        if all(is_parameter_token(token) for token in missing):
            return 0.84
    return 0.0


def model_references(model):
    canonical_id = model.get("canonical_id") or ""
    owner, separator, canonical_name = canonical_id.partition("/")
    references = {slugify(strip_access_tier(model["name"]))}
    if separator:
        owner = slugify(owner)
        references.add(slugify(canonical_name))
    else:
        owner = ""
    references.discard("")
    return owner, references


def benchmark_groups(benchmarks):
    groups = {}
    for slug, benchmark in benchmarks.items():
        base_name, effort = split_effort(benchmark["name"])
        creator = slugify(benchmark["model_creator"]["name"])
        base_slug = slugify(base_name)
        release_date = benchmark.get("release_date")
        group = groups.setdefault(
            (creator, base_slug, release_date),
            {
                "creator": creator,
                "release_date": release_date,
                "benchmarks": [],
                "candidate_slugs": set(),
            },
        )
        group["benchmarks"].append((slug, benchmark))
        group["candidate_slugs"].add(base_slug)
        if effort is None:
            group["candidate_slugs"].add(slug)
    for group in groups.values():
        creator_prefixes = {
            group["creator"],
            CREATOR_ALIASES.get(group["creator"], group["creator"]),
        }
        candidate_slugs = set(group["candidate_slugs"])
        for candidate in group["candidate_slugs"]:
            for prefix in creator_prefixes:
                if prefix and candidate.startswith(prefix + "-"):
                    candidate_slugs.add(candidate[len(prefix) + 1 :])
        group["candidate_slugs"] = candidate_slugs
    return groups


def release_similarity(model, release_date):
    best_score, best_delta = 0.0, None
    for value in (model.get("release_date"), model.get("last_updated")):
        if not value:
            continue
        try:
            delta = abs(
                (date.fromisoformat(release_date) - date.fromisoformat(value)).days
            )
        except (TypeError, ValueError):
            continue
        score = math.exp(-delta / 30)
        if score > best_score:
            best_score, best_delta = score, delta
    return best_score, best_delta


def price_similarity(model, group):
    text = model.get("cost", {}).get("text", {})
    model_input = text.get("input", {}).get("price")
    model_output = text.get("output", {}).get("price")
    best = 0.0
    for _, benchmark in group["benchmarks"]:
        pricing = benchmark.get("pricing") or {}
        analysis_input = pricing.get("price_1m_input_tokens")
        analysis_output = pricing.get("price_1m_output_tokens")
        if all(
            is_finite_number(value) and value > 0
            for value in (model_input, model_output, analysis_input, analysis_output)
        ):
            score = (
                math.exp(-abs(math.log(model_input / analysis_input)))
                + math.exp(-abs(math.log(model_output / analysis_output)))
            ) / 2
        else:
            score = 0.5
        best = max(best, score)
    return best


def score_benchmark_group(model, group):
    owner, references = model_references(model)
    if not owner or group["creator"] not in {
        owner,
        CREATOR_ALIASES.get(owner, owner),
    }:
        return None
    name_score = max(
        (
            slug_relation(reference, candidate)
            for reference in references
            for candidate in group["candidate_slugs"]
        ),
        default=0.0,
    )
    if not name_score:
        return None
    date_score, date_delta = release_similarity(model, group["release_date"])
    if date_delta is None or date_delta > MAX_AUTO_RELEASE_DAYS:
        return None
    return 0.62 * name_score + 0.23 * date_score + 0.15 * price_similarity(model, group)


def resolve_effort(model, published_effort):
    """Return whether the configuration is identifiable and its effort label."""
    reasoning = model.get("capabilities", {}).get("reasoning", {})
    if published_effort is not None:
        return bool(supported_effort(model, published_effort)), published_effort
    default = reasoning.get("default") or {}
    if default.get("type") == "effort":
        effort = default.get("value")
        if effort and supported_effort(model, effort):
            return True, effort
    modes = reasoning.get("effort") or []
    configurable = reasoning.get("toggle") or "budget" in reasoning
    if len(modes) == 1 and not configurable and supported_effort(model, modes[0]):
        return True, modes[0]
    return not (modes or configurable), None


def automatic_matches(model, benchmarks):
    owner, _ = model_references(model)
    if not owner:
        return
    scored = []
    for key, group in benchmark_groups(benchmarks).items():
        score = score_benchmark_group(model, group)
        if score is not None:
            scored.append((score, key, group))
    if not scored:
        return
    scored.sort(key=lambda item: item[0], reverse=True)
    best_score, _, best_group = scored[0]
    if best_score < AUTO_MATCH_THRESHOLD:
        return
    if len(scored) > 1 and best_score - scored[1][0] < AUTO_MATCH_MARGIN:
        return
    for slug, benchmark in sorted(best_group["benchmarks"]):
        _, published_effort = split_effort(benchmark["name"])
        resolved, effort = resolve_effort(model, published_effort)
        if resolved:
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
    return matches or dict(automatic_matches(model, benchmarks))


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
        training = go.get("training")
        zdr = go.get("zdr")
        if type(training) is not bool or type(zdr) is not bool:
            raise ValueError(f"Expected training and zdr booleans for {model['id']}")
        unmetered = usage is None
        entry = {
            "id": model["id"],
            "name": model["name"],
            "type": model["type"],
            "training": training,
            "zdr": zdr,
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
