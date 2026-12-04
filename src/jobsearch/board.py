"""The results board: one static HTML page of the tier A and B roles, written beside the ranked files.

Purpose: the user's first look at a scan is a page, not a file to open and read. board.html lists
every tier A and tier B role with the reason first, a link to apply and, one click away, the points
each line of the reason added to the score. It is built in the same call as ranked/ranked-<date>.md,
from the same roles and the same rendered lines, so the two cannot disagree.
Logic: render_board takes the roles in the ranked file's own order (output._ordered) and puts the
new roles (output.new_roles, the one rule for "new") first inside each tier, each half in that
order. A role's status (tracker.standing, read over its job) decides where it shows: none keeps
a tier A or B role in the list; saved, applied, interviewing or rejected makes it a card in the
tracker rail, whichever tier it is in (tier C and pasted roles too); archived takes it off the page
and into the rail foot's count. A role with a lane status (saved, applied, interviewing or rejected)
that this scan does not rank keeps one card per job (the postings joined by the same company and
title or by a repost, in either direction), built from an open posting when it has one, and opens
the role as the scan that last saw it ranked it (data read back from
ranked/ranked-<date>.json, or a short detail when that is gone); a card's fourth line says what
changed (posting closed, tier fell, open again), the Saved lane names a saved role the tool archived
on that rerun, a repost's status place says what it carries, and a role posted in several places is
one entry that lists each distinct place once as an apply link. The foot names the closed roles from
the reader's list (a status, or tier A or B in the previous scan's ranked file) one per line, counts
the rest and points to the ranked file. Every list entry holds its tier line
(output.tier_line), Held line, three glance lines and, nested in it, a detail whose points come from
scoring.score_bill; a card nests the same detail. The tier choice is a radio group and the theme
choice one checkbox, both read through CSS, and a detail shows when its id is the URL fragment, so
the page has no script.
The stylesheet is data/board.css, inlined into the page's one style element.
Guardrails: posting text is attacker-controlled. Every string from a posting goes through one
helper, clean_text then html.escape with quotes, once, in text and in attributes; labels and page
copy are code constants. A link exists only when output.apply_link accepts the URL (https, no
whitespace or angle brackets), and the company link comes only from the public board templates in
targets, through the same check; every external link carries rel="noopener noreferrer" and
target="_blank". Ids come from a hash of the role id, never from posting text, and none is
"closed". A Content-Security-Policy meta tag forbids every script, font, image and request, so an
escaping miss still cannot run code and the page loads nothing. No clock time and no absolute path
is written, so the same inputs give identical bytes.
QA checklist: a new posting-derived string uses _esc; a new link uses _https; a changed line
format also changes the ranked Markdown's builder in output.py; a changed rule in data/board.css
keeps tests/test_board.py's stylesheet checks green; a changed file shape needs
docs/data-files.md in the same commit.
"""

from __future__ import annotations

import hashlib
import html
import re
from pathlib import Path

from jobsearch import fsio, output, paths, roles_store, scoring, targets, tracker
from jobsearch.roles_store import RankInput
from jobsearch.scoring import ScoredRole
from jobsearch.tracker import Standing

CSS_PATH = Path(__file__).resolve().parent / "data" / "board.css"
POLICY = "default-src 'none'; style-src 'unsafe-inline'; base-uri 'none'; form-action 'none'"
OPEN_AGAIN = "To open it again without a scan, ask Claude to open your board."
HELP_SUMMARY = "How this board works"
HELP = (
    "This board is a picture of your last scan. Nothing on it can be changed here.",
    "Click a role to see why it ranks where it does and what each line added to its score. "
    "The company's name opens its job board when the role has one, and Apply opens the posting.",
    "To scan again, run <code>/job-search-prioritizer:scan</code> in Claude Code, and the board is "
    f"rebuilt. {OPEN_AGAIN}",
)
RAIL_NOTE = 'A role with a status shows here, not in the list. Tell Claude "save this role" or "I applied".'
NO_STATUS = "No status yet. Tell Claude when you save it or apply."
ALL_TRACKED = "Every tier {} role in this scan has a status and is in the tracker."
ALL_ARCHIVED = "Every tier {} role in this scan is archived."
TRACKED_OR_ARCHIVED = "Every tier {} role in this scan is in the tracker or archived."
HOW_TO = ('To set a status, tell Claude, for example "I applied to the Operations Manager role at '
          'Acme". To take one off, tell Claude to clear it.')
THEME_NAME = "Switch between light and dark"
SUN = ('<circle cx="8" cy="8" r="3"/><path d="M8 1.2v1.8M8 13v1.8M1.2 8H3M13 8h1.8M3.2 3.2l1.3 1.3'
       'M11.5 11.5l1.3 1.3M3.2 12.8l1.3-1.3M11.5 4.5l1.3-1.3"/>')
MOON = '<path d="M13.2 9.7A5.6 5.6 0 1 1 6.3 2.8a5.2 5.2 0 0 0 6.9 6.9z"/>'
LANES = tuple(s for s in tracker.STATUSES if s != "archived")  # the rail's lanes, in order
CLOSED_ON = "Posting closed on {}."
OTHER_CLOSED = "Other posting closed {}"
OTHER_CLOSED_ON = "Other posting closed on {}."
LAST_RANKED = "As last ranked, on {}."
CARRIED = {"saved": "Reposted, you saved it on", "applied": "Reposted, you applied on",
           "interviewing": "Reposted, you have been interviewing since"}
ARCHIVED_NOTE = " was archived on {}. Its posting closed before you applied."
CLOSED_FROM_LIST = "{} from your list closed since your last scan:"
CLOSED_ALSO = "{} not on your list also closed."
CLOSED_ONLY = "{} not on your list closed since your last scan."
CLOSED_ALL = "Every closed role is in <code>{}</code>."
DAY = re.compile(r"\d{4}-\d{2}-\d{2}", re.ASCII)
NEW_TAB = '<span class="vh"> (opens in a new tab)</span>'
EXTERNAL = 'rel="noopener noreferrer" target="_blank"'


def _esc(text: str) -> str:
    """Posting text for an HTML text node or attribute: hidden characters removed, one line, then
    escaped exactly once, quotes included."""
    return html.escape(" ".join(output.clean_text(text).split()), quote=True)


def _https(url: str) -> str | None:
    """The cleaned URL when output.apply_link accepts it, else None."""
    link = output.apply_link(url)
    return link[1:-1] if link.startswith("<") else None


def _company_url(role_id: str) -> str | None:
    """The public job board page of the role's company, or None (a pasted role has none)."""
    parts = role_id.split(":", 2)
    template = targets._PUBLIC_PAGE.get(parts[0])
    slug = parts[1] if len(parts) > 1 else ""
    return _https(template.format(slug)) if template and slug else None


def _roles(count: int) -> str:
    return f"{count} {'role' if count == 1 else 'roles'}"


def _hash_id(role_id: str) -> str:
    return "r-" + hashlib.sha256(role_id.encode("utf-8")).hexdigest()[:12]


def _entry_id(role: ScoredRole) -> str:
    return _hash_id(role.role_id)


def _last_ranked(folder: Path, day: str, ids) -> dict | None:
    """The role as the scan of `day` ranked it (tier, score, reason lines), or None when the file or
    the role in it is missing or damaged. `day` is read from the role history, so it is checked as a
    date before it is part of a path, and nothing read back is used unchecked."""
    if not DAY.fullmatch(day or ""):
        return None
    try:
        found = fsio.read_json(folder / paths.LAYOUT["ranked"] / f"ranked-{day}.json")["roles"]
        entry = next(r for r in found if r["role_id"] in ids)
        lines = [(str(label), str(text)) for label, text in entry["reason_lines"]]
        tier, score = str(entry["tier"]), int(entry["score"])
    except (OSError, ValueError, KeyError, TypeError, StopIteration, OverflowError, RecursionError):
        return None
    return {"tier": tier, "score": score, "lines": lines} if tier in ("A", "B", "C") else None


def _bill(role: ScoredRole, criteria: dict) -> str:
    """The detail's lines: the points each line added, a Bonus row only when there is one, the
    Score row and the date the role was last seen open."""
    rows, applied = scoring.score_bill(role, criteria)
    out = []
    not_scored = False
    for (label, points, most), (_, text) in zip(rows, role.reason_lines):
        if points is None:
            not_scored = True
            cell = '<dd class="pts none">not scored</dd>'
        else:
            cell = f'<dd class="pts">{points} of {most}</dd>'
        out.append(f"<div><dt>{_esc(label)}</dt>{cell}<dd>{_esc(text)}</dd></div>")
    if role.bonus_points > 0:
        cut = (f" They earned {role.bonus_points}, and a score stops at 100."
               if applied < role.bonus_points else "")
        out.append('<div><dt>Bonus</dt>'
                   f'<dd class="pts">+{applied}</dd>'
                   f"<dd>Added on top of the 100 by the bonuses in your criteria.{cut}</dd></div>")
    left_out = " A line that was not scored is left out of the 100." if not_scored else ""
    out.append(f'<div class="sum"><dt>Score</dt><dd class="pts">{role.score} of 100</dd>'
               f"<dd>The points above add up to it.{left_out}</dd></div>")
    out.append(f"<div><dt>Last seen open</dt><dd>{_esc(role.last_seen)}</dd></div>")
    return '<dl class="lines">' + "".join(out) + "</dl>"


def _mark(status: str) -> str:
    """A status word with its drawn mark; the class is one of the five fixed words."""
    return f'<span class="st st-{status}">{status.capitalize()}</span>'


def _label(role: ScoredRole, new_ids: set[str], tag: str, in_head: bool = False) -> str:
    """The label in the place New has: New, or Reposted for a repost (never both), else nothing.
    A repost's detail head carries none, because its status place says it."""
    if role.repost_of:
        return "" if in_head else f'<{tag} class="new again">Reposted</{tag}>'
    return f'<{tag} class="new">New</{tag}>' if role.role_id in new_ids else ""


def _held(role: ScoredRole, tier: str, criteria: dict) -> str:
    if not output.is_held(role, tier, criteria):
        return ""
    return f'<p class="held">{_esc(f"Held at tier {tier}: " + "; ".join(role.cap_reasons) + ".")}</p>'


def _status_place(stand: Standing, extra: tuple[str, ...] = (), first_seen: str | None = None) -> str:
    """No status: the one fixed line. Else the deciding status with its mark, then each earlier
    change since the last clear, newest first, without it, then the sentences for what else happened
    to the role. A repost (first_seen is its earliest date over its chain) says so first, in the
    status form of its carried status when it has one. A sentence already said is not said again."""
    change = stand.change
    lead = f"Reposted, first seen {_esc(first_seen)}." if first_seen else ""
    if stand.status is None:
        if change and stand.carried and change.set_to == "rejected":
            lead = (f"Reposted, you marked it rejected on {_esc(change.on)}." if first_seen
                    else f"You marked it rejected on {_esc(change.on)}.")
        lead_html = f'<span class="lead">{lead}</span> ' if lead else ""
        return f'<p class="status">{lead_html}{NO_STATUS}</p>'
    first, *earlier = stand.history
    on = _esc(first.on)
    if first_seen and stand.carried and stand.status in CARRIED:
        words = CARRIED[stand.status]
        said, shown = {f"{words} {on}."}, [f'<span class="st st-{stand.status}">{words}</span> {on}.']
    else:
        said, shown = {f"{first.set_to.capitalize()} on {on}."}, [f"{_mark(first.set_to)} on {on}."]
        if lead:
            said, shown = {lead, *said}, [f'<span class="lead">{lead}</span>', *shown]
    for sentence in [f"{c.set_to.capitalize()} on {_esc(c.on)}." for c in earlier] + list(extra):
        if sentence not in said:
            said.add(sentence)
            shown.append(sentence)
    return f'<p class="status">{" ".join(shown)}</p>'


def _places(role: ScoredRole) -> str:
    """For a role whose postings name two or more distinct places: each place once, as the first
    posting to name it wrote it, with a semicolon between places and an apply link on each, or plain
    text when that link fails the https check. One place has no line."""
    places = output.distinct_places(role)
    if not places:
        return ""
    found = []
    for text, link in places:
        name, url = _esc(text), _https(link)
        found.append(f'<a href="{html.escape(url, quote=True)}" {EXTERNAL}>{name}{NEW_TAB}</a>' if url else name)
    return f'<p class="places">Posted in {len(places)} locations: {"; ".join(found)}.</p>'


def _row(role: ScoredRole, tier: str, new_ids: set[str], criteria: dict) -> str:
    """The list entry's row: the title link that opens its detail, company, tier line, label,
    Held line and three glance lines."""
    eid = _entry_id(role)
    places = output.distinct_places(role)
    several = f' <span class="places-n">Posted in {len(places)} locations</span>' if places else ""
    glance = "".join(f"<div><dt>{_esc(label)}</dt><dd>{_esc(text)}{several if label == 'Where and how' else ''}</dd></div>"
                     for label, text in role.reason_lines[:3])
    return (f'<div class="row"><h3 class="title"><a href="#d-{eid}">{_esc(role.title)}</a></h3>'
            f'<p class="company">{_esc(role.company)}</p><p class="tier">{_esc(output.tier_line(role, tier))}</p>'
            f'{_label(role, new_ids, "p")}{_held(role, tier, criteria)}<dl class="glance">{glance}</dl></div>')


def _head(role_id: str, title: str, company: str, tier_text: str, extra: str = "") -> str:
    """The detail's head: title, the company (a link when its public board is known), the tier line
    when there is one, then the label and Held line."""
    eid = _hash_id(role_id)
    board_url = _company_url(role_id)
    name = _esc(company)
    company_html = (f'<a href="{html.escape(board_url, quote=True)}" {EXTERNAL}>{name}{NEW_TAB}</a>'
                    if board_url else name)
    tier = f'<p class="tier">{_esc(tier_text)}</p>' if tier_text else ""
    return (f'<header class="d-head"><h3 class="title" id="dt-{eid}">{_esc(title)}</h3>'
            f'<p class="company">{company_html}</p>{tier}{extra}</header>')


def _article(role_id: str, is_default: bool, head: str, body: str) -> str:
    eid = _hash_id(role_id)
    return (f'<article class="detail{" is-default" if is_default else ""}" id="d-{eid}" '
            f'aria-labelledby="dt-{eid}"><p class="back"><a href="#closed">Back to the list</a></p>'
            f"{head}{body}</article>")


def _detail(role: ScoredRole, tier: str, new_ids: set[str], is_default: bool, criteria: dict,
            stand: Standing, extra: tuple[str, ...] = (), first_seen: str | None = None) -> str:
    """The detail an entry or a card opens: head, apply control, status place and the bill."""
    title, company = _esc(role.title), _esc(role.company)
    apply_url = _https(role.url_apply)
    if apply_url:
        apply = (f'<p class="apply"><a href="{html.escape(apply_url, quote=True)}" {EXTERNAL}>Apply'
                 f'<span class="vh"> to {title} at {company} (opens in a new tab)</span></a></p>')
    else:
        apply = f'<p class="apply none">{_esc(output.apply_link(role.url_apply))}</p>'
    head = _head(role.role_id, role.title, role.company, output.tier_line(role, tier),
                 _label(role, new_ids, "p", in_head=True) + _held(role, tier, criteria))
    return _article(role.role_id, is_default, head,
                    f"{apply}{_places(role)}{_status_place(stand, extra, first_seen)}{_bill(role, criteria)}")


def _entry(role: ScoredRole, tier: str, new_ids: set[str], is_default: bool, criteria: dict,
           stand: Standing, first_seen: str | None) -> str:
    """One list entry: its row, and nested in it the detail the row's title link opens."""
    return (f'<li class="entry" id="{_entry_id(role)}">{_row(role, tier, new_ids, criteria)}'
            f"{_detail(role, tier, new_ids, is_default, criteria, stand, (), first_seen)}</li>")


def _card_html(role_id: str, title: str, company: str, label: str, meta: str, when: str,
               note: str, detail: str) -> str:
    """A card in the rail: three lines and an optional fourth (what changed), and nested in it the
    detail its link opens. Without a tier line (a closed role whose older data is gone) the date
    stands alone."""
    eid = _hash_id(role_id)
    meta_span = f'<span class="card-meta">{_esc(meta)}</span>' if meta else ""
    note_span = f'<span class="card-note">{_esc(note)}</span>' if note else ""
    return (f'<li class="card" id="{eid}"><a href="#d-{eid}"><span class="card-title">{_esc(title)}</span>'
            f'<span class="card-line"><span class="card-co">{_esc(company)}</span>{label}</span>'
            f'<span class="card-line">{meta_span}'
            f'<span class="card-when"><span class="vh">since </span>{_esc(when)}</span></span>{note_span}'
            f"</a>{detail}</li>")


def _card(role: ScoredRole, tier: str, new_ids: set[str], criteria: dict, stand: Standing,
          note: str, extra: tuple[str, ...], first_seen: str | None) -> str:
    """A tracked role in the rail: title, company with the label, tier and score with the date of
    the change that decides its status, an optional fourth line, and nested in it the same detail an
    entry has. The lane says the status, so the card does not; the Held line and provisional marker
    are in the detail."""
    return _card_html(role.role_id, role.title, role.company, _label(role, new_ids, "span"),
                      f"Tier {tier}, score {role.score}", stand.change.on, note,
                      _detail(role, tier, new_ids, False, criteria, stand, extra, first_seen))


def _fell_on(folder: Path, ids: list[str], old: str, scan_date: str) -> str:
    """The earliest scan in the unbroken run of ranked files, ending at this scan, that rank the role
    below `old`. A file or a role that is missing or damaged ends the run."""
    since = scan_date
    for file in sorted((folder / paths.LAYOUT["ranked"]).glob("ranked-*.json"), reverse=True):
        day = file.stem.removeprefix("ranked-")
        if day >= scan_date:
            continue
        seen = _last_ranked(folder, day, ids)
        if seen is None or seen["tier"] <= old:  # "A" < "B" < "C": a later letter is a lower tier
            break
        since = day
    return since


def _own(ids, records: dict[str, roles_store.RoleRecord]) -> set[str]:
    """The ids and each one's repost chain: the card's own posting and the postings it repeats."""
    return {i for role_id in ids for i in tracker.chain(role_id, records)}


def _closed_elsewhere(stand: Standing, records: dict[str, roles_store.RoleRecord], own: set[str]
                      ) -> str | None:
    """The date a status moved from: the closed date of the posting that holds a saved, applied or
    interviewing status when that posting is closed and not in own (see _own), else None."""
    change = stand.change
    if stand.status not in ("saved", "applied", "interviewing") or change is None:
        return None
    if change.role_id in own:
        return None  # its own posting, or a repost's carry, which says "Reposted"
    held = records.get(change.role_id)
    return held.closed_on if held and held.status == "closed" and held.closed_on else None


def _changed(folder: Path, ids: list[str], tier: str, stand: Standing, scan_date: str,
             records: dict[str, roles_store.RoleRecord]) -> tuple[str, tuple[str, ...]]:
    """The card's fourth line and the status place's added sentences for what changed for a tracked
    role: its tier fell below the one recorded when it was applied to, the tool restored it, or the
    status moved from a closed posting of the same job. A tier fall is said only when the status was
    set on the card's own posting or one it repeats, so it never meets the closed posting's date."""
    change, on = stand.change, _esc(stand.change.on)
    own = _own(ids, records)
    if stand.status in ("applied", "interviewing") and change.role_id in own \
            and change.tier_at_time in ("A", "B", "C") and tier > change.tier_at_time:
        since = _esc(_fell_on(folder, ids, change.tier_at_time, scan_date))
        return (f"Was tier {change.tier_at_time} until {since}",
                (f"Dropped from tier {change.tier_at_time} to tier {tier} on {since}.",))
    if change.by == "tool" and change.reason == "open_again" and change.on == scan_date:
        archived = next((c for c in stand.history if c.set_to == "archived"), None)
        then = f" The tool had archived it on {_esc(archived.on)}, when its posting closed." if archived else ""
        return f"Open again {on}", (f"Open again on {on}.{then}",)
    moved = _closed_elsewhere(stand, records, own)
    if moved:
        return OTHER_CLOSED.format(moved), (OTHER_CLOSED_ON.format(_esc(moved)),)  # the note is escaped by the card
    return "", ()


def _gone(folder: Path, record: roles_store.RoleRecord, ids: list[str], stand: Standing,
          records: dict[str, roles_store.RoleRecord]) -> str:
    """The card of a saved, applied, interviewing or rejected role this scan does not rank, whether its
    posting closed or a filter now rejects it (a job in a lane that this scan does not rank has one
    card, built from an open posting when it has one). Its detail is the role as the scan that last
    saw it ranked it, reason lines without points (the points are not stored), or, when that file or
    role is gone, the title, company, status history and the closed date. Its fourth line says
    when its posting closed, or, for an open posting, when the closed posting that holds the status
    closed. Nothing here can fail."""
    closed = record.closed_on if record.status == "closed" else None
    seen = _last_ranked(folder, record.last_seen, ids)
    tier_text = f"Tier {seen['tier']}, score {seen['score']}" if seen else ""
    body = f'<p class="apply none">{CLOSED_ON.format(_esc(closed))}</p>' if closed else ""
    moved = None if closed else _closed_elsewhere(stand, records, {record.role_id})  # no "Reposted" form here
    body += _status_place(stand, (OTHER_CLOSED_ON.format(_esc(moved)),) if moved else ())
    if seen:
        rows = "".join(f"<div><dt>{_esc(label)}</dt><dd>{_esc(text)}</dd></div>" for label, text in seen["lines"])
        rows += (f'<div class="sum"><dt>Score</dt><dd class="pts">{seen["score"]} of 100</dd>'
                 f"<dd>{LAST_RANKED.format(_esc(record.last_seen))}</dd></div>")
        body += f'<dl class="lines">{rows}</dl>'
    head = _head(record.role_id, record.title, record.company, tier_text)
    return _card_html(record.role_id, record.title, record.company, "", tier_text, stand.change.on,
                      f"Posting closed {closed}" if closed else OTHER_CLOSED.format(moved) if moved else "",
                      _article(record.role_id, False, head, body))


def _lane(status: str, cards: list[str], notes: str = "") -> str:
    """One lane: the status mark, the word and a bare count, then its cards. Every lane with cards
    folds: the details holds only its summary and the cards follow it, so a card's detail is never
    inside a closed fold. Rejected starts folded and the others start open; a lane with no cards is
    a plain heading."""
    head = f'<h3>{_mark(status)} <span class="count">{len(cards)}</span></h3>'
    if cards:
        head = f'<details class="fold"{"" if status == "rejected" else " open"}><summary>{head}</summary></details>'
    body = f'<ol class="cards">{"".join(cards)}</ol>' if cards else ""
    return f'<section class="lane">{head}{body}{notes}</section>'


def _archived(changes: list[tracker.Change], records: dict[str, roles_store.RoleRecord]) -> int:
    """How many jobs stand archived, each counted once, whether or not the posting is open. A job is
    the postings joined by tracker.job_ids, or the id itself when it has no stored record."""
    count, seen = 0, set()
    for role_id in dict.fromkeys(c.role_id for c in changes):
        if role_id not in seen:
            ids = tracker.job_ids(records, [role_id])
            seen.update(ids)
            count += tracker.standing(changes, records, ids).status == "archived"
    return count


def _section(tier: str, roles: list[ScoredRole], new_ids: set[str], other: int, tracked: int,
             archived: int, criteria: dict, stands: dict[str, Standing], firsts: dict[str, str]) -> str:
    low = tier.lower()
    fresh = sum(1 for r in roles if r.role_id in new_ids)
    count = _roles(len(roles)) + (f", {fresh} new" if fresh else "")
    if roles:
        body = '<ol class="entries">' + "".join(
            _entry(r, tier, new_ids, i == 0, criteria, stands[r.role_id], firsts.get(r.role_id))
            for i, r in enumerate(roles)
        ) + "</ol>"
    elif tracked or archived:
        line = TRACKED_OR_ARCHIVED if tracked and archived else ALL_TRACKED if tracked else ALL_ARCHIVED
        body = f'<p class="empty">{line.format(tier)}</p>'
    else:
        also = f" Tier {'B' if tier == 'A' else 'A'} has {_roles(other)}." if other else ""
        body = f'<p class="empty">No tier {tier} roles in this scan.{also}</p>'
    return (f'<section class="sec sec-{low}" aria-labelledby="h-{low}"><h2 class="group" '
            f'id="h-{low}">Tier {tier} <span class="count">{count}</span></h2>{body}</section>')


def _choice(tier: str, roles: list[ScoredRole], new_ids: set[str], checked: bool) -> str:
    low = tier.lower()
    fresh = sum(1 for r in roles if r.role_id in new_ids)
    mark = f'<span class="fresh"><span class="vh">, {fresh} new</span></span>' if fresh else ""
    noun = "role" if len(roles) == 1 else "roles"
    return (f'<input type="radio" name="tier" id="tier-{low}" autocomplete="off"'
            f'{" checked" if checked else ""}><label for="tier-{low}">Tier {tier} '
            f'<span class="n">{len(roles)}<span class="vh"> {noun}</span></span>{mark}</label>')


def _theme() -> str:
    """One checkbox that means "the other theme than the system's"; its two icons show the theme in use."""
    icons = "".join(f'<svg class="{name}" viewBox="0 0 16 16" width="16" height="16" aria-hidden="true">'
                    f"{drawn}</svg>" for name, drawn in (("sun", SUN), ("moon", MOON)))
    return (f'<div class="theme"><input type="checkbox" id="theme-other" autocomplete="off">'
            f'<label for="theme-other" title="{THEME_NAME}">{icons}<span class="vh">{THEME_NAME}</span>'
            f"</label></div>")


def render_board(folder: Path, rank_input: RankInput, scored: list[ScoredRole],
                 criteria: dict) -> str:
    """The whole board page, as text with LF line endings. Reads the folder only for the previous
    scan's date, the status file, the role history and the closed roles; writes nothing."""
    previous, new = output.new_roles(folder, rank_input, scored, criteria)
    # A first scan marks nothing: the scan line already says every role is new.
    new_ids = {r.role_id for r in new} if previous is not None else set()
    by_tier = output.tiered(output._ordered(scored), criteria)
    for tier in ("A", "B"):  # tier C stays off the page
        by_tier[tier].sort(key=lambda r: r.role_id not in new_ids)  # stable: new first, engine order inside
    changes, records = tracker.read_changes(folder)[0], roles_store.load_roles(folder)
    stands: dict[str, Standing] = {}
    firsts: dict[str, str] = {}  # a repost's earliest first-seen date over its chain
    passing: set[str] = set()
    listed: dict[str, list[ScoredRole]] = {"A": [], "B": []}
    tracked: dict[str, list[tuple[str, str | None, str]]] = {status: [] for status in LANES}  # date, tier, card
    for tier in ("A", "B", "C"):
        for r in by_tier[tier]:
            ids = [p.role_id for p in r.places] or [r.role_id]
            passing.update(ids)
            stands[r.role_id] = stand = tracker.standing(changes, records, ids)
            if r.repost_of:
                firsts[r.role_id] = min([r.first_seen, *(records[i].first_seen for rid in ids
                                                         for i in tracker.chain(rid, records) if i in records)])
            if stand.status in tracked:
                note, extra = _changed(folder, ids, tier, stand, rank_input.scan_date, records)
                tracked[stand.status].append(
                    (stand.change.on, tier, _card(r, tier, new_ids, criteria, stand, note, extra, firsts.get(r.role_id))))
            elif stand.status is None and tier != "C":
                listed[tier].append(r)
    # A job in any lane that this scan does not rank keeps one card (a job is the postings joined by
    # tracker.job_ids), appended after the ranked cards before the lane sorts, built from an open
    # posting when it has one, in the order of the job's first stored posting.
    ranked_ids = set(tracker.job_ids(records, passing))
    worth = set(tracker.job_ids(records, {c.role_id for c in changes}))  # the postings of jobs with a status line
    seen: set[str] = set()
    for role_id in records:
        if role_id not in worth or role_id in ranked_ids or role_id in seen:
            continue
        ids = tracker.job_ids(records, [role_id])
        seen.update(ids)
        stand = tracker.standing(changes, records, ids)
        if stand.status in tracked:
            record = max((records[i] for i in ids if i in records),
                         key=lambda r: (r.status == "open", r.last_seen, r.role_id))
            tracked[stand.status].append((stand.change.on, None, _gone(folder, record, ids, stand, records)))
    for status in ("applied", "interviewing"):  # longest at that status first; ties keep the board's order
        tracked[status].sort(key=lambda item: item[0])
    tracked["rejected"].sort(key=lambda item: item[0], reverse=True)
    for items in tracked.values():  # the rail's first card, in lane order, is the pane's default when the tier lists no role
        if items:
            # The string is the code's own markup from _article, and posting text is escaped, so it cannot hold it.
            items[0] = (items[0][0], items[0][1], items[0][2].replace('<article class="detail"', '<article class="detail is-default"', 1))
            break
    date = _esc(rank_input.scan_date)
    if previous is None:
        scan = f"Scan of {date}. First scan, so every role is new."
    elif new_ids:
        scan = f"Scan of {date}. {len(new_ids)} new since the scan of {_esc(previous)}."
    else:
        scan = f"Scan of {date}. Nothing new since the scan of {_esc(previous)}."
    open_b = not listed["A"] and bool(listed["B"])
    header = ('<header class="top"><div><h1>Results board</h1>'
              f'<p class="scan">{scan}</p></div><div class="tiers" role="radiogroup" aria-label="Tier">'
              f'{_choice("A", listed["A"], new_ids, not open_b)}{_choice("B", listed["B"], new_ids, open_b)}'
              f"</div>{_theme()}</header>")
    sections = "".join(
        _section(t, listed[t], new_ids, len(listed["B" if t == "A" else "A"]),
                 sum(1 for items in tracked.values() for _, shown, _card_ in items if shown == t),
                 sum(stands[r.role_id].status == "archived" for r in by_tier[t]), criteria, stands, firsts)
        for t in ("A", "B"))
    defs = "".join(f"<div><dt>{status.capitalize()}</dt><dd>{text}</dd></div>"
                   for status, text in tracker.DEFINITIONS.items())
    help_note = (f'<details class="help"><summary>{HELP_SUMMARY}</summary>'
                 + "".join(f"<p>{p}</p>" for p in HELP) + f"<p>{HOW_TO}</p><dl>{defs}</dl></details>")
    ranked = f"{paths.LAYOUT['ranked']}/ranked-{date}.md"
    jobs: list[list[dict]] = []  # the closed roles whose job has no open posting, one entry per job
    rows_of: dict[str, list[dict]] = {}  # each posting of a job shown, to the job's rows
    for row in output.closed_roles(folder, rank_input.scan_date):
        job = tracker.job_ids(records, [row["role_id"]])
        if row["role_id"] in ranked_ids or any(i in records and records[i].status == "open" for i in job):
            continue
        if row["role_id"] not in rows_of:
            jobs.append([])
            rows_of.update(dict.fromkeys(job, jobs[-1]))
        rows_of[row["role_id"]].append(row)

    def on_your_list(rows: list[dict]) -> bool:  # a status, or tier A or B in the previous scan's ranked file
        return any(tracker.standing(changes, records, [r["role_id"]]).status is not None
                   or (_last_ranked(folder, previous or "", [r["role_id"]]) or {}).get("tier") in ("A", "B")
                   for r in rows)
    named = [rows for rows in jobs if on_your_list(rows)]
    others = len(jobs) - len(named)
    closed_block = ""
    if named:
        names = "".join(f"<li>{_esc(rows[0]['title'])} at {_esc(rows[0]['company'])}</li>" for rows in named)
        tail = " ".join(([CLOSED_ALSO.format(_roles(others))] if others else []) + [CLOSED_ALL.format(ranked)])
        closed_block = (f'<div class="closed"><p>{CLOSED_FROM_LIST.format(_roles(len(named)))}</p>'
                        f"<ol>{names}</ol><p>{tail}</p></div>")
    elif others:
        closed_block = (f'<div class="closed"><p>{CLOSED_ONLY.format(_roles(others))} '
                        f'{CLOSED_ALL.format(ranked)}</p></div>')
    foot = (f'<footer class="foot">{closed_block}<p>Tier C roles are in '
            f"<code>{ranked}</code>.</p></footer>")
    archived_now = "".join(  # the saved roles the tool archived on this rerun, named where the reader looks
        f'<p class="lane-note"><b>{_esc(records[i].title)} at {_esc(records[i].company)}</b>'
        f"{ARCHIVED_NOTE.format(date)}</p>" for i in tracker.news(folder, rank_input.scan_date)["archived"])
    lanes = "".join(_lane(status, [card for _, _, card in items], archived_now if status == "saved" else "")
                    for status, items in tracked.items())
    archived = _archived(changes, records)
    note = "" if archived or any(tracked.values()) else f'<p class="rail-note">{RAIL_NOTE}</p>'
    rail_foot = (f'<p class="rail-foot">{archived} archived {"role is" if archived == 1 else "roles are"} '
                 "left off this page.</p>") if archived else ""
    rail = f'<aside class="rail" aria-label="Tracker"><h2>Tracker</h2>{note}{lanes}{rail_foot}</aside>'
    css = fsio.read_text(CSS_PATH)
    return "\n".join([
        "<!doctype html>", '<html lang="en">', "<head>", '<meta charset="utf-8">',
        '<meta name="viewport" content="width=device-width, initial-scale=1">',
        f'<meta http-equiv="Content-Security-Policy" content="{POLICY}">',
        '<meta name="color-scheme" content="light dark">', "<title>Results board</title>",
        f"<style>\n{css.rstrip()}\n</style>", "</head>", "<body>", header,
        f"<main>\n{sections}\n{help_note}\n{foot}\n</main>", rail, "</body>", "</html>", ""])
