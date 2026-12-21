"""Read an XBRL instance document: contexts, units, facts and filing metadata.

This module knows XBRL, not accounting. Which concept feeds which canonical field is decided
in :mod:`finlib.sources.xbrl_map`. Nothing is fetched from the network, and files with a
DOCTYPE are refused, so an uploaded file cannot expand entities.
"""

from __future__ import annotations

import re
import xml.etree.ElementTree as ET
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta
from decimal import Decimal, InvalidOperation
from pathlib import Path
from typing import Literal
from xml.parsers import expat

from finlib.rules import rule
from finlib.sources import ixbrl
from finlib.taxonomy import Basis

Kind = Literal["annual_report", "results"]

XBRLI = "http://www.xbrl.org/2003/instance"
XSI_NIL = "{http://www.w3.org/2001/XMLSchema-instance}nil"


class XbrlError(ValueError):
    """The file cannot be imported."""

    document: XbrlDocument | None = None    # of a financial company: whose file it is, without its facts


class UnsupportedTaxonomyError(XbrlError):
    """A valid filing whose taxonomy or company type is not supported yet."""


class NotYearEndError(XbrlError):
    """A results filing that does not end on the fiscal year end."""


# --------------------------------------------------------------------------- tables

# Supported fact namespaces. The first match decides the kind of file.
TAXONOMIES: tuple[tuple[re.Pattern[str], Kind], ...] = (
    (re.compile(r"^https?://www\.icai\.org/xbrl/taxonomy/[\d-]+/ind-as$"), "annual_report"),
    (re.compile(r"^https?://www\.bseindia\.com/xbrl/fin/[\d-]+/in-bse-fin$"), "results"),
    (re.compile(r"^https?://www\.sebi\.gov\.in/xbrl/[\d-]+/in-capmkt$"), "results"),
)
# Namespaces read only through a format map (insurers' filings): never by the ordinary names.
FORMAT_TAXONOMIES: tuple[tuple[re.Pattern[str], Kind], ...] = (
    (re.compile(r"^https?://www\.bseindia\.com/xbrl/[\d-]+/in-capmkt$"), "results"),
)
# Company types that share those namespaces but need their own fields (later phases).
UNSUPPORTED_SCHEMA = re.compile(r"bank|nbfc|insurance|gaap", re.I)
UNSUPPORTED_CONCEPTS = {
    "InterestEarned": "bank",
    "InterestEarnedOrRevenueOnInvestments": "bank",
    "PremiumEarnedNet": "insurer",
    "NetPremiumIncome": "insurer",
}
# Concepts that only the template of one type has; a file has them also where their value is zero. Schema and file names
# do not tell: "other than banks" is the format of ordinary companies, and NBFCs share the schema name with Ind AS.
TEMPLATE_CONCEPTS = {
    "bank": {"InterestExpended", "OperatingProfitBeforeProvisionAndContingencies"},
    "nbfc": {"FeesAndCommissionIncome", "ImpairmentOnFinancialInstruments"},
}
# Formats whose filings are imported through their concept map (Milestone 8, phase 2); the others are still refused.
IMPORTABLE_FORMATS = {"other_than_bank", "nbfc", "bank", "life_insurer", "general_insurer"}
YEAR_END_WINDOW = 31                                            # the default of the rule year_end_window_days (#61)
ORDINARY_SCHEMA = re.compile(r"Ind-AS_entry_point", re.I)     # the ordinary Ind AS entry points are never read by a format map
TYPE_NAMES = {"bank": "a bank", "nbfc": "an NBFC", "insurer": "an insurer"}

METADATA = {
    "company_name": ("NameOfCompany", "NameOfTheCompany"),
    "cin": ("CorporateIdentityNumber",),
    "isin": ("ISIN",),
    "symbol": ("Symbol",),
    "bse_code": ("ScripCode",),
    "currency": ("DescriptionOfPresentationCurrency",),
    "rounding": ("LevelOfRoundingUsedInFinancialStatements",),
}
BASIS = "NatureOfReportStandaloneConsolidated"
PERIOD_START, PERIOD_END = "DateOfStartOfReportingPeriod", "DateOfEndOfReportingPeriod"
YEAR_START, YEAR_END = "DateOfStartOfFinancialYear", "DateOfEndOfFinancialYear"
NOT_AN_IDENTIFIER = re.compile(r"^(|-|0+|na|n\.a\.?|nil|not ?listed|not ?applicable)$", re.I)


# --------------------------------------------------------------------------- data classes

@dataclass(frozen=True)
class Context:
    id: str
    entity: str = ""
    start: date | None = None              # None for an instant
    end: date | None = None                # None only if the file never defines the context
    dims: tuple[tuple[str, str], ...] = ()  # (axis, member or "<typed:…>") local names, sorted

    @property
    def defined(self) -> bool:
        return self.end is not None

    @property
    def is_instant(self) -> bool:
        return self.defined and self.start is None

    @property
    def is_dimensional(self) -> bool:
        return bool(self.dims)


@dataclass(frozen=True)
class Fact:
    concept: str
    namespace: str
    context: Context
    unit: str | None                       # "INR", "INR/shares", "shares", "pure"; None for text
    value: Decimal | str | None            # None if nil
    decimals: int | None = None            # None for INF or absent
    is_nil: bool = False

    @property
    def is_numeric(self) -> bool:
        return isinstance(self.value, Decimal)


@dataclass
class XbrlDocument:
    schema_ref: str
    taxonomy: str                          # namespace of the facts
    kind: Kind
    facts: list[Fact]
    company_type: str | None = None        # bank, nbfc or insurer, if the file is that of one
    format: str | None = None              # a format read by its concept map (finlib/xbrl_maps), not by the ordinary names
    company_name: str | None = None
    cin: str | None = None
    isin: str | None = None
    symbol: str | None = None
    bse_code: str | None = None
    basis: Basis | None = None
    period_start: date | None = None       # fiscal year covered by the filing
    period_end: date | None = None
    currency: str | None = None
    rounding: str | None = None            # informational only, never a multiplier
    stated_periods: dict[str, tuple[date, date]] = field(default_factory=dict)  # context id → dates
    warnings: list[str] = field(default_factory=list)

    @property
    def identifiers(self) -> dict[str, str]:
        out = {k: getattr(self, k) for k in ("cin", "isin", "symbol", "bse_code")}
        return {k: v for k, v in out.items() if v}


# --------------------------------------------------------------------------- parsing

def _split(tag: str) -> tuple[str, str]:
    """(namespace, local name); some filings have elements with no namespace."""
    if tag.startswith("{"):
        ns, _, name = tag[1:].partition("}")
        return ns, name
    return "", tag


def _local(qname: str | None) -> str:
    return (qname or "").strip().rsplit(":", 1)[-1]


def to_date(text: str | None) -> date | None:
    try:
        return date.fromisoformat((text or "").strip()[:10])
    except ValueError:
        return None


def _boundary(text: str | None) -> date | None:
    """An end or instant date. Midnight at the start of a day means the end of the day before."""
    raw = (text or "").strip()
    if "T" in raw:
        try:
            moment = datetime.fromisoformat(raw)
        except ValueError:
            return to_date(raw)
        return moment.date() - timedelta(days=1) if moment.time() == datetime.min.time() else moment.date()
    return to_date(raw)


class _RootReached(Exception):
    pass


def _refuse_doctype(data: bytes) -> None:
    def doctype(*_args):
        raise XbrlError("the file contains a DOCTYPE, which XBRL filings do not use")

    def root(*_args):
        raise _RootReached

    parser = expat.ParserCreate()
    parser.StartDoctypeDeclHandler = doctype
    parser.StartElementHandler = root
    try:
        parser.Parse(data, True)
    except _RootReached:
        pass
    except expat.ExpatError as exc:
        raise XbrlError(f"not a readable XML file: {exc}") from exc


def _read_context(el: ET.Element) -> Context:
    entity, start, end = "", None, None
    dims: list[tuple[str, str]] = []
    for node in el.iter():
        name = _split(node.tag)[1]
        if name == "identifier":
            entity = (node.text or "").strip()
        elif name == "startDate":
            start = to_date(node.text)
        elif name in ("endDate", "instant"):
            end = _boundary(node.text)
        elif name == "explicitMember":
            dims.append((_local(node.get("dimension")), _local(node.text)))
        elif name == "typedMember":
            text = "".join(node.itertext()).strip()
            dims.append((_local(node.get("dimension")), f"<typed:{text}>"))
    return Context(el.get("id", ""), entity, start, end, tuple(sorted(dims)))


def _read_unit(el: ET.Element) -> str:
    def measures(parent: ET.Element | None) -> str:
        return "*".join(_local(m.text) for m in parent.iter() if _split(m.tag)[1] == "measure") \
            if parent is not None else ""

    divide = next((c for c in el if _split(c.tag)[1] == "divide"), None)
    if divide is None:
        return measures(el)
    parts = {_split(c.tag)[1]: c for c in divide}
    return f"{measures(parts.get('unitNumerator'))}/{measures(parts.get('unitDenominator'))}"


def _read_fact(el: ET.Element, context: Context, units: dict[str, str], warnings: list[str]) -> Fact | None:
    ns, name = _split(el.tag)
    nil = el.get(XSI_NIL, "").strip() in ("true", "1")
    unit_ref = el.get("unitRef")
    text = (el.text or "").strip()
    if unit_ref is None:
        return Fact(name, ns, context, None, None if nil else text, None, nil)
    raw = el.get("decimals", "")
    decimals = int(raw) if re.fullmatch(r"[+-]?\d+", raw.strip()) else None
    value: Decimal | None = None
    if not nil:
        try:
            value = Decimal(text)
        except InvalidOperation:
            value = None
        if value is None or not value.is_finite():
            warnings.append(f"{name}: '{text[:40]}' is not a number; ignored")
            return None
    return Fact(name, ns, context, units.get(unit_ref, unit_ref), value, decimals, nil)


def read_facts(source: str | Path | bytes) -> tuple[list[Fact], str, list[str], list[str]]:
    """The facts of an instance document or an inline XBRL page, its schema reference, the warnings of reading, and the contexts it uses
    without defining them. Nothing is refused for its type of company: :func:`parse` does that."""
    data = source if isinstance(source, bytes) else Path(source).read_bytes()
    warnings: list[str] = []
    if ixbrl.is_inline(data):
        try:
            root, warnings = ixbrl.to_instance(data)
        except ixbrl.InlineError as exc:
            raise XbrlError(str(exc)) from exc
    else:
        _refuse_doctype(data)
        try:
            root = ET.fromstring(data)
        except ET.ParseError as exc:
            raise XbrlError(f"not a readable XML file: {exc}") from exc
        if _split(root.tag) != (XBRLI, "xbrl"):
            raise XbrlError("not an XBRL instance")

    contexts: dict[str, Context] = {}
    units: dict[str, str] = {}
    schema_ref = ""
    for el in root:
        ns, name = _split(el.tag)
        if name == "context" and ns == XBRLI:
            contexts[el.get("id", "")] = _read_context(el)
        elif name == "unit" and ns == XBRLI:
            units[el.get("id", "")] = _read_unit(el)
        elif name == "schemaRef" and not schema_ref:
            schema_ref = next((v for k, v in el.attrib.items() if _split(k)[1] == "href"), "")

    undefined: dict[str, None] = {}
    facts: dict[Fact, None] = {}             # a dict removes exact repeats and keeps the order
    for el in root:
        ref = el.get("contextRef")
        if ref is None:
            continue
        if ref not in contexts:
            undefined[ref] = None
            contexts[ref] = Context(ref)
        fact = _read_fact(el, contexts[ref], units, warnings)
        if fact is not None:
            facts[fact] = None
    return list(facts), schema_ref, warnings, list(undefined)


def parse(source: str | Path | bytes, basis: Basis | None = None) -> XbrlDocument:
    """Parse one instance document, or an inline XBRL page (HTML). ``basis`` is used only if the file does not state one."""
    facts, schema_ref, warnings, undefined = read_facts(source)
    doc = _identify(facts, schema_ref, basis, warnings)
    if undefined:
        names = ", ".join(undefined)
        if doc.kind == "annual_report":
            raise XbrlError(f"the file uses contexts it does not define: {names}")
        doc.warnings.append(f"contexts used but not defined in the file: {names}")
    return doc


# --------------------------------------------------------------------------- filing metadata

def _amounts(facts: list[Fact]) -> set[str]:
    """Concepts with an amount other than zero for the whole company."""
    return {f.concept for f in facts if f.is_numeric and f.value and not f.context.is_dimensional}


def _financial_type(facts: list[Fact]) -> str | None:
    """The type of financial company that files this: by its template, else by an amount only such a company has."""
    names = {f.concept for f in facts}
    if found := next((t for t, concepts in TEMPLATE_CONCEPTS.items() if concepts <= names), None):
        return found
    amounts = _amounts(facts)
    return next((t for concept, t in UNSUPPORTED_CONCEPTS.items() if concept in amounts), None)


def _detect(facts: list[Fact], schema_ref: str, company_type: str | None, allow: bool = False) -> tuple[str, Kind]:
    spaces = list(dict.fromkeys(f.namespace for f in facts))
    for pattern, kind in TAXONOMIES + (FORMAT_TAXONOMIES if allow else ()):
        hit = next((ns for ns in spaces if pattern.match(ns)), None)
        if hit is None:
            continue
        if not allow and UNSUPPORTED_SCHEMA.search(schema_ref.rsplit("/", 1)[-1]):
            raise UnsupportedTaxonomyError(f"{schema_ref}: this type of company is not supported yet")
        present = _amounts(facts)
        for concept, of_type in UNSUPPORTED_CONCEPTS.items():
            if concept in present and not allow:
                raise UnsupportedTaxonomyError(
                    f"{hit}: filing of {TYPE_NAMES[company_type or of_type]} ({concept}), not supported yet")
        return hit, kind
    if not facts:
        raise XbrlError("the file contains no facts")
    raise UnsupportedTaxonomyError(f"{', '.join(n for n in spaces if n) or 'no namespace'}: not supported yet")


def _identify(facts: list[Fact], schema_ref: str, basis: Basis | None, warnings: list[str]) -> XbrlDocument:
    texts: dict[str, list[Fact]] = {}
    for f in facts:
        if isinstance(f.value, str) and f.value and not f.context.is_dimensional:
            texts.setdefault(f.concept, []).append(f)
    doc = XbrlDocument(schema_ref, "", "results", facts, warnings=warnings, company_type=_financial_type(facts))

    # Whose file it is comes first: that of a financial company is linked to it also if it is refused.
    for attr, concepts in METADATA.items():
        value = next((str(f.value).strip() for c in concepts for f in texts.get(c, [])), None)
        if attr in ("cin", "isin", "symbol", "bse_code") and value is not None:
            value = None if NOT_AN_IDENTIFIER.match(value) else value.upper()
        setattr(doc, attr, value)
    stated = {str(f.value).strip().lower() for f in texts.get(BASIS, [])}
    bases = {b for b in Basis if any(s.startswith(b.value) for s in stated)}
    try:
        return _complete(doc, texts, bases, basis, warnings)
    except XbrlError as exc:
        if doc.company_type:
            doc.basis = next(iter(bases)) if len(bases) == 1 else None
            days = [to_date(str(f.value)) for c in (YEAR_END, PERIOD_END) for f in texts.get(c, [])]
            doc.period_end = next((d for d in days if d), None)
            doc.facts = []
            exc.document = doc
        raise


def _complete(doc: XbrlDocument, texts: dict[str, list[Fact]], bases: set[Basis], basis: Basis | None,
              warnings: list[str]) -> XbrlDocument:
    facts = doc.facts
    from finlib.sources.concept_map import detect           # imports this module
    fmt = None if ORDINARY_SCHEMA.match(doc.schema_ref.rsplit("/", 1)[-1]) else detect(facts)[0]
    if fmt in ("nbfc", "bank") and doc.company_type != fmt:     # these maps know the ordinary Ind AS names too: only the type's template decides
        fmt = None
    if fmt in IMPORTABLE_FORMATS:
        # Its concepts are those of the format's map, not the ordinary names: read through the map (the schema's name says "bank").
        doc.taxonomy, doc.kind = _detect(facts, doc.schema_ref, None, allow=True)
        doc.format = fmt
        if fmt in ("life_insurer", "general_insurer"):
            doc.company_type = "insurer"
        elif fmt != "other_than_bank":
            pass                                                # a bank or NBFC stays one: its ratios and DCF are not meaningful yet
        else:
            doc.company_type = None
    else:
        doc.taxonomy, doc.kind = _detect(facts, doc.schema_ref, doc.company_type)
    kind = doc.kind
    if doc.currency and doc.currency.upper() != "INR":
        raise XbrlError(f"amounts are in {doc.currency}; only INR is supported")

    if len(bases) > 1:
        raise XbrlError("the file states both standalone and consolidated")
    doc.basis = next(iter(bases), basis)
    if doc.basis is None:
        raise XbrlError("the file does not state standalone or consolidated; give the basis")
    if bases and basis and basis != doc.basis:
        warnings.append(f"the file states {doc.basis.value}; the given basis {basis.value} was ignored")

    ends = {f.context.id: to_date(str(f.value)) for f in texts.get(PERIOD_END, [])}
    for f in texts.get(PERIOD_START, []):
        start, end = to_date(str(f.value)), ends.get(f.context.id)
        if start and end:
            doc.stated_periods[f.context.id] = (start, end)

    last = max((e for e in ends.values() if e), default=None)
    if kind == "results":
        doc.period_start = next((to_date(str(f.value)) for f in texts.get(YEAR_START, [])), None)
        doc.period_end = next((to_date(str(f.value)) for f in texts.get(YEAR_END, [])), None)
        if doc.period_end is None:
            raise XbrlError(f"the file does not state its fiscal year end ({YEAR_END})")
        if last is None:
            last = max((f.context.end for f in facts if f.context.defined and f.is_numeric), default=None)
        if last is None:
            raise XbrlError("the file does not state its reporting period")
        if last != doc.period_end:
            off = abs((last - doc.period_end).days)
            if off > rule("year_end_window_days"):
                raise NotYearEndError(f"results to {last}, but the fiscal year ends on {doc.period_end}")
            # Decision #61: the figures end a few days from the stated year end. They are read as of their own date.
            warnings.append(f"the figures end on {last}, {off} day{'s' * (off != 1)} from the stated fiscal year end {doc.period_end}; read as of {last}")
            doc.period_end = last
    else:
        if last is None:
            last = max((f.context.end for f in facts if f.context.start and f.context.end
                        and f.is_numeric and not f.context.is_dimensional), default=None)
        if last is None:
            raise XbrlError("the file does not state its reporting period")
        doc.period_end = last
        doc.period_start = next((s for s, e in doc.stated_periods.values() if e == last), None)
    return doc
