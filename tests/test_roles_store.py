"""JSONL files are split on "\\n" only.

The writers use ensure_ascii=False, so U+2028, U+2029 and U+0085 stay raw inside a JSON string.
str.splitlines() treats all three as line breaks and cut a record in half, which made every later
read fail with "damaged line". These tests round-trip such text through the real writers and
readers.
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from jobsearch import paste, roles_store
from jobsearch.directory import BoardEntry
from jobsearch.errors import UserError
from jobsearch.roles_store import RoleRecord
from jobsearch.sources import parse_board

SEPARATORS = "  \u0085"
FETCHED_AT = "2026-11-17T12:00:00Z"
ENTRY = BoardEntry(
    company="Acme Robotics", ats="greenhouse", slug="acme-robotics",
    industry="manufacturing-hardware", size="51-200", stage="growth",
)


def _posting(description: str):
    job = {
        "id": 101, "title": "Field Technician", "absolute_url": "https://example.com/j/101",
        "content": f"<p>{description}</p>", "location": {"name": "Remote"},
    }
    (posting,) = parse_board(ENTRY, {"jobs": [job]}, FETCHED_AT)
    return posting


def _record(title: str) -> RoleRecord:
    return RoleRecord(
        role_id="greenhouse:acme-robotics:101", board_key="greenhouse:acme-robotics",
        company="Acme Robotics", title=title, dedupe_key=None, first_seen="2026-11-17",
        last_seen="2026-11-17", status="open",
    )


def test_role_history_with_line_separators_in_a_title_round_trips(tmp_path: Path) -> None:
    title = f"Field{SEPARATORS}Technician"
    roles_store.save_roles(tmp_path, {"a": _record(title)})
    assert roles_store.load_roles(tmp_path)["greenhouse:acme-robotics:101"].title == title


def test_pasted_file_with_line_separators_in_the_description_round_trips(
    tmp_path: Path,
) -> None:
    description = f"Run the plan.{SEPARATORS}Then report."
    posting = _posting(description)
    assert all(ch in posting.description_text for ch in SEPARATORS)
    paste.save_pasted(tmp_path, posting, "2026-11-17")
    ((pasted_on, loaded),) = roles_store.load_pasted(tmp_path)
    assert pasted_on == "2026-11-17"
    assert loaded.description_text == posting.description_text


def test_a_second_paste_save_after_a_separator_posting_does_not_fail(tmp_path: Path) -> None:
    first = _posting(f"One{SEPARATORS}two")
    paste.save_pasted(tmp_path, first, "2026-11-17")
    paste.save_pasted(tmp_path, first, "2026-11-18")  # reads the file written above
    ((pasted_on, _),) = roles_store.load_pasted(tmp_path)
    assert pasted_on == "2026-11-17"


def test_windows_line_endings_are_tolerated(tmp_path: Path) -> None:
    roles_store.save_roles(tmp_path, {"a": _record("Field Technician")})
    path = roles_store.roles_path(tmp_path)
    path.write_bytes(path.read_bytes().replace(b"\n", b"\r\n"))
    assert roles_store.load_roles(tmp_path)["greenhouse:acme-robotics:101"].title == (
        "Field Technician")


def test_a_truly_damaged_line_still_reports_its_number(tmp_path: Path) -> None:
    path = roles_store.roles_path(tmp_path)
    path.parent.mkdir(parents=True)
    path.write_text(json.dumps({"role_id": "x"}) + "\n{not json\n", encoding="utf-8")
    with pytest.raises(UserError, match=r"damaged line \(2\)"):
        roles_store._read_lines(path, "role history")


def test_a_stored_line_nested_too_deep_to_read_is_a_damaged_line_that_names_its_number(tmp_path: Path) -> None:
    path = roles_store.roles_path(tmp_path)
    path.parent.mkdir(parents=True)
    path.write_text(json.dumps({"role_id": "x"}) + "\n" + "[" * 200_000 + "\n", encoding="utf-8")
    with pytest.raises(UserError, match=r"damaged line \(2\)"):
        roles_store.load_roles(tmp_path)


def test_a_scan_summary_without_a_carried_total_loads_with_zero(tmp_path: Path) -> None:
    scan_dir = tmp_path / "scans" / "2026-11-17"
    scan_dir.mkdir(parents=True)
    totals = {"fetched": 0, "title_gate_dropped": 0, "duplicates_merged": 0, "kept": 0}
    (scan_dir / "scan-meta.json").write_text(json.dumps(
        {"scan_date": "2026-11-17", "boards": [], "totals": totals}), encoding="utf-8")
    assert roles_store.load_rankable(tmp_path).carried_total == 0


TOTALS = {"fetched": 0, "title_gate_dropped": 0, "duplicates_merged": 0, "kept": 0}


@pytest.mark.parametrize("extra, expected", [
    ({}, None), ({"seen_today": None}, None), ({"seen_today": ["a", "b"]}, frozenset({"a", "b"})),
    ({"seen_today": []}, frozenset()), ({"seen_today": ["a", 1, None, ["b"]]}, frozenset({"a"})),
    ({"seen_today": "a"}, None), ({"seen_today": {"a": 1}}, None), ({"seen_today": 1}, None),
    ({"seen_today": True}, None)])
def test_seen_today_reads_only_a_list_and_only_its_strings(tmp_path: Path, extra, expected) -> None:
    scan_dir = tmp_path / "scans" / "2026-11-17"
    scan_dir.mkdir(parents=True)
    (scan_dir / "scan-meta.json").write_text(json.dumps(
        {"scan_date": "2026-11-17", "boards": [], "totals": TOTALS, **extra}), encoding="utf-8")
    assert roles_store.load_rankable(tmp_path).seen_today == expected


def _scan_with_one_posting(folder: Path) -> None:
    scan_dir = folder / "scans" / "2026-11-17"
    scan_dir.mkdir(parents=True)
    totals = {"fetched": 1, "title_gate_dropped": 0, "duplicates_merged": 0, "kept": 1}
    (scan_dir / "scan-meta.json").write_text(json.dumps(
        {"scan_date": "2026-11-17", "boards": [], "totals": totals}), encoding="utf-8")
    (scan_dir / "postings.jsonl").write_text(
        json.dumps(_posting("Fix robots.").to_dict()) + "\n", encoding="utf-8")


@pytest.mark.parametrize("verdict, reason, hidden", [("reject", "Other function.", True),
                                                      ("keep", "Plain fit.", False)])
def test_a_result_on_a_role_now_closed_reaches_an_open_posting_of_the_same_job(
        tmp_path: Path, verdict: str, reason: str, hidden: bool) -> None:
    _scan_with_one_posting(tmp_path)
    closed = _record("Field Technician")
    closed.role_id, closed.status, closed.closed_on = "greenhouse:acme-robotics:55", "closed", "2026-11-10"
    roles_store.save_roles(tmp_path, {closed.role_id: closed})
    (tmp_path / "roles" / "function-verdicts.json").write_text(json.dumps({
        "schema_version": 1,
        "verdicts": [{"role_id": closed.role_id, "verdict": verdict, "reason": reason}]}),
        encoding="utf-8")
    rank_input = roles_store.load_rankable(tmp_path)
    (fact,) = rank_input.facts
    assert fact.function_verdict == (reason if hidden else None)
    assert rank_input.read == {"greenhouse:acme-robotics:101"}


def test_a_pay_figure_too_large_for_a_number_is_a_record_this_version_cannot_read(tmp_path: Path) -> None:
    paste.save_pasted(tmp_path, _posting("Run the plan."), "2026-11-17")
    path = roles_store.pasted_path(tmp_path)
    text = path.read_text(encoding="utf-8")
    huge = text.replace('"comp_max":null', '"comp_max":1' + "0" * 400).replace(
        '"comp_max": null', '"comp_max": 1' + "0" * 400)
    assert huge != text
    path.write_text(huge, encoding="utf-8")
    with pytest.raises(UserError, match="has a record this version cannot read"):
        roles_store.load_pasted(tmp_path)
