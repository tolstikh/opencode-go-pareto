"""Download and cache the OpenCode Go and Artificial Analysis API responses."""

import argparse
import json
import os
import tempfile
import time
from datetime import UTC, datetime
from pathlib import Path
from urllib.error import HTTPError
from urllib.parse import urlencode
from urllib.request import HTTPRedirectHandler, Request, build_opener

from generate import ROOT, is_finite_number

OPENCODE_URL = "https://opencode.ai/inference/go/v1/models"
ARTIFICIAL_ANALYSIS_URL = "https://artificialanalysis.ai/api/v2/language/models/free"
MAX_PAGES = 200
MAX_RESPONSE_BYTES = 32 * 1024 * 1024
HTTP_ATTEMPTS = 4
MAX_RETRY_SECONDS = 30


class NoRedirects(HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        # The documented URLs are fixed. Never forward a credential to a redirect target.
        return None


def retry_delay(error, attempt):
    value = None
    if isinstance(error, HTTPError) and error.headers:
        value = error.headers.get("Retry-After")
    try:
        delay = float(value)
    except (TypeError, ValueError):
        delay = 2.0**attempt
    return min(max(delay, 0.5), MAX_RETRY_SECONDS)


def get_json(provider, url, headers):
    request = Request(
        url,
        headers={
            "Accept": "application/json",
            "User-Agent": "OpenCodeGoPareto/0.1",
            **headers,
        },
    )
    opener = build_opener(NoRedirects())
    for attempt in range(HTTP_ATTEMPTS):
        try:
            with opener.open(request, timeout=30) as response:
                body = response.read(MAX_RESPONSE_BYTES + 1)
                if len(body) > MAX_RESPONSE_BYTES:
                    raise ValueError(f"{provider} returned an oversized response")
                try:
                    return json.loads(body)
                except (UnicodeError, json.JSONDecodeError):
                    raise ValueError(f"{provider} returned invalid JSON") from None
        except HTTPError as error:
            if error.code in {429, 500, 502, 503, 504} and attempt + 1 < HTTP_ATTEMPTS:
                time.sleep(retry_delay(error, attempt))
                continue
            raise ValueError(f"{provider} returned HTTP {error.code}") from None
        except OSError:
            if attempt + 1 < HTTP_ATTEMPTS:
                time.sleep(retry_delay(None, attempt))
                continue
            raise ValueError(f"Could not reach {provider}") from None
    raise ValueError(f"Could not reach {provider}")


def required_key(name):
    value = os.environ.get(name, "").strip()
    if not value:
        raise ValueError(f"Set {name} in the environment before downloading")
    if not value.isascii() or any(
        character.isspace() or ord(character) < 33 for character in value
    ):
        raise ValueError(f"{name} is not a valid HTTP header value")
    return value


def fetch_catalog(key):
    response = get_json("OpenCode Go", OPENCODE_URL, {"Authorization": f"Bearer {key}"})
    if not isinstance(response, dict):
        raise TypeError("OpenCode Go returned a non-object response")
    catalog = response.get("data")
    if not isinstance(catalog, list):
        raise TypeError("OpenCode Go returned an invalid model catalog")
    if not catalog:
        raise ValueError("OpenCode Go returned an empty model catalog")
    return catalog


def fetch_benchmarks(key):
    models = {}
    page = 1
    version = total_pages = None
    while True:
        if page > MAX_PAGES:
            raise ValueError(
                f"Artificial Analysis reported more than {MAX_PAGES} pages; retry"
            )
        query = urlencode({"page": page})
        response = get_json(
            "Artificial Analysis",
            f"{ARTIFICIAL_ANALYSIS_URL}?{query}",
            {"x-api-key": key},
        )
        if not isinstance(response, dict):
            raise TypeError("Artificial Analysis returned a non-object response")
        pagination = response.get("pagination")
        if not isinstance(pagination, dict):
            raise TypeError("Artificial Analysis response is missing pagination")
        data = response.get("data")
        if not isinstance(data, list):
            raise TypeError("Artificial Analysis response is missing data")
        if page == 1:
            total_pages = pagination.get("total_pages")
            version = response.get("intelligence_index_version")
            if type(total_pages) is int and total_pages > MAX_PAGES:
                raise ValueError(
                    f"Artificial Analysis reported {total_pages} pages; "
                    f"the limit is {MAX_PAGES}"
                )
        if (
            type(total_pages) is not int
            or total_pages < page
            or pagination.get("page") != page
            or pagination.get("total_pages") != total_pages
            or pagination.get("has_more") != (page < total_pages)
            or response.get("intelligence_index_version") != version
            or not data
        ):
            raise ValueError(
                "Artificial Analysis pagination or index version changed during download; retry"
            )
        for model in data:
            if not isinstance(model, dict):
                raise TypeError("Artificial Analysis returned an invalid model entry")
            slug = model.get("slug")
            if not isinstance(slug, str) or not slug:
                raise ValueError("Artificial Analysis returned a model without a slug")
            if slug in models:
                raise ValueError(
                    f"Artificial Analysis repeated {slug} across pages; retry"
                )
            models[slug] = model
        if not pagination.get("has_more"):
            break
        page += 1

    if not is_finite_number(version) or version <= 0:
        raise ValueError(
            "Artificial Analysis did not report an Intelligence Index version"
        )
    version_string = str(version)
    return version_string if "." in version_string else version_string + ".0", models


def write_json(path, data):
    text = json.dumps(data, ensure_ascii=False, allow_nan=False, indent=2) + "\n"
    path.parent.mkdir(parents=True, exist_ok=True)
    descriptor, temporary_name = tempfile.mkstemp(
        dir=path.parent,
        prefix=f".{path.name}.",
    )
    temporary_path = Path(temporary_name)
    try:
        with os.fdopen(descriptor, "w", encoding="utf-8") as temporary:
            temporary.write(text)
        temporary_path.chmod(0o644)
        os.replace(temporary_path, path)
    finally:
        temporary_path.unlink(missing_ok=True)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--output",
        type=Path,
        help="cache file path (default: cache/api-<UTC timestamp>.json)",
    )
    parser.add_argument(
        "--force",
        action="store_true",
        help="overwrite an existing cache file",
    )
    args = parser.parse_args()

    now = datetime.now(UTC)
    output = args.output or ROOT / "cache" / f"api-{now:%Y%m%dT%H%M%SZ}.json"
    try:
        if output.exists() and not args.force:
            raise ValueError(f"{output} already exists; use --force to overwrite")
        opencode_key = required_key("OPENCODE_API_KEY")
        analysis_key = required_key("ARTIFICIAL_ANALYSIS_API_KEY")
        catalog = fetch_catalog(opencode_key)
        version, benchmarks = fetch_benchmarks(analysis_key)
        cache = {
            "downloaded_at": now.isoformat(timespec="seconds").replace("+00:00", "Z"),
            "as_of": now.date().isoformat(),
            "opencode": {"url": OPENCODE_URL, "data": catalog},
            "artificial_analysis": {
                "url": ARTIFICIAL_ANALYSIS_URL,
                "version": version,
                "models": benchmarks,
            },
        }
        write_json(output, cache)
    except (OSError, KeyError, TypeError, ValueError, AttributeError) as error:
        parser.exit(1, f"API download failed: {error}\n")

    try:
        shown_output = output.relative_to(ROOT)
    except ValueError:
        shown_output = output
    print(
        f"Cached {len(catalog)} OpenCode Go models and "
        f"{len(benchmarks)} Artificial Analysis benchmarks (index v{version}) "
        f"to {shown_output}."
    )


if __name__ == "__main__":
    main()
