"""Follows and alerts.

An alert is raised only for a material change, at most once per project per run, and
never twice for the same development. Loading a project's history for the first time is
not news, so it produces no alerts beyond "now tracking" for people following an area.
"""

from __future__ import annotations

import hashlib
import json
import secrets
import sqlite3

from .db import now
from .vocab import PROJECT_TYPES, STAGE_BY_KEY

# Changes that say the same thing as another change in the bundle.
_REDUNDANT_WITH_EVENT = {"status"}
_OVERTURNS = {"retracted": ("confirmed", "reported"), "downgraded": ("confirmed",), "confirmed": ("downgraded",)}
_ORDER = ["confirmed", "status", "retracted", "downgraded", "date_corrected", "forecast_moved",
          "forecast_refined", "forecast_overdue", "forecast_added", "reported", "project_added"]


def hash_token(token: str) -> str:
    return hashlib.sha256(token.encode()).hexdigest()


def create_follower(conn: sqlite3.Connection) -> tuple[int, str]:
    token = secrets.token_urlsafe(24)
    follower_id = conn.execute("INSERT INTO followers (token_hash, feed_token, created_at) VALUES (?, ?, ?)",
                               (hash_token(token), secrets.token_urlsafe(18), now())).lastrowid
    return follower_id, token


def find_follower(conn: sqlite3.Connection, token: str | None) -> sqlite3.Row | None:
    if not token:
        return None
    return conn.execute("SELECT * FROM followers WHERE token_hash = ?", (hash_token(token),)).fetchone()


def clean_filter(raw: dict) -> dict:
    """Validate a follow filter. Raises ValueError with a message fit to show."""
    out: dict = {}
    if raw.get("type"):
        if raw["type"] not in PROJECT_TYPES:
            raise ValueError("Unknown project type.")
        out["type"] = raw["type"]
    if raw.get("stage"):
        if raw["stage"] not in STAGE_BY_KEY:
            raise ValueError("Unknown stage.")
        out["stage"] = raw["stage"]
    if raw.get("bbox"):
        box = [round(float(v), 4) for v in raw["bbox"]]
        if len(box) != 4 or box[0] >= box[2] or box[1] >= box[3]:
            raise ValueError("The map area is not valid.")
        out["bbox"] = box  # west, south, east, north
    if not out:
        raise ValueError("Choose an area, a project type or a milestone to follow.")
    return out


def filter_label(f: dict) -> str:
    what = PROJECT_TYPES[f["type"]] if "type" in f else "All projects"
    if "stage" in f:
        what += f" reaching \u201c{STAGE_BY_KEY[f['stage']].label}\u201d"
    return what + (" in the saved map area" if "bbox" in f else "")


def _filter_matches(f: dict, project: sqlite3.Row) -> bool:
    if "type" in f and project["project_type"] != f["type"]:
        return False
    if "bbox" in f:
        west, south, east, north = f["bbox"]
        if project["lat"] is None or not (south <= project["lat"] <= north and west <= project["lon"] <= east):
            return False
    return True


def _reached(f: dict, project: sqlite3.Row, rows: list[sqlite3.Row]) -> bool:
    """"Tell me when projects reach construction" means the crossing, not what follows it."""
    if "stage" not in f:
        return True
    return (rows[0]["rank_before"] or 0) < STAGE_BY_KEY[f["stage"]].rank <= (project["stage_rank"] or 0)


def deliver(conn: sqlite3.Connection, run_id: int) -> int:
    """Turn a run's material changes into alerts. Safe to call again for the same run."""
    changes: dict[int, list[sqlite3.Row]] = {}
    for row in conn.execute("SELECT * FROM changes WHERE run_id = ? AND material = 1 ORDER BY id", (run_id,)):
        if not row["baseline"] or row["kind"] == "project_added":
            changes.setdefault(row["project_id"], []).append(row)
    if not changes:
        return 0
    follows = conn.execute("SELECT * FROM follows ORDER BY follower_id").fetchall()
    sent = 0
    for project_id, rows in changes.items():
        project = conn.execute("SELECT * FROM projects WHERE id = ?", (project_id,)).fetchone()
        interested: dict[int, bool] = {}
        for follow in follows:
            direct = follow["project_id"] == project_id
            wanted = json.loads(follow["filter"]) if follow["filter"] else None
            if not direct and not (wanted and _filter_matches(wanted, project) and _reached(wanted, project, rows)):
                continue
            interested[follow["follower_id"]] = interested.get(follow["follower_id"], False) or direct
        for follower_id in interested:
            sent += _send(conn, follower_id, project, rows, run_id)
    return sent


def _send(conn: sqlite3.Connection, follower_id: int, project: sqlite3.Row,
          rows: list[sqlite3.Row], run_id: int) -> int:
    known = {r["signature"] for r in conn.execute(
        "SELECT signature FROM alerted_signatures WHERE follower_id = ?", (follower_id,))}
    fresh = [r for r in rows if r["signature"] not in known]
    if not fresh:
        return 0
    fresh.sort(key=lambda r: (_ORDER.index(r["kind"]) if r["kind"] in _ORDER else 99, r["id"]))
    kinds = {r["kind"] for r in fresh}
    lines = [r["summary"] for r in fresh
             if not (r["kind"] in _REDUNDANT_WITH_EVENT and "confirmed" in kinds)]
    conn.execute(
        "INSERT OR IGNORE INTO alerts (follower_id, project_id, run_id, headline, body, created_at) "
        "VALUES (?,?,?,?,?,?)",
        (follower_id, project["id"], run_id, lines[0], json.dumps(lines[1:5]), now()))
    for row in fresh:
        # Once told that something was withdrawn, a reader needs to hear if it is confirmed after all.
        for overturned in _OVERTURNS.get(row["kind"], ()):
            stem = row["signature"].replace(f"|{row['kind']}|", f"|{overturned}|", 1).rsplit("|", 1)[0] + "|"
            conn.execute("DELETE FROM alerted_signatures WHERE follower_id = ? AND substr(signature, 1, ?) = ?",
                         (follower_id, len(stem), stem))
        conn.execute("INSERT OR IGNORE INTO alerted_signatures VALUES (?, ?)", (follower_id, row["signature"]))
    return 1
