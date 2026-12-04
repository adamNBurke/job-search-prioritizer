"""The bill of points: what each line of a role's reason added to its printed score.

Purpose: prove that the points a results page shows beside each reason line add up to the score
printed for the role, so the page never tells a user a different story from the ranked file.
Logic: roles are built by scoring.score_role from real criteria, so the bill is read from the
same details the score was; scoring.score_bill is then checked against the printed score and
against its own invariants. The rounding rule under test is the largest remainder method applied
once to the earned parts and once to the missed parts, ties to the earlier line.
Guardrails: fixtures are fictional (Acme Robotics, example.com); no test opens a socket; the scan
date is passed in, never read from the wall clock; nothing here changes a score.
QA checklist: the sum, the full-mark, the empty and the tie cases each have a named test; a seeded
sweep holds every invariant over thousands of generated roles and runs in well under a second.
"""

from __future__ import annotations

import math
import random
from fractions import Fraction

import pytest
from helpers import facts_for
from test_scoring import base_criteria, bonus, detail, score, skills, term

from jobsearch import scoring

TITLE = {"id": "title_fit", "label": "Title and scope match", "weight": 40,
         "evaluator": "title_ladder"}
FRESH = {"id": "freshness", "label": "Posting age", "weight": 20, "evaluator": "age_bands",
         "params": {"bands": [[14, 3], [45, 2], [90, 1]], "else": 0}}
PAY = {"id": "pay", "label": "Pay", "weight": 10, "evaluator": "banded_number",
       "field": "comp_max", "params": {"bands": [[150000, 3], [120000, 2], [90000, 1]]}}
SEEN_A_WEEK_AGO = "2026-11-10T09:00:00Z"


def labels(role: scoring.ScoredRole) -> list[str]:
    return [label for label, _ in role.reason_lines]


def test_the_line_points_of_a_scored_role_add_up_to_its_printed_score():
    config = base_criteria(TITLE, skills([term("sql")], weight=30), FRESH, PAY)
    role = score(facts_for(description_text="No tools named.", posted=SEEN_A_WEEK_AGO,
                           comp_max=100000), config)
    rows, applied_bonus = scoring.score_bill(role, config)
    assert [label for label, _, _ in rows] == labels(role)
    scored = [(points, most) for _, points, most in rows if points is not None]
    assert all(0 <= points <= most for points, most in scored)
    assert sum(points for points, _ in scored) + applied_bonus == role.score
    assert sum(most for _, most in scored) == 100
    assert by_label(rows)["Why it fits"] == (40, 40)


def test_a_line_whose_data_is_missing_reads_not_scored_and_the_rest_still_make_one_hundred():
    config = base_criteria(TITLE, skills([term("sql")], weight=30), FRESH, PAY)
    role = score(facts_for(description_text="No tools named.", posted=SEEN_A_WEEK_AGO), config)
    assert "Pay" in role.gaps
    rows, applied_bonus = scoring.score_bill(role, config)
    shown = by_label(rows)
    assert shown["Pay"] == (None, None)
    scored = [(points, most) for points, most in shown.values() if points is not None]
    assert sum(most for _, most in scored) == 100
    assert sum(points for points, _ in scored) + applied_bonus == role.score


def test_a_slot_no_criterion_feeds_and_the_also_not_stated_line_are_not_scored():
    config = base_criteria(TITLE, PAY)
    config["hard_filters"] = [{
        "id": "no_gambling", "type": "deny_terms", "field": "company_industry",
        "terms": ["gambling"], "unknown": "gap", "label": "Industries you skip"}]
    role = score(facts_for(comp_max=100000), config)
    assert labels(role)[-1] == scoring.ALSO_NOT_STATED
    rows, _ = scoring.score_bill(role, config)
    by_label = {label: (points, most) for label, points, most in rows}
    assert by_label["Where and how"] == (None, None)  # no criterion reads it
    assert by_label[scoring.ALSO_NOT_STATED] == (None, None)
    assert by_label["Why it fits"][1] is not None and by_label["Pay"][1] is not None
    assert len(rows) == len(role.reason_lines)


# edges: ties, full marks, bonus, clamp, nothing attainable, zero weight, shares ---------------

def by_label(rows: list[tuple[str, int | None, int | None]]) -> dict[str, tuple]:
    return {label: (points, most) for label, points, most in rows}


def test_two_full_lines_and_one_empty_line_of_equal_weight_show_the_extra_point_on_a_full_line():
    # 67 points cannot be split as 33 of 33 and 33 of 33: the earned parts are 33.33 each, the
    # score rounds up to 67, and the one extra point goes to the earlier full-mark line.
    even = dict(TITLE, weight=10), dict(FRESH, weight=10), dict(PAY, weight=10)
    role = score(facts_for(posted=SEEN_A_WEEK_AGO, comp_max=10000), base_criteria(*even))
    assert role.score == 67
    rows, applied_bonus = scoring.score_bill(role, base_criteria(*even))
    shown = by_label(rows)
    assert (shown["Why it fits"], shown["Posted"], shown["Pay"]) == (
        (34, 34), (33, 33), (0, 33))
    assert applied_bonus == 0


def test_a_bonus_that_fits_is_returned_apart_and_the_points_plus_it_equal_the_score():
    config = base_criteria(dict(TITLE, weight=40), dict(PAY, weight=10), bonuses=[bonus(10, 3)])
    role = score(facts_for(industry="logistics", comp_max=100000), config)
    rows, applied_bonus = scoring.score_bill(role, config)
    assert (role.bonus_points, applied_bonus, role.score) == (10, 10, 97)
    assert sum(points for _, points, _ in rows if points is not None) == 87
    # A bonus feeds no line: the Why it fits most is its criteria's own share and nothing more.
    assert sum(most for _, _, most in rows if most is not None) == 100


def test_a_bonus_that_passes_one_hundred_is_cut_to_the_part_that_fits():
    config = base_criteria(dict(TITLE, weight=90), dict(PAY, weight=10),
                           bonuses=[bonus(20, 3)])
    role = score(facts_for(industry="logistics", comp_max=10000), config)
    rows, applied_bonus = scoring.score_bill(role, config)
    assert (role.bonus_points, role.score) == (20, 100)
    assert applied_bonus == 10
    assert sum(points for _, points, _ in rows if points is not None) + applied_bonus == 100
    full = base_criteria(dict(TITLE, weight=100), bonuses=[bonus(20, 3)])
    top = score(facts_for(industry="logistics"), full)
    assert scoring.score_bill(top, full)[1] == 0 and top.score == 100


def test_a_role_with_every_criterion_gapped_has_no_scored_line_and_scores_its_bonus():
    config = base_criteria(dict(PAY, weight=50), dict(FRESH, weight=50), bonuses=[bonus(10, 3)])
    role = score(facts_for(industry="logistics"), config)  # no pay, no posting date
    assert role.gaps == ["Posting age", "Pay"]  # listed by criterion id
    rows, applied_bonus = scoring.score_bill(role, config)
    assert all(points is None and most is None for _, points, most in rows)
    assert [label for label, _, _ in rows] == labels(role)
    assert applied_bonus == role.score == 10
    plain = base_criteria(dict(PAY, weight=50), dict(FRESH, weight=50))
    none = score(facts_for(), plain)
    assert scoring.score_bill(none, plain)[1] == none.score == 0


def test_a_rejected_role_has_an_empty_bill():
    config = base_criteria(dict(TITLE, weight=100))
    config["hard_filters"] = [{"id": "no_acme", "type": "deny_list", "names": ["Acme Robotics"]}]
    role = score(facts_for(), config)
    assert role.rejected is not None
    assert scoring.score_bill(role, config) == ([], 0)


def test_an_evaluated_criterion_of_weight_zero_shows_zero_of_zero_and_the_rest_make_one_hundred():
    config = base_criteria(dict(TITLE, weight=0), dict(PAY, weight=50), dict(FRESH, weight=50))
    role = score(facts_for(posted=SEEN_A_WEEK_AGO, comp_max=130000), config)
    rows, _ = scoring.score_bill(role, config)
    shown = by_label(rows)
    assert shown["Why it fits"] == (0, 0)
    assert (shown["Pay"], shown["Posted"]) == ((33, 50), (50, 50))
    assert sum(points for _, points, _ in rows if points is not None) == role.score == 83
    assert sum(most for _, _, most in rows if most is not None) == 100


def test_a_role_where_only_weight_zero_criteria_were_evaluated_has_nothing_attainable():
    config = base_criteria(dict(TITLE, weight=0))
    role = score(facts_for(), config)
    rows, applied_bonus = scoring.score_bill(role, config)
    assert all(points is None for _, points, _ in rows)
    assert applied_bonus == role.score == 0


def test_a_share_criterion_with_fractional_points_still_adds_up_to_the_score():
    four = [term(name) for name in ("sql", "tableau", "python", "excel")]
    share = {"id": "skills", "label": "Your skills in the description", "weight": 50,
             "evaluator": "keyword_coverage", "params": {"must_have": four, "nice": [], "share": True}}
    config = base_criteria(dict(TITLE, weight=50), share)
    role = score(facts_for(description_text="We use SQL."), config)
    assert detail(role, "skills").points == Fraction(3, 4)
    rows, applied_bonus = scoring.score_bill(role, config)
    assert role.score == 63  # 62.5 rounds half up
    assert by_label(rows)["Skills"] == (13, 50)
    assert sum(points for _, points, _ in rows if points is not None) + applied_bonus == 63


def test_equal_remainders_give_the_extra_point_to_the_line_earlier_in_the_fixed_order():
    # Posted, Pay and Why it fits each earned 1 of 3 at equal weight, so their missed parts
    # tie at 22.22 and one extra point is left to give. The criteria are listed in reverse.
    config = base_criteria(dict(FRESH, weight=10), dict(PAY, weight=10), dict(TITLE, weight=10))
    config["title"]["families"][0]["rung"] = 1
    role = score(facts_for(posted="2026-09-18T09:00:00Z", comp_max=90000), config)
    assert [detail(role, i).points for i in ("freshness", "pay", "title_fit")] == [1, 1, 1]
    shown = by_label(scoring.score_bill(role, config)[0])
    assert (shown["Why it fits"], shown["Pay"], shown["Posted"]) == (
        (11, 34), (11, 33), (11, 33))


def test_reordering_the_criteria_changes_no_row():
    forward = base_criteria(dict(TITLE, weight=40), skills([term("sql")], weight=30),
                            dict(FRESH, weight=20), dict(PAY, weight=10))
    backward = dict(forward, criteria=list(reversed(forward["criteria"])))
    facts = facts_for(description_text="No tools named.", posted=SEEN_A_WEEK_AGO, comp_max=100000)
    assert scoring.score_bill(score(facts, forward), forward) == (
        scoring.score_bill(score(facts, backward), backward))


def test_apportion_gives_extra_points_by_remainder_then_by_position_and_refuses_an_impossible_target():
    half = Fraction(1, 2)
    assert scoring._apportion([half, half], 1) == [1, 0]
    assert scoring._apportion([Fraction(1, 4), Fraction(3, 4), Fraction(1, 2)], 1) == [0, 1, 0]
    assert scoring._apportion([Fraction(2), Fraction(0)], 2) == [2, 0]
    for target in (-1, 3):  # below the floors, and more than the parts with a remainder can take
        with pytest.raises(ValueError):
            scoring._apportion([half, half], target)
    with pytest.raises(ValueError):
        scoring._apportion([Fraction(2), Fraction(0)], 3)  # a part with no remainder takes none


# the seeded sweep ------------------------------------------------------------------------------

SLOT_EVALUATORS = ("title_ladder", "location_match", "banded_number", "keyword_coverage",
                   "level_match", "age_bands", "enum_scale")  # one per slot, in SLOTS order
SWEEP_CASES = 3000


def sweep_role(rng: random.Random) -> tuple[scoring.ScoredRole, dict]:
    """A role built by hand from random details, so any mix of lines, weights and fractions."""
    criteria, details = [], []
    for n in range(rng.randint(1, 7)):
        points = Fraction(rng.randint(0, 3 * 7), 7) if rng.random() < 0.4 else rng.randint(0, 3)
        details.append(scoring.CriterionResult(
            f"c{n}", f"C{n}", rng.randint(0, 100), points, 3, "reason", gap=rng.random() < 0.15))
        criteria.append({"id": f"c{n}", "evaluator": rng.choice(SLOT_EVALUATORS)})
    extra = rng.randint(0, 40)
    lines = [(label, "text") for label in scoring.SLOTS]
    return scoring.ScoredRole(
        role_id="r", source="ats", company="Acme Robotics", title="Role", locations=[],
        url_apply="https://example.com/apply", first_seen="2026-11-17", last_seen="2026-11-17",
        family_id=None, family_label=None, rejected=None, score=0, coverage=100, provisional=False,
        details=details, reason_lines=lines, bonus_points=extra), {"criteria": criteria}


def test_the_seeded_sweep_holds_every_invariant_of_the_bill():
    rng = random.Random(20261202)
    landed_on_full = 0
    for _ in range(SWEEP_CASES):
        role, config = sweep_role(rng)
        rows, applied_bonus = scoring.score_bill(role, config)
        assert [label for label, _, _ in rows] == list(scoring.SLOTS)
        live = [(scoring._slot_of(c)[0], d) for c, d in zip(config["criteria"], role.details)
                if not d.gap]
        attainable = sum(d.weight * d.max_points for _, d in live)
        if not attainable:
            assert all(points is None and most is None for _, points, most in rows)
            assert applied_bonus == min(role.bonus_points, 100)
            continue
        earned = dict.fromkeys(range(len(scoring.SLOTS)), Fraction(0))
        missed = dict(earned)
        for slot, d in live:
            earned[slot] += Fraction(100 * d.weight) * Fraction(d.points) / attainable
            missed[slot] += Fraction(100 * d.weight) * (3 - Fraction(d.points)) / attainable
        base = math.floor(sum(earned.values()) + Fraction(1, 2))
        scored = {slot for slot, _ in live}
        assert sum(p for _, p, _ in rows if p is not None) == base
        assert sum(m for _, _, m in rows if m is not None) == 100
        assert applied_bonus == min(role.bonus_points, 100 - base)
        for slot, (_, points, most) in enumerate(rows):
            if slot not in scored:
                assert (points, most) == (None, None)
                continue
            assert 0 <= points <= most
            assert points in (math.floor(earned[slot]), math.ceil(earned[slot]))
            assert most - points in (math.floor(missed[slot]), math.ceil(missed[slot]))
            if missed[slot] == 0:
                assert points == most  # a full-mark line shows its most
                landed_on_full += points > earned[slot]
            if earned[slot] == 0:
                assert points == 0
    assert landed_on_full > 0  # the sweep reaches the extra point landing on a full-mark line
