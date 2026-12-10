"""The status file: one line per change to a role's application status.

Purpose: the user tells Claude "I applied" or "they rejected me", and the tool keeps that, with
the date, in feedback/tracker.jsonl. The board and the review skill read it back. The file is
the user's own record and the scan never rewrites it.
Logic: one line is one change: role_id, set_to (one of STATUSES, or null for a clear), on
(YYYY-MM-DD), by (you or tool), reason (null for a change by you) and tier_at_time (the role's
shown tier in the newest ranked file when the line was written, or null). The latest line for a
role decides its status, by file order and never by date, so a late correction of an earlier
date still wins. A clear is stored as set_to null and takes the status off; it is not a sixth
status. history is the changes since the last clear, newest first. read_changes skips blank and
damaged lines and counts the damaged ones. set_status validates and appends one line: only the five
words or clear, only a known role (open, closed or pasted), only a whole day no later than today
plus one, and a clear only on a role that has a status. The same status and date as the deciding
line writes nothing; the same status with another date is a correction and is written.
A status belongs to the job: job_ids joins postings by the same company and title (dedupe.role_key,
the key output.merge_places groups the list by) or by a repost link in either direction, until
nothing more joins; standing reads a role over every place of a several-locations entry and every
posting of its job, and the last change in file order decides; nothing is written for a carry, and a
role with no stored record, such as a pasted role, is read by its own id and the ids listed with it.
At scan time follow_scan appends the tool's own lines: a saved job is archived when its last open
posting closed (reason posting_closed), on the last of its closed postings by id, and a job the tool
archived is saved again when one of its postings is open again (reason open_again). The tool never
touches a status the user set. news names what the scan moved, for the funnel file.
Guardrails: every write is an append. The file is opened for append with buffering off and the
whole payload goes out in one system write call (Python's buffered writer would split a call
over 8 KiB into several), and a short write raises. Nothing rewrites, truncates or drops a line
already there, damaged ones included. So on macOS and Linux two track commands started at the
same moment both keep their line. On Windows an append is not atomic across processes, so two
writes at the same instant can collide, and the board that one of the two commands rebuilds can
miss the other's change until the next track or rank. An interrupted write can leave a torn last
line: the next write starts after a newline and the read skips and counts it. The module imports
nothing that opens a network connection or a browser. The status is sent nowhere.
QA checklist: tests/test_tracker.py drives this through cli.main and pins the append, the
refusals and the last-write-wins read; docs/data-files.md "tracker.jsonl" must say the same.
"""

from __future__ import annotations

import json
import os
import re
from dataclasses import asdict, dataclass
from datetime import date, timedelta
from pathlib import Path

from jobsearch import clock, dedupe, marks, output, paths, roles_store
from jobsearch.errors import UserError

STATUSES = ("saved", "applied", "interviewing", "rejected", "archived")
CLEAR = "clear"
DEFINITIONS = {
    "saved": "You plan to apply and have not yet.",
    "applied": "You submitted the application.",
    "interviewing": "The company answered and you are talking with them.",
    "rejected": "The company said no, or went quiet for long enough that you count it as a no.",
    "archived": ("Out of your search for any other reason: you decided against it, you withdrew, "
                 "or the posting closed before you applied. Archived roles leave this page."),
}


@dataclass(frozen=True)
class Change:
    role_id: str
    set_to: str | None
    on: str
    by: str
    reason: str | None
    tier_at_time: str | None


def _tracker_path(folder: Path) -> Path:
    return folder / paths.LAYOUT["tracker"]


def read_changes(folder: Path) -> tuple[list[Change], int]:
    """Every readable line in file order, and the number of damaged lines skipped.

    Lines are split on the line feed only and each is decoded on its own, as in marks.scan_marks,
    so one bad byte costs one line. A line whose role_id is not text, whose set_to is not a
    status or null, whose on is not a real YYYY-MM-DD day, or whose tier_at_time is not text or
    null counts as damaged.
    """
    target = _tracker_path(folder)
    if not target.is_file():
        return [], 0
    found: list[Change] = []
    damaged = 0
    for raw in target.read_bytes().split(b"\n"):
        raw = raw.removesuffix(b"\r")
        if not raw.strip():
            continue
        try:
            change = Change(**json.loads(raw.decode("utf-8-sig")))
            if (not isinstance(change.role_id, str) or change.set_to not in (*STATUSES, None)
                    or not isinstance(change.on, str) or _real_day(change.on) is None
                    or not isinstance(change.tier_at_time, (str, type(None)))):
                raise ValueError
            found.append(change)
        except (ValueError, TypeError, RecursionError):  # UnicodeDecodeError is a ValueError
            damaged += 1
    return found, damaged


def append_changes(folder: Path, changes: list[Change]) -> None:
    """Add whole lines at the end of the file in one unbuffered system write; never rewrite it."""
    if not changes:
        return
    target = _tracker_path(folder)
    target.parent.mkdir(parents=True, exist_ok=True)
    payload = b"".join(
        json.dumps(asdict(c), ensure_ascii=False, sort_keys=True).encode("utf-8") + b"\n"
        for c in changes)
    if target.is_file() and target.stat().st_size:
        with target.open("rb") as handle:
            handle.seek(-1, os.SEEK_END)
            if handle.read(1) != b"\n":
                payload = b"\n" + payload  # a torn last line stays on its own line
    with target.open("ab", buffering=0) as handle:
        if handle.write(payload) != len(payload):
            raise OSError("The status file could not be written in full.")


def latest(changes: list[Change], ids) -> Change | None:
    """The last change in file order whose role_id is in ids. File order, never the date."""
    return next((c for c in reversed(changes) if c.role_id in ids), None)


def status_of(changes: list[Change], ids) -> str | None:
    change = latest(changes, ids)
    return change.set_to if change else None


def history(changes: list[Change], ids) -> list[Change]:
    """The changes since the last clear, newest first, one entry for a run of the same set_to."""
    mine = [c for c in changes if c.role_id in ids]
    cleared = max((i for i, c in enumerate(mine) if c.set_to is None), default=-1)
    kept: list[Change] = []
    for change in mine[cleared + 1:]:
        if kept and kept[-1].set_to == change.set_to:
            kept[-1] = change
        else:
            kept.append(change)
    return kept[::-1]


@dataclass(frozen=True)
class Standing:
    """A role's status read over its job: the status, the deciding change, whether an earlier
    role's change carried it here, and the changes since the last clear, newest first."""
    status: str | None
    change: Change | None
    carried: bool
    history: list[Change]


def chain(role_id: str, roles: dict[str, roles_store.RoleRecord]) -> list[str]:
    """The id, then each earlier role it is a repost of; stops at a missing record or a loop."""
    found: list[str] = []
    current: str | None = role_id
    while current is not None and current not in found:
        found.append(current)
        record = roles.get(current)
        current = record.repost_of if record else None
    return found


def job_ids(roles: dict[str, roles_store.RoleRecord], ids) -> list[str]:
    """The ids given, in their order, then every posting of the same job: postings joined by the same
    company and title (dedupe.role_key, the key output.merge_places groups the list by) or by a repost
    link in either direction, repeated until nothing more joins. An id with no stored record, such as
    a pasted role, stays in the set when it was given or when a member names it as the role it repeats.
    Any posting of a job gives the same set."""
    found = list(dict.fromkeys(i for role_id in ids for i in chain(role_id, roles)))
    members = set(found)
    # shortcut: each round is one pass over the stored roles; index them by key once per build if a
    # folder ever holds tens of thousands of stored roles.
    while True:
        keys = {dedupe.role_key(roles[i].company, roles[i].title) for i in found if i in roles}
        more = [r.role_id for r in roles.values() if r.role_id not in members
                and (r.repost_of in members or dedupe.role_key(r.company, r.title) in keys)]
        more = [i for role_id in more for i in chain(role_id, roles) if i not in members]
        if not more:
            return found
        found += dict.fromkeys(more)
        members.update(more)


def standing(changes: list[Change], roles: dict[str, roles_store.RoleRecord], ids) -> Standing:
    """The status of a job (job_ids): every posting joined to the ids by the same company and title or
    by a repost, in either direction, so whatever the list shows as one line reads one status before
    and after a posting closes. A role with no stored record, such as a pasted role, is read by its
    own id and the ids listed with it. The last change in file order decides. A carried "rejected" is
    no status: the open posting returns to the list and the change stays for its note. Nothing here is
    written anywhere."""
    union = job_ids(roles, ids)
    change = latest(changes, union)
    status = change.set_to if change else None
    carried = change is not None and change.set_to is not None and change.role_id not in ids
    if carried and status == "rejected":
        status = None
    return Standing(status, change, carried, history(changes, union))


def follow_scan(folder: Path, roles: dict[str, roles_store.RoleRecord], scan_date: str,
                closed_ids, reopened_ids, reposted_ids) -> list[Change]:
    """Append the tool's own lines for this scan in one call, and nothing when there are none.

    A saved job is archived (reason posting_closed) only when its last open posting closed: no other
    posting of the job (job_ids) is open, whichever posting holds the status, and the line is written
    on the last of its closed postings by id. A job the tool archived that has a posting open again,
    as the same posting or as a repost, goes back to saved (reason open_again), once. Only a saved
    job is archived and only the tool's own archive is restored, so a status the user set is never
    changed."""
    changes, _ = read_changes(folder)
    written: list[Change] = []
    last: dict[frozenset[str], roles_store.RoleRecord] = {}  # the last closed posting of each job, by id
    for role_id in sorted(closed_ids):
        record = roles.get(role_id)
        if record is None or standing(changes, roles, [role_id]).status != "saved":
            continue
        job = job_ids(roles, [role_id])
        if any(i != role_id and i in roles and roles[i].status == "open" for i in job):
            continue  # still posted elsewhere
        last[frozenset(job)] = record
    written += [Change(r.role_id, "archived", scan_date, "tool", "posting_closed", None) for r in last.values()]
    restored: set[Change] = set()  # two postings of one job opening together restore it once
    for role_id in sorted({*reopened_ids, *reposted_ids}):
        change = standing(changes, roles, [role_id]).change
        if change and change.by == "tool" and change.reason == "posting_closed" and change not in restored:
            restored.add(change)
            written.append(Change(role_id, "saved", scan_date, "tool", "open_again", None))
    append_changes(folder, written)
    return written


def news(folder: Path, scan_date: str) -> dict[str, list[str]]:
    """The status news of the scan on scan_date, each list in role_key order: roles the tool put
    back in Saved, roles the tool archived because the posting closed, and reposts left archived
    because the user archived the earlier role. Dated, so the next scan's results do not repeat it."""
    changes, _ = read_changes(folder)
    roles = roles_store.load_roles(folder)

    def decided_by(line: Change) -> bool:
        return standing(changes, roles, [line.role_id]).change == line

    def tool_lines(reason: str) -> list[str]:
        return [c.role_id for c in changes if c.by == "tool" and c.reason == reason
                and c.on == scan_date and c.role_id in roles and decided_by(c)]

    kept = []
    for item in output.scan_meta(folder, scan_date).get("reposted_roles") or []:
        role_id = item.get("role_id") if isinstance(item, dict) else None
        held = standing(changes, roles, [role_id]) if role_id in roles else None
        if held and held.status == "archived" and held.carried and held.change.by == "you":
            kept.append(role_id)

    def ordered(ids: list[str]) -> list[str]:
        return sorted(dict.fromkeys(ids), key=lambda i: (
            dedupe.role_key(roles[i].company, roles[i].title), i))

    return {"open_again": ordered(tool_lines("open_again")),
            "archived": ordered(tool_lines("posting_closed")),
            "kept_archived": ordered(kept)}


def _tier_at_time(folder: Path, role_id: str) -> str | None:
    try:
        role = marks.load_ranked_role(folder, role_id)[2]
    except UserError:  # no ranked file yet
        return None
    tier = role.get("tier") if role else None
    return tier if tier in ("A", "B", "C") else None


def _real_day(on: str) -> date | None:
    """`on` as a date when it is a real day written YYYY-MM-DD, else None."""
    try:
        return date.fromisoformat(on) if re.fullmatch(r"\d{4}-\d{2}-\d{2}", on, re.ASCII) else None
    except ValueError:
        return None


def _checked_date(on: str, today: str) -> str:
    """`on` as a whole day, YYYY-MM-DD, no later than today plus one (a user east of UTC)."""
    day = _real_day(on)
    if day is None:
        raise UserError("Give the date as YYYY-MM-DD, for example 2026-11-20.")
    if day > date.fromisoformat(today) + timedelta(days=1):
        raise UserError("That date is in the future. Give the day it happened, or leave the date "
                        "out for today.")
    return on


def require_known(folder: Path, role_id: str) -> dict[str, roles_store.RoleRecord]:
    """The stored roles, or a UserError when role_id is in neither roles.jsonl nor pasted.jsonl."""
    roles = roles_store.load_roles(folder)
    known = set(roles) | {p.role_id for _, p in roles_store.load_pasted(folder)}
    if not role_id or role_id not in known:
        raise UserError(f"The tool does not know the role {output.shown(role_id)}. Paste the "
                        "posting's link with the scan skill to add it, then set its status.")
    return roles


def set_status(folder: Path, role_id: str, to: str, on: str | None) -> tuple[Change, bool]:
    """Validate, then append one change by the user. Returns the change and whether it was written."""
    if to != CLEAR and to not in STATUSES:
        raise UserError(f"The status must be one of: {', '.join(STATUSES)}, or {CLEAR}.")
    roles = require_known(folder, role_id)
    today = clock.today_iso()
    on = _checked_date(on, today) if on is not None else today
    changes, _ = read_changes(folder)
    held = standing(changes, roles, [role_id])  # a status a repost carries can be cleared here
    if to == CLEAR and held.status is None:
        raise UserError("That role has no status to clear.")
    change = Change(role_id, None if to == CLEAR else to, on, "you", None,
                    _tier_at_time(folder, role_id))
    if held.status is not None and (held.change.set_to, held.change.on) == (change.set_to, change.on):
        return held.change, False
    append_changes(folder, [change])
    return change, True
