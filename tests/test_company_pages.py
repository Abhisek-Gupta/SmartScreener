"""The pages of one company: overview with the default value, financials, ratios, export. Needs PostgreSQL: scripts/dev_db.sh start."""

import csv
import io
from datetime import date

import pytest
from openpyxl import load_workbook

from tests.database import needs_database
from webapp.accounts.models import User
from webapp.analysis.models import AnnualResult, Assumption, Calculation, CompanySummary, PriceQuote, ValuationRun
from webapp.companies.models import Company
from webapp.filings.models import Correction, Filing, ValidationCheck

pytestmark = needs_database
DAY, NOW = date(2026, 12, 1), "2026-12-14T10:00Z"


def calculation(company, basis, main, revenue):
    calc = Calculation.objects.create(company=company, basis=basis, is_main=main, input_hash="in", rules_version="r", status="ok",
                                      first_year=2025, last_year=2026, calculated_at=NOW, warnings=["leased assets in some years only"])
    for year, growth in ((2025, None), (2026, 0.1)):
        AnnualResult.objects.create(calculation=calc, fiscal_year=year, is_latest=year == 2026, net_revenue=revenue * (1 + (growth or 0)),
                                    pat=-50.0 if year == 2025 else 120.0, roce=0.25, revenue_growth=growth, fcf=80.0, lease_liabilities=5.0,
                                    reported_profit_after_tax=130.0, shares_adjusted=year == 2026,
                                    figures={"revenue": {"value": revenue, "filing": 1, "flags": []},
                                             "other_expenses": {"value": 40.0, "filing": 1, "flags": ["derived", "excise_excluded"]},
                                             "eps_basic": {"value": 9.5, "filing": 1, "flags": []},
                                             "total_assets": {"value": 900.0, "filing": 1, "flags": []}})
    return calc


@pytest.fixture
def itc(client):
    client.force_login(User.objects.create_superuser("admin", password="x"))
    c = Company.objects.create(name="ITC Limited", nse_symbol="ITC", bse_code="500875", bse_id="ITC", isin="INE154A01025",
                               first_seen_on=DAY, last_seen_on=DAY)
    main = calculation(c, "consolidated", True, 1000.0)
    calculation(c, "standalone", False, 700.0)
    CompanySummary.objects.create(calculation=main, years_available=2, revenue_cagr_3y=0.08, negative_fcf_years_5y=3)
    PriceQuote.objects.create(company=c, exchange="nse", ticker="ITC.NS", price=305.5, as_of=DAY, source="test", fetched_at=NOW)
    ValuationRun.objects.create(company=c, calculation=main, kind="default", is_current=True, run_at=NOW, basis="consolidated", fiscal_year=2026,
                                status="weak", settings_hash="s", input_hash="old", code_version="c", price=305.5, price_date=DAY,
                                value_low=260.0, value_base=289.81, value_high=328.8, upside=-0.0513, implied_growth=0.15, market_cap_cr=382776.2, pe=18.5,
                                record={"notes": ["dividends since the year end are not subtracted"],
                                        "settings": {"risk_free": {"value": 0.07, "level": "all", "source": "RBI", "as_of": "2026-12-11"},
                                                     "beta": {"value": 1.0, "level": "default"}}})
    Correction.objects.create(company=c, basis="consolidated", field="revenue", fiscal_year=2026, value=1000.0, note="annual report p. 12")
    filing = Filing.objects.create(company=c, file="x/itc.xml", name="itc_2026.xml", status="imported", basis="consolidated", period_end=date(2026, 3, 31))
    ValidationCheck.objects.create(filing=filing, name="assets = liabilities", fiscal_year=2026, tolerance=1, severity="error", passed=False)
    return client


def test_overview_with_the_default_value(itc):
    page = itc.get("/c/ITC/").text
    for text in ("ITC Limited", "NSE ITC", "₹305.50", "₹289.81", "-5.1%", "Revenue CAGR 5 years", "leased assets in some years only",
                 "negative in 3 of the last 5 years", "The price implies 15.0% growth", "₹382,776 cr",
                 "<svg"):
        assert text in page, text
    assert "itc_2026.xml" not in page and "<h2>Actions</h2>" not in page and "<h2>Warnings</h2>" in page       # the filings are on the Financials tab
    assert "itc_2026.xml" in itc.get("/c/ITC/financials/").text
    assert "Default value" not in page        # the value is on the Valuation tab
    value = itc.get("/c/ITC/value/").text
    for text in ("Default value", "default for", "₹289.81", "weak", "₹382,776 cr", "dividends since the year end are not subtracted",
                 "risk_free", "RBI", "The figures changed since", "Make the default value again", "Dividend discount"):
        assert text in value, text
    assert ">beta<" not in value.split("The default value in full")[1].split("</details>")[0]   # only the settings that are not the defaults
    assert 'name="value-symbols" value="ITC"' in value
    ddm = itc.get("/c/ITC/value/ddm/").text
    assert "Not built yet" in ddm and "Default value" in ddm and itc.get("/c/ITC/value/nope/").status_code == 404
    assert itc.get("/c/500875/").status_code == itc.get("/c/itc/").status_code == 200    # BSE code and short name too
    assert itc.get("/c/NOPE/").status_code == 404


def test_financials_by_basis_with_marks(itc):
    page = itc.get("/c/ITC/financials/").text
    assert "Profit and loss" in page and "Balance sheet" in page and "Cash flow" not in page      # only statements with figures
    assert "1,000" in page and "corrected: annual report p. 12" in page and "excise duty taken out" in page
    assert "EPS (basic, ₹)" in page and "₹) (₹)" not in page
    standalone = itc.get("/c/ITC/financials/?basis=standalone").text
    assert "<strong>standalone</strong>" in standalone and "700" in standalone and "corrected" not in standalone
    assert "<strong>consolidated</strong>" in itc.get("/c/ITC/financials/?basis=nonsense").text


def test_ratios_with_leases_and_reported_figures_last(itc):
    page = itc.get("/c/ITC/ratios/").text
    order = [page.index(t) for t in ("Over several years", "Totals", "Growth", "Returns", "Leases", "Reported figures")]
    assert order == sorted(order) and "10.0%" in page and "25.0%" in page and "Revenue CAGR 3 years" in page
    assert "FY2026: share count adjusted for a split or bonus issue" in page and 'class="spark"' in page
    assert "Debt and liquidity" not in page                                       # groups without any value are left out


def test_export(itc):
    response = itc.get("/c/ITC/export/ratios.csv?basis=standalone")
    assert response["Content-Disposition"] == 'attachment; filename="ITC_standalone_ratios.csv"'
    rows = list(csv.reader(io.StringIO(response.content.decode())))
    assert rows[0] == ["Ratios", "name", "unit", "FY2025", "FY2026"]
    assert ["Revenue (net of excise)", "net_revenue", "₹ crore", "700.0", "770.0"] in rows
    book = load_workbook(io.BytesIO(itc.get("/c/ITC/export/financials.xlsx").content))
    values = [[c.value for c in row] for row in book.active.iter_rows()]
    assert ["Revenue from operations", "revenue", "₹ crore", 1000, 1000] in values
    assert itc.get("/c/ITC/export/secret.csv").status_code == 404


def test_a_company_without_figures(itc):
    Company.objects.create(name="Tata Motors Limited", nse_symbol="TMCV", bse_code="544569", first_seen_on=DAY, last_seen_on=DAY)
    assert "No filings yet" in itc.get("/c/TMCV/financials/").text and "No default value yet: it needs calculated figures first" in itc.get("/c/TMCV/value/").text
    assert "No calculated figures" in itc.get("/c/TMCV/ratios/").text
    assert itc.get("/c/TMCV/export/ratios.csv").status_code == 404
    assert 'href="/c/TMCV/"' in itc.get("/?n=tata").text                         # the list links to the page


def test_the_company_header_shows_the_industry_path(client, db):
    from webapp.companies.models import Company, Industry
    from webapp.accounts.models import User
    from datetime import date
    client.force_login(User.objects.create_superuser("admin", password="x"))
    macro = Industry.objects.create(name="Industrials", level=1)
    sector = Industry.objects.create(name="Capital Goods", level=2, parent=macro)
    c = Company.objects.create(name="ABB India", nse_symbol="ABB", industry=sector, first_seen_on=date(2026, 12, 1), last_seen_on=date(2026, 12, 1))
    assert "Industrials › Capital Goods" in client.get(f"/c/{c.nse_symbol}/").text


def test_dividend_yield_is_on_the_overview(itc):
    from datetime import timedelta

    from django.utils import timezone

    from webapp.companies.models import CorporateAction
    c = Company.objects.get(nse_symbol="ITC")
    assert "Dividend yield" not in itc.get("/c/ITC/").text                          # no dividend on record: nothing shown
    today = timezone.localdate()
    CorporateAction.objects.create(company=c, exchange="nse", kind="dividend", ex_date=today - timedelta(days=30), purpose="Final", amount=10.0)
    CorporateAction.objects.create(company=c, exchange="nse", kind="dividend", ex_date=today - timedelta(days=500), purpose="Old", amount=99.0)
    page = itc.get("/c/ITC/").text
    assert "Dividend yield" in page and "3.3%" in page and "₹10 a share with ex-dates in the last 365 days" in page      # 10 / 305.5


def test_peers_of_the_same_industry_are_compared(itc):
    from webapp.companies.models import Industry
    macro = Industry.objects.create(name="FMCG", level=1)
    sector = Industry.objects.create(name="Food", level=2, parent=macro)
    ind = Industry.objects.create(name="Tobacco", level=3, parent=sector)
    basic = Industry.objects.create(name="Cigarettes", level=4, parent=ind)
    mine = Company.objects.get(nse_symbol="ITC")
    mine.industry = basic
    mine.save()
    assert "Peers in" not in itc.get("/c/ITC/").text                                    # alone in its industry
    for i in range(4):
        other = Company.objects.create(name=f"Peer {i} Limited", nse_symbol=f"PEER{i}", bse_code=f"60000{i}", industry=basic,
                                       first_seen_on=DAY, last_seen_on=DAY)
        calculation(other, "consolidated", True, 500.0 + i)
    page = itc.get("/c/ITC/").text
    assert "Peers in Cigarettes" in page and "Peer 0 Limited" in page and "/c/PEER3/" in page and "Revenue, ₹ cr" in page


def test_a_bank_overview_shows_its_own_ratios_instead_of_roce_and_debt(itc):
    mine = Company.objects.get(nse_symbol="ITC")
    mine.company_type = "bank"
    mine.save()
    AnnualResult.objects.filter(calculation__company=mine, is_latest=True).update(net_interest_margin=0.031, gross_npa_ratio=0.012, cost_to_income=0.42)
    page = itc.get("/c/ITC/").text
    assert "Net interest margin" in page and "3.1%" in page and "Gross NPA" in page and "1.2%" in page and "Cost to income" in page
    assert "ROCE" not in page and "Debt to equity" not in page and "EV/EBITDA" not in page and "P/B" in page
    assert "DCF is not meaningful" in page                                       # until a value method for banks is added


def test_a_bank_is_compared_with_banks_on_bank_columns_and_its_ratios_come_first(itc):
    from webapp.companies.models import Industry
    ind = Industry.objects.create(name="Banks", level=1)
    mine = Company.objects.get(nse_symbol="ITC")
    mine.company_type, mine.industry = "bank", ind
    mine.save()
    for i, kind in enumerate(["bank", "bank", "bank", "bank", "nbfc"]):
        other = Company.objects.create(name=f"Other {i} Limited", nse_symbol=f"OTH{i}", bse_code=f"70000{i}", industry=ind, company_type=kind,
                                       first_seen_on=DAY, last_seen_on=DAY)
        calculation(other, "consolidated", True, 500.0 + i)
    AnnualResult.objects.filter(calculation__company=mine, is_latest=True).update(net_interest_margin=0.031, gross_npa_ratio=0.012)
    page = itc.get("/c/ITC/").text
    assert "Net interest margin" in page.split("Peers in")[1] and "Gross NPA" in page.split("Peers in")[1] and "ROCE" not in page.split("Peers in")[1]
    assert "/c/OTH0/" in page and "/c/OTH4/" not in page                       # banks only; the NBFC is not a peer
    assert "Gross NPA to advances" in page and "Free cash flow, ₹ crore" not in page
    ratios = itc.get("/c/ITC/ratios/").text
    assert ratios.index("Net interest income to average total assets") < ratios.index("Margins") if "Margins" in ratios else True


def test_a_banks_gross_npa_comes_from_the_standalone_figures_when_the_consolidated_state_none(itc):
    mine = Company.objects.get(nse_symbol="ITC")
    mine.company_type = "bank"
    mine.save()
    AnnualResult.objects.filter(calculation__company=mine, calculation__basis="standalone", is_latest=True).update(gross_npa_ratio=0.0115)
    page = itc.get("/c/ITC/").text
    assert "1.2%" in page or "1.1%" in page
    assert "standalone" in page.split("Gross NPA")[1][:120]


def test_the_display_rules_change_the_overview_at_once(itc):
    from datetime import timedelta

    from django.utils import timezone

    from webapp.companies.models import CorporateAction, Industry
    c = Company.objects.get(nse_symbol="ITC")
    today = timezone.localdate()
    CorporateAction.objects.create(company=c, exchange="nse", kind="dividend", ex_date=today - timedelta(days=30), purpose="Final", amount=10.0)
    CorporateAction.objects.create(company=c, exchange="nse", kind="dividend", ex_date=today - timedelta(days=500), purpose="Old", amount=20.0)
    assert "₹10 a share" in itc.get("/c/ITC/").text
    Assumption.objects.create(company=None, setting="dividend_yield_days", value="600")
    assert "₹30 a share with ex-dates in the last 600 days" in itc.get("/c/ITC/").text
    ind = Industry.objects.create(name="Tobacco", level=1)
    c.industry = ind
    c.save()
    for i in range(6):
        calculation(Company.objects.create(name=f"Peer {i} Limited", nse_symbol=f"PEER{i}", bse_code=f"60000{i}", industry=ind,
                                           first_seen_on=DAY, last_seen_on=DAY), "consolidated", True, 500.0 + i)
    assert "/c/PEER5/" in itc.get("/c/ITC/").text and "The 6 largest" in itc.get("/c/ITC/").text
    Assumption.objects.create(company=None, setting="peers_shown", value="2")
    assert "The 2 largest" in itc.get("/c/ITC/").text
    Assumption.objects.filter(setting="negative_fcf_years").delete()
    assert "Free cash flow was negative in 3 of the last 5 years" in itc.get("/c/ITC/").text
    Assumption.objects.create(company=None, setting="negative_fcf_years", value="4")
    assert "Free cash flow was negative" not in itc.get("/c/ITC/").text


def test_a_company_page_says_when_its_figures_were_made_with_other_rules(itc):
    assert "differ from the defaults" not in itc.get("/c/ITC/ratios/").text
    Assumption.objects.create(company=None, setting="lease_rate", value="12%")
    Assumption.objects.create(company=None, setting="peers_shown", value="5")               # a page rule changes no stored figure
    page = itc.get("/c/ITC/ratios/").text
    assert "calculation rules that differ from the defaults: lease_rate = 12%" in page and "peers_shown" not in page
