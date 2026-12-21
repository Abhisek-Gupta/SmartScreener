"""Concept matching for the formats the ordinary map does not read (Milestone 8, step 2; docs/milestone8_design.md §4.4).

Each format has a map, ``finlib/xbrl_maps/<format>.csv`` (made once by ``scripts/taxonomy_concepts.py``, then edited by hand):
``other_than_bank`` (Indian GAAP), ``nbfc``, ``bank``, ``life_insurer``, ``general_insurer``. A row says what a concept of the format is:

- ``standard_field`` set (kind *core*): the concept feeds that core field. Several rows of one field: ``first_of`` takes the first
  concept present by ``rank``; ``sum`` adds those present (used when ``first_of`` finds none). ``sign`` *outflow*: stored negative.
- kind *type*: a figure of the type (interest, NPAs, premiums …). With ``standard_field`` set it is a **type field** (named in phase 3,
  ``finlib/taxonomy.py``) and is read like a core one; with the field empty it is still unnamed. *detail*, *left_out*: a breakdown, a text,
  a segment or a disclosure: not needed.

**Matching is by concept name only.** A concept of the filing that is not in the format's map at all is an extension of the company (or
of another format) and is reported, not guessed. :func:`detect` tells the format of a filing by how many of its concepts each map knows.
"""

from __future__ import annotations

import csv
from collections import Counter, defaultdict
from dataclasses import dataclass, field
from decimal import Decimal
from functools import cache
from pathlib import Path

from finlib.sources.xbrl import Fact

MAPS = Path(__file__).resolve().parent.parent / "xbrl_maps"
FORMATS = ("other_than_bank", "nbfc", "bank", "life_insurer", "general_insurer")
KINDS = ("core", "type", "detail", "left_out")
COMBINES = ("first_of", "sum")
MIN_SHARE, MIN_LEAD = 0.5, 0.05      # detect(): the best map must know this share of the concepts, and lead the next by this much


class MapError(ValueError):
    """A map file is not consistent."""


@dataclass(frozen=True)
class Entry:
    concept: str
    field: str                      # empty unless kind is core
    kind: str
    combine: str
    rank: int
    outflow: bool
    statement: str
    label: str


@dataclass
class ConceptMap:
    format: str
    entries: list[Entry]
    kinds: dict[str, str] = field(default_factory=dict)                   # every concept of the format → its kind
    by_field: dict[str, list[Entry]] = field(default_factory=dict)
    named: set[str] = field(default_factory=set)                          # concepts that feed a field (core or type)

    def __post_init__(self) -> None:
        for e in self.entries:
            self.kinds[e.concept] = "core" if e.kind == "core" or self.kinds.get(e.concept) == "core" else e.kind
            if e.field:
                self.named.add(e.concept)
            if e.field:
                self.by_field.setdefault(e.field, []).append(e)
        for entries in self.by_field.values():
            entries.sort(key=lambda e: e.rank)

    @property
    def fields(self) -> list[str]:
        return list(self.by_field)

    def knows(self, concept: str) -> bool:
        return concept in self.kinds


@cache
def load(format: str) -> ConceptMap:
    """The map of a format, checked: every row of a field has a known combine and rank, and no field mixes up its rows."""
    if format not in FORMATS:
        raise MapError(f"no such format: {format}")
    entries = []
    with (MAPS / f"{format}.csv").open(newline="", encoding="utf-8") as fh:
        for n, r in enumerate(csv.DictReader(fh), 2):
            if r["kind"] not in KINDS:
                raise MapError(f"{format}.csv line {n}: kind {r['kind']!r}")
            if r["kind"] == "core" and not r["standard_field"]:
                raise MapError(f"{format}.csv line {n}: {r['concept']}: kind core needs a field")
            if r["standard_field"] and r["kind"] not in ("core", "type"):
                raise MapError(f"{format}.csv line {n}: {r['concept']}: a field is given only for kind core or type")
            if r["standard_field"] and r["combine"] not in COMBINES:
                raise MapError(f"{format}.csv line {n}: {r['concept']}: combine {r['combine']!r}")
            entries.append(Entry(r["concept"], r["standard_field"], r["kind"], r["combine"], int(r["rank"] or 0), r["sign"] == "outflow",
                                 r["statement"], r["label"]))
    seen = set()
    for e in entries:
        if e.field and (e.concept, e.field) in seen:
            raise MapError(f"{format}.csv: {e.concept} is twice a source of {e.field}")
        seen.add((e.concept, e.field))
    return ConceptMap(format, entries)


def _signed(entry: Entry, value: Decimal) -> Decimal:
    return -value if entry.outflow and value > 0 else value


def match_column(column: dict[str, Decimal], cmap: ConceptMap, sources: dict[str, list[str]] | None = None) -> dict[str, Decimal]:
    """The core fields found in one column (the amounts of one statement and period by concept): ``first_of`` by rank, else ``sum``.
    ``sources`` (if given) is filled with the concepts each field was taken from."""
    out: dict[str, Decimal] = {}
    for name, entries in cmap.by_field.items():
        first = next((e for e in entries if e.combine == "first_of" and e.concept in column), None)
        if first:
            out[name] = _signed(first, column[first.concept])
            if sources is not None:
                sources[name] = [first.concept]
            continue
        parts = [e for e in entries if e.combine == "sum" and e.concept in column]
        if parts:
            out[name] = sum((_signed(e, column[e.concept]) for e in parts), Decimal(0))
            if sources is not None:
                sources[name] = [e.concept for e in parts]
    return out


def columns(facts: list[Fact]) -> dict[str, dict[str, Decimal]]:
    """The amounts of the whole company by context id, then concept. Several facts of one concept in a context: the first stays."""
    out: dict[str, dict[str, Decimal]] = defaultdict(dict)
    for f in facts:
        if f.is_numeric and f.unit in ("INR", "INR/shares", "pure") and not f.context.is_dimensional and f.concept not in out[f.context.id]:
            out[f.context.id][f.concept] = f.value
    return out


def current_contexts(facts: list[Fact]) -> list[str]:
    """The contexts of the reporting period the filing is about: the duration that ends last (longest if several), and the instant at its end."""
    spans = {f.context.id: f.context for f in facts if f.is_numeric and not f.context.is_dimensional and f.context.defined}
    durations = [c for c in spans.values() if c.start is not None]
    if not durations:
        return [c.id for c in spans.values() if c.end == max((x.end for x in spans.values()), default=None)]
    end = max(c.end for c in durations)
    longest = max((c for c in durations if c.end == end), key=lambda c: (c.end - c.start).days)
    return [longest.id] + [c.id for c in spans.values() if c.start is None and c.end == end]


def detect(facts: list[Fact]) -> tuple[str | None, dict[str, float]]:
    """The format of a filing by how many of its (non-zero, whole-company) concepts each map knows. Returns the format, or None when no
    map knows at least half of them or the best does not lead; and every map's share."""
    concepts = {f.concept for f in facts if f.is_numeric and f.value and not f.context.is_dimensional}
    if not concepts:
        return None, {}
    shares = {fmt: sum(1 for c in concepts if load(fmt).knows(c)) / len(concepts) for fmt in FORMATS}
    ranked = sorted(shares, key=shares.get, reverse=True)
    best = ranked[0]
    return (best if shares[best] >= MIN_SHARE and shares[best] - shares[ranked[1]] >= MIN_LEAD else None), shares


@dataclass
class Match:
    format: str
    fields: dict[str, Decimal]                                          # core fields found in the current period
    unknown: Counter = field(default_factory=Counter)                   # concepts the map does not know at all (extensions or another format)
    unnamed: Counter = field(default_factory=Counter)                   # known concepts of a type, with amounts: for phase 3
    contexts: list[str] = field(default_factory=list)


def match(facts: list[Fact], format: str) -> Match:
    """The core fields of the filing's current period under ``format``'s map, and what the map did not know."""
    cmap = load(format)
    cols, wanted = columns(facts), current_contexts(facts)
    merged: dict[str, Decimal] = {}
    for ctx in wanted:                                                  # the duration's amounts first, then the instant's
        for concept, value in cols.get(ctx, {}).items():
            merged.setdefault(concept, value)
    result = Match(format, match_column(merged, cmap), contexts=wanted)
    for concept, value in merged.items():
        if not cmap.knows(concept):
            result.unknown[concept] += 1
        elif cmap.kinds[concept] == "type" and concept not in cmap.named and value:
            result.unnamed[concept] += 1
    return result
