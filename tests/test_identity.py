import pytest

from civicscope.identity import Identity, match
from civicscope.ledger import create_project
from civicscope.textnorm import address_key, site_address

from .helpers import seed

HERE = dict(lat=34.0500, lon=-118.2500)


@pytest.fixture
def school(conn):
    """Projects whose names overlap as much as real ones do."""
    make = lambda *a, **kw: create_project(conn, seed(*a, **kw))
    return {
        "gym": make("Gymnasium", "2231", facility="Alta High School", address="2400 Mesa Road", **HERE),
        "hvac": make("Gymnasium HVAC Modernization", "2304", facility="Alta High School", address="2400 Mesa Road", **HERE),
        "middle": make("Gymnasium", "2317", facility="Alta Middle School", address="815 Olive Street", lat=34.0600, lon=-118.2400),
    }


def test_an_official_number_settles_it(conn, school):
    found = match(conn, Identity("Something else entirely", identifiers=[("permit", "2304")]))
    assert (found.decision, found.project_id) == ("matched", school["hvac"])


def test_school_level_keeps_near_identical_names_apart(conn, school):
    found = match(conn, Identity("Alta Middle School Gymnasium"))
    assert (found.decision, found.project_id) == ("matched", school["middle"])
    assert school["gym"] not in [c.project_id for c in found.candidates]


def test_two_projects_at_one_facility_are_a_question_not_a_guess(conn, school):
    found = match(conn, Identity("Alta High School gymnasium work"))
    assert found.decision == "ambiguous"
    assert {c.project_id for c in found.candidates} == {school["gym"], school["hvac"]}


def test_a_new_official_number_never_joins_a_project_by_itself(conn, school):
    found = match(conn, Identity("Gymnasium", "Alta Middle School", "815 Olive St", identifiers=[("permit", "9999")]))
    assert found.decision == "ambiguous" and found.project_id is None


def test_a_record_citing_a_tracked_number_is_a_question(conn, school):
    found = match(conn, Identity("Tower crane", identifiers=[("permit", "7")], mentions=[("permit", "2231")]))
    assert found.decision == "ambiguous" and found.candidates[0].project_id == school["gym"]


def test_building_letters_keep_siblings_apart(conn):
    a = create_project(conn, seed("Parish hall, Building A", "1", address="14061 W Roscoe Blvd", **HERE))
    create_project(conn, seed("Arts center, Building B", "2", address="14061 W Roscoe Blvd", **HERE))
    found = match(conn, Identity("Parish hall, Building A", address="14061 Roscoe Boulevard", **HERE))
    assert (found.decision, found.project_id) == ("matched", a)
    assert len(found.candidates) == 1


def test_the_same_name_across_town_is_a_different_place(conn):
    create_project(conn, seed("Public library", "1", facility="Main Library", **HERE))
    assert match(conn, Identity("Public library", "Main Library", lat=34.10, lon=-118.25)).decision == "none"


def test_nothing_similar_is_no_match(conn, school):
    assert match(conn, Identity("Wastewater digester replacement")).decision == "none"


@pytest.mark.parametrize("address, key, site", [
    ("14061 W Roscoe Boulevard, Building B", "14061 roscoe blvd", "14061 W Roscoe Boulevard"),
    ("6055 W Center Dr 1-386", "6055 center dr", "6055 W Center Dr"),
    ("6000-6032 W San Vicente Blvd", "6000 san vicente blvd", "6000-6032 W San Vicente Blvd"),
    ("1950 S Avenue of the Stars", "1950 ave of the stars", "1950 S Avenue of the Stars"),
    ("123 N Avenue 50", "123 ave 50", "123 N Avenue 50"),
    ("Corner of 5th and Main", "", "Corner of 5th and Main"),
])
def test_addresses_are_compared_by_street_and_number(address, key, site):
    assert (address_key(address), site_address(address)) == (key, site)
