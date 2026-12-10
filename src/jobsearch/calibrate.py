"""Tier cutoffs proposed from the user's own results.

Purpose: fixed cutoffs tuned to one person put a stranger's whole list in tier C,
so the cutoffs come from the shape of the user's own passing roles.
Logic: passing_with_caps lists one (best score, best open score) pair for every job that passed the
hard filters, provisional postings included: a job is a company and title (dedupe.role_key, the key
output.merge_places merges the ranked list on), its best score is the highest of its postings, and
its best open score is the highest among its postings no cap holds at B, or None when a cap holds
every one. So a job counts once, in the tier of its best posting, the tier output.role_tier gives
the entry merge_places makes for it: tier A when its best open score reaches the A cutoff,
otherwise tier B when its best score reaches the B cutoff. Sorted high to low. propose first picks
cutoffs by share, as before: the B cutoff so about A_SHARE plus B_SHARE of all passing jobs are A
or B, and the A cutoff from the open scores, so about A_SHARE of all passing jobs can still be A
when caps hold high scorers at B. The B cutoff is never dragged down for that: the A cutoff has a
floor one above it, so tier A may be small or empty, and Proposal.caps_dominate says so
(criteria-test prints CAPS_DOMINATE). With no capped jobs that is the old all-jobs pick. Then
A_TARGET and B_TARGET cap the tiers (_cap): when tier A would hold more than A_TARGET jobs, the A
cutoff rises to the lowest score at which it holds A_TARGET or fewer, or to the top score when
that score alone holds more; then the B cutoff does the same for B_TARGET over the scores below
the A cutoff. Below the caps the proposal is the share rule unchanged. A job a cap holds at B
counts in tier B at or above the A cutoff and no B cutoff can move it, so tier B can pass B_TARGET
when such jobs alone do. The indexes use exact fractions over the number of jobs, so no float
rounding moves a cutoff. A score equal to a cutoff lands in that tier, so ties at a cutoff all go
to the higher tier. counts_at counts the jobs in each tier at any pair of cutoffs and agrees with
output.role_tier. Both take the job pairs passing_with_caps gives. accept writes the user's chosen
integers into the tiers through criteria_store.save_new_version (so criteria_version bumps and
the old config is kept) and records them in config/calibration.json.
Guardrails: all arithmetic is Python, never the model. A proposal is None with no passing jobs.
accept refuses a non-integer, a value outside 1 to 100, and an A cutoff not above the B cutoff,
before anything is written. The tier C cutoff stays 0 and the tier meanings are kept.
QA checklist: a changed share needs the unit cases in tests/test_calibrate.py; a changed
calibration.json shape needs docs/data-files.md updated in the same commit.
"""

from __future__ import annotations

import copy
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import date
from fractions import Fraction
from math import ceil
from pathlib import Path

from jobsearch import criteria_store, dedupe, fsio, paths, roles_store, scoring
from jobsearch.errors import UserError
from jobsearch.roles_store import RankInput
from jobsearch.scoring import ScoredRole

A_SHARE = Fraction(1, 10)
B_SHARE = Fraction(1, 4)
A_TARGET = 25  # the most jobs a person is shown in tier A and the most in tier B, whole-number
B_TARGET = 75  # scores permitting; a measured scan confirms both
SCHEMA_VERSION = 1
LOWEST_CUTOFF = 1
HIGHEST_CUTOFF = 100
CAPS_DOMINATE = ("Many of your top-scoring roles are held at tier B because they name none of your "
                 "skills, are off your level, were posted a long time ago or have too little "
                 "detail to score fully, so tier A is small.")


class CalibrationError(UserError):
    """The cutoffs cannot be calibrated or accepted. Message is plain English."""


@dataclass(frozen=True)
class Proposal:
    a_min: int
    b_min: int
    counts: dict[str, int]
    passing: int
    caps_dominate: bool = False  # caps held so many top scorers at B that tier A is small or empty


def score_latest(folder: Path) -> tuple[dict, RankInput, list[ScoredRole]]:
    """The config, the latest scan and every role scored against it."""
    criteria = criteria_store.load_criteria(folder)
    rank_input = roles_store.load_rankable(folder)
    scored = scoring.score_all(
        rank_input.facts, criteria, date.fromisoformat(rank_input.scan_date))
    return criteria, rank_input, scored


def _order(pair: tuple[int, int | None]) -> tuple:
    """High score first, open before capped at equal scores, then the higher open score."""
    score, open_score = pair
    return (-score, open_score is None, -(open_score or 0))


def passing_with_caps(scored: list[ScoredRole]) -> list[tuple[int, int | None]]:
    """(best score, best open score or None) for every passing job, one pair for each job."""
    jobs: dict[str, list[ScoredRole]] = {}
    for role in scored:
        if role.rejected is None:
            jobs.setdefault(dedupe.role_key(role.company, role.title), []).append(role)
    pairs = [(max(r.score for r in postings),
              max((r.score for r in postings if r.tier_cap is None), default=None))
             for postings in jobs.values()]
    return sorted(pairs, key=_order)


def counts_at(items: Sequence[tuple[int, int | None]], a_min: int, b_min: int) -> dict[str, int]:
    """Jobs per tier. A job whose best open score is below the A cutoff counts as B."""
    a = sum(1 for _, open_score in items if open_score is not None and open_score >= a_min)
    ab = sum(1 for score, _ in items if score >= b_min)
    return {"A": a, "B": ab - a, "C": len(items) - ab}


def _cap(pairs: list[tuple[int, int | None]], a_min: int, b_min: int) -> tuple[int, int]:
    """Raise the A cutoff, then the B cutoff, until each tier holds its target or one score."""
    if counts_at(pairs, a_min, b_min)["A"] > A_TARGET:
        above = sorted({o for _, o in pairs if o is not None and o > a_min})
        if above:
            a_min = next((s for s in above if counts_at(pairs, s, b_min)["A"] <= A_TARGET),
                         above[-1])
    if counts_at(pairs, a_min, b_min)["B"] > B_TARGET:
        between = sorted({score for score, _ in pairs if b_min < score < a_min})
        if between:
            b_min = next((s for s in between if counts_at(pairs, a_min, s)["B"] <= B_TARGET),
                         between[-1])
    return a_min, b_min


def propose(items: Sequence[tuple[int, int | None]]) -> Proposal | None:
    if not items:
        return None
    pairs = sorted(items, key=_order)
    n = len(pairs)
    a_index = max(1, ceil(A_SHARE * n))
    b_index = min(n, max(a_index + 1, ceil((A_SHARE + B_SHARE) * n)))
    # The B cutoff is picked over every passing job and is kept. The A cutoff is picked
    # among the open scores, with a floor one above the B cutoff: when caps held that pick
    # down to or below the B cutoff, tier A shrinks (it may be empty) rather than ranking below
    # tier B or dragging B down.
    a_all = pairs[a_index - 1][0]
    b_min = pairs[b_index - 1][0]
    open_scores = sorted((o for _, o in pairs if o is not None), reverse=True)
    a_open = open_scores[min(a_index, len(open_scores)) - 1] if open_scores else a_all
    floored = False
    if a_open > b_min:
        a_min = a_open
    elif a_open == a_all:
        a_min, b_min = a_open, a_open - 1  # a tie at the cutoff, not a cap: B moves down one
    else:
        a_min, b_min = b_min + 1, b_min
        floored = True
    if a_min > HIGHEST_CUTOFF:
        a_min, b_min = HIGHEST_CUTOFF, HIGHEST_CUTOFF - 1
    if b_min < LOWEST_CUTOFF:
        a_min, b_min = max(a_min, LOWEST_CUTOFF + 1), LOWEST_CUTOFF
    a_min, b_min = _cap(pairs, a_min, b_min)
    counts = counts_at(pairs, a_min, b_min)
    held_a = counts["A"] == 0 and any(score >= a_min for score, _ in pairs)
    return Proposal(a_min, b_min, counts, n, caps_dominate=floored or held_a)


def _check_cutoff(name: str, value: object) -> int:
    if isinstance(value, bool) or not isinstance(value, int):
        raise CalibrationError(f"The {name} cutoff must be a whole number.")
    if not LOWEST_CUTOFF <= value <= HIGHEST_CUTOFF:
        raise CalibrationError(
            f"The {name} cutoff must be a whole number from {LOWEST_CUTOFF} to {HIGHEST_CUTOFF}.")
    return value


def accept(folder: Path, criteria: dict, a_min: int, b_min: int, *, scan_date: str,
           scan_fetched: int, proposal: Proposal | None) -> str:
    """Write the cutoffs as the next criteria_version and record them. Returns that version."""
    a = _check_cutoff("A", a_min)
    b = _check_cutoff("B", b_min)
    if a <= b:
        raise CalibrationError("The A cutoff must be higher than the B cutoff.")
    if proposal is None:
        raise CalibrationError("No roles passed your filters in the latest scan, so there is "
                               "nothing to calibrate against yet.")
    first = (criteria.get("created_from") == "intake"
             and not (folder / paths.LAYOUT["calibration"]).exists())
    updated = copy.deepcopy(criteria)
    for tier in updated["tiers"]:
        if tier["id"] == "A":
            tier["min_score"] = a
        elif tier["id"] == "B":
            tier["min_score"] = b
        else:
            tier["min_score"] = 0
    version = criteria_store.save_new_version(
        folder, updated, "intake" if first else "retune")
    fsio.write_json_atomic(folder / paths.LAYOUT["calibration"], {
        "schema_version": SCHEMA_VERSION,
        "criteria_version": version,
        "scan_date": scan_date,
        "scan_fetched": scan_fetched,
        "passing_roles": proposal.passing,
        "proposed": {"a_min": proposal.a_min, "b_min": proposal.b_min,
                     "counts": dict(proposal.counts)},
        "accepted": {"a_min": a, "b_min": b},
    })
    return version
