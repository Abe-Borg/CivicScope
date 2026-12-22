"""Text normalisation shared by project matching and search."""

from __future__ import annotations

import re
import unicodedata

_STREET = {
    "avenue": "ave", "av": "ave", "boulevard": "blvd", "bl": "blvd", "street": "st", "road": "rd",
    "drive": "dr", "place": "pl", "lane": "ln", "court": "ct", "highway": "hwy", "parkway": "pkwy",
    "terrace": "ter", "circle": "cir", "square": "sq",
    "north": "n", "south": "s", "east": "e", "west": "w",
}
_SUFFIXES = {"ave", "blvd", "st", "rd", "dr", "pl", "ln", "ct", "hwy", "pkwy", "ter", "cir", "sq", "way"}
_DIRECTIONS = {"n", "s", "e", "w"}

# Words that say nothing about which project is meant.
_FILLER = {
    "the", "a", "an", "of", "for", "at", "and", "or", "in", "on", "to", "new", "project", "projects",
    "construction", "work", "works", "building", "buildings", "facility", "facilities", "campus", "program", "with",
    "school", "center", "centre", "city", "district", "unified", "phase", "improvement",
    "improvements", "replacement", "bldg", "s",
}
_SYNONYMS = {
    "gymnasium": "gym", "gymnasiums": "gym", "gyms": "gym", "fieldhouse": "gym", "theatre": "theater",
    "modernisation": "modernization", "renovation": "modernization", "renovations": "modernization",
    "remodel": "modernization", "upgrade": "modernization", "upgrades": "modernization",
    "auditorium": "theater", "classrooms": "classroom", "arts": "art", "pac": "performing",
    "retrofit": "seismic", "hospitals": "hospital", "medical": "medical", "libraries": "library",
}
# Any mismatch between these marks a different place, however similar the names are.
_LEVELS = {"elementary", "middle", "junior", "high", "preschool", "college", "university"}


def fold(text: str | None) -> str:
    text = unicodedata.normalize("NFKD", text or "").encode("ascii", "ignore").decode().lower()
    return re.sub(r"[^a-z0-9]+", " ", text).strip()


def address_key(address: str | None) -> str:
    """'14061 W Roscoe Boulevard, Building B' -> '14061 roscoe blvd'."""
    words = [_STREET.get(w, w) for w in fold(address).split()]
    if not words or not words[0].isdigit():
        return ""
    out = [words[0]]
    for word in words[1:]:
        if word in _DIRECTIONS and len(out) == 1:
            continue
        if word.isdigit() and len(out) == 1:  # address range, "6000-6032 ..."
            continue
        out.append(word)
        if word in _SUFFIXES and len(out) > 2:  # not the first word: Avenue 50, Avenue of the Stars
            break
    return " ".join(out)


def site_address(address: str) -> str:
    """The street address alone: '6055 W Center Dr 1-386' -> '6055 W Center Dr'."""
    words = (address or "").replace(",", " ").split()
    first = 2 if len(words) > 1 and words[1].lower().strip(".") in _DIRECTIONS else 1
    for i, word in enumerate(words):
        if i > first and _STREET.get(word.lower().strip("."), word.lower().strip(".")) in _SUFFIXES:
            return " ".join(words[:i + 1])
    return address or ""


_DESIGNATOR = re.compile(
    r"\b(building|bldg|phase|tower|wing|terminal|increment|unit|module)\s+(?:no\s+)?([a-z]|\d{1,3}|i{1,3}|iv|v)\b")
_ROMAN = {"i": "1", "ii": "2", "iii": "3", "iv": "4", "v": "5"}


def designators(text: str | None) -> dict[str, str]:
    """Labels that separate siblings: {'building': 'b', 'phase': '2'}."""
    found = {}
    for kind, value in _DESIGNATOR.findall(fold(text)):
        kind = "building" if kind == "bldg" else kind
        found[kind] = _ROMAN.get(value, value) if kind != "building" else value
    return found


def levels(text: str | None) -> set[str]:
    return {("middle" if w == "junior" else w) for w in fold(text).split() if w in _LEVELS}


def tokens(text: str | None, drop: set[str] = frozenset()) -> set[str]:
    words = {_SYNONYMS.get(w, w) for w in fold(text).split()}
    return {w for w in words if w not in _FILLER and w not in drop and len(w) > 1}


def similarity(a: set[str], b: set[str]) -> float:
    """Overlap that forgives extra words but not missing ones: mean of Jaccard and containment."""
    if not a or not b:
        return 0.0
    shared = len(a & b)
    return (shared / len(a | b) + shared / min(len(a), len(b))) / 2


def slugify(text: str) -> str:
    return re.sub(r"\s+", "-", fold(text))[:80].strip("-") or "project"


def smart_title(text: str) -> str:
    """Readable case for the all-capitals text used in permit systems."""
    small = {"of", "and", "the", "for", "to", "in", "at", "on", "with", "a", "or"}
    keep = {"LAX", "II", "III", "IV", "TBIT", "PH", "UCLA", "USC", "LMU"}
    out = []
    for i, word in enumerate((text or "").split()):
        bare = word.strip(",.()")
        if bare.upper() in keep:
            out.append(word.upper())
        elif i and bare.lower() in small:
            out.append(word.lower())
        elif re.fullmatch(r"\d+(ST|ND|RD|TH)", bare, re.I):
            out.append(word.lower())
        else:
            out.append(word[:1].upper() + word[1:].lower() if word[:1].isalpha() else word.capitalize())
    return " ".join(out)
