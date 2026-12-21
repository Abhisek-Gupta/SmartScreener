"""Demo mode (DJANGO_DEMO=1): visitors read without a password and change nothing; the owner logs in for everything. Needs PostgreSQL."""

import pytest
from django.test import Client

from tests.database import needs_database
from tests.test_valuation_db import acme, rates  # noqa: F401 — fixtures
from webapp.accounts.models import User
from webapp.analysis.models import PriceQuote, ValuationRun
from webapp.companies.models import Watchlist

pytestmark = needs_database
LOGIN = "django.contrib.auth.middleware.LoginRequiredMiddleware"


@pytest.fixture
def demo(settings, db, rates, acme):  # noqa: F811
    settings.DEMO = True
    settings.MIDDLEWARE = [("webapp.portal.middleware.demo" if m == LOGIN else m) for m in settings.MIDDLEWARE]
    PriceQuote.objects.create(company=acme, exchange="nse", ticker="ACME.NS", price=150.0, market_cap_cr=1500.0, as_of="2026-06-29",
                              source="t", fetched_at="2026-06-30T10:00Z")
    User.objects.create_superuser("owner", password="a-long-test-password")
    return Client()


def test_a_visitor_reads_without_a_password(demo):
    text = demo.get("/").text
    assert "Demo: read every page" in text and "Log in" in text and "/user/" not in text
    for page in ("/c/ACME/", "/c/ACME/financials/", "/c/ACME/ratios/", "/screen/", "/c/ACME/value/"):
        assert demo.get(page).status_code == 200, page
    value = demo.get("/c/ACME/value/").text
    assert "Value per share" in value and "Save this run" not in value and "Make the default value again" not in value
    part = demo.get("/c/ACME/value/", {"wacc": "11%"}, HTTP_HX_REQUEST="true")
    assert part.status_code == 200 and "wacc = 11%" in part.text                     # a what-if, not stored
    assert not ValuationRun.objects.filter(kind="saved").exists()


def test_a_visitor_changes_nothing(demo, acme):  # noqa: F811
    for page in ("/user/", "/jobs/", "/data/", "/settings/", "/backups/", "/backups/x.dump", "/warnings/", "/admin/", "/accounts/password/"):
        response = demo.get(page)
        assert response.status_code == 302 and response.url.startswith("/accounts/login/"), page
    refused = demo.post("/w/new/", {"name": "Mine"})
    assert refused.status_code == 403 and "This is a demo" in refused.text and not Watchlist.objects.exists()
    assert demo.post("/c/ACME/value/save/", {"run_name": "x"}).status_code == 403
    assert demo.post("/jobs/start/backup/").url.startswith("/accounts/login/")             # an owner page
    w = Watchlist.objects.create(name="Owner's", sort="name")
    w.companies.add(acme)
    assert demo.get(f"/w/{w.pk}/", {"sort": "-pe"}).status_code == 200
    w.refresh_from_db()
    assert w.sort == "name"                                                         # a visitor's sort is not kept


def test_the_owner_logs_in_for_everything(demo):
    assert demo.post("/accounts/login/", {"username": "owner", "password": "a-long-test-password"}).status_code == 302
    text = demo.get("/").text
    assert "Demo: read every page" not in text and 'href="/user/"' in text
    user = demo.get("/user/").text
    for card in ("Jobs", "Data", "Settings", "Backups", "Tables", "Password", "Log out"):
        assert card in user
    assert demo.get("/jobs/").status_code == 200
    demo.post("/w/new/", {"name": "Mine"})
    assert Watchlist.objects.filter(name="Mine").exists()


def test_a_demo_without_owner_cannot_be_taken(settings, db):
    settings.DEMO = True
    settings.MIDDLEWARE = [("webapp.portal.middleware.demo" if m == LOGIN else m) for m in settings.MIDDLEWARE]
    from webapp.portal import middleware
    middleware._has_admin = False
    response = Client().get("/setup/")
    assert response.status_code == 403 and "ensure_admin" in response.text
    assert Client().post("/setup/", {"username": "me", "password1": "x" * 12, "password2": "x" * 12}).status_code == 403
    assert not User.objects.exists()


def test_a_normal_copy_still_needs_the_login(client, db):
    User.objects.create_superuser("owner", password="a-long-test-password")
    assert client.get("/").url.startswith("/accounts/login/")
    client.force_login(User.objects.get())
    text = client.get("/user/").text
    assert "Settings" in text and "Backups" in text and "Demo:" not in client.get("/").text
