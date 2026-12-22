"""Los Angeles Department of Building and Safety, through the city's open data portal.

Four daily datasets share a permit number, so together they follow a building from
application to legal occupancy. What each field can and cannot prove is written out here,
because this is where most false progress would creep in:

* An inspection row exists for every *scheduled* visit. Only approvals count, and only of
  physical work: an approved "Pre-Inspection" happens before anything is built.
* "Partial Approval" of a "Final" inspection is not a final approval.
* A hospital permit marked OSHPD is a zoning review. The state issues the building permit.
* Some close-out dates are earlier than the permit itself. Those are data errors.
"""

from __future__ import annotations

import re
from collections import defaultdict
from datetime import date, timedelta
from typing import Iterator

from ..dates import FuzzyDate, parse_day
from ..fetch import PoliteClient
from ..identity import Identity
from ..textnorm import site_address, smart_title
from .base import Batch, ClaimDraft, ProjectSeed, SourceBlocked, SourceDocument, SourceError, canonical_json

SCHEME = "ladbs-permit"
PORTAL = "https://data.lacity.org"
PERMITS, APPLICATIONS, INSPECTIONS, COFO = "pi9x-tg5x", "gwh9-jnip", "9w5z-rg2h", "3f9m-afei"
SOURCE_IDS = {PERMITS: "ladbs-permits", APPLICATIONS: "ladbs-applications",
              INSPECTIONS: "ladbs-inspections", COFO: "ladbs-cofo"}
CHUNK = 20
PAGE = 50000                   # the portal's maximum
QUERY_SECONDS = 90
APPLICATION_ACTIVE_DAYS = 730  # skip applications nobody has touched for two years
_CITED = re.compile(r"\b(\d{5}-\d{2})\d{3}(-\d{5})\b")

# Only these fields are requested. The certificate dataset also lists license holders and
# applicants by name; people's names are not needed here, so they are never downloaded.
PERMIT_FIELDS = ("permit_nbr,primary_address,zip_code,cpa,permit_type,use_desc,submitted_date,issue_date,cofo_date,"
                 "status_desc,status_date,valuation,square_footage,construction,height,lat,lon,work_desc,refresh_time")
COFO_FIELDS = "pcis_permit,cofo_number,cofo_issue_date,latest_status,status_date,contractors_business_name"

APPROVALS = {"Approved", "Partial Approval", "Conditional Approval"}
ON_SITE = APPROVALS | {"Corrections Issued", "Partial Inspection"}
FOUNDATION = {"Footing/Foundation/Slab"}
FRAME = {"Structural Steel Frame", "Reinforced Concrete Frame", "Reinforced Masonry Frame", "Wood Frame",
         "Light Gage Steel Frame"}
PHYSICAL_WORK = FOUNDATION | FRAME | {
    "Excavation/Setback/Form/Re-Bar", "Bottom/Toe", "Piling/Pier/Caisson", "Deputy Reinf. Concrete",
    "Deputy Reinf. Masonry", "Deputy Steel/Welding", "Deputy Shotcrete", "Deputy Drilled-In Anchors",
    "Deputy Wood Construction", "Deputy Pre-Stress Concrete", "Deputy Fireproofing", "Masonry Wall/Backfill",
    "Floor/Roof Diaphrgm/Shear Wall", "Drywall Nailing", "Interior/Exterior Lathing", "Insulation", "Underground"}
HAS_COFO = {"CofO Issued", "CofO Corrected", "CofO Reactivated"}

_USES = {  # use_desc -> (readable name, project type)
    "School Building": ("School building", "school"), "Gymnasium": ("Gymnasium", "school"),
    "Private School": ("Private school building", "school"),
    "Educational Institution": ("Education building", "school"),
    "Recreation Building": ("Recreation center", "culture"),
    "Auditorium (3000 seats max)": ("Auditorium", "culture"),
    "Concert Hall (3000 seats max)": ("Concert hall", "culture"),
    "Museum": ("Museum", "culture"), "Library": ("Library", "civic"),
    "Hospital": ("Hospital", "health"), "Medical Clinic": ("Medical clinic", "health"),
    "Fire Station": ("Fire station", "civic"), "Police Station": ("Police station", "civic"),
    "Community Center operated by governmental agency": ("Community center", "civic"),
    "Airport Building": ("Airport building", "transport"),
    "Sewage Disposal or Treatment Plant": ("Water treatment facility", "utility"),
    "Apartment": ("Apartment building", "development"), "Office": ("Office building", "development"),
    "Home for the Aged with special care": ("Senior care residence", "development"),
    "Joint Living and Working Quarters": ("Live/work building", "development"),
    "Hotel": ("Hotel", "development"), "Sound Stage": ("Sound stage", "development"),
}


def quoted(values) -> str:
    return ",".join("'" + v.replace("'", "''") + "'" for v in values)


class LadbsConnector:
    def __init__(self, region: dict, client: PoliteClient, token: str = ""):
        self.rules = region["permits"]
        self.overlays = region["projects"]
        self.client = client
        self.headers = {"X-App-Token": token} if token else None

    # --- queries -----------------------------------------------------------------------

    def _query(self, dataset: str, batch: Batch, **soql: str) -> list[dict]:
        rows: list[dict] = []
        while True:
            response = self.client.get(
                f"{PORTAL}/resource/{dataset}.json", headers=self.headers, timeout=QUERY_SECONDS,
                params={f"${k}": v for k, v in soql.items()} | {"$limit": str(PAGE), "$offset": str(len(rows))})
            stamp = response.headers.get("Last-Modified")
            batch.data_as_of = stamp or batch.data_as_of
            try:
                page = response.json()
            except ValueError as exc:
                raise SourceError("The portal did not return JSON") from exc
            if not isinstance(page, list):
                raise SourceError("The portal returned an unexpected answer")
            rows += page
            if len(page) < PAGE:
                return rows

    def _discovery(self) -> str:
        """Substantial new public buildings, plus very large private ones. Base permits only:
        supplements (middle group not ending 000) amend a permit and are not new projects."""
        r = self.rules
        value = "valuation::number"
        return (
            "permit_nbr like '%-__000-%' and ("
            f"(permit_type='Bldg-New' and use_desc in({quoted(r['public_uses'])}) and {value}>={r['public_minimum']})"
            f" or (permit_type in('Bldg-New','Bldg-Addition') and use_desc in({quoted(r['large_public_uses'])})"
            f" and {value}>={r['large_public_minimum']})"
            f" or (permit_type='Bldg-New' and {value}>={r['any_use_minimum']}))")

    def batches(self, conn, today: date) -> Iterator[Batch]:
        tracked = {r["value"] for r in conn.execute(
            "SELECT value FROM project_identifiers WHERE scheme = ?", (SCHEME,))} | set(self.rules["always_track"])

        issued: set[str] = set()

        def permits(batch: Batch) -> None:
            rows = self._query(PERMITS, batch, select=PERMIT_FIELDS, where=self._discovery(), order="permit_nbr")
            missing = sorted(tracked - {r["permit_nbr"] for r in rows})
            for part in _chunks(missing):
                rows += self._query(PERMITS, batch, select=PERMIT_FIELDS, order="permit_nbr",
                                    where=f"permit_nbr in({quoted(part)})")
            issued.update(r["permit_nbr"] for r in rows)
            batch.data_as_of = max((r.get("refresh_time", "")[:10] for r in rows), default=None) or batch.data_as_of
            batch.documents = [self.permit_document(r, today, issued=True) for r in rows]

        def applications(batch: Batch) -> None:
            since = (today - timedelta(days=APPLICATION_ACTIVE_DAYS)).isoformat()
            rows = self._query(APPLICATIONS, batch, select=PERMIT_FIELDS, order="permit_nbr",
                               where=f"issue_date is null and status_date>='{since}' and ({self._discovery()})")
            waiting = sorted(tracked - issued - {r["permit_nbr"] for r in rows})
            for part in _chunks(waiting):
                rows += self._query(APPLICATIONS, batch, select=PERMIT_FIELDS, order="permit_nbr",
                                    where=f"permit_nbr in({quoted(part)})")
            batch.data_as_of = max((r.get("refresh_time", "")[:10] for r in rows), default=None) or batch.data_as_of
            batch.documents = [self.permit_document(r, today, issued=False) for r in rows
                               if r["permit_nbr"] not in issued]

        def inspections(batch: Batch) -> None:
            groups: dict[str, list[dict]] = defaultdict(list)
            for part in _chunks(sorted(issued | tracked)):
                for row in self._query(
                        INSPECTIONS, batch,
                        select="permit,inspection,inspection_result,min(inspection_date) as first_date,"
                               "max(inspection_date) as last_date,count(*) as visits",
                        where=f"permit in({quoted(p.replace('-', ' ') for p in part)})",
                        # Not sorted: asking the portal to sort grouped rows takes it over a minute.
                        group="permit,inspection,inspection_result"):
                    groups[row["permit"].replace(" ", "-")].append(row)
            batch.documents = [d for permit, rows in sorted(groups.items())
                               if (d := self.inspection_document(permit, rows, today))]

        def certificates(batch: Batch) -> None:
            groups: dict[str, list[dict]] = defaultdict(list)
            for part in _chunks(sorted(issued | tracked)):
                for row in self._query(COFO, batch, select=COFO_FIELDS, order="cofo_number",
                                       where=f"pcis_permit in({quoted(part)})"):
                    groups[row["pcis_permit"]].append(row)
            batch.documents = [d for permit, rows in sorted(groups.items())
                               if (d := self.cofo_document(permit, rows))]

        for dataset, load in ((PERMITS, permits), (APPLICATIONS, applications),
                              (INSPECTIONS, inspections), (COFO, certificates)):
            batch = Batch(SOURCE_IDS[dataset])
            try:
                load(batch)
            except SourceError as exc:
                batch.documents, batch.error, batch.blocked = [], str(exc), isinstance(exc, SourceBlocked)
            wanted = issued | tracked
            if dataset == APPLICATIONS:
                wanted = (tracked - issued) | {d.external_key for d in batch.documents}
            batch.covered_projects = _projects_for(conn, wanted)
            batch.covered_identifiers = {(SCHEME, p) for p in wanted}
            yield batch

    # --- one permit record ----------------------------------------------------------------

    def permit_document(self, r: dict, today: date, issued: bool) -> SourceDocument:
        permit = r["permit_nbr"]
        dataset = PERMITS if issued else APPLICATIONS
        record = {k: v for k, v in r.items() if k != "refresh_time" and v not in (None, "")}
        record["work_desc"] = strip_names(record.get("work_desc", ""))
        work = record["work_desc"]
        content = canonical_json(record)
        state_reviewed = r.get("use_desc") == "Hospital" and "OSHPD" in work.upper()

        claims = []

        def add(milestone: str, day: date | None, fieldname: str, detail: str | None = None, kind: str = "on") -> None:
            if day:
                claims.append(ClaimDraft(milestone, "actual", f'"{fieldname}": "{record[fieldname]}"',
                                         FuzzyDate.day(day), kind, permit, detail))

        issue = parse_day(r.get("issue_date"))
        status, status_day = r.get("status_desc", ""), parse_day(r.get("status_date"))
        add("application_submitted", parse_day(r.get("submitted_date")), "submitted_date")
        if state_reviewed:
            add("approved", issue, "issue_date", "City zoning review only. The state issues hospital building permits.")
        else:
            add("permit_issued", issue, "issue_date")
        if status in ("PC Approved", "Ready to Issue") and not issue:
            add("plans_approved", status_day, "status_date")
        if issue and status_day and status_day >= issue:
            if status == "Permit Finaled":
                add("permit_finaled", status_day, "status_date")
            elif status == "Permit Expired":
                add("permit_expired", status_day, "status_date")
            elif status in HAS_COFO:
                certified = parse_day(r.get("cofo_date"))
                if certified:
                    add("occupancy", certified, "cofo_date")
                else:  # the status date of a correction is not the date of the certificate
                    add("occupancy", status_day, "status_date", kind="by")

        seed = self._seed(r, work, permit)
        return SourceDocument(
            source_id=SOURCE_IDS[dataset], external_key=permit, title=f"Permit {permit}",
            doc_type="Building permit" if issued else "Permit application",
            content=content, url=f"{PORTAL}/d/{dataset}",
            data_url=f"{PORTAL}/resource/{dataset}.json?permit_nbr={permit}",
            published=status_day or issue, is_record=True, claims=claims, seed=seed,
            identity=Identity(title=f"{seed.title} {seed.scope or ''}"[:300], facility=seed.facility,
                              address=r.get("primary_address", ""), lat=seed.lat, lon=seed.lon,
                              identifiers=[(SCHEME, permit)], mentions=cited_permits(work, permit)))

    def _seed(self, r: dict, work: str, permit: str) -> ProjectSeed:
        use = r.get("use_desc") or "Building"
        name, kind = _USES.get(use, (None, None))
        if name is None:
            charter = use.startswith("Charter School")
            name = "Charter school building" if charter else use.split(" (")[0].capitalize()
            if name == "Building" and re.search(r"\bmixed[\s-]*use", work, re.I):
                name = "Mixed-use building"
            kind = "school" if charter else "development"
        if r.get("permit_type") == "Bldg-Addition":
            name += " addition"
        address = smart_title(r.get("primary_address", ""))
        overlay = self.overlays.get(permit, {})
        facility = "Los Angeles International Airport" if r.get("cpa") == "Los Angeles International Airport" else ""
        return ProjectSeed(
            title=overlay.get("title") or f"{name}, {site_address(address)}",
            project_type=overlay.get("project_type") or kind,
            facility=overlay.get("facility") or facility,
            facility_source_url=overlay.get("facility_source_url"),
            address=address, area=r.get("cpa", ""), zip=r.get("zip_code", ""),
            lat=_number(r.get("lat")), lon=_number(r.get("lon")), owner=overlay.get("owner"),
            scope=readable(work) or None, valuation=int(_number(r.get("valuation")) or 0) or None,
            floor_area=int(_number(r.get("square_footage")) or 0) or None,
            aliases=overlay.get("aliases", []), identifiers=[(SCHEME, permit)],
            origin="curated" if overlay else "discovered")

    # --- inspections ----------------------------------------------------------------------

    def inspection_document(self, permit: str, rows: list[dict], today: date) -> SourceDocument | None:
        table = [{"inspection": r.get("inspection", ""), "result": r.get("inspection_result", ""),
                  "first": r["first_date"][:10], "last": r["last_date"][:10], "visits": int(r["visits"])}
                 for r in rows if r.get("first_date") and r["first_date"][:10] <= today.isoformat()]
        table.sort(key=lambda t: (t["first"], t["inspection"], t["result"]))
        lines = [f"{t['first']} to {t['last']} | {t['inspection']} | {t['result']} | {t['visits']} on record" for t in table]
        if not lines:
            return None
        claims = []

        def first(milestone: str, kinds: set[str], results: set[str], kind: str) -> None:
            for t, line in zip(table, lines):
                if t["inspection"] in kinds and t["result"] in results:
                    claims.append(ClaimDraft(milestone, "actual", line, FuzzyDate.day(date.fromisoformat(t["first"])),
                                             kind, permit, f"{t['inspection']}: {t['result'].lower()}"))
                    return

        # Work was visibly under way by the first approval. It may have begun earlier.
        first("construction_started", PHYSICAL_WORK, APPROVALS, "by")
        first("foundation_inspected", FOUNDATION, APPROVALS, "on")
        first("frame_inspected", FRAME, APPROVALS, "on")
        first("final_inspection", {"Final"}, {"Approved"}, "on")
        first("occupancy", {"CofO Issuance"}, {"CofO Issued"}, "on")

        visits = [(t["last"], line, t) for t, line in zip(table, lines)
                  if t["result"] in ON_SITE and t["inspection"] != "CofO Issuance" and t["last"] <= today.isoformat()]
        if visits:
            last, line, t = max(visits, key=lambda v: v[0])
            claims.append(ClaimDraft("latest_inspection", "actual", line, FuzzyDate.day(date.fromisoformat(last)),
                                     "on", permit, f"{t['inspection']}: {t['result'].lower()}"))
        return SourceDocument(
            source_id=SOURCE_IDS[INSPECTIONS], external_key=permit, title=f"Inspections for permit {permit}",
            doc_type="Inspection history", content="\n".join(lines), url=f"{PORTAL}/d/{INSPECTIONS}",
            data_url=f"{PORTAL}/resource/{INSPECTIONS}.json?permit={permit.replace('-', '%20')}",
            is_record=True, claims=claims, identity=Identity(title=permit, identifiers=[(SCHEME, permit)]))

    # --- certificates of occupancy --------------------------------------------------------

    def cofo_document(self, permit: str, rows: list[dict]) -> SourceDocument | None:
        live = [r for r in rows if r.get("latest_status") in HAS_COFO and parse_day(r.get("cofo_issue_date"))]
        if not live:
            return None
        records = [{k: v for k, v in r.items() if v} for r in rows]
        first = min(live, key=lambda r: r["cofo_issue_date"])
        day = parse_day(first["cofo_issue_date"])
        builders = {r["contractors_business_name"].strip() for r in live if r.get("contractors_business_name")}
        return SourceDocument(
            source_id=SOURCE_IDS[COFO], external_key=permit, title=f"Certificate of occupancy {first['cofo_number']}",
            doc_type="Certificate of occupancy", content="\n".join(canonical_json(r) for r in records),
            url=f"{PORTAL}/d/{COFO}", data_url=f"{PORTAL}/resource/{COFO}.json?pcis_permit={permit}",
            published=day, is_record=True,
            claims=[ClaimDraft("occupancy", "actual", f'"cofo_issue_date": "{first["cofo_issue_date"]}"',
                               FuzzyDate.day(day), "on", permit, f"Certificate {first['cofo_number']}")],
            participants=[("Contractor of record", smart_title(b)) for b in sorted(builders)
                          if "OWNER" not in b.upper()],
            identity=Identity(title=permit, identifiers=[(SCHEME, permit)]))


def _projects_for(conn, permits: set[str]) -> set[int]:
    rows = conn.execute("SELECT value, project_id FROM project_identifiers WHERE scheme = ?", (SCHEME,))
    return {r["project_id"] for r in rows if r["value"] in permits}


def _chunks(values: list[str]) -> Iterator[list[str]]:
    for i in range(0, len(values), CHUNK):
        yield values[i:i + CHUNK]


def _number(value) -> float | None:
    try:
        return float(value)
    except (TypeError, ValueError):
        return None


def cited_permits(work: str, own: str) -> list[tuple[str, str]]:
    """Other base permits named in a description, such as "30% submitted under 21010-10000-05262"."""
    found = {f"{a}000{b}" for a, b in _CITED.findall(work)} - {own}
    return [(SCHEME, p) for p in sorted(found)]


def strip_names(work: str) -> str:
    """Counter staff are sometimes named in the description ("ATTN KEVIN M"). Drop that."""
    return re.sub(r"[*<\[(\s-]*\battn\b[.:\s]*(?:[A-Za-z'\u2019-]+\s*){1,2}[*>\])]*", " ", work, flags=re.I).strip()


def readable(work: str) -> str:
    """Tidy a permit description for reading. The original stays in the evidence record."""
    text = re.sub(r"\*+|\[?\be-?plan(?:\b|(?=new))\]?\s*(?:ref\.?\s*#?\s*\d+)?[\s:.-]*", " ", work, flags=re.I)
    text = re.sub(r"\s+([,.])", r"\1", re.sub(r"\s+", " ", text)).strip(" -:,.")
    letters = [c for c in text if c.isalpha()]
    if letters and sum(c.isupper() for c in letters) / len(letters) > 0.7:
        text = re.sub(r"\b[A-Z][A-Z']+\b", lambda m: m[0] if m[0] in _ACRONYMS else m[0].lower(), text)
        text = re.sub(r"(?<!building)(?<!type) A (?=[\w(])", " a ", text)
        text = re.sub(r"(^|[.!?]\s+)([a-z])", lambda m: m[1] + m[2].upper(), text)
        text = re.sub(r"\btype (?=[IV]+\b|\d)", "Type ", text)
    return text


_ACRONYMS = {"LAX", "LACC", "LA", "NFPA", "CPC", "ZA", "VTT", "OSHPD", "LADBS", "APM", "CTA", "ITF", "TBIT", "II", "III",
             "IV", "IA", "IB", "IIA", "IIB", "IIIA", "IIIB", "VA", "VB", "FT", "SF", "ADA", "CONRAC", "CSB", "RR", "IS",
             "LAMP", "DIR", "PDPP", "CU", "SPR", "DHS", "MEP"}
