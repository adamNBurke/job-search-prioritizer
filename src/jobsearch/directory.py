"""The starter directory of public job boards, with industry, size and stage tags.

Purpose: the scan needs a list of company boards to read, and the user needs to narrow it by
industry and size without knowing any board names.
Logic: load_directory reads src/jobsearch/data/boards.json (schema_version 2) and validates
every entry strictly against the vocabularies below. An industry, size or stage is a value or
null (unknown), and tag_basis records where each of the three came from, from TAG_BASES; a tag
is null exactly when its basis is none. countries holds the two-letter codes the employer's
postings named on the build date, empty when unknown. select_boards keeps file order and applies
the user's industry, size and country choices: an unknown industry is read only for a user who
named none, an unknown size passes the size test, and an employer whose countries are known is
skipped only when none of them is in the countries allowed_countries reads from the saved
criteria. board_key is the identity of a board across files
("ats:slug").
Guardrails: a bad entry raises UserError naming its index, so a bad edit never silently drops
boards. An employer with unknown countries always passes the country test, and a config with no
region filter has no country test, so a wrong tag can never empty a user's list. The shipped
file's last_verified and identity are validated here and not loaded; the data-quality tests read
them from the JSON. Entries are sorted by casefolded company, then ats, then slug, so diffs and
scans are stable. The shipped file holds only boards verified
against the live endpoints; local boards the user adds live in config/boards.local.json and may
lack industry, size and stage.
QA checklist: the vocabularies below are copied exactly into docs/data-files.md and
drift-tested. A new board is probed live first (found, postings above zero, company name
matches) and gets today's date in last_verified.
"""

from __future__ import annotations

import json
import re
from dataclasses import dataclass
from pathlib import Path

from jobsearch import locations
from jobsearch.errors import UserError

INDUSTRIES = (
    "software", "fintech", "healthcare", "biotech", "education", "ecommerce-retail",
    "consumer", "media-entertainment", "marketing-adtech", "logistics-transportation",
    "manufacturing-hardware", "energy-climate", "security", "hr-workplace",
    "real-estate-construction", "travel-hospitality", "professional-services",
    "nonprofit-public",
)
SIZES = ("1-50", "51-200", "201-1000", "1001-5000", "5001+")
STAGES = ("early", "growth", "public", "nonprofit")
ATS_CHOICES = ("greenhouse", "lever", "lever_eu", "ashby")
IDENTITIES = ("company_name", "description_mentions")
TAG_BASES = ("list_label", "board_text", "public_knowledge", "maintainer", "none")
SCHEMA_VERSION = 2

DIRECTORY_PATH = Path(__file__).resolve().parent / "data" / "boards.json"

_DATE = re.compile(r"\d{4}-\d{2}-\d{2}")
_COUNTRY = re.compile(r"[A-Z]{2}")


@dataclass(frozen=True)
class BoardEntry:
    company: str
    ats: str
    slug: str
    industry: str | None
    size: str | None
    stage: str | None
    countries: tuple[str, ...] = ()
    postings_at_verify: int = 0


def board_key(entry: BoardEntry) -> str:
    return f"{entry.ats}:{entry.slug}"


def _bad(index: int, message: str) -> UserError:
    return UserError(f"The board directory has a problem at entry {index}: {message}")


def _text(raw: dict, index: int, key: str) -> str:
    value = raw.get(key)
    if not isinstance(value, str) or not value.strip():
        raise _bad(index, f"{key} must be non-empty text")
    return value


def _choice(raw: dict, index: int, key: str, allowed: tuple[str, ...]) -> str:
    value = raw.get(key)
    if value not in allowed:
        raise _bad(index, f"{key} must be one of {', '.join(allowed)}")
    return value


def _tag(raw: dict, index: int, key: str, allowed: tuple[str, ...]) -> str | None:
    if key not in raw:
        raise _bad(index, f"{key} is missing")
    value = raw[key]
    if value is not None and value not in allowed:
        raise _bad(index, f"{key} must be null or one of {', '.join(allowed)}")
    return value


def _countries(raw: dict, index: int) -> tuple[str, ...]:
    value = raw.get("countries")
    if (not isinstance(value, list)
            or not all(isinstance(c, str) and _COUNTRY.fullmatch(c) for c in value)
            or value != sorted(set(value))):
        raise _bad(index, "countries must be a sorted list of distinct two-letter country codes")
    return tuple(value)


def _entry(raw: object, index: int) -> BoardEntry:
    if not isinstance(raw, dict):
        raise _bad(index, "it is not an object")
    expected = {"company", "ats", "slug", "industry", "size", "stage", "tag_basis", "tagged_on",
                "countries", "last_verified", "identity", "postings_at_verify"}
    extra = sorted(set(raw) - expected)
    if extra:
        raise _bad(index, f"unknown field(s) {', '.join(extra)}")
    if not _DATE.fullmatch(_text(raw, index, "last_verified")):
        raise _bad(index, "last_verified must look like 2026-11-16")
    count = raw.get("postings_at_verify")
    if isinstance(count, bool) or not isinstance(count, int) or count < 0:
        raise _bad(index, "postings_at_verify must be a whole number, zero or more")
    if not _DATE.fullmatch(_text(raw, index, "tagged_on")):
        raise _bad(index, "tagged_on must look like 2026-11-16")
    entry = BoardEntry(
        company=_text(raw, index, "company"),
        ats=_choice(raw, index, "ats", ATS_CHOICES),
        slug=_text(raw, index, "slug"),
        industry=_tag(raw, index, "industry", INDUSTRIES),
        size=_tag(raw, index, "size", SIZES),
        stage=_tag(raw, index, "stage", STAGES),
        countries=_countries(raw, index),
        postings_at_verify=count,
    )
    basis = raw.get("tag_basis")
    if (not isinstance(basis, dict) or set(basis) != {"industry", "size", "stage"}
            or any(b not in TAG_BASES for b in basis.values())):
        raise _bad(index, "tag_basis must name one basis for each of industry, size and stage, "
                          "from " + ", ".join(TAG_BASES))
    for key in ("industry", "size", "stage"):
        if (raw[key] is None) != (basis[key] == "none"):
            raise _bad(index, "a tag is unknown exactly when its basis is none")
    _choice(raw, index, "identity", IDENTITIES)
    return entry


def load_directory(path: Path | None = None) -> list[BoardEntry]:
    source = path if path is not None else DIRECTORY_PATH
    try:
        data = json.loads(source.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        raise UserError("The board directory could not be read.") from None
    if not isinstance(data, dict) or data.get("schema_version") != SCHEMA_VERSION:
        raise UserError("The board directory is from a different version of this tool.")
    raw_entries = data.get("entries")
    if not isinstance(raw_entries, list):
        raise UserError("The board directory has no entries list.")
    entries = [_entry(raw, index) for index, raw in enumerate(raw_entries)]
    seen: set[str] = set()
    for index, entry in enumerate(entries):
        key = board_key(entry)
        if key in seen:
            raise _bad(index, f"{key} appears twice")
        seen.add(key)
    return entries


def allowed_countries(criteria: dict) -> list[str]:
    """The regions and place countries of the saved answers; empty means no country gate.

    The gate may only skip what the region filter would refuse: with no region_allow filter no
    posting is refused for its country, so the list is empty. Malformed parts are skipped, because
    this narrows a scan and does not validate the config.
    """
    filters = criteria.get("hard_filters")
    filters = filters if isinstance(filters, list) else []
    regions = [f for f in filters if isinstance(f, dict) and f.get("type") == "region_allow"]
    if not regions:
        return []
    found: set[str] = set()
    for entry in regions:
        allow = entry.get("allow")
        for code in allow if isinstance(allow, list) else []:
            if isinstance(code, str) and code.strip():
                found.add(code.strip().upper())
    listed = criteria.get("criteria")
    for criterion in listed if isinstance(listed, list) else []:
        if not isinstance(criterion, dict) or criterion.get("id") != "location":
            continue
        params = criterion.get("params")
        places = params.get("places") if isinstance(params, dict) else None
        for text in places if isinstance(places, list) else []:
            if isinstance(text, str):
                found.update(p.country for p in locations.user_place(text)[0] if p.country)
    return sorted(found)


def _in_countries(entry: BoardEntry, countries: tuple[str, ...] | list[str]) -> bool:
    if not countries or not entry.countries:
        return True
    places = [locations.Place(c, None, None, False) for c in entry.countries]
    return locations.in_regions(places, list(countries)) is not False


def select_boards(
    entries: list[BoardEntry],
    industries: list[str],
    sizes: list[str],
    exclude_industries: tuple[str, ...] | list[str] = (),
    countries: tuple[str, ...] | list[str] = (),
) -> list[BoardEntry]:
    """File order is kept. An empty list means no restriction; an unknown industry fails a named
    one, and an unknown size passes the size test."""
    return [
        e for e in entries
        if (not industries or e.industry in industries)
        and (not sizes or e.size is None or e.size in sizes)
        and e.industry not in exclude_industries
        and _in_countries(e, countries)
    ]
