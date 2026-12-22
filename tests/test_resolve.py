from datetime import date

import pytest

from civicscope.dates import parse_date
from civicscope.resolve import Claim, resolve

TODAY = date(2026, 6, 1)
_ids = iter(range(1, 10_000))


def c(milestone, when=None, role="regulator", modality="actual", stated="2026-01-01", **kw):
    return Claim(next(_ids), milestone, modality, role, date.fromisoformat(stated), parse_date(when), **kw)


def events(result, milestone):
    return [e for e in result.events if e.milestone == milestone]


def test_a_planned_date_never_moves_the_status_even_after_it_passes():
    result = resolve([c("permit_issued", "2025-01-10"),
                      c("opened", "March 2026", role="owner", modality="planned")], TODAY)
    assert result.stage == "permitted"
    assert events(result, "opened")[0].state == "overdue"


def test_a_plan_is_not_overdue_until_its_whole_interval_has_passed():
    def state(today):
        return resolve([c("opened", "fall 2027", role="owner", modality="planned")], today).events[0].state
    assert state(date(2027, 11, 30)) == "open"
    assert state(date(2027, 12, 1)) == "overdue"


@pytest.mark.parametrize("milestone, role, state, stage", [
    ("occupancy", "regulator", "confirmed", "occupancy"),
    ("occupancy", "owner", "reported", "unverified"),
    ("opened", "owner", "confirmed", "open"),
    ("opened", "press", "reported", "unverified"),
    ("permit_issued", "press", "reported", "unverified"),
    ("contract_awarded", "public", "reported", "unverified"),
])
def test_only_a_source_with_authority_confirms(milestone, role, state, stage):
    result = resolve([c(milestone, "2026-05-01", role=role)], TODAY)
    assert (result.events[0].state, result.stage) == (state, stage)


def test_a_groundbreaking_ceremony_is_not_a_construction_start():
    result = resolve([c("groundbreaking", "2024-04-05", role="owner"), c("approved", "2024-01-05", role="owner")], TODAY)
    assert result.stage == "approved"


def test_occupancy_is_not_opening():
    result = resolve([c("occupancy", "2026-05-01"), c("opened", "2026-05-02", role="press")], TODAY)
    assert result.stage == "occupancy"


def test_several_reports_of_one_happening_are_one_event():
    result = resolve([c("topped_out", "2025-10-03", role="owner"), c("topped_out", "2025-10-07", role="press"),
                      c("topped_out", "October 2025", role="press")], TODAY)
    event, = result.events
    assert len(event.claim_ids) == 3
    assert event.date.label() == "Oct 3, 2025"  # the owner's date, not the paper's


def test_repeatable_milestones_far_apart_are_separate():
    result = resolve([c("contract_awarded", "2025-01-10", role="owner"),
                      c("contract_awarded", "2025-09-10", role="owner")], TODAY)
    assert len(result.events) == 2


def test_disagreeing_dates_for_a_one_off_milestone_are_flagged_not_duplicated():
    result = resolve([c("opened", "2025-01-10", role="owner"), c("opened", "2025-09-10", role="press")], TODAY)
    event, = result.events
    assert event.date_conflict and event.date.label() == "Jan 10, 2025"


def test_finishing_one_of_two_permits_does_not_finish_the_project():
    both = [c("permit_issued", "2024-01-01", qualifier="A"), c("permit_issued", "2024-01-01", qualifier="B"),
            c("occupancy", "2026-01-01", qualifier="A")]
    partly = resolve(both, TODAY)
    assert partly.stage == "construction" and partly.part_finished
    assert resolve([*both, c("occupancy", "2026-03-01", qualifier="B")], TODAY).stage == "occupancy"


def test_a_hold_lasts_until_something_confirmed_happens_after_it():
    held = [c("construction_started", "2025-01-01"), c("on_hold", "2025-06-01", role="owner")]
    assert resolve(held, TODAY).side == "on_hold"
    assert resolve([*held, c("resumed", "2025-09-01", role="owner")], TODAY).side is None
    assert resolve([*held, c("latest_inspection", "2025-10-01")], TODAY).side is None
    assert resolve([*held, c("resumed", "2025-09-01", role="press")], TODAY).side == "on_hold"


def test_cancellation_voids_what_was_planned():
    result = resolve([c("cancelled", "2026-02-01", role="owner"),
                      c("opened", "fall 2027", role="owner", modality="planned")], TODAY)
    assert result.side == "cancelled"
    assert events(result, "opened")[0].state == "void"


def test_a_plan_is_met_only_by_confirmation():
    plan = c("completed", "May 2026", role="owner", modality="planned")
    reported = resolve([plan, c("completed", "2026-05-20", role="press")], TODAY)
    assert [e.state for e in events(reported, "completed") if e.track == "planned"] == ["overdue"]
    met = resolve([plan, c("final_inspection", "2026-05-20")], TODAY)
    assert events(met, "completed")[0].state == "met"


def test_the_latest_statement_sets_the_schedule_and_the_old_one_is_kept():
    result = resolve([c("opened", "spring 2027", role="owner", modality="planned", stated="2025-01-01"),
                      c("opened", "December 2027", role="owner", modality="planned", stated="2026-01-01")], TODAY)
    event, = result.events
    assert event.date.label() == "December 2027" and len(event.claim_ids) == 2


def test_rejected_and_pending_statements_count_for_nothing():
    result = resolve([c("opened", "2026-05-01", role="owner", verdict="rejected"),
                      c("occupancy", "2026-05-01", state="pending")], TODAY)
    assert result.events == [] and result.stage == "unverified"


def test_a_person_can_confirm_what_the_rules_would_not():
    assert resolve([c("opened", "2026-05-01", role="press", verdict="confirmed")], TODAY).stage == "open"


def test_order_of_claims_does_not_matter():
    claims = [c("permit_issued", "2024-08-19"), c("construction_started", "2024-09-30", date_kind="by"),
              c("construction_started", "2024-10-01", role="owner"), c("topped_out", "2025-07-25", role="owner"),
              c("topped_out", "July 2025", role="press"), c("opened", "2027-09-25", role="owner", modality="planned")]
    shape = lambda r: [(e.track, e.milestone, e.date, e.state, sorted(e.claim_ids)) for e in r.events]
    assert shape(resolve(claims, TODAY)) == shape(resolve(claims[::-1], TODAY))
