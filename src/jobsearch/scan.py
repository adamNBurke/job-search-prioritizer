"""The scan spine: read the chosen job boards politely and keep the roles in the user's families.

Purpose: turn "scan my boards" into dated files the ranker reads, using only the shared fetch
layer so every board request is cached, paced and refused when it should be.
Logic: boards_for picks the boards (the starter directory narrowed by config/scan-scope.json
and the user's countries, plus resolved boards from config/boards.local.json); reading_order puts
the short list first (_short_list) and then the board read longest ago. fetch_boards reads each board
through fetch.fetch with Purpose.ATS_API and the data folder cache. Boards on different hosts run on
parallel worker threads (at most four, one per host); one worker takes its host's boards in
reading order, and results are put back by original index, so completion order never shows in any
output. The bounds are SCAN_REQUESTS_PER_HOST and SCAN_SECONDS_PER_HOST, counted per host because the fetch
layer paces requests per host: a worker reads no more than that many boards from the network (a board that
needs a retry still counts once) and starts none after that many seconds (a board answered from the saved copy costs none, so it is still read past a bound), and the boards it did not
read wait for the next scan with status "waiting", carried like a failed board. No option or flag lifts them. HTTP 404 is "no_board", a FetchError, an unreadable answer or a stale cached copy
(the network was down) is "failed" with its message, HTTP 200 is "ok" with parsed postings.
run_scan applies the title gate (a family match and no excluded term), folds duplicates by
dedupe.dedupe_key (the member of a group that already has a stored record is kept, else its lowest
role_id, and the rest are recorded on it), writes scans/<date>/postings.jsonl sorted by role_id and
scans/<date>/scan-meta.json, and upserts roles/roles.jsonl. The funnel always balances: fetched = title_gate_dropped + duplicates_merged
+ kept. Closing compares each readable board's open roles with EVERY posting the board returned
(not only the kept ones), so a role the title gate now drops stays open; a role missing from an
ok or no_board answer is closed with closed_on set, and one that comes back is reopened with its
first_seen kept. closed_roles lists the roles closed on the scan date, so a same-day re-run
reports the same list. Before the scan's own files, tracker.follow_scan appends the tool's status
lines: a saved job is archived when its last open posting closed, and a job the tool archived is
saved again when one of its postings is open again.
Guardrails: a board that failed to answer, or that waits for the next scan, never closes its roles: a failed board is named in
scan-meta with status failed and in the warnings, and its last-read postings (from the newest earlier
scan folder where it answered, if they still pass the title gate) are carried into this scan's
postings.jsonl, so the ranked list keeps them; carried postings never touch a role record. Workers only fetch and parse; every file write
happens on the main thread after results are assembled. If no board could be read at
all (offline, every board failed) nothing is written and a UserError says so, so an empty scan
never replaces the last good one. A re-run on the same day rewrites the same files; "new" roles
are those first seen today that no ranked scan of today had already found (seen_today, stored in
scan-meta.json). Only fetch.py touches the network.
QA checklist: new scan-meta fields are documented in docs/data-files.md in the same change;
board entries stay in reading order.
"""

from __future__ import annotations

import json
import time
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field
from pathlib import Path

from jobsearch import (clock, dedupe, directory, families, fetch, fsio, marks, paths, roles_store,
                       sources, tracker)
from jobsearch.directory import BoardEntry, board_key
from jobsearch.errors import UserError
from jobsearch.fetch import Transport
from jobsearch.filters import title_gate
from jobsearch.models import Posting
from jobsearch.netguard import ATS_HOSTS, Purpose, UrlRefused, board_url

_OTHER_STATUS = "The board returned HTTP {status}."
_STALE = "could not be reached, and the saved copy is out of date, so this board was skipped."
_UNREADABLE = "The board sent data this tool could not read."
_MAX_FAILURE_LINES = 5
SCAN_REQUESTS_PER_HOST = 150
SCAN_SECONDS_PER_HOST = 150  # a count alone cannot hold the time: one host answers in 3 seconds a request, another in 1
_now = time.monotonic  # the host worker's clock; a test replaces it


@dataclass
class BoardFetch:
    entry: BoardEntry
    status: str  # "ok", "no_board", "failed" or "waiting" (a limit left it for the next scan)
    http_status: int | None
    from_cache: bool
    fetched_at: str | None
    postings: list[Posting] = field(default_factory=list)
    error: str | None = None
    notes: list[str] = field(default_factory=list)


@dataclass
class ScanOutcome:
    scan_date: str
    fetches: list[BoardFetch]
    fetched_total: int
    kept: int
    title_gate_dropped: int
    duplicates_merged: int
    new_roles: list[dict[str, str]]
    reopened_roles: list[dict[str, str]]
    closed_roles: list[dict[str, str]]
    warnings: list[str]
    wrote: list[str]
    notes: list[str] = field(default_factory=list)
    carried: int = 0
    skipped_field: int = 0
    skipped_country: int = 0
    waiting: int = 0
    waiting_with_roles: int = 0


def _read_json_file(path: Path, what: str) -> object:
    try:
        return fsio.read_json(path)
    except (OSError, ValueError):
        raise UserError(f"The {what} file could not be read. Fix it or remove it.") from None


def _string_list(data: dict, key: str, what: str) -> list[str]:
    value = data.get(key, [])
    if not isinstance(value, list) or not all(isinstance(v, str) for v in value):
        raise UserError(f"The {what} file needs {key} to be a list of text values.")
    return value


def _local_entries(folder: Path) -> list[BoardEntry]:
    path = folder / paths.LAYOUT["boards_local"]
    if not path.is_file():
        return []
    data = _read_json_file(path, "local boards")
    boards = data.get("boards") if isinstance(data, dict) else None
    if isinstance(boards, dict):
        items = [boards[key] for key in sorted(boards)]
    elif isinstance(boards, list):
        items = boards
    else:
        raise UserError("The local boards file has no boards list.")
    entries: list[BoardEntry] = []
    for item in items:
        if not isinstance(item, dict) or item.get("status") != "resolved":
            continue
        ats, slug, company = item.get("ats"), item.get("slug"), item.get("company")
        if ats not in directory.ATS_CHOICES or not isinstance(slug, str) or not isinstance(
                company, str):
            continue
        entries.append(BoardEntry(
            company=company, ats=ats, slug=slug,
            industry=item.get("industry") if item.get("industry") in directory.INDUSTRIES else None,
            size=item.get("size") if item.get("size") in directory.SIZES else None,
            stage=None,
        ))
    return entries


def _selection(folder: Path, criteria: dict | None, short_list: set[str]
               ) -> tuple[list[BoardEntry], int, int]:
    """(boards, skipped by field, skipped by country): the directory narrowed by the scan scope and
    the countries, then the boards the user named.

    The country test is not applied to a directory entry on the short list: the user's own list is
    better evidence that the employer hires where they are than the countries of the build date.
    The field test (industries, sizes) still is."""
    entries = directory.load_directory()
    scope: dict = {}
    scope_path = folder / paths.LAYOUT["scan_scope"]
    if scope_path.is_file():
        scope = _read_json_file(scope_path, "scan scope")
        if not isinstance(scope, dict):
            raise UserError("The scan scope file must be a JSON object.")
    fields = (_string_list(scope, "industries", "scan scope"),
              _string_list(scope, "sizes", "scan scope"),
              _string_list(scope, "exclude_industries", "scan scope"))
    in_field = directory.select_boards(entries, *fields)
    in_country = {board_key(e) for e in directory.select_boards(
        in_field, [], [], (), directory.allowed_countries(criteria) if criteria else [])}
    selected = [e for e in in_field if board_key(e) in in_country or board_key(e) in short_list]
    skipped_country = len(in_field) - len(selected)  # before the named boards, which are not in in_field
    seen = {board_key(e) for e in selected}
    for local in _local_entries(folder):
        if board_key(local) not in seen:
            seen.add(board_key(local))
            selected.append(local)
    return selected, len(entries) - len(in_field), skipped_country


def boards_for(folder: Path, criteria: dict | None = None) -> list[BoardEntry]:
    return _selection(folder, criteria, set())[0]


def _short_list(folder: Path, roles: dict[str, roles_store.RoleRecord],
                changes: list[tracker.Change]) -> set[str]:
    """The board keys a scan reads first: the boards the user named, the boards of every tier A or B
    role in the newest ranked file (a damaged file counts as none, and no older one is tried), and
    the board of every role the user saved, applied to or is interviewing for."""
    keys = {board_key(e) for e in _local_entries(folder)}
    try:
        ranked = fsio.read_json(marks.newest_ranked_json(folder))
        listed = ranked.get("roles") if isinstance(ranked, dict) else None
    except (UserError, OSError, ValueError):
        listed = None
    for role in listed if isinstance(listed, list) else []:
        if isinstance(role, dict) and role.get("tier") in ("A", "B"):
            places = role.get("places")
            ids = [role.get("role_id")]
            ids += [p.get("role_id") for p in places if isinstance(p, dict)] if isinstance(
                places, list) else []
            keys.update(":".join(i.split(":")[:2]) for i in ids if isinstance(i, str))
    for role_id in {c.role_id for c in changes}:
        if role_id in roles and tracker.status_of(changes, [role_id]) in (
                "saved", "applied", "interviewing"):
            keys.add(roles[role_id].board_key)
    return keys


def reading_order(entries: list[BoardEntry], short_list: set[str],
                  last_read: dict[str, str]) -> list[BoardEntry]:
    """The order boards are read: the short list first; inside a group the board read longest ago
    first, a board never read before any that was read, then the board with the most open postings
    on the build date, then the board key. Equal inputs always give the same order."""
    # shortcut: two groups, because no source that serves every field exists yet; add a third
    # group when one does (phases 8 and 9).
    return sorted(entries, key=lambda e: (
        0 if board_key(e) in short_list else 1, last_read.get(board_key(e), ""),
        -e.postings_at_verify, board_key(e)))


def _fetch_one(folder: Path, entry: BoardEntry, refresh: bool,
               transport: Transport | None) -> BoardFetch:
    try:
        result = fetch.fetch(
            board_url(entry.ats, entry.slug), purpose=Purpose.ATS_API,
            cache_dir=paths.cache_http_dir(folder), refresh=refresh, transport=transport,
        )
        if result.stale:  # the network was down and only an old copy was left: not an answer
            return BoardFetch(entry, "failed", None, False, None, error=_STALE)
        if result.status == 404:
            return BoardFetch(entry, "no_board", 404, result.from_cache, result.fetched_at)
        if result.status != 200:
            return BoardFetch(entry, "failed", result.status, result.from_cache,
                              result.fetched_at, error=_OTHER_STATUS.format(status=result.status))
        notes: list[str] = []
        postings = sources.parse_board(entry, fetch.decode_json(result), result.fetched_at,
                                       warnings=notes)
        return BoardFetch(entry, "ok", 200, result.from_cache, result.fetched_at, postings,
                          notes=notes)
    except (fetch.FetchError, UrlRefused) as exc:
        return BoardFetch(entry, "failed", None, False, None, error=str(exc))
    except ValueError:
        return BoardFetch(entry, "failed", None, False, None, error=_UNREADABLE)


def _has_saved_copy(folder: Path, entry: BoardEntry) -> bool:
    try:
        return fetch.cached(board_url(entry.ats, entry.slug), purpose=Purpose.ATS_API,
                            cache_dir=paths.cache_http_dir(folder)) is not None
    except UrlRefused:
        return False


def fetch_boards(folder: Path, entries: list[BoardEntry], *, refresh: bool = False,
                 transport: Transport | None = None) -> list[BoardFetch]:
    """Read the boards; one worker per host, results in the order of `entries`.

    A worker reads at most SCAN_REQUESTS_PER_HOST boards from the network (a board that needs a
    retry still counts once) and starts none once it has run for SCAN_SECONDS_PER_HOST seconds; a board answered from the saved copy costs none and is read past a bound. The boards it did not read are missing from the result (the caller marks them
    waiting)."""
    if not entries:
        return []
    groups: dict[str, list[tuple[int, BoardEntry]]] = {}
    for index, entry in enumerate(entries):
        groups.setdefault(ATS_HOSTS.get(entry.ats, entry.ats), []).append((index, entry))

    def work(items: list[tuple[int, BoardEntry]]) -> list[tuple[int, BoardFetch]]:
        done: list[tuple[int, BoardFetch]] = []
        requests, started = 0, _now()
        for index, entry in items:
            if (requests >= SCAN_REQUESTS_PER_HOST or _now() - started >= SCAN_SECONDS_PER_HOST) and (
                    refresh or not _has_saved_copy(folder, entry)):
                continue  # past a bound only a board the saved copy answers is still read
            fetched = _fetch_one(folder, entry, refresh, transport)
            requests += 0 if fetched.from_cache else 1
            done.append((index, fetched))
        return done

    results: list[BoardFetch | None] = [None] * len(entries)
    with ThreadPoolExecutor(max_workers=min(4, len(groups))) as pool:
        futures = [pool.submit(work, items) for items in groups.values()]
        for future in futures:
            for index, fetched in future.result():
                results[index] = fetched
    return [fetched for fetched in results if fetched is not None]


def _board_meta(fetched: BoardFetch, kept: int, carried: int) -> dict:
    entry = fetched.entry
    return {
        "key": board_key(entry), "company": entry.company, "ats": entry.ats, "slug": entry.slug,
        "industry": entry.industry, "size": entry.size, "stage": entry.stage,
        "status": fetched.status, "http_status": fetched.http_status,
        "from_cache": fetched.from_cache, "fetched": len(fetched.postings), "kept": kept,
        "carried": carried, "error": fetched.error,
    }


def _summary(role: roles_store.RoleRecord) -> dict[str, str]:
    return {"role_id": role.role_id, "company": role.company, "title": role.title}


def _sorted_summaries(roles: list[roles_store.RoleRecord]) -> list[dict[str, str]]:
    return sorted((_summary(r) for r in roles),
                  key=lambda s: (s["company"], s["title"], s["role_id"]))


def _failure_warnings(fetches: list[BoardFetch]) -> list[str]:
    failed = [f for f in fetches if f.status == "failed"]
    lines: list[str] = []
    if failed:
        lines.append(
            "Could not reach 1 board; its roles keep their last state." if len(failed) == 1
            else f"Could not reach {len(failed)} boards; their roles keep their last state.")
        lines += [f"{f.entry.company}: {f.error}" for f in failed[:_MAX_FAILURE_LINES]]
        if len(failed) > _MAX_FAILURE_LINES:
            lines.append(f"And {len(failed) - _MAX_FAILURE_LINES} more boards could not be read.")
    none = [f for f in fetches if f.status == "no_board"]
    if none:
        lines.append("No board was found for 1 company." if len(none) == 1
                     else f"No board was found for {len(none)} companies.")
    lines += [f"{f.entry.company}: no board was found at that address." for f in none]
    return lines


def _history(folder: Path) -> tuple[dict[str, str], dict[str, Path]]:
    """(last_read, sources): for each board key, the date of the newest scan where it answered, and
    the newest scan folder its postings can be carried from.

    The scans on disk are the record of a board's last read; the HTTP cache is not, because the user
    may delete it. A board answered with status ok or no_board; its postings are carried from the
    newest folder where it answered ok or was itself carried. A board whose newest answer was
    no_board has no source, because that answer closed its roles. A folder whose summary cannot be
    read is skipped."""
    scans = folder / paths.LAYOUT["scans"]
    last_read: dict[str, str] = {}
    sources: dict[str, Path] = {}
    settled: set[str] = set()
    for day in sorted((p for p in scans.iterdir() if p.is_dir()) if scans.is_dir() else [],
                      key=lambda p: p.name, reverse=True):
        try:
            meta = fsio.read_json(day / "scan-meta.json")
        except (OSError, ValueError):
            continue
        listed = meta.get("boards") if isinstance(meta, dict) else None
        for item in listed if isinstance(listed, list) else []:
            key = item.get("key") if isinstance(item, dict) else None
            if not isinstance(key, str):
                continue
            status, carried = item.get("status"), item.get("carried")
            if status in ("ok", "no_board"):
                last_read.setdefault(key, day.name)
            held = isinstance(carried, int) and not isinstance(carried, bool) and carried > 0
            if key not in settled and (status in ("ok", "no_board") or held):
                settled.add(key)
                if status != "no_board":
                    sources[key] = day
    return last_read, sources


def _carry(sources: dict[str, Path], keys: list[str], compiled: families.CompiledFamilies,
           roles: dict[str, roles_store.RoleRecord]) -> dict[str, list[Posting]]:
    """The last-read postings of the boards in `keys` that still pass the current title gate and
    whose stored role is not closed, by board key. A file or a line that cannot be read carries
    nothing, and never stops the scan."""
    wanted: dict[Path, list[str]] = {}
    for key in keys:
        if key in sources:
            wanted.setdefault(sources[key], []).append(key)
    found: dict[str, list[Posting]] = {}
    for day, boards in wanted.items():
        try:
            text = fsio.read_text(day / "postings.jsonl")
        except (OSError, ValueError):  # ValueError: bytes that are not UTF-8
            continue
        for line in text.split("\n"):  # "\n" only: the writers keep U+2028 raw inside strings
            try:
                posting = Posting.from_dict(json.loads(line))
            except (ValueError, RecursionError, TypeError):
                continue  # a blank, damaged or unreadable line carries nothing
            key = f"{posting.ats}:{posting.board_slug}"
            stored = roles.get(posting.role_id)
            if (key in boards and title_gate(posting.title, compiled) is None
                    and (stored is None or stored.status != "closed")):
                found.setdefault(key, []).append(posting)
    return found


def _fold_duplicates(gate_kept: list[Posting], roles: dict[str, roles_store.RoleRecord],
                     changes: list[tracker.Change]) -> tuple[list[Posting], dict[str, list[str]]]:
    """Keep one posting of each dedupe group; return the kept postings and what merged.

    The keeper is a member that already has a stored record, so a status the user set on its id
    keeps that record: one whose id has a status first, then the lowest stored id. A group with no
    stored member keeps its lowest role_id."""
    groups: dict[str, list[Posting]] = {}
    for posting in sorted(gate_kept, key=lambda p: p.role_id):
        groups.setdefault(dedupe.dedupe_key(posting), []).append(posting)
    kept: list[Posting] = []
    merged: dict[str, list[str]] = {}
    for members in groups.values():
        stored = [m for m in members if m.role_id in roles]
        # shortcut: two stored members that both have a status fold into one record (rare: two
        # stored postings that came to share a key); upgrade if a user ever reports a lost status.
        keeper = next((m for m in stored if tracker.status_of(changes, [m.role_id])),
                      (stored or members)[0])
        kept.append(keeper)
        merged[keeper.role_id] = sorted(
            {m.role_id for m in members if m.role_id != keeper.role_id})
    kept.sort(key=lambda p: p.role_id)
    return kept, merged


def _carried(scan_folder: Path, roles: dict[str, roles_store.RoleRecord], scan_date: str,
             key: str) -> list[roles_store.RoleRecord]:
    """Roles an earlier run of this same date listed under `key` of its scan-meta.json
    (reopened_roles or reposted_roles) and that are still open."""
    try:
        meta = fsio.read_json(scan_folder / "scan-meta.json")
    except (OSError, ValueError):
        return []
    listed = meta.get(key) if isinstance(meta, dict) else None
    found: list[roles_store.RoleRecord] = []
    for item in listed if isinstance(listed, list) else []:
        role = roles.get(item.get("role_id")) if isinstance(item, dict) else None
        if role is not None and role.status == "open" and role.last_seen == scan_date:
            found.append(role)
    return found


def run_scan(folder: Path, criteria: dict, *, refresh: bool = False,
             transport: Transport | None = None) -> ScanOutcome:
    scan_date = clock.today_iso()
    compiled = families.compile_families(criteria)
    roles = roles_store.load_roles(folder)
    changes = tracker.read_changes(folder)[0]
    short_list = _short_list(folder, roles, changes)
    entries, skipped_field, skipped_country = _selection(folder, criteria, short_list)
    if not entries:
        raise UserError("No job boards are selected. Widen your industry or size choices.")
    last_read, sources = _history(folder)
    entries = reading_order(entries, short_list, last_read)
    fetches = fetch_boards(folder, entries, refresh=refresh, transport=transport)
    reached = {board_key(f.entry) for f in fetches}
    waiting = [BoardFetch(e, "waiting", None, False, None) for e in entries
               if board_key(e) not in reached]
    readable = [f for f in fetches if f.status == "ok"]
    if not readable:
        raise UserError("No job board could be read. Check your internet connection and "
                        "try again; nothing was changed.")
    warnings = _failure_warnings(fetches)
    notes = sorted(note for f in fetches for note in f.notes)

    fetched_total = sum(len(board.postings) for board in readable)
    gate_kept = [p for board in readable for p in board.postings
                 if title_gate(p.title, compiled) is None]
    carried = _carry(sources, [board_key(f.entry) for f in [*fetches, *waiting]
                               if f.status in ("failed", "waiting")], compiled, roles)
    carried_postings = [p for found in carried.values() for p in found]
    kept_postings, merged = _fold_duplicates(gate_kept, roles, changes)
    dropped = fetched_total - len(gate_kept)
    merged_total = len(gate_kept) - len(kept_postings)
    per_board_kept: dict[str, int] = {}
    for posting in kept_postings:
        key = f"{posting.ats}:{posting.board_slug}"
        per_board_kept[key] = per_board_kept.get(key, 0) + 1

    scan_folder = folder / paths.LAYOUT["scans"] / scan_date
    # A scan whose list was never written has shown the user nothing, so the ids an earlier scan of
    # this date found, and the postings pasted on it, count as seen only when its ranked list exists.
    # shortcut: after a ranked scan of the date, a scan that finds more roles and stops before its
    # list leaves those roles counted as seen by a third scan of the date, upgrade if a user reports
    # roles that lost their New mark unseen.
    ranked_today = folder / paths.LAYOUT["ranked"] / f"ranked-{scan_date}.json"
    seen_today = None
    if ranked_today.is_file():
        pasted = [p for on, p in roles_store.load_pasted(folder) if on == scan_date]
        pasted_keys = {dedupe.dedupe_key(p) for p in pasted}
        # A posting pasted as text has an id of its own, so the scan's posting of the same job counts too.
        seen_today = ({r.role_id for r in roles.values() if r.first_seen == scan_date}
                      | {p.role_id for p in pasted}
                      | {p.role_id for p in kept_postings if dedupe.dedupe_key(p) in pasted_keys})
    reopened = {r.role_id: r for r in _carried(scan_folder, roles, scan_date, "reopened_roles")}
    reposted = {r.role_id: r for r in _carried(scan_folder, roles, scan_date, "reposted_roles")}
    # A role on a board that did not answer cannot have been taken down and reposted.
    answered = {board_key(f.entry) for f in fetches if f.status in ("ok", "no_board")}
    for posting in kept_postings:
        folded = merged[posting.role_id]
        first_seen = scan_date
        for old_id in folded:  # an earlier keeper that now folds into this role
            old = roles.pop(old_id, None)
            if old is not None:
                first_seen = min(first_seen, old.first_seen)
        known = roles.get(posting.role_id)
        if known is None:
            # A new id with the key of an earlier record is a repost: it links to the match seen
            # most recently (ties to the lowest id) and keeps the earliest first_seen.
            key = dedupe.dedupe_key(posting)
            matches = [r for r in roles.values() if r.dedupe_key == key and r.board_key in answered]
            repost_of = None
            if matches:
                first_seen = min([first_seen, *(m.first_seen for m in matches)])
                repost_of = max(sorted(matches, key=lambda m: m.role_id), key=lambda m: m.last_seen).role_id
            known = roles[posting.role_id] = roles_store.RoleRecord(
                role_id=posting.role_id, board_key=f"{posting.ats}:{posting.board_slug}",
                company=posting.company, title=posting.title, dedupe_key=None,
                first_seen=first_seen, last_seen=scan_date, status="open", repost_of=repost_of,
            )
            if repost_of is not None:
                reposted[known.role_id] = known
        else:
            if known.status == "closed":
                reopened[known.role_id] = known
                known.status, known.closed_on = "open", None
            known.first_seen = min(known.first_seen, first_seen)
            known.last_seen = scan_date
            known.company, known.title = posting.company, posting.title
        known.dedupe_key = dedupe.dedupe_key(posting)
        known.duplicates = folded

    seen_on_board = {board_key(f.entry): {p.role_id for p in f.postings}
                     for f in fetches if f.status == "ok"}
    seen_on_board.update({board_key(f.entry): set() for f in fetches if f.status == "no_board"})
    for role in roles.values():
        seen = seen_on_board.get(role.board_key)
        if seen is not None and role.status == "open" and role.role_id not in seen:
            role.status, role.closed_on = "closed", scan_date

    kept_ids = {p.role_id for p in kept_postings}
    new_roles = _sorted_summaries(
        [r for r in roles.values() if r.first_seen == scan_date and r.role_id in kept_ids
         and r.role_id not in (seen_today or ())])
    closed_roles = _sorted_summaries(
        [r for r in roles.values() if r.status == "closed" and r.closed_on == scan_date])
    reopened_roles = _sorted_summaries(list(reopened.values()))
    reposted_roles = _sorted_summaries(list(reposted.values()))
    # The tool's own status lines go first: an interrupted scan then never leaves a closed saved
    # role unexplained, because the role's closed_on is still the scan date on a same-day rerun.
    followed = tracker.follow_scan(folder, roles, scan_date, [r["role_id"] for r in closed_roles],
                                   reopened, reposted)

    meta = {
        "schema_version": 1,
        "scan_date": scan_date,
        "seen_today": sorted(seen_today) if seen_today is not None else None,
        "criteria_version": criteria["criteria_version"],
        "boards": [_board_meta(f, per_board_kept.get(board_key(f.entry), 0),
                               len(carried.get(board_key(f.entry), [])))
                   for f in [*fetches, *waiting]],
        "totals": {"fetched": fetched_total, "kept": len(kept_postings),
                   "carried": len(carried_postings),
                   "title_gate_dropped": dropped, "duplicates_merged": merged_total},
        "skipped": {"field": skipped_field, "country": skipped_country},
        "new_roles": new_roles,
        "reopened_roles": reopened_roles,
        "reposted_roles": reposted_roles,
        "closed_roles": closed_roles,
    }
    fsio.write_jsonl_atomic(scan_folder / "postings.jsonl", [
        p.to_dict() for p in sorted([*kept_postings, *carried_postings], key=lambda p: p.role_id)])
    fsio.write_json_atomic(scan_folder / "scan-meta.json", meta)
    roles_store.save_roles(folder, roles)
    return ScanOutcome(
        scan_date=scan_date, fetches=fetches, fetched_total=fetched_total,
        kept=len(kept_postings), title_gate_dropped=dropped, duplicates_merged=merged_total,
        new_roles=new_roles, reopened_roles=reopened_roles, closed_roles=closed_roles,
        warnings=warnings, notes=notes, carried=len(carried_postings),
        skipped_field=skipped_field, skipped_country=skipped_country, waiting=len(waiting),
        waiting_with_roles=sum(1 for f in waiting if carried.get(board_key(f.entry))),
        wrote=([paths.LAYOUT["tracker"]] if followed else []) + [paths.LAYOUT["roles_file"], f"{paths.LAYOUT['scans']}/{scan_date}/postings.jsonl",
               f"{paths.LAYOUT['scans']}/{scan_date}/scan-meta.json"],
    )
