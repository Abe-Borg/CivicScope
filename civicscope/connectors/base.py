"""What a source connector hands to the ledger."""

from __future__ import annotations

import hashlib
import json
import re
from dataclasses import dataclass, field
from datetime import date
from typing import Iterator, Protocol

from ..dates import FuzzyDate
from ..identity import Identity


class SourceError(Exception):
    """The source could not be read. The refresh records this and carries on."""


class SourceBlocked(SourceError):
    """The publisher does not permit this automated request. Never worked around."""


@dataclass
class ClaimDraft:
    milestone: str
    modality: str                         # 'actual' | 'planned'
    quote: str                            # verbatim, must appear in the document
    date: FuzzyDate | None = None
    date_kind: str = "on"
    qualifier: str = ""
    detail: str | None = None
    subject: str = ""                     # heading naming the project, '' for the whole document
    stated_on: date | None = None         # defaults to the publication date
    method: str = "record"
    certain: bool = True                  # False sends it to a person before it counts
    slot: str = ""                        # identity within the document; derived if empty

    def slot_key(self) -> str:
        return self.slot or "|".join((self.subject, self.modality, self.milestone, self.qualifier))


@dataclass
class ProjectSeed:
    """Facts used to create a project when a document introduces one."""
    title: str
    project_type: str = "other"
    facility: str = ""
    facility_source_url: str | None = None
    address: str = ""
    area: str = ""
    zip: str = ""
    lat: float | None = None
    lon: float | None = None
    owner: str | None = None
    scope: str | None = None
    valuation: int | None = None
    floor_area: int | None = None
    aliases: list[str] = field(default_factory=list)
    identifiers: list[tuple[str, str]] = field(default_factory=list)
    origin: str = "discovered"


@dataclass
class SourceDocument:
    source_id: str
    external_key: str
    title: str
    doc_type: str
    content: str
    url: str | None = None
    data_url: str | None = None
    published: date | None = None
    photo_url: str | None = None
    identity: Identity = field(default_factory=Identity)
    subjects: dict[str, Identity] = field(default_factory=dict)
    claims: list[ClaimDraft] = field(default_factory=list)
    participants: list[tuple[str, str]] = field(default_factory=list)  # (role, name)
    seed: ProjectSeed | None = None       # set when this document may create a project
    # True for a database record, where a value that disappears has been retracted.
    # False for something published: it was still said, even if the page later changes.
    is_record: bool = False
    missing_quotes: list[str] = field(default_factory=list)  # expected words no longer on the page

    @property
    def content_hash(self) -> str:
        return hashlib.sha256(self.content.encode()).hexdigest()


@dataclass
class Batch:
    """Documents from one source, plus which tracked projects the check covered."""
    source_id: str
    documents: list[SourceDocument] = field(default_factory=list)
    covered_projects: set[int] = field(default_factory=set)
    covered_identifiers: set[tuple[str, str]] = field(default_factory=set)
    data_as_of: str | None = None
    error: str | None = None
    blocked: bool = False


class Connector(Protocol):
    def batches(self, conn, today: date) -> Iterator[Batch]: ...


def canonical_json(record: dict) -> str:
    return json.dumps(record, indent=1, sort_keys=True, ensure_ascii=False)


def squash(text: str) -> str:
    text = text.replace("\u2019", "'").replace("\u2018", "'").replace("\u201c", '"').replace("\u201d", '"')
    return re.sub(r"\s+", " ", text).strip().lower()


def is_verbatim(quote: str, content: str) -> bool:
    """The grounding test every extracted claim must pass, whatever produced it."""
    return bool(squash(quote)) and squash(quote) in squash(content)
