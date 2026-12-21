"""Dividend yield and the peers of a company (its overview): same industry, with figures side by side.

The yield is the dividends with an ex-date in the last 12 months (the exchanges' corporate-action files) over the latest stored
price. It is shown only for a company with any dividend on record; a company that paid none in the year shows 0%.
"""

from __future__ import annotations

from datetime import date, timedelta

from django.db.models import Sum

from finlib.rules import rule
from webapp.analysis import screen
from webapp.analysis.rules import apply as apply_rules
from webapp.analysis.columns import fmt
from webapp.analysis.models import PriceQuote
from webapp.companies.models import Company, CorporateAction

PEER_COLUMNS = ["net_revenue", "pat", "pe", "pb", "roe", "roce", "debt_to_equity", "revenue_cagr_5y"]
# A financial company is compared with its own type and on its own ratios (ROCE, debt and EBITDA mean nothing for it).
TYPE_PEER_COLUMNS = {
    "bank": ["net_revenue", "pat", "pe", "pb", "roe", "net_interest_margin", "cost_to_income", "gross_npa_ratio", "cet1_ratio"],
    "nbfc": ["net_revenue", "pat", "pe", "pb", "roe", "net_interest_margin", "cost_to_income", "credit_cost", "debt_to_equity"],
    "insurer": ["net_revenue", "pat", "pe", "pb", "roe", "net_retention", "insurance_expense_ratio", "combined_ratio", "solvency_ratio"],
}
SHORT = {"yahoo_market_cap_cr": "Market value, ₹ cr", "net_revenue": "Revenue, ₹ cr", "pat": "Profit, ₹ cr", "pe": "P/E", "pb": "P/B", "roe": "ROE",
         "roce": "ROCE", "debt_to_equity": "Debt / equity", "revenue_cagr_5y": "Revenue CAGR 5y", "net_interest_margin": "Net interest margin",
         "cost_to_income": "Cost to income", "gross_npa_ratio": "Gross NPA", "cet1_ratio": "CET1", "credit_cost": "Credit cost",
         "net_retention": "Net retention", "insurance_expense_ratio": "Expense ratio", "combined_ratio": "Combined ratio",
         "solvency_ratio": "Solvency ratio"}
# Peers shown, the smallest group and the days of dividends are the rules peers_shown, peers_least and dividend_yield_days (Settings page).


def dividend_yields(ids: list[int], today: date | None = None) -> dict[int, tuple[float, float]]:
    """``{company id: (yield as a fraction, ₹ per share paid in the last 12 months)}`` for those with a dividend on record and a price."""
    apply_rules()
    today = today or date.today()
    recorded = set(CorporateAction.objects.filter(company__in=ids, kind="dividend", amount__isnull=False).values_list("company", flat=True).distinct())
    paid = dict(CorporateAction.objects.filter(company__in=recorded, kind="dividend", amount__isnull=False, ex_date__gt=today - timedelta(days=rule("dividend_yield_days")),
                                               ex_date__lte=today).values_list("company").annotate(s=Sum("amount")))
    prices = dict(PriceQuote.objects.filter(company__in=recorded).values_list("company", "price"))
    return {i: ((paid.get(i) or 0) / prices[i], paid.get(i) or 0) for i in recorded if prices.get(i)}


def _group(company: Company) -> tuple[str, list[int]]:
    """The companies of the same basic industry, or of the industry or sector above it when that is too small."""
    node, path = company.industry, []
    if node is None:
        return "", []
    path = node.path()                                              # sector → … → basic industry
    for level in range(len(path), 0, -1):
        n = path[level - 1]
        found = screen.base("main").filter(company__industry__in=_below(n)).exclude(company=company)
        if company.company_type in TYPE_PEER_COLUMNS:
            found = found.filter(company__company_type=company.company_type)
        ids = [i for i in found
               .order_by(*screen.sort_key(screen.DEFAULT_SORT)).values_list("company_id", flat=True)]
        if len(ids) >= rule("peers_least") or level == 1:
            return n.name, ids
    return "", []


def _below(node) -> list:
    out, todo = [], [node]
    while todo:
        n = todo.pop()
        out.append(n)
        todo += list(n.children.all())
    return out


def peers(company: Company) -> dict | None:
    """The table of the company among its peers, or None: no industry, or no peer with figures."""
    apply_rules()
    name, ids = _group(company)
    if not ids:
        return None
    ids = ids[:rule("peers_shown")]
    shown = Company.objects.filter(pk__in=[*ids, company.pk])
    columns = TYPE_PEER_COLUMNS.get(company.company_type, PEER_COLUMNS)
    result = screen.table(shown, columns, screen.DEFAULT_SORT)
    yields = dividend_yields([r["company_id"] for r in result.rows])
    wanted = [*columns, "yahoo_market_cap_cr"]
    keep = [i for i, c in enumerate(result.columns) if c.name in wanted]                 # not the fixed price, value and status columns
    keep.sort(key=lambda i: wanted.index(result.columns[i].name) if result.columns[i].name != "yahoo_market_cap_cr" else -1)
    heads = [(SHORT.get(result.columns[i].name, result.columns[i].label), result.columns[i].label) for i in keep]
    for r in result.rows:
        r["cells"] = [fmt(r["values"][i], result.columns[i].unit) for i in keep]
        y = yields.get(r["company_id"])
        r["dividend_yield"] = fmt(y[0], "%") if y else ""
        r["me"] = r["company_id"] == company.pk
    return {"group": name, "result": result, "heads": heads, "count": len(ids), "dividend_days": rule("dividend_yield_days")}
