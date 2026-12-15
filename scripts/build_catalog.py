#!/usr/bin/env python3
"""Merge partner curriculum catalogs into the generated Oak subject data.

This runs *after* ``scripts/fetch_oak_data.py``. It:

  1. Copies ``catalogs/providers.yaml`` to ``data/providers.json`` so the front
     end can render colour-coded provider badges and filter toggles.
  2. Reads the freshly generated ``data/computing.json`` and assigns every Oak
     unit a canonical ``theme`` (from ``catalogs/themes.yaml``).
  3. Merges in every partner unit declared in ``catalogs/*.yaml`` (all files
     except ``providers.yaml`` and ``themes.yaml``), organising them by Key Stage
     and Theme alongside the Oak units.
  4. Cross-links partner units to the Oak units that share the same
     ``(keyStageSlug, theme)`` pair via ``relatedOakUnitIds``.

Pedagogical rule (strict): **only Oak units may carry prior knowledge.** Oak
units get ``hasOakPriorKnowledge: true`` and keep their ``priorKnowledge``;
partner units are forced to ``hasOakPriorKnowledge: false`` and
``priorKnowledge: null``. No synthetic prior knowledge is ever invented for a
non-Oak unit - teachers inspect the linked Oak units for the statutory
prerequisites instead.

Usage
-----
    python scripts/build_catalog.py
    python scripts/build_catalog.py --catalogs-dir catalogs --data-dir data
    python scripts/build_catalog.py --subject computing
"""

from __future__ import annotations

import argparse
import json
import re
import sys
from pathlib import Path

try:
    import yaml
except ImportError:  # pragma: no cover - dependency hint for local runs
    print(
        "ERROR: PyYAML is required. Install it with:\n"
        "  pip install -r scripts/requirements.txt",
        file=sys.stderr,
    )
    raise SystemExit(1)


DEFAULT_CATALOGS_DIR = "catalogs"
DEFAULT_DATA_DIR = "data"
DEFAULT_SUBJECT = "computing"

PROVIDERS_FILENAME = "providers.yaml"
THEMES_FILENAME = "themes.yaml"
# Config files that live in catalogs/ but are not partner catalogs.
RESERVED_CATALOG_FILES = {PROVIDERS_FILENAME, THEMES_FILENAME}

KEY_STAGE_TITLES = {
    "eyfs": "Early Years Foundation Stage",
    "ks1": "Key Stage 1",
    "ks2": "Key Stage 2",
    "ks3": "Key Stage 3",
    "ks4": "Key Stage 4",
}
VALID_KEY_STAGES = set(KEY_STAGE_TITLES)


# --------------------------------------------------------------------------- #
# Small IO helpers
# --------------------------------------------------------------------------- #

def _slugify(value: str) -> str:
    """Lower-case, hyphen-separated slug (used only as a theme-id fallback)."""
    return re.sub(r"[^a-z0-9]+", "-", str(value).lower()).strip("-")


def load_yaml(path: Path):
    with path.open("r", encoding="utf-8") as handle:
        return yaml.safe_load(handle)


def read_json(path: Path):
    with path.open("r", encoding="utf-8") as handle:
        return json.load(handle)


def write_json(path: Path, payload) -> None:
    """Write ``payload`` to ``path`` as minified UTF-8 JSON."""
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("w", encoding="utf-8") as handle:
        json.dump(payload, handle, separators=(",", ":"), ensure_ascii=False)


# --------------------------------------------------------------------------- #
# Config loading
# --------------------------------------------------------------------------- #

def load_providers(catalogs_dir: Path) -> dict:
    """Load and normalise ``catalogs/providers.yaml`` into an ordered dict."""
    raw = load_yaml(catalogs_dir / PROVIDERS_FILENAME) or {}
    entries = raw.get("providers") or {}
    if not isinstance(entries, dict) or not entries:
        raise ValueError(f"{PROVIDERS_FILENAME} must define a non-empty 'providers' mapping.")

    providers: dict[str, dict] = {}
    for provider_id, meta in entries.items():
        meta = meta or {}
        providers[str(meta.get("id") or provider_id)] = {
            "id": str(meta.get("id") or provider_id),
            "name": str(meta.get("name") or provider_id),
            "shortName": str(meta.get("shortName") or meta.get("name") or provider_id),
            "homepage": str(meta.get("homepage") or ""),
            "colour": str(meta.get("colour") or "#55655d"),
            "textColour": str(meta.get("textColour") or "#ffffff"),
        }

    if "oak" not in providers:
        raise ValueError(f"{PROVIDERS_FILENAME} must include the 'oak' provider.")
    return providers


def load_themes(catalogs_dir: Path) -> tuple[str, list[dict]]:
    """Load ``catalogs/themes.yaml`` -> (default_theme_title, [theme, ...])."""
    raw = load_yaml(catalogs_dir / THEMES_FILENAME) or {}
    themes_raw = raw.get("themes") or []
    if not themes_raw:
        raise ValueError(f"{THEMES_FILENAME} must define a non-empty 'themes' list.")

    themes: list[dict] = []
    for entry in themes_raw:
        entry = entry or {}
        title = entry.get("title")
        if not title:
            continue
        themes.append(
            {
                "id": str(entry.get("id") or _slugify(title)),
                "title": str(title),
                "keywords": [str(k).lower() for k in (entry.get("keywords") or [])],
            }
        )
    if not themes:
        raise ValueError(f"{THEMES_FILENAME} has no themes with a 'title'.")

    default_title = str(raw.get("defaultTheme") or themes[0]["title"])
    if not any(t["title"] == default_title for t in themes):
        default_title = themes[0]["title"]
    return default_title, themes


def load_partner_catalogs(catalogs_dir: Path, providers: dict, themes: list[dict]) -> list[dict]:
    """Read every partner catalog and expand it into per-key-stage units."""
    themes_by_title = {t["title"]: t for t in themes}
    default_title = themes[0]["title"]
    partner_units: list[dict] = []

    catalog_files = sorted(
        p
        for p in catalogs_dir.glob("*.yaml")
        if p.name not in RESERVED_CATALOG_FILES
    )
    if not catalog_files:
        print("  ! no partner catalog files found (expected microbit/codeclub/digitall).", file=sys.stderr)

    for path in catalog_files:
        data = load_yaml(path) or {}
        provider_id = str(data.get("provider") or "").strip()
        if not provider_id:
            print(f"  ! {path.name} has no 'provider' key; skipping.", file=sys.stderr)
            continue
        if provider_id not in providers:
            print(
                f"  ! {path.name} references unknown provider '{provider_id}'; skipping.",
                file=sys.stderr,
            )
            continue

        raw_units = data.get("units") or []
        expanded = _expand_partner_units(
            raw_units, provider_id, providers[provider_id], themes_by_title, default_title, path.name
        )
        partner_units.extend(expanded)
        print(f"  {path.name}: {len(raw_units)} unit(s) -> {len(expanded)} key-stage entries")

    return partner_units


def _expand_partner_units(raw_units, provider_id, provider_meta, themes_by_title, default_title, filename):
    """Flatten a partner's units into one entry per (unit, key stage)."""
    out: list[dict] = []
    for raw in raw_units:
        if not isinstance(raw, dict):
            continue
        slug = str(raw.get("slug") or "").strip()
        title = str(raw.get("title") or "").strip()
        if not slug or not title:
            print(f"  ! {filename}: a unit is missing 'slug' or 'title'; skipping.", file=sys.stderr)
            continue

        theme_title = str(raw.get("theme") or default_title).strip()
        theme = themes_by_title.get(theme_title)
        if theme is None:
            print(
                f"  ! {filename}: unit '{slug}' uses unknown theme '{theme_title}'; "
                f"falling back to '{default_title}'.",
                file=sys.stderr,
            )
            theme = themes_by_title[default_title]

        key_stages = [str(ks).strip() for ks in (raw.get("keyStages") or []) if str(ks).strip()]
        key_stages = [ks for ks in key_stages if ks in VALID_KEY_STAGES]
        if not key_stages:
            print(f"  ! {filename}: unit '{slug}' has no valid keyStages; skipping.", file=sys.stderr)
            continue

        lessons = _normalise_lessons(raw.get("lessons"))
        stated = raw.get("statedPrerequisites")
        stated = str(stated).strip() if stated not in (None, "") else None

        for ks in key_stages:
            unit_id = f"{provider_id}-{slug}-{ks}"
            out.append(
                {
                    "id": unit_id,
                    "slug": unit_id,
                    "title": title,
                    "provider": provider_id,
                    "providerName": provider_meta["name"],
                    "keyStageSlug": ks,
                    "keyStageTitle": KEY_STAGE_TITLES[ks],
                    "theme": theme["title"],
                    "themeId": theme["id"],
                    "summary": str(raw.get("summary") or "").strip(),
                    "url": str(raw.get("url") or "").strip(),
                    "statedPrerequisites": stated,
                    "lessons": lessons,
                    "relatedOakUnitIds": [],
                    "threads": [],
                    "threadProgression": [],
                    # Strict rule: partner units never carry prior knowledge.
                    "hasOakPriorKnowledge": False,
                    "priorKnowledge": None,
                }
            )
    return out


def _normalise_lessons(raw) -> list[dict]:
    """Turn a list of lesson titles/objects into [{title, order}, ...]."""
    if not raw:
        return []
    lessons: list[dict] = []
    for index, item in enumerate(raw):
        if isinstance(item, dict):
            title = item.get("title") or item.get("name") or ""
            order = item.get("order", index + 1)
        else:
            title = str(item)
            order = index + 1
        title = str(title).strip()
        if title:
            lessons.append({"title": title, "order": order})
    return lessons


# --------------------------------------------------------------------------- #
# Theme classification
# --------------------------------------------------------------------------- #

def _keyword_hits(text: str, keyword: str) -> int:
    """Count case-insensitive occurrences of ``keyword`` in ``text``.

    Plain single words / spaces-only phrases match on word boundaries (so "ai"
    does not match "said"); anything with punctuation (e.g. "micro:bit",
    "tcp/ip") falls back to a substring count.
    """
    if not text or not keyword:
        return 0
    lowered = text.lower()
    if re.fullmatch(r"[a-z0-9 ]+", keyword):
        pattern = r"\b" + re.escape(keyword) + r"\b"
        return len(re.findall(pattern, lowered))
    return lowered.count(keyword)


def classify_theme(unit: dict, themes: list[dict], default_title: str) -> dict:
    """Score an Oak unit against every theme's keywords and return the winner.

    Title matches count most, then thread titles, categories and description,
    then "why this why now" and lesson titles. Ties break to the order themes
    appear in themes.yaml; a unit that matches nothing gets the default theme.
    """
    fields = [
        (unit.get("title") or "", 4),
        (" ".join(t.get("title") or "" for t in (unit.get("threads") or [])), 3),
        (" ".join(c.get("title") or "" for c in (unit.get("categories") or [])), 2),
        (unit.get("description") or "", 2),
        (unit.get("whyThisWhyNow") or "", 1),
        (" ".join(l.get("title") or "" for l in (unit.get("lessons") or [])), 1),
    ]

    best = None
    best_score = 0
    for theme in themes:
        score = 0
        for text, weight in fields:
            if not text:
                continue
            for keyword in theme["keywords"]:
                hits = _keyword_hits(text, keyword)
                if hits:
                    score += weight * hits
        if score > best_score:
            best_score = score
            best = theme

    if best is None:
        best = next((t for t in themes if t["title"] == default_title), themes[0])
    return best


# --------------------------------------------------------------------------- #
# Subject enrichment
# --------------------------------------------------------------------------- #

def enrich_oak_units(oak_units: list[dict], providers: dict, themes: list[dict], default_title: str) -> list[dict]:
    """Assign provider + theme metadata to every Oak unit and index them."""
    oak_provider = providers.get("oak", {})
    for unit in oak_units:
        theme = classify_theme(unit, themes, default_title)
        unit.setdefault("id", unit.get("slug"))
        unit["provider"] = "oak"
        unit["providerName"] = oak_provider.get("name", "Oak National Academy")
        unit["theme"] = theme["title"]
        unit["themeId"] = theme["id"]
        unit["hasOakPriorKnowledge"] = True
        unit["relatedOakUnitIds"] = []
    return oak_units


def build_oak_index(oak_units: list[dict]) -> dict:
    """Map (keyStageSlug, theme) -> sorted list of Oak unit ids."""
    index: dict[tuple, list[str]] = {}
    for unit in oak_units:
        key = (unit.get("keyStageSlug"), unit.get("theme"))
        index.setdefault(key, []).append(unit["id"])
    for key in index:
        index[key] = sorted(index[key])
    return index


def cross_link_partner_units(partner_units: list[dict], oak_index: dict) -> None:
    """Attach the Oak units sharing each partner unit's (keyStage, theme)."""
    for unit in partner_units:
        key = (unit.get("keyStageSlug"), unit.get("theme"))
        unit["relatedOakUnitIds"] = list(oak_index.get(key, []))


# --------------------------------------------------------------------------- #
# Providers payload
# --------------------------------------------------------------------------- #

def build_providers_payload(providers: dict, themes: list[dict]) -> dict:
    return {
        "default": "oak",
        "themes": [{"id": t["id"], "title": t["title"]} for t in themes],
        "providers": list(providers.values()),
    }


# --------------------------------------------------------------------------- #
# Main
# --------------------------------------------------------------------------- #

def parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="Merge partner catalogs into the generated Oak subject data."
    )
    parser.add_argument("--catalogs-dir", default=DEFAULT_CATALOGS_DIR, help="Directory of catalog YAML files.")
    parser.add_argument("--data-dir", default=DEFAULT_DATA_DIR, help="Directory of generated JSON files.")
    parser.add_argument("--subject", default=DEFAULT_SUBJECT, help="Subject slug to enrich (default: computing).")
    return parser.parse_args(argv)


def main(argv: list[str] | None = None) -> int:
    args = parse_args(argv)
    catalogs_dir = Path(args.catalogs_dir)
    data_dir = Path(args.data_dir)
    subject = args.subject

    if not catalogs_dir.is_dir():
        print(f"ERROR: catalogs directory '{catalogs_dir}' does not exist.", file=sys.stderr)
        return 1

    subject_path = data_dir / f"{subject}.json"
    if not subject_path.is_file():
        print(
            f"ERROR: {subject_path} not found. Run scripts/fetch_oak_data.py first "
            f"(with '{subject}' in --subjects).",
            file=sys.stderr,
        )
        return 1

    print("Loading catalog configuration...")
    try:
        providers = load_providers(catalogs_dir)
        default_title, themes = load_themes(catalogs_dir)
    except (ValueError, yaml.YAMLError) as exc:
        print(f"ERROR: could not load catalog config: {exc}", file=sys.stderr)
        return 1
    print(f"  {len(providers)} provider(s); {len(themes)} theme(s); default theme '{default_title}'.")

    # 1. providers.json
    write_json(data_dir / "providers.json", build_providers_payload(providers, themes))
    print(f"  wrote {data_dir / 'providers.json'}")

    # 2. Load + enrich the Oak subject data.
    subject_data = read_json(subject_path)
    oak_units = subject_data.get("units") or []
    if not oak_units:
        print(f"ERROR: {subject_path} contains no units.", file=sys.stderr)
        return 1

    enrich_oak_units(oak_units, providers, themes, default_title)
    oak_index = build_oak_index(oak_units)
    print(f"  classified {len(oak_units)} Oak unit(s) into themes")

    # 3. Merge in the partner units.
    print("Loading partner catalogs...")
    partner_units = load_partner_catalogs(catalogs_dir, providers, themes)
    cross_link_partner_units(partner_units, oak_index)

    provider_order = {pid: i for i, pid in enumerate(providers)}
    merged_units = oak_units + partner_units
    merged_units.sort(
        key=lambda u: (
            u.get("keyStageSlug") or "",
            provider_order.get(u.get("provider"), 99),
            u.get("title") or "",
        )
    )

    subject_data["units"] = merged_units
    subject_data["unitCount"] = len(merged_units)
    subject_data["oakUnitCount"] = len(oak_units)
    subject_data["partnerUnitCount"] = len(partner_units)
    subject_data["providers"] = [p["id"] for p in providers.values()]
    subject_data["themes"] = [{"id": t["id"], "title": t["title"]} for t in themes]
    write_json(subject_path, subject_data)
    print(
        f"  wrote {subject_path} "
        f"({len(oak_units)} Oak + {len(partner_units)} partner = {len(merged_units)} units)"
    )

    # 4. Keep the subject summary counts in sync for the dropdown.
    subjects_path = data_dir / "subjects.json"
    if subjects_path.is_file():
        subjects_payload = read_json(subjects_path)
        changed = False
        for entry in subjects_payload.get("subjects") or []:
            if entry.get("slug") == subject:
                entry["unitCount"] = len(merged_units)
                changed = True
        if changed:
            write_json(subjects_path, subjects_payload)
            print(f"  updated {subjects_path} unit count for '{subject}'")

    print("\nDone. Partner catalogs merged into the computing subject data.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
