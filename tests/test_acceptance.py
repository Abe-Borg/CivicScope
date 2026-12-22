"""The brief's test of a successful first release, on the synthetic Alta Serena story.

"Demonstrate several projects with overlapping names, distinct facilities, a planned
milestone that has not occurred, and a confirmed milestone supported by a primary source.
Refresh the data and prove the app recognizes a new verified event without duplicating old
events or falsely advancing the project status."
"""

import json

import pytest

from civicscope import alerts, queries
from civicscope.config import Settings
from civicscope.connectors.demo import load_scenario
from civicscope.db import connect
from civicscope.refresh import install_region, refresh, today_for

from .helpers import one, rows


class Story:
    def __init__(self, path):
        self.settings = Settings(db_path=path)
        self.conn = connect(path)
        install_region(self.conn, load_scenario(), demo=True)

    def refresh(self):
        return refresh(self.conn, self.settings)

    def profile(self, title, facility):
        project = one(self.conn, "SELECT p.id FROM projects p JOIN facilities f ON f.id = p.facility_id "
                                 "WHERE p.title = ? AND f.name LIKE ?", title, f"%{facility}%")
        return queries.profile(self.conn, self.settings, project, today_for(self.conn))


@pytest.fixture
def story(tmp_path):
    s = Story(tmp_path / "demo.db")
    s.refresh()
    yield s
    s.conn.close()


def labels(profile, state):
    return [e["label"] for e in profile["events"] if e["state"] == state]


def test_overlapping_names_and_distinct_facilities_stay_separate(story):
    found = queries.list_projects(story.conn, today_for(story.conn), q="gymnasium")
    assert {(p["title"], p["facility"]) for p in found} == {
        ("Gymnasium and Performing Arts Center", "Alta Serena High School"),
        ("Gymnasium HVAC Modernization", "Alta Serena High School"),
        ("Gymnasium", "Alta Serena Middle School")}
    arts = story.profile("Gymnasium and Performing Arts Center", "High School")
    assert [s["title"] for s in arts["siblings"]] == ["Gymnasium HVAC Modernization"]


def test_a_planned_milestone_that_has_not_occurred_is_shown_as_exactly_that(story):
    gym = story.profile("Gymnasium", "Middle School")
    plan, = gym["forecasts"]
    assert (plan["label"], plan["date"], plan["state"]) == ("Construction start", "February 2026", "overdue")
    assert gym["status"] == "Approved"
    assert "Construction under way" not in [e["label"] for e in gym["events"]]


def test_a_confirmed_milestone_leads_to_its_primary_source(story):
    tower = story.profile("Patient Tower", "Hospital")
    permit = next(e for e in tower["events"] if e["label"] == "Building permit issued")
    source, = [c for c in permit["evidence"] if c["confirms"]]
    assert permit["state"] == "confirmed" and source["role"] == "Permitting authority" and source["url"]
    stored = queries.document(story.conn, source["document_id"])["revisions"][0]["content"]
    assert source["quote"] in stored


def test_a_refresh_adds_the_new_verified_event_without_duplicates_or_false_progress(story):
    before = {r["id"]: r for r in rows(story.conn, "SELECT id, project_id, milestone, qualifier, track FROM events")}
    result = story.refresh()
    assert result["status"] == "partial"  # the scenario takes one source offline

    # The new verified event, and the status it supports: cleared for occupancy, not open.
    tower = story.profile("Patient Tower", "Hospital")
    assert "Certificate of occupancy issued" in labels(tower, "confirmed")
    assert tower["status"] == "Cleared for occupancy"
    assert tower["basis"]["source"] == "State building authority"

    # Every earlier event survives once, under the same id.
    after = rows(story.conn, "SELECT id, project_id, milestone, qualifier, track FROM events")
    assert before.items() <= {r["id"]: r for r in after}.items()
    keys = [(r["project_id"], r["track"], r["milestone"], r["qualifier"]) for r in after if r["milestone"] != "approved"]
    assert len(keys) == len(set(keys))
    assert result["new_projects"] == 0

    # A newspaper says the arts center opened. It is recorded, and does not move the status.
    arts = story.profile("Gymnasium and Performing Arts Center", "High School")
    assert labels(arts, "reported") == ["Opened"]
    assert arts["status"] == "Under construction"
    # The owner moved completion. Both dates are kept, in order.
    assert [r["date"] for r in arts["forecasts"][0]["revisions"]] == ["August 2026", "fall 2027"]
    # A second story about the topping out joined the first.
    topped = next(e for e in arts["events"] if e["label"] == "Steel structure topped out")
    assert len(topped["evidence"]) == 2


def test_a_source_that_could_not_be_read_is_not_a_lack_of_progress(story):
    story.refresh()
    library = story.profile("Main Library Replacement", "Library")
    assert library["status"] == "On hold"
    assert library["freshness"]["state"] == "failing"
    assert library["freshness"]["failing"] == ["City building permits"]
    tower = story.profile("Patient Tower", "Hospital")  # does not depend on that source
    assert tower["freshness"]["state"] == "current"


def test_an_ambiguous_story_waits_for_a_person(story):
    story.refresh()
    item, = queries.review_queue(story.conn)
    assert {c["title"] for c in item["candidates"]} == {"Gymnasium and Performing Arts Center", "Gymnasium HVAC Modernization"}
    assert story.profile("Gymnasium HVAC Modernization", "High School")["status"] == "Approved"


def test_the_whole_story_then_silence(story):
    follower, _ = alerts.create_follower(story.conn)
    story.conn.execute("INSERT INTO follows (follower_id, filter, label, created_at) VALUES (?, ?, '', '')",
                       (follower, json.dumps({"bbox": [-120, 35, -119, 36]})))
    story.refresh()
    story.refresh()
    assert story.profile("Patient Tower", "Hospital")["status"] == "Open"
    assert story.profile("Gymnasium", "Middle School")["status"] == "Under construction"
    sent = one(story.conn, "SELECT COUNT(*) FROM alerts")
    assert sent == 4
    for _ in range(3):
        assert story.refresh()["changes"] == 0
    assert one(story.conn, "SELECT COUNT(*) FROM alerts") == sent


def test_every_statement_is_quoted_from_a_stored_document(story):
    from civicscope.connectors.base import is_verbatim
    story.refresh()
    story.refresh()
    found = rows(story.conn, "SELECT c.quote, r.content FROM claims c JOIN document_revisions r ON r.id = c.revision_id")
    assert len(found) > 20
    assert all(is_verbatim(r["quote"], r["content"]) for r in found)
    unsupported = one(story.conn, "SELECT COUNT(*) FROM events WHERE id NOT IN (SELECT event_id FROM claims WHERE event_id IS NOT NULL)")
    assert unsupported == 0
