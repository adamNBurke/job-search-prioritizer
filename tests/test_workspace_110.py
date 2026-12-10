"""A data folder made by release 1.1.0 still scans and ranks after an update.

Purpose: a status is the user's own record and a stored role id is what that record hangs on, so an
update must never lose one. tests/fixtures/workspace-1.1.0 is a whole data folder built by the code
at tag v1.1.0 (the demo build, run from an export of the tag, then one stored reject written by
hand), and this file scans it, reads it and ranks it with today's code.
Logic: each test copies the fixture into tmp_path, points the directory, the transport and the
clock at the demo's offline set (with the clock moved to a later day, 2026-12-08), runs scan,
function-review and rank through cli.main, and compares what the folder held before with what it
holds after. Ids and statuses are compared as sets and maps keyed by role id, so no check depends
on file order.
Guardrails: fictional data only (the demo persona); the copy is made before any command so the
committed fixture is never written; nothing opens a socket. The fixture leaves out the HTTP cache,
board.html and the folder's own .gitignore; the copy gets the .gitignore back.
QA checklist: a change to the scan, the directory, the read or the rank runs this file; a new file a
1.1.0 folder holds that a command reads goes into the fixture, built again from the tag.
"""

from __future__ import annotations

import json
import shutil
from datetime import datetime, timezone
from pathlib import Path

import build_demo
from helpers import cli_result
from jobsearch import clock, roles_store, scan, tracker

FIXTURE = Path(__file__).resolve().parent / "fixtures" / "workspace-1.1.0"
LATER = datetime(2026, 12, 8, 12, 0, 0, tzinfo=timezone.utc)
LATER_DAY = "2026-12-08"


def _copy(tmp_path: Path) -> Path:
    ws = tmp_path / "ws"
    shutil.copytree(FIXTURE, ws)
    (ws / ".gitignore").write_text("*\n", encoding="utf-8", newline="\n")
    return ws


def _offline(monkeypatch, tmp_path: Path) -> None:
    build_demo.configure_offline(monkeypatch.setattr, tmp_path / "boards")
    monkeypatch.setattr(clock, "now_utc", lambda: LATER)


def _run(capsys, ws: Path, *argv: str) -> dict:
    code, out = cli_result(capsys, *argv, "--data-dir", str(ws))
    assert code == 0 and out["ok"] is True, out
    return out


def _roles(ws: Path) -> dict[str, tuple[str, str, str]]:
    return {rid: (r.board_key, r.company, r.title) for rid, r in roles_store.load_roles(ws).items()}


def _statuses(ws: Path, ids) -> dict[str, str | None]:
    changes, damaged = tracker.read_changes(ws)
    assert damaged == 0
    return {rid: tracker.status_of(changes, [rid]) for rid in ids}


def _verdicts(ws: Path) -> dict[str, dict]:
    data = json.loads((ws / "roles" / "function-verdicts.json").read_text(encoding="utf-8"))
    return {v["role_id"]: v for v in data["verdicts"]}


def test_a_1_1_0_workspace_scans_and_ranks_with_every_status_and_role_id_kept(
        tmp_path, monkeypatch, capsys):
    ws = _copy(tmp_path)
    _offline(monkeypatch, tmp_path)
    roles_before = _roles(ws)
    changes, _ = tracker.read_changes(ws)
    ids = set(roles_before) | {c.role_id for c in changes}
    statuses_before = _statuses(ws, ids)
    verdicts_before = _verdicts(ws)
    assert {"saved", "applied", "interviewing", "rejected"} <= set(statuses_before.values())
    assert {v["verdict"] for v in verdicts_before.values()} == {"keep", "reject"}

    _run(capsys, ws, "scan")
    review = _run(capsys, ws, "function-review")
    _run(capsys, ws, "rank")

    roles_after = _roles(ws)
    assert {rid: roles_after[rid] for rid in roles_before} == roles_before
    assert _statuses(ws, ids) == statuses_before
    assert review["counts"]["to_review"] == 0
    worklist = json.loads((ws / "roles" / "function-worklist.json").read_text(encoding="utf-8"))
    assert not {r["role_id"] for r in worklist["roles"]} & set(verdicts_before)
    verdicts_after = _verdicts(ws)
    assert {rid: verdicts_after[rid] for rid in verdicts_before} == verdicts_before
    assert (ws / "ranked" / f"ranked-{LATER_DAY}.json").is_file()


def test_a_second_scan_and_rank_on_the_same_day_change_nothing(tmp_path, monkeypatch, capsys):
    ws = _copy(tmp_path)
    _offline(monkeypatch, tmp_path)
    tracker_before = (ws / "feedback" / "tracker.jsonl").read_bytes()
    ranked = ws / "ranked" / f"ranked-{LATER_DAY}.json"
    roles = ws / "roles" / "roles.jsonl"

    _run(capsys, ws, "scan")
    _run(capsys, ws, "rank")
    first_ranked, first_roles = ranked.read_bytes(), roles.read_bytes()
    _run(capsys, ws, "scan")
    _run(capsys, ws, "rank")

    assert ranked.read_bytes() == first_ranked
    assert roles.read_bytes() == first_roles
    assert (ws / "feedback" / "tracker.jsonl").read_bytes() == tracker_before


def test_with_a_small_bound_a_1_1_0_board_waits_and_its_roles_are_carried(
        tmp_path, monkeypatch, capsys):
    ws = _copy(tmp_path)
    _offline(monkeypatch, tmp_path)
    # a board the user named has never been read, so it goes first on its host and spends the one
    # request the bound allows; Northwind Example, read by 1.1.0, waits
    (ws / "config" / "boards.local.json").write_text(json.dumps({"schema_version": 1, "boards": {
        "named example": {"company": "Named Example", "status": "resolved", "ats": "greenhouse",
                          "slug": "named-example"}}}), encoding="utf-8")
    monkeypatch.setattr(scan, "SCAN_REQUESTS_PER_HOST", 1)
    roles_before = _roles(ws)
    changes, _ = tracker.read_changes(ws)
    ids = set(roles_before) | {c.role_id for c in changes}
    statuses_before = _statuses(ws, ids)
    old = [json.loads(line) for line in (ws / "scans" / "2026-11-17" / "postings.jsonl").read_text(
        encoding="utf-8").splitlines()]
    northwind = {p["role_id"] for p in old if p["board_slug"] == "northwind-example"}
    assert northwind

    _run(capsys, ws, "scan")
    _run(capsys, ws, "function-review")
    _run(capsys, ws, "rank")

    meta = json.loads((ws / "scans" / LATER_DAY / "scan-meta.json").read_text(encoding="utf-8"))
    states = {b["key"]: b["status"] for b in meta["boards"]}
    assert states["greenhouse:northwind-example"] == "waiting"
    assert states["greenhouse:named-example"] == "no_board"
    new = {json.loads(line)["role_id"] for line in (
        ws / "scans" / LATER_DAY / "postings.jsonl").read_text(encoding="utf-8").splitlines()}
    assert northwind <= new
    ranked = json.loads((ws / "ranked" / f"ranked-{LATER_DAY}.json").read_text(encoding="utf-8"))
    listed = {r["role_id"] for r in ranked["roles"]}
    was_ranked = {r["role_id"] for r in json.loads((
        ws / "ranked" / "ranked-2026-11-17.json").read_text(encoding="utf-8"))["roles"]}
    assert {r for r in was_ranked if r in northwind} and (was_ranked & northwind) <= listed
    roles_after = roles_store.load_roles(ws)
    assert all(roles_after[role_id].status == "open" for role_id in northwind)
    assert _statuses(ws, ids) == statuses_before
