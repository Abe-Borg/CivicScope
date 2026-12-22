"""Decide which project a document is about.

The matcher would rather ask than guess. It returns one of three answers:

* matched   - an exact identifier, or a strong and unrivalled match
* ambiguous - plausible, but a person should decide (goes to the review queue)
* none      - nothing here resembles it

Names are weak evidence: "Arroyo Vista High School Gymnasium" and "Arroyo Vista Middle
School Gymnasium" share almost every word. So any contradiction in school level, building
letter, phase or location rules a candidate out, regardless of how similar the names are.
"""

from __future__ import annotations

import math
import sqlite3
from dataclasses import dataclass, field

from .textnorm import address_key, designators, levels, similarity, tokens

MATCH_SCORE = 0.80
MATCH_MARGIN = 0.15
CONSIDER_SCORE = 0.45
NEAR_METRES = 150
FAR_METRES = 1500


@dataclass
class Identity:
    """What a document says about which project it concerns."""
    title: str = ""
    facility: str = ""
    address: str = ""
    lat: float | None = None
    lon: float | None = None
    identifiers: list[tuple[str, str]] = field(default_factory=list)
    mentions: list[tuple[str, str]] = field(default_factory=list)  # other projects' numbers it cites

    @property
    def text(self) -> str:
        return f"{self.facility} {self.title}".strip()


@dataclass
class Candidate:
    project_id: int
    title: str
    score: float
    reasons: list[str]
    covers: bool = False  # its name contains every word the document used


@dataclass
class Match:
    decision: str                       # 'matched' | 'ambiguous' | 'none'
    project_id: int | None = None
    candidates: list[Candidate] = field(default_factory=list)
    reason: str = ""


def metres(lat1: float, lon1: float, lat2: float, lon2: float) -> float:
    p1, p2 = math.radians(lat1), math.radians(lat2)
    a = (math.sin((p2 - p1) / 2) ** 2
         + math.cos(p1) * math.cos(p2) * math.sin(math.radians(lon2 - lon1) / 2) ** 2)
    return 6371000 * 2 * math.asin(math.sqrt(a))


def follow_merge(conn: sqlite3.Connection, project_id: int) -> int:
    while True:
        row = conn.execute("SELECT merged_into FROM projects WHERE id = ?", (project_id,)).fetchone()
        if row is None or row["merged_into"] is None:
            return project_id
        project_id = row["merged_into"]


def match(conn: sqlite3.Connection, who: Identity) -> Match:
    for scheme, value in who.identifiers:
        row = conn.execute("SELECT project_id FROM project_identifiers WHERE scheme = ? AND value = ?",
                           (scheme, value)).fetchone()
        if row:
            return Match("matched", follow_merge(conn, row["project_id"]), reason=f"{scheme} {value}")

    for scheme, value in who.mentions:
        row = conn.execute("SELECT p.id, p.title FROM project_identifiers i JOIN projects p ON p.id = i.project_id "
                           "WHERE i.scheme = ? AND i.value = ?", (scheme, value)).fetchone()
        if row:  # often the same job under a second permit, sometimes a neighbouring building
            target = follow_merge(conn, row["id"])
            return Match("ambiguous", candidates=[Candidate(target, row["title"], 1.0, [f"cites {value}"])],
                         reason=f"The record cites {value}, which belongs to a tracked project.")

    scored = sorted((c for row in _candidates(conn, who) if (c := _score(conn, who, row))),
                    key=lambda c: (-c.score, c.project_id))
    scored = [c for c in scored if c.score >= CONSIDER_SCORE][:5]
    if not scored:
        return Match("none", reason="No tracked project resembles this.")
    best = scored[0]
    margin = best.score - (scored[1].score if len(scored) > 1 else 0.0)
    if any(c.covers for c in scored[1:]):
        # "The high school gymnasium" fits "Gymnasium" best, but fits "Gymnasium HVAC
        # Modernization" at the same school just as truly. The words cannot decide.
        margin = 0.0
    if who.identifiers:
        # It carries its own official number and that number is new to us, so at most it
        # is a sibling or another permit for the same job. A person decides.
        if best.score >= MATCH_SCORE:
            return Match("ambiguous", candidates=scored,
                         reason="A new official number closely resembles a tracked project.")
        return Match("none", candidates=scored, reason="Distinct official number and description.")
    if best.score >= MATCH_SCORE and margin >= MATCH_MARGIN:
        return Match("matched", best.project_id, scored, "; ".join(best.reasons))
    reason = ("Several tracked projects fit about equally well." if margin < MATCH_MARGIN
              else "The description only partly matches a tracked project.")
    return Match("ambiguous", candidates=scored, reason=reason)


def _candidates(conn: sqlite3.Connection, who: Identity) -> list[sqlite3.Row]:
    ids: set[int] = set()
    if who.lat is not None and who.lon is not None:
        dlat = FAR_METRES / 111_000
        dlon = dlat / max(math.cos(math.radians(who.lat)), 0.1)
        ids |= {r["id"] for r in conn.execute(
            "SELECT id FROM projects_geo WHERE max_lat >= ? AND min_lat <= ? AND max_lon >= ? AND min_lon <= ?",
            (who.lat - dlat, who.lat + dlat, who.lon - dlon, who.lon + dlon))}
    words = sorted(tokens(who.text) | levels(who.text))
    if words:
        query = " OR ".join(f'"{w}"' for w in words)
        ids |= {r["rowid"] for r in conn.execute(
            "SELECT rowid FROM projects_fts WHERE projects_fts MATCH ? ORDER BY rank LIMIT 40", (query,))}
    if not ids:
        return []
    marks = ",".join("?" * len(ids))
    return conn.execute(
        f"SELECT p.*, f.name AS facility_name, f.address_key AS facility_key FROM projects p "
        f"LEFT JOIN facilities f ON f.id = p.facility_id "
        f"WHERE p.merged_into IS NULL AND p.id IN ({marks})", sorted(ids)).fetchall()


def _score(conn: sqlite3.Connection, who: Identity, row: sqlite3.Row) -> Candidate | None:
    aliases = [r["name"] for r in conn.execute(
        "SELECT name FROM project_aliases WHERE project_id = ?", (row["id"],))]
    names = [f"{row['facility_name'] or ''} {t}" for t in [row["title"], *aliases]]
    theirs = " ".join(names)

    # Contradictions end the comparison.
    a, b = levels(who.text), levels(theirs)
    if a and b and not a & b:
        return None
    a_marks = designators(f"{who.text} {who.address}")
    b_marks = designators(f"{theirs} {row['address'] or ''}")
    if any(k in b_marks and b_marks[k] != v for k, v in a_marks.items()):
        return None

    reasons: list[str] = []
    key = address_key(who.address)
    distance = None
    if None not in (who.lat, who.lon, row["lat"], row["lon"]):
        distance = metres(who.lat, who.lon, row["lat"], row["lon"])
        if distance > FAR_METRES:
            return None
    facility_words = tokens(row["facility_name"]) | levels(row["facility_name"])
    if key and key in (address_key(row["address"]), row["facility_key"]):
        place, why = 1.0, "same address"
    elif distance is not None and distance <= NEAR_METRES:
        place, why = 0.9, f"{distance:.0f} m apart"
    else:
        spoken = tokens(who.text) | levels(who.text)
        place = len(facility_words & spoken) / len(facility_words) if facility_words else 0.0
        why = "same facility name" if place >= 0.99 else "similar facility name"
    if place >= 0.5:
        reasons.append(why)

    drop = facility_words
    mine = tokens(who.text) - drop
    scope = max(similarity(mine, tokens(name) - drop) for name in names)
    covers = bool(mine) and place >= 0.5 and any(mine <= tokens(name) for name in names)
    if scope >= 0.5:
        reasons.append("similar scope")
    if not reasons:
        return None
    return Candidate(row["id"], row["title"], round(0.45 * place + 0.55 * scope, 3), reasons, covers)
