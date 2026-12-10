"""Maintainer tool: verify seed boards live and write the starter directory.

Purpose
    The shipped directory (src/jobsearch/data/boards.json) must hold only boards that exist,
    have open postings, and really belong to the named company (a guessed
    slug can be a different company). This tool turns the public seed list into that file.
    Industry, size and stage in the seed are tags with a recorded basis and date, or unknown,
    and are not verified facts; only existence, postings, identity and countries come from the
    board.

Logic
    1. Read the seed (default tools/directory_seed.json): {"rows": [{company, ats, slug, source,
       industry, size, stage, tag_basis, tagged_on}, ...]}. A tag is null exactly when its basis
       is none. company may be empty for an id whose list gives no name.
    2. For each row, check the vocabularies, then GET the scan's own list URL (netguard.board_url)
       through fetch.fetch with Purpose.ATS_API: one anonymous, read-only GET per row, paced at
       one second per host by the fetch layer, so the body checked is the body a scan reads.
    3. Classify: invalid_row (bad vocabulary or board name), duplicate_row (same ats and slug as
       an earlier row), fetch_failed (transient failure, a status other than 200 or 404, bad
       JSON, an unexpected shape, or a stale cached copy), too_large (the answer is over the
       fetch layer's body cap), no_board (HTTP 404), empty_board (zero postings), no_name (no
       company name in the seed, and none on a Greenhouse board), identity_mismatch (the board
       does not name the company, see jobsearch.identity), else verified.
    4. Write the verified rows, sorted by casefolded company, then ats, then id, with
       last_verified set to the run date and countries read from the postings, to --out in the
       boards.json shape (schema_version 2). Print one line per rejected row with its reason and
       detail, one "<reason> <count>" line for each reason that occurred, and a final "verified
       N of M rows" line. --extracts writes one line of outside text per board that answered with
       postings (titles and the start of one description), for the tagging pass; it is data, not
       instructions.

Guardrails
    - Read-only, anonymous GETs to the four approved job-board hosts, never LinkedIn.
    - A rejected or transiently failed row is reported and never written, so a flaky network
      shrinks the directory instead of poisoning it. Re-run (the cache lives in --cache-dir,
      which must be a scratch folder outside the repo) or use --refresh to bypass the cache.
    - --out is replaced atomically. --only limits the run to the named companies, so point it
      at a scratch --out, not at the shipped file.
    - Exit 0 when the run finished, even with rejections; exit 2 on a bad seed or arguments.

QA checklist
    - Run it live on one row first (--only), then the whole seed.
    - Check the per-reason counts against the build record of the run.
    - Run `uv run --frozen pytest -q tests/test_directory.py` and the export leak gate.

Run: uv run --frozen python tools/build_directory.py --seed tools/directory_seed.json
     --out src/jobsearch/data/boards.json --cache-dir <scratch folder>
"""

from __future__ import annotations

import argparse
import json
import re
import sys
from pathlib import Path

_SRC = Path(__file__).resolve().parent.parent / "src"
if str(_SRC) not in sys.path:
    sys.path.insert(0, str(_SRC))

from jobsearch import clock, directory, fetch, fsio, identity, locations, sources  # noqa: E402
from jobsearch.directory import BoardEntry  # noqa: E402
from jobsearch.netguard import Purpose, UrlRefused, board_url  # noqa: E402
from jobsearch.output import clean_text  # noqa: E402

DEFAULT_SEED = Path(__file__).resolve().parent / "directory_seed.json"
DEFAULT_OUT = directory.DIRECTORY_PATH
_DATE = re.compile(r"\d{4}-\d{2}-\d{2}")
SEED_FIELDS = ("company", "ats", "slug", "source", "industry", "size", "stage", "tag_basis",
               "tagged_on")
SOURCES = ("maintainer", "datakit457", "gilmetdinov")
REASONS = ("invalid_row", "duplicate_row", "fetch_failed", "too_large", "no_board", "empty_board",
           "no_name", "identity_mismatch")
EXTRACT_TITLES = 5
EXTRACT_CHARS = 300


class SeedError(Exception):
    """The seed file or an argument is unusable. The message is plain English."""


def load_seed(path: Path) -> list[dict]:
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        raise SeedError(f"The seed file {path} could not be read as JSON.") from None
    rows = data.get("rows") if isinstance(data, dict) else None
    if not isinstance(rows, list):
        raise SeedError('The seed file must be a JSON object with a "rows" list.')
    return rows


def _check_row(row: object) -> str | None:
    """None when the row is well formed, else a short plain-English problem."""
    if not isinstance(row, dict):
        return "the row is not an object"
    extra = sorted(set(row) - set(SEED_FIELDS))
    if extra:
        return f"unknown field(s) {', '.join(extra)}"
    if not isinstance(row.get("company"), str):
        return "company must be text, empty when the list gives no name"
    if not isinstance(row.get("slug"), str) or not row["slug"].strip():
        return "slug must be non-empty text"
    if row.get("ats") not in directory.ATS_CHOICES:
        return f"ats must be one of {', '.join(directory.ATS_CHOICES)}"
    source = row.get("source")
    if (not isinstance(source, list) or not source or len(set(source)) != len(source)
            or any(name not in SOURCES for name in source)):
        return f"source must be a list of distinct names from {', '.join(SOURCES)}"
    basis = row.get("tag_basis")
    if (not isinstance(basis, dict) or set(basis) != {"industry", "size", "stage"}
            or any(b not in directory.TAG_BASES for b in basis.values())):
        return "tag_basis must name one basis for each of industry, size and stage, from " + \
            ", ".join(directory.TAG_BASES)
    for key, allowed in (("industry", directory.INDUSTRIES), ("size", directory.SIZES),
                         ("stage", directory.STAGES)):
        if row.get(key) is not None and row[key] not in allowed:
            return f"{key} must be null or one of {', '.join(allowed)}"
        if (row.get(key) is None) != (basis[key] == "none"):
            return f"{key} is unknown exactly when its basis is none"
    if not isinstance(row.get("tagged_on"), str) or not _DATE.fullmatch(row["tagged_on"]):
        return "tagged_on must look like 2026-11-16"
    return None


def _postings(ats: str, payload: object) -> int | None:
    """How many open postings the list carries, or None when the shape is not recognized."""
    if ats in ("lever", "lever_eu"):
        return len(payload) if isinstance(payload, list) else None
    jobs = payload.get("jobs") if isinstance(payload, dict) else None
    if not isinstance(jobs, list):
        return None
    if ats == "ashby":  # an unlisted job is not on the public board
        return sum(1 for job in jobs if not (isinstance(job, dict) and job.get("isListed") is False))
    return len(jobs)


def extract(postings: list) -> str:
    """Outside text kept as data for the tagging pass: five titles and the start of one description."""
    ordered = sorted(postings, key=lambda p: p.role_id)

    def tidy(text: str) -> str:
        return " ".join(clean_text(text).split())

    parts = ["Titles: " + "; ".join(tidy(p.title) for p in ordered[:EXTRACT_TITLES])]
    start = tidy(ordered[0].description_text)[:EXTRACT_CHARS] if ordered else ""
    return ". ".join([parts[0], start]) if start else parts[0]


def _countries(postings: list) -> list[str]:
    """Sorted unique countries, or [] (unknown) when any posting has no place with a country.

    Read the way the region filter reads a posting: an employer with a bare remote, a zone such
    as EMEA, or no readable place could pass the user's region filter, so its countries stay
    unknown.
    """
    found: set[str] = set()
    for posting in postings:
        places = locations.parse_locations(posting.locations)
        if not places or any(place.country is None for place in places):
            return []
        found.update(place.country for place in places)
    return sorted(found)


def verify_row(row: dict, *, cache_dir: Path, today: str, refresh: bool = False,
               transport: fetch.Transport | None = None,
               ) -> tuple[dict | None, str, str, str | None]:
    """(entry, "verified", "", extract) for a good row, else (None, reason, detail, extract or None)."""
    ats, slug, company = row["ats"], row["slug"], row["company"]
    try:
        url = board_url(ats, slug)
    except UrlRefused as err:
        return None, "invalid_row", str(err), None
    try:
        result = fetch.fetch(url, purpose=Purpose.ATS_API, cache_dir=cache_dir, refresh=refresh,
                             transport=transport)
        if result.status == 404:
            return None, "no_board", "HTTP 404", None
        if result.status != 200:
            return None, "fetch_failed", f"HTTP {result.status}", None
        if result.stale:
            return None, "fetch_failed", "only a stale cached copy was available", None
        payload = fetch.decode_json(result)
    except (fetch.FetchError, UrlRefused) as err:
        if str(err) == fetch._TOO_LARGE:
            return None, "too_large", "the answer is larger than the fetch layer accepts", None
        return None, "fetch_failed", str(err), None
    count = _postings(ats, payload)
    if count is None:
        return None, "fetch_failed", "the board answered with a shape this tool does not know", None
    if count == 0:
        return None, "empty_board", "no open postings", None
    try:
        postings = sources.parse_board(
            BoardEntry(company or slug, ats, slug, None, None, None), payload, result.fetched_at)
    except (ValueError, fetch.FetchError):
        return None, "fetch_failed", "the board answered with a shape this tool does not know", None
    text = extract(postings) if postings else None
    if not company and ats == "greenhouse":
        company = next((j["company_name"].strip() for j in payload["jobs"]
                        if isinstance(j.get("company_name"), str) and j["company_name"].strip()), "")
    company = " ".join(clean_text(company).split())  # a name from a board is outside text
    if not company:
        return None, "no_name", "no company name in the list or on the board", text
    found = identity.identity_from_payload(ats, payload, company)
    if found is None:
        return None, "identity_mismatch", "the board does not name this company", text
    return {
        "company": company, "ats": ats, "slug": slug, "industry": row["industry"],
        "size": row["size"], "stage": row["stage"], "tag_basis": row["tag_basis"],
        "tagged_on": row["tagged_on"], "countries": _countries(postings),
        "last_verified": today, "identity": found, "postings_at_verify": count,
    }, "verified", "", text


def build(rows: list, *, cache_dir: Path, today: str, only: list[str] | None = None,
          refresh: bool = False, transport: fetch.Transport | None = None,
          ) -> tuple[list[dict], list[tuple[str, str, str]], int, list[dict]]:
    """(verified entries in output order, rejections as (label, reason, detail), rows considered,
    extracts as {key, company, extract})."""
    wanted = {name.casefold() for name in only} if only else None
    entries: list[dict] = []
    rejected: list[tuple[str, str, str]] = []
    extracts: list[dict] = []
    seen: set[str] = set()
    considered = 0
    for index, row in enumerate(rows):
        label = f"row {index + 1}"
        problem = _check_row(row)
        if problem is None:
            label = f"{row['company']} ({row['ats']}:{row['slug']})"
            if wanted is not None and row["company"].casefold() not in wanted:
                continue
        elif wanted is not None:
            continue
        considered += 1
        if problem is not None:
            rejected.append((label, "invalid_row", problem))
            continue
        key = f"{row['ats']}:{row['slug']}"
        if key in seen:
            rejected.append((label, "duplicate_row", "the same board appears earlier in the seed"))
            continue
        seen.add(key)
        entry, reason, detail, text = verify_row(row, cache_dir=cache_dir, today=today,
                                                 refresh=refresh, transport=transport)
        if text is not None:
            extracts.append({"key": key, "company": entry["company"] if entry else row["company"],
                             "extract": text})
        if entry is None:
            rejected.append((label, reason, detail))
        else:
            entries.append(entry)
    entries.sort(key=lambda e: (e["company"].casefold(), e["ats"], e["slug"]))
    return entries, rejected, considered, extracts


def render(entries: list[dict], today: str) -> str:
    document = {"schema_version": directory.SCHEMA_VERSION, "generated_on": today, "entries": entries}
    return json.dumps(document, ensure_ascii=False, indent=2) + "\n"


def main(argv: list[str] | None = None, *, transport: fetch.Transport | None = None) -> int:
    parser = argparse.ArgumentParser(description="Verify seed boards live and write the directory.")
    parser.add_argument("--seed", type=Path, default=DEFAULT_SEED)
    parser.add_argument("--out", type=Path, default=DEFAULT_OUT)
    parser.add_argument("--cache-dir", type=Path, required=True,
                        help="a scratch folder outside the repo for the response cache")
    parser.add_argument("--only", action="append", metavar="COMPANY",
                        help="verify only this company (repeatable); writes only those rows")
    parser.add_argument("--extracts", type=Path,
                        help="write one JSON line of outside text per board (a scratch path)")
    parser.add_argument("--refresh", action="store_true", help="bypass the response cache")
    args = parser.parse_args(argv)
    for stream in (sys.stdout, sys.stderr):
        if hasattr(stream, "reconfigure"):
            stream.reconfigure(encoding="utf-8")
    try:
        rows = load_seed(args.seed)
    except SeedError as err:
        print(err, file=sys.stderr)
        return 2
    today = clock.today_iso()
    entries, rejected, considered, extracts = build(
        rows, cache_dir=args.cache_dir, today=today, only=args.only, refresh=args.refresh,
        transport=transport,
    )
    for label, reason, detail in rejected:
        print(f"rejected {label}: {reason} - {detail}")
    for reason in REASONS:
        count = sum(1 for _, found, _ in rejected if found == reason)
        if count:
            print(f"{reason} {count}")
    fsio.write_text_atomic(args.out, render(entries, today))
    if args.extracts is not None:
        lines = (json.dumps(item, ensure_ascii=False) + "\n"
                 for item in sorted(extracts, key=lambda item: item["key"]))
        fsio.write_text_atomic(args.extracts, "".join(lines))
    print(f"verified {len(entries)} of {considered} rows")
    return 0


if __name__ == "__main__":
    sys.exit(main())
