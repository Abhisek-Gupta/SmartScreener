"""The Valuation tab of a company: settings beside the result, a run saved by name. Needs PostgreSQL: scripts/dev_db.sh start."""

import pytest

from finlib.valuation.settings import SPECS
from tests.database import needs_database
from tests.test_valuation_db import DAY, acme, rates  # noqa: F401 — fixtures
from webapp.accounts.models import User
from webapp.analysis.models import PriceQuote, ValuationRun
from webapp.portal import value_views


def test_every_setting_is_on_the_form_once():
    names = [n for _, group in value_views.GROUPS for n in group]
    assert sorted(names) == sorted(SPECS) and len(names) == len(set(names))


def test_values_are_shown_as_they_are_typed():
    assert value_views.show("wacc", 0.11) == "11%" and value_views.show("growth_path", (0.1, 0.08)) == "10%; 8%"
    assert value_views.show("exclude_years", (2020, 2021)) == "2020; 2021" and value_views.show("growth", None) == ""


@pytest.fixture
def page(client, db, rates, acme):  # noqa: F811
    PriceQuote.objects.create(company=acme, exchange="nse", ticker="ACME.NS", price=150.0, market_cap_cr=1500.0, as_of=DAY, source="t",
                              fetched_at="2026-06-30T10:00Z")
    client.force_login(User.objects.create_superuser("admin", password="x"))
    return client


@needs_database[1]
def test_the_tab_shows_the_settings_in_force_and_the_value(page):
    text = page.get("/c/ACME/value/").text
    assert "Valuation</a>" in text and 'name="wacc"' in text and "Value per share" in text
    assert "entered for this company" in text                                  # beta of ACME, from the settings
    assert "Sensitivity: WACC × terminal growth" in text and "Monte Carlo" in text and 'class="chart mc"' in text
    part = page.get("/c/ACME/value/", {"terminal_growth": "3%", "wacc": ""}, HTTP_HX_REQUEST="true")
    assert "<html" not in part.text and "terminal_growth = 3%" in part.text and "With the copy's settings" in part.text
    assert part.headers["HX-Push-Url"] == "/c/ACME/value/?terminal_growth=3%25"   # only what was typed
    assert "must be between" in page.get("/c/ACME/value/", {"terminal_growth": "90%"}, HTTP_HX_REQUEST="true").text
    assert not ValuationRun.objects.filter(kind="saved").exists()                  # nothing stored while trying
    record = {"implied_growth": 0.2, "inputs": [], "settings": {}, "value": None}
    assert "more than 12%" in value_views.result_context(record)["expects"]
    assert value_views.result_context(record | {"implied_growth": 0.05})["expects"] == ""


@needs_database[1]
def test_a_run_is_saved_by_name_and_shown_as_it_was(page):
    assert "Give the run a name" in page.post("/c/ACME/value/save/", {"terminal_growth": "3%"}, follow=True).text
    r = page.post("/c/ACME/value/save/", {"terminal_growth": "3%", "run_name": "lower growth"})
    run = ValuationRun.objects.get(kind="saved")
    assert r.url == f"/c/ACME/value/{run.pk}/" and run.name == "lower growth"
    text = page.get(r.url).text
    assert "saved run <strong>lower growth</strong>" in text and "terminal_growth = 3%" in text
    assert "/c/ACME/value/?terminal_growth=3%25" in text                          # value again with these settings
    assert "lower growth" in page.get("/c/ACME/value/").text                      # listed on the tab
    assert page.get(f"/c/EMPTY/value/{run.pk}/").status_code == 404               # not another company's


@needs_database[1]
def test_the_default_value_on_top_is_not_mixed_with_the_run_below(page, acme):  # noqa: F811
    from webapp.analysis import valuation
    dv = valuation.value(acme, fetch=False, today=DAY)
    text = page.get("/c/ACME/value/", {"terminal_growth": "3%"}).text
    top = text.split('<nav class="tabs methods">')[0]
    assert f"₹{dv.value_base:,.2f}</strong> a share" in top and f"figures of FY{dv.fiscal_year}" in top
