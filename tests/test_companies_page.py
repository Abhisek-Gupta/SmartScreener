"""Finding companies: the search, the companies page and ``manage.py companies``. Needs PostgreSQL: scripts/dev_db.sh start."""

from datetime import date

import pytest
from django.core.management import call_command

from tests.database import needs_database
from webapp.accounts.models import User
from webapp.analysis.models import Calculation
from webapp.companies.models import Company, CompanyChange
from webapp.companies.search import describe, key, search
from webapp.filings.models import Filing

pytestmark = needs_database
DAY = date(2026, 12, 1)


def company(name, nse=None, bse=None, bse_id=None, isin=None, **more):
    return Company.objects.create(name=name, nse_symbol=nse, bse_code=bse, bse_id=bse_id, isin=isin, first_seen_on=DAY, last_seen_on=DAY, **more)


@pytest.fixture
def companies():
    itc = company("ITC Limited", "ITC", "500875", "ITC", "INE154A01025")
    company("ITC Hotels Limited", "ITCHOTELS", "544325", "ITCHOTELS")
    company("Accord Transformer & Switchgear Limited", bse="544710", bse_id="ACCORDTS")
    sundrop = company("Sundrop Brands Limited", "SUNDROP", "500215", "SUNDROP")
    CompanyChange.objects.create(company=sundrop, kind="name", old_value="ITC Agro Tech Ltd", new_value="Sundrop Brands Limited", source="file")
    company("Tata Motors Limited", "TMCV", "544569", "TMCV")
    company("State Bank of India", "SBIN", "500112", "SBIN", company_type="bank")
    company("Old Mills Limited", bse="500001", bse_id="OLDMILL", status="not_listed")
    Filing.objects.create(company=itc, file="x/itc.xml", name="itc.xml", status="imported")
    Calculation.objects.create(company=itc, basis="consolidated", is_main=True, input_hash="h", rules_version="r", status="ok",
                               first_year=2020, last_year=2026, failed_checks=1, calculated_at="2026-12-14T10:00Z")
    return itc


def names(text="", with_filings=False):
    return [c.name for c in search(text, with_filings)]


def test_codes_first_then_names_then_old_names(companies):
    assert names("itc") == ["ITC Limited", "ITC Hotels Limited", "Sundrop Brands Limited"]       # not "Switchgear"
    assert names("500875") == names("INE154A01025") == ["ITC Limited"] and names("ITC Limited") == ["ITC Limited", "ITC Hotels Limited"]
    assert names("tata motors ltd") == ["Tata Motors Limited"] and names("motors") == ["Tata Motors Limited"]
    assert names("agro tech") == ["Sundrop Brands Limited"]                                       # an old name
    assert names("nothing like it") == []
    assert names()[-1] == "Old Mills Limited"                                                      # listed ones first
    assert names(with_filings=True) == ["ITC Limited"]
    assert key(Company.objects.get(bse_code="544710")) == "ACCORDTS"


def test_what_the_list_shows(companies):
    rows = {r.company.name: r for r in describe(list(search("itc")), "itc")}
    itc = rows["ITC Limited"]
    assert (itc.filings, itc.years, itc.bases, itc.failed_checks) == (1, "FY2020–FY2026", ["consolidated"], 1)
    assert rows["Sundrop Brands Limited"].old == "ITC Agro Tech Ltd" and rows["ITC Hotels Limited"].old == ""
    assert describe(list(search("sbin")))[0].financial                     # a bank too: the DCF is not meaningful for it yet


def test_the_page(client, companies):
    client.force_login(User.objects.create_superuser("admin", password="x"))
    page = client.get("/").text
    assert "6 listed companies · 1 with filings · 1 with ratios" in page and "<html" in page
    assert "Old Mills Limited" not in page and "No watchlists yet" in page                 # no list of every company
    assert "Old Mills Limited" not in client.get("/screen/").text and "Find companies to add" in page
    found = client.get("/?n=itc", HTTP_HX_REQUEST="true").text                     # as the name box asks while one types
    assert "<html" not in found and "3 found" in found and "was ITC Agro Tech Ltd" in found and "Tata" not in found
    assert "1 failed checks" in found and "FY2020–FY2026" in found
    assert "no longer listed" in client.get("/?n=old mills").text
    assert "not meaningful yet" in client.get("/?n=sbin").text


def test_an_empty_copy_points_to_the_data_page(client):
    client.force_login(User.objects.create_superuser("admin", password="x"))
    assert "No companies yet" in client.get("/").text


def test_a_short_name_that_is_anothers_symbol_is_not_used_in_links(client, django_assert_max_num_queries):
    client.force_login(User.objects.create_superuser("admin", password="x"))
    symbol = company("Focus Lighting Limited", "FOCUS")
    short = company("Focus Business Solution Limited", bse="543312", bse_id="FOCUS")
    assert (key(symbol), key(short)) == ("FOCUS", "543312")
    assert {r.company.pk: r.key for r in describe([symbol, short])} == {symbol.pk: "FOCUS", short.pk: "543312"}
    page = client.get("/?n=focus").text
    assert 'href="/c/FOCUS/"' in page and 'href="/c/543312/"' in page
    assert "Focus Business Solution" in client.get("/c/543312/").text and "Focus Lighting" in client.get("/c/FOCUS/").text
    others = [company(f"Other {n} Limited", bse=str(600000 + n), bse_id=f"OTHER{n}") for n in range(10)]
    with django_assert_max_num_queries(6):                                  # not one for each row
        assert [r.key for r in describe(others)] == [c.bse_id for c in others]


def test_the_command(capsys, companies):
    call_command("companies", "itc")
    out = capsys.readouterr().out
    assert out.splitlines()[1].startswith("ITC ") and "(1 failed checks)" in out and "was ITC Agro Tech Ltd" in out and "3 found" in out
    call_command("companies", "--limit", "2")
    assert "7 found, 2 shown" in capsys.readouterr().out
