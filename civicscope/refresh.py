"""The repeatable refresh: check every source, take in what changed, settle, alert.

One failing source never stops the others, and a failed check is recorded as exactly
that. It never changes a project's status.
"""

from __future__ import annotations

import json
import logging
import sqlite3
import threading
from datetime import date, datetime, timedelta, timezone
from email.utils import parsedate_to_datetime

from . import alerts
from .config import ROOT, Settings
from .connectors.base import Batch
from .connectors.demo import DemoConnector, load_scenario, step_index
from .connectors.ladbs import LadbsConnector
from .connectors.pages import PagesConnector
from .db import get_meta, now, set_meta, transaction
from .fetch import PoliteClient
from .ledger import add_review, finish_run, ingest, settle, start_run

log = logging.getLogger("civicscope")
_busy = threading.Lock()
SILENCE = timedelta(minutes=10)  # a refresh that has shown no life for this long has died
BUSY = "A refresh is already running. If one was interrupted, try again in a few minutes."


class RefreshBusy(Exception):
    """Another refresh is already running."""


def load_region(name: str) -> dict:
    return json.loads((ROOT / "regions" / f"{name}.json").read_text(encoding="utf-8"))


def install_region(conn: sqlite3.Connection, region: dict, demo: bool = False) -> None:
    """Register the region's sources. Safe to run at every start."""
    with transaction(conn):
        existing = get_meta(conn, "region")
        if existing and existing != region["id"]:
            raise RuntimeError(f"This database holds '{existing}', not '{region['id']}'. "
                               "Use a separate database for each region.")
        set_meta(conn, "region", region["id"])
        set_meta(conn, "region_name", region["name"])
        set_meta(conn, "view", json.dumps({"center": region["center"], "zoom": region["zoom"]}))
        set_meta(conn, "demo", "1" if demo else "")
        for s in region["sources"]:
            conn.execute(
                "INSERT INTO sources (id, name, publisher, role, homepage, license, access_basis) "
                "VALUES (?,?,?,?,?,?,?) ON CONFLICT(id) DO UPDATE SET name = excluded.name, "
                "publisher = excluded.publisher, role = excluded.role, homepage = excluded.homepage, "
                "license = excluded.license, access_basis = excluded.access_basis",
                (s["id"], s["name"], s["publisher"], s["role"], s.get("homepage"), s.get("license"),
                 s.get("access_basis")))


def today_for(conn: sqlite3.Connection) -> date:
    """The demo runs on its own calendar; live data uses the real one."""
    fixed = get_meta(conn, "demo_today")
    return date.fromisoformat(fixed) if fixed else date.today()


def in_progress(conn: sqlite3.Connection) -> bool:
    """Whether any process, not only this one, is refreshing this database."""
    row = conn.execute(
        "SELECT MAX(r.started_at, COALESCE((SELECT MAX(checked_at) FROM source_checks WHERE run_id = r.id), '')) AS t "
        "FROM runs r WHERE r.status = 'running' AND r.kind = 'refresh' ORDER BY r.id DESC LIMIT 1").fetchone()
    return bool(row) and datetime.now(timezone.utc) - datetime.fromisoformat(row["t"]) < SILENCE


def refresh(conn: sqlite3.Connection, settings: Settings, *, connectors: list | None = None,
            today: date | None = None) -> dict:
    if not _busy.acquire(blocking=False):
        raise RefreshBusy(BUSY)
    client = None
    try:
        scenario = load_scenario() if get_meta(conn, "demo") else None
        step = None
        if connectors is None:
            if scenario:
                step = step_index(conn, scenario)
                today = date.fromisoformat(scenario["steps"][step]["date"])
                set_meta(conn, "demo_today", today.isoformat())
                connectors = [DemoConnector(scenario)]
            else:
                region = load_region(settings.region)
                client = PoliteClient(settings.contact)
                connectors = [LadbsConnector(region, client, settings.socrata_token), PagesConnector(region, client)]
        today = today or today_for(conn)
        result = _run(conn, connectors, today)
        if step is not None:
            set_meta(conn, "demo_step", str(step))
        return result
    finally:
        if client:
            client.close()
        _busy.release()


def _run(conn: sqlite3.Connection, connectors: list, today: date) -> dict:
    with transaction(conn):
        if in_progress(conn):
            raise RefreshBusy(BUSY)
        conn.execute("UPDATE runs SET status = 'failed', finished_at = ? WHERE status = 'running'", (now(),))
        run_id = start_run(conn, "refresh")
    stats = {"documents": 0, "changed_documents": 0, "new_projects": 0, "changes": 0, "alerts": 0,
             "sources_ok": 0, "sources_failed": 0}
    try:
        for connector in connectors:
            if hasattr(connector, "prefetch"):
                connector.prefetch()  # slow websites can be read while the first source loads
        for connector in connectors:
            for batch in connector.batches(conn, today):
                with transaction(conn):
                    _take_in(conn, run_id, batch, stats, today)
        with transaction(conn):
            # Every project, not only those with new documents: a planned date can pass
            # on a day when no source says anything.
            everyone = {r["id"] for r in conn.execute("SELECT id FROM projects WHERE merged_into IS NULL")}
            stats["changes"] = settle(conn, run_id, everyone, today)
            stats["alerts"] = alerts.deliver(conn, run_id)
            status = "ok" if not stats["sources_failed"] else ("partial" if stats["sources_ok"] else "failed")
            finish_run(conn, run_id, status, stats)
    except BaseException:
        finish_run(conn, run_id, "failed", stats)
        raise
    return {"run_id": run_id, "status": status, **stats}


def _take_in(conn: sqlite3.Connection, run_id: int, batch: Batch, stats: dict, today: date) -> None:
    changed, touched = 0, set(batch.covered_projects)
    for doc in batch.documents:
        result = ingest(conn, doc, today)
        touched |= result.project_ids
        changed += result.changed
        stats["new_projects"] += result.created_project
        for quote in doc.missing_quotes:
            add_review(conn, "claim", f"missing:{result.document_id}:{quote[:80]}", document_id=result.document_id,
                       project_id=next(iter(result.project_ids), None),
                       reason="Words we expected on this page are not there. It may have been edited.",
                       payload={"quote": quote})
    for scheme, value in batch.covered_identifiers:
        row = conn.execute("SELECT project_id FROM project_identifiers WHERE scheme = ? AND value = ?",
                           (scheme, value)).fetchone()
        if row:
            touched.add(row["project_id"])

    outcome = "ok" if not batch.error else ("blocked" if batch.blocked else "failed")
    stamp = now()
    conn.execute("INSERT INTO source_checks (run_id, source_id, checked_at, outcome, error, documents, changed) "
                 "VALUES (?,?,?,?,?,?,?)",
                 (run_id, batch.source_id, stamp, outcome, batch.error, len(batch.documents), changed))
    if batch.data_as_of:
        conn.execute("UPDATE sources SET data_as_of = ? WHERE id = ?", (_as_day(batch.data_as_of), batch.source_id))
    for project_id in touched:
        conn.execute(
            "INSERT INTO project_checks VALUES (?,?,?,?,?,?,?) ON CONFLICT (project_id, source_id) DO UPDATE SET "
            "last_attempt_at = excluded.last_attempt_at, "
            "last_success_at = COALESCE(excluded.last_success_at, last_success_at), "
            "last_outcome = excluded.last_outcome, last_error = excluded.last_error, "
            "failures = CASE WHEN excluded.last_outcome = 'ok' THEN 0 ELSE failures + 1 END",
            (project_id, batch.source_id, stamp, stamp if outcome == "ok" else None, outcome, batch.error,
             0 if outcome == "ok" else 1))
    stats["documents"] += len(batch.documents)
    stats["changed_documents"] += changed
    stats["sources_ok" if outcome == "ok" else "sources_failed"] += 1
    if batch.error:
        log.warning("%s: %s", batch.source_id, batch.error)


def _as_day(value: str) -> str:
    try:
        return date.fromisoformat(value[:10]).isoformat()
    except ValueError:
        return parsedate_to_datetime(value).date().isoformat()


def start_schedule(open_connection, settings: Settings, stop: threading.Event) -> threading.Thread:
    """Refresh every settings.refresh_hours, counted from the last finished refresh."""
    def due_in(conn) -> float:
        row = conn.execute("SELECT MAX(finished_at) AS t FROM runs WHERE kind = 'refresh'").fetchone()
        if not row["t"]:
            return 0
        due = datetime.fromisoformat(row["t"]) + timedelta(hours=settings.refresh_hours)
        return max((due - datetime.now(timezone.utc)).total_seconds(), 0)

    def loop() -> None:
        while not stop.is_set():
            conn = open_connection()
            try:
                wait = due_in(conn)
                if wait == 0:
                    refresh(conn, settings)
                    wait = due_in(conn)
            except Exception:
                log.exception("Scheduled refresh failed")
                wait = 900
            finally:
                conn.close()
            stop.wait(max(min(wait, 3600), 60))

    thread = threading.Thread(target=loop, name="civicscope-refresh", daemon=True)
    thread.start()
    return thread
