"""tools/build_directory.py: verify seed boards through a scripted transport, write only good rows.

Purpose: prove the maintainer tool keeps a bad or unreachable board out of the directory and
says why, and that what it writes loads with directory.load_directory and filters by industry.
Logic: a scripted transport answers by URL; MIN_INTERVAL_SECONDS is zero so no test sleeps.
Guardrails: offline; the companies are fictional; every verification URL is the scan's own.
QA checklist: a new rejection reason gets a seed row, a scripted answer and an assertion here.
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest

import build_directory
from jobsearch import clock, directory, fetch
from jobsearch.fetch import TransportError, TransportResponse

FIXTURES = Path(__file__).resolve().parent / "fixtures" / "ats"
TODAY = "2026-11-17"


@pytest.fixture(autouse=True)
def _fixed_today(monkeypatch):
    monkeypatch.setattr(clock, "today_iso", lambda: TODAY)


MAINTAINER = {"industry": "maintainer", "size": "maintainer", "stage": "maintainer"}


def seed_row(company: str, ats: str, slug: str, industry: str | None = "manufacturing-hardware",
             size: str | None = "51-200", stage: str | None = "growth", **more) -> dict:
    row = {"company": company, "ats": ats, "slug": slug, "source": ["maintainer"],
           "industry": industry, "size": size, "stage": stage, "tag_basis": dict(MAINTAINER),
           "tagged_on": "2026-11-17"}
    return {**row, **more}


def gh_board(company: str, locations: list[str]) -> bytes:
    """A Greenhouse list with one posting per location string."""
    jobs = [{"id": n + 1, "title": f"Role {n + 1}", "company_name": company,
             "absolute_url": f"https://job-boards.example.com/x/jobs/{n + 1}",
             "location": {"name": place}, "content": f"Text of role {n + 1}."}
            for n, place in enumerate(locations)]
    return json.dumps({"jobs": jobs}, ensure_ascii=False).encode("utf-8")


def fixture_bytes(name: str) -> bytes:
    return (FIXTURES / name).read_bytes()


class Scripted:
    """Answers by the last path segment of the URL; records every URL requested."""

    def __init__(self, routes: dict) -> None:
        self.routes, self.urls = routes, []

    def __call__(self, url: str, headers) -> TransportResponse:
        self.urls.append(url)
        slug = url.split("?")[0].rstrip("/").split("/")[-1]
        if slug == "jobs":  # the Greenhouse list ends in /jobs
            slug = url.split("/boards/")[1].split("/")[0]
        route = self.routes[slug]
        if isinstance(route, Exception):
            raise route
        if isinstance(route, tuple):
            return TransportResponse(route[0], {}, route[1])
        return TransportResponse(200, {"content-type": "application/json"}, route)


GOOD_ROUTES = {
    "acme": fixture_bytes("greenhouse_list.json"),
    "acme-lever": fixture_bytes("lever_us_list.json"),
    "acme-eu": fixture_bytes("lever_eu_list.json"),
    "acme-ashby": fixture_bytes("ashby_list.json"),
}


def write_seed(tmp_path: Path, rows: list) -> Path:
    path = tmp_path / "seed.json"
    path.write_text(json.dumps({"rows": rows}), encoding="utf-8")
    return path


def run(tmp_path: Path, rows: list, routes: dict, capsys, extra: list[str] | None = None):
    out = tmp_path / "out" / "boards.json"
    transport = Scripted(routes)
    code = build_directory.main(
        ["--seed", str(write_seed(tmp_path, rows)), "--out", str(out),
         "--cache-dir", str(tmp_path / "cache"), *(extra or [])],
        transport=transport,
    )
    return code, out, transport, capsys.readouterr().out


def test_all_four_systems_verify_and_the_file_loads_and_filters(tmp_path, capsys) -> None:
    rows = [
        seed_row("Acme Robotics", "ashby", "acme-ashby", "software"),
        seed_row("Acme Robotics", "lever", "acme-lever"),
        seed_row("Acme Robotics", "lever_eu", "acme-eu"),
        seed_row("Acme Robotics", "greenhouse", "acme"),
    ]
    code, out, transport, text = run(tmp_path, rows, GOOD_ROUTES, capsys)
    assert code == 0
    assert "verified 4 of 4 rows" in text
    entries = directory.load_directory(out)
    assert [e.ats for e in entries] == ["ashby", "greenhouse", "lever", "lever_eu"]
    written = json.loads(out.read_text(encoding="utf-8"))["entries"]
    assert {r["identity"] for r in written} == {"company_name", "description_mentions"}
    assert all(r["last_verified"] == TODAY and r["postings_at_verify"] > 0 for r in written)
    assert all(r["tag_basis"] == MAINTAINER and r["tagged_on"] == "2026-11-17" for r in written)
    assert json.loads(out.read_text(encoding="utf-8"))["schema_version"] == 2
    assert [e.ats for e in directory.select_boards(entries, ["software"], [])] == ["ashby"]
    assert len(directory.select_boards(entries, ["manufacturing-hardware"], [])) == 3


def test_verification_requests_are_the_scans_own(tmp_path, capsys) -> None:
    rows = [seed_row("Acme Robotics", "greenhouse", "acme"),
            seed_row("Acme Robotics", "ashby", "acme-ashby")]
    _, _, transport, _ = run(tmp_path, rows, GOOD_ROUTES, capsys)
    assert sorted(transport.urls) == [
        "https://api.ashbyhq.com/posting-api/job-board/acme-ashby?includeCompensation=true",
        "https://boards-api.greenhouse.io/v1/boards/acme/jobs?content=true",
    ]


def test_rejected_rows_are_reported_with_a_reason_and_never_written(tmp_path, capsys) -> None:
    empty = json.dumps({"jobs": [], "meta": {"total": 0}}).encode()
    other = json.dumps({"jobs": [{"id": 1, "company_name": "Someone Else"}]}).encode()
    routes = {
        **GOOD_ROUTES,
        "gone": (404, b'{"status":404,"error":"Job not found"}'),
        "empty": empty,
        "wrong": other,
        "down": TransportError("no route"),
        "teapot": (403, b"forbidden"),
        "garbled": b"<html>not json</html>",
        "shape": json.dumps({"unexpected": True}).encode(),
    }
    rows = [
        seed_row("Acme Robotics", "greenhouse", "acme"),
        seed_row("Gone Co", "greenhouse", "gone"),
        seed_row("Empty Co", "greenhouse", "empty"),
        seed_row("Acme Robotics", "greenhouse", "wrong"),
        seed_row("Down Co", "greenhouse", "down"),
        seed_row("Teapot Co", "greenhouse", "teapot"),
        seed_row("Garbled Co", "greenhouse", "garbled"),
        seed_row("Shape Co", "greenhouse", "shape"),
        seed_row("Acme Robotics", "greenhouse", "acme"),
        seed_row("Bad Slug", "greenhouse", "a/b"),
        seed_row("Bad Vocab", "greenhouse", "x", industry="nope"),
    ]
    code, out, _, text = run(tmp_path, rows, routes, capsys)
    assert code == 0
    lines = [line for line in text.splitlines() if line.startswith("rejected")]
    def reason_of(line: str) -> str:
        return line.split(": ", 1)[1].split(" - ")[0]

    reasons = {line.split(" (")[0].removeprefix("rejected "): reason_of(line)
               for line in lines if "(" in line}
    assert reasons["Gone Co"] == "no_board"
    assert reasons["Empty Co"] == "empty_board"
    assert reasons["Down Co"] == "fetch_failed"
    assert reasons["Teapot Co"] == "fetch_failed"
    assert reasons["Garbled Co"] == "fetch_failed"
    assert reasons["Shape Co"] == "fetch_failed"
    assert any("greenhouse:wrong" in line and reason_of(line) == "identity_mismatch"
               for line in lines)
    assert any(reason_of(line) == "duplicate_row" for line in lines)
    assert any("Bad Slug" in line and reason_of(line) == "invalid_row" for line in lines)
    assert any("row 11" in line and reason_of(line) == "invalid_row" for line in lines)
    assert "verified 1 of 11 rows" in text
    counts = [line for line in text.splitlines() if line.split(" ")[0] in COUNT_ORDER]
    assert counts == ["invalid_row 2", "duplicate_row 1", "fetch_failed 4", "no_board 1",
                      "empty_board 1", "identity_mismatch 1"]
    assert [e.slug for e in directory.load_directory(out)] == ["acme"]


COUNT_ORDER = ("invalid_row", "duplicate_row", "fetch_failed", "too_large", "no_board",
               "empty_board", "no_name", "identity_mismatch")


def test_a_stale_cached_copy_is_a_failed_fetch_not_a_verification(tmp_path, monkeypatch) -> None:
    rows = [seed_row("Acme Robotics", "greenhouse", "acme")]
    entry, reason, _, _ = build_directory.verify_row(
        rows[0], cache_dir=tmp_path / "c", today=TODAY, transport=Scripted(GOOD_ROUTES))
    assert reason == "verified" and entry is not None
    stale = fetch.FetchResult(200, {}, GOOD_ROUTES["acme"], True, "2026-01-01T00:00:00Z",
                              stale=True)
    monkeypatch.setattr(fetch, "fetch", lambda *a, **k: stale)
    assert build_directory.verify_row(
        rows[0], cache_dir=tmp_path / "c", today=TODAY)[1:3] == (
        "fetch_failed", "only a stale cached copy was available")


def test_output_is_sorted_by_company_then_ats_then_id_and_is_stable(tmp_path, capsys) -> None:
    rows = [
        seed_row("zeta Robotics", "lever", "acme-lever"),
        seed_row("Acme Robotics", "lever_eu", "acme-eu"),
        seed_row("Acme Robotics", "greenhouse", "acme"),
        seed_row("Acme Robotics", "greenhouse", "acme-b"),
        seed_row("Acme Robotics", "greenhouse", "acme-a"),
    ]
    routes = {**GOOD_ROUTES, "acme-a": GOOD_ROUTES["acme"], "acme-b": GOOD_ROUTES["acme"]}
    _, out, _, _ = run(tmp_path, rows, routes, capsys)
    first = out.read_text(encoding="utf-8")
    keys = [(e.company, e.ats, e.slug) for e in directory.load_directory(out)]
    assert keys == [("Acme Robotics", "greenhouse", "acme"),
                    ("Acme Robotics", "greenhouse", "acme-a"),
                    ("Acme Robotics", "greenhouse", "acme-b"),
                    ("Acme Robotics", "lever_eu", "acme-eu")]
    # The Lever fixture names Acme Robotics only, so the "zeta Robotics" row fails identity.
    assert "zeta" not in first


def test_only_limits_the_run_and_the_output(tmp_path, capsys) -> None:
    rows = [seed_row("Acme Robotics", "greenhouse", "acme"),
            seed_row("Acme Robotics", "lever", "acme-lever"),
            seed_row("Other Co", "greenhouse", "other")]
    code, out, transport, text = run(tmp_path, rows, GOOD_ROUTES, capsys,
                                     ["--only", "acme robotics"])
    assert code == 0 and "verified 2 of 2 rows" in text
    assert len(transport.urls) == 2


def test_a_bad_seed_exits_two_and_writes_nothing(tmp_path, capsys) -> None:
    seed = tmp_path / "seed.json"
    seed.write_text("{not json", encoding="utf-8")
    out = tmp_path / "out.json"
    code = build_directory.main(["--seed", str(seed), "--out", str(out),
                                 "--cache-dir", str(tmp_path / "c")])
    assert code == 2 and not out.exists()
    seed.write_text('{"rows": 5}', encoding="utf-8")
    assert build_directory.main(["--seed", str(seed), "--out", str(out),
                                 "--cache-dir", str(tmp_path / "c")]) == 2


def test_the_cache_dir_is_required() -> None:
    with pytest.raises(SystemExit):
        build_directory.main(["--seed", "x"])


def test_the_tool_has_no_direct_clock_or_network_import() -> None:
    text = Path(build_directory.__file__).read_text(encoding="utf-8")
    assert "datetime.now" not in text and "import requests" not in text
    assert "fetch.fetch(" in text


def test_a_board_answer_at_the_body_cap_is_read_and_one_byte_over_is_too_large(
        tmp_path, monkeypatch, capsys) -> None:
    body = gh_board("Acme Robotics", ["Berlin, Germany"])
    monkeypatch.setattr(fetch, "MAX_BODY_BYTES", len(body))
    rows = [seed_row("Acme Robotics", "greenhouse", "exact"),
            seed_row("Big Co", "greenhouse", "over")]
    routes = {"exact": body, "over": body + b" "}
    _, out, _, text = run(tmp_path, rows, routes, capsys)
    assert [e.slug for e in directory.load_directory(out)] == ["exact"]
    assert ("rejected Big Co (greenhouse:over): too_large - the answer is larger than the "
            "fetch layer accepts") in text
    assert "too_large 1" in text.splitlines()


def test_a_greenhouse_row_with_no_name_takes_the_name_its_postings_carry(tmp_path, capsys) -> None:
    rows = [seed_row("", "greenhouse", "nameless")]
    _, out, _, text = run(tmp_path, rows, {"nameless": gh_board("Zoë Labs", ["Berlin, Germany"])},
                          capsys)
    assert "verified 1 of 1 rows" in text
    assert [e.company for e in directory.load_directory(out)] == ["Zoë Labs"]
    assert "Zoë Labs" in out.read_text(encoding="utf-8")  # UTF-8 text, not escaped


def test_a_company_name_from_a_board_is_cleaned_before_it_is_written(tmp_path, capsys) -> None:
    rows = [seed_row("", "greenhouse", "nameless")]
    _, out, _, text = run(
        tmp_path, rows, {"nameless": gh_board("Zo\u00eb\u200b  Labs\x07 \u2014 Inc", ["Berlin, Germany"])},
        capsys)
    assert "verified 1 of 1 rows" in text
    assert [e.company for e in directory.load_directory(out)] == ["Zo\u00eb Labs - Inc"]


def test_a_lever_row_with_no_name_is_left_out_as_no_name_and_its_extract_is_written(
        tmp_path, capsys) -> None:
    extracts = tmp_path / "scratch" / "extracts.jsonl"
    rows = [seed_row("", "lever", "acme-lever")]
    _, out, _, text = run(tmp_path, rows, GOOD_ROUTES, capsys, ["--extracts", str(extracts)])
    assert "no_name - no company name in the list or on the board" in text
    assert "no_name 1" in text.splitlines() and "verified 0 of 1 rows" in text
    written = [json.loads(line) for line in extracts.read_text(encoding="utf-8").splitlines()]
    assert [w["key"] for w in written] == ["lever:acme-lever"]
    assert written[0]["extract"].startswith("Titles: ")
    assert directory.load_directory(out) == []


def test_the_extract_is_clean_collapsed_and_bounded() -> None:
    from jobsearch.models import Posting
    base = dict(schema_version=1, source="ats", ats="greenhouse", board_slug="x", company="X",
                team=None, locations=[], work_mode_text=None, work_mode="unknown", posted=None,
                url_apply="https://example.com/a", url_posting=None, comp_min=None,
                comp_max=None, comp_currency=None, comp_interval=None, comp_source=None,
                fetched_at="2026-11-17T00:00:00Z")
    postings = [Posting(role_id=f"greenhouse:x:{n}", posting_id=str(n), title=f"T{n}",
                        description_text="  one\n\ttwo \u2014 " + "w" * 400, **base)
                for n in range(7, 0, -1)]
    text = build_directory.extract(postings)
    assert text.startswith("Titles: T1; T2; T3; T4; T5. one two - www")
    assert len(text) == len("Titles: T1; T2; T3; T4; T5. ") + 300


def test_countries_are_written_sorted_and_unique_from_the_postings(tmp_path, capsys) -> None:
    body = gh_board("Acme Robotics", ["Berlin, Germany", "Austin, TX", "Munich, Germany"])
    _, out, _, _ = run(tmp_path, [seed_row("Acme Robotics", "greenhouse", "acme")],
                       {"acme": body}, capsys)
    assert directory.load_directory(out)[0].countries == ("DE", "US")


def test_a_remote_posting_without_a_country_makes_the_countries_unknown(tmp_path, capsys) -> None:
    rows = [seed_row("Acme Robotics", "greenhouse", "bare"),
            seed_row("Acme Robotics", "greenhouse", "named"),
            seed_row("Acme Robotics", "greenhouse", "zone"),
            seed_row("Acme Robotics", "greenhouse", "blank")]
    routes = {"bare": gh_board("Acme Robotics", ["Berlin, Germany", "Remote"]),
              "named": gh_board("Acme Robotics", ["Remote - US", "Berlin, Germany"]),
              "zone": gh_board("Acme Robotics", ["Remote - EMEA"]),
              "blank": gh_board("Acme Robotics", ["Berlin, Germany", ""])}
    _, out, _, _ = run(tmp_path, rows, routes, capsys)
    found = {e.slug: e.countries for e in directory.load_directory(out)}
    assert found == {"bare": (), "named": ("DE", "US"), "zone": (), "blank": ()}


def test_a_seed_row_with_unknown_tags_writes_null_tags_with_basis_none(tmp_path, capsys) -> None:
    none = {"industry": "none", "size": "none", "stage": "none"}
    rows = [seed_row("Acme Robotics", "greenhouse", "acme", None, None, None, tag_basis=none,
                     source=["datakit457", "gilmetdinov"])]
    _, out, _, _ = run(tmp_path, rows, GOOD_ROUTES, capsys)
    written = json.loads(out.read_text(encoding="utf-8"))["entries"][0]
    assert (written["industry"], written["size"], written["stage"]) == (None, None, None)
    assert written["tag_basis"] == none
    assert "source" not in written
    assert directory.load_directory(out)[0].industry is None


@pytest.mark.parametrize("patch", [
    {"tag_basis": {"industry": "my own guess", "size": "maintainer", "stage": "maintainer"}},
    {"tag_basis": {"industry": "maintainer", "size": "maintainer"}},
    {"source": ["a blog"]}, {"source": []}, {"source": ["maintainer", "maintainer"]},
    {"source": "maintainer"},
    {"tag_basis": {"industry": "none", "size": "maintainer", "stage": "maintainer"}},
    {"industry": None},
    {"tagged_on": "soon"}, {"extra": 1},
])
def test_a_bad_seed_row_is_invalid_row(tmp_path, capsys, patch) -> None:
    _, out, transport, text = run(
        tmp_path, [seed_row("Acme Robotics", "greenhouse", "acme", **patch)], GOOD_ROUTES, capsys)
    assert "invalid_row 1" in text.splitlines() and transport.urls == []
    assert directory.load_directory(out) == []


def test_an_ashby_id_keeps_its_case_and_a_refused_id_never_reaches_a_url(tmp_path, capsys) -> None:
    rows = [seed_row("Acme Robotics", "ashby", "Acme-Ashby"),
            seed_row("Bad Id", "greenhouse", "..")]
    routes = {**GOOD_ROUTES, "Acme-Ashby": GOOD_ROUTES["acme-ashby"]}
    _, out, transport, text = run(tmp_path, rows, routes, capsys)
    assert [e.slug for e in directory.load_directory(out)] == ["Acme-Ashby"]
    assert len(transport.urls) == 1 and "invalid_row 1" in text.splitlines()
