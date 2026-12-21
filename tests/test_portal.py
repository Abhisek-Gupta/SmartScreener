"""The website's frame: first start, login, health check. Needs PostgreSQL: scripts/dev_db.sh start."""

import pytest
from django.core.management import call_command

from tests.database import needs_database
from webapp.accounts.models import User
from webapp.portal import middleware

pytestmark = needs_database
PASSWORD = "a long and odd 7 password"


@pytest.fixture(autouse=True)
def fresh(settings, tmp_path):
    middleware._has_admin = False                     # the database of each test starts without an account
    settings.INPUT_DIR = tmp_path / "input"


@pytest.fixture
def admin(client):
    user = User.objects.create_superuser("admin", password=PASSWORD)
    client.force_login(user)
    return user


def test_health_needs_no_login(client):
    response = client.get("/healthz")
    assert response.status_code == 200 and response.content == b"ok"


def test_first_start_makes_the_one_account(client):
    assert client.get("/").url == "/setup/"                                       # every page leads there
    assert client.get("/accounts/login/").url == "/setup/"
    assert "no account yet" in client.get("/setup/").text
    bad = client.post("/setup/", {"username": "admin", "password1": PASSWORD, "password2": "other"})
    assert "differ" in bad.text and not User.objects.exists()
    weak = client.post("/setup/", {"username": "admin", "password1": "admin", "password2": "admin"})
    assert "too short" in weak.text and not User.objects.exists()
    made = client.post("/setup/", {"username": "me", "password1": PASSWORD, "password2": PASSWORD})
    assert made.url == "/" and User.objects.get().is_superuser
    assert client.get("/").status_code == 200                                     # logged in at once


def test_no_second_account_and_everything_needs_the_login(client):
    User.objects.create_superuser("admin", password=PASSWORD)
    for page in ("/", "/setup/", "/admin/"):
        assert "login" in client.get(page).url
    client.post("/setup/", {"username": "intruder", "password1": PASSWORD, "password2": PASSWORD})
    assert list(User.objects.values_list("username", flat=True)) == ["admin"]
    assert client.post("/accounts/login/", {"username": "admin", "password": PASSWORD}).url == "/"
    assert "listed companies" in client.get("/").text


def test_admin_from_the_environment(monkeypatch, capsys):
    call_command("ensure_admin")
    assert not User.objects.exists() and "/setup/" in capsys.readouterr().out
    monkeypatch.setenv("ADMIN_PASSWORD", PASSWORD)
    call_command("ensure_admin")
    call_command("ensure_admin")                                                  # the second start changes nothing
    user = User.objects.get()
    assert user.username == "admin" and user.check_password(PASSWORD)
