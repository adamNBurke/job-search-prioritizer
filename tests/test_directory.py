"""The shipped starter directory and the board selection built on it.

Purpose: the directory holds every employer id that answered a live check on its build date, so these tests read the real src/jobsearch/data/boards.json and pin its shape, its freshness and the README's count of employers per industry.
Logic: offline. The file tests read the shipped file once; the selection tests build a small
in-memory directory so every filter case is exact.
Guardrails: a stale directory or a README count that no longer matches the file fails here before it ships. The tags (industry, size,
stage) carry a recorded basis and date, or are unknown; only existence, postings, identity and countries come from the board.
QA checklist: after tools/build_directory.py rewrites the file, this file must pass unchanged.
"""

from __future__ import annotations

import json
from collections import Counter
from pathlib import Path

import pytest

from jobsearch import directory
from jobsearch.directory import BoardEntry, board_key, select_boards
from jobsearch.errors import UserError


@pytest.fixture(scope="module")
def shipped() -> list[BoardEntry]:
    return directory.load_directory()


def test_every_board_key_is_unique(shipped) -> None:
    keys = [board_key(e) for e in shipped]
    assert len(keys) == len(set(keys))


def _raw_rows() -> list[dict]:
    return json.loads(directory.DIRECTORY_PATH.read_text(encoding="utf-8"))["entries"]


def test_every_shipped_entry_answered_on_the_build_date(shipped) -> None:
    document = json.loads(directory.DIRECTORY_PATH.read_text(encoding="utf-8"))
    assert document["entries"]
    for row in document["entries"]:
        assert row["last_verified"] == document["generated_on"], row["company"]
        assert row["postings_at_verify"] > 0, row["company"]


def test_every_row_passed_an_identity_check_and_had_postings(shipped) -> None:
    rows = _raw_rows()
    assert {r["identity"] for r in rows} <= {"company_name", "description_mentions"}


def test_rows_are_sorted_by_casefolded_company_then_ats(shipped) -> None:
    order = [(e.company.casefold(), e.ats) for e in shipped]
    assert order == sorted(order)


README = Path(__file__).resolve().parent.parent / "README.md"
SKILLS = Path(__file__).resolve().parent.parent / "skills"


def test_the_readme_counts_employers_per_industry_from_the_shipped_file(shipped) -> None:
    section = README.read_text(encoding="utf-8").split("## Works best for", 1)[1].split("\n## ", 1)[0]
    table = {}
    for line in section.splitlines():
        cells = [c.strip() for c in line.strip().strip("|").split("|")]
        if line.startswith("|") and len(cells) == 2 and cells[1].isdigit():
            table[cells[0]] = int(cells[1])
    counts = Counter(e.industry for e in shipped)
    expected = {name: counts.get(name, 0) for name in directory.INDUSTRIES}
    expected["not known"] = counts.get(None, 0)
    assert table == expected
    assert sum(table.values()) == len(shipped)


def test_the_three_job_board_systems_all_appear(shipped) -> None:
    systems = {e.ats for e in shipped}
    assert "greenhouse" in systems and "ashby" in systems
    assert systems & {"lever", "lever_eu"}


def test_no_skill_reads_the_directory_file() -> None:
    for skill in sorted(SKILLS.glob("*/SKILL.md")):
        assert "boards.json" not in skill.read_text(encoding="utf-8"), skill.parent.name


def test_the_shipped_file_names_only_public_company_text(shipped) -> None:
    for entry in shipped:
        assert entry.company.strip() == entry.company
        assert "@" not in entry.company and "://" not in entry.company


def _entry(company: str, industry: str, size: str, ats: str = "greenhouse") -> BoardEntry:
    return BoardEntry(company, ats, company.lower(), industry, size, "growth")


SMALL = [
    _entry("Alpha", "software", "1-50"),
    _entry("Bravo", "fintech", "51-200"),
    _entry("Charlie", "software", "51-200"),
    _entry("Delta", "healthcare", "1001-5000"),
    _entry("Echo", "fintech", "1-50"),
]


def names(entries: list[BoardEntry]) -> list[str]:
    return [e.company for e in entries]


def test_empty_filters_mean_no_restriction_and_keep_file_order() -> None:
    assert names(select_boards(SMALL, [], [])) == ["Alpha", "Bravo", "Charlie", "Delta", "Echo"]


def test_one_industry() -> None:
    assert names(select_boards(SMALL, ["software"], [])) == ["Alpha", "Charlie"]


def test_one_size() -> None:
    assert names(select_boards(SMALL, [], ["51-200"])) == ["Bravo", "Charlie"]


def test_industry_and_size_both_apply() -> None:
    assert names(select_boards(SMALL, ["software"], ["51-200"])) == ["Charlie"]
    assert names(select_boards(SMALL, ["fintech", "healthcare"], ["1-50", "1001-5000"])) == [
        "Delta", "Echo"]


def test_several_industries_keep_directory_order_not_filter_order() -> None:
    assert names(select_boards(SMALL, ["healthcare", "software"], [])) == [
        "Alpha", "Charlie", "Delta"]


def test_a_ruled_out_industry_is_always_removed() -> None:
    assert names(select_boards(SMALL, [], [], exclude_industries=["software"])) == [
        "Bravo", "Delta", "Echo"]
    assert names(select_boards(SMALL, ["software", "fintech"], [],
                               exclude_industries=("software",))) == ["Bravo", "Echo"]
    assert select_boards(SMALL, ["software"], [], exclude_industries=["software"]) == []
    assert len(select_boards(SMALL, [], [], exclude_industries=["fintech"])) == 3


def _tagged(company: str, industry, size, countries=()) -> BoardEntry:
    return BoardEntry(company, "greenhouse", company.lower(), industry, size, None,
                      countries=tuple(countries))


MIXED = [_tagged("Alpha", None, "1-50"), _tagged("Bravo", "software", None),
         _tagged("Charlie", "software", "1-50"), _tagged("Delta", "software", "201-1000")]


def test_an_unknown_industry_is_read_only_when_the_user_named_none() -> None:
    assert names(select_boards(MIXED, [], [])) == ["Alpha", "Bravo", "Charlie", "Delta"]
    assert names(select_boards(MIXED, ["software"], [])) == ["Bravo", "Charlie", "Delta"]
    assert names(select_boards(MIXED, [], [], exclude_industries=["software"])) == ["Alpha"]


def test_an_unknown_size_is_read_for_a_user_who_chose_sizes() -> None:
    assert names(select_boards(MIXED, [], ["1-50"])) == ["Alpha", "Bravo", "Charlie"]
    assert names(select_boards(MIXED, ["software"], ["1-50"])) == ["Bravo", "Charlie"]


def test_a_known_size_the_user_did_not_choose_is_left_out() -> None:
    assert "Delta" not in names(select_boards(MIXED, [], ["1-50"]))
    assert names(select_boards(MIXED, [], ["201-1000"])) == ["Bravo", "Delta"]


def test_an_employer_of_unknown_size_is_counted_for_a_user_who_chose_sizes() -> None:
    assert len(select_boards(MIXED, [], ["1-50"])) == 3
    assert len(select_boards(MIXED, ["software"], ["1-50"])) == 2


def test_the_country_gate_keeps_unknown_and_matching_countries_and_skips_the_rest() -> None:
    rows = [_tagged("De", "software", "1-50", ["DE"]), _tagged("Us", "software", "1-50", ["US"]),
            _tagged("Empty", "software", "1-50"), _tagged("Fr", "software", "1-50", ["FR"]),
            _tagged("Gb", "software", "1-50", ["GB"]), _tagged("Mixed", "software", "1-50",
                                                               ["DE", "US"])]
    assert names(select_boards(rows, [], [], countries=["US"])) == ["Us", "Empty", "Mixed"]
    assert names(select_boards(rows, [], [], countries=["EU"])) == [
        "De", "Empty", "Fr", "Mixed"]
    assert names(select_boards(rows, [], [], countries=["UK"])) == ["Empty", "Gb"]
    assert names(select_boards(rows, [], [], countries=[])) == names(rows)
    kept = len(select_boards(rows, [], [], countries=["US"]))
    skipped = len(rows) - kept
    assert (kept, skipped) == (3, 3)  # whole counts that add up to the directory


def _config(allow=None, places=None) -> dict:
    config: dict = {"hard_filters": [], "criteria": []}
    if allow is not None:
        config["hard_filters"].append({"id": "region", "type": "region_allow", "allow": allow})
    if places is not None:
        config["criteria"].append({"id": "location", "params": {"modes": [], "places": places}})
    return config


def test_allowed_countries_reads_the_region_filter_and_the_location_places() -> None:
    assert directory.allowed_countries(_config(["US"], ["US"])) == ["US"]
    assert directory.allowed_countries(
        _config(["DE", "EU", "NL"], ["Berlin", "Amsterdam"])) == ["DE", "EU", "NL"]
    assert directory.allowed_countries(_config()) == []
    # No region filter, so no posting is refused for its country, whatever places are named.
    assert directory.allowed_countries(_config(places=["Chicago, IL"])) == []
    # A place adds its country to the allowed regions.
    assert directory.allowed_countries(_config(["US"], ["Toronto, Canada"])) == ["CA", "US"]
    # Malformed parts are skipped, never raised.
    assert directory.allowed_countries({"hard_filters": [{"type": "region_allow"}], "criteria": 5}) == []
    assert directory.allowed_countries(_config([None, "US", 3], [None, 4])) == ["US"]
    assert directory.allowed_countries({}) == []


def test_a_scan_requests_only_the_boards_its_country_gate_keeps(scan_env) -> None:
    from jobsearch import scan
    from helpers import board, write_directory
    de = {**board(slug="de-only", company="De Only"), "countries": ["DE"]}
    us = {**board(slug="us-only", company="Us Only"), "countries": ["US"]}
    write_directory(scan_env.board_file, [de, us])
    criteria = json.loads((scan_env.folder / "config" / "criteria.json").read_text("utf-8"))
    criteria["hard_filters"] = [{"id": "region", "type": "region_allow", "allow": ["US"],
                                 "unknown": "pass", "label": "Region", "reject_reason": "x"}]
    scan.run_scan(scan_env.folder, criteria, transport=scan_env.transport)
    assert [u for u in scan_env.transport.calls if "/boards/" in u] == [
        "https://boards-api.greenhouse.io/v1/boards/us-only/jobs?content=true"]


def test_selection_does_not_change_the_input_list() -> None:
    before = list(SMALL)
    select_boards(SMALL, ["software"], ["1-50"], ["fintech"])
    assert SMALL == before


def test_an_unknown_industry_selects_nothing() -> None:
    assert select_boards(SMALL, ["not-an-industry"], []) == []


def _write(tmp_path, entries: list[dict]):
    path = tmp_path / "boards.json"
    path.write_text(json.dumps(
        {"schema_version": 2, "generated_on": "2026-11-17", "entries": entries}), encoding="utf-8")
    return path


GOOD = {"company": "Acme", "ats": "greenhouse", "slug": "acme", "industry": "software",
        "size": "1-50", "stage": None,
        "tag_basis": {"industry": "board_text", "size": "public_knowledge", "stage": "none"},
        "tagged_on": "2026-12-08", "countries": ["DE", "US"], "last_verified": "2026-11-17",
        "identity": "company_name", "postings_at_verify": 2}


def test_load_directory_stays_strict(tmp_path) -> None:
    assert len(directory.load_directory(_write(tmp_path, [GOOD]))) == 1
    for patch in ({"industry": "nope"}, {"size": "tiny"}, {"ats": "workday"},
                  {"identity": "guess"}, {"last_verified": "yesterday"},
                  {"postings_at_verify": -1}, {"extra": 1},
                  {"tag_basis": {"industry": "guess", "size": "none", "stage": "none"}},
                  {"tag_basis": {"industry": "board_text", "size": "board_text"}},
                  {"tag_basis": "maintainer"},
                  {"industry": None},  # null tag with a basis other than none
                  {"stage": "early"},  # set tag with basis none
                  {"industry": "nope"}, {"stage": "bogus"},
                  {"tagged_on": "today"}, {"tagged_on": None},
                  {"countries": ["US", "DE"]}, {"countries": ["US", "US"]},
                  {"countries": ["us"]}, {"countries": ["USA"]}, {"countries": "US"},
                  {"countries": [None]}):
        with pytest.raises(UserError, match="entry 0"):
            directory.load_directory(_write(tmp_path, [{**GOOD, **patch}]))
    for key in ("industry", "size", "stage"):  # a missing tag key is a UserError, not a KeyError
        gone_key = {k: v for k, v in GOOD.items() if k != key}
        with pytest.raises(UserError, match=rf"entry 0.*{key} is missing"):
            directory.load_directory(_write(tmp_path, [gone_key]))
    loaded = directory.load_directory(_write(tmp_path, [GOOD]))[0]
    assert (loaded.countries, loaded.postings_at_verify, loaded.stage) == (("DE", "US"), 2, None)
    unknown = {**GOOD, "industry": None,
               "tag_basis": {"industry": "none", "size": "none", "stage": "none"}, "size": None}
    assert directory.load_directory(_write(tmp_path, [unknown]))[0].industry is None
    gone = _write(tmp_path, [GOOD])
    gone.write_text(json.dumps({"schema_version": 1, "entries": [GOOD]}), encoding="utf-8")
    with pytest.raises(UserError, match="different version"):
        directory.load_directory(gone)
    with pytest.raises(UserError, match="appears twice"):
        directory.load_directory(_write(tmp_path, [GOOD, GOOD]))
