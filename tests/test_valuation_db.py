"""Shared valuations in the database. Needs PostgreSQL: scripts/dev_db.sh start. No test uses the internet."""

import json
from datetime import date

import pytest
from django.core.management import CommandError, call_command

from finlib.market import MarketDataError, MarketSnapshot
from finlib.valuation.methods import dcf as dcf_method
from finlib.valuation.report import build_report, with_market
from finlib.valuation.settings import Level, SettingError, read_settings
from finlib.valuation.store import make_record
from tests import test_valuation as sample
from tests.database import needs_database
from webapp.analysis import valuation
from webapp.analysis.models import Assumption, BatchItem, Calculation, PriceQuote, ValuationRun
from webapp.companies.models import Company

pytestmark = needs_database
DAY = date(2026, 6, 30)
SNAP = MarketSnapshot("ACME.NS", date(2026, 6, 29), 150.0, 10.0, 1500.0)
HEAD = "symbol,setting,value,as_of,source,note\n"
RATES = HEAD + "*,risk_free,7%,2026-06-01,RBI,\n*,equity_premium,6%,2026-06-01,Study,\n*,beta,1,,own,\nACME,beta,1.1,,own,\n"


@pytest.fixture
def acme(monkeypatch):
    """A company with ratios. Its series is the one of test_valuation.py, as the sample filings have only two years."""
    c = Company.objects.create(name="Acme Limited", nse_symbol="ACME", isin="INE001A01011", face_value=10, first_seen_on=DAY, last_seen_on=DAY)
    Company.objects.create(name="Empty Limited", nse_symbol="EMPTY", first_seen_on=DAY, last_seen_on=DAY)
    Calculation.objects.create(company=c, basis="consolidated", status="ok", is_main=True, input_hash="a", rules_version="1", failed_checks=0,
                               calculated_at=valuation.timezone.now())
    monkeypatch.setattr(valuation, "calculate", lambda company, run: "skipped")
    monkeypatch.setattr(valuation, "load_series", lambda company, basis: (sample.company(), {}))
    monkeypatch.setattr(valuation, "fetch_snapshot", lambda symbol: SNAP)
    return c


@pytest.fixture
def rates(tmp_path, acme):
    (tmp_path / "s.csv").write_text(RATES)
    valuation.load_assumptions(tmp_path / "s.csv")
    return tmp_path / "s.csv"


def current() -> ValuationRun:
    return ValuationRun.objects.get(is_current=True, kind="default")


def test_settings_file_becomes_the_copy_settings(rates, acme):
    assert valuation.copy_settings(acme).to_dict() == read_settings(rates, "ACME").to_dict()
    assert valuation.copy_settings(acme).level("beta") == Level.COMPANY
    rates.write_text(HEAD + "*,risk_free,6.5%,2026-06-01,RBI,\n*,equity_premium,6%,2026-06-01,Study,\n")
    assert valuation.load_assumptions(rates) == {"new": 0, "changed": 1, "unchanged": 1}
    assert Assumption.objects.filter(setting="beta").count() == 2                # not in the file: kept, the database is the master (F3)
    for bad in ("NOPE,beta,1,,,\n", "*,beta,one,,,\n"):
        rates.write_text(HEAD + "*,risk_free,9%,,,\n" + bad)
        with pytest.raises(SettingError):
            valuation.load_assumptions(rates)
    assert Assumption.objects.get(setting="risk_free").value == "6.5%"   # all or nothing


def test_stored_default_is_that_of_finlib(rates, acme):
    run = valuation.value_all(today=DAY)
    assert (run.total, run.done, run.failed) == (1, 1, 0)                   # only companies with ratios are tried
    v = current()
    report = build_report(sample.company(), with_market(read_settings(rates, "ACME"), SNAP), [], 10, DAY, SNAP)
    expected = json.loads(json.dumps(make_record(report, v.run_at)))
    assert set(v.record) == {"format", "run_at", "status", "notes", "settings", "rules"}         # not the whole run
    assert all(v.record[k] == expected[k] for k in ("status", "notes", "settings"))
    value = expected["value"]
    assert (v.value_low, v.value_base, v.value_high, v.upside) == (value["low"], value["base"], value["high"], value["upside"])
    assert v.value_base and v.wacc and v.pe and v.market_cap_cr == 150 * report.case.shares_basic
    assert v.enterprise_value_cr / v.ev_ebitda > 0 and PriceQuote.objects.get().price == 150


def test_default_skips_what_it_does_not_keep_and_a_full_valuation_does_not(rates, acme, monkeypatch):
    full, _ = valuation.value_on_request(acme, today=DAY)
    assert full.base_methods and full.growth_methods and full.sensitivity is not None and full.monte_carlo is not None
    for owner, name in ((dcf_method.DCF, "alternatives"), (dcf_method, "sensitivity_table"), (dcf_method, "run_monte_carlo")):
        monkeypatch.setattr(owner, name, staticmethod(lambda *a, _name=name, **kw: pytest.fail(f"{_name} is not kept")) if owner is dcf_method.DCF
                            else lambda *a, _name=name, **kw: pytest.fail(f"{_name} is not kept"))
    valuation.value(acme, fetch=False, today=DAY)
    v = current()
    assert (v.value_low, v.value_base, v.value_high) == (full.low, full.result.value_per_share, full.high)
    assert v.implied_growth is not None and v.implied_growth == full.implied
    assert v.record["notes"] == full.to_dict()["notes"]


def test_only_what_changed_is_valued_again_in_one_row(rates, acme, monkeypatch):
    def again(**kw):
        r = valuation.value_all(today=DAY, **kw)
        return r.done, r.skipped
    assert again() == (1, 0) and again() == (0, 1) and again(force=True) == (1, 0)
    rates.write_text(RATES.replace("7%", "8%"))
    valuation.load_assumptions(rates)
    assert again() == (1, 0)
    Calculation.objects.update(input_hash="b")
    assert again() == (1, 0)
    monkeypatch.setattr(valuation, "fetch_snapshot", lambda s: MarketSnapshot("ACME.NS", DAY, 160.0, 10.0, 1600.0))
    assert again() == (1, 0) and again() == (0, 1)
    assert ValuationRun.objects.count() == 1 and current().price == 160


def test_without_internet_the_stored_price_is_used(rates, acme, monkeypatch):
    def fail(symbol):
        raise MarketDataError("no internet")
    monkeypatch.setattr(valuation, "fetch_snapshot", fail)
    valuation.value_all(today=DAY)
    assert current().price is None and current().value_base and any("no internet" in n for n in current().record["notes"])
    PriceQuote.objects.create(company=acme, exchange="nse", ticker="ACME.NS", price=140, as_of=date(2026, 6, 20), source="x", fetched_at=valuation.timezone.now())
    valuation.value_all(today=DAY)
    assert (current().price, current().price_date) == (140, date(2026, 6, 20))
    assert any("the price of 2026-06-20 is used" in n for n in current().record["notes"])
    monkeypatch.setattr(valuation, "fetch_snapshot", lambda s: pytest.fail("no fetching when offline"))
    assert valuation.value_all(today=DAY, fetch=False).failed == 0


def test_waits_when_the_source_limits_the_requests(rates, acme, monkeypatch):
    waited, answers = [], [MarketDataError("ACME.NS: YFRateLimitError: Too Many Requests"), SNAP]

    def limited(symbol):
        answer = answers.pop(0) if answers else MarketDataError("YFRateLimitError")
        if isinstance(answer, Exception):
            raise answer
        return answer
    monkeypatch.setattr(valuation, "fetch_snapshot", limited)
    monkeypatch.setattr(valuation.time, "sleep", waited.append)
    valuation.value_all(today=DAY)
    assert waited == [60] and current().price == 150
    waited.clear()
    valuation.value_all(today=DAY, force=True)                              # gives up after a while, with the stored price
    assert waited == list(valuation.WAITS) and current().price == 150


def test_failed_check_makes_the_value_weak(rates, acme):
    """D1 (2026-12-17): a failed accounting check no longer holds the value back; it is weak at best, with the reason."""
    valuation.value_all(today=DAY)
    assert current().status == "usable"
    Calculation.objects.update(failed_checks=2)
    assert valuation.value_all(today=DAY, force=True).failed == 0
    v = current()
    assert v.status == "weak" and v.value_base is not None
    call_command("value", "ACME", "--allow-failed-checks", "--offline")         # the old option is still accepted


def test_stale_price_is_not_compared(rates, acme):
    """D5: a price older than price_stale_days gives no upside, multiples or implied growth, with a note."""
    from webapp.analysis.models import PriceQuote
    PriceQuote.objects.create(company=acme, exchange="nse", ticker="ACME.NS", price=150.0, as_of=date(2026, 5, 1), source="test",
                              fetched_at=valuation.timezone.now())
    valuation.value_all(today=DAY, fetch=False)
    v = current()
    assert v.price is None and v.upside is None and any("price_stale_days" in n for n in v.record["notes"])
    Assumption.objects.create(company=None, setting="price_stale_days", value="90")
    valuation.value_all(today=DAY, fetch=False)
    assert current().price == 150.0 and current().upside is not None


def test_dividends_from_the_loaded_file(rates, acme):
    """D12: dividends of the exchanges' files, loaded into the database, are subtracted unless dividends_since is entered."""
    from webapp.companies.models import CorporateAction, InputFile
    f = InputFile.objects.create(kind="dividend", exchange="manual", name="dividends.csv", sha256="x", as_of=date(2026, 6, 30))
    CorporateAction.objects.create(company=acme, exchange="nse", kind="dividend", ex_date=date(2026, 5, 20), amount=3.0,
                                   purpose="Dividend - Rs 3 Per Share", input_file=f)
    CorporateAction.objects.create(company=acme, exchange="nse", kind="dividend", ex_date=date(2026, 2, 1), amount=9.0,
                                   purpose="Interim Dividend - Rs 9 Per Share", input_file=f)
    report, _ = valuation.value_on_request(acme, {"price": "150", "price_date": "2026-06-29"}, fetch=False, today=DAY)
    assert report.case.inputs.dividends_since == 3.0
    report, _ = valuation.value_on_request(acme, {"price": "150", "price_date": "2026-06-29", "dividends_since": "1"}, fetch=False, today=DAY)
    assert report.case.inputs.dividends_since == 1.0


def test_failed_calculation_is_the_reason_given(acme):
    Calculation.objects.update(is_main=False, status="failed", message="ValueError: odd")
    valuation.value_all(today=DAY)
    assert "could not be calculated: ValueError: odd" in BatchItem.objects.get().message


def test_hidden_values_are_in_no_column_and_rates_without_source_are_noted(acme, tmp_path, monkeypatch):
    bad = sample.with_margins(0.1, 0.1, 0.1, -0.1, -0.1, 0.1)
    monkeypatch.setattr(valuation, "load_series", lambda company, basis: (bad, {}))
    (tmp_path / "s.csv").write_text(HEAD + "*,risk_free,7%,2026-06-01,<source>,\n*,equity_premium,6%,2026-06-01,Study,\n")
    valuation.load_assumptions(tmp_path / "s.csv")
    valuation.value_all(today=DAY)
    v = current()
    assert v.status == "not meaningful" and v.price == 150
    assert {v.value_low, v.value_base, v.value_high, v.upside, v.implied_growth} == {None}
    assert any(n.startswith("risk_free entered without a source") for n in v.record["notes"])


def test_command(rates, acme, capsys):
    call_command("value", "acme")
    assert "1 valued, 0 unchanged, 0 not valued" in capsys.readouterr().out
    with pytest.raises(CommandError, match="NOPE"):
        call_command("value", "NOPE")
    with pytest.raises(CommandError, match="needs the symbols"):
        call_command("value", "--set", "wacc=11%")
    capsys.readouterr()
    call_command("value", "--list-settings")                                       # #56: manage.py is the command line
    listed = capsys.readouterr().out
    assert "price_stale_days" in listed and "check_tolerance" in listed


def test_full_valuation_only_kept_when_saved(rates, acme, capsys):
    valuation.value_all(today=DAY)
    report, saved = valuation.value_on_request(acme, {"terminal_growth": "3%"}, today=DAY)
    assert saved is None and report.settings.get("terminal_growth") == 0.03
    assert ValuationRun.objects.count() == 1                                  # only the default value
    _, saved = valuation.value_on_request(acme, {"terminal_growth": "3%"}, save=True, name="lower growth", today=DAY)
    assert (saved.kind, saved.is_current, saved.name) == ("saved", False, "lower growth")
    assert saved.record["settings"]["terminal_growth"]["value"] == 0.03 and "value" in saved.record      # the whole run
    assert current().record["settings"]["terminal_growth"]["value"] != 0.03                             # the default is untouched
    call_command("value", "ACME", "--set", "terminal_growth=3%", "--save", "--name", "x")
    assert "Saved as valuation" in capsys.readouterr().out and ValuationRun.objects.filter(kind="saved").count() == 2


def test_yahoo_is_asked_for_the_bse_short_name(rates, acme, monkeypatch):
    asked = []
    monkeypatch.setattr(valuation, "fetch_snapshot", lambda t: asked.append(t) or SNAP)
    Company.objects.filter(pk=acme.pk).update(nse_symbol=None, bse_code="500012", bse_id="ANDHRAPET")
    acme.refresh_from_db()
    valuation.price_of(acme, fetch=True)
    assert asked == ["ANDHRAPET.BO"]


def test_company_without_nse_symbol_is_named_by_short_name_and_code(db):
    def add(name, **codes):
        return Company.objects.create(name=name, first_seen_on=DAY, last_seen_on=DAY, **codes)
    nse = add("Gamma Limited", nse_symbol="GAMMA", bse_code="500001", bse_id="GAMMALTD")
    bse = add("Delta Limited", bse_code="500002", bse_id="DELTA")
    same = add("Another Gamma Limited", bse_code="500003", bse_id="GAMMA")
    bare = add("Epsilon Limited", bse_code="500004")
    gone = add("Old Zeta Limited", bse_code="500005", bse_id="ZETA", status="not_listed")
    assert [str(c) for c in (nse, bse, same, bare)] == ["GAMMA", "DELTA (500002)", "GAMMA (500003)", "500004"]
    find = valuation.find_company
    assert find("DELTA") == find("500002") == bse and find("GAMMALTD") == nse
    assert find("GAMMA") == nse and find("500003") == same              # another's NSE symbol wins over a short name
    assert find("500005") == gone and find("ZETA") is None              # as before, only the code finds one that has left


def test_short_name_that_two_companies_share_finds_neither(db):
    for code in ("500006", "500007"):
        Company.objects.create(name=f"Twin {code}", bse_code=code, bse_id="TWIN", first_seen_on=DAY, last_seen_on=DAY)
    assert valuation.find_company("TWIN") is None


def test_value_table_keeps_its_columns_with_long_labels(rates, acme, capsys):
    Company.objects.filter(pk=acme.pk).update(nse_symbol=None, bse_code="500008", bse_id="ACMELIMITE")
    call_command("value", "ACMELIMITE", "--offline")
    out = capsys.readouterr().out.splitlines()
    head = next(line for line in out if line.rstrip().endswith("status"))
    row = next(line for line in out if line.startswith("ACMELIMITE (500008) "))
    assert row[head.index("status"):].split()[0] in ("usable", "weak", "not", "incomplete")
