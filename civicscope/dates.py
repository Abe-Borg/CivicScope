"""Dates as they appear in public records: often a month, a season or just a year.

A FuzzyDate is an interval plus the precision it was stated with. Keeping the interval
means "fall 2027" is never silently turned into a specific day.
"""

from __future__ import annotations

import calendar
import re
from dataclasses import dataclass
from datetime import date, timedelta

MONTHS = {m.lower(): i for i, m in enumerate(calendar.month_name) if m}
MONTHS |= {m.lower(): i for i, m in enumerate(calendar.month_abbr) if m}
MONTHS["sept"] = 9
_MONTH_RE = (
    r"(?:january|february|march|april|may|june|july|august|september|october|november|december"
    r"|jan|feb|mar|apr|jun|jul|aug|sept|sep|oct|nov|dec)\.?"
)
_YEAR = r"(?:19|20)\d{2}"

PRECISIONS = ("day", "month", "quarter", "season", "part", "year")


@dataclass(frozen=True, order=True)
class FuzzyDate:
    start: date
    end: date
    precision: str = "day"
    text: str = ""  # display wording for season/part precision, e.g. "fall 2027"

    @classmethod
    def day(cls, d: date) -> "FuzzyDate":
        return cls(d, d, "day")

    @classmethod
    def month(cls, year: int, month: int) -> "FuzzyDate":
        last = calendar.monthrange(year, month)[1]
        return cls(date(year, month, 1), date(year, month, last), "month")

    @classmethod
    def year(cls, year: int) -> "FuzzyDate":
        return cls(date(year, 1, 1), date(year, 12, 31), "year")

    @property
    def width(self) -> int:
        return (self.end - self.start).days

    def overlaps(self, other: "FuzzyDate", slack_days: int = 0) -> bool:
        slack = timedelta(days=slack_days)
        return self.start <= other.end + slack and other.start <= self.end + slack

    def gap_days(self, other: "FuzzyDate") -> int:
        """Days between the two intervals; 0 when they overlap."""
        if self.overlaps(other):
            return 0
        return (other.start - self.end).days if other.start > self.end else (
            self.start - other.end).days

    def label(self) -> str:
        if self.precision == "day":
            return f"{calendar.month_abbr[self.start.month]} {self.start.day}, {self.start.year}"
        if self.precision == "month":
            return f"{calendar.month_name[self.start.month]} {self.start.year}"
        if self.precision == "quarter":
            return f"Q{(self.start.month - 1) // 3 + 1} {self.start.year}"
        if self.text:
            return self.text
        return str(self.start.year)


def _season(name: str, year: int) -> FuzzyDate:
    name = "fall" if name == "autumn" else name
    text = f"{name} {year}"
    if name == "winter":
        # "Winter 2027" is used for both Jan-Feb 2027 and Dec 2027-Feb 2028. Cover both,
        # so that a winter date is never declared missed too early.
        last = calendar.monthrange(year + 1, 2)[1]
        return FuzzyDate(date(year, 1, 1), date(year + 1, 2, last), "season", text)
    first = {"spring": 3, "summer": 6, "fall": 9}[name]
    last = calendar.monthrange(year, first + 2)[1]
    return FuzzyDate(date(year, first, 1), date(year, first + 2, last), "season", text)


def _part(name: str, year: int) -> FuzzyDate:
    lo, hi = {"early": (1, 4), "mid": (5, 8), "late": (9, 12)}[name]
    joiner = "-" if name == "mid" else " "
    return FuzzyDate(date(year, lo, 1), date(year, hi, calendar.monthrange(year, hi)[1]),
                     "part", f"{name}{joiner}{year}")


_PATTERNS: list[tuple[re.Pattern, object]] = [
    (re.compile(rf"\b({_YEAR})-(\d{{2}})-(\d{{2}})(?!\d)"),
     lambda m: FuzzyDate.day(date(int(m[1]), int(m[2]), int(m[3])))),
    (re.compile(rf"\b(\d{{1,2}})/(\d{{1,2}})/({_YEAR})\b"),
     lambda m: FuzzyDate.day(date(int(m[3]), int(m[1]), int(m[2])))),
    (re.compile(rf"\b({_MONTH_RE})\s+(\d{{1,2}})(?:st|nd|rd|th)?,?\s+({_YEAR})\b", re.I),
     lambda m: FuzzyDate.day(date(int(m[3]), MONTHS[m[1].lower().rstrip('.')], int(m[2])))),
    (re.compile(rf"\b({_MONTH_RE}),?\s+({_YEAR})\b", re.I),
     lambda m: FuzzyDate.month(int(m[2]), MONTHS[m[1].lower().rstrip('.')])),
    (re.compile(rf"\bQ([1-4])\s+(?:of\s+)?({_YEAR})\b", re.I),
     lambda m: FuzzyDate(date(int(m[2]), int(m[1]) * 3 - 2, 1),
                         FuzzyDate.month(int(m[2]), int(m[1]) * 3).end, "quarter")),
    (re.compile(rf"\b(first|second|third|fourth)\s+quarter\s+(?:of\s+)?({_YEAR})\b", re.I),
     lambda m: parse_date(f"Q{['first', 'second', 'third', 'fourth'].index(m[1].lower()) + 1} {m[2]}")),
    (re.compile(rf"\b(spring|summer|fall|autumn|winter)\s+(?:of\s+)?({_YEAR})\b", re.I),
     lambda m: _season(m[1].lower(), int(m[2]))),
    (re.compile(rf"\b(early|mid|late)[\s-]+({_YEAR})\b", re.I),
     lambda m: _part(m[1].lower(), int(m[2]))),
    (re.compile(rf"\b({_YEAR})\b"), lambda m: FuzzyDate.year(int(m[1]))),
]


def find_dates(text: str) -> list[tuple[FuzzyDate, int, int]]:
    """All dates in the text with their positions, longest reading first, no overlaps."""
    found: list[tuple[FuzzyDate, int, int]] = []
    for pattern, build in _PATTERNS:
        for m in pattern.finditer(text):
            if any(m.start() < e and s < m.end() for _, s, e in found):
                continue
            try:
                value = build(m)
            except ValueError:  # e.g. 2/31/2026
                continue
            if value:
                found.append((value, m.start(), m.end()))
    return sorted(found, key=lambda f: f[1])


def parse_date(text: str | None) -> FuzzyDate | None:
    if not text:
        return None
    found = find_dates(text)
    return found[0][0] if found else None


def parse_day(text: str | None) -> date | None:
    """A strict day from an ISO date or timestamp such as 2026-09-29T00:00:00.000."""
    if not text:
        return None
    try:
        return date.fromisoformat(text[:10])
    except ValueError:
        return None
