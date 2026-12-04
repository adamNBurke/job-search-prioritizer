"""board: open the results board in the browser, or print where it is.

Purpose: the user-facing command behind "open my board". The board is board.html at the root of
the data folder (rank rebuilds it); this command shows it without a scan, and the scan and start
skills run it after a rank that found something new.
Logic: resolve the data folder, check board.html exists, then ask the standard library's webbrowser
to open its file URI. data.board is always the file's absolute path and data.opened says whether a
browser was asked and agreed; when it is false, next names the file to open by hand. It writes
nothing, so it is safe while a rank runs: the page is written atomically, so the browser reads
the old or the new file whole.
Guardrails: the only URL opened is the file URI built from the data folder and paths.LAYOUT,
never a posting's link, and this is the one module that imports webbrowser (the static
import test enforces it). No subprocess or shell opener. Nothing is opened when CI is set, or on
Linux with neither DISPLAY nor WAYLAND_DISPLAY (the standard library would then fall back to a
console browser such as lynx, which blocks Claude Code's shell). A browser that returns False or
raises counts as not opened. Every one of those cases exits 0 with the path.
QA checklist: tests/test_board_command.py covers open, CI, headless Linux, a False return, a
raise and a missing board; tests/conftest.py makes any other test that opens a browser fail.
"""

from __future__ import annotations

import argparse
import os
import sys
import webbrowser

from jobsearch import paths, workspace
from jobsearch.errors import UserError
from jobsearch.models import Result

NAME = "board"
HELP = "Open the results board in your browser, or print its path when no browser can be opened."


def add_arguments(parser: argparse.ArgumentParser) -> None:
    workspace.add_folder_args(parser)


def _may_open() -> bool:
    """False in CI and on a Linux session with no display, where opening could only block."""
    if os.environ.get("CI"):
        return False
    if sys.platform.startswith("linux"):
        return bool(os.environ.get("DISPLAY") or os.environ.get("WAYLAND_DISPLAY"))
    return True


def run(args: argparse.Namespace) -> Result:
    folder, warnings = workspace.require(NAME, args)
    path = (folder / paths.LAYOUT["board"]).resolve()
    if not path.is_file():
        raise UserError("No board yet. Run the scan skill first.")
    opened = False
    if _may_open():
        try:
            opened = bool(webbrowser.open(path.as_uri()))
        except (webbrowser.Error, OSError):
            opened = False
    return Result(
        ok=True,
        command=NAME,
        data={"board": str(path), "opened": opened},
        warnings=warnings,
        next=("Your board is open in your browser." if opened
              else f"Open {path} in your browser to see your board."),
    )
