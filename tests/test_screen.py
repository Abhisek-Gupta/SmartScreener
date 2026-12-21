"""Screening: the parser, the query it builds, and the result. Needs PostgreSQL: scripts/dev_db.sh start."""

from datetime import date

import pytest

from tests.database import needs_database
from webapp.analysis import screen
from webapp.analysis.models import AnnualResult, Calculation, CompanySummary, PriceQuote, ValuationRun
from webapp.analysis.screen import ScreenError, parse, run
from webapp.companies.models import Company

DAY = date(2026, 12, 1)


# --------------------------------------------------------------------------- reading, no database

@pytest.mark.parametrize("text", [
    "roce > 20%", "ROCE>=0.2 and debt_to_equity < 0.5", "NOT (roe > 10% OR pe < 5)", "(ebit - lease_cost) / net_revenue > 15%",
    "price × 2 ÷ eps > 10", "upside > -0.1", "status = 'usable'", "status = usable", "basis != standalone",
    "(roce + roe) > 30%", "((roce > 1)) and (pe < 2 or pb < 3)", "abs(market_cap_cr / yahoo_market_cap_cr - 1) > 10%",
    "ABS(-upside) < abs(pe)", "-pe < -5", "fcf_yield <> 0", "",
])
def test_queries_that_read(text):
    parse(text)


@pytest.mark.parametrize("text, message", [
    ("rocee > 20%", "did you mean “roce”"),
    ("roce >", "a column, number or bracket expected at the end"),
    ("roce 20", "a comparison"),
    ("roce > 20 roe > 1", "AND or OR expected before “roe”"),
    ("(roce > 1", "expected at the end"),
    ("status > 'usable'", "only be compared with = or !="),
    ("roce = 'usable'", "words can only be compared with words"),
    ("status + 1 = 2", "no arithmetic with words"),
    ("roce > 1; drop table company", "cannot read “;"),
    ("company.name = 'x'", "cannot read"),
    ("__class__ > 1", "unknown column"),
    ("abs(status) > 1", "takes a number"),
    ("abs > 1", "unknown column “abs”"),
    ("abs(roce > 1", "expected"),
])
def test_queries_that_do_not(text, message):
    with pytest.raises(ScreenError, match=message):
        parse(text)


def test_columns_named_and_percent():
    p = parse("ROE > 15% AND (roce + roe) > 0.3 AND upside > 0")
    assert p.columns == ["roe", "roce", "upside"]
    assert screen.tokens("20%")[0].value == pytest.approx(0.2)
    assert screen.shown(p, ["pe", "roe"])[:6] == screen.FIXED and screen.shown(p, ["pe", "roe"])[6:] == ["roe", "roce", "pe"]


def test_every_column_has_a_real_path():
    from django.core.exceptions import FieldError
    try:
        screen.base().values(*[c.path for c in screen.COLUMNS.values()]).query.sql_with_params()
    except FieldError as exc:      # pragma: no cover
        pytest.fail(str(exc))


# --------------------------------------------------------------------------- running, with the database

def _company(name, symbol, basis="consolidated", main=True, year=None, summary=None, value=None, price=None, **co):
    c = Company.objects.create(name=name, nse_symbol=symbol, first_seen_on=DAY, last_seen_on=DAY, **co)
    calc = Calculation.objects.create(company=c, basis=basis, is_main=main, input_hash="h", rules_version="r", status="ok",
                                      calculated_at="2026-12-14T10:00Z")
    AnnualResult.objects.create(calculation=calc, fiscal_year=2025, is_latest=False, roce=0.99)       # an older year, never screened
    AnnualResult.objects.create(calculation=calc, fiscal_year=2026, is_latest=True, **(year or {}))
    CompanySummary.objects.create(calculation=calc, years_available=6, **(summary or {}))
    if value is not None:
        ValuationRun.objects.create(company=c, calculation=calc, kind="default", is_current=True, run_at="2026-12-14T10:00Z",
                                    basis=basis, fiscal_year=2026, settings_hash="s", input_hash="h", code_version="v", **value)
        ValuationRun.objects.create(company=c, calculation=calc, kind="saved", is_current=False, run_at="2026-12-13T10:00Z",
                                    basis=basis, fiscal_year=2026, settings_hash="s", input_hash="h", code_version="v",
                                    status="usable", upside=9.0)
    if price is not None:
        PriceQuote.objects.create(company=c, exchange="nse", ticker=f"{symbol}.NS", price=price, as_of=DAY, source="t",
                                  market_cap_cr=(value or {}).get("market_cap_cr"),
                                  fetched_at="2026-12-14T10:00Z")
    return c, calc


@pytest.fixture
def three(db):
    _company("Alpha Limited", "ALPHA", year={"roce": 0.25, "debt_to_equity": 0.2, "ebit": 50.0, "net_revenue": 200.0},
             summary={"revenue_cagr_5y": 0.12}, value={"status": "usable", "upside": 0.3, "market_cap_cr": 1000.0, "value_base": 130.0},
             price=100.0)
    b, _ = _company("Beta Limited", "BETA", year={"roce": 0.10, "debt_to_equity": 1.5, "ebit": 10.0, "net_revenue": 0.0},
                    value={"status": "weak", "upside": -0.2, "market_cap_cr": 5000.0}, price=50.0, company_type="nbfc")
    Calculation.objects.create(company=b, basis="standalone", is_main=False, input_hash="h", rules_version="r", status="ok",
                               calculated_at="2026-12-14T10:00Z")
    AnnualResult.objects.create(calculation=b.calculations.get(basis="standalone"), fiscal_year=2026, is_latest=True, roce=0.40)
    _company("Gamma Limited", "GAMMA", basis="standalone", year={"roce": None, "debt_to_equity": 0.1})


def names(*args, **kw):
    return [r["name"] for r in run(*args, **kw).rows]


@needs_database[1]
def test_conditions_and_missing_values(three):
    assert names("roce > 20%") == ["Alpha Limited"]                       # the latest year only, not 2025's 0.99
    assert names("roce < 20%") == ["Beta Limited"]
    r = run("roce < 20%")
    assert (r.total, r.considered, r.missing) == (1, 3, 1)                 # Gamma has no ROCE: left out
    assert names("NOT roce > 20%") == ["Beta Limited"]                     # missing fails under NOT too
    assert names("NOT (roce > 20% OR debt_to_equity > 1)") == []
    assert names("debt_to_equity < 0.5 OR roce > 1") == ["Alpha Limited", "Gamma Limited"]
    assert names("ebit / net_revenue > 10%") == ["Alpha Limited"]          # Beta divides by zero: missing, not an error
    assert names("revenue_cagr_5y >= 12%") == ["Alpha Limited"]
    assert names("status = usable") == ["Alpha Limited"]                   # the current value, not the saved run
    assert names("status != 'usable'") == ["Beta Limited"]                 # Gamma has no value: fails
    assert names("company_type = nbfc") == ["Beta Limited"]
    assert names("price * 2 > 150") == ["Alpha Limited"]
    assert names("abs(upside) > 25%") == ["Alpha Limited"]                 # 0.3 and -0.2
    assert names("abs(upside) >= 20%") == ["Beta Limited", "Alpha Limited"]
    assert names("NOT abs(upside) > 25%") == ["Beta Limited"]              # Gamma has no value: fails


@needs_database[1]
def test_basis_sort_and_columns(three):
    assert names("") == ["Beta Limited", "Alpha Limited", "Gamma Limited"]           # market value, largest first, missing last
    assert names("", sort="name") == ["Alpha Limited", "Beta Limited", "Gamma Limited"]
    assert names("", sort="roce") == ["Beta Limited", "Alpha Limited", "Gamma Limited"]
    assert names("roce > 30%", basis="standalone") == ["Beta Limited"]               # Beta's standalone figures
    assert names("", basis="consolidated") == ["Beta Limited", "Alpha Limited"]
    r = run("roce > 20%", columns=["pe"])
    assert [c.name for c in r.columns] == [*screen.FIXED, "roce", "pe"]
    assert r.rows[0]["values"][[c.name for c in r.columns].index("roce")] == pytest.approx(0.25)
    with pytest.raises(ScreenError, match="unknown basis"):
        run("", basis="both")
    with pytest.raises(ScreenError, match="did you mean"):
        run("", sort="-rocee")


@needs_database[1]
def test_paging(three):
    r = run("", per_page=2, page=2)
    assert (r.page, r.pages, [x["name"] for x in r.rows]) == (2, 2, ["Gamma Limited"])
    assert run("", per_page=2, page=9).page == 2


# --------------------------------------------------------------------------- the page and the command

@pytest.fixture
def admin(client, db):
    from webapp.accounts.models import User
    client.force_login(User.objects.create_superuser("admin", password="x"))
    return client


@needs_database[1]
def test_the_page_runs_saves_renames_and_deletes(admin, three):
    from webapp.analysis.models import SavedScreen
    page = admin.get("/screen/").text
    assert "Type conditions and press Run" in page and "Alpha Limited" not in page
    page = admin.get("/screen/", {"q": "roce > 20%", "basis": "main", "cols": "pe"}).text
    assert "Alpha Limited" in page and "Beta Limited" not in page and "<strong>1</strong> of 3" in page and ">pe" in page
    assert "did you mean “roce”" in admin.get("/screen/", {"q": "rocee > 1"}).text
    assert "did you mean “roe”" in admin.get("/screen/", {"q": "", "cols": "roee"}).text
    assert "nbfc: DCF not meaningful yet" in admin.get("/screen/", {"q": ""}).text
    from webapp.companies.models import Company
    Company.objects.filter(name="Alpha Limited").update(company_type="bank")
    page = admin.get("/screen/", {"q": ""}).text
    assert "bank: DCF not meaningful yet" in page and '<th class="n" title="Status of the value' in page      # also a bank; the status heading is right-aligned like its cells

    r = admin.post("/screen/save/", {"q": "roce > 20%", "basis": "main", "cols": "pe", "sort": "", "name": "Quality", "action": "new"})
    s = SavedScreen.objects.get()
    assert r.url == f"/screen/{s.pk}/" and (s.query, s.columns) == ("roce > 20%", ["pe"])
    assert "Alpha Limited" in admin.get(r.url).text                                     # a saved screen runs when opened
    admin.post("/screen/save/", {"q": "roce > 1%", "basis": "standalone", "cols": "", "pk": s.pk, "action": "update"})
    s.refresh_from_db()
    assert (s.query, s.basis, s.columns) == ("roce > 1%", "standalone", [])
    assert "exists already" in admin.post("/screen/save/", {"q": "", "name": "Quality", "action": "new"}, follow=True).text
    assert "Not saved: unknown column" in admin.post("/screen/save/", {"q": "x > 1", "name": "Bad", "action": "new"}, follow=True).text
    admin.post(f"/screen/{s.pk}/rename/", {"name": "Good"})
    assert SavedScreen.objects.get().name == "Good"
    admin.post(f"/screen/{s.pk}/delete/")
    assert not SavedScreen.objects.exists()

    csv_text = admin.get("/screen/export.csv", {"q": "roce > 0"}).content.decode()
    assert csv_text.splitlines()[0].startswith("company,nse_symbol,bse_code,basis,fiscal_year") and "Alpha Limited" in csv_text


@needs_database[1]
def test_the_watchlist_tab_finds_companies_to_add(admin, three):
    from webapp.companies.models import Watchlist
    found = admin.get("/", {"n": "gamma"}, HTTP_HX_REQUEST="true").text     # as the name box asks while one types
    assert "<html" not in found and "1 found" in found and "Gamma Limited" in found and "a new watchlist…" in found
    core = Watchlist.objects.create(name="Core")
    core.companies.add(Company.objects.get(nse_symbol="ALPHA"))
    alpha = admin.get(f"/w/{core.pk}/", {"n": "alpha"}, HTTP_HX_REQUEST="true").text
    assert "In “Core” already" in alpha and 'name="company"' not in alpha         # not offered twice
    beta = admin.get(f"/w/{core.pk}/", {"n": "beta"}, HTTP_HX_REQUEST="true").text
    assert 'name="company"' in beta and '<option value="%d" selected>Core' % core.pk in beta     # into the open one
    assert "Type conditions and press Run" in admin.get("/screen/").text and 'name="n"' not in admin.get("/screen/").text


@needs_database[1]
def test_watchlists(admin, three):
    from webapp.companies.models import Watchlist
    assert "No watchlists yet" in admin.get("/").text
    r = admin.post("/w/new/", {"name": "Core"})
    core = Watchlist.objects.get()
    assert r.url == f"/w/{core.pk}/" and "“Core” is empty" in admin.get(r.url).text
    assert "exists already" in admin.post("/w/new/", {"name": "Core"}, follow=True).text
    alpha, beta = Company.objects.get(nse_symbol="ALPHA"), Company.objects.get(nse_symbol="BETA")
    bare = Company.objects.create(name="Delta Limited", nse_symbol="DELTA", first_seen_on=DAY, last_seen_on=DAY)
    r = admin.post("/w/add/", {"watchlist": core.pk, "company": [alpha.pk, bare.pk], "next": f"/w/{core.pk}/?n=a"})
    assert r.url == f"/w/{core.pk}/?n=a"
    admin.post("/w/add/", {"watchlist": core.pk, "company": [alpha.pk], "next": "https://elsewhere.example/"})   # not followed
    assert set(core.companies.values_list("nse_symbol", flat=True)) == {"ALPHA", "DELTA"}
    page = admin.get("/").text                                             # opens on the last one
    assert page.index("Alpha Limited") < page.index("Delta Limited") and "1 without figures yet" in page
    admin.post("/w/add/", {"watchlist": "new", "new_name": "Nothing"})          # nothing ticked: no list made
    assert not Watchlist.objects.filter(name="Nothing").exists()
    # every company of a screen, into a new list
    admin.post("/w/add/", {"watchlist": "new", "new_name": "Cheap", "all": "1", "q": "upside > -50%", "basis": "main", "n": ""})
    assert set(Watchlist.objects.get(name="Cheap").companies.values_list("nse_symbol", flat=True)) == {"ALPHA", "BETA"}
    # from a company's page
    assert "Core</a>" not in admin.get("/c/BETA/").text
    admin.post("/w/add/", {"watchlist": core.pk, "company": beta.pk, "next": "/c/BETA/"})
    assert "Core</a>" in admin.get("/c/BETA/").text
    # columns, sort, remove, rename, delete
    admin.post(f"/w/{core.pk}/columns/", {"cols": "roce, pe"})
    core.refresh_from_db()
    assert core.columns == ["roce", "pe"] and "roce" in admin.get(f"/w/{core.pk}/").text
    assert "did you mean" in admin.post(f"/w/{core.pk}/columns/", {"cols": "rocee"}, follow=True).text
    admin.get(f"/w/{core.pk}/", {"sort": "name"})
    core.refresh_from_db()
    assert core.sort == "name"
    admin.post(f"/w/{core.pk}/remove/", {"company": [bare.pk]})
    assert "Delta Limited" not in admin.get(f"/w/{core.pk}/").text and Company.objects.filter(pk=bare.pk).exists()
    admin.post(f"/w/{core.pk}/rename/", {"name": "Quality"})
    admin.post(f"/w/{core.pk}/delete/")
    assert list(Watchlist.objects.values_list("name", flat=True)) == ["Cheap"] and Company.objects.count() == 4


@needs_database[1]
def test_the_command(three, capsys):
    from django.core.management import call_command
    from django.core.management.base import CommandError
    call_command("screen", "roce > 20%", "--columns", "pe", "--save", "Q")
    out = capsys.readouterr()
    assert "Alpha Limited" in out.out and "1 of 3 companies" in out.err
    call_command("screen", "--saved", "Q", "--csv")
    assert capsys.readouterr().out.splitlines()[1].startswith("Alpha Limited,ALPHA")
    with pytest.raises(CommandError, match="did you mean"):
        call_command("screen", "rocee > 1")
    call_command("screen", "--list-columns")
    assert "debt_to_equity" in capsys.readouterr().out


@needs_database[1]
def test_the_four_levels_of_the_industry_are_columns(three):
    from webapp.companies.models import Industry
    macro = Industry.objects.create(name="Industrials", level=1)
    sector = Industry.objects.create(name="Capital Goods", level=2, parent=macro)
    ind = Industry.objects.create(name="Electrical Equipment", level=3, parent=sector)
    basic = Industry.objects.create(name="Heavy Electrical Equipment", level=4, parent=ind)
    Company.objects.filter(nse_symbol="ALPHA").update(industry=basic)
    assert names("sector = 'Capital Goods'") == ["Alpha Limited"]                    # Beta and Gamma have none: they fail
    assert names("macro_sector = 'Industrials' AND basic_industry = 'Heavy Electrical Equipment'") == ["Alpha Limited"]
    assert names("industry != 'Electrical Equipment'") == []
    row = run("sector = 'Capital Goods'", columns=["macro_sector", "industry"]).rows[0]
    assert row["values"][-2:] == ["Industrials", "Electrical Equipment"]
