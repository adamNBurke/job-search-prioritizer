"""A rerun's results lead with what is new: the rule for "new", the funnel lead and open_board.

Purpose: a user who runs the scan again is told which tier A and B roles are new before any
count, and rank tells the skill whether the board is worth opening.
Logic: roles_store.previous_scan_date and output.new_roles are tested on built ScoredRoles for
every edge of the rule (the scan date itself, the day before, a reopened role, a pasted role), and the
same edges run through real scans, pastes and rank calls on two dates. The funnel file's lead is
read back from ranked/funnel-<date>.md.
Guardrails: no network, a frozen clock set per scan, fictional data only. A reopened role is a
ScoredRole with an earlier first_seen, because tests/test_scan.py already pins that a reopened
role keeps its first_seen.
QA checklist: a changed sentence in the lead needs this file, docs/data-files.md and the rebuilt
demo (tools/build_demo.py) in the same commit.
"""

from __future__ import annotations

import json
from dataclasses import replace

import pytest
import test_board
from helpers import board, tracker_lines
from test_output import DATE, criteria, rank_input, role
from test_scan import DAY2, DAY3, Web, gh, make_env  # noqa: F401  (make_env is a fixture)

from jobsearch import output, paste, roles_store, summaries, tracker

LEAD_HEADING = "## New tier A and B roles"
COUNTS_HEADING = "## Where the roles came from"
BOARD = board("greenhouse", "acme-robotics")


def seen(role_id: str, score: int, first_seen: str, **kwargs):
    return replace(role(role_id, score, **kwargs), first_seen=first_seen)


def scan_folder(tmp_path, *dates: str):
    """A data folder holding one scans/<date>/scan-meta.json per date."""
    for day in dates:
        folder = tmp_path / "scans" / day
        folder.mkdir(parents=True)
        (folder / "scan-meta.json").write_text("{}", encoding="utf-8")
    return tmp_path


# ------------------------------------------------------------------- the scan before the latest


def test_previous_scan_date_is_the_greatest_earlier_scan(tmp_path):
    scan_folder(tmp_path, "2026-11-10", "2026-11-14", "2026-11-17")
    (tmp_path / "scans" / "2026-11-16").mkdir()  # no scan-meta.json: not a scan
    assert roles_store.previous_scan_date(tmp_path, "2026-11-17") == "2026-11-14"
    assert roles_store.previous_scan_date(tmp_path, "2026-11-10") is None
    assert roles_store.previous_scan_date(tmp_path / "nowhere", "2026-11-17") is None


# --------------------------------------------------------------------------- the rule for new


def test_first_scan_lists_every_tier_a_then_every_tier_b_and_never_tier_c(tmp_path):
    scan_folder(tmp_path, DATE)
    scored = [seen("b1", 60, "2026-11-01", company="Beta"), seen("c1", 20, DATE, company="Gamma"),
              seen("a1", 90, "2026-11-01", company="Alpha"), seen("b2", 55, DATE, company="Delta")]
    previous, new = output.new_roles(tmp_path, rank_input(scored), scored, criteria())
    assert previous is None
    assert [r.role_id for r in new] == ["a1", "b1", "b2"]


def test_first_seen_on_the_scan_date_is_new_and_the_day_before_is_not(tmp_path):
    scan_folder(tmp_path, "2026-11-10", DATE)
    scored = [seen("on", 90, DATE, company="One"), seen("before", 80, "2026-11-16", company="Two")]
    previous, new = output.new_roles(tmp_path, rank_input(scored), scored, criteria())
    assert previous == "2026-11-10"
    assert [r.role_id for r in new] == ["on"]


def test_on_a_second_scan_of_the_date_only_roles_the_earlier_scan_had_not_found_are_new(tmp_path):
    scan_folder(tmp_path, "2026-11-10", DATE)
    scored = [seen("shown", 90, DATE, company="One"), seen("fresh", 80, DATE, company="Two"),
              seen("old", 85, "2026-11-01", company="Three")]
    ranked = replace(rank_input(scored), seen_today=frozenset({"shown"}))
    previous, new = output.new_roles(tmp_path, ranked, scored, criteria())
    assert previous == DATE  # the earlier scan is the one of this date, not the one on the 10th
    assert [r.role_id for r in new] == ["fresh"]


def test_a_role_in_two_places_is_not_new_when_the_earlier_scan_found_one_of_them(tmp_path):
    scan_folder(tmp_path, DATE)
    places = [seen(f"p{n}", 90 - n, DATE, locations=[f"City{n}"]) for n in (1, 2)]
    entries = output.merge_places(places, criteria())
    assert len(entries) == 1
    shown = replace(rank_input(entries), seen_today=frozenset({"p2"}))
    assert output.new_roles(tmp_path, shown, entries, criteria())[1] == []
    other = replace(rank_input(entries), seen_today=frozenset({"elsewhere"}))
    assert len(output.new_roles(tmp_path, other, entries, criteria())[1]) == 1


def test_an_empty_seen_today_makes_every_role_of_the_date_new_with_no_scans_folder(tmp_path):
    scored = [seen("a1", 90, DATE, company="Alpha"), seen("b1", 60, DATE, company="Beta"),
              seen("old", 95, "2026-11-01", company="Old"), seen("c1", 10, DATE, company="Gamma")]
    ranked = replace(rank_input(scored), seen_today=frozenset())
    previous, new = output.new_roles(tmp_path, ranked, scored, criteria())
    assert previous == DATE
    assert [r.role_id for r in new] == ["a1", "b1"]


def test_a_reopened_role_keeps_its_earlier_first_seen_and_is_not_new(tmp_path):
    # tests/test_scan.py pins that a closed role that returns keeps its first_seen; this pins
    # that such a role is therefore not new.
    scan_folder(tmp_path, "2026-11-10", DATE)
    scored = [seen("back", 90, "2026-11-03")]
    assert output.new_roles(tmp_path, rank_input(scored), scored, criteria())[1] == []


def test_a_role_pasted_after_the_scan_is_new(tmp_path):
    scan_folder(tmp_path, "2026-11-10", DATE)
    scored = [seen("pasted", 90, "2026-11-18")]
    assert [r.role_id for r in output.new_roles(
        tmp_path, rank_input(scored), scored, criteria())[1]] == ["pasted"]


def test_a_new_role_that_scored_tier_c_or_was_filtered_out_is_not_listed(tmp_path):
    scan_folder(tmp_path, "2026-11-10", DATE)
    scored = [seen("c", 20, DATE), replace(seen("capped", 90, DATE, tier_cap="C"))]
    assert output.new_roles(tmp_path, rank_input(scored), scored, criteria())[1] == []


def test_new_roles_come_back_tier_a_first_each_half_in_engine_order(tmp_path):
    scan_folder(tmp_path, "2026-11-10", DATE)
    scored = [seen("b", 60, DATE, company="Beta"), seen("a2", 75, DATE, company="Alpha2"),
              seen("a1", 95, DATE, company="Alpha1"), seen("capped", 95, DATE, company="Cap",
                                                            tier_cap="B")]
    new = output.new_roles(tmp_path, rank_input(scored), scored, criteria())[1]
    assert [r.role_id for r in new] == ["a1", "a2", "capped", "b"]


# ------------------------------------------------------------------------------- the lead


def funnel_text(tmp_path, scored, rank_in=None) -> str:
    return summaries.render_funnel(tmp_path, rank_in or rank_input(scored), scored, criteria())


def test_the_first_scan_lead_comes_before_every_count(tmp_path):
    scan_folder(tmp_path, DATE)
    scored = [seen("a1", 90, DATE, title="Ops Lead"), seen("b1", 60, DATE, company="Beta")]
    text = funnel_text(tmp_path, scored)
    assert text.index(LEAD_HEADING) < text.index(COUNTS_HEADING)
    lead = text[text.index(LEAD_HEADING):text.index(COUNTS_HEADING)]
    assert summaries.FIRST_SCAN_LEAD in lead
    assert lead.index("### Ops Lead at Acme") < lead.index("### Engineer at Beta")
    assert "Apply: <https://example.com/jobs/a1>" in lead


def test_a_first_scan_with_no_tier_a_or_b_role_says_so(tmp_path):
    scan_folder(tmp_path, DATE)
    text = funnel_text(tmp_path, [seen("c1", 10, DATE)])
    assert summaries.FIRST_SCAN_EMPTY in text and "### " not in text


def test_a_second_scan_of_the_date_with_nothing_new_says_so_without_first(tmp_path):
    scan_folder(tmp_path, DATE)
    scored = [seen("c1", 10, DATE)]
    text = funnel_text(tmp_path, scored, replace(rank_input(scored), seen_today=frozenset()))
    assert f"Nothing new since your earlier scan on {DATE}." in text and "First scan" not in text


def test_a_second_scan_of_the_date_leads_with_only_the_roles_the_earlier_scan_had_not_found(tmp_path):
    scan_folder(tmp_path, DATE)
    scored = [seen("a1", 90, DATE, company="Alpha"), seen("b1", 60, DATE, company="Beta")]
    text = funnel_text(tmp_path, scored, replace(rank_input(scored), seen_today=frozenset({"a1"})))
    lead = lead_of(text)
    assert f"1 new since your earlier scan on {DATE}." in lead and "First scan" not in lead
    assert "at Beta" in lead and "at Alpha" not in lead


def test_a_rerun_names_its_new_roles_with_a_count(tmp_path):
    scan_folder(tmp_path, "2026-11-10", DATE)
    scored = [seen("a1", 90, DATE, company="Alpha"), seen("b1", 60, DATE, company="Beta"),
              seen("old", 95, "2026-11-01", company="Old")]
    text = funnel_text(tmp_path, scored)
    assert "2 new since the scan of 2026-11-10." in text
    lead = text[text.index(LEAD_HEADING):text.index(COUNTS_HEADING)]
    assert "at Alpha" in lead and "at Beta" in lead and "at Old" not in lead
    assert "Best of" not in lead and "Also tier A" not in lead


def new_lead(tmp_path, count: int) -> tuple[str, list]:
    """The funnel lead and the scored roles for `count` new tier A roles on a rerun."""
    scan_folder(tmp_path, "2026-11-10", DATE)
    scored = [seen(f"a{n:02d}", 90 - n % 5, DATE, company=f"Company{n:02d}") for n in range(count)]
    text = funnel_text(tmp_path, scored)
    return text[text.index(LEAD_HEADING):text.index(COUNTS_HEADING)], scored


def test_the_new_roles_section_lists_the_best_25_and_counts_the_rest(tmp_path):
    lead, scored = new_lead(tmp_path, 30)
    assert "30 new since the scan of 2026-11-10. The best 25 are below; 5 more are on your board " \
           f"and in ranked/ranked-{DATE}.csv." in lead
    assert lead.count("### ") == summaries.NEW_SHOWN == 25
    assert "at Company29" not in lead and "at Company00" in lead  # the first 25 in the engine's order
    output.write_ranked(tmp_path, rank_input(scored), scored, criteria())
    ranked = json.loads((tmp_path / "ranked" / f"ranked-{DATE}.json").read_text(encoding="utf-8"))
    assert len(ranked["roles"]) == 30  # the limit cuts the chat printout only


def test_exactly_25_new_roles_get_no_more_sentence(tmp_path):
    lead, _ = new_lead(tmp_path, 25)
    assert lead.count("### ") == 25 and "more are on" not in lead and "more is on" not in lead


def test_26_new_roles_say_one_more_is_on_the_board_and_in_the_ranked_csv(tmp_path):
    lead, _ = new_lead(tmp_path, 26)
    assert lead.count("### ") == 25
    assert f"The best 25 are below; 1 more is on your board and in ranked/ranked-{DATE}.csv." in lead


def test_a_rerun_with_nothing_new_has_a_one_line_lead(tmp_path):
    scan_folder(tmp_path, "2026-11-10", DATE)
    text = funnel_text(tmp_path, [seen("old", 95, "2026-11-01")])
    lead = text[text.index(LEAD_HEADING):text.index(COUNTS_HEADING)]
    assert lead.strip().splitlines() == [LEAD_HEADING, "", "Nothing new since the scan of 2026-11-10."]


def test_a_hostile_title_reads_in_the_lead_exactly_as_it_reads_in_the_ranked_file(tmp_path):
    scan_folder(tmp_path, DATE)
    title = "Lead‮ [x](https://evil.example) *go* ​now"
    scored = [seen("a1", 90, DATE, title=title)]
    text = funnel_text(tmp_path, scored)
    output.write_ranked(tmp_path, rank_input(scored), scored, criteria())
    ranked = (tmp_path / "ranked" / f"ranked-{DATE}.md").read_text(encoding="utf-8")
    heading = next(line for line in ranked.splitlines() if line.startswith("### "))
    assert heading in text.splitlines()
    assert "‮" not in text and "​" not in text and "](https" not in text


# --------------------------------------------------------------------- real scans and ranks


def rerun_env(make_env):  # noqa: F811
    env = make_env([BOARD])
    # Every role that scores at all is tier A, so the tests read the rule for new, not the scorer.
    env.criteria["tiers"] = [{"id": "A", "min_score": 2, "meaning": "Worth full effort"},
                             {"id": "B", "min_score": 1, "meaning": "Worth a tailored resume"},
                             {"id": "C", "min_score": 0, "meaning": "Keep in view"}]
    (env.folder / "config" / "criteria.json").write_text(json.dumps(env.criteria), encoding="utf-8")
    return env


def acme(*numbers: int) -> Web:
    names = {1: "Data Analyst", 2: "Data Analyst II", 3: "Data Analyst III"}
    return Web({"acme-robotics": gh(*[(n, names[n], "Austin, TX") for n in numbers])})


def rank_and_read(env, day: str) -> tuple[dict, str]:
    out = env.cli("rank")
    return out, (env.folder / "ranked" / f"funnel-{day}.md").read_text(encoding="utf-8")


def test_real_scans_lead_with_the_new_roles_and_open_the_board_only_for_news(make_env):  # noqa: F811
    env = rerun_env(make_env)
    env.scan(acme(1, 2))
    first, text = rank_and_read(env, "2026-11-17")
    assert first["data"]["open_board"] is True
    assert summaries.FIRST_SCAN_LEAD in text and text.count("\n### ") == 2

    env.scan(acme(1, 2, 3), day=DAY2)
    second, text = rank_and_read(env, "2026-11-18")
    assert second["data"]["open_board"] is True
    assert "1 new since the scan of 2026-11-17." in text and text.count("\n### ") == 1
    assert "Data Analyst III" in text.split(COUNTS_HEADING)[0]

    # A second scan of that date, after its rank, finds nothing the rank had not listed, and the
    # scan before is still the one on the 17th.
    env.scan(acme(1, 2, 3), day=DAY2)
    again, text = rank_and_read(env, "2026-11-18")
    assert again["data"]["open_board"] is False
    assert "Nothing new since your earlier scan on 2026-11-18." in text and "\n### " not in text

    env.scan(acme(1, 2, 3), day=DAY3)
    quiet, text = rank_and_read(env, "2026-11-19")
    assert quiet["data"]["open_board"] is False
    assert "Nothing new since the scan of 2026-11-18." in text and "\n### " not in text


def test_a_second_scan_of_the_date_after_a_rank_calls_new_only_what_the_first_did_not_find(make_env):  # noqa: F811
    env = rerun_env(make_env)
    env.scan(acme(1, 2))
    _out, text = rank_and_read(env, "2026-11-17")
    board = (env.folder / "board.html").read_text(encoding="utf-8")
    assert "First scan, so every tier A and B role is new." in lead_of(text)
    assert "Scan of 2026-11-17. First scan, so every role is new." in board
    env.scan(acme(1, 2, 3))  # the same date, after the rank of the first scan
    out, text = rank_and_read(env, "2026-11-17")
    board = (env.folder / "board.html").read_text(encoding="utf-8")
    lead = lead_of(text)
    assert out["data"]["open_board"] is True
    assert "First scan" not in lead and "First scan" not in board
    assert "1 new since your earlier scan on 2026-11-17." in lead
    assert lead.count("\n### ") == 1 and "Data Analyst III" in lead
    assert "Scan of 2026-11-17. 1 new since your earlier scan on 2026-11-17." in board
    page = test_board.parse(board)
    labels = page.find("p", "new")
    assert len(labels) == 2  # one entry: its row and its detail
    assert all("Data Analyst III" in page.text_of(label["parent"]) for label in labels)


def test_two_scans_of_a_date_with_no_rank_between_still_read_as_a_first_scan(make_env):  # noqa: F811
    env = rerun_env(make_env)
    env.scan(acme(1, 2))
    env.scan(acme(1, 2, 3))
    _out, text = rank_and_read(env, "2026-11-17")
    lead = lead_of(text)
    assert summaries.FIRST_SCAN_LEAD in lead and lead.count("\n### ") == 3
    board = (env.folder / "board.html").read_text(encoding="utf-8")
    assert "Scan of 2026-11-17. First scan, so every role is new." in board


def paste_role(env, company: str, day: str) -> None:
    posting, _notes = paste.posting_from_text(
        company, "Data Analyst", "Austin, TX", f"https://example.com/{company}", "A role.", day)
    paste.save_pasted(env.folder, posting, day)


def test_a_role_pasted_before_a_second_scan_of_the_date_is_not_new_again(make_env):  # noqa: F811
    env = rerun_env(make_env)
    env.scan(acme(1))
    rank_and_read(env, "2026-11-17")
    paste_role(env, "Pasted Co", "2026-11-17")
    out, text = rank_and_read(env, "2026-11-17")  # the user reads the pasted role here
    assert out["data"]["open_board"] is True and "at Pasted Co" in text
    env.scan(acme(1))  # the same date, with nothing else new
    out, text = rank_and_read(env, "2026-11-17")
    assert out["data"]["open_board"] is False
    assert "Nothing new since your earlier scan on 2026-11-17." in text and "\n### " not in text
    paste_role(env, "Later Co", "2026-11-17")  # pasted after the second scan
    out, text = rank_and_read(env, "2026-11-17")
    assert out["data"]["open_board"] is True
    assert "1 new since your earlier scan on 2026-11-17." in text and "at Later Co" in text
    assert "at Pasted Co" not in lead_of(text)


def test_a_pasted_job_the_scan_finds_under_another_id_is_not_new_again(make_env):  # noqa: F811
    env = rerun_env(make_env)
    env.scan(acme(1))
    rank_and_read(env, "2026-11-17")
    posting, _notes = paste.posting_from_text(
        "Acme Robotics", "Data Analyst II", "Austin, TX", None, "A role.", "2026-11-17")
    paste.save_pasted(env.folder, posting, "2026-11-17")
    out, text = rank_and_read(env, "2026-11-17")  # the user reads the pasted job here
    assert out["data"]["open_board"] is True and "Data Analyst II" in lead_of(text)
    env.scan(acme(1, 2))  # the board now lists the same job as posting 2
    out, text = rank_and_read(env, "2026-11-17")
    assert out["data"]["open_board"] is False
    assert "Nothing new since your earlier scan on 2026-11-17." in text and "\n### " not in text


def test_a_role_pasted_after_the_latest_scan_is_new_on_the_next_rank(make_env):  # noqa: F811
    env = rerun_env(make_env)
    env.scan(acme(1))
    env.scan(acme(1), day=DAY2)
    posting, _notes = paste.posting_from_text(
        "Pasted Co", "Data Analyst", "Austin, TX", "https://example.com/pasted", "A role.",
        "2026-11-19")
    paste.save_pasted(env.folder, posting, "2026-11-19")
    out, text = rank_and_read(env, "2026-11-18")
    assert out["data"]["open_board"] is True
    assert "1 new since the scan of 2026-11-17." in text and "at Pasted Co" in text


# ------------------------------------------------------ the tool archives a saved role that closed


ACME = "greenhouse:acme-robotics:"


def lead_of(text: str) -> str:
    return text[text.index(LEAD_HEADING):text.index(COUNTS_HEADING)]


def test_a_saved_role_whose_posting_closes_is_archived_and_the_rerun_says_so(make_env):  # noqa: F811
    env = rerun_env(make_env)
    env.scan(acme(1, 2))
    env.cli("track", "--role", ACME + "1", "--to", "saved")
    env.scan(acme(2), day=DAY2)
    assert tracker_lines(env)[-1] == {
        "by": "tool", "on": "2026-11-18", "reason": "posting_closed", "role_id": ACME + "1",
        "set_to": "archived", "tier_at_time": None}
    _, text = rank_and_read(env, "2026-11-18")
    lead = lead_of(text)
    assert "Data Analyst at Acme Robotics was archived on 2026-11-18. " \
           "Its posting closed before you applied." in lead
    assert lead.index("Nothing new since") < lead.index("was archived on")


# ----------------------------------------------- a repost's carried status, read back and cleared


def repost_world(make_env, first_status: str):  # noqa: F811
    """Role 1 is scanned and given a status; on the next day it is gone and role 2 repeats it."""
    env = rerun_env(make_env)
    env.scan(Web({"acme-robotics": gh((1, "Data Analyst", "Austin, TX"))}))
    env.cli("track", "--role", ACME + "1", "--to", first_status)
    env.scan(Web({"acme-robotics": gh((2, "Data Analyst", "Austin, TX"))}), day=DAY2)
    env.cli("rank")
    return env


def ranked_json(env, day: str = "2026-11-18") -> dict:
    return json.loads((env.folder / "ranked" / f"ranked-{day}.json").read_text(encoding="utf-8"))


def test_a_carried_archive_is_read_back_on_the_repost_and_cleared_there(make_env):  # noqa: F811
    env = repost_world(make_env, "archived")
    read = env.cli("track", "--role", ACME + "2")
    assert read["data"]["status"] == "archived"
    assert [(h["set_to"], h["by"]) for h in read["data"]["history"]] == [("archived", "you")]
    path = env.folder / "feedback" / "tracker.jsonl"
    before = path.read_bytes()

    same = env.cli("track", "--role", ACME + "2", "--to", "archived", "--on", "2026-11-17")
    assert same["data"]["unchanged"] is True and path.read_bytes() == before

    env.cli("track", "--role", ACME + "2", "--to", "clear")
    added = path.read_bytes()[len(before):].decode("utf-8").splitlines()
    assert path.read_bytes().startswith(before) and len(added) == 1
    assert json.loads(added[0]) | {"tier_at_time": None} == {
        "by": "you", "on": "2026-11-18", "reason": None, "role_id": ACME + "2", "set_to": None,
        "tier_at_time": None}
    after = env.cli("track", "--role", ACME + "2")
    assert after["data"]["status"] is None and after["data"]["history"] == []
    assert ranked_json(env)["roles"][0]["tracked"] is None
    roles = env.roles()
    changes = tracker.read_changes(env.folder)[0]
    held = tracker.standing(changes, roles, [ACME + "2"])
    assert (held.status, held.carried) == (None, False)
    assert tracker.follow_scan(env.folder, roles, "2026-11-18", [], [], [ACME + "2"]) == []


def test_a_clear_on_a_repost_of_a_rejected_role_is_refused(make_env):  # noqa: F811
    env = repost_world(make_env, "rejected")
    path = env.folder / "feedback" / "tracker.jsonl"
    before = path.read_bytes()
    out = env.cli("track", "--role", ACME + "2", "--to", "clear")
    assert out["ok"] is False and "no status to clear" in out["error"]
    assert path.read_bytes() == before
    assert ranked_json(env)["roles"][0]["tracked"] is None


# ------------------------------------------------------ hostile names in the status news


def hostile(number: int) -> str:
    return f"Data Analyst {number} [x](https://evil.example) # <b>go</b> `tick` *now*"


def test_hostile_names_in_the_status_news_stay_literal_text(make_env):  # noqa: F811
    env = rerun_env(make_env)
    hostile_company = "Acme <i>Co</i> [y](https://evil.example)"

    def web(*numbers: int) -> Web:  # role 4 repeats role 3's title under a new id
        payload = gh(*[(n, hostile(3 if n == 4 else n), "Austin, TX") for n in numbers])
        for job in payload["jobs"]:
            job["company_name"] = hostile_company
        return Web({"acme-robotics": payload})

    env.scan(web(1, 3))
    env.cli("track", "--role", ACME + "1", "--to", "saved")
    env.cli("track", "--role", ACME + "3", "--to", "archived")
    env.scan(web(), day=DAY2)
    _, archived = rank_and_read(env, "2026-11-18")
    env.scan(web(1, 4), day=DAY3)  # 1 is open again; 4 repeats 3, which the user archived
    env.cli("rank")
    text = (env.folder / "ranked" / "funnel-2026-11-19.md").read_text(encoding="utf-8")
    escape = output.md_escape
    assert f"{escape(hostile(1))} at {escape(hostile_company)} was archived on 2026-11-18." in archived
    assert f"{escape(hostile(1))} at {escape(hostile_company)} is open again" in text
    assert f"{escape(hostile(3))} at {escape(hostile_company)} was reposted and stays archived" in text
    for page in (archived, text):
        news = [line for line in lead_of(page).splitlines()
                if " is open again" in line or " stays archived" in line or " was archived" in line]
        assert news and all("](" not in line and "<b>" not in line and "<i>" not in line
                            for line in news)
        assert not [line for line in lead_of(page).splitlines() if line.startswith("# ")]


# ------------------------------------------------- new only while a role has no status or is saved


def put_status(folder, role_id: str, status: str) -> None:
    tracker.append_changes(folder, [tracker.Change(role_id, status, DATE, "you", None, None)])


def test_a_new_role_the_user_saved_is_still_new_and_one_marked_applied_is_not(tmp_path):
    scan_folder(tmp_path, "2026-11-10", DATE)
    scored = [seen("kept", 90, DATE, company="Kept"), seen("gone", 80, DATE, company="Gone")]
    put_status(tmp_path, "kept", "saved")
    assert [r.role_id for r in output.new_roles(tmp_path, rank_input(scored), scored, criteria())[1]
            ] == ["kept", "gone"]
    put_status(tmp_path, "gone", "applied")
    assert [r.role_id for r in output.new_roles(tmp_path, rank_input(scored), scored, criteria())[1]
            ] == ["kept"]


def test_a_repost_is_never_new_even_on_a_first_scan(tmp_path):
    scan_folder(tmp_path, DATE)
    scored = [replace(seen("again", 90, DATE), repost_of="first")]
    assert output.new_roles(tmp_path, rank_input(scored), scored, criteria())[1] == []


def test_a_several_locations_entry_is_judged_by_every_one_of_its_places(tmp_path):
    scan_folder(tmp_path, "2026-11-10", DATE)
    lead, other = seen("lead", 90, DATE), seen("other", 80, DATE)
    scored = [replace(lead, places=[lead, other])]
    put_status(tmp_path, "other", "interviewing")  # set on a member, not the lead
    assert output.new_roles(tmp_path, rank_input(scored), scored, criteria())[1] == []


def test_the_scan_that_applied_a_new_role_leaves_the_funnel_and_rank_with_nothing_new(make_env):  # noqa: F811
    env = rerun_env(make_env)
    env.scan(acme(1, 2))
    env.scan(acme(1, 2, 3), day=DAY2)
    env.cli("track", "--role", ACME + "3", "--to", "applied")
    out, text = rank_and_read(env, "2026-11-18")
    assert out["data"]["open_board"] is False
    assert "Nothing new since the scan of 2026-11-17." in text and "\n### " not in text


@pytest.mark.parametrize("status, shown", [("applied", "applied"), ("archived", "archived"),
                                           ("rejected", None)])
def test_the_ranked_json_tracked_field_follows_a_repost_back_to_the_status(
        make_env, status, shown):  # noqa: F811
    assert ranked_json(repost_world(make_env, status))["roles"][0]["tracked"] == shown
