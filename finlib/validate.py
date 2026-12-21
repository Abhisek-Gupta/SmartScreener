"""Accounting-identity checks on the statements of one basis.

Each check compares two sides that the filing states independently (e.g. total assets vs
total equity and liabilities). A misread number, a wrong column or a wrong field
mapping breaks at least one identity, so passing checks are strong evidence that the
extraction is right.

Tolerance per check: ``max(2 × printed step × terms, 0.1 % of the expected value)``.
The printed step is the reporting precision (₹ 0.01 Cr for ITC; ₹ 1 mn = 0.1 Cr for
Indus); each printed figure is rounded, so a sum of *n* figures may be off by up to
n/2 steps. 0.1 % is the agreed relative floor.

Some items are optional terms: companies differ on whether held-for-sale assets or regulatory
balances are inside the sub-totals, whether the share of associates is added before or after
tax, and whether the net change in cash includes the exchange-rate effect. A check passes if
one reading adds up; ``detail`` then says which terms were needed.

Severity: ``error`` checks must hold; ``warning`` checks may legitimately differ
(closing cash in the cash flow excludes overdrafts that the balance sheet shows).
"""

from __future__ import annotations

from dataclasses import dataclass
from itertools import combinations
from typing import Literal

from finlib.statements import StatementData
from finlib.taxonomy import Statement
from finlib.rules import rule

Severity = Literal["error", "warning"]
# The relative tolerance of a check is the rule check_tolerance (finlib/rules.py).


@dataclass
class Check:
    name: str
    year: int
    expected: float | None
    actual: float | None
    tolerance: float
    severity: Severity
    passed: bool | None          # None = skipped (inputs missing)
    detail: str = ""

    @property
    def delta(self) -> float | None:
        if self.expected is None or self.actual is None:
            return None
        return self.actual - self.expected


def _get(data: StatementData | None, field: str, year: int) -> float | None:
    if data is None:
        return None
    return data.values.get(field, {}).get(year)


def _check(name, year, expected, actual, step, terms, severity: Severity = "error", detail="") -> Check:
    if expected is None or actual is None:
        return Check(name, year, expected, actual, 0.0, severity, None, detail or "inputs missing")
    tol = max(2 * step * max(terms, 1), rule("check_tolerance") * abs(expected))
    return Check(name, year, expected, actual, tol, severity, abs(actual - expected) <= tol, detail)


def _sum(*vals: float | None) -> float | None:
    return None if any(v is None for v in vals) else float(sum(vals))  # type: ignore[arg-type]


def _fit(base: float | None, target: float | None, options: dict[str, float | None],
         tol: float) -> tuple[float | None, tuple[str, ...]]:
    """``base`` plus the fewest optional terms that reach ``target`` (none if nothing does)."""
    if base is None or target is None:
        return base, ()
    terms = [(k, v) for k, v in options.items() if v]
    for n in range(len(terms) + 1):
        for combo in combinations(terms, n):
            value = base + sum(v for _, v in combo)
            if abs(value - target) <= tol:
                return value, tuple(k for k, _ in combo)
    return base, ()


def _check_fit(name, year, expected, base, options, step, terms) -> Check:
    tol = 0.0 if expected is None else max(2 * step * terms, rule("check_tolerance") * abs(expected))
    actual, used = _fit(base, expected, options, tol)
    return _check(name, year, expected, actual, step, terms,
                  detail="with " + ", ".join(used) if used else "")


def _at_most(name, year, small, big, step, terms=1, severity: Severity = "error", detail="") -> Check:
    """``small`` must not exceed ``big`` (the tolerance of :func:`_check` is allowed)."""
    if small is None or big is None:
        return Check(name, year, big, small, 0.0, severity, None, detail or "inputs missing")
    tol = max(2 * step * terms, rule("check_tolerance") * abs(big))
    return Check(name, year, big, small, tol, severity, small <= big + tol, detail)


def financial_checks(pl: StatementData | None, bs: StatementData | None, year: int, step: float) -> list[Check]:
    """Identities of banks, NBFCs and insurers (Milestone 8, phase 3b), chosen by the fields a filing has: a bank states interest earned
    and the operating profit before provisions, an NBFC its loans, an insurer its premiums. A filing without those fields gets none."""
    g = lambda d, f: _get(d, f, year)  # noqa: E731
    has = lambda d: d is not None and year in d.years  # noqa: E731
    out: list[Check] = []
    if has(pl) and g(pl, "operating_profit_pre_provision") is not None and g(pl, "interest_earned") is not None:       # a bank
        income = g(pl, "total_income")
        out.append(_check("Bank: interest earned + other income = total income", year, income,
                          _sum(g(pl, "interest_earned"), g(pl, "other_income")), step, 2))
        ppop = g(pl, "operating_profit_pre_provision")
        out.append(_check("Bank: total income − interest expended − operating expenses = operating profit before provisions", year, ppop,
                          None if income is None else _sum(income, None if g(pl, "interest_expended") is None else -g(pl, "interest_expended"),
                                                           None if g(pl, "bank_operating_expenses") is None else -g(pl, "bank_operating_expenses")),
                          step, 3))
        exc = g(pl, "exceptional_items") or 0.0
        base = _sum(ppop, None if g(pl, "provisions_contingencies") is None else -g(pl, "provisions_contingencies"))
        # the exceptional items are in the profit before tax with either sign, or not at all, depending on the bank
        out.append(_check_fit("Bank: operating profit − provisions (and exceptional items) = profit before tax", year, g(pl, "profit_before_tax"), base,
                              {"exceptional items": exc, "exceptional items, other sign": -exc}, step, 3))
    if has(bs) and g(bs, "advances") is not None and g(bs, "total_assets") is not None:
        out.append(_at_most("Bank: advances do not exceed total assets", year, g(bs, "advances"), g(bs, "total_assets"), step))
        if g(bs, "deposits") is not None:
            out.append(_at_most("Bank: deposits do not exceed total assets", year, g(bs, "deposits"), g(bs, "total_assets"), step))
    if has(bs):
        gross, net = g(bs, "gross_npa"), g(bs, "net_npa")
        if gross and net:                                          # a filed 0 is "not stated" (consolidated filings)
            out.append(_at_most("Bank: net NPA does not exceed gross NPA", year, net, gross, step, severity="warning"))
        for field, label in (("gross_npa_pct", "gross"), ("net_npa_pct", "net")):
            if g(bs, field):
                out.append(_at_most(f"Bank: {label} NPA ratio is at most 100 %", year, g(bs, field), 1.0, 0.0, severity="warning"))
    if has(bs) and g(bs, "loans") is not None and g(bs, "total_assets") is not None:                              # an NBFC
        out.append(_at_most("NBFC: loans do not exceed total assets", year, g(bs, "loans"), g(bs, "total_assets"), step))
        debt = [g(bs, f) for f in ("borrowings_total", "debt_securities", "subordinated_liabilities")]
        if any(d is not None for d in debt):
            out.append(_at_most("NBFC: borrowings, debt securities and subordinated liabilities do not exceed total assets", year,
                                sum(d or 0.0 for d in debt), g(bs, "total_assets"), step, 3, "warning",
                                "a company with negative equity can owe more than it owns"))
    if has(pl) and g(pl, "impairment_financial_instruments") is not None and g(pl, "total_expenses") is not None:
        lines = ("finance_costs", "impairment_financial_instruments", "employee_benefits", "other_expenses", "depreciation", "fees_commission_expense",
                 "cost_of_materials", "purchases_stock_in_trade", "change_in_inventories")
        out.append(_check("NBFC: the named expense lines add up to total expenses", year, g(pl, "total_expenses"),
                          sum(g(pl, f) or 0.0 for f in lines), step, len(lines), "warning", "lines the map does not name are not in the sum"))
    if has(pl) and g(pl, "underwriting_result") is not None and g(pl, "premium_earned") is not None:             # a general insurer
        costs = [g(pl, f) for f in ("incurred_claims", "net_commission", "insurance_operating_expenses")]
        out.append(_check("Insurer: premium earned − claims − commission − operating expenses = underwriting result", year, g(pl, "underwriting_result"),
                          None if any(c is None for c in costs) else g(pl, "premium_earned") - sum(costs), step, 4, "warning",
                          "a reinsurer's result has lines that the map does not name"))
    if has(pl) and g(pl, "net_premium") is not None and g(pl, "gross_premium") is not None:
        out.append(_at_most("Insurer: net premium does not exceed gross premium", year, g(pl, "net_premium"), g(pl, "gross_premium"), step))
    if has(bs) and g(bs, "solvency_ratio"):
        ratio = g(bs, "solvency_ratio")
        ratio = ratio * 100 if ratio < rule("solvency_scale_limit") else ratio             # some filings state a hundredth of it (see type_ratios)
        minimum = rule("solvency_minimum")
        out.append(Check(f"Insurer: solvency ratio is at least {minimum:g} (the regulator asks 1.5)", year, minimum, ratio, 0.0, "warning", ratio >= minimum))
    return out


def associates_position(data: StatementData, year: int) -> str | None:
    """Where the share of associates is added (rule D7): ``before_tax``, ``after_tax`` or None.

    None means there is no share, the inputs are missing, or neither or both readings add up.
    """
    share = data.get("share_of_associates", year)
    pbt, tax, pat = (data.get(f, year) for f in ("profit_before_tax", "total_tax", "profit_after_tax"))
    if not share or pbt is None or tax is None or pat is None:
        return None
    base = pbt - tax + (data.get("profit_discontinued", year) or 0.0)
    tol = 3 * data.step
    options = {"regulatory_movement": data.get("regulatory_movement", year)}
    fits = {pos: abs(_fit(b, pat, options, tol)[0] - pat) <= tol
            for pos, b in (("before_tax", base), ("after_tax", base + share))}
    hits = [pos for pos, ok in fits.items() if ok]
    return hits[0] if len(hits) == 1 else None


def validate(
    pl: StatementData | None = None,
    bs: StatementData | None = None,
    cf: StatementData | None = None,
) -> list[Check]:
    checks: list[Check] = []
    present = [d for d in (pl, bs, cf) if d is not None]
    years = list(dict.fromkeys(y for d in present for y in d.years))
    step = max((d.step for d in present), default=0.01)

    for y in years:
        g = lambda d, f: _get(d, f, y)  # noqa: E731
        has = lambda d: d is not None and y in d.years  # noqa: E731
        if has(bs):
            ta = g(bs, "total_assets")
            tel = g(bs, "total_equity_and_liabilities")
            checks.append(_check("BS: total assets = total equity and liabilities", y, ta, tel, step, 1))
            checks.append(_check_fit(
                "BS: non-current + current assets = total assets", y, ta,
                _sum(g(bs, "total_noncurrent_assets"), g(bs, "total_current_assets")),
                {f: g(bs, f) for f in ("held_for_sale_assets", "regulatory_debit_balances")}, step, 2))
            parts = _sum(g(bs, "total_noncurrent_liabilities"), g(bs, "total_current_liabilities"))
            extra = {f: g(bs, f) for f in ("held_for_sale_liabilities", "regulatory_credit_balances")}
            liabilities = g(bs, "total_liabilities")
            if liabilities is not None and parts is not None:
                checks.append(_check_fit("BS: non-current + current liabilities = total liabilities",
                                         y, liabilities, parts, extra, step, 2))
            checks.append(_check_fit("BS: equity + liabilities = total equity and liabilities", y, tel,
                                     _sum(g(bs, "total_equity"), parts if liabilities is None else liabilities),
                                     extra, step, 3))
            if g(bs, "equity_owners") is not None and g(bs, "total_equity") is not None:
                checks.append(_check("BS: owners + non-controlling interests = total equity", y, g(bs, "total_equity"),
                                     g(bs, "equity_owners") + (g(bs, "non_controlling_interest") or 0.0), step, 2))

        if has(pl):
            ti, te, pbe = g(pl, "total_income"), g(pl, "total_expenses"), g(pl, "profit_before_exceptional")
            share = g(pl, "share_of_associates")
            regulatory = g(pl, "regulatory_movement")
            checks.append(_check_fit(
                "P&L: total income − total expenses = profit before exceptional items", y, pbe,
                _sum(ti, None if te is None else -te),
                {"share_of_associates": share, "regulatory_movement": regulatory}, step, 3))
            pbt = g(pl, "profit_before_tax")
            exc = g(pl, "exceptional_items") or 0.0
            checks.append(_check_fit(
                "P&L: profit before exceptional items + exceptional items = PBT", y, pbt,
                None if pbe is None else pbe + exc,
                {"share_of_associates": share, "regulatory_movement": regulatory}, step, 2))
            tax, pat = g(pl, "total_tax"), g(pl, "profit_after_tax")
            disc = g(pl, "profit_discontinued") or 0.0
            checks.append(_check_fit(
                "P&L: PBT − tax (+ discontinued) = profit for the year", y, pat,
                None if pbt is None or tax is None else pbt - tax + disc,
                {"share_of_associates": share, "regulatory_movement": regulatory}, step, 3))
            if g(pl, "pat_owners") is not None and pat is not None:
                checks.append(_check("P&L: owners + non-controlling interests = profit for the year", y, pat,
                                     g(pl, "pat_owners") + (g(pl, "pat_nci") or 0.0), step, 2))

        if has(cf):
            net = g(cf, "net_change_in_cash")
            total = _sum(g(cf, "cfo"), g(cf, "cfi"), g(cf, "cff"))
            adj = g(cf, "cash_adjustments") or 0.0
            opening, closing = g(cf, "opening_cash"), g(cf, "closing_cash")
            # The exchange-rate effect is counted once: after the net change, or inside it.
            inside = (adj != 0 and net is not None and total is not None
                      and abs(total + adj - net) < abs(total - net))
            checks.append(_check("CF: operating + investing + financing = net change in cash", y, net,
                                 None if total is None else total + (adj if inside else 0.0), step, 3,
                                 detail="net change includes other changes in cash" if inside else ""))
            checks.append(_check("CF: opening cash + net change (+ other changes) = closing cash", y, closing,
                                 None if opening is None or net is None
                                 else opening + net + (0.0 if inside else adj), step, 3))

        if has(pl) and has(cf):
            checks.append(_check("P&L ↔ CF: profit before tax", y, g(pl, "profit_before_tax"),
                                 g(cf, "cf_profit_before_tax"), step, 1))
        if has(bs) and has(cf):
            checks.append(_check("BS ↔ CF: cash and cash equivalents", y, g(bs, "cash_and_equivalents"),
                                 g(cf, "closing_cash"), step, 1, "warning",
                                 "may differ by bank overdrafts / cash credit shown in borrowings"))
        checks += financial_checks(pl, bs, y, step)
    return checks


def summary(checks: list[Check]) -> dict[str, int]:
    out = {"passed": 0, "failed": 0, "warnings": 0, "skipped": 0}
    for c in checks:
        if c.passed is None:
            out["skipped"] += 1
        elif c.passed:
            out["passed"] += 1
        elif c.severity == "warning":
            out["warnings"] += 1
        else:
            out["failed"] += 1
    return out


__all__ = ["Check", "Statement", "associates_position", "summary", "validate"]
