from datetime import date

import pytest

from civicscope.identity import Identity
from civicscope.refresh import RefreshBusy

from .helpers import claim, doc, one, rows, seed

PERMIT = dict(permit="P1", record=True, seed=seed("New Gym", "P1", facility="Alta High School"))


def permit(*claims, **kw):
    return doc("city", "P1", *claims, **{**PERMIT, **kw})


def status(conn):
    return one(conn, "SELECT stage FROM projects")


def test_refreshing_twice_changes_nothing(conn, run):
    papers = [permit(claim("permit_issued", "2026-01-10")),
              doc("district", "n1", claim("construction_started", "2026-02-01"), permit="P1"),
              doc("paper", "t1", claim("construction_started", "February 2026"), permit="P1")]
    first = run(*papers)
    assert first["new_projects"] == 1 and first["changes"] > 0
    snapshot = [rows(conn, f"SELECT * FROM {t}") for t in ("events", "claims", "document_revisions", "projects_geo")]
    for _ in range(3):
        again = run(*papers)
        assert (again["changes"], again["changed_documents"], again["new_projects"]) == (0, 0, 0)
    assert snapshot == [rows(conn, f"SELECT * FROM {t}") for t in ("events", "claims", "document_revisions", "projects_geo")]
    assert one(conn, "SELECT COUNT(*) FROM events") == 2


def test_a_changed_record_revises_the_event_and_keeps_the_old_reading(conn, run):
    run(permit(claim("permit_issued", "2026-01-10")))
    event = one(conn, "SELECT id FROM events")
    run(permit(claim("permit_issued", "2026-01-12")))
    assert rows(conn, "SELECT id, date_start FROM events") == [{"id": event, "date_start": "2026-01-12"}]
    assert one(conn, "SELECT COUNT(*) FROM document_revisions") == 2
    assert [r["state"] for r in rows(conn, "SELECT state FROM claims ORDER BY id")] == ["superseded", "accepted"]


def test_a_value_that_leaves_the_register_is_withdrawn(conn, run):
    run(permit(claim("permit_issued", "2026-01-10"), claim("occupancy", "2026-05-10")))
    assert status(conn) == "occupancy"
    run(permit(claim("permit_issued", "2026-01-10")))
    assert status(conn) == "permitted"
    assert one(conn, "SELECT COUNT(*) FROM changes WHERE kind = 'retracted'") == 1


def test_a_published_statement_stays_when_its_page_changes(conn, run):
    run(permit(claim("permit_issued", "2026-01-10")), doc("district", "n1", claim("opened", "2026-05-20"), permit="P1"))
    run(permit(claim("permit_issued", "2026-01-10")), doc("district", "n1", permit="P1", content="Page moved"))
    assert status(conn) == "open"


def test_a_failed_source_changes_nothing_and_is_recorded_as_failed(conn, run):
    run(permit(claim("permit_issued", "2026-01-10")))
    before = rows(conn, "SELECT * FROM events"), status(conn)
    result = run(permit(claim("permit_issued", "2026-01-10")), errors={"city": "HTTP 503"})
    assert result["status"] == "partial" and result["changes"] == 0
    assert (rows(conn, "SELECT * FROM events"), status(conn)) == before
    assert one(conn, "SELECT outcome FROM source_checks WHERE source_id = 'city' ORDER BY id DESC") == "failed"


def test_a_plan_passing_its_date_is_noticed_without_any_new_document(conn, run):
    papers = [permit(claim("permit_issued", "2026-01-10")),
              doc("district", "n1", claim("opened", "May 2026", "planned"), permit="P1")]
    run(*papers, today=date(2026, 5, 31))
    assert one(conn, "SELECT state FROM events WHERE track = 'planned'") == "open"
    assert run(*papers, today=date(2026, 6, 1))["changes"] == 1
    assert one(conn, "SELECT state FROM events WHERE track = 'planned'") == "overdue"
    assert status(conn) == "permitted"
    assert run(*papers, today=date(2026, 6, 2))["changes"] == 0


def test_something_done_in_the_future_waits_for_a_person(conn, run):
    run(permit(claim("permit_issued", "2026-01-10"), claim("occupancy", "2027-01-01")))
    assert status(conn) == "permitted"
    assert one(conn, "SELECT COUNT(*) FROM review_items WHERE kind = 'claim'") == 1


def test_a_claim_whose_words_are_not_in_the_document_is_refused(conn, run):
    with pytest.raises(ValueError, match="not supported"):
        run(permit(claim("permit_issued", "2026-01-10"), content="Something else"))
    assert one(conn, "SELECT COUNT(*) FROM claims") == 0
    assert one(conn, "SELECT status FROM runs ORDER BY id DESC") == "failed"


def test_an_unclear_document_is_asked_about_once(conn, run):
    papers = [permit(claim("permit_issued", "2026-01-10")),
              doc("city", "P2", claim("permit_issued", "2026-01-10"), permit="P2", record=True,
                  seed=seed("Gym HVAC", "P2", facility="Alta High School")),
              doc("paper", "t1", claim("construction_started", "2026-05-01"),
                  identity=Identity(title="Alta High School gym"))]
    for _ in range(2):
        run(*papers)
    assert one(conn, "SELECT COUNT(*) FROM review_items WHERE kind = 'match'") == 1
    assert one(conn, "SELECT COUNT(*) FROM claims WHERE project_id IS NULL") == 1


def test_a_settled_match_is_not_reopened_by_a_similar_newcomer(conn, run):
    story = doc("paper", "t1", claim("construction_started", "2026-05-01"), identity=Identity(title="Alta High School gym"))
    run(permit(claim("permit_issued", "2026-01-10")), story)
    owner = one(conn, "SELECT project_id FROM claims WHERE milestone = 'construction_started'")
    assert owner is not None
    rival = doc("city", "P2", claim("permit_issued", "2026-03-10"), permit="P2", record=True,
                seed=seed("Gym HVAC", "P2", facility="Alta High School"))
    run(permit(claim("permit_issued", "2026-01-10")), rival, story)
    assert one(conn, "SELECT COUNT(*) FROM review_items WHERE document_id = (SELECT id FROM documents WHERE external_key = 't1')") == 0
    assert one(conn, "SELECT project_id FROM claims WHERE milestone = 'construction_started'") == owner


def test_a_date_that_only_gets_more_exact_is_not_a_delay(conn, run):
    def plan(when):
        return doc("district", when, claim("opened", when, "planned"), permit="P1",
                   published=date(2026, 1, 1) if "fall" in when else date(2026, 2, 1))
    base = permit(claim("permit_issued", "2026-01-10"))
    run(base, plan("fall 2027"))
    run(base, plan("fall 2027"), plan("September 25, 2027"))
    change, = rows(conn, "SELECT kind, summary FROM changes WHERE run_id = 2")
    assert change == {"kind": "forecast_refined",
                      "summary": "Planned opening now given as Sep 25, 2027 (was fall 2027)"}


def test_two_refreshes_cannot_overlap_but_a_dead_one_does_not_block_for_long(conn, run):
    conn.execute("INSERT INTO runs (kind, started_at) VALUES ('refresh', strftime('%Y-%m-%dT%H:%M:%S+00:00', 'now'))")
    with pytest.raises(RefreshBusy):
        run()
    conn.execute("UPDATE runs SET started_at = strftime('%Y-%m-%dT%H:%M:%S+00:00', 'now', '-11 minutes')")
    assert run()["status"] == "ok"
    assert one(conn, "SELECT status FROM runs ORDER BY id") == "failed"


def test_a_statement_on_an_undated_page_says_when_it_was_read_not_when_it_was_made(conn, run):
    plan = [claim("opened", when, "planned", quote=f"to open {when}", **kw) for when, kw in (
        ("fall 2026", {"stated_on": date(2026, 3, 5), "qualifier": "a"}), ("spring 2027", {"qualifier": "b"}))]
    run(doc("district", "page", *plan, seed=seed("New Gym", "P1"), permit="P1"))
    assert rows(conn, "SELECT stated_on, undated FROM claims ORDER BY qualifier") == [
        {"stated_on": "2026-03-05", "undated": 0},  # the page dates this entry itself
        {"stated_on": "2026-06-01", "undated": 1}]  # known only from the day it was read


def test_the_publication_date_counts_as_the_statement_date(conn, run):
    run(doc("district", "n1", claim("opened", "fall 2026", "planned"), published=date(2026, 2, 1),
            seed=seed("New Gym", "P1"), permit="P1"))
    assert rows(conn, "SELECT stated_on, undated FROM claims") == [{"stated_on": "2026-02-01", "undated": 0}]
