"""What people can do: add projects and evidence, answer review questions, fix mistakes.

People supply evidence and judgements, never a status. Every action here re-settles the
project through the same rules as a refresh, and is written to the corrections log.
"""

from __future__ import annotations

import json
import sqlite3
from contextlib import contextmanager
from datetime import date

from . import alerts
from .connectors.base import ProjectSeed, SourceDocument, squash
from .db import index_project, now, transaction
from .identity import Identity, match
from .ledger import claim_draft_from_dict, create_project, finish_run, ingest, settle, start_run
from .refresh import today_for
from .textnorm import slugify
from .vocab import MILESTONES, PROJECT_TYPES, ROLE_LABELS

EDITABLE = ("title", "project_type", "owner", "scope", "address", "lat", "lon")


class CurationError(ValueError):
    """The request cannot be carried out. The message is shown to the person."""


class Duplicate(CurationError):
    def __init__(self, candidates: list[dict]):
        super().__init__("This looks like a project already being tracked.")
        self.candidates = candidates


@contextmanager
def _action(conn: sqlite3.Connection, actor: str, action: str, target: str, note: str = "", quiet: bool = False):
    """One correction: applied, settled, logged and announced together, or not at all."""
    box = {"projects": set(), "before": None, "after": None}
    with transaction(conn):
        run_id = start_run(conn, "correction")
        yield box
        settle(conn, run_id, box["projects"], today_for(conn), quiet)
        alerts.deliver(conn, run_id)
        about = box.get("about") or "; ".join(r["title"] for r in conn.execute(
            f"SELECT title FROM projects WHERE id IN ({','.join('?' * len(box['projects']))}) ORDER BY title",
            sorted(box["projects"])))
        conn.execute("INSERT INTO corrections (actor, action, target, about, before, after, note, created_at) "
                     "VALUES (?,?,?,?,?,?,?,?)",
                     (actor, action, box.get("target", target), about, json.dumps(box["before"]), json.dumps(box["after"]),
                      note, now()))
        finish_run(conn, run_id)


def _project(conn: sqlite3.Connection, project_id: int) -> sqlite3.Row:
    row = conn.execute("SELECT * FROM projects WHERE id = ? AND merged_into IS NULL", (project_id,)).fetchone()
    if row is None:
        raise CurationError("That project no longer exists.")
    return row


def add_project(conn: sqlite3.Connection, actor: str, data: dict, force: bool = False) -> int:
    if data.get("project_type", "other") not in PROJECT_TYPES:
        raise CurationError("Choose a project type from the list.")
    seed = ProjectSeed(origin="manual", **data)
    if not force:
        found = match(conn, Identity(seed.title, seed.facility, seed.address, seed.lat, seed.lon))
        if found.decision == "none":  # a pin put in the wrong place must not hide a duplicate
            found = match(conn, Identity(seed.title, seed.facility, seed.address))
        if found.decision != "none":
            raise Duplicate([{"project_id": c.project_id, "title": c.title, "reasons": c.reasons}
                             for c in found.candidates])
    with _action(conn, actor, "add project", "") as box:
        project_id = create_project(conn, seed)
        box["projects"].add(project_id)
        box["target"], box["after"] = f"project:{project_id}", data
    return project_id


def edit_project(conn: sqlite3.Connection, actor: str, project_id: int, fields: dict, note: str = "") -> None:
    fields = {k: v for k, v in fields.items() if k in EDITABLE}
    if not fields:
        raise CurationError("Nothing to change.")
    if "project_type" in fields and fields["project_type"] not in PROJECT_TYPES:
        raise CurationError("Choose a project type from the list.")
    if "title" in fields and not (fields["title"] or "").strip():
        raise CurationError("A project needs a name.")
    with _action(conn, actor, "edit project", f"project:{project_id}", note) as box:
        row = _project(conn, project_id)
        box["before"], box["after"] = {k: row[k] for k in fields}, fields
        if fields.get("title") and fields["title"] != row["title"]:  # old names stay findable
            conn.execute("INSERT OR IGNORE INTO project_aliases VALUES (?, ?)", (project_id, row["title"]))
        conn.execute(f"UPDATE projects SET {', '.join(f'{k} = ?' for k in fields)} WHERE id = ?",
                     (*fields.values(), project_id))
        index_project(conn, project_id)


def add_evidence(conn: sqlite3.Connection, actor: str, project_id: int, data: dict) -> None:
    """Record one statement from a public document, in the document's own words."""
    if data["milestone"] not in MILESTONES or MILESTONES[data["milestone"]].rolling:
        raise CurationError("Choose a milestone from the list.")
    if data["role"] not in ROLE_LABELS:
        raise CurationError("Say who published the document.")
    claim = {k: data[k] for k in ("milestone", "modality", "quote", "date", "date_kind", "detail") if data.get(k)}
    draft = claim_draft_from_dict(claim, method="manual")
    if data.get("date") and draft.date is None:
        raise CurationError("That date was not understood. Try 2027-05-14, May 2027, fall 2027 or 2027.")
    if draft.modality == "planned" and draft.date is None:
        raise CurationError("A plan needs a date, even an approximate one.")
    today = today_for(conn)
    if draft.modality == "actual" and draft.date and draft.date.start > today:
        raise CurationError("That date is in the future, so record it as planned, not as something that happened.")
    published = date.fromisoformat(data["published"]) if data.get("published") else None
    source_id = f"added-{data['role']}-{slugify(data['publisher'])}"
    with _action(conn, actor, "add evidence", f"project:{project_id}") as box:
        _project(conn, project_id)
        conn.execute("INSERT OR IGNORE INTO sources (id, name, publisher, role, access_basis) VALUES (?,?,?,?,?)",
                     (source_id, "Evidence added by hand", data["publisher"], data["role"],
                      "Read and entered by a person"))
        key = f"{data['url']}|{draft.milestone}|{draft.modality}|{squash(draft.quote)[:80]}"
        doc = SourceDocument(source_id, key, data["title"], "Added by hand", draft.quote, url=data["url"],
                             published=published, claims=[draft])
        document = conn.execute("SELECT id FROM documents WHERE source_id = ? AND external_key = ?",
                                (source_id, key)).fetchone()
        if document:
            raise CurationError("This evidence is already recorded.")
        document_id = conn.execute(
            "INSERT INTO documents (source_id, external_key, url, title, doc_type, published, first_seen_at, last_seen_at) "
            "VALUES (?,?,?,?,?,?,?,?)", (source_id, key, doc.url, doc.title, doc.doc_type, data.get("published"),
                                         now(), now())).lastrowid
        conn.execute("INSERT INTO assignments VALUES (?, '', ?)", (document_id, project_id))
        ingest(conn, doc, today)
        box["projects"].add(project_id)
        box["after"] = data


def judge_event(conn: sqlite3.Connection, actor: str, event_id: int, verdict: str | None, note: str) -> None:
    """A person's ruling on whether something happened. None clears an earlier ruling."""
    if verdict not in ("confirmed", "rejected", None):
        raise CurationError("Unknown decision.")
    if verdict and not note.strip():
        raise CurationError("Say briefly why, so others can check the decision.")
    with _action(conn, actor, f"mark {verdict or 'undecided'}", f"event:{event_id}", note) as box:
        event = conn.execute("SELECT * FROM events WHERE id = ?", (event_id,)).fetchone()
        if event is None:
            raise CurationError("That event no longer exists.")
        box["before"] = {"milestone": event["milestone"], "state": event["state"]}
        box["after"] = {"verdict": verdict}
        conn.execute("UPDATE claims SET verdict = ? WHERE event_id = ?", (verdict, event_id))
        box["projects"].add(event["project_id"])


def restore_claim(conn: sqlite3.Connection, actor: str, claim_id: int) -> None:
    with _action(conn, actor, "restore statement", f"claim:{claim_id}") as box:
        row = conn.execute("SELECT * FROM claims WHERE id = ?", (claim_id,)).fetchone()
        if row is None or row["verdict"] != "rejected":
            raise CurationError("That statement is not rejected.")
        conn.execute("UPDATE claims SET verdict = NULL, state = 'accepted' WHERE id = ?", (claim_id,))
        box["projects"].add(row["project_id"])


def move_document(conn: sqlite3.Connection, actor: str, document_id: int, subject: str, from_project: int,
                  to_project: int, note: str = "") -> None:
    """The document was matched to the wrong project. The decision also covers later revisions."""
    if from_project == to_project:
        raise CurationError("Choose a different project.")
    with _action(conn, actor, "move document", f"document:{document_id}", note) as box:
        _project(conn, to_project)
        moved = conn.execute("UPDATE claims SET project_id = ?, event_id = NULL WHERE document_id = ? AND subject = ? "
                             "AND project_id = ?", (to_project, document_id, subject, from_project)).rowcount
        if not moved:
            raise CurationError("Nothing from that document belongs to this project.")
        _assign(conn, document_id, subject, to_project)
        box["before"], box["after"] = {"project": from_project}, {"project": to_project}
        box["projects"] |= {from_project, to_project}


def merge_projects(conn: sqlite3.Connection, actor: str, project_id: int, into_id: int, note: str = "") -> None:
    if project_id == into_id:
        raise CurationError("Choose a different project to merge into.")
    with _action(conn, actor, "merge project", f"project:{project_id}", note, quiet=True) as box:
        source, target = _project(conn, project_id), _project(conn, into_id)
        box["before"] = {"title": source["title"], "identifiers": [tuple(r) for r in conn.execute(
            "SELECT scheme, value FROM project_identifiers WHERE project_id = ?", (project_id,))]}
        box["after"] = {"into": into_id, "title": target["title"]}
        box["about"] = f"{source['title']} into {target['title']}"
        conn.execute("UPDATE claims SET project_id = ?, event_id = NULL WHERE project_id = ?", (into_id, project_id))
        conn.execute("DELETE FROM events WHERE project_id = ?", (project_id,))
        for table in ("project_identifiers", "assignments"):
            conn.execute(f"UPDATE {table} SET project_id = ? WHERE project_id = ?", (into_id, project_id))
        for table in ("project_aliases", "participants", "follows", "project_checks"):
            conn.execute(f"UPDATE OR IGNORE {table} SET project_id = ? WHERE project_id = ?", (into_id, project_id))
            conn.execute(f"DELETE FROM {table} WHERE project_id = ?", (project_id,))
        conn.execute("INSERT OR IGNORE INTO project_aliases VALUES (?, ?)", (into_id, source["title"]))
        conn.execute("UPDATE projects SET merged_into = ? WHERE id = ?", (into_id, project_id))
        index_project(conn, project_id)
        index_project(conn, into_id)
        box["projects"].add(into_id)


def answer_review(conn: sqlite3.Connection, actor: str, item_id: int, answer: str,
                  project_id: int | None = None, note: str = "") -> None:
    item = conn.execute("SELECT * FROM review_items WHERE id = ? AND status = 'open'", (item_id,)).fetchone()
    if item is None:
        raise CurationError("That question has already been answered.")
    payload = json.loads(item["payload"])
    with _action(conn, actor, f"review: {answer}", f"review:{item_id}", note) as box:
        box["before"], box["after"] = {"reason": item["reason"]}, {"answer": answer, "project_id": project_id}
        if item["kind"] == "match" and answer in ("assign", "create", "ignore"):
            _answer_match(conn, item, payload, answer, project_id, box)
        elif "claim_id" in payload and answer in ("accept", "reject"):
            claim = conn.execute("SELECT * FROM claims WHERE id = ?", (payload["claim_id"],)).fetchone()
            if claim["state"] == "pending":  # a later revision may already have replaced it
                state, verdict = ("accepted", None) if answer == "accept" else ("rejected", "rejected")
                conn.execute("UPDATE claims SET state = ?, verdict = ? WHERE id = ?", (state, verdict, claim["id"]))
            if claim["project_id"]:
                box["projects"].add(claim["project_id"])
        elif answer == "dismiss" and item["kind"] != "match" and "claim_id" not in payload:
            pass
        else:
            raise CurationError("That answer does not fit this question.")
        conn.execute("UPDATE review_items SET status = 'done', resolved_at = ?, resolution = ? WHERE id = ?",
                     (now(), answer, item_id))


def _answer_match(conn, item, payload: dict, answer: str, project_id: int | None, box: dict) -> None:
    document_id, subject = item["document_id"], item["subject"]
    if answer == "ignore":
        _assign(conn, document_id, subject, None)
        box["about"] = payload["title"]
        return
    if answer == "create":
        if not payload.get("seed"):
            raise CurationError("This document does not describe a project well enough to create one.")
        seed = payload["seed"]
        seed["identifiers"] = [tuple(i) for i in seed["identifiers"]]
        project_id = create_project(conn, ProjectSeed(**seed))
    elif project_id is None:
        raise CurationError("Choose the project this belongs to.")
    _project(conn, project_id)
    for scheme, value in payload.get("identifiers", []):  # so its next record matches by number
        conn.execute("INSERT OR IGNORE INTO project_identifiers VALUES (?, ?, ?)", (scheme, value, project_id))
    _assign(conn, document_id, subject, project_id)
    conn.execute("UPDATE claims SET project_id = ? WHERE document_id = ? AND subject = ? AND project_id IS NULL",
                 (project_id, document_id, subject))
    index_project(conn, project_id)
    box["projects"].add(project_id)


def _assign(conn: sqlite3.Connection, document_id: int, subject: str, project_id: int | None) -> None:
    conn.execute("INSERT INTO assignments VALUES (?, ?, ?) ON CONFLICT (document_id, subject) "
                 "DO UPDATE SET project_id = excluded.project_id", (document_id, subject, project_id))
