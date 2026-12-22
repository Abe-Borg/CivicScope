"""Read models for the web interface. Nothing here writes."""

from __future__ import annotations

import json
import sqlite3
from datetime import date, datetime, timedelta

from .config import Settings
from .ledger import date_from_row
from .textnorm import fold
from .vocab import (MILESTONES, PROJECT_TYPES, ROLE_LABELS, SIDE_LABELS, STAGE_BY_RANK, STAGES,
                    UNVERIFIED_LABEL, can_confirm)

QUIET_DAYS = 365
STAGE_GROUPS = {"planning": (1, 39), "permitted": (40, 49), "construction": (50, 59), "finished": (60, 99)}


_CORRECTIONS = {
    "add project": "Added a project", "edit project": "Edited details", "add evidence": "Added evidence",
    "mark confirmed": "Confirmed an event", "mark rejected": "Rejected an event", "mark undecided": "Cleared a decision",
    "restore statement": "Restored a statement", "move document": "Moved a document", "merge project": "Merged a duplicate",
    "review: assign": "Matched a document", "review: create": "Tracked a new project", "review: ignore": "Set a document aside",
    "review: accept": "Accepted a reading", "review: reject": "Rejected a reading", "review: dismiss": "Noted a question",
}


# --- lists and search -----------------------------------------------------------------


def list_projects(conn: sqlite3.Connection, today: date, *, q: str = "", bbox: tuple | None = None,
                  project_type: str = "", group: str = "", facility_id: int | None = None) -> list[dict]:
    where, args = ["p.merged_into IS NULL"], []
    order = "p.status_since IS NULL, p.status_since DESC, p.title COLLATE NOCASE"
    joins = ""
    words = fold(q).split()
    if words:
        joins += " JOIN projects_fts x ON x.rowid = p.id"
        where.append("projects_fts MATCH ?")
        args.append(" ".join(f'"{w}"*' for w in words))
        # Title and facility names matter more than a word somewhere in the scope text.
        order = "bm25(projects_fts, 8, 6, 6, 4, 3, 2, 1)"
    if bbox:
        west, south, east, north = bbox
        joins += " JOIN projects_geo g ON g.id = p.id"
        where.append("g.max_lat >= ? AND g.min_lat <= ? AND g.max_lon >= ? AND g.min_lon <= ?")
        args += [south, north, west, east]
    if project_type:
        where.append("p.project_type = ?")
        args.append(project_type)
    if group == "halted":
        where.append("p.side_status IS NOT NULL")
    elif group == "unverified":
        where.append("p.stage_rank IS NULL AND p.side_status IS NULL")
    elif group in STAGE_GROUPS:
        where.append("p.side_status IS NULL AND p.stage_rank BETWEEN ? AND ?")
        args += STAGE_GROUPS[group]
    if facility_id:
        where.append("p.facility_id = ?")
        args.append(facility_id)
    rows = conn.execute(f"SELECT p.*, f.name AS facility FROM projects p "
                        f"LEFT JOIN facilities f ON f.id = p.facility_id{joins} "
                        f"WHERE {' AND '.join(where)} ORDER BY {order}", args).fetchall()
    ids = [r["id"] for r in rows]
    upcoming = _upcoming(conn, ids)
    return [_summary(r) | {"next": upcoming.get(r["id"])} for r in rows]


def _summary(p: sqlite3.Row) -> dict:
    group = "halted" if p["side_status"] else (
        STAGE_BY_RANK[p["stage_rank"]].group if p["stage_rank"] else "unverified")
    return {
        "id": p["id"], "slug": p["slug"], "title": p["title"], "facility": p["facility"], "address": p["address"],
        "area": p["area"], "type": p["project_type"], "type_label": PROJECT_TYPES[p["project_type"]],
        "lat": p["lat"], "lon": p["lon"], "stage": p["stage"], "group": group,
        "status": status_label(p), "since": p["status_since"],
    }


def status_label(p: sqlite3.Row) -> str:
    if p["side_status"]:
        return SIDE_LABELS[p["side_status"]]
    return STAGE_BY_RANK[p["stage_rank"]].label if p["stage_rank"] else UNVERIFIED_LABEL


def _upcoming(conn: sqlite3.Connection, ids: list[int]) -> dict[int, dict]:
    """The planned milestone that matters most: a missed one, otherwise the next one."""
    if not ids:
        return {}
    marks = ",".join("?" * len(ids))
    best: dict[int, dict] = {}
    for r in conn.execute(f"SELECT * FROM events WHERE track = 'planned' AND state IN ('open','overdue') "
                          f"AND project_id IN ({marks}) ORDER BY state = 'overdue' DESC, date_end, id", ids):
        best.setdefault(r["project_id"], {"label": MILESTONES[r["milestone"]].planned_label,
                                          "date": _label(r), "state": r["state"]})
    return best


def stage_counts(conn: sqlite3.Connection) -> dict[str, int]:
    counts: dict[str, int] = {}
    for r in conn.execute("SELECT * , NULL AS facility FROM projects WHERE merged_into IS NULL"):
        group = _summary(r)["group"]
        counts[group] = counts.get(group, 0) + 1
    return counts


# --- one project ----------------------------------------------------------------------


def find_project(conn: sqlite3.Connection, slug: str) -> sqlite3.Row | None:
    row = conn.execute("SELECT * FROM projects WHERE slug = ?", (slug,)).fetchone()
    while row and row["merged_into"]:
        row = conn.execute("SELECT * FROM projects WHERE id = ?", (row["merged_into"],)).fetchone()
    return row


def profile(conn: sqlite3.Connection, settings: Settings, project_id: int, today: date) -> dict:
    p = conn.execute("SELECT p.*, f.name AS facility, f.name_source_url FROM projects p "
                     "LEFT JOIN facilities f ON f.id = p.facility_id WHERE p.id = ?", (project_id,)).fetchone()
    evidence = _evidence(conn, project_id)
    events = [_event(r, evidence.get(r["id"], [])) for r in conn.execute(
        "SELECT * FROM events WHERE project_id = ?", (project_id,))]
    actual = sorted((e for e in events if e["track"] == "actual"), key=_by_date)
    planned = sorted((e for e in events if e["track"] == "planned"), key=_by_date)
    basis = next((e for e in actual if e["id"] == p["status_event_id"]), None)
    ahead = [e for e in actual if e["state"] == "reported" and (e["rank"] or 0) > (p["stage_rank"] or 0)]
    return _summary(p) | {
        "scope": p["scope"], "owner": p["owner"], "zip": p["zip"], "valuation": p["valuation"],
        "floor_area": p["floor_area"], "origin": p["origin"], "facility_source_url": p["name_source_url"],
        "aliases": [r["name"] for r in conn.execute(
            "SELECT name FROM project_aliases WHERE project_id = ? ORDER BY name", (project_id,))],
        "identifiers": [dict(r) for r in conn.execute(
            "SELECT scheme, value FROM project_identifiers WHERE project_id = ? ORDER BY value", (project_id,))],
        "participants": [dict(r) for r in conn.execute(
            "SELECT t.role, t.name, d.title AS document, d.url, s.publisher FROM participants t "
            "LEFT JOIN documents d ON d.id = t.document_id LEFT JOIN sources s ON s.id = d.source_id "
            "WHERE t.project_id = ? ORDER BY t.role, t.name", (project_id,))],
        "basis": basis and {k: basis[k] for k in ("id", "label", "date", "date_kind", "detail", "human")} | {
            "source": next((c["publisher"] for c in basis["evidence"] if c["confirms"]), None)},
        "stages": _stage_strip(p, actual, planned),
        "events": actual, "forecasts": planned,
        "reported_ahead": [{"label": e["label"], "date": e["date"], "date_kind": e["date_kind"]} for e in ahead],
        "freshness": freshness(conn, project_id, settings.stale_days, today),
        "activity": _activity(p, actual, today),
        "siblings": [s for s in list_projects(conn, today, facility_id=p["facility_id"]) if s["id"] != project_id]
        if p["facility_id"] else [],
        "photos": [dict(r) for r in conn.execute(
            "SELECT DISTINCT d.photo_url AS url, d.title, d.published, d.url AS page FROM documents d "
            "JOIN claims c ON c.document_id = d.id WHERE c.project_id = ? AND d.photo_url IS NOT NULL "
            "ORDER BY d.published DESC", (project_id,))],
        "rejected": [_claim_line(r) | {"id": r["id"]} for r in conn.execute(
            "SELECT * FROM claims WHERE project_id = ? AND verdict = 'rejected' ORDER BY id", (project_id,))],
        "history": [dict(r) for r in conn.execute(
            "SELECT kind, summary, material, created_at FROM changes WHERE project_id = ? AND baseline = 0 "
            "ORDER BY id DESC LIMIT 20", (project_id,))],
    }


def _by_date(e: dict) -> tuple:
    return (e["sort"] or "9999", e["rank"] or 0, e["id"])


def _label(row) -> str | None:
    value = date_from_row(row)
    return value.label() if value else None


def _event(r: sqlite3.Row, evidence: list[dict]) -> dict:
    m = MILESTONES[r["milestone"]]
    planned = r["track"] == "planned"
    qualifier = r["qualifier"]
    out = {
        "id": r["id"], "track": r["track"], "milestone": r["milestone"], "rank": m.rank,
        "label": m.planned_label if planned else m.label, "note": m.note, "qualifier": qualifier,
        "date": _label(r), "date_kind": r["date_kind"], "sort": r["date_start"], "state": r["state"],
        "detail": r["detail"], "date_conflict": bool(r["date_conflict"]), "rolling": m.rolling,
        "confirmers": [ROLE_LABELS[c].lower() for c in sorted(m.confirmers)], "evidence": evidence,
        "human": next((c["verdict"] for c in evidence if c["verdict"]), None),
    }
    if m.key == "topped_out" and qualifier:
        out["label"] = f"{qualifier.capitalize()} structure topped out"
    if planned:
        out["revisions"] = _revisions(evidence)
    return out


def _revisions(evidence: list[dict]) -> list[dict]:
    """How the planned date moved. Repeats of the same date collapse into the first."""
    out: list[dict] = []
    for c in sorted(evidence, key=lambda c: (c["stated_on"], c["id"])):
        if not out or out[-1]["date"] != c["date"]:
            out.append({"date": c["date"], "stated_on": c["stated_on"], "publisher": c["publisher"],
                        "undated": c["undated"], "start": c["start"], "end": c["end"]})
    for before, after in zip(out, out[1:]):
        if not (before["end"] and after["end"]):
            continue
        if before["start"] <= after["end"] and after["start"] <= before["end"]:
            after["shift_days"] = 0  # said more or less exactly, not moved
        else:
            after["shift_days"] = (date.fromisoformat(after["end"]) - date.fromisoformat(before["end"])).days
    return out


def _evidence(conn: sqlite3.Connection, project_id: int) -> dict[int, list[dict]]:
    out: dict[int, list[dict]] = {}
    for r in conn.execute(
            "SELECT c.*, d.title, d.url, d.data_url, d.doc_type, d.published, s.publisher, s.role, s.name AS source, "
            "s.license, v.rev_no, v.fetched_at FROM claims c JOIN documents d ON d.id = c.document_id "
            "JOIN sources s ON s.id = d.source_id JOIN document_revisions v ON v.id = c.revision_id "
            # A superseded plan is schedule history. A superseded record is just an older read.
            "WHERE c.project_id = ? AND c.event_id IS NOT NULL AND (c.state = 'accepted' OR "
            "(c.state = 'superseded' AND c.modality = 'planned')) ORDER BY c.stated_on, c.id", (project_id,)):
        out.setdefault(r["event_id"], []).append({
            "id": r["id"], "document_id": r["document_id"], "subject": r["subject"], "title": r["title"],
            "doc_type": r["doc_type"], "url": r["url"], "data_url": r["data_url"], "publisher": r["publisher"],
            "source": r["source"], "license": r["license"], "role": ROLE_LABELS[r["role"]],
            "confirms": r["modality"] == "actual" and r["state"] == "accepted" and (
                r["verdict"] == "confirmed" or (r["verdict"] is None and can_confirm(r["milestone"], r["role"]))),
            "quote": r["quote"], "date": _label(r), "start": r["date_start"], "end": r["date_end"], "date_kind": r["date_kind"],
            "stated_on": r["stated_on"], "undated": bool(r["undated"]), "published": r["published"], "retrieved": r["fetched_at"],
            "revision": r["rev_no"], "state": r["state"], "verdict": r["verdict"], "method": r["method"]})
    return out


def _stage_strip(p: sqlite3.Row, actual: list[dict], planned: list[dict]) -> list[dict]:
    """Each stage with its evidence, or an honest gap where none was found."""
    strip = []
    for stage in STAGES:
        def pick(items, states):
            return next((e for e in items if e["rank"] == stage.rank and e["state"] in states), None)
        done, said = pick(actual, ("confirmed",)), pick(actual, ("reported",))
        plan = pick(planned, ("open", "overdue"))
        state, source = (("confirmed", done) if done else ("reported", said) if said else
                         (plan["state"], plan) if plan else ("none", None))
        if state == "none" and (p["stage_rank"] or 0) > stage.rank:
            state = "gap"  # later stages are proven, but no record of this one was found
        strip.append({"key": stage.key, "label": stage.label, "state": state,
                      "date": source and source["date"], "date_kind": source and source["date_kind"],
                      "current": p["stage_rank"] == stage.rank})
    return strip


def _activity(p: sqlite3.Row, actual: list[dict], today: date) -> dict | None:
    dated = [e for e in actual if e["state"] == "confirmed" and e["sort"]]
    if not dated:
        return None
    last = max(dated, key=lambda e: e["sort"])
    age = (today - date.fromisoformat(last["sort"])).days
    return {"label": last["label"], "date": last["date"], "detail": last["detail"],
            "quiet": p["stage"] in ("permitted", "construction") and not p["side_status"] and age > QUIET_DAYS}


def freshness(conn: sqlite3.Connection, project_id: int, stale_days: int, today: date) -> dict:
    """How well we are watching, which is a separate question from how the project is doing."""
    checks = [dict(r) for r in conn.execute(
        "SELECT k.*, s.name, s.publisher, s.data_as_of FROM project_checks k JOIN sources s ON s.id = k.source_id "
        "WHERE k.project_id = ? ORDER BY s.publisher, s.name", (project_id,))]
    if not checks:
        return {"state": "never", "checks": [], "last_checked": None}
    successes = [c["last_success_at"] for c in checks if c["last_success_at"]]
    failing = [c for c in checks if c["last_outcome"] != "ok"]
    last = max(successes, default=None)
    state = "current"
    if failing:
        state = "failing"
    elif last and datetime.fromisoformat(last).date() < date.today() - timedelta(days=stale_days):
        state = "stale"
    return {"state": state, "last_checked": last, "failing": [c["name"] for c in failing],
            "checks": [{k: c[k] for k in ("name", "publisher", "last_attempt_at", "last_success_at", "last_outcome",
                                          "last_error", "failures", "data_as_of")} for c in checks]}


# --- everything else ------------------------------------------------------------------


def document(conn: sqlite3.Connection, document_id: int) -> dict | None:
    d = conn.execute("SELECT d.*, s.name AS source, s.publisher, s.role, s.license, s.access_basis FROM documents d "
                     "JOIN sources s ON s.id = d.source_id WHERE d.id = ?", (document_id,)).fetchone()
    if d is None:
        return None
    return {k: d[k] for k in ("id", "title", "doc_type", "url", "data_url", "published", "source", "publisher",
                              "license", "access_basis", "first_seen_at", "last_seen_at")} | {
        "role": ROLE_LABELS[d["role"]],
        "revisions": [dict(r) for r in conn.execute(
            "SELECT rev_no, content, fetched_at FROM document_revisions WHERE document_id = ? ORDER BY rev_no DESC",
            (document_id,))]}


def recent_changes(conn: sqlite3.Connection, limit: int = 40) -> list[dict]:
    return [dict(r) for r in conn.execute(
        "SELECT c.kind, c.summary, c.created_at, p.title, p.slug, f.name AS facility FROM changes c "
        "JOIN projects p ON p.id = c.project_id LEFT JOIN facilities f ON f.id = p.facility_id "
        "WHERE c.material = 1 AND c.baseline = 0 AND p.merged_into IS NULL ORDER BY c.id DESC LIMIT ?", (limit,))]


def sources(conn: sqlite3.Connection) -> list[dict]:
    return [dict(r) | {"role": ROLE_LABELS[r["role"]]} for r in conn.execute(
        "SELECT s.*, k.checked_at, k.outcome, k.error, k.documents, "
        "(SELECT MAX(checked_at) FROM source_checks WHERE source_id = s.id AND outcome = 'ok') AS last_ok "
        "FROM sources s LEFT JOIN source_checks k ON k.id = "
        "(SELECT MAX(id) FROM source_checks WHERE source_id = s.id) ORDER BY s.role = 'press', s.publisher, s.name")]


def review_queue(conn: sqlite3.Connection) -> list[dict]:
    out = []
    for r in conn.execute("SELECT r.*, d.title AS document, d.url, d.published, s.publisher, s.role, p.title AS project, "
                          "p.slug FROM review_items r LEFT JOIN documents d ON d.id = r.document_id "
                          "LEFT JOIN sources s ON s.id = d.source_id LEFT JOIN projects p ON p.id = r.project_id "
                          "WHERE r.status = 'open' ORDER BY r.id"):
        payload = json.loads(r["payload"])
        item = {k: r[k] for k in ("id", "kind", "reason", "document_id", "document", "url", "published", "publisher",
                                  "project", "slug", "subject", "created_at")}
        item["role"] = ROLE_LABELS[r["role"]] if r["role"] else None
        item["title"] = payload.get("title") or r["subject"] or r["document"]
        item["quote"] = payload.get("quote")
        item["can_create"] = bool(payload.get("seed"))
        item["candidates"] = [c | {"facility": f["name"] if (f := conn.execute(
            "SELECT f.name FROM projects p JOIN facilities f ON f.id = p.facility_id WHERE p.id = ?",
            (c["project_id"],)).fetchone()) else None} for c in payload.get("candidates", [])]
        if r["kind"] == "match":
            item["claims"] = [_claim_line(c) for c in conn.execute(
                "SELECT * FROM claims WHERE document_id = ? AND subject = ? AND project_id IS NULL",
                (r["document_id"], r["subject"]))]
        elif "claim_id" in payload:
            claim = conn.execute("SELECT * FROM claims WHERE id = ?", (payload["claim_id"],)).fetchone()
            item["claims"], item["is_claim"] = [_claim_line(claim)], True
        elif "event_id" in payload:
            event = conn.execute("SELECT * FROM events WHERE id = ?", (payload["event_id"],)).fetchone()
            item["claims"] = [_claim_line(c) for c in conn.execute(
                "SELECT * FROM claims WHERE event_id = ? AND state = 'accepted'", (event["id"],))] if event else []
        out.append(item)
    return out


def _claim_line(c: sqlite3.Row) -> dict:
    m = MILESTONES[c["milestone"]]
    return {"label": m.planned_label if c["modality"] == "planned" else m.label, "modality": c["modality"],
            "date": _label(c), "date_kind": c["date_kind"], "quote": c["quote"]}


def corrections(conn: sqlite3.Connection, limit: int = 100) -> list[dict]:
    return [dict(r) | {"label": _CORRECTIONS.get(r["action"], r["action"])} for r in conn.execute(
        "SELECT * FROM corrections ORDER BY id DESC LIMIT ?", (limit,))]


def vocabulary() -> dict:
    return {
        "types": PROJECT_TYPES, "roles": ROLE_LABELS,
        "stages": [{"key": s.key, "label": s.label, "rank": s.rank} for s in STAGES],
        "milestones": [{"key": m.key, "label": m.label, "planned_label": m.planned_label,
                        "confirmers": sorted(m.confirmers)} for m in MILESTONES.values() if not m.rolling],
    }
