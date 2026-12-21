"""The data warnings: on a company's page and on the owner's list. Needs PostgreSQL: scripts/dev_db.sh start."""

from datetime import date

import pytest

from tests.database import needs_database
from webapp.accounts.models import User
from webapp.analysis.data_warnings import all_warnings, not_imported
from webapp.analysis.models import Calculation
from webapp.companies.models import Company
from webapp.filings.models import Filing

pytestmark = needs_database
DAY, NOW = date(2026, 12, 1), "2026-12-17T10:00Z"
CHANGED = "FY2024: year end changed from December to March; not comparable"


def refused(n, name, message, **more):
    return Filing.objects.create(sha256=f"{n:064}", name=name, status="refused", message=message, **more)


@pytest.fixture
def copy(client):
    client.force_login(User.objects.create_superuser("admin", password="x"))
    def company(name, short, code):
        return Company.objects.create(name=name, bse_id=short, bse_code=code, first_seen_on=DAY, last_seen_on=DAY)
    nestle, bank = company("Nestle India", "NESTLEIND", "500790"), company("A Bank", "ABANK", "500180")
    other = company("Named Like A Number", "OTHER", "648228")
    for basis in ("consolidated", "standalone"):
        Calculation.objects.create(company=nestle, basis=basis, is_main=basis == "consolidated", input_hash="h", rules_version="r",
                                   status="ok", calculated_at=NOW, warnings=[CHANGED, "no data for FY2023", "share capital changed by 9%"])
    refused(1, "standalone_DC2018-2019_Main_Ind_As_500790_1422019192733.xml", "results to 2018-12-31, but the fiscal year ends on 2019-12-31")
    refused(2, "standalone_MC2019-2020_NonBanking_500790_3052020101010.xml", "http://a/long/address.xsd: this type of company is not supported yet")
    refused(3, "standalone_MC2020-2021_NonBanking_500790_3052021101010.xml", "http://b/long/address.xsd: this type of company is not supported yet")
    refused(4, "standalone_MC2025-2026_IFBanking_500180_2842026101010.xml", "not supported yet", company=bank, company_type="bank")
    refused(5, "INDAS_83625_648228_26042022054246_WEB.xml", "no full-year statement found in the file")
    return client, nestle, bank, other


def test_refusals_find_their_company_by_the_code_in_the_name(copy):
    _, nestle, bank, other = copy
    texts = sorted(w.text for w in not_imported(nestle))
    assert len(texts) == 2
    assert "1 filing (FY2018) not imported" in texts[0] and "2019-12-31" in texts[0]
    assert texts[1] == "2 filings (FY2020, FY2021) not imported: its taxonomy is not supported yet"
    assert not not_imported(bank)                           # the company has the warning of financial companies
    assert not not_imported(other)                          # the number in an NSE file's name is no BSE code
    assert [w.company for w in not_imported() if w.company != nestle] == [None]


def test_the_list_has_each_warning_once_and_only_data_warnings(copy):
    found = all_warnings()
    assert [w.kind for w in found if w.kind != "not_imported"] == ["year_end", "missing"]
    assert next(w for w in found if w.kind == "year_end").bases == "consolidated, standalone"
    assert len(found) == 5 and found[-1].company is None


def test_the_owners_page_and_its_kinds(copy):
    client, *_ = copy
    text = client.get("/warnings/").text
    for part in ("Nestle India", "/c/NESTLEIND/", "Year end changed (1)", "Not imported (3)", "Missing years (1)", "company not known"):
        assert part in text, part
    assert "share capital changed" not in text
    only = client.get("/warnings/?kind=year_end").text
    assert CHANGED in only and "no data for FY2023" not in only
    assert "/warnings/" in client.get("/user/").text


def test_company_page_reads_with_care(copy):
    client, *_ = copy
    text = client.get("/c/NESTLEIND/").text
    assert CHANGED in text and "2 filings (FY2020, FY2021) not imported" in text


def test_the_list_is_the_owners(copy):
    client, *_ = copy
    client.logout()
    assert "login" in client.get("/warnings/").url


def test_companies_without_an_industry_are_listed_once_industries_were_loaded(copy):
    from webapp.companies.models import Industry
    client, nestle, bank, other = copy
    assert not [w for w in all_warnings() if w.kind == "no_industry"]                # no file loaded: not a fault of the companies
    macro = Industry.objects.create(name="FMCG", level=1)
    Company.objects.filter(pk=nestle.pk).update(industry=macro)
    found = [w.company for w in all_warnings() if w.kind == "no_industry"]
    assert set(found) == {bank, other}
    page = client.get("/warnings/?kind=no_industry").text
    assert "A Bank" in page and "Nestle India" not in page and "No industry (2)" in page
