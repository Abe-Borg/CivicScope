import pytest

from civicscope import curation
from civicscope.identity import Identity

from .helpers import claim, doc, one, rows, seed

WHO = "tester"


@pytest.fixture
def two(conn, run):
    """Two projects at one school, and a news story that could be about either."""
    papers = [doc("city", p, claim("permit_issued", "2026-01-10", quote=f"{p} issued 2026-01-10"), permit=p, record=True,
                  seed=seed(title, p, facility="Alta High School")) for p, title in (("P1", "New Gym"), ("P2", "Gym HVAC"))]
    papers.append(doc("paper", "story", claim("construction_started", "2026-05-01"), identity=Identity(title="Alta High School gym")))
    again = lambda *more: run(*papers, *more)
    again()
    ids = {r["title"]: r["id"] for r in rows(conn, "SELECT id, title FROM projects")}
    return ids["New Gym"], ids["Gym HVAC"], again


def evidence(**kw):
    return {"publisher": "Alta Schools", "role": "owner", "title": "Board minutes", "url": "https://example.org/minutes",
            "published": "2026-05-20", "quote": "The gym opened to students on May 18, 2026.", "milestone": "opened",
            "modality": "actual", "date": "2026-05-18", "date_kind": "on"} | kw


def stage(conn, project_id):
    return one(conn, "SELECT stage FROM projects WHERE id = ?", project_id)


def test_a_manual_project_starts_with_no_status_and_gets_one_from_evidence(conn):
    project = curation.add_project(conn, WHO, {"title": "Fire Station 9", "project_type": "civic"})
    assert stage(conn, project) == "unverified"
    curation.add_evidence(conn, WHO, project, evidence())
    assert stage(conn, project) == "open"
    assert one(conn, "SELECT COUNT(*) FROM corrections") == 2


def test_press_evidence_added_by_hand_still_only_reports(conn):
    project = curation.add_project(conn, WHO, {"title": "Fire Station 9"})
    curation.add_evidence(conn, WHO, project, evidence(role="press", publisher="Times"))
    assert stage(conn, project) == "unverified"
    assert one(conn, "SELECT state FROM events") == "reported"


@pytest.mark.parametrize("change, words", [
    ({"date": "2027-01-01"}, "future"), ({"date": "soonish"}, "not understood"),
    ({"modality": "planned", "date": None}, "needs a date"), ({"milestone": "latest_inspection"}, "milestone"),
    ({"role": "wizard"}, "published")])
def test_unusable_evidence_is_refused_with_a_reason(conn, run, change, words):
    run()  # a refresh fixes 'today' for nothing here; live data uses the real date
    project = curation.add_project(conn, WHO, {"title": "Fire Station 9"})
    if change.get("date") == "2027-01-01":
        change = {"date": "2099-01-01"}
    with pytest.raises(curation.CurationError, match=words):
        curation.add_evidence(conn, WHO, project, evidence(**change))
    assert one(conn, "SELECT COUNT(*) FROM documents") == 0


def test_adding_a_project_that_is_already_tracked_is_questioned(conn, two):
    with pytest.raises(curation.Duplicate) as caught:
        curation.add_project(conn, WHO, {"title": "New Gym", "facility": "Alta High School"})
    assert caught.value.candidates[0]["title"] == "New Gym"
    with pytest.raises(curation.Duplicate):  # a misplaced pin must not hide it
        curation.add_project(conn, WHO, {"title": "New Gym", "facility": "Alta High School", "lat": 10.0, "lon": 10.0})
    assert curation.add_project(conn, WHO, {"title": "New Gym", "facility": "Alta High School"}, force=True)


def test_answering_a_match_question_applies_to_the_waiting_claims_and_sticks(conn, two):
    gym, hvac, again = two
    item = one(conn, "SELECT id FROM review_items WHERE status = 'open'")
    curation.answer_review(conn, WHO, item, "assign", hvac)
    assert one(conn, "SELECT project_id FROM claims WHERE milestone = 'construction_started'") == hvac
    assert again()["changes"] == 0
    assert one(conn, "SELECT COUNT(*) FROM review_items WHERE status = 'open'") == 0
    with pytest.raises(curation.CurationError, match="already"):
        curation.answer_review(conn, WHO, item, "assign", gym)


def test_moving_a_document_repairs_both_projects_and_outlasts_the_next_refresh(conn, two):
    gym, hvac, again = two
    story = one(conn, "SELECT id FROM documents WHERE external_key = 'story'")
    curation.answer_review(conn, WHO, one(conn, "SELECT id FROM review_items"), "assign", hvac)
    curation.move_document(conn, WHO, story, "", hvac, gym, "wrong project")
    again()
    owner = "SELECT project_id FROM events WHERE milestone = 'construction_started'"
    assert [r["project_id"] for r in rows(conn, owner)] == [gym]


def test_a_rejected_event_stays_rejected_and_can_be_restored(conn, two):
    gym, _, again = two
    event = one(conn, "SELECT id FROM events WHERE project_id = ?", gym)
    with pytest.raises(curation.CurationError, match="why"):
        curation.judge_event(conn, WHO, event, "rejected", " ")
    curation.judge_event(conn, WHO, event, "rejected", "clerical error")
    again()
    assert stage(conn, gym) == "unverified"
    curation.restore_claim(conn, WHO, one(conn, "SELECT id FROM claims WHERE verdict = 'rejected'"))
    assert stage(conn, gym) == "permitted"


def test_a_failed_correction_leaves_no_trace(conn, two):
    before = one(conn, "SELECT COUNT(*) FROM runs"), one(conn, "SELECT COUNT(*) FROM corrections")
    with pytest.raises(curation.CurationError):
        curation.judge_event(conn, WHO, 9999, "confirmed", "because")
    assert before == (one(conn, "SELECT COUNT(*) FROM runs"), one(conn, "SELECT COUNT(*) FROM corrections"))


def test_merging_keeps_evidence_names_numbers_and_old_links(conn, two):
    gym, hvac, again = two
    old_slug = one(conn, "SELECT slug FROM projects WHERE id = ?", hvac)
    curation.merge_projects(conn, WHO, hvac, gym, "same job")
    assert one(conn, "SELECT about FROM corrections ORDER BY id DESC") == "Gym HVAC into New Gym"
    assert again()["new_projects"] == 0
    assert one(conn, "SELECT COUNT(*) FROM projects WHERE merged_into IS NULL") == 1
    assert {r["value"] for r in rows(conn, "SELECT value FROM project_identifiers WHERE project_id = ?", gym)} == {"P1", "P2"}
    from civicscope.queries import find_project, list_projects
    from .helpers import TODAY
    assert find_project(conn, old_slug)["id"] == gym
    assert [p["id"] for p in list_projects(conn, TODAY, q="hvac")] == [gym]


def test_editing_a_name_keeps_the_old_one_findable_and_never_touches_status(conn, two):
    gym, _, _ = two
    curation.edit_project(conn, WHO, gym, {"title": "Smith Fieldhouse", "stage": "open"})
    assert stage(conn, gym) == "permitted"
    assert one(conn, "SELECT name FROM project_aliases WHERE project_id = ?", gym) == "New Gym"
