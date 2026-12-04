"""rank: score the latest scan against your criteria and write the ranked files.

Purpose: the user-facing command behind "rank my roles", writing ranked/ranked-<scan-date>.md,
.json and .csv with the reason first, the funnel and a link to apply.
Logic: resolve the data folder, then output.rank_folder (the one path that also rebuilds the files
after a track) loads and validates the scoring config, loads the latest scan, scores every role and
writes the files. Ages are measured to the scan date, so ranking again gives identical bytes.
After the files are written, the once-ever win invite comes back as data.notice, stamped in
config/notices.json first (notices.feedback_invite).
It warns when config/calibration.json is missing or was made for another criteria_version, since
the tier cutoffs are then not yet set from the user's own results.
data.open_board is true on a first scan or when output.new_roles finds a new tier A or B role,
and tells the scan skill whether to run the board command; rank itself never opens anything.
Guardrails: ranking never touches the network and never changes the scan; with no scan it fails
with the next step.
QA checklist: tests/test_pipeline_tracer.py and tests/test_output.py drive this through cli.main;
test_rank_carries_the_win_invite_once_as_data_notice checks the invite and tests/test_rerun.py
checks data.open_board.
"""

from __future__ import annotations

import argparse

from jobsearch import fsio, notices, output, paths, workspace
from jobsearch.models import Result

NAME = "rank"
HELP = "Rank the latest scan into tiers, with the reason first and a link to apply."


def add_arguments(parser: argparse.ArgumentParser) -> None:
    workspace.add_folder_args(parser)


UNCALIBRATED = ("Tier cutoffs have not been set from your own results yet. Run criteria-test, "
                "then calibrate.")


def _calibrated(folder, criteria: dict) -> bool:
    path = folder / paths.LAYOUT["calibration"]
    if not path.is_file():
        return False
    try:
        record = fsio.read_json(path)
    except (OSError, ValueError):
        return False
    return isinstance(record, dict) and record.get("criteria_version") == criteria[
        "criteria_version"]


def run(args: argparse.Namespace) -> Result:
    folder, warnings = workspace.require(NAME, args)
    rank_input, scored, criteria, wrote = output.rank_folder(folder)
    invite = notices.feedback_invite(folder)  # after the write: a ranked file exists now
    previous, new = output.new_roles(folder, rank_input, scored, criteria)
    funnel = output.build_funnel(rank_input, scored, criteria)
    tiers = funnel["tiers"]
    counts = {
        "scanned": funnel["scanned"], "pasted": funnel["pasted"],
        "duplicates_merged": funnel["duplicates_merged"], "passed": funnel["passed"],
        "rejected": funnel["rejected_by_filters"], "tier_a": tiers["A"], "tier_b": tiers["B"],
        "tier_c": tiers["C"], "closed": len(output.closed_roles(folder, rank_input.scan_date)),
    }
    warnings = [*warnings, *invite.warnings]
    if not _calibrated(folder, criteria):
        warnings = [*warnings, UNCALIBRATED]
    return Result(
        ok=True,
        command=NAME,
        data={"scan_date": rank_input.scan_date, "criteria_version": criteria["criteria_version"],
              "funnel_line": output.funnel_text(funnel),
              "open_board": previous is None or bool(new),
              "notice": invite.notice},
        counts=counts,
        wrote=sorted([*wrote, *invite.wrote]),
        warnings=warnings,
        next=(f"Open {paths.LAYOUT['ranked']}/ranked-{rank_input.scan_date}.md and start "
              "with the A roles."),
    )
