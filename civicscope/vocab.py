"""The controlled vocabulary: milestones, stages, source roles and who may confirm what.

Every rule about what counts as proof lives in this file, so it can be read and argued
with in one place.

Two ideas carry most of the weight:

* A milestone has a set of source *roles* that are able to confirm it. A building
  department can confirm that it issued a certificate of occupancy; a newspaper cannot.
  A claim from any other role is kept and shown as "reported", and never moves status.
* Only some milestones advance the project's stage. A groundbreaking ceremony, for
  example, is recorded but does not show that building work began (at the Colburn Center
  in Los Angeles the ceremony came four months before the building permit).
"""

from __future__ import annotations

from dataclasses import dataclass

# --- source roles ---------------------------------------------------------------------

REGULATOR = "regulator"  # the authority that issues permits, inspections, occupancy
OWNER = "owner"          # the agency or institution that owns the project
CONTRACTOR = "contractor"
PRESS = "press"
PUBLIC = "public"        # contributed by a member of the public

ROLE_LABELS = {
    REGULATOR: "Permitting authority",
    OWNER: "Project owner",
    CONTRACTOR: "Contractor",
    PRESS: "News report",
    PUBLIC: "Public contribution",
}

# Used only to pick between sources that disagree about a date.
ROLE_WEIGHT = {REGULATOR: 5, OWNER: 4, CONTRACTOR: 3, PRESS: 2, PUBLIC: 1}

# --- stages ---------------------------------------------------------------------------


@dataclass(frozen=True)
class Stage:
    key: str
    rank: int
    label: str
    group: str  # coarse grouping used for map colours


STAGES = [
    Stage("proposed", 10, "Proposed", "planning"),
    Stage("approved", 20, "Approved", "planning"),
    Stage("contracted", 30, "Contract awarded", "planning"),
    Stage("permitted", 40, "Permitted", "permitted"),
    Stage("construction", 50, "Under construction", "construction"),
    Stage("complete", 60, "Construction complete", "finished"),
    Stage("occupancy", 70, "Cleared for occupancy", "finished"),
    Stage("open", 80, "Open", "finished"),
]
STAGE_BY_RANK = {s.rank: s for s in STAGES}
STAGE_BY_KEY = {s.key: s for s in STAGES}

UNVERIFIED = "unverified"  # nothing confirmed yet
UNVERIFIED_LABEL = "No verified status"

# Conditions that interrupt a project rather than advancing it.
SIDE_LABELS = {
    "cancelled": "Cancelled",
    "on_hold": "On hold",
    "permit_expired": "Permit expired",
}

# --- milestones -----------------------------------------------------------------------


@dataclass(frozen=True)
class Milestone:
    key: str
    label: str
    planned_label: str
    rank: int | None = None               # stage this proves, if any
    confirmers: frozenset[str] = frozenset()
    repeatable: bool = False              # can happen more than once per project
    rolling: bool = False                 # one event whose date moves forward
    side: str | None = None               # interrupts (or clears) progress
    note: str = ""


def _m(key, label, planned, rank=None, confirmers=(), **kw):
    return Milestone(key, label, planned, rank, frozenset(confirmers), **kw)


_MILESTONES = [
    _m("announced", "Project announced", "Announcement", 10, (OWNER, REGULATOR)),
    _m("application_submitted", "Permit application submitted",
       "Permit application", 10, (REGULATOR,)),
    _m("approved", "Project approved", "Approval", 20, (OWNER, REGULATOR), repeatable=True),
    _m("bids_requested", "Bids requested", "Request for bids", 20, (OWNER,), repeatable=True),
    _m("contract_awarded", "Contract awarded", "Contract award", 30, (OWNER,), repeatable=True),
    _m("plans_approved", "Plan check approved", "Plan check approval", None, (REGULATOR,),
       note="Plans passed review. The permit itself may still be outstanding."),
    _m("permit_issued", "Building permit issued", "Building permit", 40, (REGULATOR,),
       note="Permission to build. It does not show that work has begun."),
    _m("groundbreaking", "Groundbreaking ceremony", "Groundbreaking ceremony", None, (OWNER,),
       note="A ceremony. It does not by itself show that building work began."),
    _m("construction_started", "Construction under way", "Construction start", 50,
       (OWNER, REGULATOR)),
    _m("foundation_inspected", "Foundation inspected", "Foundation inspection", 50,
       (REGULATOR,)),
    _m("frame_inspected", "Structural frame inspected", "Frame inspection", 50,
       (REGULATOR,)),
    _m("topped_out", "Structure topped out", "Topping out", 50, (OWNER,)),
    _m("progress_reported", "Construction progress reported", "Progress report", 50, (OWNER,),
       repeatable=True),
    _m("latest_inspection", "Latest inspection on record", "Inspection", None, (REGULATOR,),
       rolling=True, note="Shows recent activity on site. It does not mean the work passed."),
    _m("final_inspection", "Final inspection approved", "Final inspection", 60, (REGULATOR,)),
    _m("permit_finaled", "Permit finaled", "Permit close-out", 60, (REGULATOR,)),
    _m("completed", "Construction completed", "Completion", 60, (OWNER,)),
    _m("occupancy", "Certificate of occupancy issued", "Certificate of occupancy", 70,
       (REGULATOR,), note="The building may legally be occupied. It may not be open yet."),
    _m("opened", "Opened", "Opening", 80, (OWNER,)),
    _m("on_hold", "Project put on hold", "Pause", None, (OWNER, REGULATOR),
       repeatable=True, side="on_hold"),
    _m("resumed", "Project resumed", "Restart", None, (OWNER, REGULATOR),
       repeatable=True, side="clear"),
    _m("cancelled", "Project cancelled", "Cancellation", None, (OWNER,), side="cancelled"),
    _m("permit_expired", "Building permit expired", "Permit expiry", None, (REGULATOR,),
       side="permit_expired"),
]
MILESTONES: dict[str, Milestone] = {m.key: m for m in _MILESTONES}

# --- project types --------------------------------------------------------------------

PROJECT_TYPES = {
    "school": "School or college",
    "health": "Hospital or clinic",
    "culture": "Arts, assembly or recreation",
    "civic": "Government building",
    "transport": "Airport or transport",
    "utility": "Water, power or waste",
    "development": "Major development",
    "other": "Other",
}


def can_confirm(milestone: str, role: str) -> bool:
    return role in MILESTONES[milestone].confirmers
