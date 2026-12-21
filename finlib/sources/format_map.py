"""The mapper of a filing in a format with its own concept map (Milestone 8, phase 2; docs/milestone8_design.md §4.4).

It takes the statements' columns the way the ordinary mapper does (the year's full-period column, its balance sheet at the year end), and
reads each column through the format's map (``finlib/xbrl_maps/<format>.csv``, :mod:`finlib.sources.concept_map`) instead of the ordinary
concept names. The ordinary rules D1–D12 do not run: the map says what each concept is, and one concept feeds one field by rank or by sum.
"""

from __future__ import annotations

from decimal import Decimal

from finlib.sources import concept_map as cm
from finlib.sources.xbrl import XbrlDocument
from finlib.sources.xbrl_map import Column, _Mapper
from finlib.taxonomy import FIELDS_BY_NAME, PER_SHARE_FIELDS, RATIO_FIELDS, YEAR_END_FIELDS, Statement

PL, BS, CF = Statement.PL, Statement.BS, Statement.CF
# The fields whose presence shows that a column is that statement's.
ANCHOR_FIELDS = {PL: ("total_income", "revenue", "profit_after_tax"), BS: ("total_assets",), CF: ("cfo", "cfi", "cff")}


class FormatMapper(_Mapper):
    def __init__(self, doc: XbrlDocument):
        assert doc.format
        super().__init__(doc)
        # The insurers' files state the dates of the reporting period on the instants, in day-month order that cannot be told from
        # month-day: those periods are not used; the contexts' own dates are (the mapper then says so).
        lasting = {f.context.id for f in doc.facts if f.context.start is not None}
        if lasting:
            doc.stated_periods = {cid: p for cid, p in doc.stated_periods.items() if cid in lasting}
        self.cmap = cm.load(doc.format)
        self.anchors = {st: {e.concept for name in names for e in self.cmap.by_field.get(name, [])} for st, names in ANCHOR_FIELDS.items()}

    def has_anchor(self, col: Column, statement: Statement) -> bool:
        return any(f.value for c in self.anchors[statement] for f in col.get(c, []))

    def columns_results(self) -> dict[Statement, dict[int, Column]]:
        out = super().columns_results()
        # The insurers' balance sheets are split over several instants of one date (investments in one, funds in another): the instants
        # at the year end are one column.
        end = self.doc.period_end
        merged: Column = {}
        for f in self.doc.facts:
            if f.is_numeric and not f.context.is_dimensional and f.context.start is None and f.context.end == end:
                merged.setdefault(f.concept, []).append(f)
        if end and self.has_anchor(merged, BS) and len(merged) > len(out[BS].get(end.year, {})):
            out[BS][end.year] = merged
            self.warnings[:] = [w for w in self.warnings if not w.startswith("several balance-sheet columns")]
        # Figures stated against the reporting quarter that ends the year (NPAs, capital and solvency ratios): the balance sheet's column takes
        # them from the longest context that ends at the year end.
        column = out[BS].get(end.year) if end else None
        if column is not None:
            late = {e.concept for name in YEAR_END_FIELDS for e in self.cmap.by_field.get(name, [])}
            for f in sorted((f for f in self.doc.facts if f.concept in late and f.is_numeric and not f.context.is_dimensional and f.context.end == end),
                            key=lambda f: -((f.context.end - f.context.start).days if f.context.start else 0)):
                if f.concept not in column:
                    column[f.concept] = [f]
        return out

    def rules(self, columns: dict[Statement, dict[int, Column]]) -> None:
        return None

    def fill(self, statement: Statement, fy: int, col: Column) -> None:
        self.years[statement].append(fy)
        facts = {}
        amounts: dict[str, Decimal] = {}
        for concept, candidates in col.items():
            if not self.cmap.knows(concept):
                continue
            fact = self.pick(candidates, "INR") or self.pick(candidates, "INR/shares") or self.pick(candidates, "pure")
            if fact is not None:
                facts[concept] = fact
                amounts[concept] = fact.value                       # type: ignore[assignment]
        sources: dict[str, list[str]] = {}
        for name, value in cm.match_column(amounts, self.cmap, sources).items():
            if FIELDS_BY_NAME[name].statement is not statement:
                continue
            outflow = any(e.outflow and e.concept in sources[name] for e in self.cmap.by_field[name])
            unit = facts[sources[name][0]].unit
            per_share_ok = ((name in PER_SHARE_FIELDS) == (unit == "INR/shares") and (name in RATIO_FIELDS) == (unit == "pure")) or name == "face_value"
            if not per_share_ok:
                continue
            self.put(name, fy, value, [facts[c] for c in sources[name]], *(("sign_flipped",) if outflow and value else ()))
        if statement is PL:
            self.owner_split(fy)
        if statement is BS:
            self.outside_equity(fy)

    def restate(self, name: str, fy: int, value: Decimal, flag: str) -> None:
        """Change a stored value (₹ crore) and say so; its source stays."""
        st = FIELDS_BY_NAME[name].statement
        self.out[st][name][fy] = float(value)
        self.flags[st].setdefault(name, {})[fy] = (*self.flags[st].get(name, {}).get(fy, ()), flag)

    def owner_split(self, fy: int) -> None:
        """Profit for the year is what its owners and the outside owners share. The formats state the outside owners' line with either sign
        and the profit with or without the share of associates; take the reading that adds up (never a guess: none fits, nothing changes)."""
        profit, owners, outside = (self.amount(n, fy) for n in ("profit_after_tax", "pat_owners", "pat_nci"))
        if profit and owners == 0 and outside == 0:             # a template filled with zeros: the split is not stated, not zero
            self.drop("pat_owners", fy)
            self.drop("pat_nci", fy)
            return
        if profit is None or owners is None:
            return
        outside = outside or Decimal(0)
        associates = self.amount("share_of_associates", fy) or Decimal(0)
        near = Decimal("0.02")
        for total in (profit, profit + associates):
            for sign in (1, -1):
                if abs(owners + sign * outside - total) <= near:
                    if sign == -1:
                        self.restate("pat_nci", fy, -outside, "sign_flipped")
                    if total != profit:
                        self.restate("profit_after_tax", fy, total, "with_associates")
                    return

    def outside_equity(self, fy: int) -> None:
        """Total equity includes the outside owners'. Where a format's fund concept is the owners' only (the insurers' older filings) and
        the outside owners' share is stated, add it."""
        total, owners, outside = (self.amount(n, fy) for n in ("total_equity", "equity_owners", "non_controlling_interest"))
        if total is not None and owners is not None and outside and total == owners:
            self.restate("total_equity", fy, total + outside, "with_outside_owners")
