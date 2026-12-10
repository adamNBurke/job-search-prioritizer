"""The status file and the track command: a role's status, kept with its date.

Purpose: the user tells Claude "I applied", and the tool keeps the status and the date in the data
folder, rebuilds the board in the same step and reads the history back.
Logic: every test drives cli.main the way the track skill does, in the one-board scan world with a
frozen clock. A scan and a rank give real role ids; the status file is read back from disk.
Guardrails: fictional data only; no network and no browser; each test builds its own folder.
QA checklist: a new rule about the status file gets a named test here, in plain words, and
docs/data-files.md "tracker.jsonl" says the same.
"""

from __future__ import annotations

import json
import sys
import threading
from dataclasses import replace

import pytest
from helpers import BASE_POSTING, TODAY, cli_result, run_cli, tracker_lines

from jobsearch import clock, output, roles_store, tracker
from jobsearch.errors import UserError
from jobsearch.models import Posting


@pytest.fixture
def env(scan_env):
    run_cli(scan_env, "scan")
    run_cli(scan_env, "rank")
    return scan_env


def ranked(env) -> dict:
    return json.loads((env.folder / "ranked" / "ranked-2026-11-17.json").read_text(encoding="utf-8"))


def role_id(env, index: int = 0) -> str:
    return ranked(env)["roles"][index]["role_id"]


def track(env, *extra: str, ok: bool = True) -> dict:
    return run_cli(env, "track", *extra, ok=ok)


@pytest.mark.parametrize("status", tracker.STATUSES)
def test_each_of_the_five_statuses_is_written_with_its_date(env, status):
    rid = role_id(env)
    out = track(env, "--role", rid, "--to", status)
    (line,) = tracker_lines(env)
    assert line == {"by": "you", "on": "2026-11-17", "reason": None, "role_id": rid,
                    "set_to": status, "tier_at_time": ranked(env)["roles"][0]["tier"]}
    assert out["data"]["status"] == status and out["data"]["unchanged"] is False


def test_a_change_rebuilds_the_board_in_the_same_step(env):
    out = track(env, "--role", role_id(env), "--to", "applied")
    assert "board.html" in out["wrote"] and "feedback/tracker.jsonl" in out["wrote"]
    assert out["wrote"] == sorted(out["wrote"])
    assert "rebuilt" in out["next"]


def test_a_saved_status_whose_board_could_not_be_rebuilt_says_how_to_rebuild_it(env, monkeypatch):
    def refuse(folder):
        raise UserError("The scan is gone.")
    monkeypatch.setattr(output, "rank_folder", refuse)
    out = track(env, "--role", role_id(env), "--to", "applied")
    assert out["wrote"] == ["feedback/tracker.jsonl"]
    assert any("The status was saved, but the board was not rebuilt." in w for w in out["warnings"])
    assert out["next"] == "Run rank to rebuild the board."


def test_with_no_status_the_command_reads_the_history_and_writes_nothing(env):
    rid = role_id(env)
    track(env, "--role", rid, "--to", "saved")
    before = (env.folder / "feedback" / "tracker.jsonl").read_bytes()
    out = track(env, "--role", rid)
    assert out["wrote"] == []
    assert out["data"]["status"] == "saved"
    assert out["data"]["history"] == [
        {"set_to": "saved", "on": "2026-11-17", "by": "you", "reason": None}]
    assert (env.folder / "feedback" / "tracker.jsonl").read_bytes() == before


def test_a_role_with_no_status_reads_back_empty_and_creates_no_file(env):
    out = track(env, "--role", role_id(env))
    assert out["data"]["status"] is None and out["data"]["history"] == []
    assert not (env.folder / "feedback" / "tracker.jsonl").exists()


def test_reading_back_a_role_the_tool_does_not_know_is_refused_like_a_write(env):
    out = track(env, "--role", "greenhouse:acme-robotics:nope", ok=False)
    write = track(env, "--role", "greenhouse:acme-robotics:nope", "--to", "saved", ok=False)
    assert out["error"] == write["error"] and "does not know the role" in out["error"]
    assert not (env.folder / "feedback" / "tracker.jsonl").exists()


def test_every_result_carries_the_five_definitions_in_order(env):
    out = track(env, "--role", role_id(env))
    assert [d["status"] for d in out["data"]["definitions"]] == [
        "saved", "applied", "interviewing", "rejected", "archived"]
    assert out["data"]["definitions"][1]["meaning"] == "You submitted the application."


def test_the_ranked_file_says_which_roles_are_tracked(env):
    rid = role_id(env)
    assert all(r["tracked"] is None for r in ranked(env)["roles"])
    track(env, "--role", rid, "--to", "interviewing")
    by_id = {r["role_id"]: r["tracked"] for r in ranked(env)["roles"]}
    assert by_id[rid] == "interviewing"
    assert [v for k, v in by_id.items() if k != rid] == [None] * (len(by_id) - 1)


def test_a_status_the_tool_does_not_take_is_refused_by_the_command_line(env):
    code, out = cli_result(env.capsys, "track", "--role", role_id(env), "--to", "hired",
                           "--data-dir", str(env.folder))
    assert code == 2 and "invalid choice" in out["error"]
    assert not (env.folder / "feedback" / "tracker.jsonl").exists()


# --- every refusal and edge of the status file -------------------------------------------------

OPEN = "greenhouse:acme-robotics:101"
CLOSED = "greenhouse:acme-robotics:102"
PASTED = "pasted:-:abcdef012345"


@pytest.fixture
def world(tmp_path, monkeypatch):
    """A data folder with an open role, a closed role and a pasted role, and a frozen clock."""
    monkeypatch.setattr(clock, "now_utc", lambda: TODAY)
    record = roles_store.RoleRecord(OPEN, "greenhouse:acme-robotics", "Acme Robotics", "Role",
                                    None, "2026-11-10", "2026-11-17", "open")
    roles_store.save_roles(tmp_path, {
        OPEN: record, CLOSED: replace(record, role_id=CLOSED, status="closed", closed_on="2026-11-16")})
    posting = Posting.from_dict({**BASE_POSTING, "role_id": PASTED, "source": "pasted", "ats": None,
                                 "board_slug": None, "posting_id": "abcdef012345"})
    (tmp_path / "roles" / "pasted.jsonl").write_text(
        json.dumps({"pasted_on": "2026-11-12", "posting": posting.to_dict()}) + "\n", encoding="utf-8")
    return tmp_path


def file_bytes(folder) -> bytes | None:
    path = folder / "feedback" / "tracker.jsonl"
    return path.read_bytes() if path.exists() else None


def refused(folder, role, to, on=None) -> str:
    before = file_bytes(folder)
    with pytest.raises(UserError) as caught:
        tracker.set_status(folder, role, to, on)
    assert file_bytes(folder) == before
    return str(caught.value)


def test_a_word_outside_the_five_and_clear_is_refused_with_nothing_written(world):
    assert "must be one of" in refused(world, OPEN, "hired")
    assert file_bytes(world) is None


def test_an_empty_role_id_is_refused(env):
    out = track(env, "--role", "", "--to", "saved", ok=False)
    assert "does not know the role" in out["error"]
    assert not (env.folder / "feedback" / "tracker.jsonl").exists()


def test_a_role_in_neither_file_is_refused_and_the_message_points_to_pasting_the_link(env):
    out = track(env, "--role", "greenhouse:acme-robotics:nope", "--to", "saved", ok=False)
    assert "greenhouse:acme-robotics:nope" in out["error"]
    assert "Paste the posting's link with the scan skill" in out["error"]
    assert not (env.folder / "feedback" / "tracker.jsonl").exists()


def test_a_hostile_role_id_is_echoed_cleaned(env):
    out = track(env, "--role", "evil\u202e\nid\u2014x", "--to", "saved", ok=False)
    assert "\u202e" not in out["error"] and "\u2014" not in out["error"]
    assert "\n" not in out["error"] and "evil id-x" in out["error"]


def test_a_pasted_role_and_a_closed_role_are_both_accepted(world):
    assert tracker.set_status(world, PASTED, "saved", None)[1] is True
    assert tracker.set_status(world, CLOSED, "archived", None)[1] is True


def test_today_and_the_day_after_are_accepted_and_two_days_after_is_refused(world):
    assert tracker.set_status(world, OPEN, "applied", "2026-11-17")[0].on == "2026-11-17"
    assert tracker.set_status(world, OPEN, "interviewing", "2026-11-18")[0].on == "2026-11-18"
    assert "in the future" in refused(world, OPEN, "rejected", "2026-11-19")


@pytest.mark.parametrize("on", ["2026-02-30", "20261120", "2026-1-5", "yesterday", " 2026-11-10"])
def test_a_date_that_is_not_a_real_YYYY_MM_DD_is_refused(world, on):
    assert "YYYY-MM-DD" in refused(world, OPEN, "applied", on)


def test_with_no_date_the_line_is_dated_today(world):
    assert tracker.set_status(world, OPEN, "saved", None)[0].on == "2026-11-17"


def test_the_latest_write_decides_not_the_latest_date(world):
    tracker.set_status(world, OPEN, "applied", "2026-11-15")
    tracker.set_status(world, OPEN, "rejected", "2026-11-10")
    changes, _ = tracker.read_changes(world)
    assert tracker.status_of(changes, [OPEN]) == "rejected"


def test_two_changes_on_the_same_day_keep_file_order(world):
    tracker.set_status(world, OPEN, "applied", "2026-11-15")
    tracker.set_status(world, OPEN, "interviewing", "2026-11-15")
    changes, _ = tracker.read_changes(world)
    assert tracker.status_of(changes, [OPEN]) == "interviewing"


def test_the_same_status_and_date_writes_one_line_and_the_second_call_is_unchanged(env):
    rid = role_id(env)
    track(env, "--role", rid, "--to", "applied", "--on", "2026-11-15")
    out = track(env, "--role", rid, "--to", "applied", "--on", "2026-11-15")
    assert out["data"]["unchanged"] is True and out["wrote"] == []
    assert len(tracker_lines(env)) == 1


def test_the_same_status_with_a_new_date_is_written_as_a_correction(env):
    rid = role_id(env)
    track(env, "--role", rid, "--to", "applied", "--on", "2026-11-15")
    out = track(env, "--role", rid, "--to", "applied", "--on", "2026-11-14")
    assert out["data"]["unchanged"] is False
    assert [line["on"] for line in tracker_lines(env)] == ["2026-11-15", "2026-11-14"]


def test_a_clear_takes_the_status_off_and_empties_the_history(env):
    rid = role_id(env)
    track(env, "--role", rid, "--to", "applied")
    out = track(env, "--role", rid, "--to", "clear")
    assert out["data"]["status"] is None and out["data"]["history"] == []
    assert tracker_lines(env)[-1]["set_to"] is None


def test_a_second_clear_is_refused_with_nothing_written(env):
    rid = role_id(env)
    track(env, "--role", rid, "--to", "applied")
    track(env, "--role", rid, "--to", "clear")
    before = (env.folder / "feedback" / "tracker.jsonl").read_bytes()
    out = track(env, "--role", rid, "--to", "clear", ok=False)
    assert "no status to clear" in out["error"]
    assert (env.folder / "feedback" / "tracker.jsonl").read_bytes() == before


def test_a_clear_on_a_role_that_never_had_a_status_is_refused(world):
    assert "no status to clear" in refused(world, OPEN, "clear")
    assert file_bytes(world) is None


def test_a_new_write_keeps_a_damaged_line_exactly_and_the_result_warns_once(env):
    rid = role_id(env)
    track(env, "--role", rid, "--to", "saved")
    path = env.folder / "feedback" / "tracker.jsonl"
    damaged = b"\xff not json {"
    path.write_bytes(path.read_bytes() + damaged + b"\n" + b'{"role_id": "x"')  # a torn last line
    before = path.read_bytes()
    out = track(env, "--role", rid, "--to", "applied")
    after = path.read_bytes()
    assert after.startswith(before) and after[len(before):].startswith(b"\n{")
    assert damaged in after
    assert any("2 damaged line(s)" in w for w in out["warnings"])
    assert out["data"]["status"] == "applied"


@pytest.mark.parametrize("on", [5, ["2026-11-17"], None, "not a date", "2026-02-30"])
def test_a_line_whose_day_is_not_a_real_day_is_damaged_and_rank_and_track_still_run(env, on):
    first, second = role_id(env, 0), role_id(env, 1)
    track(env, "--role", first, "--to", "applied")
    path = env.folder / "feedback" / "tracker.jsonl"
    path.write_bytes(path.read_bytes().replace(b'"on": "2026-11-17"', b'"on": ' + json.dumps(on).encode()))
    bad = path.read_bytes()
    assert b'"on": ' + json.dumps(on).encode() in bad
    assert run_cli(env, "rank")["ok"] is True
    out = track(env, "--role", second, "--to", "saved")
    assert any("1 damaged line(s)" in w for w in out["warnings"])
    assert path.read_bytes().startswith(bad)  # the damaged line is still there, byte for byte
    assert out["data"]["status"] == "saved"
    assert track(env, "--role", first)["data"]["status"] is None  # a damaged line is no status


def test_blank_lines_are_skipped_without_a_warning(world):
    path = world / "feedback" / "tracker.jsonl"
    path.parent.mkdir(parents=True)
    path.write_bytes(b"\n  \n")
    assert tracker.read_changes(world) == ([], 0)


@pytest.mark.skipif(sys.platform == "win32", reason=(
    "An append on Windows is not atomic across processes, the limit tracker.py states."))
def test_twenty_appends_at_once_all_land_whole_and_earlier_bytes_are_unchanged(world):
    tracker.set_status(world, OPEN, "saved", None)
    before = file_bytes(world)
    barrier = threading.Barrier(20)
    big = [tracker.Change(f"greenhouse:acme-robotics:{n}", "saved", "2026-11-17", "tool",
                          "posting_closed", None) for n in range(100, 400)]  # well over 8 KiB
    batches = [big if n == 7 else [tracker.Change(f"greenhouse:acme-robotics:{n}", "applied",
                                                  "2026-11-17", "you", None, "A")]
               for n in range(20)]

    def write(batch):
        barrier.wait()
        tracker.append_changes(world, batch)

    threads = [threading.Thread(target=write, args=(batch,)) for batch in batches]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()
    after = file_bytes(world)
    assert after.startswith(before)
    changes, damaged = tracker.read_changes(world)
    assert damaged == 0 and len(changes) == 1 + len(big) + 19
    assert sum(len(batch) for batch in batches) == len(changes) - 1


def test_history_after_a_clear_is_newest_first_and_a_correction_replaces_its_run(world):
    for to, on in (("saved", "2026-11-10"), ("applied", "2026-11-11"), ("clear", "2026-11-12"),
                   ("saved", "2026-11-13"), ("applied", "2026-11-14"), ("applied", "2026-11-13")):
        tracker.set_status(world, OPEN, to, on)
    changes, _ = tracker.read_changes(world)
    assert [(c.set_to, c.on) for c in tracker.history(changes, [OPEN])] == [
        ("applied", "2026-11-13"), ("saved", "2026-11-13")]


# --- a status over a role's chain, and the tool's own lines at scan time -----------------------

DAY = "2026-11-18"


def rec(role_id, *, company="Acme", title="Analyst", status="open", repost_of=None):
    return roles_store.RoleRecord(role_id, "greenhouse:acme", company, title, None, "2026-11-10",
                                  "2026-11-17", status, "2026-11-17" if status == "closed" else None,
                                  repost_of=repost_of)


def by(role_id, set_to, on="2026-11-12", who="you", reason=None):
    return tracker.Change(role_id, set_to, on, who, reason, None)


def book(*records):
    return {r.role_id: r for r in records}


def put(folder, *changes):
    tracker.append_changes(folder, list(changes))


@pytest.mark.parametrize("status", ["saved", "applied", "interviewing"])
def test_a_repost_carries_the_status_of_the_role_it_repeats(status):
    roles = book(rec("a"), rec("b", repost_of="a"))
    held = tracker.standing([by("a", status)], roles, ["b"])
    assert (held.status, held.carried, held.change.role_id) == (status, True, "a")
    assert tracker.standing([by("a", status)], roles, ["a"]).carried is False


def test_a_repost_of_a_rejected_role_has_no_status_and_keeps_the_change():
    held = tracker.standing([by("a", "rejected")], book(rec("a"), rec("b", repost_of="a")), ["b"])
    assert held.status is None and held.change.set_to == "rejected" and held.carried is True


def test_a_repost_of_an_archived_role_stays_archived():
    held = tracker.standing([by("a", "archived")], book(rec("a"), rec("b", repost_of="a")), ["b"])
    assert (held.status, held.carried) == ("archived", True)


def test_a_repost_with_no_earlier_status_or_a_clear_last_has_no_status_and_is_not_carried():
    roles = book(rec("a"), rec("b", repost_of="a"))
    for changes in ([], [by("a", "applied"), by("a", None)]):
        held = tracker.standing(changes, roles, ["b"])
        assert (held.status, held.carried) == (None, False)


def test_the_last_change_in_a_chain_decides_in_file_order():
    roles = book(rec("a"), rec("b", repost_of="a"), rec("c", repost_of="b"))
    assert tracker.standing([by("a", "applied")], roles, ["c"]).status == "applied"
    held = tracker.standing([by("a", "applied"), by("c", "rejected")], roles, ["c"])
    assert (held.status, held.carried) == ("rejected", False)
    # a change on an earlier role written later still decides, whatever the dates say
    assert tracker.standing([by("c", "saved", "2026-11-20"), by("a", "applied", "2026-11-01")],
                            roles, ["c"]).status == "applied"


def test_a_chain_that_loops_or_points_at_a_missing_role_ends():
    roles = book(rec("a", repost_of="b"), rec("b", repost_of="a"), rec("c", repost_of="gone"))
    assert tracker.chain("a", roles) == ["a", "b"]
    assert tracker.chain("c", roles) == ["c", "gone"]


def test_the_tool_archives_a_saved_role_that_closed_and_nothing_else(tmp_path):
    roles = book(*(rec(i, status="closed", title=i) for i in "sparn"))
    put(tmp_path, by("s", "saved"), by("p", "applied"), by("r", "rejected"), by("a", "archived"))
    written = tracker.follow_scan(tmp_path, roles, DAY, list("sparn"), [], [])
    assert written == [by("s", "archived", DAY, "tool", "posting_closed")]
    assert tracker.read_changes(tmp_path)[0][-1] == written[0]


def test_a_status_set_on_one_posting_reads_on_another_posting_of_the_same_job():
    roles = book(rec("a", status="closed"), rec("b"), rec("c", title="Analyst II"),
                 rec("d", company="ACME", title="analyst"))
    held = tracker.standing([by("a", "saved")], roles, ["b"])
    assert (held.status, held.carried, held.change.role_id) == ("saved", True, "a")
    assert tracker.standing([by("a", "saved")], roles, ["a"]).carried is False
    assert tracker.standing([by("a", "saved")], roles, ["c"]).status is None
    assert tracker.standing([by("a", "saved")], roles, ["d"]).status == "saved"
    for changes, ids in (([by("a", "saved"), by("a", None)], ["b"]),
                         ([by("a", "saved"), by("b", None)], ["a"])):
        held = tracker.standing(changes, roles, ids)  # a clear on any posting takes the status off
        assert (held.status, held.carried) == (None, False)
    assert tracker.standing([], roles, ["b"]).status is None
    assert tracker.standing([by("gone", "saved")], roles, ["b"]).status is None  # no record, no card


def test_one_job_reads_one_status_from_any_of_its_postings_before_and_after_one_closes():
    changes = [by("a", "applied")]
    roles = book(rec("a"), rec("b"))
    assert [tracker.standing(changes, roles, ids).status for ids in (["a", "b"], ["a"], ["b"])] == ["applied"] * 3
    roles = book(rec("a", status="closed"), rec("b"))
    assert tracker.standing(changes, roles, ["b"]).status == "applied"


def test_the_last_line_in_file_order_over_every_posting_of_a_job_decides():
    roles = book(rec("a"), rec("b"))
    held = tracker.standing([by("b", "applied", "2026-11-01"), by("a", "rejected", "2026-10-01")], roles, ["a"])
    assert (held.status, held.carried) == ("rejected", False)


def test_a_saved_job_is_archived_when_its_last_open_posting_closes_whichever_posting_holds_the_status(tmp_path):
    put(tmp_path, by("a", "saved"))
    roles = book(rec("a", status="closed"), rec("b", status="closed"))
    assert tracker.follow_scan(tmp_path, roles, DAY, ["b"], [], []) == [by("b", "archived", DAY, "tool", "posting_closed")]
    other = tmp_path / "other"
    put(other, by("a", "saved"))
    assert tracker.follow_scan(other, book(rec("a", status="closed"), rec("b")), DAY, ["a"], [], []) == []


def test_two_postings_of_one_job_that_close_together_write_one_archive_line(tmp_path):
    put(tmp_path, by("a", "saved"))
    roles = book(rec("a", status="closed"), rec("b", status="closed"))
    assert len(tracker.follow_scan(tmp_path, roles, DAY, ["a", "b"], [], [])) == 1


def test_a_scan_with_nothing_to_do_creates_no_tracker_file(tmp_path):
    assert tracker.follow_scan(tmp_path, book(rec("a", status="closed")), DAY, ["a"], [], []) == []
    assert not (tmp_path / "feedback" / "tracker.jsonl").exists()


def test_the_tool_restores_only_its_own_archive(tmp_path):
    roles = book(rec("a"), rec("b", title="Planner"))
    put(tmp_path, by("a", "saved"), by("a", "archived", DAY, "tool", "posting_closed"),
        by("b", "saved"), by("b", "archived"))
    written = tracker.follow_scan(tmp_path, roles, DAY, [], ["a", "b"], [])
    assert written == [by("a", "saved", DAY, "tool", "open_again")]


def test_two_postings_of_one_job_that_open_again_together_restore_it_once(tmp_path):
    roles = book(rec("a"), rec("b"))
    put(tmp_path, by("a", "saved"), by("a", "archived", "2026-11-14", "tool", "posting_closed"))
    assert tracker.follow_scan(tmp_path, roles, DAY, [], ["a", "b"], []) == [by("a", "saved", DAY, "tool", "open_again")]


def test_a_repost_of_a_role_the_tool_archived_is_restored_on_the_repost(tmp_path):
    roles = book(rec("a", status="closed"), rec("b", repost_of="a"))
    put(tmp_path, by("a", "saved"), by("a", "archived", "2026-11-14", "tool", "posting_closed"))
    written = tracker.follow_scan(tmp_path, roles, DAY, [], [], ["b"])
    assert written == [by("b", "saved", DAY, "tool", "open_again")]
    assert tracker.standing(tracker.read_changes(tmp_path)[0], roles, ["b"]).status == "saved"


def test_a_second_run_for_the_same_scan_writes_nothing(tmp_path):
    roles = book(rec("a", status="closed"))
    put(tmp_path, by("a", "saved"))
    assert len(tracker.follow_scan(tmp_path, roles, DAY, ["a"], [], [])) == 1
    before = file_bytes(tmp_path)
    assert tracker.follow_scan(tmp_path, roles, DAY, ["a"], [], []) == []
    assert file_bytes(tmp_path) == before


def test_a_change_by_the_user_after_a_tool_archive_decides_and_is_never_restored(tmp_path):
    roles = book(rec("a"))
    put(tmp_path, by("a", "saved"), by("a", "archived", DAY, "tool", "posting_closed"),
        by("a", "archived"))
    assert tracker.follow_scan(tmp_path, roles, DAY, [], ["a"], []) == []
    assert tracker.standing(tracker.read_changes(tmp_path)[0], roles, ["a"]).status == "archived"


def retitled_job():
    """z was posted as "Old Analyst" and repeated as b2 "Analyst"; b1 "Analyst" is posted now."""
    return book(rec("z", title="Old Analyst", status="closed"), rec("b2", status="closed", repost_of="z"), rec("b1"))


def test_a_status_set_on_a_posting_before_it_was_retitled_reads_on_the_open_posting_of_the_same_job():
    held = tracker.standing([by("z", "applied")], retitled_job(), ["b1"])
    assert (held.status, held.change.role_id) == ("applied", "z")


def test_a_job_is_the_same_set_of_postings_from_the_old_posting_and_from_its_retitled_repost():
    roles = book(rec("z", title="Old Analyst", status="closed"), rec("b", title="New Analyst", repost_of="z"),
                 rec("other", title="Planner"))
    assert set(tracker.job_ids(roles, ["z"])) == set(tracker.job_ids(roles, ["b"])) == {"z", "b"}
    assert tracker.job_ids(roles, ["b"])[0] == "b" and tracker.job_ids(roles, ["other"]) == ["other"]
    assert tracker.job_ids(roles, ["pasted"]) == ["pasted"]  # no stored record: a job of its own
    assert set(tracker.job_ids(retitled_job(), ["b1"])) == {"z", "b2", "b1"}


def test_a_saved_role_whose_retitled_repost_is_open_is_not_archived(tmp_path):
    roles = book(rec("z", title="Old Analyst", status="closed"), rec("b", title="New Analyst", repost_of="z"))
    put(tmp_path, by("z", "saved"))
    assert tracker.follow_scan(tmp_path, roles, DAY, ["z"], [], []) == []


def test_a_line_nested_too_deep_to_read_is_damaged_and_the_lines_around_it_are_read(tmp_path):
    put(tmp_path, by("a", "saved"))
    path = tmp_path / "feedback" / "tracker.jsonl"
    path.write_bytes(path.read_bytes() + b"[" * 200_000 + b"\n")
    put(tmp_path, by("b", "applied"))
    found, damaged = tracker.read_changes(tmp_path)
    assert [c.role_id for c in found] == ["a", "b"] and damaged == 1


def test_a_status_set_while_the_newest_ranked_file_is_nested_too_deep_is_written_without_a_tier(world):
    ranked = world / "ranked"
    ranked.mkdir()
    (ranked / "ranked-2026-11-17.json").write_text("[" * 200_000, encoding="utf-8")
    change, written = tracker.set_status(world, OPEN, "saved", None)
    assert written and change.tier_at_time is None


@pytest.mark.parametrize("extra", [{}, {"tier": None}, {"tier": 3}, {"tier": "D"}])
def test_a_status_set_on_a_ranked_role_with_no_tier_is_written_without_a_tier(world, extra):
    ranked = world / "ranked"
    ranked.mkdir()
    (ranked / "ranked-2026-11-17.json").write_text(
        json.dumps({"criteria_version": "1", "roles": [{"role_id": OPEN, "score": 70, **extra}]}),
        encoding="utf-8")
    change, written = tracker.set_status(world, OPEN, "saved", None)
    assert written and change.tier_at_time is None
    assert tracker.read_changes(world)[0][-1].tier_at_time is None
    assert '"tier_at_time":null' in (world / "feedback" / "tracker.jsonl").read_text(encoding="utf-8").replace(" ", "")


def test_a_line_whose_tier_is_not_text_is_damaged_and_the_scan_follows_on_without_it(tmp_path):
    put(tmp_path, by("a", "saved"))
    path = tmp_path / "feedback" / "tracker.jsonl"
    path.write_bytes(path.read_bytes() + (
        b'{"role_id":"x","set_to":"archived","on":"2026-11-01","by":"tool",'
        b'"reason":"posting_closed","tier_at_time":[1]}\n'))
    found, damaged = tracker.read_changes(tmp_path)
    assert [c.role_id for c in found] == ["a"] and damaged == 1
    assert tracker.follow_scan(tmp_path, book(rec("x")), DAY, [], ["x"], []) == []
