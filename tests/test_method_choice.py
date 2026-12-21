"""Which valuation method gives a company's default value: program defaults, the owner's choice per type and industry, the settings
page and the command. Needs PostgreSQL: scripts/dev_db.sh start."""

import io

import pytest
from django.core.management import call_command

from finlib.valuation.methods import DEFAULT_BY_TYPE, default_method, methods
from finlib.valuation.methods import base as methods_base
from finlib.valuation.settings import SPECS, SettingError, settings_of
from tests.database import needs_database
from tests.test_valuation_methods import Toy
from webapp.accounts.models import User
from webapp.analysis import methods as choices
from webapp.analysis.models import MethodChoice
from webapp.companies.models import Company, Industry

pytestmark = needs_database


def test_every_company_type_has_a_default_and_every_setting_a_method():
    assert set(DEFAULT_BY_TYPE) == {t for t, _ in Company.TYPES} and set(DEFAULT_BY_TYPE.values()) == {"dcf"}
    assert default_method("bank", {"bank": "nothing"}) == "dcf"                 # a choice of a method that does not exist is ignored
    assert {s.method for s in SPECS.values()} == {"dcf"} and settings_of("dcf") == list(SPECS) and settings_of("pb") == []


@pytest.fixture
def toy():
    methods_base.register(Toy)
    yield Toy
    methods_base._METHODS.pop("toy")


def make(kind="bank", industry=None):
    return Company.objects.create(name="Co", bse_code=f"5{Company.objects.count():05d}", company_type=kind, industry=industry, first_seen_on="2026-01-01", last_seen_on="2026-01-01")


def test_the_choice_for_an_industry_wins_over_the_type_and_the_deepest_industry_wins(db, toy):
    macro = Industry.objects.create(name="Financials", level=1)
    sector = Industry.objects.create(name="Banking", level=2, parent=macro)
    c = make("bank", sector)
    assert choices.method_for(c) == ("dcf", "the program's default for bank companies")
    choices.choose("bank", "toy")
    assert choices.method_for(c) == ("toy", "chosen for bank companies") and choices.method_for(make("nbfc"))[0] == "dcf"
    choices.choose("industry:Financials", "dcf")
    assert choices.method_for(c) == ("dcf", "chosen for the industry Financials")
    choices.choose("industry:Banking", "toy")
    assert choices.method_for(c) == ("toy", "chosen for the industry Banking")
    choices.choose("industry:Banking", "")                                    # removed: the parent's choice again
    assert choices.method_for(c)[0] == "dcf" and MethodChoice.objects.filter(industry=sector).count() == 0


def test_a_bad_choice_is_refused_and_the_default_removes_a_type_choice(db, toy):
    for scope, method in (("bank", "pb"), ("sector", "dcf"), ("industry:Nothing", "dcf")):
        with pytest.raises(SettingError):
            choices.choose(scope, method)
    choices.choose("bank", "toy")
    assert MethodChoice.objects.count() == 1
    choices.choose("bank", "dcf")                                              # the program's default: nothing stored
    assert MethodChoice.objects.count() == 0 and not [r for r in choices.table() if r["chosen"]]


def test_the_choice_that_names_a_method_later_removed_falls_back_to_the_default(db):
    MethodChoice.objects.create(company_type="bank", method="gone")
    assert choices.method_for(make("bank"))[0] == "dcf"


def test_the_command_lists_and_sets(db, toy):
    out = io.StringIO()
    call_command("methods", "--set", "insurer=toy", "--note", "trial", stdout=out)
    assert "Twice the profit" in out.getvalue() and MethodChoice.objects.get(company_type="insurer").note == "trial"
    out = io.StringIO()
    call_command("methods", stdout=out)
    assert "dcf (Discounted cash flow)" in out.getvalue() and "* insurer" in out.getvalue() and "(default Discounted cash flow)" in out.getvalue()
    call_command("methods", "--set", "insurer=", stdout=io.StringIO())
    assert MethodChoice.objects.count() == 0


def test_the_settings_page_shows_the_methods_and_saves_a_choice(client, db):
    client.force_login(User.objects.create_superuser("admin", password="x"))
    Industry.objects.create(name="Cement", level=1)
    page = client.get("/settings/").text
    assert "Default valuation method" in page and 'id="dcf"' in page and "Discounted cash flow" in page and "Bank" in page
    assert client.post("/settings/method/", {"scope": "industry", "industry": "Cement", "method": "dcf"}, follow=True).status_code == 200
    assert MethodChoice.objects.get().industry.name == "Cement" and "industry, level 1" in client.get("/settings/").text
    assert "no industry named" in client.post("/settings/method/", {"scope": "industry", "industry": "Nope", "method": "dcf"}, follow=True).text
    client.post("/settings/method/", {"scope": "industry:Cement", "method": ""})
    assert MethodChoice.objects.count() == 0
    assert set(methods()) == {"dcf"}
