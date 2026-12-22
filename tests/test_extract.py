from datetime import date

import pytest

from civicscope.connectors.base import is_verbatim
from civicscope.extract import extract

STATED = date(2026, 6, 9)


def read(text):
    return [(c.milestone, c.modality, c.date and c.date.label(), c.certain) for c in extract(text, STATED)]


@pytest.mark.parametrize("text, expected", [
    ("Construction began on February 10, 2025.", ("construction_started", "actual", "Feb 10, 2025", True)),
    ("The center is scheduled to open in fall 2027.", ("opened", "planned", "fall 2027", True)),
    ("Completion is anticipated in August 2026.", ("completed", "planned", "August 2026", True)),
    ("The certificate of occupancy was issued on June 1, 2026.", ("occupancy", "actual", "Jun 1, 2026", True)),
    ("Crews topped out the steel frame on October 3, 2025.", ("topped_out", "actual", "Oct 3, 2025", True)),
])
def test_plain_statements_are_read(text, expected):
    assert read(text) == [expected]


@pytest.mark.parametrize("text", [
    "Construction has not started.",
    "If the bond passes, construction will begin in 2027.",
    "The gym could open in fall 2027.",
    "The gym officially opened on June 20, 2026.",  # stated as done, but dated after the document
    "The new gym will open soon.",                   # not a schedule
    "No certificate of occupancy has been issued.",
    "Staff recommended that the board approve the project.",
    "Construction was originally proposed to start in 2025.",
])
def test_negated_conditional_hedged_or_vague_statements_yield_nothing(text):
    assert read(text) == []


def test_the_word_may_is_a_hedge_but_the_month_is_not():
    assert read("The gym may open in 2027.") == []
    assert read("The gym will open in May 2027.") == [("opened", "planned", "May 2027", True)]


def test_an_undated_statement_is_dated_no_later_than_the_document():
    found, = extract("Construction is now under way.", STATED)
    assert (found.date.start, found.date_kind) == (STATED, "by")


def test_a_doubtful_date_is_sent_to_a_person():
    found, = extract("Built between 2021 and 2024, the hall officially opened.", STATED)
    assert not found.certain


def test_headings_keep_projects_apart():
    text = ("ITEM 7.1: High School Gymnasium (Project No. 2231)\nConstruction began on February 10, 2025.\n"
            "ITEM 7.2: Middle School Gymnasium (Project No. 2317)\nThe Board approved the project on June 9, 2026.")
    found = {c.subject: c.milestone for c in extract(text, STATED)}
    assert found == {"High School Gymnasium (Project No. 2231)": "construction_started",
                     "Middle School Gymnasium (Project No. 2317)": "approved"}


def test_every_quote_is_in_the_document():
    text = "The Board awarded the contract to Oak Builders on June 9, 2026. Completion is expected in fall 2027."
    found = extract(text, STATED)
    assert len(found) == 2
    assert all(is_verbatim(c.quote, text) for c in found)
