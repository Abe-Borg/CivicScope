"""The Los Angeles connectors, against a stand-in for the city's portal and the web."""

import json
from datetime import date

import httpx
import pytest

from civicscope.connectors.base import SourceBlocked, SourceError
from civicscope.connectors.ladbs import LadbsConnector
from civicscope.connectors.pages import PagesConnector, page_text, read_page
from civicscope.fetch import PoliteClient
from civicscope.refresh import install_region, load_region, refresh
from civicscope.vocab import MILESTONES, PROJECT_TYPES, ROLE_LABELS

from .helpers import one, rows

TODAY = date(2026, 6, 1)
P1 = "22010-10000-00001"


def permit(number=P1, **kw):
    return {"permit_nbr": number, "primary_address": "100 W MAIN ST", "use_desc": "Gymnasium", "permit_type": "Bldg-New",
            "submitted_date": "2022-01-05T00:00:00.000", "issue_date": "2023-02-01T00:00:00.000", "status_desc": "Issued",
            "status_date": "2023-02-01T00:00:00.000", "valuation": "9000000", "lat": "34.05", "lon": "-118.25", "cpa": "Hollywood",
            "work_desc": "NEW GYMNASIUM ATTN KEVIN M", "refresh_time": "2026-05-31T00:00:00.000"} | kw


def visit(kind, result, first, last=None, number=P1):
    return {"permit": number.replace("-", " "), "inspection": kind, "inspection_result": result, "visits": "2",
            "first_date": f"{first}T00:00:00.000", "last_date": f"{last or first}T00:00:00.000"}


class Portal:
    def __init__(self, permits=(), applications=(), inspections=(), cofo=(), broken=None):
        self.data = {"pi9x-tg5x": list(permits), "gwh9-jnip": list(applications),
                     "9w5z-rg2h": list(inspections), "3f9m-afei": list(cofo)}
        self.broken, self.asked = broken or {}, []

    def __call__(self, request: httpx.Request) -> httpx.Response:
        if request.url.path == "/robots.txt":
            return httpx.Response(200, text="User-agent: *\nDisallow: /private")
        dataset = request.url.path.split("/")[-1].removesuffix(".json")
        self.asked.append((dataset, dict(request.url.params)))
        if dataset in self.broken:
            return httpx.Response(self.broken[dataset])
        return httpx.Response(200, json=self.data[dataset])


def client(handler) -> PoliteClient:
    return PoliteClient(transport=httpx.MockTransport(handler), sleep=lambda s: None)


@pytest.fixture
def city(conn, settings, tmp_path):
    from civicscope.db import connect
    live = connect(tmp_path / "la.db")
    region = load_region("los_angeles") | {"pages": []}
    install_region(live, region)

    def go(portal, today=TODAY):
        return refresh(live, settings, connectors=[LadbsConnector(region, client(portal))], today=today)
    go.conn = live
    yield go
    live.close()


def stage(city):
    return one(city.conn, "SELECT stage FROM projects")


def test_a_building_is_followed_from_permit_to_occupancy(city):
    city(Portal([permit()]))
    assert stage(city) == "permitted"
    visits = [visit("Footing/Foundation/Slab", "Partial Approval", "2023-03-01"), visit("Final", "Partial Approval", "2025-01-01")]
    city(Portal([permit()], inspections=visits))
    assert stage(city) == "construction"  # part of a final inspection is not a final approval
    assert "partial approval" in one(city.conn, "SELECT detail FROM events WHERE milestone = 'foundation_inspected'")
    cofo = {"pcis_permit": P1, "cofo_number": "123", "cofo_issue_date": "2025-06-01T00:00:00.000", "latest_status": "CofO Issued",
            "contractors_business_name": "ACME BUILDERS INC"}
    city(Portal([permit()], inspections=visits, cofo=[cofo]))
    assert stage(city) == "occupancy"
    assert one(city.conn, "SELECT COUNT(*) FROM projects") == 1
    assert city(Portal([permit()], inspections=visits, cofo=[cofo]))["changes"] == 0


@pytest.mark.parametrize("row", [
    visit("Pre-Inspection", "Approved", "2023-03-01"),                 # happens before anything is built
    visit("Footing/Foundation/Slab", "Insp Scheduled", "2023-03-01"),  # a booking, not a result
    visit("Footing/Foundation/Slab", "Approved", "2027-03-01"),        # not yet
])
def test_inspection_rows_that_do_not_show_building_work(city, row):
    city(Portal([permit()], inspections=[row]))
    assert stage(city) == "permitted"


def test_a_state_reviewed_hospital_is_not_called_permitted(city):
    city(Portal([permit(use_desc="Hospital", work_desc="ZONING FOR NEW HOSPITAL, OSHPD PLAN CHECK")]))
    assert stage(city) == "approved"


def test_a_close_out_dated_before_the_permit_is_ignored(city):
    city(Portal([permit(status_desc="Permit Finaled", status_date="2020-01-01T00:00:00.000")]))
    assert stage(city) == "permitted"


def test_people_are_neither_requested_nor_kept(city):
    portal = Portal([permit()])
    city(portal)
    asked = json.dumps([p.get("$select", "") for _, p in portal.asked]).lower()
    assert not any(word in asked for word in ("applicant", "first_name", "last_name", "principal", "license"))
    assert "KEVIN" not in json.dumps(rows(city.conn, "SELECT content FROM document_revisions"))


def test_one_dataset_failing_leaves_the_rest_and_says_so(city):
    city(Portal([permit()]))
    city.conn.execute("UPDATE project_checks SET last_success_at = '2026-01-01T00:00:00+00:00'")
    result = city(Portal([permit()], broken={"9w5z-rg2h": 500, "3f9m-afei": 403}))
    assert (result["status"], result["sources_failed"], result["changes"]) == ("partial", 2, 0)
    outcomes = {r["source_id"]: r["last_outcome"] for r in rows(city.conn, "SELECT source_id, last_outcome FROM project_checks")}
    read = {r["source_id"]: r["last_success_at"][:10] for r in rows(city.conn, "SELECT source_id, last_success_at FROM project_checks")}
    assert read["ladbs-inspections"] == "2026-01-01" < read["ladbs-permits"]
    assert outcomes["ladbs-inspections"] == "failed" and outcomes["ladbs-cofo"] == "blocked" and outcomes["ladbs-permits"] == "ok"


# --- web pages ----------------------------------------------------------------------------

PAGE = {"source_id": "colburn", "key": "k", "title": "News", "doc_type": "Press release", "url": "https://owner.example/news",
        "published": "2026-05-01", "permit": P1, "live": True, "claims": [
            {"milestone": "opened", "modality": "planned", "date": "September 25, 2027", "quote": "The hall opens to the public on September 25, 2027."}]}


def test_page_text_leaves_out_scripts_and_menus():
    assert page_text("<nav>Menu</nav><p>One&nbsp;two</p><script>x()</script><div>Three</div>") == "One two\nThree"


def test_new_statements_on_a_watched_page_wait_for_a_person():
    html = "<p>The hall opens to the public on September 25, 2027.</p><p>Construction was completed on May 20, 2026.</p>"
    known, found = read_page(PAGE, html, TODAY).claims
    assert known.certain and (found.milestone, found.certain) == ("completed", False)


def test_words_that_vanish_from_a_page_are_reported_missing():
    document = read_page(PAGE, "<p>Welcome</p>", TODAY)
    assert document.claims == [] and document.missing_quotes == [PAGE["claims"][0]["quote"]]


def test_only_quoted_sentences_are_stored():
    html = f"<p>A long article nobody needs copied.</p><p>{PAGE['claims'][0]['quote']}</p>"
    assert read_page(PAGE, html, TODAY).content == PAGE["claims"][0]["quote"]


def test_a_page_failure_is_kept_to_its_own_source(conn):
    pages = PagesConnector({"pages": [PAGE, PAGE | {"source_id": "other", "url": "https://other.example/x"}]},
                           client(lambda r: httpx.Response(404 if r.url.path == "/robots.txt" else 500 if r.url.host == "other.example" else 200, text="hi")))
    pages.prefetch()
    assert {b.source_id: b.error for b in pages.batches(conn, TODAY)} == {"colburn": None, "other": "News: HTTP 500"}


# --- manners ------------------------------------------------------------------------------


def respond(robots="", status=200, calls=None):
    def handler(request):
        if request.url.path == "/robots.txt":
            return httpx.Response(200, text=robots) if isinstance(robots, str) else httpx.Response(robots)
        if calls is not None:
            calls.append(request)
        return httpx.Response(status, text="ok")
    return handler


def test_robots_txt_is_obeyed_without_asking_for_the_page():
    calls = []
    with pytest.raises(SourceBlocked):
        client(respond("User-agent: *\nDisallow: /private", calls=calls)).get("https://a.example/private/x")
    assert calls == []


def test_unreadable_rules_are_not_permission():
    with pytest.raises(SourceError):
        client(respond(503)).get("https://a.example/x")


def test_a_refusal_is_final_and_a_hiccup_is_retried():
    refused, busy = [], []
    with pytest.raises(SourceBlocked):
        client(respond(status=403, calls=refused)).get("https://a.example/x")
    with pytest.raises(SourceError):
        client(respond(status=503, calls=busy)).get("https://a.example/x")
    assert (len(refused), len(busy)) == (1, 3)


def test_a_requested_crawl_delay_is_kept():
    waits = []
    polite = PoliteClient(transport=httpx.MockTransport(respond("User-agent: *\nCrawl-delay: 10")), sleep=waits.append)
    polite.get("https://a.example/1")
    polite.get("https://a.example/2")
    assert waits and max(waits) > 9


def test_the_client_names_itself_and_nobody_else():
    calls = []
    client(respond(calls=calls)).get("https://a.example/x")
    assert calls[0].headers["user-agent"].startswith("CivicScope/") and "@" not in calls[0].headers["user-agent"]


# --- region file --------------------------------------------------------------------------


def test_the_region_file_is_consistent():
    region = load_region("los_angeles")
    sources = {s["id"] for s in region["sources"]}
    assert all(s["role"] in ROLE_LABELS and s["access_basis"] for s in region["sources"])
    assert all(p["project_type"] in PROJECT_TYPES for p in region["projects"].values() if "project_type" in p)
    assert len({p["key"] for p in region["pages"]}) == len(region["pages"])
    for page in region["pages"]:
        assert page["source_id"] in sources and page["url"].startswith("https://")
        for item in page["claims"]:
            assert item["milestone"] in MILESTONES and 8 < len(item["quote"]) <= 600
