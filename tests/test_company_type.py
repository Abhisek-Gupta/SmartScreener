"""F1: the type of a financial company is learned from its filings, and its figures are shown with a warning.
Needs PostgreSQL: scripts/dev_db.sh start."""

import io
from datetime import date

import pytest
from django.core.management import call_command

from tests.database import needs_database
from tests.test_xbrl_map import annual, results
from tests.xbrl_builder import RES, Instance
from webapp.accounts.models import User
from webapp.analysis import services as analysis
from webapp.companies.lists import load_lists
from webapp.companies.models import Company
from webapp.filings import services
from webapp.filings.models import Filing

pytestmark = needs_database
DAY = date(2026, 12, 1)
WARNING = "the DCF is not meaningful for it yet"


@pytest.fixture
def company():
    return Company.objects.create(name="Acme Finance Limited", nse_symbol="ACMEFIN", bse_code="500900", bse_id="ACMEFIN",
                                  first_seen_on=DAY, last_seen_on=DAY)


def nbfc(x, interest=0):
    """The markers of the NBFC template; it has them even where their value is zero."""
    x.text("ScripCode", "D", "500900").crore("D", FeesAndCommissionIncome=0, ImpairmentOnFinancialInstruments=0)
    return x.crore("D", InterestEarned=interest)


def bank():
    x = Instance(RES, "banking_entry_point_2020-03-31.xsd").context("D", "2024-04-01", "2025-03-31")
    x.text("ScripCode", "D", "500900").text("NatureOfReportStandaloneConsolidated", "D", "Standalone")
    x.text("DateOfEndOfFinancialYear", "D", "2025-03-31").text("DateOfEndOfReportingPeriod", "D", "2025-03-31")
    return x.crore("D", InterestEarned=90, InterestExpended=50, OperatingProfitBeforeProvisionAndContingencies=20)


def import_files(tmp_path, *built):
    for n, x in enumerate(built):
        (tmp_path / f"{n}.xml").write_bytes(x.xml())
    return services.import_folder(tmp_path)


def type_of(company):
    company.refresh_from_db()
    return company.company_type


def test_imported_figures_of_an_nbfc_are_shown_with_the_warning(client, tmp_path, company):
    run, _ = import_files(tmp_path, nbfc(annual()))
    assert (run.done, type_of(company)) == (1, "nbfc")
    analysis.calculate_all()
    client.force_login(User.objects.create_superuser("admin", password="x"))
    for page in ("", "financials/", "ratios/", f"filing/{Filing.objects.get().pk}/"):
        assert WARNING in client.get(f"/c/ACMEFIN/{page}").text, page
    for what in ("financials", "ratios"):
        assert WARNING in client.get(f"/c/ACMEFIN/export/{what}.csv").content.decode(), what
    assert "NBFC: DCF not meaningful yet" in client.get("/?n=acme").text


def test_refused_bank_is_linked_flagged_and_explained(client, tmp_path, company):
    run, _ = import_files(tmp_path, bank())
    f = Filing.objects.get()
    assert (f.status, f.company, f.basis, f.period_end) == ("refused", company, "standalone", date(2025, 3, 31))
    assert not f.statements.exists() and run.failed == 1 and run.items.get().company == company
    assert type_of(company) == "bank"
    assert analysis.calculate_all().failed == 0
    client.force_login(User.objects.create_superuser("admin", password="x"))
    page = client.get("/c/ACMEFIN/").text
    assert WARNING in page and "0.xml" in client.get("/c/ACMEFIN/financials/").text
    page = client.get("/c/ACMEFIN/financials/").text
    assert "No calculated figures" in page and "download" not in page.split("No calculated figures")[1][:200]


def test_refused_nbfc_is_linked(tmp_path, company):
    import_files(tmp_path, nbfc(annual(), interest=5))
    f = Filing.objects.get()
    assert (f.status, f.company, type_of(company)) == ("refused", company, "nbfc")
    assert "NBFC" in f.message and "bank" not in f.message


def test_other_than_banks_is_no_financial_company(tmp_path, company):
    x = Instance(RES, "other_than_banks_entry_point_2016-03-31.xsd").context("D", "2016-04-01", "2017-03-31")
    x.text("ScripCode", "D", "500900").crore("D", ShareholdersFunds=10, LongTermBorrowings=5)
    import_files(tmp_path, x)
    f = Filing.objects.get()
    assert (f.status, f.company, type_of(company)) == ("refused", None, "unknown")


def test_an_ordinary_company_is_not_flagged(tmp_path, company):
    import_files(tmp_path, annual().text("ScripCode", "D", "500900"))
    assert type_of(company) == "unknown"


def test_the_latest_year_decides_the_type(tmp_path, company):
    """D7 (2026-12-17): the template of the latest year's filings sets the type; earlier financial years are named on the pages."""
    fy2025 = dict(start="2024-04-01", end="2025-03-31", before="2024-03-31")
    import_files(tmp_path, nbfc(annual(**fy2025)))
    assert type_of(company) == "nbfc"
    import_files(tmp_path, nbfc(annual(**fy2025)), annual().text("ScripCode", "D", "500900"))      # FY2026 in the ordinary template
    assert type_of(company) == "unknown" and services.financial_years(company) == {"nbfc": [2025]}
    import_files(tmp_path, nbfc(annual()))                                                            # FY2026 as an NBFC too
    assert type_of(company) == "nbfc" and services.financial_years(company) == {}


def test_bank_outranks_nbfc_in_the_same_year(tmp_path, company):
    import_files(tmp_path, nbfc(annual(start="2024-04-01", end="2025-03-31", before="2024-03-31")), bank())
    assert type_of(company) == "bank"


def test_files_read_by_older_rules_get_the_type_on_the_next_import(tmp_path, company):
    import_files(tmp_path, bank())
    Company.objects.update(company_type="unknown")
    Filing.objects.update(company=None, import_version="older")
    assert services.import_folder(tmp_path)[0] is not None
    assert type_of(company) == "bank" and Filing.objects.get().company == company


def test_a_bank_that_is_not_in_the_lists_yet_is_tried_again(tmp_path):
    import_files(tmp_path, bank())
    assert Filing.objects.get().status == "unmatched"
    late = Company.objects.create(name="Late Bank Limited", bse_code="500900", first_seen_on=DAY, last_seen_on=DAY)
    import_files(tmp_path, bank())
    assert (Filing.objects.get().status, Filing.objects.get().company, type_of(late)) == ("refused", late, "bank")


def test_loading_a_list_keeps_the_type(tmp_path):
    from tests.test_company_lists import BSE, NSE, write

    write(tmp_path, "01_12_2026", NSE, BSE)
    load_lists(tmp_path)
    Company.objects.filter(bse_code="500001").update(company_type="bank")
    write(tmp_path, "02_12_2026", NSE | {"AAA": ("Alpha Bank Limited", "INE001A01011")})
    load_lists(tmp_path)
    assert Company.objects.get(bse_code="500001").company_type == "bank"


def test_value_command_prints_the_warning(tmp_path, company):
    import_files(tmp_path, nbfc(annual()))
    analysis.calculate_all()
    out = io.StringIO()
    call_command("value", "ACMEFIN", offline=True, stdout=out)
    assert WARNING in out.getvalue()


def test_a_type_set_by_the_admin_as_non_financial_is_left_alone(tmp_path, company):
    Company.objects.update(company_type="non_financial")
    import_files(tmp_path, nbfc(annual()))
    assert type_of(company) == "non_financial"
