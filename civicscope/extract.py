"""Find milestone statements in plain text, using rules.

The rules are deliberately conservative. A sentence that is negated, conditional or
hedged yields nothing. A sentence that is clear about the milestone but not the date is
marked uncertain, which sends it to a person. Anything smarter that is added later, an AI
model included, should return the same ClaimDraft and pass the same verbatim-quote check.
"""

from __future__ import annotations

import re
from datetime import date

from .connectors.base import ClaimDraft, is_verbatim
from .dates import FuzzyDate, find_dates

_HEADING = re.compile(r"^(?:item\s+[\w.]+\s*[:\u2014\u2013-]\s*|project\s*:\s*|#+\s*)(?P<name>.+?)\s*$", re.I)

# Case-sensitive on purpose: "may" is a hedge, "May" is a month.
_HEDGE = re.compile(
    r"\b(?:not|never|no longer|nor|if|unless|until|whether|would|could|might|may|should|pending|propos(?:ed|al|es)"
    r"|consider(?:s|ed|ing)?|recommend(?:s|ed|ation)?|subject to|awaiting|unconfirmed|rumou?red"
    r"|no (?:official |firm )?(?:date|occupancy|opening|certificate|permit|contract))\b|n't\b|n\u2019t\b"
    r"|\b(?:If|Unless|Until|Whether|No (?:official |firm )?(?:date|occupancy|opening|certificate|permit|contract))\b")

_FUTURE = re.compile(
    r"\b(?:will|expect(?:s|ed)?|anticipat(?:es|ed)|scheduled|slated|planned|plans? (?:call|to)|project(?:ed|s) (?:to|for)"
    r"|target(?:s|ed|ing)?|estimated|on track|aim(?:s|ing) to|is due|are due|set to|to (?:open|begin|start|be completed))\b",
    re.I)

_BE = r"(?:was|were|has been|have been|is|are)"
_HAPPENED: list[tuple[str, re.Pattern]] = [(k, re.compile(p, re.I)) for k, p in [
    ("cancelled", rf"\b(?:{_BE} (?:cancell?ed|terminated)|(?:voted to|has|have) cancell?(?:ed)?)\b"),
    ("on_hold", rf"\b(?:{_BE} (?:put on hold|placed on hold|suspended|paused)|work (?:has )?stopped)\b"),
    ("resumed", r"\b(?:work|construction|the project) (?:has )?resumed\b"),
    ("occupancy", rf"\bcertificate of occupancy {_BE} (?:issued|granted)\b|\bissued (?:a|the) (?:final )?certificate of occupancy\b"),
    ("permit_issued", rf"\bbuilding permits? {_BE} issued\b|\bissued (?:a|the) building permits?\b"),
    ("contract_awarded", rf"\b(?:awarded|approved the award of) (?:a|the|an)\b[^.]*\bcontract\b|\bcontract\b[^.]*\b{_BE} awarded\b"),
    ("bids_requested", r"\b(?:issued|released|published) (?:a|an|the) (?:invitation|request|notice) (?:for|inviting) (?:bids|proposals)\b"),
    ("groundbreaking", r"\bbroke ground\b|\bheld (?:a|the|its) groundbreaking\b"),
    ("topped_out", r"\btopp(?:ed|ing)[- ]out\b"),
    ("construction_started", r"\bconstruction (?:has )?(?:began|begun|started|commenced)\b|\b(?:construction|work) is (?:now )?(?:under ?way|in progress)\b|\bunder construction\b"),
    ("completed", rf"\bconstruction {_BE} (?:now )?(?:complete|completed)\b|\bcompleted construction\b|\breached substantial completion\b"),
    ("opened", rf"\b(?:officially|formally) opened\b|\bopened (?:its doors|to (?:the )?(?:public|students|patients))\b|\b{_BE} (?:now|officially) open\b|\bheld (?:a|the|its) (?:grand opening|ribbon[- ]cutting)\b"),
    ("progress_reported", r"\b(?:\d{1,3}(?:%| percent) complete|progress photos?)\b"),
    ("approved", rf"\b(?:board|commission|council|trustees|supervisors)\b[^.]*\b(?:approved|authorized|adopted|certified)\b|\b{_BE} (?:approved|authorized) by the\b"),
]]
_PLANNED: list[tuple[str, re.Pattern]] = [(k, re.compile(p, re.I)) for k, p in [
    ("occupancy", r"\b(?:certificate of )?occupancy\b"),
    ("opened", r"\b(?:open|opening|welcome (?:students|patients|visitors))\b"),
    ("completed", r"\b(?:complet(?:e|ed|ion)|finish(?:ed)?)\b"),
    ("contract_awarded", r"\b(?:award(?:ed)?)\b[^.]*\bcontract\b|\bcontract\b[^.]*\baward(?:ed)?\b"),
    ("bids_requested", r"\b(?:out to bid|advertis\w+ for bids|request for bids)\b"),
    ("permit_issued", r"\bbuilding permits?\b"),
    ("topped_out", r"\btopp(?:ed|ing)[- ]out\b"),
    ("groundbreaking", r"\b(?:break ground|groundbreaking)\b"),
    ("construction_started", r"\b(?:construction|work)\b[^.]*\b(?:begin|start|commence)\b|\bconstruction start\b"),
]]

_CLAUSE = re.compile(r";\s+|,\s+(?:and|but|while|with)\s+|\s+(?:but|while)\s+", re.I)
_SENTENCE = re.compile(r"(?<!\bNo)(?<!\bSt)(?<!\bDr)(?<!\bInc)(?<!\bCo)(?<=[.!?])\s+(?=[A-Z\"\u201c])")
_NUMBER = re.compile(r"\b(contract|permit|bid)\s+(?:no\.?|number|#)\s*([A-Z0-9][A-Z0-9-]*\d)", re.I)
_AWARDED_TO = re.compile(r"\bto ([A-Z][\w&.,' -]+?)(?= (?:for|in the amount|on)\b|[.;]|$)")
_AMOUNT = re.compile(r"\$[\d,.]+(?:\s(?:million|billion))?")


def split_sections(text: str) -> list[tuple[str, str]]:
    """(heading, sentence) pairs. The heading is '' until the document names a project."""
    heading, out = "", []
    for line in text.splitlines():
        line = line.strip()
        if not line:
            continue
        if m := _HEADING.match(line):
            heading = m["name"].strip()
            continue
        out += [(heading, s.strip()) for s in _SENTENCE.split(line) if s.strip()]
    return out


def extract(text: str, stated_on: date) -> list[ClaimDraft]:
    drafts: dict[str, ClaimDraft] = {}
    for heading, sentence in split_sections(text):
        for clause in _CLAUSE.split(sentence):
            for draft in _read_clause(clause, sentence, stated_on):
                draft.subject = heading
                if not is_verbatim(draft.quote, text):
                    continue
                known = drafts.get(draft.slot_key())
                if known is None or (draft.certain and not known.certain):
                    drafts[draft.slot_key()] = draft
    return list(drafts.values())


def _read_clause(clause: str, sentence: str, stated_on: date) -> list[ClaimDraft]:
    if _HEDGE.search(clause):
        return []
    dates = [d for d, _, _ in find_dates(clause)]
    future = bool(_FUTURE.search(clause))
    if future:
        if not dates:
            return []  # "will open soon" is not a schedule
        for milestone, pattern in _PLANNED:
            if pattern.search(clause):
                return [ClaimDraft(milestone, "planned", sentence, dates[-1], method="text-rule",
                                   certain=len(dates) == 1 and dates[0].end >= stated_on)]
        return []

    for milestone, pattern in _HAPPENED:
        if not pattern.search(clause):
            continue
        when, kind, certain = None, "on", True
        if len(dates) == 1:
            when = dates[0]
            if when.start > stated_on:
                return []  # stated as done, dated in the future: unusable
        else:
            # No single date: all we know is that it was true when written.
            when, kind = FuzzyDate.day(stated_on), "by"
            certain = not dates and milestone in ("construction_started", "progress_reported")
        return [ClaimDraft(milestone, "actual", sentence, when, kind, _qualifier(milestone, clause),
                           _detail(milestone, clause), method="text-rule", certain=certain)]
    return []


def _qualifier(milestone: str, clause: str) -> str:
    if milestone == "topped_out":
        return next((w for w in ("concrete", "steel") if re.search(rf"\b{w}\b", clause, re.I)), "")
    wanted = {"contract_awarded": ("contract", "bid"), "permit_issued": ("permit",),
              "occupancy": ("permit",)}.get(milestone, ())
    return next((v.upper() for k, v in _NUMBER.findall(clause) if k.lower() in wanted), "")


def _detail(milestone: str, clause: str) -> str | None:
    if milestone == "progress_reported":
        m = re.search(r"\d{1,3}(?:%| percent) complete", clause, re.I)
        return m[0] if m else None
    if milestone != "contract_awarded":
        return None
    to, amount = _AWARDED_TO.search(clause), _AMOUNT.search(clause)
    parts = [to[1].strip(" ,") if to else "", amount[0].rstrip(".,") if amount else ""]
    return ", ".join(p for p in parts if p) or None
