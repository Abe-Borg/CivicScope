"""Small builders, so each test states only what it is about."""

from __future__ import annotations

from datetime import date

from civicscope.connectors.base import Batch, ClaimDraft, ProjectSeed, SourceDocument
from civicscope.dates import parse_date
from civicscope.identity import Identity

TODAY = date(2026, 6, 1)
REGION = {"id": "test", "name": "Testville", "center": [34.0, -118.0], "zoom": 12, "sources": [
    {"id": "city", "name": "City permits", "publisher": "City of Testville", "role": "regulator"},
    {"id": "district", "name": "District news", "publisher": "Testville Schools", "role": "owner"},
    {"id": "paper", "name": "Testville Times", "publisher": "Testville Times", "role": "press"}]}


def claim(milestone, when=None, modality="actual", quote=None, **kw) -> ClaimDraft:
    kw.setdefault("method", "test")
    return ClaimDraft(milestone, modality, quote or f"{milestone} {modality} {when or 'undated'}",
                      parse_date(when), **kw)


def doc(source, key, *claims, permit=None, record=False, **kw) -> SourceDocument:
    ids = [("permit", permit)] if permit else []
    kw.setdefault("identity", Identity(title=key, identifiers=ids))
    kw.setdefault("title", key)
    text = kw.pop("content", None) or "\n".join(c.quote for c in claims) or key
    return SourceDocument(source_id=source, external_key=key, doc_type="Test", content=text,
                          claims=list(claims), is_record=record, **kw)


def seed(title, permit=None, **kw) -> ProjectSeed:
    return ProjectSeed(title=title, identifiers=[("permit", permit)] if permit else [], **kw)


class Script:
    """A connector that serves the documents it is given."""

    def __init__(self, documents=(), errors=None):
        self.documents, self.errors = list(documents), errors or {}

    def batches(self, conn, today):
        for source in ("city", "district", "paper"):
            yield Batch(source, [d for d in self.documents if d.source_id == source and source not in self.errors],
                        error=self.errors.get(source))


def rows(conn, sql, *args) -> list[dict]:
    return [dict(r) for r in conn.execute(sql, args)]


def one(conn, sql, *args):
    row = conn.execute(sql, args).fetchone()
    return row[0] if row else None
