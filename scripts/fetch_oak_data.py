#!/usr/bin/env python3
"""Fetch Oak National Academy curriculum data and write static JSON.

This script talks to the Oak Curriculum API and produces the flat JSON
files that the static GitHub Pages front-end reads:

    data/subjects.json          -> subject/key-stage metadata for the dropdowns
    data/<subject>.json         -> full unit data (prior knowledge, threads, lessons)
    data/<subject>-details.json -> per-unit lesson keywords + misconceptions
    data/last_updated.json      -> sync timestamp + counts for the footer badge

The lightweight ``<subject>.json`` sequence file keeps the initial page load
fast. The companion ``<subject>-details.json`` file holds the lesson-level
vocabulary and misconceptions pulled from
``GET /api/v1/lessons/{lesson}/summary`` and is lazy-loaded by the front end
only when a teacher taps a unit.

The API key is read from the ``OAK_API_KEY`` environment variable (a GitHub
Secret in CI) and is only ever sent as an ``Authorization: Bearer`` header - it
is never written to disk or embedded in any generated file.

Usage
-----
    export OAK_API_KEY=your_key_here          # or put it in a local .env file
    python scripts/fetch_oak_data.py
    python scripts/fetch_oak_data.py --subjects computing,maths,science
    python scripts/fetch_oak_data.py --subjects all
    python scripts/fetch_oak_data.py --subjects computing maths --key-stages ks1 ks2
    python scripts/fetch_oak_data.py --output-dir data --delay 0.25

Craft a subject list with ``--subjects`` (comma- or space-separated slugs, or
``all`` to fetch every subject the API exposes). Edit ``DEFAULT_SUBJECTS`` below
to change what runs by default.
"""

from __future__ import annotations

import argparse
import json
import os
import sys
import time
from datetime import datetime, timezone
from pathlib import Path

import requests

# python-dotenv is optional: when running locally it lets you keep the key in a
# .env file (which is git-ignored). In CI the key comes straight from the env.
try:
    from dotenv import load_dotenv

    load_dotenv()
except ImportError:  # pragma: no cover - optional dependency
    pass


# --------------------------------------------------------------------------- #
# Configuration - edit these defaults or use the CLI flags to change them.
# --------------------------------------------------------------------------- #

API_BASE_URL = "https://open-api.thenational.academy/api/v0"

# Lesson summaries (keywords + misconceptions) are documented under v1; the
# endpoint is byte-for-byte the same as v0 but we follow the version the data
# contract is documented for.
LESSON_SUMMARY_BASE_URL = "https://open-api.thenational.academy/api/v1"

# Default target curriculum - a core set of subjects. Override with
# ``--subjects`` (comma-separated slugs, space-separated slugs, or ``all``) to
# pull in others such as "history" or "geography".
DEFAULT_SUBJECTS = ["computing", "maths", "science", "english", "design-technology"]
DEFAULT_KEY_STAGES = ["ks1", "ks2", "ks3", "ks4"]

# Rate-limit friendliness: pause between every API call and retry transient
# failures with bounded exponential backoff (2s, 4s, 8s, …). A numeric
# ``Retry-After`` header always wins; both are capped so a run can't hang.
REQUEST_DELAY_SECONDS = 0.25
MAX_RETRIES = 4
RETRY_BACKOFF_SECONDS = 2.0
MAX_BACKOFF_SECONDS = 60.0
REQUEST_TIMEOUT_SECONDS = 30

DEFAULT_OUTPUT_DIR = "data"

KEY_STAGE_TITLES = {
    "eyfs": "Early Years Foundation Stage",
    "ks1": "Key Stage 1",
    "ks2": "Key Stage 2",
    "ks3": "Key Stage 3",
    "ks4": "Key Stage 4",
}

# Oak organises primary/secondary sequences into year groups. Used to annotate
# thread members (which may live outside the subject we fetched) with a key
# stage when we can infer it.
YEAR_NUMBER_TO_KEY_STAGE = {
    1: "ks1",
    2: "ks1",
    3: "ks2",
    4: "ks2",
    5: "ks2",
    6: "ks2",
    7: "ks3",
    8: "ks3",
    9: "ks3",
    10: "ks4",
    11: "ks4",
}


def utc_now_iso() -> str:
    """Return the current UTC time as an ISO-8601 string ending in ``Z``."""
    return (
        datetime.now(timezone.utc)
        .replace(microsecond=0)
        .isoformat()
        .replace("+00:00", "Z")
    )


def retry_wait_seconds(attempt: int, retry_after: str | None = None) -> float:
    """Seconds to wait before retry number ``attempt`` (1-based).

    A numeric ``Retry-After`` header (as sent with HTTP 429) takes priority;
    otherwise we fall back to bounded exponential backoff. Anything capped at
    ``MAX_BACKOFF_SECONDS`` so a throttled run can't hang indefinitely.
    """
    if retry_after:
        try:
            return min(max(float(retry_after), 0.0), MAX_BACKOFF_SECONDS)
        except (TypeError, ValueError):
            # Non-numeric (e.g. an HTTP-date) - fall back to backoff.
            pass
    return min(RETRY_BACKOFF_SECONDS * (2 ** (attempt - 1)), MAX_BACKOFF_SECONDS)


class OakClient:
    """Thin authenticated wrapper around the Oak Curriculum API."""

    def __init__(self, api_key: str, base_url: str = API_BASE_URL, delay: float = REQUEST_DELAY_SECONDS):
        api_key = (api_key or "").strip()
        if not api_key:
            raise ValueError("OAK_API_KEY is empty; set it in the environment or a local .env file.")
        self.base_url = base_url.rstrip("/")
        self.delay = max(0.0, delay)
        self._last_call_at = 0.0
        self.session = requests.Session()
        self.session.headers.update(
            {
                "Authorization": f"Bearer {api_key}",
                "Accept": "application/json",
                "User-Agent": "oak-prior-knowledge-fetcher/1.0",
            }
        )

    def _throttle(self) -> None:
        """Sleep so that consecutive requests are at least ``delay`` apart."""
        elapsed = time.monotonic() - self._last_call_at
        if elapsed < self.delay:
            time.sleep(self.delay - elapsed)
        self._last_call_at = time.monotonic()

    def get(self, path: str, params: dict | None = None, base_url: str | None = None):
        """GET ``path`` and return decoded JSON, or ``None`` when unavailable.

        ``base_url`` optionally overrides the client's base URL for a single
        call (used to hit the v1 lesson-summary endpoint while the rest of the
        sync stays on v0). Throttling and retries are shared across both.

        Handles rate limits (HTTP 429, honouring ``Retry-After``) and transient
        server errors with bounded retries. A genuine 404 is treated as "no
        data" and returns ``None`` rather than raising.
        """
        base = (base_url or self.base_url).rstrip("/")
        url = f"{base}/{path.lstrip('/')}"
        last_error = "unknown error"

        for attempt in range(1, MAX_RETRIES + 1):
            self._throttle()
            try:
                response = self.session.get(url, params=params, timeout=REQUEST_TIMEOUT_SECONDS)
            except requests.exceptions.RequestException as exc:
                last_error = str(exc)
                wait = retry_wait_seconds(attempt)
                print(f"  ! network error on {path} ({exc}); retrying in {wait:.1f}s", file=sys.stderr)
                time.sleep(wait)
                continue

            if response.status_code == 404:
                print(f"  ! 404 for {path} (skipping)", file=sys.stderr)
                return None

            if response.status_code == 429 or response.status_code >= 500:
                wait = retry_wait_seconds(attempt, response.headers.get("Retry-After"))
                last_error = f"HTTP {response.status_code}"
                print(f"  ! {response.status_code} from {path}; retrying in {wait:.1f}s", file=sys.stderr)
                time.sleep(wait)
                continue

            if response.status_code >= 400:
                # e.g. 401/403 - not worth retrying, surfaces a clear message.
                print(
                    f"  ! HTTP {response.status_code} for {path}: {response.text[:200]}",
                    file=sys.stderr,
                )
                return None

            try:
                return response.json()
            except ValueError as exc:
                print(f"  ! invalid JSON from {path}: {exc}", file=sys.stderr)
                return None

        print(f"  ! giving up on {path} after {MAX_RETRIES} attempts ({last_error})", file=sys.stderr)
        return None


def write_json(path: Path, payload) -> None:
    """Write ``payload`` to ``path`` as minified UTF-8 JSON."""
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("w", encoding="utf-8") as handle:
        json.dump(payload, handle, separators=(",", ":"), ensure_ascii=False)


def annotate_thread_unit(unit: dict, unit_index: dict) -> dict:
    """Add key-stage/year context to a thread member where it is known."""
    slug = unit.get("unitSlug")
    meta = unit_index.get(slug, {})
    return {
        "slug": slug,
        "title": unit.get("unitTitle"),
        "keyStageSlug": meta.get("keyStageSlug"),
        "keyStageTitle": meta.get("keyStageTitle"),
        "yearTitle": meta.get("yearTitle"),
    }


def build_subject(
    client: OakClient,
    subject_slug: str,
    subject_meta: dict,
    requested_key_stages: list[str],
) -> dict:
    """Collect and structure all data for a single subject."""
    subject_title = subject_meta.get("subjectTitle") or subject_slug.replace("-", " ").title()
    available_key_stages = subject_meta.get("keyStages") or []
    ks_slug_to_title = {ks["keyStageSlug"]: ks["keyStageTitle"] for ks in available_key_stages}

    # Fall back to every key stage the subject offers if none of the requested
    # ones apply (e.g. a subject with no KS1 content).
    target_key_stages = [ks for ks in requested_key_stages if ks in ks_slug_to_title]
    if not target_key_stages:
        target_key_stages = list(ks_slug_to_title.keys())

    print(f"  key stages: {', '.join(target_key_stages) or 'none'}")

    # 1. Gather the unit listings (slug + year) for each key stage.
    unit_rows: list[dict] = []
    seen_slugs: set[str] = set()
    for ks_slug in target_key_stages:
        ks_title = ks_slug_to_title.get(ks_slug) or KEY_STAGE_TITLES.get(ks_slug, ks_slug.upper())
        groups = client.get(f"key-stages/{ks_slug}/subject/{subject_slug}/units") or []
        for group in groups:
            year_slug = group.get("yearSlug")
            year_title = group.get("yearTitle")
            for unit in group.get("units", []):
                slug = unit.get("unitSlug")
                if not slug or slug in seen_slugs:
                    continue
                seen_slugs.add(slug)
                unit_rows.append(
                    {
                        "slug": slug,
                        "keyStageSlug": ks_slug,
                        "keyStageTitle": ks_title,
                        "yearSlug": year_slug,
                        "yearTitle": year_title,
                    }
                )

    # Lightweight index used to annotate thread members with key stage/year.
    unit_index = {row["slug"]: row for row in unit_rows}

    # 2. Fetch the detailed summary for every unit (prior knowledge lives here).
    units: list[dict] = []
    for row in unit_rows:
        summary = client.get(f"units/{row['slug']}/summary")
        if not summary:
            continue

        year_title = row.get("yearTitle")
        if not year_title and summary.get("year") not in (None, ""):
            year_title = f"Year {summary['year']}"

        threads = [
            {"slug": t.get("slug"), "title": t.get("title"), "order": t.get("order")}
            for t in (summary.get("threads") or [])
        ]

        lessons = sorted(
            (
                {
                    "slug": lesson.get("lessonSlug"),
                    "title": lesson.get("lessonTitle"),
                    "order": lesson.get("lessonOrder"),
                    "state": lesson.get("state"),
                }
                for lesson in (summary.get("unitLessons") or [])
            ),
            key=lambda item: (item["order"] is None, item["order"]),
        )

        categories = [
            {"slug": c.get("categorySlug"), "title": c.get("categoryTitle")}
            for c in (summary.get("categories") or [])
        ]

        units.append(
            {
                "slug": row["slug"],
                "title": summary.get("unitTitle") or row["slug"],
                "keyStageSlug": row["keyStageSlug"],
                "keyStageTitle": row["keyStageTitle"],
                "yearSlug": summary.get("yearSlug") or row.get("yearSlug"),
                "yearTitle": year_title,
                "description": summary.get("description") or summary.get("notes") or "",
                "whyThisWhyNow": summary.get("whyThisWhyNow") or "",
                "priorKnowledge": list(summary.get("priorKnowledgeRequirements") or []),
                "nationalCurriculum": list(summary.get("nationalCurriculumContent") or []),
                "categories": categories,
                "threads": threads,
                "lessons": lessons,
                "threadProgression": [],
            }
        )

    # 3. Fetch the ordered unit list for every thread referenced by these units,
    #    so we can show what leads into a unit and what follows it.
    referenced_threads: dict[str, str] = {}
    for unit in units:
        for thread in unit["threads"]:
            if thread.get("slug"):
                referenced_threads[thread["slug"]] = thread.get("title") or thread["slug"]

    print(f"  fetching {len(referenced_threads)} thread(s) for progression...")
    thread_members: dict[str, list] = {}
    for thread_slug in referenced_threads:
        thread_members[thread_slug] = client.get(f"threads/{thread_slug}/units") or []

    for unit in units:
        progression = []
        for thread in unit["threads"]:
            thread_slug = thread.get("slug")
            if not thread_slug:
                continue
            members = thread_members.get(thread_slug, [])
            order = thread.get("order")

            # Prefer locating this unit by slug in the thread's ordered list;
            # fall back to the unit's own thread `order` value if it is missing.
            index = next(
                (i for i, member in enumerate(members) if member.get("unitSlug") == unit["slug"]),
                None,
            )
            if index is None and isinstance(order, int) and 1 <= order <= len(members):
                index = order - 1

            prior, following = [], []
            if index is not None:
                prior = members[:index]
                following = members[index + 1 :]

            progression.append(
                {
                    "threadSlug": thread_slug,
                    "threadTitle": referenced_threads.get(thread_slug, thread_slug),
                    "position": (index + 1) if index is not None else order,
                    "total": len(members),
                    "priorUnits": [annotate_thread_unit(m, unit_index) for m in prior],
                    "nextUnits": [annotate_thread_unit(m, unit_index) for m in following],
                }
            )
        unit["threadProgression"] = progression

    return {
        "subject": {"slug": subject_slug, "title": subject_title},
        "keyStages": [
            {"slug": ks["keyStageSlug"], "title": ks["keyStageTitle"]}
            for ks in available_key_stages
            if ks.get("keyStageSlug") in target_key_stages
        ],
        "threads": [
            {"slug": slug, "title": referenced_threads[slug]}
            for slug in sorted(referenced_threads, key=lambda s: referenced_threads[s])
        ],
        "unitCount": len(units),
        "units": sorted(
            units,
            key=lambda u: (
                u.get("keyStageSlug") or "",
                u.get("yearSlug") or "",
                u.get("title") or "",
            ),
        ),
    }


# --------------------------------------------------------------------------- #
# Lesson-level detail pass (vocabulary + misconceptions)
# --------------------------------------------------------------------------- #

def _clean_text(value) -> str:
    """Collapse whitespace in an API string; return "" for None/non-strings."""
    if value is None:
        return ""
    return " ".join(str(value).split())


def build_unit_details(client: OakClient, unit: dict) -> tuple[dict, int]:
    """Fetch every lesson summary of ``unit`` and aggregate its vocabulary.

    Returns ``(details, lesson_summary_count)`` where ``details`` holds the
    de-duplicated keywords and the misconception/response pairs collected
    across all of the unit's lessons. Missing or empty arrays are handled
    gracefully, so a unit with no published keyword data still yields a valid
    (empty) entry.
    """
    keywords: list[dict] = []
    seen_keywords: set[str] = set()
    misconceptions: list[dict] = []
    seen_misconceptions: set[str] = set()
    lesson_summary_count = 0

    for lesson in unit.get("lessons") or []:
        lesson_slug = lesson.get("slug")
        if not lesson_slug:
            continue
        # GET /api/v1/lessons/{lesson}/summary exposes the fields we want:
        #   lessonKeywords                  -> [{ keyword, description }]
        #   misconceptionsAndCommonMistakes -> [{ misconception, response }]
        summary = client.get(
            f"lessons/{lesson_slug}/summary",
            base_url=LESSON_SUMMARY_BASE_URL,
        )
        if not summary:
            continue
        lesson_summary_count += 1

        for entry in summary.get("lessonKeywords") or []:
            if not isinstance(entry, dict):
                continue
            keyword = _clean_text(entry.get("keyword"))
            if not keyword:
                continue
            key = keyword.casefold()
            if key in seen_keywords:
                continue
            seen_keywords.add(key)
            keywords.append(
                {"keyword": keyword, "description": _clean_text(entry.get("description"))}
            )

        for entry in summary.get("misconceptionsAndCommonMistakes") or []:
            if not isinstance(entry, dict):
                continue
            misconception = _clean_text(entry.get("misconception"))
            if not misconception:
                continue
            key = misconception.casefold()
            if key in seen_misconceptions:
                continue
            seen_misconceptions.add(key)
            misconceptions.append(
                {
                    "misconception": misconception,
                    "response": _clean_text(entry.get("response")),
                }
            )

    details = {
        "slug": unit.get("slug"),
        "title": unit.get("title"),
        "keywords": keywords,
        "misconceptions": misconceptions,
    }
    return details, lesson_summary_count


def build_subject_details(client: OakClient, subject_data: dict) -> dict:
    """Build the companion ``<subject>-details.json`` payload.

    Walks each unit's lessons, fetching ``/lessons/{lesson}/summary`` once per
    lesson. The existing client throttle keeps the request rate polite between
    calls and the retry logic handles 429/5xx, so no extra batching is needed.
    """
    units = subject_data.get("units") or []
    details_units: list[dict] = []
    total_lessons = 0

    for index, unit in enumerate(units, start=1):
        details, lesson_summary_count = build_unit_details(client, unit)
        total_lessons += lesson_summary_count
        details_units.append(details)
        print(
            f"    [{index}/{len(units)}] {unit.get('slug')}: "
            f"{len(details['keywords'])} keyword(s), "
            f"{len(details['misconceptions'])} misconception(s) "
            f"from {lesson_summary_count} lesson(s)"
        )

    return {
        "subject": subject_data.get("subject"),
        "keyStages": subject_data.get("keyStages"),
        "unitCount": len(details_units),
        "lessonSummaryCount": total_lessons,
        "units": details_units,
    }


def parse_subject_selection(values: list[str]) -> list[str]:
    """Normalise the ``--subjects`` values into an ordered list of slugs.

    Accepts a mix of comma-separated strings and space-separated tokens, so all
    of ``--subjects computing,maths``, ``--subjects computing maths`` and
    ``--subjects "computing, maths"`` behave the same. The special token
    ``all`` is preserved so the caller can expand it to every available subject.
    """
    tokens: list[str] = []
    for value in values:
        tokens.extend(part.strip().lower() for part in str(value).split(","))
    # De-duplicate while preserving order.
    return list(dict.fromkeys(token for token in tokens if token))


def parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="Fetch Oak National Academy curriculum data into static JSON.")
    parser.add_argument(
        "--subjects",
        nargs="+",
        default=DEFAULT_SUBJECTS,
        help=(
            "Subject slugs to fetch, comma- or space-separated, or 'all' to fetch "
            f"every available subject (default: {','.join(DEFAULT_SUBJECTS)})."
        ),
    )
    parser.add_argument(
        "--key-stages",
        nargs="+",
        default=DEFAULT_KEY_STAGES,
        help=f"Key stage slugs to fetch (default: {' '.join(DEFAULT_KEY_STAGES)}).",
    )
    parser.add_argument(
        "--output-dir",
        default=DEFAULT_OUTPUT_DIR,
        help=f"Directory to write JSON into (default: {DEFAULT_OUTPUT_DIR}).",
    )
    parser.add_argument(
        "--delay",
        type=float,
        default=REQUEST_DELAY_SECONDS,
        help=f"Seconds to wait between API calls (default: {REQUEST_DELAY_SECONDS}).",
    )
    parser.add_argument(
        "--skip-details",
        action="store_true",
        help=(
            "Skip the companion <subject>-details.json files. Avoids the extra "
            "per-lesson API calls, for a fast sequence-only sync."
        ),
    )
    return parser.parse_args(argv)


def main(argv: list[str] | None = None) -> int:
    args = parse_args(argv)
    output_dir = Path(args.output_dir)

    api_key = os.environ.get("OAK_API_KEY", "")
    if not api_key.strip():
        print(
            "ERROR: OAK_API_KEY is not set.\n"
            "  Locally:  export OAK_API_KEY=your_key_here  (or add it to a .env file)\n"
            "  In CI:    store it as a repository secret named OAK_API_KEY",
            file=sys.stderr,
        )
        return 1

    client = OakClient(api_key, delay=args.delay)
    generated_at = utc_now_iso()

    print("Fetching Oak curriculum metadata...")
    all_subjects = client.get("subjects") or []
    key_stages_meta = client.get("key-stages") or []
    ks_title_lookup = {ks.get("slug"): ks.get("title") for ks in key_stages_meta if ks.get("slug")}

    requested_subjects = parse_subject_selection(args.subjects)

    if "all" in requested_subjects:
        if not all_subjects:
            print("ERROR: could not retrieve the subject list to expand 'all'.", file=sys.stderr)
            return 1
        requested_subjects = list(dict.fromkeys(all_subjects))
        print(f"  '--subjects all' -> fetching all {len(requested_subjects)} available subject(s).")
    elif all_subjects:
        unknown = [s for s in requested_subjects if s not in all_subjects]
        if unknown:
            print(f"  ! unknown subject(s) ignored: {', '.join(unknown)}", file=sys.stderr)
        requested_subjects = [s for s in requested_subjects if s in all_subjects]

    if not requested_subjects:
        print("ERROR: no valid subjects to fetch.", file=sys.stderr)
        return 1

    subjects_summary = []
    unit_count_by_subject = {}

    for subject_slug in requested_subjects:
        print(f"Fetching subject: {subject_slug}")
        subject_meta = client.get(f"subjects/{subject_slug}")
        if not subject_meta:
            print(f"  ! could not load metadata for '{subject_slug}', skipping", file=sys.stderr)
            continue

        subject_data = build_subject(client, subject_slug, subject_meta, list(args.key_stages))
        subject_data["generatedAt"] = generated_at

        write_json(output_dir / f"{subject_slug}.json", subject_data)
        print(f"  wrote {output_dir / f'{subject_slug}.json'} ({subject_data['unitCount']} units)")

        # Companion file: lesson-level keywords + misconceptions, lazy-loaded
        # by the front end so the sequence file above stays small.
        if not args.skip_details:
            print(f"  fetching lesson keywords & misconceptions for {subject_slug}...")
            subject_details = build_subject_details(client, subject_data)
            subject_details["generatedAt"] = generated_at
            details_path = output_dir / f"{subject_slug}-details.json"
            write_json(details_path, subject_details)
            print(
                f"  wrote {details_path} "
                f"({subject_details['unitCount']} units, "
                f"{subject_details['lessonSummaryCount']} lesson summaries)"
            )

        subjects_summary.append(
            {
                "slug": subject_slug,
                "title": subject_data["subject"]["title"],
                "unitCount": subject_data["unitCount"],
                "keyStages": [
                    {
                        "slug": ks["slug"],
                        "title": ks["title"] or ks_title_lookup.get(ks["slug"], ks["slug"].upper()),
                    }
                    for ks in subject_data["keyStages"]
                ],
            }
        )
        unit_count_by_subject[subject_slug] = subject_data["unitCount"]

    if not subjects_summary:
        print("ERROR: no subject data was produced.", file=sys.stderr)
        return 1

    subjects_payload = {
        "generatedAt": generated_at,
        "keyStages": [
            {"slug": ks.get("slug"), "title": ks.get("title")} for ks in key_stages_meta if ks.get("slug")
        ],
        "subjects": sorted(subjects_summary, key=lambda s: s["title"]),
    }
    write_json(output_dir / "subjects.json", subjects_payload)

    last_updated_payload = {
        "lastUpdated": generated_at,
        "source": "Oak National Academy Curriculum API v0",
        "subjects": [s["slug"] for s in subjects_payload["subjects"]],
        "unitCount": sum(unit_count_by_subject.values()),
        "unitCountBySubject": unit_count_by_subject,
    }
    write_json(output_dir / "last_updated.json", last_updated_payload)

    print(
        f"\nDone. {len(subjects_summary)} subject file(s), "
        f"{last_updated_payload['unitCount']} unit(s) total written to '{output_dir}/'."
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
