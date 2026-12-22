import pytest
from fastapi.testclient import TestClient

from civicscope.api import create_app
from civicscope.connectors.demo import load_scenario
from civicscope.db import connect
from civicscope.refresh import install_region, refresh


@pytest.fixture
def make(settings):
    conn = connect(settings.db_path)
    install_region(conn, load_scenario(), demo=True)
    refresh(conn, settings)
    conn.close()

    def go(client=("127.0.0.1", 5000), base="http://localhost", **changes):
        for name, value in changes.items():
            setattr(settings, name, value)
        return TestClient(create_app(settings), base_url=base, client=client)
    return go


@pytest.fixture
def web(make):
    return make()


def test_search_filters_and_map_area(web):
    get = lambda **q: [p["title"] for p in web.get("/api/projects", params=q).json()]
    assert len(get()) == 5
    assert get(q="hospital") == ["Patient Tower"]
    assert get(type="civic") == ["Main Library Replacement"]
    assert get(group="halted") == ["Main Library Replacement"]
    assert len(get(q="alta serena high")) == 2
    assert get(q='"; DROP TABLE projects; --') == []
    assert get(bbox="0,0,1,1") == []
    assert web.get("/api/projects", params={"bbox": "1,2,3"}).status_code == 400
    assert web.get("/api/projects", params={"bbox": "nan,nan,nan,nan"}).status_code == 400


def test_profile_document_and_missing_pages(web):
    profile = web.get("/api/projects/patient-tower").json()
    assert profile["basis"]["date_kind"] == "by"
    document = profile["events"][0]["evidence"][0]["document_id"]
    assert web.get(f"/api/documents/{document}").json()["revisions"]
    assert web.get("/api/projects/nowhere").status_code == 404
    assert web.get("/api/documents/999").status_code == 404


def test_following_needs_no_account_and_is_private_to_the_browser(web, make):
    project = web.get("/api/projects/patient-tower").json()["id"]
    first = web.post("/api/follows", json={"project_id": project})
    assert first.status_code == 201 and "httponly" in first.headers["set-cookie"].lower()
    web.post("/api/follows", json={"project_id": project})
    mine = web.get("/api/follows").json()
    assert [f["label"] for f in mine["follows"]] == ["Patient Tower, Alta Serena Community Hospital"]
    stranger = make()
    assert stranger.get("/api/follows").json()["follows"] == []
    stranger.delete(f"/api/follows/{first.json()['id']}")
    assert len(web.get("/api/follows").json()["follows"]) == 1

    web.post("/api/refresh", json={})
    wait_for_refresh(web, 2)
    inbox = web.get("/api/follows").json()
    assert inbox["unread"] == 1 and inbox["alerts"][0]["headline"] == "Final inspection approved, Jun 2, 2026"
    assert web.cookies["cs_follower"] not in inbox["feed"]
    feed = stranger.get(inbox["feed"])
    assert "Certificate of occupancy issued" in feed.text and feed.headers["content-type"].startswith("application/atom")
    web.post("/api/alerts/read", json={})
    assert web.get("/api/follows").json()["unread"] == 0


def wait_for_refresh(web, run_id):
    import time
    for _ in range(100):
        state = web.get("/api/refresh").json()
        if state["id"] >= run_id and state["status"] != "running":
            return state
        time.sleep(0.05)
    raise AssertionError("The refresh did not finish.")


@pytest.mark.parametrize("body", [{}, {"project_id": 1, "filter": {"type": "school"}}, {"filter": {}},
                                  {"filter": {"type": "castle"}}, {"filter": {"bbox": ["a", 0, 1, 1]}}])
def test_unusable_follows_are_refused(web, body):
    assert web.post("/api/follows", json=body).status_code == 400


EDITS = [("post", "/api/projects", {"title": "Fire Station 9"}), ("patch", "/api/projects/1", {"title": "Renamed"}),
         ("post", "/api/refresh", {}), ("get", "/api/review", None), ("post", "/api/events/1/verdict", {"verdict": None}),
         ("post", "/api/editor/check", {})]


def attempt(web, headers=None):
    return [web.request(m, u, json=b, headers=headers).status_code for m, u, b in EDITS]


def test_the_local_user_can_edit_and_nobody_else_can(make):
    assert make().post("/api/editor/check", json={}).status_code == 200
    assert set(attempt(make(client=("192.168.1.20", 5000)))) == {403}
    # A reverse proxy on this computer makes strangers look local.
    assert set(attempt(make(), {"X-Forwarded-For": "203.0.113.9"})) == {403}


def test_a_shared_site_needs_the_editor_key(make):
    web = make(editor_key="correct horse", allowed_hosts=["civic.example"], base="http://civic.example")
    assert web.get("/api/projects").status_code == 200
    assert set(attempt(web)) == {403}
    assert set(attempt(web, {"X-Editor-Key": "wrong"})) == {403}
    assert web.post("/api/editor/check", json={}, headers={"X-Editor-Key": "correct horse"}).status_code == 200


def test_other_sites_cannot_act_through_the_browser(web):
    post = lambda **h: web.post("/api/projects", json={"title": "Fire Station 9"}, headers=h).status_code
    assert post(Origin="https://evil.example") == 403
    assert web.post("/api/refresh", content="x=1", headers={"Content-Type": "application/x-www-form-urlencoded"}).status_code == 415
    assert web.get("/api/meta", headers={"Host": "evil.example"}).status_code == 400  # DNS rebinding
    assert post(Origin="http://localhost") == 201


def test_a_duplicate_is_questioned_and_bad_input_is_refused(web):
    copy = {"title": "Patient Tower", "facility": "Alta Serena Community Hospital"}
    answer = web.post("/api/projects", json=copy)
    assert answer.status_code == 409 and answer.json()["candidates"][0]["title"] == "Patient Tower"
    assert web.post("/api/projects", json=copy | {"force": True}).status_code == 201
    assert web.post("/api/projects", json={"title": "A place", "lat": 200}).status_code == 422
    assert web.post("/api/projects", json={"title": "A place", "stage": "open"}).status_code == 422
    assert web.post("/api/projects/1/evidence", json={"publisher": "X Y", "role": "owner", "title": "Page", "url": "javascript:alert(1)",
        "quote": "It is open now", "milestone": "opened", "modality": "actual"}).status_code == 422


def test_the_page_may_only_load_its_own_scripts(web):
    page = web.get("/")
    assert "CivicScope" in page.text
    policy = page.headers["content-security-policy"]
    assert "default-src 'self'" in policy and "script-src" not in policy and "frame-ancestors 'none'" in policy
    assert web.get("/static/js/app.js").headers["content-type"].startswith("text/javascript")
