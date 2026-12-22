"""Turn claims into events and a project status.

This is a pure function: the same claims and the same date always give the same answer.
Running a refresh twice therefore cannot duplicate an event or move a status.

Rules enforced here:

* Only a source whose role may confirm a milestone (vocab.can_confirm), or a person's
  recorded decision, makes an event "confirmed". Everything else is "reported".
* Only confirmed events that actually happened set the stage. Planned dates never do,
  even after the planned date has passed: they become "overdue", which means no
  confirmation was found, not that the milestone happened or was missed.
* Several documents describing one happening make one event with several citations.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import date

from .dates import FuzzyDate
from .vocab import MILESTONES, ROLE_WEIGHT, STAGE_BY_RANK, UNVERIFIED, can_confirm

SAME_EVENT_DAYS = 45        # two dates this close describe the same one-off milestone
SAME_REPEATABLE_DAYS = 21   # tighter for things that happen more than once
COMPLETION = {"completed", "final_inspection", "permit_finaled"}


@dataclass(frozen=True)
class Claim:
    id: int
    milestone: str
    modality: str               # 'actual' | 'planned'
    role: str                   # role of the source that made it
    stated_on: date
    date: FuzzyDate | None = None
    date_kind: str = "on"       # 'by': known to have happened no later than the date
    qualifier: str = ""
    state: str = "accepted"
    verdict: str | None = None
    event_id: int | None = None
    detail: str | None = None

    @property
    def confirms(self) -> bool:
        return self.verdict == "confirmed" or can_confirm(self.milestone, self.role)

    @property
    def weight(self) -> int:
        return 10 if self.verdict == "confirmed" else ROLE_WEIGHT[self.role]


@dataclass
class Event:
    track: str
    milestone: str
    qualifier: str
    date: FuzzyDate | None
    date_kind: str
    state: str
    claim_ids: list[int]
    prior_event_ids: list[int]
    detail: str | None = None
    date_conflict: bool = False
    id: int | None = None


@dataclass
class Resolution:
    events: list[Event] = field(default_factory=list)
    stage_rank: int | None = None
    side: str | None = None
    since: date | None = None
    status_event: Event | None = None
    part_finished: bool = False  # some, not all, of the project's permits are finished

    @property
    def stage(self) -> str:
        return STAGE_BY_RANK[self.stage_rank].key if self.stage_rank else UNVERIFIED


def resolve(claims: list[Claim], today: date) -> Resolution:
    live = [c for c in claims if c.verdict != "rejected"]
    actual = [c for c in live if c.modality == "actual" and c.state == "accepted"]
    # A plan that was later revised stays in the record: it is the schedule history.
    planned = [c for c in live if c.modality == "planned" and c.state in ("accepted", "superseded")]

    events = [_actual_event(m, group) for m in MILESTONES
              for group in _cluster(m, [c for c in actual if c.milestone == m])]
    result = Resolution(events=events)
    _set_status(result)
    result.events += _forecasts(planned, result, today)
    return result


# --- things that happened -------------------------------------------------------------


def _cluster(milestone: str, claims: list[Claim]) -> list[list[Claim]]:
    if not claims:
        return []
    spec = MILESTONES[milestone]
    if spec.rolling:
        return [claims]
    # Most specific first, so vaguer statements attach to well-identified events.
    ordered = sorted(claims, key=lambda c: (
        c.qualifier == "", c.date is None, c.date_kind != "on", -c.weight, c.stated_on, c.id))
    clusters: list[list[Claim]] = []
    for claim in ordered:
        fits = [(gap, i) for i, group in enumerate(clusters)
                if (gap := _fit(claim, group, spec.repeatable)) is not None]
        if fits:
            clusters[min(fits)[1]].append(claim)
        else:
            clusters.append([claim])
    return clusters


def _fit(claim: Claim, group: list[Claim], repeatable: bool) -> int | None:
    """Days apart if the claim describes the same happening as the group, else None."""
    qualifiers = {c.qualifier for c in group if c.qualifier}
    if claim.qualifier and qualifiers:
        return 0 if claim.qualifier in qualifiers else None
    exact = [c.date for c in group if c.date and c.date_kind == "on"]
    if claim.date is None or claim.date_kind == "by" or not exact:
        if repeatable:
            dated = [c.date for c in group if c.date]
            if claim.date is None or not dated:
                return None
            gap = min(claim.date.gap_days(d) for d in dated)
            return gap if gap <= SAME_REPEATABLE_DAYS else None
        return 0
    gap = min(claim.date.gap_days(d) for d in exact)
    if gap <= (SAME_REPEATABLE_DAYS if repeatable else SAME_EVENT_DAYS):
        return gap
    if repeatable or qualifiers or claim.qualifier:
        return None
    return gap  # one-off milestone, far-apart dates: one event whose sources disagree


def _actual_event(milestone: str, group: list[Claim]) -> Event:
    confirming = [c for c in group if c.confirms]
    basis = confirming or group
    exact = [c for c in basis if c.date and c.date_kind == "on"]
    if MILESTONES[milestone].rolling:
        chosen = max(basis, key=lambda c: (c.date.end if c.date else date.min, c.id))
    elif exact:
        chosen = min(exact, key=lambda c: (-c.weight, c.date.width, -c.stated_on.toordinal(), c.id))
    else:
        chosen = min(basis, key=lambda c: (c.date.end if c.date else date.max, c.id))

    dates = [c.date for c in group if c.date and c.date_kind == "on"]
    conflict = (not MILESTONES[milestone].rolling and not MILESTONES[milestone].repeatable
                and any(a.gap_days(b) > SAME_EVENT_DAYS for a in dates for b in dates))
    qualifier = next((c.qualifier for c in group if c.qualifier), "")
    # A detail belongs to the date it came with; never borrow one from a different date.
    detail = chosen.detail or next(
        (c.detail for c in basis if c.detail and (c.date, c.date_kind) == (chosen.date, chosen.date_kind)), None)
    return Event(
        track="actual", milestone=milestone, qualifier=qualifier, date=chosen.date,
        date_kind=chosen.date_kind if chosen.date else "on",
        state="confirmed" if confirming else "reported",
        claim_ids=[c.id for c in group],
        prior_event_ids=sorted({c.event_id for c in group if c.event_id}),
        detail=detail, date_conflict=conflict)


# --- status ---------------------------------------------------------------------------


def _set_status(result: Resolution) -> None:
    confirmed = [e for e in result.events if e.state == "confirmed"]
    permits = {e.qualifier for e in confirmed if e.milestone == "permit_issued" and e.qualifier}

    def effective_rank(event: Event) -> int | None:
        """Finishing one of several permits does not finish the project."""
        rank = MILESTONES[event.milestone].rank
        if rank in (60, 70) and event.qualifier in permits and len(permits) > 1:
            done = {e.qualifier for e in confirmed
                    if (MILESTONES[e.milestone].rank or 0) >= rank and e.qualifier}
            if not permits <= done:
                result.part_finished = True
                return 50
        return rank

    ranked = [(r, e) for e in confirmed if (r := effective_rank(e)) is not None]
    if ranked:
        top = max(r for r, _ in ranked)
        leading = [e for r, e in ranked if r == top]
        basis = min(leading, key=lambda e: e.date.start if e.date else date.max)
        result.stage_rank = top
        result.status_event = basis
        result.since = basis.date.start if basis.date else None

    # Interruptions hold until something confirmed happens after them.
    def when(event: Event) -> date:
        return event.date.end if event.date else date.min

    for event in sorted((e for e in confirmed if MILESTONES[e.milestone].side), key=when):
        side = MILESTONES[event.milestone].side
        if side == "permit_expired" and permits - {event.qualifier}:
            continue
        result.side = None if side == "clear" else side
        if side != "clear":
            later = any(when(e) > when(event) for e in confirmed
                        if MILESTONES[e.milestone].rank or e.milestone == "latest_inspection")
            if side != "cancelled" and later:
                result.side = None
            else:
                result.status_event, result.since = event, event.date.start if event.date else None


# --- plans and predictions ------------------------------------------------------------


def _forecasts(claims: list[Claim], result: Resolution, today: date) -> list[Event]:
    groups: dict[tuple[str, str], list[Claim]] = {}
    for claim in claims:
        groups.setdefault((claim.milestone, claim.qualifier), []).append(claim)
    for milestone in {m for m, _ in groups}:
        named = [k for k in groups if k[0] == milestone and k[1]]
        if len(named) == 1 and (milestone, "") in groups:
            groups[named[0]] += groups.pop((milestone, ""))

    events = []
    for (milestone, qualifier), group in groups.items():
        current = [c for c in group if c.state == "accepted"]
        if not current:
            continue
        latest = max(current, key=lambda c: (c.stated_on, c.weight, c.id))
        events.append(Event(
            track="planned", milestone=milestone, qualifier=qualifier, date=latest.date,
            date_kind=latest.date_kind, state=_forecast_state(milestone, qualifier, latest, result, today),
            claim_ids=[c.id for c in group],
            prior_event_ids=sorted({c.event_id for c in group if c.event_id}),
            detail=latest.detail))
    return events


def _forecast_state(milestone: str, qualifier: str, latest: Claim, result: Resolution,
                    today: date) -> str:
    equivalents = COMPLETION if milestone in COMPLETION else {milestone}
    for event in result.events:
        if event.track != "actual" or event.state != "confirmed" or event.milestone not in equivalents:
            continue
        if qualifier and event.qualifier and qualifier != event.qualifier:
            continue
        if MILESTONES[milestone].repeatable and (
                event.date is None or event.date.end < latest.stated_on):
            continue
        return "met"
    if result.side == "cancelled":
        return "void"
    rank = MILESTONES[milestone].rank or 49  # ceremonies are moot once building is under way
    if result.stage_rank and result.stage_rank > rank:
        return "passed"
    if latest.date and latest.date.end < today:
        return "overdue"
    return "open"
