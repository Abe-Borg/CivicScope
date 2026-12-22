"""Synthetic sources for the demonstration. Each refresh advances the story one step.

The demo uses the same ledger, matcher, extractor and resolver as live data. Only the
documents are made up, and the interface says so on every page.
"""

from __future__ import annotations

import json
import re
from datetime import date
from typing import Iterator

from ..config import ROOT
from ..db import get_meta
from ..extract import extract
from ..identity import Identity
from ..ledger import claim_draft_from_dict
from .base import Batch, ProjectSeed, SourceDocument, canonical_json

PROJECT_NUMBER = re.compile(r"\bproject\s+(?:no\.?|number)\s*([A-Z0-9][A-Z0-9-]*\d)", re.I)


def load_scenario() -> dict:
    return json.loads((ROOT / "demo_data" / "scenario.json").read_text(encoding="utf-8"))


def step_index(conn, scenario: dict) -> int:
    return min(int(get_meta(conn, "demo_step", "-1")) + 1, len(scenario["steps"]) - 1)


class DemoConnector:
    def __init__(self, scenario: dict):
        self.scenario = scenario

    def batches(self, conn, today: date) -> Iterator[Batch]:
        step = self.scenario["steps"][step_index(conn, self.scenario)]
        for source_id, state in step["sources"].items():
            known = {r["project_id"] for r in conn.execute(
                "SELECT DISTINCT c.project_id FROM claims c JOIN documents d ON d.id = c.document_id "
                "WHERE d.source_id = ? AND c.project_id IS NOT NULL", (source_id,))}
            batch = Batch(source_id, covered_projects=known, error=state.get("error"))
            batch.documents = [demo_document(source_id, d) for d in state.get("documents", [])]
            yield batch


def demo_document(source_id: str, d: dict) -> SourceDocument:
    published = date.fromisoformat(d["published"]) if d.get("published") else None
    seed = None
    if "project" in d:
        fields = dict(d["project"])
        fields["identifiers"] = [tuple(i) for i in fields.get("identifiers", [])]
        seed = ProjectSeed(**fields)
    common = dict(source_id=source_id, external_key=d["key"], title=d["title"], doc_type=d["doc_type"],
                  url=d.get("url"), published=published, photo_url=d.get("photo_url"), seed=seed,
                  participants=[tuple(p) for p in d.get("participants", [])])

    if "record" in d:
        ids = [tuple(i) for i in d.get("identifiers", [])]
        who = Identity(title=(seed.title if seed else d["title"]), facility=seed.facility if seed else "",
                       address=seed.address if seed else "", lat=seed.lat if seed else None,
                       lon=seed.lon if seed else None, identifiers=ids)
        claims = [claim_draft_from_dict(c) for c in d.get("claims", [])]
        return SourceDocument(content=canonical_json(d["record"]), claims=claims, identity=who,
                              is_record=True, **common)

    text = d["text"]
    claims = extract(text, published)
    subjects = {}
    for heading in {c.subject for c in claims if c.subject}:
        number = PROJECT_NUMBER.search(heading)
        subjects[heading] = Identity(
            title=PROJECT_NUMBER.sub("", heading).strip(" ,()"),
            identifiers=[("district-project", number[1].upper())] if number else [])
    return SourceDocument(content=text, claims=claims, identity=Identity(title=d.get("about") or d["title"]),
                          subjects=subjects, **common)
