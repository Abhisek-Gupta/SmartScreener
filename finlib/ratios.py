"""Ratios and metrics from a canonical financial time series.

Input: a DataFrame indexed by fiscal year (int, ascending; 2026 = FY ending 31 Mar 2026)
with columns named after ``finlib.taxonomy`` fields, values in ₹ crore, signs as reported.
Missing columns are fine — dependent ratios come out as NaN.

Definitions (decision #4): EBITDA is *operating* EBITDA =
profit before exceptional items and tax + finance costs + depreciation − other income.
Return ratios use the average of opening and closing balances when the prior year exists.
ROCE pairs all income with all capital; operating ROCE pairs operating profit with the capital
used in operations, so leases count there as capital (decision #27, A1), though never as debt.

Profit is always profit from *continuing* operations (rule D9, decision #22): margins, growth,
returns, EPS, P/E and payout never use reported profit. Reported figures are a separate output,
:func:`reported_figures`. Leases are never part of debt (decision #3).

Years are matched by fiscal year, not by row, so a missing year gives no growth rather than a
wrong one. ``originals`` and ``breaks`` come from :mod:`finlib.timeseries` (rule D10): growth into
a restated year uses the figures first filed for it.

Per-share figures of all years are on the share basis of the latest EPS (rule D11,
:mod:`finlib.shares`), so a split or bonus issue is not a fall. Reported EPS stays as filed.
"""

from __future__ import annotations

from collections.abc import Collection, Mapping
from typing import Literal

import numpy as np
import pandas as pd

from finlib.shares import ShareBasis, eps_multiplier, share_basis
from finlib.taxonomy import Statement
from finlib.rules import rule

# Below the share of revenue min_cogs_share (a rule, finlib/rules.py), material costs say nothing about a business (services,
# towers): gross margin and the days based on cost of goods sold are then missing.
# Rule V1: what borrowings at the rate ratio_cost_of_debt do not explain of the interest paid is interest on leases, up to
# lease_rate of the lease liabilities if the filing does not tag lease interest (rules, finlib/rules.py).
RevenueBasis = Literal["net", "gross"]
Breaks = Collection[tuple[Statement, int]]

# Statement behind each growth metric, to find the breaks that affect it.
_GROWTH = {"revenue": Statement.PL, "ebitda": Statement.PL, "pat": Statement.PL, "eps": Statement.PL,
           "cfo": Statement.CF, "fcf": Statement.CF}


def _col(fin: pd.DataFrame, name: str) -> pd.Series:
    if name in fin.columns:
        return fin[name].astype(float)
    return pd.Series(np.nan, index=fin.index, dtype=float)


def _sum(*parts: pd.Series) -> pd.Series:
    """Row-wise sum treating NaN as 0, but NaN if every part is NaN."""
    df = pd.concat(parts, axis=1)
    return df.sum(axis=1, min_count=1)


def _div(a: pd.Series, b: pd.Series) -> pd.Series:
    """NaN unless ``b`` is positive: over a negative figure a loss would look like a return, and debt like none."""
    b = b.where(b > 0)
    return a / b


def _prior(s: pd.Series) -> pd.Series:
    """Value of the fiscal year before, NaN if that year is missing."""
    return pd.Series(s.reindex(s.index - 1).to_numpy(), index=s.index, dtype=float)


def _avg(s: pd.Series) -> pd.Series:
    """Average of opening (prior year) and closing balance; closing if no prior, or if the rule average_balances says year_end."""
    if rule("average_balances") == "year_end":
        return s
    return ((s + _prior(s)) / 2).fillna(s)


def revenue_basis(*frames: pd.DataFrame) -> RevenueBasis:
    """One basis for all years given (rule D6): net of excise only if excise is known for all."""
    known = [f.loc[f["revenue"].notna(), "excise_duty"].notna() if "excise_duty" in f.columns
             else pd.Series(False, index=f.index)
             for f in frames if len(f) and "revenue" in f.columns and f["revenue"].notna().any()]
    return "net" if known and all(k.all() for k in known) else "gross"


def _discontinued(fin: pd.DataFrame) -> pd.Series:
    """Profit of discontinued operations. If not stated, 0 only if PBT − tax explains the profit."""
    c = lambda n: _col(fin, n)  # noqa: E731
    stated, pat = c("profit_discontinued"), c("profit_after_tax")
    base = c("profit_before_tax") - c("total_tax")
    inputs = pd.concat([pat, base], axis=1)
    step = pd.Series(np.where((inputs % 1 == 0).all(axis=1), 1.0, 0.01), index=fin.index)
    tol = np.maximum(2 * step, 0.001 * pat.abs())
    share, reg = c("share_of_associates").fillna(0), c("regulatory_movement").fillna(0)
    explained = pd.Series(False, index=fin.index)
    for extra in (0 * share, share, reg, share + reg):
        explained |= (base + extra - pat).abs() <= tol
    return stated.where(stated.notna(), pd.Series(0.0, index=fin.index).where(explained))


def _continuing(fin: pd.DataFrame) -> pd.DataFrame:
    """Profit and basic EPS from continuing operations (rule D9)."""
    c = lambda n: _col(fin, n)  # noqa: E731
    disc = _discontinued(fin)
    pat = c("profit_after_tax") - disc
    owners_reported = c("pat_owners").fillna(c("profit_after_tax"))
    # Files fill untagged EPS lines with 0, which is not an EPS.
    total, cont = (c(n).where(lambda s: s != 0) for n in ("eps_basic", "eps_basic_continuing"))

    owners = owners_reported - disc
    by_eps = owners_reported * cont / total
    rounding = (0.005 / total.abs() + 0.005 / cont.abs()) * by_eps.abs()
    tol = np.maximum(0.01 * by_eps.abs(), rounding)
    differs = (disc != 0) & disc.notna() & ((owners - by_eps).abs() > tol)
    # The owners have between none and all of the discontinued profit. An EPS that says otherwise contradicts the profit.
    low, high = np.minimum(owners_reported, owners), np.maximum(owners_reported, owners)
    impossible = differs & ((by_eps < low - tol) | (by_eps > high + tol))
    differs &= ~impossible
    # Equal EPS puts all of the discontinued profit on outside shareholders: possible, so it only gets a warning.
    same = differs & (cont == total)
    owners = by_eps.where(differs, owners)

    share = owners / owners_reported.where(owners_reported != 0)      # a part of the whole, also of a loss
    eps = cont.fillna(total * share).where(disc != 0, total.fillna(cont)).where(disc.notna(), cont)
    return pd.DataFrame({"pat": pat, "pat_owners": owners, "eps": eps,
                         "owners_assumed": c("pat_owners").isna() & pat.notna()
                         & (c("non_controlling_interest").fillna(0) != 0),
                         "has_discontinued": disc.fillna(0) != 0, "owners_from_eps": differs, "eps_contradicts": impossible,
                         "eps_same": same})


def reported_figures(fin: pd.DataFrame) -> pd.DataFrame:
    """Profit and EPS as reported. For display only, in their own section; never an input."""
    fin = fin.sort_index()
    names = ("profit_after_tax", "pat_owners", "profit_discontinued", "eps_basic", "eps_diluted")
    return pd.DataFrame({f"reported_{n}" if n != "profit_discontinued" else n: _col(fin, n) for n in names})


def lease_cost(fin: pd.DataFrame, total_debt: pd.Series, lease_liabilities: pd.Series,
               cost_of_debt: float | None = None) -> pd.DataFrame:
    """Cash paid for leases in a year (rule V1): the payments, and lease interest filed as interest paid.

    The cost is missing if there are leases but no payments are tagged, because 0 would be wrong.
    """
    c = lambda n: _col(fin, n)  # noqa: E731
    paid = c("lease_payments").abs()
    tagged = c("lease_interest").where(lambda s: s > 0)
    limit = tagged.fillna(rule("lease_rate") * _avg(lease_liabilities))
    cost_of_debt = rule("ratio_cost_of_debt") if cost_of_debt is None else cost_of_debt
    excess = c("interest_paid").abs() - cost_of_debt * _avg(total_debt)
    inside = excess.clip(lower=0).where(excess < limit, limit).where(excess.notna() & limit.notna(), 0.0)
    # Either half shows that there are leases, although the total is missing if only one is found.
    halves = _sum(c("lease_liabilities_noncurrent"), c("lease_liabilities_current"))
    has_leases = (lease_liabilities > 0) | (halves > 0) | tagged.notna()
    untagged = has_leases & ~(paid > 0)
    total = (paid.fillna(0) + inside).where(~untagged).where(c("cfo").notna())
    return pd.DataFrame({"lease_interest_in_interest_paid": inside, "lease_cost": total})


def borrowing_interest(fin: pd.DataFrame, lease_liabilities: pd.Series) -> pd.Series:
    """Finance costs without lease interest (rule V2). Its tax saving is in the cash flow and in the WACC.

    Lease interest is the tagged amount, else an estimate from the lease liabilities. If neither is
    known, finance costs may be mostly lease interest, so no more than the interest paid is used.
    """
    c = lambda n: _col(fin, n)  # noqa: E731
    on_leases = c("lease_interest").where(lambda s: s > 0).fillna(rule("lease_rate") * _avg(lease_liabilities))
    costs = (c("finance_costs") - on_leases.fillna(0)).clip(lower=0)
    paid = c("interest_paid").abs()
    return costs.where(on_leases.notna() | paid.isna(), np.minimum(costs, paid))


def derive(fin: pd.DataFrame, basis: RevenueBasis | None = None, cost_of_debt: float | None = None) -> pd.DataFrame:
    """Intermediate metrics used by the ratio calculations.

    ``net_revenue`` is net of excise if excise is known for every year, else gross for every year;
    ``.attrs["revenue_basis"]`` says which.
    """
    fin = fin.sort_index()
    c = lambda n: _col(fin, n)  # noqa: E731

    basis = basis or revenue_basis(fin)
    revenue = c("revenue")
    net_revenue = revenue - c("excise_duty") if basis == "net" else revenue
    pbe = c("profit_before_exceptional").fillna(c("profit_before_tax"))
    ebitda = pbe + c("finance_costs").fillna(0) + c("depreciation").fillna(0) - c("other_income").fillna(0)
    ebit = ebitda - c("depreciation").fillna(0)

    # Missing unless both halves are known: the import fills in 0 where the filing proves it (D12, A8).
    total_debt = c("borrowings_noncurrent") + c("borrowings_current")
    cash_like = _sum(c("cash_and_equivalents"), c("other_bank_balances"), c("investments_current")).fillna(0)
    has_sheet = _col(fin, "total_assets").notna() | _col(fin, "total_equity").notna()
    # Associates are inside non-current investments or on a line of their own.
    investments = pd.concat([c("investments_noncurrent"), c("equity_accounted_investments")], axis=1).max(axis=1).fillna(0)
    total_debt, cash_like, investments = (v.where(has_sheet) for v in (total_debt, cash_like, investments))

    equity = c("total_equity")
    equity_owners = c("equity_owners").fillna(equity)
    profit = _continuing(fin)

    cogs = _sum(c("cost_of_materials"), c("purchases_stock_in_trade"), c("change_in_inventories"))
    capex = c("capex").abs()
    # Missing unless both parts are known: one part alone would understate it.
    leases = c("lease_liabilities_noncurrent") + c("lease_liabilities_current")
    # Cautious if the debt is not known: no interest paid is put down to it, so more of it counts as a lease cost.
    lease = lease_cost(fin, total_debt.fillna(0).where(has_sheet), leases, cost_of_debt)
    capital_employed = equity + total_debt
    # Rule V2: income of cash and investments, and the cost of debt, are not part of operations.
    # V2: only real flows are moved. With the other sign the filer has already taken the item out of operations
    # (finance costs added back, income deducted), and the total contains nothing of it.
    cfo_operating = (c("cfo") + (-c("interest_paid_operating")).clip(lower=0).fillna(0)
                     - c("interest_received_operating").clip(lower=0).fillna(0)
                     - c("dividends_received_operating").clip(lower=0).fillna(0))

    d = pd.DataFrame({
        "revenue": revenue,
        "net_revenue": net_revenue,
        "cogs": cogs,
        "gross_profit": net_revenue - cogs,
        "ebitda": ebitda,
        "ebit": ebit,
        "ebit_with_other_income": ebit + c("other_income").fillna(0),
        "pat": profit["pat"],
        "pat_owners": profit["pat_owners"],
        "eps": profit["eps"],
        "equity": equity,
        "equity_owners": equity_owners,
        "total_debt": total_debt,
        "lease_liabilities": leases,
        "cash_like": cash_like,
        "investments": investments,
        "net_debt": total_debt - cash_like,
        "capital_employed": capital_employed,
        "operating_capital": capital_employed + leases - cash_like - investments,
        "cfo": c("cfo"),
        "capex": capex,
        "fcf": c("cfo") - capex,
        "cfo_operating": cfo_operating,
        "lease_cost": lease["lease_cost"],
        "borrowing_interest": borrowing_interest(fin, leases),
        "fcf_before_leases": cfo_operating - capex,
        "fcf_after_leases": cfo_operating - capex - lease["lease_cost"],
        "ebitda_after_leases": ebitda - lease["lease_cost"],
        "dividends_paid": c("dividends_paid").abs(),
        "has_discontinued": profit["has_discontinued"],
        "owners_from_eps": profit["owners_from_eps"],
        "eps_contradicts": profit["eps_contradicts"],
        "eps_same": profit["eps_same"],
        "owners_assumed": profit["owners_assumed"],
    })
    d.attrs["revenue_basis"] = basis
    return d


def _growth_series(d: pd.DataFrame) -> dict[str, pd.Series]:
    return {"revenue": d["net_revenue"]} | {n: d[n].astype(float) for n in _GROWTH if n != "revenue"}


def _first_filed(d: pd.DataFrame, originals: pd.DataFrame | None, basis: RevenueBasis,
                 shares: ShareBasis, face_value: float | None = None) -> pd.DataFrame:
    """``d`` with restated years replaced by the figures first filed for them."""
    if originals is None or originals.empty:
        return d
    first = derive(originals, basis)
    first["eps"] *= eps_multiplier(originals, shares, face_value)
    out = d.copy()
    years = out.index.intersection(first.index)
    out.loc[years] = first.loc[years, out.columns]
    return out


def compute_ratios(
    fin: pd.DataFrame,
    shares_cr: float | pd.Series | None = None,
    face_value: float | None = None,
    originals: pd.DataFrame | None = None,
    breaks: Breaks = (),
    actions: Mapping[int, float] | None = None,
) -> pd.DataFrame:
    """Year-by-year ratios.

    Shares are paid-up capital ÷ face value as filed, adjusted for splits and bonus issues.
    ``face_value`` is used if the filings give none; ``shares_cr`` (crore, on the latest basis)
    replaces the count. ``actions``: fiscal year → shares after ÷ before, for splits and bonus
    issues that the user states.

    A ratio is missing unless its denominator is positive.

    Five columns are marks, not ratios: ``shares_adjusted`` (this year's per-share figures were
    converted for a later split or bonus, or left out because it is unclear), ``growth_break`` (growth into this year compares figures
    that may be on a different footing), ``cash_includes_discontinued``, ``owners_from_eps``, and
    ``owners_assumed`` (the filing has outside shareholders but no split of profit, so all of the
    profit is taken as the owners').
    """
    fin = fin.sort_index()
    basis = revenue_basis(*(f for f in (fin, originals) if f is not None))
    d = derive(fin, basis)
    c = lambda n: _col(fin, n)  # noqa: E731

    per_share = share_basis(fin, actions, face_value)
    shares = per_share.adjusted_shares if shares_cr is None else pd.Series(shares_cr, index=fin.index, dtype=float)
    d["eps"] = d["eps"] * eps_multiplier(fin, per_share, face_value)
    d["eps"] = d["eps"].fillna(_div(d["pat_owners"], shares))

    rev = d["net_revenue"]
    r = pd.DataFrame(index=fin.index)

    # Growth (YoY), like for like; undefined from a base that is not positive
    now, before = _growth_series(_first_filed(d, originals, basis, per_share, face_value)), _growth_series(d)
    growth = {n: now[n] / _prior(before[n]).where(lambda s: s > 0) - 1 for n in _GROWTH}
    for n in ("revenue", "ebitda", "pat"):
        r[f"{n}_growth"] = growth[n]

    # Margins
    cogs = d["cogs"].where(d["cogs"] >= rule("min_cogs_share") * rev)
    r["gross_margin"] = _div(d["gross_profit"], rev).where(cogs.notna())
    r["ebitda_margin"] = _div(d["ebitda"], rev)
    r["ebit_margin"] = _div(d["ebit"], rev)
    r["pat_margin"] = _div(d["pat"], rev)

    # Returns
    r["roe"] = _div(d["pat_owners"], _avg(d["equity_owners"]))
    r["roce"] = _div(d["ebit_with_other_income"], _avg(d["capital_employed"]))
    # Missing if the leases are not known, or if no capital is left to earn a return on.
    r["operating_roce"] = _div(d["ebit"], _avg(d["operating_capital"]))
    r["roa"] = _div(d["pat"], _avg(c("total_assets")))

    # Leverage
    r["debt_to_equity"] = _div(d["total_debt"], d["equity"])
    r["net_debt_to_ebitda"] = _div(d["net_debt"], d["ebitda"])
    r["interest_coverage"] = _div(d["ebit"], c("finance_costs"))

    # Liquidity
    r["current_ratio"] = _div(c("total_current_assets"), c("total_current_liabilities"))
    r["quick_ratio"] = _div(c("total_current_assets") - c("inventories").fillna(0),
                            c("total_current_liabilities"))

    # Efficiency
    r["asset_turnover"] = _div(rev, _avg(c("total_assets")))
    r["receivable_days"] = _div(c("trade_receivables"), rev) * rule("days_in_year")
    r["inventory_days"] = _div(c("inventories"), cogs) * rule("days_in_year")
    r["payable_days"] = _div(c("trade_payables"), cogs) * rule("days_in_year")
    r["cash_conversion_cycle"] = r["receivable_days"] + r["inventory_days"] - r["payable_days"]

    # Cash quality
    r["cfo_to_pat"] = _div(d["cfo"], d["pat"])
    r["fcf"] = d["fcf"]
    r["fcf_margin"] = _div(d["fcf"], rev)
    r["capex_to_sales"] = _div(d["capex"], rev)
    r["capex_to_depreciation"] = _div(d["capex"], c("depreciation"))

    # Per share (₹)
    r["shares_cr"] = shares
    r["eps"] = d["eps"]
    r["eps_growth"] = growth["eps"]
    r["bvps"] = _div(d["equity_owners"], shares)
    r["dps"] = _div(d["dividends_paid"], shares)
    r["payout_ratio"] = _div(d["dividends_paid"], d["pat_owners"])

    # Leases, shown on their own and never added to debt
    r["lease_liabilities"] = d["lease_liabilities"]
    r["lease_to_equity"] = _div(d["lease_liabilities"], d["equity"])
    r["lease_cost"] = d["lease_cost"]
    r["fcf_after_leases"] = d["fcf_after_leases"]
    r["fcf_after_leases_margin"] = _div(d["fcf_after_leases"], rev)

    broken = {y for _, y in breaks if y - 1 in fin.index}
    r["shares_adjusted"] = per_share.later != 1.0
    r["growth_break"] = [y in broken for y in fin.index]
    r["cash_includes_discontinued"] = d["has_discontinued"] & d["cfo"].notna()
    r["owners_from_eps"] = d["owners_from_eps"]
    r["owners_assumed"] = d["owners_assumed"]

    r.index.name = "fiscal_year"
    r.attrs["revenue_basis"] = basis
    r.attrs["share_notes"] = [
        f"FY{y}: the filed EPS (total ₹{c('eps_basic')[y]:,.10g}, continuing ₹{c('eps_basic_continuing')[y]:,.10g}) contradicts the "
        f"filed profit. The owners' profit is taken as filed less the discontinued part (₹{d.loc[y, 'pat_owners']:,.2f} crore): "
        "check the filing, and correct it if needed"
        for y in fin.index[d["eps_contradicts"]]] + [
        f"FY{y}: the filed EPS of continuing operations equals the total (₹{c('eps_basic')[y]:,.10g}) although a part is discontinued. "
        "It is used as filed, so the owners' profit includes the discontinued part: check the filing, and correct it if needed"
        for y in fin.index[d["eps_same"]]] + per_share.notes
    return r


def growth_summary(
    fin: pd.DataFrame,
    periods: tuple[int, ...] = (3, 5),
    originals: pd.DataFrame | None = None,
    breaks: Breaks = (),
    actions: Mapping[int, float] | None = None,
    face_value: float | None = None,
) -> pd.DataFrame:
    """CAGR of key lines over the N fiscal years to the latest one.

    NaN if either end is missing or not positive. A restated year inside the period is linked: the
    part before it is compared with the figures first filed, the part after it with the restated
    ones. ``{n}y_note`` says so, and also marks breaks and revenue that could not be taken net of
    excise. ``face_value`` is used if the filings give none, as in :func:`compute_ratios`.
    """
    fin = fin.sort_index()
    shares = share_basis(fin, actions, face_value)
    out = pd.DataFrame(index=list(_GROWTH))
    for n in periods:
        cagr, note = f"{n}y_cagr", f"{n}y_note"
        out[cagr], out[note] = np.nan, ""
        last = fin.index.max() if len(fin) else None
        if last is None or last - n not in fin.index:
            continue
        window = fin.loc[last - n:last]
        first = None if originals is None else originals.loc[(originals.index > last - n) & (originals.index <= last)]
        basis = revenue_basis(*(f for f in (window, first) if f is not None))
        d = derive(window, basis)
        d["eps"] *= eps_multiplier(window, shares, face_value)
        final, filed = _growth_series(d), _growth_series(_first_filed(d, first, basis, shares, face_value))
        for name, statement in _GROWTH.items():
            start, end = final[name].loc[last - n], final[name].loc[last]
            notes, link = [], 1.0
            for y in window.index[1:]:
                a, b = filed[name].loc[y], final[name].loc[y]
                if first is not None and y in first.index and not np.isclose(a, b, rtol=1e-4, equal_nan=True):
                    link = link * b / a if a > 0 and b > 0 else np.nan
                    notes.append(f"FY{y} restated, linked")
                if (statement, y) in breaks:
                    notes.append(f"break at FY{y}")
            if start > 0 and end > 0 and link > 0:
                out.loc[name, cagr] = (end / (start * link)) ** (1 / n) - 1
            if name == "revenue" and basis == "gross" and _col(window, "excise_duty").gt(0).any():
                notes.append("gross of excise")
            out.loc[name, note] = "; ".join(notes)
    return out


AVERAGED = ("roe", "roce", "ebitda_margin", "fcf_after_leases_margin")


def long_term(ratios: pd.DataFrame, pat: pd.Series, periods: tuple[int, ...] = (3, 5)) -> dict[str, float]:
    """Averages up to the latest year, and how many of the last five years had a loss or a negative free cash flow.

    Missing unless every year of the period has the figure: an average of the years that happen to be known would mislead.
    """
    out = {}
    last = ratios.index.max() if len(ratios) else 0
    for n in periods:
        years = ratios.reindex(range(last - n + 1, last + 1))
        out |= {f"{name}_avg_{n}y": float(years[name].mean(skipna=False)) for name in AVERAGED}
    five = range(last - 4, last + 1)
    for name, series in (("negative_fcf_years_5y", ratios["fcf"]), ("loss_years_5y", pat)):
        values = series.reindex(five)
        out[name] = float((values < 0).sum()) if values.notna().all() else np.nan
    return out


def valuation_multiples(fin: pd.DataFrame, market_cap_cr: float, enterprise_value_cr: float,
                        cost_of_debt: float | None = None) -> dict[str, float]:
    """Market multiples against the latest fiscal year.

    The enterprise value comes from the DCF's own bridge (``Case.enterprise_value_at``), so that
    both mean the same business. Free cash flow is before interest and belongs to lenders too, so
    its yield is on the enterprise value. EBITDA is before lease costs, which flatters companies
    that lease a lot, so ``ev_ebitda_after_leases`` stands beside it.
    """
    d = derive(fin, cost_of_debt=cost_of_debt).iloc[-1]
    ev = enterprise_value_cr if enterprise_value_cr > 0 else float("nan")          # a multiple of less than nothing says nothing
    safe = lambda a, b: float(a / b) if np.isfinite(b) and b > 0 else float("nan")  # noqa: E731
    return {
        "market_cap": float(market_cap_cr),
        "enterprise_value": float(enterprise_value_cr),
        "pe": safe(market_cap_cr, d["pat_owners"]),
        "pb": safe(market_cap_cr, d["equity_owners"]),
        "ps": safe(market_cap_cr, d["net_revenue"]),
        "ev_ebitda": safe(ev, d["ebitda"]),
        "ev_ebitda_after_leases": safe(ev, d["ebitda_after_leases"]),
        "fcf_yield": safe(d["fcf_after_leases"], ev),
    }
