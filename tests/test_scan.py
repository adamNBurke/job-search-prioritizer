"""Scan hardening: dedupe, closed and reopened roles, failed boards, parallel hosts, re-runs.

Purpose: prove the scan never shows a duplicate, never keeps a closed role in the rankable set,
never punishes a board that was briefly unreachable, and repeats exactly inside the cache window.
Logic: a scripted web transport serves small invented board payloads by slug, records every call
with its host and thread, and can sleep a seeded random time so thread completion order is
shuffled. A mutable clock moves the scan date between runs. fetch.MIN_INTERVAL_SECONDS is set to
zero so per-host pacing never waits in a test. No socket is opened.
Guardrails: payloads hold fictional data only (Acme Robotics, example.com). Each test builds its
own data folder under tmp_path, so tests never share state.
QA checklist: a new scan behavior gets a named test here; the funnel identity is asserted on every
scan that has a title-gate drop or a merge.
"""

from __future__ import annotations

import ast
import itertools
import json
import os
import random
import re
import shutil
import subprocess
import sys
import threading
import time
from datetime import datetime, timezone
from pathlib import Path
from urllib.parse import urlsplit

import pytest
from helpers import TRACER, board

from jobsearch import cli, clock, directory, errors, fetch, roles_store, scan, summaries, tracker
from jobsearch.directory import BoardEntry
from jobsearch.fetch import TransportError, TransportResponse

ROOT = Path(__file__).resolve().parent.parent
DAY1 = datetime(2026, 11, 17, 12, 0, 0, tzinfo=timezone.utc)
DAY2 = datetime(2026, 11, 18, 12, 0, 0, tzinfo=timezone.utc)
DAY3 = datetime(2026, 11, 19, 12, 0, 0, tzinfo=timezone.utc)


# ------------------------------------------------------------------------------ payloads


def gh(*jobs: tuple[int, str, str]) -> dict:
    return {"jobs": [
        {"id": i, "title": title, "absolute_url": f"https://job-boards.example.com/{i}",
         "location": {"name": place}, "content": "", "company_name": "Acme Robotics",
         "first_published": "2026-11-01T09:00:00-05:00"}
        for i, title, place in jobs], "meta": {"total": len(jobs)}}


def lever_list(*jobs: tuple[str, str, str]) -> list:
    return [{"id": i, "text": title, "applyUrl": f"https://jobs.example.com/{i}/apply",
             "hostedUrl": f"https://jobs.example.com/{i}", "workplaceType": "remote",
             "categories": {"location": place, "allLocations": [place]},
             "createdAt": 1788199000001, "descriptionPlain": ""}
            for i, title, place in jobs]


def ashby_jobs(*jobs: tuple[str, str, str]) -> dict:
    return {"apiVersion": "1", "jobs": [
        {"id": i, "title": title, "applyUrl": f"https://jobs.example.com/{i}/application",
         "jobUrl": f"https://jobs.example.com/{i}", "location": place, "secondaryLocations": [],
         "workplaceType": "Remote", "isListed": True, "isRemote": True, "team": "Platform",
         "publishedAt": "2026-11-01T09:00:00.000+00:00", "descriptionPlain": "",
         "compensation": {"compensationTiers": []}}
        for i, title, place in jobs]}


class Web:
    """Serves a payload per board slug; records (host, slug, thread) for every call."""

    def __init__(self, routes: dict[str, object], seed: int | None = None,
                 meet: int = 0) -> None:
        self.routes = routes
        self.calls: list[tuple[str, str, int]] = []
        self.rng = random.Random(seed) if seed is not None else None
        self._lock = threading.Lock()
        # With meet=N the first call to each host waits until N hosts are calling at once, so a
        # sequential scan times out (BrokenBarrierError) instead of passing by luck of timing.
        self._barrier = threading.Barrier(meet, timeout=10) if meet else None
        self._arrived: set[str] = set()

    def __call__(self, url, headers, clock=None):
        parts = urlsplit(url)
        slug = next(p for p in parts.path.split("/") if p in self.routes)
        if self._barrier is not None:
            with self._lock:
                first = parts.hostname not in self._arrived
                self._arrived.add(parts.hostname)
            if first:
                self._barrier.wait()
        if self.rng is not None:
            with self._lock:
                pause = self.rng.random() * 0.03
            time.sleep(pause)
        with self._lock:
            self.calls.append((parts.hostname, slug, threading.get_ident()))
        route = self.routes[slug]
        if isinstance(route, Exception):
            raise route
        if isinstance(route, int):
            return TransportResponse(route, {"content-type": "application/json"},
                                     b'{"status":404}')
        return TransportResponse(200, {"content-type": "application/json"},
                                 json.dumps(route).encode("utf-8"))


def family(fid: str, term: str, rung: int = 2) -> dict:
    return {"id": fid, "label": term, "rung": rung, "terms": [term], "regex": [],
            "origin": "stated"}


class Env:
    def __init__(self, tmp_path, monkeypatch, capsys, entries, terms=("data analyst",)):
        self.tmp_path, self.monkeypatch, self.capsys = tmp_path, monkeypatch, capsys
        self.directory_file = tmp_path / "boards.json"
        self.set_entries(entries)
        monkeypatch.setattr(directory, "DIRECTORY_PATH", self.directory_file)
        self.now = DAY1
        monkeypatch.setattr(clock, "now_utc", lambda: self.now)
        self.folder = tmp_path / "ws"
        assert cli.main(["init", "--data-dir", str(self.folder)]) == 0
        capsys.readouterr()
        (self.folder / "config").mkdir()
        self.set_terms(terms)

    def set_entries(self, entries: list[dict]) -> None:
        self.directory_file.write_text(json.dumps(
            {"schema_version": 2, "generated_on": "2026-11-17", "entries": entries}),
            encoding="utf-8")

    def set_terms(self, terms) -> None:
        data = json.loads(TRACER.read_text(encoding="utf-8"))
        data["title"]["families"] = [family(f"tf-{n}", t) for n, t in enumerate(terms)]
        self.criteria = data
        (self.folder / "config" / "criteria.json").write_text(json.dumps(data), encoding="utf-8")

    def scan(self, web: Web, *, day=None, refresh: bool = True):
        if day is not None:
            self.now = day
        return scan.run_scan(self.folder, self.criteria, refresh=refresh, transport=web)

    def meta(self, date: str) -> dict:
        path = self.folder / "scans" / date / "scan-meta.json"
        return json.loads(path.read_text(encoding="utf-8"))

    def roles(self) -> dict:
        return roles_store.load_roles(self.folder)

    def read(self, rel: str) -> bytes:
        return (self.folder / rel).read_bytes()

    def cli(self, *argv: str) -> dict:
        code = cli.main([*argv, "--data-dir", str(self.folder)])
        out = json.loads(self.capsys.readouterr().out)
        assert code == (0 if out["ok"] else 1), out
        return out


@pytest.fixture
def make_env(tmp_path, monkeypatch, capsys):
    def build(entries, **kwargs):
        return Env(tmp_path, monkeypatch, capsys, entries, **kwargs)
    return build


ACME = "greenhouse:acme-robotics:"


def ids(postings_text: bytes) -> list[str]:
    return [json.loads(line)["role_id"] for line in postings_text.decode("utf-8").splitlines()]


def test_a_scan_stores_the_roles_an_earlier_ranked_scan_of_the_date_found(make_env):
    env = make_env([board("greenhouse", "acme-robotics")])
    web = Web({"acme-robotics": gh((101, "Data Analyst", "Austin, TX"))})
    env.scan(web)
    assert env.meta("2026-11-17")["seen_today"] is None
    env.scan(web)  # no rank between the two scans, so the first showed the user nothing
    assert env.meta("2026-11-17")["seen_today"] is None
    ranked = env.folder / "ranked"
    ranked.mkdir(exist_ok=True)
    (ranked / "ranked-2026-11-17.json").write_text("{}", encoding="utf-8")
    env.monkeypatch.setattr(fetch, "_default_transport", Web({"acme-robotics": gh(
        (101, "Data Analyst", "Austin, TX"), (102, "Data Analyst II", "Austin, TX"))}))
    result = env.cli("scan", "--refresh")
    meta = env.meta("2026-11-17")
    assert meta["seen_today"] == [ACME + "101"]
    assert [r["role_id"] for r in meta["new_roles"]] == [ACME + "102"]
    assert result["counts"]["new_roles"] == 1
    env.scan(web, day=DAY2)
    assert env.meta("2026-11-18")["seen_today"] is None


def test_the_stored_seen_list_holds_only_roles_first_seen_on_the_scan_date(make_env):
    env = make_env([board("greenhouse", "acme-robotics")])
    one = gh((101, "Data Analyst", "Austin, TX"))
    two = gh((101, "Data Analyst", "Austin, TX"), (102, "Data Analyst II", "Austin, TX"))
    env.scan(Web({"acme-robotics": one}), day=datetime(2026, 11, 16, 12, tzinfo=timezone.utc))
    env.scan(Web({"acme-robotics": two}), day=DAY1)
    ranked = env.folder / "ranked"
    ranked.mkdir(exist_ok=True)
    (ranked / "ranked-2026-11-17.json").write_text("{}", encoding="utf-8")
    env.scan(Web({"acme-robotics": two}))
    assert env.meta("2026-11-17")["seen_today"] == [ACME + "102"]


# ------------------------------------------------------------------------------- dedupe


def test_duplicates_merge_to_the_lowest_role_id_and_the_senior_title_stays(make_env):
    env = make_env([board("greenhouse", "acme-robotics")])
    web = Web({"acme-robotics": gh(
        (101, "Data Analyst", "New York, NY"), (102, "data   ANALYST ", "New York, NY"),
        (103, "Senior Data Analyst", "New York, NY"), (104, "Technical Writer", "New York, NY"))})
    outcome = env.scan(web)
    assert ids(env.read("scans/2026-11-17/postings.jsonl")) == [ACME + "101", ACME + "103"]
    assert outcome.duplicates_merged == 1
    roles = env.roles()
    assert roles[ACME + "101"].duplicates == [ACME + "102"]
    assert roles[ACME + "101"].dedupe_key
    assert ACME + "102" not in roles


APPLIED_CARD = '<p class="status"><span class="st st-applied">Applied</span> on 2026-11-17.</p>'


def tracked_then_duplicated(make_env, tracked: int, other: int):
    """Scan one role, track it as applied, then scan a day later with a duplicate listed too."""
    env = repost_env(make_env)
    env.scan(one_role(tracked))
    env.cli("rank")
    env.cli("track", "--role", ACME + str(tracked), "--to", "applied")
    env.scan(Web({"acme-robotics": gh((other, "Data Analyst", "Austin, TX"),
                                      (tracked, "Data Analyst", "Austin, TX"))}), day=DAY2)
    env.cli("rank")
    return env


def test_a_duplicate_with_a_lower_id_folds_into_the_role_that_holds_a_status(make_env):
    env = tracked_then_duplicated(make_env, tracked=5, other=3)
    roles = env.roles()
    assert list(roles) == [ACME + "5"] and roles[ACME + "5"].duplicates == [ACME + "3"]
    assert ids(env.read("scans/2026-11-18/postings.jsonl")) == [ACME + "5"]
    changes, _ = tracker.read_changes(env.folder)
    assert tracker.standing(changes, roles, [ACME + "5"]).status == "applied"
    assert env.cli("track", "--role", ACME + "5")["data"]["status"] == "applied"
    assert APPLIED_CARD in env.read("board.html").decode("utf-8")


def test_a_duplicate_with_a_higher_id_still_folds_into_the_role_that_holds_a_status(make_env):
    env = tracked_then_duplicated(make_env, tracked=3, other=5)
    roles = env.roles()
    assert list(roles) == [ACME + "3"] and roles[ACME + "3"].duplicates == [ACME + "5"]
    changes, _ = tracker.read_changes(env.folder)
    assert tracker.standing(changes, roles, [ACME + "3"]).status == "applied"
    assert APPLIED_CARD in env.read("board.html").decode("utf-8")


def test_a_lone_surrogate_in_a_posting_title_does_not_end_the_scan(make_env):
    env = make_env([board("greenhouse", "acme-robotics")])
    web = Web({"acme-robotics": gh((101, "Data Analyst \ud83d", "New York, NY"))})
    env.scan(web)
    row = json.loads(env.read("scans/2026-11-17/postings.jsonl").decode("utf-8"))
    assert row["title"] == "Data Analyst \ufffd"


def test_funnel_identity_holds_in_scan_meta_and_in_the_rank_input(make_env):
    env = make_env([board("greenhouse", "acme-robotics"), board("lever", "acme-lever")])
    both = {"acme-robotics": gh(
        (101, "Data Analyst", "Austin, TX"), (102, "data analyst", "Austin, TX"),
        (103, "Technical Writer", "Austin, TX")),
        "acme-lever": lever_list(("l-1", "Data Analyst", "Remote"))}
    env.scan(Web(both))
    meta = env.meta("2026-11-17")
    totals = meta["totals"]
    assert totals["duplicates_merged"] == 1 and totals["title_gate_dropped"] == 1
    assert totals["carried"] == 0
    assert totals["fetched"] == (totals["title_gate_dropped"] + totals["duplicates_merged"]
                                 + totals["kept"])
    kept_lines = env.read("scans/2026-11-17/postings.jsonl").decode("utf-8").splitlines()
    assert totals["kept"] == len(kept_lines)
    assert sum(b["kept"] for b in meta["boards"]) == len(kept_lines)
    rank_input = roles_store.load_rankable(env.folder)
    assert rank_input.duplicates_merged == 1 and rank_input.carried_total == 0
    assert rank_input.fetched_total == (rank_input.title_gate_dropped
                                        + rank_input.duplicates_merged + len(rank_input.facts))
    # The next day the first board does not answer: its kept posting is carried, the identity
    # gains the carried count, and postings.jsonl holds kept plus carried lines.
    env.scan(Web({**both, "acme-robotics": TransportError("offline")}), day=DAY2)
    meta = env.meta("2026-11-18")
    totals = meta["totals"]
    assert (totals["fetched"], totals["kept"], totals["carried"]) == (1, 1, 1)
    assert totals["fetched"] == (totals["title_gate_dropped"] + totals["duplicates_merged"]
                                 + totals["kept"])
    assert len(env.read("scans/2026-11-18/postings.jsonl").decode("utf-8").splitlines()) == 2
    rank_input = roles_store.load_rankable(env.folder)
    assert rank_input.carried_total == 1
    assert rank_input.fetched_total + rank_input.carried_total == (
        rank_input.title_gate_dropped + rank_input.duplicates_merged + len(rank_input.facts))


def test_same_title_in_different_locations_is_not_a_duplicate(make_env):
    env = make_env([board("greenhouse", "acme-robotics")])
    web = Web({"acme-robotics": gh((101, "Data Analyst", "Austin, TX"),
                                   (102, "Data Analyst", "Boston, MA"))})
    assert env.scan(web).duplicates_merged == 0


def test_dedupe_key_and_title_normalization():
    from jobsearch import dedupe
    from jobsearch.models import Posting

    assert dedupe.dedupe_title("  Data   Analyst, II ") == "data analyst ii"
    assert dedupe.dedupe_title("Data Analyst") == dedupe.dedupe_title("DATA ANALYST")
    assert dedupe.dedupe_title("Senior Data Analyst") != dedupe.dedupe_title("Data Analyst")

    def posting(title: str, places: list[str], company: str = "Acme Robotics") -> Posting:
        return Posting.from_dict({
            "schema_version": 1, "role_id": "greenhouse:a:1", "source": "ats",
            "ats": "greenhouse", "board_slug": "a", "posting_id": "1", "company": company,
            "title": title, "team": None, "locations": places, "work_mode_text": None,
            "work_mode": "unknown", "posted": None, "url_apply": "https://x.example.com",
            "url_posting": None, "description_text": "", "comp_min": None, "comp_max": None,
            "comp_currency": None, "comp_interval": None, "comp_source": None,
            "fetched_at": "2026-11-17T12:00:00Z"})

    one = dedupe.dedupe_key(posting("Data Analyst", ["Boston, MA", "Austin, TX"]))
    two = dedupe.dedupe_key(posting("data analyst", [" austin, tx", "BOSTON, MA"], "ACME robotics"))
    assert one == two
    assert one != dedupe.dedupe_key(posting("Data Analyst", ["Austin, TX"]))


@pytest.mark.parametrize("order", list(itertools.permutations(
    ["jobsearch.dedupe", "jobsearch.scan", "jobsearch.roles_store"])))
def test_modules_import_in_every_order_without_a_cycle(order):
    code = "; ".join(f"import {name}" for name in order)
    env = {**os.environ, "PYTHONPATH": str(ROOT / "src")}
    done = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True,
                          encoding="utf-8", env=env, cwd=ROOT, check=False)
    assert done.returncode == 0, done.stderr


def test_dedupe_module_imports_neither_scan_nor_roles_store():
    source = (ROOT / "src" / "jobsearch" / "dedupe.py").read_text(encoding="utf-8")
    imported: set[str] = set()
    for node in ast.walk(ast.parse(source)):
        if isinstance(node, ast.Import):
            imported |= {a.name for a in node.names}
        elif isinstance(node, ast.ImportFrom):
            imported.add(node.module or "")
            imported |= {f"{node.module}.{a.name}" for a in node.names}
    assert not {n for n in imported if n.endswith(("scan", "roles_store"))}


# --------------------------------------------------------------------- closed and reopened


def two_roles() -> Web:
    return Web({"acme-robotics": gh((1, "Data Analyst", "Austin, TX"),
                                    (2, "Data Analyst II", "Austin, TX"))})


def test_a_role_gone_on_the_next_scan_is_closed_and_listed(make_env):
    env = make_env([board("greenhouse", "acme-robotics")])
    env.scan(two_roles())
    outcome = env.scan(Web({"acme-robotics": gh((1, "Data Analyst", "Austin, TX"))}), day=DAY2)
    closed = env.roles()[ACME + "2"]
    assert (closed.status, closed.closed_on, closed.last_seen) == (
        "closed", "2026-11-18", "2026-11-17")
    assert [r["role_id"] for r in env.meta("2026-11-18")["closed_roles"]] == [ACME + "2"]
    assert [r["role_id"] for r in outcome.closed_roles] == [ACME + "2"]
    rankable = roles_store.load_rankable(env.folder)
    assert [f.posting.role_id for f in rankable.facts] == [ACME + "1"]


def test_a_closed_role_that_returns_reopens_with_its_first_seen_kept(make_env):
    env = make_env([board("greenhouse", "acme-robotics")])
    env.scan(two_roles())
    env.scan(Web({"acme-robotics": gh((1, "Data Analyst", "Austin, TX"))}), day=DAY2)
    env.scan(two_roles(), day=DAY3)
    role = env.roles()[ACME + "2"]
    assert (role.status, role.first_seen, role.closed_on) == ("open", "2026-11-17", None)
    assert role.last_seen == "2026-11-19"
    meta = env.meta("2026-11-19")
    assert [r["role_id"] for r in meta["reopened_roles"]] == [ACME + "2"]
    assert meta["closed_roles"] == []


def test_a_board_that_failed_keeps_its_roles_open_and_the_user_is_told(make_env):
    env = make_env([board("greenhouse", "acme-robotics"), board("lever", "acme-lever")])
    both = {"acme-robotics": gh((1, "Data Analyst", "Austin, TX")),
            "acme-lever": lever_list(("l-1", "Data Analyst", "Remote"))}
    env.scan(Web(both))
    down = Web({**both, "acme-lever": TransportError("offline")})
    outcome = env.scan(down, day=DAY2)
    assert {r.status for r in env.roles().values()} == {"open"}
    lever_meta = next(b for b in env.meta("2026-11-18")["boards"] if b["slug"] == "acme-lever")
    assert lever_meta["status"] == "failed" and lever_meta["error"]
    assert env.meta("2026-11-18")["closed_roles"] == []
    assert any("acme-lever" in w or "Acme Robotics" in w for w in outcome.warnings)


def down_after_day_one(make_env, terms=("data analyst",)):
    """Scan two boards on day 1; return the env and the routes with acme-robotics unreachable."""
    env = make_env([board("greenhouse", "acme-robotics"), board("lever", "acme-lever")],
                   terms=terms)
    both = {"acme-robotics": gh((1, "Data Analyst", "Austin, TX")),
            "acme-lever": lever_list(("l-1", "Data Analyst", "Remote"))}
    env.scan(Web(both))
    return env, both, {**both, "acme-robotics": TransportError("offline")}


def test_a_board_that_failed_keeps_its_last_read_roles_in_the_ranked_list(make_env):
    env, _both, down = down_after_day_one(make_env)
    env.scan(Web(down), day=DAY2)
    meta = env.meta("2026-11-18")
    robotics = next(b for b in meta["boards"] if b["slug"] == "acme-robotics")
    assert (robotics["status"], robotics["carried"], robotics["kept"]) == ("failed", 1, 0)
    assert meta["totals"]["carried"] == 1 and meta["closed_roles"] == []
    assert ids(env.read("scans/2026-11-18/postings.jsonl")) == [ACME + "1", "lever:acme-lever:l-1"]
    assert {r.status for r in env.roles().values()} == {"open"}
    facts = {f.posting.role_id for f in roles_store.load_rankable(env.folder).facts}
    assert facts == {ACME + "1", "lever:acme-lever:l-1"}
    env.cli("rank")
    assert json.loads(env.read("ranked/ranked-2026-11-18.json"))["funnel"]["carried"] == 1


def test_deleting_the_cache_changes_no_carried_role(make_env):
    env, _both, down = down_after_day_one(make_env)
    shutil.rmtree(env.folder / "cache" / "http")
    env.scan(Web(down), day=DAY2)
    assert ids(env.read("scans/2026-11-18/postings.jsonl")) == [ACME + "1", "lever:acme-lever:l-1"]
    assert {r.status for r in env.roles().values()} == {"open"}


def test_with_the_earlier_scans_gone_a_failed_board_drops_out_but_closes_nothing(make_env):
    env, _both, down = down_after_day_one(make_env)
    env.cli("rank")
    env.cli("track", "--role", ACME + "1", "--to", "saved")
    shutil.rmtree(env.folder / "scans" / "2026-11-17")
    env.scan(Web(down), day=DAY2)
    assert ids(env.read("scans/2026-11-18/postings.jsonl")) == ["lever:acme-lever:l-1"]
    assert env.meta("2026-11-18")["totals"]["carried"] == 0
    assert env.roles()[ACME + "1"].status == "open"
    changes, _ = tracker.read_changes(env.folder)
    assert tracker.status_of(changes, [ACME + "1"]) == "saved"


def test_a_carried_posting_must_pass_the_current_title_gate(make_env):
    env, both, down = down_after_day_one(make_env)
    env.set_terms(("technical writer",))
    down["acme-lever"] = lever_list(("l-2", "Technical Writer", "Remote"))
    env.scan(Web(down), day=DAY2)
    assert env.meta("2026-11-18")["totals"]["carried"] == 0
    assert ids(env.read("scans/2026-11-18/postings.jsonl")) == ["lever:acme-lever:l-2"]
    assert env.roles()[ACME + "1"].status == "open"


def test_a_board_whose_last_answer_was_no_board_carries_nothing(make_env):
    env, both, down = down_after_day_one(make_env)
    env.scan(Web({**both, "acme-robotics": 404}), day=DAY2)
    assert env.roles()[ACME + "1"].status == "closed"
    env.scan(Web(down), day=DAY3)
    assert env.meta("2026-11-19")["totals"]["carried"] == 0
    assert ids(env.read("scans/2026-11-19/postings.jsonl")) == ["lever:acme-lever:l-1"]
    assert env.roles()[ACME + "1"].status == "closed"


def test_a_damaged_older_scan_folder_never_stops_a_scan(make_env):
    env, both, down = down_after_day_one(make_env)
    env.scan(Web(both), day=DAY2)
    (env.folder / "scans" / "2026-11-18" / "scan-meta.json").write_text("[1", encoding="utf-8")
    env.scan(Web(down), day=DAY3)
    assert ids(env.read("scans/2026-11-19/postings.jsonl")) == [ACME + "1", "lever:acme-lever:l-1"]


def test_one_damaged_line_in_an_older_scan_file_loses_only_that_line(make_env):
    env = make_env([board("greenhouse", "acme-robotics"), board("lever", "acme-lever"),
                    board("greenhouse", "steady", "Steady Co")])
    up = {"acme-robotics": gh((1, "Data Analyst", "Austin, TX")),
          "acme-lever": lever_list(("l-1", "Data Analyst", "Remote")),
          "steady": gh((9, "Data Analyst", "Boston, MA"))}
    env.scan(Web(up))
    path = env.folder / "scans" / "2026-11-17" / "postings.jsonl"
    lines = path.read_text(encoding="utf-8").splitlines()
    assert len(lines) == 3
    path.write_text("\n".join([lines[0], '{"role_id": "cut', *lines[1:]]) + "\n", encoding="utf-8")
    down = {**up, "acme-robotics": TransportError("offline"), "acme-lever": TransportError("offline")}
    env.scan(Web(down), day=DAY2)
    assert env.meta("2026-11-18")["totals"]["carried"] == 2
    assert sorted(ids(env.read("scans/2026-11-18/postings.jsonl"))) == sorted(
        [ACME + "1", "lever:acme-lever:l-1", "greenhouse:steady:9"])


def test_the_command_result_says_how_many_boards_could_not_be_reached(make_env):
    env = make_env([board("greenhouse", "acme-robotics"), board("lever", "acme-lever")])
    both = {"acme-robotics": gh((1, "Data Analyst", "Austin, TX")),
            "acme-lever": lever_list(("l-1", "Data Analyst", "Remote"))}
    env.monkeypatch.setattr(fetch, "_default_transport", Web(both))
    env.set_terms(("data analyst",))
    env.cli("scan")
    env.monkeypatch.setattr(fetch, "_default_transport",
                            Web({**both, "acme-lever": TransportError("offline")}))
    env.now = DAY2
    result = env.cli("scan", "--refresh")
    assert "Could not reach 1 board; its roles keep their last state." in result["warnings"]
    counts = result["counts"]
    assert counts["boards_ok"] == 1 and counts["boards_failed"] == 1
    assert counts["boards_not_found"] == 0
    assert result["data"]["summary"] == ["Checked all 2 company job boards in your search."]


@pytest.mark.parametrize("answer, status", [([], "ok"), (404, "no_board")])
def test_a_board_that_now_answers_empty_or_404_closes_all_of_that_boards_roles(
        make_env, answer, status):
    env = make_env([board("greenhouse", "acme-robotics"), board("lever", "acme-lever")])
    both = {"acme-robotics": gh((1, "Data Analyst", "Austin, TX")),
            "acme-lever": lever_list(("l-1", "Data Analyst", "Remote"))}
    env.scan(Web(both))
    env.scan(Web({**both, "acme-lever": answer}), day=DAY2)
    roles = env.roles()
    assert roles["lever:acme-lever:l-1"].status == "closed"
    assert roles[ACME + "1"].status == "open"
    lever_meta = next(b for b in env.meta("2026-11-18")["boards"] if b["slug"] == "acme-lever")
    assert lever_meta["status"] == status


def test_a_role_dropped_by_the_title_gate_is_not_closed(make_env):
    env = make_env([board("greenhouse", "acme-robotics")], terms=("data analyst", "ops analyst"))
    web = Web({"acme-robotics": gh((1, "Data Analyst", "Austin, TX"),
                                   (2, "Ops Analyst", "Austin, TX"))})
    env.scan(web)
    env.set_terms(("data analyst",))  # the ops family is gone; the role is still on the board
    env.scan(web, day=DAY2)
    assert env.roles()[ACME + "2"].status == "open"
    assert env.meta("2026-11-18")["closed_roles"] == []
    assert ids(env.read("scans/2026-11-18/postings.jsonl")) == [ACME + "1"]


def test_closed_roles_are_sorted_by_company_title_then_role_id(make_env):
    env = make_env([board("greenhouse", "zeta-co", "Zeta Co"),
                    board("greenhouse", "alpha-co", "Alpha Co")])
    full = {"zeta-co": gh((9, "Data Analyst", "Austin, TX")),
            "alpha-co": gh((8, "Data Analyst II", "Austin, TX"), (7, "Data Analyst", "Boston, MA"),
                           (6, "Data Analyst", "Austin, TX"))}
    for name in full:  # company_name in the payload is Acme Robotics; the directory names win
        for job in full[name]["jobs"]:
            job["company_name"] = "Zeta Co" if name == "zeta-co" else "Alpha Co"
    env.scan(Web(full))
    env.scan(Web({"zeta-co": gh(), "alpha-co": gh()}), day=DAY2)
    closed = env.meta("2026-11-18")["closed_roles"]
    keys = [(r["company"], r["title"], r["role_id"]) for r in closed]
    assert len(keys) == 4 and keys == sorted(keys)
    assert keys[0][0] == "Alpha Co" and keys[-1][0] == "Zeta Co"


# ------------------------------------------------------------------- parallel and repeatable


def three_hosts() -> tuple[list[dict], dict[str, object]]:
    entries = [
        board("greenhouse", "gh-one"), board("lever", "lv-one"), board("ashby", "as-one"),
        board("greenhouse", "gh-two"), board("lever", "lv-two"), board("ashby", "as-two"),
        board("greenhouse", "gh-three"),
    ]
    routes: dict[str, object] = {
        "gh-one": gh((1, "Data Analyst", "Austin, TX")),
        "gh-two": gh((2, "Data Analyst", "Boston, MA")),
        "gh-three": gh((3, "Data Analyst", "Denver, CO")),
        "lv-one": lever_list(("a", "Data Analyst", "Remote")),
        "lv-two": lever_list(("b", "Data Analyst", "Paris")),
        "as-one": ashby_jobs(("c", "Data Analyst", "Remote - US")),
        "as-two": ashby_jobs(("d", "Data Analyst", "Remote - UK")),
    }
    return entries, routes


def test_hosts_run_on_parallel_threads_and_each_host_keeps_the_reading_order(make_env):
    entries, routes = three_hosts()
    entries[3]["postings_at_verify"] = 9  # gh-two has the most open postings, so it is read first
    env = make_env(entries)
    web = Web(routes, seed=1, meet=3)  # three hosts must be in flight together
    env.scan(web)
    by_host: dict[str, list[str]] = {}
    for host, slug, _thread in web.calls:
        by_host.setdefault(host, []).append(slug)
    assert by_host == {
        "boards-api.greenhouse.io": ["gh-two", "gh-one", "gh-three"],
        "api.lever.co": ["lv-one", "lv-two"],
        "api.ashbyhq.com": ["as-one", "as-two"],
    }


def test_shuffled_thread_completion_writes_byte_identical_files(tmp_path, monkeypatch, capsys):
    entries, routes = three_hosts()
    outputs = []
    for seed in (3, 11):
        sub = tmp_path / f"run{seed}"
        sub.mkdir()
        env = Env(sub, monkeypatch, capsys, entries)
        env.scan(Web(routes, seed=seed))
        outputs.append((env.read("scans/2026-11-17/postings.jsonl"),
                        env.read("roles/roles.jsonl")))
    assert outputs[0] == outputs[1]
    assert len(outputs[0][0].splitlines()) == 7


def test_fetch_boards_returns_results_in_input_order(make_env):
    entries, routes = three_hosts()
    env = make_env(entries)
    loaded = scan.boards_for(env.folder)
    fetched = scan.fetch_boards(env.folder, loaded, refresh=True, transport=Web(routes, seed=5))
    assert [f.entry.slug for f in fetched] == [e["slug"] for e in entries]


def test_a_second_scan_inside_the_cache_window_is_silent_and_identical(make_env):
    entries, routes = three_hosts()
    env = make_env(entries)
    web = Web(routes, seed=2)
    env.scan(web, refresh=False)
    env.cli("rank")
    first = {rel: env.read(rel) for rel in (
        "scans/2026-11-17/postings.jsonl", "roles/roles.jsonl",
        "ranked/ranked-2026-11-17.md", "ranked/ranked-2026-11-17.json")}
    calls_after_first = len(web.calls)
    env.scan(web, refresh=False)
    env.cli("rank")
    assert len(web.calls) == calls_after_first
    assert {rel: env.read(rel) for rel in first} == first


def test_the_same_day_rerun_keeps_the_closed_and_reopened_lists(make_env):
    env = make_env([board("greenhouse", "acme-robotics")])
    env.scan(two_roles())
    one_role = Web({"acme-robotics": gh((1, "Data Analyst", "Austin, TX"))})
    env.scan(one_role, day=DAY2)
    first = env.meta("2026-11-18")
    env.scan(one_role, day=DAY2, refresh=False)
    again = env.meta("2026-11-18")
    assert again["closed_roles"] == first["closed_roles"] != []
    assert env.roles()[ACME + "2"].closed_on == "2026-11-18"


# --------------------------------------------------------------------------------- reposts


def repost_env(make_env):
    env = make_env([board("greenhouse", "acme-robotics")])
    # Every role that scores at all is tier A, so a ranked entry shows up in the Markdown.
    env.criteria["tiers"] = [{"id": "A", "min_score": 2, "meaning": "Worth full effort"},
                             {"id": "B", "min_score": 1, "meaning": "Worth a tailored resume"},
                             {"id": "C", "min_score": 0, "meaning": "Keep in view"}]
    (env.folder / "config" / "criteria.json").write_text(json.dumps(env.criteria), encoding="utf-8")
    return env


def one_role(number: int, title: str = "Data Analyst", place: str = "Austin, TX") -> Web:
    return Web({"acme-robotics": gh((number, title, place))})


def test_a_role_back_under_a_new_id_is_linked_and_its_ranked_entry_says_so(make_env):
    from jobsearch import output
    env = repost_env(make_env)
    env.scan(one_role(1))
    outcome = env.scan(one_role(2), day=DAY2)
    again = env.roles()[ACME + "2"]
    assert (again.repost_of, again.first_seen, again.last_seen) == (
        ACME + "1", "2026-11-17", "2026-11-18")
    assert [r["role_id"] for r in env.meta("2026-11-18")["reposted_roles"]] == [ACME + "2"]
    assert outcome.new_roles == []  # first_seen is carried, so the repost is not new
    assert env.meta("2026-11-17")["reposted_roles"] == []
    env.cli("rank")
    text = (env.folder / "ranked" / "ranked-2026-11-18.md").read_text(encoding="utf-8")
    assert "Reposted, first seen 2026-11-17." in text
    assert text.index("Tier A, score") < text.index("Reposted, first seen")
    rank_input = roles_store.load_rankable(env.folder)
    scored = output.score_all(rank_input.facts, env.criteria, DAY2.date())
    assert [r.role_id for r in output.new_roles(env.folder, rank_input, scored, env.criteria)[1]
            ] == []
    payload = json.loads((env.folder / "ranked" / "ranked-2026-11-18.json").read_text("utf-8"))
    assert payload["roles"][0]["repost_of"] == ACME + "1"


def test_a_twin_is_not_a_repost_of_a_role_on_a_board_that_did_not_answer(make_env):
    env = make_env([board("greenhouse", "g-a"), board("greenhouse", "g-b")])
    job = (1, "Data Analyst", "Austin, TX")
    env.scan(Web({"g-a": gh(job), "g-b": gh((2, *job[1:]))}))
    assert list(env.roles()) == ["greenhouse:g-a:1"]  # the twin folded into the keeper
    # the keeper's board did not answer: its twin is read alone and is not a repost of the keeper
    env.scan(Web({"g-a": TransportError("offline"), "g-b": gh((2, *job[1:]))}), day=DAY2)
    assert env.roles()["greenhouse:g-b:2"].repost_of is None
    assert env.meta("2026-11-18")["reposted_roles"] == []
    # a true repost on a board that answered is still linked, to its own board's role
    env.scan(Web({"g-a": TransportError("offline"), "g-b": gh((7, *job[1:]))}), day=DAY3)
    assert env.roles()["greenhouse:g-b:7"].repost_of == "greenhouse:g-b:2"
    assert [r["role_id"] for r in env.meta("2026-11-19")["reposted_roles"]] == ["greenhouse:g-b:7"]


def test_a_role_that_is_not_a_repost_prints_no_reposted_line(make_env):
    env = repost_env(make_env)
    env.scan(one_role(1))
    env.cli("rank")
    text = (env.folder / "ranked" / "ranked-2026-11-17.md").read_text(encoding="utf-8")
    assert "Reposted" not in text
    assert env.roles()[ACME + "1"].repost_of is None


def test_a_different_set_of_places_is_not_a_repost(make_env):
    env = repost_env(make_env)
    env.scan(one_role(1, place="Austin, TX"))
    env.scan(one_role(2, place="Boston, MA"), day=DAY2)
    assert env.roles()[ACME + "2"].repost_of is None
    assert env.meta("2026-11-18")["reposted_roles"] == []


def test_a_record_with_no_stored_key_is_never_a_match(make_env):
    env = repost_env(make_env)
    env.scan(one_role(1))
    roles = env.roles()
    roles[ACME + "1"].dedupe_key = None
    roles_store.save_roles(env.folder, roles)
    env.scan(one_role(2), day=DAY2)
    assert env.roles()[ACME + "2"].repost_of is None


def test_a_composed_and_a_decomposed_accent_match(make_env):
    env = repost_env(make_env)
    env.scan(one_role(1, title="Data Analyst", place="Montr\u00e9al, QC"))
    env.scan(one_role(2, title="DATA  analyst", place="Monitoring"), day=DAY2)
    assert env.roles()[ACME + "2"].repost_of is None
    env.scan(one_role(3, title="data analyst", place="Montre\u0301al, QC"), day=DAY3)
    assert env.roles()[ACME + "3"].repost_of == ACME + "1"


def closed_copies(env, *copies: tuple[int, str, str]) -> None:
    """Add closed records with role 5's key: (number, first_seen, last_seen)."""
    roles = env.roles()
    old = roles[ACME + "5"]
    for number, first, last in copies:
        roles[ACME + str(number)] = roles_store.RoleRecord(
            role_id=ACME + str(number), board_key=old.board_key, company=old.company,
            title=old.title, dedupe_key=old.dedupe_key, first_seen=first, last_seen=last,
            status="closed", closed_on=last)
    roles_store.save_roles(env.folder, roles)


def test_with_several_matches_the_latest_last_seen_leads_and_the_earliest_first_seen_stays(
        make_env):
    env = repost_env(make_env)
    env.scan(one_role(5))
    env.scan(Web({"acme-robotics": gh((1, "Other Role", "Austin, TX"))}), day=DAY2)
    closed_copies(env, (7, "2026-11-10", "2026-11-12"), (9, "2026-11-11", "2026-11-12"))
    env.scan(one_role(11), day=DAY3)
    linked = env.roles()[ACME + "11"]
    assert linked.repost_of == ACME + "5"  # last seen 2026-11-17, the latest of the three
    assert linked.first_seen == "2026-11-10"  # the earliest of the three


def test_with_matches_last_seen_on_one_day_the_lowest_role_id_leads(make_env):
    env = repost_env(make_env)
    env.scan(one_role(5))
    env.scan(Web({"acme-robotics": gh((1, "Other Role", "Austin, TX"))}), day=DAY2)
    closed_copies(env, (9, "2026-11-11", "2026-11-17"), (7, "2026-11-12", "2026-11-17"))
    env.scan(one_role(11), day=DAY3)
    assert env.roles()[ACME + "11"].repost_of == ACME + "5"  # 5, 7 and 9 all last seen the 17th


def test_the_same_day_rerun_keeps_the_repost_link_and_lists_it_again(make_env):
    env = repost_env(make_env)
    env.scan(one_role(1))
    env.scan(one_role(2), day=DAY2)
    first = env.meta("2026-11-18")["reposted_roles"]
    env.scan(one_role(2), day=DAY2, refresh=False)
    assert env.meta("2026-11-18")["reposted_roles"] == first != []
    assert env.roles()[ACME + "2"].repost_of == ACME + "1"


def test_an_older_role_line_with_no_repost_field_loads_with_none(make_env):
    env = repost_env(make_env)
    env.scan(one_role(1))
    path = env.folder / "roles" / "roles.jsonl"
    record = json.loads(path.read_text(encoding="utf-8").splitlines()[0])
    del record["repost_of"]
    path.write_text(json.dumps(record) + "\n", encoding="utf-8")
    assert env.roles()[ACME + "1"].repost_of is None


# ---------------------------------------------------------------------------- the command


def test_scan_result_counts_and_next_step(make_env):
    env = make_env([board("greenhouse", "acme-robotics")])
    env.monkeypatch.setattr(fetch, "_default_transport", Web({"acme-robotics": gh(
        (101, "Data Analyst", "Austin, TX"), (102, "Data Analyst", "Austin, TX"),
        (103, "Technical Writer", "Austin, TX"))}))
    result = env.cli("scan")
    counts = result["counts"]
    assert counts["boards_ok"] == 1 and counts["boards_failed"] == 0
    assert counts["boards_not_found"] == 0
    assert (counts["fetched"], counts["kept"], counts["duplicates_merged"]) == (3, 1, 1)
    assert counts["new_roles"] == 1
    assert counts["closed_roles"] == 0 and counts["reopened_roles"] == 0
    assert counts["from_cache"] == 0
    assert (counts["boards"], counts["boards_waiting"], counts["carried"]) == (1, 0, 0)
    assert (counts["boards_skipped_field"], counts["boards_skipped_country"]) == (0, 0)
    assert result["data"]["summary"] == ["Checked the 1 company job board in your search."]
    assert "rank" in result["next"]
    env.now = DAY1
    again = env.cli("scan")
    assert again["counts"]["from_cache"] == 1


def test_scan_refresh_adds_the_courtesy_line(make_env):
    env = make_env([board("greenhouse", "acme-robotics")])
    env.monkeypatch.setattr(fetch, "_default_transport", Web({"acme-robotics": gh(
        (101, "Data Analyst", "Austin, TX"))}))
    result = env.cli("scan", "--refresh")
    assert any("Refresh skips the cache" in w for w in result["warnings"])


# ----------------------------------------------------------- the reading order and the short list


def entry(slug: str, verify: int = 4) -> BoardEntry:
    return BoardEntry(company=slug, ats="greenhouse", slug=slug, industry=None, size=None,
                      stage=None, postings_at_verify=verify)


def record(role_id: str) -> roles_store.RoleRecord:
    board_key = ":".join(role_id.split(":")[:2])
    return roles_store.RoleRecord(role_id, board_key, "Acme", "Data Analyst", None, "2026-11-10",
                                  "2026-11-17", "open")


def write_ranked(folder: Path, day: str, roles: list[dict]) -> None:
    (folder / "ranked").mkdir(exist_ok=True)
    (folder / "ranked" / f"ranked-{day}.json").write_text(
        json.dumps({"roles": roles}), encoding="utf-8")


def track_as(folder: Path, role_id: str, status: str) -> None:
    tracker.append_changes(folder, [tracker.Change(role_id, status, "2026-11-17", "you", None, None)])


def test_the_rest_go_never_read_by_open_roles_then_oldest_read_first():
    a, b, c, d, e = entry("a", 5), entry("b", 9), entry("c", 3), entry("d", 8), entry("e", 5)
    last_read = {"greenhouse:a": "2026-11-10", "greenhouse:b": "2026-11-12",
                 "greenhouse:e": "2026-11-10"}
    order = scan.reading_order([a, b, c, d, e], set(), last_read)
    assert [x.slug for x in order] == ["d", "c", "a", "e", "b"]
    assert order == scan.reading_order([e, d, c, b, a], set(), last_read)
    short = scan.reading_order([a, b, c, d, e], {"greenhouse:c", "greenhouse:b"}, last_read)
    assert [x.slug for x in short] == ["c", "b", "d", "a", "e"]


def test_the_short_list_holds_the_named_boards_tier_a_and_b_boards_and_boards_with_a_status(
        make_env):
    env = make_env([board("greenhouse", "g1")])
    (env.folder / "config" / "boards.local.json").write_text(json.dumps({"boards": {"x": {
        "status": "resolved", "ats": "lever", "slug": "named", "company": "Named Co"}}}),
        encoding="utf-8")
    roles = {i: record(i) for i in ("greenhouse:s:1", "greenhouse:ap:1", "greenhouse:iv:1",
                                    "greenhouse:rj:1", "greenhouse:ar:1", "greenhouse:plain:1")}
    track_as(env.folder, "greenhouse:s:1", "saved")
    track_as(env.folder, "greenhouse:ap:1", "applied")
    track_as(env.folder, "greenhouse:iv:1", "interviewing")
    track_as(env.folder, "greenhouse:rj:1", "rejected")
    track_as(env.folder, "greenhouse:ar:1", "archived")
    changes, _ = tracker.read_changes(env.folder)
    # no readable ranked file: the named boards and the boards of roles with a status
    assert scan._short_list(env.folder, roles, changes) == {
        "lever:named", "greenhouse:s", "greenhouse:ap", "greenhouse:iv"}
    write_ranked(env.folder, "2026-11-17", [
        {"role_id": "greenhouse:ta:1", "tier": "A", "places": []},
        {"role_id": "greenhouse:tb:1", "tier": "B", "places": [
            {"role_id": "greenhouse:tb:1"}, {"role_id": "lever:tbplace:9"}]},
        {"role_id": "greenhouse:tc:1", "tier": "C", "places": []}])
    assert scan._short_list(env.folder, roles, changes) == {
        "lever:named", "greenhouse:s", "greenhouse:ap", "greenhouse:iv", "greenhouse:ta",
        "greenhouse:tb", "lever:tbplace"}
    # only the newest ranked file counts, and a damaged one counts as none
    write_ranked(env.folder, "2026-11-18", [])
    assert scan._short_list(env.folder, roles, changes) == {
        "lever:named", "greenhouse:s", "greenhouse:ap", "greenhouse:iv"}
    (env.folder / "ranked" / "ranked-2026-11-19.json").write_text("[1", encoding="utf-8")
    assert scan._short_list(env.folder, roles, changes) == {
        "lever:named", "greenhouse:s", "greenhouse:ap", "greenhouse:iv"}


def four_boards(make_env):
    entries = [{**board("greenhouse", f"g{n}", f"Co {n}"), "postings_at_verify": n}
               for n in (1, 2, 3, 4)]
    env = make_env(entries)
    routes = {f"g{n}": gh((n, "Data Analyst", "Austin, TX")) for n in (1, 2, 3, 4)}
    return env, routes


def test_the_short_list_is_read_first(make_env):
    env, routes = four_boards(make_env)
    env.scan(Web(routes))
    first = [b["key"] for b in env.meta("2026-11-17")["boards"]]
    assert first == ["greenhouse:g4", "greenhouse:g3", "greenhouse:g2", "greenhouse:g1"]
    track_as(env.folder, "greenhouse:g1:1", "saved")
    write_ranked(env.folder, "2026-11-17", [{"role_id": "greenhouse:g3:3", "tier": "A", "places": []}])
    env.scan(Web(routes), day=DAY2)
    # the short list (g3 and g1) comes first, each group by open roles because all were read on one date
    assert [b["key"] for b in env.meta("2026-11-18")["boards"]] == [
        "greenhouse:g3", "greenhouse:g1", "greenhouse:g4", "greenhouse:g2"]


def test_the_country_gate_never_leaves_out_a_short_list_board(make_env):
    def de(slug, industry="manufacturing-hardware"):
        return {**board("greenhouse", slug, slug), "countries": ["DE"], "industry": industry}
    entries = [de("de-tier"), de("de-saved"), de("de-none"), de("de-fintech", "fintech"),
               {**board("greenhouse", "us-one", "us-one"), "countries": ["US"]}]
    env = make_env(entries)
    env.criteria["hard_filters"] = [{"id": "region", "type": "region_allow", "allow": ["US"],
                                     "unknown": "pass", "label": "Region", "reject_reason": "x"}]
    (env.folder / "config" / "scan-scope.json").write_text(
        json.dumps({"industries": ["manufacturing-hardware"]}), encoding="utf-8")
    roles_store.save_roles(env.folder, {"greenhouse:de-saved:1": record("greenhouse:de-saved:1")})
    track_as(env.folder, "greenhouse:de-saved:1", "saved")
    write_ranked(env.folder, "2026-11-16", [
        {"role_id": "greenhouse:de-tier:1", "tier": "A", "places": []},
        {"role_id": "greenhouse:de-fintech:1", "tier": "A", "places": []}])
    web = Web({slug: gh((1, "Data Analyst", "Austin, TX"))
               for slug in ("de-tier", "de-saved", "de-none", "de-fintech", "us-one")})
    env.scan(web)
    # the two short-list boards are read despite their countries; a short-list board outside the
    # user's industries and a DE board with neither are skipped
    assert sorted(slug for _host, slug, _t in web.calls) == ["de-saved", "de-tier", "us-one"]
    assert env.meta("2026-11-17")["skipped"] == {"field": 1, "country": 1}


def test_skipped_counts_are_recorded_for_field_and_country(make_env):
    entries = [{**board("greenhouse", "fin", "fin"), "industry": "fintech"},
               {**board("greenhouse", "de", "de"), "countries": ["DE"]},
               board("greenhouse", "ok", "ok")]
    env = make_env(entries)
    env.criteria["hard_filters"] = [{"id": "region", "type": "region_allow", "allow": ["US"],
                                     "unknown": "pass", "label": "Region", "reject_reason": "x"}]
    (env.folder / "config" / "scan-scope.json").write_text(
        json.dumps({"industries": ["manufacturing-hardware"]}), encoding="utf-8")
    outcome = env.scan(Web({"ok": gh((1, "Data Analyst", "Austin, TX"))}))
    assert env.meta("2026-11-17")["skipped"] == {"field": 1, "country": 1}
    assert (outcome.skipped_field, outcome.skipped_country) == (1, 1)


def test_a_named_board_does_not_lower_the_country_count(make_env):
    env = make_env([{**board("greenhouse", "de", "de"), "countries": ["DE"]},
                    board("greenhouse", "ok", "ok")])
    env.criteria["hard_filters"] = [{"id": "region", "type": "region_allow", "allow": ["US"],
                                     "unknown": "pass", "label": "Region", "reject_reason": "x"}]
    (env.folder / "config" / "boards.local.json").write_text(json.dumps({"boards": {"x": {
        "status": "resolved", "ats": "lever", "slug": "named", "company": "Named Co"}}}),
        encoding="utf-8")
    selected, skipped_field, skipped_country = scan._selection(env.folder, env.criteria, set())
    assert [e.slug for e in selected] == ["ok", "named"]
    assert (skipped_field, skipped_country) == (0, 1)
    lines = summaries.reading_lines(2, 0, 0, skipped_field, skipped_country)
    assert not any(re.search(r"-\d", line) for line in lines)


def test_an_employer_of_unknown_size_is_selected_for_a_user_who_chose_sizes(make_env):
    unsized = {**board("greenhouse", "unsized", "unsized"), "size": None,
               "tag_basis": {"industry": "maintainer", "size": "none", "stage": "maintainer"}}
    env = make_env([board("greenhouse", "match", "match"), unsized,
                    {**board("greenhouse", "big", "big"), "size": "5001+"}])
    (env.folder / "config" / "scan-scope.json").write_text(
        json.dumps({"sizes": ["51-200"]}), encoding="utf-8")
    selected, skipped_field, skipped_country = scan._selection(env.folder, None, set())
    assert [e.slug for e in selected] == ["match", "unsized"]
    assert (skipped_field, skipped_country) == (1, 0)


# --------------------------------------------------------------------------- the bound on requests


def work_of(n: int) -> dict:
    """One role at board n; the title differs per board so no two boards' roles fold together."""
    names = ("Zero", "Alpha", "Beta", "Gamma", "Delta", "Epsilon", "Zeta", "Eta")
    return gh((n, f"Data Analyst {names[n]}", "Austin, TX"))


def sized(ats: str, slug: str, verify: int) -> dict:
    return {**board(ats, slug, slug), "postings_at_verify": verify}


def key_of_calls(web: Web, host: str) -> list[str]:
    return [slug for h, slug, _t in web.calls if h == host]


def test_the_bound_reads_the_short_list_first_and_carries_every_board_that_waits(make_env):
    env = make_env([sized("greenhouse", "g1", 9), sized("greenhouse", "g2", 7),
                    sized("ashby", "a1", 1)])
    routes = {"g1": work_of(1), "g2": work_of(2),
              "g3": work_of(3), "g4": work_of(4),
              "g5": work_of(5),
              "a1": ashby_jobs(("x1", "Data Analyst", "Austin, TX")),
              "a2": ashby_jobs(("x2", "Data Analyst", "Austin, TX")),
              "a3": ashby_jobs(("x3", "Data Analyst", "Austin, TX"))}
    env.scan(Web(routes))
    assert {r.status for r in env.roles().values()} == {"open"}
    env.set_entries([sized("greenhouse", "g1", 9), sized("greenhouse", "g2", 7),
                     sized("greenhouse", "g3", 3), sized("greenhouse", "g4", 5),
                     sized("greenhouse", "g5", 4), sized("ashby", "a1", 1),
                     sized("ashby", "a2", 2), sized("ashby", "a3", 6)])
    write_ranked(env.folder, "2026-11-17", [{"role_id": "greenhouse:g2:2", "tier": "A", "places": []}])
    track_as(env.folder, "ashby:a1:x1", "saved")
    env.monkeypatch.setattr(scan, "SCAN_REQUESTS_PER_HOST", 2)
    web = Web(routes)
    outcome = env.scan(web, day=DAY2)
    # two requests per host; the short list (g2, a1) first, then the never-read boards by open
    # postings, then the board read longest ago
    assert key_of_calls(web, "boards-api.greenhouse.io") == ["g2", "g4"]
    assert key_of_calls(web, "api.ashbyhq.com") == ["a1", "a3"]
    boards = env.meta("2026-11-18")["boards"]
    assert [(b["key"], b["status"]) for b in boards] == [
        ("greenhouse:g2", "ok"), ("ashby:a1", "ok"), ("ashby:a3", "ok"), ("greenhouse:g4", "ok"),
        ("greenhouse:g5", "waiting"), ("greenhouse:g3", "waiting"), ("ashby:a2", "waiting"),
        ("greenhouse:g1", "waiting")]
    g1 = boards[-1]
    assert (g1["carried"], g1["fetched"], g1["kept"], g1["http_status"], g1["error"]) == (
        1, 0, 0, None, None)
    assert (outcome.waiting, outcome.waiting_with_roles) == (4, 1)
    # no role of a waiting board closes or leaves the list
    assert {r.status for r in env.roles().values()} == {"open"}
    assert env.meta("2026-11-18")["closed_roles"] == []
    facts = {f.posting.role_id for f in roles_store.load_rankable(env.folder).facts}
    assert "greenhouse:g1:1" in facts
    env.cli("rank")
    assert json.loads(env.read("ranked/ranked-2026-11-18.json"))["funnel"]["carried"] == 1
    assert ("- Checked 4 of the 8 company job boards in your search. The other 4 wait for the next "
            "scan, and the roles of 1 of them, read on an earlier scan, stay on your list.\n"
            ) in env.read("ranked/funnel-2026-11-18.md").decode("utf-8")


def test_a_rerun_continues_with_the_boards_that_waited(make_env):
    env = make_env([sized("greenhouse", f"g{n}", n) for n in (1, 2, 3, 4)])
    routes = {f"g{n}": work_of(n) for n in (1, 2, 3, 4)}
    env.monkeypatch.setattr(scan, "SCAN_REQUESTS_PER_HOST", 2)
    first = Web(routes)
    outcome = env.scan(first, refresh=False)
    assert key_of_calls(first, "boards-api.greenhouse.io") == ["g4", "g3"] and outcome.waiting == 2
    second = Web(routes)
    outcome = env.scan(second, refresh=False)
    # the two boards read cost nothing, the two that waited are read next
    assert key_of_calls(second, "boards-api.greenhouse.io") == ["g2", "g1"]
    assert outcome.waiting == 0 and {b["status"] for b in env.meta("2026-11-17")["boards"]} == {"ok"}
    assert {r.status for r in env.roles().values()} == {"open"} and len(env.roles()) == 4


@pytest.mark.parametrize("boards, waiting", [(3, 0), (4, 1)])
def test_a_host_with_exactly_the_bound_reads_every_board_and_one_more_waits(
        make_env, boards, waiting):
    env = make_env([sized("greenhouse", f"g{n}", n) for n in range(1, boards + 1)])
    routes = {f"g{n}": work_of(n) for n in range(1, boards + 1)}
    env.monkeypatch.setattr(scan, "SCAN_REQUESTS_PER_HOST", 3)
    web = Web(routes)
    outcome = env.scan(web, refresh=False)
    assert len(web.calls) == min(boards, 3) and outcome.waiting == waiting
    assert len(outcome.fetches) + outcome.waiting == boards
    assert [b["status"] for b in env.meta("2026-11-17")["boards"]].count("waiting") == waiting
    # boards answered from the saved copy do not count toward the bound
    again = Web(routes)
    assert env.scan(again, refresh=False).waiting == 0
    assert len(again.calls) == waiting


def test_the_waiting_sentence_claims_roles_only_for_boards_read_before(make_env):
    env = make_env([sized("greenhouse", f"g{n}", n) for n in (1, 2, 3)])
    routes = {f"g{n}": work_of(n) for n in (1, 2, 3)}
    env.monkeypatch.setattr(fetch, "_default_transport", Web(routes))
    env.monkeypatch.setattr(scan, "SCAN_REQUESTS_PER_HOST", 1)
    first = env.cli("scan")
    assert first["data"]["summary"] == [
        "Checked 1 of the 3 company job boards in your search. The other 2 wait for the next scan."]
    assert first["counts"]["boards"] == 1 and first["counts"]["boards_waiting"] == 2
    assert first["counts"]["carried"] == 0
    env.now = DAY2
    later = env.cli("scan")
    assert later["data"]["summary"] == [
        "Checked 1 of the 3 company job boards in your search. The other 2 wait for the next scan, "
        "and the roles of 1 of them, read on an earlier scan, stay on your list."]
    assert later["counts"]["carried"] == 1


def test_a_first_group_larger_than_the_bound_reads_up_to_it_and_carries_the_rest(make_env):
    env = make_env([sized("greenhouse", "tier", 8), sized("greenhouse", "kept", 2)])
    routes = {slug: work_of(n) for n, slug in
              enumerate(("tier", "kept", "named"), 1)}
    env.scan(Web(routes))
    track_as(env.folder, "greenhouse:kept:2", "saved")
    write_ranked(env.folder, "2026-11-17", [{"role_id": "greenhouse:tier:1", "tier": "A", "places": []}])
    (env.folder / "config" / "boards.local.json").write_text(json.dumps({"boards": {"x": {
        "status": "resolved", "ats": "greenhouse", "slug": "named", "company": "Named Co"}}}),
        encoding="utf-8")
    env.monkeypatch.setattr(scan, "SCAN_REQUESTS_PER_HOST", 2)
    web = Web(routes)
    outcome = env.scan(web, day=DAY2)
    # the first group (named, tier, kept) is read in its own order up to the bound
    assert key_of_calls(web, "boards-api.greenhouse.io") == ["named", "tier"]
    waiting = [b for b in env.meta("2026-11-18")["boards"] if b["status"] == "waiting"]
    assert [(b["key"], b["carried"]) for b in waiting] == [("greenhouse:kept", 1)]
    assert outcome.waiting == 1 and env.roles()["greenhouse:kept:2"].status == "open"
    changes, _ = tracker.read_changes(env.folder)
    assert tracker.status_of(changes, ["greenhouse:kept:2"]) == "saved"
    assert "greenhouse:kept:2" in {f.posting.role_id
                                   for f in roles_store.load_rankable(env.folder).facts}
    env.cli("rank")
    ranked = json.loads(env.read("ranked/ranked-2026-11-18.json"))
    assert "greenhouse:kept:2" in json.dumps(ranked)


def seconds_per_request(monkeypatch, web: Web, seconds: int) -> None:
    """The host worker's clock reads `seconds` more for every real request the web has served."""
    monkeypatch.setattr(scan, "_now", lambda: seconds * len(web.calls))


def test_a_host_that_answers_slowly_stops_after_150_seconds_and_carries_the_rest(make_env):
    env = make_env([board("greenhouse", f"g{n}", f"G{n}") for n in range(1, 6)])
    routes = {f"g{n}": work_of(n) for n in range(1, 6)}
    env.scan(Web(routes))
    web = Web(routes)
    seconds_per_request(env.monkeypatch, web, 60)
    outcome = env.scan(web, day=DAY2)
    # the boards start at 0, 60 and 120 seconds; the 4th would start at 180
    assert len(web.calls) == 3 and outcome.waiting == 2 and outcome.waiting_with_roles == 2
    boards = env.meta("2026-11-18")["boards"]
    assert [b["status"] for b in boards].count("waiting") == 2
    assert [b["carried"] for b in boards if b["status"] == "waiting"] == [1, 1]
    assert {r.status for r in env.roles().values()} == {"open"} and len(env.roles()) == 5


def test_past_the_time_limit_a_board_with_a_fresh_saved_copy_is_still_read(make_env):
    env = make_env([board("greenhouse", f"g{n}", f"G{n}") for n in (1, 2, 3)])
    routes = {f"g{n}": work_of(n) for n in (1, 2, 3, 4)}
    env.scan(Web(routes), refresh=False)
    env.set_entries([board("greenhouse", f"g{n}", f"G{n}") for n in (1, 2, 3, 4)])
    env.monkeypatch.setattr(scan, "_now", itertools.count(0, 200).__next__)
    web = Web(routes)
    outcome = env.scan(web, refresh=False)
    # every check is past 150 seconds: the three saved copies are read, the new board waits
    assert web.calls == [] and outcome.waiting == 1
    statuses = {b["key"]: b["status"] for b in env.meta("2026-11-17")["boards"]}
    assert statuses == {"greenhouse:g1": "ok", "greenhouse:g2": "ok", "greenhouse:g3": "ok",
                        "greenhouse:g4": "waiting"}


def test_under_refresh_every_board_past_the_time_limit_waits(make_env):
    env = make_env([board("greenhouse", f"g{n}", f"G{n}") for n in (1, 2, 3)])
    routes = {f"g{n}": work_of(n) for n in (1, 2, 3)}
    env.scan(Web(routes))
    web = Web(routes)
    seconds_per_request(env.monkeypatch, web, 100)
    outcome = env.scan(web, day=DAY2, refresh=True)
    assert len(web.calls) == 2 and outcome.waiting == 1


def test_a_board_left_by_the_time_limit_gets_the_sentences_of_a_board_left_by_the_count(make_env):
    env = make_env([board("greenhouse", f"g{n}", f"G{n}") for n in (1, 2, 3, 4)])
    web = Web({f"g{n}": work_of(n) for n in (1, 2, 3, 4)})
    env.monkeypatch.setattr(fetch, "_default_transport", web)
    seconds_per_request(env.monkeypatch, web, 100)
    first = env.cli("scan")
    assert first["data"]["summary"] == [
        "Checked 2 of the 4 company job boards in your search. The other 2 wait for the next scan."]
    assert first["counts"]["boards"] == 2 and first["counts"]["boards_waiting"] == 2


def test_no_option_or_environment_variable_lifts_the_bound(capsys):
    assert cli.main(["scan", "--help"]) == 0
    options = set(re.findall(r"(?<![\w-])--[a-z][a-z-]*", capsys.readouterr().out))
    assert options == {"--data-dir", "--plugin-data", "--refresh", "--help"}
    source = (ROOT / "src" / "jobsearch" / "scan.py").read_text(encoding="utf-8")
    assert "environ" not in source and "getenv" not in source
    assert (scan.SCAN_REQUESTS_PER_HOST, scan.SCAN_SECONDS_PER_HOST) == (150, 150)
    assert source.count("SCAN_REQUESTS_PER_HOST =") == 1 and source.count("SCAN_SECONDS_PER_HOST =") == 1


def test_the_companies_with_no_board_are_counted_before_their_names(make_env):
    env = make_env([board("greenhouse", "ok-one", "Ok One"), board("greenhouse", "gone-a", "Gone A"),
                    board("greenhouse", "gone-b", "Gone B")])
    routes = {"ok-one": work_of(1), "gone-a": 404, "gone-b": 404}
    two = env.scan(Web(routes)).warnings
    assert two[0] == "No board was found for 2 companies."
    assert two[1:] == ["Gone A: no board was found at that address.",
                       "Gone B: no board was found at that address."]
    env.set_entries([board("greenhouse", "ok-one", "Ok One"), board("greenhouse", "gone-a", "Gone A")])
    one = env.scan(Web(routes), day=DAY2).warnings
    assert one == ["No board was found for 1 company.",
                   "Gone A: no board was found at that address."]


def test_an_older_scan_file_that_is_not_utf8_carries_nothing_and_never_stops_a_scan(make_env):
    env = make_env([board("greenhouse", "acme-robotics"), board("lever", "acme-lever"),
                    board("greenhouse", "steady", "Steady Co")])
    up = {"acme-robotics": gh((1, "Data Analyst", "Austin, TX")),
          "acme-lever": lever_list(("l-1", "Data Analyst", "Remote")),
          "steady": gh((9, "Data Analyst", "Boston, MA"))}
    env.scan(Web(up))
    (env.folder / "scans" / "2026-11-17" / "postings.jsonl").write_bytes(b"\xff\xfe\x00 not text\n")
    down = {**up, "acme-robotics": TransportError("offline"), "acme-lever": TransportError("offline")}
    env.scan(Web(down), day=DAY2)
    assert env.meta("2026-11-18")["totals"]["carried"] == 0
    assert ids(env.read("scans/2026-11-18/postings.jsonl")) == ["greenhouse:steady:9"]
    assert "greenhouse:steady:9" in env.roles()


def test_a_latest_scan_file_that_is_not_utf8_stops_rank_with_a_plain_sentence(make_env):
    env = make_env([board("greenhouse", "acme-robotics")])
    env.scan(Web({"acme-robotics": gh((1, "Data Analyst", "Austin, TX"))}))
    (env.folder / "scans" / "2026-11-17" / "postings.jsonl").write_bytes(b"\xff\xfe{\"a\":1}\n")
    code = cli.main(["rank", "--data-dir", str(env.folder)])
    out = json.loads(env.capsys.readouterr().out)
    assert code == 1 and out["ok"] is False
    assert "internal error" not in out["error"] and "could not be read" in out["error"]


def test_a_role_history_that_is_not_utf8_stops_the_scan_and_stays_as_it_was(make_env):
    env = make_env([board("greenhouse", "acme-robotics")])
    web = Web({"acme-robotics": gh((1, "Data Analyst", "Austin, TX"))})
    env.scan(web)
    history = env.folder / "roles" / "roles.jsonl"
    history.write_bytes(b"\xff\xfe\x00 not text\n")
    with pytest.raises(errors.UserError, match="could not be read"):
        env.scan(web, day=DAY2)
    assert history.read_bytes() == b"\xff\xfe\x00 not text\n"
