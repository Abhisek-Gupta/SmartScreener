"""The Settings page: the copy's valuation settings, entered, changed, removed, downloaded and uploaded. Needs PostgreSQL."""

import pytest
from django.core.files.uploadedfile import SimpleUploadedFile

from tests.database import needs_database
from tests.test_valuation_db import HEAD, acme, rates  # noqa: F401 — fixtures
from webapp.accounts.models import User
from webapp.analysis import valuation
from webapp.analysis.models import Assumption


@pytest.fixture
def page(client, db, rates, acme):  # noqa: F811
    client.force_login(User.objects.create_superuser("admin", password="x"))
    return client


@needs_database[1]
def test_the_settings_are_listed_and_changed(page, acme):  # noqa: F811
    text = page.get("/settings/").text
    assert "For all companies" in text and "risk_free" in text and "Acme Limited" in text and "Every value is a test" not in text
    pk = Assumption.objects.get(company=None, setting="risk_free").pk
    page.post("/settings/save/", {"pk": pk, "value": "6.8%", "as_of": "2026-07-01", "source": "RBI", "note": ""})
    assert Assumption.objects.get(pk=pk).value == "6.8%"
    response = page.post("/settings/save/", {"pk": pk, "value": "6.8%", "as_of": "", "source": "RBI"}, follow=True)
    assert "figure of the market" in response.text                             # a market figure needs its date
    assert "Not saved: wacc = &#x27;lots" in page.post("/settings/save/", {"setting": "wacc", "value": "lots"}, follow=True).text
    page.post("/settings/save/", {"setting": "wacc", "value": "12%"})
    assert "set for all companies already" in page.post("/settings/save/", {"setting": "wacc", "value": "11%"}, follow=True).text
    page.post("/settings/save/", {"company": "acme", "setting": "wacc", "value": "13%"})
    assert Assumption.objects.get(company=acme, setting="wacc").value == "13%"
    assert "No listed company" in page.post("/settings/save/", {"company": "NONE", "setting": "wacc", "value": "1%"}, follow=True).text
    page.post(f"/settings/{pk}/delete/")
    assert "risk_free is entered" in page.get("/settings/").text


@needs_database[1]
def test_download_and_upload(page):
    csv = page.get("/settings/export.csv")
    assert csv["Content-Disposition"].endswith('"valuation_assumptions.csv"')
    assert csv.content.decode().splitlines()[0] == HEAD.strip() and "ACME,beta,1.1" in csv.content.decode()
    upload = SimpleUploadedFile("mine.csv", (HEAD + "*,wacc,12%,,own,\n*,beta,1,,own,\n").encode())
    text = page.post("/settings/upload/", {"file": upload}, follow=True).text
    assert "mine.csv: 1 new, 0 changed, 1 unchanged; nothing removed" in text and Assumption.objects.filter(setting="risk_free").exists()
    bad = SimpleUploadedFile("bad.csv", (HEAD + "*,wacc,lots,,own,\n").encode())
    assert "Nothing loaded" in page.post("/settings/upload/", {"file": bad}, follow=True).text
    assert Assumption.objects.get(company=None, setting="wacc").value == "12%"


@needs_database[1]
def test_the_page_says_when_values_were_made_with_other_settings(page, acme):  # noqa: F811
    valuation.value(acme)
    text = page.get("/settings/").text
    assert "made with other settings" not in text
    Assumption.objects.filter(company=None, setting="risk_free").update(value="6.5%")
    text = page.get("/settings/").text
    assert "made with other settings</strong> for all companies" in text and "Value all companies again" in text
    Assumption.objects.filter(company=None, setting="risk_free").update(value="7%")
    Assumption.objects.filter(company=acme, setting="beta").update(value="1.3")
    text = page.get("/settings/").text
    assert "for 1 with settings of their own: ACME" in text and 'value="ACME"' in text


@needs_database[1]
def test_the_data_page_sends_settings_files_here(page):
    upload = SimpleUploadedFile("valuation_assumptions.csv", (HEAD + "*,wacc,12%,,own,\n").encode())
    assert "uploaded on the Settings page" in page.post("/data/lists/", {"files": [upload]}, follow=True).text
