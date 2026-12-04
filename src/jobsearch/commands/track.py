"""track: set, clear or read back the application status of a role.

Purpose: the user-facing command behind "I applied to that one". The status is kept in the data
folder with the date of each change, and the board shows it.
Logic: resolve the data folder, then with --to tracker.set_status validates and appends one line to
feedback/tracker.jsonl and output.rank_folder rebuilds the ranked files and board.html in the same
step, so the page is current. With no --to nothing is written and data.history holds the role's
changes since its last clear, newest first. Both read the role's job, the postings joined by the
same company and title or by a repost in either direction, so a status set on one posting reads on
the others, and a clear on any of them clears it. data.definitions always carries the five definitions in
order, so a skill shows them from this output.
Guardrails: the status, the date and the file go nowhere off the machine; this module opens no
browser. A role the tool does not know is refused by name, on a read-back as on a write, with the
file unchanged. Two track commands started together both keep their line (see tracker.py for the
Windows limit).
QA checklist: tests/test_tracker.py drives this through cli.main.
"""

from __future__ import annotations

import argparse

from jobsearch import output, paths, roles_store, tracker, workspace
from jobsearch.errors import UserError
from jobsearch.models import Result

NAME = "track"
HELP = "Set, clear or read back the status of a role."


def add_arguments(parser: argparse.ArgumentParser) -> None:
    workspace.add_folder_args(parser)
    parser.add_argument("--role", required=True)
    parser.add_argument("--to", default=None, choices=(*tracker.STATUSES, tracker.CLEAR))
    parser.add_argument("--on", default=None)


def run(args: argparse.Namespace) -> Result:
    folder, warnings = workspace.require(NAME, args)
    wrote: list[str] = []
    unchanged = False
    next_step = "Tell Claude when the status changes."
    if args.to is not None:
        _, written = tracker.set_status(folder, args.role, args.to, args.on)
        unchanged = not written
        if written:
            wrote = [paths.LAYOUT["tracker"]]
            try:
                wrote += output.rank_folder(folder)[3]
                next_step = "The board was rebuilt. Reload it in your browser to see the change."
            except UserError as problem:  # the status is saved; only the page could not be built
                warnings = [*warnings, f"The status was saved, but the board was not rebuilt. {problem}"]
                next_step = "Run rank to rebuild the board."
    else:
        tracker.require_known(folder, args.role)
    changes, damaged = tracker.read_changes(folder)
    if damaged:
        warnings = [*warnings,
                    f"{damaged} damaged line(s) in {paths.LAYOUT['tracker']} were skipped and left "
                    "as they are." + (" Your change was saved." if wrote else "")]
    held = tracker.standing(changes, roles_store.load_roles(folder), [args.role])
    return Result(
        ok=True,
        command=NAME,
        data={"role_id": args.role, "status": held.status,
              "unchanged": unchanged,
              "history": [{"set_to": c.set_to, "on": c.on, "by": c.by, "reason": c.reason}
                          for c in held.history],
              "definitions": [{"status": s, "meaning": tracker.DEFINITIONS[s]}
                              for s in tracker.STATUSES]},
        wrote=sorted(wrote),
        warnings=warnings,
        next=next_step,
    )
