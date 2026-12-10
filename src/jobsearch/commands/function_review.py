"""function-review: list the A and B roles to check against the user's function, and check verdicts.

Purpose: the title words alone cannot catch a role whose title is the user's own target title or
whose function shows only in the description. The agent reads those descriptions and may hide a
role by writing a reject verdict; this command writes the worklist it reads and checks what it
wrote.
Logic: resolve the data folder, check roles/function-verdicts.json (verdicts.py), merge the pass the
agent just wrote (roles/function-pass.json, verdicts.merge_pass) into it, then score the
latest scan with every verdict applied (calibrate.score_latest) and list each job whose shown tier
is A or B (output.role_tier at the config's current cutoffs) and that has no verdict yet. A job is
the same company and title posted in one or more places: it is one item, the posting
output.merge_places leads it with, and its verdict holds for every posting of the job. Items are
sorted by tier, score descending, then role_id. roles/function-worklist.json holds role_id,
company, title, team, family, tier, score and description (cleaned, whitespace collapsed, at most
3000 characters, null when the posting has no text). The counts are to_review (jobs listed),
hidden (jobs a reject verdict hid) and kept (read jobs that stay); each count counts a job once,
however many places it is posted in, and a job with one place kept and another hidden is in both.
The agent writes
verdicts, runs this command again, and stops when to_review is 0.
Guardrails: a refused verdict file writes no worklist and hides no role; the errors come back with
their paths, and a refused pass changes nothing. The worklist holds posting text that is already in
the scan folder, and it stays in the user's data folder. No timestamp is written, so the same inputs give the same bytes. The
description is attacker-controlled text: clean_text strips hidden and control characters, and the
skill tells the agent to treat it as data. The code never chooses a cutoff.
Offer: when more jobs wait than calibrate.A_TARGET plus calibrate.B_TARGET (100) and
config/calibration.json was not written for the latest scan (its scan_date and scan_fetched differ
from the scan's date and totals.fetched, or scan_fetched is missing), the command writes no worklist
and returns data.offer: new cutoffs proposed from the current pool, for the user to accept or
change with calibrate. Once calibrate records the user's numbers for that scan, even wide ones, the
offer stops and every job in them is listed.
QA checklist: tests/test_function_review.py drives this through cli.main (the listing, every bad
file, the cleaned and bounded text, a reviewed role and a C role never listed, the offer at 100
and 101 waiting jobs).
"""

from __future__ import annotations

import argparse
from pathlib import Path

from jobsearch import calibrate, fsio, output, paths, verdicts, workspace
from jobsearch.models import Result, errors_result
from jobsearch.roles_store import RankInput

NAME = "function-review"
HELP = ("List the A and B roles to check against the job function the user wants, "
        "and check the verdicts written so far.")
DESCRIPTION_MAX = 3000
_SORT_TIER = {"A": 0, "B": 1}


def _line(text: str) -> str:
    return " ".join(output.clean_text(text).split())


def _chosen_for(folder: Path, rank_input: RankInput) -> bool:
    """True when config/calibration.json was written for this scan (date and fetched total)."""
    try:
        record = fsio.read_json(folder / paths.LAYOUT["calibration"])
    except (OSError, ValueError):
        return False
    return (isinstance(record, dict) and record.get("scan_date") == rank_input.scan_date
            and record.get("scan_fetched") == rank_input.fetched_total)


def offer_lines(waiting: int, a_min: int, b_min: int, proposal: calibrate.Proposal) -> list[str]:
    """The sentences that propose new cutoffs, said to the user word for word."""
    a_roles = f"{proposal.counts['A']} role{'' if proposal.counts['A'] == 1 else 's'}"
    lines = [
        f"{waiting} roles in tiers A and B wait to be read at your cutoffs of {a_min} for A and "
        f"{b_min} for B.",
        f"New cutoffs of {proposal.a_min} for A and {proposal.b_min} for B would put {a_roles} in "
        f"tier A and {proposal.counts['B']} in tier B.",
        "The code has already scored every role, at no cost. Reading a role can only hide it, so "
        "the cutoffs change how many roles are read, never their order. Cutoffs are whole "
        "numbers from 1 to 100, with A above B."]
    return lines + [calibrate.CAPS_DOMINATE] if proposal.caps_dominate else lines


def run(args: argparse.Namespace) -> Result:
    folder, warnings = workspace.require(NAME, args)
    problems = verdicts.file_problems(folder)
    if problems:
        return errors_result(NAME, problems, f"{verdicts.FILE} has problems: ",
                             f"Fix {verdicts.FILE}, then run function-review again.", warnings)
    had_pass = (folder / verdicts.PASS_FILE).exists()
    pass_problems = verdicts.merge_pass(folder)
    if pass_problems:
        return errors_result(NAME, pass_problems, f"{verdicts.PASS_FILE} has problems: ",
                             f"Fix {verdicts.PASS_FILE}, then run function-review again.", warnings)
    criteria, rank_input, scored = calibrate.score_latest(folder)
    postings = {fact.posting.role_id: fact.posting for fact in rank_input.facts}
    passing = [s for s in scored if s.rejected is None]
    hidden = next((e["count"] for e in output.rejection_counts(scored)
                   if e["filter_id"] == "function_review"), 0)
    read = rank_input.read
    kept = len(output.merge_places([s for s in passing if s.role_id in read], criteria))
    # One item for each job: the lead of the places of a job that has no result yet.
    unread = output.merge_places([s for s in passing if s.role_id not in read], criteria)
    shown = [(output.role_tier(s, criteria), s) for s in unread]
    queue = sorted(
        ((tier, s) for tier, s in shown if tier in _SORT_TIER),
        key=lambda pair: (_SORT_TIER[pair[0]], -pair[1].score, pair[1].role_id))
    proposal = calibrate.propose(calibrate.passing_with_caps(scored))
    if (len(queue) > calibrate.A_TARGET + calibrate.B_TARGET and proposal is not None
            and not _chosen_for(folder, rank_input)):
        tiers = {t["id"]: t["min_score"] for t in criteria["tiers"]}
        return Result(
            ok=True, command=NAME,
            data={"scan_date": rank_input.scan_date, "criteria_version": criteria["criteria_version"],
                  "offer": offer_lines(len(queue), tiers["A"], tiers["B"], proposal),
                  "a_min": tiers["A"], "b_min": tiers["B"],
                  "proposed_a_min": proposal.a_min, "proposed_b_min": proposal.b_min,
                  "proposed_counts": proposal.counts},
            counts={"waiting": len(queue), "hidden": hidden, "kept": kept},
            wrote=[paths.LAYOUT["function_verdicts"]] if had_pass else [],
            warnings=warnings,
            next="Ask the user to accept the new cutoffs or keep or change the current ones, "
                 "run calibrate with their numbers, then run function-review again.")
    items = []
    for tier, role in queue:
        posting = postings[role.role_id]
        description = _line(posting.description_text)[:DESCRIPTION_MAX].strip()
        items.append({
            "role_id": role.role_id,
            "company": _line(role.company),
            "title": _line(role.title),
            "team": (_line(posting.team) or None) if posting.team else None,
            "family": _line(role.family_label) if role.family_label else None,
            "tier": tier,
            "score": role.score,
            "description": description or None,
        })
    fsio.write_json_atomic(folder / paths.LAYOUT["function_worklist"], {
        "schema_version": 1, "scan_date": rank_input.scan_date,
        "criteria_version": criteria["criteria_version"], "roles": items,
    })
    return Result(
        ok=True, command=NAME,
        data={"scan_date": rank_input.scan_date, "criteria_version": criteria["criteria_version"]},
        counts={"to_review": len(items), "hidden": hidden, "kept": kept},
        wrote=([paths.LAYOUT["function_verdicts"], paths.LAYOUT["function_pass"]] if had_pass
               else []) + [paths.LAYOUT["function_worklist"]],
        warnings=warnings,
        next=(f"Read {paths.LAYOUT['function_worklist']}, write a verdict for each role in "
              f"{paths.LAYOUT['function_pass']}, then run function-review again."
              if items else "Run rank."),
    )
