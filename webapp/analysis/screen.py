"""Screening: a typed query over the stored figures, turned into a Django query. Never SQL, never ``eval``.

    roce > 15% AND debt_to_equity < 0.5 AND NOT (status = 'not meaningful' OR failed_checks > 0)

Grammar (words are case-free)::

    query      := and_part (OR and_part)*
    and_part   := not_part (AND not_part)*
    not_part   := NOT not_part | '(' query ')' | comparison
    comparison := sum (< | <= | > | >= | = | != | <>) sum
    sum        := product ((+ | -) product)*
    product    := factor ((* | / | × | ÷) factor)*
    factor     := - factor | number | number% | 'text' | column | abs '(' sum ')' | '(' sum ')'

Only the names of :data:`COLUMNS` and the function ``abs`` are accepted. ``20%`` is 0.20, as stored ratios are fractions. A company with a
missing value fails a comparison on it, also under ``NOT`` (SQL's NULL does this by itself: the lookups below are
plain comparisons, without Django's ``IS NOT NULL`` additions of ``exclude``). Division by zero gives a missing value.
"""

from __future__ import annotations

import difflib
import re
from dataclasses import dataclass, field

from django.db.models import F, FilteredRelation, FloatField, Q, QuerySet, Value
from django.db.models.functions import Abs, Cast, NullIf
from django.db.models.lookups import Exact, GreaterThan, GreaterThanOrEqual, LessThan, LessThanOrEqual

from webapp.analysis.columns import RATIO_GROUPS, SUMMARY, VALUATION
from webapp.analysis.models import Calculation
from webapp.companies.models import Company
from webapp.companies.search import _keys

FUNCTIONS = {"abs": Abs}       # name → Django function of one number; also the suggestions of the page
BASES = {"main": "consolidated, else standalone", "consolidated": "consolidated only", "standalone": "standalone only"}
PAGE = 100


@dataclass(frozen=True)
class Column:
    name: str
    path: str           # Django path from Calculation, through the filtered relations of :func:`base`
    label: str
    unit: str           # as in columns.py; "text" for words
    group: str


def _columns() -> dict[str, Column]:
    cols: list[Column] = []
    for group, rows in RATIO_GROUPS:
        cols += [Column(n, f"ly__{n}", label, unit, group) for n, label, unit in rows]
    cols += [Column(n, f"summary__{n}", label, unit, "Over several years") for n, label, unit in SUMMARY]
    for n, label, unit in VALUATION:
        if n == "price":            # the latest price, not the one of the valuation
            continue
        cols.append(Column(n, f"vr__{n}", label, unit, "Valuation"))
    cols += [
        Column("price", "company__quote__price", "Price, latest stored", "₹", "Valuation"),
        Column("yahoo_market_cap_cr", "company__quote__market_cap_cr", "Market value, as Yahoo gives it", "cr", "Valuation"),
        Column("status", "vr__status", "Status of the value (usable, weak, incomplete, not meaningful)", "text", "Valuation"),
        Column("fiscal_year", "ly__fiscal_year", "Latest year", "year", "Company"),
        Column("years_available", "summary__years_available", "Years of figures", "n", "Company"),
        Column("failed_checks", "failed_checks", "Accounting checks failed in the filings used", "n", "Company"),
        Column("basis", "basis", "Basis (consolidated or standalone)", "text", "Company"),
        Column("company_type", "company__company_type", "Company type (ordinary, bank, nbfc, insurer, unknown)", "text", "Company"),
        Column("bse_group", "company__bse_group", "BSE group (A, B, T, X, …)", "text", "Company"),
        # NSE's four levels, from BSE; the company points at the deepest, so each level above is a step up. Empty for a company without one.
        Column("basic_industry", "company__industry__name", "Basic industry", "text", "Industry"),
        Column("industry", "company__industry__parent__name", "Industry", "text", "Industry"),
        Column("sector", "company__industry__parent__parent__name", "Sector", "text", "Industry"),
        Column("macro_sector", "company__industry__parent__parent__parent__name", "Macro-economic sector", "text", "Industry"),
    ]
    return {c.name: c for c in cols}


COLUMNS = _columns()
# Shown in every result, before the columns the query names.
# Yahoo's market value, not ours from filed shares: a wrong filed share count would put a small company on top (F13).
FIXED = ["fiscal_year", "price", "yahoo_market_cap_cr", "value_base", "upside", "status"]
DEFAULT_SORT = "-yahoo_market_cap_cr"


class ScreenError(ValueError):
    """The query cannot be read; the message says where and why."""


# --------------------------------------------------------------------------- reading the text

_TOKEN = re.compile(r"""
    \s*(?:
      (?P<num>\d+(?:\.\d+)?|\.\d+)(?P<pct>%)?
    | (?P<word>[A-Za-z_][A-Za-z0-9_]*)
    | (?P<str>'[^']*'|"[^"]*")
    | (?P<op><=|>=|!=|<>|[<>=+\-*/×÷−()])
    )""", re.VERBOSE)
_COMPARE = {"<": LessThan, "<=": LessThanOrEqual, ">": GreaterThan, ">=": GreaterThanOrEqual, "=": Exact}
_KEYWORDS = {"and", "or", "not"}


@dataclass
class Tok:
    kind: str           # num, word, str, op, end
    text: str
    pos: int
    value: object = None


def tokens(text: str) -> list[Tok]:
    out, pos = [], 0
    while pos < len(text):
        if text[pos:].strip() == "":
            break
        m = _TOKEN.match(text, pos)
        if not m or m.end() == pos:
            at = pos + len(text[pos:]) - len(text[pos:].lstrip())
            raise ScreenError(f"cannot read “{text[at:at + 10]}” at character {at + 1}")
        start = m.start(m.lastgroup) if m.lastgroup != "pct" else m.start("num")
        if m.group("num") is not None:
            n = float(m.group("num"))
            out.append(Tok("num", m.group(0).strip(), start, n / 100 if m.group("pct") else n))
        elif m.group("word") is not None:
            w = m.group("word")
            out.append(Tok("op" if w.lower() in _KEYWORDS else "word", w.lower() if w.lower() in _KEYWORDS else w, start))
        elif m.group("str") is not None:
            out.append(Tok("str", m.group("str"), start, m.group("str")[1:-1]))
        else:
            op = {"×": "*", "÷": "/", "−": "-", "<>": "!="}.get(m.group("op"), m.group("op"))
            out.append(Tok("op", op, start))
        pos = m.end()
    out.append(Tok("end", "", len(text)))
    return out


@dataclass
class Parsed:
    """A query read: the Django condition and the columns it names, in order."""
    condition: Q
    columns: list[str] = field(default_factory=list)


class _Parser:
    def __init__(self, text: str):
        self.toks, self.i, self.used = tokens(text), 0, []

    # helpers
    @property
    def tok(self) -> Tok:
        return self.toks[self.i]

    def take(self, *texts: str) -> Tok | None:
        t = self.tok
        if t.kind == "op" and t.text in texts:
            self.i += 1
            return t
        return None

    def expect(self, text: str) -> None:
        if not self.take(text):
            raise ScreenError(f"“{text}” expected {self.where()}")

    def where(self) -> str:
        t = self.tok
        return "at the end" if t.kind == "end" else f"before “{t.text}” (character {t.pos + 1})"

    # grammar
    def query(self) -> Q:
        q = self.and_part()
        while self.take("or"):
            q = q | self.and_part()
        return q

    def and_part(self) -> Q:
        q = self.not_part()
        while self.take("and"):
            q = q & self.not_part()
        return q

    def not_part(self) -> Q:
        if self.take("not"):
            return ~self.not_part()
        if self.tok.kind == "op" and self.tok.text == "(":
            start, first = self.i, None
            self.i += 1
            try:
                q = self.query()
                self.expect(")")
                if not (self.tok.kind == "op" and self.tok.text in (*_COMPARE, "!=", "+", "-", "*", "/")):
                    return q
            except ScreenError as exc:
                first = exc
            self.i = start                      # a bracket around arithmetic: (a + b) > 3
            try:
                return self.comparison()
            except ScreenError:
                if first:                       # neither reading works: the condition's error says more
                    raise first from None
                raise
        return self.comparison()

    def comparison(self) -> Q:
        left, lkind = self.sum()
        t = self.tok
        if not (t.kind == "op" and t.text in (*_COMPARE, "!=")):
            raise ScreenError(f"a comparison (<, <=, >, >=, =, !=) expected {self.where()}")
        self.i += 1
        right, rkind = self.sum(text_ok=lkind == "text")
        if (lkind == "text") != (rkind == "text"):
            raise ScreenError(f"words can only be compared with words, near character {t.pos + 1}")
        if lkind == "text" and t.text not in ("=", "!="):
            raise ScreenError(f"words can only be compared with = or !=, near character {t.pos + 1}")
        if t.text == "!=":
            # a != b, and missing on either side fails, as for every comparison
            return Q(LessThan(left, right)) | Q(GreaterThan(left, right)) if lkind != "text" else ~Q(Exact(left, right)) & Q(Exact(left, left))
        return Q(_COMPARE[t.text](left, right))

    def sum(self, text_ok: bool = False):
        left, kind = self.product(text_ok)
        while (op := self.take("+", "-")):
            if kind == "text":
                raise ScreenError(f"no arithmetic with words, near character {op.pos + 1}")
            right, rk = self.product()
            if rk == "text":
                raise ScreenError(f"no arithmetic with words, near character {op.pos + 1}")
            left = left + right if op.text == "+" else left - right
        return left, kind

    def product(self, text_ok: bool = False):
        left, kind = self.factor(text_ok)
        while (op := self.take("*", "/")):
            right, rk = self.factor()
            if "text" in (kind, rk):
                raise ScreenError(f"no arithmetic with words, near character {op.pos + 1}")
            left = left * right if op.text == "*" else left / NullIf(right, Value(0.0))
        return left, kind

    def factor(self, text_ok: bool = False):
        t = self.tok
        if self.take("-"):
            inner, kind = self.factor()
            if kind == "text":
                raise ScreenError(f"no arithmetic with words, near character {t.pos + 1}")
            return inner * Value(-1.0), kind
        if self.take("("):
            e = self.sum()
            self.expect(")")
            return e
        if t.kind == "num":
            self.i += 1
            return Value(float(t.value)), "num"
        if t.kind == "str":
            self.i += 1
            return Value(t.value), "text"
        if t.kind == "word" and t.text.lower() in FUNCTIONS and self.toks[self.i + 1].text == "(":
            self.i += 2
            inner, kind = self.sum()
            self.expect(")")
            if kind == "text":
                raise ScreenError(f"{t.text.lower()}() takes a number, near character {t.pos + 1}")
            return FUNCTIONS[t.text.lower()](inner), "num"
        if t.kind == "word":
            self.i += 1
            col = COLUMNS.get(t.text.lower())
            if col is None:
                if text_ok:                     # status = usable: a bare word as a value
                    return Value(t.text), "text"
                raise ScreenError(unknown(t.text))
            if col.name not in self.used:
                self.used.append(col.name)
            if col.unit == "text":
                return F(col.path), "text"
            return Cast(F(col.path), FloatField()), "num"
        raise ScreenError(f"a column, number or bracket expected {self.where()}")


def unknown(name: str) -> str:
    close = difflib.get_close_matches(name.lower(), COLUMNS, n=3, cutoff=0.6)
    hint = f", did you mean {' or '.join(f'“{c}”' for c in close)}?" if close else "; the list of columns is under the box"
    return f"unknown column “{name}”{hint}"


def parse(text: str) -> Parsed:
    """The query as a Django condition; an empty query selects every company."""
    if not text.strip():
        return Parsed(Q())
    p = _Parser(text)
    q = p.query()
    if p.tok.kind != "end":
        raise ScreenError(f"AND or OR expected {p.where()}")
    return Parsed(q, p.used)


# --------------------------------------------------------------------------- running it

def base(basis: str = "main") -> QuerySet:
    """One calculation per company, of the chosen basis, joined to its latest year and its default value."""
    if basis not in BASES:
        raise ScreenError(f"unknown basis “{basis}”: main, consolidated or standalone")
    qs = Calculation.objects.filter(status="ok").filter(**({"is_main": True} if basis == "main" else {"basis": basis}))
    return qs.annotate(ly=FilteredRelation("years", condition=Q(years__is_latest=True)),
                       vr=FilteredRelation("company__valuations", condition=Q(company__valuations__is_current=True)))


def sort_key(sort: str) -> list:
    name = sort.lstrip("-")
    if name == "name":
        return [F("company__name").desc() if sort.startswith("-") else F("company__name").asc()]
    col = COLUMNS.get(name)
    if col is None:
        raise ScreenError(unknown(name))
    f = F(col.path)
    return [f.desc(nulls_last=True) if sort.startswith("-") else f.asc(nulls_last=True), F("company__name").asc()]


def shown(parsed: Parsed, extra: list[str] | None = None) -> list[str]:
    """The columns of a result: the fixed ones, those the query names, then any chosen."""
    out = list(FIXED)
    for c in [*parsed.columns, *(extra or [])]:
        if c in COLUMNS and c not in out:
            out.append(c)
    return out


@dataclass
class Result:
    rows: list[dict]
    columns: list[Column]
    total: int              # companies passing
    considered: int         # companies of the basis
    missing: int            # of those, with a missing value in a column the query names
    page: int
    pages: int


def run(text: str, basis: str = "main", columns: list[str] | None = None, sort: str = "", page: int = 1,
        per_page: int = PAGE) -> Result:
    parsed = parse(text)
    cols = [COLUMNS[c] for c in shown(parsed, columns)]
    qs = base(basis)
    considered = qs.count()
    missing = qs.filter(_any_null(parsed.columns)).count() if parsed.columns else 0
    hits = qs.filter(parsed.condition)
    total = hits.count()
    pages = max(1, -(-total // per_page))
    page = min(max(1, page), pages)
    rows = _rows(hits.order_by(*sort_key(sort or DEFAULT_SORT)), cols, (page - 1) * per_page, page * per_page)
    return Result(rows, cols, total, considered, missing, page, pages)


def table(companies: QuerySet, columns: list[str] | None = None, sort: str = "") -> Result:
    """A watchlist: its companies with the fixed columns and the chosen ones, of the main basis; those without figures after
    the others, by name."""
    cols = [COLUMNS[c] for c in shown(Parsed(Q()), columns)]
    hits = base("main").filter(company__in=companies.order_by().values("pk"))
    rows = _rows(hits.order_by(*sort_key(sort or DEFAULT_SORT)), cols, 0, None)
    have = {r["company_id"] for r in rows}
    bare = [c for c in companies.order_by("name") if c.pk not in have]
    keys = _keys(bare)
    rows += [{"company_id": c.pk, "name": c.name, "nse_symbol": c.nse_symbol, "bse_id": c.bse_id, "bse_code": c.bse_code,
              "company_type": c.company_type, "basis": "", "values": [None] * len(cols), "key": keys[c.pk]} for c in bare]
    return Result(rows, cols, len(rows), len(rows), len(bare), 1, 1)


def _rows(hits: QuerySet, cols: list[Column], start: int, stop: int | None) -> list[dict]:
    values = ["company_id", "company__name", "company__nse_symbol", "company__bse_id", "company__bse_code", "company__company_type", "basis",
              *[c.path for c in cols]]
    rows = []
    for r in hits.values(*values)[start:stop]:
        rows.append({"company_id": r["company_id"], "name": r["company__name"], "nse_symbol": r["company__nse_symbol"], "bse_id": r["company__bse_id"],
                     "bse_code": r["company__bse_code"], "company_type": r["company__company_type"], "basis": r["basis"],
                     "values": [r[c.path] for c in cols]})
    keys = _keys(list(Company.objects.filter(pk__in=[r["company_id"] for r in rows])))
    for r in rows:
        r["key"] = keys.get(r["company_id"])
    return rows


def everything(text: str, basis: str = "main", columns: list[str] | None = None, sort: str = "") -> Result:
    """The whole result on one page, for an export."""
    return run(text, basis, columns, sort, page=1, per_page=10**9)


def _any_null(names: list[str]) -> Q:
    q = Q()
    for n in names:
        q |= Q(**{f"{COLUMNS[n].path}__isnull": True})
    return q
