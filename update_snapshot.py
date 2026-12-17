"""Build the dashboard snapshot from cached OpenCode Go and Artificial Analysis data."""

import argparse
import json
import math
import os
import re
import tempfile
from dataclasses import dataclass, field
from datetime import date, datetime
from pathlib import Path

from generate import PLANS, ROOT, is_finite_number, validate_snapshot

ACCESS_TIER = {"contributor", "free"}
EFFORT_SUFFIX = re.compile(
    r" \((Non-reasoning|None|Minimal|Low|Medium|High|Xhigh|Max|Reasoning|Thinking)\)$",
    re.IGNORECASE,
)
CONFIGURATION_ONLY_EFFORTS = {"reasoning", "thinking"}
EFFORT_VALUES = {"none", "minimal", "low", "medium", "high", "xhigh", "max"}
CREATOR_CANONICAL = {
    "alibaba": "alibaba",
    "alibaba-cloud": "alibaba",
    "google": "google",
    "google-deepmind": "google",
    "deepmind": "google",
    "kimi": "kimi",
    "minimax": "minimax",
    "mini-max": "minimax",
    "minimax-ai": "minimax",
    "meta": "meta",
    "meta-ai": "meta",
    "moonshot": "kimi",
    "moonshot-ai": "kimi",
    "moonshotai": "kimi",
    "longcat": "longcat",
    "meituan": "longcat",
    "openai": "openai",
    "open-ai": "openai",
    "spacexai": "xai",
    "xai": "xai",
    "x-ai": "xai",
    "z-ai": "z-ai",
    "zhipu": "z-ai",
    "zhipuai": "z-ai",
}
CREATOR_SUFFIX = re.compile(r"-(?:labs|research|inc|corp|corporation|cloud)$")
CREATOR_PREFIXES = tuple(
    sorted(
        set(CREATOR_CANONICAL) | set(CREATOR_CANONICAL.values()), key=len, reverse=True
    )
)
SLUG_PATTERN = re.compile(r"[a-z0-9]+(?:-[a-z0-9]+)*")
DATE_TOKEN = re.compile(
    r"(?:(?:19|20)\d{2}|\d{2})?(?:0[1-9]|1[0-2])(?:0[1-9]|[12]\d|3[01])"
)
PARAMETER_SUFFIX = re.compile(r"(?:a?\d+(?:-\d+)?[bm])(?:-(?:a?\d+(?:-\d+)?[bm]))*")
AUTO_MATCH_MARGIN = 0.05
MAX_AUTO_RELEASE_DAYS = 90
MIN_NAME_SCORE = 0.65
STRONG_NAME_SCORE = 0.84
STATUS_LABELS = {
    "no_owner": "Models with no usable creator or canonical ID",
    "no_candidate": "Chat models without a matching Artificial Analysis model",
    "date_mismatch": "Chat models rejected by release date",
    "ambiguous": "Chat models with ambiguous Artificial Analysis candidates",
    "effort_unresolved": "Chat models with unresolved reasoning effort",
    "reviewed_no_match": "Chat models excluded by a reviewed override",
}


@dataclass(frozen=True)
class BenchmarkEdition:
    release: date | None
    entries: tuple[tuple[str, dict], ...]


@dataclass(frozen=True)
class BenchmarkFamily:
    creator: str
    key: str
    names: frozenset[str]
    editions: tuple[BenchmarkEdition, ...]


@dataclass(frozen=True)
class BenchmarkIndex:
    families: tuple[BenchmarkFamily, ...]


@dataclass(frozen=True)
class ModelIdentity:
    owner: str
    names: frozenset[str]


@dataclass
class MatchOutcome:
    matches: dict[str, str | None]
    source: str
    status: str
    detail: str = ""
    candidates: tuple[str, ...] = ()
    warnings: tuple[str, ...] = ()
    unusable: list[tuple[str, str]] = field(default_factory=list)


def slugify(value):
    return re.sub(r"[^a-z0-9]+", "-", value.lower()).strip("-")


def strip_access_tier(name):
    words = name.split()
    while words and words[-1].casefold() in ACCESS_TIER:
        words.pop()
    text = " ".join(words)
    parts = text.split("-")
    while len(parts) > 1 and parts[-1].casefold() in ACCESS_TIER:
        parts.pop()
    return "-".join(parts)


def normalize_version_token(token):
    match = re.fullmatch(r"v(\d+)", token)
    return match[1] if match else token


def normalize_slug(value):
    tokens = (
        normalize_version_token(token) for token in slugify(value).split("-") if token
    )
    return "-".join(tokens)


def normalize_name(value):
    return normalize_slug(strip_access_tier(str(value)))


def split_effort(name):
    match = EFFORT_SUFFIX.search(name)
    if not match:
        return name, None
    label = match[1].lower()
    base = name[: match.start()]
    if label == "non-reasoning":
        return base, "none"
    if label in CONFIGURATION_ONLY_EFFORTS:
        return base, None
    return base, label


def normalize_effort(value):
    if value is None:
        return None
    text = str(value).strip().lower().replace("_", "-")
    return "none" if text == "non-reasoning" else text


def supported_effort(model, effort):
    reasoning = model.get("capabilities", {}).get("reasoning", {})
    modes = reasoning.get("effort", [])
    if effort == "none":
        return (
            not reasoning.get("supported") or "none" in modes or reasoning.get("toggle")
        )
    return reasoning.get("supported") and (not modes or effort in modes)


def is_date_token(token):
    return DATE_TOKEN.fullmatch(token) is not None


def is_date_suffix(tokens):
    if not tokens:
        return False
    if len(tokens) == 1:
        return is_date_token(tokens[0])
    if len(tokens) == 2:
        month, day = tokens
        return bool(
            re.fullmatch(r"0[1-9]|1[0-2]", month)
            and re.fullmatch(r"0[1-9]|[12]\d|3[01]", day)
        )
    if len(tokens) == 3:
        year, month, day = tokens
        return bool(
            re.fullmatch(r"(?:19|20)\d{2}", year)
            and re.fullmatch(r"0[1-9]|1[0-2]", month)
            and re.fullmatch(r"0[1-9]|[12]\d|3[01]", day)
        )
    return False


def is_parameter_suffix(tokens):
    return bool(tokens) and PARAMETER_SUFFIX.fullmatch("-".join(tokens)) is not None


def strip_date_suffix(slug):
    tokens = slug.split("-")
    for size in (3, 2, 1):
        if len(tokens) > size and is_date_suffix(tokens[-size:]):
            return "-".join(tokens[:-size])
    return slug


def slug_relation(reference, candidate):
    """Score whether an AA slug describes the same model as a Go model slug."""
    reference = normalize_slug(reference) if reference else ""
    candidate = normalize_slug(candidate) if candidate else ""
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
        if is_date_suffix(extra) or is_parameter_suffix(extra):
            return 0.9
        return 0.0
    if (
        len(reference_tokens) > len(candidate_tokens)
        and reference_tokens[: len(candidate_tokens)] == candidate_tokens
    ):
        missing = reference_tokens[len(candidate_tokens) :]
        if is_date_suffix(missing):
            return 0.65
        if is_parameter_suffix(missing):
            return 0.84
    return 0.0


def canonical_creator(value):
    slug = slugify(value)
    stripped = CREATOR_SUFFIX.sub("", slug)
    if stripped:
        slug = stripped
    return CREATOR_CANONICAL.get(slug, slug)


def strip_creator_prefix(name, creator=""):
    for prefix in CREATOR_PREFIXES:
        if prefix and name.startswith(prefix + "-"):
            return name[len(prefix) + 1 :]
    if creator and name.startswith(creator + "-"):
        return name[len(creator) + 1 :]
    return name


def infer_owner(references):
    for reference in sorted(references, key=len, reverse=True):
        for prefix in CREATOR_PREFIXES:
            if reference == prefix or reference.startswith(prefix + "-"):
                return CREATOR_CANONICAL.get(prefix, prefix)
    return ""


def model_identity(model):
    canonical_id = model.get("canonical_id")
    canonical_id = canonical_id if isinstance(canonical_id, str) else ""
    owner, separator, canonical_name = canonical_id.partition("/")
    names = set()
    for value in (
        model.get("id"),
        model.get("name"),
        canonical_name if separator else "",
    ):
        if isinstance(value, str) and value.strip():
            names.add(normalize_name(value))
    names.discard("")
    owner = canonical_creator(owner) if separator and owner else infer_owner(names)
    return ModelIdentity(owner, frozenset(names))


def parse_date(value, context):
    if value is None or value == "":
        return None
    if isinstance(value, datetime):
        return value.date()
    if isinstance(value, date):
        return value
    if not isinstance(value, str):
        raise TypeError(f"{context}: expected an ISO date")
    try:
        return date.fromisoformat(value)
    except ValueError:
        raise ValueError(f"{context}: invalid ISO date {value!r}") from None


def build_index(benchmarks):
    buckets = {}
    for slug, benchmark in sorted(benchmarks.items()):
        context = f"Artificial Analysis benchmark {slug}"
        if not isinstance(benchmark, dict):
            raise TypeError(f"{context}: expected an object")
        if benchmark.get("slug") != slug:
            raise ValueError(f"{context}: slug does not match its key")
        name = benchmark.get("name")
        if not isinstance(name, str) or not name:
            raise ValueError(f"{context}: missing name")
        creator_data = benchmark.get("model_creator")
        if not isinstance(creator_data, dict):
            raise TypeError(f"{context}: model_creator must be an object")
        if not isinstance(creator_data.get("name"), str):
            raise TypeError(f"{context}: missing model_creator name")
        creator = canonical_creator(creator_data["name"])
        base_name, effort = split_effort(name)
        base_slug = normalize_name(base_name)
        if not base_slug:
            raise ValueError(f"{context}: model name normalizes to an empty slug")
        names = {base_slug}
        if effort is None:
            names.add(normalize_name(slug))
        expanded_names = set()
        for candidate in names:
            expanded_names.add(candidate)
            stripped = strip_creator_prefix(candidate, creator)
            if stripped:
                expanded_names.add(stripped)
        stripped_base = strip_creator_prefix(base_slug, creator)
        family_key = strip_date_suffix(stripped_base or base_slug)
        release = parse_date(benchmark.get("release_date"), f"{context} release_date")
        bucket = buckets.setdefault(
            (creator, family_key),
            {"names": set(), "editions": {}},
        )
        bucket["names"].update(expanded_names)
        bucket["editions"].setdefault(release, []).append((slug, benchmark))

    families = []
    for (creator, key), bucket in sorted(buckets.items()):
        editions = []
        for release in sorted(
            bucket["editions"], key=lambda value: (value is None, value or date.min)
        ):
            entries = tuple(
                sorted(bucket["editions"][release], key=lambda item: item[0])
            )
            editions.append(BenchmarkEdition(release, entries))
        families.append(
            BenchmarkFamily(creator, key, frozenset(bucket["names"]), tuple(editions))
        )
    return BenchmarkIndex(tuple(families))


def date_delta(primary, edition_date):
    if primary is None or edition_date is None:
        return None
    return abs((primary - edition_date).days)


def price_similarity(model, edition):
    text = model.get("cost", {}).get("text", {})
    model_input = text.get("input", {}).get("price")
    model_output = text.get("output", {}).get("price")
    best = 0.0
    observed = False
    for _, benchmark in edition.entries:
        pricing = benchmark.get("pricing") or {}
        analysis_input = pricing.get("price_1m_input_tokens")
        analysis_output = pricing.get("price_1m_output_tokens")
        observed = True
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
    return best if observed else 0.0


def model_dates(model, context):
    release = parse_date(model.get("release_date"), f"{context} release_date")
    updated = parse_date(model.get("last_updated"), f"{context} last_updated")
    return release, updated


def best_edition(model, family, context):
    release, updated = model_dates(model, context)
    best = None
    for edition in family.editions:
        delta = date_delta(release, edition.release)
        if delta is None:
            delta = date_delta(updated, edition.release)
        price = price_similarity(model, edition)
        key = (
            edition.release is None,
            delta is None,
            delta if delta is not None else 10**9,
            -price,
            edition.release or date.min,
        )
        if best is None or key < best[0]:
            best = (key, edition, delta)
    if best is None:
        return None, None, 0.0
    return best[1], best[2], -best[0][3]


def select_efforts(model, edition):
    candidates = []
    for slug, benchmark in edition.entries:
        _, published_effort = split_effort(benchmark["name"])
        resolved, effort = resolve_effort(model, published_effort)
        if resolved:
            candidates.append((published_effort is not None, slug, effort))
    candidates.sort(key=lambda item: (not item[0], item[1]))

    chosen = {}
    conflicts = []
    for _, slug, effort in candidates:
        if effort in chosen:
            conflicts.append(f"{slug} duplicates effort {effort!r}")
            continue
        chosen[effort] = slug
    return {slug: effort for effort, slug in chosen.items()}, conflicts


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


def automatic_match(model, index):
    identity = model_identity(model)
    if not identity.owner:
        return MatchOutcome(
            {},
            "none",
            "no_owner",
            "missing canonical ID or recognizable creator",
        )

    eligible = []
    weak_dates = []
    candidates = []
    for family in index.families:
        if family.creator != identity.owner:
            continue
        name_score = max(
            (
                slug_relation(reference, candidate)
                for reference in identity.names
                for candidate in family.names
            ),
            default=0.0,
        )
        if name_score < MIN_NAME_SCORE:
            continue
        edition, delta, price = best_edition(model, family, model["id"])
        if edition is None:
            continue
        candidate = f"{family.creator}/{family.key} ({name_score:.2f})"
        candidates.append(candidate)
        if name_score < STRONG_NAME_SCORE and (
            delta is None or delta > MAX_AUTO_RELEASE_DAYS
        ):
            weak_dates.append(
                f"{candidate} at {delta} days" if delta is not None else candidate
            )
            continue
        eligible.append((name_score, delta, price, family, edition, candidate))

    if not eligible:
        if weak_dates:
            return MatchOutcome(
                {},
                "none",
                "date_mismatch",
                "release date outside the automatic window: " + ", ".join(weak_dates),
                tuple(candidates),
            )
        return MatchOutcome(
            {},
            "none",
            "no_candidate",
            "no Artificial Analysis family matched the model name",
            tuple(candidates),
        )

    eligible.sort(
        key=lambda item: (
            -item[0],
            item[1] is None,
            item[1] if item[1] is not None else 10**9,
            -item[2],
            item[3].key,
        )
    )
    best_score, _, _, _, edition, _ = eligible[0]
    if len(eligible) > 1 and best_score - eligible[1][0] < AUTO_MATCH_MARGIN:
        return MatchOutcome(
            {},
            "none",
            "ambiguous",
            "several Artificial Analysis families match equally well",
            tuple(item[5] for item in eligible[:3]),
        )

    matches, conflicts = select_efforts(model, edition)
    if not matches:
        published = ", ".join(
            f"{slug}: {split_effort(benchmark['name'])[1]!r}"
            for slug, benchmark in edition.entries
        )
        return MatchOutcome(
            {},
            "none",
            "effort_unresolved",
            f"no supported effort configuration among {published}",
            tuple(candidates),
            tuple(conflicts),
        )
    return MatchOutcome(
        matches,
        "automatic",
        "matched",
        candidates=tuple(candidates),
        warnings=tuple(conflicts),
    )


def automatic_matches(model, benchmarks):
    outcome = automatic_match(model, build_index(benchmarks))
    yield from sorted(outcome.matches.items())


def reviewed_matches(model, benchmarks, reviewed):
    if not reviewed:
        return None, ()
    if not isinstance(reviewed, dict):
        return None, ("reviewed entry is not an object",)
    canonical_id = reviewed.get("canonical_id")
    model_canonical_id = model.get("canonical_id")
    if (
        not isinstance(canonical_id, str)
        or not canonical_id.strip()
        or canonical_id != model_canonical_id
    ):
        message = (
            f"reviewed canonical_id {canonical_id!r} does not match "
            f"{model_canonical_id!r}"
        )
        return None, (message,)
    expected = reviewed.get("benchmarks")
    if not isinstance(expected, dict):
        return None, ("reviewed benchmarks must be an object",)
    if not expected:
        return {}, ()

    warnings = []
    matches = {}
    for slug, configuration in sorted(expected.items()):
        if not isinstance(configuration, dict):
            warnings.append(f"{slug}: reviewed configuration is not an object")
            continue
        benchmark = benchmarks.get(slug)
        if benchmark is None:
            warnings.append(f"{slug}: no longer present in Artificial Analysis")
            continue
        release_date = configuration.get("release_date")
        if benchmark.get("release_date") != release_date:
            warnings.append(
                f"{slug}: release_date changed from {release_date!r} to "
                f"{benchmark.get('release_date')!r}"
            )
            continue
        effort = normalize_effort(configuration.get("effort"))
        if effort is not None and effort not in EFFORT_VALUES:
            warnings.append(f"{slug}: unsupported reviewed effort {effort!r}")
            continue
        _, published_effort = split_effort(benchmark["name"])
        if published_effort is not None and published_effort != effort:
            warnings.append(
                f"{slug}: published effort {published_effort!r} does not match "
                f"reviewed effort {effort!r}"
            )
            continue
        if effort is not None and not supported_effort(model, effort):
            warnings.append(f"{slug}: model does not support effort {effort!r}")
            continue
        matches[slug] = effort

    if not matches:
        return None, tuple(warnings)
    return matches, tuple(warnings)


def resolve_matches(model, index, benchmarks, reviewed):
    reviewed_result, warnings = reviewed_matches(model, benchmarks, reviewed)
    if reviewed_result is not None:
        if reviewed_result:
            return MatchOutcome(
                reviewed_result,
                "reviewed",
                "matched",
                warnings=warnings,
            )
        return MatchOutcome(
            {},
            "reviewed",
            "reviewed_no_match",
            "reviewed override lists no benchmarks",
            warnings=warnings,
        )
    outcome = automatic_match(model, index)
    if warnings:
        outcome.warnings = tuple(warnings) + outcome.warnings
    return outcome


def match_benchmarks(model, benchmarks, reviewed):
    return resolve_matches(model, build_index(benchmarks), benchmarks, reviewed).matches


def benchmark_entry(model, benchmark, effort, unmetered):
    slug = benchmark.get("slug")
    name = benchmark.get("name")
    creator = benchmark.get("model_creator")
    if not isinstance(name, str):
        raise TypeError(f"Benchmark {slug} has an invalid name")
    if not isinstance(creator, dict):
        raise TypeError(f"Benchmark {slug} has an invalid creator")
    color = creator.get("color")
    if not isinstance(color, str):
        raise TypeError(f"Benchmark {slug} is missing its creator color")

    evaluations = benchmark.get("evaluations")
    if not isinstance(evaluations, dict):
        raise TypeError(f"Benchmark {slug} is missing evaluations")
    score = evaluations.get("artificial_analysis_intelligence_index")
    costs = benchmark.get("artificial_analysis_intelligence_index_cost")
    if costs is not None and not isinstance(costs, dict):
        raise TypeError(f"Benchmark {slug} has invalid cost data")
    task_cost = (costs or {}).get("cost_per_task")
    if task_cost is not None and not isinstance(task_cost, dict):
        raise TypeError(f"Benchmark {slug} has invalid cost_per_task data")
    cost = (task_cost or {}).get("total_cost")

    if score is None:
        return None, "no Intelligence Index score"
    if not is_finite_number(score) or not 0 <= score <= 100:
        raise ValueError(f"Invalid Intelligence Index score for {slug}")
    if cost is not None and (not is_finite_number(cost) or cost < 0):
        raise ValueError(f"Invalid cost per task for {slug}")
    if not unmetered and (cost is None or cost <= 0):
        return None, "no cost per Intelligence Index task"
    return {
        "model_id": model["id"],
        "name": name,
        "slug": slug,
        "effort": effort,
        "score": score,
        "cost": cost,
        "color": color,
    }, None


def build_snapshot(catalog, version, benchmarks, reviewed, as_of, report=None):
    snapshot = {
        "as_of": as_of,
        "index_version": version,
        "models": [],
        "benchmarks": [],
    }
    if not catalog:
        raise ValueError("OpenCode Go returned an empty model catalog")
    index = build_index(benchmarks)
    outcomes = {}
    for model in sorted(catalog, key=lambda item: item["id"]):
        model_id = model["id"]
        go = model["go"]
        usage = go["monthly_usage"]
        training = go.get("training")
        zdr = go.get("zdr")
        if type(training) is not bool or type(zdr) is not bool:
            raise ValueError(f"Expected training and zdr booleans for {model_id}")
        unmetered = usage is None
        if unmetered:
            allowances = None
        else:
            if not isinstance(usage, dict):
                raise ValueError(f"Expected monthly usage for {model_id}")
            missing = [plan for plan in PLANS if plan not in usage]
            if missing:
                raise ValueError(
                    f"Missing allowances for {model_id}: {', '.join(missing)}"
                )
            allowances = {plan: usage[plan] for plan in PLANS}
        model_entry = {
            "id": model_id,
            "name": model["name"],
            "type": model["type"],
            "training": training,
            "zdr": zdr,
            "allowances": allowances,
        }
        if unmetered and go.get("limited_regions"):
            model_entry["note"] = "Availability varies by region."
        if model["type"] == "chat":
            outcome = resolve_matches(model, index, benchmarks, reviewed.get(model_id))
            outcomes[model_id] = outcome
            for slug, effort in sorted(outcome.matches.items()):
                benchmark = benchmarks.get(slug)
                if benchmark is None:
                    outcome.unusable.append((slug, "missing from Artificial Analysis"))
                    continue
                entry, reason = benchmark_entry(model, benchmark, effort, unmetered)
                if entry is None:
                    outcome.unusable.append((slug, reason))
                    continue
                snapshot["benchmarks"].append(entry)
        snapshot["models"].append(model_entry)

    if report is not None:
        report.clear()
        report["outcomes"] = outcomes
    if not snapshot["benchmarks"]:
        raise ValueError(
            "No comparable benchmark results were found; check the API data and model matches"
        )
    validate_snapshot(snapshot)
    return snapshot


def write_snapshot(path, snapshot):
    text = json.dumps(snapshot, ensure_ascii=False, allow_nan=False, indent=2) + "\n"
    path.parent.mkdir(parents=True, exist_ok=True)
    mode = path.stat().st_mode & 0o777 if path.exists() else 0o644
    descriptor, temporary_name = tempfile.mkstemp(
        dir=path.parent,
        prefix=f".{path.name}.",
    )
    temporary_path = Path(temporary_name)
    try:
        with os.fdopen(descriptor, "w", encoding="utf-8") as temporary:
            temporary.write(text)
        temporary_path.chmod(mode)
        os.replace(temporary_path, path)
    finally:
        temporary_path.unlink(missing_ok=True)


def load_reviewed(path):
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except json.JSONDecodeError as error:
        raise ValueError(f"{path}: invalid JSON: {error.msg}") from None
    if not isinstance(data, dict):
        raise TypeError(f"{path}: expected an object keyed by model ID")

    reviewed = {}
    for model_id, entry in data.items():
        context = f"{path}: {model_id}"
        if not isinstance(entry, dict):
            raise TypeError(f"{context}: expected an object")
        canonical_id = entry.get("canonical_id")
        if not isinstance(canonical_id, str):
            raise TypeError(f"{context}: canonical_id must be a string")
        if not canonical_id.strip():
            raise ValueError(f"{context}: canonical_id must not be empty")
        for field_name in ("release_date", "last_updated"):
            if field_name in entry:
                parse_date(entry[field_name], f"{context}.{field_name}")
        configurations = entry.get("benchmarks")
        if not isinstance(configurations, dict):
            raise TypeError(f"{context}: benchmarks must be an object")
        normalized = {}
        for slug, configuration in configurations.items():
            slug_context = f"{context}.{slug}"
            if not isinstance(slug, str):
                raise TypeError(f"{context}: benchmark slug must be a string")
            if not SLUG_PATTERN.fullmatch(slug):
                raise ValueError(f"{context}: invalid benchmark slug {slug!r}")
            if not isinstance(configuration, dict):
                raise TypeError(f"{slug_context}: expected an object")
            release_date = configuration.get("release_date")
            parse_date(release_date, f"{slug_context}.release_date")
            effort = normalize_effort(configuration.get("effort"))
            if effort is not None and effort not in EFFORT_VALUES:
                raise ValueError(f"{slug_context}: unsupported effort {effort!r}")
            normalized[slug] = {"release_date": release_date, "effort": effort}
        reviewed[model_id] = {
            "canonical_id": canonical_id.strip(),
            "benchmarks": normalized,
        }
    return reviewed


def latest_cache(directory=ROOT / "cache"):
    if not directory.is_dir():
        raise ValueError(
            f"No API cache directory at {directory}; run download_data.py first"
        )
    candidates = sorted(directory.glob("*.json"))
    if not candidates:
        raise ValueError(
            f"No API cache files in {directory}; run download_data.py first"
        )
    return max(candidates, key=lambda path: (path.stat().st_mtime, path.name))


def load_cache(path):
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except json.JSONDecodeError as error:
        raise ValueError(f"{path}: invalid JSON: {error.msg}") from None
    if not isinstance(data, dict):
        raise TypeError(f"{path}: expected a cache object")

    catalog_block = data.get("opencode")
    if not isinstance(catalog_block, dict):
        raise TypeError(f"{path}: missing opencode data")
    catalog = catalog_block.get("data")
    if not isinstance(catalog, list):
        raise TypeError(f"{path}: opencode data must contain a model list")

    analysis_block = data.get("artificial_analysis")
    if not isinstance(analysis_block, dict):
        raise TypeError(f"{path}: missing artificial_analysis data")
    version = analysis_block.get("version")
    if not isinstance(version, str) or not version:
        raise TypeError(f"{path}: artificial_analysis.version must be a string")
    benchmarks = analysis_block.get("models")
    if not isinstance(benchmarks, dict):
        raise TypeError(f"{path}: artificial_analysis.models must be an object")

    as_of = data.get("as_of")
    if not isinstance(as_of, str):
        downloaded_at = data.get("downloaded_at")
        if isinstance(downloaded_at, str) and len(downloaded_at) >= 10:
            as_of = downloaded_at[:10]
        else:
            raise TypeError(f"{path}: missing as_of date")
    parse_date(as_of, f"{path}: as_of")
    return catalog, version, benchmarks, as_of


def load_inputs(args):
    reviewed = load_reviewed(args.matches)
    cache_path = args.input or latest_cache()
    catalog, version, benchmarks, as_of = load_cache(cache_path)
    return catalog, version, benchmarks, reviewed, as_of, cache_path


def refresh(args):
    catalog, version, benchmarks, reviewed, as_of, cache_path = load_inputs(args)
    report = {}
    snapshot = build_snapshot(
        catalog,
        version,
        benchmarks,
        reviewed,
        as_of,
        report=report,
    )
    if not args.dry_run:
        write_snapshot(args.output, snapshot)
    return snapshot, version, report, len(catalog), cache_path


def report_issues(snapshot, report):
    outcomes = report.get("outcomes", {})
    matched = {benchmark["model_id"] for benchmark in snapshot["benchmarks"]}
    categories = {}
    warnings = []
    skipped = []
    for model in snapshot["models"]:
        if model["type"] != "chat":
            continue
        model_id = model["id"]
        outcome = outcomes.get(model_id)
        if outcome is None:
            continue
        warnings.extend(f"{model_id}: {warning}" for warning in outcome.warnings)
        for slug, reason in outcome.unusable:
            skipped.append(f"{model_id}/{slug}: {reason}")
        if model_id in matched:
            continue
        if outcome.matches:
            detail = ", ".join(f"{slug}: {reason}" for slug, reason in outcome.unusable)
            categories.setdefault("Matched but no usable benchmark data", []).append(
                f"{model_id} ({detail or outcome.detail})"
            )
        elif outcome.status != "matched":
            label = STATUS_LABELS.get(outcome.status, outcome.status)
            categories.setdefault(label, []).append(model_id)
    return categories, warnings, skipped


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--input",
        type=Path,
        help="API cache file (default: newest cache/*.json)",
    )
    parser.add_argument("--output", type=Path, default=ROOT / "data" / "snapshot.json")
    parser.add_argument(
        "--matches", type=Path, default=ROOT / "data" / "model-matches.json"
    )
    parser.add_argument(
        "--dry-run",
        action="store_true",
        help="read the cache, join and validate without writing",
    )
    args = parser.parse_args()
    try:
        snapshot, version, report, catalog_size, cache_path = refresh(args)
    except (OSError, KeyError, TypeError, ValueError, AttributeError) as error:
        parser.exit(1, f"Snapshot build failed: {error}\n")

    cache_label = (
        cache_path.relative_to(ROOT) if cache_path.is_relative_to(ROOT) else cache_path
    )
    action = "Validated without writing" if args.dry_run else f"Updated {args.output}"
    matched = {benchmark["model_id"] for benchmark in snapshot["benchmarks"]}
    print(
        f"{action}. Index v{version}; {catalog_size} catalog entries, "
        f"{len(snapshot['benchmarks'])} benchmark configurations across "
        f"{len(matched)} models."
    )
    print(f"Source cache: {cache_label}")
    categories, warnings, skipped = report_issues(snapshot, report)
    for label, model_ids in categories.items():
        print(f"{label}: " + ", ".join(model_ids))
    if skipped:
        print("Skipped benchmark configurations:")
        for item in skipped:
            print(f"  {item}")
    if warnings:
        print("Reviewed overrides needing attention:")
        for item in warnings:
            print(f"  {item}")


if __name__ == "__main__":
    main()
