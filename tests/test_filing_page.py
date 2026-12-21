"""The filing page and corrections: what a filing holds, its checks, and a corrected figure that the calculation uses while
the filing keeps what was filed. Needs PostgreSQL: scripts/dev_db.sh start."""

import pytest
from django.core.management import call_command

from tests.database import needs_database
from tests.test_filings_db import acme, folder  # noqa: F401 — fixtures
from webapp.accounts.models import User
from webapp.analysis import services as analysis
from webapp.analysis.models import AnnualResult, Calculation
from webapp.filings import services
from webapp.filings.models import Correction, Filing, LineItem, ValidationCheck

pytestmark = needs_database


@pytest.fixture
def imported(client, folder):  # noqa: F811
    client.force_login(User.objects.create_superuser("admin", password="x"))
    services.import_folder(folder)
    analysis.calculate_all()
    return client


def latest():
    return Calculation.objects.get(basis="consolidated").years.order_by("-fiscal_year").first()


def test_the_page_shows_the_filing_its_checks_and_concepts(imported):
    f = Filing.objects.get(name="a.xml")
    ValidationCheck.objects.create(filing=f, name="assets = liabilities", fiscal_year=2026, expected=10, actual=12, tolerance=1,
                                   severity="error", passed=False)
    page = imported.get(f"/c/ACME/filing/{f.pk}/").text
    for text in ("a.xml", "Consolidated", "Accounting checks", "1 failed", "assets = liabilities", "Profit and loss",
                 "RevenueFromOperations", "Correct a figure", "Download the original XBRL", "b.xml"):
        assert text in page, text
    assert 'class="failed"' in page
    original = imported.get(f"/c/ACME/filing/{f.pk}/original")
    assert original.status_code == 200 and original.content == f.original() and 'filename="a.xml"' in original["Content-Disposition"]
    assert imported.get(f"/c/OTHER/filing/{f.pk}/").status_code == 404
    financials = imported.get("/c/ACME/financials/").text
    assert f'href="/c/ACME/filing/{f.pk}/"' in financials                                   # the filings are listed on the Financials tab
    assert f"/c/ACME/filing/" in financials          # figures link to their filing


def test_a_figure_chosen_on_the_page_is_filled_in(imported):
    f = Filing.objects.get(name="a.xml")
    item = LineItem.objects.filter(statement__filing=f, field="revenue").order_by("-fiscal_year").first()
    page = imported.get(f"/c/ACME/filing/{f.pk}/?field=revenue&year={item.fiscal_year}").text
    assert f"Filed value: <strong>{item.value}" in page and f'value="{item.fiscal_year}"' in page


def test_a_correction_is_calculated_and_can_be_removed(imported):
    f = Filing.objects.get(name="a.xml")
    year, filed = latest().fiscal_year, latest().figures["revenue"]["value"]
    before = Calculation.objects.get(basis="consolidated").input_hash
    response = imported.post(f"/c/ACME/filing/{f.pk}/correct/", {"field": "revenue", "fiscal_year": year, "value": filed + 100,
                                                                   "note": "annual report p. 3"}, follow=True)
    assert "corrected; the figures were calculated again" in response.text and "annual report p. 3" in response.text
    assert "and the default value: " in response.text                                  # D8: valued again at once, or why not
    row = latest()
    assert row.figures["revenue"] == {**row.figures["revenue"], "value": filed + 100, "flags": ["user"]}
    assert Calculation.objects.get(basis="consolidated").input_hash != before
    assert LineItem.objects.filter(statement__filing=f, field="revenue", fiscal_year=year).get().value == filed     # the filing keeps it
    assert "corrected by hand" in imported.get("/c/ACME/financials/").text

    imported.post(f"/c/ACME/filing/{f.pk}/correct/", {"field": "revenue", "fiscal_year": year, "value": filed + 1, "note": "p. 4"})
    assert Correction.objects.filter(removed_at__isnull=True).get().value == filed + 1 and Correction.objects.count() == 2
    c = Correction.objects.get(removed_at__isnull=True)
    imported.post(f"/c/ACME/correction/{c.pk}/remove/", {"next": f"/c/ACME/filing/{f.pk}/"})
    assert not Correction.objects.filter(removed_at__isnull=True).exists() and Correction.objects.count() == 2   # kept, marked
    assert latest().figures["revenue"]["value"] == filed and Calculation.objects.get(basis="consolidated").input_hash == before


def test_a_correction_needs_a_note_and_a_known_field(imported):
    f = Filing.objects.get(name="a.xml")
    page = imported.post(f"/c/ACME/filing/{f.pk}/correct/", {"field": "revenue", "fiscal_year": 2026, "value": 1, "note": " "}, follow=True).text
    assert "note" in page and not Correction.objects.exists()
    with pytest.raises(services.CorrectionError):
        services.correct(f.company, "consolidated", "nonsense", 2026, 1, "x")


def test_a_year_no_filing_has_is_not_made_up(imported):
    f = Filing.objects.get(name="a.xml")
    services.correct(f.company, "consolidated", "revenue", 2001, 5, "old annual report")
    calc = Calculation.objects.get(basis="consolidated")
    assert not AnnualResult.objects.filter(calculation=calc, fiscal_year=2001).exists()
    assert any("FY2001 is not used" in w for w in calc.warnings)


def test_the_command_does_the_same(imported, capsys):
    year = latest().fiscal_year
    call_command("correct", "ACME", "--field", "revenue", "--year", str(year), "--value", "123", "--note", "p. 9")
    c = Correction.objects.get()
    assert latest().figures["revenue"]["value"] == 123
    call_command("correct", "ACME")
    assert "p. 9" in capsys.readouterr().out
    call_command("correct", "ACME", "--remove", str(c.pk))
    assert Correction.objects.get().removed_at is not None
