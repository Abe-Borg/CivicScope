"""Take documents in, and keep events and status in step with what they say.

`ingest` stores a document, its revision and its claims. `settle` re-resolves projects,
saves the result and records what changed. Every write path in the app (refresh, manual
entry, corrections) goes through these two, so they all follow the same rules.
"""

from __future__ import annotations

import json
import sqlite3
from dataclasses import asdict, dataclass, field
from datetime import date

from .connectors.base import ClaimDraft, ProjectSeed, SourceDocument, is_verbatim
from .dates import FuzzyDate
from .db import index_project, now
from .identity import Identity, follow_merge, match, metres
from .resolve import Claim, Event, Resolution, resolve
from .textnorm import address_key, site_address, slugify
from .vocab import MILESTONES, SIDE_LABELS, STAGE_BY_RANK

FORECAST_SHIFT_DAYS = 14   # smaller schedule changes are recorded without an alert
SAME_FACILITY_METRES = 5000  # airports are large; two places with one name are not this close


@dataclass
class IngestResult:
    document_id: int
    changed: bool
    project_ids: set[int] = field(default_factory=set)
    created_project: bool = False


# --- runs -----------------------------------------------------------------------------


def start_run(conn: sqlite3.Connection, kind: str) -> int:
    return conn.execute("INSERT INTO runs (kind, started_at) VALUES (?, ?)", (kind, now())).lastrowid


def finish_run(conn: sqlite3.Connection, run_id: int, status: str = "ok", stats: dict | None = None) -> None:
    conn.execute("UPDATE runs SET finished_at = ?, status = ?, stats = ? WHERE id = ?",
                 (now(), status, json.dumps(stats or {}), run_id))


# --- ingest ---------------------------------------------------------------------------


def ingest(conn: sqlite3.Connection, doc: SourceDocument, today: date) -> IngestResult:
    stamp = now()
    published = doc.published.isoformat() if doc.published else None
    row = conn.execute("SELECT id FROM documents WHERE source_id = ? AND external_key = ?",
                       (doc.source_id, doc.external_key)).fetchone()
    if row:
        document_id = row["id"]
        conn.execute("UPDATE documents SET last_seen_at = ?, title = ?, url = ?, data_url = ?, "
                     "published = COALESCE(?, published), photo_url = COALESCE(?, photo_url) WHERE id = ?",
                     (stamp, doc.title, doc.url, doc.data_url, published, doc.photo_url, document_id))
    else:
        document_id = conn.execute(
            "INSERT INTO documents (source_id, external_key, url, data_url, title, doc_type, published, "
            "photo_url, first_seen_at, last_seen_at) VALUES (?,?,?,?,?,?,?,?,?,?)",
            (doc.source_id, doc.external_key, doc.url, doc.data_url, doc.title, doc.doc_type, published,
             doc.photo_url, stamp, stamp)).lastrowid

    latest = conn.execute("SELECT * FROM document_revisions WHERE document_id = ? ORDER BY rev_no DESC LIMIT 1",
                          (document_id,)).fetchone()
    changed = latest is None or latest["content_hash"] != doc.content_hash
    if changed:
        revision_id = conn.execute(
            "INSERT INTO document_revisions (document_id, rev_no, content_hash, content, published, fetched_at) "
            "VALUES (?,?,?,?,?,?)",
            (document_id, (latest["rev_no"] if latest else 0) + 1, doc.content_hash, doc.content,
             published, stamp)).lastrowid
    else:
        revision_id = latest["id"]

    result = IngestResult(document_id, changed)
    owners: dict[str, int | None] = {}
    for subject in {"", *doc.subjects, *(c.subject for c in doc.claims)}:
        if subject == "" and doc.claims and all(c.subject for c in doc.claims):
            continue  # a multi-project document: only its headings name projects
        owners[subject], created = _assign(conn, doc, document_id, subject)
        result.created_project |= created
        if owners[subject]:
            result.project_ids.add(owners[subject])

    result.project_ids |= _store_claims(conn, doc, document_id, revision_id, owners, today)
    home = owners.get("")
    if home:
        for role, name in doc.participants:
            conn.execute("INSERT OR IGNORE INTO participants VALUES (?, ?, ?, ?)",
                         (home, role, name, document_id))
    return result


def _assign(conn: sqlite3.Connection, doc: SourceDocument, document_id: int,
            subject: str) -> tuple[int | None, bool]:
    """Which project is this about? Human decisions first, then what was settled when the
    document was first read, then the matcher."""
    decided = conn.execute("SELECT project_id FROM assignments WHERE document_id = ? AND subject = ?",
                           (document_id, subject)).fetchone()
    if decided:
        return (follow_merge(conn, decided["project_id"]) if decided["project_id"] else None), False

    # Without this, a new project with a similar name would reopen questions long answered.
    settled = conn.execute("SELECT project_id FROM claims WHERE document_id = ? AND subject = ? "
                           "AND project_id IS NOT NULL ORDER BY id DESC LIMIT 1", (document_id, subject)).fetchone()
    if settled:
        return follow_merge(conn, settled["project_id"]), False

    who = doc.subjects.get(subject) or (Identity(title=subject) if subject else doc.identity)
    found = match(conn, who)
    if found.decision == "matched":
        return found.project_id, False
    if doc.seed and subject == "" and (found.decision == "none" or doc.seed.origin == "curated"):
        # A curated entry is a person's decision that this is a project in its own right.
        return create_project(conn, doc.seed), True
    if doc.claims or doc.seed:
        add_review(
            conn, "match", f"match:{document_id}:{subject}", document_id=document_id, subject=subject,
            reason=found.reason,
            payload={"title": who.text or doc.title, "seed": asdict(doc.seed) if doc.seed and not subject else None,
                     "identifiers": who.identifiers,
                     "candidates": [{"project_id": c.project_id, "title": c.title, "score": c.score,
                                     "reasons": c.reasons} for c in found.candidates]})
    return None, False


def _store_claims(conn: sqlite3.Connection, doc: SourceDocument, document_id: int, revision_id: int,
                  owners: dict[str, int | None], today: date) -> set[int]:
    touched: set[int] = set()
    seen_slots = set()
    for draft in doc.claims:
        if not is_verbatim(draft.quote, doc.content):
            raise ValueError(f"Claim is not supported by the text of {doc.external_key}: {draft.quote!r}")
        state, problem = "accepted", None
        if draft.modality == "actual" and draft.date and draft.date.start > today:
            state, problem = "pending", "Recorded as already done, but dated in the future."
        elif not draft.certain:
            state, problem = "pending", "The wording or the date needs a person to read it."
        dated = draft.stated_on or doc.published
        stated = dated or today
        slot = draft.slot_key()
        seen_slots.add(slot)
        project_id = owners.get(draft.subject)

        old = conn.execute("SELECT * FROM claims WHERE document_id = ? AND slot = ? AND state IN "
                           "('accepted','pending','rejected') ORDER BY id DESC LIMIT 1",
                           (document_id, slot)).fetchone()
        when = _date_columns(draft.date)
        if old and (old["date_start"], old["date_end"], old["date_kind"], old["detail"]) == (
                when[0], when[1], draft.date_kind, draft.detail):
            if old["project_id"] is None and project_id:
                conn.execute("UPDATE claims SET project_id = ? WHERE id = ?", (project_id, old["id"]))
                touched.add(project_id)
            continue
        if old:
            conn.execute("UPDATE claims SET state = 'superseded' WHERE id = ? AND state <> 'rejected'", (old["id"],))
            project_id = old["project_id"] or project_id
        claim_id = conn.execute(
            "INSERT INTO claims (document_id, revision_id, project_id, subject, slot, milestone, modality, "
            "qualifier, date_start, date_end, date_precision, date_text, date_kind, stated_on, undated, quote, detail, "
            "method, state, event_id, created_at) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
            (document_id, revision_id, project_id, draft.subject, slot, draft.milestone, draft.modality,
             draft.qualifier, *when, draft.date_kind, stated.isoformat(), dated is None, draft.quote, draft.detail,
             draft.method, state, old["event_id"] if old else None, now())).lastrowid
        if problem:
            add_review(conn, "claim", f"claim:{claim_id}", document_id=document_id, project_id=project_id,
                       subject=draft.subject, reason=problem, payload={"claim_id": claim_id})
        if project_id:
            touched.add(project_id)

    if doc.is_record:
        # The database no longer says this, so neither do we. The claim row stays as history.
        for row in conn.execute("SELECT id, slot, project_id FROM claims WHERE document_id = ? AND "
                                "state IN ('accepted','pending')", (document_id,)).fetchall():
            if row["slot"] not in seen_slots:
                conn.execute("UPDATE claims SET state = 'withdrawn' WHERE id = ?", (row["id"],))
                if row["project_id"]:
                    touched.add(row["project_id"])
    return touched


def add_review(conn: sqlite3.Connection, kind: str, dedupe_key: str, *, reason: str,
               payload: dict, document_id: int | None = None, project_id: int | None = None,
               subject: str = "") -> None:
    """Ask a person, once. A question already asked or answered is not raised again."""
    conn.execute(
        "INSERT OR IGNORE INTO review_items (kind, dedupe_key, document_id, project_id, subject, reason, "
        "payload, created_at) VALUES (?,?,?,?,?,?,?,?)",
        (kind, dedupe_key, document_id, project_id, subject, reason, json.dumps(payload), now()))


# --- projects -------------------------------------------------------------------------


def create_project(conn: sqlite3.Connection, seed: ProjectSeed) -> int:
    facility_id = _facility(conn, seed)
    slug = base = slugify(seed.title)
    n = 2
    while conn.execute("SELECT 1 FROM projects WHERE slug = ?", (slug,)).fetchone():
        slug, n = f"{base}-{n}", n + 1
    project_id = conn.execute(
        "INSERT INTO projects (slug, title, facility_id, project_type, owner, scope, address, area, zip, lat, "
        "lon, valuation, floor_area, origin, created_at) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
        (slug, seed.title, facility_id, seed.project_type, seed.owner, seed.scope, seed.address, seed.area,
         seed.zip, seed.lat, seed.lon, seed.valuation, seed.floor_area, seed.origin, now())).lastrowid
    for alias in seed.aliases:
        conn.execute("INSERT OR IGNORE INTO project_aliases VALUES (?, ?)", (project_id, alias))
    for scheme, value in seed.identifiers:
        conn.execute("INSERT OR IGNORE INTO project_identifiers VALUES (?, ?, ?)", (scheme, value, project_id))
    index_project(conn, project_id)
    return project_id


def _facility(conn: sqlite3.Connection, seed: ProjectSeed) -> int | None:
    site = site_address(seed.address)
    name = seed.facility or site
    if not name:
        return None
    key = address_key(seed.address)
    rows = conn.execute("SELECT * FROM facilities WHERE name = ? COLLATE NOCASE OR (address_key = ? AND ? <> '')",
                        (name, key, key)).fetchall()
    for row in rows:
        near = None in (seed.lat, seed.lon, row["lat"], row["lon"]) or metres(
            seed.lat, seed.lon, row["lat"], row["lon"]) < SAME_FACILITY_METRES
        if near:
            if seed.facility and row["name"] == row["address"]:  # we now know its real name
                conn.execute("UPDATE facilities SET name = ?, name_source_url = ? WHERE id = ?",
                             (seed.facility, seed.facility_source_url, row["id"]))
            return row["id"]
    return conn.execute(
        "INSERT INTO facilities (name, address, address_key, lat, lon, name_source_url) VALUES (?,?,?,?,?,?)",
        (name, site or None, key or None, seed.lat, seed.lon, seed.facility_source_url)).lastrowid


# --- settle ---------------------------------------------------------------------------


def load_claims(conn: sqlite3.Connection, project_id: int) -> list[Claim]:
    rows = conn.execute(
        "SELECT c.*, s.role FROM claims c JOIN documents d ON d.id = c.document_id "
        "JOIN sources s ON s.id = d.source_id WHERE c.project_id = ? ORDER BY c.id", (project_id,))
    return [Claim(id=r["id"], milestone=r["milestone"], modality=r["modality"], role=r["role"],
                  stated_on=date.fromisoformat(r["stated_on"]), date=date_from_row(r),
                  date_kind=r["date_kind"], qualifier=r["qualifier"], state=r["state"],
                  verdict=r["verdict"], event_id=r["event_id"], detail=r["detail"]) for r in rows]


def settle(conn: sqlite3.Connection, run_id: int, project_ids: set[int], today: date,
           quiet: bool = False) -> int:
    """Re-resolve projects and record what changed. Returns the number of changes.

    `quiet` records the changes without treating them as news, for housekeeping such as
    merging two records of the same project.
    """
    return sum(_settle_one(conn, run_id, pid, today, quiet) for pid in sorted(project_ids))


def _settle_one(conn: sqlite3.Connection, run_id: int, project_id: int, today: date, quiet: bool) -> int:
    project = conn.execute("SELECT * FROM projects WHERE id = ?", (project_id,)).fetchone()
    if project is None or project["merged_into"] is not None:
        return 0
    before = {r["id"]: r for r in conn.execute("SELECT * FROM events WHERE project_id = ?", (project_id,))}
    outcome = resolve(load_claims(conn, project_id), today)
    first_time = project["resolved_at"] is None
    baseline = first_time or quiet
    changes: list[tuple] = []

    def note(kind: str, summary: str, event: Event | None, value: str, material: bool) -> None:
        what = f"{event.track}:{event.milestone}:{event.qualifier}" if event else "project"
        changes.append((run_id, project_id, event.id if event else None, kind, summary,
                        f"{project_id}|{kind}|{what}|{value}", int(material), int(baseline), project["stage_rank"], now()))

    used: set[int] = set()
    for event in outcome.events:
        prior = next((before[i] for i in event.prior_event_ids
                      if i in before and i not in used and before[i]["track"] == event.track
                      and before[i]["milestone"] == event.milestone), None)
        _save_event(conn, project_id, event, prior)
        used.add(event.id)
        _describe_change(note, event, prior)

    for event_id, row in before.items():
        if event_id not in used:
            conn.execute("DELETE FROM events WHERE id = ?", (event_id,))
            if row["track"] == "actual" and row["milestone"] != "latest_inspection":
                gone = Event("actual", row["milestone"], row["qualifier"], None, "on", "", [], [])
                note("retracted", f"Withdrawn: {MILESTONES[row['milestone']].label.lower()}. "
                     "The evidence no longer supports it.", gone, f"run{run_id}", row["state"] == "confirmed")

    if first_time:
        note("project_added", f"Now tracking: {project['title']}", None, "added", True)
    old_status, new_status = _status_label(project["stage_rank"], project["side_status"]), \
        _status_label(outcome.stage_rank, outcome.side)
    if not baseline and old_status != new_status:
        note("status", f"Status changed from {old_status} to {new_status}", None,
             f"{old_status}>{new_status}@{outcome.since}", True)

    conn.executemany("INSERT INTO changes (run_id, project_id, event_id, kind, summary, signature, material, "
                     "baseline, rank_before, created_at) VALUES (?,?,?,?,?,?,?,?,?,?)", changes)
    conn.execute(
        "UPDATE projects SET stage_rank = ?, stage = ?, side_status = ?, status_since = ?, status_event_id = ?, "
        "resolved_at = ? WHERE id = ?",
        (outcome.stage_rank, outcome.stage, outcome.side, outcome.since.isoformat() if outcome.since else None,
         outcome.status_event.id if outcome.status_event else None, now(), project_id))
    _flag_conflicts(conn, project_id, outcome)
    return len(changes)


def _save_event(conn: sqlite3.Connection, project_id: int, event: Event, prior: sqlite3.Row | None) -> None:
    values = (event.qualifier, *_date_columns(event.date), event.date_kind, event.state,
              int(event.date_conflict), event.detail)
    if prior is None:
        event.id = conn.execute(
            "INSERT INTO events (project_id, track, milestone, qualifier, date_start, date_end, date_precision, "
            "date_text, date_kind, state, date_conflict, detail, first_recorded_at, updated_at) "
            "VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
            (project_id, event.track, event.milestone, *values, now(), now())).lastrowid
    else:
        event.id = prior["id"]
        columns = ("qualifier", "date_start", "date_end", "date_precision", "date_text", "date_kind", "state",
                   "date_conflict", "detail")
        if tuple(prior[c] for c in columns) != values:
            conn.execute(f"UPDATE events SET {', '.join(f'{c} = ?' for c in columns)}, updated_at = ? WHERE id = ?",
                         (*values, now(), event.id))
    conn.executemany("UPDATE claims SET event_id = ? WHERE id = ? AND event_id IS NOT ?",
                     [(event.id, c, event.id) for c in event.claim_ids])


def _describe_change(note, event: Event, prior: sqlite3.Row | None) -> None:
    spec = MILESTONES[event.milestone]
    when = event.date.label() if event.date else "date not stated"
    if event.date_kind == "by":
        when = f"by {when}"
    old_date = date_from_row(prior) if prior else None

    if event.track == "planned":
        name = spec.planned_label.lower()
        if prior is None:
            note("forecast_added", f"Planned {name}: {when}", event, when, event.state == "open")
        elif old_date and event.date and old_date != event.date and old_date.overlaps(event.date):
            # "Fall 2027" becoming "Sep 25, 2027" is news about precision, not a delay.
            note("forecast_refined", f"Planned {name} now given as {when} (was {old_date.label()})", event, when,
                 event.date.precision == "day" and old_date.precision != "day")
        elif old_date != event.date:
            shift = abs((event.date.end - old_date.end).days) if event.date and old_date else 999
            note("forecast_moved", f"Planned {name} moved from {old_date.label() if old_date else 'no date'} "
                 f"to {when}", event, when, shift >= FORECAST_SHIFT_DAYS)
        if event.state == "overdue" and (prior is None or prior["state"] != "overdue"):
            note("forecast_overdue", f"Planned {name} ({when}) has passed with no confirmation found", event,
                 when, True)
        return

    if spec.rolling:
        if prior is None or old_date != event.date:
            note("activity", f"{spec.label}: {when}", event, when, False)
        return
    detail = f" ({event.detail})" if event.detail else ""
    # Passing plan review is worth recording but not worth interrupting anyone for.
    notable = event.milestone != "plans_approved"
    which = when if spec.repeatable else "once"  # so a second contract award is its own alert
    if prior is None or (prior["state"] == "reported" and event.state == "confirmed"):
        if event.state == "confirmed":
            note("confirmed", f"{spec.label}, {when}{detail}", event, which, notable)
        else:
            note("reported", f"Reported but not confirmed: {spec.label.lower()}, {when}{detail}", event,
                 which, notable)
    elif prior["state"] == "confirmed" and event.state == "reported":
        note("downgraded", f"No longer confirmed: {spec.label.lower()}", event, "downgraded", True)
    elif old_date != event.date:
        moved = old_date is None or event.date is None or old_date.gap_days(event.date) > 0
        note("date_corrected", f"{spec.label}: date corrected to {when}", event, when, moved and notable)


def _status_label(rank: int | None, side: str | None) -> str:
    if side:
        return SIDE_LABELS[side]
    return STAGE_BY_RANK[rank].label if rank else "No verified status"


def _flag_conflicts(conn: sqlite3.Connection, project_id: int, outcome: Resolution) -> None:
    for event in outcome.events:
        if event.date_conflict:
            add_review(conn, "conflict", f"conflict:{event.id}", project_id=project_id,
                       reason="Sources give dates far apart for the same milestone.",
                       payload={"event_id": event.id})


# --- date columns ---------------------------------------------------------------------


def _date_columns(value: FuzzyDate | None) -> tuple:
    if value is None:
        return None, None, None, None
    return value.start.isoformat(), value.end.isoformat(), value.precision, value.text or None


def date_from_row(row: sqlite3.Row | dict) -> FuzzyDate | None:
    if row["date_start"] is None:
        return None
    return FuzzyDate(date.fromisoformat(row["date_start"]), date.fromisoformat(row["date_end"]),
                     row["date_precision"], row["date_text"] or "")


def claim_draft_from_dict(data: dict, **defaults) -> ClaimDraft:
    """Build a claim from region or demo JSON."""
    from .dates import parse_date
    fields = {**defaults, **data}
    when = parse_date(fields.pop("date", None))
    stated = fields.pop("stated_on", None)
    return ClaimDraft(date=when, stated_on=date.fromisoformat(stated) if stated else None, **fields)
