"""The results board: one static page built from the same roles as the ranked file.

Purpose: prove that board.html lists every tier A and B role once, with the reason first, safe links
and the points each line added, and that a hostile posting cannot put markup, a script or a
non-https link on it.
Logic: roles and rank input are built in the test (the same builders tests/test_output.py uses),
board.render_board turns them into text, and the text is read back with the standard library's
HTMLParser, so every assertion is on elements, attributes and visible text and never on a regex
over markup. Page parts, states and stylesheet rules each have a named test. Every persona fixture
is ranked end to end for the points-add-up test.
Guardrails: fictional names only (Acme, example.com). No test opens a socket or a browser and the
scan dates are fixed strings.
QA checklist: a new element or attribute on the page is added to ALLOWED_TAGS or ALLOWED_ATTRS on
purpose; a changed stylesheet rule keeps the guardrail tests green; a changed line format also
changes tests/test_output.py.
"""

from __future__ import annotations

import dataclasses
import hashlib
import json
import re
from html.parser import HTMLParser
from pathlib import Path

import pytest
from helpers import PERSONA_NAMES
from test_output import DATE, criteria, rank_input, role, write
from test_stranger_pipeline import stage

from jobsearch import board, output, roles_store, tracker

PREVIOUS = "2026-11-10"
VOID = {"meta", "input", "link", "br", "img", "hr"}
ALLOWED_TAGS = {
    "html", "head", "meta", "title", "style", "body", "header", "div", "h1", "p", "input", "label",
    "span", "svg", "circle", "path", "main", "section", "h2", "ol", "li", "h3", "a", "dl", "dt", "dd",
    "article", "details", "summary", "code", "footer", "aside", "b"}
ALLOWED_ATTRS = {
    "lang", "charset", "name", "content", "http-equiv", "class", "type", "id", "for", "checked",
    "autocomplete", "role", "aria-label", "aria-labelledby", "aria-hidden", "title", "viewbox",
    "width", "height", "cx", "cy", "r", "d", "fill", "stroke", "href", "rel", "target", "open"}
HOSTILE = "<script>alert(1)</script><img src=x onerror=1> \"quoted\" 'single' & more"


class Page(HTMLParser):
    """The page as a flat list of elements: tag, attributes, and the text under each."""

    def __init__(self, text: str) -> None:
        super().__init__(convert_charrefs=True)
        self.elements: list[dict] = []
        self._stack: list[dict] = []
        self.feed(text)
        self.close()

    def handle_starttag(self, tag, attrs):
        element = {"tag": tag, "attrs": dict(attrs), "text": []}
        if self._stack:
            element["parent"] = self._stack[-1]
        self.elements.append(element)
        if tag not in VOID:
            self._stack.append(element)

    def handle_endtag(self, tag):
        if tag in VOID:
            return
        while self._stack:
            if self._stack.pop()["tag"] == tag:
                return

    def handle_data(self, data):
        for element in self._stack:
            element["text"].append(data)

    def find(self, tag: str | None = None, cls: str | None = None, **attrs) -> list[dict]:
        out = []
        for element in self.elements:
            classes = element["attrs"].get("class", "").split()
            if (tag in (None, element["tag"]) and (cls is None or cls in classes)
                    and all(element["attrs"].get(k) == v for k, v in attrs.items())):
                out.append(element)
        return out

    def text_of(self, element: dict) -> str:
        return "".join(element["text"])


def parse(text: str) -> Page:
    return Page(text)


def fresh(item, **changes):
    """A role first seen on the scan date, so a rerun calls it new."""
    return dataclasses.replace(item, first_seen=DATE, **changes)


def render(tmp_path: Path, roles: list, *, previous: str | None = PREVIOUS, cfg=None) -> str:
    if previous is not None:
        scan = tmp_path / "scans" / previous
        scan.mkdir(parents=True, exist_ok=True)
        (scan / "scan-meta.json").write_text("{}", encoding="utf-8")
    return board.render_board(tmp_path, rank_input(roles), roles, cfg or criteria())


def entries(page: Page) -> list[dict]:
    return page.find("li", "entry")


def tier_counts(page: Page) -> list[str]:
    """The count in each tier heading, which the lanes' counts do not join."""
    return [page.text_of(e) for e in page.find("span", "count") if e["parent"]["attrs"].get("class") == "group"]


def track(folder: Path, role_id: str, to: str, on: str = "2026-11-12") -> None:
    """One status change by the user, written as the track command would write it."""
    tracker.append_changes(folder, [tracker.Change(role_id, to, on, "you", None, None)])


def _inside(element: dict, ancestor: dict) -> bool:
    node = element
    while "parent" in node:
        node = node["parent"]
        if node is ancestor:
            return True
    return False


# ------------------------------------------------------------------------- one entry per role

def test_every_tier_a_and_b_role_is_listed_once_and_no_tier_c_role_is(tmp_path):
    roles = [role("a1", 90, company="Alpha"), role("b1", 60, company="Beta"),
             role("c1", 30, company="Gamma Only")]
    page = parse(render(tmp_path, roles))
    names = [page.text_of(e) for e in page.find("p", "company") if e["parent"]["tag"] == "div"]
    assert sorted(names) == ["Alpha", "Beta"]
    assert len(entries(page)) == 2
    assert "Gamma Only" not in page.text_of(page.elements[0])


def test_tier_a_shows_first_and_each_entry_carries_its_tier_line_company_and_reason(tmp_path):
    roles = [role("b1", 60, company="Beta"), role("a1", 90, company="Alpha")]
    page = parse(render(tmp_path, roles))
    sections = [s for s in page.find("section") if s["attrs"]["class"] != "lane"]
    assert [s["attrs"]["class"] for s in sections] == ["sec sec-a", "sec sec-b"]
    first = entries(page)[0]
    row = [e for e in page.elements if e.get("parent") is first and e["attrs"].get("class") == "row"][0]
    text = page.text_of(row)
    assert "Alpha" in text and "Tier A, score 90" in text and "Why it fitsReason for a1." in text


def test_two_roles_with_one_title_at_one_company_are_two_entries_with_two_ids(tmp_path):
    roles = [role("greenhouse:acme:1", 80, company="Acme", title="Operations Manager"),
             role("lever:acme:2", 80, company="Acme", title="Operations Manager")]
    page = parse(render(tmp_path, roles, cfg=criteria(one_per_company=True)))
    found = entries(page)
    assert len(found) == 2
    ids = [e["attrs"]["id"] for e in found]
    assert len(set(ids)) == 2
    assert len({d["attrs"]["id"] for d in page.find("article", "detail")}) == 2


def test_ids_are_unique_hash_made_and_none_is_closed(tmp_path):
    roles = [role(f"r{i}", 90 - i, company=f"Co {i}", title=HOSTILE) for i in range(6)]
    page = parse(render(tmp_path, roles))
    ids = [e["attrs"]["id"] for e in page.elements if "id" in e["attrs"]
           and e["tag"] not in ("input", "section", "h2", "label")]
    assert len(ids) == len(set(ids)) == 18
    assert all(re.fullmatch(r"[a-z0-9-]+", i) for i in ids)
    assert all(i.startswith(("r-", "d-r-", "dt-r-")) for i in ids)
    assert "closed" not in {e["attrs"].get("id") for e in page.elements}
    every = {e["attrs"]["id"] for e in page.elements if "id" in e["attrs"]}
    for link in page.find("a"):
        href = link["attrs"]["href"]
        if href.startswith("#") and href != "#closed":
            assert href[1:] in every


def test_equal_scores_print_in_the_engines_own_order(tmp_path):
    roles = [role("z", 70, company="Zed"), role("y", 70, company="Alpha"), role("x", 70, company="Mid")]
    page = parse(render(tmp_path, roles))
    names = [page.text_of(e) for e in page.find("p", "company") if e["parent"]["tag"] == "div"]
    assert names == ["Alpha", "Mid", "Zed"]


def test_a_role_held_at_tier_b_by_its_cap_sits_in_tier_b_with_its_held_line(tmp_path):
    held = role("h1", 95, company="Heldco", tier_cap="B", cap_reasons=["the title reads as senior level"])
    page = parse(render(tmp_path, [held]))
    assert _inside(entries(page)[0], page.find("section", "sec-b")[0])
    lines = {page.text_of(e) for e in page.find("p", "held")}
    assert lines == {"Held at tier B: the title reads as senior level."}


def test_the_tier_line_is_the_ranked_markdowns_own(tmp_path):
    roles = [role("a1", 90, company="Alpha"),
             role("p1", 60, company="Prov", provisional=True, coverage=45)]
    written = write(tmp_path, roles)
    page = parse(board_text(tmp_path))
    shown = {page.text_of(e) for e in page.find("p", "tier") if e["parent"]["tag"] == "div"}
    for item in roles:
        line = output.tier_line(item, output.role_tier(item, criteria()))
        assert line in shown and line in written["md"]
    assert "Tier B, score 60, provisional (based on 45 percent of your criteria)" in shown


def board_text(folder: Path) -> str:
    return (folder / "board.html").read_text(encoding="utf-8")


# --------------------------------------------------------------------------------- new first

def test_new_roles_come_first_in_their_tier_and_carry_the_label(tmp_path):
    old_top, new_low = role("o1", 95, company="Oldtop"), fresh(role("n1", 85, company="Newlow"))
    page = parse(render(tmp_path, [old_top, new_low]))
    names = [page.text_of(e) for e in page.find("p", "company") if e["parent"]["tag"] == "div"]
    assert names == ["Newlow", "Oldtop"]
    labels = page.find("p", "new")
    assert {page.text_of(e) for e in labels} == {"New"}
    assert len(labels) == 2  # the entry's row and its detail


def test_a_first_scan_marks_nothing_and_says_so(tmp_path):
    page = parse(render(tmp_path, [fresh(role("a1", 90)), role("a2", 80)], previous=None))
    assert page.find("p", "new") == [] and page.find("span", "fresh") == []
    assert page.text_of(page.find("p", "scan")[0]) == "Scan of 2026-11-17. First scan, so every role is new."
    assert all("new" not in text for text in tier_counts(page))


def test_a_second_scan_of_the_date_labels_and_counts_only_what_the_earlier_scan_had_not_found(tmp_path):
    items = [fresh(role("a1", 90, company="One")), fresh(role("a2", 80, company="Two")),
             fresh(role("b1", 60, company="Three"))]
    scan = dataclasses.replace(rank_input(items), seen_today=frozenset({"a2"}))
    page = parse(board.render_board(tmp_path, scan, items, criteria()))
    assert page.text_of(page.find("p", "scan")[0]) == (
        "Scan of 2026-11-17. 2 new since your earlier scan on 2026-11-17.")
    assert tier_counts(page) == ["2 roles, 1 new", "1 role, 1 new"]
    assert len(page.find("span", "fresh")) == 2 and len(page.find("p", "new")) == 4


def test_a_second_scan_of_the_date_with_nothing_new_says_so_and_marks_nothing(tmp_path):
    item = fresh(role("a1", 90))
    scan = dataclasses.replace(rank_input([item]), seen_today=frozenset({"a1"}))
    page = parse(board.render_board(tmp_path, scan, [item], criteria()))
    assert page.text_of(page.find("p", "scan")[0]) == (
        "Scan of 2026-11-17. Nothing new since your earlier scan on 2026-11-17.")
    assert page.find("p", "new") == [] and page.find("span", "fresh") == []


def test_nothing_new_is_said_once_and_marks_nothing(tmp_path):
    page = parse(render(tmp_path, [role("a1", 90), role("b1", 60)]))
    assert page.text_of(page.find("p", "scan")[0]) == (
        "Scan of 2026-11-17. Nothing new since the scan of 2026-11-10.")
    assert page.find("p", "new") == [] and page.find("span", "fresh") == []
    assert all("new" not in text for text in tier_counts(page))


def test_new_roles_are_counted_in_the_scan_line_and_the_headings(tmp_path):
    roles = [fresh(role("a1", 90, company="One")), role("a2", 80, company="Two"),
             fresh(role("b1", 60, company="Three"))]
    page = parse(render(tmp_path, roles))
    assert page.text_of(page.find("p", "scan")[0]) == (
        "Scan of 2026-11-17. 2 new since the scan of 2026-11-10.")
    assert tier_counts(page) == ["2 roles, 1 new", "1 role, 1 new"]
    assert len(page.find("span", "fresh")) == 2


# ----------------------------------------------------------------------------- hostile text

def test_hostile_text_shows_as_text_and_adds_no_element_or_attribute(tmp_path):
    hostile = role("a1", 90, company=HOSTILE, title=HOSTILE,
                   reason_lines=[(HOSTILE, HOSTILE), ("Where and how", HOSTILE)],
                   tier_cap="B", cap_reasons=[HOSTILE])
    hostile = dataclasses.replace(hostile, last_seen=HOSTILE)
    page = parse(render(tmp_path, [hostile]))
    tags = {e["tag"] for e in page.elements}
    attrs = {k for e in page.elements for k in e["attrs"]}
    assert tags <= ALLOWED_TAGS and attrs <= ALLOWED_ATTRS
    assert not any(k.startswith("on") for k in attrs)
    shown = " ".join(output.clean_text(HOSTILE).split())
    assert page.text_of(page.find("h3", "title")[0]) == shown
    assert page.text_of(page.find("p", "company")[0]) == shown
    assert page.text_of(page.find("p", "held")[0]) == f"Held at tier B: {shown}."
    source = render(tmp_path, [hostile])
    assert "<script" not in source.split("</style>", 1)[1]
    assert "<img" not in source and "&quot;quoted&quot;" in source


SCAN = DATE + "&lt;"  # a date-like string whose raw form would read back as a "<"
PRIOR = PREVIOUS + "&lt;"


@pytest.mark.parametrize("previous, is_new, tail", [
    (None, False, "First scan, so every role is new."),
    (PRIOR, True, f"1 new since the scan of {PRIOR}."),
    (PRIOR, False, f"Nothing new since the scan of {PRIOR}.")])
def test_the_scan_and_previous_dates_are_escaped_on_the_scan_line(tmp_path, previous, is_new, tail):
    item = dataclasses.replace(role("a1", 90), first_seen=SCAN if is_new else PREVIOUS)
    if previous:
        (tmp_path / "scans" / previous).mkdir(parents=True)
        (tmp_path / "scans" / previous / "scan-meta.json").write_text("{}", encoding="utf-8")
    scan = dataclasses.replace(rank_input([item]), scan_date=SCAN)
    page = parse(board.render_board(tmp_path, scan, [item], criteria()))
    assert page.text_of(page.find("p", "scan")[0]) == f"Scan of {SCAN}. {tail}"


def test_the_scan_date_is_escaped_on_the_same_date_scan_line(tmp_path):
    item = dataclasses.replace(role("a1", 90), first_seen=SCAN)
    scan = dataclasses.replace(rank_input([item]), scan_date=SCAN, seen_today=frozenset())
    page = parse(board.render_board(tmp_path, scan, [item], criteria()))
    assert page.text_of(page.find("p", "scan")[0]) == (
        f"Scan of {SCAN}. 1 new since your earlier scan on {SCAN}.")


def test_text_is_escaped_once_and_hidden_characters_are_removed(tmp_path):
    item = role("a1", 90, company="R&D Co", title="R&D‮ Lead​ Manager")
    source = render(tmp_path, [item])
    assert "R&amp;D Co" in source and "&amp;amp;" not in source
    assert "‮" not in source and "​" not in source
    page = parse(source)
    assert page.text_of(page.find("h3", "title")[0]) == "R&D Lead Manager"
    assert page.text_of(page.find("p", "company")[0]) == "R&D Co"


# ------------------------------------------------------------------------------------- links

@pytest.mark.parametrize("url", [
    "javascript:alert(1)", "http://example.com/x", "data:text/html,x", "https://exa<mple.com/x",
    "https://example.com/a b", "", "//example.com/x"])
def test_an_unusable_apply_url_shows_the_no_link_sentence_and_no_link(tmp_path, url):
    page = parse(render(tmp_path, [role("a1", 90, url=url)]))
    none = page.find("p", "apply")
    assert [page.text_of(e) for e in none] == [output.apply_link(url)]
    assert none[0]["attrs"]["class"] == "apply none"
    assert [e["attrs"]["href"] for e in page.find("a")] == ["#d-" + entries(page)[0]["attrs"]["id"],
                                                            "#closed"]


def test_an_apply_url_is_escaped_for_the_attribute(tmp_path):
    url = 'https://jobs.example.com/a?b=1&c="d"'
    source = render(tmp_path, [role("a1", 90, url=url)])
    assert "&amp;c=&quot;d&quot;" in source
    page = parse(source)
    apply = [e for e in page.find("a") if page.text_of(e).startswith("Apply")][0]
    assert apply["attrs"]["href"] == url


def test_a_company_link_is_escaped_and_never_made_from_a_url_with_a_space(tmp_path):
    roles = [role('greenhouse:ac"me:1', 90, company="Acme"), role("lever:be ta:2", 80, company="Beta")]
    hrefs = [e["attrs"]["href"] for e in parse(render(tmp_path, roles)).find("a")]
    assert 'https://boards.greenhouse.io/ac"me' in hrefs
    assert not [h for h in hrefs if "jobs.lever.co" in h]


def test_every_href_is_https_or_a_fragment_and_every_external_link_is_safe(tmp_path):
    roles = [role("greenhouse:acme:1", 90, company="Acme"), role("pasted:-:abc123abc123", 80),
             role("lever:beta:9", 70, url="http://example.com/x")]
    page = parse(render(tmp_path, roles))
    hrefs = [e["attrs"]["href"] for e in page.find("a")]
    assert all(h.startswith(("https://", "#")) for h in hrefs)
    external = [e for e in page.find("a") if e["attrs"]["href"].startswith("https://")]
    assert len(external) == 4  # two apply links, two company links
    for link in external:
        assert link["attrs"]["rel"] == "noopener noreferrer" and link["attrs"]["target"] == "_blank"
        assert "(opens in a new tab)" in page.text_of(link)
        assert output.apply_link(link["attrs"]["href"]) == f"<{link['attrs']['href']}>"
    assert "https://boards.greenhouse.io/acme" in hrefs and "https://jobs.lever.co/beta" in hrefs


def test_a_pasted_role_shows_its_company_as_plain_text(tmp_path):
    page = parse(render(tmp_path, [role("pasted:-:abc123abc123", 90, company="Pasted Co")]))
    head = page.find("header", "d-head")[0]
    company = [e for e in page.find("p", "company") if e["parent"] is head][0]
    assert page.text_of(company) == "Pasted Co" and not [e for e in page.find("a") if e["parent"] is company]


def test_an_unknown_ats_gets_no_company_link(tmp_path):
    page = parse(render(tmp_path, [role("workday:acme:1", 90, company="Acme")]))
    head = page.find("header", "d-head")[0]
    assert not [e for e in page.find("a") if e["parent"]["parent"] is head]


# ------------------------------------------------------------------------------- the bill

def test_the_detail_shows_each_line_the_bonus_the_score_and_the_date(tmp_path):
    item = role("a1", 90, reason_lines=[("Why it fits", "Title matches."), ("Pay", "Pay is fine.")])
    page = parse(render(tmp_path, [item]))
    detail = page.find("article", "detail")[0]
    rows = [e for e in page.find("dl", "lines")[0:1]]
    text = page.text_of(rows[0])
    assert "Why it fits" in text and "Score" in text and "90 of 100" in text
    assert "The points above add up to it." in text and "Last seen open2026-11-17" in text
    assert "Bonus" not in text
    assert detail["attrs"]["aria-labelledby"].startswith("dt-r-")


def test_a_bonus_row_reads_the_applied_bonus_and_says_when_the_score_stopped(tmp_path):
    item = dataclasses.replace(role("a1", 90), bonus_points=40)
    text = page_text_of_lines(render(tmp_path, [item]))
    assert "Bonus" in text and "+33" in text
    assert "Added on top of the 100 by the bonuses in your criteria." in text
    assert "They earned 40, and a score stops at 100." in text


def test_a_line_that_was_not_scored_is_said_to_be_left_out_of_the_hundred(tmp_path):
    item = role("a1", 90, reason_lines=[("Why it fits", "Reason for a1."),
                                        ("Also not stated", "The posting does not say.")])
    text = page_text_of_lines(render(tmp_path, [item]))
    assert "not scored" in text
    assert "A line that was not scored is left out of the 100." in text


def page_text_of_lines(source: str) -> str:
    page = parse(source)
    return page.text_of(page.find("dl", "lines")[0])


# ----------------------------------------------------------------------- written by rank

def test_write_ranked_writes_board_html_atomically_and_lists_it(tmp_path):
    out = write(tmp_path, [role("a1", 90)])
    assert "board.html" in out["wrote"]
    assert (tmp_path / "board.html").is_file()
    assert not [p for p in tmp_path.iterdir() if p.name.endswith(".tmp")]


def test_ranking_twice_writes_identical_bytes_with_no_path_and_no_carriage_return(tmp_path):
    roles = [role("a1", 90), fresh(role("b1", 60, company="Beta"))]
    write(tmp_path, roles)
    first = (tmp_path / "board.html").read_bytes()
    write(tmp_path, list(reversed(roles)))
    second = (tmp_path / "board.html").read_bytes()
    assert first == second
    assert b"\r" not in first and str(tmp_path).encode() not in first
    assert json.loads(json.dumps(first.decode("utf-8")))  # valid UTF-8 text


# ------------------------------------------------------------------------- header and choices

def many(count: int, tier_score: int, prefix: str, *, new: int = 0) -> list:
    roles = [role(f"{prefix}{i}", tier_score - i, company=f"{prefix.upper()} Co {i}") for i in range(count)]
    return [fresh(r) if i < new else r for i, r in enumerate(roles)]


def test_the_header_holds_the_title_the_scan_line_the_tier_radios_and_one_theme_checkbox(tmp_path):
    source = render(tmp_path, [role("a1", 90), role("b1", 60)])
    page = parse(source)
    assert page.text_of(page.find("h1")[0]) == "Results board"
    groups = [e["attrs"]["aria-label"] for e in page.find("div") if e["attrs"].get("role") == "radiogroup"]
    assert groups == ["Tier"]  # the theme choice is no group
    radios = [e for e in page.find("input") if e["attrs"]["type"] == "radio"]
    assert [r["attrs"]["id"] for r in radios] == ["tier-a", "tier-b"]
    assert {r["attrs"]["name"] for r in radios} == {"tier"}
    boxes = page.find("input", type="checkbox")
    assert [b["attrs"]["id"] for b in boxes] == ["theme-other"] and "checked" not in boxes[0]["attrs"]
    assert all(r["attrs"]["autocomplete"] == "off" for r in [*radios, *boxes])
    assert [r["attrs"]["id"] for r in page.find("input") if "checked" in r["attrs"]] == ["tier-a"]
    theme = page.find("div", "theme")[0]
    assert set(theme["attrs"]) == {"class"}  # no role and no aria-label on it
    assert not re.search(r"theme-(auto|light|dark)", source)


def test_the_theme_label_is_named_and_titled_and_holds_a_sun_and_a_moon(tmp_path):
    page = parse(render(tmp_path, [role("a1", 90)]))
    labels = [e for e in page.find("label") if e["attrs"]["for"].startswith("theme-")]
    assert [(e["attrs"]["for"], e["attrs"]["title"], page.text_of(e)) for e in labels] == [
        ("theme-other", "Switch between light and dark", "Switch between light and dark")]
    icons = [e for e in page.find("svg")]
    assert [(e["attrs"]["class"], e["attrs"]["aria-hidden"]) for e in icons] == [("sun", "true"), ("moon", "true")]
    assert all(e["parent"] is labels[0] for e in icons)


def test_a_tier_choice_speaks_its_count_and_its_new_roles(tmp_path):
    roles = many(10, 95, "a", new=3) + many(1, 60, "b")
    page = parse(render(tmp_path, roles))
    labels = {e["attrs"]["for"]: page.text_of(e) for e in page.find("label")}
    assert labels["tier-a"] == "Tier A 10 roles, 3 new"
    assert labels["tier-b"] == "Tier B 1 role"
    assert len(page.find("span", "fresh")) == 1


def test_the_page_opens_on_tier_b_only_when_tier_a_is_empty_and_tier_b_is_not(tmp_path):
    def checked(roles):
        page = parse(render(tmp_path, roles))
        return [r["attrs"]["id"] for r in page.find("input") if "checked" in r["attrs"]][0]
    assert checked([role("b1", 60)]) == "tier-b"
    assert checked([role("a1", 90)]) == "tier-a"
    assert checked([]) == "tier-a"
    assert checked([role("a1", 90), role("b1", 60)]) == "tier-a"


def test_headings_count_zero_one_and_many_roles_and_new_ones(tmp_path):
    cases = [([], ["0 roles", "0 roles"]), ([role("a1", 90)], ["1 role", "0 roles"]),
             (many(10, 95, "a"), ["10 roles", "0 roles"]),
             (many(10, 95, "a", new=3), ["10 roles, 3 new", "0 roles"]),
             ([fresh(role("a1", 90))], ["1 role, 1 new", "0 roles"])]
    for roles, expected in cases:
        page = parse(render(tmp_path, roles))
        assert tier_counts(page) == expected
    page = parse(render(tmp_path, [role("a1", 90)]))
    assert [page.text_of(e) for e in page.find("h2", "group")] == ["Tier A 1 role", "Tier B 0 roles"]


def test_an_empty_tier_keeps_the_panel_form_and_says_what_the_other_tier_holds(tmp_path):
    page = parse(render(tmp_path, many(20, 69, "b")))
    sec_a = page.find("section", "sec-a")[0]
    assert page.text_of(sec_a) == "Tier A 0 rolesNo tier A roles in this scan. Tier B has 20 roles."
    page = parse(render(tmp_path, [role("a1", 90)]))
    assert page.text_of(page.find("section", "sec-b")[0]) == (
        "Tier B 0 rolesNo tier B roles in this scan. Tier A has 1 role.")


def test_zero_roles_still_writes_both_panels_and_the_foot(tmp_path):
    page = parse(render(tmp_path, []))
    assert [page.text_of(e) for e in page.find("p", "empty")] == [
        "No tier A roles in this scan.", "No tier B roles in this scan."]
    assert page.find("article") == []
    assert "Tier C roles are in" in page.text_of(page.find("footer")[0])
    assert page.text_of(page.find("p", "scan")[0]) == (
        "Scan of 2026-11-17. Nothing new since the scan of 2026-11-10.")


def test_the_first_role_of_each_tier_is_the_default_pane_and_an_empty_tier_has_none(tmp_path):
    page = parse(render(tmp_path, many(3, 95, "a") + many(2, 60, "b")))
    defaults = page.find("article", "is-default")
    assert len(defaults) == 2
    for tier, default in zip(("sec-a", "sec-b"), defaults):
        first_entry = [e for e in entries(page) if _inside(e, page.find("section", tier)[0])][0]
        assert default["attrs"]["id"] == "d-" + first_entry["attrs"]["id"]
    assert len(parse(render(tmp_path, many(2, 95, "a"))).find("article", "is-default")) == 1
    assert parse(render(tmp_path, [])).find("article", "is-default") == []


def test_the_first_card_of_the_rail_is_the_default_pane_when_its_tier_lists_no_role(tmp_path):
    first, second, jay = role("s1", 90, company="Sam"), role("s2", 80, company="Sky"), role("j1", 85, company="Jay")
    track(tmp_path, "s1", "saved", "2026-11-01")
    track(tmp_path, "s2", "saved", "2026-11-02")
    track(tmp_path, "j1", "rejected")
    page = parse(render(tmp_path, [first, second, jay]))
    defaults = page.find("article", "is-default")
    assert len(defaults) == 1 and _inside(defaults[0], card_of(page, first))
    both = parse(render(tmp_path, [first, second, jay, role("a9", 70, company="Ace")]))
    assert len(both.find("article", "is-default")) == 2  # the list role's and the first card's
    assert parse(render(tmp_path, [])).find("article", "is-default") == []
    only = tmp_path / "rejected-only"
    only.mkdir()
    track(only, "j1", "rejected")
    page = parse(render(only, [jay]))
    marked = page.find("article", "is-default")
    assert len(marked) == 1 and _inside(marked[0], card_of(page, jay))


def test_tier_b_has_tier_as_form(tmp_path):
    page = parse(render(tmp_path, many(2, 95, "a") + many(2, 60, "b")))

    def shape(section: str) -> list:
        sec = page.find("section", section)[0]
        return [(e["tag"], e["attrs"].get("class", "").replace(section, "").strip())
                for e in page.elements if e is sec or _inside(e, sec)]
    assert shape("sec-a") == shape("sec-b")
    assert not [e for e in page.elements if "tier-c" in e["attrs"].get("class", "")
                or e["attrs"].get("id") in ("tier-c", "h-c")]


# ---------------------------------------------------------------- help note, foot and the head

def test_the_help_note_is_closed_and_says_what_a_click_does_and_how_to_open_it_again(tmp_path):
    page = parse(render(tmp_path, [role("a1", 90)]))
    note = page.find("details", "help")[0]
    assert "open" not in note["attrs"]
    assert page.text_of(page.find("summary")[0]) == "How this board works"
    paragraphs = [e for e in page.find("p") if e["parent"] is note]
    assert len(paragraphs) == 4
    assert "Nothing on it can be changed here." in page.text_of(paragraphs[0])
    assert "Click a role" in page.text_of(paragraphs[1])
    third = page.text_of(paragraphs[2])
    assert "/job-search-prioritizer:scan" in third
    assert third.endswith("To open it again without a scan, ask Claude to open your board.")
    assert page.text_of(paragraphs[3]) == (
        'To set a status, tell Claude, for example "I applied to the Operations Manager role at Acme". '
        "To take one off, tell Claude to clear it.")


def help_note(source: str) -> str:
    return source[source.index('<details class="help">'):source.index("</details>", source.index('<details class="help">'))]


def test_the_help_note_defines_the_five_statuses_from_the_one_source_the_track_command_prints(tmp_path):
    page = parse(render(tmp_path, [role("a1", 90)]))
    note = page.find("details", "help")[0]
    rows = [e for e in page.find("div") if _inside(e, note)]
    pairs = [(page.text_of([d for d in page.find("dt") if d["parent"] is row][0]),
              page.text_of([d for d in page.find("dd") if d["parent"] is row][0])) for row in rows]
    assert pairs == [(status.capitalize(), text) for status, text in tracker.DEFINITIONS.items()]
    assert [p[0] for p in pairs] == ["Saved", "Applied", "Interviewing", "Rejected", "Archived"]


def test_the_help_note_is_byte_identical_across_boards_built_from_different_postings(tmp_path):
    first = render(tmp_path, [role("a1", 90, company="Alpha", title="Chief of Staff")])
    other = tmp_path / "other"
    other.mkdir()
    second = render(other, [role("z9", 70, company=HOSTILE, title=HOSTILE), role("b1", 60)])
    assert help_note(first) == help_note(second)
    assert "Alpha" not in help_note(first) and "script" not in help_note(second)


def write_closed(folder: Path, names: list[tuple[str, str]], ids: list[str] | None = None) -> None:
    scan = folder / "scans" / DATE
    scan.mkdir(parents=True, exist_ok=True)
    rows = [{"role_id": ids[i] if ids else f"greenhouse:x:{i}", "company": c, "title": t}
            for i, (t, c) in enumerate(names)]
    (scan / "scan-meta.json").write_text(json.dumps({"closed_roles": rows}), encoding="utf-8")


def closed_block(page: Page) -> list[tuple[str, str]]:
    """The foot's closed block as (tag, text) pairs: its paragraphs, and each name of its list."""
    [block] = page.find("div", "closed")
    return [(e["tag"], page.text_of(e)) for e in page.elements
            if (e.get("parent") is block and e["tag"] != "ol") or (e["tag"] == "li" and e["parent"]["parent"] is block)]


def test_the_foot_has_no_closed_block_when_nothing_closed_or_nothing_is_named_or_counted(tmp_path):
    page = parse(render(tmp_path, [role("a1", 90)]))
    assert page.find("div", "closed") == []
    assert page.text_of(page.find("footer")[0]) == "Tier C roles are in ranked/ranked-2026-11-17.md."
    write_closed(tmp_path, [("Operations Manager", "Marlow Example"), ("Program <b>Manager</b>", "Sedge <i>Co</i>")])
    write_ranked(tmp_path, PREVIOUS, ("greenhouse:x:1", "A", 90))  # one of the hostile names was on the list
    written = write(tmp_path, [role("a1", 90)])
    assert "2 roles closed since your last scan" in written["md"]  # the ranked file still names them all
    page = parse(board_text(tmp_path))
    assert closed_block(page) == [
        ("p", "1 role from your list closed since your last scan:"), ("li", "Program <b>Manager</b> at Sedge <i>Co</i>"),
        ("p", "1 role not on your list also closed. Every closed role is in ranked/ranked-2026-11-17.md.")]
    assert page.find("b") == [] and page.find("i") == []


def test_the_closed_block_names_the_roles_from_your_list_one_per_line_and_counts_the_rest(tmp_path):
    write_closed(tmp_path, [("Operations Manager", "Marlow Example"), ("Program Manager", "Sedge Co"),
                            ("Data Lead", "Tern Co"), ("Chief of Staff", "Gamma")], ["x0", "x1", "x2", "x3"])
    write_ranked(tmp_path, PREVIOUS, ("x0", "A", 90), ("x1", "C", 40))
    track(tmp_path, "x3", "saved", "2026-11-05")
    page = parse(render(tmp_path, [role("a1", 90)]))
    assert closed_block(page) == [
        ("p", "2 roles from your list closed since your last scan:"),
        ("li", "Chief of Staff at Gamma"), ("li", "Operations Manager at Marlow Example"),
        ("p", "2 roles not on your list also closed. Every closed role is in ranked/ranked-2026-11-17.md.")]


def test_with_no_closed_role_from_your_list_the_block_is_one_count_and_the_pointer(tmp_path):
    write_closed(tmp_path, [("Data Lead", "Tern Co")], ["x2"])
    page = parse(render(tmp_path, [role("a1", 90)]))
    assert closed_block(page) == [
        ("p", "1 role not on your list closed since your last scan. Every closed role is in ranked/ranked-2026-11-17.md.")]


def test_a_closed_posting_whose_job_this_scan_ranks_is_left_out_and_two_postings_of_one_job_are_named_once(tmp_path):
    save_records(tmp_path, record_of("g1", company="Gamma", title="Chief of Staff", status="closed", closed_on=DATE),
                 record_of("g2", company="Gamma", title="Chief of Staff"))
    write_ranked(tmp_path, PREVIOUS, ("g1", "A", 90))
    write_closed(tmp_path, [("Chief of Staff", "Gamma")], ["g1"])
    page = parse(render(tmp_path, [role("g2", 90, company="Gamma", title="Chief of Staff")]))
    assert page.find("div", "closed") == []
    save_records(tmp_path, record_of("g1", company="Gamma", title="Chief of Staff", status="closed", closed_on=DATE),
                 record_of("g2", company="Gamma", title="Chief of Staff", status="closed", closed_on=DATE))
    write_closed(tmp_path, [("Chief of Staff", "Gamma"), ("Chief of Staff", "Gamma")], ["g1", "g2"])
    track(tmp_path, "g1", "saved", "2026-11-05")
    track(tmp_path, "g2", "saved", "2026-11-06")
    page = parse(render(tmp_path, [role("a1", 90)]))
    assert closed_block(page) == [
        ("p", "1 role from your list closed since your last scan:"), ("li", "Chief of Staff at Gamma"),
        ("p", "Every closed role is in ranked/ranked-2026-11-17.md.")]


def test_a_closed_posting_whose_job_has_an_open_posting_this_scan_does_not_rank_is_neither_named_nor_counted(tmp_path):
    save_records(tmp_path, record_of("f1", company="Flexport", title="Operations Associate", status="closed", closed_on=DATE),
                 record_of("f2", company="Flexport", title="Operations Associate"),
                 record_of("h1", company="Hobart", title="Data Lead", status="closed", closed_on=DATE),
                 record_of("h2", company="Hobart", title="Data Lead"),
                 record_of("g1", company="Gamma", title="Chief of Staff", status="closed", closed_on=DATE))
    track(tmp_path, "f1", "applied", "2026-11-05")
    track(tmp_path, "g1", "saved", "2026-11-06")
    write_closed(tmp_path, [("Operations Associate", "Flexport"), ("Data Lead", "Hobart"), ("Chief of Staff", "Gamma")],
                 ["f1", "h1", "g1"])
    page = parse(render(tmp_path, [role("a1", 90)]))
    assert closed_block(page) == [
        ("p", "1 role from your list closed since your last scan:"), ("li", "Chief of Staff at Gamma"),
        ("p", "Every closed role is in ranked/ranked-2026-11-17.md.")]


def test_the_closed_block_counts_jobs_not_postings_for_the_roles_not_on_your_list(tmp_path):
    save_records(tmp_path, record_of("g1", company="Gamma", title="Chief of Staff", status="closed", closed_on=DATE),
                 record_of("g2", company="Gamma", title="Chief of Staff", status="closed", closed_on=DATE),
                 record_of("t1", company="Tern Co", title="Data Lead", status="closed", closed_on=DATE))
    write_closed(tmp_path, [("Chief of Staff", "Gamma"), ("Chief of Staff", "Gamma"), ("Data Lead", "Tern Co")],
                 ["g1", "g2", "t1"])
    page = parse(render(tmp_path, [role("a1", 90)]))
    assert closed_block(page) == [
        ("p", "2 roles not on your list closed since your last scan. Every closed role is in ranked/ranked-2026-11-17.md.")]


def test_the_head_carries_the_policy_one_style_element_and_nothing_that_loads(tmp_path):
    source = render(tmp_path, [role("a1", 90, url="https://jobs.example.com/a")])
    page = parse(source)
    policy = [e for e in page.find("meta") if e["attrs"].get("http-equiv") == "Content-Security-Policy"]
    assert policy[0]["attrs"]["content"] == (
        "default-src 'none'; style-src 'unsafe-inline'; base-uri 'none'; form-action 'none'")
    assert [e["attrs"]["content"] for e in page.find("meta", name="color-scheme")] == ["light dark"]
    assert page.find("html")[0]["attrs"]["lang"] == "en" and page.find("meta", charset="utf-8")
    assert len(page.find("style")) == 1 and page.find("script") == [] and page.find("img") == []
    assert page.find("link") == [] and page.find("iframe") == []
    assert not [e for e in page.elements if "style" in e["attrs"]]
    css = page.text_of(page.find("style")[0])
    assert css.strip() == board.CSS_PATH.read_text(encoding="utf-8").strip()
    assert not re.search(r"url\(|@import|@font-face", css)
    assert page.text_of(page.find("title")[0]) == "Results board"


# ------------------------------------------------------------------------------ the tracker rail

NO_STATUS = "No status yet. Tell Claude when you save it or apply."
RAIL_NOTE = 'A role with a status shows here, not in the list. Tell Claude "save this role" or "I applied".'


def card_of(page: Page, item) -> dict:
    return [e for e in page.find("li", "card") if e["attrs"]["id"] == board._hash_id(item.role_id)][0]


def lane_of(page: Page, word: str) -> dict:
    return [e for e in page.find("section", "lane") if page.text_of(e).startswith(word)][0]


def test_a_role_with_a_status_leaves_the_list_and_is_a_card_that_opens_its_detail(tmp_path):
    applied, open_ = role("a1", 90, company="Alpha", title="Chief of Staff"), role("a2", 80, company="Beta")
    track(tmp_path, "a1", "applied", "2026-11-12")
    page = parse(render(tmp_path, [applied, open_]))
    card = card_of(page, applied)
    assert _inside(card, page.find("aside", "rail")[0]) and _inside(card, lane_of(page, "Applied"))
    assert page.text_of(lane_of(page, "Applied")).startswith("Applied 1")
    link = [e for e in page.find("a") if e["parent"] is card][0]
    assert link["attrs"]["href"] == "#d-" + card["attrs"]["id"]
    assert [page.text_of(e) for e in page.find("span", "card-co") if e["parent"]["parent"] is link] == ["Alpha"]
    assert "Tier A, score 90" in page.text_of(link) and "since 2026-11-12" in page.text_of(link)
    assert "Applied" not in page.text_of(link)  # the lane says the status, the card does not
    detail = [e for e in page.find("article", "detail") if e["parent"] is card][0]
    assert detail["attrs"]["id"] == "d-" + card["attrs"]["id"]
    assert page.text_of([e for e in page.find("p", "status") if e["parent"] is detail][0]) == "Applied on 2026-11-12."
    # the role is in one place only: its id is on the page once, and no section lists it
    sections = [e for e in page.find("section") if e["attrs"]["class"].startswith("sec ")]
    assert [e["attrs"]["id"] for e in entries(page)] == [board._hash_id(open_.role_id)]
    assert not any(_inside(card, sec) for sec in sections)
    assert page.text_of(sections[0]).startswith("Tier A 1 role")


def test_a_role_with_no_status_stays_in_the_list_with_the_one_fixed_line(tmp_path):
    applied, open_ = role("a1", 90), role("a2", 80)
    track(tmp_path, "a1", "applied")
    page = parse(render(tmp_path, [applied, open_]))
    detail = [e for e in page.find("article", "detail") if e["parent"] is entries(page)[0]][0]
    assert [page.text_of(e) for e in page.find("p", "status") if e["parent"] is detail] == [NO_STATUS]


def test_the_rail_note_shows_until_any_role_has_a_status_and_four_lanes_stand_at_zero(tmp_path):
    page = parse(render(tmp_path, [role("a1", 90)]))
    assert [page.text_of(e) for e in page.find("p", "rail-note")] == [RAIL_NOTE]
    assert [page.text_of(e) for e in page.find("h2") if e["parent"]["tag"] == "aside"] == ["Tracker"]
    assert [page.text_of(e) for e in page.find("section", "lane")] == [
        "Saved 0", "Applied 0", "Interviewing 0", "Rejected 0"]
    assert page.find("li", "card") == []
    track(tmp_path, "a1", "saved")
    assert parse(render(tmp_path, [role("a1", 90)])).find("p", "rail-note") == []


def test_a_tier_c_role_with_a_status_is_a_card_that_says_tier_c(tmp_path):
    low = role("c1", 30, company="Gamma")
    track(tmp_path, "c1", "saved")
    page = parse(render(tmp_path, [low]))
    assert "Tier C, score 30" in page.text_of(card_of(page, low))
    assert entries(page) == []


def test_a_repost_takes_reposted_in_the_place_new_has_and_its_detail_head_has_none(tmp_path):
    again = dataclasses.replace(role("a1", 90), first_seen=DATE, repost_of="a0")
    new = fresh(role("a2", 80))
    page = parse(render(tmp_path, [again, new]))
    labels = {page.text_of(e): e["attrs"]["class"] for e in page.find("p") if e["attrs"].get("class", "").startswith("new")}
    assert labels == {"Reposted": "new again", "New": "new"}
    row_labels = [page.text_of(e) for e in page.find("p", "new") if e["parent"]["attrs"].get("class") == "row"]
    assert sorted(row_labels) == ["New", "Reposted"]
    head_labels = [page.text_of(e) for e in page.find("p", "new") if e["parent"]["tag"] == "header"]
    assert head_labels == ["New"]  # the repost's head has none


def names_in(page: Page, lane: dict) -> list[str]:
    """The company of each card in a lane, in the order the lane shows them."""
    return [page.text_of(e) for e in page.find("span", "card-co") if _inside(e, lane)]


def test_each_lane_orders_its_cards_and_a_tie_keeps_the_boards_order(tmp_path):
    spec = [("s1", 60, "saved", "2026-11-01"), ("s2", 90, "saved", "2026-11-02"),
            ("p1", 95, "applied", "2026-11-10"), ("p2", 94, "applied", "2026-11-05"),
            ("p3", 93, "applied", "2026-11-10"), ("i1", 92, "interviewing", "2026-11-09"),
            ("i2", 91, "interviewing", "2026-11-02"), ("j1", 88, "rejected", "2026-11-03"),
            ("j2", 87, "rejected", "2026-11-08"), ("j3", 86, "rejected", "2026-11-08")]
    roles = [role(rid, score, company=f"Co {rid}") for rid, score, _, _ in spec]
    for rid, _, status, on in spec:
        track(tmp_path, rid, status, on)
    page = parse(render(tmp_path, roles))
    assert [page.text_of(e).split()[0] for e in page.find("section", "lane")] == [
        "Saved", "Applied", "Interviewing", "Rejected"]
    order = {word: names_in(page, lane_of(page, word)) for word in ("Saved", "Applied", "Interviewing", "Rejected")}
    assert order["Saved"] == ["Co s2", "Co s1"]  # tier A first, then score
    assert order["Applied"] == ["Co p2", "Co p1", "Co p3"]  # longest at the status first; the tie by board order
    assert order["Interviewing"] == ["Co i2", "Co i1"]
    assert order["Rejected"] == ["Co j2", "Co j3", "Co j1"]  # newest first; the tie by board order


def test_the_rejected_lane_with_roles_is_a_closed_fold_over_its_cards(tmp_path):
    rejected = role("j1", 80, company="Jay")
    track(tmp_path, "j1", "rejected")
    page = parse(render(tmp_path, [rejected, role("a1", 90)]))
    lane = lane_of(page, "Rejected")
    fold = page.find("details", "fold")[0]
    cards = [e for e in page.elements if e.get("parent") is lane][1]
    assert cards["attrs"]["class"] == "cards" and card_of(page, rejected)["parent"] is cards
    assert page.text_of(fold) == "Rejected 1"


def test_every_lane_with_cards_is_a_fold_and_only_rejected_starts_folded(tmp_path):
    roles = [role("s1", 90, company="Sam"), role("p1", 85, company="Pat"), role("i1", 80, company="Ida"),
             role("j1", 75, company="Jay")]
    for rid, status in (("s1", "saved"), ("p1", "applied"), ("i1", "interviewing"), ("j1", "rejected")):
        track(tmp_path, rid, status)
    page = parse(render(tmp_path, roles))
    folds = page.find("details", "fold")
    assert len(folds) == 4
    for word, fold in zip(("Saved", "Applied", "Interviewing", "Rejected"), folds):
        lane = lane_of(page, word)
        assert fold["parent"] is lane and ("open" in fold["attrs"]) == (word != "Rejected")
        assert [e["tag"] for e in page.elements if e.get("parent") is fold] == ["summary"]
        summary = [e for e in page.elements if e.get("parent") is fold][0]
        assert [e["tag"] for e in page.elements if e.get("parent") is summary] == ["h3"]
        assert [e["tag"] for e in page.elements if e.get("parent") is lane] == ["details", "ol"]
    for detail in page.find("article", "detail"):  # no detail is inside any fold
        node = detail
        while "parent" in node:
            node = node["parent"]
            assert node["tag"] != "details"


def test_the_rejected_lane_with_no_roles_is_a_plain_heading(tmp_path):
    page = parse(render(tmp_path, [role("a1", 90)]))
    assert page.find("details", "fold") == []
    lane = lane_of(page, "Rejected")
    assert [e["tag"] for e in page.elements if e.get("parent") is lane] == ["h3"]
    assert page.text_of(lane) == "Rejected 0" and page.text_of(lane_of(page, "Saved")) == "Saved 0"


def archive(folder: Path, *ids: str) -> None:
    for role_id in ids:
        track(folder, role_id, "archived")


def test_the_rail_foot_counts_archived_roles_once_per_chain_singular_plural_and_absent_at_zero(tmp_path):
    items = [role("a1", 90, company="Alpha"), role("a2", 80, company="Beta")]
    assert parse(render(tmp_path, items)).find("p", "rail-foot") == []
    archive(tmp_path, "a1")
    page = parse(render(tmp_path, items))
    assert [page.text_of(e) for e in page.find("p", "rail-foot")] == ["1 archived role is left off this page."]
    assert [e["attrs"]["id"] for e in entries(page)] == [board._hash_id(items[1].role_id)]  # off the list, not a card
    assert page.find("li", "card") == [] and page.find("p", "rail-note") == []
    archive(tmp_path, "gone", "a2")  # one role whose posting is not in this scan, and one that is
    page = parse(render(tmp_path, items))
    assert [page.text_of(e) for e in page.find("p", "rail-foot")] == ["3 archived roles are left off this page."]


def test_two_archived_postings_of_one_job_are_one_archived_role(tmp_path):
    save_records(tmp_path, record_of("a1", company="Alpha"), record_of("a2", company="Alpha"))
    archive(tmp_path, "a1", "a2")
    page = parse(render(tmp_path, [role("b1", 80, company="Beta")]))
    assert [page.text_of(e) for e in page.find("p", "rail-foot")] == ["1 archived role is left off this page."]


def test_a_tier_whose_list_roles_all_have_a_status_keeps_its_panel_and_counts_the_list_only(tmp_path):
    saved_new = fresh(role("a1", 90, company="Alpha"))
    roles = [saved_new, fresh(role("b1", 60, company="Beta"))]
    track(tmp_path, "a1", "saved")
    page = parse(render(tmp_path, roles))
    assert page.text_of(page.find("section", "sec-a")[0]) == (
        "Tier A 0 rolesEvery tier A role in this scan has a status and is in the tracker.")
    assert tier_counts(page) == ["0 roles", "1 role, 1 new"]
    labels = {e["attrs"]["for"]: page.text_of(e) for e in page.find("label")}
    assert labels["tier-a"] == "Tier A 0 roles" and labels["tier-b"] == "Tier B 1 role, 1 new"
    assert len(page.find("span", "fresh")) == 1  # the saved role's mark is not in the tier choice
    assert [r["attrs"]["id"] for r in page.find("input", type="radio", name="tier") if "checked" in r["attrs"]] == ["tier-b"]
    assert "2 new since the scan of 2026-11-10." in page.text_of(page.find("p", "scan")[0])
    assert [page.text_of(e) for e in page.find("span", "new") if e["parent"]["tag"] == "span"] == ["New"]
    track(tmp_path, "b1", "applied")
    page = parse(render(tmp_path, roles))
    assert page.text_of(page.find("section", "sec-b")[0]) == (
        "Tier B 0 rolesEvery tier B role in this scan has a status and is in the tracker.")
    assert "1 new since" in page.text_of(page.find("p", "scan")[0])  # an applied role is no longer new


@pytest.mark.parametrize("tier, archived, kept", [("A", "a1", "b1"), ("B", "b1", "a1")])
def test_a_tier_whose_only_roles_are_archived_says_so(tmp_path, tier, archived, kept):
    items = [role("a1", 90, company="Alpha"), role("b1", 60, company="Beta")]
    archive(tmp_path, archived)
    page = parse(render(tmp_path, items))
    assert page.text_of(page.find("section", f"sec-{tier.lower()}")[0]) == (
        f"Tier {tier} 0 rolesEvery tier {tier} role in this scan is archived.")
    assert [e["attrs"]["id"] for e in entries(page)] == [board._hash_id(next(r for r in items if r.role_id == kept).role_id)]
    assert [page.text_of(e) for e in page.find("p", "rail-foot")] == ["1 archived role is left off this page."]


def test_a_tier_of_tracked_and_archived_roles_says_both(tmp_path):
    items = [role("a1", 95, company="Alpha"), role("a2", 90, company="Beta"), role("b1", 60, company="Gamma")]
    track(tmp_path, "a1", "saved")
    archive(tmp_path, "a2")
    page = parse(render(tmp_path, items))
    assert page.text_of(page.find("section", "sec-a")[0]) == (
        "Tier A 0 rolesEvery tier A role in this scan is in the tracker or archived.")
    assert len(page.find("li", "card")) == 1 and "Alpha" in page.text_of(lane_of(page, "Saved"))
    assert [e["attrs"]["id"] for e in entries(page)] == [board._hash_id(items[2].role_id)]


def test_a_card_holds_no_status_word_and_no_sentence_repeats_in_a_detail_or_the_rail(tmp_path):
    spec = [("s1", "saved"), ("p1", "applied"), ("i1", "interviewing"), ("j1", "rejected")]
    roles = [role(rid, 90, company=f"Co {rid}") for rid, _ in spec]
    for rid, status in spec:
        track(tmp_path, rid, "saved", "2026-11-01")
        track(tmp_path, rid, status, "2026-11-05")
    page = parse(render(tmp_path, roles))
    words = ("Saved", "Applied", "Interviewing", "Rejected")
    for card in page.find("li", "card"):
        link = [e for e in page.find("a") if e["parent"] is card][0]
        assert not any(word in page.text_of(link) for word in words)
    for detail in page.find("article", "detail"):
        place = page.text_of([e for e in page.find("p", "status") if e["parent"] is detail][0])
        sentences = [x for x in re.split(r"(?<=\.)\s", place) if x]
        assert len(sentences) == len(set(sentences))
    rail_text = [page.text_of(e) for e in page.find("p") if e["parent"] is page.find("aside", "rail")[0]]
    sentences = [x for text in rail_text for x in re.split(r"(?<=\.)\s", text) if x]
    assert len(sentences) == len(set(sentences))


def test_a_status_place_reads_the_status_then_each_earlier_change_newest_first_without_the_mark(tmp_path):
    item = role("a1", 90)
    for status, on in (("saved", "2026-11-01"), ("applied", "2026-11-05"), ("interviewing", "2026-11-09")):
        track(tmp_path, "a1", status, on)
    page = parse(render(tmp_path, [item]))
    place = [e for e in page.find("p", "status")][0]
    assert page.text_of(place) == "Interviewing on 2026-11-09. Applied on 2026-11-05. Saved on 2026-11-01."
    marks = [e for e in page.find("span", "st") if e["parent"] is place]
    assert [page.text_of(e) for e in marks] == ["Interviewing"] and marks[0]["attrs"]["class"] == "st st-interviewing"


def test_hostile_text_in_a_card_and_its_detail_is_escaped_and_adds_no_element(tmp_path):
    hostile = role("a1", 90, company=HOSTILE, title=HOSTILE, url="javascript:alert(1)")
    track(tmp_path, "a1", "applied")  # a hostile date never reaches the board: the read drops the line
    source = render(tmp_path, [hostile])
    page = parse(source)
    assert {e["tag"] for e in page.elements} <= ALLOWED_TAGS
    attrs = {k for e in page.elements for k in e["attrs"]}
    assert attrs <= ALLOWED_ATTRS and not any(k.startswith("on") for k in attrs)
    shown = " ".join(output.clean_text(HOSTILE).split())
    card = page.find("li", "card")[0]
    assert page.text_of([e for e in page.find("span", "card-title") if e["parent"]["parent"] is card][0]) == shown
    assert page.text_of([e for e in page.find("span", "card-co") if e["parent"]["parent"]["parent"] is card][0]) == shown
    assert page.text_of([e for e in page.find("span", "card-when") if e["parent"]["parent"]["parent"] is card][0]) == (
        "since 2026-11-12")
    detail = [e for e in page.find("article", "detail") if e["parent"] is card][0]
    assert page.text_of([e for e in page.find("p", "status") if e["parent"] is detail][0]) == "Applied on 2026-11-12."
    assert "<script" not in source.split("</style>", 1)[1] and "<img" not in source
    assert [e["attrs"]["href"] for e in page.find("a")] == ["#d-" + card["attrs"]["id"], "#closed"]


# ------------------------------------------------------------------ what changed for a role

LINES = [["Why it fits", "Title matches \"Chief of Staff\"."], ["Where and how", "Remote."]]


def record_of(role_id: str, *, company="Acme", title="Engineer", first="2026-11-01", last="2026-11-10",
              status="open", closed_on=None, repost_of=None):
    return roles_store.RoleRecord(role_id, "k", company, title, None, first, last, status, closed_on,
                                  repost_of=repost_of)


def save_records(folder: Path, *records) -> None:
    roles_store.save_roles(folder, {r.role_id: r for r in records})


def write_ranked(folder: Path, day: str, *entries: tuple) -> None:
    """A ranked file of an earlier scan: (role_id, tier, score) per role, with the two lines above."""
    target = folder / "ranked"
    target.mkdir(exist_ok=True)
    roles = [{"role_id": rid, "tier": tier, "score": score, "reason_lines": LINES} for rid, tier, score in entries]
    (target / f"ranked-{day}.json").write_text(json.dumps({"roles": roles}), encoding="utf-8")


def card_by_id(page: Page, role_id: str) -> dict:
    return [e for e in page.find("li", "card") if e["attrs"]["id"] == board._hash_id(role_id)][0]


def detail_of(page: Page, card: dict) -> dict:
    return [e for e in page.find("article", "detail") if e["parent"] is card][0]


def in_card(page: Page, card: dict, tag: str, cls: str) -> list[str]:
    return [page.text_of(e) for e in page.find(tag, cls) if _inside(e, card)]


def closed_role(folder: Path, *, last="2026-11-10", closed_on="2026-11-14", title="Chief of Staff",
                company="Gamma", status="applied") -> None:
    save_records(folder, record_of("g1", company=company, title=title, last=last, status="closed",
                                   closed_on=closed_on))
    track(folder, "g1", status, "2026-11-05")


def test_an_applied_role_whose_posting_closed_keeps_its_card_and_opens_the_role_as_last_ranked(tmp_path):
    other = role("a2", 80, company="Beta")
    closed_role(tmp_path)
    write_ranked(tmp_path, "2026-11-10", ("g1", "A", 91))
    page = parse(render(tmp_path, [other]))
    card = card_by_id(page, "g1")
    assert _inside(card, lane_of(page, "Applied")) and page.text_of(lane_of(page, "Applied")).startswith("Applied 1")
    assert in_card(page, card, "span", "card-meta") == ["Tier A, score 91"]
    assert in_card(page, card, "span", "card-when") == ["since 2026-11-05"]
    assert in_card(page, card, "span", "card-note") == ["Posting closed 2026-11-14"]
    detail = detail_of(page, card)
    assert detail["attrs"]["id"] == "d-" + card["attrs"]["id"]
    assert [page.text_of(e) for e in page.find("p", "apply") if e["parent"] is detail] == ["Posting closed on 2026-11-14."]
    assert not [e for e in page.find("a") if _inside(e, detail) and e["attrs"].get("target")]  # no apply link
    assert [page.text_of(e) for e in page.find("p", "status") if e["parent"] is detail] == ["Applied on 2026-11-05."]
    rows = [e for e in page.find("div") if e["parent"]["attrs"].get("class") == "lines" and _inside(e, detail)]
    assert [page.text_of(e) for e in rows] == [
        "Why it fits" + 'Title matches "Chief of Staff".', "Where and how" + "Remote.",
        "Score" + "91 of 100" + "As last ranked, on 2026-11-10."]
    assert not [e for e in page.find("dd", "pts") if _inside(e, detail) and "of 100" not in page.text_of(e)]
    assert "Last seen open" not in page.text_of(detail)
    assert [e["attrs"]["id"] for e in entries(page)] == [board._hash_id(other.role_id)]  # in the rail, not the list


@pytest.mark.parametrize("status", ["applied", "saved", "rejected"])
@pytest.mark.parametrize("damage", ["no file", "damaged file", "role missing", "bad tier", "hostile date"])
def test_a_closed_role_whose_older_data_is_gone_opens_the_short_detail_and_the_board_still_builds(
        tmp_path, damage, status):
    closed_role(tmp_path, last="../ranked/x" if damage == "hostile date" else "2026-11-10", status=status)
    target = tmp_path / "ranked"
    target.mkdir()
    if damage == "damaged file":
        (target / "ranked-2026-11-10.json").write_text("{not json", encoding="utf-8")
    elif damage == "role missing":
        write_ranked(tmp_path, "2026-11-10", ("someone-else", "A", 90))
    elif damage == "bad tier":
        write_ranked(tmp_path, "2026-11-10", ("g1", "<b>Z</b>", 90))
    page = parse(render(tmp_path, [role("a2", 80)]))
    card = card_by_id(page, "g1")
    assert in_card(page, card, "span", "card-meta") == []
    assert in_card(page, card, "span", "card-note") == ["Posting closed 2026-11-14"]
    detail = detail_of(page, card)
    assert [page.text_of(e) for e in page.find("h3", "title") if _inside(e, detail)] == ["Chief of Staff"]
    assert [page.text_of(e) for e in page.find("p", "company") if _inside(e, detail)] == ["Gamma"]
    assert [page.text_of(e) for e in page.find("p", "apply") if _inside(e, detail)] == ["Posting closed on 2026-11-14."]
    assert [page.text_of(e) for e in page.find("p", "status") if _inside(e, detail)] == [
        f"{status.capitalize()} on 2026-11-05."]
    assert not [e for e in page.find("dl", "lines") if _inside(e, detail)]  # no last known lines


def test_a_tracked_open_role_a_filter_now_rejects_opens_the_short_detail_without_a_closed_line(tmp_path):
    save_records(tmp_path, record_of("g1", company="Gamma", title="Chief of Staff"))
    track(tmp_path, "g1", "interviewing", "2026-11-05")
    page = parse(render(tmp_path, [role("a2", 80)]))
    card = card_by_id(page, "g1")
    assert _inside(card, lane_of(page, "Interviewing"))
    assert in_card(page, card, "span", "card-note") == []
    detail = detail_of(page, card)
    assert [e for e in page.find("p", "apply") if _inside(e, detail)] == []
    assert [page.text_of(e) for e in page.find("p", "status") if _inside(e, detail)] == ["Interviewing on 2026-11-05."]


def test_a_tracked_role_with_no_history_record_or_a_repost_of_a_ranked_role_adds_no_second_card(tmp_path):
    track(tmp_path, "unknown-id", "applied")  # no role record: nothing to show, nothing fails
    ranked = role("a1", 90, company="Alpha")
    again = dataclasses.replace(ranked, role_id="a3", repost_of="a1")
    save_records(tmp_path, record_of("a1", company="Alpha", status="closed", closed_on="2026-11-12"),
                 record_of("a3", company="Alpha", repost_of="a1"))
    track(tmp_path, "a1", "applied", "2026-11-05")
    page = parse(render(tmp_path, [again]))
    assert len(page.find("li", "card")) == 1 and page.find("li", "card")[0]["attrs"]["id"] == board._hash_id(again.role_id)


@pytest.mark.parametrize("closed", [False, True])
@pytest.mark.parametrize("status, lane", [("saved", "Saved"), ("rejected", "Rejected")])
def test_a_saved_or_rejected_role_this_scan_does_not_rank_keeps_its_card_in_its_lane(tmp_path, status, lane, closed):
    save_records(tmp_path, record_of("g1", company="Gamma", title="Chief of Staff", last="2026-11-10",
                                     status="closed" if closed else "open", closed_on="2026-11-14" if closed else None))
    track(tmp_path, "g1", status, "2026-11-05")
    write_ranked(tmp_path, "2026-11-10", ("g1", "A", 91))
    ranked = role("a2", 80, company="Beta")
    track(tmp_path, "a2", status, "2026-11-12")
    track(tmp_path, "unknown-id", status, "2026-11-12")  # no role record: no card, nothing fails
    before = (tmp_path / "feedback" / "tracker.jsonl").read_bytes()
    page = parse(render(tmp_path, [ranked]))
    assert (tmp_path / "feedback" / "tracker.jsonl").read_bytes() == before  # the page only reads
    cards = [e for e in page.find("li", "card") if _inside(e, lane_of(page, lane))]
    assert [e["attrs"]["id"] for e in cards] == [board._hash_id(ranked.role_id), board._hash_id("g1")]
    assert len(page.find("li", "card")) == 2
    card = card_by_id(page, "g1")
    assert in_card(page, card, "span", "card-meta") == ["Tier A, score 91"]
    assert in_card(page, card, "span", "card-note") == (["Posting closed 2026-11-14"] if closed else [])
    detail = detail_of(page, card)
    assert [page.text_of(e) for e in page.find("p", "status") if _inside(e, detail)] == [f"{lane} on 2026-11-05."]
    rows = [e for e in page.find("div") if e["parent"]["attrs"].get("class") == "lines" and _inside(e, detail)]
    assert page.text_of(rows[-1]) == "Score" + "91 of 100" + "As last ranked, on 2026-11-10."


def closed_role_with_open_twin(tmp_path, status):
    """A closed role with a status, and a separate open record of the same company and title that the scan ranks."""
    save_records(tmp_path, record_of("g1", company="Gamma", title="Chief of Staff", status="closed",
                                     closed_on="2026-11-14"),
                 record_of("g2", company="Gamma", title="Chief of Staff"))
    track(tmp_path, "g1", status, "2026-11-05")
    write_ranked(tmp_path, "2026-11-10", ("g1", "A", 91))
    twin = role("g2", 90, company="Gamma", title="Chief of Staff")
    return twin, parse(render(tmp_path, [twin]))


@pytest.mark.parametrize("status, lane", [("saved", "Saved"), ("applied", "Applied"), ("interviewing", "Interviewing")])
def test_a_closed_posting_whose_job_is_open_and_ranked_has_no_card_and_its_status_moves_to_the_open_posting(
        tmp_path, status, lane):
    twin, page = closed_role_with_open_twin(tmp_path, status)
    cards = page.find("li", "card")
    assert [e["attrs"]["id"] for e in cards] == [board._hash_id(twin.role_id)] and _inside(cards[0], lane_of(page, lane))
    assert entries(page) == [] and not [e for e in page.elements if e["attrs"].get("id") == board._hash_id("g1")]
    place = [e for e in page.find("p", "status") if _inside(e, detail_of(page, cards[0]))][0]
    assert page.text_of(place).startswith(f"{status.capitalize()} on 2026-11-05.")


def test_a_rejected_job_whose_open_posting_this_scan_ranks_has_no_card(tmp_path):
    twin, page = closed_role_with_open_twin(tmp_path, "rejected")
    assert page.find("li", "card") == []
    assert [e["attrs"]["id"] for e in entries(page)] == [board._hash_id(twin.role_id)]
    assert status_text(page, twin) == (
        "You marked it rejected on 2026-11-05. No status yet. Tell Claude when you save it or apply.")
    assert [page.text_of(e) for e in page.find("span", "lead") if _inside(e, entries(page)[0])] == [
        "You marked it rejected on 2026-11-05."]


def test_a_rejection_set_on_the_ranked_posting_itself_keeps_its_card(tmp_path):
    save_records(tmp_path, record_of("g1", company="Gamma", title="Chief of Staff", status="closed",
                                     closed_on="2026-11-14"),
                 record_of("g2", company="Gamma", title="Chief of Staff"))
    track(tmp_path, "g2", "rejected", "2026-11-05")
    twin = role("g2", 90, company="Gamma", title="Chief of Staff")
    page = parse(render(tmp_path, [twin]))
    cards = page.find("li", "card")
    assert [e["attrs"]["id"] for e in cards] == [board._hash_id(twin.role_id)] and _inside(cards[0], lane_of(page, "Rejected"))
    assert entries(page) == []


def retitled_pair(tmp_path):
    """z was posted as "Old Analyst" and closed; b is its repost under a new title and is open."""
    save_records(tmp_path, record_of("z", company="Gamma", title="Old Analyst", status="closed", closed_on="2026-11-14"),
                 record_of("b", company="Gamma", title="New Analyst", repost_of="z"))


def test_a_job_retitled_after_it_was_reposted_is_one_card_built_from_the_open_posting_when_this_scan_ranks_neither(tmp_path):
    retitled_pair(tmp_path)
    track(tmp_path, "z", "applied", "2026-11-05")
    track(tmp_path, "b", "interviewing", "2026-11-08")
    page = parse(render(tmp_path, [role("a2", 80, company="Beta")]))
    cards = page.find("li", "card")
    assert [e["attrs"]["id"] for e in cards] == [board._hash_id("b")]
    assert _inside(cards[0], lane_of(page, "Interviewing")) and page.find("li", "card") == cards
    assert [e for e in page.find("li", "card") if _inside(e, lane_of(page, "Applied"))] == []


def test_a_saved_job_retitled_after_it_was_reposted_and_ranked_is_one_saved_card_with_no_archive_or_closed_name(tmp_path):
    retitled_pair(tmp_path)
    track(tmp_path, "z", "saved", "2026-11-05")
    write_closed(tmp_path, [("Old Analyst", "Gamma")], ["z"])
    item = repost("b", "z", company="Gamma", title="New Analyst")
    page = parse(render(tmp_path, [item]))
    cards = page.find("li", "card")
    assert [e["attrs"]["id"] for e in cards] == [board._hash_id(item.role_id)] and _inside(cards[0], lane_of(page, "Saved"))
    assert page.find("p", "rail-foot") == [] and page.find("div", "closed") == []


def test_two_archived_postings_joined_only_by_a_repost_across_two_titles_are_one_archived_role(tmp_path):
    retitled_pair(tmp_path)
    archive(tmp_path, "z", "b")
    page = parse(render(tmp_path, [role("a2", 80, company="Beta")]))
    assert [page.text_of(e) for e in page.find("p", "rail-foot")] == ["1 archived role is left off this page."]


@pytest.mark.parametrize("status", ["saved", "applied", "interviewing"])
def test_a_status_that_moved_from_a_closed_posting_says_so_on_the_card_and_in_the_status_place(tmp_path, status):
    twin, page = closed_role_with_open_twin(tmp_path, status)
    card = page.find("li", "card")[0]
    assert in_card(page, card, "span", "card-note") == ["Other posting closed 2026-11-14"]
    assert in_card(page, card, "p", "status") == [f"{status.capitalize()} on 2026-11-05. Other posting closed on 2026-11-14."]
    save_records(tmp_path, record_of("g1", company="Gamma", title="Chief of Staff", status="closed",
                                     closed_on="2026-11-14"),
                 record_of("g2", company="Gamma", title="Chief of Staff"))
    page = parse(render(tmp_path, [role("a2", 80, company="Beta")]))  # g2 is open and not ranked
    card = page.find("li", "card")[0]
    assert len(page.find("li", "card")) == 1 and card["attrs"]["id"] == board._hash_id("g2")
    assert in_card(page, card, "span", "card-note") == ["Other posting closed 2026-11-14"]
    assert in_card(page, card, "p", "status") == [f"{status.capitalize()} on 2026-11-05. Other posting closed on 2026-11-14."]


@pytest.mark.parametrize("status", ["saved", "applied", "interviewing"])
def test_a_status_set_on_the_cards_own_posting_or_carried_by_a_repost_adds_no_moved_line(tmp_path, status):
    save_records(tmp_path, record_of("g1", company="Gamma", title="Chief of Staff", status="closed",
                                     closed_on="2026-11-14"),
                 record_of("g2", company="Gamma", title="Chief of Staff"))
    track(tmp_path, "g2", status, "2026-11-05")
    page = parse(render(tmp_path, [role("g2", 90, company="Gamma", title="Chief of Staff")]))
    card = page.find("li", "card")[0]
    assert in_card(page, card, "span", "card-note") == []
    assert in_card(page, card, "p", "status") == [f"{status.capitalize()} on 2026-11-05."]
    page = parse(render(tmp_path, [role("a2", 80, company="Beta")]))  # unranked: the status is on its own posting
    assert in_card(page, page.find("li", "card")[0], "span", "card-note") == []
    chain_records(tmp_path)  # a0 closed and carrying the status, its repost a1 ranked
    save_records(tmp_path, record_of("a0", first="2026-10-01", status="closed", closed_on="2026-11-08"),
                 record_of("a1", first="2026-10-20", repost_of="a0"))
    track(tmp_path, "a0", status, "2026-11-01")
    page = parse(render(tmp_path, [repost("a1", "a0")]))
    assert in_card(page, [e for e in page.find("li", "card")][0], "span", "card-note") == []
    assert "Other posting closed" not in page.text_of(page.find("li", "card")[0])


@pytest.mark.parametrize("status", ["applied", "interviewing"])
def test_a_tier_recorded_on_the_closed_posting_is_no_drop_of_the_open_posting_and_the_other_closing_is_said(tmp_path, status):
    save_records(tmp_path, record_of("h", company="Gamma", title="Chief", status="closed", closed_on="2026-11-14"),
                 record_of("o", company="Gamma", title="Chief"))
    tracker.append_changes(tmp_path, [tracker.Change("h", status, "2026-11-05", "you", None, "A")])
    item = role("o", 60, company="Gamma", title="Chief")
    page = parse(render(tmp_path, [item]))
    card = card_of(page, item)
    assert in_card(page, card, "span", "card-meta") == ["Tier B, score 60"]
    assert in_card(page, card, "span", "card-note") == ["Other posting closed 2026-11-14"]
    assert in_card(page, card, "p", "status") == [f"{status.capitalize()} on 2026-11-05. Other posting closed on 2026-11-14."]


@pytest.mark.parametrize("status, lane, note", [("saved", "Saved", ["Other posting closed 2026-11-14"]),
                                                ("rejected", "Rejected", [])])
def test_a_saved_or_rejected_job_whose_open_posting_this_scan_does_not_rank_keeps_one_card_built_from_it(
        tmp_path, status, lane, note):
    # the closed posting was seen later than the open one, so the open one is chosen for being open
    save_records(tmp_path, record_of("g1", company="Gamma", title="Chief of Staff", status="closed",
                                     closed_on="2026-11-14", last="2026-11-12"),
                 record_of("g2", company="Gamma", title="Chief of Staff", last="2026-11-10"))
    track(tmp_path, "g1", status, "2026-11-05")
    page = parse(render(tmp_path, [role("a2", 80, company="Beta")]))
    cards = [e for e in page.find("li", "card") if _inside(e, lane_of(page, lane))]
    assert [e["attrs"]["id"] for e in cards] == [board._hash_id("g2")] and len(page.find("li", "card")) == 1
    assert in_card(page, cards[0], "span", "card-note") == note


@pytest.mark.parametrize("status", ["applied", "saved", "rejected"])
def test_hostile_text_in_a_closed_roles_card_and_detail_is_escaped_and_adds_no_element(tmp_path, status):
    closed_role(tmp_path, title=HOSTILE, company=HOSTILE, closed_on=HOSTILE, status=status)
    write_ranked(tmp_path, "2026-11-10", ("g1", "A", 91))
    (tmp_path / "ranked" / "ranked-2026-11-10.json").write_text(json.dumps({"roles": [
        {"role_id": "g1", "tier": "A", "score": 91, "reason_lines": [[HOSTILE, HOSTILE]]}]}), encoding="utf-8")
    source = render(tmp_path, [role("a2", 80)])
    page = parse(source)
    assert {e["tag"] for e in page.elements} <= ALLOWED_TAGS
    assert {k for e in page.elements for k in e["attrs"]} <= ALLOWED_ATTRS
    shown = " ".join(output.clean_text(HOSTILE).split())
    card = card_by_id(page, "g1")
    assert in_card(page, card, "span", "card-note") == [f"Posting closed {shown}"]
    assert in_card(page, card, "span", "card-title") == [shown]
    assert [page.text_of(e) for e in page.find("dt") if _inside(e, detail_of(page, card))] == [shown, "Score"]
    assert "<script" not in source.split("</style>", 1)[1] and "<img" not in source


@pytest.mark.parametrize("ranked", [True, False])
def test_hostile_text_in_the_other_posting_closed_sentences_is_escaped_once_and_adds_no_element(tmp_path, ranked):
    save_records(tmp_path, record_of("h", company="Gamma", title="Chief", status="closed", closed_on=HOSTILE),
                 record_of("o", company="Gamma", title="Chief"))
    track(tmp_path, "h", "saved", "2026-11-05")
    item = role("o", 60, company="Gamma", title="Chief")
    source = render(tmp_path, [item] if ranked else [role("a2", 80, company="Beta")])
    page = parse(source)
    assert {e["tag"] for e in page.elements} <= ALLOWED_TAGS
    assert {k for e in page.elements for k in e["attrs"]} <= ALLOWED_ATTRS
    shown = " ".join(output.clean_text(HOSTILE).split())
    card = card_by_id(page, "o")
    assert in_card(page, card, "span", "card-note") == [f"Other posting closed {shown}"]
    assert in_card(page, card, "p", "status") == [f"Saved on 2026-11-05. Other posting closed on {shown}."]
    assert "<script" not in source.split("</style>", 1)[1] and "<img" not in source


def tool_line(folder: Path, role_id: str, to: str, on: str, reason: str) -> None:
    tracker.append_changes(folder, [tracker.Change(role_id, to, on, "tool", reason, None)])


def render_on(tmp_path: Path, roles: list, day: str) -> str:
    """The board of another scan date, over the same folder."""
    return board.render_board(tmp_path, dataclasses.replace(rank_input(roles), scan_date=day), roles, criteria())


def drop_setup(tmp_path: Path, *, now: int = 30, status: str = "applied", was: str | None = "A",
               files: tuple = (("2026-11-10", "A"), ("2026-11-12", "B"), ("2026-11-14", "C"))):
    """An applied role first ranked tier A, with the scans since it, now ranked at `now`."""
    item = role("a1", now, company="Alpha")
    tracker.append_changes(tmp_path, [tracker.Change("a1", status, "2026-11-05", "you", None, was)])
    for day, tier in files:
        write_ranked(tmp_path, day, ("a1", tier, 50))
    return item


def test_a_role_whose_tier_fell_says_it_in_the_fourth_line_and_the_status_place(tmp_path):
    item = drop_setup(tmp_path)  # A when it was applied to, then B on the 12th, then C
    page = parse(render(tmp_path, [item]))
    card = card_of(page, item)
    assert in_card(page, card, "span", "card-meta") == ["Tier C, score 30"]
    assert in_card(page, card, "span", "card-note") == ["Was tier A until 2026-11-12"]
    assert [page.text_of(e) for e in page.find("p", "status") if _inside(e, detail_of(page, card))] == [
        "Applied on 2026-11-05. Dropped from tier A to tier C on 2026-11-12."]


@pytest.mark.parametrize("files, since", [
    ((("2026-11-10", "A"), ("2026-11-12", "B"), ("2026-11-14", "C")), "2026-11-12"),
    ((("2026-11-10", "C"), ("2026-11-12", "B"), ("2026-11-14", "C")), "2026-11-10"),  # every file in the run ranks it lower
    ((("2026-11-10", "A"), ("2026-11-14", "C")), "2026-11-14"),
    ((), "2026-11-17"),  # no earlier file: this scan is the only one that proves it
])
def test_the_tier_drop_date_is_the_earliest_scan_in_the_unbroken_run_of_lower_files(tmp_path, files, since):
    item = drop_setup(tmp_path, files=files)
    page = parse(render(tmp_path, [item]))
    assert in_card(page, card_of(page, item), "span", "card-note") == [f"Was tier A until {since}"]


@pytest.mark.parametrize("damage", ["damaged", "role missing"])
def test_a_damaged_file_or_a_missing_role_ends_the_tier_drop_walk(tmp_path, damage):
    item = drop_setup(tmp_path, files=(("2026-11-10", "C"), ("2026-11-14", "C")))
    if damage == "damaged":
        (tmp_path / "ranked" / "ranked-2026-11-12.json").write_text("{not json", encoding="utf-8")
    else:
        write_ranked(tmp_path, "2026-11-12", ("other", "C", 50))
    page = parse(render(tmp_path, [item]))
    assert in_card(page, card_of(page, item), "span", "card-note") == ["Was tier A until 2026-11-14"]


@pytest.mark.parametrize("kwargs", [
    {"was": None}, {"was": "C"}, {"was": "B", "now": 80}, {"status": "saved"}, {"status": "rejected"}])
def test_no_tier_drop_is_said_without_a_lower_tier_than_the_deciding_change_recorded(tmp_path, kwargs):
    item = drop_setup(tmp_path, **kwargs)
    page = parse(render(tmp_path, [item]))
    card = card_of(page, item)
    assert in_card(page, card, "span", "card-note") == []
    assert "Dropped" not in page.text_of(detail_of(page, card))


def test_a_saved_role_the_tool_archived_on_this_rerun_is_named_at_the_end_of_the_saved_lane(tmp_path):
    save_records(tmp_path, record_of("g1", company="Gamma", title="Chief of Staff", status="closed",
                                     closed_on=DATE))
    track(tmp_path, "g1", "saved", "2026-11-05")
    tool_line(tmp_path, "g1", "archived", DATE, "posting_closed")
    other = role("a2", 80, company="Beta")
    page = parse(render(tmp_path, [other]))
    lane = lane_of(page, "Saved")
    note = [e for e in page.find("p", "lane-note") if _inside(e, lane)]
    assert [page.text_of(e) for e in note] == [
        f"Chief of Staff at Gamma was archived on {DATE}. Its posting closed before you applied."]
    assert [page.text_of(e) for e in page.find("b") if _inside(e, note[0])] == ["Chief of Staff at Gamma"]
    assert page.text_of(lane).startswith("Saved 0") and page.find("li", "card") == []  # no cards, still the note
    assert [e["tag"] for e in page.elements if e.get("parent") is lane] == ["h3", "p"]
    assert [page.text_of(e) for e in page.find("p", "rail-foot")] == ["1 archived role is left off this page."]
    assert "Chief of Staff at Gamma was archived" not in page.text_of(parse(render_on(tmp_path, [other], "2026-11-18")).find("aside")[0])


def test_the_note_follows_the_saved_cards_and_the_foots_closed_sentence_names_the_role_like_any_other(tmp_path):
    save_records(tmp_path, record_of("g1", company="Gamma", title="Chief of Staff", status="closed", closed_on=DATE))
    track(tmp_path, "g1", "saved", "2026-11-05")
    tool_line(tmp_path, "g1", "archived", DATE, "posting_closed")
    kept = role("a2", 80, company="Beta")
    track(tmp_path, "a2", "saved", "2026-11-06")
    write_closed(tmp_path, [("Chief of Staff", "Gamma")], ["g1"])
    page = parse(render(tmp_path, [kept]))
    lane = lane_of(page, "Saved")
    assert page.text_of(lane).startswith("Saved 1")  # the count leaves the archived role out
    assert [e["tag"] for e in page.elements if e.get("parent") is lane] == ["details", "ol", "p"]
    assert closed_block(page)[:2] == [("p", "1 role from your list closed since your last scan:"),
                                      ("li", "Chief of Staff at Gamma")]


def test_a_role_the_user_archived_or_an_older_tool_archive_leaves_no_note(tmp_path):
    save_records(tmp_path, record_of("g1", status="closed", closed_on="2026-11-12"),
                 record_of("g2", status="closed", closed_on=DATE))
    track(tmp_path, "g1", "saved", "2026-11-05")
    tool_line(tmp_path, "g1", "archived", "2026-11-12", "posting_closed")  # an earlier rerun's
    track(tmp_path, "g2", "saved", "2026-11-05")
    tool_line(tmp_path, "g2", "archived", DATE, "posting_closed")
    track(tmp_path, "g2", "saved", DATE)  # the user saved it again after the tool's line
    assert parse(render(tmp_path, [role("a2", 80)])).find("p", "lane-note") == []


def test_a_saved_role_the_tool_restored_says_open_again_on_this_reruns_board_only(tmp_path):
    item = role("a1", 90, company="Alpha")
    track(tmp_path, "a1", "saved", "2026-11-05")
    tool_line(tmp_path, "a1", "archived", "2026-11-10", "posting_closed")
    tool_line(tmp_path, "a1", "saved", DATE, "open_again")
    page = parse(render(tmp_path, [item]))
    card = card_of(page, item)
    assert in_card(page, card, "span", "card-note") == [f"Open again {DATE}"]
    place = page.text_of([e for e in page.find("p", "status") if _inside(e, detail_of(page, card))][0])
    assert place.endswith(f"Open again on {DATE}. The tool had archived it on 2026-11-10, when its posting closed.")
    later = parse(render_on(tmp_path, [item], "2026-11-18"))
    card = card_of(later, item)
    assert in_card(later, card, "span", "card-note") == []
    assert "Open again" not in later.text_of(detail_of(later, card))


def test_no_sentence_repeats_in_a_status_place_when_the_changes_fall_on_one_day(tmp_path):
    item = role("a1", 90, company="Alpha")
    track(tmp_path, "a1", "saved", DATE)
    tool_line(tmp_path, "a1", "archived", DATE, "posting_closed")
    tool_line(tmp_path, "a1", "saved", DATE, "open_again")
    page = parse(render(tmp_path, [item]))
    place = page.text_of(page.find("p", "status")[0])
    sentences = [x for x in re.split(r"(?<=\.)\s", place) if x]
    assert len(sentences) == len(set(sentences)) and f"Open again on {DATE}." in sentences


def test_hostile_text_in_the_saved_lane_note_is_escaped_and_adds_no_element(tmp_path):
    save_records(tmp_path, record_of("g1", company=HOSTILE, title=HOSTILE, status="closed", closed_on=DATE))
    track(tmp_path, "g1", "saved", "2026-11-05")
    tool_line(tmp_path, "g1", "archived", DATE, "posting_closed")
    source = render(tmp_path, [role("a2", 80)])
    page = parse(source)
    assert {e["tag"] for e in page.elements} <= ALLOWED_TAGS
    assert {k for e in page.elements for k in e["attrs"]} <= ALLOWED_ATTRS
    shown = " ".join(output.clean_text(HOSTILE).split())
    assert page.text_of(page.find("p", "lane-note")[0]) == (
        f"{shown} at {shown} was archived on {DATE}. Its posting closed before you applied.")
    assert "<script" not in source.split("</style>", 1)[1] and "<img" not in source


def repost(role_id: str, of: str, score: int = 90, **kw):
    return dataclasses.replace(role(role_id, score, **kw), first_seen=DATE, repost_of=of)


def chain_records(folder: Path) -> None:
    """a0 first seen in October, a1 a repost of it, a2 a repost of a1."""
    save_records(folder, record_of("a0", first="2026-10-01"), record_of("a1", first="2026-10-20", repost_of="a0"),
                 record_of("a2", first="2026-11-10", repost_of="a1"))


def status_text(page: Page, item) -> str:
    """The status place of a role's detail, in the list or in the rail."""
    holder = [e for e in page.find("li") if e["attrs"].get("id") in (board._hash_id(item.role_id),)][0]
    return page.text_of([e for e in page.find("p", "status") if _inside(e, holder)][0])


def test_a_repost_with_no_earlier_status_leads_with_its_first_seen_date_then_the_no_status_line(tmp_path):
    chain_records(tmp_path)
    again = repost("a2", "a1")
    page = parse(render(tmp_path, [again]))
    assert status_text(page, again) == f"Reposted, first seen 2026-10-01. {NO_STATUS}"  # a chain: the earliest date
    lead = [e for e in page.find("span", "lead") if _inside(e, entries(page)[0])]
    assert [page.text_of(e) for e in lead] == ["Reposted, first seen 2026-10-01."]
    row = [e for e in page.find("p", "new") if e["parent"]["attrs"].get("class") == "row"]
    assert [page.text_of(e) for e in row] == ["Reposted"] and row[0]["attrs"]["class"] == "new again"
    assert [e for e in page.find("p", "new") if e["parent"]["tag"] == "header"] == []  # none in the head


def test_a_repost_with_no_role_record_uses_its_own_first_seen_date(tmp_path):
    again = repost("a1", "a0")
    assert status_text(parse(render(tmp_path, [again])), again) == f"Reposted, first seen {DATE}. {NO_STATUS}"


@pytest.mark.parametrize("status, words, lane", [
    ("saved", "you saved it on", "Saved"), ("applied", "you applied on", "Applied"),
    ("interviewing", "you have been interviewing since", "Interviewing")])
def test_a_repost_carries_the_status_of_the_role_it_repeats_in_the_status_form_of_the_label(tmp_path, status, words, lane):
    chain_records(tmp_path)
    track(tmp_path, "a0", "saved", "2026-11-01")
    if status != "saved":
        track(tmp_path, "a0", status, "2026-11-12")
    again = repost("a1", "a0")
    page = parse(render(tmp_path, [again]))
    card = card_of(page, again)
    assert len(page.find("li", "card")) == 1 and _inside(card, lane_of(page, lane))
    earlier = "" if status == "saved" else " Saved on 2026-11-01."
    on = "2026-11-01" if status == "saved" else "2026-11-12"
    place = [e for e in page.find("p", "status") if _inside(e, card)][0]
    assert page.text_of(place) == f"Reposted, {words} {on}.{earlier}"
    mark = [e for e in page.find("span", "st") if e["parent"] is place]
    assert [page.text_of(e) for e in mark] == [f"Reposted, {words}"] and mark[0]["attrs"]["class"] == f"st st-{status}"
    label = [e for e in page.find("span", "new") if _inside(e, card)]
    assert [page.text_of(e) for e in label] == ["Reposted"] and label[0]["attrs"]["class"] == "new again"
    assert [e for e in page.find("p", "new") if _inside(e, card)] == []  # none in the detail's head


def test_a_repost_of_a_role_the_user_marked_rejected_is_listed_and_says_so_then_the_no_status_line(tmp_path):
    chain_records(tmp_path)
    track(tmp_path, "a0", "rejected", "2026-11-03")
    again = repost("a1", "a0")
    page = parse(render(tmp_path, [again]))
    assert [e["attrs"]["id"] for e in entries(page)] == [board._hash_id(again.role_id)]
    assert page.find("li", "card") == []  # the repost is the one entry; the rejected root has no card
    assert status_text(page, again) == f"Reposted, you marked it rejected on 2026-11-03. {NO_STATUS}"
    assert [page.text_of(e) for e in page.find("p", "new") if e["parent"]["attrs"].get("class") == "row"] == ["Reposted"]


def test_a_repost_with_a_status_of_its_own_keeps_the_first_seen_lead_and_the_normal_status_form(tmp_path):
    chain_records(tmp_path)
    track(tmp_path, "a1", "applied", "2026-11-12")
    again = repost("a1", "a0")
    assert status_text(parse(render(tmp_path, [again])), again) == (
        "Reposted, first seen 2026-10-01. Applied on 2026-11-12.")


def places_of(*specs):
    """One role posted in several places: (role_id, location, url) per place, the first one leads."""
    members = [role(rid, 90 - i, locations=[where], url=url,
                    reason_lines=[("Why it fits", "Fits."), ("Where and how", "Remote."), ("Pay", "Fine.")])
               for i, (rid, where, url) in enumerate(specs)]
    return output.merge_places(members, criteria())


THREE = (("p1", "Chicago", "https://example.com/jobs/p1"), ("p2", "Denver", "https://example.com/jobs/p2"),
         ("p3", "Austin", "https://example.com/jobs/p3"))


def test_a_role_posted_in_several_places_ends_its_where_and_how_line_with_the_count_and_lists_each_place(tmp_path):
    [item] = places_of(*THREE)
    page = parse(render(tmp_path, [item]))
    [entry] = entries(page)
    glance = [page.text_of(e) for e in page.find("dd") if e["parent"]["parent"]["attrs"].get("class") == "glance"]
    assert glance == ["Fits.", "Remote. Posted in 3 locations", "Fine."]
    assert [page.text_of(e) for e in page.find("span", "places-n") if _inside(e, entry)] == ["Posted in 3 locations"]
    detail = detail_of(page, entry)
    line = [e for e in page.find("p", "places") if e["parent"] is detail]
    assert [page.text_of(e) for e in line] == ["Posted in 3 locations: Chicago (opens in a new tab); Denver (opens in a new tab); Austin (opens in a new tab)."]
    links = [e for e in page.find("a") if e["parent"] is line[0]]
    assert [e["attrs"]["href"] for e in links] == [u for _, _, u in THREE]
    assert all(e["attrs"]["target"] == "_blank" and e["attrs"]["rel"] == "noopener noreferrer" for e in links)
    kids = [e["attrs"].get("class") for e in page.elements if e.get("parent") is detail]
    assert kids.index("places") == kids.index("apply") + 1 and kids[kids.index("places") + 1] == "status"
    assert "Tier A, score 90" in page.text_of(entry)  # the lead's score


def test_a_place_whose_link_fails_the_https_check_is_plain_text_and_a_hostile_place_is_escaped(tmp_path):
    [item] = places_of(("p1", "Chicago", "https://example.com/jobs/p1"), ("p2", HOSTILE, "javascript:alert(1)"),
                       ("p3", "Austin", "https://example.com/a b"), ("p4", "Reno", 'https://example.com/a"b<c'))
    source = render(tmp_path, [item])
    page = parse(source)
    assert {e["tag"] for e in page.elements} <= ALLOWED_TAGS
    assert {k for e in page.elements for k in e["attrs"]} <= ALLOWED_ATTRS
    shown = " ".join(output.clean_text(HOSTILE).split())
    line = page.find("p", "places")[0]
    assert page.text_of(line) == (f"Posted in 4 locations: Chicago (opens in a new tab); {shown}; Austin; Reno.")
    assert [e["attrs"]["href"] for e in page.find("a") if e["parent"] is line] == ["https://example.com/jobs/p1"]
    assert "<script" not in source.split("</style>", 1)[1] and "<img" not in source


def test_a_single_place_has_no_label_and_no_places_line(tmp_path):
    page = parse(render(tmp_path, [role("a1", 90)]))
    assert page.find("span", "places-n") == [] and page.find("p", "places") == []


def test_postings_that_name_one_place_have_no_label_and_no_places_line_and_keep_every_id(tmp_path):
    [item] = places_of(("p1", "Remote - US", "https://example.com/jobs/p1"), ("p2", "USA", "https://example.com/jobs/p2"),
                       ("p3", "Remote - US", "https://example.com/jobs/p3"))
    assert [m.role_id for m in item.places] == ["p1", "p2", "p3"]
    page = parse(render(tmp_path, [item]))
    assert page.find("span", "places-n") == [] and page.find("p", "places") == []
    track(tmp_path, "p2", "applied", "2026-11-12")  # a status on the second member still reads
    page = parse(render(tmp_path, [item]))
    assert len(page.find("li", "card")) == 1 and entries(page) == []


def test_a_tracked_several_places_role_is_one_card_with_no_label_and_the_places_line_in_its_detail(tmp_path):
    [item] = places_of(*THREE)
    track(tmp_path, "p2", "applied", "2026-11-12")  # the status is on another place of the entry
    page = parse(render(tmp_path, [item]))
    cards = page.find("li", "card")
    assert len(cards) == 1 and entries(page) == []
    assert page.find("span", "places-n") == []
    assert [page.text_of(e).split(":")[0] for e in page.find("p", "places") if _inside(e, cards[0])] == ["Posted in 3 locations"]
    assert "Tier A, score 90" in page.text_of(cards[0])


def test_no_sentence_repeats_in_a_reposts_status_place_with_every_added_sentence(tmp_path):
    chain_records(tmp_path)
    tracker.append_changes(tmp_path, [tracker.Change("a0", "applied", "2026-11-05", "you", None, "A"),
                                      tracker.Change("a0", "interviewing", "2026-11-12", "you", None, "A")])
    again = repost("a1", "a0", score=30)
    place = status_text(parse(render(tmp_path, [again])), again)
    sentences = [x for x in re.split(r"(?<=\.)\s", place) if x]
    assert len(sentences) == len(set(sentences)) and sentences[0] == "Reposted, you have been interviewing since 2026-11-12."


def test_the_stylesheet_draws_the_lead_sentence_the_places_line_and_the_places_count():
    assert re.search(r"\n\.status \.st, \.status \.lead \{[^}]*font-weight: 600", CSS)
    assert re.search(r"\n\.places \{[^}]*margin: -6px 0 10px", CSS)
    assert re.search(r"\n\.places a \{[^}]*color: var\(--fg\)", CSS)
    assert re.search(r"\n\.places-n \{[^}]*font-weight: 600", CSS)
    assert re.search(r"\n\.again::before \{[^}]*border: 1.5px solid currentColor", CSS)


# ------------------------------------------------------------------------------ stylesheet

CSS = board.CSS_PATH.read_text(encoding="utf-8")
CSS_BODY = re.sub(r"/\*.*?\*/", "", CSS, flags=re.S)
PANE_BREAKERS = ("transform", "filter", "contain", "container-type", "perspective", "backdrop-filter",
                 "will-change", "content-visibility", "translate", "rotate", "scale")
LAYOUT_SUBJECTS = {"body", "main", ".sec", ".sec-a", ".sec-b", ".entries", ".entry", ".rail", ".lane",
                   ".cards", ".card", ".fold"}


def css_rules() -> list[tuple[str, str]]:
    """(selector list, declarations) for every rule, at-rule blocks flattened."""
    return [(sel.strip(), decl) for sel, decl in re.findall(r"([^{}]+)\{([^{}]*)\}", CSS_BODY)
            if not sel.strip().startswith("@")]


def subjects(selector_list: str) -> set[str]:
    """The last compound of each selector in the list, with pseudo-class arguments dropped."""
    found = set()
    for selector in re.split(r",(?![^(]*\))", selector_list):
        flat = selector
        while "(" in flat:
            flat = re.sub(r"\([^()]*\)", "", flat)
        compound = re.split(r"[\s>+~]+", flat.strip())[-1]
        found.update(re.findall(r"(?<![\w-])(?:body|main)(?![\w-])|\.[\w-]+", compound))
    return found


def test_the_subject_reader_finds_the_element_a_rule_styles():
    assert subjects("body:has(#tier-a:checked) .sec:not(.sec-a), main > .entries") == {".sec", ".entries"}
    assert subjects(".entry:has(.detail:target) .row") == {".row"}
    assert subjects("body") == {"body"}


def test_no_rule_applies_a_pane_breaking_property_to_a_layout_ancestor():
    offenders = []
    for selector, decl in css_rules():
        props = {d.split(":", 1)[0].strip() for d in decl.split(";") if ":" in d}
        if subjects(selector) & LAYOUT_SUBJECTS and props & set(PANE_BREAKERS):
            offenders.append(selector)
    assert offenders == []
    assert css_rules()  # the parser found the stylesheet's rules


def test_no_block_of_running_text_carries_a_line_length_cap():
    without_conditions = re.sub(r"@(?:media|supports)[^{]*\{", "", CSS_BODY)
    assert "max-width" not in without_conditions
    assert "max-inline-size" not in without_conditions and not re.search(r"\b\d+ch\b", CSS_BODY)


def test_the_stylesheet_has_no_tier_c_rule_and_nothing_that_loads():
    assert "tier-c" not in CSS and ".sec-c" not in CSS
    assert not re.search(r"url\(|@import|@font-face", CSS)
    assert not re.search(r"https?:|//", CSS_BODY)


def test_the_stylesheet_keeps_the_fallbacks_and_the_narrow_view_block():
    assert "light-dark(" in CSS and "prefers-reduced-motion: reduce" in CSS
    assert "@supports not selector(:has(a))" in CSS and ".tiers, .theme { display: none; }" in CSS
    assert "forced-colors: active" in CSS
    block = CSS[CSS.index("NARROW VIEW"):]
    assert block.count("@media (max-width: 1179.98px)") == 1
    assert "visibility: hidden" in block and "overflow: hidden" in block
    assert "visibility: hidden" not in CSS[:CSS.index("NARROW VIEW")]  # only this block hides the list
    # Two arms name the tier that shows; the third has no tier condition, for a card's detail.
    assert "body:has(#tier-a:checked):has(.sec-a .detail:target)" in block
    assert "body:has(#tier-b:checked):has(.sec-b .detail:target)" in block
    assert "body:has(.rail .detail:target)" in block
    assert block.count(":is(.top, main, .rail)") == 3  # the rail leaves the keyboard's reach too


def test_the_theme_choice_is_two_color_scheme_rules_and_two_icons_with_no_picked_tint():
    assert ":root:has(#theme-other:checked) { color-scheme: dark; }" in CSS
    assert ("@media (prefers-color-scheme: dark) { :root:has(#theme-other:checked) { color-scheme: light; } }"
            in CSS)
    assert not re.search(r"theme-(auto|light|dark)", CSS)
    assert ".theme input:checked + label" not in CSS  # nothing is picked: the icon is the state
    assert re.search(r"\.theme \.sun \{[^}]*stroke: light-dark\(currentColor, transparent\)", CSS)
    assert re.search(r"\.theme \.moon \{[^}]*stroke: light-dark\(transparent, currentColor\)", CSS)
    assert re.search(r"\.theme svg \{[^}]*grid-area: 1 / 1;", CSS)  # both icons in one cell


def test_the_rail_width_is_set_on_the_root_inside_media_queries_with_no_has_guard():
    assert re.search(r"@media \(min-width: 720px\) \{\s*:root \{ --rail: 248px; \}", CSS)
    assert re.search(r"@media \(min-width: 1440px\) \{\s*:root \{ --rail: 272px; \}", CSS)
    assert not re.search(r"body:has\(\.rail\)\s*\{", CSS)


def test_the_top_bar_takes_two_rows_under_1600px_and_the_row_stack_stays_under_920px():
    wide = re.search(r"@media \(max-width: 1599\.98px\) \{(.*?)\n\}", CSS, re.S).group(1)
    assert all(rule in wide for rule in (".top {", ".tiers {", ".theme {"))
    narrow = re.search(r"@media \(max-width: 919\.98px\) \{(.*?)\n\}", CSS, re.S).group(1)
    assert ".row {" in narrow and not any(rule in narrow for rule in (".top {", ".tiers {", ".theme {"))


def test_the_back_link_carries_a_drawn_arrowhead():
    # Two edges of a turned square and no text: it marks the way back, and nothing is read aloud.
    decl = dict(css_rules())[".back a::before"]
    assert 'content: ""' in decl and "border-width: 0 0 1.5px 1.5px" in decl and "rotate: 45deg" in decl


def test_the_pane_rule_names_the_tier_that_shows():
    # A card's detail is in the rail, so the rail is in each list of places a picked detail can be.
    assert "body:has(#tier-a:checked):not(:has(:is(.sec-a, .rail) .detail:target)) .sec-a .detail.is-default" in CSS
    assert "body:has(#tier-b:checked):not(:has(:is(.sec-b, .rail) .detail:target)) .sec-b .detail.is-default" in CSS
    assert re.search(r"\.detail \{[^}]*position: fixed[^}]*overflow: auto", CSS)
    assert ".detail:target { display: block; }" in CSS


def test_the_wrap_rule_covers_the_card_the_lane_note_and_the_foots_closed_sentence():
    # A long unbroken title must wrap in each place the board prints one, or the page scrolls sideways.
    wrap = re.search(r"\n([^\n{]*) \{ overflow-wrap: anywhere; \}", CSS_BODY).group(1)
    assert {".card", ".lane-note", ".foot .closed"} <= {part.strip() for part in wrap.split(",")}


def test_the_held_line_is_sans_italic_at_the_glance_size():
    held = re.search(r"\n\.held \{([^}]*)\}", CSS).group(1)
    assert "italic 400 14px/1.5 var(--font)" in held


def test_the_card_note_is_the_italic_note_form_on_its_own_row_of_the_card():
    note = re.search(r"\n\.card-note \{([^}]*)\}", CSS).group(1)
    assert "italic 400 12.5px/1.45 var(--font)" in note and "grid-column: 1 / -1" in note


# --------------------------------------------------------------- the points add up, every persona

def bill_of(page: Page, detail: dict) -> dict:
    """One detail's lines as {label: points cell text}, read from its dl.lines."""
    lines = [e for e in page.find("dl", "lines") if e["parent"] is detail][0]
    rows = [e for e in page.find("div") if e["parent"] is lines]
    out = {}
    for row in rows:
        label = [e for e in page.find("dt") if e["parent"] is row][0]
        cell = [e for e in page.find("dd", "pts") if e["parent"] is row]
        if cell:
            out[page.text_of(label)] = page.text_of(cell[0])
    return out


@pytest.mark.parametrize("persona", PERSONA_NAMES)
def test_the_points_on_the_board_add_up_to_the_printed_score_for_every_role(
        persona, tmp_path, monkeypatch, capsys):
    env = stage(tmp_path, monkeypatch, capsys, persona)
    env.rank_from_answers()
    ranked = {hashlib.sha256(r["role_id"].encode("utf-8")).hexdigest()[:12]: r
              for r in env.ranked_json()["roles"] if r["tier"] in ("A", "B")}
    page = parse((env.folder / "board.html").read_text(encoding="utf-8"))
    details = page.find("article", "detail")
    assert ranked and len(details) == len(ranked)
    not_scored = 0
    for detail in details:
        shown = ranked[detail["attrs"]["id"].removeprefix("d-r-")]
        bill = bill_of(page, detail)
        score_cell = bill.pop("Score")
        assert score_cell == f"{shown['score']} of 100"
        bonus = int(bill.pop("Bonus", "+0").removeprefix("+"))
        scored = [tuple(map(int, cell.split(" of "))) for cell in bill.values() if cell != "not scored"]
        not_scored += len(bill) - len(scored)
        assert all(points <= most for points, most in scored)
        assert sum(points for points, _ in scored) + bonus == shown["score"]
        assert not scored or sum(most for _, most in scored) == 100
    if persona == "casey-ops":
        assert not_scored >= 1


def rule(selector: str) -> str:
    """The declarations of the one rule whose selector list is exactly this."""
    return [decl for sel, decl in css_rules() if sel == selector][0]


def test_the_fold_summary_is_a_24px_target_that_moves_nothing():
    summary = rule(".fold summary")
    assert "margin: -5px 0 2px" in summary and "padding-block: 5px" in summary
    assert "margin-bottom: -5px" in rule(".fold:not([open]) summary")


def test_the_rail_default_pane_shows_only_when_the_tier_that_shows_lists_no_role():
    selectors = [sel for sel, decl in css_rules() if ".rail .detail.is-default" in sel]
    assert [" ".join(s.split()) for s in selectors] == [
        "body:has(#tier-a:checked):not(:has(.sec-a .entry)):not(:has(:is(.sec-a, .rail) .detail:target)) .rail .detail.is-default, "
        "body:has(#tier-b:checked):not(:has(.sec-b .entry)):not(:has(:is(.sec-b, .rail) .detail:target)) .rail .detail.is-default"]
    assert "display: block" in [d for s, d in css_rules() if ".rail .detail.is-default" in s][0]
    assert CSS_BODY.count(".rail .card:has(.is-default) > a") == 2  # the card takes the picked border


def test_the_detail_title_wraps_like_the_cards_name():
    assert "text-wrap" not in rule(".d-head .title") and "balance" not in CSS_BODY


def test_the_empty_tier_line_is_muted_and_not_italic():
    empty = rule(".empty")
    assert "color: var(--muted)" in empty and "italic" not in empty


@pytest.mark.parametrize("text", [
    '{"roles":[{"role_id":"g1","tier":"A","score":1e999,"reason_lines":[]}]}', "[" * 200_000],
    ids=["a score too big to be a number", "nested too deep to read"])
def test_an_older_ranked_file_with_a_score_too_big_or_nested_too_deep_is_damaged_and_the_board_still_builds(
        tmp_path, text):
    closed_role(tmp_path)
    (tmp_path / "ranked").mkdir()
    (tmp_path / "ranked" / "ranked-2026-11-10.json").write_text(text, encoding="utf-8")
    page = parse(render(tmp_path, [role("a2", 80)]))
    assert not [e for e in page.find("dl", "lines") if _inside(e, detail_of(page, card_by_id(page, "g1")))]


@pytest.mark.parametrize("status", ["saved", "applied", "interviewing"])
@pytest.mark.parametrize("title", ["Chief of Staff", "Head of Staff"])
def test_an_open_repost_this_scan_does_not_rank_says_when_the_closed_posting_that_holds_the_status_closed(
        tmp_path, status, title):
    # a ranked repost says "Reposted"; the card of an unranked one has no such form, so it says the closing
    save_records(tmp_path, record_of("g1", company="Gamma", title="Chief of Staff", status="closed",
                                     closed_on="2026-11-14", last="2026-11-12"),
                 record_of("g2", company="Gamma", title=title, last="2026-11-10", repost_of="g1"))
    track(tmp_path, "g1", status, "2026-11-05")
    page = parse(render(tmp_path, [role("a2", 80, company="Beta")]))
    card = page.find("li", "card")[0]
    assert len(page.find("li", "card")) == 1 and card["attrs"]["id"] == board._hash_id("g2")
    assert in_card(page, card, "span", "card-note") == ["Other posting closed 2026-11-14"]
    assert in_card(page, card, "p", "status") == [f"{status.capitalize()} on 2026-11-05. Other posting closed on 2026-11-14."]
