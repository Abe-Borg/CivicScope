from datetime import date

import pytest

from civicscope.dates import find_dates, parse_date, parse_day


@pytest.mark.parametrize("text, start, end, label", [
    ("on August 19, 2024", date(2024, 8, 19), date(2024, 8, 19), "Aug 19, 2024"),
    ("8/19/2024", date(2024, 8, 19), date(2024, 8, 19), "Aug 19, 2024"),
    ("2024-08-19T00:00:00.000", date(2024, 8, 19), date(2024, 8, 19), "Aug 19, 2024"),
    ("in February 2028", date(2028, 2, 1), date(2028, 2, 29), "February 2028"),
    ("fall 2027", date(2027, 9, 1), date(2027, 11, 30), "fall 2027"),
    ("Q2 2027", date(2027, 4, 1), date(2027, 6, 30), "Q2 2027"),
    ("mid-2027", date(2027, 5, 1), date(2027, 8, 31), "mid-2027"),
    ("by 2029", date(2029, 1, 1), date(2029, 12, 31), "2029"),
])
def test_a_vague_date_stays_an_interval(text, start, end, label):
    found = parse_date(text)
    assert (found.start, found.end, found.label()) == (start, end, label)


def test_winter_covers_both_readings_so_it_is_never_late_too_early():
    winter = parse_date("winter 2027")
    assert winter.start == date(2027, 1, 1)
    assert winter.end == date(2028, 2, 29)


def test_impossible_and_missing_dates_are_not_invented():
    assert parse_date("no date given") is None
    assert parse_date(None) is None
    assert parse_day("not a day") is None


def test_each_date_is_found_once_at_its_most_precise():
    labels = [d.label() for d, _, _ in find_dates("Approved June 11, 2024. Opening in fall 2027.")]
    assert labels == ["Jun 11, 2024", "fall 2027"]
