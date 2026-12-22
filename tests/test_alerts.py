from datetime import date

import pytest

from civicscope import alerts

from .helpers import claim, doc, rows, seed


def permit(*claims):
    return doc("city", "P1", *claims, permit="P1", record=True, seed=seed("New Gym", "P1", project_type="school", lat=34.0, lon=-118.0))


ISSUED = claim("permit_issued", "2026-01-10")
STARTED = claim("foundation_inspected", "2026-02-10")
DONE = claim("final_inspection", "2026-05-10")


@pytest.fixture
def follow(conn):
    def go(project_id=None, **wanted):
        follower, _ = alerts.create_follower(conn)
        conn.execute("INSERT INTO follows (follower_id, project_id, filter, label, created_at) VALUES (?,?,?,'','')",
                     (follower, project_id, None if project_id else __import__("json").dumps(alerts.clean_filter(wanted))))
        return lambda: [r["headline"] for r in rows(conn, "SELECT headline FROM alerts WHERE follower_id = ? ORDER BY id", follower)]
    return go


def test_loading_history_alerts_nobody_and_news_alerts_once(run, follow):
    run(permit(ISSUED))
    inbox = follow(1)
    run(permit(ISSUED))
    assert inbox() == []
    for _ in range(3):
        run(permit(ISSUED, STARTED))
    assert inbox() == ["Foundation inspected, Feb 10, 2026"]


def test_a_repeated_story_is_not_a_second_alert(run, follow):
    run(permit(ISSUED))
    inbox = follow(1)
    base = [permit(ISSUED), doc("district", "n1", claim("topped_out", "2026-05-01"), permit="P1")]
    run(*base)
    run(*base, doc("paper", "t1", claim("topped_out", "2026-05-03"), permit="P1"))
    assert len(inbox()) == 1


def test_an_unconfirmed_report_that_comes_and_goes_is_mentioned_once(run, follow):
    run(permit(ISSUED))
    inbox = follow(1)
    listing = lambda *claims: doc("paper", "calendar", *claims, permit="P1", record=True, content="opened actual 2026-05-01")
    for claims in ([claim("opened", "2026-05-01")], [], [claim("opened", "2026-05-01")]):
        run(permit(ISSUED), listing(*claims))
    assert inbox() == ["Reported but not confirmed: opened, May 1, 2026"]


def test_routine_inspections_and_failed_checks_are_quiet(run, follow):
    run(permit(ISSUED, claim("latest_inspection", "2026-02-01")))
    inbox = follow(1)
    run(permit(ISSUED, claim("latest_inspection", "2026-05-01")))
    run(errors={"city": "HTTP 503"})
    assert inbox() == []


def test_a_small_slip_is_quiet_and_a_large_one_is_not(run, follow):
    def plan(key, when, day):
        return doc("district", key, claim("completed", when, "planned"), permit="P1", published=date(2026, 1, day))
    papers = [permit(ISSUED), plan("a", "2027-05-01", 1)]
    run(*papers)
    inbox = follow(1)
    papers.append(plan("b", "2027-05-08", 2))
    run(*papers)
    assert inbox() == []
    papers.append(plan("c", "December 2027", 3))
    run(*papers)
    assert inbox() == ["Planned completion moved from May 8, 2027 to December 2027"]


def test_a_withdrawn_milestone_alerts_again_if_it_is_confirmed_after_all(run, follow):
    run(permit(ISSUED))
    inbox = follow(1)
    for claims in ([ISSUED, DONE], [ISSUED], [ISSUED, DONE]):
        run(permit(*claims))
    assert inbox() == ["Final inspection approved, May 10, 2026",
                       "Status changed from Construction complete to Permitted",
                       "Final inspection approved, May 10, 2026"]


def test_following_one_project_is_silent_about_the_others(run, follow):
    run(permit(ISSUED))
    inbox = follow(1)
    other = doc("city", "P2", ISSUED, permit="P2", record=True, seed=seed("Water plant", "P2"))
    run(permit(ISSUED), other)
    assert inbox() == []


def test_a_filter_covers_new_projects_in_its_area_and_type(run, follow):
    schools = follow(type="school", bbox=[-118.1, 33.9, -117.9, 34.1])
    elsewhere, hospitals = follow(bbox=[-119, 33, -118.5, 33.5]), follow(type="health")
    run(permit(ISSUED))
    assert schools() == ["Now tracking: New Gym"]
    assert elsewhere() == hospitals() == []


def test_a_stage_filter_alerts_on_the_crossing_only(run, follow):
    run(permit(ISSUED))
    inbox = follow(stage="construction")
    run(permit(ISSUED, claim("plans_approved", "2025-12-01")))
    assert inbox() == []
    run(permit(ISSUED, STARTED))
    assert len(inbox()) == 1
    run(permit(ISSUED, STARTED, DONE))
    assert len(inbox()) == 1


@pytest.mark.parametrize("bad", [{}, {"type": "castle"}, {"stage": "soon"}, {"bbox": [1, 2, 3]}, {"bbox": [2, 1, 1, 2]}, {"sql": "1"}])
def test_unusable_filters_are_refused(bad):
    with pytest.raises((ValueError, TypeError)):
        alerts.clean_filter(bad)
