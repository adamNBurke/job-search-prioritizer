"""The board command opens board.html, or prints its path when a browser cannot or must not open.

Purpose: a user can open the results board again in one step, on macOS, Windows and Linux, and
the command must never hang or fail where there is no browser (CI, a server).
Logic: each test drives cli.main with a hand-written board.html in an initialized data folder.
tests/conftest.py makes webbrowser.open fail any test that calls it, so each test here replaces it
with a recorder through monkeypatch and sets CI, DISPLAY, WAYLAND_DISPLAY and sys.platform itself.
Guardrails: no real browser is ever opened; the command writes nothing.
QA checklist: a new reason not to open needs a test here and a line in commands/board.py.
"""

from __future__ import annotations

import sys
import webbrowser

import pytest
from helpers import cli_result


@pytest.fixture
def opened(monkeypatch):
    """Records every webbrowser.open call and returns True; CI and the display variables are
    set as on a desktop, so a test changes only the one thing it is about."""
    calls: list[str] = []
    monkeypatch.setattr(webbrowser, "open", lambda url, *a, **k: calls.append(url) or True)
    monkeypatch.delenv("CI", raising=False)
    monkeypatch.setenv("DISPLAY", ":0")
    monkeypatch.delenv("WAYLAND_DISPLAY", raising=False)
    return calls


@pytest.fixture
def with_board(folder):
    (folder / "board.html").write_text("<!doctype html><title>board</title>", encoding="utf-8")
    return folder


def run_board(capsys, folder) -> tuple[int, dict]:
    return cli_result(capsys, "board", "--data-dir", str(folder))


def test_it_opens_the_file_uri_of_the_board_and_writes_nothing(opened, with_board, capsys):
    code, out = run_board(capsys, with_board)
    assert (code, out["ok"], out["data"]["opened"]) == (0, True, True)
    assert opened == [(with_board / "board.html").resolve().as_uri()]
    assert out["data"]["board"] == str((with_board / "board.html").resolve())
    assert out["wrote"] == []


def test_ci_never_opens_a_browser_and_gives_the_path(opened, with_board, capsys, monkeypatch):
    monkeypatch.setenv("CI", "1")
    code, out = run_board(capsys, with_board)
    assert (code, out["ok"], out["data"]["opened"]) == (0, True, False)
    assert opened == [] and out["data"]["board"].endswith("board.html")
    assert "board.html" in out["next"]


def test_linux_without_a_display_never_opens_a_browser(opened, with_board, capsys, monkeypatch):
    monkeypatch.setattr(sys, "platform", "linux")
    monkeypatch.delenv("DISPLAY", raising=False)
    code, out = run_board(capsys, with_board)
    assert (code, out["data"]["opened"]) == (0, False)
    assert opened == []


@pytest.mark.parametrize("variable", ["DISPLAY", "WAYLAND_DISPLAY"])
def test_linux_with_either_display_variable_opens_the_browser(
        opened, with_board, capsys, monkeypatch, variable):
    monkeypatch.setattr(sys, "platform", "linux")
    monkeypatch.delenv("DISPLAY", raising=False)
    monkeypatch.setenv(variable, "x")
    code, out = run_board(capsys, with_board)
    assert (code, out["data"]["opened"], len(opened)) == (0, True, 1)


def test_a_browser_that_says_no_leaves_the_path_and_exit_zero(with_board, capsys, monkeypatch):
    monkeypatch.delenv("CI", raising=False)
    monkeypatch.setenv("DISPLAY", ":0")
    monkeypatch.setattr(webbrowser, "open", lambda *a, **k: False)
    code, out = run_board(capsys, with_board)
    assert (code, out["ok"], out["data"]["opened"]) == (0, True, False)
    assert out["data"]["board"].endswith("board.html")


@pytest.mark.parametrize("error", [webbrowser.Error("no browser"), OSError("no launcher")])
def test_a_browser_call_that_raises_leaves_the_path_and_exit_zero(
        with_board, capsys, monkeypatch, error):
    monkeypatch.delenv("CI", raising=False)
    monkeypatch.setenv("DISPLAY", ":0")

    def boom(*args, **kwargs):
        raise error
    monkeypatch.setattr(webbrowser, "open", boom)
    code, out = run_board(capsys, with_board)
    assert (code, out["ok"], out["data"]["opened"]) == (0, True, False)


def test_no_board_yet_is_a_plain_failure_and_nothing_opens(opened, folder, capsys):
    code, out = run_board(capsys, folder)
    assert code == 1 and out["ok"] is False
    assert out["error"] == "No board yet. Run the scan skill first."
    assert opened == []


def test_the_test_suite_cannot_open_a_browser_by_accident(with_board, capsys, monkeypatch):
    # No recorder here: conftest's autouse guard is in place, and CI is not set, so a call
    # fails the test. pytest.fail raises a BaseException, so cli.main's catch-all cannot hide it.
    monkeypatch.delenv("CI", raising=False)
    monkeypatch.setenv("DISPLAY", ":0")
    with pytest.raises(pytest.fail.Exception, match="open a browser"):
        run_board(capsys, with_board)
