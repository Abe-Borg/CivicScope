"""Watched web pages: owner announcements and news about tracked projects.

Each page is listed in the region file with the statements a person read there. A refresh
re-reads the page and:

* keeps a statement only while its exact words are still on the page the first time we
  look; once recorded it stays recorded, because it was published;
* asks a person to look when recorded words disappear;
* on pages marked "live", looks for new milestone statements. Those are never accepted
  automatically: they go to the review queue.

Only the quoted sentences are stored, with a link to the page, never the page itself.
"""

from __future__ import annotations

import hashlib
import re
from concurrent.futures import Future, ThreadPoolExecutor
from datetime import date
from html.parser import HTMLParser
from typing import Iterator
from urllib.parse import urlsplit

from ..extract import extract
from ..fetch import PoliteClient
from ..identity import Identity
from ..ledger import claim_draft_from_dict
from .base import Batch, ClaimDraft, SourceBlocked, SourceDocument, SourceError, is_verbatim, squash
from .ladbs import SCHEME


class PagesConnector:
    def __init__(self, region: dict, client: PoliteClient):
        self.pages = region["pages"]
        self.client = client
        self._pending: dict[str, Future] = {}

    def prefetch(self) -> None:
        """Start reading pages now. One worker per website, so each site's pace is kept."""
        by_host: dict[str, list[str]] = {}
        for page in self.pages:
            self._pending[page["url"]] = Future()
            by_host.setdefault(urlsplit(page["url"]).netloc, []).append(page["url"])

        def read(urls: list[str]) -> None:
            for url in urls:
                try:
                    self._pending[url].set_result(self.client.get(url).text)
                except Exception as exc:  # handed to whoever asks for this page
                    self._pending[url].set_exception(exc)

        pool = ThreadPoolExecutor(max_workers=max(len(by_host), 1), thread_name_prefix="civicscope-pages")
        for urls in by_host.values():
            pool.submit(read, urls)
        pool.shutdown(wait=False)

    def _html(self, url: str) -> str:
        return self._pending[url].result() if url in self._pending else self.client.get(url).text

    def batches(self, conn, today: date) -> Iterator[Batch]:
        by_source: dict[str, list[dict]] = {}
        for page in self.pages:
            by_source.setdefault(page["source_id"], []).append(page)
        for source_id, pages in by_source.items():
            batch = Batch(source_id)
            batch.covered_identifiers = {(SCHEME, p["permit"]) for p in pages}
            problems = []
            for page in pages:
                try:
                    batch.documents.append(read_page(page, self._html(page["url"]), today))
                except SourceError as exc:
                    problems.append(f"{page['title']}: {exc}")
                    batch.blocked |= isinstance(exc, SourceBlocked)
            batch.error = "; ".join(problems) or None
            yield batch


def read_page(page: dict, html: str, today: date) -> SourceDocument:
    text = page_text(html)
    published = date.fromisoformat(page["published"]) if page.get("published") else None
    claims, missing = [], []
    for item in page["claims"]:
        draft = claim_draft_from_dict(item, method="curated")
        (claims if is_verbatim(draft.quote, text) else missing).append(draft)

    if page.get("live"):
        listed = list(claims)
        for found in extract(text, today):
            if len(found.quote) > 600 or any(_already_said(found, c) for c in listed):
                continue
            found.certain, found.subject = False, ""
            found.slot = "found|" + hashlib.sha256(squash(found.quote).encode()).hexdigest()[:16]
            claims.append(found)

    doc = SourceDocument(
        source_id=page["source_id"], external_key=page["key"], title=page["title"], doc_type=page["doc_type"],
        content="\n".join(dict.fromkeys(c.quote for c in claims)), url=page["url"], published=published,
        photo_url=page.get("photo_url"), claims=claims,
        participants=[tuple(p) for p in page.get("participants", [])],
        identity=Identity(title=page["title"], identifiers=[(SCHEME, page["permit"])]))
    doc.missing_quotes = [d.quote for d in missing]
    return doc


def _already_said(found: ClaimDraft, listed: ClaimDraft) -> bool:
    """Nothing new: the same words, or the same milestone with a date that agrees."""
    a, b = squash(found.quote), squash(listed.quote)
    if a in b or b in a:
        return True
    return ((found.milestone, found.modality) == (listed.milestone, listed.modality)
            and (found.date is None or listed.date is None or found.date_kind == "by"
                 or found.date.overlaps(listed.date)))


class _Text(HTMLParser):
    _BREAKS = {"p", "div", "h1", "h2", "h3", "h4", "h5", "li", "br", "tr", "td", "section", "article", "time"}
    _SKIP = {"script", "style", "noscript", "svg", "nav", "footer", "form"}

    def __init__(self):
        super().__init__()
        self.parts: list[str] = []
        self.skipping = 0

    def handle_starttag(self, tag, attrs):
        if tag in self._SKIP:
            self.skipping += 1
        elif tag in self._BREAKS:
            self.parts.append("\n")

    def handle_endtag(self, tag):
        if tag in self._SKIP and self.skipping:
            self.skipping -= 1
        elif tag in self._BREAKS:
            self.parts.append("\n")

    def handle_data(self, data):
        if not self.skipping:
            self.parts.append(re.sub(r"\s+", " ", data))


def page_text(html: str) -> str:
    parser = _Text()
    parser.feed(html)
    lines = (re.sub(r"[ \xa0]+", " ", line).strip() for line in "".join(parser.parts).split("\n"))
    return "\n".join(line for line in lines if line)
