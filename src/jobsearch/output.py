"""The ranked files: a Markdown list for reading, JSON for tools and a CSV for spreadsheets.

Purpose: the user's answer to "which jobs first" is a file with the reason first and a link to
apply, plus an honest account of what was filtered out and why, written the same way every time.
Logic: assign_tier gives A, B or C from the config's tier cutoffs (greater than or equal);
role_tier lowers that to the role's tier_cap (a cap only ever lowers a tier and never changes a
score) and is the tier shown and counted everywhere. A role whose tier a cap lowered gets one
"Held at tier B: ..." line after its Tier line; is_held is the one test for a Held line, and
tiered is the one grouping of roles by shown tier. Each A and B block prints the role's
reason_lines: seven labeled lines in one fixed order, Why it fits first, then the Tier
line; a missing fact reads "not stated" in its line and is said once, so there is no Gaps line.
write_ranked sorts the passing roles by score descending, coverage descending, then company,
title and role_id, applies one_per_company and the C collapse (a count plus the top 5), and
writes ranked/ranked-<scan_date>.md, .json and .csv from that one list, plus
ranked/rejected-<scan_date>.json (every filtered-out role and why; no skill reads it). With one_per_company on,
the role kept per company is chosen by shown tier, then score, then the newer posting (a role
with no posted date loses a tie to a dated one), then coverage, title and role_id. A
company with N passing roles (N at least 2) shows "Best of N roles at <company> for you" on the
kept role, then one "Also tier A here: <title>, score <S>. Apply: <link>" line for each other
tier A role there, so no tier A role is hidden; the rest stay in the count. Every funnel count
comes from build_funnel, built once, so the three files agree and the identities in
docs/data-files.md hold. Roles closed since the last scan come from the scan's scan-meta.json.
The ranked md ends with a "Send to career-ops" block (every tier A role as a pipeline line
`- [ ] <link> | <company> | <title>`, text the user copies, no code dependency on career-ops) and
a "Next steps" block naming the letter and review skills; both only
restate the ranking. The same call writes ranked/funnel-<scan_date>.md (summaries.render_funnel,
every funnel count in words) and board.html at the data folder's root (board.render_board, the
same roles and lines as one static page), so rank lists the same seven files. write_ranked also writes ranked/top-<scan_date>.md, the same
Markdown with tiers A and B limited to summaries.NEW_SHOWN entries, one sentence that counts the
entries the ranked file lists beyond them, and an end after the top reasons; the start skill quotes
it. new_roles is the one rule for "new" (its docstring gives the rule); the funnel file's lead, the
board and rank's data.open_board all read it.
Guardrails: posting text is attacker-controlled. clean_text strips control, hidden
and bidirectional characters and em dashes; md_escape makes titles and companies literal
Markdown, the Best of and Also lines included; only https apply links with no whitespace render
as links, in every Apply and Also line; CSV cells that start with =, +, - or @ get an apostrophe
prefix; a career-ops line has its pipes turned to slashes, backticks removed and whitespace
collapsed, and a role without a plain https link is left out and counted. board.html escapes
every posting string with html.escape after clean_text and links only what apply_link accepts.
Descriptions never appear in any output. No file holds a wall-clock timestamp, so the
same inputs give identical bytes, and every file goes through fsio, so a crash or a
second run at the same moment never leaves half a file.
QA checklist: a changed line format needs tests/test_output.py and tests/test_pipeline_tracer.py
updated in the same commit, the Why it fits line must lead the block (before the Tier and Apply
lines), and a changed file shape needs docs/data-files.md in the same commit.
"""

from __future__ import annotations

import csv
import dataclasses
import io
import re
import unicodedata
from datetime import date
from functools import lru_cache
from pathlib import Path

from jobsearch import criteria_store, dedupe, fsio, locations, paths, roles_store
from jobsearch.roles_store import RankInput
from jobsearch.scoring import ScoredRole, score_all


def assign_tier(score: int, criteria: dict) -> str:
    tiers = sorted(criteria["tiers"], key=lambda t: -t["min_score"])
    for tier in tiers:
        if score >= tier["min_score"]:
            return str(tier["id"])
    return str(tiers[-1]["id"])


_TIER_RANK = {"A": 0, "B": 1, "C": 2}


def role_tier(role: ScoredRole, criteria: dict) -> str:
    """The tier a role is shown in: its score's tier, lowered to the role's cap when the cap ranks
    below it. A cap only ever lowers a tier, and never changes the score."""
    tier = assign_tier(role.score, criteria)
    cap = role.tier_cap
    if cap is not None and _TIER_RANK.get(cap, 0) > _TIER_RANK.get(tier, 0):
        return cap
    return tier


def is_held(role: ScoredRole, tier: str, criteria: dict) -> bool:
    """True when the role is shown in a lower tier than its score earns, because a cap held it."""
    return assign_tier(role.score, criteria) != tier


def tiered(ordered: list[ScoredRole], criteria: dict) -> dict[str, list[ScoredRole]]:
    """The roles under the tier each is shown in, in the order given."""
    by_tier: dict[str, list[ScoredRole]] = {"A": [], "B": [], "C": []}
    for role in ordered:
        by_tier[role_tier(role, criteria)].append(role)
    return by_tier


# Characters that hide or reorder text are removed by Unicode category, not by a hand list, so a
# character added to Unicode later is still caught: control (Cc, newline stays), format (Cf:
# zero-width, bidirectional, soft hyphen, word joiner, deprecated format, tag characters, byte
# order mark), private use (Co) and surrogates (Cs). Variation selectors are marks (Mn), so they
# are listed, as are the tag block's unassigned code points.
_HIDDEN_CATEGORIES = frozenset({"Cc", "Cf", "Co", "Cs"})
_HIDDEN_RANGES = ((0x180B, 0x180F), (0xFE00, 0xFE0F), (0xE0000, 0xE007F), (0xE0100, 0xE01EF))
# Unicode line breaks that str.splitlines() honors but a text line does not: they become a newline.
_LINE_BREAKS = {"\u0085": "\n", "\u2028": "\n", "\u2029": "\n"}
_MD_SPECIAL = re.compile(r"([\\`*_{}\[\]()#+!|<>&])")
_TITLE_FAMILY = "title_family"
_TITLE_FAMILY_LABEL = "Title outside your approved families"


@lru_cache(maxsize=4096)
def _is_hidden(char: str) -> bool:
    if char == "\n":
        return False
    if unicodedata.category(char) in _HIDDEN_CATEGORIES:
        return True
    code = ord(char)
    return any(low <= code <= high for low, high in _HIDDEN_RANGES)


def clean_text(text: str) -> str:
    """Strip hidden and control characters, use hyphens for em dashes, and normalize to NFC.

    U+0085, U+2028 and U+2029 become a newline first, so they neither join two words nor survive
    to split a JSONL line in a reader that uses str.splitlines().
    """
    for separator, newline in _LINE_BREAKS.items():
        text = text.replace(separator, newline)
    visible = "".join(char for char in text if not _is_hidden(char))
    return unicodedata.normalize("NFC", visible.replace("\u2014", "-"))


SHOWN_CHARS = 120


def shown(value: str) -> str:
    """A value safe to print in a message: cleaned, on one line, and cut to SHOWN_CHARS characters."""
    cleaned = " ".join(clean_text(value).split())
    return cleaned if len(cleaned) <= SHOWN_CHARS else cleaned[:SHOWN_CHARS].rstrip() + "..."


def md_escape(text: str) -> str:
    """Posting text as literal Markdown: one line, with every syntax character escaped."""
    one_line = " ".join(clean_text(text).split())
    return _MD_SPECIAL.sub(r"\\\1", one_line)


def apply_link(url: str) -> str:
    """The Markdown for an apply link: a link for a plain https URL, a sentence otherwise."""
    cleaned = clean_text(url)
    if cleaned.startswith("https://") and not re.search(r"[\s<>]", cleaned):
        return f"<{cleaned}>"
    return "Apply link not available; open the posting from the company's careers page."


def funnel_line(*, scanned: int, pasted: int, passed: int, a: int, b: int, c: int) -> str:
    """The one-line funnel, for example "412 scanned, 120 passed filters, 9 A, 22 B, 89 C"."""
    parts = [f"{scanned} scanned"]
    if pasted:
        parts.append(f"{pasted} pasted")
    parts += [f"{passed} passed filters", f"{a} A", f"{b} B", f"{c} C"]
    return ", ".join(parts)


def build_funnel(rank_input: RankInput, scored: list[ScoredRole], criteria: dict) -> dict:
    """Every funnel count, built once so the Markdown, JSON and CSV agree (docs/data-files.md).

    scored is the list output.merge_places returns, as rank_folder builds it; criteria-test merges
    before it calls this."""
    # From the filters on, counts are jobs: an entry merge_places made for a job posted in several
    # places counts once, at its role_tier, and a job function_review hid counts once
    # (rejection_counts). Their other postings join duplicates_merged, so the identities in
    # docs/data-files.md hold.
    passing = [s for s in scored if s.rejected is None]
    tiers = {"A": 0, "B": 0, "C": 0}
    for role in passing:
        tiers[role_tier(role, criteria)] += 1
    rejected = sum(e["count"] for e in rejection_counts(scored))
    other_places = sum(len(s.places) - 1 for s in passing if s.places)
    other_hidden = sum(1 for s in scored if s.rejected is not None) - rejected
    return {
        "scanned": rank_input.fetched_total,
        "carried": rank_input.carried_total,
        "pasted": rank_input.pasted_total,
        "duplicates_merged": rank_input.duplicates_merged + other_places + other_hidden,
        "title_gate_dropped": rank_input.title_gate_dropped,
        "rejected_by_filters": rejected,
        "passed": len(passing),
        "tiers": tiers,
    }


def funnel_text(funnel: dict) -> str:
    tiers = funnel["tiers"]
    return funnel_line(scanned=funnel["scanned"], pasted=funnel["pasted"],
                       passed=funnel["passed"], a=tiers["A"], b=tiers["B"], c=tiers["C"])


def rejection_counts(scored: list[ScoredRole]) -> list[dict]:
    """Hard-filter rejections by filter, most first, then by filter id. A job function_review hid
    counts once, however many places it is posted in; every other rejection counts each posting."""
    counts: dict[str, dict] = {}
    hidden_jobs: set[str] = set()
    for role in scored:
        if role.rejected is None:
            continue
        if role.rejected.filter_id == "function_review":
            job = dedupe.role_key(role.company, role.title)
            if job in hidden_jobs:
                continue
            hidden_jobs.add(job)
        entry = counts.setdefault(role.rejected.filter_id, {
            "filter_id": role.rejected.filter_id, "label": role.rejected.label, "count": 0})
        entry["count"] += 1
    return sorted(counts.values(), key=lambda e: (-e["count"], e["filter_id"]))


def top_reasons(rejections: list[dict], title_gate_dropped: int, limit: int = 3) -> list[dict]:
    """The reasons roles disappeared, with the scan's title-gate drops counted as title_family."""
    merged = {e["filter_id"]: dict(e) for e in rejections}
    if title_gate_dropped:
        entry = merged.setdefault(_TITLE_FAMILY, {"filter_id": _TITLE_FAMILY, "count": 0})
        entry["count"] += title_gate_dropped
        entry["label"] = _TITLE_FAMILY_LABEL
    return sorted(merged.values(), key=lambda e: (-e["count"], e["filter_id"]))[:limit]


def postings(n: int) -> str:
    return "1 posting" if n == 1 else f"{n} postings"


def jobs(n: int) -> str:
    return "1 job" if n == 1 else f"{n} jobs"


def reason_line(reason: dict) -> str:
    """One filtered-out reason with its unit: postings, except the reason read from the description,
    which counts jobs (rejection_counts counts a job once however many places it is posted in)."""
    n = reason["count"]
    unit = jobs(n) if reason["filter_id"] == "function_review" else postings(n)
    return f"- {md_escape(str(reason['label']))}: {unit}"


def scan_meta(folder: Path, scan_date: str) -> dict:
    """The parsed scan-meta.json of one scan; {} when it is missing, unreadable or not an object."""
    try:
        path = folder / paths.LAYOUT["scans"] / scan_date / "scan-meta.json"
        meta = fsio.read_json(path)
    except (OSError, ValueError):
        return {}
    return meta if isinstance(meta, dict) else {}


def closed_roles(folder: Path, scan_date: str) -> list[dict]:
    """The roles the scan found closed, from its scan-meta.json, sorted for stable output."""
    found = scan_meta(folder, scan_date).get("closed_roles")
    rows = [{"role_id": str(r.get("role_id", "")), "company": str(r.get("company", "")),
             "title": str(r.get("title", ""))} for r in found or [] if isinstance(r, dict)]
    return sorted(rows, key=lambda r: (r["company"], r["title"], r["role_id"]))


ROLE_BREAK = "### "
C_TOP = 5
CSV_COLUMNS = ("tier", "score", "coverage", "provisional", "company", "title", "locations",
               "last_seen", "url_apply", "reason", "gaps", "role_id", "criteria_version")
BOARD_NOTE = "These boards lean toward tech and mid-market companies."
NONE_THIS_TIME = "None this time."
NO_PLACE = "Location not stated"
NO_ROLES_PASSED = "No roles passed your filters in this scan."
NO_TIER_A = "No tier A roles this time."
CAREER_OPS_INTRO = ("These are your tier A roles as career-ops pipeline lines. Paste any one link "
                    "into a career-ops session, or add the lines under the Pending heading of "
                    "career-ops' data/pipeline.md and run its pipeline mode.")
NEXT_STEPS = ("Write a cover letter in your own words for any role with "
              "/job-search-prioritizer:letter.",
              "Mark whether a ranking was right with /job-search-prioritizer:review.")


def _ordered(scored: list[ScoredRole]) -> list[ScoredRole]:
    passing = [s for s in scored if s.rejected is None]
    return sorted(passing, key=lambda s: (-s.score, -s.coverage, s.company, s.title, s.role_id))


def merge_places(scored: list[ScoredRole], criteria: dict) -> list[ScoredRole]:
    """One entry for one company and title posted at several sets of places.

    The lead is the member _pick_key puts first, so its score, tier and reason lines are its own;
    its places hold every member, lead first and then in ranked order; its first_seen is the
    earliest among them, so adding a place never makes a role new. Rejected and single roles pass
    through, and the result is sorted by role_id as score_all's is."""
    groups: dict[str, list[ScoredRole]] = {}
    merged = [r for r in scored if r.rejected is not None]
    for role in scored:
        if role.rejected is None:
            groups.setdefault(dedupe.role_key(role.company, role.title), []).append(role)
    for members in groups.values():
        if len(members) == 1:
            merged += members
            continue
        lead = min(members, key=lambda r: _pick_key(r, criteria))
        rest = [m for m in _ordered(members) if m is not lead]
        merged.append(dataclasses.replace(
            lead, first_seen=min(m.first_seen for m in members), places=[lead, *rest]))
    return sorted(merged, key=lambda r: r.role_id)


def distinct_places(role: ScoredRole) -> list[tuple[str, str]]:
    """The distinct places of a role posted in several places, as (text, apply link) pairs, lead first.

    Both writers call this, so the ranked file and the board agree. Each text is read with
    locations.parse_location, so "Chicago, IL" and "Chicago, Illinois, United States" are one
    place, and a bare country written without remote folds into a remote place of the same
    country, whose text is the one shown. A text that names no readable place is compared by its
    own folded text. Each place is kept once, as the first posting to name it wrote it, unescaped
    (each writer escapes it). Returns [] when the postings name fewer than two places."""
    texts = [(text, m.url_apply) for m in role.places for text in (m.locations or [NO_PLACE])]
    read = [(text, url, locations.parse_location(text)) for text, url in texts]

    def bare(place: locations.Place) -> bool:
        return bool(place.country) and not (place.region or place.city or place.zone)

    remote_countries = {p.country for _, _, found in read for p in found if bare(p) and p.remote}
    kept: list[tuple[str, str]] = []
    seen: set[tuple] = set()
    for text, url, found in read:
        keys = {("country", p.country) if bare(p) else ("place", p)
                for p in found if not (bare(p) and not p.remote and p.country in remote_countries)}
        if not found:
            keys = {("text", " ".join(text.casefold().split()))}
        if keys - seen:
            kept.append((text, url))
            seen |= keys
    return kept if len(kept) > 1 else []


def new_roles(folder: Path, rank_input: RankInput, scored: list[ScoredRole], criteria: dict
              ) -> tuple[str | None, list[ScoredRole]]:
    """(the previous scan's date or None, the new tier A then tier B roles), the one rule for "new".

    A role is new when no earlier scan has shown it. With no earlier scan (previous is None) every
    tier A and B role is new. Otherwise a role is new when its first_seen is on or after the scan
    date, both ISO YYYY-MM-DD strings the engine wrote, so plain string order is date order; and,
    on a second or later scan of a date (rank_input.seen_today is a set, so previous is the scan
    date itself), none of its places is in seen_today, the roles an earlier scan of the date found
    and the postings pasted on it. A repost is never new, and neither is a role whose status, read
    over its job and every place of the entry, is anything but none or saved, or whose status was
    set on another posting of its job or on the role it reposts: a role the user has applied to is
    no longer news. Each tier keeps the engine's sort. The shown tier
    decides, so a role a cap held at B is a B role."""
    from jobsearch import tracker  # here, not at the top: tracker imports this module

    seen_today = rank_input.seen_today
    previous = (rank_input.scan_date if seen_today is not None
                else roles_store.previous_scan_date(folder, rank_input.scan_date))
    by_tier = tiered(_ordered(scored), criteria)
    changes, roles = tracker.read_changes(folder)[0], roles_store.load_roles(folder)

    def is_new(role: ScoredRole) -> bool:
        ids = [p.role_id for p in role.places] or [role.role_id]
        stand = tracker.standing(changes, roles, ids)
        return (role.repost_of is None and stand.status in (None, "saved") and not stand.carried
                and (previous is None or role.first_seen >= rank_input.scan_date)
                and (seen_today is None or seen_today.isdisjoint(ids)))

    return previous, [r for tier in ("A", "B") for r in by_tier[tier] if is_new(r)]


def since_words(previous: str, scan_date: str) -> str:
    """The words before the earlier scan's date: its own day is "your earlier scan on", an earlier one "the scan of"."""
    return "your earlier scan on" if previous == scan_date else "the scan of"


def _newer_first(role: ScoredRole) -> int:
    """A sort key where a later posted date sorts first and a missing or unreadable date sorts
    last, so an unknown age is never called newer. Only the date part is compared."""
    if role.posted:
        try:
            return -date.fromisoformat(role.posted[:10]).toordinal()
        except ValueError:
            pass
    return 0


def _pick_key(role: ScoredRole, criteria: dict) -> tuple:
    """Which role is kept for a company: shown tier, then score, then the newer posting, then
    coverage, title and role_id. Company is not in the key: the roles share it."""
    return (_TIER_RANK[role_tier(role, criteria)], -role.score, _newer_first(role),
            -role.coverage, role.title, role.role_id)


def _one_per_company_on(criteria: dict) -> bool:
    one = criteria.get("one_per_company")
    return isinstance(one, dict) and one.get("enabled") is True


def _display_plan(ordered: list[ScoredRole], criteria: dict
                  ) -> tuple[dict[str, tuple[bool, int]], dict[str, list[ScoredRole]]]:
    """(role_id -> (shown, more_at_company), kept role_id -> its other tier A roles).

    One role per company is kept when one_per_company is on; more_at_company is
    the number of other passing roles at the company, and the other tier A roles come back in the
    ranking order so the block can name each of them. The C collapse follows.
    """
    collapse = _one_per_company_on(criteria)
    groups: dict[str, list[ScoredRole]] = {}
    for role in ordered:
        groups.setdefault(role.company.casefold(), []).append(role)
    more = {r.role_id: 0 for r in ordered}
    shown = {r.role_id: True for r in ordered}
    also: dict[str, list[ScoredRole]] = {}
    if collapse:
        for group in groups.values():
            # A role held at B by its cap never hides an open tier A role at the same company,
            # because the shown tier leads the key.
            best = min(group, key=lambda r: _pick_key(r, criteria))
            more[best.role_id] = len(group) - 1
            for role in group:
                if role is not best:
                    shown[role.role_id] = False
            others = [r for r in group if r is not best and role_tier(r, criteria) == "A"]
            if others:
                also[best.role_id] = others
    seen_c = 0
    for role in ordered:
        if shown[role.role_id] and role_tier(role, criteria) == "C":
            seen_c += 1
            if seen_c > C_TOP:
                shown[role.role_id] = False
    return {r.role_id: (shown[r.role_id], more[r.role_id]) for r in ordered}, also


def tier_line(role: ScoredRole, tier: str) -> str:
    """The "Tier A, score 91" line, with the provisional marker when the role is provisional.
    The ranked Markdown and the results board both print it from here."""
    marker = (f", provisional (based on {role.coverage} percent of your criteria)"
              if role.provisional else "")
    return f"Tier {tier}, score {role.score}{marker}"


def _role_block(role: ScoredRole, tier: str, more: int, held: bool = False,
                also: list[ScoredRole] | None = None) -> list[str]:
    lines = [f"{ROLE_BREAK}{md_escape(role.title)} at {md_escape(role.company)}", ""]
    # The labels are code constants and only the text is escaped, so a posting cannot
    # change a label or start a new line.
    lines += [f"{label}: {md_escape(text)}" for label, text in role.reason_lines]
    lines.append(tier_line(role, tier))
    if role.repost_of:
        lines.append(f"Reposted, first seen {clean_text(role.first_seen)}.")
    if places := distinct_places(role):
        lines.append(f"Posted in {len(places)} locations: "
                     + "; ".join(md_escape(text) for text, _ in places) + ".")
    if held:
        lines.append(f"Held at tier {tier}: " + md_escape("; ".join(role.cap_reasons)) + ".")
    if more:
        # The shown role says it is the best of the company's passing roles, and each
        # other tier A role there gets one short line, so no tier A role is hidden.
        lines.append(f"Best of {more + 1} roles at {md_escape(role.company)} for you")
        lines += [f"Also tier A here: {md_escape(other.title)}, score {other.score}. "
                  f"Apply: {apply_link(other.url_apply)}" for other in also or []]
    lines += [f"Last seen open: {clean_text(role.last_seen)}",
              f"Apply: {apply_link(role.url_apply)}", ""]
    return lines


def _career_ops_line(role: ScoredRole) -> str | None:
    """One career-ops pipeline line, "- [ ] <link> | <company> | <title>", or None when the role
    has no link another tool can safely take. The text sits in a fenced block the user copies, so
    it must stay on one line and cannot hold a column separator or a fence: a pipe becomes a
    slash, backticks go, whitespace collapses. A link counts only when apply_link accepts it and
    it holds no pipe or backtick (either would shift a column or close the fence)."""
    link = apply_link(role.url_apply)
    if not link.startswith("<"):
        return None
    url = link[1:-1]
    if "|" in url or "`" in url:
        return None

    def cell(text: str) -> str:
        return " ".join(clean_text(text).replace("`", "").split()).replace("|", "/")

    return f"- [ ] {url} | {cell(role.company)} | {cell(role.title)}"


def _career_ops_lines(tier_a: list[ScoredRole], plan: dict, also: dict[str, list[ScoredRole]]
                      ) -> list[str]:
    """The `## Send to career-ops` block: every shown tier A role, then its "Also tier A here"
    siblings, in the order the A section prints them. Reads the plan; never changes it."""
    roles: list[ScoredRole] = []
    for role in tier_a:
        if plan[role.role_id][0]:
            roles.append(role)
            roles += also.get(role.role_id, [])
    items = [_career_ops_line(r) for r in roles]
    lines = [item for item in items if item is not None]
    left_out = len(items) - len(lines)
    out = ["## Send to career-ops", "", CAREER_OPS_INTRO, ""]
    if not roles:
        return out + [NO_TIER_A, ""]
    if lines:
        out += ["```text", *lines, "```", ""]
    if left_out:
        noun = ("tier A role has" if left_out == 1 else "tier A roles have")
        verb = "is" if left_out == 1 else "are"
        out += [f"{left_out} {noun} no usable apply link and {verb} left out.", ""]
    return out


def _c_line(role: ScoredRole) -> str:
    return (f"- {md_escape(role.title)} at {md_escape(role.company)}, score {role.score}. "
            f"{md_escape(role.reason_text)} Apply: {apply_link(role.url_apply)}")


def _count_line(roles: list[ScoredRole], plan: dict, listed: set[str], collapse: bool) -> str:
    """The count line for a tier. The count is every role in the tier, as the funnel counts
    it; the clause says how many one_per_company hid behind a listed company; the number after
    Top is the number of roles listed below it. An A or B tier prints this line only when all its
    roles are hidden, so "None this time." means the tier is empty."""
    shown = sum(1 for r in roles if plan[r.role_id][0])
    hidden = sum(1 for r in roles if not plan[r.role_id][0]
                 and r.company.casefold() in listed) if collapse else 0
    why = (f", {hidden} not shown because " + ("its company is" if hidden == 1 else "their company is")
           + " already listed") if hidden else ""
    top = f" Top {shown}:" if shown else ""
    return f"{len(roles)} {'role' if len(roles) == 1 else 'roles'}{why}.{top}"


def _rest_line(left_out: int, hidden: int, scan_date: str) -> str:
    """The limited view's line about the tier A and B roles it does not print: the entries the
    ranked file lists beyond it, then the roles one_per_company lists under their company's entry.
    The entries printed plus both counts are the funnel's tier A plus tier B. The last sentence
    names the two places that list those roles one by one: the board lists every tier A and B role
    (tier C stays off it, and a role the user archived is only counted there), the CSV every role."""
    stem = f"ranked/ranked-{md_escape(scan_date)}"
    parts = []
    if left_out:
        parts.append(f"{left_out} more tier A and B roles are listed in full in {stem}.md."
                     if left_out > 1 else f"1 more tier A or B role is listed in full in {stem}.md.")
    if hidden:
        if left_out:
            who = "1 other is" if hidden == 1 else f"{hidden} others are"
        else:
            who = ("1 more tier A or B role is" if hidden == 1
                   else f"{hidden} more tier A and B roles are")
        parts.append(f"{who} not listed in full, because a company is listed once, with its best role.")
    return " ".join([*parts, f"Every tier A and B role is on your board and in {stem}.csv."])


def _markdown(rank_input: RankInput, ordered: list[ScoredRole], plan: dict,
              also: dict[str, list[ScoredRole]], funnel: dict, reasons: list[dict],
              closed: list[dict], criteria: dict, limit: int | None = None) -> str:
    """The ranked Markdown. With a limit, tiers A and B print at most that many entries between
    them, one line counts the rest, and the text ends after the top reasons."""
    meanings = {t["id"]: str(t.get("meaning", "")) for t in criteria["tiers"]}
    by_tier = tiered(ordered, criteria)
    lines = ["# Ranked roles", "",
             f"Scoring config version {clean_text(str(criteria['criteria_version']))}. "
             f"Scan date {clean_text(rank_input.scan_date)}.", BOARD_NOTE, ""]
    if not ordered:
        lines += [NO_ROLES_PASSED, ""]
    listed = {r.company.casefold() for r in ordered if plan[r.role_id][0]}
    collapse = _one_per_company_on(criteria)
    printed = left_out = 0
    for tier in ("A", "B"):
        lines += [f"## {tier}", "", md_escape(meanings.get(tier, "")), ""]
        shown = [r for r in by_tier[tier] if plan[r.role_id][0]]
        if not by_tier[tier]:
            lines += [NONE_THIS_TIME, ""]
        elif not shown:
            lines += [_count_line(by_tier[tier], plan, listed, collapse), ""]
        for role in shown:
            if limit is not None and printed >= limit:
                left_out += 1
                continue
            printed += 1
            held = is_held(role, tier, criteria)
            lines += _role_block(role, tier, plan[role.role_id][1], held, also.get(role.role_id))
    hidden = sum(1 for tier in ("A", "B") for r in by_tier[tier] if not plan[r.role_id][0])
    if limit is not None and (left_out or hidden):
        lines += [_rest_line(left_out, hidden, rank_input.scan_date), ""]
    c_head = _count_line(by_tier["C"], plan, listed, collapse) if by_tier["C"] else "0 roles."
    lines += ["## C", "", md_escape(meanings.get("C", "")), "", c_head, ""]
    top_c = [r for r in by_tier["C"] if plan[r.role_id][0]]
    lines += [_c_line(r) for r in top_c] + ([""] if top_c else [])
    lines += ["## Funnel", "", funnel_text(funnel), ""]
    if reasons:
        lines += ["Top reasons roles were filtered out:"]
        lines += [reason_line(r) for r in reasons] + [""]
    if limit is not None:
        return "\n".join(lines)
    if closed:
        noun = "role" if len(closed) == 1 else "roles"
        lines += ["## Closed roles", "", f"{len(closed)} {noun} closed since your last scan", ""]
        lines += [f"- {md_escape(r['title'])} at {md_escape(r['company'])}" for r in closed]
        lines += [""]
    lines += _career_ops_lines(by_tier["A"], plan, also)
    lines += ["## Next steps", "", *[f"- {step}" for step in NEXT_STEPS], ""]
    return "\n".join(lines)


def _json_payload(rank_input: RankInput, scored: list[ScoredRole], ordered: list[ScoredRole],
                  plan: dict, funnel: dict, closed: list[dict], criteria: dict,
                  changes: list, roles: dict) -> dict:
    from jobsearch import tracker  # here, not at the top: tracker imports this module

    return {
        "schema_version": 1,
        "criteria_version": criteria["criteria_version"],
        "scan_date": rank_input.scan_date,
        "funnel": funnel,
        "rejections": rejection_counts(scored),
        "closed_since_last": [{k: clean_text(v) for k, v in r.items()} for r in closed],
        "roles": [
            {
                "role_id": r.role_id, "tier": role_tier(r, criteria), "score": r.score,
                "coverage": r.coverage, "provisional": r.provisional,
                "tier_cap": r.tier_cap, "cap_reasons": [clean_text(c) for c in r.cap_reasons],
                "company": clean_text(r.company), "title": clean_text(r.title),
                "locations": [clean_text(x) for x in r.locations],
                "url_apply": clean_text(r.url_apply), "first_seen": r.first_seen,
                "last_seen": r.last_seen, "source": r.source,
                "reason_text": clean_text(r.reason_text), "gaps": [clean_text(g) for g in r.gaps],
                "shown": plan[r.role_id][0],
                "more_at_company": plan[r.role_id][1],
                "tracked": tracker.standing(changes, roles, [p.role_id for p in r.places] or [r.role_id]).status,
                "repost_of": r.repost_of,
                "places": [{"role_id": m.role_id, "locations": [clean_text(x) for x in m.locations],
                            "url_apply": clean_text(m.url_apply)} for m in r.places],
                "reason_lines": [[label, clean_text(text)] for label, text in r.reason_lines],
            }
            for r in ordered
        ],
    }


def _rejected_payload(rank_input: RankInput, scored: list[ScoredRole]) -> dict:
    """Why each filtered-out role is not listed, for the user who asks "where is job X?". No skill
    reads it, so the ranked JSON the skills load stays small."""
    return {
        "schema_version": 1,
        "scan_date": rank_input.scan_date,
        "rejected": [
            {
                "role_id": r.role_id, "company": clean_text(r.company),
                "title": clean_text(r.title), "filter_id": r.rejected.filter_id,
                "reason": clean_text(r.rejected.reason),
            }
            for r in sorted(scored, key=lambda s: s.role_id) if r.rejected is not None
        ],
    }


_CSV_BOM = b"\xef\xbb\xbf"


def _csv_cell(text: str) -> str:
    """Cell text, prefixed with an apostrophe when a spreadsheet would read it as a formula."""
    cleaned = clean_text(text)
    return "'" + cleaned if cleaned.lstrip()[:1] in ("=", "+", "-", "@") else cleaned


def _csv(ordered: list[ScoredRole], criteria: dict) -> str:
    buffer = io.StringIO()
    writer = csv.writer(buffer, lineterminator="\n")
    writer.writerow(CSV_COLUMNS)
    for r in ordered:
        writer.writerow([
            role_tier(r, criteria), r.score, r.coverage, "true" if r.provisional else "false",
            _csv_cell(r.company), _csv_cell(r.title), _csv_cell("; ".join(r.locations)),
            r.last_seen, _csv_cell(r.url_apply), _csv_cell(r.reason_text),
            _csv_cell("; ".join(r.gaps)), r.role_id, criteria["criteria_version"],
        ])
    return buffer.getvalue()


def write_ranked(folder: Path, rank_input: RankInput, scored: list[ScoredRole],
                 criteria: dict) -> list[str]:
    """Write the three ranked files, the top view, the funnel file, the rejected list and
    board.html from one scored list; returns their data-folder paths, sorted. rank calls this one
    writer, so the seven files cannot disagree."""
    from jobsearch import board, summaries, tracker  # here, not at the top: all three import this module

    ordered = _ordered(scored)
    plan, also = _display_plan(ordered, criteria)
    funnel = build_funnel(rank_input, scored, criteria)
    reasons = top_reasons(rejection_counts(scored), rank_input.title_gate_dropped)
    closed = closed_roles(folder, rank_input.scan_date)
    ranked = paths.LAYOUT["ranked"]
    stem = f"{ranked}/ranked-{rank_input.scan_date}"
    fsio.write_text_atomic(folder / f"{stem}.md", _markdown(
        rank_input, ordered, plan, also, funnel, reasons, closed, criteria))
    top_path = f"{ranked}/top-{rank_input.scan_date}.md"
    fsio.write_text_atomic(folder / top_path, _markdown(
        rank_input, ordered, plan, also, funnel, reasons, closed, criteria,
        limit=summaries.NEW_SHOWN))
    fsio.write_json_atomic(folder / f"{stem}.json", _json_payload(
        rank_input, scored, ordered, plan, funnel, closed, criteria, tracker.read_changes(folder)[0],
        roles_store.load_roles(folder)))
    # Only the CSV carries a byte order mark: Excel on Windows needs it to read accents as UTF-8.
    # The same bytes come out on every OS, and readers open the file with utf-8-sig.
    fsio.write_bytes_atomic(folder / f"{stem}.csv", _CSV_BOM + _csv(ordered, criteria).encode("utf-8"))
    # Not named ranked-*.json: newest_ranked_json, notices and progress glob that pattern. Written
    # on every rank, an empty list included, so a re-rank never leaves a stale list behind.
    rejected_path = f"{ranked}/rejected-{rank_input.scan_date}.json"
    fsio.write_json_atomic(folder / rejected_path, _rejected_payload(rank_input, scored))
    funnel_path = f"{ranked}/funnel-{rank_input.scan_date}.md"
    fsio.write_text_atomic(folder / funnel_path,
                           summaries.render_funnel(folder, rank_input, scored, criteria))
    board_path = paths.LAYOUT["board"]
    fsio.write_text_atomic(folder / board_path,
                           board.render_board(folder, rank_input, scored, criteria))
    return sorted([board_path, funnel_path, f"{stem}.csv", f"{stem}.json", f"{stem}.md",
                   rejected_path, top_path])


def rank_folder(folder: Path) -> tuple[RankInput, list[ScoredRole], dict, list[str]]:
    """Score the latest scan against the criteria and write the seven ranked files. rank and track
    both call this, so the files and the board are rebuilt one way. Returns the rank input, the
    scored roles, the criteria and the data-folder paths written."""
    criteria = criteria_store.load_criteria(folder)
    rank_input = roles_store.load_rankable(folder)
    scored = merge_places(
        score_all(rank_input.facts, criteria, date.fromisoformat(rank_input.scan_date)), criteria)
    return rank_input, scored, criteria, write_ranked(folder, rank_input, scored, criteria)
