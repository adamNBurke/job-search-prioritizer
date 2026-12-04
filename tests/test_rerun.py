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


def test_a_second_scan_on_the_same_date_leaves_the_previous_date_alone(tmp_path):
    scan_folder(tmp_path, "2026-11-10", "2026-11-17")
    assert roles_store.previous_scan_date(tmp_path, "2026-11-17") == "2026-11-10"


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


def test_a_rerun_names_its_new_roles_with_a_count(tmp_path):
    scan_folder(tmp_path, "2026-11-10", DATE)
    scored = [seen("a1", 90, DATE, company="Alpha"), seen("b1", 60, DATE, company="Beta"),
              seen("old", 95, "2026-11-01", company="Old")]
    text = funnel_text(tmp_path, scored)
    assert "2 new since the scan of 2026-11-10." in text
    lead = text[text.index(LEAD_HEADING):text.index(COUNTS_HEADING)]
    assert "at Alpha" in lead and "at Beta" in lead and "at Old" not in lead
    assert "Best of" not in lead and "Also tier A" not in lead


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

    # A second scan on the same date keeps that date's new role new, and the scan before is
    # still the one on the 17th.
    env.scan(acme(1, 2, 3), day=DAY2)
    again, text = rank_and_read(env, "2026-11-18")
    assert again["data"]["open_board"] is True
    assert "1 new since the scan of 2026-11-17." in text

    env.scan(acme(1, 2, 3), day=DAY3)
    quiet, text = rank_and_read(env, "2026-11-19")
    assert quiet["data"]["open_board"] is False
    assert "Nothing new since the scan of 2026-11-18." in text and "\n### " not in text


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
