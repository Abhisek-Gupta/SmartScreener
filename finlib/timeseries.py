"""Merge the filings of one company and basis into one table over fiscal years.

* One source per statement and year: an annual report (its prior-year column included) beats a
  results file, and a newer annual report beats an older one. Fields of two filings are never
  mixed inside one statement and year.
* Values that lost are kept as :class:`Replaced`.
* Growth needs both years on the same footing (rule D10). If a year comes from the comparative
  column of a later filing, it may be restated, so ``originals`` keeps the figures first filed for
  it; growth *into* that year uses them. If there are none, the year is in ``breaks``.
* Of two filings of one kind and year, the one uploaded later wins (a revision). The day of the upload
  is in the file name of BSE and NSE. On the same day, or without a date, the one given last wins.
"""

from __future__ import annotations

import calendar
import re
from collections.abc import Iterable, Mapping
from dataclasses import dataclass, field
from datetime import date, timedelta

import pandas as pd

from finlib.sources.xbrl_map import MappedFiling
from finlib.statements import StatementData
from finlib.taxonomy import FIELDS, FIELDS_BY_NAME, PER_SHARE_FIELDS, Basis, Statement
from finlib.rules import rule

# Fields that the two kinds of file define differently, so a difference is not a restatement.
KIND_DEPENDENT = frozenset({"ppe"})
# Lines a company may move costs between from one filing to the next, with the same total.
EXPENSE_LINES = ("cost_of_materials", "purchases_stock_in_trade", "change_in_inventories", "employee_benefits",
                 "finance_costs", "depreciation", "other_expenses")
UNIT_FIELDS = ("total_assets", "equity_share_capital")
# The upload's time in a file name. BSE: day, month, year and time, either without any leading zeros
# (…_500875_126202518537.xml: 12 June 2025) or with all of them (…_500002_04032026102723.xml: 4 March 2026).
# NSE: two digits each (…_26042022054246_WEB.xml).
BSE_STAMP = re.compile(r"_(\d{9,15})(?:_IF[A-Za-z]+)?\.(?:xml|html?|xhtml)\b", re.I)
NSE_STAMP = re.compile(r"_(\d{2})(\d{2})(20\d{2})\d{6}_WEB\.", re.I)
# Beginnings or parts of warnings that are also listed by kind (webapp/analysis/data_warnings.py).
YEAR_END_CHANGED = "year end changed"
FILINGS_DIFFER = "are the same kind of filing but differ"
MISSING_YEARS = "no data for"
# Rules (finlib/rules.py): reclassified (share of total expenses that counts as a changed split), unit_jump.


@dataclass(frozen=True)
class SourceRef:
    kind: str                               # "annual_report" or "results"
    filing_year: int                        # fiscal year the filing was made for
    file: str = ""

    def is_comparative(self, fy: int) -> bool:
        return self.filing_year != fy


@dataclass(frozen=True)
class Replaced:
    field: str
    fiscal_year: int
    value: float                            # the value that is not used
    used: float | None
    source: SourceRef
    is_restated: bool                       # replaced by a later filing's comparative, or just another source


@dataclass
class CompanySeries:
    company: str
    basis: Basis
    fin: pd.DataFrame                       # index fiscal year (ascending), columns canonical fields
    originals: pd.DataFrame                 # same columns; only years taken from a later filing
    breaks: frozenset[tuple[Statement, int]] = frozenset()
    sources: dict[tuple[Statement, int], SourceRef] = field(default_factory=dict)
    replaced: list[Replaced] = field(default_factory=list)
    flags: dict[tuple[str, int], tuple[str, ...]] = field(default_factory=dict)
    reclassified: dict[int, tuple[str, ...]] = field(default_factory=dict)   # year → expense lines
    year_ends: dict[int, date] = field(default_factory=dict)
    files: dict[str, str] = field(default_factory=dict)         # file name → sha256, if read from disk
    warnings: list[str] = field(default_factory=list)

    def actions_by_year(self, actions: Iterable[tuple[date, float]]) -> dict[int, float]:
        """Splits and bonus issues by the first fiscal year whose year end includes them."""
        out: dict[int, float] = {}
        ends = sorted((self.year_ends[y], y) for y in self.fin.index if y in self.year_ends)
        for day, factor in actions:
            year = next((y for end, y in ends if end >= day), None)
            if year is not None and year != ends[0][1]:         # the first year has nothing before it
                out[year] = out.get(year, 1.0) * factor
        return out

    @property
    def unchecked_growth(self) -> frozenset[int]:
        """Years whose growth cannot be checked like for like: a results file has no prior-year column (D10)."""
        return frozenset(fy for (st, fy), src in self.sources.items()
                         if st is Statement.PL and src.kind == "results" and fy - 1 in self.fin.index)

    @property
    def is_empty(self) -> bool:
        return self.fin.empty


@dataclass
class _Candidate:
    data: StatementData
    source: SourceRef
    order: int

    @property
    def rank(self) -> tuple:
        return self.source.kind == "annual_report", self.source.filing_year, self.order


def _values(data: StatementData, fy: int) -> dict[str, float]:
    return {f: v[fy] for f, v in data.values.items() if fy in v}


def upload_date(name: str, period_end: date) -> date | None:
    """The day a filing was uploaded, from its file name. ``None`` if the name has none.

    Without leading zeros 1112026 is 1 November or 11 January: the earliest day from the period's end on is taken.
    """
    if m := NSE_STAMP.search(name):
        day, month, year = map(int, m.groups())
        try:
            return date(year, month, day)
        except ValueError:
            return None
    if not (m := BSE_STAMP.search(name)):
        return None
    digits, days = m.group(1), []
    for found in re.finditer(r"(?=(20\d\d))", digits):
        day_month, clock = digits[:found.start()], digits[found.start() + 4:]
        if not (2 <= len(day_month) <= 4 and 3 <= len(clock) <= 6):
            continue
        padded = len(day_month) == 4 and len(clock) == 6
        for cut in (2,) if padded else (1, 2):
            day, month = day_month[:cut], day_month[cut:]
            if len(month) not in (1, 2) or not padded and "0" in (day[0], month[0]):
                continue
            try:
                days.append(date(int(found.group(1)), int(month), int(day)))
            except ValueError:
                continue
    return min((d for d in days if d >= period_end), default=None)


def _by_upload(filings: list[tuple[str, MappedFiling]]) -> list[tuple[str, MappedFiling]]:
    """Earlier uploads first, otherwise as given. A file without a date counts as late as the files given before it."""
    latest, dated = date.min, []
    for name, filing in filings:
        assert filing.doc.period_end is not None
        day = upload_date(name, filing.doc.period_end)
        dated.append((day or latest, name, filing))
        latest = max(latest, day or latest)
    return [(name, filing) for _, name, filing in sorted(dated, key=lambda x: x[0])]


def _year_end_changes(own_ends: dict[int, date]) -> list[str]:
    """A warning for each year whose end is in another month than that of the year before it."""
    years, out = sorted(own_ends), []
    for before, year in zip(years, years[1:]):
        old, new = own_ends[before].month, own_ends[year].month
        if old != new:
            out.append(f"FY{year}: {YEAR_END_CHANGED} from {calendar.month_name[old]} to {calendar.month_name[new]}; a year at the "
                       "change can be longer or shorter than 12 months, whatever dates the filing states, so growth, averages "
                       "and a value based on it are not comparable")
    return out


def _frame(rows: dict[int, dict[str, float]]) -> pd.DataFrame:
    columns = [f.name for f in FIELDS if any(f.name in r for r in rows.values())]
    df = pd.DataFrame.from_dict(rows, orient="index", columns=columns, dtype=float).sort_index()
    df.index = df.index.astype(int)
    df.index.name = "fiscal_year"
    return df


def _find_reclassified(out: CompanySeries, fy: int, used: dict[str, float],
                       others: list[tuple[_Candidate, dict[str, float]]]) -> None:
    """Two filings with the same total expenses for a year, but split differently over the lines."""
    total = used.get("total_expenses")
    for other, old in others:
        if not total or abs(old.get("total_expenses", 0.0) - total) > 0.001 * abs(total):
            continue
        moved = [n for n in EXPENSE_LINES if abs(used.get(n, 0.0) - old.get(n, 0.0)) > rule("reclassified") * abs(total)]
        if moved:
            out.reclassified[fy] = tuple(dict.fromkeys([*out.reclassified.get(fy, ()), *moved]))
            lines = ", ".join(f"{n} {old.get(n, 0.0):,.2f} → {used.get(n, 0.0):,.2f}" for n in moved)
            out.warnings.append(f"FY{fy}: the company split its expenses differently in {other.source.file} ({lines}); "
                                "margins that depend on the split are not comparable with other years")


def merge(
    company: str,
    basis: Basis,
    filings: Iterable[tuple[str, MappedFiling]],
    overrides: Mapping[tuple[str, int], float] | None = None,
) -> CompanySeries:
    """Merge ``(file name, filing)`` pairs. Filings of the other basis are ignored. A later upload beats an earlier one.

    ``overrides`` are values set by the user, as ``(field, fiscal year) → ₹ crore``; they win.
    """
    candidates: dict[tuple[Statement, int], list[_Candidate]] = {}
    year_ends: dict[int, date] = {}
    own_ends: dict[int, date] = {}              # each year's end as the filing made for that year states it
    for order, (name, filing) in enumerate(_by_upload([f for f in filings if f[1].doc.basis is basis])):
        assert filing.doc.period_end is not None
        source = SourceRef(filing.doc.kind, filing.doc.period_end.year, name)
        own_ends[source.filing_year] = filing.doc.period_end
        for st, data in filing.statements.items():
            for fy in data.years:
                next_day = filing.doc.period_end + timedelta(days=1)        # 28/29 February is a month end
                year_ends.setdefault(fy, next_day.replace(year=next_day.year - source.filing_year + fy) - timedelta(days=1))
                candidates.setdefault((st, fy), []).append(_Candidate(data, source, order))

    rows: dict[int, dict[str, float]] = {}
    originals: dict[int, dict[str, float]] = {}
    later: set[int] = set()                     # years taken, at least partly, from a later filing
    breaks: set[tuple[Statement, int]] = set()
    out = CompanySeries(company, basis, _frame({}), _frame({}), year_ends=year_ends)

    for (st, fy), options in sorted(candidates.items(), key=lambda kv: (kv[0][1], kv[0][0])):
        options.sort(key=lambda c: c.rank, reverse=True)
        best, others = options[0], options[1:]
        used = _values(best.data, fy)
        rows.setdefault(fy, {}).update(used)
        out.sources[st, fy] = best.source
        for name, by_year in best.data.flags.items():
            if fy in by_year:
                out.flags[name, fy] = by_year[fy]

        comparative = best.source.is_comparative(fy)
        for other in others:
            tol = 1.01 * max(best.data.step, other.data.step)
            same_filing = (other.source.kind, other.source.filing_year) == (best.source.kind, best.source.filing_year)
            for name, v in _values(other.data, fy).items():
                new = used.get(name)
                if new is None or name in KIND_DEPENDENT and other.source.kind != best.source.kind:
                    continue
                if abs(new - v) > (0.001 if name in PER_SHARE_FIELDS else tol):
                    out.replaced.append(Replaced(name, fy, v, new, other.source, comparative and not same_filing))
                    if same_filing:
                        text = f"FY{fy}: {best.source.file} and {other.source.file} {FILINGS_DIFFER}; " \
                               "used the first (the later upload, or the one given last)"
                        if text not in out.warnings:
                            out.warnings.append(text)
        if st is Statement.PL:
            _find_reclassified(out, fy, used, [(o, _values(o.data, fy)) for o in others])
        own = next((c for c in options if not c.source.is_comparative(fy)), None) if comparative else None
        originals.setdefault(fy, {}).update(_values(own.data, fy) if own else used)
        if comparative:
            later.add(fy)
            if own is None:
                breaks.add((st, fy))

    for (name, fy), v in (overrides or {}).items():
        if name not in FIELDS_BY_NAME:
            raise KeyError(f"unknown field {name!r}")
        before = rows.setdefault(fy, {}).get(name)
        if before is not None and before != v:
            source = out.sources[FIELDS_BY_NAME[name].statement, fy]
            out.replaced.append(Replaced(name, fy, before, v, source, False))
        rows[fy][name] = float(v)
        out.flags[name, fy] = ("user",)
        if fy in originals and (before is None or originals[fy].get(name) == before):
            originals[fy][name] = float(v)

    originals = {fy: row for fy, row in originals.items() if fy in later}
    out.fin, out.originals, out.breaks = _frame(rows), _frame(originals), frozenset(breaks)
    if len({"includes_rou" in out.flags.get(("ppe", fy), ()) for fy, r in rows.items() if "ppe" in r}) > 1:
        out.warnings.append("property, plant and equipment includes leased assets in some years only; "
                            "its trend is not comparable")
    years = sorted(rows)
    gaps = [y for y in range(years[0], years[-1]) if y not in rows] if years else []
    if gaps:
        out.warnings.append(f"{MISSING_YEARS} " + ", ".join(f"FY{y}" for y in gaps))
    out.warnings += _year_end_changes(own_ends)
    out.warnings += _unit_warnings(rows)
    return out


def _unit_warnings(rows: Mapping[int, Mapping[str, float]]) -> list[str]:
    """Total assets and share capital jump together, far more than a business does in a year: likely another unit."""
    years = [y for y in sorted(rows) if all(rows[y].get(n, 0) > 0 for n in UNIT_FIELDS)]
    out = []
    for before, year in zip(years, years[1:]):
        jumps = [rows[year][n] / rows[before][n] for n in UNIT_FIELDS]
        if min(jumps) > rule("unit_jump") or max(jumps) < 1 / rule("unit_jump"):
            out.append(f"FY{before} → FY{year}: total assets and share capital both change more than {rule('unit_jump'):g} times, so one of "
                       "the years is probably filed in the wrong unit. Both are used as filed: check the filings, and correct the wrong one")
    return out


def main_series(by_basis: Mapping[Basis, CompanySeries]) -> CompanySeries | None:
    """Consolidated data, or standalone for a company that files nothing else."""
    for basis in (Basis.CONSOLIDATED, Basis.STANDALONE):
        series = by_basis.get(basis)
        if series is not None and not series.is_empty:
            return series
    return None
